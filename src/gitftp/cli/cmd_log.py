"""The log action."""

from __future__ import annotations

from typing import Any

import click

from gitftp.cli.options import common_options, fetch_deployed_sha, session_for, url_argument
from gitftp.errors import GitError


@click.command("log", short_help="Run 'git log' on the deployed commit.")
@common_options
@url_argument
@click.pass_context
def command(ctx: click.Context, /, url: str | None, **kw: Any) -> None:
    _opts, session = session_for(ctx, url, kw)
    sha = fetch_deployed_sha(session)
    if session.require_repo().log(sha) != 0:
        raise GitError(f"git log {sha} failed.")
