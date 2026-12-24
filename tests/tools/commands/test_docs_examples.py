"""Home Assistant must accept what the documented edit commands write."""

import re
import shlex
from pathlib import Path

import pytest
import yaml
from homeassistant.components.automation.config import PLATFORM_SCHEMA

from tools.ha_cli import main

ROOT = Path(__file__).resolve().parents[3]
DOCS = [
    ROOT / "README.md",
    ROOT / "AGENTS.md",
    *sorted(ROOT.glob("docs/wiki/*.md")),
    *sorted(ROOT.glob(".agents/skills/**/*.md")),
]
EXAMPLES = [
    pytest.param(match[1], id=f"{path.relative_to(ROOT)}:{number}")
    for path in DOCS
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
    if (match := re.search(r"ha_cli\.py (edit automations .*--set .*)", line))
]


def test_documents_contain_examples():
    """Without examples the test below would be skipped and not fail."""
    assert EXAMPLES


@pytest.mark.parametrize("command", EXAMPLES)
def test_set_example_leaves_a_valid_automation(command, tmp_path):
    argv = shlex.split(command, comments=True)
    automation = {
        "id": "1",
        "alias": argv[2],
        "triggers": [{"trigger": "time", "at": "22:00:00"}],
        "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}],
    }
    path = tmp_path / "automations.yaml"
    path.write_text(yaml.safe_dump([automation]))

    assert main([*argv, "--config", str(tmp_path)]) == 0
    edited = yaml.safe_load(path.read_text())[0]
    assert edited != automation
    PLATFORM_SCHEMA(edited)
