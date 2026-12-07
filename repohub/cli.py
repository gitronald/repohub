"""Command-line interface for repohub."""

import sys
from pathlib import Path

import typer

from . import __version__
from .config import (
    CONFIG_KEYS,
    Config,
    NoAccountError,
    config_file_path,
    get_config,
    set_data_dir,
    write_config_value,
)
from .db import (
    get_connection,
    get_language_breakdown,
    get_stat_gaps,
    get_summary_stats,
    init_db,
)
from .export import export_csv
from .fetch import (
    fetch_commit_stats,
    fetch_languages,
    fetch_readmes,
    fetch_repos,
    fetch_single_repo,
    format_fetch_summary,
)
from .fetch import (
    refresh as do_refresh,
)
from .guard import require_owned, resolve_full_name
from .topics import (
    edit_topics,
    export_topics,
    get_topics,
    import_topics,
    set_topics,
    topics_path,
)

app = typer.Typer(
    name="repohub",
    help="Catalog the GitHub repositories of an account.",
)


QUIET_OPTION = typer.Option(False, "--quiet", "-q", help="Suppress progress output")
SILENT_OPTION = typer.Option(False, "--quiet", "-q", help="Print nothing on success")
FORCE_OPTION = typer.Option(
    False,
    "--force",
    "-f",
    help="Fetch every repo in full, not only those pushed since their last full fetch",
)
OWNER_ONLY_OPTION = typer.Option(
    False,
    "--owner-only",
    help="List only repos the account owns, not organization or collaborator repos",
)
REPOS_DIR_OPTION = typer.Option(
    None,
    "--repos-dir",
    "-r",
    metavar="<path>",
    show_default=False,
    help=(
        "Directory containing the local clones (default: $REPOHUB_REPOS_DIR, else "
        "REPOHUB_REPOS_DIR in the per-host config file, else ~/repos)."
    ),
)


def _require_db() -> Config:
    """Exit with a hint when the database has not been created yet."""
    config = get_config()
    if not config.db_path.exists():
        print(f"Database not found at {config.db_path}")
        print("Run 'repohub update' first, or 'repohub load' beside a repos.sql.")
        raise typer.Exit(1)
    return config


def _resolve_repos_dir(config: Config, repos_dir: Path | None) -> Path:
    """The directory of local clones, exiting when it is not a directory.

    A mistyped path would otherwise read as a directory holding no clones.
    """
    repos_dir = repos_dir or config.repos_dir
    if not repos_dir.is_dir():
        print(f"Not a directory: {repos_dir}", file=sys.stderr)
        raise typer.Exit(1)
    return repos_dir


def _describe_account(config: Config) -> str:
    """The account and the layer that names it, without asking the API."""
    try:
        account = config.account(ask_api=False)
    except NoAccountError:
        return "not set, and no token to ask (set GITHUB_USER)"
    if account is None:
        return "the API token's account (looked up when a command needs it)"
    return f"{account} (from {config.github_user_source})"


def _version_callback(value: bool) -> None:
    if value:
        # A pale yellow and a light lavender; echo drops the color when
        # stdout is not a terminal.
        name = typer.style("repohub", fg=(0xEB, 0xD5, 0xA5))
        number = typer.style(__version__, fg=(0xC8, 0xB0, 0xF5))
        typer.echo(f"{name} {number}")
        raise typer.Exit()


@app.callback()
def options(
    version: bool = typer.Option(
        False,
        "--version",
        "-v",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed repohub version and exit.",
    ),
    data_dir: Path | None = typer.Option(
        None,
        "--data-dir",
        help="Where repos.db, repos.sql, and the CSV files live (default: "
        "$REPOHUB_DATA_DIR, else REPOHUB_DATA_DIR in the per-host config file, "
        "else data/ under the current directory; see `repohub config`).",
    ),
):
    """Catalog the GitHub repositories of an account."""
    set_data_dir(data_dir)


@app.command()
def update(
    user: str | None = typer.Option(
        None,
        "--user",
        "-u",
        help="Account whose repos to catalog (default: GITHUB_USER, else the token's)",
    ),
    repo: str | None = typer.Option(
        None, "--repo", help="Update a single repo (name or owner/name)"
    ),
    skip_readmes: bool = typer.Option(
        False, "--skip-readmes", help="Skip fetching READMEs"
    ),
    skip_stats: bool = typer.Option(
        False, "--skip-stats", help="Skip commit statistics"
    ),
    skip_languages: bool = typer.Option(
        False, "--skip-languages", help="Skip the language breakdown"
    ),
    owner_only: bool = OWNER_ONLY_OPTION,
    force: bool = FORCE_OPTION,
    quiet: bool = QUIET_OPTION,
):
    """Fetch repository data and update the database.

    Repos pushed since their last full fetch (and new repos) are fetched in
    full; the rest get only the fields the listing provides. Exits 1 when a
    repo could not be fetched.
    """
    config = get_config()
    if user:
        config.github_user, config.github_user_source = user, "flag"

    verbose = not quiet

    if repo:
        full_name = resolve_full_name(config, repo)
        metadata = fetch_single_repo(
            config, full_name, verbose, skip_stats, skip_readmes, skip_languages
        )
        if metadata["errors"]:
            print(f"{full_name}: {' '.join(metadata['errors'])}", file=sys.stderr)
            raise typer.Exit(1)
        print("Update complete.")
        return

    print(f"Fetching repos for {config.require_account()}...")
    counts = fetch_repos(
        config,
        verbose,
        owner_only=owner_only,
        force=force,
        skip_stats=skip_stats,
        skip_readmes=skip_readmes,
        skip_languages=skip_languages,
    )
    print(f"\n{format_fetch_summary(counts)}")
    if counts["failed"]:
        print("Failed repos are fetched again on the next run.", file=sys.stderr)
        raise typer.Exit(1)
    print("Update complete.")


fetch_app = typer.Typer(
    help="Fetch one kind of data again for every repo in the database.",
    no_args_is_help=True,
)
app.add_typer(fetch_app, name="fetch")


def _exit_if_failed(counts: dict[str, int]) -> None:
    """Exit 1, saying how many, when a fetch of one kind failed for some repos."""
    if counts["failed"]:
        print(f"{counts['failed']} of {counts['total']} repos failed.", file=sys.stderr)
        raise typer.Exit(1)


def _report_fetch(counts: dict[str, int]) -> None:
    _exit_if_failed(counts)
    print("Done.")


@fetch_app.command("stats")
def fetch_stats(quiet: bool = QUIET_OPTION):
    """Fetch commit statistics for all repositories."""
    config = _require_db()

    _report_fetch(fetch_commit_stats(config, verbose=not quiet))


@fetch_app.command("readme")
def fetch_readme(quiet: bool = QUIET_OPTION):
    """Fetch README content for all repositories."""
    config = _require_db()

    _report_fetch(fetch_readmes(config, verbose=not quiet))


@fetch_app.command("languages")
def fetch_languages_command(quiet: bool = QUIET_OPTION):
    """Fetch the language breakdown (bytes per language) for all repositories."""
    config = _require_db()

    counts = fetch_languages(config, verbose=not quiet)
    print(f"Stored languages for {counts['total'] - counts['failed']} repos.")
    _exit_if_failed(counts)


@app.command()
def export(
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Output CSV path (default: repos-metadata.csv, beside repos.db)",
    ),
    include_all: bool = typer.Option(
        False, "--all", help="Include organization and collaborator repos"
    ),
):
    """Export repository data to CSV (owned repos only unless --all)."""
    config = _require_db()
    path = export_csv(config, output, include_affiliated=include_all)
    print(f"Exported to {path}")


@app.command()
def rate_limit():
    """Show GitHub API rate limit status."""
    from .github_api import GitHubClient

    client = GitHubClient()
    rate = client.get_rate_limit()
    print(f"Remaining: {rate['remaining']}/{rate['limit']}")
    print(f"Resets at: {rate['reset']}")


@app.command()
def refresh(
    repos_dir: Path | None = REPOS_DIR_OPTION,
    owner_only: bool = OWNER_ONLY_OPTION,
    force: bool = FORCE_OPTION,
    quiet: bool = QUIET_OPTION,
):
    """Load repos.sql, fetch, scan the local clones, and write repos.sql."""
    config = get_config()
    do_refresh(
        config,
        _resolve_repos_dir(config, repos_dir),
        verbose=not quiet,
        owner_only=owner_only,
        force=force,
    )


@app.command()
def init():
    """Create repos.db with empty tables."""
    config = get_config()
    init_db(config.db_path)
    print(f"Database initialized at {config.db_path}")


@app.command()
def stats():
    """Count repos and READMEs, and list top languages and missing commit stats."""
    config = _require_db()

    with get_connection(config.db_path) as conn:
        totals = get_summary_stats(conn)
        print(f"Repositories: {totals['repositories']}")
        print(f"READMEs: {totals['readmes']}")

        langs = get_language_breakdown(conn, limit=10)
        if langs:
            print("\nTop languages:")
            for lang, count in langs:
                print(f"  {lang}: {count}")

        gaps = get_stat_gaps(conn)
        print(f"\nMissing commit stats: {len(gaps)}")
        for row in gaps:
            missing = [
                field
                for field in ("first_commit", "unique_committers")
                if not row[field]
            ]
            print(f"  {row['owner']}/{row['name']}: {', '.join(missing)}")


@app.command()
def dump(quiet: bool = SILENT_OPTION):
    """Write repos.sql, a text dump of repos.db with commits of owned repos only."""
    from .dump import dump_path, write_dump

    config = _require_db()
    write_dump(config.db_path)
    if not quiet:
        print(f"Wrote {dump_path(config.db_path)}")


@app.command()
def load(
    dump_only: bool = typer.Option(
        False,
        "--dump-only",
        help="Rebuild from repos.sql alone, keeping nothing from the old repos.db",
    ),
    quiet: bool = SILENT_OPTION,
):
    """Rebuild repos.db from repos.sql."""
    from .dump import dump_path, load_dump

    config = get_config()
    sql_path = dump_path(config.db_path)
    if not sql_path.exists():
        print(f"Dump not found at {sql_path}")
        print("Run 'repohub dump' on a host with a database first.")
        raise typer.Exit(1)
    outcome = load_dump(config.db_path, dump_only=dump_only)
    if not quiet:
        print(f"{config.db_path}: {outcome}")


local_app = typer.Typer(
    help="Scan the local clones into the database, or report their state.",
    no_args_is_help=True,
)
app.add_typer(local_app, name="local")


@local_app.command("scan")
def local_scan(
    repos_dir: Path | None = REPOS_DIR_OPTION,
    quiet: bool = QUIET_OPTION,
):
    """Scan the local clones for commit and branch data."""
    from .scan import scan_local as do_scan

    config = _require_db()
    repos_dir = _resolve_repos_dir(config, repos_dir)

    verbose = not quiet
    if verbose:
        print(f"Scanning clones in {repos_dir}...")

    stats = do_scan(config.db_path, repos_dir, verbose)

    if verbose:
        print(f"\nScanned {stats['scanned']} repos ({stats['skipped']} skipped)")
        print(f"Commits: {stats['total_commits']}, Branches: {stats['total_branches']}")


@local_app.command("status")
def local_status_command(
    repos_dir: Path | None = REPOS_DIR_OPTION,
    show_all: bool = typer.Option(False, "--all", "-a", help="Include clean clones"),
):
    """Report clones with uncommitted changes, unpushed commits, or no upstream.

    Reads the clones only: no database is needed, nothing is fetched, and nothing
    is recorded. Unpushed commits are counted against each upstream as last fetched.
    """
    from .scan import local_status

    repos_dir = _resolve_repos_dir(get_config(), repos_dir)

    entries = local_status(repos_dir, include_clean=show_all)
    for entry in entries:
        if entry["error"]:
            # git could not read the repo, so its branch and upstream are unknown.
            print(entry["name"])
            print(f"  error: {entry['error']}")
            continue
        print(f"{entry['name']} ({entry['branch'] or 'detached HEAD'})")
        for line in entry["changes"]:
            print(f"  {line}")
        if entry["upstream_gone"]:
            print("  upstream gone")
        elif not entry["has_upstream"]:
            print("  no upstream")
        elif entry["ahead"]:
            print(f"  ^ {entry['ahead']} unpushed")
        elif not entry["dirty"]:
            print("  clean")
    if not entries:
        print(f"Nothing to report under {repos_dir}")


topics_app = typer.Typer(
    help="List, change, export, or import GitHub topics.",
    no_args_is_help=True,
)
app.add_typer(topics_app, name="topics")

REPO_ARGUMENT = typer.Argument(..., help="Repository name, or owner/name")
TOPICS_FILE_ARGUMENT = typer.Argument(
    None,
    metavar="FILE",
    show_default=False,
    help="CSV with name,topics columns (default: topics.csv, beside repos.db)",
)


@topics_app.command("list")
def topics_list(repo: str = REPO_ARGUMENT):
    """List the topics of a repository the configured account owns."""
    current = get_topics(require_owned(get_config(), repo))
    if current:
        print(f"Topics for {repo}: {', '.join(current)}")
    else:
        print(f"No topics for {repo}")


@topics_app.command("add")
def topics_add(
    repo: str = REPO_ARGUMENT,
    topics: list[str] = typer.Argument(..., help="Topic(s) to add"),
):
    """Add topics to a repository the configured account owns."""
    edit_topics(require_owned(get_config(), repo), add=topics)
    print(f"Added topics to {repo}: {', '.join(topics)}")


@topics_app.command("remove")
def topics_remove(
    repo: str = REPO_ARGUMENT,
    topics: list[str] = typer.Argument(..., help="Topic(s) to remove"),
):
    """Remove topics from a repository the configured account owns."""
    edit_topics(require_owned(get_config(), repo), remove=topics)
    print(f"Removed topics from {repo}: {', '.join(topics)}")


@topics_app.command("set")
def topics_set(
    repo: str = REPO_ARGUMENT,
    topics: list[str] = typer.Argument(..., help="The topics to end up with"),
):
    """Replace all topics of a repository the configured account owns."""
    set_topics(require_owned(get_config(), repo), topics)
    print(f"Set topics for {repo}: {', '.join(topics)}")


@topics_app.command("export")
def topics_export(file: Path | None = TOPICS_FILE_ARGUMENT):
    """Export the topics of the account's own repos to CSV for bulk editing."""
    config = _require_db()
    print(f"Exported to {export_topics(config, file)}")


@topics_app.command("import")
def topics_import(file: Path | None = TOPICS_FILE_ARGUMENT):
    """Add the topics in a CSV to each repo on GitHub (removes none)."""
    config = get_config()
    source = file or topics_path(config)
    if not source.is_file():
        print(f"Topics file not found at {source}")
        print("Run 'repohub topics export' first.")
        raise typer.Exit(1)

    for name, topics in import_topics(config, source):
        print(f"{name}: {', '.join(topics)}")

    print("\nDone. Run 'repohub update' to bring the catalog's topics up to date.")


config_app = typer.Typer(
    help="Show or set the per-host configuration file.",
    invoke_without_command=True,
)
app.add_typer(config_app, name="config")


@config_app.callback()
def config_show(ctx: typer.Context):
    """Show the resolved data and repos directories and the config file."""
    if ctx.invoked_subcommand is not None:
        return
    config = get_config()
    path = config_file_path()
    state = "exists" if path.is_file() else "missing"
    print(f"data_dir: {config.data_dir} (from {config.data_dir_source})")
    print(f"repos_dir: {config.repos_dir}")
    print(f"github_user: {_describe_account(config)}")
    print(f"config_file: {path} ({state})")


@config_app.command("set")
def config_set(
    key: str = typer.Argument(..., help=f"One of: {', '.join(CONFIG_KEYS)}"),
    value: str = typer.Argument(..., help="Value to write"),
):
    """Write or replace one KEY=VALUE line in the config file."""
    try:
        path = write_config_value(key, value)
    except ValueError as exc:
        print(str(exc))
        raise typer.Exit(1) from exc
    print(f"Wrote {key} to {path}")


def main():
    from .dump import LoadError

    try:
        app()
    except (NoAccountError, LoadError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
