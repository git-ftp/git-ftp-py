# Changelog

All notable changes to this project are documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [2.1.1] 2026-12-29

### Security
- `download`, `pull` and `snapshot` refuse file names in a server's listing that are not plain names (such as `../x`), and no longer write through a symlink that leads out of the repository or into `.git`. `.git` and the `.git-ftp-*` files are recognised under other spellings too (`.GIT` on macOS and Windows). A malicious server could write files there.
- The commit id read from the server is validated before it is passed to git. A malicious server could inject git options and overwrite local files. `push` treats an invalid id like an unknown commit; `show`, `log`, `pull` and `download --changed-only` stop with an error.

## [2.1.0] 2026-10-26

### Changed
- The progress spinner (yaspin) is replaced by a progress bar (tqdm): uploads and downloads show bytes transferred with rate and ETA plus the `done/total` file count; deletes, and downloads whose sizes the listing did not report, count files.

## [2.0.0] 2026-09-20

First release: a native Python3 port of git-ftp 1.6.0. See [COMPATIBILITY.md](COMPATIBILITY.md) for what is unchanged, what was fixed and what is new.

### Added
- `--worktree` / `git-ftp.worktree`: deploy from a temporary Git worktree so edits to the working tree during an upload are ignored.
- Parallel uploads, deletes and downloads (`--jobs`, `git-ftp.jobs`).
- Interactive progress spinner (yaspin) with a `done/total` count while files upload, delete or download; shown on stderr on a terminal, silent when piped or under `-n`.
- Native `download`, `pull` and `snapshot` without lftp.
- `unlock` action, `--password-command`, `--key-passphrase`, `--no-post-hooks`,
  `GIT_FTP_URL`/`GIT_FTP_USER`/`GIT_FTP_PASSWORD`.
- SFTP host key verification, ssh-agent support, encrypted keys.

### Fixed
- Every upstream bug listed in COMPATIBILITY.md.
