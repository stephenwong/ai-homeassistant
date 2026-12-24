"""Shared validator base classes for Home Assistant configuration tools."""

import glob
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import yaml

# Home Assistant reads YAML with the C parser, which accepts tabs as separators.
try:
    from yaml import CSafeLoader as _SafeLoader
except ImportError:
    from yaml import SafeLoader as _SafeLoader  # type: ignore[assignment]


class HAYamlLoader(_SafeLoader):
    """Custom YAML loader that handles Home Assistant specific tags."""

    def __init__(self, stream: Any) -> None:
        """Keep the path of the open file, which the C parser does not store."""
        super().__init__(stream)
        self.name = getattr(stream, "name", "<file>")


_HA_TAGS = [
    "!include",
    "!include_dir_named",
    "!include_dir_merge_named",
    "!include_dir_merge_list",
    "!include_dir_list",
    "!input",
    "!secret",
    "!env_var",
]

_YAML_GLOB_PATTERNS = ("*.yaml", "*.yml")


def format_diagnostics(
    errors: Iterable[str],
    warnings: Iterable[str],
    info: Iterable[str] = (),
) -> str:
    """Format validator diagnostics in their compact, stable order.

    The compact representation is shared by the in-process validator runner
    and validators that provide their own summary output.  The rich headings
    and icons remain the responsibility of :meth:`ValidatorBase.print_results`.
    """
    lines = [*(f"ERROR: {entry}" for entry in errors)]
    lines.extend(f"WARN: {entry}" for entry in warnings)
    lines.extend(f"INFO: {entry}" for entry in info)
    return "\n".join(lines)


def _make_tag_constructor(tag: str) -> Callable[[yaml.Loader, yaml.ScalarNode], str]:
    """Return a constructor that round-trips a HA YAML tag as a plain string."""

    def constructor(loader: yaml.Loader, node: yaml.ScalarNode) -> str:
        return f"{tag} {loader.construct_scalar(node)}"

    return constructor


for _tag in _HA_TAGS:
    HAYamlLoader.add_constructor(_tag, _make_tag_constructor(_tag))


def is_include_tag(value: Any) -> bool:
    """Return whether *value* is the loader's text for an ``!include*`` tag."""
    return isinstance(value, str) and value.startswith("!include")


class ValidatorBase(ABC):
    """Base class for Home Assistant configuration validators."""

    validator_name = "Configuration"

    def __init__(
        self, config_dir: str = "config", quiet: bool = False, summary: bool = False
    ):
        """Initialize the validator with config directory."""
        self.config_dir = Path(config_dir).resolve()
        self.quiet = quiet
        self.summary = summary
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.info: list[str] = []

    def file_deps(self) -> list[str]:
        """Glob patterns (relative to config_dir) for files this validator reads.

        Used by the caching layer to determine when a cached result is stale.
        Subclasses override this to declare their file dependencies.
        """
        return [*_YAML_GLOB_PATTERNS, *self.included_file_deps()]

    def included_file_deps(self) -> list[str]:
        """Return the included files as patterns relative to config_dir."""
        return [
            glob.escape(str(path.relative_to(self.config_dir)))
            for path in self.get_included_files()
        ]

    def get_yaml_files(self) -> list[Path]:
        """Get the top-level YAML files and every file that they include."""
        yaml_files: list[Path] = []
        for pattern in _YAML_GLOB_PATTERNS:
            yaml_files.extend(self.config_dir.glob(pattern))
        return sorted({*yaml_files, *self.get_included_files()})

    def include_targets(self, value: Any, source: Path) -> list[Path]:
        """Return the files inside config_dir that an include tag points to.

        Follows Home Assistant's rules: the path is relative to *source*, the
        folder tags look into subfolders, and they skip ``secrets.yaml`` and
        every name that starts with a dot.
        """
        if not is_include_tag(value):
            return []
        tag, _, raw = value.partition(" ")
        if not raw.strip():
            return []
        target = (source.parent / raw.strip()).resolve()
        if tag == "!include":
            files = [target]
        else:
            files = [
                path
                for path in sorted(target.rglob("*.yaml"))
                if path.name != "secrets.yaml"
                and not any(
                    part.startswith(".") for part in path.relative_to(target).parts
                )
            ]
        return [
            path
            for path in files
            if path.is_file() and path.is_relative_to(self.config_dir)
        ]

    def get_included_files(self) -> list[Path]:
        """Return every file reached from configuration.yaml by include tags."""
        found: set[Path] = set()
        queue = [self.config_dir / "configuration.yaml"]
        while queue:
            source = queue.pop()
            try:
                with source.open(encoding="utf-8") as f:
                    data = yaml.load(f, Loader=HAYamlLoader)
            except OSError, ValueError, TypeError, yaml.YAMLError:
                continue  # load_yaml_checked() reports it
            values = [data]
            visited: set[int] = set()  # an anchor may contain itself
            while values:
                value = values.pop()
                if isinstance(value, dict | list):
                    if id(value) not in visited:
                        visited.add(id(value))
                        values.extend(
                            value.values() if isinstance(value, dict) else value
                        )
                    continue
                for path in self.include_targets(value, source):
                    if path not in found:
                        found.add(path)
                        queue.append(path)
        return sorted(found)

    def iter_yaml_payloads(self) -> Iterator[tuple[Path, Any]]:
        """Yield ``(path, data)`` for each non-secrets YAML file in ``config_dir``.

        Centralises the secrets-skip policy. Load failures (recorded to
        ``self.errors`` by ``load_yaml_checked``) and empty documents
        (``data is None``) are silently skipped — callers should snapshot
        ``len(self.errors)`` before iteration to detect load failures.
        """
        yield from self._iter_yaml_payloads(self.get_yaml_files())

    def _iter_yaml_payloads(
        self, yaml_files: Iterable[Path]
    ) -> Iterator[tuple[Path, Any]]:
        """Yield payloads from a precomputed YAML file list."""
        for fp in yaml_files:
            if fp.name == "secrets.yaml":
                continue
            data, ok = self.load_yaml_checked(fp)
            if not ok or data is None:
                continue
            yield fp, data

    def _try_live(
        self,
        info_prefix: str,
        fn: Callable[[Any], Any],
    ) -> Any | None:
        """Run *fn* against a live HA client, degrading to None on network failure.

        Constructs ``HAClient.from_env()``, passes it to *fn*, and returns
        the result. On ``HARequestError`` or ``OSError`` (DNS, socket, .env
        read, etc.), appends an ``f"{info_prefix} skipped: {e}"`` info line
        and returns None. Centralises the degrade-on-offline policy shared by
        services/templates/stale-sensors validators.
        """
        from tools.common import HARequestError
        from tools.ha.client import HAClient

        try:
            client = HAClient.from_env()
        except (HARequestError, OSError) as e:
            self.info.append(f"{info_prefix} skipped: {e}")
            return None
        try:
            return fn(client)
        except (HARequestError, OSError) as e:
            self.info.append(f"{info_prefix} skipped: {e}")
            return None
        finally:
            client.close()

    def load_yaml_checked(self, file_path: Path) -> tuple[Any, bool]:
        """Load YAML, recording any error to ``self.errors``.

        Returns:
            (data, ok). On failure, data is None, ok is False, and an error
            message has been appended to self.errors. On success ok is True;
            data may be None for an empty document.
        """
        try:
            with file_path.open(encoding="utf-8") as f:
                return yaml.load(f, Loader=HAYamlLoader), True
        except yaml.YAMLError as e:
            self.errors.append(f"{file_path}: YAML syntax error - {e}")
        except UnicodeDecodeError as e:
            self.errors.append(f"{file_path}: Encoding error - {e}")
        except ValueError as e:
            self.errors.append(f"{file_path}: Invalid YAML value - {e}")
        except OSError as e:
            self.errors.append(f"{file_path}: Could not read file - {e}")
        return None, False

    def validate_all(self) -> bool:
        """Template method: ensure config_dir exists, then run _validate()."""
        if not self.config_dir.is_dir():
            self.errors.append(f"Config directory {self.config_dir} does not exist")
            return False
        return self._validate()

    @abstractmethod
    def _validate(self) -> bool:
        """Subclass hook. Override instead of validate_all()."""

    def print_results(self) -> None:
        """Print validation results."""
        if self.quiet and not self.errors:
            return

        sections = (
            ("INFO:", self.info, "INFO:"),
            ("ERRORS:", self.errors, "ERROR:"),
            ("WARNINGS:", self.warnings, "WARN:"),
        )
        for header, items, prefix in sections:
            if items:
                print(header, file=sys.stderr)
                for item in items:
                    print(f"  {prefix} {item}", file=sys.stderr)
                print(file=sys.stderr)

        if not self.errors and not self.warnings:
            print(f"PASS {self.validator_name} is valid!")
        elif not self.errors:
            print(f"PASS {self.validator_name} is valid (with warnings)")
        else:
            print(f"FAIL {self.validator_name} validation failed", file=sys.stderr)

    @classmethod
    def run_cli(
        cls,
        description: str,
        *,
        add_args: Callable[[Any], None] | None = None,
        build_validator_kwargs: Callable[[Any], dict[str, Any]] | None = None,
    ) -> int:
        """Run a validator from CLI arguments and return an exit code.

        Encapsulates the standard validator-script contract: argparse setup,
        construct, ``validate_all()``, ``print_results()``, return ``0`` or ``1``.

        Args:
            description: ``argparse`` description shown in ``--help``.
            add_args: Optional callback ``f(parser) -> None`` to register extra
                arguments (e.g. ``--summary``, ``--quiet``) before ``parse_args``.
            build_validator_kwargs: Optional callback ``f(args) -> dict`` that
                translates parsed args into validator constructor kwargs
                (e.g. ``{"summary": resolve_summary(args), "quiet": args.quiet}``).
                When omitted, no kwargs are passed.

        Returns:
            ``0`` when validation passed, ``1`` when it failed.
        """
        import argparse

        parser = argparse.ArgumentParser(description=description)
        parser.add_argument(
            "config_dir",
            nargs="?",
            default="config",
            help="Path to the config directory (default: config)",
        )
        if add_args is not None:
            add_args(parser)
        args = parser.parse_args()
        kwargs = (
            build_validator_kwargs(args) if build_validator_kwargs is not None else {}
        )
        validator = cls(args.config_dir, **kwargs)
        is_valid = validator.validate_all()
        validator.print_results()
        return 0 if is_valid else 1
