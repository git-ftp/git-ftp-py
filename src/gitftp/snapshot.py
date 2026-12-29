"""The ``snapshot`` action: start a new repository from the remote files."""

from __future__ import annotations

import os
from pathlib import Path

from gitftp import deploy
from gitftp.errors import FilesystemError, GitError, UsageError
from gitftp.gitrepo import GitRepo
from gitftp.mirror import MirrorOptions, download_remote_updates
from gitftp.options import CliOptions
from gitftp.output import Output
from gitftp.session import open_session
from gitftp.transport import registry
from gitftp.transport.base import RemoteNotFound


def _default_directory(raw_url: str) -> str:
    """The last path component of the URL, as ``git clone`` does; '' without one."""
    _, slash, last = raw_url.rstrip("/").rpartition("/")
    return last if slash else ""


def run_snapshot(cli: CliOptions, url_arg: str | None, directory: str | None, out: Output) -> None:
    """Download the remote into a new directory, commit it and mark it as deployed."""
    session = open_session(cli, url_arg, out, need_repo=False, need_url=False)
    raw = url_arg or os.environ.get("GIT_FTP_URL") or session.cfg.get("url")
    if not raw:
        raise UsageError("Error: give a URL to snapshot.")
    registry.check_available(session.url.scheme)
    target = directory or _default_directory(raw)
    if not target or "://" in target:
        target = session.url.hostname
    try:
        try:
            data = session.primary.get(session.deployed_sha1_file)
        except RemoteNotFound:
            data = b""
        if data.strip():
            raise UsageError(
                f"Commit found at {session.url.display()}{session.deployed_sha1_file}.\n"
                "The remote directory is managed by another Git repository already.\n"
                "Use 'git ftp pull' inside that repository to download the remote changes,\n"
                "or delete the file on the server to start a new snapshot."
            )
        dest = Path(target).absolute()
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise FilesystemError(f"Error creating directory '{target}'. Aborting.") from e
        if any(dest.iterdir()):
            raise FilesystemError(
                f"Error: The destination directory '{target}' is not empty. Aborting."
            )
        # Replace whatever repository the current directory is in (if any) by the new one.
        repo = GitRepo.init(dest)
        session.repo = repo
        session.git = repo
        session.syncroot = ""
        download_remote_updates(session, MirrorOptions(), None)
        try:
            repo.add_dot()
        except GitError as e:
            raise GitError("Git: error adding changed files") from e
        if not repo.commit(f"Download {session.url.display()} with git-ftp", allow_empty=True):
            raise GitError("Git: error committing the changes")
        deploy.run(deploy.Action.CATCHUP, session, deploy.DeployOptions())
    finally:
        session.close()
