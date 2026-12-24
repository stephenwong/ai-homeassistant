"""Unit tests for duplicate_id_validator.py — duplicate automation ID detection."""

import pytest

from tests.helpers import assert_diagnostic, assert_no_diagnostic, write_yaml
from tools.validators.duplicate_ids import DuplicateIDValidator, main


@pytest.fixture
def validator(config_dir):
    return DuplicateIDValidator(str(config_dir))


def _automation(aid, alias="A"):
    return f"- id: '{aid}'\n  alias: {alias}\n  triggers: []\n  actions: []\n"


def _write_split_config(config_dir, files):
    """Write a configuration with packages, two automation blocks and *files*."""
    files = {
        "configuration.yaml": (
            "homeassistant:\n"
            "  packages: !include_dir_named packages\n"
            "automation ui: !include automations.yaml\n"
            "automation manual: !include_dir_merge_list manual/\n"
        ),
        "automations.yaml": _automation("same"),
        **files,
    }
    for name, text in files.items():
        path = config_dir / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)


class TestFileDeps:
    def test_file_deps_automations_and_scripts(self, config_dir):
        """DuplicateIDValidator reads the configuration and scripts.yaml (M10b)."""
        v = DuplicateIDValidator(str(config_dir))
        deps = v.file_deps()
        assert deps == ["automations.yaml", "scripts.yaml", "configuration.yaml"]

    def test_file_deps_contain_included_files(self, config_dir):
        _write_split_config(config_dir, {"packages/hall.yaml": "{}\n"})
        deps = DuplicateIDValidator(str(config_dir)).file_deps()
        assert "packages/hall.yaml" in deps


class TestM10bScriptsDuplicateKeys:
    """M10b: duplicate top-level keys in scripts.yaml must be flagged."""

    def test_duplicate_script_keys_flagged(self, config_dir):
        """PyYAML safe_load silently dedupes; we need a key-aware loader."""
        (config_dir / "scripts.yaml").write_text(
            "good_script:\n"
            "  alias: First\n"
            "  sequence: []\n"
            "good_script:\n"
            "  alias: Second\n"
            "  sequence: []\n"
        )
        v = DuplicateIDValidator(str(config_dir))
        is_valid = v.validate_all()
        assert is_valid is False
        assert_diagnostic(v, "errors", "scripts.yaml:4: duplicate key: 'good_script'")

    def test_scripts_without_duplicates_pass(self, config_dir):
        (config_dir / "scripts.yaml").write_text(
            "script_one:\n"
            "  alias: First\n"
            "  sequence: []\n"
            "script_two:\n"
            "  alias: Second\n"
            "  sequence: []\n"
        )
        v = DuplicateIDValidator(str(config_dir))
        assert v.validate_all() is True

    def test_home_assistant_tagged_script_passes(self, config_dir):
        """Duplicate-key parsing accepts the same tags as HA YAML parsing."""
        (config_dir / "scripts.yaml").write_text(
            "tagged_script:\n  sequence: []\n  icon: !secret script_icon\n"
        )

        v = DuplicateIDValidator(str(config_dir))

        assert v.validate_all() is True
        assert v.errors == []

    def test_constructor_error_is_not_reported_as_duplicate_key(self, config_dir):
        """An unrelated key-construction error must retain its parse category."""
        (config_dir / "scripts.yaml").write_text(
            "!unknown first: {sequence: []}\n!unknown second: {sequence: []}\n"
        )

        v = DuplicateIDValidator(str(config_dir))

        assert v.validate_all() is False
        assert_diagnostic(v, "errors", "could not determine a constructor")
        assert_no_diagnostic(v, "errors", "duplicate key")

    def test_yaml_merge_keys_are_supported(self, config_dir):
        (config_dir / "scripts.yaml").write_text(
            "base: &base\n  sequence: []\nmerged:\n  <<: *base\n"
        )

        v = DuplicateIDValidator(str(config_dir))

        assert v.validate_all() is True

    def test_unhashable_yaml_key_is_reported_as_parse_error(self, config_dir):
        (config_dir / "scripts.yaml").write_text(
            "? [first, second]\n: {sequence: []}\n"
        )

        v = DuplicateIDValidator(str(config_dir))

        assert v.validate_all() is False
        assert_diagnostic(v, "errors", "unhashable key")

    def test_invalid_utf8_scripts_is_reported(self, config_dir):
        (config_dir / "scripts.yaml").write_bytes(b"script: \xff\n")
        validator = DuplicateIDValidator(str(config_dir))
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "failed to parse")

    def test_impossible_date_names_the_file(self, config_dir, validator):
        (config_dir / "scripts.yaml").write_text(
            "s:\n  sequence: []\n  variables:\n    until: 2026-06-31\n"
        )
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "scripts.yaml: failed to parse: day 31")

    @pytest.mark.parametrize(
        ("extra", "expected"), [("", True), ("      transition: 3\n", False)]
    )
    def test_chain_of_merge_keys(self, config_dir, validator, extra, expected):
        """An override of a merged key is legal, a key written twice is not."""
        (config_dir / "scripts.yaml").write_text(
            "evening:\n"
            "  sequence:\n"
            "  - action: light.turn_on\n"
            "    data: &dim\n"
            "      brightness_pct: 40\n"
            "      transition: 2\n"
            f"{extra}"
            "  - action: light.turn_on\n"
            "    data: &bright\n"
            "      <<: *dim\n"
            "      brightness_pct: 90\n"
            "night:\n"
            "  variables:\n"
            "    <<: *bright\n"
            "  sequence: []\n"
        )
        assert validator.validate_all() is expected
        if not expected:
            assert_diagnostic(validator, "errors", ":7: duplicate key: 'transition'")


class TestRepeatedKeysInAutomations:
    def test_two_automations_in_one_mapping_fail(self, config_dir, validator):
        second = _automation("b").replace("- ", "  ", 1)
        (config_dir / "automations.yaml").write_text(_automation("a") + second)
        assert validator.validate_all() is False
        assert_diagnostic(
            validator, "errors", "automations.yaml:5: duplicate key: 'id'"
        )

    def test_two_action_blocks_fail(self, config_dir, validator):
        (config_dir / "automations.yaml").write_text(
            _automation("a") + "  actions: [{delay: 1}]\n"
        )
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "duplicate key: 'actions'")

    def test_nested_anchor_with_override_passes(self, config_dir, validator):
        (config_dir / "automations.yaml").write_text(
            "- id: 'a'\n"
            "  alias: One\n"
            "  triggers: []\n"
            "  actions:\n"
            "  - choose:\n"
            "    - sequence:\n"
            "      - action: light.turn_on\n"
            "        data: &b\n"
            "          <<: {brightness: 1, transition: 2}\n"
            "          brightness: 5\n"
            "  - action: light.turn_on\n"
            "    data:\n"
            "      <<: *b\n"
        )
        assert validator.validate_all() is True
        assert_no_diagnostic(validator, "errors")

    def test_plain_equals_sign_as_key(self, config_dir, validator):
        """Home Assistant reads an unquoted ``=`` key as text."""
        automations = config_dir / "automations.yaml"
        automations.write_text(_automation("a") + "  variables:\n    =: 5\n")
        assert validator.validate_all() is True
        assert_no_diagnostic(validator, "errors")

        automations.write_text(automations.read_text() + "    '=': 6\n")
        repeated = DuplicateIDValidator(str(config_dir))
        assert repeated.validate_all() is False
        assert_diagnostic(repeated, "errors", "duplicate key: '='")


class TestDuplicateIDValidator:
    def test_valid_automations(self, config_dir, validator):
        automations = [
            {"id": "auto_1", "alias": "First", "trigger": [], "action": []},
            {"id": "auto_2", "alias": "Second", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is True
        assert len(validator.errors) == 0

    def test_duplicate_ids_fail(self, config_dir, validator):
        automations = [
            {"id": "same_id", "alias": "First", "trigger": [], "action": []},
            {"id": "same_id", "alias": "Second", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "same_id")

    def test_missing_id_warns(self, config_dir, validator):
        automations = [
            {"alias": "No Id Automation", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is True
        assert_diagnostic(validator, "warnings", "missing")

    def test_empty_file_passes(self, config_dir, validator):
        """No automations.yaml at all — nothing to check."""
        assert validator.validate_all() is True

    def test_nonexistent_dir_errors(self):
        v = DuplicateIDValidator("/nonexistent")
        assert v.validate_all() is False
        assert_diagnostic(v, "errors", "does not exist")

    def test_non_list_automations_handled(self, config_dir, validator):
        f = config_dir / "automations.yaml"
        f.write_text("not_a_list: true\n")
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "must be a list")

    def test_broken_yaml_fails(self, config_dir, validator):
        f = config_dir / "automations.yaml"
        f.write_text("{{{ not valid yaml\n")
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "syntax error")

    def test_empty_file_exists_passes(self, config_dir, validator):
        """File exists but YAML parses to None (empty doc)."""
        f = config_dir / "automations.yaml"
        f.write_text("")
        assert validator.validate_all() is True
        assert len(validator.errors) == 0

    def test_non_dict_entry_handled(self, config_dir, validator):
        automations = [
            "not_a_dict",
            {"id": "ok", "alias": "OK", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "must be a dictionary")

    def test_mixed_duplicates_and_missing(self, config_dir, validator):
        automations = [
            {"id": "dup", "alias": "First", "trigger": [], "action": []},
            {"alias": "No ID", "trigger": [], "action": []},
            {"id": "dup", "alias": "Second", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "dup")
        assert_diagnostic(validator, "warnings", "missing")
        assert_diagnostic(validator, "info", "missing 'id'")

    def test_three_way_duplicate_detected(self, config_dir, validator):
        automations = [
            {"id": "dup", "alias": "A", "trigger": [], "action": []},
            {"id": "dup", "alias": "B", "trigger": [], "action": []},
            {"id": "dup", "alias": "C", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is False
        dup_errors = [e for e in validator.errors if "duplicate" in e.lower()]
        assert len(dup_errors) == 1
        assert "positions" in dup_errors[0]
        assert "[0, 1, 2]" in dup_errors[0]
        assert "A" in dup_errors[0] or "B" in dup_errors[0] or "C" in dup_errors[0]

    def test_duplicate_id_error_lists_positions_and_aliases(
        self, config_dir, validator
    ):
        """L46: the error must include positions and aliases, not just a count."""
        automations = [
            {"id": "dup", "alias": "First", "trigger": [], "action": []},
            {"id": "dup", "alias": "Second", "trigger": [], "action": []},
            {"id": "unique", "alias": "Unique", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is False
        dup_errors = [e for e in validator.errors if "duplicate" in e.lower()]
        assert len(dup_errors) == 1
        assert "positions [0, 1]" in dup_errors[0]
        assert "First" in dup_errors[0]
        assert "Second" in dup_errors[0]

    def test_null_id_treated_as_missing(self, config_dir, validator):
        automations = [
            {"id": None, "alias": "Null ID", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is True
        assert_diagnostic(validator, "warnings", "missing")

    def test_int_id_handled(self, config_dir, validator):
        automations = [
            {"id": 123, "alias": "Int ID", "trigger": [], "action": []},
            {"id": 123, "alias": "Dup Int", "trigger": [], "action": []},
        ]
        write_yaml(config_dir, automations)
        assert validator.validate_all() is False
        assert_diagnostic(validator, "errors", "123")

    @pytest.mark.parametrize(
        ("aid", "expected"), [("1712345678901", False), ("'1712345678901'", True)]
    )
    def test_id_without_quotes_fails(self, config_dir, validator, aid, expected):
        (config_dir / "automations.yaml").write_text(
            f"- id: {aid}\n  alias: A\n  triggers: []\n  actions: []\n"
        )
        assert validator.validate_all() is expected
        if not expected:
            assert_diagnostic(
                validator, "errors", "id 1712345678901 must be a quoted string"
            )

    @pytest.mark.parametrize(
        "text",
        ["- !include automations/a.yaml\n", "!include_dir_merge_list automations\n"],
    )
    def test_included_automation_passes(self, config_dir, validator, text):
        (config_dir / "automations.yaml").write_text(text)
        assert validator.validate_all() is True
        assert_no_diagnostic(validator, "errors")


class TestIdsAcrossFiles:
    @pytest.mark.parametrize(
        ("files", "names"),
        [
            (
                {"packages/hall.yaml": "automation:\n" + _automation("same")},
                "automations.yaml, packages/hall.yaml",
            ),
            (
                {
                    "packages/hall.yaml": "automation:\n"
                    + _automation("same").replace("- ", "  ", 1)
                },
                "automations.yaml, packages/hall.yaml",
            ),
            (
                {"manual/hall.yaml": _automation("same")},
                "automations.yaml, manual/hall.yaml",
            ),
            (
                {
                    "manual/a.yaml": _automation("copy"),
                    "manual/b.yaml": _automation("copy"),
                },
                "manual/a.yaml, manual/b.yaml",
            ),
            (
                {
                    "configuration.yaml": (
                        "homeassistant: !include core.yaml\n"
                        "automation: !include automations.yaml\n"
                    ),
                    "core.yaml": "packages: !include_dir_merge_named packages\n",
                    "packages/all.yaml": "hall: !include ../hall.yaml\n",
                    "hall.yaml": "automation:\n" + _automation("same"),
                },
                "automations.yaml, hall.yaml",
            ),
            (
                {
                    "configuration.yaml": (
                        "automation ui: !include automations.yaml\n"
                        "automation manual:\n- !include hall.yaml\n"
                    ),
                    "hall.yaml": _automation("same").replace("- ", "  ", 1),
                },
                "automations.yaml, hall.yaml",
            ),
        ],
    )
    def test_same_id_in_two_files_fails(self, config_dir, validator, files, names):
        _write_split_config(config_dir, files)
        assert validator.validate_all() is False
        assert len(validator.errors) == 1
        assert names in validator.errors[0]

    @pytest.mark.parametrize(
        ("automations", "message"),
        [(_automation("same") * 2, "at positions [0, 1]"), ("a: [\n", "syntax error")],
    )
    def test_fault_in_one_file_is_reported_once(
        self, config_dir, validator, automations, message
    ):
        _write_split_config(config_dir, {"automations.yaml": automations})
        assert validator.validate_all() is False
        assert len(validator.errors) == 1
        assert message in validator.errors[0]

    def test_different_ids_pass(self, config_dir, validator):
        without_id = "- alias: A\n  triggers: []\n  actions: []\n"
        _write_split_config(
            config_dir,
            {
                "packages/hall.yaml": "automation:\n" + _automation("package"),
                "packages/attic.yaml": "automation:\n" + without_id * 2,
                "manual/a.yaml": _automation("one"),
                "manual/b.yaml": _automation("two"),
            },
        )
        assert validator.validate_all() is True
        assert_no_diagnostic(validator, "errors")


class TestMainFunction:
    def test_main_passes_with_valid_config(self, config_dir, monkeypatch):
        (config_dir / "automations.yaml").write_text(
            "- id: a1\n  alias: A1\n  trigger: []\n  action: []\n"
        )
        monkeypatch.setattr("sys.argv", ["duplicate_ids.py", str(config_dir)])
        assert main() == 0

    def test_main_fails_with_duplicate(self, config_dir, monkeypatch):
        (config_dir / "automations.yaml").write_text(
            "- id: a1\n  alias: A1\n  trigger: []\n  action: []\n"
            "- id: a1\n  alias: A2\n  trigger: []\n  action: []\n"
        )
        monkeypatch.setattr("sys.argv", ["duplicate_ids.py", str(config_dir)])
        assert main() == 1
