"""Tests for the GitHub client, with the PyGithub repository replaced by a stub."""

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from github.GithubException import GithubException

from repohub.github_api import GitHubClient


class StubRepo:
    """Answers the languages call as PyGithub does."""

    def __init__(self, answer: dict[str, Any]):
        self.answer = answer

    def get_languages(self) -> dict[str, Any]:
        return self.answer


def test_get_languages_drops_the_url_pygithub_adds():
    """PyGithub puts the request URL into every JSON object it reads."""
    repo: Any = StubRepo(
        {
            "Python": 156577,
            "CSS": 10755,
            "url": "https://api.github.com/repos/testuser/testrepo/languages",
        }
    )

    assert GitHubClient(token="t").get_languages(repo) == {
        "Python": 156577,
        "CSS": 10755,
    }


def test_get_languages_keeps_integer_sizes_only():
    repo: Any = StubRepo({"Python": 10, "flag": True, "ratio": 0.5, "note": None})

    assert GitHubClient(token="t").get_languages(repo) == {"Python": 10}


def test_get_languages_of_a_repo_with_no_code_is_empty():
    repo: Any = StubRepo(
        {"url": "https://api.github.com/repos/testuser/empty/languages"}
    )

    assert GitHubClient(token="t").get_languages(repo) == {}


class StubCommits:
    """A commits listing: ``totalCount`` and pages of 30, oldest last."""

    def __init__(self, dates: list[str] | None = None, error: int | None = None):
        self.dates = dates or []
        self.error = error

    @property
    def totalCount(self) -> int:
        if self.error is not None:
            raise GithubException(self.error, {"message": "stub"})
        return len(self.dates)

    def get_page(self, page: int) -> list[Any]:
        return [
            SimpleNamespace(
                commit=SimpleNamespace(
                    committer=SimpleNamespace(date=datetime.fromisoformat(date))
                )
            )
            for date in self.dates[page * 30 : (page + 1) * 30]
        ]


class StubStatsRepo:
    """Answers the commits and contributors calls as PyGithub does."""

    def __init__(self, commits: StubCommits, contributors: int = 0):
        self.commits = commits
        self.contributors = contributors
        self.contributor_args: list[Any] = []

    def get_commits(self) -> StubCommits:
        return self.commits

    def get_contributors(self, anon: Any = None) -> list[object]:
        self.contributor_args.append(anon)
        return [object() for _ in range(self.contributors)]


def test_get_commit_stats_counts_anonymous_contributors():
    """Authors linked to no GitHub account count: GitHub omits them unless asked."""
    dates = [f"2025-01-01T00:00:{n:02d}+00:00" for n in range(31, 0, -1)]
    repo: Any = StubStatsRepo(StubCommits(dates), contributors=2)

    stats = GitHubClient(token="t").get_commit_stats(repo)

    assert repo.contributor_args == ["true"]
    assert stats == {
        "first_commit": "2025-01-01T00:00:01+00:00",
        "unique_committers": 2,
    }


def test_get_commit_stats_of_an_empty_repo_is_empty():
    """GitHub answers 409 to the commits call on a repo with no commits."""
    repo: Any = StubStatsRepo(StubCommits(error=409))

    stats = GitHubClient(token="t").get_commit_stats(repo)

    assert stats == {"first_commit": None, "unique_committers": 0}
    assert repo.contributor_args == []


def test_get_commit_stats_raises_other_errors():
    """A failed call raises, so the fetch leaves the repo due for a retry."""
    repo: Any = StubStatsRepo(StubCommits(error=502))

    with pytest.raises(GithubException):
        GitHubClient(token="t").get_commit_stats(repo)


def test_pygithub_info_notices_are_quiet():
    """PyGithub's INFO logging, such as its redirect notice, stays off the terminal."""
    import logging

    import repohub.github_api  # noqa: F401  (the import sets the level)

    logger = logging.getLogger("github.Requester")
    assert not logger.isEnabledFor(logging.INFO)
    assert logger.isEnabledFor(logging.WARNING)


def test_pygithub_rate_limit_notices_are_shown():
    """A wait for the rate limit can last an hour, so its notice is not hidden."""
    import logging

    import repohub.github_api  # noqa: F401  (the import sets the level)

    assert logging.getLogger("github.GithubRetry").isEnabledFor(logging.INFO)
    # Enabled is not enough: without a stream handler the notice goes nowhere,
    # and with two it prints twice.
    handlers = logging.getLogger("github").handlers
    assert [type(h) for h in handlers].count(logging.StreamHandler) == 1


class StubAccount:
    """The token's own account: lists repos by affiliation."""

    def __init__(self, login: str):
        self.login = login
        self.asked: list[str | None] = []

    def get_repos(self, affiliation: str | None = None, sort: str | None = None):
        self.asked.append(affiliation)
        return []


class StubOtherUser:
    """Any other account: one listing, public repos only."""

    def get_repos(self, sort: str | None = None):
        return []


class StubGithub:
    def __init__(self, me: StubAccount):
        self.me = me

    def get_user(self, login: str | None = None):
        return self.me if login is None else StubOtherUser()


def _client_as(monkeypatch, login: str) -> tuple[GitHubClient, StubAccount]:
    import repohub.github_api as module

    monkeypatch.setattr(module, "AuthenticatedUser", StubAccount)
    client = GitHubClient(token="t")
    me = StubAccount(login)
    client.client = StubGithub(me)  # type: ignore[assignment]
    return client, me


def test_list_repos_matches_the_account_without_regard_to_case(monkeypatch):
    """GITHUB_USER in another case is still the token's account, private repos too."""
    client, me = _client_as(monkeypatch, "testuser")

    _, affiliations, sees_private = client.list_repos("TestUser")

    assert affiliations == ["owner", "organization_member", "collaborator"]
    assert me.asked == affiliations
    assert sees_private is True


def test_list_repos_of_another_account_cannot_see_private_repos(monkeypatch):
    client, me = _client_as(monkeypatch, "testuser")

    _, affiliations, sees_private = client.list_repos("someone")

    assert affiliations == ["owner"]
    assert me.asked == []
    assert sees_private is False


class StubLazyAccount:
    """What PyGithub hands back for the token's account before any request.

    Reading ``login`` is the request, and with no token GitHub answers 401.
    """

    @property
    def login(self) -> str:
        raise GithubException(401, {"message": "Requires authentication"}, None)


class StubAnonymousGithub:
    def get_user(self, login: str | None = None):
        return StubLazyAccount() if login is None else StubOtherUser()


def test_list_repos_without_a_token_lists_the_named_account(monkeypatch):
    """With no token there is no account to ask after: the named one is listed."""
    import repohub.github_api as module

    monkeypatch.setattr(module, "AuthenticatedUser", StubLazyAccount)
    client = GitHubClient()
    assert client.token is None
    client.client = StubAnonymousGithub()  # type: ignore[assignment]

    listing, affiliations, sees_private = client.list_repos("someone")

    assert listing == []
    assert affiliations == ["owner"]
    assert sees_private is False


class StubReadmeRepo:
    def __init__(self, status: int):
        self.status = status

    def get_readme(self):
        from github.GithubException import UnknownObjectException

        if self.status == 404:
            raise UnknownObjectException(404, {"message": "stub"})
        raise GithubException(self.status, {"message": "stub"})


def test_readme_of_a_repo_without_one_is_none():
    repo: Any = StubReadmeRepo(404)

    assert GitHubClient(token="t").get_readme_content(repo) is None


def test_readme_request_that_fails_raises():
    """A failed request must not read as "no README" and blank a stored one."""
    repo: Any = StubReadmeRepo(502)

    with pytest.raises(GithubException):
        GitHubClient(token="t").get_readme_content(repo)


class StubLatinReadmeRepo:
    """A repo whose README is not UTF-8."""

    def get_readme(self):
        class Readme:
            decoded_content = b"caf\xe9"

        return Readme()


def test_readme_that_is_not_utf8_is_read_with_replacements():
    """Otherwise the repo would fail, and be fetched in full again, on every run."""
    repo: Any = StubLatinReadmeRepo()

    assert GitHubClient(token="t").get_readme_content(repo) == "caf\ufffd"


class StubListedRepo:
    """A repo as the listing returns it; reading ``parent`` costs a request."""

    html_url = "https://github.com/testuser/testrepo"
    name = "testrepo"
    owner = SimpleNamespace(login="testuser")
    description = homepage = language = license = None
    topics = ["python", "testing"]
    stargazers_count = forks_count = open_issues_count = size = 0
    archived = private = is_template = False
    default_branch = "main"
    created_at = updated_at = pushed_at = None

    def __init__(self, fork: bool):
        self.fork = fork
        self.parent_reads = 0

    @property
    def parent(self):
        self.parent_reads += 1
        return SimpleNamespace(full_name="upstream/testrepo")


def test_light_metadata_reads_the_parent_of_forks_only():
    client = GitHubClient(token="t")
    plain: Any = StubListedRepo(fork=False)
    fork: Any = StubListedRepo(fork=True)

    assert client.get_repo_metadata_light(plain)["parent_name_with_owner"] is None
    assert plain.parent_reads == 0
    light = client.get_repo_metadata_light(fork)
    assert light["parent_name_with_owner"] == "upstream/testrepo"
    assert light["topics"] == "python;testing"


class StubFullRepo(StubListedRepo):
    """A repo with one branch of two commits and four watchers."""

    subscribers_count = 4

    def get_branches(self) -> list[Any]:
        return [SimpleNamespace(name="main")]

    def get_commits(self, sha: str | None = None) -> Any:
        commit = SimpleNamespace(
            commit=SimpleNamespace(
                committer=SimpleNamespace(date=datetime.fromisoformat("2025-01-02"))
            )
        )
        return SimpleNamespace(totalCount=2) if sha else [commit]


def test_full_metadata_reads_watchers_from_subscribers_count():
    """``watchers_count`` in the API is the star count, so it is not read."""
    repo: Any = StubFullRepo(fork=False)

    metadata = GitHubClient(token="t").get_repo_metadata_full(repo)

    assert metadata["subscribers_count"] == 4
    assert metadata["commit_count"] == 2
    assert metadata["last_commit"] == "2025-01-02T00:00:00"
    assert "watchers_count" not in metadata
