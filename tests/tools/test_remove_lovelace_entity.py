import json
import multiprocessing

import pytest

from tools.remove_lovelace_entity import main, remove_entity_from_lovelace


def test_remove_entity_from_lovelace():
    data = {
        "data": {
            "config": {
                "views": [
                    {
                        "title": "Home",
                        "cards": [
                            {
                                "type": "entities",
                                "title": "Office",
                                "entities": [
                                    {"entity": "switch.office_light"},
                                    {"entity": "input_select.office_scene_select"},
                                    "timer.storage_timer",
                                ],
                            }
                        ],
                    }
                ]
            }
        }
    }
    updated, count = remove_entity_from_lovelace(
        data, "input_select.office_scene_select"
    )
    assert count == 1
    entities = updated["data"]["config"]["views"][0]["cards"][0]["entities"]
    assert len(entities) == 2
    assert {"entity": "switch.office_light"} in entities
    assert "timer.storage_timer" in entities
    assert {"entity": "input_select.office_scene_select"} not in entities


def test_main_missing_args(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["remove_lovelace_entity.py"])
    assert main() == 1
    assert capsys.readouterr().err != ""


def test_main_file_not_found(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        "sys.argv",
        ["remove_lovelace_entity.py", str(tmp_path / "nonexistent.json"), "foo"],
    )
    assert main() == 1
    assert "ERROR:" in capsys.readouterr().err


def test_main_invalid_json(monkeypatch, tmp_path, capsys):
    bad_file = tmp_path / "bad.json"
    bad_file.write_text("invalid json")
    monkeypatch.setattr("sys.argv", ["remove_lovelace_entity.py", str(bad_file), "foo"])
    assert main() == 1
    assert "ERROR:" in capsys.readouterr().err


def test_main_help(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["remove_lovelace_entity.py", "--help"])
    assert main() == 0
    assert "usage:" in capsys.readouterr().out.lower()


def test_main_success(monkeypatch, tmp_path):
    json_file = tmp_path / "lovelace.json"
    data = {
        "data": {
            "config": {
                "views": [
                    {
                        "cards": [
                            {
                                "entities": [
                                    {"entity": "foo.bar"},
                                    {"entity": "target.entity"},
                                ]
                            }
                        ]
                    }
                ]
            }
        }
    }
    json_file.write_text(json.dumps(data))
    monkeypatch.setattr(
        "sys.argv", ["remove_lovelace_entity.py", str(json_file), "target.entity"]
    )
    assert main() == 0
    updated = json.loads(json_file.read_text())
    entities = updated["data"]["config"]["views"][0]["cards"][0]["entities"]
    assert len(entities) == 1
    assert entities[0] == {"entity": "foo.bar"}


def test_main_removes_nested_references_and_reports_the_rest(tmp_path, capsys):
    def card():
        return {"type": "entities", "entities": ["sensor.old", "sensor.keep"]}

    sections = [{"cards": [card(), {"type": "tile", "entity": "sensor.old"}]}]
    views = [
        {"cards": [card()]},
        {"cards": [{"type": "vertical-stack", "cards": [card()]}]},
        {"cards": [{"type": "conditional", "conditions": [], "card": card()}]},
        {"badges": [{"entity": "sensor.old"}], "sections": sections},
    ]
    json_file = tmp_path / "lovelace.json"
    json_file.write_text(json.dumps({"data": {"config": {"views": views}}}))

    assert main([str(json_file), "sensor.old"]) == 0

    captured = capsys.readouterr()
    assert "Removed 5 occurrence(s)" in captured.out
    assert "WARN: 1 reference(s) left" in captured.err
    text = json_file.read_text()
    assert text.count("sensor.old") == 1
    assert text.count("sensor.keep") == 4


@pytest.mark.parametrize(
    ("content", "exit_code"),
    [
        (
            b'{"data":{"config":{"views":[{"cards":[{"entities":[null,"a.b"]}]}]}}}',
            0,
        ),
        (b'{"data":{"config":{"views":[{"cards":null}]}}}', 0),
        (b'{"data":{"config":null}}', 0),
        (b"[]", 1),
        (b'{"a":"\xe9"}', 1),
    ],
)
def test_main_handles_null_values_and_wrong_files(content, exit_code, tmp_path, capsys):
    json_file = tmp_path / "lovelace.json"
    json_file.write_bytes(content)

    assert main([str(json_file), "a.b"]) == exit_code

    assert ("ERROR:" in capsys.readouterr().err) is (exit_code == 1)
    if b"a.b" in content:
        card = json.loads(json_file.read_text())["data"]["config"]["views"][0]["cards"]
        assert card == [{"entities": [None]}]


def test_main_leaves_other_storage_files_alone(tmp_path):
    group = {"domain": "group", "options": {"entities": ["light.a", "light.b"]}}
    data = {"key": "core.config_entries", "data": {"entries": [group]}}
    json_file = tmp_path / "core.config_entries"
    json_file.write_text(json.dumps(data))

    assert main([str(json_file), "light.a"]) == 0

    assert json.loads(json_file.read_text()) == data


def test_two_removals_at_the_same_time_both_succeed(tmp_path):
    json_file = tmp_path / "lovelace.json"
    others = [f"light.lamp_{i}" for i in range(400)]
    with multiprocessing.get_context("spawn").Pool(2) as pool:
        for _ in range(10):
            views = [{"cards": [{"entities": ["light.a", *others, "light.b"]}]}]
            json_file.write_text(json.dumps({"data": {"config": {"views": views}}}))

            removals = [[str(json_file), entity] for entity in ("light.a", "light.b")]
            assert pool.map_async(main, removals, 1).get(timeout=60) == [0, 0]

            views[0]["cards"][0]["entities"] = others
            expected = {"data": {"config": {"views": views}}}
            assert json.loads(json_file.read_text()) == expected
