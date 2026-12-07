"""GitHub topics: read and change them through the gh CLI, one repo or in bulk."""

import csv
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import typer

from .config import Config
from .db import get_all_repositories, get_connection
from .guard import require_owned

TOPICS_FILE = "topics.csv"


def gh(*args: str) -> str:
    """Run a gh command and return its stdout, exiting with gh's error on failure."""
    try:
        result = subprocess.run(["gh", *args], capture_output=True, text=True)
    except FileNotFoundError:
        print(
            "gh CLI not found; install it from https://cli.github.com", file=sys.stderr
        )
        raise typer.Exit(1) from None
    if result.returncode != 0:
        message = result.stderr.strip() or f"gh exited with code {result.returncode}"
        print(message, file=sys.stderr)
        raise typer.Exit(1)
    return result.stdout


def get_topics(full_name: str) -> list[str]:
    """Return the topics currently set on a GitHub repo."""
    data = json.loads(gh("repo", "view", full_name, "--json", "repositoryTopics"))
    return [t["name"] for t in data.get("repositoryTopics") or []]


def edit_topics(
    full_name: str, add: list[str] | None = None, remove: list[str] | None = None
) -> None:
    """Add and remove topics in one gh call, so a rejected topic changes nothing."""
    args = [f"--add-topic={t}" for t in add or []]
    args += [f"--remove-topic={t}" for t in remove or []]
    if args:
        gh("repo", "edit", full_name, *args)


def set_topics(full_name: str, topics: list[str]) -> None:
    """Replace a repo's topics: drop the current ones not wanted, add the rest."""
    current = get_topics(full_name)
    edit_topics(
        full_name,
        add=[t for t in topics if t not in current],
        remove=[t for t in current if t not in topics],
    )


def topics_path(config: Config) -> Path:
    """The default topics file, beside the database."""
    return config.data_dir / TOPICS_FILE


def export_topics(config: Config, output: Path | None = None) -> Path:
    """Write the topics of each repo the account owns to a ``name,topics`` CSV.

    Other repos are left out: a row is addressed by its bare name, which
    ``import_topics`` reads as a repo of the account's.
    """
    output = output or topics_path(config)
    with get_connection(config.db_path) as conn:
        repos = get_all_repositories(conn, owned_only=True)

    with open(output, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["name", "topics"])
        for row in repos:
            writer.writerow([row["name"], row["topics"] or ""])
    return output


def import_topics(config: Config, source: Path) -> Iterator[tuple[str, list[str]]]:
    """Add each row's topics on GitHub, yielding the repo and topics as it goes.

    Topics are added, never removed, and rows with no topics are skipped.
    Each repo is one gh call. The file is read as UTF-8, with or without the
    byte-order mark a spreadsheet's export puts first.
    """
    with open(source, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            topics = [t.strip() for t in row["topics"].split(";") if t.strip()]
            if not topics:
                continue
            edit_topics(require_owned(config, row["name"]), add=topics)
            yield row["name"], topics
