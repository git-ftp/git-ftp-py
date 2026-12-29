"""The ``download`` and ``pull`` actions: bring remote changes into the repository."""

from __future__ import annotations

from gitftp.changeset import remote_path
from gitftp.errors import DownloadError, GitError
from gitftp.gitrepo import GitRepo
from gitftp.lock import RemoteLock
from gitftp.mirror import MirrorOptions, download_remote_updates
from gitftp.session import Session
from gitftp.transport import registry
from gitftp.transport.base import RemoteNotFound


def _deployed_sha(session: Session) -> str:
    try:
        data = session.primary.get(session.deployed_sha1_file)
    except RemoteNotFound as e:
        raise DownloadError(
            "Could not get last commit. Use 'git ftp init' for the initial push."
        ) from e
    sha = data.decode("utf-8", "replace").strip()
    if not sha:
        raise DownloadError("Could not get last commit. Use 'git ftp init' for the initial push.")
    return sha


def _changed_only(repo: GitRepo, session: Session, a: str, b: str | None) -> set[str]:
    names = repo.diff_names_between(a, b)
    only = {remote_path(n, session.syncroot) for n in names}
    session.out.debug("Only pulling diff files:\n" + "\n".join(sorted(only)))
    return only


def run_download(session: Session, opts: MirrorOptions) -> None:
    repo = session.require_repo()
    registry.check_available(session.url.scheme)
    repo.require_no_uncommitted_changes()
    if repo.has_any_changes():
        raise GitError("Dirty repository: Having untracked files. Exiting...")
    local = repo.head_sha()
    only = None
    if opts.changed_only:
        only = _changed_only(repo, session, _deployed_sha(session), None)
    with RemoteLock(
        session.primary,
        local,
        enabled=opts.lock,
        force=opts.force,
        dry_run=opts.dry_run,
        out=session.out,
    ):
        download_remote_updates(session, opts, only)


def run_pull(session: Session, opts: MirrorOptions) -> None:
    repo = session.require_repo()
    out = session.out
    registry.check_available(session.url.scheme)
    repo.require_no_uncommitted_changes()
    current = repo.current_branch()
    deployed = _deployed_sha(session)
    out.debug(f"Last deployed SHA1 for {session.url.name()} is {deployed}.")
    only = _changed_only(repo, session, current, deployed) if opts.changed_only else None
    if not repo.checkout(deployed):
        raise GitError(f"Could not checkout {deployed}.")
    stashed = False
    new = deployed
    try:
        stashed = repo.stash_push_untracked()
        with RemoteLock(
            session.primary,
            deployed,
            enabled=opts.lock,
            force=opts.force,
            dry_run=opts.dry_run,
            out=out,
        ):
            download_remote_updates(session, opts, only)
        if not opts.dry_run:
            repo.add_all()
            if repo.has_any_changes():
                body = repo.diff_head_name_status()
                if repo.commit("[git-ftp] remotely untracked modifications", body):
                    new = repo.head_sha()
            out.debug(
                f"Uploading commit log to {session.url.display()}{session.deployed_sha1_file}."
            )
            session.primary.put_bytes(f"{new}\n".encode(), session.deployed_sha1_file)
            out.info(f"Last deployment changed from {deployed} to {new}.")
    finally:
        if stashed:
            proc = repo.run("stash", "pop", "-q", ok_codes=())
            if proc.returncode != 0:
                out.warn("Could not restore the stash; run 'git stash pop' yourself.")
        repo.checkout(current)
    if opts.dry_run:
        return
    out.info(f"From {session.url.name()}")
    out.info(f"   {deployed}..{new}")
    no_commit = opts.no_commit or session.cfg.get_bool("no-commit")
    if repo.merge(new, no_commit) != 0:
        raise GitError("Merge failed.")
