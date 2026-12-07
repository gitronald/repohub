"""Scan local git repositories for commit and branch data, and unlanded work."""

import re
import subprocess
from pathlib import Path
from typing import Any

from .db import (
    delete_branches,
    delete_unowned_commits,
    get_connection,
    is_owned,
    upsert_branch,
    upsert_commits,
)
from .progress import Progress


def _git(repo_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run git in a repo. Output that is not UTF-8 is read with replacements.

    A commit holds whatever bytes its author's tools wrote, in any encoding.
    """
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )


def find_local_repos(repos_dir: Path) -> list[Path]:
    """Find git repositories in a directory (one level deep)."""
    repos = []
    if not repos_dir.is_dir():
        return repos
    for path in sorted(repos_dir.iterdir()):
        if path.is_dir() and (path / ".git").is_dir():
            repos.append(path)
    return repos


_GITHUB_REMOTE = re.compile(
    r"""
    (?:
        (?:https?|ssh|git)://(?:[^@/]+@)?github\.com(?::\d+)?/  # a URL, user or not
        | (?:[^@/]+@)?github\.com:                              # git@github.com:
    )
    (?P<owner>[^/]+)/(?P<name>[^/]+?)
    (?:\.git)?/*
    """,
    re.VERBOSE | re.IGNORECASE,
)


def get_remote_url(repo_path: Path) -> str | None:
    """The origin remote of a local repo, as the catalog writes a repo's URL.

    The usual forms of a GitHub remote (HTTPS with or without a user, SSH as a URL
    or as ``git@github.com:``, a trailing ``.git`` or ``/``) comes back as
    ``https://github.com/<owner>/<name>``, with the owner and name in the case
    the remote has them. A remote on another host loses only its ``.git``.
    """
    result = _git(repo_path, "remote", "get-url", "origin")
    if result.returncode != 0:
        return None
    url = result.stdout.strip()
    if match := _GITHUB_REMOTE.fullmatch(url):
        return f"https://github.com/{match['owner']}/{match['name']}"
    return url.removesuffix(".git")


def get_git_log(repo_path: Path) -> list[dict[str, Any]]:
    """Extract commit data from git log as structured records.

    Every ref is read except the stash and ``git notes``, whose entries are
    commits in git's store but not in the repo's history. ``committed_at`` is
    the committer date, the one GitHub reports for a repo's first and last
    commit.
    """
    # Use null-byte delimiters to avoid issues with newlines in messages
    fmt = "%H%x00%an%x00%ae%x00%cI%x00%s"
    result = _git(
        repo_path,
        "log",
        "--exclude=refs/stash",
        "--exclude=refs/notes/*",
        "--all",
        f"--format={fmt}",
    )
    if result.returncode != 0:
        return []

    commits = []
    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        parts = line.split("\x00")
        if len(parts) < 5:
            continue
        commits.append(
            {
                "sha": parts[0],
                "author_name": parts[1],
                "author_email": parts[2],
                "committed_at": parts[3],
                "message": parts[4],
            }
        )
    return commits


def get_branches(
    repo_path: Path, *, sha_to_branch: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """Extract branch data from a local repo.

    If requested, map each commit SHA to a local branch that holds it.
    The default branch is assigned last, so every commit it holds is labelled
    with it, and only commits it lacks keep another branch's name. A commit on
    several of those takes the last by name.
    """
    # Get default branch
    result = _git(repo_path, "symbolic-ref", "refs/remotes/origin/HEAD")
    default_branch = None
    if result.returncode == 0:
        # refs/remotes/origin/release/2.0 -> release/2.0
        default_branch = result.stdout.strip().removeprefix("refs/remotes/origin/")

    # Every local branch with its latest commit. The full ref is read: git
    # writes the short name of a branch that shares it with a tag as
    # ``heads/<name>``. A detached HEAD is not a ref under refs/heads.
    result = _git(
        repo_path, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/"
    )
    if result.returncode != 0:
        return []

    branches: list[dict[str, Any]] = []
    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        parts = line.split(" ", 1)
        name = parts[0].removeprefix("refs/heads/")
        last_sha = parts[1] if len(parts) > 1 else None

        branches.append(
            {
                "name": name,
                "is_default": 1 if name == default_branch else 0,
                "last_commit_sha": last_sha,
            }
        )
    for branch in sorted(branches, key=lambda branch: branch["is_default"]):
        name = branch["name"]
        # Count commits on this branch
        if sha_to_branch is None:
            count = _git(repo_path, "rev-list", "--count", _branch_ref(name), "--")
            branch["commit_count"] = int(count.stdout) if count.returncode == 0 else 0
        else:
            shas = get_branch_commits(repo_path, name)
            branch["commit_count"] = len(shas)
            for sha in shas:
                sha_to_branch[sha] = name
    return branches


def _branch_ref(name: str) -> str:
    """A local branch's full ref, which git cannot take for a tag or a path."""
    return f"refs/heads/{name}"


def get_branch_commits(repo_path: Path, branch_name: str) -> set[str]:
    """Get all commit SHAs reachable from a branch."""
    result = _git(repo_path, "rev-list", _branch_ref(branch_name), "--")
    if result.returncode != 0:
        return set()
    return set(result.stdout.splitlines())


def get_local_status(repo_path: Path) -> dict[str, Any]:
    """What a local repo holds that has not landed on its upstream.

    Returns ``branch`` (``None`` on a detached HEAD), ``changes`` (the lines of
    ``git status --porcelain``, untracked files included), ``dirty`` (any such
    line), ``ahead`` (commits on ``HEAD`` its upstream lacks), ``has_upstream``
    (false when the current branch has no upstream to count against, so
    ``ahead`` cannot be counted), ``upstream_gone`` (the branch is set to track
    an upstream whose ref no longer exists, as when the remote branch was
    deleted and pruned), and ``error`` (git's message when the working tree
    could not be read, else ``None``). When ``error`` is set, git could not say
    anything else, so the other fields are left empty rather than guessed.
    Nothing is fetched: ``ahead`` is counted against the upstream as this clone
    last saw it.
    """
    status = _git(repo_path, "status", "--porcelain")
    if status.returncode != 0:
        message = status.stderr.strip().splitlines()
        return {
            "branch": None,
            "changes": [],
            "dirty": False,
            "ahead": 0,
            "has_upstream": False,
            "upstream_gone": False,
            "error": message[0]
            if message
            else f"git status exited {status.returncode}",
        }
    # Not stripped: a leading space is part of a porcelain line's status code.
    changes = status.stdout.splitlines()

    branch = _git(repo_path, "branch", "--show-current").stdout.strip() or None
    count = _git(repo_path, "rev-list", "--count", "@{upstream}..HEAD")
    has_upstream = count.returncode == 0
    # An upstream that is configured but cannot be resolved is gone, not absent.
    upstream_gone = (
        not has_upstream
        and branch is not None
        and _git(repo_path, "config", "--get", f"branch.{branch}.merge").returncode == 0
    )
    return {
        "branch": branch,
        "changes": changes,
        "dirty": bool(changes),
        "ahead": int(count.stdout.strip()) if has_upstream else 0,
        "has_upstream": has_upstream,
        "upstream_gone": upstream_gone,
        "error": None,
    }


def is_unlanded(status: dict[str, Any]) -> bool:
    """Whether a status from ``get_local_status`` has something to report."""
    return bool(
        status["dirty"]
        or status["ahead"]
        or not status["has_upstream"]
        or status["error"]
    )


def local_status(
    repos_dir: Path, *, include_clean: bool = False
) -> list[dict[str, Any]]:
    """The status of each local repo under ``repos_dir``, by name.

    Each entry is ``get_local_status`` plus the repo's ``name``. Repos with
    nothing to report are left out unless ``include_clean`` is set. Reads only
    the clones: no database, and nothing is recorded.
    """
    entries = []
    for repo_path in find_local_repos(repos_dir):
        status = get_local_status(repo_path)
        if include_clean or is_unlanded(status):
            entries.append({"name": repo_path.name, **status})
    return sorted(entries, key=lambda entry: entry["name"])


def scan_repo(
    repo_path: Path, repo_url: str, db_path: Path, *, with_commits: bool = True
) -> dict[str, int]:
    """Scan a single local repo and populate commit/branch data.

    The repo's branch rows are replaced by the clone's branches, so one deleted
    from the clone leaves the database too. ``with_commits=False`` records the
    branches only, reading no commit history.
    """
    sha_to_branch: dict[str, str] = {}
    branches = get_branches(
        repo_path, sha_to_branch=sha_to_branch if with_commits else None
    )
    commits = get_git_log(repo_path) if with_commits else []

    with get_connection(db_path) as conn:
        for commit in commits:
            commit["repo_url"] = repo_url
            commit["branch"] = sha_to_branch.get(commit["sha"])
        if commits:
            upsert_commits(conn, commits)

        delete_branches(conn, repo_url)
        for branch in branches:
            branch["repo_url"] = repo_url
            upsert_branch(conn, branch)

        conn.commit()

    return {"commits": len(commits), "branches": len(branches)}


def scan_local(db_path: Path, repos_dir: Path, verbose: bool = False) -> dict[str, int]:
    """Scan all local repos and populate commit/branch data.

    Matches local repos to database entries by remote URL, without regard to
    case, as GitHub reads an owner and a name. Commit history is kept for owned
    repos only: other repos get their branches, and any commits held for them
    are deleted, whether or not they are cloned here.
    """
    with get_connection(db_path) as conn:
        catalog = {
            url.casefold(): (url, affiliation)
            for url, affiliation in conn.execute(
                "SELECT url, affiliation FROM repositories"
            )
        }
        delete_unowned_commits(conn)
        conn.commit()

    local_repos = find_local_repos(repos_dir)
    stats = {"scanned": 0, "skipped": 0, "total_commits": 0, "total_branches": 0}

    matched: list[tuple[Path, str, str]] = []
    for repo_path in local_repos:
        remote_url = get_remote_url(repo_path)
        if remote_url and remote_url.casefold() in catalog:
            matched.append((repo_path, *catalog[remote_url.casefold()]))
        else:
            stats["skipped"] += 1

    with Progress(len(matched), enabled=verbose) as progress:
        for repo_path, repo_url, affiliation in matched:
            progress.start(repo_path.name)
            result = scan_repo(
                repo_path, repo_url, db_path, with_commits=is_owned(affiliation)
            )
            progress.finish(
                f"{result['commits']} commits, {result['branches']} branches"
            )
            stats["scanned"] += 1
            stats["total_commits"] += result["commits"]
            stats["total_branches"] += result["branches"]

    return stats
