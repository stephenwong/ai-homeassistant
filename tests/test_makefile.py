"""Run the Makefile in a temporary folder, with stand-ins instead of a server."""

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tools.common import load_env_file

REPO = Path(__file__).parent.parent
ADDON = "server/addon_configs/ccab4aaf_frigate-fa-beta"

pytestmark = pytest.mark.skipif(
    not (shutil.which("make") and shutil.which("rsync")),
    reason="make or rsync not installed",
)


def _stand_in(project, name, script):
    path = project / "bin" / name
    path.write_text(f"#!/bin/bash\n{script}\n")
    path.chmod(0o755)


@pytest.fixture
def project(tmp_path):
    """A project whose server, stub-host, is the folder server/."""
    for name in ("Makefile", ".rsync-excludes-pull", ".rsync-excludes-push"):
        shutil.copy(REPO / name, tmp_path)
    for folder in ("bin", "config", "frigate", "server/config", ADDON):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / ".env").write_text("HA_HOST=stub-host\n")
    # A copy whose arguments contain $RSYNC_FAILS_FOR fails like a lost connection.
    _stand_in(
        tmp_path,
        "rsync",
        'case "$*" in *"${RSYNC_FAILS_FOR:-nothing}"*) exit 255 ;; esac\n'
        f'exec {shutil.which("rsync")} "${{@/#stub-host:/server/}}"',
    )
    # Prints its arguments. Only the YAML formatter really runs.
    _stand_in(
        tmp_path,
        "uv",
        "printf '<%s>' \"$@\"; echo\n"
        'case "$*" in *format_yaml.py*) shift 2; '
        f'exec "{sys.executable}" "$@" ;; esac',
    )
    return tmp_path


def _make(project, *args, **env):
    """Run make without the variables of the shell, such as a real HA_HOST."""
    return subprocess.run(
        ["make", "--no-print-directory", f"TOOLS_PATH={REPO}/tools", *args],
        cwd=project,
        env={
            "PATH": f"{project}/bin:{os.environ['PATH']}",
            "PYTHONPATH": str(REPO),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        start_new_session=True,
        # A shell script starts its background jobs with Ctrl+C ignored.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )


@pytest.mark.parametrize(
    "text",
    [
        'HA_HOST="house" # main\n',
        "export HA_HOST=house # main\n",
        "HA_HOST=old\nHA_HOST=house\n",
        "\ufeffHA_HOST=house\n",
    ],
)
def test_make_and_python_read_env_file_alike(project, monkeypatch, text):
    (project / ".env").write_text(text)
    monkeypatch.setenv("HA_HOST", "")
    monkeypatch.delenv("HA_HOST")
    load_env_file(project / ".env")
    assert os.environ["HA_HOST"] == "house"
    assert '"house:/config/"' in _make(project, "-n", "pull").stdout


def test_empty_last_line_without_newline_replaces_an_earlier_value(project):
    (project / ".env").write_text("HA_HOST=old\nHA_HOST=")
    assert "HA_HOST not configured" in _make(project, "check-env").stdout


def test_shell_value_wins_over_env_file(project):
    (project / ".env").write_text("HA_HOST=stub-host\nLOCAL_CONFIG_PATH=config/\n")
    output = _make(project, "-n", "pull", LOCAL_CONFIG_PATH="/tmp/look/").stdout
    assert '"stub-host:/config/" "/tmp/look/"\n' in output


@pytest.mark.parametrize(
    ("value", "folder"), [("ha-config", "ha-config/"), ("", "config/")]
)
def test_push_checks_the_folder_that_it_uploads(project, value, folder):
    output = _make(project, "-n", "push", f"LOCAL_CONFIG_PATH={value}").stdout
    assert f'ha_cli.py" validate --config "{folder}"\n' in output
    assert f' "{folder}" "stub-host:/config/"\n' in output


@pytest.mark.parametrize("quote", ['"', "'", ""])
def test_paths_in_env_file_may_contain_a_space(project, quote):
    paths = {
        "HA_REMOTE_PATH": "/ha config/",
        "LOCAL_CONFIG_PATH": "my config/",
        "FRIGATE_REMOTE_PATH": "/my addon/",
        "FRIGATE_LOCAL_PATH": "my frigate/",
        "BACKUP_DIR": "my backups",
    }
    for folder in ("ha config/.storage", "my addon"):
        (project / "server" / folder).mkdir(parents=True)
    for folder in ("my", "my config", "my frigate"):
        (project / folder).mkdir()
    lines = [f"{name}={quote}{path}{quote}\n" for name, path in paths.items()]
    (project / ".env").write_text("HA_HOST=stub-host\n" + "".join(lines))
    # The shell must not split "my config/" into my and this other folder.
    (project / "config/a.yaml").write_text("other: 1\n")
    local = project / "my config/a.yaml"
    server = project / "server/ha config/a.yaml"
    local.write_text("mine:\n    b: 1\n")
    frigate = project / "my frigate/config.yml"
    frigate.write_text("cameras: {}\n")

    assert _make(project, "format-yaml").returncode == 0
    result = _make(project, "push")
    assert result.returncode == 0
    assert "<tools.check_frigate_config><my frigate/config.yml>\n" in result.stdout
    assert server.read_text() == "mine:\n  b: 1\n"
    server_frigate = project / "server/my addon/config.yml"
    assert server_frigate.read_text() == "cameras: {}\n"

    server_frigate.write_text("zones: saved in the web UI\n")
    os.utime(frigate, (1, 1))
    assert "on the server is newer" in _make(project, "push").stderr

    server.write_text("server: 1\n")
    frigate.unlink()
    assert _make(project, "pull").returncode == 0
    assert _make(project, "pull-storage").returncode == 0
    assert local.read_text() == "server: 1\n"
    assert (project / "my config/.storage").is_dir()
    assert frigate.exists()
    assert (project / "config/a.yaml").read_text() == "other: 1\n"

    assert _make(project, "backup").returncode == 0
    assert list((project / "my backups").glob("*.tar.gz"))


@pytest.mark.parametrize("target", ["validate", "reload", "format-yaml", "backup"])
def test_tools_path_may_contain_a_space(project, target):
    (project / "config/a.yaml").write_text("a: 1\n")
    (project / "my tools").symlink_to(REPO / "tools")
    result = _make(project, target, "TOOLS_PATH=my tools")
    assert result.returncode == 0
    assert "<my tools/" in result.stdout


def test_home_folder_in_paths_is_expanded(project):
    home = project / "home"
    (home / "ha").mkdir(parents=True)
    (home / "ha/a.yaml").write_text("a: 1\n")
    (project / ".env").write_text(
        "HA_HOST=stub-host\nLOCAL_CONFIG_PATH=~/ha\n"
        "FRIGATE_LOCAL_PATH=~/frigate/\nBACKUP_DIR=~/backups\n"
    )
    (project / ADDON / "config.yml").write_text("cameras: {}\n")
    result = _make(project, "push", HOME=str(home))
    assert f"<validate><--config><{home}/ha/>" in result.stdout
    assert (project / "server/config/a.yaml").exists()
    assert _make(project, "pull", HOME=str(home)).returncode == 0
    assert (home / "frigate/config.yml").exists()
    assert _make(project, "backup", HOME=str(home)).returncode == 0
    assert list((home / "backups").glob("*.tar.gz"))
    assert not (project / "~").exists()
    # The Python tools read BACKUP_DIR from the environment.
    _stand_in(project, "uv", 'echo "$BACKUP_DIR"')
    result = _make(project, "changelog-all", "BACKUP_DIR=~/other", HOME=str(home))
    assert result.stdout == f"{home}/other\n"


@pytest.mark.parametrize(
    "target", ["status", "validate-yaml", "validate-references", "validate-ha"]
)
def test_single_checks_use_the_configured_folder(project, target):
    output = _make(project, target, "LOCAL_CONFIG_PATH=my config").stdout
    assert output.endswith("<my config/>\n")


def test_clean_removes_the_cache_in_the_configured_folder(project):
    cache = project / "my config/.cache/validators"
    cache.mkdir(parents=True)
    _make(project, "clean", "LOCAL_CONFIG_PATH=my config")
    assert not cache.exists()


def test_push_checks_frigate_config_before_the_first_upload(project):
    output = _make(project, "-n", "push").stdout
    assert output.index("check_frigate_config") < output.index("rsync -avz --delete")


def test_push_without_a_frigate_config_does_not_check_it(project):
    result = _make(project, "push")
    assert result.returncode == 0
    assert "check_frigate_config" not in result.stdout


def test_push_fails_when_the_frigate_copy_fails(project):
    (project / "frigate/config.yml").write_text("cameras: {}\n")
    result = _make(project, "push", RSYNC_FAILS_FOR="/addon_configs/")
    assert result.returncode != 0
    assert "pushed successfully" not in result.stdout
    assert _make(project, "push").returncode == 0


def test_push_keeps_a_newer_frigate_config_on_the_server(project):
    server = project / ADDON / "config.yml"
    local = project / "frigate/config.yml"
    local.write_text("zones: old\n")
    server.write_text("zones: saved in the web UI\n")
    os.utime(local, (1, 1))
    result = _make(project, "push")
    assert result.returncode != 0
    assert "on the server is newer" in result.stderr
    assert server.read_text() == "zones: saved in the web UI\n"

    os.utime(server, (0, 0))
    assert _make(project, "push").returncode == 0
    assert server.read_text() == "zones: old\n"
    os.utime(server)  # saved again without a change
    local.chmod(0o600)
    assert _make(project, "push").returncode == 0


def test_pull_skips_frigate_only_when_its_path_is_empty(project):
    result = _make(project, "pull", "FRIGATE_REMOTE_PATH=")
    assert result.returncode == 0
    assert "<validate>" in result.stdout
    assert _make(project, "pull", "FRIGATE_REMOTE_PATH=/wrong/").returncode != 0


def test_push_ignores_a_leftover_frigate_config_when_its_path_is_empty(project):
    (project / "frigate/config.yml").write_text("cameras: {}\n")
    # Without a folder, "stub-host:config.yml" is a file in the login folder.
    other = project / "server/config.yml"
    other.write_text("not from Frigate\n")
    result = _make(project, "push", "FRIGATE_REMOTE_PATH=")
    assert result.returncode == 0
    assert "check_frigate_config" not in result.stdout
    assert other.read_text() == "not from Frigate\n"


def test_pull_removes_only_the_local_copy_of_the_frigate_config(project):
    (project / ADDON / "config.yml").write_text("cameras: {}\n")
    copies = [
        project / side / "frigate_config.yml" for side in ("config", "server/config")
    ]
    for copy in copies:
        copy.write_text("cameras: [\n")
    assert _make(project, "pull", RSYNC_FAILS_FOR="/config/").returncode != 0
    assert [copy.exists() for copy in copies] == [True, True]
    assert _make(project, "pull").returncode == 0
    assert [copy.exists() for copy in copies] == [False, True]


def test_pull_storage_leaves_login_files_on_the_server(project):
    storage = project / "server/config/.storage"
    storage.mkdir()
    for name in ("auth", "core.entity_registry"):
        (storage / name).write_text("{}")
    _make(project, "pull-storage")
    pulled = [path.name for path in (project / "config/.storage").iterdir()]
    assert pulled == ["core.entity_registry"]


def test_interrupted_backup_leaves_no_archive(project):
    _stand_in(project, "tar", 'echo cut off > "$2"; kill -INT 0')
    _make(project, "backup")
    names = [path.name for path in (project / "backups").iterdir()]
    assert names
    assert not any(name.endswith(".tar.gz") for name in names)


@pytest.mark.parametrize("target", ["backup-search", "changelog-search"])
def test_search_pattern_keeps_its_quotes(project, target):
    output = _make(project, target, 'PATTERN=to: "on"').stdout
    assert output.endswith('<to: "on">\n')


def test_changelog_is_forced_only_with_force(project):
    args = ["changelog", "BACKUP=a.tar.gz"]
    assert "--force" not in _make(project, *args).stdout
    assert "<--force><a.tar.gz>\n" in _make(project, *args, "FORCE=1").stdout


def test_format_yaml_handles_a_space_and_reports_errors(project):
    path = project / "config/living room.yaml"
    path.write_text("a:\n    b: 1\n")
    assert _make(project, "format-yaml").returncode == 0
    assert path.read_text() == "a:\n  b: 1\n"
    path.write_text("a: [\n")
    assert _make(project, "format-yaml").returncode != 0


@pytest.mark.parametrize("files", [[], ["FILES=config/a.yaml config/b.yaml"]])
def test_format_yaml_goes_on_after_a_bad_file(project, files):
    for name in ("a", "b"):
        (project / f"config/{name}.yaml").write_text("a: [\n")
    result = _make(project, "format-yaml", *files)
    assert result.returncode != 0
    assert result.stdout.count("Formatting: ") == 2


@pytest.mark.parametrize("files", [[], ["FILES=config/a.yaml config/b.yaml"]])
def test_ctrl_c_stops_format_yaml_where_sh_is_bash(project, files):
    for name in ("a", "b"):
        (project / f"config/{name}.yaml").write_text("a: 1\n")
    (project / "bin/sh").symlink_to("/bin/bash")
    # Like "uv run", this exits normally with 130 after Ctrl+C.
    _stand_in(project, "uv", "trap 'exit 130' INT; kill -INT 0")
    result = _make(project, "format-yaml", "SHELL=/bin/bash", *files)
    assert result.stdout.count("Formatting: ") == 1


@pytest.mark.parametrize(
    "setting",
    [
        "HA_REMOTE_PATH=/config",
        "HA_REMOTE_PATH=/",
        "HA_REMOTE_PATH=",
        "FRIGATE_LOCAL_PATH=frigate",
        "FRIGATE_LOCAL_PATH=",
        "FRIGATE_REMOTE_PATH=/addon_configs/frigate",
    ],
)
def test_folder_setting_without_final_slash_is_refused(project, setting):
    result = _make(project, "check-env", setting)
    assert result.returncode != 0
    assert setting in result.stdout


@pytest.mark.parametrize(
    "setting",
    [
        "HA_REMOTE_PATH=/homeassistant/",
        "FRIGATE_REMOTE_PATH=",
        "LOCAL_CONFIG_PATH=config",
    ],
)
def test_valid_folder_setting_is_accepted(project, setting):
    assert _make(project, "check-env", setting).returncode == 0


def test_backup_is_private_while_tar_writes_it(project):
    _stand_in(
        project,
        "tar",
        f'{shutil.which("tar")} "$@"\n[ "$1" = -czf ] && ls -l "$2" >> modes; exit 0',
    )
    old = os.umask(0o022)
    try:
        assert _make(project, "backup").returncode == 0
    finally:
        os.umask(old)
    assert (project / "modes").read_text().startswith("-rw-------")
