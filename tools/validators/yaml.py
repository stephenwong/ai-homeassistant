"""YAML syntax validator for Home Assistant configuration files."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from tools.validators.base import ValidatorBase, is_include_tag

_DEPRECATED_CONFIGURATION_KEYS = ("discovery", "introduction")

# Files that no include tag names. Only their syntax is checked.
_SYNTAX_ONLY_PATTERNS = ("blueprints/**/*.yaml", "zigbee2mqtt/configuration.yaml")


class YAMLValidator(ValidatorBase):
    """Validates YAML syntax and basic structure for Home Assistant files."""

    validator_name = "YAML syntax"

    def __init__(
        self, config_dir: str = "config", quiet: bool = False, summary: bool = False
    ):
        """Initialize the validator and its store of loaded files."""
        super().__init__(config_dir, quiet=quiet, summary=summary)
        self._payloads: dict[Path, Any] = {}

    def file_deps(self) -> list[str]:
        return [*super().file_deps(), *_SYNTAX_ONLY_PATTERNS]

    def _follow_item(self, value: Any, source: str) -> Any:
        """Return *value*, or what its include tag loads (None if unreadable)."""
        if not is_include_tag(value):
            return value
        for path in self.include_targets(value, Path(source)):
            return self._payloads.get(path)
        return None

    def validate_yaml_syntax(self, file_path: Path) -> bool:
        """Validate YAML syntax of a single file."""
        _, ok = self.load_yaml_checked(file_path)
        return ok

    def validate_configuration_structure(self, file_path: Path, data: Any) -> bool:
        """Validate basic Home Assistant configuration.yaml structure."""
        if file_path.name != "configuration.yaml":
            return True

        if not isinstance(data, dict):
            self.errors.append(f"{file_path}: Configuration must be a dictionary")
            return False

        # Check for common configuration issues
        if "homeassistant" not in data:
            self.warnings.append(f"{file_path}: Missing 'homeassistant' section")
        elif (
            data.get("homeassistant") is not None
            and not isinstance(data.get("homeassistant"), dict)
            and not is_include_tag(data.get("homeassistant"))
        ):
            self.warnings.append(
                f"{file_path}: 'homeassistant' section should be a dictionary"
            )

        # Check for deprecated keys
        for key in _DEPRECATED_CONFIGURATION_KEYS:
            if key in data:
                self.warnings.append(f"{file_path}: '{key}' is deprecated")

        return True

    def check_automations_structure(self, automations: list, source: str) -> bool:
        """Validate parsed automations list structure.

        Args:
            automations: Parsed list of automation dictionaries.
            source: Label for error messages (e.g. file path).

        Returns:
            True if all automations are structurally valid.
        """
        all_valid = True
        for i, item in enumerate(automations):
            automation = self._follow_item(item, source)
            if automation is None and item is not None:
                continue  # a missing or broken included file is reported elsewhere
            if not isinstance(automation, dict):
                self.errors.append(f"{source}: Automation {i} must be a dictionary")
                all_valid = False
                continue

            blueprint_valid = self._check_optional_blueprint(
                automation, f"{source}: Automation {i}"
            )
            if not blueprint_valid:
                all_valid = False
            elif "use_blueprint" not in automation:
                for singular, plural in (
                    ("trigger", "triggers"),
                    ("condition", "conditions"),
                    ("action", "actions"),
                ):
                    if singular in automation and plural in automation:
                        self.errors.append(
                            f"{source}: Automation {i} has both '{singular}' "
                            f"and '{plural}'; use only '{plural}'"
                        )
                        all_valid = False
                for singular, plural in (
                    ("trigger", "triggers"),
                    ("action", "actions"),
                ):
                    key = singular if singular in automation else plural
                    if key not in automation:
                        self.errors.append(
                            f"{source}: Automation {i} missing '{singular}' "
                            f"or '{plural}'"
                        )
                        all_valid = False

            if "alias" not in automation:
                self.warnings.append(
                    f"{source}: Automation {i} missing 'alias' (recommended)"
                )

        return all_valid

    def check_scripts_structure(self, scripts: dict, source: str) -> bool:
        """Validate parsed scripts dict structure.

        Args:
            scripts: Parsed dict mapping script names to configs.
            source: Label for error messages (e.g. file path).

        Returns:
            True if all scripts are structurally valid.
        """
        all_valid = True
        for script_name, body in scripts.items():
            script_config = self._follow_item(body, source)
            if script_config is None and body is not None:
                continue  # a missing or broken included file is reported elsewhere
            if not isinstance(script_config, dict):
                self.errors.append(
                    f"{source}: Script '{script_name}' must be a dictionary"
                )
                all_valid = False
                continue

            blueprint_valid = self._check_optional_blueprint(
                script_config, f"{source}: Script '{script_name}'"
            )
            if not blueprint_valid:
                all_valid = False
            elif (
                "use_blueprint" not in script_config and "sequence" not in script_config
            ):
                self.errors.append(
                    f"{source}: Script '{script_name}' missing required "
                    f"'sequence' or 'use_blueprint'"
                )
                all_valid = False

        return all_valid

    def _check_optional_blueprint(self, config: dict, item_label: str) -> bool:
        """Validate an optional ``use_blueprint`` mapping without extra checks."""
        if "use_blueprint" not in config:
            return True
        if isinstance(config["use_blueprint"], dict) or is_include_tag(
            config["use_blueprint"]
        ):
            return True
        self.errors.append(f"{item_label} 'use_blueprint' must be a dictionary")
        return False

    def _validate_structure_payload(
        self,
        file_path: Path,
        data: Any,
        target_name: str,
        expected_type: type,
        type_label: str,
        checker: Callable[[Any, str], bool],
    ) -> bool:
        """Validate structure payload type and dispatch to checker function."""
        if file_path.name != target_name:
            return True

        if data is None or is_include_tag(data):
            return True  # Empty file or an include tag is valid

        if not isinstance(data, expected_type):
            self.errors.append(f"{file_path}: {type_label}")
            return False

        return checker(data, str(file_path))

    def validate_automations_structure(self, file_path: Path, data: Any) -> bool:
        """Validate automations.yaml structure."""
        return self._validate_structure_payload(
            file_path,
            data,
            target_name="automations.yaml",
            expected_type=list,
            type_label="Automations must be a list",
            checker=self.check_automations_structure,
        )

    def validate_scripts_structure(self, file_path: Path, data: Any) -> bool:
        """Validate scripts.yaml structure."""
        return self._validate_structure_payload(
            file_path,
            data,
            target_name="scripts.yaml",
            expected_type=dict,
            type_label="Scripts must be a dictionary",
            checker=self.check_scripts_structure,
        )

    def _validate(self) -> bool:
        """Validate all YAML files in the config directory."""
        yaml_files = self.get_yaml_files()
        if not yaml_files:
            self.warnings.append("No YAML files found in config directory")
            return True

        all_valid = True
        err_before = len(self.errors)
        self._payloads = dict(self._iter_yaml_payloads(yaml_files))
        for file_path, data in self._payloads.items():
            if file_path.parent != self.config_dir:
                continue  # The structure rules go by the names of top-level files
            configuration_valid = self.validate_configuration_structure(file_path, data)
            automations_valid = self.validate_automations_structure(file_path, data)
            scripts_valid = self.validate_scripts_structure(file_path, data)
            all_valid = (
                all_valid
                and configuration_valid
                and automations_valid
                and scripts_valid
            )
        for pattern in _SYNTAX_ONLY_PATTERNS:
            for file_path in sorted(self.config_dir.glob(pattern)):
                self.load_yaml_checked(file_path)
        all_valid = all_valid and len(self.errors) == err_before
        return all_valid


def main() -> int:
    """Run YAML syntax validation from command line."""
    return YAMLValidator.run_cli(
        "Validate YAML syntax for Home Assistant configuration files."
    )


if __name__ == "__main__":
    raise SystemExit(main())
