#!/usr/bin/env python3
"""Remove an entity reference from a Home Assistant Lovelace storage file."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from tools.common import atomic_write_text, fail_stderr, folder_lock


def _entity_of(row: Any) -> Any:
    return row.get("entity") if isinstance(row, dict) else row


def _prune(node: Any, target_entity: str) -> int:
    """Drop *target_entity* from every ``entities`` and ``badges`` list under *node*."""
    if isinstance(node, list):
        return sum(_prune(item, target_entity) for item in node)
    if not isinstance(node, dict):
        return 0
    removed = 0
    for key, value in node.items():
        if key in {"entities", "badges"} and isinstance(value, list):
            kept = [row for row in value if _entity_of(row) != target_entity]
            removed += len(value) - len(kept)
            node[key] = kept
        removed += _prune(node[key], target_entity)
    return removed


def _count_left(node: Any, target_entity: str) -> int:
    if isinstance(node, dict):
        node = list(node.values())
    if isinstance(node, list):
        return sum(_count_left(item, target_entity) for item in node)
    return int(node == target_entity)


def remove_entity_from_lovelace(
    data: dict[str, Any], target_entity: str
) -> tuple[dict[str, Any], int]:
    """Remove *target_entity* from all ``entities`` and ``badges`` lists."""
    # Only the dashboard: other storage files also have lists named "entities".
    storage = data.get("data")
    config = storage.get("config") if isinstance(storage, dict) else None
    return data, _prune(config, target_entity)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Remove an entity reference from a Lovelace JSON storage file."
    )
    parser.add_argument("target_file", type=Path, help="Path to Lovelace JSON file")
    parser.add_argument("entity_id", help="Entity ID to remove")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 on success, 1 on error."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 1

    file_path: Path = args.target_file
    target_entity: str = args.entity_id

    if not file_path.is_file():
        return fail_stderr(f"{file_path} does not exist")

    # The write goes to the file behind a symbolic link, so lock the folder there.
    with folder_lock(file_path.resolve().parent):
        return _remove(file_path, target_entity)


def _remove(file_path: Path, target_entity: str) -> int:
    """Read the file, remove the entity and write the file back."""
    try:
        with file_path.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return fail_stderr(f"Error reading JSON from {file_path}: {e}")

    if not isinstance(data, dict):
        return fail_stderr(f"{file_path} is not a Lovelace storage file")

    data, count = remove_entity_from_lovelace(data, target_entity)
    print(f"Removed {count} occurrence(s) of '{target_entity}' from {file_path}")
    if left := _count_left(data, target_entity):
        print(f"WARN: {left} reference(s) left; edit them by hand", file=sys.stderr)

    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if not atomic_write_text(file_path, payload):
        return fail_stderr(f"Failed to write {file_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
