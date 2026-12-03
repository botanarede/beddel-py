"""Tests that workflow YAML policy blocks this SDK does not enforce fail closed.

A workflow or step that declares ``approval``, ``pii`` or ``state_store`` is
refused at parse time with ``BEDDEL-PARSE-002`` naming the key, instead of
loading and running without the policy.  Any other unknown key still parses.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from beddel.domain.errors import ParseError
from beddel.domain.parser import WorkflowParser
from beddel.error_codes import PARSE_SCHEMA_VALIDATION

_POLICY_KEYS = ("approval", "pii", "state_store")


def _workflow(**top_level: Any) -> dict[str, Any]:
    return {
        "id": "demo",
        "name": "demo",
        "steps": [
            {
                "id": "greet",
                "primitive": "output-generator",
                "config": {"template": "hello $input.who"},
            }
        ],
        **top_level,
    }


def _assert_refused(data: dict[str, Any], key: str) -> None:
    with pytest.raises(ParseError) as exc_info:
        WorkflowParser.parse(yaml.safe_dump(data))

    assert exc_info.value.code == PARSE_SCHEMA_VALIDATION
    messages = [err["message"] for err in exc_info.value.details["errors"]]
    assert any(key in message for message in messages)


@pytest.mark.parametrize("key", _POLICY_KEYS)
def test_policy_key_at_workflow_level_is_refused(key: str) -> None:
    _assert_refused(_workflow(**{key: {"required": True}}), key)


@pytest.mark.parametrize("key", _POLICY_KEYS)
def test_policy_key_at_step_level_is_refused(key: str) -> None:
    data = _workflow()
    data["steps"][0][key] = {"required": True}

    _assert_refused(data, key)


def test_other_unknown_top_level_key_still_parses() -> None:
    workflow = WorkflowParser.parse(yaml.safe_dump(_workflow(interaction={"mode": "chat"})))

    assert workflow.id == "demo"
