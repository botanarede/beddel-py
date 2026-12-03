"""Tests that ``beddel validate`` names an unsupported policy key in its output."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from beddel.cli.commands import cli

_WORKFLOW_WITH_APPROVAL = """\
id: demo
name: demo
steps:
  - id: greet
    primitive: output-generator
    config:
      template: "hello $input.who"
approval:
  required: true
"""


def test_validate_refuses_approval_and_names_it(tmp_path: Path) -> None:
    # The file name avoids the key, so "approval" in the output comes from the error.
    workflow_path = tmp_path / "workflow.yaml"
    workflow_path.write_text(_WORKFLOW_WITH_APPROVAL, encoding="utf-8")

    result = CliRunner().invoke(cli, ["validate", str(workflow_path)])

    assert result.exit_code != 0
    assert "BEDDEL-PARSE-002" in result.output
    assert "approval" in result.output
