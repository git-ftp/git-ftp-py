"""Mirror the remote directory into the working tree (upstream used ``lftp mirror``).

Works in three steps: scan both sides, build a :class:`MirrorPlan` from the
differences, apply the plan. The actions on top of it live in
:mod:`gitftp.pull` and :mod:`gitftp.snapshot`.
"""

from __future__ import annotations

import os
import shutil
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from gitftp.errors import DownloadError, FilesystemError
from gitftp.ignore import IgnoreRules
from gitftp.lock import LOCK_FILE
from gitftp.options import CliOptions
from gitftp.output import Output
from gitftp.progress import Progress
from gitftp.session import Session
from gitftp.transfer import PART_SUFFIX, DownloadTask, TransferError, TransferPool
from gitftp.transport.base import Entry, RemoteNotFound, Transport

# Never touched at the top level of the mirrored directory, on either side.
PROTECTED = frozenset({".git", ".git-ftp-ignore", ".git-ftp-include", ".git-ftp-config", LOCK_FILE})


@dataclass
class MirrorOptions:
    dry_run: bool = False
    changed_only: bool = False
    lock: bool = False
    force: bool = False
    no_commit: bool = False

    @classmethod
    def from_cli(cls, opts: CliOptions) -> MirrorOptions:
        return cls(
            dry_run=opts.dry_run,
            changed_only=opts.changed_only,
            lock=opts.lock,
            force=opts.force,
            no_commit=opts.no_commit,
        )


@dataclass
class MirrorPlan:
    downloads: list[DownloadTask] = field(default_factory=list)
    local_deletes: list[Path] = field(default_factory=list)
    mkdirs: list[Path] = field(default_factory=list)
    # Same size on both sides, but the listing gave no exact mtime: needs a stat().
    probes: list[str] = field(default_factory=list)


# -- scanning -----------------------------------------------------------------
def _require_plain_name(name: str) -> None:
    """Refuse a listed name that is not a single path component, such as ``../x``.

    Skipping it instead would make the local counterpart look deleted on the remote.
    """
    separators = "/\0\\:" if sys.platform == "win32" else "/\0"
    if name in ("", ".", "..") or any(c in separators for c in name):
        raise DownloadError(f"The server listed an invalid file name: {name!r}.")
    # _excluded() skips these names as they are, but macOS and Windows also open the
    # files under other spellings, such as ".GIT" or ".git-ftp-config.".
    # Case folding covers ligatures; format characters (Cf) are invisible and ignored by HFS+.
    visible = "".join(c for c in name if unicodedata.category(c) != "Cf")
    folded = unicodedata.normalize("NFKC", visible).casefold()
    canonical = folded.split(":")[0].rstrip(" .")
    if name not in PROTECTED and (canonical in PROTECTED or canonical == "git~1"):
        raise DownloadError(f"The server listed an invalid file name: {name!r}.")


def scan_remote(pool: TransferPool, out: Output) -> dict[str, Entry]:
    """Recursive listing: ``rel`` -> Entry, directories keyed with a trailing '/'."""

    def list_one(t: Transport, d: str) -> list[Entry]:
        return t.list_dir(d)

    result: dict[str, Entry] = {}
    # Breadth first: all directories of one depth are listed in parallel.
    level = [""]
    while level:
        listings = pool.map(list_one, level, fail_fast=True, label=lambda d: d or "/")
        next_level: list[str] = []
        for directory, entries in zip(level, listings, strict=True):
            if not isinstance(entries, list):
                continue  # skipped after a cancel
            for e in entries:
                _require_plain_name(e.name)
                rel = f"{directory}{e.name}"
                if e.is_dir:
                    result[rel + "/"] = e
                    next_level.append(rel + "/")
                else:
                    result[rel] = e
        level = next_level
        out.debug(f"Listed {len(result)} remote entries so far.")
    return result


def scan_local(base: Path) -> dict[str, os.stat_result]:
    """The local counterpart of :func:`scan_remote`, keyed the same way."""
    result: dict[str, os.stat_result] = {}
    if not base.is_dir():
        return result
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != ".git"]  # in place: prunes the walk
        rel_dir = Path(dirpath).relative_to(base).as_posix()
        prefix = "" if rel_dir == "." else rel_dir + "/"
        for d in dirnames:
            result[f"{prefix}{d}/"] = os.lstat(Path(dirpath, d))
        for f in filenames:
            result[f"{prefix}{f}"] = os.lstat(Path(dirpath, f))
    return result


def _is_newer(remote_mtime: int, local: os.stat_result) -> bool:
    """One second of tolerance: servers and filesystems round timestamps differently."""
    return remote_mtime > int(local.st_mtime) + 1


def _excluded(rel: str, syncroot: str, ignore: IgnoreRules, deployed_file: str) -> bool:
    parts = rel.strip("/").split("/")
    if any(p == ".git" for p in parts):
        return True
    if rel in (deployed_file, deployed_file + "/"):
        return True
    if parts[-1] in PROTECTED and len(parts) == 1:
        return True
    if parts[-1].endswith(PART_SUFFIX):
        return True
    candidate = rel.rstrip("/")
    # Patterns may be written relative to the repository or to the syncroot.
    return ignore.matches(syncroot + candidate) or ignore.matches(candidate)


def build_plan(
    remote: dict[str, Entry],
    local: dict[str, os.stat_result],
    *,
    base: Path,
    syncroot: str,
    ignore: IgnoreRules,
    deployed_file: str,
    only: set[str] | None,
    allow_delete: bool,
    protected: set[str] | None = None,
) -> MirrorPlan:
    """Compare both sides; keys are as returned by the scan functions.

    ``only`` restricts downloads to these paths (``--changed-only``). ``protected``
    are local paths that must not be deleted even when absent on the remote.
    """
    plan = MirrorPlan()
    protected = protected or set()
    # A file on one side and a directory on the other: the local one has to go first.
    conflicts: list[Path] = []
    for rel, entry in remote.items():
        if _excluded(rel, syncroot, ignore, deployed_file):
            continue
        if entry.is_dir:
            if rel not in local:
                if rel.rstrip("/") in local:
                    conflicts.append(base / rel.rstrip("/"))
                plan.mkdirs.append(base / rel.rstrip("/"))
            continue
        if only is not None and rel not in only:
            continue
        st = local.get(rel)
        if rel + "/" in local:
            conflicts.append(base / rel)
            st = None  # the directory is removed, so there is nothing to compare with
        task = DownloadTask(
            remote=rel, local=base / rel, size=entry.size, mtime=entry.mtime, label=rel
        )
        if st is None or (entry.size is not None and entry.size != st.st_size):
            plan.downloads.append(task)
        elif entry.mtime is not None and entry.mtime_exact:
            if _is_newer(entry.mtime, st):
                plan.downloads.append(task)
        else:
            plan.probes.append(rel)
    if allow_delete:
        for rel in local:
            if _excluded(rel, syncroot, ignore, deployed_file):
                continue
            if only is not None or rel.rstrip("/") in protected:
                continue
            if rel in remote:
                continue
            if rel.endswith("/"):
                # Only delete a directory when it does not exist remotely at all.
                plan.local_deletes.append(base / rel.rstrip("/"))
            elif rel + "/" in remote:
                continue  # handled as a conflict
            else:
                plan.local_deletes.append(base / rel)
    plan.local_deletes = conflicts + plan.local_deletes
    plan.downloads.sort(key=lambda t: t.remote)
    plan.mkdirs.sort()
    return plan


def _is_protected(path: Path, base: Path) -> bool:
    """Whether ``path`` is a protected file under any spelling the filesystem accepts."""
    if not os.path.lexists(path):
        return False
    st = os.lstat(path)
    candidates = (base / name for name in PROTECTED)
    return any(p.exists() and os.path.samestat(st, p.stat()) for p in candidates)


def _require_inside(directory: Path, base: Path) -> None:
    """Refuse to write below ``directory`` when a symlink leads it out of ``base`` or into .git."""
    resolved, root = directory.resolve(), base.resolve()
    if resolved != root and root not in resolved.parents:
        raise FilesystemError(f"Refusing to write to '{directory}' outside of '{base}'.")
    parts = resolved.relative_to(root).parts
    ancestors = [root.joinpath(*parts[:n]) for n in range(1, len(parts) + 1)]
    if ".git" in parts or any(_is_protected(p, root) for p in ancestors):
        raise FilesystemError(f"Refusing to write to '{directory}' inside .git.")


def _safe_remove(target: Path, base: Path) -> None:
    """Delete ``target``, refusing anything that resolves outside ``base`` or into .git."""
    resolved = target.resolve()
    root = base.resolve()
    if resolved == root or root not in resolved.parents:
        raise FilesystemError(f"Refusing to delete '{target}' outside of '{base}'.")
    if ".git" in resolved.relative_to(root).parts:
        raise FilesystemError(f"Refusing to delete '{target}' inside .git.")
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink()


def apply_plan(
    plan: MirrorPlan, pool: TransferPool, base: Path, out: Output, dry_run: bool
) -> None:
    if dry_run:
        for p in plan.local_deletes:
            out.info(f"Would delete local '{p.relative_to(base).as_posix()}'.")
        for p in plan.mkdirs:
            out.info(f"Would create directory '{p.relative_to(base).as_posix()}'.")
        for t in plan.downloads:
            out.info(f"Would download '{t.label}'.")
        return
    deleted = 0
    seen: set[Path] = set()
    # Deepest first, so a directory's planned children go before the directory itself.
    for p in sorted(plan.local_deletes, key=lambda x: (-len(x.parts), str(x))):
        if p in seen or not (p.exists() or p.is_symlink()):
            continue
        seen.add(p)
        _safe_remove(p, base)
        deleted += 1
    # Checked after the deletes: they may have removed a conflicting symlink.
    for d in plan.mkdirs:
        _require_inside(d, base)
        d.mkdir(parents=True, exist_ok=True)
    for parent in {t.local.parent for t in plan.downloads}:
        _require_inside(parent, base)
    for t in plan.downloads:
        # Resolved, because a symlink in the repository may lead back to its top level.
        top_level = t.local.parent.resolve() == base.resolve()
        if top_level and (t.local.name in PROTECTED or _is_protected(t.local, base)):
            raise FilesystemError(f"Refusing to overwrite '{t.local}'.")
    if plan.downloads:
        try:
            sizes = [d.size for d in plan.downloads]
            # A byte bar only when the listing reported every size; else count files.
            size = None if None in sizes else sum(n or 0 for n in sizes)
            with Progress(out, "Downloading", len(plan.downloads), size=size) as prog:
                pool.download(plan.downloads, on_done=prog.advance, on_bytes=prog.transferred)
        except TransferError as e:
            raise DownloadError(f"Could not download files. {e}") from e
    out.info(f"Downloaded {len(plan.downloads)} file(s), deleted {deleted} local file(s).")


def _scan_or_fail(session: Session, pool: TransferPool) -> dict[str, Entry]:
    try:
        return scan_remote(pool, session.out)
    except TransferError as e:
        if isinstance(e.cause, RemoteNotFound):
            raise DownloadError(
                f"Remote directory '{session.url.display()}' does not exist."
            ) from e
        raise DownloadError(f"Could not list '{session.url.display()}'. {e.cause}") from e


def _probe(
    pool: TransferPool, probes: list[str], local: dict[str, os.stat_result], base: Path
) -> list[DownloadTask]:
    """Ask the server for exact mtimes; return downloads for the files that are newer."""

    def stat_one(t: Transport, rel: str) -> Entry | None:
        return t.stat(rel)

    downloads = []
    stats = pool.map(stat_one, probes, fail_fast=True, label=str)
    for rel, st in zip(probes, stats, strict=True):
        if not isinstance(st, Entry) or st.mtime is None:
            continue
        if _is_newer(st.mtime, local[rel]):
            downloads.append(
                DownloadTask(remote=rel, local=base / rel, size=st.size, mtime=st.mtime, label=rel)
            )
    return downloads


def download_remote_updates(session: Session, opts: MirrorOptions, only: set[str] | None) -> None:
    """Mirror the remote into the working tree; ``only`` limits it to these paths."""
    repo = session.require_repo()
    out = session.out
    base = repo.root / session.syncroot if session.syncroot else repo.root
    ignore = IgnoreRules.load(repo.root)
    with TransferPool(session.connect, session.jobs, out, primary=session.primary) as pool:
        out.debug(f"Mirroring {session.url.name()}")
        remote = _scan_or_fail(session, pool)
        local = scan_local(base)
        # Local files git ignores (build output, secrets) are never deleted by a mirror.
        git_ignored = repo.ignored([f"{session.syncroot}{rel.rstrip('/')}" for rel in local])
        plan = build_plan(
            remote,
            local,
            base=base,
            syncroot=session.syncroot,
            ignore=ignore,
            deployed_file=session.deployed_sha1_file,
            only=only,
            allow_delete=not opts.changed_only,
            protected={p[len(session.syncroot) :] for p in git_ignored},
        )
        if plan.probes:
            plan.downloads += _probe(pool, plan.probes, local, base)
            plan.downloads.sort(key=lambda t: t.remote)
        apply_plan(plan, pool, base, out, opts.dry_run)
