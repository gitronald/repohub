"""GitHub API client using PyGithub."""

import logging
import os
from pathlib import Path
from typing import Any

import yaml
from github import Auth, Github
from github.AuthenticatedUser import AuthenticatedUser
from github.GithubException import GithubException, UnknownObjectException
from github.Repository import Repository

from .db import AFFILIATIONS

# PyGithub leaves its log output to the application (since 2.11), and repohub
# wants it on stderr: the retry logic says at INFO that it is waiting for the
# rate limit to reset, which can take an hour, and warnings and errors should
# show too. Only the requester is quieted, since its notices, such as "Following
# Github server redirection" for a renamed repo, land in the middle of a
# progress line.
_pygithub_logger = logging.getLogger("github")
_pygithub_logger.setLevel(logging.INFO)
_pygithub_logger.addHandler(logging.StreamHandler())
logging.getLogger("github.Requester").setLevel(logging.WARNING)

EMPTY_REPO_STATUS = 409
"""GitHub's answer to a commits request on a repo with no commits."""


class GitHubClient:
    """Wrapper for GitHub API operations."""

    def __init__(self, token: str | None = None):
        """Initialize with token from env or parameter."""
        self.token = token or os.environ.get("GITHUB_TOKEN") or self._get_gh_token()
        auth = Auth.Token(self.token) if self.token else None
        self.client = Github(auth=auth)
        self.lazy_client = self.client.withLazy(True)

    @staticmethod
    def _gh_host() -> dict[str, Any]:
        """What the gh CLI's configuration holds for github.com, or nothing."""
        gh_config = Path.home() / ".config" / "gh" / "hosts.yml"
        if gh_config.exists():
            try:
                with open(gh_config) as f:
                    hosts = yaml.safe_load(f)
            except OSError, yaml.YAMLError:
                return {}
            if isinstance(hosts, dict) and isinstance(hosts.get("github.com"), dict):
                return hosts["github.com"]
        return {}

    @classmethod
    def _get_gh_token(cls) -> str | None:
        """Extract token from gh CLI configuration."""
        return cls._gh_host().get("oauth_token")

    @classmethod
    def gh_user(cls) -> str | None:
        """The account whose token the gh CLI's configuration holds.

        None when the file holds no token to go with the user (gh keeps it in
        the system keyring by default): a user without a token names an
        account this client could not then read as.
        """
        host = cls._gh_host()
        return host.get("user") if host.get("oauth_token") else None

    def login(self) -> str | None:
        """The account the token belongs to (one request), or None with no token."""
        if not self.token:
            return None
        return self.client.get_user().login

    def list_repos(
        self, username: str, owner_only: bool = False
    ) -> tuple[list[tuple[Repository, str]], list[str], bool]:
        """List repositories with how ``username`` relates to each.

        Returns the repos, each paired with its affiliation; the list of
        affiliations the listing covered, which is what a caller may treat as
        complete (and so delete from); and whether the listing could see
        private repos. For the authenticated user this runs one cheap listing
        per affiliation (``owner``, ``organization_member``, ``collaborator``);
        a repo under more than one keeps the first, so precedence follows that
        order. With ``owner_only`` only the first runs. For any other user only
        public owned repos are visible, tagged ``owner``, and the last value is
        false: such a listing says nothing about private repos. The same goes
        for any user when there is no token. Logins are
        compared without regard to case, as GitHub does. An error identifying
        the token's user propagates: a run that cannot tell who it is must not
        go on to delete anything.
        """
        affiliations = list(AFFILIATIONS[:1] if owner_only else AFFILIATIONS)
        # With no token there is no account to ask after, and asking is a 401.
        candidate = self.client.get_user() if self.token else None
        if not (
            isinstance(candidate, AuthenticatedUser)
            and candidate.login.casefold() == username.casefold()
        ):
            user = self.client.get_user(username)
            listing = [(repo, "owner") for repo in user.get_repos(sort="full_name")]
            return listing, ["owner"], False

        seen: set[str] = set()
        repos: list[tuple[Repository, str]] = []
        for affiliation in affiliations:
            for repo in candidate.get_repos(affiliation=affiliation, sort="full_name"):
                if repo.html_url in seen:
                    continue
                seen.add(repo.html_url)
                repos.append((repo, affiliation))
        return repos, affiliations, True

    def get_repo(self, full_name: str, *, lazy: bool = False) -> Repository:
        """Get a repository by full name (owner/repo).

        ``lazy`` makes no request: the repo is looked up only when one of its
        attributes is read, and a call on it (such as its languages) is the only
        request made. A repo that no longer exists then fails at that call rather
        than here, so use it only where that call raises on a missing repo.
        """
        return (self.lazy_client if lazy else self.client).get_repo(full_name)

    def get_repo_metadata_light(self, repo: Repository) -> dict[str, Any]:
        """Extract the fields the repo listing already holds.

        A fork's parent is not in the listing, so reading it costs one request
        for each fork; other repos cost none.
        """
        return {
            "url": repo.html_url,
            "name": repo.name,
            "owner": repo.owner.login,
            "description": repo.description,
            "homepage_url": repo.homepage,
            "language": repo.language,
            "license_spdx": repo.license.spdx_id if repo.license else None,
            "license_name": repo.license.name if repo.license else None,
            "topics": ";".join(repo.topics or []),
            "stargazers_count": repo.stargazers_count,
            "fork_count": repo.forks_count,
            "open_issues_count": repo.open_issues_count,
            "disk_usage_kb": repo.size,
            "is_fork": int(repo.fork),
            "is_archived": int(repo.archived),
            "is_private": int(repo.private),
            "is_template": int(repo.is_template) if hasattr(repo, "is_template") else 0,
            "parent_name_with_owner": (
                repo.parent.full_name if repo.fork and repo.parent else None
            ),
            "default_branch": repo.default_branch,
            "created_at": repo.created_at.isoformat() if repo.created_at else None,
            "updated_at": repo.updated_at.isoformat() if repo.updated_at else None,
            "pushed_at": repo.pushed_at.isoformat() if repo.pushed_at else None,
        }

    def get_repo_metadata_full(
        self, repo: Repository, light: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Light metadata plus watchers, commit count, and last commit date.

        ``light`` is the repo's light metadata when the caller already holds it.

        Iterates every branch for its commit count (the max is kept), so this
        is the expensive call that incremental fetching avoids. An API error
        propagates rather than yielding zeros: the caller decides whether the
        repo counts as fetched.

        The watcher count is ``subscribers_count``, which the listing leaves out,
        so reading it costs one request for a repo that came from the listing.
        (``watchers_count`` in the API is the star count under an older name.)
        """
        commit_count = 0
        last_commit = None
        for branch in repo.get_branches():
            branch_commits = repo.get_commits(sha=branch.name)
            branch_count = branch_commits.totalCount
            if branch_count > commit_count:
                commit_count = branch_count
        # Get last commit date from default branch
        if commit_count > 0:
            commits = repo.get_commits()
            last_commit = commits[0].commit.committer.date.isoformat()

        metadata = dict(light) if light else self.get_repo_metadata_light(repo)
        metadata["subscribers_count"] = repo.subscribers_count
        metadata["commit_count"] = commit_count
        metadata["last_commit"] = last_commit
        return metadata

    def get_commit_stats(self, repo: Repository) -> dict[str, Any]:
        """First commit date and number of contributors.

        Contributors include anonymous ones, commit authors whose email is
        linked to no GitHub account: GitHub leaves them out otherwise, and a
        repo whose commits are all theirs would count none. An empty repo
        answers 409 to the commits call and gets ``None`` and 0. Any other API
        error propagates rather than yielding empty values: the caller decides
        whether the repo counts as fetched.
        """
        first_commit = None
        commits = repo.get_commits()
        try:
            total = commits.totalCount
        except GithubException as e:
            if e.status == EMPTY_REPO_STATUS:
                return {"first_commit": None, "unique_committers": 0}
            raise
        if total > 0:
            # The oldest commit is the last one on the last page.
            last_page = (total - 1) // 30  # Default page size is 30
            last_commits = list(commits.get_page(last_page))
            if last_commits:
                first_commit = last_commits[-1].commit.committer.date.isoformat()

        unique_committers = len(list(repo.get_contributors(anon="true")))

        return {
            "first_commit": first_commit,
            "unique_committers": unique_committers,
        }

    def get_languages(self, repo: Repository) -> dict[str, int]:
        """Every language GitHub detects in a repo, with its size in bytes.

        One call. An empty dict means GitHub found no code. An API error
        propagates rather than yielding an empty answer: the caller decides
        whether the repo counts as fetched.

        PyGithub adds the request's ``url`` to every JSON object it reads, so
        the answer carries one entry that is not a language. Sizes are
        integers; anything else is dropped.
        """
        answer: dict[str, Any] = dict(repo.get_languages())
        return {
            language: size
            for language, size in answer.items()
            if isinstance(size, int) and not isinstance(size, bool)
        }

    def get_readme_content(self, repo: Repository) -> str | None:
        """The README's text, or ``None`` for a repo that has none.

        Any other API error propagates rather than yielding ``None``: the caller
        decides whether the repo counts as fetched, and a README already stored
        is not blanked by a request that failed. Bytes that are not UTF-8 are
        replaced: an error here would repeat on every run.
        """
        try:
            readme = repo.get_readme()
        except UnknownObjectException:
            return None
        return readme.decoded_content.decode("utf-8", errors="replace")

    def get_rate_limit(self) -> dict[str, Any]:
        """Get current rate limit status."""
        rate = self.client.get_rate_limit()
        return {
            "remaining": rate.rate.remaining,
            "limit": rate.rate.limit,
            "reset": rate.rate.reset.isoformat(),
        }
