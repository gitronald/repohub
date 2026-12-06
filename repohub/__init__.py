"""repohub - tools for cataloging the GitHub repositories of an account."""

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

__all__ = ["__version__"]


def _read_version() -> str:
    """The installed version, or the source checkout's `pyproject.toml` when
    the package is imported without being installed."""
    try:
        return version("repohub")
    except PackageNotFoundError:
        pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            found = data["project"]["version"]
        except OSError, tomllib.TOMLDecodeError, KeyError, TypeError:
            return "0+unknown"
        return str(found)


__version__ = _read_version()
