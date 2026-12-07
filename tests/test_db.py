"""Tests for database operations."""

import sqlite3
from typing import Any

import pytest

from repohub.db import (
    delete_missing_repos,
    get_all_repositories,
    get_connection,
    init_db,
    serialize_languages,
    update_commit_stats,
    update_languages,
    upsert_branch,
    upsert_commit,
    upsert_readme,
    upsert_repository,
)


@pytest.fixture
def db_path(tmp_path):
    """Create a temporary database."""
    path = tmp_path / "test.db"
    init_db(path)
    return path


def get_repository_by_url(conn, url):
    """The stored row for one repository, or None."""
    return conn.execute("SELECT * FROM repositories WHERE url = ?", (url,)).fetchone()


def test_init_db_creates_tables(db_path):
    """Database initialization creates required tables."""
    with get_connection(db_path) as conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        table_names = [t[0] for t in tables]
        assert "repositories" in table_names
        assert "readmes" in table_names


def test_upsert_repository_insert(db_path, sample_repo):
    """Inserting a new repository works."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

        repo = get_repository_by_url(conn, sample_repo["url"])
        assert repo is not None
        assert repo["name"] == "testrepo"
        assert repo["language"] == "Python"
        assert repo["stargazers_count"] == 10


def test_upsert_repository_update(db_path, sample_repo):
    """Updating an existing repository works."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

        # Update the repo
        sample_repo["stargazers_count"] = 20
        sample_repo["description"] = "Updated description"
        upsert_repository(conn, sample_repo)
        conn.commit()

        repo = get_repository_by_url(conn, sample_repo["url"])
        assert repo is not None
        assert repo["stargazers_count"] == 20
        assert repo["description"] == "Updated description"


def test_get_all_repositories(db_path, sample_repo):
    """Getting all repositories returns correct list."""
    with get_connection(db_path) as conn:
        # Insert two repos
        upsert_repository(conn, sample_repo)

        repo2 = sample_repo.copy()
        repo2["url"] = "https://github.com/testuser/another"
        repo2["name"] = "another"
        upsert_repository(conn, repo2)
        conn.commit()

        repos = get_all_repositories(conn)
        assert len(repos) == 2
        names = [r["name"] for r in repos]
        assert "another" in names
        assert "testrepo" in names


def test_delete_missing_repos(db_path, sample_repo):
    """Deleting repos not in current list works."""
    with get_connection(db_path) as conn:
        # Insert three repos
        upsert_repository(conn, sample_repo)

        repo2 = sample_repo.copy()
        repo2["url"] = "https://github.com/testuser/keep"
        repo2["name"] = "keep"
        upsert_repository(conn, repo2)

        repo3 = sample_repo.copy()
        repo3["url"] = "https://github.com/testuser/delete"
        repo3["name"] = "delete"
        upsert_repository(conn, repo3)
        conn.commit()

        # Delete repos not in list
        current_urls = [sample_repo["url"], repo2["url"]]
        deleted = delete_missing_repos(conn, current_urls)
        conn.commit()

        assert deleted == 1
        repos = get_all_repositories(conn)
        assert len(repos) == 2
        names = [r["name"] for r in repos]
        assert "delete" not in names


def test_delete_missing_repos_empty_list(db_path, sample_repo):
    """Empty URL list doesn't delete anything."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

        deleted = delete_missing_repos(conn, [])
        assert deleted == 0

        repos = get_all_repositories(conn)
        assert len(repos) == 1


def test_upsert_readme(db_path, sample_repo):
    """Inserting and updating README works."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        upsert_readme(conn, sample_repo["url"], "# Test README")
        conn.commit()

        readme = conn.execute(
            "SELECT content FROM readmes WHERE repo_url = ?", (sample_repo["url"],)
        ).fetchone()
        assert readme["content"] == "# Test README"

        # Update readme
        upsert_readme(conn, sample_repo["url"], "# Updated README")
        conn.commit()

        readme = conn.execute(
            "SELECT content FROM readmes WHERE repo_url = ?", (sample_repo["url"],)
        ).fetchone()
        assert readme["content"] == "# Updated README"


def test_update_commit_stats(db_path, sample_repo):
    """Updating commit statistics works."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

        update_commit_stats(conn, sample_repo["url"], "2020-01-01T00:00:00Z", 5)
        conn.commit()

        repo = get_repository_by_url(conn, sample_repo["url"])
        assert repo is not None
        assert repo["first_commit"] == "2020-01-01T00:00:00Z"
        assert repo["unique_committers"] == 5
        # Stats alone are not a full fetch, so the stamp stays.
        assert repo["fetched_at"] == sample_repo["fetched_at"]


def test_upsert_repository_light_preserves_full_fetch_columns(db_path, sample_repo):
    """The light upsert updates listing fields and leaves the expensive ones alone."""
    from repohub.db import upsert_repository_light

    with get_connection(db_path) as conn:
        upsert_repository(conn, {**sample_repo, "affiliation": "owner"})
        update_commit_stats(conn, sample_repo["url"], "2020-01-01T00:00:00", 4)
        before = get_repository_by_url(conn, sample_repo["url"])
        assert before is not None

        light = {**sample_repo, "stargazers_count": 99, "fetched_at": "2099-01-01"}
        del light["commit_count"]
        del light["last_commit"]
        upsert_repository_light(conn, light)
        after = get_repository_by_url(conn, sample_repo["url"])

    assert after is not None
    assert after["stargazers_count"] == 99
    assert after["commit_count"] == before["commit_count"]
    assert after["last_commit"] == before["last_commit"]
    assert after["first_commit"] == "2020-01-01T00:00:00"
    assert after["unique_committers"] == 4
    assert after["fetched_at"] == before["fetched_at"]


def test_upsert_repository_light_inserts_new_row(db_path, sample_repo):
    from repohub.db import upsert_repository_light

    light = {**sample_repo, "affiliation": "collaborator"}
    del light["commit_count"]
    del light["last_commit"]
    with get_connection(db_path) as conn:
        upsert_repository_light(conn, light)
        row = get_repository_by_url(conn, sample_repo["url"])
    assert row is not None
    assert row["affiliation"] == "collaborator"
    assert row["commit_count"] == 0
    assert row["fetched_at"] == sample_repo["fetched_at"]


def test_delete_missing_repos_scoped_to_affiliations(db_path, sample_repo):
    """Scoped deletion leaves rows outside the listed affiliations alone."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, {**sample_repo, "affiliation": "owner"})
        theirs = {
            **sample_repo,
            "url": "https://github.com/org/theirs",
            "name": "theirs",
            "owner": "org",
            "affiliation": "organization_member",
        }
        upsert_repository(conn, theirs)
        unstated = {
            **sample_repo,
            "url": "https://github.com/testuser/unstated",
            "name": "unstated",
        }
        upsert_repository(conn, unstated)  # no affiliation given: stored as owner
        conn.commit()

        # An owner-only run that saw neither owned row: deletes both owned rows
        # and keeps the organization row.
        deleted = delete_missing_repos(conn, ["https://github.com/x/none"], ["owner"])
        names = [r["name"] for r in get_all_repositories(conn)]

    assert deleted == 2
    assert names == ["theirs"]


def test_delete_missing_repos_empty_affiliations(db_path, sample_repo):
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        assert delete_missing_repos(conn, ["https://github.com/x/none"], []) == 0


def test_serialize_languages_orders_by_bytes_then_name():
    """The text does not depend on the order the sizes arrived in."""
    expected = '{"Python": 1200, "CSS": 300, "HTML": 300, "C++": 5}'

    assert (
        serialize_languages({"HTML": 300, "C++": 5, "Python": 1200, "CSS": 300})
        == expected
    )
    assert (
        serialize_languages({"CSS": 300, "Python": 1200, "C++": 5, "HTML": 300})
        == expected
    )


def test_languages_tell_unfetched_from_empty(db_path, sample_repo):
    """NULL until fetched; `{}` once fetched with no code found."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        row = get_repository_by_url(conn, sample_repo["url"])
        assert row is not None
        assert row["languages"] is None

        update_languages(conn, sample_repo["url"], {})
        row = get_repository_by_url(conn, sample_repo["url"])
        assert row is not None
        assert row["languages"] == "{}"


def test_upserts_leave_languages_alone(db_path, sample_repo):
    """Neither the light nor the full upsert clears a stored breakdown."""
    from repohub.db import upsert_repository_light

    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        update_languages(conn, sample_repo["url"], {"Python": 10})

        upsert_repository(conn, {**sample_repo, "stargazers_count": 11})
        light = {**sample_repo, "stargazers_count": 12}
        del light["commit_count"]
        del light["last_commit"]
        upsert_repository_light(conn, light)
        row = get_repository_by_url(conn, sample_repo["url"])

    assert row is not None
    assert row["stargazers_count"] == 12
    assert row["languages"] == '{"Python": 10}'


def test_delete_missing_repos_takes_the_rows_that_hang_off_a_repo(db_path, sample_repo):
    """A deleted repo's README, commits, and branches go with it; others stay."""
    kept = {**sample_repo, "url": "https://github.com/testuser/keep", "name": "keep"}
    with get_connection(db_path) as conn:
        for repo in (sample_repo, kept):
            upsert_repository(conn, repo)
            upsert_readme(conn, repo["url"], "# Title")
            upsert_commit(
                conn,
                {
                    "repo_url": repo["url"],
                    "sha": "abc",
                    "branch": "main",
                    "author_name": "Jane Doe",
                    "author_email": "jane@example.com",
                    "committed_at": "2024-01-01T00:00:00+00:00",
                    "message": "first",
                },
            )
            upsert_branch(
                conn,
                {
                    "repo_url": repo["url"],
                    "name": "main",
                    "is_default": 1,
                    "last_commit_sha": "abc",
                    "commit_count": 1,
                },
            )
        assert delete_missing_repos(conn, [kept["url"]]) == 1
        conn.commit()

        for table in ("readmes", "commits", "branches"):
            urls = [r[0] for r in conn.execute(f"SELECT repo_url FROM {table}")]
            assert urls == [kept["url"]], table


def test_delete_missing_repos_public_only_keeps_private_rows(db_path, sample_repo):
    """A listing that could not see private repos never deletes one."""
    private = {
        **sample_repo,
        "url": "https://github.com/testuser/private",
        "name": "private",
        "is_private": 1,
    }
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        upsert_repository(conn, private)
        deleted = delete_missing_repos(
            conn, ["https://github.com/x/none"], ["owner"], public_only=True
        )
        names = [r["name"] for r in get_all_repositories(conn)]

    assert deleted == 1
    assert names == ["private"]


def test_delete_missing_repos_scoped_to_an_owner(db_path, sample_repo):
    """With ``owner``, only that account's rows are candidates, in any case."""
    theirs = {
        **sample_repo,
        "url": "https://github.com/Someone/gone",
        "name": "gone",
        "owner": "Someone",
    }
    kept = {**theirs, "url": "https://github.com/Someone/kept", "name": "kept"}
    with get_connection(db_path) as conn:
        for repo in (sample_repo, theirs, kept):
            upsert_repository(conn, repo)

        deleted = delete_missing_repos(conn, [kept["url"]], owner="someone")

        assert deleted == 1
        assert [r["name"] for r in get_all_repositories(conn)] == ["kept", "testrepo"]


def test_affiliation_defaults_to_owner_and_is_never_null(db_path, sample_repo):
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        assert get_repository_by_url(conn, sample_repo["url"])["affiliation"] == "owner"
        with pytest.raises(sqlite3.IntegrityError):
            upsert_repository(conn, {**sample_repo, "affiliation": None})


def test_init_db_creates_commit_tables(db_path):
    """Database initialization creates commits and branches tables."""
    with get_connection(db_path) as conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        table_names = [t[0] for t in tables]
        assert "commits" in table_names
        assert "branches" in table_names


def test_upsert_commit(db_path, sample_repo):
    """Inserting and updating a commit works."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        upsert_commit(
            conn,
            {
                "repo_url": sample_repo["url"],
                "sha": "abc123",
                "branch": "main",
                "author_name": "Test User",
                "author_email": "test@example.com",
                "committed_at": "2024-01-01T00:00:00Z",
                "message": "initial commit",
            },
        )
        conn.commit()

        row = conn.execute(
            "SELECT * FROM commits WHERE sha = ?", ("abc123",)
        ).fetchone()
        assert row["author_name"] == "Test User"
        assert row["message"] == "initial commit"


def test_upsert_commit_update(db_path, sample_repo):
    """Upserting a commit with same sha updates it."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        commit: dict[str, Any] = {
            "repo_url": sample_repo["url"],
            "sha": "abc123",
            "branch": None,
            "author_name": "Test User",
            "author_email": "test@example.com",
            "committed_at": "2024-01-01T00:00:00Z",
            "message": "initial commit",
        }
        upsert_commit(conn, commit)
        commit["branch"] = "main"
        upsert_commit(conn, commit)
        conn.commit()

        count = conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0]
        assert count == 1
        row = conn.execute(
            "SELECT branch FROM commits WHERE sha = ?", ("abc123",)
        ).fetchone()
        assert row["branch"] == "main"


def test_upsert_branch(db_path, sample_repo):
    """Inserting and updating a branch works."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        upsert_branch(
            conn,
            {
                "repo_url": sample_repo["url"],
                "name": "main",
                "is_default": 1,
                "last_commit_sha": "abc123",
                "commit_count": 50,
            },
        )
        conn.commit()

        row = conn.execute(
            "SELECT * FROM branches WHERE name = ?", ("main",)
        ).fetchone()
        assert row["is_default"] == 1
        assert row["commit_count"] == 50


def test_nul_characters_are_stripped_from_stored_text(db_path, sample_repo):
    """SQLite's quote() stops at a NUL, so a dump would cut the text there."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        upsert_readme(conn, sample_repo["url"], "before\x00after")
        upsert_commit(
            conn,
            {
                "repo_url": sample_repo["url"],
                "sha": "abc123",
                "branch": "main",
                "author_name": "Jane\x00 Doe",
                "author_email": "jane\x00@example.com",
                "committed_at": "2024-06-01T00:00:00Z",
                "message": "first\x00 line",
            },
        )

        readme = conn.execute("SELECT quote(content) FROM readmes").fetchone()[0]
        commit = conn.execute(
            "SELECT author_name, author_email, message FROM commits"
        ).fetchone()

    assert readme == "'beforeafter'"
    assert tuple(commit) == ("Jane Doe", "jane@example.com", "first line")
