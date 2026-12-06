"""Shared fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_config_home(tmp_path_factory, monkeypatch):
    """Keep the host's real config file out of every test.

    The credentials too: with no account set, repohub asks them for one, so no
    test may see the host's token or its `gh` login.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg")))
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_USER", raising=False)


@pytest.fixture
def sample_repo():
    """Sample repository data."""
    return {
        "url": "https://github.com/testuser/testrepo",
        "name": "testrepo",
        "owner": "testuser",
        "description": "A test repository",
        "homepage_url": None,
        "language": "Python",
        "license_spdx": "MIT",
        "license_name": "MIT License",
        "topics": "testing;python",
        "stargazers_count": 10,
        "fork_count": 2,
        "open_issues_count": 1,
        "subscribers_count": 5,
        "disk_usage_kb": 100,
        "is_fork": 0,
        "is_archived": 0,
        "is_private": 0,
        "is_template": 0,
        "parent_name_with_owner": None,
        "default_branch": "main",
        "created_at": "2024-01-01T00:00:00Z",
        "updated_at": "2024-06-01T00:00:00Z",
        "pushed_at": "2024-06-01T00:00:00Z",
        "commit_count": 50,
        "last_commit": "2024-06-01T00:00:00Z",
        "fetched_at": "2024-06-15T00:00:00Z",
    }
