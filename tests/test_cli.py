"""Tests for CLI commands that shell out to gh or read the database."""

import os
import stat
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from repohub import __version__
from repohub.cli import app
from repohub.config import set_data_dir
from repohub.db import (
    get_connection,
    init_db,
    update_commit_stats,
    upsert_repository,
)


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    """An isolated config, data directory, and account."""
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GITHUB_USER", "testuser")
    monkeypatch.chdir(tmp_path)
    set_data_dir(None)
    yield tmp_path
    set_data_dir(None)


def fake_gh(tmp_path, monkeypatch, script: str):
    """Put a stub `gh` running ``script`` first on PATH; return its arg log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n{script}\n')
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def test_topics_list_surfaces_gh_error(cli_env, monkeypatch):
    """A failing `gh repo view` reports gh's stderr, not a JSONDecodeError."""
    fake_gh(cli_env, monkeypatch, 'echo "gh: not logged in" >&2; exit 4')
    result = CliRunner().invoke(app, ["topics", "list", "testrepo"])
    assert result.exit_code == 1
    assert "gh: not logged in" in result.output
    assert not isinstance(result.exception, ValueError)


def test_topics_list(cli_env, monkeypatch):
    fake_gh(
        cli_env,
        monkeypatch,
        """echo '{"repositoryTopics":[{"name":"a"},{"name":"b"}]}'""",
    )
    result = CliRunner().invoke(app, ["topics", "list", "testrepo"])
    assert result.exit_code == 0, result.output
    assert "Topics for testrepo: a, b" in result.output


def test_topics_add_surfaces_gh_error(cli_env, monkeypatch):
    fake_gh(cli_env, monkeypatch, 'echo "gh: repo not found" >&2; exit 1')
    result = CliRunner().invoke(app, ["topics", "add", "testrepo", "x"])
    assert result.exit_code == 1
    assert "gh: repo not found" in result.output
    assert "Added topics" not in result.output


def test_topics_set_replaces_existing(cli_env, monkeypatch):
    """`set` removes current topics not in the new set, then adds the rest."""
    log = fake_gh(
        cli_env,
        monkeypatch,
        """case "$2" in view) echo '{"repositoryTopics":[{"name":"old"},"""
        """{"name":"keep"}]}';; esac""",
    )
    result = CliRunner().invoke(app, ["topics", "set", "testrepo", "keep", "new"])
    assert result.exit_code == 0, result.output
    edits = [c for c in log.read_text().splitlines() if " edit " in c]
    assert edits == ["repo edit testuser/testrepo --add-topic=new --remove-topic=old"]


def test_topics_add_single_edit(cli_env, monkeypatch):
    """Several topics go to gh in one call, so a rejection is atomic."""
    log = fake_gh(cli_env, monkeypatch, "")
    result = CliRunner().invoke(app, ["topics", "add", "testrepo", "a", "b"])
    assert result.exit_code == 0, result.output
    assert log.read_text().splitlines() == [
        "repo edit testuser/testrepo --add-topic=a --add-topic=b"
    ]


def test_topics_remove_single_edit(cli_env, monkeypatch):
    log = fake_gh(cli_env, monkeypatch, "")
    result = CliRunner().invoke(app, ["topics", "remove", "testrepo", "a", "b"])
    assert result.exit_code == 0, result.output
    assert log.read_text().splitlines() == [
        "repo edit testuser/testrepo --remove-topic=a --remove-topic=b"
    ]


def test_topics_import_single_edit_per_repo(cli_env, monkeypatch):
    log = fake_gh(cli_env, monkeypatch, "")
    csv_file = cli_env / "topics.csv"
    csv_file.write_text("name,topics\ntestrepo,a;b\n")
    result = CliRunner().invoke(app, ["topics", "import", str(csv_file)])
    assert result.exit_code == 0, result.output
    assert log.read_text().splitlines() == [
        "repo edit testuser/testrepo --add-topic=a --add-topic=b"
    ]


def test_topics_import_reads_a_csv_with_a_byte_order_mark(cli_env, monkeypatch):
    """A spreadsheet's "CSV UTF-8" export starts with a byte-order mark."""
    log = fake_gh(cli_env, monkeypatch, "")
    csv_file = cli_env / "topics.csv"
    csv_file.write_bytes(b"\xef\xbb\xbfname,topics\r\ntestrepo,a;b\r\n")
    result = CliRunner().invoke(app, ["topics", "import", str(csv_file)])
    assert result.exit_code == 0, result.output
    assert log.read_text().splitlines() == [
        "repo edit testuser/testrepo --add-topic=a --add-topic=b"
    ]


def test_topics_export_and_import_default_to_the_same_file(cli_env, monkeypatch):
    """With no path, both use topics.csv in the data directory."""
    log = fake_gh(cli_env, monkeypatch, "")
    data_dir = cli_env / "data"
    init_db(data_dir / "repos.db")
    assert CliRunner().invoke(app, ["topics", "export"]).exit_code == 0
    assert (data_dir / "topics.csv").read_text().splitlines() == ["name,topics"]

    (data_dir / "topics.csv").write_text("name,topics\ntestrepo,a\n")
    result = CliRunner().invoke(app, ["topics", "import"])
    assert result.exit_code == 0, result.output
    assert log.read_text().splitlines() == ["repo edit testuser/testrepo --add-topic=a"]


def test_topics_import_reports_a_missing_file(cli_env):
    result = CliRunner().invoke(app, ["topics", "import"])
    assert result.exit_code == 1
    assert "Topics file not found" in result.output


def test_topics_import_surfaces_gh_error(cli_env, monkeypatch):
    fake_gh(cli_env, monkeypatch, 'echo "gh: forbidden" >&2; exit 1')
    csv_file = cli_env / "topics.csv"
    csv_file.write_text("name,topics\ntestrepo,a;b\n")
    result = CliRunner().invoke(app, ["topics", "import", str(csv_file)])
    assert result.exit_code == 1
    assert "gh: forbidden" in result.output


@pytest.mark.parametrize(
    "command",
    [
        "fetch stats",
        "fetch readme",
        "fetch languages",
        "stats",
        "dump",
        "export",
        "topics export",
        "local scan",
    ],
)
def test_commands_require_database(cli_env, command):
    result = CliRunner().invoke(app, command.split())
    assert result.exit_code == 1
    assert "Database not found" in result.output
    assert "Run 'repohub update' first" in result.output
    assert not (cli_env / "data" / "repos.db").exists()


def test_stats(cli_env, sample_repo):
    db_path = cli_env / "data" / "repos.db"
    db_path.parent.mkdir()
    init_db(db_path)
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()
    result = CliRunner().invoke(app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "Repositories: 1" in result.output
    assert "Python: 1" in result.output
    assert "Missing commit stats: 1" in result.output
    assert "testuser/testrepo: first_commit, unique_committers" in result.output


def test_stats_skips_repos_with_no_commits(cli_env, sample_repo):
    """An empty repo has no first commit or contributors; that is not a gap."""
    db_path = cli_env / "data" / "repos.db"
    db_path.parent.mkdir()
    init_db(db_path)
    with get_connection(db_path) as conn:
        upsert_repository(conn, {**sample_repo, "commit_count": 0})
        upsert_repository(
            conn,
            {
                **sample_repo,
                "url": "https://github.com/testuser/filled",
                "name": "filled",
            },
        )
        update_commit_stats(
            conn, "https://github.com/testuser/filled", "2024-01-01T00:00:00Z", 0
        )
        conn.commit()
    result = CliRunner().invoke(app, ["stats"])
    assert result.exit_code == 0, result.output
    assert "Missing commit stats: 1" in result.output
    assert "testuser/filled: unique_committers" in result.output
    assert "testuser/testrepo" not in result.output


class _LanguagesClient:
    """A client that answers the languages call and records the repos asked for."""

    def __init__(self):
        self.calls: list[str] = []

    def get_repo(self, full_name, *, lazy=False):
        return full_name

    def get_languages(self, repo):
        self.calls.append(repo)
        return {"HTML": 300, "Python": 1200}


def test_fetch_languages_fills_stored_repos(cli_env, sample_repo, monkeypatch):
    db_path = cli_env / "data" / "repos.db"
    db_path.parent.mkdir()
    init_db(db_path)
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()
    client = _LanguagesClient()
    monkeypatch.setattr("repohub.fetch.GitHubClient", lambda: client)

    result = CliRunner().invoke(app, ["fetch", "languages", "--quiet"])

    assert result.exit_code == 0, result.output
    assert result.output == "Stored languages for 1 repos.\n"
    assert client.calls == ["testuser/testrepo"]
    with get_connection(db_path) as conn:
        stored = conn.execute("SELECT languages FROM repositories").fetchone()[0]
    assert stored == '{"Python": 1200, "HTML": 300}'


def test_update_skip_languages_reaches_the_fetch(cli_env, monkeypatch):
    seen: list[object] = []

    def fake_fetch_repos(config, verbose, **options):
        seen.append(options["skip_languages"])
        return {"total": 0, "changed": 0, "unchanged": 0, "failed": 0, "removed": 0}

    monkeypatch.setattr("repohub.cli.fetch_repos", fake_fetch_repos)

    assert CliRunner().invoke(app, ["update"]).exit_code == 0
    assert CliRunner().invoke(app, ["update", "--skip-languages"]).exit_code == 0
    assert seen == [False, True]


def test_update_repo_passes_each_skip_flag_to_the_fetch(cli_env, monkeypatch):
    seen: list[tuple[object, ...]] = []

    def fake_fetch_single_repo(config, full_name, verbose, *skips):
        seen.append((full_name, *skips))
        return {"errors": []}

    monkeypatch.setattr("repohub.cli.fetch_single_repo", fake_fetch_single_repo)

    for flag in ("--skip-stats", "--skip-readmes", "--skip-languages"):
        result = CliRunner().invoke(app, ["update", "--repo", "mine", flag])
        assert result.exit_code == 0, result.output

    assert seen == [
        ("testuser/mine", True, False, False),
        ("testuser/mine", False, True, False),
        ("testuser/mine", False, False, True),
    ]


@pytest.mark.parametrize("flag", ["--version", "-v"])
def test_version_flag_prints_installed_version(flag):
    result = CliRunner().invoke(app, [flag])

    assert result.exit_code == 0
    assert result.output == f"repohub {__version__}\n"
    assert __version__ not in ("0+unknown", "")


def test_version_flag_is_eager(tmp_path):
    """It answers before --data-dir is applied or a command is named."""
    missing = tmp_path / "nowhere"
    result = CliRunner().invoke(app, ["--data-dir", str(missing), "--version"])

    assert result.exit_code == 0, result.output
    assert result.output == f"repohub {__version__}\n"
    assert not missing.exists()


def test_version_matches_pyproject():
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))

    assert __version__ == declared["project"]["version"]


def test_version_flag_colors_name_and_number_on_a_terminal():
    result = CliRunner().invoke(app, ["--version"], color=True)

    assert result.output == (
        f"\x1b[38;2;235;213;165mrepohub\x1b[0m "
        f"\x1b[38;2;200;176;245m{__version__}\x1b[0m\n"
    )


def test_topics_export_leaves_out_repos_the_account_does_not_own(cli_env, sample_repo):
    """A row is addressed by bare name, which import reads as the account's repo."""
    db_path = cli_env / "data" / "repos.db"
    init_db(db_path)
    theirs = {
        **sample_repo,
        "url": "https://github.com/someorg/theirs",
        "name": "theirs",
        "owner": "someorg",
        "affiliation": "organization_member",
    }
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        upsert_repository(conn, theirs)
        conn.commit()

    assert CliRunner().invoke(app, ["topics", "export"]).exit_code == 0

    lines = (cli_env / "data" / "topics.csv").read_text().splitlines()
    assert lines == ["name,topics", "testrepo,testing;python"]


def test_topics_import_points_at_a_plain_update(cli_env, monkeypatch):
    fake_gh(cli_env, monkeypatch, "")
    csv_file = cli_env / "topics.csv"
    csv_file.write_text("name,topics\ntestrepo,a\n")
    result = CliRunner().invoke(app, ["topics", "import", str(csv_file)])
    assert "Run 'repohub update' to" in result.output
    assert "--force" not in result.output


def test_update_repo_has_no_short_form(cli_env):
    """-r is the repos directory on the commands that take one, and only that."""
    result = CliRunner().invoke(app, ["update", "-r", "mine"])
    assert result.exit_code == 2
