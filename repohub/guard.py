"""The one place write commands check that a repo belongs to the account."""

import typer

from .config import Config


class NotOwnedError(typer.BadParameter):
    """Raised when a write would target a repo the account does not own."""


def resolve_full_name(config: Config, repo: str) -> str:
    """Expand a bare name to ``owner/name`` under the configured account."""
    return repo if "/" in repo else f"{config.require_account()}/{repo}"


def require_owned(config: Config, repo: str) -> str:
    """Return ``owner/name`` for ``repo``, refusing any owner but the account's.

    The catalog tracks organization and collaborator repos, and tracking one
    must never turn into editing it. Every command that writes to GitHub
    resolves its target through here.
    """
    account = config.require_account()
    full_name = resolve_full_name(config, repo)
    owner, _, name = full_name.partition("/")
    if owner.lower() != account.lower():
        raise NotOwnedError(
            f"{full_name} is owned by {owner}, not {account}; "
            "repohub only edits repos the configured account owns"
        )
    return f"{account}/{name}"
