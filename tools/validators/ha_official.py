"""Official Home Assistant configuration validator using the actual HA package.

This leverages Home Assistant's own validation tools for the most
accurate results.
"""

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.common import get_env_int, hide_quoted_yaml
from tools.validators.base import ValidatorBase

_BENIGN_PACKAGE_INSTALL_MARKERS = (
    "unable to install package",
    "no solution found when resolving",
    "requirements are unsatisfiable",
    "requirements for",
)

_IGNORABLE_STDOUT_SUBSTRINGS = (
    "turbojpeg",
    "libturbojpeg",
    "Camera snapshot performance will be sub-optimal",
    "Unable to locate turbojpeg library",
    "TurboJPEGSingleton",
    "selector']['reorder']",
    "Traceback (most recent call last):",
    "could not be loaded",
    *_BENIGN_PACKAGE_INSTALL_MARKERS,
)
_IGNORABLE_STDOUT_SUBSTRINGS_LOWER = tuple(
    s.lower() for s in _IGNORABLE_STDOUT_SUBSTRINGS
)
_TURBOJPEG_MESSAGES = (
    "error loading libturbojpeg",
    "unable to locate turbojpeg library",
)
_STDERR_ERROR_INDICATORS = ("error", "fail", "fatal", "exception", "traceback")
_STDERR_BENIGN_ANY = ("debug", "info:", "starting")
_STDERR_BENIGN_PHRASES = (
    "voluptuous",
    "setup of domain",
    "setup of platform",
    "loading",
    "initialized",
)

_EXPLICIT_ERROR_RE = re.compile(r"^\W*(ERROR|RuntimeError)\b", re.IGNORECASE)
_WARNING_RE = re.compile(r"^\W*WARNING\b", re.IGNORECASE)
_ERRORS_COUNT_RE = re.compile(r"(?:found\s+)?(\d+)\s+errors?\b", re.IGNORECASE)
_STDERR_WARNING_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(\.\d+)?\s+)?\W*warning\b",
    re.IGNORECASE,
)
_LOG_RECORD_RE = re.compile(r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL):")
# An error logged by Home Assistant itself, not by its package installer.
_HA_ERROR_RE = re.compile(r"^ERROR:(?!homeassistant\.util\.package:)\S")

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_REPORT_HEADINGS = ("Failed config", "Incorrect config", "Successful config (partial)")
_GENERAL_SECTIONS = ("General Errors:", "General Warnings:")
_REPORT_MESSAGE_RE = re.compile(
    r" {4}- (?:Invalid config for |Setup of package |Unexpected error calling )"
)

# HA exits 0 even when it disables an automation or script, or drops the YAML of
# an integration. These lines are about the user's files, not about packages...
_REJECTED_CONFIG_RE = re.compile(
    r"ERROR:homeassistant\.components\.(?:automation|script):"
    r"|\bInvalid config for '|\bSetup of package '"
)
# ...unless the reason is something that can exist on the server and is only
# missing locally: an integration, a template filter it adds, or a path.
_MISSING_LOCALLY_RE = re.compile(
    r": (?:Integration (?:'|\S+ caused error:)|Requirements for "
    r"|Invalid (?:trigger|condition) [\"']|No (?:filter|test) named '"
    r"|not a (?:file|directory) |(?:file|directory) not readable )"
)


def _is_rejected_config(line: str) -> bool:
    """Return whether HA says that it will not load part of the user's YAML."""
    return bool(
        _REJECTED_CONFIG_RE.search(line) and not _MISSING_LOCALLY_RE.search(line)
    )


def _is_explicit_error(line: str) -> bool:
    """Return whether a stdout line starts with an explicit error prefix."""
    return bool(_EXPLICIT_ERROR_RE.match(line))


def _is_benign_package_line(line: str) -> bool:
    """Return whether output contains a known-benign package marker."""
    line_lower = line.lower()
    return any(marker in line_lower for marker in _BENIGN_PACKAGE_INSTALL_MARKERS)


class HAOfficialValidator(ValidatorBase):
    """Validates Home Assistant configuration using the official HA package.

    This validator depends on the installed HA version and Python packages,
    not just config files. It declares no file dependencies so the caching
    layer never caches it.
    """

    validator_name = "Home Assistant configuration"

    def __init__(
        self, config_dir: str = "config", quiet: bool = False, summary: bool = False
    ):
        """Initialize validator and timeout configuration."""
        super().__init__(config_dir, quiet=quiet, summary=summary)
        self.validation_timeout = self._get_timeout("HA_VALIDATION_TIMEOUT", 120)

    def file_deps(self) -> list[str]:
        """Return an empty list — result depends on HA environment, not files."""
        return []

    def _get_timeout(self, env_name: str, default: int) -> int:
        """Read timeout env vars with validation."""
        timeout, warning = get_env_int(env_name, default)
        if warning:
            self.warnings.append(warning)
        return timeout

    def run_ha_check_config(self) -> bool:
        """Run Home Assistant's official check_config script."""
        try:
            # check_config migrates and rewrites .storage, so give it a copy.
            with tempfile.TemporaryDirectory(prefix="ha-check-") as tmp:
                for entry in self.config_dir.resolve().iterdir():
                    if entry.name == ".storage":
                        shutil.copytree(entry, Path(tmp, entry.name))
                    else:
                        Path(tmp, entry.name).symlink_to(entry)
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "homeassistant",
                        "--config",
                        tmp,
                        "--script",
                        "check_config",
                    ],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=self.validation_timeout,
                    check=False,
                )

            # Parse the output, naming the real folder instead of the copy
            real = str(self.config_dir)
            self.parse_check_config_output(
                result.stdout.replace(tmp, real), result.stderr.replace(tmp, real)
            )

            # HA's "Successful config (partial)" exits 0. Fail on YAML that HA
            # refuses; demote any other parsed error to a warning so it stays
            # visible without failing CI (per AGENTS.md "exit 0 partial = pass").
            passed = result.returncode == 0
            if passed:
                rejected = [e for e in self.errors if _is_rejected_config(e)]
                self.warnings[:0] = [e for e in self.errors if e not in rejected]
                self.errors[:] = rejected
            elif not self.errors:
                self.errors.append(
                    "Home Assistant configuration check failed without diagnostics "
                    f"(exit code {result.returncode})"
                )
            return passed and not self.errors

        except subprocess.TimeoutExpired:
            self.errors.append(
                "Home Assistant configuration check timed out "
                f"after {self.validation_timeout} seconds"
            )
            return False
        except FileNotFoundError:
            self.errors.append(
                "Home Assistant not found. "
                "Please install with: pip install homeassistant"
            )
            return False
        except (subprocess.SubprocessError, OSError) as e:
            self.errors.append(f"Failed to run Home Assistant config check: {e}")
            return False

    def _has_benign_package_context(self, stdout: str, stderr: str) -> bool:
        blob = (stdout + "\n" + stderr).lower()
        return _is_benign_package_line(blob)

    def is_ignorable_message(self, line: str) -> bool:
        """Check if a message can be safely ignored (non-critical warnings).

        ``^^^`` and ``File ... .py`` lines are handled contextually in
        parse_check_config_output (M12), not here. A line that starts with
        RuntimeError is always reported as an error.
        """
        line_lower = line.lower()
        return any(s in line_lower for s in _IGNORABLE_STDOUT_SUBSTRINGS_LOWER)

    def is_ignorable_traceback_line(
        self, line: str, *, benign_ctx: bool = False
    ) -> bool:
        """Check if line is part of a Python traceback we can ignore.

        Only suppresses ``File ... .py`` lines when *benign_ctx* is set
        (i.e. the surrounding output contains a known-benign package-install
        marker). Without that context, traceback lines are real errors.

        ``benign_ctx`` defaults to ``False`` so existing callers that invoke
        ``is_ignorable_traceback_line(line)`` without the keyword continue to
        get the strict (non-suppressing) behaviour.
        """
        return benign_ctx and line.strip().startswith("File ") and ".py" in line

    def parse_check_config_output(self, stdout: str, stderr: str) -> None:
        """Parse Home Assistant check_config output."""
        benign_ctx = self._has_benign_package_context(stdout, stderr)
        self._parse_stdout(stdout, benign_ctx=benign_ctx)
        self._parse_stderr(stderr)

    def _parse_stdout(self, stdout: str, *, benign_ctx: bool) -> None:
        """Classify each stdout line into self.info / self.errors / self.warnings.

        Skips ignorable lines and (when *benign_ctx*) benign-traceback lines.
        HA prints its log first and its report last; the report has its own parser.
        """
        if not stdout:
            return
        lines = _ANSI_RE.sub("", stdout).split("\n")
        start = next((i for i, ln in enumerate(lines) if ln in _REPORT_HEADINGS), None)
        in_package_record = False
        for raw_line in lines[:start]:
            line = hide_quoted_yaml(raw_line.strip())
            if not line or any(m in line.lower() for m in _TURBOJPEG_MESSAGES):
                continue
            noise = _is_benign_package_line(line) and not _HA_ERROR_RE.match(line)
            if noise or _LOG_RECORD_RE.match(line):
                in_package_record = noise
            if benign_ctx and (
                line == "^^^"
                or self.is_ignorable_traceback_line(line, benign_ctx=in_package_record)
                or noise
            ):
                continue
            if _is_explicit_error(line) or not self.is_ignorable_message(line):
                self._classify_stdout_line(line)
        if start is not None:
            self._parse_report(lines[start:])

    def _parse_report(self, lines: list[str]) -> None:
        """Store the messages of HA's report, never the YAML that it repeats.

        Below its message HA prints every refused section, with the values of
        !secret filled in. So keep only the lines that are known to be messages.
        """
        failed = general = keep = False
        for raw_line in lines:
            line = raw_line.strip()
            if raw_line in _REPORT_HEADINGS:
                failed, keep = raw_line == "Failed config", False
            elif re.match(r"  \S.*:\s*$", raw_line):  # for example "  rest_command: "
                general, keep = line in _GENERAL_SECTIONS, False
            elif line:
                # A line in column 0 continues the message or the value above it.
                if raw_line.startswith(" "):
                    keep = general or bool(_REPORT_MESSAGE_RE.match(raw_line))
                if keep:
                    line = hide_quoted_yaml(line.removeprefix("- "))
                    refused = failed or _is_rejected_config(line)
                    target = self.errors if refused else self.warnings
                    target.append(f"HA Check: {line}")

    def _classify_stdout_line(self, line: str) -> None:
        """Route a single (non-ignorable) stdout line to the right bucket."""
        if (
            "Testing configuration at" in line
            or "Configuration check successful!" in line
        ):
            self.info.append(f"HA Check: {line}")
        elif _is_rejected_config(line):
            self.errors.append(f"HA Check: {line}")
        elif m := _ERRORS_COUNT_RE.search(line):
            if m.group(1) == "0":
                self.info.append(f"HA Check: {line}")
            else:
                self.errors.append(f"HA Check: {line}")
        elif _is_explicit_error(line) or line.startswith("Aborting script,"):
            self.errors.append(f"HA Check: {line}")
        elif _WARNING_RE.match(line):
            self.warnings.append(f"HA Check: {line}")
        else:
            if line and not line.startswith("INFO:"):
                self.info.append(f"HA Check: {line}")

    def _parse_stderr(self, stderr: str) -> None:
        """Classify each stderr line. Real-error indicators override benign phrases."""
        if not stderr:
            return
        for raw_line in stderr.split("\n"):
            line = raw_line.strip()
            if not line:
                continue
            line_lower = line.lower()
            if _STDERR_WARNING_RE.match(line):
                self.warnings.append(f"HA Warning: {line}")
                continue
            if any(ind in line_lower for ind in _STDERR_ERROR_INDICATORS):
                self.errors.append(f"HA Error: {line}")
                continue
            if any(x in line_lower for x in _STDERR_BENIGN_ANY) or any(
                x in line_lower for x in _STDERR_BENIGN_PHRASES
            ):
                continue
            self.errors.append(f"HA Error: {line}")

    def _validate(self) -> bool:
        """Run complete validation using Home Assistant."""
        # Check if configuration.yaml exists
        config_file = self.config_dir / "configuration.yaml"
        if not config_file.exists():
            self.errors.append("configuration.yaml not found")
            return False

        # Run the official Home Assistant validation
        return self.run_ha_check_config()


def main() -> int:
    """Run Home Assistant configuration validation from command line."""
    return HAOfficialValidator.run_cli(
        "Validate Home Assistant configuration using the official HA package."
    )


if __name__ == "__main__":
    raise SystemExit(main())
