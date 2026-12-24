"""Shared utilities for HA configuration tools."""

import argparse
import contextlib
import os
import re
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlparse

from tools.validators.base import (  # noqa: F401 — re-exported
    HAYamlLoader,
    ValidatorBase,
    format_diagnostics,
)

if sys.platform != "win32":
    import fcntl

DEFAULT_HA_URL = "http://homeassistant.local:8123"
DEFAULT_HA_TIMEOUT = 10

ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
DEFAULT_SUMMARY_MAX_CHARS = 8000


def is_valid_entity_id(entity_id: str) -> bool:
    """Return True if entity_id matches the standard domain.object_id pattern."""
    return bool(ENTITY_ID_RE.fullmatch(entity_id))


def load_env_file(path: Path | None = None) -> None:
    """Load environment variables from .env file.

    Does NOT override variables already present in ``os.environ`` (standard
    python-dotenv convention) — shell-set values win, so a freshly rotated
    HA_TOKEN isn't silently overwritten by a stale .env entry.

    Accepts an ``export`` prefix, quotes, and a comment after the value. The last
    line for a name wins. The Makefile reads ``.env`` by the same rules, so change
    both together.

    Args:
        path: Optional explicit path to the .env file. Defaults to
            ``<project_root>/.env``.
    """
    env_file = path or (Path(__file__).parent.parent / ".env")
    if not env_file.exists():
        return
    values: dict[str, str] = {}
    with env_file.open(encoding="utf-8-sig", errors="replace") as f:
        for raw_line in f:
            line = raw_line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                key = re.sub(r"^export\s+", "", key).strip()
                value = value.strip()
                quoted = re.match(r"""(["'])(.*?)\1\s*(?:#.*)?$""", value)
                if quoted:
                    value = quoted.group(2)
                else:
                    value = re.split(r"(?:^|\s)#", value, maxsplit=1)[0].strip()
                    value = value.strip('"').strip("'")
                if key:
                    values[key] = value
    for key, value in values.items():
        os.environ.setdefault(key, value)


def get_env_int(name: str, default: int, *, minimum: int = 1) -> tuple[int, str | None]:
    """Read an integer env var with validation and fallback.

    Returns:
        A tuple of (value, warning). warning is None when the parsed value is valid.
    """
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default, None

    try:
        value = int(raw)
    except ValueError:
        return default, f"{name} must be an integer, got {raw!r}; using {default}"

    if value < minimum:
        return (
            default,
            f"{name} must be >= {minimum}, got {value}; using {default}",
        )

    return value, None


def get_ha_config(*, warning_stream: TextIO | None = None) -> tuple[str, str, int]:
    """Load shared Home Assistant URL, token, and request timeout settings.

    Environment variables take precedence over values loaded from ``.env``.
    When provided, *warning_stream* receives the existing timeout warning text.
    """
    load_env_file()
    url = os.getenv("HA_URL", DEFAULT_HA_URL)
    token = os.getenv("HA_TOKEN", "").strip()
    timeout, warning = get_env_int("HA_REQUEST_TIMEOUT", DEFAULT_HA_TIMEOUT)
    if warning and warning_stream is not None:
        print(f"WARN: {warning}", file=warning_stream)
    return url, token, timeout


def validate_ha_url(ha_url: str) -> str | None:
    """Validate HA URL format and return an error message when invalid."""
    try:
        parsed = urlparse(ha_url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return "HA_URL must include a valid hostname and port"
    if parsed.scheme not in {"http", "https"}:
        return "HA_URL must start with http:// or https://"
    if not hostname:
        return "HA_URL must include a hostname"
    if port is not None and not 0 < port <= 65535:
        return "HA_URL must include a valid hostname and port"
    return None


def _is_tty() -> bool:
    """Check if stdout is connected to a terminal.

    Returns False when stdout is piped, redirected to a file, or absent
    (e.g. when called from an agent or CI runner). Never raises.
    """
    try:
        return sys.stdout is not None and sys.stdout.isatty()
    except AttributeError, OSError, TypeError, ValueError:
        return False


def _int_at_least(value: str, minimum: int, message: str) -> int:
    """Parse an integer and reject values below *minimum*."""
    n = int(value)
    if n < minimum:
        raise argparse.ArgumentTypeError(message)
    return n


def positive_int(value: str) -> int:
    """Argparse type: reject values < 1."""
    return _int_at_least(value, 1, "value must be >= 1")


def non_negative_int(value: str) -> int:
    """Argparse type: reject values < 0."""
    return _int_at_least(value, 0, "value must be >= 0")


def resolve_summary(args: argparse.Namespace) -> bool:
    """Resolve summary/verbose mode from argparse --summary/--no-summary flags.

    Logic:
        --summary       → True
        --no-summary    → False
        both            → warn on stderr, treat as --summary
        neither         → True when non-TTY, False when TTY

    Returns:
        True for compact/summary output, False for verbose.
    """
    explicit_summary = bool(getattr(args, "summary", False))
    explicit_no_summary = bool(getattr(args, "no_summary", False))
    if explicit_summary and explicit_no_summary:
        print(
            "WARN: conflicting --summary / --no-summary; using --summary",
            file=sys.stderr,
        )
    if explicit_summary:
        return True
    if explicit_no_summary:
        return False
    return not _is_tty()


class StoreOnce(argparse.Action):
    """Store one value and refuse a repeated option instead of dropping a value."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            raise argparse.ArgumentError(self, "given more than once")
        setattr(namespace, self.dest, values)


def resolve_max_chars(args: argparse.Namespace, summary: bool) -> int | None:
    """Resolve effective --max-chars: explicit flag > HA_CLI_MAX_CHARS env > default.

    Returns None when no cap should apply. ``--max-chars 0`` always disables.
    """
    explicit = getattr(args, "max_chars", None)
    if explicit is not None:
        return explicit if explicit > 0 else None

    env_val, _warning = get_env_int("HA_CLI_MAX_CHARS", 0)
    if env_val > 0:
        return env_val

    if summary:
        return DEFAULT_SUMMARY_MAX_CHARS
    return None


def add_output_shape_args(
    parser: argparse.ArgumentParser,
    *,
    first: bool = True,
    pick: bool = True,
    max_chars: bool = True,
) -> None:
    """Attach the standard token-reduction flags to *parser*."""
    if first:
        parser.add_argument(
            "--first",
            metavar="N",
            type=positive_int,
            help="Keep only the first N items",
        )
    if pick:
        parser.add_argument(
            "--pick",
            action=StoreOnce,
            metavar="FIELDS",
            help="Keep only specified JSON keys (comma-separated)",
        )
    if max_chars:
        parser.add_argument(
            "--max-chars",
            metavar="N",
            type=non_negative_int,
            help=(
                "Truncate compact JSON above N characters "
                f"(0 disables; default {DEFAULT_SUMMARY_MAX_CHARS} in summary)"
            ),
        )


def add_summary_args(parser: argparse.ArgumentParser) -> None:
    """Attach the standard --summary / --no-summary mutually-independent flags.

    Both flags use ``store_true``; ``resolve_summary()`` handles the
    both-set conflict at resolution time (warns + treats as --summary).
    """
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Compact output; auto-detected when stdout is not a TTY",
    )
    parser.add_argument(
        "--no-summary",
        action="store_true",
        help="Force verbose output even when stdout is piped",
    )


def add_pretty_arg(parser: argparse.ArgumentParser) -> None:
    """Attach the standard ``--pretty`` JSON indentation flag to *parser*."""
    parser.add_argument(
        "--pretty",
        action="store_true",
        help="Pretty-print JSON with indent=2 (default: compact)",
    )


def status_line(
    description: str,
    *,
    passed: bool,
    duration: float | None = None,
    cached: bool = False,
) -> str:
    """Format one validator result as a consistent ``PASS``/``FAIL`` line.

    Shared by summary and verbose output so the two modes cannot drift.
    """
    status = "PASS" if passed else "FAIL"
    if passed and cached:
        suffix = " (cached)"
    elif duration is not None:
        suffix = f" ({duration:.2f}s)"
    else:
        suffix = ""
    return f"{status} {description}{suffix}"


def hide_quoted_yaml(text: str) -> str:
    """Cut the YAML that HA quotes in an error: it can hold resolved secrets.

    A number can be a secret too, such as an alarm code. ``True``, ``False`` and
    ``None`` stay, because ``Got True`` explains an unquoted ``on``.
    """
    # Jinja's own "expected token 'x', got 'y'" is a reason, so step over it.
    text = re.sub(
        r"(expected token '[^']*', got '[^']*')"
        r"|(\. Got |', got )(?!(?:True|False|None)\b).*",
        lambda m: m[1] or f"{m[2]}...",
        text,
    )
    # An input that contains ". Got " has lost its end above, so cut the whole rest.
    return re.sub(r"(?<= with inputs )\{(?:.*\}(?=: )|.*)", "...", text)


def add_config_dir_arg(parser: argparse.ArgumentParser, *, help: str) -> None:
    """Attach the shared ``--config``/``-c`` directory option to a command."""
    parser.add_argument(
        "--config",
        "-c",
        default="config",
        help=help,
    )


@contextlib.contextmanager
def folder_lock(folder: Path) -> Iterator[None]:
    """Let only one command at a time read, change and replace a file in *folder*.

    The lock is on the folder because an atomic write replaces the file itself.
    Native Windows has no ``fcntl`` and NFS cannot lock a folder, so there the
    commands run without a lock.
    """
    if sys.platform == "win32":
        yield
    else:
        lock_fd = os.open(folder, os.O_RDONLY)
        try:
            with contextlib.suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(lock_fd)


def atomic_replace(
    path: Path,
    write_temp: Callable[[Path], None],
    *,
    validate: Callable[[Path], None] | None = None,
    temp_path: Path | None = None,
    temp_prefix: str = "tmp",
    temp_suffix: str = "",
) -> None:
    """Write a sibling temporary file, optionally validate it, then replace *path*.

    The callbacks deliberately own serialization and validation so their exception
    types and return contracts remain with the caller. This helper owns only the
    shared temporary-file, permission, replacement, and cleanup lifecycle.
    A symbolic link stays in place; the file it points to is replaced.
    """
    path = path.resolve()
    tmp_path = temp_path
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    try:
        if tmp_path is None:
            with tempfile.NamedTemporaryFile(
                dir=path.parent,
                prefix=temp_prefix,
                suffix=temp_suffix,
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
        write_temp(tmp_path)
        if mode is not None:
            tmp_path.chmod(mode)
        if validate is not None:
            validate(tmp_path)
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def atomic_write_text(path: Path, content: str) -> bool:
    """Write *content* to *path* atomically via temp file + ``os.replace``.

    Writes to a sibling temp file, flushes, fsyncs, then atomically renames into
    place. Returns ``True`` on success. On ``OSError``, warns to stderr, cleans up
    the temp file, and returns ``False``.

    The temp file is named after the file and this process (e.g. ``foo.json`` →
    ``foo.json.4711.tmp``), so that two processes never share it.
    """
    path = path.resolve()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")

    def write_temp(temp_path: Path) -> None:
        with temp_path.open("w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

    try:
        atomic_replace(
            path,
            write_temp,
            temp_path=tmp,
        )
        return True
    except OSError as e:
        print(f"WARN: failed to write {path}: {e}", file=sys.stderr)
        return False


class HARequestError(Exception):
    """Raised when a Home Assistant REST API request fails."""


class MissingTokenError(HARequestError):
    """Raised when ``HA_TOKEN`` is not set in the environment or ``.env``.

    Subclasses :class:`HARequestError` so existing ``except HARequestError``
    catchers continue to work — only callers that want to distinguish the
    token-missing case need the narrower type.
    """


class HAAuthError(HARequestError):
    """Raised when Home Assistant refuses the token, or the token is malformed."""


def fail_stderr(msg: str) -> int:
    """Print ``ERROR: <msg>`` to stderr and return exit code 1."""
    print(f"ERROR: {msg}", file=sys.stderr)
    return 1
