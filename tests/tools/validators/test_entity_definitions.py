"""Unit tests for EntityDefinitionExtractor."""

import json
from pathlib import Path

import homeassistant.components
import pytest
from homeassistant.components.template.const import PLATFORMS
from homeassistant.const import Platform

from tools.validators.entity_definitions import (
    _INPUT_HELPER_DOMAINS,
    _SECTIONS_WITHOUT_ENTITIES,
    _TEMPLATE_ENTITY_DOMAINS,
    EntityDefinitionExtractor,
)


@pytest.fixture
def extractor_factory(tmp_path):
    storage = tmp_path / ".storage"
    storage.mkdir()

    def factory(warnings=None, info=None):
        return EntityDefinitionExtractor(
            tmp_path,
            storage,
            [] if warnings is None else warnings,
            [] if info is None else info,
        )

    return factory


@pytest.fixture
def extractor(extractor_factory):
    return extractor_factory()


def test_extracts_builtin_entities(extractor):
    entities = extractor.get_config_defined_entities()
    assert "sun.sun" in entities
    assert "zone.home" in entities


def test_template_sensor_with_null_sensors_does_not_crash(tmp_path, extractor):
    """A null template sensor mapping does not crash extraction."""
    (tmp_path / "configuration.yaml").write_text(
        "sensor:\n  - platform: template\n    sensors:\n"
    )
    # Must not raise TypeError.
    entities = extractor.get_config_defined_entities()
    assert isinstance(entities, set)


def test_extracts_timer_counter_schedule_helpers(tmp_path, extractor):
    """Timer, counter, and schedule helpers are extracted."""
    (tmp_path / "configuration.yaml").write_text(
        "timer:\n"
        "  laundry:\n"
        "    duration: '00:30:00'\n"
        "counter:\n"
        "  coffee_count:\n"
        "    initial: 0\n"
        "schedule:\n"
        "  work_hours:\n"
        "    monday:\n"
        "      - from: '09:00'\n"
        "        to: '17:00'\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "timer.laundry" in entities
    assert "counter.coffee_count" in entities
    assert "schedule.work_hours" in entities


def test_extracts_single_dict_template_form(tmp_path, extractor):
    """A single-dict template form is extracted like the list form."""
    (tmp_path / "configuration.yaml").write_text(
        "template:\n  - sensor:\n      name: My Sensor\n      state: '42'\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "sensor.my_sensor" in entities


def test_extracts_group_entity(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text(
        "group:\n  my_group:\n    entities: []\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "group.my_group" in entities


def test_extracts_input_helpers(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text(
        "input_boolean:\n  test_switch:\n    name: Test\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "input_boolean.test_switch" in entities


def test_extracts_template_list_entities(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text(
        "template:\n  - sensor:\n      - name: Anyone Home\n        state: 'on'\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "sensor.anyone_home" in entities


def test_extracts_template_dict_entities(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text(
        "template:\n  sensor:\n    - name: Dict Template\n      state: 'on'\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "sensor.dict_template" in entities


def test_ignores_platform_template_sensor(tmp_path, extractor):
    """Home Assistant no longer creates entities from this form."""
    (tmp_path / "configuration.yaml").write_text(
        "sensor:\n"
        "  - platform: template\n"
        "    sensors:\n"
        "      custom_temp:\n"
        "        value_template: '{{ 42 }}'\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "sensor.custom_temp" not in entities


def test_extracts_automation_entity_from_alias(tmp_path, extractor):
    (tmp_path / "automations.yaml").write_text(
        "- alias: Morning Lights\n"
        "  trigger:\n"
        "    platform: time\n"
        "  action:\n"
        "    service: test\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "automation.morning_lights" in entities


def test_automation_without_alias_is_not_named_after_its_id(tmp_path, extractor):
    (tmp_path / "automations.yaml").write_text(
        "- id: backup_lights\n"
        "  trigger:\n    platform: time\n"
        "  action:\n    service: test\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "automation.backup_lights" not in entities


def test_automation_empty_alias_and_id_skipped(tmp_path, extractor):
    """When alias is empty and id is only symbols, nothing is added."""
    (tmp_path / "automations.yaml").write_text(
        "- alias:\n  trigger:\n    platform: time\n  action:\n    service: test\n"
    )
    entities = extractor.get_config_defined_entities()
    assert not any(e.startswith("automation.") for e in entities)


def test_extracts_script_entity(tmp_path, extractor):
    (tmp_path / "scripts.yaml").write_text(
        "disable_alarm_timed:\n  alias: Disable Alarm\n  sequence: []\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "script.disable_alarm_timed" in entities


def test_script_invalid_object_id_skipped(tmp_path, extractor):
    (tmp_path / "scripts.yaml").write_text(
        "UPPERCASE_SCRIPT:\n  sequence: []\nvalid_script:\n  sequence: []\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "script.UPPERCASE_SCRIPT" not in entities
    assert "script.valid_script" in entities


def test_extracts_scene_entity(tmp_path, extractor):
    (tmp_path / "scenes.yaml").write_text("- name: Office Night\n  entities: {}\n")
    entities = extractor.get_config_defined_entities()
    assert "scene.office_night" in entities


def test_scene_name_slugified(tmp_path, extractor):
    (tmp_path / "scenes.yaml").write_text("- name: Evening Mode!!\n  entities: {}\n")
    entities = extractor.get_config_defined_entities()
    assert "scene.evening_mode" in entities


def test_scene_falls_back_when_no_name_field(tmp_path, extractor):
    """A scene without a name is silently skipped."""
    (tmp_path / "scenes.yaml").write_text(
        "- entities:\n    light.kitchen: 'on'\n"  # no `name`
    )
    entities = extractor.get_config_defined_entities()
    assert not any(e.startswith("scene.") for e in entities)


def test_extracts_zone_from_config_yaml(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text("zone:\n  - name: Work\n")
    entities = extractor.get_config_defined_entities()
    assert "zone.work" in entities


def test_extracts_zone_from_storage(tmp_path, extractor):
    zone_data = {"data": {"items": [{"name": "Back Yard"}, {"name": ""}]}}
    (tmp_path / ".storage" / "core.zone").write_text(json.dumps(zone_data))
    entities = extractor.get_config_defined_entities()
    assert "zone.back_yard" in entities


def test_handles_missing_configuration_yaml(extractor):
    entities = extractor.get_config_defined_entities()
    assert "sun.sun" in entities


def test_handles_parse_error(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text("template: !bad_tag\n")
    entities = extractor.get_config_defined_entities()
    assert isinstance(entities, set)
    assert any(
        "Failed to extract entity definitions" in msg for msg in extractor.warnings
    )


def test_reports_summary(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text("group:\n  test_group: {}\n")
    extractor.get_config_defined_entities()
    assert any("Config-defined entities:" in info for info in extractor.info)


def test_caches_result(extractor):
    r1 = extractor.get_config_defined_entities()
    r2 = extractor.get_config_defined_entities()
    assert r1 is r2


def test_restore_state_missing_file(extractor):
    result = extractor.load_restore_state_entities()
    assert result == set()


def test_restore_state_bad_json(tmp_path, extractor):
    (tmp_path / ".storage" / "core.restore_state").write_text("not json")
    result = extractor.load_restore_state_entities()
    assert result == set()
    assert any("Failed to load restore state" in msg for msg in extractor.warnings)


def test_restore_state_various_entries(tmp_path, extractor):
    data = {
        "data": [
            "not_a_dict",
            {"state": "not_a_dict"},
            {"state": {"entity_id": 123}},
            {"state": {"entity_id": "no_dot"}},
            {"state": {"entity_id": "sensor.restored"}},
        ]
    }
    (tmp_path / ".storage" / "core.restore_state").write_text(json.dumps(data))
    result = extractor.load_restore_state_entities()
    assert result == {"sensor.restored"}


def test_restore_state_cache(extractor):
    r1 = extractor.load_restore_state_entities()
    r2 = extractor.load_restore_state_entities()
    assert r1 is r2


def test_shared_warnings_append_to_validator(extractor_factory):
    """Warnings/info lists shared with the validator get populated."""
    warnings: list[str] = []
    extractor = extractor_factory(warnings=warnings)
    (extractor.storage_dir / "core.restore_state").write_text("bad json")
    extractor.load_restore_state_entities()
    shared_before = len(warnings)
    extractor.load_restore_state_entities()
    assert len(warnings) == shared_before  # no new warnings on cache hit


def test_shared_info_append(extractor_factory):
    """Extraction summary info appears in shared list."""
    info: list[str] = []
    extractor = extractor_factory(info=info)
    extractor.get_config_defined_entities()
    assert any("Config-defined entities:" in msg for msg in info)


@pytest.mark.parametrize("domain", ["cover", "fan", "lock", "vacuum", "weather"])
def test_extracts_additional_template_domains(tmp_path, domain, extractor):
    """Template integration supports the configured additional domains."""
    (tmp_path / "configuration.yaml").write_text(
        f"template:\n  - {domain}:\n      - name: My Device\n        state: open\n"
    )
    entities = extractor.get_config_defined_entities()
    assert f"{domain}.my_device" in entities


def test_extracts_entities_from_packages(tmp_path, extractor):
    """The packages block is recursively searched for entity definitions."""
    (tmp_path / "configuration.yaml").write_text(
        "packages:\n"
        "  my_pkg:\n"
        "    input_boolean:\n"
        "      guest_mode:\n        name: Guest Mode\n"
        "    template:\n"
        "      - sensor:\n"
        "          - name: Pkg Temp\n            state: '21'\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "input_boolean.guest_mode" in entities
    assert "sensor.pkg_temp" in entities


def test_extracts_entities_from_homeassistant_packages(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text(
        "homeassistant:\n"
        "  packages:\n"
        "    lights:\n"
        "      input_boolean:\n"
        "        package_light: {}\n"
    )
    assert "input_boolean.package_light" in extractor.get_config_defined_entities()


def test_include_outside_config_dir_is_rejected(tmp_path, extractor):
    outside = tmp_path.parent / "outside.yaml"
    outside.write_text("- alias: Secret\n")
    assert extractor._resolve_include("!include ../outside.yaml") is None
    assert extractor.warnings


def test_extracts_entities_from_included_homeassistant_packages(tmp_path, extractor):
    package_dir = tmp_path / "packages"
    package_dir.mkdir()
    (package_dir / "lights.yaml").write_text(
        "input_boolean:\n  package_light: {}\n"
        "automation:\n  - alias: Package Automation\n"
    )
    (tmp_path / "configuration.yaml").write_text(
        "homeassistant:\n  packages: !include_dir_named packages\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "input_boolean.package_light" in entities
    assert "automation.package_automation" in entities


def test_resolves_include_dir_list_for_automation(tmp_path, extractor):
    """An automation !include_dir_list is resolved from configuration.yaml."""
    auto_dir = tmp_path / "automations_pkg"
    auto_dir.mkdir()
    # !include_dir_list: each file is a single item (dict).
    (auto_dir / "a.yaml").write_text(
        "alias: Included Auto\ntriggers: []\nactions: []\n"
    )
    (tmp_path / "configuration.yaml").write_text(
        "automation: !include_dir_list automations_pkg/\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "automation.included_auto" in entities


def test_resolves_include_dir_merge_list_for_automation(tmp_path, extractor):
    """!include_dir_merge_list: each file is a list, merged into automation."""
    auto_dir = tmp_path / "auto_pkg"
    auto_dir.mkdir()
    (auto_dir / "a.yaml").write_text("- alias: From A\n  triggers: []\n  actions: []\n")
    (auto_dir / "b.yaml").write_text("- alias: From B\n  triggers: []\n  actions: []\n")
    (tmp_path / "configuration.yaml").write_text(
        "automation: !include_dir_merge_list auto_pkg/\n"
    )
    entities = extractor.get_config_defined_entities()
    assert "automation.from_a" in entities
    assert "automation.from_b" in entities


class TestMakeEntityId:
    """Direct unit tests for EntityDefinitionExtractor._make_entity_id."""

    def test_returns_domain_dot_slug_for_simple_name(self):
        assert (
            EntityDefinitionExtractor._make_entity_id("scene", "Living Room")
            == "scene.living_room"
        )

    def test_returns_none_for_empty_name(self):
        assert EntityDefinitionExtractor._make_entity_id("scene", "") is None

    def test_returns_unknown_for_punctuation_only_name(self):
        assert (
            EntityDefinitionExtractor._make_entity_id("scene", "!!!") == "scene.unknown"
        )

    @pytest.mark.parametrize(
        ("name", "object_id"),
        [
            ("Café", "cafe"),
            ("Office CO₂", "office_co2"),
            ("Lizzie\u2019s room", "lizzies_room"),
            ("Temp °C", "temp_degc"),
            ("1,000 lux", "1000_lux"),
        ],
    )
    def test_slug_matches_home_assistant(self, name, object_id):
        assert (
            EntityDefinitionExtractor._make_entity_id("sensor", name)
            == f"sensor.{object_id}"
        )

    def test_explicit_id_overrides_name(self):
        assert (
            EntityDefinitionExtractor._make_entity_id(
                "automation", "Friendly Name", explicit_id="custom_id"
            )
            == "automation.custom_id"
        )

    def test_explicit_id_falsy_falls_back_to_name(self):
        assert (
            EntityDefinitionExtractor._make_entity_id(
                "automation", "Friendly Name", explicit_id=None
            )
            == "automation.friendly_name"
        )


class TestLoadYamlGlob:
    """Direct unit tests for EntityDefinitionExtractor._load_yaml_glob."""

    def test_returns_sorted_path_data_pairs(self, tmp_path):
        (tmp_path / "b.yaml").write_text("foo: 1\n")
        (tmp_path / "a.yaml").write_text("bar: 2\n")
        ext = EntityDefinitionExtractor(tmp_path, tmp_path, [], [])
        result = ext._load_yaml_glob(tmp_path)
        assert [p.name for p, _d in result] == ["a.yaml", "b.yaml"]
        assert result[0][1] == {"bar": 2}
        assert result[1][1] == {"foo": 1}

    def test_skips_non_yaml_files(self, tmp_path):
        (tmp_path / "ignore.txt").write_text("nope\n")
        (tmp_path / "keep.yaml").write_text("x: 1\n")
        ext = EntityDefinitionExtractor(tmp_path, tmp_path, [], [])
        result = ext._load_yaml_glob(tmp_path)
        assert len(result) == 1
        assert result[0][0].name == "keep.yaml"

    def test_empty_dir_returns_empty_list(self, tmp_path):
        ext = EntityDefinitionExtractor(tmp_path, tmp_path, [], [])
        assert ext._load_yaml_glob(tmp_path) == []


class TestLoadYamlFile:
    """Direct unit tests for EntityDefinitionExtractor._load_yaml_file."""

    def test_parses_valid_yaml(self, tmp_path):
        f = tmp_path / "f.yaml"
        f.write_text("foo: 1\nbar: [2, 3]\n")
        warnings: list[str] = []
        ext = EntityDefinitionExtractor(tmp_path, tmp_path, warnings, [])
        assert ext._load_yaml_file(f) == {"foo": 1, "bar": [2, 3]}
        assert warnings == []

    def test_records_warning_on_malformed_yaml(self, tmp_path):
        f = tmp_path / "f.yaml"
        f.write_text("foo: [unterminated\n")
        warnings: list[str] = []
        ext = EntityDefinitionExtractor(tmp_path, tmp_path, warnings, [])
        assert ext._load_yaml_file(f) is None
        assert len(warnings) == 1

    def test_records_warning_on_missing_file(self, tmp_path):
        warnings: list[str] = []
        ext = EntityDefinitionExtractor(tmp_path, tmp_path, warnings, [])
        assert ext._load_yaml_file(tmp_path / "nonexistent.yaml") is None
        assert len(warnings) == 1


def test_input_helper_domain_constants_match_ha_set():
    """Pin the canonical HA input-helper set so a HA-release update is loud."""
    assert set(_INPUT_HELPER_DOMAINS) == {
        "input_boolean",
        "input_number",
        "input_text",
        "input_select",
        "input_datetime",
        "input_button",
        "timer",
        "counter",
        "schedule",
    }


def test_template_entity_domain_constants_match_extracted_set():
    """Pin the canonical HA template-entity set so a HA-release update is loud."""
    assert set(_TEMPLATE_ENTITY_DOMAINS) == {p.value for p in PLATFORMS}


@pytest.mark.parametrize("section", _SECTIONS_WITHOUT_ENTITIES)
def test_section_without_entities_has_no_entity_platform(section):
    """A Home Assistant release that adds one must be loud."""
    folder = Path(homeassistant.components.__path__[0]) / section
    assert folder.is_dir()
    assert not [p for p in Platform if (folder / f"{p}.py").exists()]


def test_automation_with_both_alias_and_id_uses_alias(tmp_path):
    """Pin behavior: when both alias and id are present, alias wins."""
    auto_file = tmp_path / "automations.yaml"
    auto_file.write_text("- alias: Friendly Name\n  id: abc123\n")
    ext = EntityDefinitionExtractor(tmp_path, tmp_path, [], [])
    result = ext._extract_automation_entities()
    assert "automation.friendly_name" in result
    assert "automation.abc123" not in result


def test_missing_automations_yaml_is_silent_skip(tmp_path):
    """No warning is appended when automations.yaml is absent."""
    warnings: list[str] = []
    ext = EntityDefinitionExtractor(tmp_path, tmp_path, warnings, [])
    result = ext._extract_automation_entities()
    assert result == set()
    assert warnings == []


@pytest.mark.parametrize(
    ("domain", "config_key", "name_field", "file_name", "yaml_data", "expected"),
    [
        (
            "automation",
            "automation",
            "alias",
            "automations.yaml",
            "- alias: Morning Lights\n- id: id_only\n- alias: '!!!'\n- invalid\n",
            {"automation.morning_lights", "automation.unknown"},
        ),
        (
            "scene",
            "scene",
            "name",
            "scenes.yaml",
            "- name: Evening Mode!!\n- name: '!!!'\n- invalid\n",
            {"scene.evening_mode", "scene.unknown"},
        ),
    ],
    ids=["automation", "scene"],
)
def test_named_entity_include_and_file_fallback_match(
    tmp_path, domain, config_key, name_field, file_name, yaml_data, expected
):
    """Include and file-fallback inputs share the same extraction contract."""
    include_root = tmp_path / "include"
    fallback_root = tmp_path / "fallback"
    for root in (include_root, fallback_root):
        (root / ".storage").mkdir(parents=True)
        (root / file_name).write_text(yaml_data)

    kwargs = {
        "domain": domain,
        "config_key": config_key,
        "name_field": name_field,
        "file_name": file_name,
    }
    included = EntityDefinitionExtractor(
        include_root, include_root / ".storage", [], []
    )
    fallback = EntityDefinitionExtractor(
        fallback_root, fallback_root / ".storage", [], []
    )

    include_result = included._extract_named_entities(
        {config_key: f"!include {file_name}"}, **kwargs
    )
    fallback_result = fallback._extract_named_entities(None, **kwargs)

    assert include_result == expected
    assert fallback_result == expected


def test_missing_explicit_include_does_not_fall_back_to_sidecar(tmp_path, extractor):
    (tmp_path / "automations.yaml").write_text("- alias: Sidecar Only\n")

    result = extractor._extract_named_entities(
        {"automation": "!include missing.yaml"},
        domain="automation",
        config_key="automation",
        name_field="alias",
        file_name="automations.yaml",
    )

    assert result == set()


def test_missing_explicit_script_include_does_not_fall_back_to_sidecar(
    tmp_path, extractor
):
    (tmp_path / "scripts.yaml").write_text("sidecar:\n  sequence: []\n")

    assert (
        extractor._extract_script_entities({"script": "!include missing.yaml"}) == set()
    )


def test_dictionary_entities_extract_valid_script_keys_and_ignore_invalid_keys(
    extractor,
):
    result = extractor._extract_script_entities(
        {
            "script": {
                "valid_script": {"sequence": []},
                "UPPERCASE_SCRIPT": {"sequence": []},
                42: {"sequence": []},
            }
        }
    )

    assert result == {"script.valid_script"}


def test_non_mapping_explicit_script_include_does_not_fall_back_to_sidecar(
    tmp_path, extractor
):
    (tmp_path / "scripts.yaml").write_text("sidecar:\n  sequence: []\n")

    result = extractor._extract_script_entities({"script": "!include_dir_list scripts"})

    assert result == set()


@pytest.mark.parametrize("payload", ["{}", "[]", "null", '"not a mapping"'])
def test_restore_state_malformed_root_is_reported(extractor_factory, payload):
    warnings: list[str] = []
    extractor = extractor_factory(warnings=warnings)
    (extractor.storage_dir / "core.restore_state").write_text(payload)

    assert extractor.load_restore_state_entities() == set()
    assert any("Failed to load restore state" in warning for warning in warnings)


def test_restore_state_data_mapping_keeps_restore_specific_diagnostic(
    extractor_factory,
):
    warnings: list[str] = []
    extractor = extractor_factory(warnings=warnings)
    (extractor.storage_dir / "core.restore_state").write_text(json.dumps({"data": {}}))

    assert extractor.load_restore_state_entities() == set()
    assert any("restore state 'data' must be a list" in warning for warning in warnings)


@pytest.mark.parametrize("payload", ["{}", "[]", "null", '"not a mapping"'])
def test_zone_storage_malformed_root_is_reported(extractor_factory, payload):
    warnings: list[str] = []
    extractor = extractor_factory(warnings=warnings)
    (extractor.storage_dir / "core.zone").write_text(payload)

    assert extractor._extract_zone_entities(None) == set()
    assert any(
        "Failed to extract entity definitions" in warning for warning in warnings
    )


def test_zone_storage_data_list_keeps_zone_specific_diagnostic(extractor_factory):
    warnings: list[str] = []
    extractor = extractor_factory(warnings=warnings)
    (extractor.storage_dir / "core.zone").write_text(json.dumps({"data": []}))

    assert extractor._extract_zone_entities(None) == set()
    assert any(
        "zone storage 'data' must be an object" in warning for warning in warnings
    )


def test_resolve_include_handles_unicode_decode_error(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    inc_dir = config_dir / "packages"
    inc_dir.mkdir()
    bad_file = inc_dir / "bad.yaml"
    bad_file.write_bytes(b"\xff\xfe\x00\x00invalid")

    warnings: list[str] = []
    extractor = EntityDefinitionExtractor(
        config_dir, config_dir / ".storage", warnings, []
    )
    result = extractor._resolve_include("!include_dir_named packages")
    assert result == {}
    assert any("Failed to extract entity definitions" in w for w in warnings)


_SECTIONS = [
    ("group", "downstairs:\n  entities: []\n", "group.downstairs"),
    ("input_boolean", "guest:\n  name: Guest\n", "input_boolean.guest"),
    ("template", "- sensor:\n  - name: Feels\n    state: '1'\n", "sensor.feels"),
    ("zone", "- name: School\n  latitude: 1\n  longitude: 1\n", "zone.school"),
]


@pytest.mark.parametrize("form", ["inline", "file", "directory"])
@pytest.mark.parametrize(("section", "body", "entity_id"), _SECTIONS)
def test_included_section_matches_inline_section(
    tmp_path, extractor, form, section, body, entity_id
):
    folder = tmp_path / "defs"
    folder.mkdir()
    (folder / "one.yaml").write_text(body)
    merge = "merge_list" if body.startswith("-") else "merge_named"
    value = {
        "inline": "\n" + "".join(f"  {line}\n" for line in body.splitlines()),
        "file": " !include defs/one.yaml\n",
        "directory": f" !include_dir_{merge} defs\n",
    }[form]
    (tmp_path / "configuration.yaml").write_text(f"{section}:{value}")
    assert extractor.get_config_defined_entities() == {
        *extractor.BUILTIN_ENTITIES,
        entity_id,
    }
    assert extractor.warnings == []


def test_include_inside_template_section(tmp_path, extractor):
    (tmp_path / "sensors.yaml").write_text("- name: Feels\n  state: '1'\n")
    (tmp_path / "configuration.yaml").write_text(
        "template:\n  - sensor: !include sensors.yaml\n"
    )
    assert "sensor.feels" in extractor.get_config_defined_entities()


@pytest.mark.parametrize("in_package", [False, True])
def test_labelled_sections(tmp_path, extractor, in_package):
    body = (
        "automation ui:\n  - alias: First\n"
        "automation manual:\n  - alias: Second\n"
        "script ui:\n  first: {}\n"
        "script manual:\n  second: {}\n"
        "scene ui:\n  - name: First\n"
        "scene manual:\n  - name: Second\n"
        "template:\n  - sensor: {name: First}\n"
        "template manual:\n  - sensor: {name: Second}\n"
        "input_boolean manual:\n  ignored: {}\n"
        "group manual:\n  ignored: {}\n"
    )
    if in_package:
        (tmp_path / "pkg.yaml").write_text(body)
        body = "homeassistant:\n  packages:\n    pkg: !include pkg.yaml\n"
    (tmp_path / "configuration.yaml").write_text(body)
    assert extractor.get_config_defined_entities() == {
        *extractor.BUILTIN_ENTITIES,
        *(
            f"{domain}.{name}"
            for domain in ("automation", "script", "scene", "sensor")
            for name in ("first", "second")
        ),
    }


def test_package_layouts(tmp_path, extractor):
    files = {
        "configuration.yaml": (
            "homeassistant:\n  packages: !include_dir_named packages\n"
        ),
        "packages/house/guests.yaml": "input_boolean:\n  guest: {}\n",
        "packages/pool.yaml": "zone:\n  - name: Pool\n",
        "packages/night.yaml": "script: !include ../parts/s.yaml\n",
        "parts/s.yaml": "night: {}\n",
        "packages/.old/hidden.yaml": "input_boolean:\n  hidden: {}\n",
        "packages/secrets.yaml": "input_boolean:\n  secret: {}\n",
    }
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert extractor.get_config_defined_entities() == {
        *extractor.BUILTIN_ENTITIES,
        "input_boolean.guest",
        "zone.pool",
        "script.night",
    }


def test_package_with_its_own_include(tmp_path, extractor):
    (tmp_path / "guests.yaml").write_text("input_boolean:\n  guest: {}\n")
    (tmp_path / "configuration.yaml").write_text(
        "homeassistant:\n  packages:\n    guests: !include guests.yaml\n"
    )
    assert "input_boolean.guest" in extractor.get_config_defined_entities()


def test_relative_include_outside_config_dir_is_rejected(tmp_path, extractor):
    (tmp_path.parent / "outside_script.yaml").write_text("night: {}\n")
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages" / "night.yaml").write_text(
        "script: !include ../../outside_script.yaml\n"
    )
    (tmp_path / "configuration.yaml").write_text(
        "homeassistant:\n  packages: !include_dir_named packages\n"
    )
    assert "script.night" not in extractor.get_config_defined_entities()
    assert any("outside the config directory" in w for w in extractor.warnings)


@pytest.mark.parametrize(
    ("files", "entity_id"),
    [
        (
            {
                "configuration.yaml": "automation:\n  - !include parts/a.yaml\n",
                "parts/a.yaml": "alias: First\n",
            },
            "automation.first",
        ),
        (
            {
                "configuration.yaml": "template:\n  - !include parts/a.yaml\n",
                "parts/a.yaml": "sensor:\n  - !include b.yaml\n",
                "parts/b.yaml": "name: Raw\n",
            },
            "sensor.raw",
        ),
        (
            {
                "configuration.yaml": "homeassistant: !include parts/ha.yaml\n",
                "parts/ha.yaml": "packages: !include_dir_named pkg\n",
                "parts/pkg/a.yaml": "group:\n  hall: {}\n",
            },
            "group.hall",
        ),
        (
            {
                "configuration.yaml": "automation: !include automations.yaml\n",
                "automations.yaml": "!include_dir_merge_list parts\n",
                "parts/a.yaml": "- alias: First\n",
            },
            "automation.first",
        ),
    ],
    ids=["list item", "nested list item", "homeassistant", "whole file"],
)
def test_include_positions(tmp_path, extractor, files, entity_id):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    assert entity_id in extractor.get_config_defined_entities()
    assert extractor.warnings == []


def test_file_that_includes_itself(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text("automation: !include a.yaml\n")
    (tmp_path / "a.yaml").write_text("!include a.yaml\n")
    assert extractor.get_config_defined_entities() == extractor.BUILTIN_ENTITIES


def test_extracts_alert(tmp_path, extractor):
    (tmp_path / "configuration.yaml").write_text(
        "alert:\n  level_high:\n    name: Level high\n"
    )
    assert "alert.level_high" in extractor.get_config_defined_entities()


@pytest.mark.parametrize(
    ("domain", "platform"),
    [
        ("sensor", "min_max"),
        ("sensor", "statistics"),
        ("binary_sensor", "threshold"),
        ("light", "group"),
        ("climate", "generic_thermostat"),
        ("cover", "group"),
    ],
)
def test_extracts_named_yaml_platform(tmp_path, extractor, domain, platform):
    (tmp_path / "configuration.yaml").write_text(
        f"{domain}:\n  - platform: {platform}\n    name: Upstairs total\n"
    )
    assert f"{domain}.upstairs_total" in extractor.get_config_defined_entities()


def test_runtime_scene_search_ends_on_a_recursive_anchor(tmp_path, extractor):
    (tmp_path / "scripts.yaml").write_text(
        "save: &save\n  again: *save\n  sequence:\n"
        "    - action: scene.create\n      data: {scene_id: before}\n"
    )
    assert "scene.before" in extractor.get_config_defined_entities()
