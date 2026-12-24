"""Tests for the atomic YAML formatter used by ``make format-yaml``."""

import re

import pytest
import yaml

from tools import common, format_yaml


def test_formats_yaml_and_preserves_permissions(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("root:\n    value: 'quoted'\n")
    path.chmod(0o640)

    assert format_yaml.main([str(path)]) == 0
    formatted = path.read_text()
    assert formatted == "root:\n  value: 'quoted'\n"
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(
    "text", ["# comment only\n", "# comment\n[]\n", "[]\n# comment\n"]
)
def test_empty_yaml_is_left_unchanged(tmp_path, text):
    path = tmp_path / "empty.yaml"
    path.write_text(text)

    assert format_yaml.main([str(path)]) == 0
    assert path.read_text() == text


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            f"folded: >\n  first\n    {'word ' * 20}end\n  last\n"
            f'text: "{"word " * 13}(\\\\d+)-(\\\\d+) (\\\\w+)"\n'
            f"{'long ' * 18}key: 1\n",
            id="lines over 80 columns",
        ),
        pytest.param(
            "template:\n"
            "  - sensor:\n"
            "      - state: >\n"
            "          {{ 250 + 100 }}\n"
            "\n"
            "      # Solar only\n"
            "      - name: Solar\n",
            id="comment after a block text",
        ),
    ],
)
def test_formatting_keeps_the_values(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)

    assert format_yaml.main([str(path)]) == 0
    assert yaml.safe_load(path.read_text()) == yaml.safe_load(text)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "triggers:\n"
            "  # motion\n"
            "  - {trigger: state, entity_id: binary_sensor.hall}  # hallway\n"
            "  - trigger: state\n"
            "    entity_id: binary_sensor.door\n",
            id="comment after a mapping in braces",
        ),
        pytest.param(
            "rooms:\n  # upstairs\n  - {name: Bath}  # small\n  - Hall\n  - Attic\n",
            id="texts after a mapping in braces",
        ),
        pytest.param("# Front door\n# Edited 2026\n---\na: 1\n", id="header above ---"),
        pytest.param("days: [\n  mon,  # bins\n  tue\n]\n", id="in a list in brackets"),
        pytest.param("text:\n  # On the panel\n  Hello\n", id="between key and value"),
        pytest.param("- >-  # note\n  Hello\n- b\n", id="beside a block text sign"),
    ],
)
def test_keeps_values_and_comments_or_refuses_the_file(tmp_path, capsys, text):
    """ruamel.yaml damages these layouts; a later release may write them correctly."""
    path = tmp_path / "config.yaml"
    path.write_text(text)

    exit_code = format_yaml.main([str(path)])

    after = path.read_text()
    if exit_code == 0:
        assert yaml.safe_load(after) == yaml.safe_load(text)
        assert re.findall("#.*", after) == re.findall("#.*", text)
    else:
        assert exit_code == 1
        assert after == text
        assert f"Error formatting {path}" in capsys.readouterr().err


def test_symbolic_link_stays_and_its_target_is_formatted(tmp_path):
    target = tmp_path / "secrets.yaml"
    target.write_text("wifi:   home\n")
    link = tmp_path / "link.yaml"
    link.symlink_to(target)

    assert format_yaml.main([str(link)]) == 0
    assert link.is_symlink()
    assert target.read_text() == "wifi: home\n"


def test_dump_failure_preserves_original(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("root: value\n")
    before = path.read_text()

    class FailingYaml:
        preserve_quotes = False

        def indent(self, **_kwargs):
            pass

        def load(self, _text):
            return {"root": "value"}

        def dump(self, _data, _stream):
            raise OSError("disk full")

    monkeypatch.setattr(format_yaml, "YAML", FailingYaml)
    with pytest.raises(OSError, match="disk full"):
        format_yaml.main([str(path)])

    assert path.read_text() == before
    assert not any(p.name.startswith("tmp") for p in tmp_path.iterdir())


def test_replace_failure_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("root: value\n")
    before = path.read_text()

    def fail_replace(*args, **kwargs):
        raise OSError("rename failed")

    monkeypatch.setattr(common.os, "replace", fail_replace)

    with pytest.raises(OSError, match="rename failed"):
        format_yaml.main([str(path)])

    assert path.read_text() == before
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize("names", [[], ["a.yaml", "b.yaml"]])
def test_other_than_one_argument_returns_two(tmp_path, capsys, names):
    paths = [tmp_path / name for name in names]
    for path in paths:
        path.write_text("a:   1\n")

    assert format_yaml.main([str(path) for path in paths]) == 2
    captured = capsys.readouterr()
    assert "Usage:" in captured.err
    assert all(path.read_text() == "a:   1\n" for path in paths)


def test_missing_file_returns_one(tmp_path, capsys):
    missing_path = tmp_path / "nonexistent.yaml"
    assert format_yaml.main([str(missing_path)]) == 1
    captured = capsys.readouterr()
    assert "Error reading" in captured.err


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"root: [unclosed\n", "Error parsing"),
        (b"due: 2024-02-30\n", "Error parsing"),
        (b"name: Caf\xe9\n", "Error reading"),
        # ruamel.yaml raises IndexError when it writes this layout.
        (b"# note\n[{alias: A}]\n", "Error formatting"),
    ],
)
def test_bad_file_returns_one_with_clean_stderr(tmp_path, capsys, content, error):
    path = tmp_path / "bad.yaml"
    path.write_bytes(content)

    assert format_yaml.main([str(path)]) == 1
    captured = capsys.readouterr()
    assert f"{error} {path}" in captured.err
    assert path.read_bytes() == content
    assert list(tmp_path.iterdir()) == [path]
