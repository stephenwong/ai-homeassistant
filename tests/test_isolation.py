"""The test suite must not contact the Home Assistant server of the developer."""

import http.server
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTEST = [sys.executable, "-m", "pytest", "-q", "--no-cov", "-p", "no:cacheprovider"]


def test_exported_server_settings_are_not_used():
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_error(404)

        do_POST = do_GET

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "HA_URL": f"http://127.0.0.1:{server.server_port}",
        "HA_TOKEN": "exported-token",
        # The stale sensor check sends no request at all when CI is set.
        "CI": "",
    }
    command = [*PYTEST, "-c", str(ROOT / "pyproject.toml")]
    command += [str(ROOT / "tests/tools/commands/test_validate.py")]
    try:
        result = subprocess.run(
            command, env=env, capture_output=True, text=True, check=False
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode == 0, result.stdout
    assert requests == []


def test_started_programs_do_not_read_the_real_dotenv(tmp_path):
    """The stub in conftest.py does not reach a program that a test starts."""
    for name in ("tests", "tools"):
        shutil.copytree(ROOT / name, tmp_path / name)
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    (tmp_path / ".env").mkdir()  # a program that reads it reports an error
    names = ("ha_cli", "prune_backups", "search_backups")
    command = [*PYTEST, "-k", "utf8 or stops_early or ctrl_c"]
    command += [f"tests/tools/test_{name}.py" for name in names]
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    result = subprocess.run(
        command, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout
