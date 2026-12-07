"""Tests for the text dump and the rebuild from it."""

import pytest

from repohub.db import (
    get_connection,
    init_db,
    update_languages,
    upsert_branch,
    upsert_commit,
    upsert_readme,
    upsert_repository,
)
from repohub.dump import LoadError, dump_path, load_dump, write_dump

OWNED = "https://github.com/testuser/owned"
OTHER = "https://github.com/someone/other"


def _commit(repo_url: str, sha: str) -> dict[str, str]:
    return {
        "repo_url": repo_url,
        "sha": sha,
        "branch": "main",
        "author_name": "Jane Doe",
        "author_email": "jane@example.com",
        "committed_at": "2024-01-01T00:00:00+00:00",
        "message": "first line",
    }


def _set_fetched(db_path, url: str, stamp: str) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            "UPDATE repositories SET fetched_at = ? WHERE url = ?", (stamp, url)
        )
        conn.commit()


def _count(db_path, table: str) -> int:
    with get_connection(db_path) as conn:
        return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _languages(db_path) -> dict[str, str | None]:
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT url, languages FROM repositories").fetchall()
    return {row["url"]: row["languages"] for row in rows}


@pytest.fixture
def db_path(tmp_path, sample_repo):
    """A database with an owned repo and an affiliated one."""
    path = tmp_path / "src" / "repos.db"
    init_db(path)
    with get_connection(path) as conn:
        upsert_repository(conn, {**sample_repo, "url": OWNED, "affiliation": "owner"})
        upsert_repository(
            conn, {**sample_repo, "url": OTHER, "affiliation": "collaborator"}
        )
        upsert_readme(conn, OWNED, "# Title\n\nIt's a 'quoted' README.\r\nÅngström\n")
        update_languages(conn, OWNED, {"HTML": 30, "Python": 1200, "C++": 30})
        upsert_branch(
            conn,
            {
                "repo_url": OWNED,
                "name": "main",
                "is_default": 1,
                "last_commit_sha": "abc",
                "commit_count": 1,
            },
        )
        upsert_commit(conn, _commit(OWNED, "abc"))
        conn.commit()
    _set_fetched(path, OWNED, "2026-01-01T00:00:00+00:00")
    _set_fetched(path, OTHER, "2026-01-01T00:00:00+00:00")
    return path


def _copy_dump(db_path, tmp_path):
    """The source's dump, placed in an empty data directory; returns its db path."""
    target = tmp_path / "dst" / "repos.db"
    target.parent.mkdir(exist_ok=True)
    dump_path(target).write_bytes(write_dump(db_path).read_bytes())
    return target


def test_dump_is_deterministic(db_path):
    first = write_dump(db_path).read_bytes()
    assert write_dump(db_path).read_bytes() == first


def test_dump_carries_owned_commits_only(db_path):
    """Commits of other repos stay out, even before a scan has deleted them."""
    with get_connection(db_path) as conn:
        upsert_commit(
            conn, {**_commit(OTHER, "def"), "author_email": "other@example.com"}
        )
        conn.commit()
    text = write_dump(db_path).read_text(encoding="utf-8")
    assert "jane@example.com" in text
    assert "other@example.com" not in text


def test_dump_ignores_row_order(db_path, tmp_path, sample_repo):
    """Rows inserted in another order, as on another host, dump the same."""
    other = tmp_path / "other" / "repos.db"
    init_db(other)
    with get_connection(other) as conn:
        upsert_repository(
            conn, {**sample_repo, "url": OTHER, "affiliation": "collaborator"}
        )
        upsert_repository(conn, {**sample_repo, "url": OWNED, "affiliation": "owner"})
        # The same sizes, in another order than the fixture gave them.
        update_languages(conn, OWNED, {"C++": 30, "Python": 1200, "HTML": 30})
        conn.commit()
    with get_connection(db_path) as conn:
        conn.execute("DELETE FROM readmes")
        conn.execute("DELETE FROM branches")
        conn.execute("DELETE FROM commits")
        conn.commit()
    _set_fetched(other, OWNED, "2026-01-01T00:00:00+00:00")
    _set_fetched(other, OTHER, "2026-01-01T00:00:00+00:00")
    assert write_dump(other).read_bytes() == write_dump(db_path).read_bytes()


def test_round_trip(db_path, tmp_path):
    target = _copy_dump(db_path, tmp_path)
    assert load_dump(target) == "rebuilt from the dump"

    for table in ("repositories", "readmes", "branches"):
        assert _count(target, table) == _count(db_path, table)
    assert _count(target, "commits") == 1
    with get_connection(target) as conn:
        content = conn.execute("SELECT content FROM readmes").fetchone()[0]
    assert content == "# Title\n\nIt's a 'quoted' README.\r\nÅngström\n"
    assert _languages(target) == _languages(db_path)
    assert _languages(target) == {
        OWNED: '{"Python": 1200, "C++": 30, "HTML": 30}',
        OTHER: None,
    }
    assert write_dump(target).read_bytes() == write_dump(db_path).read_bytes()


def test_load_twice_does_nothing(db_path, tmp_path):
    target = _copy_dump(db_path, tmp_path)
    load_dump(target)
    before = target.stat().st_mtime_ns
    assert load_dump(target) == "already matches the dump"
    assert target.stat().st_mtime_ns == before


def test_load_keeps_a_newer_refresh(db_path, tmp_path, sample_repo):
    target = _copy_dump(db_path, tmp_path)
    init_db(target)
    with get_connection(target) as conn:
        upsert_repository(conn, {**sample_repo, "url": OWNED, "affiliation": "owner"})
        conn.commit()
    _set_fetched(target, OWNED, "2026-06-01T00:00:00+00:00")

    outcome = load_dump(target)
    assert outcome.startswith("kept:")
    assert _count(target, "repositories") == 1
    assert not list(target.parent.glob(".*tmp"))

    assert load_dump(target, dump_only=True) == "rebuilt from the dump"
    assert _count(target, "repositories") == 2


def test_load_replaces_an_older_database(db_path, tmp_path, sample_repo):
    target = _copy_dump(db_path, tmp_path)
    init_db(target)
    with get_connection(target) as conn:
        upsert_repository(conn, {**sample_repo, "url": OWNED, "affiliation": "owner"})
        conn.commit()
    _set_fetched(target, OWNED, "2025-01-01T00:00:00+00:00")
    assert load_dump(target) == "rebuilt from the dump"
    assert _count(target, "repositories") == 2


def _shas(db_path) -> list[str]:
    with get_connection(db_path) as conn:
        return [r[0] for r in conn.execute("SELECT sha FROM commits ORDER BY sha")]


def _local_with_commits(target, sample_repo, stamp: str, *shas: str) -> None:
    """A local database with the owned repo, an unowned one, and commits of each."""
    init_db(target)
    with get_connection(target) as conn:
        upsert_repository(conn, {**sample_repo, "url": OWNED, "affiliation": "owner"})
        upsert_repository(
            conn, {**sample_repo, "url": OTHER, "affiliation": "collaborator"}
        )
        for sha in shas:
            upsert_commit(conn, _commit(OWNED, sha))
        upsert_commit(conn, _commit(OTHER, "unowned"))
        conn.commit()
        conn.execute("UPDATE repositories SET fetched_at = ?", (stamp,))
        conn.commit()


def test_load_takes_commits_from_the_dump(db_path, tmp_path, sample_repo):
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(target, sample_repo, "2025-01-01T00:00:00+00:00")

    assert load_dump(target) == "rebuilt from the dump"
    assert _shas(target) == ["abc"]


def test_rebuild_keeps_local_commits_the_dump_lacks(db_path, tmp_path, sample_repo):
    """A dump with fewer commits than the database leaves the database's commits."""
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(
        target, sample_repo, "2025-01-01T00:00:00+00:00", "abc", "local-1", "local-2"
    )

    assert load_dump(target) == "rebuilt from the dump; kept 2 local commits"
    assert _shas(target) == ["abc", "local-1", "local-2"]
    assert write_dump(target).read_text().count("INSERT INTO commits") == 3


def test_kept_database_takes_the_dump_commits(db_path, tmp_path, sample_repo):
    """A database kept for its newer fetch still takes the commits the dump holds."""
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(target, sample_repo, "2026-06-01T00:00:00+00:00", "local-1")

    outcome = load_dump(target)
    assert outcome.startswith("kept:")
    assert "; took 1 commits from it" in outcome
    assert _shas(target) == ["abc", "local-1", "unowned"]
    assert load_dump(target).endswith("after the dump")


def test_union_leaves_out_unowned_and_dropped_repos(db_path, tmp_path, sample_repo):
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(target, sample_repo, "2025-01-01T00:00:00+00:00", "local-1")
    dropped = "https://github.com/testuser/dropped"
    with get_connection(target) as conn:
        upsert_repository(conn, {**sample_repo, "url": dropped, "affiliation": "owner"})
        upsert_commit(conn, _commit(dropped, "gone"))
        conn.execute("UPDATE repositories SET fetched_at = '2025-01-01T00:00:00+00:00'")
        conn.commit()

    assert load_dump(target) == "rebuilt from the dump; kept 1 local commits"
    assert _shas(target) == ["abc", "local-1"]


def test_dump_only_takes_commits_from_the_dump_alone(db_path, tmp_path, sample_repo):
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(target, sample_repo, "2026-06-01T00:00:00+00:00", "local-1")

    assert load_dump(target, dump_only=True) == "rebuilt from the dump"
    assert _shas(target) == ["abc"]


OWNED_LANGUAGES = '{"Python": 1200, "C++": 30, "HTML": 30}'
"""The breakdown the fixture's owned repo holds."""


def _clear_languages(db_path) -> None:
    with get_connection(db_path) as conn:
        conn.execute("UPDATE repositories SET languages = NULL")
        conn.commit()


def test_rebuild_keeps_local_languages_the_dump_lacks(db_path, tmp_path):
    """A backfilled database has no newer fetch, so it is rebuilt; it keeps them."""
    target = _copy_dump(db_path, tmp_path)
    load_dump(target)
    _clear_languages(db_path)  # a host that has not backfilled writes the next dump
    _set_fetched(db_path, OTHER, "2026-02-01T00:00:00+00:00")
    _copy_dump(db_path, tmp_path)

    outcome = load_dump(target)

    assert outcome == "rebuilt from the dump; kept the local languages of 1 repos"
    assert _languages(target) == {OWNED: OWNED_LANGUAGES, OTHER: None}
    with get_connection(target) as conn:
        newest = conn.execute("SELECT max(fetched_at) FROM repositories").fetchone()[0]
    assert newest == "2026-02-01T00:00:00+00:00"


def test_rebuild_takes_the_dump_languages_over_local_ones(db_path, tmp_path):
    """Where both sides hold a breakdown, the rebuilt database has the dump's."""
    target = _copy_dump(db_path, tmp_path)
    load_dump(target)
    with get_connection(target) as conn:
        update_languages(conn, OWNED, {"Rust": 9})
        conn.commit()
    _set_fetched(db_path, OTHER, "2026-02-01T00:00:00+00:00")
    _copy_dump(db_path, tmp_path)

    assert load_dump(target) == "rebuilt from the dump"
    assert _languages(target)[OWNED] == OWNED_LANGUAGES


def test_kept_database_takes_the_dump_languages_it_lacks(db_path, tmp_path):
    target = _copy_dump(db_path, tmp_path)
    load_dump(target)
    with get_connection(target) as conn:
        conn.execute("DELETE FROM commits")  # nothing but languages left to take
        conn.commit()
    _clear_languages(target)
    with get_connection(target) as conn:
        update_languages(conn, OTHER, {"Rust": 9})
        conn.commit()
    _set_fetched(target, OWNED, "2026-06-01T00:00:00+00:00")
    with get_connection(db_path) as conn:
        upsert_commit(conn, _commit(OWNED, "abc"))
        update_languages(conn, OTHER, {"Go": 4})
        conn.commit()
    _copy_dump(db_path, tmp_path)

    outcome = load_dump(target)

    assert outcome.startswith("kept:")
    assert outcome.endswith(
        "; took 1 commits from it; took the languages of 1 repos from it"
    )
    assert _languages(target) == {OWNED: OWNED_LANGUAGES, OTHER: '{"Rust": 9}'}
    assert load_dump(target).endswith("after the dump")


def test_dump_only_takes_languages_from_the_dump_alone(db_path, tmp_path):
    target = _copy_dump(db_path, tmp_path)
    load_dump(target)
    _clear_languages(db_path)
    _copy_dump(db_path, tmp_path)

    assert load_dump(target, dump_only=True) == "rebuilt from the dump"
    assert _languages(target) == {OWNED: None, OTHER: None}


def test_load_of_the_dump_just_written_does_nothing(db_path):
    """A dump records its hash in the database, as a load does."""
    write_dump(db_path)

    assert load_dump(db_path) == "already matches the dump"


def _branch(repo_url: str, name: str) -> dict[str, object]:
    return {
        "repo_url": repo_url,
        "name": name,
        "is_default": 0,
        "last_commit_sha": "abc",
        "commit_count": 1,
    }


def _branches(db_path) -> list[tuple[str, str]]:
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT repo_url, name FROM branches ORDER BY 1, 2")
        return [(row[0], row[1]) for row in rows]


def test_kept_database_takes_the_dump_branches_of_repos_it_has_none_for(
    db_path, tmp_path, sample_repo
):
    """A repo cloned only on the other host keeps the branches that host scanned."""
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(target, sample_repo, "2026-06-01T00:00:00+00:00")
    with get_connection(target) as conn:
        upsert_branch(conn, _branch(OTHER, "local-only"))
        conn.commit()

    assert "took 1 branches from it" in load_dump(target)
    assert _branches(target) == [(OTHER, "local-only"), (OWNED, "main")]


def test_rebuild_keeps_local_branches_of_repos_the_dump_has_none_for(
    db_path, tmp_path, sample_repo
):
    """Branches are filled in per repo, never mixed between two clones' lists."""
    target = _copy_dump(db_path, tmp_path)
    _local_with_commits(target, sample_repo, "2025-01-01T00:00:00+00:00")
    with get_connection(target) as conn:
        upsert_branch(conn, _branch(OTHER, "local-only"))
        upsert_branch(conn, _branch(OWNED, "stale"))
        conn.commit()

    assert load_dump(target) == "rebuilt from the dump; kept 1 local branches"
    assert _branches(target) == [(OTHER, "local-only"), (OWNED, "main")]


def test_dump_leaves_out_rows_of_repos_the_catalog_no_longer_lists(db_path):
    """A row left behind by a removed repo never reaches the dump."""
    gone = "https://github.com/testuser/gone"
    with get_connection(db_path) as conn:
        upsert_readme(conn, gone, "# Gone")
        upsert_branch(conn, _branch(gone, "main"))
        upsert_commit(conn, _commit(gone, "def"))
        conn.commit()

    assert "testuser/gone" not in write_dump(db_path).read_text()


def test_rebuild_keeps_the_file_another_process_has_open(db_path, tmp_path):
    """A process that opened the database before a load still writes to it after.

    Renaming a new file over the old one would leave that process writing to
    the file renamed away, where no later reader looks.
    """
    target = _copy_dump(db_path, tmp_path)
    init_db(target)
    with get_connection(target) as other:
        other.execute("SELECT count(*) FROM repositories").fetchone()

        assert load_dump(target) == "rebuilt from the dump"

        other.execute(
            "UPDATE repositories SET description = 'written after the load'"
            " WHERE url = ?",
            (OWNED,),
        )
        other.commit()

    with get_connection(target) as conn:
        row = conn.execute(
            "SELECT description FROM repositories WHERE url = ?", (OWNED,)
        ).fetchone()
    assert row["description"] == "written after the load"


def _fresh_target(tmp_path, dump: bytes):
    """An empty data directory holding ``dump`` as its repos.sql."""
    target = tmp_path / "dst" / "repos.db"
    target.parent.mkdir()
    dump_path(target).write_bytes(dump)
    return target


@pytest.mark.parametrize(
    ("spoil", "reason"),
    [
        (lambda dump: dump[: dump.rindex(b"COMMIT;")], "no final COMMIT"),
        (lambda dump: dump[: len(dump) // 2].rsplit(b"\n", 1)[0] + b"\nINS", "INS"),
        (lambda dump: dump.replace(b"INSERT INTO", b"INSERT IN", 1), "syntax"),
        (lambda dump: dump + b"\xe9", "UTF-8"),
    ],
)
def test_load_of_a_bad_dump_names_the_file(db_path, tmp_path, spoil, reason):
    target = _fresh_target(tmp_path, spoil(write_dump(db_path).read_bytes()))

    with pytest.raises(LoadError, match=reason) as error:
        load_dump(target)

    assert str(dump_path(target)) in str(error.value)
    assert not target.exists()


def test_load_over_a_file_that_is_not_a_database_names_it(db_path, tmp_path):
    target = _fresh_target(tmp_path, write_dump(db_path).read_bytes())
    target.write_bytes(b"not a database at all, just text" * 10)

    with pytest.raises(LoadError) as error:
        load_dump(target)

    assert str(target) in str(error.value)
    assert target.read_bytes().startswith(b"not a database")


def test_load_command_reports_a_bad_dump_without_a_traceback(
    db_path, tmp_path, monkeypatch, capsys
):
    from repohub.cli import main

    target = _fresh_target(tmp_path, b"BEGIN TRANSACTION;\nnot sql;\nCOMMIT;\n")
    monkeypatch.setattr(
        "sys.argv", ["repohub", "--data-dir", str(target.parent), "load"]
    )

    with pytest.raises(SystemExit) as stopped:
        main()

    assert stopped.value.code == 1
    assert str(dump_path(target)) in capsys.readouterr().err


@pytest.mark.parametrize("dump", [b"", b"-- nothing here\n"])
def test_load_of_a_dump_with_no_catalog_is_refused(db_path, tmp_path, dump):
    """An empty file would otherwise rebuild the database with no repos in it."""
    dump_path(db_path).write_bytes(dump)

    with pytest.raises(LoadError, match="no catalog") as error:
        load_dump(db_path)

    assert str(dump_path(db_path)) in str(error.value)
    assert _count(db_path, "repositories") == 2


def test_failed_load_leaves_no_database_where_there_was_none(
    db_path, tmp_path, monkeypatch
):
    import sqlite3

    import repohub.dump as module

    def fail(source, target):
        with get_connection(target):
            raise sqlite3.OperationalError("disk I/O error")

    target = _fresh_target(tmp_path, write_dump(db_path).read_bytes())
    monkeypatch.setattr(module, "_copy_database", fail)

    with pytest.raises(LoadError, match="disk I/O error"):
        load_dump(target)

    assert not target.exists()
    assert [p.name for p in target.parent.iterdir()] == ["repos.sql"]
