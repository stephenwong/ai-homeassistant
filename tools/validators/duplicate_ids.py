"""Duplicate automation ID detector for Home Assistant configuration files.

Checks every automation for duplicate ``id`` values (which silently break
triggering and UI customization), also across packages and included files.
Checks automations.yaml for missing and non-text ``id`` fields.
Also checks automations.yaml and scripts.yaml for repeated mapping keys (M10b).
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from tools.validators.base import HAYamlLoader, ValidatorBase, is_include_tag


class _DupKeyLoader(HAYamlLoader):
    """SafeLoader that raises on duplicate mapping keys.

    Used to detect keys that are written twice in one mapping, where PyYAML's
    ``safe_load`` silently keeps the last entry on collision.
    """

    def __init__(self, stream: Any) -> None:
        """Remember the mapping nodes whose keys were already checked."""
        super().__init__(stream)
        self._checked_nodes: set[int] = set()

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        """Check the keys as written, before ``<<`` rewrites ``node.value``.

        PyYAML calls this again on nodes that it has already rewritten, so each
        node is checked once. Do not move the check to ``compose_mapping_node``:
        the C parser never calls that method.
        """
        if id(node) not in self._checked_nodes:
            self._checked_nodes.add(id(node))
            seen: set = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    continue
                if key_node.tag == "tag:yaml.org,2002:value":
                    key = key_node.value  # PyYAML makes a plain "=" text only later
                else:
                    key = self.construct_object(key_node)
                try:
                    duplicate = key in seen
                except TypeError:
                    continue
                if duplicate:
                    raise yaml.constructor.ConstructorError(
                        None,
                        None,
                        f"duplicate key: {key!r}",
                        key_node.start_mark,
                    )
                seen.add(key)
        super().flatten_mapping(node)


class DuplicateIDValidator(ValidatorBase):
    """Validates that no two automations share the same ``id``."""

    validator_name = "Duplicate automation IDs"

    def __init__(
        self, config_dir: str = "config", quiet: bool = False, summary: bool = False
    ):
        """Initialize the validator and its store of loaded files."""
        super().__init__(config_dir, quiet=quiet, summary=summary)
        self._loaded: dict[Path, tuple[Any, bool]] = {}

    def file_deps(self) -> list[str]:
        return [
            "automations.yaml",
            "scripts.yaml",
            "configuration.yaml",
            *self.included_file_deps(),
        ]

    def _load_once(self, path: Path) -> tuple[Any, bool]:
        """Load a file at most once, so that its errors are reported once."""
        if path not in self._loaded:
            self._loaded[path] = self.load_yaml_checked(path)
        return self._loaded[path]

    def _check_automations(self, automations: list, source: str) -> bool:
        """Walk a parsed automations list; flag duplicates and missing IDs.

        Args:
            automations: Parsed list of automation dictionaries.
            source: Label for error messages (e.g. file path).

        Returns:
            True when there are no duplicate-ID errors. Missing IDs are
            warnings and do not change the return value.
        """
        all_valid = True
        seen: dict[str, list[int]] = {}
        missing = 0

        for i, automation in enumerate(automations):
            if is_include_tag(automation):
                continue
            if not isinstance(automation, dict):
                self.errors.append(f"{source}: Automation {i} must be a dictionary")
                all_valid = False
                continue

            aid = automation.get("id")
            if aid is None:
                missing += 1
                alias = automation.get("alias", f"#{i}")
                self.warnings.append(f"{source}: Automation '{alias}' missing 'id'")
            else:
                if not isinstance(aid, str):
                    self.errors.append(
                        f"{source}: Automation {i} id {aid} must be a quoted string"
                    )
                    all_valid = False
                seen.setdefault(str(aid), []).append(i)

        for aid, indices in seen.items():
            if len(indices) > 1:
                aliases = [automations[i].get("alias", "<no alias>") for i in indices]
                self.errors.append(
                    f"{source}: Duplicate automation id '{aid}' at positions {indices} "
                    f"(aliases: {aliases})"
                )
                all_valid = False

        if missing:
            self.info.append(f"{source}: {missing} automation(s) missing 'id'")

        return all_valid

    def _check_dup_keys(self, file_path: Path) -> bool:
        """Check one YAML file for keys that are written twice in a mapping.

        PyYAML ``safe_load`` silently dedupes, so we use a key-aware loader.
        """
        if not file_path.exists():
            return True
        try:
            with file_path.open(encoding="utf-8") as f:
                yaml.load(f, Loader=_DupKeyLoader)
        except yaml.constructor.ConstructorError as e:
            line = f":{e.problem_mark.line + 1}" if e.problem_mark else ""
            self.errors.append(f"{file_path}{line}: {e.problem}")
            return False
        except (OSError, ValueError, TypeError, yaml.YAMLError) as e:
            self.errors.append(f"{file_path}: failed to parse: {e}")
            return False
        return True

    def _follow(self, value: Any, source: Path) -> Iterator[tuple[Any, Path]]:
        """Yield *value*, or what its include tag loads, with the file it is in."""
        if not is_include_tag(value):
            yield value, source
            return
        for path in self.include_targets(value, source):
            data, ok = self._load_once(path)
            if ok:
                yield from self._follow(data, path)

    def _packages(self, value: Any, source: Path) -> Iterator[tuple[Any, Path]]:
        """Yield every package below ``homeassistant: packages:`` with its file."""
        for data, path in self._follow(value, source):
            if is_include_tag(value) and value.split()[0] == "!include_dir_named":
                yield data, path  # each file is one package
            elif isinstance(data, dict):
                for package in data.values():
                    yield from self._follow(package, path)

    def _automation_ids(self, config: Any, source: Path) -> Iterator[tuple[str, Path]]:
        """Yield the id and file of each automation in a configuration or package."""
        if not isinstance(config, dict):
            return
        for key, block in config.items():
            if str(key).split(" ")[0] != "automation":
                continue
            for data, path in self._follow(block, source):
                for entry in data if isinstance(data, list) else [data]:
                    for item, item_path in self._follow(entry, path):
                        if isinstance(item, dict) and item.get("id") is not None:
                            yield str(item["id"]), item_path

    def _check_ids_across_files(self) -> bool:
        """Report an automation id that is used again in another place."""
        config_file = self.config_dir / "configuration.yaml"
        if not config_file.exists():
            return True
        err_before = len(self.errors)
        config, _ok = self._load_once(config_file)
        blocks = [(config, config_file)]
        if isinstance(config, dict):
            for core, path in self._follow(config.get("homeassistant"), config_file):
                if isinstance(core, dict):
                    blocks.extend(self._packages(core.get("packages"), path))

        files: dict[str, list[Path]] = {}
        for block, source in blocks:
            for aid, path in self._automation_ids(block, source):
                files.setdefault(aid, []).append(path)
        for aid, paths in files.items():
            # _check_automations() reports an id repeated only in automations.yaml.
            if len(paths) > 1 and set(paths) != {self.config_dir / "automations.yaml"}:
                names = ", ".join(str(p.relative_to(self.config_dir)) for p in paths)
                self.errors.append(f"Duplicate automation id '{aid}' in {names}")
        return len(self.errors) == err_before

    def _validate(self) -> bool:
        """Run duplicate-ID and duplicate-key detection."""
        automations_file = self.config_dir / "automations.yaml"
        ok_auto = True
        if automations_file.exists():
            data, ok = self._load_once(automations_file)
            if not ok:
                ok_auto = False
            elif data is None or is_include_tag(data):
                pass  # empty file, or its automations are in other files
            elif not isinstance(data, list):
                self.errors.append(
                    f"{automations_file}: Automations must be a list, "
                    f"got {type(data).__name__}"
                )
                ok_auto = False
            else:
                ok_auto = self._check_automations(data, str(automations_file))
                ok_auto = self._check_dup_keys(automations_file) and ok_auto

        ok_scripts = self._check_dup_keys(self.config_dir / "scripts.yaml")
        ok_files = self._check_ids_across_files()
        return ok_auto and ok_scripts and ok_files


def main() -> int:
    """Run duplicate automation ID validation from command line."""
    return DuplicateIDValidator.run_cli("Detect duplicate and missing automation IDs.")


if __name__ == "__main__":
    raise SystemExit(main())
