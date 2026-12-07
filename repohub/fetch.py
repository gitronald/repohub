"""Data fetching operations."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from github.Repository import Repository

from .config import Config
from .db import (
    delete_missing_repos,
    get_all_repositories,
    get_connection,
    get_fetched_at,
    get_stat_gaps,
    init_db,
    set_fetched_at,
    update_commit_stats,
    update_languages,
    upsert_readme,
    upsert_repository,
    upsert_repository_light,
)
from .github_api import GitHubClient
from .progress import Progress


def format_fetch_summary(counts: dict[str, int]) -> str:
    """One line summarizing the counts ``fetch_repos`` returns."""
    return (
        f"{counts['total']} repos: {counts['changed']} changed, "
        f"{counts['unchanged']} unchanged, {counts['failed']} failed, "
        f"{counts['removed']} removed"
    )


def needs_full_fetch(pushed_at: str | None, fetched_at: str | None) -> bool:
    """Decide whether a repo's expensive data must be fetched again.

    A repo never fetched needs it, and so does one whose every full fetch has
    failed (``RETRY_STAMP``), pushed to or not. One with nothing pushed since
    its last full fetch does not. Timestamps are ISO 8601; a naive one is read
    as UTC.
    """
    if fetched_at is None or fetched_at == RETRY_STAMP:
        return True
    if pushed_at is None:
        return False
    return _parse(pushed_at) > _parse(fetched_at)


def _parse(stamp: str) -> datetime:
    parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


RETRY_STAMP = "1970-01-01T00:00:00+00:00"
"""A ``fetched_at`` older than any push, so the next run fetches in full."""

CLOCK_MARGIN = timedelta(minutes=5)
"""How far this host's clock may run ahead of GitHub's without a push being missed."""


def fetch_stamp() -> str:
    """The ``fetched_at`` of a fetch that starts now: the time, less ``CLOCK_MARGIN``.

    It is taken before the repo is read, so a push that lands during the fetch
    is newer than it. ``pushed_at`` is stamped by GitHub's clock and this by
    the host's, so without the margin a host running ahead would read a push
    made just after its fetch as older than the fetch. The cost is that a repo
    pushed within the margin before a fetch is fetched once more on the next run.
    """
    return (datetime.now(UTC) - CLOCK_MARGIN).isoformat()


def _store_commit_stats(
    client: GitHubClient, conn: sqlite3.Connection, repo: Repository, url: str
) -> str:
    stats = client.get_commit_stats(repo)
    update_commit_stats(conn, url, stats["first_commit"], stats["unique_committers"])
    return "ok"


def _store_readme(
    client: GitHubClient, conn: sqlite3.Connection, repo: Repository, url: str
) -> str:
    content = client.get_readme_content(repo)
    upsert_readme(conn, url, content)
    return "ok" if content else "none"


def _store_languages(
    client: GitHubClient, conn: sqlite3.Connection, repo: Repository, url: str
) -> str:
    languages = client.get_languages(repo)
    update_languages(conn, url, languages)
    return "ok" if languages else "none"


def _fetch_details(
    client: GitHubClient,
    conn: sqlite3.Connection,
    repo: Repository,
    url: str,
    skip_stats: bool,
    skip_readmes: bool,
    skip_languages: bool,
) -> list[str]:
    """Fetch commit stats, README, and languages for one repo.

    Returns the errors met, empty when everything asked for succeeded, so the
    caller can report them and leave the repo due for a retry.
    """
    errors: list[str] = []
    for skip, label, action in (
        (skip_stats, "stats", _store_commit_stats),
        (skip_readmes, "readme", _store_readme),
        (skip_languages, "languages", _store_languages),
    ):
        if skip:
            continue
        try:
            action(client, conn, repo, url)
        except Exception as e:
            errors.append(f"{label} error: {e}")
    return errors


def fetch_repos(
    config: Config,
    verbose: bool = True,
    *,
    owner_only: bool = False,
    force: bool = False,
    skip_stats: bool = False,
    skip_readmes: bool = False,
    skip_languages: bool = False,
) -> dict[str, int]:
    """Fetch repository metadata and store it in the database.

    Two passes. The listing (cheap) upserts light metadata for every repo.
    The expensive calls (commit count, last commit, commit stats, README,
    languages) run only for repos pushed since their last full fetch, for new repos,
    or for every repo with ``force``. ``fetched_at`` is the time the run
    started (see ``fetch_stamp``), so a push that lands during the run is
    still newer than it. A
    repo whose expensive calls fail keeps its old ``fetched_at`` (or one
    older than any push, when new), so the next run tries it again, and so
    does one fetched with a ``skip_`` option set: it was not fetched in full.
    A repo whose commit stats have a gap (see ``get_stat_gaps``) is fetched
    again too, unless ``skip_stats`` is set.

    Each repo is committed as it finishes, so an error partway through a run
    keeps the repos already done. Repos gone from GitHub are removed, within
    the affiliations the listing covered, unless a repo's listing entry could
    not be read: a run that did not see every repo deletes none. A listing of
    an account the token does not belong to removes that account's repos only.

    Returns counts: ``total``, ``changed``, ``unchanged``, ``failed``,
    ``removed``.
    """
    client = GitHubClient()
    init_db(config.db_path)

    started = fetch_stamp()
    account = config.require_account()
    listing, affiliations, sees_private = client.list_repos(
        account, owner_only=owner_only
    )
    total = len(listing)
    complete = not (skip_stats or skip_readmes or skip_languages)
    listed_all = True

    counts = {"total": total, "changed": 0, "unchanged": 0, "failed": 0, "removed": 0}
    with get_connection(config.db_path) as conn:
        fetched_at = get_fetched_at(conn)
        gaps = set() if skip_stats else {row["url"] for row in get_stat_gaps(conn)}
        urls: list[str] = []

        with Progress(total, enabled=verbose) as progress:
            for repo, affiliation in listing:
                progress.start(repo.full_name)

                try:
                    light = client.get_repo_metadata_light(repo)
                except Exception as e:
                    listed_all = False
                    counts["failed"] += 1
                    progress.finish(f"error: {e}", notable=True)
                    continue
                light["affiliation"] = affiliation
                url = light["url"]
                urls.append(url)

                previous = fetched_at.get(url)
                light["fetched_at"] = previous or RETRY_STAMP
                upsert_repository_light(conn, light)
                conn.commit()

                if not (
                    force
                    or url in gaps
                    or needs_full_fetch(light["pushed_at"], previous)
                ):
                    counts["unchanged"] += 1
                    progress.finish("unchanged")
                    continue

                try:
                    metadata = client.get_repo_metadata_full(repo, light)
                except Exception as e:
                    counts["failed"] += 1
                    progress.finish(f"error: {e}", notable=True)
                    continue
                metadata["affiliation"] = affiliation
                metadata["fetched_at"] = started
                upsert_repository(conn, metadata)
                errors = _fetch_details(
                    client, conn, repo, url, skip_stats, skip_readmes, skip_languages
                )
                if errors or not complete:
                    set_fetched_at(conn, url, previous or RETRY_STAMP)
                conn.commit()
                if errors:
                    counts["failed"] += 1
                    progress.finish(" ".join([*errors, "(will retry)"]), notable=True)
                else:
                    counts["changed"] += 1
                    progress.finish("ok")

        if listed_all:
            # A listing that cannot see private repos is another account's (or
            # made without a token), and holds that account's repos alone.
            counts["removed"] = delete_missing_repos(
                conn,
                urls,
                affiliations,
                public_only=not sees_private,
                owner=None if sees_private else account,
            )
            conn.commit()

    return counts


def fetch_single_repo(
    config: Config,
    full_name: str,
    verbose: bool = True,
    skip_stats: bool = False,
    skip_readmes: bool = False,
    skip_languages: bool = False,
) -> dict[str, Any]:
    """Fetch metadata for a single repository and update the database.

    The affiliation is derived from the owner: the configured account's own
    repos are ``owner``; any other is recorded as ``collaborator`` unless the
    database already holds a value for it. As in ``fetch_repos``, a repo whose
    commit stats, README, or languages call fails, or is skipped, keeps its old
    ``fetched_at`` (or one older than any push, when new), so the next run
    fetches it in full.

    Returns the repo's metadata, with the calls that failed under ``errors``.
    """
    client = GitHubClient()
    init_db(config.db_path)

    if verbose:
        print(f"Fetching {full_name}...", end=" ", flush=True)

    started = fetch_stamp()
    repo = client.get_repo(full_name)
    metadata = client.get_repo_metadata_full(repo)
    metadata["fetched_at"] = started

    with get_connection(config.db_path) as conn:
        row = conn.execute(
            "SELECT affiliation, fetched_at FROM repositories WHERE url = ?",
            (metadata["url"],),
        ).fetchone()
        if row and row["affiliation"]:
            metadata["affiliation"] = row["affiliation"]
        elif metadata["owner"].casefold() == config.require_account().casefold():
            metadata["affiliation"] = "owner"
        else:
            metadata["affiliation"] = "collaborator"
        upsert_repository(conn, metadata)
        errors = _fetch_details(
            client,
            conn,
            repo,
            metadata["url"],
            skip_stats,
            skip_readmes,
            skip_languages,
        )
        if errors or skip_stats or skip_readmes or skip_languages:
            previous = row["fetched_at"] if row else RETRY_STAMP
            set_fetched_at(conn, metadata["url"], previous)
        conn.commit()

    if verbose:
        status = " ".join([*errors, "(will retry)"]) if errors else "ok"
        print(status, flush=True)

    metadata["errors"] = errors
    return metadata


def fetch_commit_stats(config: Config, verbose: bool = True) -> dict[str, int]:
    """Fetch commit statistics for all repositories. Returns ``_fetch_each_repo``'s."""
    return _fetch_each_repo(config, verbose, _store_commit_stats)


def fetch_readmes(config: Config, verbose: bool = True) -> dict[str, int]:
    """Fetch README content for all repositories. Returns ``_fetch_each_repo``'s."""
    return _fetch_each_repo(config, verbose, _store_readme)


def fetch_languages(config: Config, verbose: bool = True) -> dict[str, int]:
    """Fetch the language breakdown of every stored repository.

    Returns ``_fetch_each_repo``'s counts.
    """
    # Lazy: the languages call is the only request per repo, and it raises on a
    # repo that is gone, which the loop reports as an error.
    return _fetch_each_repo(config, verbose, _store_languages, lazy=True)


def _fetch_each_repo(
    config: Config,
    verbose: bool,
    action: Callable[[GitHubClient, sqlite3.Connection, Repository, str], str],
    *,
    lazy: bool = False,
) -> dict[str, int]:
    """Run ``action`` on every stored repository.

    Returns counts: ``total``, the repos tried, and ``failed``, those among them
    whose ``action`` raised. ``action`` returns the progress status; an exception
    it raises is reported for that repo and the loop continues. Each repo is
    committed as it finishes, so an interrupted run keeps the repos already
    done. ``lazy`` hands ``action``
    a repo looked up without a request (see ``GitHubClient.get_repo``).
    """
    client = GitHubClient()
    failed = 0

    with get_connection(config.db_path) as conn:
        repos = get_all_repositories(conn)
        with Progress(len(repos), enabled=verbose) as progress:
            for row in repos:
                full_name = f"{row['owner']}/{row['name']}"
                progress.start(full_name)

                try:
                    repo = client.get_repo(full_name, lazy=lazy)
                    status = action(client, conn, repo, row["url"])
                    conn.commit()
                    progress.finish(status)
                except Exception as e:
                    failed += 1
                    progress.finish(f"error: {e}", notable=True)

    return {"total": len(repos), "failed": failed}


def refresh(
    config: Config,
    repos_dir: Path,
    verbose: bool = True,
    *,
    owner_only: bool = False,
    force: bool = False,
) -> Path:
    """Run the whole refresh: load, incremental fetch, local scan, text dump.

    One invocation for automated updates. Returns the path of the written dump.
    An existing dump is loaded first, so that rewriting it keeps what another
    host put in it.
    """
    from .dump import dump_path, load_dump, write_dump
    from .scan import scan_local

    if dump_path(config.db_path).exists():
        print(f"{config.db_path}: {load_dump(config.db_path)}\n")

    print(f"Fetching repos for {config.require_account()}...")
    counts = fetch_repos(config, verbose, owner_only=owner_only, force=force)
    print(f"{format_fetch_summary(counts)}\n")

    print(f"Scanning clones in {repos_dir}...")
    stats = scan_local(config.db_path, repos_dir, verbose)
    print(f"Scanned {stats['scanned']} repos ({stats['skipped']} skipped)\n")

    path = write_dump(config.db_path)
    print(f"Wrote {path}")
    return path
