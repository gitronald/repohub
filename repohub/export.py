"""Export the catalog to CSV."""

import csv
from pathlib import Path

from .config import Config
from .db import get_all_repositories, get_connection, is_owned

CSV_COLUMNS = [
    "name",
    "url",
    "description",
    "language",
    "license_spdx",
    "topics",
    "stargazers_count",
    "fork_count",
    "is_fork",
    "is_private",
    "is_archived",
    "parent_name_with_owner",
    "created_at",
    "pushed_at",
    "commit_count",
    "first_commit",
    "last_commit",
    "unique_committers",
    "default_branch",
    "owner",
    "affiliation",
    "languages",
]


def export_csv(
    config: Config,
    output_path: Path | None = None,
    include_affiliated: bool = False,
) -> Path:
    """Export repository data to CSV format.

    By default only repos the configured account owns are written;
    ``include_affiliated`` writes every row.
    """
    output = output_path or config.csv_path
    output.parent.mkdir(parents=True, exist_ok=True)

    with get_connection(config.db_path) as conn:
        repos = get_all_repositories(conn)

    if not include_affiliated:
        repos = [r for r in repos if is_owned(r["affiliation"])]

    with open(output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()

        for repo in repos:
            row = {
                "name": repo["name"],
                "url": repo["url"],
                "description": repo["description"] or "",
                "language": repo["language"] or "",
                "license_spdx": repo["license_spdx"] or "",
                "topics": repo["topics"] or "",
                "stargazers_count": repo["stargazers_count"],
                "fork_count": repo["fork_count"],
                "is_fork": bool(repo["is_fork"]),
                "is_private": bool(repo["is_private"]),
                "is_archived": bool(repo["is_archived"]),
                "parent_name_with_owner": repo["parent_name_with_owner"] or "",
                "created_at": repo["created_at"] or "",
                "pushed_at": repo["pushed_at"] or "",
                "commit_count": repo["commit_count"] or 0,
                "first_commit": repo["first_commit"] or "",
                "last_commit": repo["last_commit"] or "",
                "unique_committers": repo["unique_committers"] or 0,
                "default_branch": repo["default_branch"] or "",
                "owner": repo["owner"],
                "affiliation": repo["affiliation"],
                # The database's JSON text; empty when never fetched.
                "languages": repo["languages"] or "",
            }
            writer.writerow(row)

    return output
