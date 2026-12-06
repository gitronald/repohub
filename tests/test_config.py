"""Tests for configuration loading."""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

import repohub
from repohub.cli import app
from repohub.config import (
    Config,
    NoAccountError,
    config_file_path,
    read_config_file,
    set_data_dir,
    write_config_value,
)
from repohub.github_api import GitHubClient


def test_data_dir_defaults_to_cwd(tmp_path, monkeypatch):
    """With nothing set, data/ under the current directory."""
    monkeypatch.delenv("REPOHUB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    assert Config.from_env().data_dir == tmp_path / "data"


def test_data_dir_override_wins(tmp_path, monkeypatch):
    """--data-dir (set_data_dir) beats the environment."""
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path / "env"))
    set_data_dir(tmp_path / "flag")
    try:
        assert Config.from_env().data_dir == tmp_path / "flag"
    finally:
        set_data_dir(None)
    assert Config.from_env().data_dir == tmp_path / "env"


def test_data_dir_flag(tmp_path, monkeypatch):
    """`repohub --data-dir DIR stats` reads the database there."""
    monkeypatch.delenv("REPOHUB_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    try:
        result = CliRunner().invoke(app, ["--data-dir", str(tmp_path / "d"), "init"])
        assert result.exit_code == 0, result.output
        assert (tmp_path / "d" / "repos.db").is_file()
        assert not (tmp_path / "data").exists()
    finally:
        set_data_dir(None)


def test_data_dir_from_env(tmp_path, monkeypatch):
    """REPOHUB_DATA_DIR overrides the default data directory."""
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path))
    config = Config.from_env()
    assert config.data_dir == tmp_path
    assert config.db_path == tmp_path / "repos.db"


def test_version_matches_distribution_metadata():
    """__version__ is read from installed metadata, not a hardcoded literal."""
    from importlib.metadata import version

    assert repohub.__version__ == version("repohub")


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    """An isolated XDG_CONFIG_HOME with no flag, env, or file set."""
    home = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.delenv("REPOHUB_DATA_DIR", raising=False)
    monkeypatch.delenv("GITHUB_USER", raising=False)
    monkeypatch.chdir(tmp_path)
    set_data_dir(None)
    yield home
    set_data_dir(None)


def test_config_file_path_honors_xdg(config_home):
    assert config_file_path() == config_home / "repohub" / ".env"


def test_config_file_path_defaults_to_home_config(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert config_file_path() == tmp_path / ".config" / "repohub" / ".env"


def test_missing_config_file_is_silent(config_home, tmp_path):
    config = Config.from_env()
    assert config.data_dir == tmp_path / "data"
    assert config.data_dir_source == "default"


def test_data_dir_from_config_file(config_home, tmp_path):
    write_config_value("REPOHUB_DATA_DIR", str(tmp_path / "store"))
    config = Config.from_env()
    assert config.data_dir == tmp_path / "store"
    assert config.data_dir_source == "file"
    assert "REPOHUB_DATA_DIR" not in os.environ


def test_config_file_expands_tilde(config_home, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    write_config_value("REPOHUB_DATA_DIR", "~/store")
    assert Config.from_env().data_dir == tmp_path / "store"


def test_env_beats_config_file(config_home, tmp_path, monkeypatch):
    write_config_value("REPOHUB_DATA_DIR", str(tmp_path / "file"))
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path / "env"))
    config = Config.from_env()
    assert config.data_dir == tmp_path / "env"
    assert config.data_dir_source == "env"


def test_flag_beats_env_and_file(config_home, tmp_path, monkeypatch):
    write_config_value("REPOHUB_DATA_DIR", str(tmp_path / "file"))
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path / "env"))
    set_data_dir(tmp_path / "flag")
    config = Config.from_env()
    assert config.data_dir == tmp_path / "flag"
    assert config.data_dir_source == "flag"


def test_github_user_from_config_file(config_home, monkeypatch):
    write_config_value("GITHUB_USER", "filed")
    assert Config.from_env().github_user == "filed"
    monkeypatch.setenv("GITHUB_USER", "enved")
    assert Config.from_env().github_user == "enved"


def test_repos_dir_defaults_to_home_repos(config_home, monkeypatch):
    monkeypatch.delenv("REPOHUB_REPOS_DIR", raising=False)
    assert Config.from_env().repos_dir == Path.home() / "repos"


def test_repos_dir_from_config_file_then_env(config_home, tmp_path, monkeypatch):
    monkeypatch.delenv("REPOHUB_REPOS_DIR", raising=False)
    write_config_value("REPOHUB_REPOS_DIR", "clones")
    # A relative path is written absolute, like the data directory.
    assert read_config_file()["REPOHUB_REPOS_DIR"] == str(tmp_path / "clones")
    assert Config.from_env().repos_dir == tmp_path / "clones"
    monkeypatch.setenv("REPOHUB_REPOS_DIR", "~/elsewhere")
    assert Config.from_env().repos_dir == Path.home() / "elsewhere"


def test_write_config_value_replaces_in_place(config_home):
    write_config_value("GITHUB_USER", "one")
    write_config_value("REPOHUB_DATA_DIR", "/a")
    write_config_value("GITHUB_USER", "two")
    assert read_config_file() == {"GITHUB_USER": "two", "REPOHUB_DATA_DIR": "/a"}
    assert config_file_path().read_text().count("GITHUB_USER") == 1


def test_write_config_value_replaces_export_and_duplicate_lines(config_home):
    path = config_file_path()
    path.parent.mkdir(parents=True)
    path.write_text("export REPOHUB_DATA_DIR=/a\nGITHUB_USER=a\nGITHUB_USER=b\n")
    write_config_value("REPOHUB_DATA_DIR", "/b")
    write_config_value("GITHUB_USER", "c")
    assert read_config_file() == {"REPOHUB_DATA_DIR": "/b", "GITHUB_USER": "c"}


def test_write_config_value_round_trips_special_characters(config_home):
    write_config_value("REPOHUB_DATA_DIR", "/my #dir")
    assert Config.from_env().data_dir == Path("/my #dir")


def test_write_config_value_rejects_empty_value(config_home):
    with pytest.raises(ValueError, match="needs a value"):
        write_config_value("GITHUB_USER", "")
    assert not config_file_path().exists()


def test_write_config_value_absolutizes_relative_data_dir(config_home, tmp_path):
    write_config_value("REPOHUB_DATA_DIR", "store")
    assert read_config_file()["REPOHUB_DATA_DIR"] == str(tmp_path / "store")
    write_config_value("REPOHUB_DATA_DIR", "~/store")
    assert read_config_file()["REPOHUB_DATA_DIR"] == "~/store"


def test_env_expands_tilde(config_home, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("REPOHUB_DATA_DIR", "~/store")
    assert Config.from_env().data_dir == tmp_path / "store"


def test_unreadable_config_file_warns_and_falls_back(config_home, tmp_path):
    path = config_file_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe=\n")
    with pytest.warns(UserWarning, match="unreadable config file"):
        config = Config.from_env()
    assert config.data_dir == tmp_path / "data"
    assert config.data_dir_source == "default"


def test_write_config_value_rejects_unknown_key(config_home):
    with pytest.raises(ValueError, match="unknown key"):
        write_config_value("GITHUB_TOKEN", "x")
    assert not config_file_path().exists()


def test_config_show_reports_source_and_file(config_home, tmp_path):
    result = CliRunner().invoke(app, ["config"])
    assert result.exit_code == 0, result.output
    assert f"data_dir: {tmp_path / 'data'} (from default)" in result.output
    assert f"config_file: {config_file_path()} (missing)" in result.output


def test_config_set_round_trips(config_home, tmp_path):
    runner = CliRunner()
    result = runner.invoke(
        app, ["config", "set", "REPOHUB_DATA_DIR", str(tmp_path / "store")]
    )
    assert result.exit_code == 0, result.output
    assert config_file_path().is_file()
    result = runner.invoke(app, ["config"])
    assert f"data_dir: {tmp_path / 'store'} (from file)" in result.output
    assert "(exists)" in result.output


def test_config_set_refuses_unknown_key(config_home):
    result = CliRunner().invoke(app, ["config", "set", "GITHUB_TOKEN", "x"])
    assert result.exit_code == 1
    assert "unknown key" in result.output
    assert not config_file_path().exists()


@pytest.fixture
def no_credentials(config_home, tmp_path, monkeypatch):
    """No token in the environment and no gh configuration under HOME."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return tmp_path


def write_gh_hosts(home, text):
    path = home / ".config" / "gh" / "hosts.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def forbid_login(monkeypatch):
    def login(self):
        raise AssertionError("the API was asked for the account")

    monkeypatch.setattr(GitHubClient, "login", login)


def test_no_default_account(no_credentials):
    """Nothing set and no token: no account, and the commands that need one say so."""
    config = Config.from_env()
    assert config.github_user is None
    assert config.github_user_source == "unset"
    with pytest.raises(NoAccountError, match="GITHUB_USER"):
        config.account()


def test_account_setting_never_reads_the_credentials(no_credentials, monkeypatch):
    monkeypatch.setenv("GITHUB_USER", "enved")
    monkeypatch.setattr(
        GitHubClient, "_gh_host", lambda: pytest.fail("gh configuration was read")
    )
    config = Config.from_env()
    assert config.account() == "enved"
    assert config.github_user_source == "env"


def test_account_from_gh_login(no_credentials, monkeypatch):
    """gh's own token: the account is the user gh records, with no request."""
    write_gh_hosts(no_credentials, "github.com:\n  user: ghuser\n  oauth_token: t\n")
    forbid_login(monkeypatch)
    config = Config.from_env()
    assert config.account() == "ghuser"
    assert config.github_user_source == "gh"


def test_account_from_env_token_asks_the_api_once(no_credentials, monkeypatch):
    """A token in the environment may not be gh's user, so the token is asked."""
    write_gh_hosts(no_credentials, "github.com:\n  user: ghuser\n  oauth_token: t\n")
    monkeypatch.setenv("GITHUB_TOKEN", "other")
    calls = []
    monkeypatch.setattr(GitHubClient, "login", lambda self: calls.append(1) or "owner")
    config = Config.from_env()
    assert config.account(ask_api=False) is None
    assert config.account() == "owner"
    assert config.account() == "owner"
    assert config.github_user_source == "token"
    assert calls == [1]


def test_config_show_names_the_account_layer(no_credentials, monkeypatch):
    write_config_value("GITHUB_USER", "filed")
    result = CliRunner().invoke(app, ["config"])
    assert "github_user: filed (from file)" in result.output


def test_config_show_without_credentials(no_credentials):
    result = CliRunner().invoke(app, ["config"])
    assert result.exit_code == 0
    assert "github_user: not set" in result.output


def test_config_show_does_not_ask_the_api(no_credentials, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    forbid_login(monkeypatch)
    result = CliRunner().invoke(app, ["config"])
    assert result.exit_code == 0
    assert "the API token's account" in result.output


def test_main_exits_with_the_hint_when_no_account(no_credentials, monkeypatch, capsys):
    """A command that needs the account ends with the hint, not a traceback."""
    from repohub import cli

    monkeypatch.setenv("REPOHUB_DATA_DIR", str(no_credentials / "data"))
    monkeypatch.setattr("sys.argv", ["repohub", "topics", "list", "somerepo"])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    assert exit_info.value.code == 1
    assert "GITHUB_USER" in capsys.readouterr().err


def test_commands_without_the_account_never_look(no_credentials, monkeypatch):
    """`local status` reads clones only: it must not touch the credentials."""
    monkeypatch.setattr(
        GitHubClient, "_gh_host", lambda: pytest.fail("gh configuration was read")
    )
    result = CliRunner().invoke(
        app, ["local", "status", "--repos-dir", str(no_credentials)]
    )
    assert result.exit_code == 0


@pytest.mark.parametrize(
    "hosts",
    [
        "",
        "github.com: [unclosed",
        "github.com:\n  user: ghuser\n",
        "github.com:\n  user: ghuser\n  users:\n    ghuser:\n",
    ],
    ids=["empty", "malformed", "user-without-token", "multi-account-keyring"],
)
def test_gh_configuration_without_a_token_names_no_account(no_credentials, hosts):
    """A gh login whose token is not in the file cannot stand in for the account."""
    write_gh_hosts(no_credentials, hosts)
    config = Config.from_env()
    with pytest.raises(NoAccountError):
        config.account()
    result = CliRunner().invoke(app, ["config"])
    assert result.exit_code == 0
    assert "github_user: not set" in result.output
