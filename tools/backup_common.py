"""Shared primitives for backup CLIs (prune, changelog, search).

Holds the backup-directory location, filename parsing, listing, and
tarball iteration so the three backup CLIs don't reach into each
other's modules for shared types.
"""

import os
import re
import tarfile
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import IO, Literal, TypedDict

from tools import common

_REPO_ROOT = Path(__file__).parent.parent


def _configured_backup_dir() -> Path:
    """Return the folder that BACKUP_DIR names, counted from the repository root."""
    folder = os.environ.get("BACKUP_DIR", "backups")
    # As in the Makefile: expand ~/ at the start, but not ~ alone or ~name/.
    if folder.startswith("~/"):
        return Path(folder).expanduser()
    return _REPO_ROOT / folder


BACKUP_DIR = _configured_backup_dir()
_BACKUP_RE = re.compile(r"^ha_config_(\d{8})_(\d{6})\.tar\.gz$")
_CHANGELOG_RE = re.compile(r"^ha_config_\d{8}_\d{6}\.changelog$")
_SECRETS_FILENAMES = {"secret.yaml", "secret.yml", "secrets.yaml", "secrets.yml"}


class BackupRecord(TypedDict):
    """Metadata describing one parsed backup archive."""

    path: Path
    filename: str
    timestamp: datetime


ArtifactKind = Literal["backup", "changelog"]

_ARTIFACT_GLOB: dict[ArtifactKind, str] = {
    "backup": "*.tar.gz",
    "changelog": "*.changelog",
}


def load_backup_dir() -> None:
    """Load ``.env`` and apply its BACKUP_DIR. Call only from a script entry point."""
    global BACKUP_DIR  # noqa: PLW0603
    common.load_env_file()
    BACKUP_DIR = _configured_backup_dir()


def is_secrets_file(name: str) -> bool:
    """Return whether *name* is a secrets file of Home Assistant or Zigbee2MQTT."""
    return PurePosixPath(name).name.lower() in _SECRETS_FILENAMES


def changelog_path_for(backup: BackupRecord) -> Path:
    """Return the changelog path paired with *backup* (sibling of the tarball)."""
    return backup["path"].parent / (
        backup["filename"].removesuffix(".tar.gz") + ".changelog"
    )


def backup_path_for_changelog(changelog: Path) -> Path:
    """Return the backup path paired with a changelog file."""
    return changelog.parent / (changelog.name.removesuffix(".changelog") + ".tar.gz")


def parse_backup_filename(filename: str) -> datetime | None:
    """Parse backup filename and return datetime object."""
    match = _BACKUP_RE.match(filename)
    if not match:
        return None

    date_str = match.group(1)  # YYYYMMDD
    time_str = match.group(2)  # HHMMSS

    try:
        return datetime.strptime(f"{date_str}_{time_str}", "%Y%m%d_%H%M%S").astimezone()
    except ValueError:
        return None


def _is_managed_artifact(path: Path, kind: ArtifactKind) -> bool:
    """Return whether *path* is a canonical, non-symlink managed artifact."""
    if path.is_symlink() or not path.is_file():
        return False
    if kind == "backup":
        return parse_backup_filename(path.name) is not None
    if _CHANGELOG_RE.fullmatch(path.name) is None:
        return False
    backup_name = path.name.removesuffix(".changelog") + ".tar.gz"
    return parse_backup_filename(backup_name) is not None


def iter_managed_artifacts(kind: ArtifactKind) -> Iterator[Path]:
    """Yield canonical, non-symlink managed artifacts of *kind*."""
    if not BACKUP_DIR.exists():
        return

    for path in BACKUP_DIR.glob(_ARTIFACT_GLOB[kind]):
        if _is_managed_artifact(path, kind):
            yield path


def get_backups() -> list[BackupRecord]:
    """Get all backup files with their timestamps."""
    backups: list[BackupRecord] = []
    for file in iter_managed_artifacts("backup"):
        timestamp = parse_backup_filename(file.name)
        if timestamp is not None:
            backups.append(
                {"path": file, "filename": file.name, "timestamp": timestamp}
            )

    return sorted(backups, key=lambda x: (x["timestamp"], x["filename"]))


def filter_backups(
    backups: list[BackupRecord],
    *,
    days: int | None = None,
    limit: int | None = None,
    now: datetime | None = None,
) -> list[BackupRecord]:
    """Filter backup records by age (days) and/or count limit (preserves list order)."""
    filtered = backups
    if days is not None:
        current_time = now if now is not None else datetime.now().astimezone()
        cutoff = current_time - timedelta(days=days)
        filtered = [b for b in filtered if b["timestamp"] >= cutoff]
    if limit is not None:
        filtered = filtered[:limit]
    return filtered


def iter_tarball_file_members(path: Path) -> Iterator[tuple[str, IO[bytes]]]:
    """Yield ``(normalized_name, file_obj)`` for each regular file in a gzipped tarball.

    Skips non-file members (directories, symlinks) and members where
    ``extractfile()`` returns None or raises KeyError. Member names are
    normalized by stripping a leading ``./`` prefix, and bytes that are not
    valid UTF-8 are escaped.

    Raises ``tarfile.TarError``, ``OSError``, ``EOFError`` or ``zlib.error``
    if the archive cannot be opened or is damaged, possibly after some members
    were yielded. Callers should catch these and apply their own error-reporting
    policy (the two callers have different return-value contracts on error).

    The caller MUST consume each yielded file_obj before advancing the
    iterator — the file_obj is only valid while the underlying tarfile
    handle is open, and it is closed when the iterator advances or exits.
    """
    with tarfile.open(path, "r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            name = member.name
            while name.startswith("./"):
                name = name[2:]
            name = name.encode("utf-8", "backslashreplace").decode("utf-8")
            try:
                extracted = tar.extractfile(member)
            except KeyError:
                continue
            if extracted is None:
                continue
            yield name, extracted
        # tarfile takes a damaged header for the end of the archive. Read on to
        # the real end, where gzip compares its checksum.
        while tar.fileobj.read(1 << 20):
            pass
