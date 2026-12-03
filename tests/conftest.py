"""Shared pytest fixtures for Beddel SDK tests.

Kits are never put on ``sys.path``. Kit-backed test modules skip through
``pytest.importorskip`` when the kit or its third-party packages are absent.
"""

from __future__ import annotations

import os
import shutil
import tempfile

import pytest


# ---------------------------------------------------------------------------
# Integration marker — opt-in tests that need network/git (skipped by default)
# ---------------------------------------------------------------------------
def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the ``--run-integration`` opt-in flag."""
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="Run integration tests that require network/git access.",
    )


_HERMETIC_HOME: str | None = None


def pytest_configure(config: pytest.Config) -> None:
    """Register the ``integration`` marker and isolate HOME and credentials.

    This runs before any test module imports ``beddel``, whose module constants
    bind HOME at import time, so a fixture would come too late.
    """
    global _HERMETIC_HOME
    config.addinivalue_line(
        "markers",
        "integration: requires network/git; opt-in via --run-integration.",
    )
    _HERMETIC_HOME = tempfile.mkdtemp(prefix="beddel-test-home-")
    os.environ["HOME"] = _HERMETIC_HOME
    os.environ["XDG_CONFIG_HOME"] = os.path.join(_HERMETIC_HOME, ".config")
    for name in [n for n in os.environ if n.endswith(("_API_KEY", "_TOKEN"))]:
        del os.environ[name]


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove the temporary HOME created by ``pytest_configure``."""
    if _HERMETIC_HOME is not None:
        shutil.rmtree(_HERMETIC_HOME, ignore_errors=True)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip ``integration``-marked tests unless ``--run-integration`` is given."""
    if config.getoption("--run-integration"):
        return
    skip_marker = pytest.mark.skip(reason="needs --run-integration")
    for item in items:
        if item.get_closest_marker("integration") is not None:
            item.add_marker(skip_marker)
