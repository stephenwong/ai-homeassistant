"""Jinja2 template linter for Home Assistant configuration files.

Renders every template string against HA's ``/api/template`` endpoint and
surfaces failures. Degrades to a Jinja syntax check when the HA API is
unreachable.
"""

from typing import Any

import jinja2

from tools.common import HARequestError
from tools.ha.client import HAClient
from tools.validators.base import ValidatorBase, is_include_tag

_RUNTIME_NAMES = frozenset(
    {
        "trigger",
        "this",
        "wait",
        "wait_for_trigger",
        "repeat",
        "condition_result",
        "loop_var",
        "index",
        "index0",
    }
)
_SYNTAX_SIGNATURES = (
    "templatesyntaxerror:",
    "templateassertionerror:",
    "no filter named",
    "no test named",
    "unexpected keyword argument",
)
# Home Assistant never renders these keys of an automation or script entry.
_ENTRY_KEYS = frozenset({"trigger", "triggers", "sequence", "use_blueprint"})
_PLAIN_TEXT_KEYS = frozenset({"alias", "description", "fields"})
# The same marker test as Home Assistant's ``is_template_string``.
_TEMPLATE_MARKERS = ("{{", "{%", "{#")
# The Jinja extensions with own tags that Home Assistant loads.
_OFFLINE_ENV = jinja2.Environment(
    extensions=["jinja2.ext.loopcontrols", "jinja2.ext.do"]
)


class TemplateValidator(ValidatorBase):
    """Lints Jinja2 templates by rendering them against the live HA API."""

    validator_name = "Jinja2 templates"

    def file_deps(self) -> list[str]:
        """Template validation checks live HA render API so caching is never valid."""
        return []

    @staticmethod
    def _is_template(s: str) -> bool:
        return isinstance(s, str) and any(m in s for m in _TEMPLATE_MARKERS)

    @classmethod
    def _collect(cls, data: Any, path: str, out: list[tuple[str, str]]) -> None:
        if isinstance(data, dict):
            # Action data may use the same key names, but with a text as value.
            blocks = [data.get(k) for k in _ENTRY_KEYS]
            is_entry = any(
                isinstance(b, dict | list) or is_include_tag(b) for b in blocks
            )
            plain = _PLAIN_TEXT_KEYS if is_entry else frozenset()
            for k, v in data.items():
                if k in plain:
                    continue
                cls._collect(v, f"{path}.{k}" if path else str(k), out)
        elif isinstance(data, list):
            for i, item in enumerate(data):
                cls._collect(item, f"{path}[{i}]", out)
        elif cls._is_template(data):
            out.append((path, data))

    @staticmethod
    def _render(client: HAClient, template: str) -> tuple[str, str]:
        """Render *template*. Raises HARequestError if HA accepts no requests."""
        resp = client.post("/api/template", json={"template": template})
        if resp.status_code == 200:
            return ("ok", resp.text)
        if resp.status_code == 500:
            # One bad template, such as ``{% break %}`` outside a loop, does this.
            return ("unchecked", "Home Assistant returned HTTP 500")
        if resp.status_code != 400:
            hint = ", check HA_TOKEN" if resp.status_code in (401, 403) else ""
            raise HARequestError(
                f"POST /api/template returned HTTP {resp.status_code}{hint}"
            )
        try:
            payload = resp.json()
            msg = (
                payload.get("message") or resp.text
                if isinstance(payload, dict)
                else resp.text
            )
        except ValueError:
            msg = resp.text
        return ("error", msg or resp.text)

    def _collect_templates(self) -> tuple[list[tuple[str, str]], bool]:
        """Collect unique-candidate templates while preserving YAML diagnostics."""
        found: list[tuple[str, str]] = []
        err_before = len(self.errors)
        for fp, data in self.iter_yaml_payloads():
            self._collect(data, str(fp.relative_to(self.config_dir)), found)
        return found, len(self.errors) == err_before

    def _validate_template(
        self, client: HAClient | None, path: str, template: str
    ) -> bool:
        """Validate one template, using static checks when HA is offline."""
        if client is None:
            try:
                _OFFLINE_ENV.parse(template)
            except jinja2.TemplateSyntaxError as e:
                self.errors.append(
                    f"{path}: Template syntax error: {e.message} (live check skipped)"
                )
                return False
            return True

        status, detail = self._render(client, template)
        if status == "ok":
            return True
        if status == "unchecked":
            self.warnings.append(
                f"{path}: {detail}. This template got the offline syntax check only"
            )
            return self._validate_template(None, path, template)
        return self._record_render_error(path, detail)

    def _record_render_error(self, path: str, detail: str) -> bool:
        """Record a rendered-template error and return whether it is fatal."""
        low = detail.lower()
        if any(sig in low for sig in _SYNTAX_SIGNATURES):
            self.errors.append(f"{path}: Template syntax error: {detail}")
            return False
        if any(f"'{n}' is undefined" in low for n in _RUNTIME_NAMES):
            lines = detail.splitlines()
            self.warnings.append(
                f"{path}: Uses runtime context ({lines[0] if lines else detail})"
            )
            return True

        lines = detail.splitlines()
        self.warnings.append(
            f"{path}: Template render warning: {lines[0] if lines else detail}"
        )
        return True

    def _validate(self) -> bool:
        """Validate Jinja2 templates in all YAML files via HA render API."""
        found, all_ok = self._collect_templates()

        if not found:
            return all_ok

        candidates = sorted(set(found))

        def _validate_all_with_client(client: HAClient) -> bool:
            ok = True
            live: HAClient | None = client
            for path, tmpl in candidates:
                try:
                    ok = self._validate_template(live, path, tmpl) and ok
                except (HARequestError, OSError) as e:
                    # Do not let this reach _try_live: it would drop ``ok``.
                    self.warnings.append(
                        f"{path}: Live template check stopped: {e}. This template "
                        "and all later ones got the offline syntax check only"
                    )
                    live = None
                    ok = self._validate_template(None, path, tmpl) and ok
            return ok

        live_ok = self._try_live("Live template check", _validate_all_with_client)
        if live_ok is None:
            for path, tmpl in candidates:
                all_ok = self._validate_template(None, path, tmpl) and all_ok
            return all_ok

        return all_ok and live_ok


def main() -> int:
    """Lint Jinja2 templates from the command line."""
    return TemplateValidator.run_cli(
        "Lint Jinja2 templates in HA config via the render API."
    )


if __name__ == "__main__":
    raise SystemExit(main())
