"""Tests for the ownership guard."""

import pytest

from repohub.config import Config
from repohub.guard import NotOwnedError, require_owned, resolve_full_name


@pytest.fixture
def config():
    return Config(github_user="testuser")


def test_resolve_bare_name(config):
    assert resolve_full_name(config, "repo") == "testuser/repo"


def test_resolve_full_name_passthrough(config):
    assert resolve_full_name(config, "other/repo") == "other/repo"


def test_require_owned_bare_name(config):
    assert require_owned(config, "repo") == "testuser/repo"


def test_require_owned_own_full_name_case_insensitive(config):
    assert require_owned(config, "TestUser/repo") == "testuser/repo"


def test_require_owned_refuses_other_owner(config):
    with pytest.raises(NotOwnedError, match="owned by other"):
        require_owned(config, "other/repo")
