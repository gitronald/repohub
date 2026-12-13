# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync                          # install dependencies
uv run pytest                    # run all tests
uv run pytest tests/test_db.py   # run a single test file
uv run pytest -k test_upsert     # run tests matching a pattern
repohub init                     # initialize the SQLite database
repohub update                   # fetch new and pushed repos from GitHub
repohub fetch languages          # fetch the language breakdown of every repo again
repohub refresh                  # load repos.sql, fetch, scan local clones, and write repos.sql
```

API access uses `GITHUB_TOKEN`, or the token in `gh`'s `hosts.yml` when it is unset. Optional `GITHUB_USER` names the account to catalog; unset, it is the account the credentials belong to (`Config.account`, which looks only when a command needs it). On a host with a per-host config file (`repohub config`), every command reads and writes the data directory that file names unless `--data-dir` or `REPOHUB_DATA_DIR` in the environment names another.

## Architecture

Typer CLI (`cli.py`) orchestrating these modules. Commands that share a subject are a group named for it (`fetch`, `local`, `topics`, `config`), the rest stand alone (`refresh`, `update`, `export`, `rate-limit`, and the database commands `init`, `stats`, `dump`, and `load`), and `cli.py` only parses, calls a module, and prints:

- **Configuration** (`config.py`) - The data directory, repos directory, and account, resolved from a flag (`--data-dir`, `--repos-dir`, `update --user`), the environment, the per-host config file, then defaults. `repohub config` shows and sets them
- **GitHub API** (`github_api.py`) - PyGithub wrapper for fetching repo metadata, commit stats, READMEs, and languages. An API error raises, apart from a missing README and an empty repo, so a failed request never reads as an empty answer
- **Database** (`db.py`) - SQLite, upsert-based, four tables (`repositories`, `readmes`, `commits`, `branches`); the docstrings in `db.py` have the rules. No migrations, and foreign keys are not enforced. Columns with their own API call are written by `update_commit_stats` and `update_languages`, not the `upsert_*` functions
- **Fetch orchestration** (`fetch.py`) - API calls and DB writes; `fetch_repos` and `refresh` docstrings give the rules
- **Local scanning** (`scan.py`) - git calls to fill commits and branches; `local status` is read-only
- **Dump and load** (`dump.py`) - `repos.sql`, a deterministic text dump, and the rebuild of `repos.db` from it; the `load_dump` docstring gives the merge rules
- **Export** (`export.py`) - CSV export from DB
- **Topics** (`topics.py`) - Reading and changing GitHub topics through `gh`, one repo or in bulk from a CSV
- **Ownership guard** (`guard.py`) - `require_owned`, which every command that writes to GitHub resolves its target through
- **Progress** (`progress.py`) - A bar on a terminal, one line per item elsewhere, for the fetch and scan loops

Data flow: GitHub API -> `fetch.py` -> `db.py` -> SQLite (`repos.db` in the data directory). Other tools read the catalog as files (the README's Data section).

Topics are stored semicolon-delimited in the `topics` column. The `topics` commands shell out to the `gh` CLI (`topics.py`).

## Testing

Tests use `tmp_path` fixtures for isolated SQLite databases and make no external API calls: GitHub is stood in for by small fake classes (`FakeClient`, `StubRepo`) set with `monkeypatch`, and local scans run against real git repos made under `tmp_path`. An autouse fixture points `XDG_CONFIG_HOME` at a temp directory, so the host's config file never reaches a test. The `db_path` and `sample_repo` fixtures are the common patterns.
