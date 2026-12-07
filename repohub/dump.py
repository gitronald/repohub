"""A deterministic text dump of the database, and the rebuild from it."""

import hashlib
import os
import sqlite3
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from functools import cache
from pathlib import Path

from .db import SCHEMA, get_connection, init_db, owned_repo_urls

DUMP_TABLES = {
    "repositories": "url",
    "readmes": "repo_url",
    "branches": "repo_url, name",
    "commits": "repo_url, sha",
}
"""The tables a dump carries, with the natural key that orders their rows.

Rows carry no row number: tables are keyed by these columns, so the same data
dumps to the same text on every host.
"""

IN_CATALOG = "WHERE repo_url IN (SELECT url FROM repositories)"
ROW_FILTERS = {
    "readmes": IN_CATALOG,
    "branches": IN_CATALOG,
    "commits": f"WHERE repo_url IN ({owned_repo_urls()})",
}
"""Rows a dump leaves out. A dump lands in git history, where a row cannot be removed
later, so commits of other people's repos stay out even if a database holds some,
and so does any row of a repo the catalog no longer lists.
"""


class LoadError(RuntimeError):
    """Raised when a load cannot read the dump or the database, naming the file."""


def dump_path(db_path: Path) -> Path:
    """Where the dump of a database lives: beside it, with a `.sql` suffix."""
    return db_path.with_suffix(".sql")


def _temp_beside(path: Path) -> Path:
    return path.with_name(f".{path.name}.{os.getpid()}.tmp")


@cache
def _table_layout(table: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A table's statements and row columns, as a freshly created database has them.

    Read from a new database rather than the one being dumped, so the dump's text
    depends on the schema alone, not on how the dumped database came to be.
    """
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        rows = conn.execute(
            """
            SELECT sql FROM sqlite_master
            WHERE tbl_name = ? AND sql IS NOT NULL
            ORDER BY type DESC, name
            """,
            (table,),
        ).fetchall()
        info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return tuple(f"{row['sql']};" for row in rows), tuple(
        column["name"] for column in info
    )


def _dump_lines(conn: sqlite3.Connection) -> Iterator[str]:
    """The dump's lines. The same data always renders to the same lines."""
    yield "BEGIN TRANSACTION;"
    for table, key in DUMP_TABLES.items():
        statements, columns = _table_layout(table)
        yield from statements
        names = ", ".join(columns)
        quoted = ", ".join(f"quote({column})" for column in columns)
        where = ROW_FILTERS.get(table, "")
        for row in conn.execute(f"SELECT {quoted} FROM {table} {where} ORDER BY {key}"):
            yield f"INSERT INTO {table}({names}) VALUES({', '.join(row)});"
    yield "COMMIT;"


def write_dump(db_path: Path) -> Path:
    """Write the dump beside the database, renamed into place when complete.

    The database records the dump's hash, as a load does, so a later load of the
    dump it wrote itself has nothing to do.
    """
    init_db(db_path)
    output = dump_path(db_path)
    temp = _temp_beside(output)
    digest = hashlib.sha256()
    try:
        with get_connection(db_path) as conn:
            with temp.open("wb") as stream:
                for line in _dump_lines(conn):
                    data = f"{line}\n".encode()
                    stream.write(data)
                    digest.update(data)
            os.replace(temp, output)
            _record_hash(conn, digest.hexdigest())
            conn.commit()
    finally:
        temp.unlink(missing_ok=True)
    return output


def _record_hash(conn: sqlite3.Connection, digest: str) -> None:
    """Record the dump a database matches: the one it was built from, or wrote."""
    conn.execute("CREATE TABLE IF NOT EXISTS load_state (dump_sha256 TEXT NOT NULL)")
    conn.execute("DELETE FROM load_state")
    conn.execute("INSERT INTO load_state VALUES (?)", (digest,))


def _recorded_hash(db_path: Path) -> str | None:
    """The hash of the dump a database last loaded or wrote, if any."""
    with get_connection(db_path) as conn:
        try:
            row = conn.execute("SELECT dump_sha256 FROM load_state").fetchone()
        except sqlite3.OperationalError:
            return None  # never loaded or dumped
    return row[0] if row else None


def _newest_fetch(conn: sqlite3.Connection, schema: str) -> datetime | None:
    stamp = conn.execute(
        f"SELECT max(fetched_at) FROM {schema}.repositories"
    ).fetchone()[0]
    return datetime.fromisoformat(stamp) if stamp else None


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA {schema}.table_info({table})")}


def _union_commits(conn: sqlite3.Connection, source: str, target: str) -> int:
    """Copy into ``target`` the commits ``source`` holds and ``target`` lacks.

    A commit row describes an immutable git object, so a row either side holds is
    kept, and where both hold one the target's row stays. Only owned repos in
    ``target``'s catalog take rows: a load never brings back other people's commits,
    or the commits of a repo the catalog has dropped. Returns the rows added.
    """
    columns = ", ".join(_table_layout("commits")[1])
    cursor = conn.execute(
        f"""
        INSERT OR IGNORE INTO {target}.commits ({columns})
        SELECT {columns} FROM {source}.commits
        WHERE repo_url IN ({owned_repo_urls(target)})
        """
    )
    return cursor.rowcount


def _fill_languages(conn: sqlite3.Connection, source: str, target: str) -> int:
    """Give ``target``'s repos with no language breakdown the one ``source`` holds.

    ``fetch languages`` leaves ``fetched_at`` alone, so the newer fetch does not
    say which side holds a breakdown. A row that has one keeps it, and one that
    has none takes the other side's. Returns the rows filled.
    """
    cursor = conn.execute(
        f"""
        UPDATE {target}.repositories AS mine
        SET languages = (
            SELECT theirs.languages FROM {source}.repositories AS theirs
            WHERE theirs.url = mine.url
        )
        WHERE mine.languages IS NULL
        AND EXISTS (
            SELECT 1 FROM {source}.repositories AS theirs
            WHERE theirs.url = mine.url AND theirs.languages IS NOT NULL
        )
        """
    )
    return cursor.rowcount


def _fill_branches(conn: sqlite3.Connection, source: str, target: str) -> int:
    """Give ``target``'s repos with no branch rows the ones ``source`` holds.

    Branches describe a clone, and a scan replaces the rows of each repo it
    scans. A repo cloned only on another host has none here, so it takes that
    host's. Returns the rows added.
    """
    columns = ", ".join(_table_layout("branches")[1])
    cursor = conn.execute(
        f"""
        INSERT INTO {target}.branches ({columns})
        SELECT {columns} FROM {source}.branches
        WHERE repo_url IN (SELECT url FROM {target}.repositories)
        AND repo_url NOT IN (SELECT repo_url FROM {target}.branches)
        """
    )
    return cursor.rowcount


@contextmanager
def _naming(path: Path, problem: str = "") -> Generator[None]:
    """Turn a SQLite error met while working on ``path`` into a ``LoadError``."""
    try:
        yield
    except sqlite3.Error as error:
        raise LoadError(f"{path}{problem}: {error}") from error


def _build_from_dump(temp: Path, sql_path: Path, data: bytes) -> None:
    """Build a database at ``temp`` from a dump's bytes, with any table it lacks.

    A dump is one transaction, so one cut short before its ``COMMIT`` would
    build an empty database without an error, and so would an empty file: both
    are refused instead.
    """
    try:
        script = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise LoadError(f"{sql_path} is not UTF-8 text: {error}") from error
    with _naming(temp), get_connection(temp) as conn:
        with _naming(sql_path, " is not a dump repohub can load"):
            conn.executescript(script)
        if conn.in_transaction:
            raise LoadError(f"{sql_path} is cut short: it has no final COMMIT")
        if not _columns(conn, "main", "repositories"):
            raise LoadError(f"{sql_path} holds no catalog: it is not a repohub dump")
    with _naming(temp):
        init_db(temp)


def _copy_database(source: Path, target: Path) -> None:
    """Replace ``target``'s contents with ``source``'s, through SQLite's backup.

    The copy takes SQLite's lock on ``target`` and waits for a writer to finish,
    and the file stays the one other processes have open. Renaming ``source``
    over it would not: a process that had it open would go on writing to the
    file renamed away. The copy is one transaction on ``target``, so one cut
    short is rolled back when the database is next opened.
    """
    with get_connection(source) as built, get_connection(target) as live:
        built.backup(live)


def _outcome(line: str, *notes: tuple[int, str]) -> str:
    """``line``, followed by each note whose count is not zero."""
    return "; ".join([line, *(note.format(count) for count, note in notes if count)])


def load_dump(db_path: Path, *, dump_only: bool = False) -> str:
    """Rebuild the database from its dump. Returns a line saying what happened.

    The new database is built beside the old one and copied over it in one
    transaction, so a reader never sees it half built. A database that was built
    from this dump, or holds a
    later fetch than the dump does, stays as it is unless ``dump_only`` is set: a host
    may have refreshed on its own since the dump was written.

    Commits are a union, unless ``dump_only`` is set. A rebuild keeps the local commits
    the dump lacks, and a database kept for its newer fetch takes the dump's commits
    it lacks, so a host with fewer clones never shrinks another host's commits.

    Language breakdowns and branches are filled in, not merged: a repo with none
    on the side that stays takes the other side's.

    Raises ``LoadError``, naming the file, when the dump is not one this can
    load (cut short, not SQL, not UTF-8) or the database cannot be read. The
    database is then left as it was.
    """
    sql_path = dump_path(db_path)
    data = sql_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    existing = db_path.exists()
    with _naming(db_path):
        if existing and not dump_only and _recorded_hash(db_path) == digest:
            return "already matches the dump"

    db_path.parent.mkdir(parents=True, exist_ok=True)
    temp = _temp_beside(db_path)
    kept_local = kept_languages = kept_branches = 0
    try:
        _build_from_dump(temp, sql_path, data)
        with _naming(db_path):
            with get_connection(temp) as conn:
                if existing and not dump_only:
                    conn.execute("ATTACH DATABASE ? AS old", (str(db_path),))
                    # Without a catalog the old file has nothing to keep.
                    if _columns(conn, "old", "repositories"):
                        local = _newest_fetch(conn, "old")
                        dumped = _newest_fetch(conn, "main")
                        if local and (dumped is None or local > dumped):
                            took = _union_commits(conn, "main", "old")
                            filled = _fill_languages(conn, "main", "old")
                            branches = _fill_branches(conn, "main", "old")
                            conn.commit()
                            return _outcome(
                                f"kept: fetched {local.isoformat()}, after the dump",
                                (took, "took {} commits from it"),
                                (filled, "took the languages of {} repos from it"),
                                (branches, "took {} branches from it"),
                            )
                        kept_local = _union_commits(conn, "old", "main")
                        kept_languages = _fill_languages(conn, "old", "main")
                        kept_branches = _fill_branches(conn, "old", "main")
                _record_hash(conn, digest)
                conn.commit()
            _copy_database(temp, db_path)
    except LoadError:
        # A copy that failed must not leave an empty database where none was.
        if not existing:
            db_path.unlink(missing_ok=True)
        raise
    finally:
        temp.unlink(missing_ok=True)
    return _outcome(
        "rebuilt from the dump",
        (kept_local, "kept {} local commits"),
        (kept_languages, "kept the local languages of {} repos"),
        (kept_branches, "kept {} local branches"),
    )
