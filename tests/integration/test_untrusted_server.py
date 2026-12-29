"""A malicious or compromised server must not reach files outside the repository."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.conftest import RunCli
from tests.helpers.ftpserver import FtpServer
from tests.helpers.gitrepo import Repo
from tests.integration.conftest import auth


# -- the deployed commit is handed to git ---------------------------------------
@pytest.mark.parametrize(
    "action",
    [
        ("show",),
        ("log",),
        ("pull",),
        ("pull", "--changed-only"),
        ("download", "--changed-only"),
        ("push",),
    ],
    ids=" ".join,
)
def test_git_options_in_the_remote_log_are_refused(
    run_bin: RunCli, repo: Repo, ftp_server: FtpServer, tmp_path: Path, action: tuple[str, ...]
) -> None:
    s = ftp_server
    assert run_bin("init", *auth(s), s.url()).code == 0
    victim = tmp_path / "victim"
    victim.write_text("precious\n")
    s.remote().write(".git-ftp.log", f"--output={victim}\n")
    r = run_bin(*action, *auth(s), s.url(), input="")
    assert victim.read_text() == "precious\n"
    assert r.code == (2 if action == ("push",) else 5), r


def test_forced_push_recovers_from_a_bad_log(
    run_cli: RunCli, repo: Repo, ftp_server: FtpServer, tmp_path: Path
) -> None:
    s = ftp_server
    assert run_cli("init", *auth(s), s.url()).code == 0
    s.remote().write(".git-ftp.log", f"--output={tmp_path / 'pwned'}\n")
    repo.hook("pre-ftp-push", f'printf "%s" "$4" > "{(tmp_path / "arg").as_posix()}"\n')
    r = run_cli("push", "--force", *auth(s), s.url())
    assert r.code == 0, r
    assert "Unknown SHA1 object" in r.stdout
    assert s.remote().log() == repo.head()
    assert not (tmp_path / "pwned").exists()
    if sys.platform != "win32":
        assert (tmp_path / "arg").read_text() == ""  # hooks do not get the server's text
