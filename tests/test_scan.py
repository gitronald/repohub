"""Tests for scan module."""

import os
import subprocess

import pytest
from typer.testing import CliRunner

from repohub.cli import app
from repohub.db import (
    get_connection,
    init_db,
    upsert_commit,
    upsert_repository,
)
from repohub.scan import (
    find_local_repos,
    get_branches,
    get_git_log,
    get_local_status,
    get_remote_url,
    local_status,
    scan_local,
    scan_repo,
)


@pytest.fixture
def db_path(tmp_path):
    """Create a temporary database."""
    path = tmp_path / "test.db"
    init_db(path)
    return path


@pytest.fixture
def git_repo(tmp_path):
    """Create a temporary git repo with some commits."""
    repo_dir = tmp_path / "testrepo"
    repo_dir.mkdir()
    subprocess.run(["git", "init", str(repo_dir)], capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        capture_output=True,
    )
    # Keep a host that forces commit signing from failing the fixture's commits
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "commit.gpgsign", "false"],
        capture_output=True,
    )
    # Create initial commit
    (repo_dir / "README.md").write_text("# Test")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "initial commit"],
        capture_output=True,
    )
    # Create second commit
    (repo_dir / "main.py").write_text("print('hello')")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "add main script"],
        capture_output=True,
    )
    # Set up a fake origin
    subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "remote",
            "add",
            "origin",
            "https://github.com/testuser/testrepo.git",
        ],
        capture_output=True,
    )
    return repo_dir


def test_find_local_repos(git_repo):
    """Finding repos in a directory works."""
    repos = find_local_repos(git_repo.parent)
    assert len(repos) == 1
    assert repos[0].name == "testrepo"


def test_find_local_repos_empty(tmp_path):
    """Finding repos in empty directory returns empty list."""
    assert find_local_repos(tmp_path) == []


def test_find_local_repos_nonexistent(tmp_path):
    """Finding repos in nonexistent directory returns empty list."""
    assert find_local_repos(tmp_path / "nope") == []


def test_get_remote_url(git_repo):
    """Getting remote URL from a repo works."""
    url = get_remote_url(git_repo)
    assert url == "https://github.com/testuser/testrepo"


def test_get_remote_url_ssh(git_repo):
    """SSH URLs are normalized to HTTPS."""
    subprocess.run(
        [
            "git",
            "-C",
            str(git_repo),
            "remote",
            "set-url",
            "origin",
            "git@github.com:testuser/testrepo.git",
        ],
        capture_output=True,
    )
    url = get_remote_url(git_repo)
    assert url == "https://github.com/testuser/testrepo"


def test_get_git_log(git_repo):
    """Extracting git log returns commit data."""
    commits = get_git_log(git_repo)
    assert len(commits) == 2
    messages = [c["message"] for c in commits]
    assert "initial commit" in messages
    assert "add main script" in messages
    # Check fields are populated
    for commit in commits:
        assert commit["sha"]
        assert commit["author_name"] == "Test User"
        assert commit["author_email"] == "test@example.com"
        assert commit["committed_at"]


def test_get_branches(git_repo):
    """Extracting branches returns branch data."""
    branches = get_branches(git_repo)
    assert len(branches) >= 1
    names = [b["name"] for b in branches]
    # Default branch could be main or master depending on git config
    assert any(n in names for n in ["main", "master"])
    for branch in branches:
        assert branch["commit_count"] > 0
        assert branch["last_commit_sha"]


def test_get_branches_skips_detached_head(git_repo):
    """A detached HEAD's pseudo-branch line is not parsed as a branch."""
    subprocess.run(
        ["git", "-C", str(git_repo), "checkout", "--detach", "HEAD~1"],
        capture_output=True,
    )
    branches = get_branches(git_repo)
    names = [b["name"] for b in branches]
    assert not any(n.startswith("(") for n in names)
    assert any(n in names for n in ["main", "master"])


def test_get_branches_default_with_slash(git_repo):
    """A default branch whose name contains a slash is recognized."""
    subprocess.run(
        ["git", "-C", str(git_repo), "branch", "release/2.0"], capture_output=True
    )
    subprocess.run(["git", "-C", str(git_repo), "branch", "2.0"], capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(git_repo),
            "update-ref",
            "refs/remotes/origin/release/2.0",
            "HEAD",
        ],
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(git_repo),
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/release/2.0",
        ],
        capture_output=True,
    )
    defaults = [b["name"] for b in get_branches(git_repo) if b["is_default"]]
    assert defaults == ["release/2.0"]


def test_scan_repo(git_repo, db_path, sample_repo):
    """Scanning a repo populates commits and branches."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

    result = scan_repo(git_repo, sample_repo["url"], db_path)
    assert result["commits"] == 2
    assert result["branches"] >= 1

    with get_connection(db_path) as conn:
        commits = conn.execute("SELECT * FROM commits").fetchall()
        assert len(commits) == 2
        branches = conn.execute("SELECT * FROM branches").fetchall()
        assert len(branches) >= 1


def test_scan_local(git_repo, db_path, sample_repo):
    """Full scan matches local repos to database entries."""
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

    stats = scan_local(db_path, git_repo.parent)
    assert stats["scanned"] == 1
    assert stats["skipped"] == 0
    assert stats["total_commits"] == 2
    assert stats["total_branches"] >= 1


def test_scan_local_skips_unknown(git_repo, db_path):
    """Repos not in database are skipped."""
    stats = scan_local(db_path, git_repo.parent)
    assert stats["scanned"] == 0
    assert stats["skipped"] == 1


def _with_affiliation(db_path, sample_repo, affiliation):
    with get_connection(db_path) as conn:
        upsert_repository(conn, {**sample_repo, "affiliation": affiliation})
        conn.commit()


def test_scan_local_skips_commits_of_unowned_repos(git_repo, db_path, sample_repo):
    """A repo the account does not own gets branches and no commit history."""
    _with_affiliation(db_path, sample_repo, "collaborator")

    stats = scan_local(db_path, git_repo.parent)
    assert stats["scanned"] == 1
    assert stats["total_commits"] == 0
    assert stats["total_branches"] >= 1

    with get_connection(db_path) as conn:
        assert conn.execute("SELECT count(*) FROM commits").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM branches").fetchone()[0] >= 1


def test_scan_local_keeps_commits_of_owned_repos(git_repo, db_path, sample_repo):
    """An owned repo's history is recorded."""
    _with_affiliation(db_path, sample_repo, "owner")
    assert scan_local(db_path, git_repo.parent)["total_commits"] == 2


def test_scan_local_deletes_held_commits_of_unowned_repos(
    tmp_path, db_path, sample_repo
):
    """Commits already held go, even when the repo is not cloned here."""
    _with_affiliation(db_path, sample_repo, "organization_member")
    with get_connection(db_path) as conn:
        upsert_commit(
            conn,
            {
                "repo_url": sample_repo["url"],
                "sha": "abc",
                "branch": "main",
                "author_name": "Jane Doe",
                "author_email": "jane@example.com",
                "committed_at": "2024-01-01T00:00:00+00:00",
                "message": "first",
            },
        )
        conn.commit()

    empty = tmp_path / "no-clones"
    empty.mkdir()
    scan_local(db_path, empty)

    with get_connection(db_path) as conn:
        assert conn.execute("SELECT count(*) FROM commits").fetchone()[0] == 0


def _run(repo_dir, *args: str) -> str:
    """Run git in a repo, failing the test if git does."""
    result = subprocess.run(
        ["git", "-C", str(repo_dir), *args], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _commit_file(repo_dir, name: str) -> None:
    (repo_dir / name).write_text(name)
    _run(repo_dir, "add", name)
    _run(repo_dir, "commit", "-m", f"add {name}")


@pytest.fixture
def pushed_repo(git_repo, tmp_path_factory):
    """The test repo, pushed to a local bare remote its branch tracks."""
    remote = tmp_path_factory.mktemp("remote") / "testrepo.git"
    subprocess.run(["git", "init", "--bare", str(remote)], capture_output=True)
    _run(git_repo, "remote", "set-url", "origin", str(remote))
    _run(git_repo, "push", "--set-upstream", "origin", "HEAD")
    return git_repo


def test_local_status_clean_repo_with_upstream(pushed_repo):
    """A repo with everything committed and pushed has nothing to report."""
    status = get_local_status(pushed_repo)

    assert status == {
        "branch": _run(pushed_repo, "symbolic-ref", "--short", "HEAD"),
        "changes": [],
        "dirty": False,
        "ahead": 0,
        "has_upstream": True,
        "upstream_gone": False,
        "error": None,
    }
    assert local_status(pushed_repo.parent) == []


def test_local_status_uncommitted_file_is_dirty(pushed_repo):
    (pushed_repo / "notes.txt").write_text("draft")

    status = get_local_status(pushed_repo)

    assert status["dirty"] is True
    assert status["changes"] == ["?? notes.txt"]
    assert status["ahead"] == 0


def test_local_status_keeps_the_porcelain_status_code(pushed_repo):
    """An unstaged edit's line starts with a space, which is part of its code."""
    (pushed_repo / "main.py").write_text("print('changed')")

    assert get_local_status(pushed_repo)["changes"] == [" M main.py"]


def test_local_status_counts_commits_after_the_push(pushed_repo):
    _commit_file(pushed_repo, "later.txt")

    status = get_local_status(pushed_repo)

    assert status["ahead"] == 1
    assert status["has_upstream"] is True
    assert status["dirty"] is False


def test_local_status_repo_with_no_remote_has_no_upstream(git_repo):
    _run(git_repo, "remote", "remove", "origin")

    status = get_local_status(git_repo)

    assert status["has_upstream"] is False
    assert status["ahead"] == 0
    assert [entry["name"] for entry in local_status(git_repo.parent)] == ["testrepo"]


def test_local_status_unpushed_branch_has_no_upstream(pushed_repo):
    """A branch never pushed tracks nothing, though the repo has a remote."""
    _run(pushed_repo, "checkout", "-b", "feature/x")

    status = get_local_status(pushed_repo)

    assert status["branch"] == "feature/x"
    assert status["has_upstream"] is False
    assert status["upstream_gone"] is False


def _with_gone_upstream(pushed_repo) -> None:
    """Push a branch with tracking, commit on it, then delete it on the remote."""
    _run(pushed_repo, "checkout", "-b", "feature/gone")
    _run(pushed_repo, "push", "--set-upstream", "origin", "feature/gone")
    _commit_file(pushed_repo, "later.txt")
    _run(pushed_repo, "push", "origin", "--delete", "feature/gone")


def test_local_status_deleted_remote_branch_is_gone_not_absent(pushed_repo):
    """A tracked branch whose remote ref is gone is not one that was never pushed."""
    _with_gone_upstream(pushed_repo)

    status = get_local_status(pushed_repo)

    assert status["branch"] == "feature/gone"
    assert status["has_upstream"] is False
    assert status["upstream_gone"] is True
    assert "[gone]" in _run(pushed_repo, "status", "-sb")


def test_local_status_detached_head_has_no_branch(pushed_repo):
    _run(pushed_repo, "checkout", "--detach")

    status = get_local_status(pushed_repo)

    assert status["branch"] is None
    assert status["has_upstream"] is False
    assert status["upstream_gone"] is False


def test_local_status_reports_a_tree_git_cannot_read(pushed_repo):
    """A failing `git status` is reported, not read as a clean tree."""
    (pushed_repo / ".git" / "index").write_bytes(b"not an index")

    status = get_local_status(pushed_repo)

    assert status["error"]
    assert status["branch"] is None
    assert status["changes"] == []
    assert [entry["name"] for entry in local_status(pushed_repo.parent)] == ["testrepo"]


def test_local_status_lists_repos_by_name_and_leaves_out_clean_ones(pushed_repo):
    repos_dir = pushed_repo.parent
    for name in ("zeta", "alpha"):
        subprocess.run(["git", "init", str(repos_dir / name)], capture_output=True)
    (repos_dir / "not-a-repo").mkdir()

    assert [entry["name"] for entry in local_status(repos_dir)] == ["alpha", "zeta"]
    assert [e["name"] for e in local_status(repos_dir, include_clean=True)] == [
        "alpha",
        "testrepo",
        "zeta",
    ]


def test_status_command_prints_a_block_per_repo(pushed_repo):
    branch = _run(pushed_repo, "symbolic-ref", "--short", "HEAD")
    _commit_file(pushed_repo, "later.txt")
    (pushed_repo / "main.py").write_text("print('changed')")
    (pushed_repo / "notes.txt").write_text("draft")
    loose = pushed_repo.parent / "loose"
    subprocess.run(["git", "init", str(loose)], capture_output=True)
    loose_branch = _run(loose, "symbolic-ref", "--short", "HEAD")

    result = CliRunner().invoke(
        app, ["local", "status", "--repos-dir", str(pushed_repo.parent)]
    )

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"loose ({loose_branch})",
        "  no upstream",
        f"testrepo ({branch})",
        "   M main.py",
        "  ?? notes.txt",
        "  ^ 1 unpushed",
    ]


def test_status_command_all_includes_clean_repos(pushed_repo):
    branch = _run(pushed_repo, "symbolic-ref", "--short", "HEAD")
    repos_dir = str(pushed_repo.parent)

    result = CliRunner().invoke(app, ["local", "status", "-r", repos_dir])
    assert result.exit_code == 0, result.output
    assert result.output == f"Nothing to report under {repos_dir}\n"

    result = CliRunner().invoke(app, ["local", "status", "-r", repos_dir, "--all"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [f"testrepo ({branch})", "  clean"]


def test_status_command_reads_the_configured_repos_dir(pushed_repo, monkeypatch):
    """With no --repos-dir, the command walks REPOHUB_REPOS_DIR."""
    branch = _run(pushed_repo, "symbolic-ref", "--short", "HEAD")
    monkeypatch.setenv("REPOHUB_REPOS_DIR", str(pushed_repo.parent))

    result = CliRunner().invoke(app, ["local", "status", "--all"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [f"testrepo ({branch})", "  clean"]


def test_status_command_says_when_the_upstream_is_gone(pushed_repo):
    _with_gone_upstream(pushed_repo)

    result = CliRunner().invoke(app, ["local", "status", "-r", str(pushed_repo.parent)])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["testrepo (feature/gone)", "  upstream gone"]


def test_status_command_claims_nothing_for_a_repo_git_cannot_read(pushed_repo):
    """No branch or upstream line: git could not say what they are."""
    (pushed_repo / ".git" / "index").write_bytes(b"not an index")

    result = CliRunner().invoke(app, ["local", "status", "-r", str(pushed_repo.parent)])

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == "testrepo"
    assert lines[1].startswith("  error: ")
    assert len(lines) == 2


def test_status_command_needs_no_database(pushed_repo, tmp_path, monkeypatch):
    """The report reads clones only, so it runs where no catalog exists."""
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path / "no-data-here"))
    (pushed_repo / "notes.txt").write_text("draft")

    result = CliRunner().invoke(app, ["local", "status", "-r", str(pushed_repo.parent)])

    assert result.exit_code == 0, result.output
    assert "?? notes.txt" in result.output
    assert not (tmp_path / "no-data-here").exists()


def test_status_command_refuses_a_missing_directory(tmp_path):
    """A mistyped path must not read as "nothing to report"."""
    result = CliRunner().invoke(
        app, ["local", "status", "-r", str(tmp_path / "missing")]
    )

    assert result.exit_code == 1
    assert "Not a directory" in result.output
    assert "Nothing to report" not in result.output


def _set_default_branch(repo_dir) -> str:
    """Mark the current branch as origin's default, as a clone would have it."""
    branch = _run(repo_dir, "branch", "--show-current")
    _run(repo_dir, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
    _run(
        repo_dir,
        "symbolic-ref",
        "refs/remotes/origin/HEAD",
        f"refs/remotes/origin/{branch}",
    )
    return branch


def _commit_branches(db_path) -> dict[str, str | None]:
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT message, branch FROM commits").fetchall()
    return {row["message"]: row["branch"] for row in rows}


def test_scan_labels_shared_commits_with_the_default_branch(
    git_repo, db_path, sample_repo
):
    """A feature branch holds the default branch's history but does not claim it."""
    default = _set_default_branch(git_repo)
    _run(git_repo, "checkout", "-b", "feature")
    _commit_file(git_repo, "feature.txt")
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

    scan_repo(git_repo, sample_repo["url"], db_path)

    assert _commit_branches(db_path) == {
        "initial commit": default,
        "add main script": default,
        "add feature.txt": "feature",
    }


def test_git_log_leaves_out_the_stash(git_repo):
    """A stash entry is a commit in git's store, not in the repo's history."""
    (git_repo / "main.py").write_text("print('changed')")
    _run(git_repo, "stash")

    assert [c["message"] for c in get_git_log(git_repo)] == [
        "add main script",
        "initial commit",
    ]


def test_git_log_records_the_committer_date(git_repo):
    (git_repo / "late.txt").write_text("late")
    _run(git_repo, "add", "late.txt")
    subprocess.run(
        ["git", "-C", str(git_repo), "commit", "-m", "add late.txt"],
        capture_output=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_DATE": "2020-01-01T00:00:00+00:00",
            "GIT_COMMITTER_DATE": "2021-02-03T00:00:00+00:00",
        },
    )

    newest = get_git_log(git_repo)[0]
    assert newest["message"] == "add late.txt"
    assert newest["committed_at"].startswith("2021-02-03")


def test_branch_rows_hold_the_full_sha(git_repo):
    head = _run(git_repo, "rev-parse", "HEAD")

    assert [b["last_commit_sha"] for b in get_branches(git_repo)] == [head]


def test_scan_drops_a_branch_deleted_from_the_clone(git_repo, db_path, sample_repo):
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()
    _run(git_repo, "branch", "gone")
    scan_repo(git_repo, sample_repo["url"], db_path)
    _run(git_repo, "branch", "-D", "gone")

    scan_repo(git_repo, sample_repo["url"], db_path)

    with get_connection(db_path) as conn:
        names = [row[0] for row in conn.execute("SELECT name FROM branches")]
    assert "gone" not in names
    assert len(names) == 1


def _raw_commit(repo_dir, message: bytes) -> str:
    """Write a commit object byte for byte and move the current branch to it.

    `git commit` re-encodes what it is given, so bytes that are not UTF-8 only
    reach a commit this way.
    """
    tree = _run(repo_dir, "rev-parse", "HEAD^{tree}").encode()
    parent = _run(repo_dir, "rev-parse", "HEAD").encode()
    ident = b"Test User <test@example.com> 1700000000 +0000"
    body = b"tree %s\nparent %s\nauthor %s\ncommitter %s\n\n%s\n" % (
        tree,
        parent,
        ident,
        ident,
        message,
    )
    result = subprocess.run(
        ["git", "-C", str(repo_dir), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=body,
        capture_output=True,
        check=True,
    )
    sha = result.stdout.decode().strip()
    _run(repo_dir, "update-ref", "HEAD", sha)
    return sha


def test_git_log_reads_a_commit_that_is_not_utf8(git_repo):
    """Bytes that are not UTF-8 are replaced, not a reason to stop the scan."""
    sha = _raw_commit(git_repo, b"caf\xe9 au lait")

    newest = get_git_log(git_repo)[0]

    assert newest["sha"] == sha
    assert newest["message"] == "caf� au lait"


@pytest.mark.parametrize("with_commits", [True, False])
def test_branch_named_like_a_file_is_counted(git_repo, with_commits):
    """A branch sharing its name with a path is still read as a branch."""
    _run(git_repo, "branch", "main.py")
    sha_to_branch: dict[str, str] | None = {} if with_commits else None

    branches = get_branches(git_repo, sha_to_branch=sha_to_branch)

    counts = {branch["name"]: branch["commit_count"] for branch in branches}
    assert counts["main.py"] == 2
    if sha_to_branch is not None:
        assert len(sha_to_branch) == 2


@pytest.mark.parametrize(
    "remote",
    [
        "https://github.com/testuser/testrepo",
        "https://github.com/testuser/testrepo.git",
        "https://github.com/testuser/testrepo/",
        "https://github.com/testuser/testrepo.git/",
        "http://github.com/testuser/testrepo.git",
        "https://someone@github.com/testuser/testrepo.git",
        "https://someone:secret@github.com/testuser/testrepo.git",
        "git@github.com:testuser/testrepo.git",
        "git@github.com:testuser/testrepo",
        "ssh://git@github.com/testuser/testrepo.git",
        "ssh://git@github.com:22/testuser/testrepo.git",
        "git://github.com/testuser/testrepo.git",
        "https://GitHub.com/testuser/testrepo.git",
    ],
)
def test_get_remote_url_reads_every_github_form(git_repo, remote):
    _run(git_repo, "remote", "set-url", "origin", remote)

    assert get_remote_url(git_repo) == "https://github.com/testuser/testrepo"


def test_get_remote_url_leaves_other_hosts_alone(git_repo):
    _run(git_repo, "remote", "set-url", "origin", "https://example.com/a/b.git")

    assert get_remote_url(git_repo) == "https://example.com/a/b"


def test_scan_local_matches_a_clone_whatever_the_case_of_its_remote(
    git_repo, db_path, sample_repo
):
    """GitHub reads owner and name without regard to case, and so does the match."""
    _run(git_repo, "remote", "set-url", "origin", "git@github.com:TestUser/TestRepo")
    with get_connection(db_path) as conn:
        upsert_repository(conn, sample_repo)
        conn.commit()

    stats = scan_local(db_path, git_repo.parent)

    assert stats["scanned"] == 1
    with get_connection(db_path) as conn:
        urls = {row[0] for row in conn.execute("SELECT repo_url FROM commits")}
    assert urls == {sample_repo["url"]}


def test_scan_command_refuses_a_missing_directory(tmp_path, db_path, monkeypatch):
    """A mistyped --repos-dir is an error, not a scan of no repos."""
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path))
    db_path.rename(tmp_path / "repos.db")

    result = CliRunner().invoke(
        app, ["local", "scan", "--repos-dir", str(tmp_path / "nowhere")]
    )

    assert result.exit_code == 1
    assert "Not a directory" in result.output
    assert "Scanned" not in result.output


def test_refresh_command_refuses_a_missing_directory(tmp_path, monkeypatch):
    """Checked before anything is fetched, so the run does no work to throw away."""
    monkeypatch.setenv("REPOHUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GITHUB_USER", "testuser")

    result = CliRunner().invoke(
        app, ["refresh", "--repos-dir", str(tmp_path / "nowhere")]
    )

    assert result.exit_code == 1
    assert "Not a directory" in result.output
    assert not (tmp_path / "repos.db").exists()


def test_git_log_leaves_out_git_notes(git_repo):
    """A note is kept as a commit under refs/notes, outside the repo's history."""
    _run(git_repo, "notes", "add", "-m", "a note on the newest commit")

    assert [c["message"] for c in get_git_log(git_repo)] == [
        "add main script",
        "initial commit",
    ]


@pytest.mark.parametrize("with_commits", [True, False])
def test_branch_sharing_its_name_with_a_tag_is_counted(git_repo, with_commits):
    """git writes such a branch's short name as heads/<name>: the full ref is read."""
    branch = _run(git_repo, "branch", "--show-current")
    _run(git_repo, "tag", branch, "HEAD~1")
    sha_to_branch: dict[str, str] | None = {} if with_commits else None

    branches = get_branches(git_repo, sha_to_branch=sha_to_branch)

    assert [(b["name"], b["commit_count"]) for b in branches] == [(branch, 2)]
    if sha_to_branch is not None:
        assert set(sha_to_branch.values()) == {branch}
