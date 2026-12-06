"""Tests for CSV export."""

import csv

import pytest

from repohub.config import Config
from repohub.db import get_connection, init_db, update_languages, upsert_repository
from repohub.export import CSV_COLUMNS, export_csv


@pytest.fixture
def config(tmp_path):
    """Create a test config with temp paths."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cfg = Config(github_user="testuser", data_dir=data_dir)
    init_db(cfg.db_path)
    return cfg


def make_repo(name, language="Python", stars=10):
    """Helper to create repo dict."""
    return {
        "url": f"https://github.com/testuser/{name}",
        "name": name,
        "owner": "testuser",
        "description": f"Description for {name}",
        "homepage_url": None,
        "language": language,
        "license_spdx": "MIT",
        "license_name": "MIT License",
        "topics": "test;example",
        "stargazers_count": stars,
        "fork_count": 2,
        "open_issues_count": 1,
        "subscribers_count": 5,
        "disk_usage_kb": 100,
        "is_fork": 0,
        "is_archived": 0,
        "is_private": 0,
        "is_template": 0,
        "parent_name_with_owner": None,
        "default_branch": "main",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "pushed_at": "2024-06-01T00:00:00Z",
        "commit_count": 50,
        "last_commit": "2024-06-01T00:00:00Z",
        "fetched_at": "2024-06-15T00:00:00Z",
    }


def test_export_csv_creates_file(config):
    """Export creates CSV file."""
    with get_connection(config.db_path) as conn:
        upsert_repository(conn, make_repo("testrepo"))
        conn.commit()

    output = export_csv(config)
    assert output.exists()


def test_export_csv_has_correct_headers(config):
    """Exported CSV has correct column headers."""
    with get_connection(config.db_path) as conn:
        upsert_repository(conn, make_repo("testrepo"))
        conn.commit()

    output = export_csv(config)
    with open(output, newline="") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == CSV_COLUMNS


def test_csv_columns_are_named_as_in_the_repositories_table(config):
    """Every CSV column carries the name of the table column it is read from."""
    with get_connection(config.db_path) as conn:
        held = {row[1] for row in conn.execute("PRAGMA table_info(repositories)")}

    assert set(CSV_COLUMNS) <= held


def test_export_csv_contains_data(config):
    """Exported CSV contains repository data."""
    with get_connection(config.db_path) as conn:
        upsert_repository(conn, make_repo("repo1", "Python", 100))
        upsert_repository(conn, make_repo("repo2", "JavaScript", 50))
        conn.commit()

    output = export_csv(config)
    with open(output, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    assert len(rows) == 2
    names = [r["name"] for r in rows]
    assert "repo1" in names
    assert "repo2" in names


def test_export_csv_custom_path(config, tmp_path):
    """Export to custom path works."""
    with get_connection(config.db_path) as conn:
        upsert_repository(conn, make_repo("testrepo"))
        conn.commit()

    custom_path = tmp_path / "custom" / "output.csv"
    output = export_csv(config, custom_path)
    assert output == custom_path
    assert custom_path.exists()


def test_export_csv_empty_db(config):
    """Export with empty database creates file with headers only."""
    output = export_csv(config)
    with open(output, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    assert len(rows) == 0


def test_export_csv_owner_only_by_default(config):
    """Affiliated repos are left out unless asked for, and the new columns are set."""
    theirs = make_repo("theirs")
    theirs.update(
        url="https://github.com/org/theirs",
        owner="org",
        affiliation="organization_member",
    )
    with get_connection(config.db_path) as conn:
        upsert_repository(conn, {**make_repo("mine"), "affiliation": "owner"})
        upsert_repository(conn, make_repo("unstated"))  # stored as owner
        upsert_repository(conn, theirs)
        conn.commit()

    with open(export_csv(config), newline="") as f:
        rows = {r["name"]: r for r in csv.DictReader(f)}
    assert sorted(rows) == ["mine", "unstated"]
    assert rows["mine"]["owner"] == "testuser"
    assert rows["unstated"]["affiliation"] == "owner"

    with open(export_csv(config, include_affiliated=True), newline="") as f:
        rows = {r["name"]: r for r in csv.DictReader(f)}
    assert sorted(rows) == ["mine", "theirs", "unstated"]
    assert rows["theirs"]["owner"] == "org"
    assert rows["theirs"]["affiliation"] == "organization_member"


def test_export_csv_writes_languages_last(config):
    """The breakdown is the database's JSON text, in the last column."""
    import json

    with get_connection(config.db_path) as conn:
        for name in ("mixed", "nocode", "unfetched"):
            upsert_repository(conn, make_repo(name))
        update_languages(
            conn, "https://github.com/testuser/mixed", {"HTML": 300, "Python": 1200}
        )
        update_languages(conn, "https://github.com/testuser/nocode", {})
        conn.commit()

    with open(export_csv(config), newline="") as f:
        reader = csv.DictReader(f)
        rows = {r["name"]: r for r in reader}
        assert reader.fieldnames is not None
        assert reader.fieldnames[-1] == "languages"

    assert rows["mixed"]["languages"] == '{"Python": 1200, "HTML": 300}'
    assert json.loads(rows["mixed"]["languages"]) == {"Python": 1200, "HTML": 300}
    assert rows["nocode"]["languages"] == "{}"
    assert rows["unfetched"]["languages"] == ""
