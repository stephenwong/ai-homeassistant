"""Focused tests for the development API diagnostic guidance."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from tools._dev import api_diagnostic as diag


def test_get_config_returns_typed_runtime_shape():
    with patch(
        "tools._dev.api_diagnostic.get_ha_config",
        return_value=("https://ha.example.com", "secret", 9),
    ) as shared_config:
        assert diag.get_config() == {
            "ha_url": "https://ha.example.com",
            "token": "secret",
            "request_timeout": 9,
        }

    shared_config.assert_called_once_with(warning_stream=sys.stdout)


def test_get_config_keeps_timeout_warning_on_stdout(monkeypatch, capsys):
    monkeypatch.setenv("HA_REQUEST_TIMEOUT", "not-a-number")
    with patch("tools.common.load_env_file"):
        assert diag.get_config()["request_timeout"] == 10

    captured = capsys.readouterr()
    assert captured.out == (
        "WARN: HA_REQUEST_TIMEOUT must be an integer, got 'not-a-number'; using 10\n"
    )
    assert captured.err == ""


def test_request_centralizes_get_transport_contract():
    response = Mock()
    with patch(
        "tools._dev.api_diagnostic.requests.request", return_value=response
    ) as request:
        assert (
            diag._request(
                "http://ha.example.com:8123",
                "secret",
                "/api/states",
                request_timeout=7,
            )
            is response
        )

    request.assert_called_once_with(
        "GET",
        "http://ha.example.com:8123/api/states",
        headers={"Authorization": "Bearer secret"},
        timeout=7,
        auth=diag._keep_token,
    )


def test_request_centralizes_post_transport_contract():
    response = Mock()
    payload = {"entity_id": "light.test"}
    with patch(
        "tools._dev.api_diagnostic.requests.request", return_value=response
    ) as request:
        diag._request(
            "https://ha.example.com",
            "secret",
            "/api/service",
            method="POST",
            request_timeout=3,
            payload=payload,
        )

    request.assert_called_once_with(
        "POST",
        "https://ha.example.com/api/service",
        headers={
            "Authorization": "Bearer secret",
            "Content-Type": "application/json",
        },
        timeout=3,
        json=payload,
        auth=diag._keep_token,
    )


def test_request_normalizes_base_url_path_and_query():
    response = Mock()
    with patch(
        "tools._dev.api_diagnostic.requests.request", return_value=response
    ) as request:
        diag._request(
            "https://ha.example.com/ha/?stale=1#fragment",
            "secret",
            "/api/states",
        )

    assert request.call_args.args[1] == "https://ha.example.com/ha/api/states"


def test_request_propagates_transport_errors():
    with (
        patch(
            "tools._dev.api_diagnostic.requests.request",
            side_effect=requests.RequestException("offline"),
        ),
        pytest.raises(requests.RequestException, match="offline"),
    ):
        diag._request("http://ha.example.com", "secret", "/api/")


def test_request_with_failure_handling_preserves_output_and_sentinel(capsys):
    sentinel = object()

    with patch(
        "tools._dev.api_diagnostic._request",
        side_effect=requests.RequestException("offline"),
    ):
        assert (
            diag._request_with_failure_handling(
                "http://ha",
                "token",
                "/api/",
                request_timeout=1,
                error_prefix="   ❌",
                sentinel=sentinel,
            )
            is sentinel
        )

    captured = capsys.readouterr()
    assert captured.out == "   ❌ Exception: offline\n"
    assert captured.err == ""


def test_api_connection_handles_request_failure(capsys):
    with patch(
        "tools._dev.api_diagnostic._request",
        side_effect=requests.RequestException("offline"),
    ):
        assert diag.test_api_connection("http://ha", "token") is False

    captured = capsys.readouterr()
    assert captured.out == "🔗 Testing API Connection...\n   Exception: offline\n"
    assert captured.err == ""


def test_api_endpoints_handles_request_failure_and_continues(capsys):
    response = Mock(status_code=500, text="not found")
    with patch(
        "tools._dev.api_diagnostic._request",
        side_effect=[requests.RequestException("offline"), *([response] * 6)],
    ):
        assert diag.test_api_endpoints("http://ha", "token") == []

    captured = capsys.readouterr()
    assert "   ❌ Exception: offline\n" in captured.out
    assert "   Testing: /api/config/entity_registry/list (Entity Registry List)" in (
        captured.out
    )
    assert captured.err == ""


def test_entity_registry_read_handles_request_failure(capsys):
    with patch(
        "tools._dev.api_diagnostic._request",
        side_effect=requests.RequestException("offline"),
    ):
        assert diag.test_entity_registry_read("http://ha", "token") == []

    captured = capsys.readouterr()
    assert captured.out == (
        "\n📋 Testing Entity Registry Read Access...\n   ❌ Exception: offline\n"
    )
    assert captured.err == ""


def test_states_endpoint_handles_request_failure(capsys):
    with patch(
        "tools._dev.api_diagnostic._request",
        side_effect=requests.RequestException("offline"),
    ):
        assert diag.test_states_endpoint("http://ha", "token") is False

    captured = capsys.readouterr()
    assert captured.out == (
        "\n📊 Testing States Endpoint for Entity Info...\n   ❌ Exception: offline\n"
    )
    assert captured.err == ""


@pytest.mark.parametrize(
    ("ha_url", "websocket_url"),
    [
        (
            "http://homeassistant.local:8123",
            "ws://homeassistant.local:8123/api/websocket",
        ),
        ("https://ha.example.com", "wss://ha.example.com/api/websocket"),
        (
            "http://ha.example.com:8124",
            "ws://ha.example.com:8124/api/websocket",
        ),
        (
            "https://ha.example.com:8443/ha",
            "wss://ha.example.com:8443/ha/api/websocket",
        ),
    ],
)
def test_websocket_guidance_uses_configured_ha_url(ha_url, websocket_url, capsys):
    diag.show_websocket_info(ha_url)
    assert websocket_url in capsys.readouterr().out


def test_mutating_diagnostic_steps_are_read_only():
    with patch("tools._dev.api_diagnostic._request") as request:
        assert (
            diag.test_entity_rename("http://ha", "token", [{"entity_id": "light.x"}])
            is False
        )
        diag.test_service_call_method("http://ha", "token", [{"entity_id": "light.x"}])
    request.assert_not_called()


def test_main_returns_failure_when_connection_fails(monkeypatch):
    monkeypatch.setattr(
        "tools._dev.api_diagnostic.get_config",
        lambda: {"ha_url": "http://ha", "token": "token", "request_timeout": 1},
    )
    monkeypatch.setattr(
        "tools._dev.api_diagnostic.test_api_connection", lambda *_: False
    )
    assert diag.main() == 1


def test_main_rejects_broken_token_without_showing_it(monkeypatch, capsys):
    monkeypatch.setenv("HA_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("HA_TOKEN", "SEC\nRET")
    assert diag.main() == 1
    output = capsys.readouterr().out
    assert "SEC" not in output
    assert "RET" not in output
    assert "HA_TOKEN contains a line break" in output


def test_template_probe_uses_post():
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        if not url.endswith("/api/template"):
            return Mock(status_code=404, text="not found")
        response = Mock(status_code=200 if method == "POST" else 405, text="1")
        response.json.return_value = 1
        return response

    with patch("tools._dev.api_diagnostic.requests.request", side_effect=fake_request):
        assert diag.test_api_endpoints("http://ha", "token") == ["/api/template"]

    *others, (_, _, payload) = calls
    assert "template" in payload
    assert {method for method, _, _ in others} == {"GET"}


@pytest.mark.parametrize(
    ("arg", "exit_code", "stream"), [("--help", 0, "stdout"), ("--bogus", 2, "stderr")]
)
def test_script_reads_its_arguments(arg, exit_code, stream):
    root = str(Path(diag.__file__).parents[2])
    env = {**os.environ, "PYTHONPATH": root, "HA_URL": "http://127.0.0.1:9"}
    result = subprocess.run(
        [sys.executable, diag.__file__, arg],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == exit_code
    assert "usage:" in getattr(result, stream)
    assert "Testing connection to" not in result.stdout + result.stderr
