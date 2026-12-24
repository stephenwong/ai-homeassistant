"""Format one YAML file without replacing it until serialization succeeds."""

import sys
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from tools.common import atomic_replace
from tools.ha.yaml_editor import (
    ValidationError,
    check_comments,
    check_round_trip,
    match_list_layout,
)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("Usage: format_yaml.py <file.yaml>", file=sys.stderr)
        return 2

    path = Path(args[0])
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        print(f"Error reading {path}: {e}", file=sys.stderr)
        return 1

    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 2**31  # ruamel.yaml changes some texts when it wraps them
    try:
        data = yaml.load(content)
    except (YAMLError, ValueError) as e:
        print(f"Error parsing {path}: {e}", file=sys.stderr)
        return 1

    if not data:
        return 0
    match_list_layout(yaml, data)

    def write_temp(temp_path: Path) -> None:
        with temp_path.open("w", encoding="utf-8") as temp:
            yaml.dump(data, temp)

    def check(temp_path: Path) -> None:
        check_round_trip(data, temp_path)
        check_comments(content, temp_path.read_text(encoding="utf-8"))

    try:
        atomic_replace(path, write_temp, validate=check)
    except (YAMLError, IndexError, ValidationError) as e:
        print(f"Error formatting {path}, file left unchanged: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
