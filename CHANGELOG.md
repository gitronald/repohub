# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.14.0] - 2026-12-30

### Changed

- `repohub -V` is the short form of `--version`. `-v` is no longer accepted.
- `repohub --version` prints plain text, with no color on a terminal.
- PyGithub 2.11 or newer is required.

## [0.13.1] - 2026-12-07

### Added

- repohub is on PyPI: `uv tool install repohub` or `pip install repohub`.
- A run without a token: with `GITHUB_USER` or `--user` naming the account, the
  public repos of that account are cataloged, within GitHub's 60 requests an
  hour. It used to stop with a 401 error.
- A wait for GitHub's rate limit to reset is announced as it starts. It used to
  be silent for up to an hour.

### Changed

- `update` and `fetch stats`, `fetch readme`, and `fetch languages` exit 1 when
  a repo could not be fetched, and no longer end on "Update complete." or
  "Done." as if every repo had been. `refresh` still exits 0 and counts the
  failures in its summary, so a scheduled refresh goes on to write its dump.
- `local scan` and `refresh` exit 1 when the repos directory does not exist,
  as `local status` does, in place of reporting 0 repos scanned.
- `load` refuses a `repos.sql` that is empty, cut short, not SQL, or not UTF-8,
  and a `repos.db` it cannot read, with an error that names the file. A dump
  cut short before its last line used to build an empty database.
- `load` copies the rebuilt database into `repos.db` in one transaction
  in place of renaming a new file over it, so a command that has the database
  open at the time keeps writing to the file that is read afterwards.
- `local scan` matches a clone to its repo by any form of GitHub remote
  (`ssh://git@github.com/...`, a URL with a user in it, a trailing `/`) and
  without regard to case. Such clones used to be skipped.
- `local scan` leaves out the commits `git notes` keeps under `refs/notes`.
- `fetched_at` is the time a fetch started, less five minutes, so a push is
  not missed when the host's clock runs ahead of GitHub's. `update --repo`
  takes it before it reads the repo, not after.
- `fetch stats`, `fetch readme`, and `fetch languages` save each repo as it
  finishes, so an interrupted run keeps the repos already done.
- Writing a large `repos.sql` takes less memory, and a scan walks each clone's
  history fewer times.
- The oldest supported `typer` is 0.16.0 and the oldest `pyyaml` is 6.0.3:
  the suite fails on older `typer`, and older `pyyaml` does not install on
  Python 3.14.

### Fixed

- `update --user <other account>` deleted the configured account's public
  repos from the catalog, with their READMEs, commits, and branches. A listing
  of another account now removes that account's repos only.
- `local scan` and `refresh` stopped with an error on a commit whose author or
  message is not UTF-8. Such bytes are now replaced.
- A branch named like a file or directory at the top of the repo was counted
  as holding 0 commits, and its commits were labelled with another branch.
- A new repo with no push date whose first fetch failed was never fetched
  again.
- `topics import` stopped with an error on a CSV that starts with a byte-order
  mark, as a spreadsheet's UTF-8 export does.
- A NUL character in a README or a commit cut the text short in `repos.sql`.
  NUL characters are now left out when the text is stored.
- A README that is not UTF-8 made its repo fail, and be fetched in full again,
  on every run.

## [0.13.0] - 2026-12-06

### Added

- First public release.
