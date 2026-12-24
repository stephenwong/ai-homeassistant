"""Entity definition extraction from Home Assistant configuration files.

Extracts which entities are defined by the config itself (groups, input_helpers,
template entities, automations, scripts, scenes, zones) vs. the entity registry.
"""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import yaml

from tools.common import is_valid_entity_id
from tools.validators._storage import _load_storage_data
from tools.validators._templates import is_jinja_template
from tools.validators.base import HAYamlLoader

_OBJECT_ID_RE = re.compile(r"^[a-z0-9_]+$")

_INPUT_HELPER_DOMAINS = (
    "input_boolean",
    "input_number",
    "input_text",
    "input_select",
    "input_datetime",
    "input_button",
    "timer",
    "counter",
    "schedule",
)

_TEMPLATE_ENTITY_DOMAINS = (
    "sensor",
    "binary_sensor",
    "switch",
    "light",
    "number",
    "select",
    "button",
    "alarm_control_panel",
    "climate",
    "cover",
    "device_tracker",
    "event",
    "fan",
    "image",
    "lock",
    "media_player",
    "update",
    "vacuum",
    "water_heater",
    "weather",
)

# Actions that create an entity, and the option that holds its object_id.
_CREATING_ACTIONS = {
    "device_tracker.see": "dev_id",
    "group.set": "object_id",
    "scene.create": "scene_id",
}

# Common sections that create no entity.
_SECTIONS_WITHOUT_ENTITIES = (
    "api",
    "default_config",
    "frontend",
    "history",
    "homekit",
    "http",
    "intent_script",
    "logbook",
    "logger",
    "lovelace",
    "recorder",
    "rest_command",
    "shell_command",
)

# Any other section, such as mqtt, may create entities that the extractor misses.
_READABLE_SECTIONS = frozenset(
    {
        "alert",
        "automation",
        "group",
        "homeassistant",
        "packages",
        "scene",
        "script",
        "template",
        "zone",
        *_INPUT_HELPER_DOMAINS,
        *_SECTIONS_WITHOUT_ENTITIES,
    }
)


class _IncludeLoader(HAYamlLoader):
    """Loader whose include tags hold the path relative to the including file."""


def _make_include_constructor(
    tag: str,
) -> Callable[[yaml.Loader, yaml.ScalarNode], str]:
    """Return a constructor that adds the folder of the open file to the path."""

    def constructor(loader: yaml.Loader, node: yaml.ScalarNode) -> str:
        return f"{tag} {Path(loader.name).parent / loader.construct_scalar(node)}"

    return constructor


for _tag in (
    "!include",
    "!include_dir_list",
    "!include_dir_merge_list",
    "!include_dir_named",
    "!include_dir_merge_named",
):
    _IncludeLoader.add_constructor(_tag, _make_include_constructor(_tag))


class EntityDefinitionExtractor:
    """Extracts entity definitions from HA configuration and storage files.

    Answers: "which entities does the config DEFINE?"

    Shares ``warnings`` and ``info`` lists by reference with the caller
    (typically ReferenceValidator), so appends land on the validator's lists.
    """

    BUILTIN_ENTITIES: ClassVar[frozenset[str]] = frozenset({"sun.sun", "zone.home"})

    def __init__(
        self,
        config_dir: Path,
        storage_dir: Path,
        warnings: list[str],
        info: list[str],
    ):
        self.config_dir = config_dir.resolve()
        self.storage_dir = storage_dir.resolve()
        self.warnings = warnings
        self.info = info
        self._config_defined_entities: set[str] | None = None
        self._restore_entities: set[str] | None = None
        self._yaml_files: dict[Path, Any] = {}
        # Sections that may define any entity, and domains that may have more
        # entities than the extractor finds.
        self._unread_sections: set[str] = set()
        self._unread_domains: set[str] = set()
        # Every file of the configuration, set by the caller.
        self.config_files: list[Path] = []
        # (domain, platform, unique id) -> registered entity id, set by the caller
        # before the first extraction.
        self.registered_ids: dict[tuple[str, str, str], str] = {}
        # Entity id derived from YAML -> entity id that the registry holds instead.
        self.renamed_entities: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Slugify / validation helpers
    # ------------------------------------------------------------------

    @classmethod
    def _slugify_object_id(cls, value: str) -> str:
        """Derive an object_id from a name the way Home Assistant does."""
        # Imported here because it slows the start of every command.
        from homeassistant.util import slugify

        return slugify(value)

    @classmethod
    def _make_entity_id(
        cls,
        domain: str,
        name: str,
        *,
        explicit_id: str | None = None,
    ) -> str | None:
        """Build an entity_id by slugifying *name* (or *explicit_id*)
        and prefixing *domain*.

        Args:
            domain: HA entity domain (e.g. ``"automation"``, ``"scene"``).
            name: Human-readable name to slugify.
            explicit_id: Optional override; when truthy, slugified in place of
                *name*.

        Returns:
            ``f"{domain}.{slug}"`` when slugify yields a non-empty slug,
            else ``None``.
        """
        source = explicit_id or name
        object_id = cls._slugify_object_id(str(source))
        return f"{domain}.{object_id}" if object_id else None

    @classmethod
    def _is_valid_object_id(cls, value: str) -> bool:
        """Check if a string is a valid HA object ID."""
        return bool(_OBJECT_ID_RE.fullmatch(value))

    def possible_sources(self, entity_id: str) -> list[str]:
        """Return the unread sections that may define *entity_id*."""
        domain = entity_id.split(".", 1)[0]
        return sorted(self._unread_sections | (self._unread_domains & {domain}))

    def _registered_or_derived(
        self,
        domain: str,
        unique_id: object,
        derived: str | None,
        platform: str | None = None,
    ) -> str | None:
        """Return the registered entity id of an item, else the *derived* one."""
        if platform is None:
            platform = "homeassistant" if domain == "scene" else domain
        registered = self.registered_ids.get((domain, platform, str(unique_id)))
        if registered is None:
            return derived
        if derived and derived != registered:
            self.renamed_entities[derived] = registered
        return registered

    # ------------------------------------------------------------------
    # Restore state loading
    # ------------------------------------------------------------------

    def load_restore_state_entities(self) -> set[str]:
        """Load entity_ids from restore state storage (diagnostic only).

        Restore state can contain stale entries and is not authoritative.
        Used only for diagnostic warnings.
        """
        if self._restore_entities is not None:
            return self._restore_entities

        restore_file = self.storage_dir / "core.restore_state"
        if not restore_file.exists():
            self._restore_entities = set()
            return self._restore_entities

        try:
            items = _load_storage_data(restore_file)
            if not isinstance(items, list):
                raise ValueError("restore state 'data' must be a list")
        except (OSError, json.JSONDecodeError, ValueError) as e:
            self.warnings.append(f"Failed to load restore state: {e}")
            self._restore_entities = set()
            return self._restore_entities

        entities: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            state = item.get("state")
            if not isinstance(state, dict):
                continue
            entity_id = state.get("entity_id")
            if isinstance(entity_id, str) and is_valid_entity_id(entity_id):
                entities.add(entity_id)

        self._restore_entities = entities
        return self._restore_entities

    # ------------------------------------------------------------------
    # Config-defined entity extraction
    # ------------------------------------------------------------------

    def get_config_defined_entities(self) -> set[str]:
        """Extract entities defined in config files (not in entity registry)."""
        if self._config_defined_entities is not None:
            return self._config_defined_entities

        entities: set[str] = set()
        entities.update(self.BUILTIN_ENTITIES)

        # Load configuration.yaml once; share with both extraction methods that
        # need it.
        config_data = self._load_config_yaml()

        # _extract_from_configuration operates on already-loaded dict data (no I/O).
        # Run it inline instead of submitting to the thread pool.
        config_entities = self._extract_from_configuration(config_data)

        # These small extractions append diagnostics to shared lists. Keep
        # their fixed order so completion cannot reorder output.
        automation_entities = self._extract_automation_entities(config_data)
        script_entities = self._extract_script_entities(config_data)
        scene_entities = self._extract_scene_entities(config_data)
        runtime_entities = self._extract_runtime_entities()
        zone_entities = self._extract_zone_entities(config_data)

        entities.update(config_entities)
        entities.update(automation_entities)
        entities.update(script_entities)
        entities.update(scene_entities)
        entities.update(runtime_entities)
        entities.update(zone_entities)

        self.info.append(
            "Config-defined entities: "
            f"{len(entities)} total "
            f"(builtin={len(self.BUILTIN_ENTITIES)}, "
            f"configuration={len(config_entities)}, "
            f"automations={len(automation_entities)}, "
            f"scripts={len(script_entities)}, "
            f"scenes={len(scene_entities)}, "
            f"runtime={len(runtime_entities)}, "
            f"zones={len(zone_entities)})"
        )

        self._config_defined_entities = entities
        return self._config_defined_entities

    def _is_safe_include_path(self, target: Path) -> bool:
        """Check if *target* is within config_dir, logging a warning if outside."""
        try:
            target.resolve().relative_to(self.config_dir)
            return True
        except ValueError:
            self.warnings.append(
                f"{target}: Include path is outside the config directory"
            )
            return False

    def _load_yaml_glob(self, target: Path) -> list[tuple[Path, Any]]:
        """Load every ``*.yaml`` in the *target* tree (sorted),
        returning ``(path, data)`` pairs. Like Home Assistant, skip hidden files,
        hidden folders and ``secrets.yaml``."""
        loaded: list[tuple[Path, Any]] = []
        for f in sorted(target.rglob("*.yaml")):
            parts = f.relative_to(target).parts
            if f.name == "secrets.yaml" or any(p.startswith(".") for p in parts):
                continue
            if not self._is_safe_include_path(f):
                continue
            data = self._load_yaml_file(f)
            if data is not None:
                loaded.append((f, data))
        return loaded

    def _resolve_include(self, tag_value: object) -> Any:
        """Resolve a ``!include* <path>`` string to merged YAML data, or None.

        Supports the patterns HA users actually split with:
        ``!include``, ``!include_dir_list``, ``!include_dir_merge_list``,
        ``!include_dir_named``, ``!include_dir_merge_named``.
        Returns None if the string is not an include tag or the path is missing.
        """
        if not isinstance(tag_value, str) or not tag_value.startswith("!include"):
            return None
        parts = tag_value.split(maxsplit=1)
        if len(parts) != 2:
            return None
        tag, raw = parts[0], parts[1].strip().rstrip("/")
        target = (self.config_dir / raw).resolve()
        if not self._is_safe_include_path(target):
            return None
        try:
            if tag == "!include":
                if target.is_file():
                    return self._load_yaml_file(target)
                self._record_extraction_warning(target, FileNotFoundError(str(target)))
                return None
            if not target.is_dir():
                self._record_extraction_warning(target, FileNotFoundError(str(target)))
                return None
            if tag == "!include_dir_list":
                return [data for _path, data in self._load_yaml_glob(target)]
            if tag == "!include_dir_merge_list":
                items: list = []
                for _path, data in self._load_yaml_glob(target):
                    if isinstance(data, list):
                        items.extend(data)
                return items
            if tag == "!include_dir_named":
                return {path.stem: data for path, data in self._load_yaml_glob(target)}
            if tag == "!include_dir_merge_named":
                merged: dict = {}
                for _path, data in self._load_yaml_glob(target):
                    if isinstance(data, dict):
                        merged.update(data)
                return merged
        except (OSError, yaml.YAMLError, TypeError, ValueError) as e:
            self._record_extraction_warning(target, e)
            return None
        return None

    def _section(self, config_data: dict, key: str) -> Any:
        """Return a config section, loading it first when it is an include tag."""
        value = config_data.get(key)
        return self._resolve_include(value) if isinstance(value, str) else value

    @staticmethod
    def _labelled_keys(config_data: dict | None, domain: str) -> list[str]:
        """Return the ``domain`` and ``domain <label>`` keys of a config."""
        return [
            key
            for key in config_data or {}
            if isinstance(key, str) and key.split(" ", 1)[0] == domain
        ]

    def _labelled_sections(self, config_data: dict | None, domain: str) -> list[Any]:
        """Return ``domain`` and every ``domain <label>`` section, includes loaded."""
        return [
            self._section(config_data or {}, key)
            for key in self._labelled_keys(config_data, domain)
        ]

    def _load_yaml_file(self, file: Path) -> Any | None:
        """Open+parse a YAML file, recording extraction warnings on parse failure.

        Each file is read once, so a broken file gives one warning.

        Returns the parsed YAML data on success, or ``None`` on failure (after
        appending a warning via :meth:`_record_extraction_warning`). Callers
        handle shape validation (``isinstance(data, list)`` etc.) and the
        missing-file policy (caller-side ``if file.exists():`` guard) themselves
        — this helper does NOT check existence, so a missing file raises
        ``FileNotFoundError`` (a subclass of ``OSError``) and gets a warning.
        """
        if file not in self._yaml_files:
            self._yaml_files[file] = None
            try:
                with file.open(encoding="utf-8") as f:
                    data = yaml.load(f, Loader=_IncludeLoader)
                # The whole file can be one include tag.
                self._yaml_files[file] = (
                    self._resolve_include(data) if isinstance(data, str) else data
                )
            except (OSError, yaml.YAMLError, TypeError, ValueError) as e:
                self._record_extraction_warning(file, e)
        return self._yaml_files[file]

    def _load_config_yaml(self) -> dict | None:
        """Load and parse configuration.yaml once; shared across extraction methods."""
        config_file = self.config_dir / "configuration.yaml"
        if not config_file.exists():
            return None
        data = self._load_yaml_file(config_file)
        return data if isinstance(data, dict) else None

    def _as_dict_list(self, data: Any) -> list[dict]:
        """Normalize a dict, list of dicts, or other payload into a list of dicts.

        A list item that is an include tag is loaded first.
        """
        items = data if isinstance(data, list) else [data]
        loaded = (self._resolve_include(x) if isinstance(x, str) else x for x in items)
        return [x for x in loaded if isinstance(x, dict)]

    def _record_extraction_warning(self, source: Path, error: Exception) -> None:
        """Record entity extraction errors without hiding them."""
        self.warnings.append(
            f"{source}: Failed to extract entity definitions - {error}"
        )

    def _extract_from_configuration(self, config_data: dict | None) -> set[str]:
        """Extract entities defined in configuration.yaml from pre-loaded data."""
        entities: set[str] = set()

        if not isinstance(config_data, dict):
            return entities

        # Imported here because it slows the start of every command.
        from homeassistant.const import Platform

        for key in config_data:
            section = str(key).split(" ", 1)[0]
            if section in _READABLE_SECTIONS:
                continue
            if section in Platform:
                self._unread_domains.add(section)
            else:
                self._unread_sections.add(section)

        # Extract groups, alerts and input helpers
        for input_type in ("group", "alert", *_INPUT_HELPER_DOMAINS):
            section = self._section(config_data, input_type)
            if isinstance(section, dict):
                entities.update(self._keyed_entities(input_type, section))

        # Extract template entities
        for template_data in self._labelled_sections(config_data, "template"):
            for item in self._as_dict_list(template_data):
                entities.update(self._extract_template_entities(item))

        # Extract YAML platforms that name their entity (min_max, group, ...). Home
        # Assistant no longer creates entities from ``platform: template``.
        for domain in _TEMPLATE_ENTITY_DOMAINS:
            for platform_data in self._labelled_sections(config_data, domain):
                for item in self._as_dict_list(platform_data):
                    platform = item.get("platform", "template")
                    if platform != "template":
                        entity_id = self._registered_or_derived(
                            domain,
                            item.get("unique_id"),
                            self._make_entity_id(domain, item.get("name") or ""),
                            str(platform),
                        )
                        if entity_id:
                            entities.add(entity_id)

        # HA packages may be top-level or nested under homeassistant.
        packages = config_data.get("packages")
        if not isinstance(packages, dict):
            homeassistant = self._section(config_data, "homeassistant")
            if isinstance(homeassistant, dict):
                packages = homeassistant.get("packages")
        if isinstance(packages, str):
            packages = self._resolve_include(packages)
        if isinstance(packages, dict):
            for name in packages:
                pkg = self._section(packages, name)
                if isinstance(pkg, dict):
                    entities.update(self._extract_from_configuration(pkg))
                    if self._labelled_keys(pkg, "automation"):
                        entities.update(self._extract_automation_entities(pkg))
                    if self._labelled_keys(pkg, "script"):
                        entities.update(self._extract_script_entities(pkg))
                    if self._labelled_keys(pkg, "scene"):
                        entities.update(self._extract_scene_entities(pkg))
                    entities.update(self._extract_config_zones(pkg))

        return entities

    def _extract_template_entities(self, template_config: Any) -> set[str]:
        """Extract entity names from template configuration.

        Per HA docs: default_entity_id controls automatic entity_id generation.
        unique_id exists to allow changing entity_id in the UI - it's NOT the
        entity_id. Home Assistant puts the unique_id of the section in front of it.
        See: https://www.home-assistant.io/integrations/template/
        """
        entities: set[str] = set()

        if not isinstance(template_config, dict):
            return entities

        if "use_blueprint" in template_config:
            self._unread_sections.add("template")
        section_id = template_config.get("unique_id")
        for entity_type in _TEMPLATE_ENTITY_DOMAINS:
            if entity_type in template_config:
                type_data = self._section(template_config, entity_type)
                for item in self._as_dict_list(type_data):
                    default_entity_id = item.get("default_entity_id")
                    name = item.get("name", "")
                    if not default_entity_id and (
                        not name or is_jinja_template(str(name))
                    ):
                        self._unread_domains.add(entity_type)
                    derived = None
                    if default_entity_id:
                        default_entity_id = str(default_entity_id)
                        if "." in default_entity_id:
                            if is_valid_entity_id(default_entity_id):
                                derived = default_entity_id
                        elif self._is_valid_object_id(default_entity_id):
                            derived = f"{entity_type}.{default_entity_id}"
                    elif name:
                        derived = self._make_entity_id(entity_type, name)
                    unique_id = item.get("unique_id")
                    if section_id and unique_id:
                        unique_id = f"{section_id}-{unique_id}"
                    entity_id = self._registered_or_derived(
                        entity_type, unique_id, derived, "template"
                    )
                    if entity_id:
                        entities.add(entity_id)

        return entities

    def _resolve_config_or_sidecar(
        self,
        config_data: dict | None,
        config_key: str,
        file_name: str,
    ) -> list[Any]:
        """Return the matching config sections, or the sidecar file without any."""
        if self._labelled_keys(config_data, config_key):
            return self._labelled_sections(config_data, config_key)

        sidecar = self.config_dir / file_name
        if sidecar.exists():
            return [self._load_yaml_file(sidecar)]
        return []

    def _extract_named_entities(
        self,
        config_data: dict | None,
        *,
        domain: str,
        config_key: str,
        name_field: str,
        file_name: str,
    ) -> set[str]:
        """Extract entities defined in list-of-dicts configuration files.

        Centralises the resolve-include → file-fallback loop shared by
        automation/scene extraction. An item without *name_field* counts only
        when the registry knows its ``id``.
        """
        entities: set[str] = set()
        for raw in self._resolve_config_or_sidecar(config_data, config_key, file_name):
            for item in self._as_dict_list(raw):
                derived = self._make_entity_id(domain, item.get(name_field) or "")
                entity_id = self._registered_or_derived(domain, item.get("id"), derived)
                if entity_id:
                    entities.add(entity_id)
                else:
                    self._unread_domains.add(domain)
        return entities

    def _extract_automation_entities(self, config_data: dict | None = None) -> set[str]:
        """Extract automation entities from automations.yaml."""
        return self._extract_named_entities(
            config_data,
            domain="automation",
            config_key="automation",
            name_field="alias",
            file_name="automations.yaml",
        )

    def _extract_dictionary_entities(
        self,
        config_data: dict | None,
        *,
        domain: str,
        config_key: str,
        file_name: str,
    ) -> set[str]:
        """Extract entities whose configuration is keyed by object_id."""
        entities: set[str] = set()
        for raw in self._resolve_config_or_sidecar(config_data, config_key, file_name):
            if isinstance(raw, dict):
                entities.update(self._keyed_entities(domain, raw))
        return entities

    def _keyed_entities(self, domain: str, section: dict) -> set[str]:
        """Return the entities of a mapping whose keys are object_ids."""
        entities: set[str] = set()
        for key in section:
            if isinstance(key, str) and self._is_valid_object_id(key):
                entity_id = self._registered_or_derived(domain, key, f"{domain}.{key}")
                if entity_id:
                    entities.add(entity_id)
            else:
                self._unread_domains.add(domain)
        return entities

    def _extract_script_entities(self, config_data: dict | None = None) -> set[str]:
        """Extract script entities from scripts.yaml."""
        return self._extract_dictionary_entities(
            config_data,
            domain="script",
            config_key="script",
            file_name="scripts.yaml",
        )

    def _extract_scene_entities(self, config_data: dict | None = None) -> set[str]:
        """Extract scene entities from scenes.yaml."""
        return self._extract_named_entities(
            config_data,
            domain="scene",
            config_key="scene",
            name_field="name",
            file_name="scenes.yaml",
        )

    def _extract_runtime_entities(self) -> set[str]:
        """Extract entities that actions such as scene.create make at run time.

        Reads every top-level file plus the files that the configuration includes.
        """
        for path in sorted({*self.config_dir.glob("*.y*ml"), *self.config_files}):
            if path.name != "secrets.yaml":
                self._load_yaml_file(path)
        entities: set[str] = set()
        pending: list[Any] = list(self._yaml_files.values())
        visited: set[int] = set()  # an anchor may contain itself
        while pending:
            node = pending.pop()
            if id(node) in visited:
                continue
            visited.add(id(node))
            if isinstance(node, list):
                pending.extend(node)
            elif isinstance(node, dict):
                pending.extend(node.values())
                data = node.get("data")
                for action, option in _CREATING_ACTIONS.items():
                    if action not in (node.get("action"), node.get("service")):
                        continue
                    domain = action.split(".", 1)[0]
                    object_id = data.get(option) if isinstance(data, dict) else None
                    if isinstance(object_id, str) and self._is_valid_object_id(
                        object_id
                    ):
                        entities.add(f"{domain}.{object_id}")
                    else:
                        self._unread_domains.add(domain)
        return entities

    def _extract_config_zones(self, config_data: dict | None) -> set[str]:
        """Extract zones that are written in YAML."""
        entities: set[str] = set()
        for zone in self._as_dict_list(self._section(config_data or {}, "zone")):
            entity_id = self._make_entity_id("zone", zone.get("name") or "")
            if entity_id:
                entities.add(entity_id)
        return entities

    def _extract_zone_entities(self, config_data: dict | None) -> set[str]:
        """Extract zone entities from configuration and storage.

        Zones can be defined in configuration.yaml or via the UI (.storage/core.zone).
        zone.home is handled separately as a built-in entity.
        """
        entities = self._extract_config_zones(config_data)

        # Extract from storage (UI-configured zones)
        zone_storage = self.storage_dir / "core.zone"
        if zone_storage.exists():
            try:
                envelope = _load_storage_data(zone_storage)
                if not isinstance(envelope, dict):
                    raise ValueError("zone storage 'data' must be an object")
                items = envelope.get("items", [])
                if not isinstance(items, list):
                    raise ValueError("zone storage 'items' must be a list")
                for item in items:
                    if isinstance(item, dict):
                        name = item.get("name", "")
                        if isinstance(name, str) and name:
                            entity_id = self._make_entity_id("zone", name)
                            if entity_id:
                                entities.add(entity_id)
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as e:
                self._record_extraction_warning(zone_storage, e)

        return entities
