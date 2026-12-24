"""``trace`` subcommand: fetch Home Assistant automation traces via WebSocket."""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Collection
from datetime import UTC, datetime
from typing import cast

from tools.common import (
    HARequestError,
    add_output_shape_args,
    add_pretty_arg,
    add_summary_args,
    fail_stderr,
    is_valid_entity_id,
    resolve_max_chars,
    resolve_summary,
)
from tools.ha.client import HAClient, HAWSClient
from tools.output_shape import (
    JSONValue,
    apply_output_shape,
    print_json,
    truncate_dict_by_key_size,
)


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    """Wire the ``trace`` subparser."""
    parser = subparsers.add_parser(
        "trace",
        help="Fetch Home Assistant automation traces.",
        description=(
            "Fetch automation trace data from Home Assistant via WebSocket. "
            "With an entity_id, shows the trace for that automation; "
            "without one, lists all available traces."
        ),
    )
    parser.add_argument(
        "entity_id",
        nargs="?",
        default=None,
        help="Automation entity ID (e.g. automation.morning_routine)",
    )
    add_output_shape_args(parser)
    add_pretty_arg(parser)
    add_summary_args(parser)
    parser.set_defaults(func=run)


def _validate_args(args: argparse.Namespace) -> int | None:
    """Validate CLI args. Returns ``1`` on error, ``None`` otherwise."""
    if args.entity_id is not None and not is_valid_entity_id(args.entity_id):
        return fail_stderr(f"Invalid entity_id: {args.entity_id!r}")
    if args.entity_id is not None and not args.entity_id.startswith("automation."):
        return fail_stderr(f"trace supports only automations, got {args.entity_id!r}")
    if args.first is not None and args.first < 1:
        return fail_stderr("--first must be >= 1")
    if args.entity_id and args.first is not None:
        print(
            "WARN: --first is ignored when fetching a single automation trace",
            file=sys.stderr,
        )
    return None


class _TraceNotFoundError(Exception):
    """Raised when an automation has no trace-list entries."""


def _trace_timestamp_key(value: object) -> float:
    """Return a timezone-normalized sort key for a trace timestamp."""
    if not isinstance(value, str):
        return float("-inf")
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return float("-inf")
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC).timestamp()


def _trace_start(trace: dict) -> object:
    """Extract a trace start value from dict- or string-shaped timestamps."""
    timestamp = trace.get("timestamp")
    if isinstance(timestamp, dict):
        return timestamp.get("start")
    return timestamp


def _runs_first_key(trace: dict) -> tuple[bool, float]:
    """Sort key for ``reverse=True``: real runs before non-runs, newest first."""
    return (
        not trace.get("not_triggered"),
        _trace_timestamp_key(_trace_start(trace)),
    )


def _validate_trace_list_response(data: object) -> list:
    """Validate the top-level shape of a ``trace/list`` response."""
    if not isinstance(data, list):
        raise HARequestError("Invalid trace/list response")
    return data


def _fetch_single_trace(ws_client: HAWSClient, entity_id: str) -> dict:
    """Resolve an automation entity and fetch its newest trace run."""
    entity_short = entity_id.split(".", 1)[1]
    lookup_note = ""
    try:
        with HAClient.from_env() as rest_client:
            state = rest_client.get_json(f"/api/states/{entity_id}")
        attributes = state.get("attributes") if isinstance(state, dict) else {}
        raw_id = attributes.get("id") if isinstance(attributes, dict) else None
    except HARequestError as e:
        item_id = entity_short
        lookup_note = f" (entity lookup failed: {e})"
    else:
        # Raised outside the ``try``: the handler above must not catch it.
        if raw_id is None or not str(raw_id).strip():
            raise HARequestError(
                f"{entity_id} has no id, so Home Assistant stores no traces for it"
            )
        item_id = str(raw_id)

    traces = _validate_trace_list_response(
        ws_client.command("trace/list", domain="automation", item_id=item_id)
    )
    traces = [trace for trace in traces if isinstance(trace, dict)]
    matching = [trace for trace in traces if str(trace.get("item_id")) == item_id]
    if not matching:
        raise _TraceNotFoundError(f"No traces found for {entity_id}{lookup_note}")
    newest = max(matching, key=lambda trace: _trace_timestamp_key(_trace_start(trace)))
    matching.sort(key=_runs_first_key, reverse=True)
    latest = matching[0]
    latest_item_id = latest.get("item_id")
    latest_run_id = latest.get("run_id")
    if not isinstance(latest_item_id, str) or not isinstance(latest_run_id, str):
        raise HARequestError("Invalid trace/list entry")
    data = ws_client.command(
        "trace/get",
        domain="automation",
        item_id=latest_item_id,
        run_id=latest_run_id,
    )
    if not isinstance(data, dict):
        raise HARequestError("Invalid trace/get response")
    if lookup_note:
        # The entity name can also be the id of a different automation.
        print(
            f"WARN: showing the trace stored under id {item_id!r}{lookup_note}",
            file=sys.stderr,
        )
    if newest.get("not_triggered") and not latest.get("not_triggered"):
        print(
            "# showing the last run; a newer trigger evaluation at "
            f"{_trace_start(newest)} did not fire",
            file=sys.stderr,
        )
    return data


def _picked_fields(args: argparse.Namespace) -> set[str]:
    """Return the field names given to ``--pick``."""
    return {name.strip() for name in (args.pick or "").split(",") if name.strip()}


def _summarize_trace_list(
    traces: list[dict], picked: Collection[str] = ()
) -> list[dict]:
    """Project, sort, deduplicate, and count a trace-list response.

    Entries marked ``not_triggered`` are evaluations that did not fire. They sort
    after real runs and are not counted. Fields in *picked* survive the projection.
    """
    compact = [
        {
            "item_id": trace.get("item_id"),
            "state": trace.get("state"),
            "trigger": trace.get("trigger"),
            "timestamp": _trace_start(trace),
            **({"not_triggered": True} if trace.get("not_triggered") else {}),
            **{
                key: trace[key] for key in picked if key in trace and key != "timestamp"
            },
        }
        for trace in traces
        if isinstance(trace, dict)
    ]
    compact.sort(key=_runs_first_key, reverse=True)

    seen: dict[str, dict] = {}
    run_counts: Counter[str] = Counter()
    for entry in compact:
        raw_item_id = entry.get("item_id")
        item_id = raw_item_id if isinstance(raw_item_id, str) else ""
        if not entry.get("not_triggered"):
            run_counts[item_id] += 1
        if item_id not in seen:
            seen[item_id] = entry

    data = list(seen.values())
    for entry in data:
        raw_item_id = entry.get("item_id")
        item_id = raw_item_id if isinstance(raw_item_id, str) else ""
        runs = run_counts.get(item_id, 1)
        if runs > 1:
            entry["runs"] = runs
    return data


def _fetch_data(
    ws_client: HAWSClient,
    args: argparse.Namespace,
) -> dict | list:
    """Fetch and validate trace data without rendering CLI errors."""
    if args.entity_id:
        return _fetch_single_trace(ws_client, args.entity_id)
    return _validate_trace_list_response(
        ws_client.command("trace/list", domain="automation")
    )


def _shape_single_entity_data(
    data: dict,
    args: argparse.Namespace,
    summary: bool,
) -> dict:
    """Apply summary-mode stripping, max-chars cap, and pick to single-entity data."""
    compact = summary and not args.pretty
    long_fields = {"config", "blueprint_inputs"}
    picked_long_fields = long_fields & _picked_fields(args)
    if compact:
        stripped = long_fields - picked_long_fields
        data = {k: v for k, v in data.items() if k not in stripped}
        if isinstance(data.get("trace"), dict):
            data["trace"] = _prune_trace_entries(data["trace"])

    # The default limit is meant for a trace without its config. An explicit
    # --max-chars and HA_CLI_MAX_CHARS always apply.
    max_chars = resolve_max_chars(args, compact and not picked_long_fields)
    if args.pick:
        projected = apply_output_shape(data, pick=args.pick)
        if isinstance(projected, dict):
            data = projected

    if max_chars is not None:
        data = _cap_trace_dict(data, max_chars)
        _report_truncation(data, max_chars)

    return cast(dict[str, JSONValue], data)


def _report_truncation(data: dict, max_chars: int) -> None:
    """Say on stderr what the size limit removed and whether it was met."""
    detail = ""
    if data.get("_truncated") is True:
        kind = "steps" if "dropped_steps" in data else "keys"
        dropped = len(data[f"dropped_{kind}"])
        total = dropped + len(data[f"kept_{kind}"])
        detail = f" (dropped {dropped}/{total} {kind})"
    size = len(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
    if size > max_chars:
        print(
            f"# trace could not be cut to {max_chars} chars, "
            f"it has {size} chars{detail}",
            file=sys.stderr,
        )
    elif detail:
        print(f"# trace truncated to ~{max_chars} chars{detail}", file=sys.stderr)


def _shape_list_data(
    data: list,
    args: argparse.Namespace,
    summary: bool,
) -> list:
    """Apply output shaping (--first, --pick, --max-chars) to list data."""
    if summary and not args.pretty:
        data = _summarize_trace_list(data, _picked_fields(args))
    shaped = apply_output_shape(
        cast(list[JSONValue], data),
        first=args.first,
        pick=args.pick,
        max_chars=resolve_max_chars(args, summary),
    )
    return cast(list[JSONValue], shaped)


def run(args: argparse.Namespace) -> int:
    """Entry point for the ``trace`` subcommand. Returns exit code."""
    summary = resolve_summary(args)

    err = _validate_args(args)
    if err is not None:
        return err

    try:
        ws_client = HAWSClient.from_env()
    except HARequestError as e:
        return fail_stderr(str(e))

    try:
        data = _fetch_data(ws_client, args)
    except _TraceNotFoundError as e:
        return fail_stderr(str(e))
    except HARequestError as e:
        return fail_stderr(str(e))

    if args.entity_id and isinstance(data, dict):
        data = _shape_single_entity_data(data, args, summary)
    elif isinstance(data, list):
        data = _shape_list_data(data, args, summary)

    print_json(data, pretty=args.pretty)
    return 0


def _strip_state_attributes(value: object) -> object:
    """Drop ``attributes`` from every entity-state dict at any depth."""
    if isinstance(value, dict):
        is_state = "entity_id" in value and "state" in value
        return {
            key: _strip_state_attributes(item)
            for key, item in value.items()
            if not (is_state and key == "attributes")
        }
    if isinstance(value, list):
        return [_strip_state_attributes(item) for item in value]
    return value


def _project_changed_variables(changed_variables: dict) -> dict:
    """Project entity-state values without their large ``attributes`` blobs."""
    return {
        key: _strip_state_attributes(item) for key, item in changed_variables.items()
    }


def _prune_step_entry(entry: dict) -> dict:
    """Project changed_variables inside a single trace step entry."""
    cv = entry.get("changed_variables")
    if isinstance(cv, dict):
        return {
            **entry,
            "changed_variables": _project_changed_variables(cv),
        }
    return entry


def _prune_trace_entries(trace: dict) -> dict:
    """Drop ``.attributes`` from all entity-state dicts within changed_variables.

    Strips the ``attributes`` key from *every* entity-state dict at any depth of
    ``changed_variables`` (not just ``this``), keeping ``entity_id`` and
    ``state`` for debugging context.  These entity-state attributes blobs
    are the dominant contributor to trace size in complex automations.

    Defensive against malformed entries (non-list values, missing keys).
    Mutates nothing — returns a new dict.
    """
    pruned: dict = {}
    for step_key, entries in trace.items():
        if not isinstance(entries, list):
            pruned[step_key] = entries
            continue
        pruned[step_key] = [
            _prune_step_entry(entry) if isinstance(entry, dict) else entry
            for entry in entries
        ]
    return pruned


def _cap_trace_dict(data: dict, max_chars: int) -> dict:
    """Drop largest trace step keys until serialized dict fits within *max_chars*.

    Thin wrapper over :func:`truncate_dict_by_key_size` configured for the
    trace use case: candidate keys live under ``data["trace"]``, top-level
    fields are preserved, the marker uses ``dropped_steps`` / ``kept_steps``
    field names, and at least one step is always kept. Without a ``trace``
    dict (``--pick``), top-level keys are the candidates, as for ``curl``.
    """
    if not isinstance(data.get("trace"), dict):
        return truncate_dict_by_key_size(data, max_chars)
    return truncate_dict_by_key_size(
        data,
        max_chars,
        target_key="trace",
        dropped_key_name="dropped_steps",
        kept_key_name="kept_steps",
        preserve_min=1,
    )
