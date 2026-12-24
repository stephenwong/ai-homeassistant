import os
from unittest.mock import patch

import pytest

_ENVIRON_BEFORE = pytest.StashKey[dict[str, str]]()


def _environ_snapshot():
    # pytest itself changes PYTEST_CURRENT_TEST during every test.
    return {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item):
    item.stash[_ENVIRON_BEFORE] = _environ_snapshot()
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item):
    """Report an error for a test that leaves os.environ changed."""
    result = yield
    before, after = item.stash[_ENVIRON_BEFORE], _environ_snapshot()
    changed = sorted(
        k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
    )
    # Names only: the values may hold the real token.
    assert not changed, f"the test left these variables changed: {changed}"
    return result


@pytest.fixture
def config_dir(tmp_path):
    return tmp_path


@pytest.fixture
def backup_dir(tmp_path, monkeypatch):
    bdir = tmp_path / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("tools.backup_common.BACKUP_DIR", bdir)
    return bdir


@pytest.fixture(autouse=True)
def _restore_environ():
    with patch.dict(os.environ):
        yield


# Every automatic fixture here that uses monkeypatch must list _restore_environ
# first, so that the environment is copied before monkeypatch and restored after it.
@pytest.fixture(autouse=True)
def _stub_load_env_file(_restore_environ, monkeypatch, tmp_path):
    """Keep .env, exported settings and the real config folder out of the tests."""
    monkeypatch.setattr("tools.common.load_env_file", lambda: None)
    monkeypatch.setattr("tools.validators.stale_sensors.load_env_file", lambda: None)
    for name in ("HA_URL", "HA_TOKEN", "HA_CLI_MAX_CHARS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("PYTHON_COLORS", "0")
    monkeypatch.chdir(tmp_path)
