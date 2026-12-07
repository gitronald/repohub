"""Tests for the fetch flow, with the GitHub client replaced by a fake."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from repohub import fetch as fetch_module
from repohub.config import Config
from repohub.db import (
    get_all_repositories,
    get_connection,
    init_db,
    now_iso,
    upsert_commit,
)
from repohub.dump import write_dump
from repohub.fetch import (
    RETRY_STAMP,
    fetch_commit_stats,
    fetch_languages,
    fetch_readmes,
    fetch_repos,
    fetch_single_repo,
    needs_full_fetch,
    refresh,
)


@pytest.mark.parametrize(
    ("pushed_at", "fetched_at", "expected"),
    [
        ("2026-01-02T00:00:00+00:00", None, True),
        (None, None, True),
        (None, "2026-01-01T00:00:00+00:00", False),
        ("2026-01-02T00:00:00+00:00", "2026-01-01T00:00:00+00:00", True),
        ("2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00", False),
        ("2026-01-01T00:00:00Z", "2026-01-01T00:00:00+00:00", False),
        # A repo never fetched in full is due, pushed to or not.
        (None, RETRY_STAMP, True),
        # A naive stamp is read as UTC.
        ("2026-01-02T00:00:00", "2026-01-01T00:00:00+00:00", True),
    ],
)
def test_needs_full_fetch(pushed_at, fetched_at, expected):
    assert needs_full_fetch(pushed_at, fetched_at) is expected


@dataclass
class FakeRepo:
    """The parts of a PyGithub Repository the fetch reads."""

    owner_login: str
    name: str
    pushed_at: str | None

    @property
    def full_name(self) -> str:
        return f"{self.owner_login}/{self.name}"

    @property
    def html_url(self) -> str:
        return f"https://github.com/{self.full_name}"


@dataclass
class FakeClient:
    """Counts the expensive calls so tests can assert they were skipped."""

    listing: list[tuple[FakeRepo, str]]
    full_calls: list[str] = field(default_factory=list)
    light_calls: list[str] = field(default_factory=list)
    fail_light: set[str] = field(default_factory=set)
    fail_full: set[str] = field(default_factory=set)
    fail_stats: set[str] = field(default_factory=set)
    fail_readme: set[str] = field(default_factory=set)
    fail_languages: set[str] = field(default_factory=set)
    language_calls: list[str] = field(default_factory=list)
    languages: dict[str, int] = field(
        # GitHub answers largest first; this order is not the stored one.
        default_factory=lambda: {"HTML": 300, "Python": 1200, "CSS": 300}
    )
    committers: int = 2
    sees_private: bool = True
    push_during_full: bool = False
    # (full_name, lazy) for each repo lookup, so a test can see which were lazy.
    lookups: list[tuple[str, bool]] = field(default_factory=list)

    def list_repos(self, username: str, owner_only: bool = False):
        if owner_only:
            owned = [(r, a) for r, a in self.listing if a == "owner"]
            return owned, ["owner"], self.sees_private
        affiliations = ["owner", "organization_member", "collaborator"]
        return self.listing, affiliations, self.sees_private

    def get_repo(self, full_name: str, *, lazy: bool = False) -> FakeRepo:
        self.lookups.append((full_name, lazy))
        for repo, _ in self.listing:
            if repo.full_name == full_name:
                return repo
        raise RuntimeError(f"404 {full_name}")

    def get_repo_metadata_light(self, repo: FakeRepo) -> dict[str, Any]:
        self.light_calls.append(repo.full_name)
        if repo.full_name in self.fail_light:
            raise RuntimeError("502")
        return {
            "url": repo.html_url,
            "name": repo.name,
            "owner": repo.owner_login,
            "description": None,
            "homepage_url": None,
            "language": "Python",
            "license_spdx": None,
            "license_name": None,
            "topics": "",
            "stargazers_count": 1,
            "fork_count": 0,
            "open_issues_count": 0,
            "disk_usage_kb": 0,
            "is_fork": 0,
            "is_archived": 0,
            "is_private": 0,
            "is_template": 0,
            "parent_name_with_owner": None,
            "default_branch": "main",
            "created_at": "2025-01-01T00:00:00+00:00",
            "updated_at": repo.pushed_at,
            "pushed_at": repo.pushed_at,
        }

    def get_repo_metadata_full(
        self, repo: FakeRepo, light: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.full_calls.append(repo.full_name)
        if repo.full_name in self.fail_full:
            raise RuntimeError("rate limited")
        if self.push_during_full:
            repo.pushed_at = now_iso()
        return {
            **(light or self.get_repo_metadata_light(repo)),
            "subscribers_count": 3,
            "commit_count": 7,
            "last_commit": repo.pushed_at,
        }

    def get_commit_stats(self, repo: FakeRepo) -> dict[str, Any]:
        if repo.full_name in self.fail_stats:
            raise RuntimeError("502")
        return {
            "first_commit": "2025-01-01T00:00:00+00:00",
            "unique_committers": self.committers,
        }

    def get_readme_content(self, repo: FakeRepo) -> str | None:
        if repo.full_name in self.fail_readme:
            raise RuntimeError("502")
        return f"# {repo.name}"

    def get_languages(self, repo: FakeRepo) -> dict[str, int]:
        self.language_calls.append(repo.full_name)
        if repo.full_name in self.fail_languages:
            raise RuntimeError("502")
        return dict(self.languages)


@pytest.fixture
def config(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cfg = Config(github_user="testuser", data_dir=data_dir)
    init_db(cfg.db_path)
    return cfg


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient(
        listing=[
            (FakeRepo("testuser", "mine", "2026-01-01T00:00:00+00:00"), "owner"),
            (
                FakeRepo("someorg", "theirs", "2026-01-01T00:00:00+00:00"),
                "organization_member",
            ),
        ]
    )
    monkeypatch.setattr(fetch_module, "GitHubClient", lambda: client)
    return client


LANGUAGES_JSON = '{"Python": 1200, "CSS": 300, "HTML": 300}'
"""The fake's languages as stored: largest first, then by name."""


def _readmes(config: Config) -> dict[str, str | None]:
    with get_connection(config.db_path) as conn:
        rows = conn.execute("SELECT repo_url, content FROM readmes").fetchall()
    return {r["repo_url"]: r["content"] for r in rows}


def _rows(config: Config) -> dict[str, Any]:
    with get_connection(config.db_path) as conn:
        return {r["name"]: r for r in get_all_repositories(conn)}


def test_first_run_fetches_everything_in_full(config, fake):
    counts = fetch_repos(config, verbose=False)

    assert counts == {
        "total": 2,
        "changed": 2,
        "unchanged": 0,
        "failed": 0,
        "removed": 0,
    }
    assert sorted(fake.full_calls) == ["someorg/theirs", "testuser/mine"]
    rows = _rows(config)
    assert rows["mine"]["affiliation"] == "owner"
    assert rows["theirs"]["affiliation"] == "organization_member"
    assert rows["mine"]["commit_count"] == 7
    assert rows["mine"]["subscribers_count"] == 3
    assert rows["mine"]["unique_committers"] == 2


def test_watchers_are_unknown_until_a_full_fetch(config, fake):
    """The listing carries no watcher count, so a failed full fetch leaves NULL."""
    fake.fail_full.add("testuser/mine")

    fetch_repos(config, verbose=False)

    rows = _rows(config)
    assert rows["mine"]["subscribers_count"] is None
    assert rows["theirs"]["subscribers_count"] == 3


def test_full_fetch_reuses_the_light_metadata(config, fake):
    """A changed repo's topics are read once: the full call takes the light answer."""
    fetch_repos(config, verbose=False)

    assert sorted(fake.light_calls) == sorted(
        repo.full_name for repo, _ in fake.listing
    )


def test_second_run_skips_unchanged_repos(config, fake):
    fetch_repos(config, verbose=False)
    fake.full_calls.clear()

    counts = fetch_repos(config, verbose=False)

    assert counts["changed"] == 0
    assert counts["unchanged"] == 2
    assert fake.full_calls == []


def test_push_after_fetch_refetches_only_that_repo(config, fake):
    fetch_repos(config, verbose=False)
    fake.full_calls.clear()
    fake.listing[0][0].pushed_at = "2100-01-01T00:00:00+00:00"

    counts = fetch_repos(config, verbose=False)

    assert counts["changed"] == 1
    assert fake.full_calls == ["testuser/mine"]
    rows = _rows(config)
    # The light pass still refreshed the listing field on the unchanged repo
    # without touching its full-fetch columns.
    assert rows["theirs"]["commit_count"] == 7


def test_force_refetches_everything(config, fake):
    fetch_repos(config, verbose=False)
    fake.full_calls.clear()

    counts = fetch_repos(config, verbose=False, force=True)

    assert counts["changed"] == 2
    assert len(fake.full_calls) == 2


def test_owner_only_run_keeps_affiliated_rows(config, fake):
    fetch_repos(config, verbose=False)

    counts = fetch_repos(config, verbose=False, owner_only=True)

    assert counts == {
        "total": 1,
        "changed": 0,
        "unchanged": 1,
        "failed": 0,
        "removed": 0,
    }
    with get_connection(config.db_path) as conn:
        names = sorted(r["name"] for r in get_all_repositories(conn))
    assert names == ["mine", "theirs"]


def test_repo_gone_from_github_is_removed(config, fake):
    fetch_repos(config, verbose=False)
    del fake.listing[1]

    counts = fetch_repos(config, verbose=False)

    assert counts["removed"] == 1
    with get_connection(config.db_path) as conn:
        names = [r["name"] for r in get_all_repositories(conn)]
    assert names == ["mine"]


def test_refresh_runs_fetch_scan_and_dump(config, fake, tmp_path, monkeypatch):
    scanned: list[Path] = []

    def fake_scan(db_path, repos_dir, verbose=False):
        scanned.append(repos_dir)
        return {"scanned": 0, "skipped": 0, "total_commits": 0, "total_branches": 0}

    monkeypatch.setattr("repohub.scan.scan_local", fake_scan)
    repos_dir = tmp_path / "repos"

    path = refresh(config, repos_dir, verbose=False)

    assert scanned == [repos_dir]
    assert path == config.db_path.with_name("repos.sql")
    assert path.exists()
    assert not config.csv_path.exists()


def test_refresh_loads_an_existing_dump_first(config, fake, tmp_path, monkeypatch):
    """A commit only the dump holds survives a refresh that rewrites the dump."""

    def fake_scan(db_path, repos_dir, verbose=False):
        return {"scanned": 0, "skipped": 0, "total_commits": 0, "total_branches": 0}

    monkeypatch.setattr("repohub.scan.scan_local", fake_scan)
    path = refresh(config, tmp_path / "repos", verbose=False)
    with get_connection(config.db_path) as conn:
        url = conn.execute(
            "SELECT url FROM repositories WHERE affiliation = 'owner'"
        ).fetchone()[0]
        upsert_commit(
            conn,
            {
                "repo_url": url,
                "sha": "a" * 40,
                "branch": "main",
                "author_name": "Jane Doe",
                "author_email": "jane@example.com",
                "committed_at": "2024-01-01T00:00:00+00:00",
                "message": "first line",
            },
        )
        conn.commit()
    write_dump(config.db_path)
    config.db_path.unlink()

    refresh(config, tmp_path / "repos", verbose=False)

    assert "a" * 40 in path.read_text()


def test_stat_gap_is_fetched_again_without_a_push(config, fake):
    """A repo with commits and no contributors counted is due until it has some."""
    fake.committers = 0
    fetch_repos(config, verbose=False)
    fake.full_calls.clear()
    fake.committers = 2

    counts = fetch_repos(config, verbose=False)

    assert counts["changed"] == 2
    assert sorted(fake.full_calls) == ["someorg/theirs", "testuser/mine"]
    assert _rows(config)["mine"]["unique_committers"] == 2

    fake.full_calls.clear()
    assert fetch_repos(config, verbose=False)["unchanged"] == 2
    assert fake.full_calls == []


def test_stat_gap_is_left_alone_when_stats_are_skipped(config, fake):
    fake.committers = 0
    fetch_repos(config, verbose=False)
    fake.full_calls.clear()

    counts = fetch_repos(config, verbose=False, skip_stats=True)

    assert counts["unchanged"] == 2
    assert fake.full_calls == []


def test_failed_full_fetch_is_retried_next_run(config, fake):
    """An API error during the full fetch leaves the repo due, not fetched."""
    fake.fail_full.add("testuser/mine")

    counts = fetch_repos(config, verbose=False)
    assert counts["failed"] == 1
    assert counts["changed"] == 1
    rows = _rows(config)
    assert rows["mine"]["commit_count"] == 0  # light row only

    fake.fail_full.clear()
    fake.full_calls.clear()
    counts = fetch_repos(config, verbose=False)
    assert counts["failed"] == 0
    assert fake.full_calls == ["testuser/mine"]


def test_failed_full_fetch_of_a_repo_never_pushed_to_is_retried(config, fake):
    """An empty new repo has no push to compare: its failed fetch is still due."""
    fake.listing.append((FakeRepo("testuser", "empty", None), "owner"))
    fake.fail_full.add("testuser/empty")
    fetch_repos(config, verbose=False)
    fake.fail_full.clear()
    fake.full_calls.clear()

    counts = fetch_repos(config, verbose=False)

    assert fake.full_calls == ["testuser/empty"]
    assert counts["changed"] == 1
    assert _rows(config)["empty"]["fetched_at"] != RETRY_STAMP


def test_failed_stats_keeps_previous_fetched_at(config, fake):
    """A stats error after a good run rolls fetched_at back so it is retried."""
    fetch_repos(config, verbose=False)
    with get_connection(config.db_path) as conn:
        before = get_all_repositories(conn)[0]["fetched_at"]
    fake.listing[0][0].pushed_at = "2100-01-01T00:00:00+00:00"
    fake.fail_stats.add("testuser/mine")

    counts = fetch_repos(config, verbose=False)
    assert counts["failed"] == 1
    rows = _rows(config)
    assert rows["mine"]["fetched_at"] == before
    assert rows["mine"]["commit_count"] == 7  # the metadata that did arrive

    fake.fail_stats.clear()
    fake.full_calls.clear()
    assert fetch_repos(config, verbose=False)["changed"] == 1
    assert fake.full_calls == ["testuser/mine"]


def test_push_during_run_is_caught_next_run(config, fake):
    """fetched_at is the run start, so a push landing mid-run reads as newer."""
    fake.push_during_full = True
    fetch_repos(config, verbose=False)
    fake.push_during_full = False
    fake.full_calls.clear()

    counts = fetch_repos(config, verbose=False)

    assert counts["changed"] == 2
    assert len(fake.full_calls) == 2


def test_push_during_a_single_repo_fetch_is_caught_next_run(config, fake):
    """`update --repo` stamps the fetch before it reads the repo, not after."""
    fake.push_during_full = True
    fetch_single_repo(config, "testuser/mine", verbose=False)
    fake.push_during_full = False
    fake.full_calls.clear()

    fetch_repos(config, verbose=False)

    assert "testuser/mine" in fake.full_calls


def test_push_is_caught_when_this_clock_runs_ahead_of_githubs(config, fake):
    """A push just after a run, stamped by a clock a minute behind, is still due."""
    fetch_repos(config, verbose=False)
    fake.full_calls.clear()
    behind = datetime.now(UTC) - timedelta(minutes=1)
    fake.listing[0][0].pushed_at = behind.isoformat()

    fetch_repos(config, verbose=False)

    assert fake.full_calls == ["testuser/mine"]


def test_deletion_scoped_to_affiliations_the_listing_covered(config, fake):
    """A listing that covered only owned repos must not delete affiliated rows."""
    fetch_repos(config, verbose=False)
    fake.listing = [fake.listing[0]]
    fake.list_repos = lambda username, owner_only=False: (
        fake.listing,
        ["owner"],
        True,
    )

    counts = fetch_repos(config, verbose=False)

    assert counts["removed"] == 0
    with get_connection(config.db_path) as conn:
        names = sorted(r["name"] for r in get_all_repositories(conn))
    assert names == ["mine", "theirs"]


def test_fetch_output_off_a_terminal_is_one_line_per_repo(config, fake, capsys):
    """Piped or logged output keeps the per-repo lines, errors included."""
    fake.fail_stats.add("someorg/theirs")

    fetch_repos(config, verbose=True)

    assert capsys.readouterr().out.splitlines() == [
        "[1/2] testuser/mine... ok",
        "[2/2] someorg/theirs... stats error: 502 (will retry)",
    ]


def test_fetch_single_repo_writes_metadata_stats_readme_and_languages(config, fake):
    metadata = fetch_single_repo(config, "testuser/mine", verbose=False)

    assert metadata["affiliation"] == "owner"
    row = _rows(config)["mine"]
    assert row["commit_count"] == 7
    assert row["unique_committers"] == 2
    assert row["languages"] == LANGUAGES_JSON
    assert _readmes(config) == {"https://github.com/testuser/mine": "# mine"}


def test_fetch_single_repo_other_owner_is_collaborator(config, fake):
    metadata = fetch_single_repo(config, "someorg/theirs", verbose=False)

    assert metadata["affiliation"] == "collaborator"
    assert _rows(config)["theirs"]["affiliation"] == "collaborator"


def test_fetch_single_repo_keeps_stored_affiliation(config, fake):
    fetch_repos(config, verbose=False)

    metadata = fetch_single_repo(config, "someorg/theirs", verbose=False)

    assert metadata["affiliation"] == "organization_member"
    assert _rows(config)["theirs"]["affiliation"] == "organization_member"


def test_fetch_single_repo_skip_flags(config, fake):
    fetch_single_repo(
        config,
        "testuser/mine",
        verbose=False,
        skip_stats=True,
        skip_readmes=True,
        skip_languages=True,
    )

    assert _rows(config)["mine"]["unique_committers"] == 0
    assert _readmes(config) == {}
    assert _rows(config)["mine"]["languages"] is None
    assert fake.language_calls == []


def test_fetch_single_repo_unknown_repo_raises(config, fake):
    with pytest.raises(RuntimeError, match="404"):
        fetch_single_repo(config, "testuser/missing", verbose=False)
    assert _rows(config) == {}


def test_fetch_commit_stats_updates_every_repo(config, fake):
    fetch_repos(config, verbose=False, skip_stats=True)
    assert all(r["unique_committers"] == 0 for r in _rows(config).values())

    assert fetch_commit_stats(config, verbose=False) == {"total": 2, "failed": 0}

    assert all(r["unique_committers"] == 2 for r in _rows(config).values())


def test_fetch_commit_stats_error_skips_only_that_repo(config, fake, capsys):
    fetch_repos(config, verbose=False, skip_stats=True)
    fake.fail_stats.add("someorg/theirs")

    assert fetch_commit_stats(config, verbose=True) == {"total": 2, "failed": 1}

    rows = _rows(config)
    assert rows["mine"]["unique_committers"] == 2
    assert rows["theirs"]["unique_committers"] == 0
    assert "error: 502" in capsys.readouterr().out


def test_interrupted_fetch_of_one_kind_keeps_the_repos_already_done(config, fake):
    """Each repo is committed as it finishes, as in a full fetch."""

    class Stop(BaseException):
        pass

    def stop(repo):
        if repo.full_name == "someorg/theirs":
            raise Stop
        return original(repo)

    fetch_repos(config, verbose=False, skip_stats=True)
    original = fake.get_commit_stats
    fake.get_commit_stats = stop

    with pytest.raises(Stop):
        fetch_commit_stats(config, verbose=False)

    assert _rows(config)["mine"]["unique_committers"] == 2


def test_fetch_readmes_stores_every_readme(config, fake):
    fetch_repos(config, verbose=False, skip_readmes=True)
    assert _readmes(config) == {}

    assert fetch_readmes(config, verbose=False) == {"total": 2, "failed": 0}

    assert _readmes(config) == {
        "https://github.com/testuser/mine": "# mine",
        "https://github.com/someorg/theirs": "# theirs",
    }


def test_fetch_readmes_error_skips_only_that_repo(config, fake, capsys):
    fetch_repos(config, verbose=False, skip_readmes=True)
    fake.fail_readme.add("testuser/mine")

    assert fetch_readmes(config, verbose=True) == {"total": 2, "failed": 1}

    assert _readmes(config) == {"https://github.com/someorg/theirs": "# theirs"}
    assert "error: 502" in capsys.readouterr().out


def test_full_fetch_stores_languages(config, fake):
    fetch_repos(config, verbose=False)

    rows = _rows(config)
    assert rows["mine"]["languages"] == LANGUAGES_JSON
    assert rows["theirs"]["languages"] == LANGUAGES_JSON


def test_repo_with_no_code_stores_an_empty_object(config, fake):
    """`{}` is a fetched repo with no code; NULL is one never fetched."""
    fake.languages = {}

    fetch_repos(config, verbose=False)

    assert _rows(config)["mine"]["languages"] == "{}"


def test_unchanged_repo_makes_no_languages_call(config, fake):
    fetch_repos(config, verbose=False)
    fake.language_calls.clear()
    fake.listing[0][0].pushed_at = "2100-01-01T00:00:00+00:00"

    fetch_repos(config, verbose=False)

    assert fake.language_calls == ["testuser/mine"]


def test_failed_languages_keeps_previous_fetched_at(config, fake):
    """A languages error leaves the repo due, with the languages it had."""
    fetch_repos(config, verbose=False)
    before = _rows(config)["mine"]["fetched_at"]
    fake.listing[0][0].pushed_at = "2100-01-01T00:00:00+00:00"
    fake.fail_languages.add("testuser/mine")
    fake.languages = {"Rust": 9}

    counts = fetch_repos(config, verbose=False)
    assert counts["failed"] == 1
    row = _rows(config)["mine"]
    assert row["fetched_at"] == before
    assert row["languages"] == LANGUAGES_JSON

    fake.fail_languages.clear()
    fake.language_calls.clear()
    assert fetch_repos(config, verbose=False)["changed"] == 1
    assert fake.language_calls == ["testuser/mine"]
    assert _rows(config)["mine"]["languages"] == '{"Rust": 9}'


def test_failed_languages_on_a_new_repo_is_retried(config, fake, capsys):
    fake.fail_languages.add("testuser/mine")

    counts = fetch_repos(config, verbose=True)

    assert counts["failed"] == 1
    assert "languages error: 502 (will retry)" in capsys.readouterr().out
    assert _rows(config)["mine"]["languages"] is None
    fake.fail_languages.clear()
    assert fetch_repos(config, verbose=False)["changed"] == 1
    assert _rows(config)["mine"]["languages"] == LANGUAGES_JSON


def test_skip_languages_keeps_stored_languages(config, fake):
    fetch_repos(config, verbose=False)
    fake.language_calls.clear()
    fake.languages = {"Rust": 9}

    counts = fetch_repos(config, verbose=False, force=True, skip_languages=True)

    assert counts["changed"] == 2
    assert fake.language_calls == []
    assert _rows(config)["mine"]["languages"] == LANGUAGES_JSON


def test_fetch_languages_fills_every_repo(config, fake):
    """It fills repos an incremental run leaves alone, and keeps their stamps."""
    fetch_repos(config, verbose=False)
    with get_connection(config.db_path) as conn:
        conn.execute("UPDATE repositories SET languages = NULL")
        conn.commit()
    before = {name: row["fetched_at"] for name, row in _rows(config).items()}
    assert fetch_repos(config, verbose=False)["unchanged"] == 2
    assert all(r["languages"] is None for r in _rows(config).values())

    assert fetch_languages(config, verbose=False) == {"total": 2, "failed": 0}

    rows = _rows(config)
    assert all(r["languages"] == LANGUAGES_JSON for r in rows.values())
    assert {name: row["fetched_at"] for name, row in rows.items()} == before


def test_fetch_languages_error_skips_only_that_repo(config, fake, capsys):
    fetch_repos(config, verbose=False, skip_languages=True)
    fake.fail_languages.add("someorg/theirs")

    assert fetch_languages(config, verbose=True) == {"total": 2, "failed": 1}

    rows = _rows(config)
    assert rows["mine"]["languages"] == LANGUAGES_JSON
    assert rows["theirs"]["languages"] is None
    assert "error: 502" in capsys.readouterr().out


def test_fetch_languages_looks_up_each_repo_lazily(config, fake):
    """The languages call is the backfill's only request per repo."""
    fetch_repos(config, verbose=False, skip_languages=True)
    fake.lookups.clear()

    assert fetch_languages(config, verbose=False) == {"total": 2, "failed": 0}

    assert sorted(fake.lookups) == [("someorg/theirs", True), ("testuser/mine", True)]


def test_fetch_readmes_looks_up_each_repo_in_full(config, fake):
    """A missing README is not an error, so a lazy repo would hide a deleted one."""
    fetch_repos(config, verbose=False, skip_readmes=True)
    fake.lookups.clear()

    fetch_readmes(config, verbose=False)

    assert fake.lookups and not any(lazy for _, lazy in fake.lookups)


def test_fetch_single_repo_skip_languages_alone(config, fake):
    """Each skip flag leaves out its own call and no other."""
    fetch_single_repo(config, "testuser/mine", verbose=False, skip_languages=True)

    row = _rows(config)["mine"]
    assert row["languages"] is None
    assert row["unique_committers"] == 2
    assert _readmes(config) == {"https://github.com/testuser/mine": "# mine"}


def test_fetch_single_repo_failure_on_a_new_repo_is_retried(config, fake, capsys):
    """A failed call must not stamp a new repo as fetched in full."""
    fake.fail_languages.add("testuser/mine")

    fetch_single_repo(config, "testuser/mine", verbose=True)

    assert "languages error: 502 (will retry)" in capsys.readouterr().out
    assert _rows(config)["mine"]["languages"] is None
    fake.fail_languages.clear()
    fake.full_calls.clear()
    assert fetch_repos(config, verbose=False)["changed"] == 2
    assert "testuser/mine" in fake.full_calls
    assert _rows(config)["mine"]["languages"] == LANGUAGES_JSON


def test_fetch_single_repo_failure_keeps_previous_fetched_at(config, fake):
    """A failed call on a known repo leaves its stamp and its languages as they were."""
    fetch_repos(config, verbose=False)
    before = _rows(config)["mine"]["fetched_at"]
    fake.fail_languages.add("testuser/mine")
    fake.languages = {"Rust": 9}

    fetch_single_repo(config, "testuser/mine", verbose=False)

    row = _rows(config)["mine"]
    assert row["fetched_at"] == before
    assert row["languages"] == LANGUAGES_JSON

    fake.fail_languages.clear()
    fetch_single_repo(config, "testuser/mine", verbose=False)
    row = _rows(config)["mine"]
    assert row["fetched_at"] > before
    assert row["languages"] == '{"Rust": 9}'


def test_skip_option_leaves_the_repo_due_for_a_full_fetch(config, fake):
    """A fetch that skipped a kind was not a full fetch, so the next run does one."""
    fetch_repos(config, verbose=False, skip_readmes=True)
    assert {r["fetched_at"] for r in _rows(config).values()} == {RETRY_STAMP}
    fake.full_calls.clear()

    counts = fetch_repos(config, verbose=False)

    assert counts["changed"] == 2
    assert sorted(fake.full_calls) == ["someorg/theirs", "testuser/mine"]
    assert RETRY_STAMP not in {r["fetched_at"] for r in _rows(config).values()}


def test_fetch_commit_stats_leaves_fetched_at_alone(config, fake):
    """Stats alone must not make a pushed repo look fetched in full."""
    fetch_repos(config, verbose=False)
    before = {name: row["fetched_at"] for name, row in _rows(config).items()}

    fetch_commit_stats(config, verbose=False)

    assert {name: row["fetched_at"] for name, row in _rows(config).items()} == before


def test_unreadable_listing_entry_deletes_nothing(config, fake):
    """A run that could not read every repo must not treat the rest as gone."""
    fetch_repos(config, verbose=False)
    fake.fail_light.add("someorg/theirs")

    counts = fetch_repos(config, verbose=False)

    assert counts["failed"] == 1
    assert counts["removed"] == 0
    assert sorted(_rows(config)) == ["mine", "theirs"]


def test_listing_without_private_repos_keeps_private_rows(config, fake):
    """Another account's listing shows public repos only: private rows stay."""
    fetch_repos(config, verbose=False)
    with get_connection(config.db_path) as conn:
        conn.execute("UPDATE repositories SET is_private = 1 WHERE name = 'mine'")
        conn.execute(
            "UPDATE repositories SET affiliation = 'owner', owner = 'testuser'"
        )
        conn.commit()
    fake.listing = []
    fake.sees_private = False
    fake.list_repos = lambda username, owner_only=False: (
        [(FakeRepo("testuser", "other", "2026-01-01T00:00:00+00:00"), "owner")],
        ["owner"],
        False,
    )

    counts = fetch_repos(config, verbose=False)

    assert counts["removed"] == 1
    assert sorted(_rows(config)) == ["mine", "other"]


def _list_as_another_account(fake, *names: str) -> None:
    """Make the fake answer as a listing of the account ``someone``."""
    listing = [
        (FakeRepo("someone", name, "2026-01-01T00:00:00+00:00"), "owner")
        for name in names
    ]
    fake.listing = listing
    fake.list_repos = lambda username, owner_only=False: (listing, ["owner"], False)


def test_listing_of_another_account_keeps_the_catalogs_own_rows(config, fake):
    """`update --user someone` lists none of the catalog's repos: they all stay."""
    fetch_repos(config, verbose=False)
    config.github_user = "someone"
    _list_as_another_account(fake, "theirs-too")

    counts = fetch_repos(config, verbose=False)

    assert counts["removed"] == 0
    assert sorted(_rows(config)) == ["mine", "theirs", "theirs-too"]
    assert "https://github.com/testuser/mine" in _readmes(config)


def test_listing_of_another_account_removes_that_accounts_gone_repos(config, fake):
    fetch_repos(config, verbose=False)
    config.github_user = "Someone"
    _list_as_another_account(fake, "kept", "gone")
    fetch_repos(config, verbose=False)
    _list_as_another_account(fake, "kept")

    counts = fetch_repos(config, verbose=False)

    assert counts["removed"] == 1
    assert sorted(_rows(config)) == ["kept", "mine", "theirs"]


def test_error_partway_keeps_the_repos_already_fetched(config, fake):
    """Each repo is committed as it finishes, so a crash loses only the rest."""

    class Stop(BaseException):
        pass

    def stop(repo, light=None):
        if repo.full_name == "someorg/theirs":
            raise Stop
        return original(repo, light)

    original = fake.get_repo_metadata_full
    fake.get_repo_metadata_full = stop

    with pytest.raises(Stop):
        fetch_repos(config, verbose=False)

    rows = _rows(config)
    assert rows["mine"]["commit_count"] == 7
    assert rows["mine"]["fetched_at"] != RETRY_STAMP


def test_refresh_twice_does_not_rebuild_from_its_own_dump(
    config, fake, tmp_path, monkeypatch, capsys
):
    def fake_scan(db_path, repos_dir, verbose=False):
        return {"scanned": 0, "skipped": 0, "total_commits": 0, "total_branches": 0}

    monkeypatch.setattr("repohub.scan.scan_local", fake_scan)
    refresh(config, tmp_path / "repos", verbose=False)
    capsys.readouterr()

    refresh(config, tmp_path / "repos", verbose=False)

    assert "already matches the dump" in capsys.readouterr().out


@pytest.fixture
def cli(config, fake, monkeypatch):
    """Run a command against the fake client and the test's data directory."""
    from typer.testing import CliRunner

    from repohub.cli import app
    from repohub.config import set_data_dir

    monkeypatch.setenv("REPOHUB_DATA_DIR", str(config.data_dir))
    monkeypatch.setenv("GITHUB_USER", "testuser")
    set_data_dir(None)
    return lambda *args: CliRunner().invoke(app, list(args))


def test_update_command_exits_1_when_a_repo_failed(cli, fake):
    fake.fail_stats.add("testuser/mine")

    result = cli("update", "--quiet")

    assert result.exit_code == 1
    assert "1 failed" in result.output
    assert "Update complete." not in result.output


def test_update_command_exits_0_when_every_repo_was_fetched(cli):
    result = cli("update", "--quiet")

    assert result.exit_code == 0, result.output
    assert "Update complete." in result.output


def test_update_repo_command_exits_1_when_a_detail_failed(cli, fake):
    fake.fail_readme.add("testuser/mine")

    result = cli("update", "--repo", "mine")

    assert result.exit_code == 1
    assert "readme error" in result.output
    assert "Update complete." not in result.output


@pytest.mark.parametrize(
    ("kind", "failing"),
    [
        ("stats", "fail_stats"),
        ("readme", "fail_readme"),
        ("languages", "fail_languages"),
    ],
)
def test_fetch_command_exits_1_when_a_repo_failed(cli, fake, kind, failing):
    assert cli("update", "--quiet").exit_code == 0
    getattr(fake, failing).add("testuser/mine")

    result = cli("fetch", kind, "--quiet")

    assert result.exit_code == 1
    assert "1 of 2 repos failed" in result.output
    assert "Done." not in result.output


def test_refresh_command_exits_0_when_a_repo_failed(cli, fake, tmp_path, monkeypatch):
    """A scheduled refresh goes on to its dump: the repo is retried next run."""
    monkeypatch.setattr(
        "repohub.scan.scan_local",
        lambda db_path, repos_dir, verbose=False: {"scanned": 0, "skipped": 0},
    )
    fake.fail_stats.add("testuser/mine")

    result = cli("refresh", "--quiet", "--repos-dir", str(tmp_path))

    assert result.exit_code == 0, result.output
    assert "1 failed" in result.output
    assert "Wrote" in result.output
