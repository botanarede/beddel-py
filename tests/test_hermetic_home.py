"""Tests that the test suite never touches the real HOME or reads a credential.

Each test runs pytest in a subprocess with a controlled environment, so the
``pytest_configure`` hook of ``tests/conftest.py`` is exercised from the start.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_PROBE_MARKER = "BEDDEL_HERMETIC_PROBE"


def _run_pytest(target: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target],
        cwd=_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )


def test_suite_does_not_write_under_home(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}

    result = _run_pytest("tests/cli/test_tool_merge.py", env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / ".config" / "beddel" / "index.db").exists()


def test_suite_hides_credential_variables(tmp_path: Path) -> None:
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "GEMINI_API_KEY": "placeholder",
        "EXAMPLE_TOKEN": "placeholder",
        _PROBE_MARKER: "1",
    }

    probe = Path(__file__).resolve().relative_to(_PROJECT_ROOT)
    result = _run_pytest(f"{probe}::test_probe_no_credential_variables", env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


@pytest.mark.skipif(_PROBE_MARKER not in os.environ, reason="runs only inside the subprocess")
def test_probe_no_credential_variables() -> None:
    leaked = sorted(
        name for name in os.environ if name.endswith("_API_KEY") or name.endswith("_TOKEN")
    )

    assert leaked == []
