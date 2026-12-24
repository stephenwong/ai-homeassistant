"""Tests for the Frigate YAML check that runs with ``make validate``."""

import pytest

from tools import check_frigate_config

GOOD = "cameras:\n  driveway:\n    path: rtsp://user:SECRETPW@cam/1\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cameras:\n  driveway:\n    zones: [a\n  porch: {}\n", "ParserError"),
        (GOOD + "  driveway:\n    enabled: false\n", ":4: DuplicateKeyError"),
        ("", "expected a mapping"),
        ("- a\n- b\n", "expected a mapping"),
    ],
)
def test_unreadable_config_is_refused_without_quoting_values(
    tmp_path, capsys, text, expected
):
    path = tmp_path / "config.yml"
    path.write_text(text)
    assert check_frigate_config.main([str(path)]) == 1
    err = capsys.readouterr().err
    assert expected in err
    assert "SECRETPW" not in err


def test_readable_config_passes(tmp_path, capsys):
    path = tmp_path / "config.yml"
    path.write_text(GOOD)
    assert check_frigate_config.main([str(path)]) == 0
    assert capsys.readouterr().err == ""
