"""The ``download`` and ``pull`` actions: bring remote changes into the repository."""

from __future__ import annotations

from gitftp.changeset import remote_path
from gitftp.errors import DownloadError, GitError
from gitftp.gitrepo import GitRepo, is_commit_id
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
    if not is_commit_id(sha):
        raise DownloadError(
            f"'{session.deployed_sha1_file}' on the server does not contain a commit id."
        )
    return sha


def _changed_only(repo: GitRepo, session: Session, a: str, b: str | None) -> set[str]:
    """Remote paths that differ between two commits (``b=None``: the working tree)."""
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


def _commit_download(repo: GitRepo) -> str | None:
    """Commit what the mirror changed; None when there was nothing to commit."""
    repo.add_all()
    if not repo.has_any_changes():
        return None
    body = repo.diff_head_name_status()
    if not repo.commit("[git-ftp] remotely untracked modifications", body):
        return None
    return repo.head_sha()


def run_pull(session: Session, opts: MirrorOptions) -> None:
    """Commit the remote changes on top of the deployed commit, then merge that.

    The mirror runs on a detached checkout of the deployed commit: against that
    tree the only differences are changes made on the server, so git can merge
    them with local work done since.
    """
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
        # Untracked files would otherwise be deleted by the mirror or committed.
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
            new = _commit_download(repo) or deployed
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
