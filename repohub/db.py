"""SQLite database operations."""

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS repositories (
    url TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    affiliation TEXT NOT NULL DEFAULT 'owner',
    description TEXT,
    homepage_url TEXT,
    language TEXT,
    license_spdx TEXT,
    license_name TEXT,
    topics TEXT,
    stargazers_count INTEGER DEFAULT 0,
    fork_count INTEGER DEFAULT 0,
    open_issues_count INTEGER DEFAULT 0,
    subscribers_count INTEGER,
    disk_usage_kb INTEGER DEFAULT 0,
    is_fork BOOLEAN DEFAULT 0,
    is_archived BOOLEAN DEFAULT 0,
    is_private BOOLEAN DEFAULT 0,
    is_template BOOLEAN DEFAULT 0,
    parent_name_with_owner TEXT,
    default_branch TEXT,
    created_at TEXT,
    updated_at TEXT,
    pushed_at TEXT,
    commit_count INTEGER DEFAULT 0,
    first_commit TEXT,
    last_commit TEXT,
    unique_committers INTEGER DEFAULT 0,
    languages TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS readmes (
    repo_url TEXT PRIMARY KEY NOT NULL,
    content TEXT,
    fetched_at TEXT NOT NULL,
    FOREIGN KEY (repo_url) REFERENCES repositories(url) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS commits (
    repo_url TEXT NOT NULL,
    sha TEXT NOT NULL,
    branch TEXT,
    author_name TEXT,
    author_email TEXT,
    committed_at TEXT NOT NULL,
    message TEXT,
    FOREIGN KEY (repo_url) REFERENCES repositories(url) ON DELETE CASCADE,
    PRIMARY KEY (repo_url, sha)
);

CREATE TABLE IF NOT EXISTS branches (
    repo_url TEXT NOT NULL,
    name TEXT NOT NULL,
    is_default BOOLEAN DEFAULT 0,
    last_commit_sha TEXT,
    commit_count INTEGER DEFAULT 0,
    FOREIGN KEY (repo_url) REFERENCES repositories(url) ON DELETE CASCADE,
    PRIMARY KEY (repo_url, name)
);

CREATE INDEX IF NOT EXISTS idx_repositories_name ON repositories(name);
CREATE INDEX IF NOT EXISTS idx_repositories_owner ON repositories(owner);
CREATE INDEX IF NOT EXISTS idx_repositories_language ON repositories(language);
CREATE INDEX IF NOT EXISTS idx_readmes_repo_url ON readmes(repo_url);
CREATE INDEX IF NOT EXISTS idx_commits_repo_url ON commits(repo_url);
CREATE INDEX IF NOT EXISTS idx_commits_committed_at ON commits(committed_at);
CREATE INDEX IF NOT EXISTS idx_branches_repo_url ON branches(repo_url);
"""


@contextmanager
def get_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Context manager for database connections."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


AFFILIATIONS = ("owner", "organization_member", "collaborator")
"""How the configured account relates to a repository, in precedence order."""

_OWNED = "affiliation = 'owner'"


def owned_repo_urls(schema: str | None = None) -> str:
    """The ownership rule of ``is_owned``, as a subquery.

    ``schema`` names the attached database whose catalog is read.
    """
    table = f"{schema}.repositories" if schema else "repositories"
    return f"SELECT url FROM {table} WHERE {_OWNED}"


def is_owned(affiliation: str) -> bool:
    """Whether the account owns a repo."""
    return affiliation == "owner"


def init_db(db_path: Path) -> None:
    """Create the database and any table or index it lacks."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def now_iso() -> str:
    """Get current UTC time as ISO string."""
    return datetime.now(UTC).isoformat()


LISTING_FIELDS = (
    "name",
    "owner",
    "affiliation",
    "description",
    "homepage_url",
    "language",
    "license_spdx",
    "license_name",
    "topics",
    "stargazers_count",
    "fork_count",
    "open_issues_count",
    "disk_usage_kb",
    "is_fork",
    "is_archived",
    "is_private",
    "is_template",
    "parent_name_with_owner",
    "default_branch",
    "created_at",
    "updated_at",
    "pushed_at",
)
"""Columns the repository listing fills without a per-repo API call."""


def upsert_repository(conn: sqlite3.Connection, repo: dict[str, Any]) -> None:
    """Insert or update a repository record."""
    conn.execute(_FULL_UPSERT, {"affiliation": "owner", **repo})


def upsert_repository_light(conn: sqlite3.Connection, repo: dict[str, Any]) -> None:
    """Insert or update the fields the repository listing provides.

    On insert ``fetched_at`` is set and the commit columns take their defaults.
    On update only the listing fields change: ``subscribers_count``,
    ``commit_count``, ``first_commit``, ``last_commit``, ``unique_committers``,
    ``languages``, and ``fetched_at`` are preserved, so ``fetched_at`` keeps
    meaning "when this repo was last fetched in full".
    """
    conn.execute(_LIGHT_UPSERT, {"affiliation": "owner", **repo})


def _upsert_sql(fields: tuple[str, ...]) -> str:
    """Repository upsert statement updating only ``fields`` on conflict.

    ``fetched_at`` is always inserted; on conflict it changes only when it is
    one of ``fields``.
    """
    columns = ("url",) + fields
    if "fetched_at" not in fields:
        columns += ("fetched_at",)
    assignments = ",\n            ".join(f"{f} = excluded.{f}" for f in fields)
    return f"""
        INSERT INTO repositories ({", ".join(columns)})
        VALUES ({", ".join(f":{f}" for f in columns)})
        ON CONFLICT(url) DO UPDATE SET
            {assignments}
        """


_LIGHT_UPSERT = _upsert_sql(LISTING_FIELDS)
_FULL_UPSERT = _upsert_sql(
    LISTING_FIELDS + ("subscribers_count", "commit_count", "last_commit", "fetched_at")
)


def get_fetched_at(conn: sqlite3.Connection) -> dict[str, str]:
    """Map every stored repository URL to its ``fetched_at``."""
    return dict(conn.execute("SELECT url, fetched_at FROM repositories"))


def get_stat_gaps(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Repos with commits whose ``first_commit`` or ``unique_committers`` is unset.

    A repo with no commits has neither, so it is not a gap. Ordered by owner
    and name.
    """
    return conn.execute(
        """
        SELECT url, owner, name, first_commit, unique_committers
        FROM repositories
        WHERE commit_count > 0
          AND (first_commit IS NULL OR COALESCE(unique_committers, 0) = 0)
        ORDER BY owner, name
        """
    ).fetchall()


def update_commit_stats(
    conn: sqlite3.Connection,
    url: str,
    first_commit: str | None,
    unique_committers: int,
) -> None:
    """Update commit statistics for a repository, leaving ``fetched_at`` alone."""
    conn.execute(
        """
        UPDATE repositories
        SET first_commit = ?, unique_committers = ?
        WHERE url = ?
        """,
        (first_commit, unique_committers, url),
    )


def serialize_languages(languages: Mapping[str, int]) -> str:
    """A repo's language sizes as JSON text, the same text for the same sizes.

    Keys run largest first, then by name, so the order GitHub happened to answer
    in never changes the stored text, and a dump of it stays deterministic.
    """
    ordered = sorted(languages.items(), key=lambda item: (-item[1], item[0]))
    return json.dumps(dict(ordered))


def update_languages(
    conn: sqlite3.Connection, url: str, languages: Mapping[str, int]
) -> None:
    """Store a repository's language sizes in bytes, as GitHub reports them.

    An empty mapping is stored as ``{}``, fetched with no code found, which a
    reader can tell from ``NULL``, never fetched. A repo whose languages call is
    skipped or fails is not written, so it keeps the value it had.
    """
    conn.execute(
        "UPDATE repositories SET languages = ? WHERE url = ?",
        (serialize_languages(languages), url),
    )


def set_fetched_at(conn: sqlite3.Connection, url: str, fetched_at: str) -> None:
    """Set when a repository was last fetched in full."""
    conn.execute(
        "UPDATE repositories SET fetched_at = ? WHERE url = ?", (fetched_at, url)
    )


def _without_nul(text: str | None) -> str | None:
    """``text`` with its NUL characters removed.

    SQLite stores a NUL, but its ``quote()`` stops at the first one, so a dump
    would cut the value short there.
    """
    return text.replace("\x00", "") if text else text


def upsert_readme(conn: sqlite3.Connection, repo_url: str, content: str | None) -> None:
    """Insert or update a readme record. NUL characters are left out."""
    conn.execute(
        """
        INSERT INTO readmes (repo_url, content, fetched_at)
        VALUES (?, ?, ?)
        ON CONFLICT(repo_url) DO UPDATE SET
            content = excluded.content,
            fetched_at = excluded.fetched_at
        """,
        (repo_url, _without_nul(content), now_iso()),
    )


def get_all_repositories(
    conn: sqlite3.Connection, *, owned_only: bool = False
) -> list[sqlite3.Row]:
    """Get all repositories by name, optionally limited to owned repos."""
    where = f"WHERE {_OWNED}" if owned_only else ""
    return conn.execute(f"SELECT * FROM repositories {where} ORDER BY name").fetchall()


def get_summary_stats(conn: sqlite3.Connection) -> dict[str, int]:
    """How many repos and READMEs the catalog holds, for ``repohub stats``."""
    repos, readmes = conn.execute(
        """
        SELECT (SELECT COUNT(*) FROM repositories),
               (SELECT COUNT(*) FROM readmes WHERE content IS NOT NULL)
        """
    ).fetchone()
    return {"repositories": repos, "readmes": readmes}


def get_language_breakdown(
    conn: sqlite3.Connection, limit: int = 10
) -> list[sqlite3.Row]:
    """Get language distribution."""
    return conn.execute(
        """
        SELECT language, COUNT(*) as count
        FROM repositories
        WHERE language IS NOT NULL
        GROUP BY language
        ORDER BY count DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def upsert_commit(conn: sqlite3.Connection, commit: dict[str, Any]) -> None:
    """Insert or update a commit record."""
    upsert_commits(conn, (commit,))


def upsert_commits(conn: sqlite3.Connection, commits: Iterable[dict[str, Any]]) -> None:
    """Insert or update commit records in one batch.

    NUL characters are left out of the author and the message.
    """
    cleaned = (
        {
            **commit,
            "author_name": _without_nul(commit["author_name"]),
            "author_email": _without_nul(commit["author_email"]),
            "message": _without_nul(commit["message"]),
        }
        for commit in commits
    )
    conn.executemany(
        """
        INSERT INTO commits (
            repo_url, sha, branch, author_name, author_email, committed_at, message
        )
        VALUES (
            :repo_url, :sha, :branch, :author_name, :author_email, :committed_at,
            :message
        )
        ON CONFLICT(repo_url, sha) DO UPDATE SET
            branch = excluded.branch,
            author_name = excluded.author_name,
            author_email = excluded.author_email,
            committed_at = excluded.committed_at,
            message = excluded.message
        """,
        cleaned,
    )


def delete_unowned_commits(conn: sqlite3.Connection) -> int:
    """Delete commits of repos the account does not own. Returns the rows deleted."""
    cursor = conn.execute(
        f"""
        DELETE FROM commits
        WHERE repo_url IN (SELECT url FROM repositories)
        AND repo_url NOT IN ({owned_repo_urls()})
        """
    )
    return cursor.rowcount


def delete_branches(conn: sqlite3.Connection, repo_url: str) -> None:
    """Delete a repo's branch rows, before a scan records the clone's branches."""
    conn.execute("DELETE FROM branches WHERE repo_url = ?", (repo_url,))


def upsert_branch(conn: sqlite3.Connection, branch: dict[str, Any]) -> None:
    """Insert or update a branch record."""
    conn.execute(
        """
        INSERT INTO branches (repo_url, name, is_default, last_commit_sha, commit_count)
        VALUES (:repo_url, :name, :is_default, :last_commit_sha, :commit_count)
        ON CONFLICT(repo_url, name) DO UPDATE SET
            is_default = excluded.is_default,
            last_commit_sha = excluded.last_commit_sha,
            commit_count = excluded.commit_count
        """,
        branch,
    )


def delete_missing_repos(
    conn: sqlite3.Connection,
    current_urls: list[str],
    affiliations: Iterable[str] | None = None,
    *,
    public_only: bool = False,
    owner: str | None = None,
) -> int:
    """Delete repos not in ``current_urls``. Returns the number of deleted repos.

    With ``affiliations``, only rows holding one of those affiliations are
    candidates, so a run that listed only owned repos never deletes the
    affiliated ones it did not look at. With ``public_only``, private rows are
    never candidates: a listing that could not see private repos says nothing
    about them. With ``owner``, only that account's rows are candidates, in
    whatever case the login is written: a listing of one account says nothing
    about another's repos. A deleted repo's README, commits, and branches go
    with it.
    """
    if not current_urls:
        return 0
    placeholders = ",".join("?" * len(current_urls))
    where = f"url NOT IN ({placeholders})"
    params: list[Any] = list(current_urls)
    if affiliations is not None:
        affiliations = list(affiliations)
        if not affiliations:
            return 0
        where += f" AND affiliation IN ({','.join('?' * len(affiliations))})"
        params.extend(affiliations)
    if public_only:
        where += " AND is_private = 0"
    if owner is not None:
        where += " AND lower(owner) = lower(?)"
        params.append(owner)
    gone = f"SELECT url FROM repositories WHERE {where}"
    # Foreign keys are not enforced on these connections, so the rows that
    # hang off a repo are deleted here, before the repo itself.
    for table in ("readmes", "commits", "branches"):
        conn.execute(f"DELETE FROM {table} WHERE repo_url IN ({gone})", params)
    cursor = conn.execute(f"DELETE FROM repositories WHERE {where}", params)
    return cursor.rowcount
