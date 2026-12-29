"""The ``unlock`` action (new): remove a stale remote lock."""

from __future__ import annotations

from typing import Any

import click

from gitftp.cli.options import common_options, session_for, url_argument
from gitftp.lock import LOCK_FILE
from gitftp.transport import registry


@click.command("unlock", short_help="Remove a stale remote lock left by an interrupted deploy.")
@common_options
@url_argument
@click.pass_context
def command(ctx: click.Context, /, url: str | None, **kw: Any) -> None:
    _opts, session = session_for(ctx, url, kw, need_repo=False)
    registry.check_available(session.url.scheme)
    session.primary.delete(LOCK_FILE)
    session.out.info("Remote lock removed.")
