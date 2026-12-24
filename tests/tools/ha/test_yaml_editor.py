"""TDD tests for tools/ha/yaml_editor.py — round-trip YAML editing."""

import copy
from pathlib import Path

import pytest
import yaml
from homeassistant.util.yaml import dump

from tools.ha.yaml_editor import ValidationError, YAMLEditor


def _write_yaml(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Cycle 1: round-trip load/dump
# ---------------------------------------------------------------------------


def test_round_trip_preserves_content(tmp_path):
    """A YAML file loaded and dumped back should be semantically identical."""

    yaml_content = """\
- id: abc123
  alias: Test Automation
  description: "A test"
  triggers:
    - trigger: state
      entity_id: binary_sensor.test
      to: "on"
  conditions: []
  actions:
    - action: notify.test
      data:
        message: Hello
  mode: single
"""
    path = tmp_path / "automations.yaml"
    _write_yaml(path, yaml_content)

    editor = YAMLEditor(path)
    data = editor.load()
    editor.dump(data, path)
    roundtripped = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert isinstance(data, list)
    assert len(data) == 1
    assert data[0]["alias"] == "Test Automation"
    assert roundtripped == yaml.safe_load(yaml_content)


def test_round_trip_preserves_comments(tmp_path):
    """Comments survive a round-trip load + dump."""

    yaml_content = """\
# A header comment about this file
- id: abc123
  # This alias is important
  alias: Test Automation
  triggers: []
  conditions: []
  actions: []
  mode: single
# A footer comment
"""
    path = tmp_path / "automations.yaml"
    _write_yaml(path, yaml_content)

    editor = YAMLEditor(path)
    data = editor.load()
    editor.dump(data, path)

    roundtripped = path.read_text(encoding="utf-8")
    assert "# A header comment" in roundtripped
    assert "# This alias is important" in roundtripped
    assert "# A footer comment" in roundtripped


def test_round_trip_preserves_order(tmp_path):
    """The order of keys and list items is preserved."""

    yaml_content = """\
- id: bbb
  alias: Beta
  triggers: []
  conditions: []
  actions: []
  mode: single
- id: aaa
  alias: Alpha
  triggers: []
  conditions: []
  actions: []
  mode: single
- id: ccc
  alias: Gamma
  triggers: []
  conditions: []
  actions: []
  mode: single
"""
    path = tmp_path / "automations.yaml"
    _write_yaml(path, yaml_content)

    editor = YAMLEditor(path)
    data = editor.load()
    editor.dump(data, path)

    roundtripped = path.read_text(encoding="utf-8")
    bbb_pos = roundtripped.index("Beta")
    aaa_pos = roundtripped.index("Alpha")
    gamma_pos = roundtripped.index("Gamma")
    assert bbb_pos < aaa_pos < gamma_pos, "Order should be Beta, Alpha, Gamma"


def test_load_empty_file(tmp_path):
    """An empty file loads as None."""

    path = tmp_path / "empty.yaml"
    _write_yaml(path, "")

    editor = YAMLEditor(path)
    data = editor.load()
    assert data is None


def test_load_nonexistent_file(tmp_path):
    """Loading a nonexistent file raises FileNotFoundError."""

    path = tmp_path / "nonexistent.yaml"
    editor = YAMLEditor(path)
    with pytest.raises(FileNotFoundError):
        editor.load()


def test_dump_creates_file(tmp_path):
    """Dump writes the file if it doesn't exist."""

    path = tmp_path / "new.yaml"
    editor = YAMLEditor(path)
    editor.dump(None, path)
    assert path.exists()


def test_load_scripts_dict(tmp_path):
    """Scripts.yaml is a dict, not a list. The editor handles both."""

    yaml_content = """\
notify_on_doorbell:
  alias: Notify on Doorbell
  sequence:
    - action: notify.test
      data:
        message: Ding!
"""
    path = tmp_path / "scripts.yaml"
    _write_yaml(path, yaml_content)

    editor = YAMLEditor(path)
    data = editor.load()
    assert isinstance(data, dict)
    assert "notify_on_doorbell" in data
    assert data["notify_on_doorbell"]["alias"] == "Notify on Doorbell"


# ---------------------------------------------------------------------------
# Cycle 2: find / add / update / remove automations by alias
# ---------------------------------------------------------------------------

AUTOMATIONS_FIXTURE = """\
- id: abc
  alias: Morning Routine
  triggers:
    - trigger: time
      at: "07:00:00"
  conditions: []
  actions:
    - action: light.turn_on
      target:
        entity_id: light.kitchen
  mode: single
- id: def
  alias: Evening Scene
  triggers:
    - trigger: sun
      event: sunset
  conditions: []
  actions:
    - action: scene.turn_on
      target:
        entity_id: scene.evening
  mode: single
- id: ghi
  alias: Doorbell Alert
  triggers:
    - trigger: state
      entity_id: binary_sensor.doorbell
      to: "on"
  conditions: []
  actions:
    - action: notify.mobile
      data:
        message: Someone at the door!
  mode: single
"""


@pytest.fixture
def automation_editor(tmp_path):

    path = tmp_path / "automations.yaml"
    _write_yaml(path, AUTOMATIONS_FIXTURE)
    return YAMLEditor(path)


class TestFindAutomation:
    def test_find_by_alias_returns_index(self, automation_editor):
        editor = automation_editor
        idx = editor.find_automation("Evening Scene")
        assert idx == 1

    def test_find_by_alias_returns_none_when_missing(self, automation_editor):
        editor = automation_editor
        idx = editor.find_automation("Nonexistent Automation")
        assert idx is None

    def test_find_on_empty_list(self, tmp_path):

        path = tmp_path / "automations.yaml"
        _write_yaml(path, "[]")

        editor = YAMLEditor(path)
        idx = editor.find_automation("Anything")
        assert idx is None


class TestAddAutomation:
    def test_append_new_automation(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        new = {
            "alias": "New Automation",
            "id": "new_id",
            "triggers": [{"trigger": "time", "at": "12:00:00"}],
            "conditions": [],
            "actions": [{"action": "notify.test"}],
            "mode": "single",
        }
        editor.add_automation(new)
        editor.save()

        reloaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert len(reloaded) == 4
        assert reloaded[-1] == new

    def test_add_to_empty_file(self, tmp_path):

        path = tmp_path / "automations.yaml"
        _write_yaml(path, "[]")

        editor = YAMLEditor(path)
        editor.add_automation(
            {
                "alias": "Solo",
                "id": "solo",
                "triggers": [],
                "conditions": [],
                "actions": [],
                "mode": "single",
            }
        )
        editor.save()

        reloaded = YAMLEditor(path).load()
        assert len(reloaded) == 1
        assert reloaded[0]["alias"] == "Solo"

    def test_add_duplicate_alias_raises(self, automation_editor):
        editor = automation_editor
        with pytest.raises(ValueError, match="already exists"):
            editor.add_automation(
                {"alias": "Morning Routine", "triggers": [], "actions": []}
            )


class TestUpdateAutomation:
    def test_update_by_alias(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.update_automation(
            "Evening Scene", {"alias": "Evening Scene", "description": "Updated"}
        )
        editor.save()

        reloaded = YAMLEditor(path).load()
        assert reloaded[1]["description"] == "Updated"
        # Unaffected fields remain
        assert reloaded[1]["alias"] == "Evening Scene"

    def test_update_adds_new_key(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.update_automation("Doorbell Alert", {"max_exceeded": "silent"})
        editor.save()

        reloaded = YAMLEditor(path).load()
        assert reloaded[2]["max_exceeded"] == "silent"

    def test_update_of_merged_key_leaves_comment_in_other_entry(self, tmp_path):
        path = tmp_path / "automations.yaml"
        source = """\
- &base
  alias: A
  triggers:
  - trigger: state
    entity_id: light.a
  # about the conditions of A
  conditions: []
- <<: *base
  alias: B
"""
        _write_yaml(path, source)

        editor = YAMLEditor(path)
        editor.update_automation("B", {"triggers": []})
        editor.save()

        assert path.read_text(encoding="utf-8") == f"{source}  triggers: []\n"

    def test_update_missing_alias_raises(self, automation_editor):
        editor = automation_editor
        with pytest.raises(ValueError, match="Not Found"):
            editor.update_automation("Not Found", {"x": 1})


class TestRemoveAutomation:
    def test_remove_by_alias(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.remove_automation("Evening Scene")
        editor.save()

        reloaded = YAMLEditor(path).load()
        assert len(reloaded) == 2
        aliases = [a["alias"] for a in reloaded]
        assert "Evening Scene" not in aliases
        assert "Morning Routine" in aliases
        assert "Doorbell Alert" in aliases

    def test_remove_missing_alias_raises(self, automation_editor):
        editor = automation_editor
        with pytest.raises(ValueError, match="Not Found"):
            editor.remove_automation("Not Found")

    def test_remove_last_automation(self, tmp_path):

        path = tmp_path / "automations.yaml"
        _write_yaml(
            path,
            """\
- id: only
  alias: The Only One
  triggers: []
  conditions: []
  actions: []
  mode: single
""",
        )

        editor = YAMLEditor(path)
        editor.remove_automation("The Only One")
        editor.save()

        reloaded = YAMLEditor(path).load()
        assert reloaded == []

    @pytest.mark.parametrize(
        "last", ["conditions: []", "variables: {}", "tags: [a]", "description:"]
    )
    @pytest.mark.parametrize("start", ["- ", "- # about B\n  ", "-\n  # about B\n  "])
    def test_remove_keeps_comment_indented_under_entry_above(
        self, tmp_path, last, start
    ):
        above = f"- alias: A\n  {last}\n  # conditions:\n  # - condition: sun\n"
        path = tmp_path / "automations.yaml"
        _write_yaml(path, f"{above}{start}alias: B\n  mode: single\n")

        editor = YAMLEditor(path)
        editor.remove_automation("B")
        editor.save()

        assert path.read_text(encoding="utf-8") == above


class TestCommentsBetweenEntries:
    """ruamel.yaml keeps the comments above an entry inside the entry before it."""

    @pytest.mark.parametrize(
        "last",
        [
            "mode: single",
            "mode: single  # note",
            "triggers:\n  - trigger: sun",
            "triggers:\n  - {trigger: sun, event: sunset}  # note",
            "data: {}",
            "description: |\n    Two\n    lines",
        ],
    )
    @pytest.mark.parametrize("kind", ["automation", "script"])
    def test_headings_stay_above_their_entries(self, tmp_path, kind, last):
        start = "- alias: {}" if kind == "automation" else "{}:"
        entries = {name: f"{start.format(name)}\n  {last}\n" for name in "abc"}
        source = "".join(f"# about {name}\n{entries[name]}" for name in entries)
        source += "# - alias: paused\n#   mode: single\n"
        path = tmp_path / "entries.yaml"

        for name, entry in entries.items():
            for operation, args, changed in (
                ("remove", [name], ""),
                ("update", [name, {"max": 2}], f"{entry}  max: 2\n"),
            ):
                _write_yaml(path, source)
                editor = YAMLEditor(path)
                getattr(editor, f"{operation}_{kind}")(*args)
                editor.save()
                saved = path.read_text(encoding="utf-8")
                assert saved == source.replace(entry, changed)

    @pytest.mark.parametrize("last", ["trigger: sun", "trigger: state\n    to:"])
    def test_replaced_list_keeps_the_comment_below_it(self, tmp_path, last):
        path = tmp_path / "automations.yaml"
        source = "- alias: A\n  triggers: {}\n  # about the actions\n  actions: []\n"
        _write_yaml(path, source.format(f"\n  - {last}"))

        editor = YAMLEditor(path)
        editor.update_automation("A", {"triggers": []})
        editor.save()

        assert path.read_text(encoding="utf-8") == source.format("[]")

    @pytest.mark.parametrize(
        "value",
        [" *same", "\n  - *same", "\n  - &x\n    a: 1\n  # about x\n  - *x"],
    )
    @pytest.mark.parametrize(
        ("operation", "args", "changed"),
        [
            ("remove", ["C"], ""),
            (
                "update",
                ["C", {"variables": {}}],
                "- alias: C\n  variables: {}\n",
            ),
        ],
    )
    def test_edit_of_alias_leaves_the_comment_below_the_anchor(
        self, tmp_path, operation, args, changed, value
    ):
        path = tmp_path / "automations.yaml"
        source = (
            "- alias: A\n  variables: &same\n    a: 1\n# about B\n"
            "- alias: B\n  variables: *same\n"
        )
        _write_yaml(path, f"{source}- alias: C\n  variables:{value}\n")

        editor = YAMLEditor(path)
        getattr(editor, f"{operation}_automation")(*args)
        editor.save()

        assert path.read_text(encoding="utf-8") == source + changed

    @pytest.mark.parametrize(
        ("kind", "entry", "empty"),
        [("automation", "- alias: a\n", []), ("script", "a:\n  mode: single\n", {})],
    )
    def test_remove_only_entry_keeps_comments(self, tmp_path, kind, entry, empty):
        path = tmp_path / "entries.yaml"
        _write_yaml(path, f"# about a\n{entry}# paused\n")

        editor = YAMLEditor(path)
        getattr(editor, f"remove_{kind}")("a")
        editor.save()

        text = path.read_text(encoding="utf-8")
        assert text.startswith("# about a\n# paused\n")
        assert yaml.safe_load(text) == empty

    def test_comments_at_the_end_survive_several_saves(self, tmp_path):
        path = tmp_path / "scripts.yaml"
        source = "# My scripts\na:\n  mode: single\nb:\n  mode: single\n"
        end = "# paused:\n#   mode: single\n"
        _write_yaml(path, source + end)

        editor = YAMLEditor(path)
        for name in "ab":
            editor.update_script(name, {"mode": "queued"})
            editor.save()
        saved = path.read_text(encoding="utf-8")
        assert saved == source.replace("single", "queued") + end

        for name in "ba":
            editor.remove_script(name)
            editor.save()
        editor.add_script("c", {"mode": "single"})
        editor.save()
        saved = path.read_text(encoding="utf-8")
        assert saved == f"# My scripts\n{end}c:\n  mode: single\n"

    def test_renamed_script_keeps_the_comments_at_its_key(self, tmp_path):
        path = tmp_path / "scripts.yaml"
        script = "{}:  # note\n  # about the mode\n  mode: single\n"
        _write_yaml(path, script.format("a") + "# paused:\n")

        editor = YAMLEditor(path)
        editor.add_script("b", copy.deepcopy(editor.load()["a"]))
        editor.remove_script("a")
        editor.save()

        assert script.format("b") in path.read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        ("kind", "args", "expected"),
        [
            ("automation", [{"alias": "A"}], [{"alias": "A"}]),
            ("script", ["a", {"alias": "A"}], {"a": {"alias": "A"}}),
        ],
    )
    def test_add_to_comment_only_file_keeps_comments(
        self, tmp_path, kind, args, expected
    ):
        path = tmp_path / "entries.yaml"
        comments = "# My notes\n#\n# - alias: paused\n"
        _write_yaml(path, comments)

        editor = YAMLEditor(path)
        getattr(editor, f"add_{kind}")(*args)
        editor.save()

        text = path.read_text(encoding="utf-8")
        assert text.startswith(comments)
        assert yaml.safe_load(text) == expected


SAVED_BY_HOME_ASSISTANT = dump(
    [
        {
            "alias": "A",
            "triggers": [{"trigger": "state", "entity_id": ["sun.sun"]}],
            "conditions": [],
            "mode": "single",
        }
    ]
)
INDENTED_LISTS = """\
  - alias: A
    triggers:
      - trigger: state
        entity_id:
          - sun.sun
    conditions: []
    variables:
      code: !secret alarm_code
    mode: single
"""


@pytest.mark.parametrize("source", [SAVED_BY_HOME_ASSISTANT, INDENTED_LISTS])
def test_update_changes_one_line_only(tmp_path, source):
    path = tmp_path / "automations.yaml"
    _write_yaml(path, source)

    editor = YAMLEditor(path)
    editor.update_automation("A", {"mode": "restart"})
    editor.save()

    assert path.read_text(encoding="utf-8") == source.replace("single", "restart")


def test_save_keeps_long_texts_of_other_entries(tmp_path):
    """Wrapping at 80 columns changes the value of each of these texts."""
    path = tmp_path / "automations.yaml"
    source = r"""- alias: A
  message: >
    {% if is_state('binary_sensor.driveway', 'on') %}
      {{ 'Car in the driveway' if trigger.id == 'Front door camera' else 'Unknown' }}
    {% endif %}
  title: "The code of the parcel locker is valid: {{ trigger.payload is search '\\d '}}"
  variables:
    a key without quotes that is so long that it needs more than eighty columns or so: 1
- alias: B
"""
    _write_yaml(path, source)

    editor = YAMLEditor(path)
    editor.update_automation("B", {"mode": "single"})
    editor.save()

    before, after = yaml.safe_load(source), yaml.safe_load(path.read_text())
    assert after == [before[0], {"alias": "B", "mode": "single"}]


class TestValuesFromTheFile:
    """Home Assistant reads 10:00 as 600 seconds, but '10:00' as ten hours."""

    SOURCE = """\
- alias: A
  actions:
  - action: light.turn_on  # hallway
  # wait ten minutes
  - delay: 10:00
  - {action: light.turn_off, enabled: off}
  - wait_for_trigger: []
    timeout: 10:00
# about B
- alias: B
  actions: []
"""

    def test_update_quotes_only_new_strings(self, tmp_path):
        path = tmp_path / "automations.yaml"
        _write_yaml(path, self.SOURCE)

        editor = YAMLEditor(path)
        actions = editor.load()[0]["actions"]
        actions[3]["timeout"] = "1:30"
        actions.append({"delay": "2:30"})
        editor.update_automation("A", {"actions": actions})
        editor.save()

        assert path.read_text(encoding="utf-8") == self.SOURCE.replace(
            "    timeout: 10:00\n", "    timeout: '1:30'\n  - delay: '2:30'\n"
        )

    @pytest.mark.parametrize(
        ("last", "change", "changed"),
        [
            (
                "- delay: 5",
                lambda values: values[-1].update(enabled=False),
                "- delay: 5\n    enabled: false",
            ),
            (
                "- delay: 5",
                lambda values: values.insert(0, {"delay": 1}),
                "- delay: 1\n  - delay: 5",
            ),
            ("- 5", lambda values: values.append(6), "- 5\n  - 6"),
            ("- sun", lambda values: values.insert(0, "moon"), "- moon\n  - sun"),
        ],
    )
    def test_change_inside_a_list_keeps_the_next_heading(
        self, tmp_path, last, change, changed
    ):
        path = tmp_path / "automations.yaml"
        source = "- alias: A\n  values:\n  {}\n# about B\n- alias: B\n"
        _write_yaml(path, source.format(last))

        editor = YAMLEditor(path)
        values = editor.load()[0]["values"]
        change(values)
        editor.update_automation("A", {"values": values, "mode": "single"})
        editor.save()

        assert path.read_text(encoding="utf-8") == source.format(
            f"{changed}\n  mode: single"
        )

    def test_loaded_texts_are_ordinary_strings(self, tmp_path):
        """Some YAML and JSON libraries refuse a subclass of str."""
        path = tmp_path / "automations.yaml"
        _write_yaml(path, self.SOURCE)

        entry = YAMLEditor(path).load()[1]

        assert yaml.safe_dump(dict(entry, actions=0)) == "actions: 0\nalias: B\n"

    def test_added_copy_keeps_values_and_comments(self, tmp_path):
        path = tmp_path / "automations.yaml"
        _write_yaml(path, self.SOURCE)

        editor = YAMLEditor(path)
        entry = copy.deepcopy(editor.load()[0])
        entry["alias"] = "C"
        editor.remove_automation("A")
        editor.add_automation(entry)
        editor.save()

        source_a, source_b = self.SOURCE.split("# about B\n")
        assert path.read_text(encoding="utf-8").startswith(
            f"# about B\n{source_b}{source_a.replace('alias: A', 'alias: C')}"
        )


class TestSaveInPlace:
    def test_save_writes_back_to_same_file(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.add_automation(
            {
                "alias": "Added",
                "id": "added",
                "triggers": [],
                "conditions": [],
                "actions": [],
                "mode": "single",
            }
        )
        editor.save()

        # Re-load from same path
        reloaded = YAMLEditor(path).load()
        assert len(reloaded) == 4
        assert reloaded[-1]["alias"] == "Added"


# ---------------------------------------------------------------------------
# Cycle 3: atomic write with validation gate
# ---------------------------------------------------------------------------


class FakeValidator:
    """Callable that passes or fails based on a predicate."""

    def __init__(self, *, should_pass: bool = True):
        self.should_pass = should_pass
        self.validated_path: Path | None = None
        self.call_count = 0

    def __call__(self, path: Path) -> bool:
        self.validated_path = path
        self.call_count += 1
        return self.should_pass


class TestAtomicSave:
    def test_validator_passed_saves_atomically(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.add_automation(
            {
                "alias": "New",
                "id": "new",
                "triggers": [],
                "conditions": [],
                "actions": [],
                "mode": "single",
            }
        )

        validator = FakeValidator(should_pass=True)
        editor.save(validator=validator)

        assert validator.call_count == 1
        assert validator.validated_path is not None
        # Temp file should be cleaned up (moved to target)
        assert not validator.validated_path.exists()
        # Target file is updated
        reloaded = YAMLEditor(path).load()
        assert len(reloaded) == 4

    def test_validator_fails_preserves_original(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.add_automation(
            {
                "alias": "Bad",
                "id": "bad",
                "triggers": [],
                "conditions": [],
                "actions": [],
                "mode": "single",
            }
        )

        original_content = path.read_text(encoding="utf-8")

        validator = FakeValidator(should_pass=False)
        with pytest.raises(ValidationError, match="validation failed"):
            editor.save(validator=validator)

        assert validator.call_count == 1
        # Temp file should be cleaned up
        assert not validator.validated_path.exists()
        # Target file is unchanged
        assert path.read_text(encoding="utf-8") == original_content

    def test_save_without_validator_overwrites_directly(self, automation_editor):

        path = automation_editor.path
        editor = automation_editor
        editor.add_automation(
            {
                "alias": "Direct",
                "id": "direct",
                "triggers": [],
                "conditions": [],
                "actions": [],
                "mode": "single",
            }
        )
        editor.save()  # No validator — direct overwrite

        reloaded = YAMLEditor(path).load()
        assert len(reloaded) == 4

    def test_save_preserves_existing_permissions(self, automation_editor):
        path = automation_editor.path
        path.chmod(0o600)
        editor = automation_editor
        editor.add_automation({"alias": "Perms", "triggers": [], "actions": []})
        editor.save()
        assert path.stat().st_mode & 0o777 == 0o600

    def test_save_without_validator_keeps_original_on_dump_crash(
        self, automation_editor, monkeypatch
    ):
        """save() with no validator must not corrupt the original if dump raises
        mid-write."""
        import pytest

        path = automation_editor.path
        original = path.read_text(encoding="utf-8")
        editor = automation_editor
        editor.load()
        editor.add_automation({"alias": "B", "triggers": [], "actions": []})

        def boom(self, data, target):
            target.write_text("")
            raise RuntimeError("disk full mid-write")

        monkeypatch.setattr(YAMLEditor, "dump", boom)

        with pytest.raises(RuntimeError):
            editor.save()
        assert path.read_text() == original  # original must survive the crash
        assert list(path.parent.glob(".automations.yaml.*.tmp")) == []

    def test_save_propagates_replace_error_and_cleans_temp(
        self, automation_editor, monkeypatch
    ):
        from tools import common

        path = automation_editor.path
        original = path.read_text(encoding="utf-8")
        editor = automation_editor
        editor.load()
        editor.add_automation({"alias": "B", "triggers": [], "actions": []})

        def fail_replace(*args, **kwargs):
            raise OSError("rename failed")

        monkeypatch.setattr(common.os, "replace", fail_replace)

        with pytest.raises(OSError, match="rename failed"):
            editor.save()

        assert path.read_text() == original
        assert list(path.parent.glob(".automations.yaml.*.tmp")) == []

    def test_save_with_validation_on_empty_data_noop(self, tmp_path):

        path = tmp_path / "new.yaml"
        editor = YAMLEditor(path)
        validator = FakeValidator(should_pass=True)
        # No data loaded, save is a no-op
        editor.save(validator=validator)
        assert validator.call_count == 0


# ---------------------------------------------------------------------------
# Dict helpers (scripts.yaml support)
# ---------------------------------------------------------------------------


SCRIPTS_FIXTURE = """\
morning_routine:
  alias: Morning Routine
  sequence:
    - action: light.turn_on
      target:
        entity_id: light.kitchen
evening_scene:
  alias: Evening Scene
  sequence:
    - action: scene.turn_on
      target:
        entity_id: scene.evening
"""


@pytest.fixture
def scripts_editor(tmp_path):

    path = tmp_path / "scripts.yaml"
    _write_yaml(path, SCRIPTS_FIXTURE)
    return YAMLEditor(path)


class TestDictHelpers:
    def test_add_script(self, scripts_editor):

        path = scripts_editor.path
        editor = scripts_editor
        editor.add_script("new_script", {"alias": "New Script", "sequence": []})
        editor.save()
        reloaded = YAMLEditor(path).load()
        assert isinstance(reloaded, dict)
        assert "new_script" in reloaded
        assert reloaded["new_script"]["alias"] == "New Script"

    def test_add_script_duplicate_key_raises(self, scripts_editor):
        editor = scripts_editor
        with pytest.raises(ValueError, match="already exists"):
            editor.add_script("morning_routine", {"sequence": []})

    def test_add_script_on_list_data_raises_type_error(self, tmp_path):

        path = tmp_path / "automations.yaml"
        _write_yaml(path, AUTOMATIONS_FIXTURE)
        editor = YAMLEditor(path)
        with pytest.raises(TypeError, match="expected a dict"):
            editor.add_script("x", {"sequence": []})

    def test_update_script(self, scripts_editor):

        path = scripts_editor.path
        editor = scripts_editor
        editor.update_script("morning_routine", {"description": "Updated"})
        editor.save()
        reloaded = YAMLEditor(path).load()
        assert reloaded["morning_routine"]["description"] == "Updated"

    def test_update_script_missing_key_raises(self, scripts_editor):
        editor = scripts_editor
        with pytest.raises(ValueError, match="not found"):
            editor.update_script("ghost", {"x": 1})

    def test_remove_script(self, scripts_editor):

        path = scripts_editor.path
        editor = scripts_editor
        editor.remove_script("evening_scene")
        editor.save()
        reloaded = YAMLEditor(path).load()
        assert "evening_scene" not in reloaded
        assert "morning_routine" in reloaded

    def test_remove_script_keeps_comment_indented_under_script_above(self, tmp_path):
        path = tmp_path / "scripts.yaml"
        above = "a:\n  sequence: []\n  # mode: queued\n"
        below = "c:\n  sequence: []\n"
        _write_yaml(path, f"{above}b:\n  # about b\n  sequence: []\n{below}")

        editor = YAMLEditor(path)
        editor.remove_script("b")
        editor.save()

        assert path.read_text(encoding="utf-8") == above + below

    def test_remove_script_missing_key_raises(self, scripts_editor):
        editor = scripts_editor
        with pytest.raises(ValueError, match="not found"):
            editor.remove_script("ghost")


class TestMappingUpdates:
    @pytest.mark.parametrize("kind", ["automation", "script"])
    def test_mapping_updates_apply_same_merge_contract(
        self, automation_editor, scripts_editor, kind
    ):

        if kind == "automation":
            path = automation_editor.path
            editor = automation_editor
            editor.update_automation("Evening Scene", {"description": "Updated"})
            editor.save()
            data = YAMLEditor(path).load()
            target = data[1]
        else:
            path = scripts_editor.path
            editor = scripts_editor
            editor.update_script("morning_routine", {"description": "Updated"})
            editor.save()
            data = YAMLEditor(path).load()
            target = data["morning_routine"]

        assert target["description"] == "Updated"
        assert target["sequence" if kind == "script" else "actions"] is not None

    @pytest.mark.parametrize(
        ("kind", "target", "message"),
        [
            ("automation", "Missing Automation", "Automation with alias"),
            ("script", "missing_script", "Script 'missing_script' not found"),
        ],
    )
    def test_mapping_updates_keep_missing_target_errors(
        self, automation_editor, scripts_editor, kind, target, message
    ):
        if kind == "automation":
            editor = automation_editor
            with pytest.raises(ValueError, match=message):
                editor.update_automation(target, {"description": "Updated"})
        else:
            editor = scripts_editor
            with pytest.raises(ValueError, match=message):
                editor.update_script(target, {"description": "Updated"})


class TestTypeGuard:
    def test_add_automation_on_scripts_raises_type_error(self, tmp_path):

        path = tmp_path / "scripts.yaml"
        _write_yaml(path, SCRIPTS_FIXTURE)
        editor = YAMLEditor(path)
        with pytest.raises(TypeError, match="expected a list"):
            editor.add_automation({"alias": "X"})

    def test_update_automation_on_scripts_raises_type_error(self, tmp_path):

        path = tmp_path / "scripts.yaml"
        _write_yaml(path, SCRIPTS_FIXTURE)
        editor = YAMLEditor(path)
        with pytest.raises(TypeError, match="expected a list"):
            editor.update_automation("x", {})

    def test_remove_automation_on_scripts_raises_type_error(self, tmp_path):

        path = tmp_path / "scripts.yaml"
        _write_yaml(path, SCRIPTS_FIXTURE)
        editor = YAMLEditor(path)
        with pytest.raises(TypeError, match="expected a list"):
            editor.remove_automation("x")

    @pytest.mark.parametrize(
        "operation", ["add_script", "update_script", "remove_script"]
    )
    def test_dict_operations_on_list_raise_type_error(self, tmp_path, operation):

        path = tmp_path / "automations.yaml"
        _write_yaml(path, AUTOMATIONS_FIXTURE)
        editor = YAMLEditor(path)
        with pytest.raises(TypeError, match="expected a dict"):
            if operation == "add_script":
                editor.add_script("x", {"sequence": []})
            elif operation == "update_script":
                editor.update_script("x", {})
            else:
                editor.remove_script("x")


# ---------------------------------------------------------------------------
# L15: Additional round-trip and error-propagation tests
# ---------------------------------------------------------------------------


def test_dump_to_round_trip(tmp_path):
    """L15: dump_to(target) writes valid YAML re-readable by load()."""

    src = tmp_path / "a.yaml"
    dst = tmp_path / "b.yaml"
    _write_yaml(src, "- alias: A\n  triggers: []\n  actions: []\n")
    e = YAMLEditor(src)
    data = e.load()
    with open(dst, "w", encoding="utf-8") as f:
        e.dump_to(data, f)
    e2 = YAMLEditor(dst)
    e2.load()
    assert e2.find_automation("A") is not None


def test_dump_accepts_string_path(tmp_path):

    src = tmp_path / "source.yaml"
    dst = tmp_path / "target.yaml"
    _write_yaml(src, "- alias: A\n")
    data = YAMLEditor(src).load()

    YAMLEditor(src).dump(data, str(dst))

    assert "alias: A" in dst.read_text()


def test_save_propagates_validator_exception(tmp_path):
    """L15: if the validator raises, save() must propagate."""

    path = tmp_path / "automations.yaml"
    _write_yaml(path, "- alias: A\n")
    e = YAMLEditor(path)
    e.load()

    def bad_validator(_p):
        raise ValueError("bad")

    with pytest.raises(ValueError, match="bad"):
        e.save(validator=bad_validator)


def test_unicode_alias_round_trip(tmp_path):
    """L15: non-ASCII aliases must survive load -> save -> load."""

    path = tmp_path / "automations.yaml"
    _write_yaml(path, "- alias: ☕ Coffee ☕\n  triggers: []\n  actions: []\n")
    e = YAMLEditor(path)
    e.load()
    e.save()
    e2 = YAMLEditor(path)
    e2.load()
    assert e2.find_automation("☕ Coffee ☕") is not None


def test_lazy_empty_file_is_loaded_once(tmp_path, monkeypatch):

    path = tmp_path / "empty.yaml"
    path.write_text("", encoding="utf-8")
    editor = YAMLEditor(path)
    original_load = editor.load
    calls = 0

    def load_once():
        nonlocal calls
        calls += 1
        return original_load()

    monkeypatch.setattr(editor, "load", load_once)
    assert editor.find_automation("missing") is None
    assert editor.find_automation("missing") is None
    assert calls == 1


def test_lazy_missing_file_stays_save_noop_until_add(tmp_path, monkeypatch):

    path = tmp_path / "automations.yaml"
    editor = YAMLEditor(path)
    original_load = editor.load
    calls = 0

    def load_once():
        nonlocal calls
        calls += 1
        return original_load()

    monkeypatch.setattr(editor, "load", load_once)
    assert editor.find_automation("missing") is None
    editor.save()
    assert not path.exists()
    editor.add_automation({"alias": "New"})
    editor.save()
    assert path.exists()
    assert calls == 1
