"""Unit tests for tools/fix_entity_registry.py."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tools._dev import fix_entity_registry
from tools._dev.fix_entity_registry import (
    fix_entity_registry_data,
    main,
)


def test_fix_entity_registry_data_prunes_and_renames():
    raw_data = {
        "version": 1,
        "key": "core.entity_registry",
        "data": {
            "entities": [
                {
                    "entity_id": "automation.old_letter_box",
                    "unique_id": "1638430041429",
                },
                {
                    "entity_id": "automation.notification_letter_box_opened_4",
                    "unique_id": "good_uid_1",
                },
                {
                    "entity_id": "automation.other",
                    "unique_id": "good_uid_2",
                },
            ],
            "deleted_entities": [
                {
                    "entity_id": "automation.deleted_stale",
                    "unique_id": "pantry_light_automation_001",
                },
                {
                    "entity_id": "automation.control_pantry_light_via_door_sensor_2",
                    "unique_id": "good_uid_3",
                },
            ],
        },
    }

    result, removed, renamed = fix_entity_registry_data(raw_data)

    assert removed == 2
    assert renamed == 2

    assert len(result["data"]["entities"]) == 2
    assert (
        result["data"]["entities"][0]["entity_id"]
        == "automation.notification_letter_box_opened"
    )
    assert result["data"]["entities"][0]["unique_id"] == "good_uid_1"
    assert result["data"]["entities"][1]["entity_id"] == "automation.other"

    assert len(result["data"]["deleted_entities"]) == 1
    assert (
        result["data"]["deleted_entities"][0]["entity_id"]
        == "automation.control_pantry_light_via_door_sensor"
    )


def test_fix_entity_registry_data_prunes_scenes():
    raw_data = {
        "version": 1,
        "key": "core.entity_registry",
        "data": {
            "entities": [
                {
                    "entity_id": "scene.pantry_white",
                    "unique_id": "1637730427771",
                },
                {
                    "entity_id": "scene.pantry_white_2",
                    "unique_id": "pantry_white",
                },
                {
                    "entity_id": "scene.pantry_rainbow",
                    "unique_id": "1637730279312",
                },
                {
                    "entity_id": "scene.pantry_rainbow_2",
                    "unique_id": "pantry_rainbow",
                },
            ],
            "deleted_entities": [],
        },
    }

    result, removed, renamed = fix_entity_registry_data(raw_data)

    assert removed == 2
    assert renamed == 2
    assert len(result["data"]["entities"]) == 2
    assert result["data"]["entities"][0]["entity_id"] == "scene.pantry_white"
    assert result["data"]["entities"][0]["unique_id"] == "pantry_white"
    assert result["data"]["entities"][1]["entity_id"] == "scene.pantry_rainbow"
    assert result["data"]["entities"][1]["unique_id"] == "pantry_rainbow"


def test_fix_entity_registry_data_no_changes():
    raw_data = {
        "version": 1,
        "key": "core.entity_registry",
        "data": {
            "entities": [{"entity_id": "sensor.clean", "unique_id": "uid_clean"}],
            "deleted_entities": [],
        },
    }
    result, removed, renamed = fix_entity_registry_data(raw_data)
    assert removed == 0
    assert renamed == 0
    assert len(result["data"]["entities"]) == 1


def test_main_file_not_found(tmp_path: Path, capsys):
    missing_file = tmp_path / "missing.json"
    exit_code = main(missing_file)
    assert exit_code == 1
    captured = capsys.readouterr()
    assert f"Registry file not found at {missing_file}" in captured.err


def test_main_invalid_json(tmp_path: Path, capsys):
    bad_file = tmp_path / "corrupted.json"
    bad_file.write_text("{broken json")
    exit_code = main(bad_file)
    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Failed to read" in captured.err


def test_main_no_changes_needed(tmp_path: Path, capsys):
    clean_file = tmp_path / "clean.json"
    payload = {"data": {"entities": [{"entity_id": "sensor.temp", "unique_id": "123"}]}}
    clean_file.write_text(json.dumps(payload))

    exit_code = main(clean_file)
    assert exit_code == 0
    captured = capsys.readouterr()
    assert "No changes needed." in captured.out


def test_main_applies_changes_atomically(tmp_path: Path, capsys):
    target_file = tmp_path / "core.entity_registry"
    payload = {
        "data": {
            "entities": [
                {
                    "entity_id": "automation.notification_letter_box_opened_4",
                    "unique_id": "good_uid",
                },
                {"entity_id": "automation.stale", "unique_id": "1638430041429"},
            ]
        }
    }
    target_file.write_text(json.dumps(payload))

    exit_code = main(target_file)
    assert exit_code == 0
    captured = capsys.readouterr()
    assert "Total: 1 removed, 1 renamed" in captured.out
    assert "Done." in captured.out

    saved_data = json.loads(target_file.read_text())
    assert len(saved_data["data"]["entities"]) == 1
    assert (
        saved_data["data"]["entities"][0]["entity_id"]
        == "automation.notification_letter_box_opened"
    )


def test_main_keeps_registry_when_write_fails(tmp_path: Path, capsys):
    resource = pytest.importorskip("resource")
    target_file = tmp_path / "core.entity_registry"
    entities = [
        {"entity_id": f"sensor.s{i}", "unique_id": f"uid_{i}"} for i in range(200)
    ]
    entities.append({"entity_id": "automation.stale", "unique_id": "1638430041429"})
    original = json.dumps({"data": {"entities": entities}})
    target_file.write_text(original)

    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1000, limits[1]))
    try:
        exit_code = main(target_file)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)

    assert exit_code == 1
    assert target_file.read_text() == original
    assert list(tmp_path.iterdir()) == [target_file]
    assert "Done." not in capsys.readouterr().out


def test_rename_skipped_when_target_is_in_use(capsys):
    entities = [
        {"entity_id": "automation.motion_laundry_light", "unique_id": "live_a"},
        {"entity_id": "automation.motion_laundry_light_2", "unique_id": "live_b"},
    ]
    data = {"data": {"entities": [dict(e) for e in entities], "deleted_entities": []}}

    result, removed, renamed = fix_entity_registry_data(data)

    assert (removed, renamed) == (0, 0)
    assert result["data"]["entities"] == entities
    assert "automation.motion_laundry_light_2" in capsys.readouterr().err


def test_prune_keeps_other_domains_with_a_listed_unique_id():
    def section():
        return [
            {"entity_id": f"{domain}.x", "unique_id": "garage_door_notification"}
            for domain in ("automation", "script", "input_boolean")
        ]

    data = {"data": {"entities": section(), "deleted_entities": section()}}

    result, removed, _ = fix_entity_registry_data(data)

    assert removed == 2
    for items in result["data"].values():
        assert [e["entity_id"] for e in items] == ["script.x", "input_boolean.x"]


def test_script_reads_its_arguments(tmp_path: Path):
    def run(arg):
        return subprocess.run(
            [sys.executable, fix_entity_registry.__file__, arg],
            capture_output=True,
            text=True,
            check=False,
        )

    shown = run("--help")
    assert shown.returncode == 0
    assert "usage" in shown.stdout

    registry = tmp_path / "core.entity_registry"
    entry = {"entity_id": "automation.stale", "unique_id": "1638430041429"}
    registry.write_text(json.dumps({"data": {"entities": [entry]}}))
    assert run(str(registry)).returncode == 0
    assert json.loads(registry.read_text())["data"]["entities"] == []


def test_main_keeps_registry_when_save_fails(tmp_path: Path, monkeypatch, capsys):
    target_file = tmp_path / "core.entity_registry"
    entry = {"entity_id": "automation.stale", "unique_id": "1638430041429"}
    original = json.dumps({"data": {"entities": [entry]}})
    target_file.write_text(original)

    def fail_replace(*_args, **_kwargs):
        raise OSError("mock failure")

    monkeypatch.setattr("os.replace", fail_replace)
    assert main(target_file) == 1
    assert "mock failure" in capsys.readouterr().err
    assert target_file.read_text() == original
    assert list(tmp_path.iterdir()) == [target_file]


def test_main_writes_through_a_symbolic_link(tmp_path: Path):
    target_file = tmp_path / "real.json"
    entry = {"entity_id": "automation.stale", "unique_id": "1638430041429"}
    target_file.write_text(json.dumps({"data": {"entities": [entry]}}))
    link = tmp_path / "core.entity_registry"
    link.symlink_to(target_file)

    assert main(link) == 0

    assert link.is_symlink()
    assert json.loads(target_file.read_text())["data"]["entities"] == []
