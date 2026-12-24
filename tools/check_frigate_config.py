"""Check that a Frigate config loads with ruamel.yaml, the YAML loader Frigate uses."""

import sys
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.error import MarkedYAMLError, YAMLError


def main(argv: list[str] | None = None) -> int:
    """Return 0 when the file is a readable YAML mapping without repeated keys."""
    path = Path((sys.argv[1:] if argv is None else argv)[0])
    try:
        data = YAML().load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, YAMLError) as e:
        # Never print the error text: for a repeated key it quotes both values,
        # and those can contain camera passwords.
        mark = e.problem_mark if isinstance(e, MarkedYAMLError) else None
        where = f":{mark.line + 1}" if mark else ""
        print(f"ERROR: {path}{where}: {type(e).__name__}", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print(f"ERROR: {path}: expected a mapping", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
