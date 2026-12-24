#!/usr/bin/env python3
"""Unit tests for entity, device, area, and registry reference validation."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.helpers import assert_diagnostic, write_storage_registries, write_yaml
from tools.validators.references import ReferenceValidator, main


class _ReverseSet(set):
    """Set whose iteration order exposes callers that rely on set order."""

    def __iter__(self):
        return iter(sorted(super().__iter__(), reverse=True))


@pytest.fixture
def config_dir(tmp_path):
    """Create config directory with mock registries."""
    entities = [
        {
            "entity_id": "binary_sensor.test_motion_battery",
            "id": "88a52f17bf43cb276836f06ac5c07444",
            "platform": "test",
            "unique_id": "test_motion_battery",
            "device_id": "0c086f69ee6b3fa8411af7194876cbd7",
            "disabled_by": None,
        },
        {
            "entity_id": "sensor.disabled_sensor",
            "id": "11223344556677889900aabbccddeeff",
            "platform": "test",
            "unique_id": "disabled_sensor",
            "device_id": "disabled_device_id_123456789012",
            "disabled_by": "user",
        },
        {
            "entity_id": "sensor.normal_sensor",
            "id": "aabbccddeeff00112233445566778899",
            "platform": "test",
            "unique_id": "normal_sensor",
            "disabled_by": None,
        },
        {
            "entity_id": "sensor.complex",
            "id": "complexsensoridfortest1234567890",
            "platform": "test",
            "unique_id": "complex_sensor",
            "disabled_by": None,
        },
    ]

    devices = [
        {
            "id": "0c086f69ee6b3fa8411af7194876cbd7",
            "name": "Test Motion Sensor",
            "manufacturer": "Test",
            "model": "Motion Sensor",
            "disabled_by": None,
        },
        {
            "id": "disabled_device_id_123456789012",
            "name": "Disabled Device",
            "manufacturer": "Test",
            "model": "Disabled",
            "disabled_by": "user",
        },
    ]

    areas = [{"id": "living_room", "name": "Living Room"}]

    write_storage_registries(
        tmp_path,
        entities=entities,
        devices=devices,
        areas=areas,
    )

    return tmp_path


@pytest.fixture
def validator(config_dir):
    return ReferenceValidator(str(config_dir))


class TestIsUUIDFormat:
    def test_valid_uuid(self, validator):
        assert validator.is_uuid_format("88a52f17bf43cb276836f06ac5c07444") is True
        assert validator.is_uuid_format("aabbccddeeff00112233445566778899") is True

    def test_invalid_formats(self, validator):
        assert validator.is_uuid_format("sensor.kitchen_motion") is False
        assert validator.is_uuid_format("88a52f17bf43cb276836f06ac5c0744") is False
        assert validator.is_uuid_format("88a52f17bf43cb276836f06ac5c074455") is False
        assert validator.is_uuid_format("gghhiijjkkllmmnnooppqqrrssttuu99") is False
        assert validator.is_uuid_format("88a52f17-bf43-cb27-6836-f06ac5c0744X") is False


class TestCollectStringValues:
    """_collect_string_values normalizes supported values into a set."""

    def test_str_passes_through_when_not_skipped(self, validator):
        result = validator._collect_string_values("light.kitchen", skip=lambda s: False)
        assert result == {"light.kitchen"}

    def test_str_skipped(self, validator):
        result = validator._collect_string_values(
            "!secret x", skip=lambda s: s.startswith("!")
        )
        assert result == set()

    def test_list_filters_non_strings_and_skipped(self, validator):
        result = validator._collect_string_values(
            ["light.a", 42, "light.b", "!skip"],
            skip=lambda s: s.startswith("!"),
        )
        assert result == {"light.a", "light.b"}

    def test_dict_iterates_keys_only(self, validator):
        result = validator._collect_string_values(
            {"light.kitchen": "on", "light.living": "off"},
            skip=lambda s: False,
        )
        assert result == {"light.kitchen", "light.living"}

    def test_none_returns_empty(self, validator):
        assert validator._collect_string_values(None, skip=lambda s: False) == set()


class TestDisabledHiddenPredicates:
    """Disabled and hidden predicates use ``is not None`` uniformly."""

    def test_is_disabled_none_is_false(self):
        from tools.validators._storage import is_entity_disabled

        assert is_entity_disabled({"disabled_by": None}) is False

    def test_is_disabled_string_is_true(self):
        from tools.validators._storage import is_entity_disabled

        assert is_entity_disabled({"disabled_by": "user"}) is True

    def test_is_disabled_empty_string_is_true(self):
        """An empty string is treated as disabled by the ``is not None`` predicate.
        This matches the entity-branch behavior (``is not None``),
        not the old device-branch truthy check which was the outlier."""
        from tools.validators._storage import is_entity_disabled

        assert is_entity_disabled({"disabled_by": ""}) is True

    def test_is_hidden_none_is_false(self):
        from tools.validators._storage import is_entity_hidden

        assert is_entity_hidden({"hidden_by": None}) is False

    def test_is_hidden_empty_string_is_true(self):
        """An empty string is treated as hidden by the ``is not None`` predicate."""
        from tools.validators._storage import is_entity_hidden

        assert is_entity_hidden({"hidden_by": ""}) is True

    def test_is_hidden_handles_missing_key(self):
        from tools.validators._storage import is_entity_hidden

        assert is_entity_hidden({}) is False

    def test_is_hidden_string_is_true(self):
        from tools.validators._storage import is_entity_hidden

        assert is_entity_hidden({"hidden_by": "user"}) is True


class TestExtractEntityRegistryIds:
    def test_device_automation(self, validator):
        data = {
            "triggers": [
                {
                    "type": "battery_level",
                    "device_id": "0c086f69ee6b3fa8411af7194876cbd7",
                    "entity_id": "88a52f17bf43cb276836f06ac5c07444",
                    "domain": "sensor",
                    "trigger": "device",
                    "below": 20,
                }
            ]
        }
        registry_ids = validator.extract_entity_registry_ids(data)
        assert registry_ids == {"88a52f17bf43cb276836f06ac5c07444"}

    def test_mixed_normal_and_uuid(self, validator):
        data = {
            "entity_id": "sensor.normal_entity",
            "triggers": [
                {
                    "entity_id": "aabbccddeeff00112233445566778899",
                    "platform": "state",
                }
            ],
        }
        registry_ids = validator.extract_entity_registry_ids(data)
        assert registry_ids == {"aabbccddeeff00112233445566778899"}

    def test_extracts_uuids_from_entity_ids_list(self, validator):
        data = {
            "entity_ids": [
                "aabbccddeeff00112233445566778899",
                "00000000000000000000000000000000",
            ]
        }
        refs = validator.extract_entity_registry_ids(data)
        assert "aabbccddeeff00112233445566778899" in refs
        assert "00000000000000000000000000000000" in refs

    def test_extracts_uuids_from_list_valued_entity_id(self, validator):
        data = {"entity_id": ["aabbccddeeff00112233445566778899"]}
        refs = validator.extract_entity_registry_ids(data)
        assert "aabbccddeeff00112233445566778899" in refs


class TestValidateEntityRegistryIds:
    def test_valid_uuid(self, config_dir, validator):
        automation_data = [
            {
                "id": "test_automation",
                "alias": "Test Device Automation",
                "triggers": [
                    {
                        "type": "battery_level",
                        "device_id": "0c086f69ee6b3fa8411af7194876cbd7",
                        "entity_id": "88a52f17bf43cb276836f06ac5c07444",
                        "domain": "sensor",
                        "trigger": "device",
                        "below": 20,
                    }
                ],
                "action": [
                    {
                        "service": "notify.mobile_app",
                        "data": {"message": "Low battery"},
                    }
                ],
            }
        ]
        test_file = config_dir / "test_automation.yaml"
        write_yaml(config_dir, automation_data, "test_automation.yaml")
        assert validator.validate_file_references(test_file) is True
        assert len(validator.errors) == 0

    def test_invalid_uuid(self, config_dir, validator):
        automation_data = [
            {
                "id": "test_automation",
                "alias": "Test Device Automation",
                "triggers": [
                    {
                        "entity_id": "ffffffffffffffffffffffffffffffff",
                        "platform": "state",
                    }
                ],
            }
        ]
        test_file = config_dir / "test_automation.yaml"
        write_yaml(config_dir, automation_data, "test_automation.yaml")
        assert validator.validate_file_references(test_file) is False
        assert any("Unknown entity registry ID" in e for e in validator.errors)

    def test_disabled_entity_uuid(self, config_dir, validator):
        automation_data = [
            {
                "id": "test_automation",
                "triggers": [
                    {
                        "entity_id": "11223344556677889900aabbccddeeff",
                        "platform": "state",
                    }
                ],
            }
        ]
        test_file = config_dir / "test_automation.yaml"
        write_yaml(config_dir, automation_data, "test_automation.yaml")
        assert validator.validate_file_references(test_file) is True
        assert any("disabled entity" in w for w in validator.warnings)

    def test_mixed_entity_formats(self, config_dir, validator):
        automation_data = [
            {
                "id": "mixed_automation",
                "triggers": [
                    {
                        "platform": "state",
                        "entity_id": "binary_sensor.test_motion_battery",
                    },
                    {
                        "entity_id": "88a52f17bf43cb276836f06ac5c07444",
                        "platform": "device",
                    },
                ],
            }
        ]
        test_file = config_dir / "test_automation.yaml"
        write_yaml(config_dir, automation_data, "test_automation.yaml")
        assert validator.validate_file_references(test_file) is True
        assert len(validator.errors) == 0


class TestExtractEntityReferencesUUID:
    def test_excludes_uuids(self, validator):
        data = {
            "entity_id": "sensor.normal_entity",
            "triggers": [
                {
                    "entity_id": "88a52f17bf43cb276836f06ac5c07444",
                    "platform": "state",
                },
                {
                    "entity_id": "binary_sensor.another_sensor",
                    "platform": "state",
                },
            ],
        }
        entity_refs = validator.extract_entity_references(data)
        assert entity_refs == {"sensor.normal_entity", "binary_sensor.another_sensor"}


class TestIsTemplate:
    def test_valid_templates(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        assert v.is_template("{{ states('sensor.temperature') }}") is True
        assert (
            v.is_template(
                "Temperature is {{ state_attr('sensor.temp', 'value') }}\u00b0C"
            )
            is True
        )
        assert v.is_template("{{states('binary_sensor.motion')}}") is True
        assert v.is_template("Value: {{ 25 + 5 }}") is True

    def test_non_templates(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        assert v.is_template("sensor.temperature") is False
        assert v.is_template("normal text") is False
        assert v.is_template("{ single brace }") is False
        assert v.is_template("") is False

    def test_detects_control_flow(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        assert v.is_template("{% if true %}sensor.a{% endif %}") is True
        assert v.is_template("{%- if x -%}sensor.a{%- endif -%}") is True

    def test_multiline_template_detected_dotall(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        multiline = "{{ states('sensor.x')\n+ states('sensor.y') }}"
        assert v.is_template(multiline) is True


class TestShouldSkipEntityValidation:
    def test_skips_ha_tags(self, validator):
        assert validator.should_skip_entity_validation("!input sensor_name") is True
        assert validator.should_skip_entity_validation("!secret api_key") is True
        assert validator.should_skip_entity_validation("!include entities.yaml") is True

    def test_skips_uuids(self, validator):
        assert (
            validator.should_skip_entity_validation("88a52f17bf43cb276836f06ac5c07444")
            is True
        )

    def test_skips_templates(self, validator):
        assert (
            validator.should_skip_entity_validation("{{ states('sensor.temp') }}")
            is True
        )
        assert (
            validator.should_skip_entity_validation("Temperature {{ sensor.temp }}")
            is True
        )

    def test_skips_special_keywords(self, validator):
        assert validator.should_skip_entity_validation("all") is True
        assert validator.should_skip_entity_validation("none") is True

    def test_does_not_skip_normal_entities(self, validator):
        assert validator.should_skip_entity_validation("sensor.temperature") is False
        assert validator.should_skip_entity_validation("binary_sensor.motion") is False
        assert validator.should_skip_entity_validation("light.living_room") is False


class TestExtractEntityReferencesFiltering:
    def test_skips_templates(self, validator):
        data = {
            "entity_id": "sensor.normal",
            "entity_ids": [
                "{{ states('sensor.template') }}",
                "binary_sensor.door",
                "all",
                "none",
            ],
        }
        entity_refs = validator.extract_entity_references(data)
        assert entity_refs == {"sensor.normal", "binary_sensor.door", "sensor.template"}

    def test_skips_blueprint_inputs(self, validator):
        data = {
            "entity_id": "!input motion_sensor",
            "entity_ids": [
                "!input door_sensor",
                "binary_sensor.actual_door",
                "!secret api_entity",
            ],
        }
        entity_refs = validator.extract_entity_references(data)
        assert entity_refs == {"binary_sensor.actual_door"}


class TestValidateFileWithMixedEntityTypes:
    def test_templates_uuids_and_normal(self, config_dir, validator):
        automation_data = [
            {
                "id": "complex_automation",
                "alias": "Complex Mixed Automation",
                "trigger": {
                    "platform": "template",
                    "value_template": "{{ states('sensor.complex') == 'on' }}",
                },
                "condition": [
                    {
                        "condition": "state",
                        "entity_id": "88a52f17bf43cb276836f06ac5c07444",
                        "state": "on",
                    }
                ],
                "action": [
                    {
                        "service": "light.turn_on",
                        "target": {"entity_id": ["all"]},
                    },
                    {
                        "service": "notify.send",
                        "data": {"message": "{{ now() }} - Motion detected"},
                    },
                ],
            }
        ]
        test_file = config_dir / "complex_test.yaml"
        write_yaml(config_dir, automation_data, "complex_test.yaml")
        assert validator.validate_file_references(test_file) is True
        assert len(validator.errors) == 0


@pytest.fixture
def setup_config(tmp_path):
    """Create a full config directory with registries."""
    config_dir = tmp_path

    entities = [
        {
            "entity_id": "sensor.temperature",
            "id": "aabbccddeeff00112233445566778899",
            "platform": "test",
            "unique_id": "temp1",
            "device_id": "device_001",
            "disabled_by": None,
        },
        {
            "entity_id": "light.kitchen",
            "id": "11223344556677889900aabbccddeeff",
            "platform": "hue",
            "unique_id": "light1",
            "device_id": "device_002",
            "disabled_by": None,
        },
        {
            "entity_id": "sensor.disabled_temp",
            "id": "ffeeddccbbaa99887766554433221100",
            "platform": "test",
            "unique_id": "temp2",
            "device_id": "device_001",
            "disabled_by": "user",
        },
    ]

    devices = [
        {"id": "device_001", "name": "Temp Sensor", "disabled_by": None},
        {"id": "device_002", "name": "Kitchen Light", "disabled_by": None},
    ]

    areas = [
        {"id": "kitchen", "name": "Kitchen"},
        {"id": "bedroom", "name": "Bedroom"},
    ]

    write_storage_registries(
        config_dir,
        entities=entities,
        devices=devices,
        areas=areas,
    )

    return config_dir


class TestConfigDefinedEntitiesDelegation:
    def test_delegates_and_preserves_extractor_diagnostics(
        self, setup_config, monkeypatch
    ):
        validator = ReferenceValidator(str(setup_config))
        expected = {"automation.example"}
        calls = 0

        def extract_entities():
            nonlocal calls
            calls += 1
            validator._definitions.warnings.append("extractor warning")
            validator._definitions.info.append("extractor info")
            return expected

        monkeypatch.setattr(
            validator._definitions, "get_config_defined_entities", extract_entities
        )

        assert validator.get_config_defined_entities() is expected
        assert calls == 1
        assert validator.warnings == ["extractor warning"]
        assert validator.info == ["extractor info"]


class TestLoadRegistries:
    def test_malformed_registry_envelope_becomes_a_diagnostic(self, tmp_path):
        storage = tmp_path / ".storage"
        storage.mkdir()
        (storage / "core.entity_registry").write_text("[]")

        v = ReferenceValidator(str(tmp_path))

        assert v.load_entity_registry() == {}
        assert any("failed to load entity registry" in e.lower() for e in v.errors)

    def test_unexpected_attribute_error_propagates(self, setup_config):
        """Unexpected loader bugs must not be hidden as registry diagnostics."""
        v = ReferenceValidator(str(setup_config))
        with (
            patch(
                "tools.validators.references.load_storage_registry",
                side_effect=AttributeError("unexpected loader bug"),
            ),
            pytest.raises(AttributeError, match="unexpected loader bug"),
        ):
            v.load_entity_registry()

    def test_load_entity_registry(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        entities = v.load_entity_registry()
        assert "sensor.temperature" in entities
        assert "light.kitchen" in entities

    def test_entity_registry_cached(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        e1 = v.load_entity_registry()
        e2 = v.load_entity_registry()
        assert e1 is e2

    def test_missing_entity_registry(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.load_entity_registry()
        assert result == {}
        assert any("not found" in e for e in v.errors)

    def test_invalid_entity_registry(self, tmp_path):
        storage = tmp_path / ".storage"
        storage.mkdir()
        (storage / "core.entity_registry").write_text("not json")
        v = ReferenceValidator(str(tmp_path))
        result = v.load_entity_registry()
        assert result == {}

    def test_load_device_registry(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        devices = v.load_device_registry()
        assert "device_001" in devices

    def test_device_registry_cached(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        d1 = v.load_device_registry()
        d2 = v.load_device_registry()
        assert d1 is d2

    def test_missing_device_registry(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.load_device_registry()
        assert result == {}

    def test_invalid_device_registry(self, tmp_path):
        storage = tmp_path / ".storage"
        storage.mkdir()
        (storage / "core.device_registry").write_text("not json")
        v = ReferenceValidator(str(tmp_path))
        result = v.load_device_registry()
        assert result == {}

    def test_load_area_registry(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        areas = v.load_area_registry()
        assert "kitchen" in areas

    def test_area_registry_cached(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        a1 = v.load_area_registry()
        a2 = v.load_area_registry()
        assert a1 is a2

    def test_missing_area_registry(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.load_area_registry()
        assert result == {}
        assert any("not found" in w for w in v.warnings)

    def test_invalid_area_registry(self, tmp_path):
        storage = tmp_path / ".storage"
        storage.mkdir()
        (storage / "core.area_registry").write_text("not json")
        v = ReferenceValidator(str(tmp_path))
        result = v.load_area_registry()
        assert result == {}


class TestReferenceDiagnosticOrder:
    def test_reference_diagnostics_are_sorted(self, validator):
        source = Path("config.yaml")

        validator._check_entity_refs(
            source,
            _ReverseSet({"sensor.zulu", "sensor.alpha"}),
            {},
            set(),
            set(),
        )
        assert validator.errors == [
            "config.yaml: Unknown entity 'sensor.alpha'",
            "config.yaml: Unknown entity 'sensor.zulu'",
        ]

        validator.errors.clear()
        validator._check_device_refs(
            source,
            _ReverseSet({"device.zulu", "device.alpha"}),
            {},
        )
        assert validator.errors == [
            "config.yaml: Unknown device 'device.alpha'",
            "config.yaml: Unknown device 'device.zulu'",
        ]

        validator.errors.clear()
        validator._check_registry_uuid_refs(
            source,
            _ReverseSet({"registry.zulu", "registry.alpha"}),
            {},
            {},
        )
        assert validator.errors == [
            "config.yaml: Unknown entity registry ID 'registry.alpha'",
            "config.yaml: Unknown entity registry ID 'registry.zulu'",
        ]

        validator.warnings.clear()
        validator._check_area_refs(
            source,
            _ReverseSet({"area.zulu", "area.alpha"}),
            {},
        )
        assert validator.warnings == [
            "config.yaml: Unknown area 'area.alpha'",
            "config.yaml: Unknown area 'area.zulu'",
        ]


class TestExtractEntitiesFromTemplate:
    def test_states_single_quotes(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.extract_entities_from_template("{{ states('sensor.test') }}")
        assert "sensor.test" in result

    def test_states_double_quotes(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.extract_entities_from_template('{{ states("sensor.test") }}')
        assert "sensor.test" in result

    def test_states_dot_notation(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.extract_entities_from_template("{{ states.sensor.test }}")
        assert "sensor.test" in result

    def test_is_state(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.extract_entities_from_template(
            "{{ is_state('binary_sensor.motion', 'on') }}"
        )
        assert "binary_sensor.motion" in result

    def test_state_attr(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.extract_entities_from_template(
            "{{ state_attr('climate.hvac', 'temperature') }}"
        )
        assert "climate.hvac" in result

    def test_state_attr_double_quotes(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        result = v.extract_entities_from_template(
            '{{ state_attr("climate.hvac", "temperature") }}'
        )
        assert "climate.hvac" in result

    @pytest.mark.parametrize("quote", ["'", '"'])
    @pytest.mark.parametrize(
        "expression",
        [
            "states('light.hall')",
            "states('light.hall', rounded=True)",
            "states( 'light.hall' )",
            "states['light.hall'].state",
            "has_value('light.hall')",
            "expand('light.hall') | list",
            "state_translated('light.hall')",
            "is_state('light.hall', 'on')",
            "is_state('light.hall' , 'on')",
            "is_state( 'light.hall', 'on')",
            "is_state('light.hall' if night else lamp, 'on')",
            "is_state_attr('light.hall', 'effect', 'x')",
            "state_attr('light.hall', 'effect')",
            "state_attr('light.hall' if night else lamp, 'effect')",
            "state_attr_translated('light.hall', 'effect')",
        ],
    )
    def test_every_supported_form(self, validator, expression, quote):
        template = "{{ " + expression.replace("'", quote) + " }}"
        assert validator.extract_entities_from_template(template) == {"light.hall"}

    @pytest.mark.parametrize(
        "template",
        [
            "{{ is_state('light.' ~ room, 'on') }}",
            "{{ is_state('light.' + room, 'on') }}",
            "{{ is_state('light.%s' % room, 'on') }}",
            "{{ is_state('light.{}'.format(room), 'on') }}",
            "{{ state_attr('sensor.temp_' ~ room, 'x') }}",
            "{{ value_json.states.pump.value }}",
            "{# states('light.old') #}{{ 1 }}",
        ],
    )
    def test_fragments_and_comments_are_not_entities(self, validator, template):
        assert validator.extract_entities_from_template(template) == set()

    def test_unknown_entity_in_has_value_fails(self, config_dir, validator):
        write_yaml(config_dir, [{"value_template": "{{ has_value('sensor.gone') }}"}])
        assert validator.validate_all() is False


@pytest.mark.parametrize(
    ("extractor", "singular", "plural", "first", "second"),
    [
        (
            "extract_device_references",
            "device_id",
            "device_ids",
            "device_001",
            "device_002",
        ),
        ("extract_area_references", "area_id", "area_ids", "kitchen", "bedroom"),
    ],
    ids=["device", "area"],
)
class TestExtractDeviceAndAreaReferences:
    def test_single_id(self, tmp_path, extractor, singular, plural, first, second):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)({singular: first})
        assert first in result

    def test_id_list(self, tmp_path, extractor, singular, plural, first, second):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)({plural: [first, second]})
        assert {first, second} <= result

    def test_skips_templates(
        self, tmp_path, extractor, singular, plural, first, second
    ):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)({singular: "{{ trigger.device_id }}"})
        assert not result

    def test_skips_ha_tags(self, tmp_path, extractor, singular, plural, first, second):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)({singular: "!input my_reference"})
        assert not result

    def test_recursive_extraction(
        self, tmp_path, extractor, singular, plural, first, second
    ):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)({"target": {singular: first}})
        assert first in result

    def test_list_extraction(
        self, tmp_path, extractor, singular, plural, first, second
    ):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)([{singular: first}, {singular: second}])
        assert len(result) == 2

    def test_list_skips_templates(
        self, tmp_path, extractor, singular, plural, first, second
    ):
        v = ReferenceValidator(str(tmp_path))
        result = getattr(v, extractor)({plural: [first, "{{ input_reference }}"]})
        assert first in result
        assert "{{ input_reference }}" not in result


class TestExtractEntityReferences:
    def test_entities_in_nested_repeat_sequence(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        data = {
            "repeat": {
                "count": 3,
                "sequence": [
                    {
                        "service": "notify.send",
                        "target": {"entity_id": "sensor.temperature"},
                    }
                ],
            }
        }
        refs = v.extract_entity_references(data)
        assert "sensor.temperature" in refs

    def test_extracts_scene_entities_dict_keys(self, setup_config):
        """Scene entities dict keys are treated as entity references."""
        v = ReferenceValidator(str(setup_config))
        data = {
            "entities": {
                "light.kitchen": {"state": "on"},
                "light.unknown": {"state": "off"},
            }
        }
        refs = v.extract_entity_references(data)
        assert "light.kitchen" in refs
        assert "light.unknown" in refs


class TestGetConfigDefinedEntitiesEdgeCases:
    def test_automation_with_id_but_no_alias(self, setup_config):
        automations = setup_config / "automations.yaml"
        automations.write_text(
            "- id: morning_lights_on\n"
            "  trigger:\n    platform: time\n"
            "  action:\n    service: test\n"
            "    entity_id: automation.morning_lights_on\n"
        )
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(automations) is False
        assert any(
            "Unknown entity 'automation.morning_lights_on'" in e for e in v.errors
        )


class TestRegisteredEntityIds:
    """The registry decides the entity id of an item that it already knows."""

    @pytest.fixture
    def renamed_config(self, tmp_path):
        rows = [
            ("automation.old_name", "automation", "1"),
            ("input_boolean.guests", "input_boolean", "guest_mode"),
            ("script.old_script", "script", "new_script"),
            ("scene.old_scene", "homeassistant", "7"),
            ("sensor.old_total", "min_max", "total"),
            ("sensor.old_power", "template", "power"),
            ("sensor.old_tank", "template", "tank"),
            ("binary_sensor.old_door", "template", "doors-front"),
            ("sensor.old_ring", "template", "bell-ring"),
        ]
        write_storage_registries(
            tmp_path,
            entities=[
                {"entity_id": e, "id": f"{n:032}", "platform": p, "unique_id": u}
                for n, (e, p, u) in enumerate(rows)
            ],
            devices=[],
            areas=[],
        )
        (tmp_path / "configuration.yaml").write_text(
            "input_boolean:\n  guest_mode: {}\n"
            "sensor:\n"
            "  - {platform: min_max, name: New total, unique_id: total}\n"
            "  - {platform: min_max, name: Fresh, unique_id: fresh}\n"
            "template: !include templates.yaml\n"
        )
        (tmp_path / "templates.yaml").write_text(
            "- sensor:\n"
            "    - {name: New power, unique_id: power}\n"
            "    - {default_entity_id: sensor.new_tank, unique_id: tank}\n"
            "    - {name: Fresh template, unique_id: fresh}\n"
            "- unique_id: doors\n"
            "  binary_sensor:\n"
            "    - {name: New door, unique_id: front}\n"
            "    - {name: Side door}\n"
            "- unique_id: bell\n"
            "  triggers: [{trigger: event, event_type: bell}]\n"
            "  sensor: {name: New ring, unique_id: ring}\n"
        )
        (tmp_path / "automations.yaml").write_text(
            "- id: '1'\n  alias: New name\n- id: '2'\n  alias: Fresh\n"
        )
        (tmp_path / "scripts.yaml").write_text("new_script: {}\n")
        (tmp_path / "scenes.yaml").write_text("- id: 7\n  name: New scene\n")
        return tmp_path

    @pytest.mark.parametrize(
        ("derived", "registered"),
        [
            ("automation.new_name", "automation.old_name"),
            ("input_boolean.guest_mode", "input_boolean.guests"),
            ("script.new_script", "script.old_script"),
            ("scene.new_scene", "scene.old_scene"),
            ("sensor.new_total", "sensor.old_total"),
            ("sensor.new_power", "sensor.old_power"),
            ("sensor.new_tank", "sensor.old_tank"),
            ("binary_sensor.new_door", "binary_sensor.old_door"),
            ("sensor.new_ring", "sensor.old_ring"),
        ],
    )
    def test_derived_id_fails_and_registered_id_passes(
        self, renamed_config, derived, registered
    ):
        test_file = renamed_config / "test.yaml"
        test_file.write_text(f"entity_id: {registered}\n")
        v = ReferenceValidator(str(renamed_config))
        assert v.validate_file_references(test_file) is True

        test_file.write_text(f"entity_id: {derived}\n")
        assert v.validate_file_references(test_file) is False
        assert any(derived in e and registered in e for e in v.errors)

    @pytest.mark.parametrize(
        "entity_id",
        [
            "automation.fresh",
            "sensor.fresh",
            "sensor.fresh_template",
            "binary_sensor.side_door",
        ],
    )
    def test_unregistered_item_keeps_derived_id(self, renamed_config, entity_id):
        test_file = renamed_config / "test.yaml"
        test_file.write_text(f"entity_id: {entity_id}\n")
        v = ReferenceValidator(str(renamed_config))
        assert v.validate_file_references(test_file) is True


class TestRuntimeScenes:
    _CREATE = "action: scene.create\n      data:\n        scene_id: before\n"
    _RESTORE = "action: scene.turn_on\n      target: {entity_id: scene.before}\n"

    def _validate(self, setup_config, automation_steps, script_step=None):
        automations = setup_config / "automations.yaml"
        automations.write_text(
            "- alias: A\n  actions:\n"
            + "".join(f"    - {step}" for step in automation_steps)
        )
        if script_step is not None:
            (setup_config / "scripts.yaml").write_text(
                f"save:\n  sequence:\n    - {script_step}"
            )
        v = ReferenceValidator(str(setup_config))
        return v.validate_file_references(automations)

    def test_scene_created_in_same_automation(self, setup_config):
        assert self._validate(setup_config, [self._CREATE, self._RESTORE]) is True

    def test_scene_created_in_script(self, setup_config):
        assert self._validate(setup_config, [self._RESTORE], self._CREATE) is True

    def test_scene_that_nothing_creates_fails(self, setup_config):
        assert self._validate(setup_config, [self._RESTORE]) is False

    @pytest.mark.parametrize("key", ["action", "service"])
    @pytest.mark.parametrize(
        ("action", "option", "domain"),
        [
            ("scene.create", "scene_id", "scene"),
            ("group.set", "object_id", "group"),
            ("device_tracker.see", "dev_id", "device_tracker"),
        ],
    )
    def test_every_action_that_creates_an_entity(
        self, setup_config, action, option, domain, key
    ):
        create = f"{key}: {action}\n      data: {{{option}: made}}\n"
        assert self._validate(
            setup_config, [create, f"if: \"{{{{ expand('{domain}.made') }}}}\"\n"]
        )
        assert not self._validate(
            setup_config, [create, f"if: \"{{{{ expand('{domain}.other') }}}}\"\n"]
        )


class TestSplitAndChildDevices:
    @pytest.mark.parametrize(
        ("device_id", "valid", "warns"),
        [
            ("new1", True, False),
            ("new2", True, False),
            ("child", True, False),
            ("old", True, True),
            ("made_up", False, False),
        ],
    )
    def test_device_reference(self, tmp_path, device_id, valid, warns):
        write_storage_registries(tmp_path, entities=[], devices=[], areas=[])
        (tmp_path / ".storage" / "core.device_registry").write_text(
            json.dumps(
                {
                    "version": 3,
                    "minor_version": 4,
                    "data": {
                        "devices": [
                            {"id": "new1", "composite_device_id": "old"},
                            {"id": "new2", "composite_device_id": "old"},
                        ],
                        "child_devices": [{"id": "child", "parent_device_id": "new1"}],
                    },
                }
            )
        )
        test_file = tmp_path / "test.yaml"
        test_file.write_text(f"device_id: {device_id}\n")
        v = ReferenceValidator(str(tmp_path))
        assert v.validate_file_references(test_file) is valid
        assert any("split" in w for w in v.warnings) is warns


class TestValidateFileReferences:
    def test_valid_references(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text(
            "- entity_id: sensor.temperature\n"
            "  device_id: device_001\n"
            "  area_id: kitchen\n"
        )
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True

    def test_unknown_entity(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: sensor.nonexistent\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is False
        assert any("Unknown entity" in e for e in v.errors)

    def test_disabled_entity_passes(self, setup_config):
        """Disabled entities are still in the registry so validation passes."""
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: sensor.disabled_temp\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True

    def test_unknown_device(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text("device_id: unknown_device\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is False

    def test_unknown_area_warning(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text("area_id: nonexistent_area\n")
        v = ReferenceValidator(str(setup_config))
        v.validate_file_references(test_file)
        assert any("Unknown area" in w for w in v.warnings)

    def test_skips_secrets_yaml(self, setup_config):
        test_file = setup_config / "secrets.yaml"
        test_file.write_text("entity_id: sensor.missing\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True

    def test_missing_registry_fails(self, setup_config):
        (setup_config / ".storage" / "core.entity_registry").unlink()
        test_file = setup_config / "test.yaml"
        test_file.write_text("name: no references\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is False

    def test_empty_file(self, setup_config):
        test_file = setup_config / "empty.yaml"
        test_file.write_text("")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True

    def test_invalid_yaml(self, setup_config):
        test_file = setup_config / "bad.yaml"
        test_file.write_text("key: value\n  bad: indent\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is False

    def test_builtin_entity_skipped(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: sun.sun\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True

    def test_template_entity_references(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text("value_template: \"{{ states('sensor.temperature') }}\"\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True


class TestValidateAll:
    def test_nonexistent_dir(self):
        v = ReferenceValidator("/nonexistent")
        assert v.validate_all() is False

    def test_empty_dir(self, tmp_path):
        v = ReferenceValidator(str(tmp_path))
        assert v.validate_all() is True
        assert any("No YAML" in w for w in v.warnings)

    def test_full_validation(self, setup_config):
        (setup_config / "automations.yaml").write_text(
            "- alias: Test\n"
            "  trigger:\n"
            "    platform: state\n"
            "    entity_id: sensor.temperature\n"
            "  action:\n"
            "    service: light.turn_on\n"
            "    entity_id: light.kitchen\n"
        )
        v = ReferenceValidator(str(setup_config))
        assert v.validate_all() is True


def test_unknown_entity_fails_in_every_place(broken_automation):
    config_dir, name = broken_automation
    write_storage_registries(config_dir, entities=[], devices=[], areas=[])
    v = ReferenceValidator(str(config_dir))
    assert v.validate_all() is False
    assert_diagnostic(v, "errors", f"{name}: Unknown entity 'input_boolean.nope'")


class TestUnknownEntityInPackage:
    """A package may use entities from sections that the extractor cannot read."""

    @staticmethod
    def _validate(tmp_path, body, entity_id, *, in_package=True, entities=()):
        write_storage_registries(
            tmp_path, entities=list(entities), devices=[], areas=[]
        )
        automation = (
            "automation:\n  - alias: A\n    triggers:\n"
            f"      - {{trigger: state, entity_id: {entity_id}}}\n"
        )
        (tmp_path / "packages").mkdir()
        (tmp_path / "packages" / "p.yaml").write_text(
            body + (automation if in_package else "")
        )
        (tmp_path / "configuration.yaml").write_text(
            "homeassistant:\n  packages: !include_dir_named packages\n"
            + ("" if in_package else automation)
        )
        v = ReferenceValidator(str(tmp_path))
        return v, v.validate_all()

    @pytest.mark.parametrize(
        ("body", "entity_id", "source"),
        [
            ("utility_meter:\n  daily: {}\n", "sensor.daily", "utility_meter"),
            ("mqtt:\n  sensor: {name: Tank}\n", "sensor.tank", "mqtt"),
            ("my_integration: {}\n", "light.custom", "my_integration"),
            ("climate:\n  platform: x\n", "climate.x", "climate"),
            ("scene:\n  platform: x\n", "scene.x", "scene"),
            ("group:\n  Living Room: {}\n", "group.living_room", "group"),
            ("template:\n  sensor: {state: 1}\n", "sensor.template_sensor", "sensor"),
            ("template:\n  sensor: {name: '{{ x }}'}\n", "sensor.y", "sensor"),
            ("template:\n  use_blueprint: {path: a.yaml}\n", "sensor.b", "template"),
            (
                "script:\n  s:\n    sequence:\n      - action: group.set\n"
                "        data: {object_id: '{{ room }}_open'}\n",
                "group.hall_open",
                "group",
            ),
        ],
    )
    def test_warns_when_a_section_may_define_it(
        self, tmp_path, body, entity_id, source
    ):
        v, valid = self._validate(tmp_path, body, entity_id)
        assert valid is True
        assert_diagnostic(
            v,
            "warnings",
            f"Unknown entity '{entity_id}', "
            f"unless one of these sections defines it: {source}",
        )

    @pytest.mark.parametrize(
        "body", ["climate:\n  platform: x\n", "recorder: {}\n", "group:\n  g: {}\n"]
    )
    def test_fails_when_no_section_can_define_it(self, tmp_path, body):
        v, valid = self._validate(tmp_path, body, "light.nope")
        assert valid is False
        assert_diagnostic(v, "errors", "Unknown entity 'light.nope'")

    def test_top_level_file_still_fails(self, tmp_path):
        v, valid = self._validate(tmp_path, "mqtt: {}\n", "light.x", in_package=False)
        assert valid is False
        assert_diagnostic(v, "errors", "Unknown entity 'light.x'")

    def test_renamed_entity_still_fails(self, tmp_path):
        v, valid = self._validate(
            tmp_path,
            "mqtt: {}\nlight:\n  {platform: group, name: Hall, unique_id: h}\n",
            "light.hall",
            entities=[
                {
                    "entity_id": "light.hallway",
                    "id": "1",
                    "platform": "group",
                    "unique_id": "h",
                }
            ],
        )
        assert valid is False
        assert_diagnostic(v, "errors", "it is registered as 'light.hallway'")


def test_scene_created_in_included_actions(config_dir):
    (config_dir / "actions").mkdir()
    (config_dir / "actions" / "a.yaml").write_text(
        "- action: scene.create\n  data: {scene_id: before}\n"
        "- action: scene.turn_on\n  target: {entity_id: scene.before}\n"
    )
    (config_dir / "configuration.yaml").write_text(
        "automation:\n  - alias: A\n    actions: !include actions/a.yaml\n"
    )
    v = ReferenceValidator(str(config_dir))
    assert v.validate_all() is True, v.errors


class TestGetEntitySummary:
    def test_summary_structure(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        summary = v.get_entity_summary()
        assert "sensor" in summary
        assert "light" in summary
        assert summary["sensor"]["count"] == 2  # temperature + disabled_temp
        assert summary["sensor"]["enabled"] == 1
        assert summary["sensor"]["disabled"] == 1
        assert summary["light"]["enabled"] == 1
        assert summary["light"]["disabled"] == 0

    def test_summary_examples(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        summary = v.get_entity_summary()
        assert len(summary["light"]["examples"]) > 0


class TestPrintResults:
    def test_prints_entity_summary(self, setup_config, capsys):
        v = ReferenceValidator(str(setup_config))
        v.print_results()
        captured = capsys.readouterr()
        assert "AVAILABLE ENTITIES" in captured.err
        assert "sensor" in captured.err
        assert "light" in captured.err

    def test_summary_mode_compact_format(self, setup_config, capsys):
        v = ReferenceValidator(str(setup_config), summary=True)
        v.print_results()
        captured = capsys.readouterr()
        assert captured.out == "PASS Entity/device references\n"
        assert captured.err == ""

    def test_summary_mode_no_emoji(self, setup_config, capsys):
        v = ReferenceValidator(str(setup_config), summary=True)
        v.print_results()
        captured = capsys.readouterr()
        assert "\u2705" not in captured.out
        assert "\u274c" not in captured.out

    def test_summary_mode_failure_shows_errors(self, setup_config, capsys):
        v = ReferenceValidator(str(setup_config), summary=True)
        v.errors.append("Something went wrong")
        v.print_results()
        captured = capsys.readouterr()
        assert "FAIL" in captured.out
        assert "Something went wrong" in captured.err

    def test_summary_mode_warning_shows_warn(self, setup_config, capsys):
        v = ReferenceValidator(str(setup_config), summary=True)
        v.warnings.append("A warning occurred")
        v.print_results()
        captured = capsys.readouterr()
        assert "PASS" in captured.out
        assert "with warnings" in captured.out
        assert "A warning occurred" in captured.err


class TestReferenceValidatorMain:
    """Exercise the reference-validator command entry point."""

    def test_main_valid(self, setup_config, monkeypatch):
        (setup_config / "automations.yaml").write_text(
            "entity_id: sensor.temperature\n"
        )
        monkeypatch.setattr("sys.argv", ["reference_validator", str(setup_config)])
        assert main() == 0

    def test_main_invalid(self, setup_config, monkeypatch):
        (setup_config / "automations.yaml").write_text("entity_id: sensor.missing\n")
        monkeypatch.setattr("sys.argv", ["reference_validator", str(setup_config)])
        assert main() == 1


class TestCoverageExtras:
    """Exercise reference-validator dependency and cache branches."""

    def test_file_deps(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        deps = v.file_deps()
        assert isinstance(deps, list)
        assert "*.yaml" in deps
        assert {
            ".storage/core.entity_registry",
            ".storage/core.device_registry",
            ".storage/core.area_registry",
        } <= set(deps)

    def test_load_restore_state_cache(self, setup_config):
        v = ReferenceValidator(str(setup_config))
        r1 = v.load_restore_state_entities()
        r2 = v.load_restore_state_entities()
        assert r1 is r2

    def test_load_restore_state_bad_json(self, setup_config):
        restore_file = setup_config / ".storage" / "core.restore_state"
        restore_file.write_text("not json")
        v = ReferenceValidator(str(setup_config))
        result = v.load_restore_state_entities()
        assert result == set()
        assert any("Failed to load restore state" in w for w in v.warnings)

    def test_load_restore_state_various_entries(self, tmp_path):
        storage = tmp_path / ".storage"
        storage.mkdir()
        data = {
            "data": [
                "not_a_dict",
                {"state": "not_a_dict"},
                {"state": {"entity_id": 123}},
                {"state": {"entity_id": "no_dot"}},
                {"state": {"entity_id": "sensor.restored"}},
            ]
        }
        (storage / "core.restore_state").write_text(json.dumps(data))
        v = ReferenceValidator(str(tmp_path))
        result = v.load_restore_state_entities()
        assert result == {"sensor.restored"}

    def test_validate_uuid_registry_id_known(self, setup_config):
        """UUID referencing a known registry entity_id passes validation."""
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: aabbccddeeff00112233445566778899\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True

    def test_validate_restore_state_diagnostic(self, setup_config):
        restore_file = setup_config / ".storage" / "core.restore_state"
        restore_file.write_text(
            json.dumps({"data": [{"state": {"entity_id": "sensor.old_relic"}}]})
        )
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: sensor.old_relic\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is False
        assert any("found in restore state" in w for w in v.warnings)
        assert any("Unknown entity" in e for e in v.errors)

    def test_validate_disabled_entity_behind_registry_id(self, setup_config):
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: ffeeddccbbaa99887766554433221100\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True
        assert any("disabled entity" in w for w in v.warnings)

    def test_validate_unknown_area_warning(self, tmp_path):
        storage = tmp_path / ".storage"
        storage.mkdir()
        (storage / "core.entity_registry").write_text('{"data":{"entities":[]}}')
        (storage / "core.device_registry").write_text('{"data":{"devices":[]}}')
        (storage / "core.area_registry").write_text('{"data":{"areas":[]}}')
        test_file = tmp_path / "test.yaml"
        test_file.write_text("area_id: missing_area\n")
        v = ReferenceValidator(str(tmp_path))
        assert v.validate_file_references(test_file) is True
        assert any("Unknown area" in w for w in v.warnings)

    def test_validate_disabled_entity_warning(self, setup_config):
        """Entity in registry but disabled_by is not None."""
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: sensor.disabled_temp\n")
        v = ReferenceValidator(str(setup_config))
        assert v.validate_file_references(test_file) is True
        assert any("disabled entity" in w for w in v.warnings)

    def test_print_results_quiet(self, setup_config, capsys):
        v = ReferenceValidator(str(setup_config), quiet=True)
        v.print_results()
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == ""


def test_disabled_device_referenced_warns(validator, config_dir):
    """A reference to a disabled device emits a warning."""
    test_file = config_dir / "test_disabled_device.yaml"
    test_file.write_text("device_id: disabled_device_id_123456789012\n")
    assert validator.validate_file_references(test_file) is True
    assert any("disabled device" in w.lower() for w in validator.warnings)


def test_hidden_entity_referenced_emits_info(validator, config_dir):
    """A reference to a hidden entity emits an informational note."""
    # The existing config_dir fixture doesn't have a hidden entity.
    # Write a new file referencing an entity that we mark as hidden.
    test_file = config_dir / "test_hidden_entity.yaml"
    test_file.write_text("entity_id: binary_sensor.test_motion_battery\n")
    # Manually add hidden_by to the registry in memory
    reg_file = config_dir / ".storage" / "core.entity_registry"
    data = json.loads(reg_file.read_text())
    for ent in data["data"]["entities"]:
        if ent["entity_id"] == "binary_sensor.test_motion_battery":
            ent["hidden_by"] = "user"
    reg_file.write_text(json.dumps(data))
    # Recreate validator to pick up changes
    v = ReferenceValidator(str(config_dir))
    v.validate_file_references(test_file)
    assert any("hidden" in i.lower() and "test_motion_battery" in i for i in v.info)


@pytest.mark.parametrize(
    "uuid_val",
    [
        "aAbBcCdDeEfF00112233445566778899",  # 32 hex, mixed case
        "abcdefAB-12ab-cd34-ef56-abcdefABCDEF",  # dashed, mixed case
        "00000000-0000-0000-0000-000000000000",  # canonical dashed
    ],
)
def test_is_uuid_format_accepts_canonical_forms(validator, uuid_val):
    """Both naked and dashed canonical UUID forms are accepted."""
    assert validator.is_uuid_format(uuid_val) is True


def test_references_main_accepts_quiet(monkeypatch, tmp_path):
    """The command entry point accepts --quiet without error."""
    (tmp_path / ".storage").mkdir(exist_ok=True)
    (tmp_path / "configuration.yaml").write_text("homeassistant:\n")
    for filename, key in (
        ("core.entity_registry", "entities"),
        ("core.device_registry", "devices"),
        ("core.area_registry", "areas"),
    ):
        (tmp_path / ".storage" / filename).write_text(json.dumps({"data": {key: []}}))
    monkeypatch.setattr("sys.argv", ["ref_validator", str(tmp_path), "--quiet"])
    assert main() == 0


class TestDottedStatesForm:
    """Dotted-form ``states.X.Y`` triggers template extraction."""

    def test_dotted_states_form_detected(self, validator):
        """A bare ``states.light.kitchen`` (no parens) must be detected
        as a template and its entity extracted."""
        data = {"value": "{{ states.light.kitchen }}"}
        refs = validator.extract_entity_references(data)
        assert "light.kitchen" in refs


class TestExtractEntityReferencesNesting:
    """Nested choose/repeat/parallel structures are traversed."""

    def test_extracts_entities_from_choose_parallel_nested(self, validator):
        data = {
            "action": [
                {"action": "light.turn_on", "target": {"entity_id": "light.a"}},
                {
                    "choose": [
                        {
                            "conditions": [],
                            "sequence": [
                                {
                                    "action": "switch.turn_on",
                                    "target": {"entity_id": "switch.b"},
                                },
                            ],
                        },
                    ]
                },
                {
                    "repeat": {
                        "count": 1,
                        "sequence": [
                            {
                                "action": "light.turn_off",
                                "target": {"entity_id": "light.c"},
                            },
                        ],
                    }
                },
                {
                    "parallel": [
                        {"action": "fan.turn_on", "target": {"entity_id": "fan.d"}},
                    ]
                },
            ]
        }
        refs = validator.extract_entity_references(data)
        assert {"light.a", "switch.b", "light.c", "fan.d"} <= refs

    def test_nested_mapping_and_lists_preserve_reference_policies(self, validator):
        data = {
            "choose": [
                {
                    "sequence": [
                        {
                            "target": {
                                "entity_ids": [
                                    "light.a",
                                    "all",
                                    "{{ states('sensor.temperature') }}",
                                ]
                            },
                            "device_id": "device_ignored",
                        }
                    ]
                }
            ],
            "parallel": [
                {"repeat": {"sequence": [{"entities": {"switch.d": {"state": "on"}}}]}}
            ],
        }

        assert validator.extract_entity_references(data) == {
            "light.a",
            "switch.d",
            "sensor.temperature",
        }


class TestEntityRegistryIdMappingCache:
    def test_mapping_is_lazy_and_reused_for_validator_lifetime(
        self, setup_config, monkeypatch
    ):
        validator = ReferenceValidator(str(setup_config))
        load_count = 0
        original_load = validator.load_entity_registry

        def load_entity_registry():
            nonlocal load_count
            load_count += 1
            return original_load()

        monkeypatch.setattr(validator, "load_entity_registry", load_entity_registry)

        assert validator._entity_registry_id_mapping is None
        first = validator.get_entity_registry_id_mapping()
        second = validator.get_entity_registry_id_mapping()

        assert first is second
        assert load_count == 1
        assert first["aabbccddeeff00112233445566778899"] == "sensor.temperature"

    def test_mapping_cache_is_invalidated_when_entity_registry_cache_is_cleared(
        self, setup_config
    ):
        validator = ReferenceValidator(str(setup_config))
        first = validator.get_entity_registry_id_mapping()

        validator._entities = None
        second = validator.get_entity_registry_id_mapping()

        assert second is not first
        assert second == first

    def test_mapping_is_not_built_when_no_uuid_reference_exists(
        self, setup_config, monkeypatch
    ):
        validator = ReferenceValidator(str(setup_config))
        monkeypatch.setattr(
            validator,
            "get_entity_registry_id_mapping",
            lambda: pytest.fail("UUID mapping should not be loaded"),
        )
        test_file = setup_config / "test.yaml"
        test_file.write_text("entity_id: sensor.temperature\n")

        assert validator.validate_file_references(test_file) is True


class TestValidateFileReferencesHelpers:
    """Private-policy tests not expressed economically at the public boundary.

    Normal reference resolution and warning behavior are characterized through
    ``validate_file_references`` above.
    """

    @pytest.fixture
    def validator(self, setup_config):
        return ReferenceValidator(str(setup_config))

    @pytest.fixture
    def test_file(self, setup_config):
        path = setup_config / "test.yaml"
        path.write_text("entity_id: sensor.temperature\n")
        return path

    def test_check_entity_refs_config_defined_passes(self, validator, test_file):
        result = validator._check_entity_refs(
            test_file,
            entity_refs={"pseudo.fake"},
            entities={},
            config_entities={"pseudo.fake"},
            restore_entities=set(),
        )
        assert result is True

    def test_check_entity_refs_in_restore_state_warns_and_fails(
        self, validator, test_file
    ):
        """Entity not in registry but in restore_state: warns AND errors."""
        result = validator._check_entity_refs(
            test_file,
            entity_refs={"sensor.ghost"},
            entities={},
            config_entities=set(),
            restore_entities={"sensor.ghost"},
        )
        assert result is False
        assert any("restore state" in w for w in validator.warnings)
        assert any("Unknown entity 'sensor.ghost'" in e for e in validator.errors)

    def test_check_entity_refs_in_registry_and_restore_state_registry_wins(
        self, validator, test_file
    ):
        """Entity in BOTH registry and restore_state: registry wins (no restore
        warning, no error). Pins the original's `continue` short-circuit."""
        entities = {"sensor.x": {"disabled_by": None, "hidden_by": None}}
        result = validator._check_entity_refs(
            test_file,
            entity_refs={"sensor.x"},
            entities=entities,
            config_entities=set(),
            restore_entities={"sensor.x"},
        )
        assert result is True
        assert not any("restore state" in w for w in validator.warnings)
        assert not any("Unknown entity" in e for e in validator.errors)

    def test_check_registry_uuid_refs_mapped_to_deleted_entity_no_warning(
        self, validator, test_file
    ):
        """UUID maps via entity_id_mapping but the target is not in `entities`
        (deleted from registry). No warning, no error. Pins the equivalence
        between the original `if ... in entities:` guard and the new `.get()`
        simplification."""
        mapping = {"abc123": "sensor.deleted"}
        result = validator._check_registry_uuid_refs(
            test_file,
            registry_ids={"abc123"},
            entity_id_mapping=mapping,
            entities={},
        )
        assert result is True
        assert not any("disabled" in w.lower() for w in validator.warnings)

    def test_check_device_refs_mixed_known_unknown_disabled(self, validator, test_file):
        """A single call with a known disabled device + an unknown device:
        unknown -> error + return False; disabled -> warning. Both messages
        must appear (order: iteration order of the set is undefined, so just
        check membership)."""
        devices = {"device_known": {"disabled_by": "user"}}
        result = validator._check_device_refs(
            test_file,
            device_refs={"device_known", "device_unknown"},
            devices=devices,
        )
        assert result is False
        assert any("Unknown device 'device_unknown'" in e for e in validator.errors)
        assert any("disabled device 'device_known'" in w for w in validator.warnings)

    def test_walk_references_extracts_template_in_entity_id_key(self, validator):
        data = {
            "action": "light.turn_on",
            "entity_id": "{{ states('sensor.target_light') }}",
        }
        refs = validator.extract_entity_references(data)
        assert "sensor.target_light" in refs

    def test_walk_references_extracts_template_in_entity_id_list(self, validator):
        data = {
            "action": "light.turn_on",
            "entity_id": [
                "light.kitchen",
                "{{ is_state('binary_sensor.motion', 'on') and 'light.living' }}",
            ],
        }
        refs = validator.extract_entity_references(data)
        assert "light.kitchen" in refs
        assert "binary_sensor.motion" in refs


class TestEntityNotationsOfHomeAssistant:
    """Notations that Home Assistant accepts, on lights that exist."""

    @pytest.fixture
    def validator(self, tmp_path):
        write_storage_registries(
            tmp_path,
            entities=[
                {"entity_id": "light.kitchen", "id": "1" * 32},
                {"entity_id": "light.hall", "id": "2" * 32},
            ],
            devices=[{"id": "device_001"}],
            areas=[],
        )
        return ReferenceValidator(str(tmp_path))

    @staticmethod
    def _validate(validator, data):
        write_yaml(validator.config_dir, data)
        return validator.validate_all()

    @pytest.mark.parametrize(
        "target",
        [
            {"entity_id": "light.kitchen, light.hall"},
            {"entity_id": "Light.Kitchen"},
            {"entity_id": "ALL"},
            {"device_id": "none"},
            {"entity_id": f"{'1' * 32}, {'2' * 32}"},
        ],
    )
    def test_accepted(self, validator, target):
        assert self._validate(validator, [{"target": target}]) is True
        assert validator.errors == []

    def test_unknown_part_is_named_alone(self, validator):
        data = [{"entity_id": "light.kitchen, light.nope"}]
        assert self._validate(validator, data) is False
        assert len(validator.errors) == 1
        assert "'light.nope'" in validator.errors[0]

    def test_unknown_registry_id_in_string_fails(self, validator):
        data = [{"entity_id": f"{'1' * 32}, {'3' * 32}"}]
        assert self._validate(validator, data) is False

    def test_device_ids_are_not_split(self, validator):
        """Home Assistant reads a device_id string as one ID."""
        data = [{"device_id": "device_001, device_001"}]
        assert self._validate(validator, data) is False

    @pytest.mark.parametrize(
        ("target", "unknown"),
        [
            ({"device_id": ""}, "device ''"),
            ({"device_id": " device_001 "}, "device ' device_001 '"),
            ({"entity_id": ""}, "entity ''"),
            ({"entity_id": "light.kitchen,"}, "entity ''"),
        ],
    )
    def test_empty_or_padded_id_fails(self, validator, target, unknown):
        """Home Assistant trims only the parts of an entity_id string."""
        assert self._validate(validator, [{"target": target}]) is False
        assert len(validator.errors) == 1
        assert validator.errors[0].endswith(f"Unknown {unknown}")

    def test_empty_area_id_warns(self, validator):
        assert self._validate(validator, [{"target": {"area_id": ""}}]) is True
        assert any("Unknown area ''" in w for w in validator.warnings)

    def test_script_fields_named_like_id_keys(self, validator):
        field = {"name": "X", "description": "Y", "selector": {"entity": {}}}
        names = ("entity_id", "entities", "device_id")
        script = {"flash": {"fields": dict.fromkeys(names, field), "sequence": []}}
        write_yaml(validator.config_dir, script, "scripts.yaml")
        assert validator.validate_all() is True

    @pytest.mark.parametrize("entity_id", ["light.nope", "light.living-room"])
    def test_unknown_scene_entity_fails(self, validator, entity_id):
        assert self._validate(validator, [{"entities": {entity_id: "on"}}]) is False


class TestEntityPositions:
    @pytest.mark.parametrize(
        "data",
        [
            {"at": "input_datetime.gone"},
            {"at": ["07:00:00", "input_datetime.gone"]},
            {"after": "input_datetime.gone"},
            {"before": "input_datetime.gone"},
            {"above": "input_number.gone"},
            {"below": "input_number.gone"},
            {"zone": "zone.gone"},
            {"snapshot_entities": ["light.gone"]},
            {"add_entities": ["light.gone"]},
            {"media_player_entity_id": "media_player.gone"},
            {"area_id": "{{ states('input_select.gone') }}"},
            {"entities": {"sun.sun": {"state": "{{ states('sensor.gone') }}"}}},
        ],
    )
    def test_unknown_entity_fails(self, config_dir, validator, data):
        write_yaml(config_dir, [data])
        assert validator.validate_all() is False
        assert any("Unknown entity" in e for e in validator.errors)

    def test_other_values_pass(self, config_dir, validator):
        write_yaml(
            config_dir,
            [
                {"at": "07:00:00"},
                {"above": "12.5", "below": 20},
                {"after": "sunset", "before": "sunrise"},
                {"zone": "zone.home"},
                {"zone": "example.com"},
                {"entities": {"sun.sun": {"entity_id": ["light.old_member"]}}},
            ],
        )
        write_yaml(
            config_dir,
            {"zone": {"name": "Work", "latitude": 1.5, "longitude": 2.5}},
            "configuration.yaml",
        )
        assert validator.validate_all() is True
