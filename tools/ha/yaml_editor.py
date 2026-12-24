"""Safe round-trip YAML editing using ruamel.yaml.

Preserves comments, formatting, and key ordering through load/dump cycles.
Works with both list-based (automations.yaml, scenes.yaml) and dict-based
(scripts.yaml) Home Assistant YAML files.
"""

import io
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import (
    CommentedMap,
    CommentedSeq,
    TaggedScalar,
    merge_attrib,
)
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.error import CommentMark, YAMLError
from ruamel.yaml.representer import RoundTripRepresenter
from ruamel.yaml.scalarstring import (
    FoldedScalarString,
    LiteralScalarString,
    ScalarString,
    SingleQuotedScalarString,
)
from ruamel.yaml.tokens import CommentToken

from tools.common import atomic_replace

_HA_RESOLVER = yaml.SafeLoader("")  # YAML 1.1, as Home Assistant reads it


class ValidationError(Exception):
    """Raised when a validation check fails during atomic save."""


def _needs_quotes(text: str) -> bool:
    """Return True if Home Assistant would not read *text* as text without quotes."""
    tag = _HA_RESOLVER.resolve(yaml.ScalarNode, text, (True, False))
    return bool(tag != "tag:yaml.org,2002:str")


class _FileText(str):
    """Text without quotes in a loaded file that is not text for Home Assistant."""


class _Constructor(RoundTripConstructor):
    """Load only such texts as _FileText, because some libraries refuse a subclass."""

    def construct_scalar(self, node: Any) -> Any:
        text = super().construct_scalar(node)
        return _FileText(text) if type(text) is str and _needs_quotes(text) else text


RoundTripRepresenter.add_representer(_FileText, RoundTripRepresenter.represent_str)


def _quote_for_ha(value: Any) -> Any:
    """Quote new strings that YAML 1.1 (Home Assistant) would not read as text.

    Values from a loaded file keep their form, because quotes would change what
    Home Assistant reads: 10:00 is 600 seconds there, but '10:00' is ten hours.
    """
    if isinstance(value, (_FileText, ScalarString)):
        return value
    if isinstance(value, (CommentedMap, CommentedSeq)):
        # Changed in place, because a new dict or list would lose the comments.
        for key in _own_keys(value):
            value[key] = _quote_for_ha(value[key])
        return value
    if isinstance(value, dict):
        return {_quote_for_ha(k): _quote_for_ha(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_quote_for_ha(item) for item in value]
    if isinstance(value, str) and _needs_quotes(value):
        return SingleQuotedScalarString(value)
    return value


def _lists_are_flush(node: Any) -> bool:
    """Return True if no block list is indented deeper than its parent key."""
    if isinstance(node, CommentedMap):
        return all(
            (
                not isinstance(v, CommentedSeq)
                or not v
                or v.fa.flow_style()
                or v.lc.col == node.lc.col
            )
            and _lists_are_flush(v)
            for v in node.values()
        )
    if isinstance(node, CommentedSeq):
        return all(_lists_are_flush(v) for v in node)
    return True


def match_list_layout(writer: YAML, data: Any) -> None:
    """Write lists level with their key only if all of *data* came that way.

    Home Assistant saves its files like that. Every other file gets the indented
    layout, because ruamel.yaml has one setting for all lists.
    """
    root_flush = not isinstance(data, CommentedSeq) or data.lc.col == 0
    if data and root_flush and _lists_are_flush(data):
        writer.indent(mapping=2, sequence=2, offset=0)
    else:
        writer.indent(mapping=2, sequence=4, offset=2)


def _plain(value: Any) -> Any:
    """Reduce loaded YAML to values that compare by content."""
    if isinstance(value, CommentedMap):
        # Keys merged with "<<" are copies that ruamel.yaml does not update.
        own = {_plain(k): _plain(v) for k, v in value.non_merged_items()}
        merged = [_plain(m) for m in getattr(value, merge_attrib, [])]
        return (own, merged) if merged else own
    if isinstance(value, dict):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, TaggedScalar):
        return (str(value.tag), value.value)
    return value


def check_round_trip(data: Any, written: Path) -> None:
    """Raise ValidationError unless *written* still holds *data*."""
    try:
        same = _plain(YAML().load(written.read_text(encoding="utf-8"))) == _plain(data)
    except YAMLError as e:
        raise ValidationError(f"the rewritten YAML cannot be read: {e}") from e
    if not same:
        raise ValidationError("rewriting the YAML would change its values")


def _comments(text: str) -> Counter[str]:
    """Collect the comments of a YAML text, ignoring "#" inside values."""
    lines: list[str] = []
    pos = 0
    for token in yaml.scan(text):
        if isinstance(token, yaml.ScalarToken):
            start, end = token.start_mark.index, token.end_mark.index
            lines += text[pos:start].split("\n")
            if token.style in ("|", ">"):
                lines.append(text[start:end].split("\n", 1)[0])
            pos = end
    lines += text[pos:].split("\n")
    return Counter(line[line.index("#") :].strip() for line in lines if "#" in line)


def check_comments(source: str, written: str) -> None:
    """Raise ValidationError if a comment of *source* is missing in *written*."""
    if "#" not in source:
        return
    try:
        lost = _comments(source) - _comments(written)
    except yaml.YAMLError as e:
        raise ValidationError(f"the rewritten YAML cannot be read: {e}") from e
    if lost:
        raise ValidationError(
            f"rewriting the YAML would delete {lost.total()} comment(s), "
            f"such as '{next(iter(lost))}'"
        )


def _own_keys(node: Any) -> list[Any]:
    """Return the indexes of a list, or the keys of a mapping without merged ones."""
    if isinstance(node, CommentedMap):
        return [key for key, _ in node.non_merged_items()]
    return list(node) if isinstance(node, dict) else list(range(len(node)))


def _key_after(node: Any, key: Any) -> Any:
    """Return the key or index that follows *key*, or None for the last one."""
    keys = _own_keys(node)
    position = keys.index(key) + 1
    return keys[position] if position < len(keys) else None


def _last_key(node: Any) -> Any:
    """Return the last own key, skipping values added at the end since loading."""
    keys, in_file = _own_keys(node), node.lc.data or {}
    for key in reversed(keys):
        if key in in_file:
            return key
        # The index of a list item can have changed since loading.
        if isinstance(node, CommentedSeq) and (
            key in node.ca.items or isinstance(node[key], (CommentedMap, CommentedSeq))
        ):
            return key
    return keys[-1]


def _is_alias(node: Any, key: Any) -> bool:
    """Return True if the file has "*name" at *key*, so the value stands further up."""
    lines = node.lc.data or {}
    if key not in lines:
        return False
    if isinstance(node, CommentedMap):
        return bool(lines[key][2] < lines[key][0])
    above = lines[key - 1][0] if key - 1 in lines else -1
    return bool(lines[key][0] <= max(above, node.lc.line - 1))


def _take_comments_after(node: Any, key: Any) -> list[CommentToken]:
    """Detach the comments below the value of *key*, which ruamel keeps inside it."""
    if not isinstance(node, (CommentedMap, CommentedSeq)):
        return []  # added since the file was loaded
    value, alias = node[key], _is_alias(node, key)
    while (
        isinstance(value, (CommentedMap, CommentedSeq))
        and not alias
        and not value.fa.flow_style()
        and _own_keys(value)
    ):
        if value.ca.end:
            tokens, value.ca.end[:] = value.ca.end[:], []
            return tokens
        node, key = value, _last_key(value)
        value, alias = node[key], _is_alias(node, key)
    slots = node.ca.items.get(key)
    slot = 2 if isinstance(node, CommentedMap) else 0
    # At an alias, ruamel only repeats the comment below the anchor.
    if alias or not slots or slots[slot] is None:
        return []
    token = slots[slot]
    if isinstance(value, (LiteralScalarString, FoldedScalarString)):
        slots[slot] = None
        return [token]
    # The first line is the comment on the line of the value itself.
    own, newline, below = token.value.partition("\n")
    token.value = own + newline
    return [CommentToken(below, CommentMark(0), None)] if below else []


def _put_comments_before(node: Any, key: Any, tokens: list[CommentToken]) -> None:
    """Attach *tokens* above *key*, or at the end of *node* when *key* is None."""
    if not tokens:
        return
    if key is not None:
        value, held = node[key], None
        if isinstance(node, CommentedMap) and isinstance(
            value, (CommentedMap, CommentedSeq)
        ):
            # New slots hide the comments at the key that an added copy holds itself.
            held = value.ca.comment
        slots = node.ca.items.setdefault(key, [None, None, *(held or [None, None])[:2]])
        slots[1] = [*tokens, *(slots[1] or [])]
        return
    # ruamel writes the end comments only when a start comment slot exists. A save
    # adds this same list to that slot, so it must be changed in place.
    node.ca.comment = node.ca.comment or [None, None]
    node.ca.end[:0] = tokens


def _update_entry(data: Any, key: Any, updates: dict) -> None:
    """Merge *updates* into the entry *key* and leave every comment in its place."""
    entry = data[key]
    after_entry = _take_comments_after(data, key)
    for name, value in _quote_for_ha(updates).items():
        # The value of a key merged with "<<" belongs to another entry.
        is_own = name in _own_keys(entry)
        after_value = _take_comments_after(entry, name) if is_own else []
        entry[name] = value
        _put_comments_before(entry, _key_after(entry, name), after_value)
    _put_comments_before(data, _key_after(data, key), after_entry)


def _is_above_entry(token: CommentToken, lines: list[str]) -> bool:
    """Return True if the next line of the file with content has the entry's dash."""
    number = getattr(token.start_mark, "line", None)
    if number is None:
        return True  # an earlier edit moved it here from the entry above
    below = (line.lstrip() for line in lines[number + 1 :])
    return next((t for t in below if t and t[0] != "#"), "-").startswith("-")


def _remove_entry(data: Any, key: Any, source: str) -> None:
    """Delete the entry *key* and keep the comments above and below it."""
    slots = data.ca.items.get(key) or [None, None]
    kept = list(slots[1] or [])
    if isinstance(data, list):
        # A comment on the dash line or below it is in this slot too, but it is
        # part of the entry.
        lines = source.split("\n")
        kept = [t for t in kept if _is_above_entry(t, lines)]
    kept += _take_comments_after(data, key)
    next_key = _key_after(data, key)
    del data[key]
    if isinstance(data, list) and next_key is not None:
        next_key -= 1
    if any("#" in t.value for t in kept):
        _put_comments_before(data, next_key, kept)
    if not data and data.ca.end:
        # ruamel writes only the start comments of an empty list or mapping.
        data.ca.comment[1] = [*(data.ca.comment[1] or []), *data.ca.end]
        data.ca.end.clear()


class YAMLEditor:
    """Load and dump YAML files preserving formatting, comments, and ordering."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._yaml = YAML()
        self._yaml.Constructor = _Constructor
        self._yaml.preserve_quotes = True
        self._yaml.indent(mapping=2, sequence=4, offset=2)
        self._yaml.width = 2**31  # ruamel.yaml changes some texts when it wraps them
        self._data: list | dict | None = None
        self._loaded = False
        self._source = ""
        self._comments = ""

    def load(self) -> Any:
        """Load a YAML file, preserving structure.

        Returns:
            The parsed YAML data (list, dict, or None for empty).
            Raises FileNotFoundError if the path does not exist.
        """
        self._source = self.path.read_text(encoding="utf-8")
        self._data = self._yaml.load(self._source)
        match_list_layout(self._yaml, self._data)
        self._comments = ""
        if self._data is None or self._data == [] or self._data == {}:
            # ruamel.yaml loses the comments of a file without entries.
            self._comments = "".join(
                f"{line[line.index('#') :]}\n"
                for line in self._source.split("\n")
                if "#" in line
            )
            if self._data is not None:
                self._data = type(self._data)()
        self._loaded = True
        return self._data

    def _ensure_loaded(self) -> None:
        """Lazy-load the file if not already loaded.

        If the file does not exist, ``self._data`` stays ``None``.
        """
        if self._loaded:
            return
        try:
            self.load()
        except FileNotFoundError:
            # A missing file is a valid lazy state for new-file additions.
            # Mark the attempted load so repeated read-only operations do not
            # keep hitting the filesystem, while explicit load() still raises.
            self._loaded = True

    def save(self, validator: Callable[[Path], bool] | None = None) -> None:
        """Save in-memory state to the original file, atomically.

        Always writes via temp-file + ``os.replace`` so a crash mid-write never
        truncates the source file. If *validator* is provided it runs on the
        temp file first; failure raises ``ValidationError`` and the original
        is untouched.
        """
        if self._data is None:
            return
        self._atomic_save(validator or (lambda _p: True))

    def _atomic_save(self, validator: Callable[[Path], bool]) -> None:
        """Write to a temp file, validate, then atomically rename."""
        self._check_unedited_comments()

        def write_temp(tmp_path: Path) -> None:
            self.dump(self._data, tmp_path)
            if self._comments:
                body = tmp_path.read_text(encoding="utf-8")
                tmp_path.write_text(self._comments + body, encoding="utf-8")

        def validate_temp(tmp_path: Path) -> None:
            check_round_trip(self._data, tmp_path)
            if not validator(tmp_path):
                raise ValidationError("Atomic save aborted: validation failed")

        atomic_replace(
            self.path,
            write_temp,
            validate=validate_temp,
            temp_prefix=f".{self.path.name}.",
            temp_suffix=".tmp",
        )

    def _check_unedited_comments(self) -> None:
        """Refuse a file whose comments ruamel.yaml loses even without an edit.

        Only the unedited file can be compared, because an edit may delete comments
        on purpose.
        """
        if "#" not in self._source or self._comments:
            return
        unedited = io.StringIO()
        self._yaml.dump(self._yaml.load(self._source), unedited)
        check_comments(self._source, unedited.getvalue())

    def dump(self, data: Any, path: Path | str) -> None:
        """Write YAML data to a file path."""
        path = Path(path)
        with path.open("w", encoding="utf-8") as f:
            self._yaml.dump(data, f)

    def dump_to(self, data: Any, stream: Any) -> None:
        """Write YAML data to an open stream (e.g. sys.stdout)."""
        self._yaml.dump(data, stream)

    # ------------------------------------------------------------------
    # Automation list helpers (automations.yaml and scenes.yaml)
    # ------------------------------------------------------------------

    def _require_shape[T: (list, dict)](
        self, expected_type: type[T], operation: str
    ) -> T:
        """Return loaded data of *expected_type* or raise the stable shape error."""
        self._ensure_loaded()
        if not isinstance(self._data, expected_type):
            raise TypeError(
                f"Cannot {operation} on {self.path.name}: "
                f"expected a {expected_type.__name__}, got "
                f"{type(self._data).__name__}"
            )
        return self._data

    def _require_list(self, operation: str) -> list:
        """Return the loaded list or raise TypeError for another shape."""
        return self._require_shape(list, operation)

    def _require_dict(self, operation: str) -> dict:
        """Return the loaded dict or raise TypeError for another shape."""
        return self._require_shape(dict, operation)

    def _find_automation(self, alias: str, operation: str) -> tuple[list, int]:
        """Return the automation list and the index of its only entry with *alias*."""
        data = self._require_list(operation)
        idx = self.find_automation(alias)
        if idx is None:
            raise ValueError(f"Automation with alias '{alias}' not found")
        ids = [
            item.get("id")
            for item in data
            if isinstance(item, dict) and item.get("alias") == alias
        ]
        if len(ids) > 1:
            raise ValueError(
                f"{len(ids)} automations have the alias '{alias}' (ids: {ids}); "
                "edit the file by hand"
            )
        return data, idx

    def _find_script(self, key: str, operation: str) -> dict:
        """Return a script mapping, or raise its old missing-key error."""
        data = self._require_dict(operation)
        if key not in data:
            raise ValueError(f"Script '{key}' not found")
        return data

    def find_automation(self, alias: str | None) -> int | None:
        """Return the index of an automation by alias, or None if not found."""
        if alias is None:
            return None
        self._ensure_loaded()
        if not isinstance(self._data, list):
            return None
        for i, item in enumerate(self._data):
            if isinstance(item, dict) and item.get("alias") == alias:
                return i
        return None

    def add_automation(self, automation: dict) -> None:
        """Append an automation dict to the list. Does NOT save.

        Raises TypeError if the loaded data is not a list.
        Raises ValueError if an automation with the same alias already exists.
        """
        self._ensure_loaded()
        if self._data is None:
            self._data = CommentedSeq()
        data = self._require_list("add automation")
        alias = automation.get("alias") if isinstance(automation, dict) else None
        if alias is not None and self.find_automation(alias) is not None:
            raise ValueError(f"Automation with alias '{alias}' already exists")
        data.append(_quote_for_ha(automation))

    def add_script(self, key: str, script: dict) -> None:
        """Add a script entry to a dict-based file. Does NOT save.

        Raises TypeError if the loaded data is not a dict.
        Raises ValueError if the key already exists.
        """
        self._ensure_loaded()
        if self._data is None:
            self._data = CommentedMap()
        data = self._require_dict("add script")
        if key in data:
            raise ValueError(f"Script '{key}' already exists")
        data[_quote_for_ha(key)] = _quote_for_ha(script)

    def update_automation(self, alias: str, updates: dict) -> None:
        """Merge updates into an automation found by alias. Does NOT save.

        Raises TypeError if data is not a list.
        Raises ValueError if the alias is not found or not unique, or if a new
        alias is already in use.
        Raises TypeError if the target entry is not a dict.
        """
        data, idx = self._find_automation(alias, "update automation")
        target = data[idx]
        new_alias = updates.get("alias")
        if new_alias != alias and self.find_automation(new_alias) is not None:
            raise ValueError(f"Automation with alias '{new_alias}' already exists")
        self._require_mapping(target, f"Automation '{alias}'")
        _update_entry(data, idx, updates)

    def update_script(self, key: str, updates: dict) -> None:
        """Merge updates into a script entry. Does NOT save.

        Raises TypeError if data is not a dict.
        Raises ValueError if the key is not found.
        Raises TypeError if the target entry is not a dict.
        """
        data = self._find_script(key, "update script")
        self._require_mapping(data[key], f"Script '{key}'")
        _update_entry(data, key, updates)

    @staticmethod
    def _require_mapping(target: object, label: str) -> None:
        """Raise the stable error unless an entry is a mapping."""
        if not isinstance(target, dict):
            raise TypeError(f"{label} is not a dict (got {type(target).__name__})")

    def remove_automation(self, alias: str) -> None:
        """Remove an automation by alias. Does NOT save.

        Raises TypeError if data is not a list.
        Raises ValueError if the alias is not found or not unique.
        """
        data, idx = self._find_automation(alias, "remove automation")
        _remove_entry(data, idx, self._source)

    def remove_script(self, key: str) -> None:
        """Remove a script entry. Does NOT save.

        Raises TypeError if data is not a dict.
        Raises ValueError if the key is not found.
        """
        data = self._find_script(key, "remove script")
        _remove_entry(data, key, self._source)
