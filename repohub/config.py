"""Configuration settings."""

import os
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values, set_key

# Set by the CLI's --data-dir; wins over the environment and the default.
_data_dir_override: Path | None = None

# Keys the per-host config file may hold, the same ones the environment accepts.
CONFIG_KEYS = ("REPOHUB_DATA_DIR", "REPOHUB_REPOS_DIR", "GITHUB_USER")

# Keys holding a directory, written to the file as absolute paths.
PATH_KEYS = ("REPOHUB_DATA_DIR", "REPOHUB_REPOS_DIR")

DataDirSource = Literal["flag", "env", "file", "default"]

AccountSource = Literal["flag", "env", "file", "gh", "token", "unset"]

NO_ACCOUNT_HINT = (
    "No GitHub account to work with: set GITHUB_TOKEN (for example "
    "`export GITHUB_TOKEN=$(gh auth token)`), or name the account with "
    "`repohub config set GITHUB_USER <name>`."
)


class NoAccountError(RuntimeError):
    """Raised when a command needs the account and nothing names one."""


def set_data_dir(path: Path | None) -> None:
    """Point every later `get_config()` at `path` (None clears it)."""
    global _data_dir_override
    _data_dir_override = path


def config_file_path() -> Path:
    """The per-host config file: `$XDG_CONFIG_HOME/repohub/.env`."""
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "repohub" / ".env"


def read_config_file() -> dict[str, str]:
    """Known keys from the config file, or empty when it is missing.

    The file never mutates the process environment.
    """
    path = config_file_path()
    if not path.is_file():
        return {}
    try:
        values = dotenv_values(path, encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        warnings.warn(f"ignoring unreadable config file {path}: {exc}", stacklevel=2)
        return {}
    return {k: v for k, v in values.items() if k in CONFIG_KEYS and v}


def write_config_value(key: str, value: str) -> Path:
    """Write or replace one `KEY=value` line in the config file.

    A relative directory (`PATH_KEYS`) is made absolute against the current
    directory, so the file always points at one place; `~` is kept as written.
    """
    if key not in CONFIG_KEYS:
        raise ValueError(f"unknown key {key!r}; known keys: {', '.join(CONFIG_KEYS)}")
    if not value:
        raise ValueError(f"{key} needs a value; edit the file to remove it")
    if key in PATH_KEYS and not value.startswith("~"):
        value = str(Path(value).absolute())
    path = config_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    set_key(path, key, value)
    return path


@dataclass
class Config:
    """Application configuration.

    `data_dir` resolves from `--data-dir`, then `REPOHUB_DATA_DIR` in the
    environment, then the per-host config file (`config_file_path()`), then
    `data/` under the current directory. `data_dir_source` records which layer
    supplied it. `repos_dir`, where the local clones live, resolves from
    `REPOHUB_REPOS_DIR` in the environment, then the file, then `~/repos`; a
    command's `--repos-dir` wins over all three.

    `github_user` is the account whose repos are catalogued, and there is no
    default one. It is `None` until something names it: a command's `--user`,
    `GITHUB_USER` in the environment, or the file. `account()` returns it, and
    otherwise asks the credentials, so a command that never needs the account
    never looks. `github_user_source` records which layer supplied it.
    """

    github_user: str | None = None
    github_user_source: AccountSource = "unset"
    data_dir: Path = field(default_factory=lambda: Path.cwd() / "data")
    data_dir_source: DataDirSource = "default"
    repos_dir: Path = field(default_factory=lambda: Path.home() / "repos")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "repos.db"

    @property
    def csv_path(self) -> Path:
        return self.data_dir / "repos-metadata.csv"

    @classmethod
    def from_env(cls) -> Config:
        """Load config from the flag, the environment, and the config file."""
        config = cls()
        file_values = read_config_file()
        if user := os.environ.get("GITHUB_USER"):
            config.github_user, config.github_user_source = user, "env"
        elif user := file_values.get("GITHUB_USER"):
            config.github_user, config.github_user_source = user, "file"
        if repos_dir := os.environ.get("REPOHUB_REPOS_DIR") or file_values.get(
            "REPOHUB_REPOS_DIR"
        ):
            config.repos_dir = Path(repos_dir).expanduser()
        if _data_dir_override is not None:
            config.data_dir = _data_dir_override
            config.data_dir_source = "flag"
        elif data_dir := os.environ.get("REPOHUB_DATA_DIR"):
            config.data_dir = Path(data_dir).expanduser()
            config.data_dir_source = "env"
        elif data_dir := file_values.get("REPOHUB_DATA_DIR"):
            config.data_dir = Path(data_dir).expanduser()
            config.data_dir_source = "file"
        return config

    def account(self, *, ask_api: bool = True) -> str | None:
        """The account to catalog, from the settings or else the credentials.

        With nothing set, the account is the one whose credentials are in use:
        the user the `gh` CLI is logged in as when the token is `gh`'s own, and
        otherwise the login the token belongs to, which costs one API request.
        The answer is kept, so a run asks once. `ask_api=False` skips that
        request and returns `None` when only it could answer. Raises
        `NoAccountError` when there is no token to ask with.
        """
        if self.github_user is not None:
            return self.github_user

        from .github_api import GitHubClient

        if not os.environ.get("GITHUB_TOKEN") and (user := GitHubClient.gh_user()):
            self.github_user, self.github_user_source = user, "gh"
            return user
        client = GitHubClient()
        if not client.token:
            raise NoAccountError(NO_ACCOUNT_HINT)
        if not ask_api:
            return None
        login = client.login()
        if not login:
            raise NoAccountError(NO_ACCOUNT_HINT)
        self.github_user, self.github_user_source = login, "token"
        return login

    def require_account(self) -> str:
        """`account()`, for the commands that cannot go on without one."""
        account = self.account()
        if account is None:
            raise NoAccountError(NO_ACCOUNT_HINT)
        return account


def get_config() -> Config:
    """Get application configuration."""
    return Config.from_env()
