"""Tests for tools/search_backups.py - backup search utility."""

import os
import re
import signal
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from unittest.mock import patch

import pytest

from tests.helpers import copy_tools, make_backup_record, make_damaged_tar, make_tar
from tools.backup_common import BackupRecord
from tools.search_backups import (
    _search_file,
    is_likely_unsafe_regex,
    main,
    search_backup,
)


def _make_backup(tmp_path, files_dict, *, name="test.tar.gz") -> BackupRecord:
    """Create a backup and its standard metadata for main-flow tests."""
    tar_path = make_tar(tmp_path, files_dict, name=name)
    return make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))


def _run_main(monkeypatch, backups, *arguments):
    """Invoke search_backups.main with a controlled argv and backup list."""
    monkeypatch.setattr("sys.argv", ["search_backups", *arguments])
    with patch("tools.search_backups.get_backups", return_value=backups):
        return main()


class TestSearchBackup:
    def test_finds_pattern_in_yaml(self, tmp_path):
        backup = _make_backup(
            tmp_path,
            {"config/automations.yaml": "- alias: Test\n  entity_id: sensor.test\n"},
        )
        matches, _u = search_backup(backup, re.compile("sensor.test"))
        assert len(matches) == 1
        assert matches[0]["file"] == "config/automations.yaml"
        assert matches[0]["line_num"] == 2

    def test_yaml_only_filter(self, tmp_path):
        backup = _make_backup(
            tmp_path,
            {
                "config/test.yaml": "pattern_match\n",
                "config/test.sh": "pattern_match\n",
            },
        )
        matches, _u = search_backup(backup, re.compile("pattern_match"), yaml_only=True)
        assert len(matches) == 1
        assert matches[0]["file"] == "config/test.yaml"

    def test_handles_binary_file_with_all_flag(self, tmp_path):
        """Binary files do not mark archive unreadable when yaml_only=False."""
        tar_path = make_tar(
            tmp_path,
            {
                "data.bin": b"\xff\xfe binary byte\n",
                "notes.txt": b"matching pattern line\n",
            },
            name="binary.tar.gz",
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(
            backup, re.compile("pattern"), yaml_only=False
        )
        assert unreadable is False
        assert len(matches) == 1
        assert matches[0]["file"] == "notes.txt"

    # Zero-context searches

    def test_zero_context_accepted(self, tmp_path):
        """The default zero-context search does not crash."""
        backup = _make_backup(tmp_path, {"x.yaml": "line1\npattern\nline3\n"})
        matches, _u = search_backup(backup, re.compile("pattern"), context_lines=0)
        assert len(matches) >= 1

    def test_all_files_filter(self, tmp_path):
        backup = _make_backup(
            tmp_path,
            {
                "config/test.yaml": "pattern_match\n",
                "config/test.sh": "pattern_match\n",
            },
        )
        matches, _u = search_backup(
            backup, re.compile("pattern_match"), yaml_only=False
        )
        assert len(matches) == 2

    def test_context_lines(self, tmp_path):
        backup = _make_backup(
            tmp_path,
            {
                "config/test.yaml": "line1\nline2\nMATCH\nline4\nline5\n",
            },
        )
        matches, _u = search_backup(backup, re.compile("MATCH"), context_lines=1)
        assert len(matches) == 1
        assert matches[0]["context_before"] == ["line2"]
        assert matches[0]["context_after"] == ["line4"]

    def test_no_matches(self, tmp_path):
        backup = _make_backup(
            tmp_path,
            {"config/test.yaml": "nothing interesting here\n"},
        )
        matches, _u = search_backup(backup, re.compile("nonexistent_pattern"))
        assert matches == []

    def test_handles_corrupt_tar(self, tmp_path):
        bad_file = tmp_path / "bad.tar.gz"
        bad_file.write_text("not a tar")
        backup: BackupRecord = {
            "path": bad_file,
            "filename": bad_file.name,
            "timestamp": datetime(2026, 2, 1),
        }
        matches, unreadable = search_backup(backup, re.compile("test"))
        assert matches == []
        assert unreadable is True

    @pytest.mark.parametrize("damage", ["cut", "zeros"])
    def test_damaged_archive_keeps_matches_and_is_unreadable(self, tmp_path, damage):
        path = make_damaged_tar(tmp_path, damage)
        backup = make_backup_record(path, path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(backup, re.compile("needle"))
        assert unreadable is True
        assert 0 < len(matches) < 20

    @pytest.mark.parametrize("name", ["secrets.yaml", "zigbee2mqtt/secret.yaml"])
    def test_default_search_skips_secrets_files(self, tmp_path, name):
        backup = _make_backup(
            tmp_path,
            {
                "config/configuration.yaml": "password: !secret mqtt_password\n",
                f"config/{name}": "mqtt_password: example\n",
            },
        )
        pattern = re.compile("mqtt_password")
        matches, _u = search_backup(backup, pattern)
        assert [m["file"] for m in matches] == ["config/configuration.yaml"]
        matches, _u = search_backup(backup, pattern, yaml_only=False)
        assert len(matches) == 2

    def test_multiple_matches_in_file(self, tmp_path):
        backup = _make_backup(
            tmp_path,
            {"config/test.yaml": "match1\nno\nmatch2\n"},
        )
        matches, _u = search_backup(backup, re.compile("match"))
        assert len(matches) == 2

    def test_skips_non_file_members(self, tmp_path):
        """Directories in tar should be skipped."""
        tar_path = make_tar(
            tmp_path,
            {"config/": None, "config/test.yaml": "match_line\n"},
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, _u = search_backup(backup, re.compile("match"))
        assert len(matches) == 1

    def test_skips_binary_files(self, tmp_path):
        """Non-UTF8 files should be skipped without error."""
        tar_path = make_tar(
            tmp_path,
            {"config/binary.yaml": b"\xff\xfe\x00\x01match\n"},
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, _u = search_backup(backup, re.compile("match"))
        assert matches == []

    def test_decode_failure_keeps_partial_matches_and_marks_archive(self, tmp_path):
        """A decode failure does not discard matches from earlier lines."""
        tar_path = make_tar(
            tmp_path,
            {"config/binary.yaml": b"match\n\xff\n"},
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(backup, re.compile("match"))
        assert len(matches) == 1
        assert matches[0]["line"] == "match"
        assert unreadable is True


class TestRegexSafety:
    @pytest.mark.parametrize(
        ("pattern", "expected"),
        [("(a+)+b", True), ("sensor.temperature", False)],
        ids=["nested-quantifier", "normal-pattern"],
    )
    def test_regex_safety_classification(self, pattern, expected):
        assert is_likely_unsafe_regex(pattern) is expected


class TestSearchBackupsMainFlow:
    """Test the main() function flow with mocked backups."""

    def test_main_no_backups(self, tmp_path, capsys, monkeypatch):
        assert _run_main(monkeypatch, [], "pattern") == 1

    def test_main_with_matches(self, tmp_path, capsys, monkeypatch):
        backups: list[BackupRecord] = [
            _make_backup(tmp_path, {"config/test.yaml": "sensor.temperature\n"})
        ]
        assert _run_main(monkeypatch, backups, "sensor") == 0
        assert "MATCH" in capsys.readouterr().out

    def test_main_files_only(self, tmp_path, capsys, monkeypatch):
        backups = [_make_backup(tmp_path, {"config/test.yaml": "sensor.test\n"})]
        assert _run_main(monkeypatch, backups, "--files-only", "sensor") == 0
        assert "sensor.test" not in capsys.readouterr().out

    def test_main_with_context(self, tmp_path, capsys, monkeypatch):
        backups = [
            _make_backup(
                tmp_path,
                {"config/test.yaml": "before\nsensor.test\nafter\n"},
            )
        ]
        assert _run_main(monkeypatch, backups, "-C", "1", "sensor") == 0
        out = capsys.readouterr().out
        assert "before" in out
        assert "after" in out

    def test_main_no_matches(self, tmp_path, capsys, monkeypatch):
        backups = [_make_backup(tmp_path, {"config/test.yaml": "nothing here\n"})]
        assert _run_main(monkeypatch, backups, "nonexistent_pattern") == 0
        assert "Found in 0" in capsys.readouterr().err

    def test_main_all_files(self, tmp_path, capsys, monkeypatch):
        backups = [_make_backup(tmp_path, {"config/test.sh": "sensor_match\n"})]
        assert _run_main(monkeypatch, backups, "--all", "sensor_match") == 0
        assert "config/test.sh:1:sensor_match" in capsys.readouterr().out

    def test_main_invalid_regex(self, capsys, monkeypatch):
        monkeypatch.setattr("sys.argv", ["search_backups", "[invalid"])

        result = main()
        assert result == 1

    def test_main_empty_pattern(self, tmp_path, capsys, monkeypatch):
        backups = [_make_backup(tmp_path, {"config/test.yaml": "a: 1\n"})]
        with pytest.raises(SystemExit) as exc:
            _run_main(monkeypatch, backups, "")
        assert exc.value.code == 2
        assert capsys.readouterr().out == ""

    def test_main_unsafe_regex(self, capsys, monkeypatch):
        monkeypatch.setattr("sys.argv", ["search_backups", "(a+)+b"])

        result = main()
        assert result == 1
        captured = capsys.readouterr()
        assert "unsafe" in captured.err


class TestMemberNameNormalization:
    """Archive member names are normalized before they are reported."""

    def test_output_strips_dot_slash_prefix(self, tmp_path):
        """Member names starting with './' are displayed without that prefix."""
        tar_path = make_tar(tmp_path, {"./config/test.yaml": "sensor.test\n"})
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(backup, re.compile("sensor"))
        assert unreadable is False
        assert len(matches) == 1
        # match_entry["file"] should strip the "./" prefix
        assert matches[0]["file"] == "config/test.yaml"
        assert not matches[0]["file"].startswith("./")


class TestLazyTarIteration:
    """Tar members are scanned lazily and non-file members are skipped."""

    def test_lazy_tar_iteration_handles_large_archive(self, tmp_path):
        """Non-file members do not prevent lazy scanning of real files."""
        # Create a tar with a directory and symlink then a file
        tar_path = make_tar(
            tmp_path,
            {"subdir/": None, "config/test.yaml": "match_this\n"},
            symlinks={"link_to_file": "config/test.yaml"},
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(backup, re.compile("match_this"))
        assert unreadable is False
        assert len(matches) == 1
        assert matches[0]["file"] == "config/test.yaml"


class TestUnreadableBackups:
    """Unreadable backup archives are reported separately from no matches."""

    def test_main_reports_unreadable_count(self, tmp_path, monkeypatch, capsys):
        """Corrupt backups are reported as unreadable."""
        (tmp_path / "bad.tar.gz").write_text("not a real tar file")
        backups = [
            {
                "path": tmp_path / "bad.tar.gz",
                "filename": "bad.tar.gz",
                "timestamp": datetime(2026, 2, 1),
            }
        ]
        assert _run_main(monkeypatch, backups, "pattern") == 1
        _, err = capsys.readouterr()
        assert "unreadable" in err

    def test_main_reports_damaged_archive_next_to_good_one(
        self, tmp_path, monkeypatch, capsys
    ):
        bad = make_damaged_tar(tmp_path, "cut")
        backups = [
            _make_backup(tmp_path, {"config/test.yaml": "other text\n"}),
            make_backup_record(bad, bad.name, datetime(2026, 2, 2)),
        ]
        assert _run_main(monkeypatch, backups, "other text") == 1
        out, err = capsys.readouterr()
        assert "other text" in out
        assert "????  bad.tar.gz" in out
        assert "(1 unreadable)" in err


class TestMatchResultShape:
    """Internal context bookkeeping does not leak into match results."""

    def test_internal_key_does_not_leak(self, tmp_path):
        """Returned matches contain public context fields, not internal bookkeeping."""

        tar_path = make_tar(
            tmp_path,
            {"config/test.yaml": "line1\nsensor.test\nline3\n"},
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, _unreadable = search_backup(
            backup, re.compile("sensor"), context_lines=1
        )
        for m in matches:
            assert "_remaining_after" not in m
            assert "context_before" in m
            assert "context_after" in m


class TestSearchTypeContracts:
    def test_search_inputs_are_typed_as_text_patterns_and_binary_streams(self):
        from typing import IO, get_type_hints

        search_file_hints = get_type_hints(_search_file)
        search_backup_hints = get_type_hints(search_backup)
        assert search_file_hints["extracted"] == IO[bytes]
        assert search_file_hints["pattern"] == re.Pattern[str]
        assert search_backup_hints["pattern"] == re.Pattern[str]


class TestTarExtractionSafety:
    """Tar extraction does not escape its temporary directory or follow links."""

    def test_malicious_tar_member_name_does_not_escape(self, tmp_path, monkeypatch):
        """Traversal member names must not write outside the temporary directory."""
        tar_path = make_tar(
            tmp_path,
            {"../../../etc/passwd.yaml": "root:x:0:0\n"},
            name="evil.tar.gz",
        )

        def refuse(*_args, **_kwargs):
            raise AssertionError("archive member was written to disk")

        monkeypatch.setattr(tarfile.TarFile, "extract", refuse)
        monkeypatch.setattr(tarfile.TarFile, "extractall", refuse)
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(backup, re.compile("root"))
        assert unreadable is False
        assert len(matches) == 1

    def test_symlink_member_not_followed(self, tmp_path):
        """Symlink members are skipped rather than extracted or followed."""
        tar_path = make_tar(
            tmp_path,
            {"config/real.yaml": "actual_content\n"},
            symlinks={"bad_link.yaml": "config/real.yaml"},
        )
        backup = make_backup_record(tar_path, tar_path.name, datetime(2026, 2, 1))
        matches, unreadable = search_backup(backup, re.compile("actual_content"))
        assert unreadable is False
        assert len(matches) == 1
        assert matches[0]["file"] == "config/real.yaml"


class TestSearchChangelog:
    def test_finds_pattern_in_changelog(self, tmp_path):
        from tools.search_backups import search_changelog

        tar_path = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar_path.write_bytes(b"dummy")
        changelog_path = tmp_path / "ha_config_20260816_120000.changelog"
        changelog_path.write_text(
            "Date: 2026-08-16 12:00:00\n"
            "-  action: input_select.select_next\n"
            "+  action: select.select_option\n"
        )
        backup = make_backup_record(
            tar_path, tar_path.name, datetime(2026, 8, 16).astimezone()
        )
        matches, unreadable = search_changelog(backup, re.compile(r"select_option"))
        assert unreadable is False
        assert len(matches) == 1
        assert matches[0]["file"] == "ha_config_20260816_120000.changelog"
        assert matches[0]["line_num"] == 3
        assert "+  action: select.select_option" in matches[0]["line"]

    def test_missing_changelog_returns_empty_and_not_unreadable(self, tmp_path):
        from tools.search_backups import search_changelog

        tar_path = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar_path.write_bytes(b"dummy")
        backup = make_backup_record(
            tar_path, tar_path.name, datetime(2026, 8, 16).astimezone()
        )
        matches, unreadable = search_changelog(backup, re.compile(r"select_option"))
        assert unreadable is False
        assert matches == []

    def test_changelog_context_lines(self, tmp_path):
        from tools.search_backups import search_changelog

        tar_path = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar_path.write_bytes(b"dummy")
        changelog_path = tmp_path / "ha_config_20260816_120000.changelog"
        changelog_path.write_text("line1\nMATCH_LINE\nline3\n")
        backup = make_backup_record(
            tar_path, tar_path.name, datetime(2026, 8, 16).astimezone()
        )
        matches, _ = search_changelog(backup, re.compile("MATCH_LINE"), context_lines=1)
        assert len(matches) == 1
        assert matches[0]["context_before"] == ["line1"]
        assert matches[0]["context_after"] == ["line3"]


class TestSearchBackupsCLIOptions:
    def test_main_changelogs_flag(self, tmp_path, capsys, monkeypatch):
        tar_path = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar_path.write_bytes(b"dummy")
        changelog_path = tmp_path / "ha_config_20260816_120000.changelog"
        changelog_path.write_text("+  action: script.apply_kitchen_lighting_mode\n")
        backup = make_backup_record(
            tar_path, tar_path.name, datetime(2026, 8, 16).astimezone()
        )

        assert (
            _run_main(
                monkeypatch, [backup], "--changelogs", "apply_kitchen_lighting_mode"
            )
            == 0
        )
        captured = capsys.readouterr()
        assert "MATCH" in captured.out
        assert "apply_kitchen_lighting_mode" in captured.out

    def test_main_days_filter(self, tmp_path, capsys, monkeypatch):
        from datetime import timedelta

        now = datetime.now().astimezone()
        tar1 = tmp_path / "ha_config_20260818_120000.tar.gz"
        tar1.write_bytes(b"dummy")
        tar2 = tmp_path / "ha_config_20260801_120000.tar.gz"
        tar2.write_bytes(b"dummy")
        b1 = make_backup_record(tar1, tar1.name, now - timedelta(days=1))
        b2 = make_backup_record(tar2, tar2.name, now - timedelta(days=15))

        with patch(
            "tools.search_backups.search_backup", return_value=([], False)
        ) as mock_search:
            _run_main(monkeypatch, [b1, b2], "--days", "7", "dummy_pattern")
            assert mock_search.call_count == 1

    def test_main_limit_filter(self, tmp_path, capsys, monkeypatch):
        tar1 = tmp_path / "ha_config_20260818_120000.tar.gz"
        tar1.write_bytes(b"dummy")
        tar2 = tmp_path / "ha_config_20260817_120000.tar.gz"
        tar2.write_bytes(b"dummy")
        tar3 = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar3.write_bytes(b"dummy")
        b1 = make_backup_record(tar1, tar1.name, datetime(2026, 8, 18).astimezone())
        b2 = make_backup_record(tar2, tar2.name, datetime(2026, 8, 17).astimezone())
        b3 = make_backup_record(tar3, tar3.name, datetime(2026, 8, 16).astimezone())

        with patch(
            "tools.search_backups.search_backup", return_value=([], False)
        ) as mock_search:
            _run_main(monkeypatch, [b3, b2, b1], "--limit", "2", "dummy_pattern")
            searched = {c.args[0]["filename"] for c in mock_search.call_args_list}
            assert searched == {tar1.name, tar2.name}

    def test_main_empty_after_filter_returns_zero(self, tmp_path, capsys, monkeypatch):
        from datetime import timedelta

        tar1 = tmp_path / "ha_config_20260801_120000.tar.gz"
        tar1.write_bytes(b"dummy")
        b1 = make_backup_record(
            tar1,
            tar1.name,
            datetime.now().astimezone() - timedelta(days=2),
        )

        assert _run_main(monkeypatch, [b1], "--days", "1", "pattern") == 0
        captured = capsys.readouterr()
        assert "No matching backups found" in captured.err

    def test_changelog_oserror_marks_unreadable(self, tmp_path, monkeypatch):
        from tools.search_backups import search_changelog

        tar_path = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar_path.write_bytes(b"dummy")
        changelog_path = tmp_path / "ha_config_20260816_120000.changelog"
        changelog_path.write_text("data")
        backup = make_backup_record(
            tar_path, tar_path.name, datetime(2026, 8, 16).astimezone()
        )

        def mock_open(*args, **kwargs):
            raise OSError("permission denied")

        monkeypatch.setattr("pathlib.Path.open", mock_open)
        matches, unreadable = search_changelog(backup, re.compile(r"pattern"))
        assert unreadable is True
        assert matches == []

    def test_changelog_with_invalid_utf8(self, tmp_path, capsys, monkeypatch):
        from tools.search_backups import search_changelog

        backups = []
        for day, text in ((16, b"+  Caf\xe9\n"), (17, b"+  mode: restart\n")):
            tar_path = tmp_path / f"ha_config_202608{day}_120000.tar.gz"
            tar_path.write_bytes(b"dummy")
            tar_path.with_name(f"ha_config_202608{day}_120000.changelog").write_bytes(
                text
            )
            backups.append(
                make_backup_record(tar_path, tar_path.name, datetime(2026, 8, day))
            )

        assert search_changelog(backups[0], re.compile("restart")) == ([], True)
        assert _run_main(monkeypatch, backups, "--changelogs", "restart") == 1
        assert "mode: restart" in capsys.readouterr().out

    def test_missing_changelogs_are_reported(self, tmp_path, capsys, monkeypatch):
        backups = []
        for day in (16, 17):
            tar_path = tmp_path / f"ha_config_202608{day}_120000.tar.gz"
            tar_path.write_bytes(b"dummy")
            backups.append(
                make_backup_record(tar_path, tar_path.name, datetime(2026, 8, day))
            )
        (tmp_path / "ha_config_20260816_120000.changelog").write_text("text\n")

        assert _run_main(monkeypatch, backups, "--changelogs", "needle") == 0
        warning = "1 of 2 backups have no changelog and were not searched"
        assert warning in capsys.readouterr().err

        (tmp_path / "ha_config_20260817_120000.changelog").write_text("text\n")
        assert _run_main(monkeypatch, backups, "--changelogs", "needle") == 0
        assert "have no changelog" not in capsys.readouterr().err

    def test_main_changelogs_with_files_only(self, tmp_path, capsys, monkeypatch):
        tar_path = tmp_path / "ha_config_20260816_120000.tar.gz"
        tar_path.write_bytes(b"dummy")
        changelog_path = tmp_path / "ha_config_20260816_120000.changelog"
        changelog_path.write_text("+  test_match_pattern\n")
        backup = make_backup_record(
            tar_path, tar_path.name, datetime(2026, 8, 16).astimezone()
        )

        assert (
            _run_main(
                monkeypatch,
                [backup],
                "--changelogs",
                "--files-only",
                "test_match_pattern",
            )
            == 0
        )
        captured = capsys.readouterr()
        assert "MATCH  ha_config_20260816_120000.tar.gz" in captured.out
        assert "+  test_match_pattern" not in captured.out


def test_ctrl_c_ends_a_slow_match(tmp_path):
    make_tar(
        tmp_path,
        {"config/a.yaml": f"entity_id: sensor.{'home_basement_motion_' * 5}\n"},
        name="ha_config_20261220_120000.tar.gz",
    )
    copy_tools(tmp_path)
    process = subprocess.Popen(
        [sys.executable, "tools/search_backups.py", r"([a-z_]+\.?){2,}!"],
        cwd=tmp_path,
        env={**os.environ, "BACKUP_DIR": str(tmp_path), "PYTHONPATH": str(tmp_path)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(1)
        assert process.poll() is None
        process.send_signal(signal.SIGINT)
        assert process.wait(timeout=2) == -signal.SIGINT
    finally:
        process.kill()
        process.wait()


# One line stays in the buffer until the end of the program, 5000 do not fit in it.
@pytest.mark.parametrize("lines", [1, 5000])
def test_reader_that_stops_early_gets_no_error(tmp_path, lines):
    """Run the real program, because the pipe belongs to the process."""
    make_tar(
        tmp_path,
        {"automations.yaml": "- alias: a long enough synthetic alias\n" * lines},
        name="ha_config_20260201_000000.tar.gz",
    )
    process = subprocess.Popen(
        [sys.executable, str(copy_tools(tmp_path) / "search_backups.py"), "alias"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": str(tmp_path), "BACKUP_DIR": str(tmp_path)},
    )
    process.stdout.close()
    err = process.stderr.read()
    process.stderr.close()
    assert process.wait(timeout=60) == 1
    assert err.startswith(b"Searching 1 backups")
    assert b"BrokenPipeError" not in err


def test_script_reads_dotenv_and_writes_utf8(tmp_path):
    tools = copy_tools(tmp_path)
    (tmp_path / ".env").write_text("BACKUP_DIR=snapshots\n")
    (tmp_path / "snapshots").mkdir()
    make_tar(
        tmp_path / "snapshots",
        {"config/a.yaml": "unit: \u03bcg/m\u00b3\n"},
        name="ha_config_20260201_120000.tar.gz",
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(tmp_path),
        "HA_URL": "http://127.0.0.1:9",
        "HA_TOKEN": "dummy",
        "PYTHONIOENCODING": "cp1252",
    }
    env.pop("BACKUP_DIR", None)
    result = subprocess.run(
        [sys.executable, str(tools / "search_backups.py"), "unit"],
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "unit: \u03bcg/m\u00b3" in result.stdout.decode("utf-8")
