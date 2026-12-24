"""Tests for entity resolution in tools/commands/trace.py."""

import pytest

from tests.helpers import make_response
from tests.tools.trace_support import (
    _make_ws_command_side_effect,
    _mock_trace_entry,
    make_args,
)
from tools.commands.trace import run


class TestEntityResolution:
    """Entity_id → item_id resolution (the main bug)."""

    def test_slug_differs_from_item_id_resolves_via_state_attributes(
        self, mock_clients, capsys
    ):
        """entity_id slug != item_id → resolves via state ``attributes.id``."""
        mock_hac, mock_ws = mock_clients

        # State API returns an ``id`` that differs from the slug.
        mock_hac._session.get.return_value = make_response(
            {
                "entity_id": "automation.foo_bar",
                "state": "on",
                "attributes": {"id": "baz_qux", "friendly_name": "Foo & Bar"},
            }
        )
        mock_ws.command.side_effect = _make_ws_command_side_effect(
            traces=[_mock_trace_entry(item_id="baz_qux")],
        )

        exit_code = run(make_args(entity_id="automation.foo_bar"))
        assert exit_code == 0

        # Resolution fetched state attributes.
        mock_hac._session.get.assert_called_once_with(
            "http://ha:8123/api/states/automation.foo_bar",
            headers=mock_hac.headers,
            timeout=10,
        )
        # trace/list was called with the *resolved* item_id.
        mock_ws.command.assert_any_call(
            "trace/list", domain="automation", item_id="baz_qux"
        )
        # trace/get was called with resolved id + run_id.
        mock_ws.command.assert_any_call(
            "trace/get", domain="automation", item_id="baz_qux", run_id="run456"
        )
        # Output contains trace data (not an error).
        out, err = capsys.readouterr()
        assert "baz_qux" in out
        assert "No traces found" not in err

    @pytest.mark.parametrize("attributes", [{"friendly_name": "Porch"}, {"id": " "}])
    def test_state_without_id_attr_is_an_error(self, mock_clients, capsys, attributes):
        """No ``id`` means no traces; the name may be another automation's id."""
        mock_hac, mock_ws = mock_clients
        mock_hac._session.get.return_value = make_response(
            {
                "entity_id": "automation.porch_light",
                "state": "on",
                "attributes": attributes,
            }
        )
        mock_ws.command.side_effect = _make_ws_command_side_effect(
            traces=[_mock_trace_entry(item_id="porch_light")],
        )

        assert run(make_args(entity_id="automation.porch_light")) == 1

        assert "automation.porch_light has no id" in capsys.readouterr().err
        assert all(
            call.args[0] != "trace/get" for call in mock_ws.command.call_args_list
        )

    def test_failed_lookup_finds_trace_under_entity_name(self, mock_clients, capsys):
        """The default lookup answers 404; the fallback still works, with a warning."""
        _, mock_ws = mock_clients
        mock_ws.command.side_effect = _make_ws_command_side_effect(
            traces=[_mock_trace_entry(item_id="my_auto")],
        )

        assert run(make_args(entity_id="automation.my_auto")) == 0

        out, err = capsys.readouterr()
        assert "my_auto" in out
        assert "WARN: showing the trace stored under id 'my_auto'" in err
        assert "HTTP 404" in err

    def test_failed_lookup_is_named_when_no_trace_exists(self, mock_clients, capsys):
        mock_hac, mock_ws = mock_clients
        mock_hac._session.get.return_value = make_response(
            "broken", status=500, content_type="text/plain"
        )
        mock_ws.command.side_effect = _make_ws_command_side_effect(traces=[])

        assert run(make_args(entity_id="automation.my_auto")) == 1

        err = capsys.readouterr().err
        assert "No traces found" in err
        assert "HTTP 500" in err

    def test_single_entity_prefers_real_run(self, mock_clients, capsys):
        mock_hac, mock_ws = mock_clients
        mock_hac._session.get.return_value = make_response(
            {"attributes": {"id": "auto_id"}}
        )
        evaluation = _mock_trace_entry(
            item_id="auto_id",
            run_id="evaluation",
            timestamp={"start": "2026-01-02T00:00:00+00:00"},
        )
        mock_ws.command.side_effect = _make_ws_command_side_effect(
            traces=[
                _mock_trace_entry(item_id="auto_id", run_id="real"),
                {**evaluation, "not_triggered": True},
            ]
        )

        assert run(make_args(entity_id="automation.auto")) == 0
        mock_ws.command.assert_any_call(
            "trace/get", domain="automation", item_id="auto_id", run_id="real"
        )
        assert "did not fire" in capsys.readouterr().err

    @pytest.mark.parametrize("extra", [{}, {"not_triggered": True}])
    def test_single_entity_selects_newest_run(self, mock_clients, capsys, extra):
        mock_hac, mock_ws = mock_clients
        mock_hac._session.get.return_value = make_response(
            {
                "attributes": {"id": "auto_id"},
            }
        )
        mock_ws.command.side_effect = _make_ws_command_side_effect(
            traces=[
                _mock_trace_entry(
                    item_id="auto_id",
                    run_id="old",
                    timestamp={"start": "2026-01-01T00:00:00+00:00"},
                )
                | extra,
                _mock_trace_entry(
                    item_id="auto_id",
                    run_id="new",
                    timestamp={"start": "2026-01-02T00:00:00+00:00"},
                )
                | extra,
            ]
        )

        assert run(make_args(entity_id="automation.auto")) == 0
        mock_ws.command.assert_any_call(
            "trace/get", domain="automation", item_id="auto_id", run_id="new"
        )
        assert capsys.readouterr().err == ""

    def test_no_traces_returns_clean_error(self, mock_clients, capsys):
        """Genuinely no traces for a known automation → clean stderr message."""
        mock_hac, mock_ws = mock_clients

        mock_hac._session.get.return_value = make_response(
            {
                "entity_id": "automation.never_triggered",
                "attributes": {"id": "never_triggered_id"},
            }
        )
        # trace/list returns empty for this item_id.
        mock_ws.command.side_effect = _make_ws_command_side_effect(traces=[])

        exit_code = run(make_args(entity_id="automation.never_triggered"))
        assert exit_code == 1

        _, err = capsys.readouterr()
        assert "No traces found" in err

    def test_entity_state_api_failure_falls_back_to_slug(self, mock_clients, capsys):
        """If the REST state lookup fails, fall back to slug-strip; still works."""
        mock_hac, mock_ws = mock_clients

        mock_hac._session.get.return_value = make_response(
            "not found", status=404, content_type="text/plain"
        )
        # No traces match the slug-stripped id either.
        mock_ws.command.side_effect = _make_ws_command_side_effect(traces=[])

        exit_code = run(make_args(entity_id="automation.nope"))
        assert exit_code == 1

        _, err = capsys.readouterr()
        # The REST error is caught internally; falls back to slug-strip,
        # which also finds no traces → "No traces found".
        assert "No traces found" in err
        mock_ws.command.assert_called_once_with(
            "trace/list", domain="automation", item_id="nope"
        )
