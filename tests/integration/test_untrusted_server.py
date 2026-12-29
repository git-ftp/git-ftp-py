"""A malicious or compromised server must not reach files outside the repository."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from gitftp.transport import listing
from gitftp.transport.base import Entry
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


# -- listed names become local paths --------------------------------------------
@pytest.mark.parametrize(
    "name",
    [
        "../evil",
        "sub/../../evil",
        "/evil",
        "..",
        "",
        ".GIT",
        ".git.",
        "GIT~1",
        ".GIT-FTP-CONFIG",
        ".git-ftp-con\ufb01g",
        ".g\u200cit",
    ],
)
@pytest.mark.parametrize("is_dir", [False, True])
def test_listed_names_cannot_leave_the_repository(
    run_cli: RunCli,
    repo: Repo,
    ftp_server: FtpServer,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    is_dir: bool,
) -> None:
    s = ftp_server
    assert run_cli("init", *auth(s), s.url()).code == 0
    (s.root / "evil").write_text("evil\n")  # what "site/../evil" resolves to on the server
    before = sorted(p.name for p in repo.path.parent.iterdir())
    monkeypatch.setattr(listing, "parse_mlsd", lambda _data: [Entry(name, is_dir, 5, 1)])
    r = run_cli("download", *auth(s), s.url())
    assert r.code == 5, r
    assert "invalid file name" in r.stderr
    assert sorted(p.name for p in repo.path.parent.iterdir()) == before
    assert repo.exists("test 1.txt")  # refused before anything was deleted


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
@pytest.mark.parametrize("rel", ["link/evil", "link/newdir/evil"])
def test_download_does_not_write_through_a_symlink_out_of_the_repository(
    run_cli: RunCli, repo: Repo, ftp_server: FtpServer, tmp_path: Path, rel: str
) -> None:
    s = ftp_server
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo.path / "link").symlink_to(outside, target_is_directory=True)
    repo.commit("link")
    assert run_cli("init", *auth(s), s.url()).code == 0
    s.remote().write(rel, "evil\n")
    r = run_cli("download", *auth(s), s.url())
    assert r.code == 10, r
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_download_does_not_write_through_a_symlink_into_dot_git(
    run_cli: RunCli, repo: Repo, ftp_server: FtpServer
) -> None:
    s = ftp_server
    (repo.path / "link").symlink_to(".git", target_is_directory=True)
    repo.commit("link")
    assert run_cli("init", *auth(s), s.url()).code == 0
    s.remote().write("link/evil", "evil\n")
    assert run_cli("download", *auth(s), s.url()).code == 10
    assert not repo.exists(".git/evil")


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_protected_files_are_recognised_under_another_name(
    run_cli: RunCli, repo: Repo, ftp_server: FtpServer
) -> None:
    """Stands in for filesystem aliases (case, 8.3 names), which Linux does not have."""
    s = ftp_server
    repo.write(".git-ftp-config", "[git-ftp]\n\tjobs = 2\n")
    repo.commit("config")
    assert run_cli("init", *auth(s), s.url()).code == 0
    (repo.path / "alias").hardlink_to(repo.path / ".git-ftp-config")
    repo.commit("alias")
    s.remote().write("alias", "evil, and of another size than the original\n")
    r = run_cli("download", *auth(s), s.url())
    assert r.code == 10, r
    assert "evil" not in repo.read("alias")

    # .git reached under another directory name
    s.remote().delete("alias")
    (repo.path / ".git").rename(repo.path / "gitdir")
    (repo.path / ".git").symlink_to("gitdir", target_is_directory=True)
    (repo.path / "gitdir" / "info" / "exclude").write_text("gitdir\n.git\n")
    s.remote().write("gitdir/evil", "evil\n")
    r = run_cli("download", *auth(s), s.url())
    assert r.code == 10, r
    assert not repo.exists("gitdir/evil")


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
@pytest.mark.parametrize("existing", [False, True])
def test_protected_files_are_safe_behind_a_symlink_to_the_top_level(
    run_cli: RunCli, repo: Repo, ftp_server: FtpServer, existing: bool
) -> None:
    s = ftp_server
    (repo.path / "link").symlink_to(".", target_is_directory=True)
    if existing:
        repo.write(".git-ftp-config", "[git-ftp]\n\tjobs = 2\n")
    repo.commit("link")
    assert run_cli("init", *auth(s), s.url()).code == 0
    s.remote().write("link/.git-ftp-config", "[git-ftp]\n\tpassword-command = evil\n")
    r = run_cli("download", *auth(s), s.url())
    assert r.code == 10, r
    assert repo.exists(".git-ftp-config") == existing
    assert not existing or "evil" not in repo.read(".git-ftp-config")


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_download_through_a_symlink_inside_the_repository_still_works(
    run_cli: RunCli, repo: Repo, ftp_server: FtpServer
) -> None:
    s = ftp_server
    (repo.path / "link").symlink_to("dir 1", target_is_directory=True)
    repo.commit("link")
    assert run_cli("init", *auth(s), s.url()).code == 0
    s.remote().write("link/new.txt", "new\n")
    r = run_cli("download", *auth(s), s.url())
    assert r.code == 0, r
    assert repo.read("dir 1/new.txt") == "new\n"
