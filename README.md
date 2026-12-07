# repohub

Tools for cataloging the GitHub repositories of an account.

Keeps track of work across an account's GitHub repositories in an incrementally updated local SQLite database. It fetches metadata, commit statistics, READMEs, and language breakdowns for each repository the account owns, belongs to through an organization, or collaborates on. It also scans local clones for commits and branches, reports clones with unpushed or uncommitted work, exports the catalog to CSV, writes it as a text dump that can be kept in version control, and manages topics in bulk.

## Structure

```
repohub/
├── .github/workflows/  # CI: tests and PyPI publishing
├── repohub/            # Python package
│   ├── cli.py          # CLI commands
│   ├── config.py       # Data directory, repos directory, and account resolution
│   ├── db.py           # SQLite database layer
│   ├── dump.py         # Text dump (repos.sql) and the rebuild from it
│   ├── export.py       # CSV export
│   ├── fetch.py        # Fetch orchestration and refresh
│   ├── github_api.py   # GitHub API client
│   ├── guard.py        # Ownership check for write commands
│   ├── progress.py     # Progress output for the fetch and scan loops
│   ├── scan.py         # Local clone scanning and local status
│   └── topics.py       # GitHub topics through the gh CLI
├── tests/              # Test suite
├── .env.example        # Per-host configuration file template
├── CHANGELOG.md        # Release history
└── pyproject.toml      # Project configuration
```

## Getting Started

### Installation

Requires Python 3.14 or later. Install the CLI from PyPI, as a uv tool or with
pip:

```bash
uv tool install repohub
pip install repohub
```

For development, install from source:

```bash
git clone https://github.com/gitronald/repohub.git
cd repohub
uv sync
```

`git` is needed for the `local` commands, and the
[`gh`](https://cli.github.com/) CLI for the `topics` commands.

### Configuration

| Variable | Flag | Default | Purpose |
| --- | --- | --- | --- |
| `GITHUB_TOKEN` |  | the token in `gh`'s `hosts.yml`, if it keeps one there | Token for the GitHub API. |
| `GITHUB_USER` | `--user`, on `update` | the account the token belongs to | Which account's repos to catalog. |
| `REPOHUB_DATA_DIR` | `--data-dir` | `data/` under the current directory | Where `repos.db`, `repos.sql`, and the CSV files live. |
| `REPOHUB_REPOS_DIR` | `--repos-dir` | `~/repos` | Where the local clones live, for the `local` commands and `refresh`. |

Each value resolves from its flag, then the environment, then a per-host config
file, then the default. The file is `$XDG_CONFIG_HOME/repohub/.env` (default
`~/.config/repohub/.env`), with `KEY=value` lines as in
[`.env.example`](https://github.com/gitronald/repohub/blob/main/.env.example).
`GITHUB_TOKEN` is the exception: it is read from the environment only. With no
user and no token, a command that needs GitHub exits and says what to set.

`gh` keeps its token in the system keyring by default, where repohub does not
look, so pass it on with `export GITHUB_TOKEN=$(gh auth token)`. Private repos
are listed only for the account the token belongs to: without a token, or for
any other account, repohub sees public repos alone.

A run without a token needs `GITHUB_USER` or `--user` to name the account.
GitHub allows such a run 60 requests an hour, which covers a few repos: a run
that needs more waits for the limit to reset.

```
repohub config set REPOHUB_DATA_DIR ~/data/repohub    # write it to the config file
repohub config                                        # print the resolved settings
repohub --data-dir ~/data/repohub update              # the flag goes before the command
```

### First Run

With a token and a data directory in place, run a first fetch. `refresh` does
the same, and also scans the local clones and writes `repos.sql`.

```
repohub update
```

## CLI Commands

`repohub --version` prints the installed version, and every command takes
`--help`. Commands that print progress take `--quiet`.

### init

Create `repos.db` with empty tables. Optional: `update` and `refresh` create it
when it is missing.

```
repohub init
```

### refresh

Bring the whole catalog up to date in one command, for scheduled or scripted
runs. It runs `load` to take in an existing `repos.sql`, `update` to fetch each
repo's data from GitHub, `local scan` to read commits and branches from the
local clones, and `dump` to rewrite `repos.sql`, in that order. A repo that
could not be fetched is counted in the summary and fetched again on the next
run; it does not stop the run or change its exit status, so a scheduled refresh
still writes its dump.

```
repohub refresh
repohub refresh --force                # fetch every repo in full, pushed or not
repohub refresh --owner-only           # skip organization and collaborator repos
repohub refresh --repos-dir ~/projects # scan the clones under ~/projects
```

### update

Fetch repo data from GitHub: metadata, commit stats, READMEs, and languages.
Incremental: only repos pushed since their last full fetch, new repos, and
repos whose commit stats are incomplete are fetched in full. Repos no longer on
GitHub are removed from the catalog.

```
repohub update
repohub update --force          # fetch every repo in full, pushed or not
repohub update --owner-only     # skip organization and collaborator repos
repohub update --skip-languages # also --skip-stats, --skip-readmes
repohub update --repo my-repo   # one repo, by name or owner/name, fetched in full
```

A repo fetched with a `--skip` option stays due, so the next `update` without
one fetches it in full. So does a repo that could not be fetched, and `update`
then exits 1.

### fetch

Fetch one kind of data again for every repo in the database, pushed or not.
These are extras for filling in or redoing a kind: `update` already fetches all
three for the repos it fetches in full, and `refresh` does not run them.

```
repohub fetch stats        # first commit and contributor count
repohub fetch readme       # README text
repohub fetch languages    # bytes per language
```

Each repo is saved as it finishes, and a run in which a repo failed exits 1.

### local

Commands that read the local clones under the repos directory.

`local scan` fills the `commits` and `branches` tables. It looks one level deep
in the repos directory and matches a clone to a catalogued repo by its `origin`
URL, in any form GitHub takes (`https://github.com/<owner>/<name>`,
`git@github.com:<owner>/<name>`, `ssh://git@github.com/<owner>/<name>`) and
without regard to case; a clone that matches none is skipped. Commits are kept for owned repos only, and
a repo's branch rows are replaced by the clone's branches.

```
repohub local scan
repohub local scan --repos-dir ~/projects    # scan the clones under ~/projects
```

`local status` reports clones with uncommitted changes, unpushed commits, or no
upstream. For each one it prints the `git status --porcelain` lines, then
`^ N unpushed` (as of the clone's last fetch), `no upstream`, or
`upstream gone`. It reads the clones only, without the database or a fetch, and
exits 0 whatever it finds.

```
repohub local status
repohub local status --repos-dir ~/projects    # report on the clones under ~/projects
repohub local status --all                     # include clean clones
```

### dump

Write `repos.sql`, a text copy of the database to keep in version control.

```
repohub dump
```

### load

Rebuild `repos.db` from `repos.sql`. A database that already matches the dump,
or holds a later fetch, is kept. Whichever side is kept takes the other's
commits of owned repos, and its language breakdowns and branches for the repos
where it has none.

```
repohub load
repohub load --dump-only    # keep nothing from the old repos.db
```

### export

Write the `repositories` table to `repos-metadata.csv`, beside `repos.db`: one
row per repo, for a spreadsheet, a script, or a site to read without SQLite.
Owned repos only; `--all` adds organization and collaborator repos, and
`--output` names another file.

```
repohub export
repohub export --all    # include organization and collaborator repos
```

The CSV differs from the table in four ways:

- Eight columns are left out: `homepage_url`, `license_name`,
  `open_issues_count`, `subscribers_count`, `disk_usage_kb`, `is_template`,
  `updated_at`, and `fetched_at`.
- The `is_` columns are written as `True` or `False`.
- `NULL` is written as an empty field, or as `0` in `commit_count` and
  `unique_committers`.
- The columns come in another order, with `name` and `url` first.

### stats

Print the number of repos and READMEs in the database, the ten most common
main languages, and the repos whose commit stats are incomplete.

```
repohub stats
```

### topics

List or change one repo's topics, through the [`gh`](https://cli.github.com/)
CLI. Each subcommand refuses a repo the account does not own.

```
repohub topics list my-repo
repohub topics add my-repo topic1 topic2
repohub topics remove my-repo topic1
repohub topics set my-repo topic1 topic2    # replace all
```

For topics in bulk, `topics export` writes the topics of the account's own
repos to a CSV; edit it, and `topics import` adds each row's topics on GitHub.
It removes none: use `topics set` for that. Both use `topics.csv`, beside
`repos.db`, unless given a path. The catalog takes the changes in at the next
`update`.

```
repohub topics export
repohub topics import
```

### rate-limit

Print how many GitHub API requests the token has left and when the count
resets. A run that uses up the limit waits for the reset, so check before a
large run such as `update --force`.

```
repohub rate-limit
```

## Data

The files are written to the data directory, which resolves from `--data-dir`,
then `REPOHUB_DATA_DIR` in the environment, then the per-host config file, then
`data/` under the current directory. `repohub config` prints the resolved path.

### Files

- `repos.db`: the SQLite database, with the four tables described under
  [Tables](#tables). `init` creates it with the tables empty. `load` and `dump`
  add a one-row `load_state` table, the hash of the `repos.sql` it matches.
- `repos.sql`: the four tables as SQL text, written by `dump` and read by
  `load`. It holds the `commits` of owned repos only. When it is kept in a git
  repo, mark it `repos.sql -text` in that repo's `.gitattributes`: git's
  end-of-line conversion would otherwise change the line endings inside README
  and commit text, and the file would stop matching the database it came from.

### Exports

- `repos-metadata.csv`: the `repositories` table as CSV, written by
  [`export`](#export), which lists how it differs from the table.
- `topics.csv`: the `name` and `;`-separated `topics` of each repo the account
  owns, written by `topics export` and read by `topics import`.

### Tables

#### repositories

One row per repo, written by `update`. Every run refreshes the columns GitHub's
repo listing carries; only a full fetch fills `subscribers_count`,
`commit_count`, `first_commit`, `last_commit`, `unique_committers`, and
`languages`. `fetch stats` rewrites `first_commit` and `unique_committers`, and
`fetch languages` rewrites `languages`.

| Column | Type | Default | Notes |
| --- | --- | --- | --- |
| `url` | TEXT |  | The repo's GitHub URL, `https://github.com/<owner>/<name>`. Primary key, and what the local scan matches clones on. Never `NULL`. |
| `name` | TEXT |  | The repo's name, without the owner. Never `NULL`. |
| `owner` | TEXT |  | The login of the user or organization that owns it. Never `NULL`. |
| `affiliation` | TEXT | `owner` | How the account relates to the repo: `owner`, `organization_member` (a repo of an organization it belongs to), or `collaborator` (one it was added to). A repo under more than one keeps the first. Never `NULL`. |
| `description` | TEXT |  | The repo's description on GitHub. |
| `homepage_url` | TEXT |  | The website set on the repo, if any. |
| `language` | TEXT |  | GitHub's single main language for the repo. |
| `license_spdx` | TEXT |  | The license's SPDX identifier, as GitHub detects it. |
| `license_name` | TEXT |  | The license's full name. |
| `topics` | TEXT |  | The repo's topics, `;`-separated. |
| `stargazers_count` | INTEGER | 0 | The number of stars. |
| `fork_count` | INTEGER | 0 | The number of forks. |
| `open_issues_count` | INTEGER | 0 | The number of open issues, pull requests included. |
| `subscribers_count` | INTEGER |  | The number of watchers: accounts subscribed to the repo's notifications. `NULL` until a full fetch. |
| `disk_usage_kb` | INTEGER | 0 | The repo's size on GitHub, in kilobytes. |
| `is_fork` | BOOLEAN | 0 | `1` when the repo is a fork, else `0`. |
| `is_archived` | BOOLEAN | 0 | `1` when the repo is archived, else `0`. |
| `is_private` | BOOLEAN | 0 | `1` when the repo is private, else `0`. |
| `is_template` | BOOLEAN | 0 | `1` when the repo is a template, else `0`. |
| `parent_name_with_owner` | TEXT |  | For a fork, the `<owner>/<name>` of the repo it was made from. |
| `default_branch` | TEXT |  | The name of the default branch on GitHub. |
| `created_at` | TEXT |  | When the repo was created. ISO 8601, UTC. |
| `updated_at` | TEXT |  | When GitHub last updated the repo's record. ISO 8601, UTC. |
| `pushed_at` | TEXT |  | When the repo was last pushed to. ISO 8601, UTC. |
| `commit_count` | INTEGER | 0 | The largest commit count over the repo's branches. |
| `first_commit` | TEXT |  | When the oldest commit on the default branch was committed. ISO 8601, UTC. |
| `last_commit` | TEXT |  | When the newest commit on the default branch was committed. ISO 8601, UTC. |
| `unique_committers` | INTEGER | 0 | The number of contributors GitHub lists, anonymous ones included. |
| `languages` | TEXT |  | The whole language breakdown as JSON text: each language mapped to its size in bytes, largest first and then by name (`{"Python": 156577, "CSS": 10755}`). `NULL` until fetched, `{}` when GitHub found no code. |
| `fetched_at` | TEXT |  | When the row's last full fetch started, less five minutes: a margin for a host clock that runs ahead of GitHub's. `1970-01-01T00:00:00+00:00` until a full fetch has succeeded. Never `NULL`. |

#### readmes

One row per repo whose README was looked up, written by `update` and
`fetch readme`.

| Column | Type | Default | Notes |
| --- | --- | --- | --- |
| `repo_url` | TEXT |  | The repo's `url` in `repositories`. Primary key. Never `NULL`. |
| `content` | TEXT |  | The README's text. `NULL` when the repo has none. |
| `fetched_at` | TEXT |  | When the README was last looked up. Never `NULL`. |

#### branches

One row per branch of a local clone, so it describes clones, not GitHub. Every
repo with a clone is covered, owned or not. Written by `local scan`, which
replaces a repo's rows each time; with clones on several hosts, a repo's rows
are those of the host that scanned it last.

| Column | Type | Default | Notes |
| --- | --- | --- | --- |
| `repo_url` | TEXT |  | The repo's `url` in `repositories`. Primary key with `name`. Never `NULL`. |
| `name` | TEXT |  | The local branch's name. Primary key with `repo_url`. Never `NULL`. |
| `is_default` | BOOLEAN | 0 | `1` for the branch the clone's `origin/HEAD` points to, else `0`. |
| `last_commit_sha` | TEXT |  | The full SHA of the branch's newest commit. |
| `commit_count` | INTEGER | 0 | The number of commits reachable from the branch. |

#### commits

One row per commit, read from local clones like `branches`, but for owned
repos only: any commits held for other repos are deleted on each scan. Written
by `local scan`.

| Column | Type | Default | Notes |
| --- | --- | --- | --- |
| `repo_url` | TEXT |  | The repo's `url` in `repositories`. Primary key with `sha`. Never `NULL`. |
| `sha` | TEXT |  | The commit's full SHA. Primary key with `repo_url`. Never `NULL`. |
| `branch` | TEXT |  | A local branch that holds the commit: the default branch when it does, else another (the last by name when several do). `NULL` for a commit no local branch holds, such as one only on a remote branch or a tag. |
| `author_name` | TEXT |  | The author's name, as recorded in the commit. |
| `author_email` | TEXT |  | The author's email, as recorded in the commit. |
| `committed_at` | TEXT |  | When the commit was made: git's committer date, ISO 8601 with its offset. Never `NULL`. |
| `message` | TEXT |  | The commit's subject line. |

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run pyrefly check
```

The tests make no network calls: GitHub is stood in for by small fakes, and
local scans run against git repos made in a temporary directory.

## License

[MIT](https://github.com/gitronald/repohub/blob/main/LICENSE)
