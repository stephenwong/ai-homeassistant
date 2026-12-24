"""Dynamic stdio-to-SSE/Streamable-HTTP bridge for Home Assistant MCP server (ha-mcp).

Enables AI agent harnesses like Antigravity (agy) to communicate with ha-mcp over
stdio while dynamically resolving the MCP URL from .ha-mcp-url or .env.
Supports only the Streamable HTTP transport, not the older HTTP+SSE transport.
"""

import asyncio
import codecs
import contextlib
import io
import json
import os
import signal
import sys
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from tools.common import load_env_file


@dataclass(frozen=True, slots=True)
class SSEEvent:
    """Parsed Server-Sent Event."""

    event: str
    data: str


def parse_sse_lines(lines: Iterable[str]) -> Iterable[SSEEvent]:
    """Parse raw SSE lines into SSEEvent instances."""
    event_type = "message"
    data_lines: list[str] = []

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if not line:
            if data_lines:
                yield SSEEvent(event=event_type, data="\n".join(data_lines))
                data_lines = []
            event_type = "message"
            continue

        if line.startswith(":"):
            # SSE comment / keepalive
            continue

        if ":" in line:
            field, _, val = line.partition(":")
            val = val.removeprefix(" ")
            if field == "event":
                event_type = val or "message"
            elif field == "data":
                data_lines.append(val)
        else:
            if line == "data":
                data_lines.append("")

    if data_lines:
        yield SSEEvent(event=event_type, data="\n".join(data_lines))


def _parse_message(text: str) -> dict[str, Any]:
    """Return the JSON object in text, or an empty dict if there is none."""
    try:
        message = json.loads(text)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


def _describe_error(error: Exception) -> str:
    """Return the text of an error, or its class name if it may contain the URL."""
    with_url = (
        aiohttp.InvalidURL,
        aiohttp.ClientResponseError,
        aiohttp.ConnectionTimeoutError,
    )
    return type(error).__name__ if isinstance(error, with_url) else str(error)


def _validate_mcp_url(url: str, source_label: str) -> str | None:
    """Validate a candidate MCP URL; print an error and return None if invalid."""
    if url.startswith(("http://", "https://")):
        return url
    sys.stderr.write(
        f"Error: Invalid MCP URL in {source_label}: "
        "it must start with http:// or https://\n"
    )
    return None


def resolve_mcp_url(repo_root: Path | None = None) -> str | None:
    """Resolve the ha-mcp URL from .ha-mcp-url or .env (fallback)."""
    root = repo_root or Path(__file__).resolve().parent.parent

    # 1. Primary: .ha-mcp-url file
    url_file = root / ".ha-mcp-url"
    if url_file.exists():
        try:
            content = url_file.read_text(encoding="utf-8-sig").strip()
            if content:
                return _validate_mcp_url(content, str(url_file))
        except (OSError, UnicodeDecodeError) as e:
            sys.stderr.write(f"Warning: Could not read {url_file}: {e}\n")

    # 2. Fallback: .env or os.environ
    load_env_file(root / ".env")
    env_url = os.environ.get("HA_MCP_URL", "").strip()
    if env_url:
        return _validate_mcp_url(env_url, "HA_MCP_URL")

    sys.stderr.write(
        "Error: No HA MCP URL found. Set HA_MCP_URL in .env or put "
        "the URL in .ha-mcp-url\n"
    )
    return None


async def run_bridge(
    mcp_url: str,
    stdin_reader: Callable[[], Coroutine[Any, Any, str]] | None = None,
) -> int:
    """Run the bidirectional stdio <-> MCP bridge."""
    stop_event = asyncio.Event()
    session_id: str | None = None

    async def default_read_line() -> str:
        return await asyncio.to_thread(sys.stdin.readline)

    reader_fn: Callable[[], Coroutine[Any, Any, str]] = (
        stdin_reader or default_read_line
    )

    async def handle_post_response(
        response: aiohttp.ClientResponse, write_message: Callable[[str], None]
    ) -> None:
        nonlocal session_id
        if "mcp-session-id" in response.headers:
            session_id = response.headers["mcp-session-id"]

        content_type = response.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            buffer = ""
            lines_to_parse: list[str] = []

            def write_events() -> None:
                for event in parse_sse_lines(lines_to_parse):
                    if event.event == "message":
                        write_message(event.data)
                lines_to_parse.clear()

            async for chunk in response.content.iter_any():
                buffer += decoder.decode(chunk)
                while "\n" in buffer:
                    raw_line, buffer = buffer.split("\n", 1)
                    lines_to_parse.append(raw_line)
                    if not raw_line.rstrip("\r"):
                        write_events()

            final_text = decoder.decode(b"", final=True)
            if final_text:
                buffer += final_text
            if buffer:
                lines_to_parse.append(buffer)

            write_events()
        else:
            write_message(await response.text())

    async def forward(session: aiohttp.ClientSession, line_str: str) -> None:
        """Send one message to the server and make sure that a request is answered."""
        request = _parse_message(line_str)
        request_id = request.get("id") if "method" in request else None
        answered = False

        def write_message(text: str) -> None:
            nonlocal answered
            text = text.strip()
            if not text:
                return
            message = _parse_message(text)
            if not message:
                # An error page can repeat the private URL, so do not print it.
                sys.stderr.write(
                    f"Warning: Ignored {len(text)} characters from MCP server "
                    "that are not a JSON-RPC message\n"
                )
                return
            if "method" not in message and message.get("id") == request_id:
                answered = True
            sys.stdout.write(text.replace("\r", "").replace("\n", " ") + "\n")
            sys.stdout.flush()

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session_id:
            headers["mcp-session-id"] = session_id

        try:
            async with session.post(
                mcp_url, data=line_str, headers=headers
            ) as post_res:
                reason = f"HTTP status {post_res.status} without a reply"
                if post_res.status >= 400:
                    sys.stderr.write(
                        "Warning: POST to MCP server returned status "
                        f"{post_res.status}\n"
                    )
                await handle_post_response(post_res, write_message)
        except Exception as e:
            reason = type(e).__name__
            sys.stderr.write(
                f"Error sending message to MCP server: {_describe_error(e)}\n"
            )

        if request_id is not None and not answered:
            error = {"code": -32000, "message": f"MCP server: {reason}"}
            write_message(
                json.dumps({"jsonrpc": "2.0", "id": request_id, "error": error})
            )

    async def bridge_loop(session: aiohttp.ClientSession) -> None:
        # The keys are the ids as JSON text, because a wrong id can be a list.
        calls: dict[str, asyncio.Task[None]] = {}
        try:
            while not stop_event.is_set():
                read_task: asyncio.Task[str] = asyncio.create_task(reader_fn())
                stop_waiter = asyncio.create_task(stop_event.wait())
                tasks: list[asyncio.Task[Any]] = [read_task, stop_waiter]
                _done, pending = await asyncio.wait(
                    tasks, return_when=asyncio.FIRST_COMPLETED
                )
                for pending_task in pending:
                    pending_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await pending_task

                if stop_event.is_set() and not read_task.done():
                    read_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await read_task
                    break

                line = read_task.result()
                if not line:
                    # EOF reached on stdin
                    break

                line_str = line.strip()
                if not line_str:
                    continue

                message = _parse_message(line_str)
                method = message.get("method")
                params = message.get("params")
                if method == "notifications/cancelled" and isinstance(params, dict):
                    call = calls.get(json.dumps(params.get("requestId")))
                    if call:
                        call.cancel()
                if method and method != "initialize" and "id" in message:
                    call_id = json.dumps(message["id"])

                    def forget(_task: asyncio.Task[None], i: str = call_id) -> None:
                        calls.pop(i, None)

                    call = asyncio.create_task(forward(session, line_str))
                    calls[call_id] = call
                    call.add_done_callback(forget)
                else:
                    try:
                        await forward(session, line_str)
                    except asyncio.CancelledError:
                        break
            if calls:
                await asyncio.wait(list(calls.values()), timeout=5)
        finally:
            for call in list(calls.values()):
                call.cancel()
            stop_event.set()

    try:
        timeout = aiohttp.ClientTimeout(total=None, connect=10.0, sock_read=60.0)
        # The system's name lookup knows mDNS names such as homeassistant.local.
        connector = aiohttp.TCPConnector(resolver=aiohttp.ThreadedResolver())
        async with aiohttp.ClientSession(
            timeout=timeout, connector=connector
        ) as session:
            bridge_task = asyncio.create_task(bridge_loop(session))
            await stop_event.wait()
            bridge_task.cancel()
            [result] = await asyncio.gather(bridge_task, return_exceptions=True)
            if isinstance(result, Exception):
                sys.stderr.write(f"Error in bridge loop: {result}\n")
                return 1
            return 0
    except asyncio.CancelledError:
        return 0
    except Exception as e:
        sys.stderr.write(f"Error in bridge execution: {e}\n")
        return 1


def main() -> int:
    """CLI entry point for ha_mcp_bridge."""
    url = resolve_mcp_url()
    if not url:
        return 1

    try:
        return asyncio.run(run_bridge(url))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    for stream in (sys.stdin, sys.stdout):
        assert isinstance(stream, io.TextIOWrapper)
        stream.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
