import asyncio
import json
import os
import signal
import socket
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import RawTestServer

from tests.helpers import copy_tools
from tools.ha_mcp_bridge import (
    SSEEvent,
    main,
    parse_sse_lines,
    resolve_mcp_url,
    run_bridge,
)


def _make_stdin_reader(lines: list[str]):
    queue = list(lines)

    async def read_stdin() -> str:
        if queue:
            return queue.pop(0)
        return ""

    return read_stdin


def _mock_aiohttp_session(
    post_response: Any = None,
    *,
    post_side_effect: Any = None,
) -> tuple[MagicMock, MagicMock]:
    """Return (session_ctx, mock_session) configured for aiohttp.ClientSession patch."""
    mock_session = MagicMock()
    if post_response is not None or post_side_effect is not None:
        post_ctx = MagicMock()
        if post_side_effect is not None:
            post_ctx.__aenter__ = AsyncMock(side_effect=post_side_effect)
        else:
            post_ctx.__aenter__ = AsyncMock(return_value=post_response)
        post_ctx.__aexit__ = AsyncMock(return_value=None)
        mock_session.post.return_value = post_ctx

    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=mock_session)
    session_ctx.__aexit__ = AsyncMock(return_value=None)
    return session_ctx, mock_session


_PING = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'


async def _run_with_server(
    handler: Any, stdin_reader: Any, host: str = "127.0.0.1"
) -> None:
    """Run the bridge against a real server on a free local port."""
    async with RawTestServer(handler) as server, asyncio.timeout(20) as limit:
        url = server.make_url("/private_SECRET").with_host(host)
        assert await run_bridge(str(url), stdin_reader=stdin_reader) == 0
    # The bridge returns 0 when it is cancelled, so the time limit raises nothing.
    assert not limit.expired(), "the bridge did not end"


async def _send_result(request: web.BaseRequest) -> web.Response:
    message = await request.json()
    return web.json_response({"jsonrpc": "2.0", "id": message["id"], "result": {}})


def _read_answers(capsys: Any) -> list[tuple[int, bool]]:
    """Return the id of every answer, and True for a result or False for an error."""
    answers = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return sorted((answer["id"], "result" in answer) for answer in answers)


def _assert_one_error(capsys: Any, reason: str) -> None:
    """Check that request 1 got one error and that the private URL is not logged."""
    captured = capsys.readouterr()
    answers = [json.loads(line) for line in captured.out.splitlines()]
    errors = [a["error"]["message"] for a in answers if a["id"] == 1]
    assert len(errors) == 1, answers
    assert reason in errors[0]
    assert "private_SECRET" not in captured.err


class TestResolveMCPUrl:
    def test_resolve_from_file(self, tmp_path: Path):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text("http://192.168.1.50:9583/private_abc123\n")

        resolved = resolve_mcp_url(tmp_path)
        assert resolved == "http://192.168.1.50:9583/private_abc123"

    def test_resolve_from_env_fallback(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("HA_MCP_URL", "https://ha.example.com:9583/private_xyz")
        resolved = resolve_mcp_url(tmp_path)
        assert resolved == "https://ha.example.com:9583/private_xyz"

    def test_resolve_file_takes_precedence_over_env(self, tmp_path: Path, monkeypatch):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text("http://file-host:9583/private_file\n")
        monkeypatch.setenv("HA_MCP_URL", "http://env-host:9583/private_env")

        resolved = resolve_mcp_url(tmp_path)
        assert resolved == "http://file-host:9583/private_file"

    def test_resolve_empty_file_falls_back_to_env(self, tmp_path: Path, monkeypatch):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text("   \n")
        monkeypatch.setenv("HA_MCP_URL", "http://env-host:9583/private_env")

        resolved = resolve_mcp_url(tmp_path)
        assert resolved == "http://env-host:9583/private_env"

    def test_resolve_unreadable_file_falls_back_to_env(
        self, tmp_path: Path, monkeypatch, capsys
    ):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text("http://file-host:9583/token\n")
        monkeypatch.setenv("HA_MCP_URL", "http://env-host:9583/token")

        with patch.object(Path, "read_text", side_effect=OSError("Permission denied")):
            resolved = resolve_mcp_url(tmp_path)
            assert resolved == "http://env-host:9583/token"

        captured = capsys.readouterr()
        assert "Warning: Could not read" in captured.err

    def test_resolve_missing_everywhere(self, tmp_path: Path, monkeypatch, capsys):
        monkeypatch.delenv("HA_MCP_URL", raising=False)
        resolved = resolve_mcp_url(tmp_path)
        assert resolved is None
        captured = capsys.readouterr()
        assert "No HA MCP URL found" in captured.err

    def test_resolve_invalid_url_scheme_in_file(self, tmp_path: Path, capsys):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text("ftp://invalid-scheme:9583/token\n")

        resolved = resolve_mcp_url(tmp_path)
        assert resolved is None
        captured = capsys.readouterr()
        assert "Invalid MCP URL" in captured.err

    def test_resolve_invalid_url_scheme_in_env(
        self, tmp_path: Path, monkeypatch, capsys
    ):
        monkeypatch.setenv("HA_MCP_URL", "invalid-scheme://token")
        resolved = resolve_mcp_url(tmp_path)
        assert resolved is None
        captured = capsys.readouterr()
        assert "Invalid MCP URL in HA_MCP_URL" in captured.err

    def test_resolve_rejected_url_is_not_printed(self, tmp_path: Path, capsys):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text('"http://ha-host:9583/private_SECRET"\n')

        assert resolve_mcp_url(tmp_path) is None
        captured = capsys.readouterr()
        assert "Invalid MCP URL" in captured.err
        assert "private_SECRET" not in captured.err

    @pytest.mark.parametrize(
        ("encoding", "expected", "warning"),
        [
            ("utf-8-sig", "http://file-host:9583/token", ""),
            ("utf-16", "http://env-host:9583/token", "Could not read"),
        ],
    )
    def test_resolve_file_written_by_powershell(
        self, tmp_path: Path, monkeypatch, capsys, encoding, expected, warning
    ):
        url_file = tmp_path / ".ha-mcp-url"
        url_file.write_text("http://file-host:9583/token\n", encoding=encoding)
        monkeypatch.setenv("HA_MCP_URL", "http://env-host:9583/token")

        assert resolve_mcp_url(tmp_path) == expected
        assert warning in capsys.readouterr().err


class TestParseSSELines:
    def test_parse_endpoint_event(self):
        lines = [
            "event: endpoint",
            "data: /message?sessionId=12345",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0] == SSEEvent(event="endpoint", data="/message?sessionId=12345")

    def test_parse_message_event(self):
        lines = [
            "event: message",
            'data: {"jsonrpc": "2.0", "result": {"tools": []}, "id": 1}',
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0] == SSEEvent(
            event="message",
            data='{"jsonrpc": "2.0", "result": {"tools": []}, "id": 1}',
        )

    def test_parse_multiple_events(self):
        lines = [
            "event: endpoint",
            "data: /message?sessionId=abc",
            "",
            "event: message",
            "data: line1",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 2
        assert events[0].event == "endpoint"
        assert events[1].event == "message"
        assert events[1].data == "line1"

    def test_parse_multiline_data(self):
        lines = [
            "event: message",
            "data: line1",
            "data: line2",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0].data == "line1\nline2"

    def test_parse_default_event_type(self):
        lines = [
            "data: hello",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0].event == "message"
        assert events[0].data == "hello"

    def test_parse_empty_data_line(self):
        lines = [
            "data",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0] == SSEEvent(event="message", data="")

    def test_parse_comments_ignored(self):
        lines = [
            ": keepalive comment",
            "event: message",
            "data: test",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0] == SSEEvent(event="message", data="test")

    def test_parse_sse_preserves_indentation(self):
        lines = [
            "event: message",
            "data:   indented line",
            "",
        ]
        events = list(parse_sse_lines(lines))
        assert len(events) == 1
        assert events[0] == SSEEvent(event="message", data="  indented line")

    @pytest.mark.parametrize("before", [["event: ping", ""], ["event:"]])
    def test_parse_type_falls_back_to_message(self, before: list[str]):
        events = list(parse_sse_lines([*before, "data: x", ""]))
        assert events == [SSEEvent(event="message", data="x")]


class TestRunBridge:
    @pytest.mark.anyio
    async def test_run_bridge_streamable_http_sse_flow(self, capsys):
        stdin_reader = _make_stdin_reader(
            [
                "\n",  # empty line should be skipped
                '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n',
                "",  # EOF
            ]
        )

        mock_sse_lines = [
            b"event: message\n",
            b'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n',
            b"\n",
        ]

        class MockContent:
            def __init__(self, lines):
                self._lines = list(lines)

            def iter_any(self):
                return self

            def __aiter__(self):
                return self

            async def __anext__(self):
                if self._lines:
                    return self._lines.pop(0)
                raise StopAsyncIteration

        mock_post_response = AsyncMock()
        mock_post_response.status = 200
        mock_post_response.headers = {
            "content-type": "text/event-stream",
            "mcp-session-id": "session-12345",
        }
        mock_post_response.content = MockContent(mock_sse_lines)

        session_ctx, mock_session = _mock_aiohttp_session(mock_post_response)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/private_token", stdin_reader=stdin_reader
            )
            assert exit_code == 0

            mock_session.post.assert_called_once()
            called_url = mock_session.post.call_args[0][0]
            assert called_url == "http://ha-host:9583/private_token"
            assert (
                mock_session.post.call_args[1]["data"]
                == '{"jsonrpc":"2.0","id":1,"method":"initialize"}'
            )
            assert (
                mock_session.post.call_args[1]["headers"]["Accept"]
                == "application/json, text/event-stream"
            )

        captured = capsys.readouterr()
        assert '{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}' in captured.out

    @pytest.mark.anyio
    async def test_run_bridge_split_utf8_chunks(self, capsys):
        stdin_reader = _make_stdin_reader(
            [
                '{"jsonrpc":"2.0","id":1,"method":"read"}\n',
                "",
            ]
        )

        full_payload = 'event: message\ndata: {"text":"🌡️ 22°C"}\n\n'.encode()
        # Split full_payload right inside a multi-byte sequence
        split_idx = full_payload.index("🌡️".encode()[:2]) + 2
        chunk1 = full_payload[:split_idx]
        chunk2 = full_payload[split_idx:]

        class MockChunkContent:
            def __init__(self, chunks):
                self._chunks = list(chunks)

            def iter_any(self):
                return self

            def __aiter__(self):
                return self

            async def __anext__(self):
                if self._chunks:
                    return self._chunks.pop(0)
                raise StopAsyncIteration

        mock_post_response = AsyncMock()
        mock_post_response.status = 200
        mock_post_response.headers = {
            "content-type": "text/event-stream",
        }
        mock_post_response.content = MockChunkContent([chunk1, chunk2])

        session_ctx, _ = _mock_aiohttp_session(mock_post_response)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/token", stdin_reader=stdin_reader
            )
            assert exit_code == 0

        captured = capsys.readouterr()
        assert '{"text":"🌡️ 22°C"}' in captured.out
        assert "\ufffd" not in captured.out

    @pytest.mark.anyio
    @pytest.mark.parametrize("indent", [None, 2])
    async def test_run_bridge_streamable_http_json_flow(self, indent, capsys):
        stdin_reader = _make_stdin_reader(
            [
                '{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                "",
            ]
        )

        mock_post_response = AsyncMock()
        mock_post_response.status = 200
        mock_post_response.headers = {"content-type": "application/json"}
        reply = {"jsonrpc": "2.0", "id": 1, "result": {}}
        mock_post_response.text = AsyncMock(
            return_value=json.dumps(reply, indent=indent)
        )

        session_ctx, _ = _mock_aiohttp_session(mock_post_response)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/private_token", stdin_reader=stdin_reader
            )
            assert exit_code == 0

        assert _read_answers(capsys) == [(1, True)]

    @pytest.mark.anyio
    async def test_run_bridge_post_warning_and_exception(self, capsys):
        stdin_reader = _make_stdin_reader(
            [
                '{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                '{"jsonrpc":"2.0","id":2,"method":"ping"}\n',
                "",
            ]
        )

        call_count = 0

        async def mock_post_enter(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                res = AsyncMock()
                res.status = 500
                res.headers = {}
                res.text = AsyncMock(return_value="")
                return res
            raise Exception("Post transport failed")

        session_ctx, _ = _mock_aiohttp_session(post_side_effect=mock_post_enter)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/token", stdin_reader=stdin_reader
            )
            assert exit_code == 0

        captured = capsys.readouterr()
        assert "returned status 500" in captured.err
        assert "Post transport failed" in captured.err

    @pytest.mark.anyio
    async def test_run_bridge_cancels_pending_stop_waiter(self):
        stdin_reader = _make_stdin_reader(
            [
                '{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                '{"jsonrpc":"2.0","id":2,"method":"ping"}\n',
                "",
            ]
        )

        mock_post_response = AsyncMock()
        mock_post_response.status = 200
        mock_post_response.headers = {"content-type": "application/json"}
        mock_post_response.text = AsyncMock(
            return_value='{"jsonrpc":"2.0","id":1,"result":{}}'
        )

        session_ctx, _ = _mock_aiohttp_session(mock_post_response)

        tasks_created: list[asyncio.Task] = []
        orig_create_task = asyncio.create_task

        def tracking_create_task(coro, **kwargs):
            task = orig_create_task(coro, **kwargs)
            tasks_created.append(task)
            return task

        with (
            patch("aiohttp.ClientSession", return_value=session_ctx),
            patch("asyncio.create_task", side_effect=tracking_create_task),
        ):
            exit_code = await run_bridge(
                "http://ha-host:9583/token", stdin_reader=stdin_reader
            )
            assert exit_code == 0

        assert len(tasks_created) > 0
        for task in tasks_created:
            assert task.done()

    @pytest.mark.anyio
    async def test_run_bridge_handles_http_error_response(self, capsys):
        """HTTP error responses with JSON-RPC payload are still forwarded to stdout."""
        stdin_reader = _make_stdin_reader(
            [
                '{"jsonrpc":"2.0","id":1,"method":"bad"}\n',
                "",
            ]
        )

        mock_post_response = AsyncMock()
        mock_post_response.status = 400
        mock_post_response.headers = {"content-type": "application/json"}
        mock_post_response.text = AsyncMock(
            return_value=(
                '{"jsonrpc":"2.0","error":{"code":-32600,'
                '"message":"Invalid Request"},"id":1}'
            )
        )

        session_ctx, _ = _mock_aiohttp_session(mock_post_response)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/token", stdin_reader=stdin_reader
            )
            assert exit_code == 0

        captured = capsys.readouterr()
        assert "Warning: POST" in captured.err
        assert '"error"' in captured.out

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        "malformed",
        [
            '{"jsonrpc":"2.0","method":"notifications/cancelled","params":[1]}',
            '{"jsonrpc":"2.0","method":"notifications/cancelled",'
            '"params":{"requestId":{"a":1}}}',
            '{"jsonrpc":"2.0","id":[1],"method":"ping"}',
        ],
    )
    async def test_run_bridge_continues_after_malformed_message(self, malformed: str):
        """A malformed message is forwarded and does not stop the bridge."""
        ping = '{"jsonrpc":"2.0","id":2,"method":"ping"}'
        stdin_reader = _make_stdin_reader([malformed + "\n", ping + "\n", ""])

        mock_post_response = AsyncMock()
        mock_post_response.status = 202
        mock_post_response.headers = {}
        mock_post_response.text = AsyncMock(return_value="")

        session_ctx, mock_session = _mock_aiohttp_session(mock_post_response)

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/token", stdin_reader=stdin_reader
            )

        assert exit_code == 0
        sent = [call.kwargs["data"] for call in mock_session.post.call_args_list]
        assert sent == [malformed, ping]

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("reply", "reason"),
        [
            (None, "ServerDisconnectedError"),
            ({"status": 200}, "HTTP status 200"),
            ({"status": 404, "text": "Not Found"}, "HTTP status 404"),
            (
                {"status": 502, "text": "<html>\n<p>/private_SECRET</p>\n</html>"},
                "HTTP status 502",
            ),
            (
                {"status": 500, "text": '{"jsonrpc":"2.0","id":null,"error":{}}'},
                "HTTP status 500",
            ),
            (
                {"status": 307, "headers": {"Location": "/private_SECRET"}},
                "TooManyRedirects",
            ),
        ],
    )
    async def test_run_bridge_answers_failed_request_once(
        self, reply: dict[str, Any] | None, reason: str, capsys
    ):
        async def handler(request):
            if reply is None:
                request.transport.close()
            return web.Response(**(reply or {}))

        await _run_with_server(handler, _make_stdin_reader([_PING, ""]))
        _assert_one_error(capsys, reason)

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("port", "connect_limit", "reason"),
        [
            (None, 10, "ClientConnectorError"),
            # The time is over before any connection can be ready.
            (None, 1e-9, "ConnectionTimeoutError"),
            (95833, 10, "Invalid"),
        ],
    )
    async def test_run_bridge_answers_request_without_connection(
        self, port: int | None, connect_limit: float, reason: str, capsys
    ):
        real_timeout = aiohttp.ClientTimeout

        def shorten(connect, **limits):
            return real_timeout(connect=connect and connect_limit, **limits)

        with (
            socket.socket() as closed,
            patch("aiohttp.ClientTimeout", side_effect=shorten),
        ):
            # A socket that does not listen keeps its port and refuses connections.
            closed.bind(("127.0.0.1", 0))
            port = port or closed.getsockname()[1]
            exit_code = await run_bridge(
                f"http://127.0.0.1:{port}/private_SECRET",
                stdin_reader=_make_stdin_reader([_PING, ""]),
            )
        assert exit_code == 0
        _assert_one_error(capsys, reason)

    @pytest.mark.anyio
    @pytest.mark.parametrize(
        ("before", "result"),
        [("", "x" * 600_000), ("id: 1\ndata:\n\n", "ok")],
        ids=["long-line", "empty-event-first"],
    )
    async def test_run_bridge_writes_only_the_reply(
        self, before: str, result: str, capsys
    ):
        reply = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})

        async def handler(request):
            return web.Response(
                text=f"{before}data: {reply}\n\n", content_type="text/event-stream"
            )

        await _run_with_server(handler, _make_stdin_reader([_PING, ""]))
        assert capsys.readouterr().out == reply + "\n"

    @pytest.mark.anyio
    async def test_run_bridge_writes_events_while_stream_is_open(self, capsys):
        messages = [
            '{"jsonrpc":"2.0","method":"notifications/progress"}',
            '{"jsonrpc":"2.0","id":1,"result":{}}',
        ]
        written = asyncio.Event()

        async def handler(request):
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for message in messages:
                await response.write(f"data: {message}\n\n".encode())
                await asyncio.wait_for(written.wait(), 5)
                written.clear()
            request.transport.close()  # The connection breaks before the stream ends.
            return response

        with patch.object(sys.stdout, "flush", side_effect=written.set):
            await _run_with_server(handler, _make_stdin_reader([_PING, ""]))
        assert capsys.readouterr().out.splitlines() == messages

    @pytest.mark.anyio
    async def test_run_bridge_handles_requests_in_parallel(self, capsys):
        """The input ends at once, but both requests still get their answer."""
        ping_arrived = asyncio.Event()

        async def handler(request):
            if (await request.json())["method"] == "ping":
                ping_arrived.set()
            await asyncio.wait_for(ping_arrived.wait(), 5)
            return await _send_result(request)

        call = '{"jsonrpc":"2.0","id":2,"method":"tools/call"}\n'
        await _run_with_server(handler, _make_stdin_reader([call, _PING, ""]))
        assert _read_answers(capsys) == [(1, True), (2, True)]

    @pytest.mark.anyio
    async def test_run_bridge_sends_session_id_after_initialize(self):
        """The input is ready at once, but it must wait for the id of the session."""
        received = []

        async def handler(request):
            message = await request.json()
            session_id = request.headers.get("mcp-session-id")
            received.append((message["method"], session_id))
            if "id" not in message:
                return web.Response(status=202)
            response = await _send_result(request)
            if message["method"] == "initialize":
                await asyncio.sleep(0.1)  # A later message could overtake it now.
                response.headers["mcp-session-id"] = "abc"
            return response

        lines = [
            '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n',
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
            "",
        ]
        await _run_with_server(handler, _make_stdin_reader(lines))
        assert received == [
            ("initialize", None),
            ("notifications/initialized", "abc"),
            ("tools/list", "abc"),
        ]

    @pytest.mark.anyio
    async def test_run_bridge_ends_although_a_call_is_running(self):
        """After the end of the input, a call without an answer gets a short time."""
        real_wait = asyncio.wait

        async def shorten(tasks, *, timeout=None, **options):
            return await real_wait(tasks, timeout=timeout and 0.1, **options)

        async def handler(request):
            await asyncio.Event().wait()

        with patch("asyncio.wait", shorten):
            await _run_with_server(handler, _make_stdin_reader([_PING, ""]))

    @pytest.mark.anyio
    async def test_run_bridge_cancels_running_call(self, capsys):
        stdin: asyncio.Queue[str] = asyncio.Queue()
        stdin.put_nowait('{"jsonrpc":"2.0","id":1,"method":"tools/call"}\n')
        received = []

        async def handler(request):
            message = await request.json()
            received.append(message["method"])
            if "id" in message:
                stdin.put_nowait(
                    '{"jsonrpc":"2.0","method":"notifications/cancelled",'
                    '"params":{"requestId":1}}\n'
                )
                try:
                    await asyncio.Event().wait()
                finally:
                    # The input ends only after the bridge has closed the connection.
                    stdin.put_nowait("")
            return web.Response(status=202)

        await _run_with_server(handler, stdin.get)
        assert received == ["tools/call", "notifications/cancelled"]
        assert capsys.readouterr().out == ""

    @pytest.mark.anyio
    async def test_run_bridge_gives_up_on_silent_server(self, capsys):
        """A silent call ends with an error, but keepalive comments keep one alive."""
        real_timeout = aiohttp.ClientTimeout

        def shorten(**limits):
            return real_timeout(**{k: v and 1.0 for k, v in limits.items()})

        async def handler(request):
            message = await request.json()
            if message["method"] == "ping":
                return await _send_result(request)
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            if message["method"] == "initialize":
                await asyncio.Event().wait()
            for _ in range(15):
                await response.write(b": keepalive\n\n")
                await asyncio.sleep(0.1)
            await response.write(b'data: {"jsonrpc":"2.0","id":3,"result":{}}\n\n')
            return response

        # The bridge reads no further input until initialize has ended.
        lines = [
            '{"jsonrpc":"2.0","id":3,"method":"tools/call"}\n',
            '{"jsonrpc":"2.0","id":2,"method":"initialize"}\n',
            _PING,
            "",
        ]
        with patch("aiohttp.ClientTimeout", side_effect=shorten):
            await _run_with_server(handler, _make_stdin_reader(lines))
        assert _read_answers(capsys) == [(1, True), (2, False), (3, True)]

    @pytest.mark.anyio
    async def test_run_bridge_uses_name_lookup_of_the_system(self, capsys):
        """Only the system knows mDNS names such as homeassistant.local."""
        real_lookup = socket.getaddrinfo

        def lookup(_host, *args, **kwargs):
            return real_lookup("127.0.0.1", *args, **kwargs)

        with patch("socket.getaddrinfo", side_effect=lookup):
            await _run_with_server(
                _send_result, _make_stdin_reader([_PING, ""]), host="ha-test.local"
            )
        assert _read_answers(capsys) == [(1, True)]

    @pytest.mark.anyio
    async def test_run_bridge_exits_when_reader_raises_exception(self, capsys):
        """Bridge exits with an error when reader raises an unhandled exception."""

        async def failing_read_stdin() -> str:
            raise RuntimeError("stdin stream corrupted")

        session_ctx, _ = _mock_aiohttp_session()

        with patch("aiohttp.ClientSession", return_value=session_ctx):
            exit_code = await run_bridge(
                "http://ha-host:9583/token", stdin_reader=failing_read_stdin
            )
            assert exit_code == 1
        assert "stdin stream corrupted" in capsys.readouterr().err


class TestMain:
    def test_main_no_url(self, monkeypatch, capsys):
        monkeypatch.delenv("HA_MCP_URL", raising=False)
        with patch("tools.ha_mcp_bridge.resolve_mcp_url", return_value=None):
            exit_code = main()
            assert exit_code == 1

    def test_main_success(self, monkeypatch):
        async def mock_run_bridge(url: str) -> int:
            assert url == "http://ha:9583/token"
            return 0

        with (
            patch(
                "tools.ha_mcp_bridge.resolve_mcp_url",
                return_value="http://ha:9583/token",
            ),
            patch("tools.ha_mcp_bridge.run_bridge", new=mock_run_bridge),
        ):
            exit_code = main()
            assert exit_code == 0

    def test_main_keyboard_interrupt(self, monkeypatch):
        async def mock_run_bridge(url: str) -> int:
            raise KeyboardInterrupt

        with (
            patch(
                "tools.ha_mcp_bridge.resolve_mcp_url",
                return_value="http://ha:9583/token",
            ),
            patch("tools.ha_mcp_bridge.run_bridge", new=mock_run_bridge),
        ):
            exit_code = main()
            assert exit_code == 0

    @pytest.mark.anyio
    async def test_program_uses_utf8_and_stops_on_ctrl_c(self, tmp_path: Path):
        """Run the real program, because encoding and signals belong to the process."""
        request_text = "K\u00fcche \u201chall\u201d"
        reply_text = "22.5 \u00b0C \U0001f321"
        received = []

        async def handler(request):
            received.append((await request.json())["params"])
            reply = {"jsonrpc": "2.0", "id": 1, "result": reply_text}
            return web.Response(text=json.dumps(reply, ensure_ascii=False))

        # The program reads the .ha-mcp-url beside tools/, so start a copy.
        copy_tools(tmp_path)
        async with RawTestServer(handler) as server, asyncio.timeout(30):
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "tools.ha_mcp_bridge",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                cwd=tmp_path,
                env={
                    **os.environ,
                    "PYTHONPATH": str(tmp_path),
                    "PYTHONIOENCODING": "cp1252",
                    "HA_MCP_URL": str(server.make_url("/token")),
                    "HA_URL": "http://127.0.0.1:9",
                    "HA_TOKEN": "dummy",
                    "BACKUP_DIR": str(tmp_path),
                },
            )
            try:
                message = {"id": 1, "method": "x", "params": request_text}
                line = json.dumps(message, ensure_ascii=False) + "\n"
                process.stdin.write(line.encode())
                reply = json.loads((await process.stdout.readline()).decode("utf-8"))
                assert received == [request_text]
                assert reply["result"] == reply_text

                # The bridge now waits for input again.
                process.send_signal(signal.SIGINT)
                await asyncio.wait_for(process.wait(), 10)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
