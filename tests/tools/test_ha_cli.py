"""Tests for tools/ha_cli.py — top-level CLI dispatcher."""

import os
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from tests.helpers import copy_tools, mock_json_client
from tools.common import load_env_file
from tools.ha_cli import _COMMAND_MODULES, build_parser, main
from tools.validators.ha_official import HAOfficialValidator


class TestBuildParser:
    def test_command_registry_preserves_registration_order(self):
        assert [module.__name__.rsplit(".", 1)[-1] for module in _COMMAND_MODULES] == [
            "validate",
            "reload",
            "curl",
            "edit",
            "stale_sensors",
            "trace",
        ]
        parser = build_parser()
        subparser_action = parser._subparsers._group_actions[0]
        assert list(subparser_action.choices) == [
            "validate",
            "reload",
            "curl",
            "edit",
            "stale-sensors",
            "trace",
        ]

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            (["validate"], {"command": "validate"}),
            (["reload"], {"command": "reload"}),
            (["stale-sensors"], {"command": "stale-sensors"}),
            (["curl", "/api/"], {"command": "curl", "endpoint": "/api/"}),
            (["edit", "automations"], {"command": "edit", "file": "automations"}),
            (["trace"], {"command": "trace"}),
        ],
    )
    def test_registered_subcommand(self, argv, expected):
        parser = build_parser()
        args = parser.parse_args(argv)
        for field, value in expected.items():
            assert getattr(args, field) == value
        assert callable(args.func)

    def test_entities_removed(self):
        """entities subcommand was removed — verify argparse rejects it."""
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["entities"])

    def test_validate_accepts_config_flag(self):
        parser = build_parser()
        args = parser.parse_args(["validate", "--config", "/tmp/config"])
        assert args.config == "/tmp/config"

    def test_validate_accepts_config_short_flag(self):
        parser = build_parser()
        args = parser.parse_args(["validate", "-c", "/tmp/config"])
        assert args.config == "/tmp/config"

    def test_validate_accepts_quiet_flag(self):
        parser = build_parser()
        args = parser.parse_args(["validate", "--quiet"])
        assert args.quiet is True

    def test_validate_quiet_defaults_false(self):
        parser = build_parser()
        args = parser.parse_args(["validate"])
        assert args.quiet is False

    def test_parser_requires_subcommand(self, capsys):
        with pytest.raises(SystemExit) as exc:
            build_parser().parse_args([])
        # argparse exits with code 2 when a required subparser is missing
        assert exc.value.code == 2


class TestMain:
    @pytest.mark.parametrize(
        ("argv", "patch_target"),
        [
            (["validate", "--quiet"], "tools.commands.validate.run"),
            (["stale-sensors"], "tools.commands.stale_sensors.run"),
            (["reload"], "tools.commands.reload.run"),
        ],
    )
    def test_dispatches_to_command(self, argv, patch_target):
        """main() should call the subcommand's run() function."""
        with patch(patch_target, return_value=0) as mock_run:
            result = main(argv)
        assert result == 0
        mock_run.assert_called_once()

    def test_returns_command_exit_code_on_success(self):
        with patch("tools.commands.validate.run", return_value=0):
            assert main(["validate"]) == 0

    def test_returns_command_exit_code_on_failure(self):
        with patch("tools.commands.validate.run", return_value=1):
            assert main(["validate"]) == 1

    def test_keyboard_interrupt_returns_130(self):
        def _interrupt(_args):
            raise KeyboardInterrupt

        with patch("tools.commands.validate.run", side_effect=_interrupt):
            assert main(["validate"]) == 130

    def test_no_func_returns_2(self):
        """If somehow no func is set, main returns 2 (misconfiguration)."""
        # Build a parser that doesn't set_defaults(func=...)
        with patch("tools.ha_cli.build_parser") as mock_parser_factory:
            parser = MagicMock()
            args = MagicMock(spec=[])
            # args has no `func` attribute
            parser.parse_args.return_value = args
            mock_parser_factory.return_value = parser
            result = main(["validate"])
        assert result == 2


class TestStandardOutput:
    """Run the real program, because the encoding and the pipe belong to the process."""

    def _popen(self, config_dir, **env):
        return subprocess.Popen(
            [
                sys.executable,
                str(copy_tools(config_dir) / "ha_cli.py"),
                "edit",
                "automations",
                "-c",
                str(config_dir),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(config_dir), **env},
        )

    def test_output_is_utf8_whatever_the_system_encoding(self, tmp_path):
        alias = "PM2.5 above 35 \u03bcg"
        (tmp_path / "automations.yaml").write_text(
            f'- id: "1"\n  alias: "{alias}"\n', encoding="utf-8"
        )
        process = self._popen(tmp_path, PYTHONIOENCODING="cp1252")
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err
        assert out.decode("utf-8").strip() == alias

    # One alias stays in the buffer until the end of the program, 3000 do not fit in it.
    @pytest.mark.parametrize("count", [1, 3000])
    def test_reader_that_stops_early_gets_no_error(self, tmp_path, count):
        (tmp_path / "automations.yaml").write_text(
            "".join(
                f'- id: "{i}"\n  alias: Automation {i:04d} {"x" * 60}\n'
                for i in range(count)
            ),
            encoding="utf-8",
        )
        process = self._popen(tmp_path)
        process.stdout.close()
        err = process.stderr.read()
        process.stderr.close()
        assert process.wait(timeout=60) == 1
        assert err == b""

    def test_missing_stdout_is_not_an_error(self):
        with (
            patch("tools.commands.reload.run", return_value=0),
            patch("sys.stdout", None),
        ):
            assert main(["reload"]) == 0


class TestEnvFileIsLoadedFirst:
    """Timeouts that are set only in .env must reach the command."""

    @pytest.fixture(autouse=True)
    def _timeouts_only_in_env_file(self, monkeypatch):
        values = {"HA_RELOAD_TIMEOUT": "77", "HA_VALIDATION_TIMEOUT": "60"}

        def load_env_file():
            for name, value in values.items():
                monkeypatch.setenv(name, value)

        for name in values:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr("tools.common.load_env_file", load_env_file)

    def test_reload_timeout(self, monkeypatch):
        client = mock_json_client()
        monkeypatch.setattr("tools.reload_config.HAClient.from_env", lambda: client)
        monkeypatch.setattr(
            "tools.reload_config.detect_changed_services",
            lambda **_: {"automation/reload"},
        )
        main(["reload"])
        assert client.timeout == 77

    def test_validation_timeout(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr(
            HAOfficialValidator,
            "run_ha_check_config",
            lambda self: seen.append(self.validation_timeout),
        )
        monkeypatch.setattr(
            "tools.commands.validate._VALIDATORS", [(HAOfficialValidator, "official")]
        )
        (tmp_path / "configuration.yaml").touch()
        main(["validate", "--config", str(tmp_path)])
        assert seen == [60]


@pytest.mark.parametrize("kind", ["folder", "utf-16"])
def test_unreadable_env_file_does_not_stop_an_offline_command(
    kind, monkeypatch, tmp_path, capsys
):
    env_file = tmp_path / ".env"
    if kind == "folder":
        env_file.mkdir()
    else:
        env_file.write_text("HA_TOKEN=x\n", encoding=kind)
    monkeypatch.setattr("tools.common.load_env_file", lambda: load_env_file(env_file))
    (tmp_path / "automations.yaml").write_text("- alias: Hall light\n")

    assert main(["edit", "automations", "--config", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    assert captured.out == "Hall light\n"
    assert "WARN: could not read .env" in captured.err
