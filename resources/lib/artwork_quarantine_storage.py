"""Persistent recovery storage for quarantined artwork."""

import os
import uuid

from pathlib import Path

from resources.lib.artwork_file_audit import (
    _local_path,
    _inspect_file,
    _inspect_directory,
)

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
    validate_quarantine_manifest,
    serialize_quarantine_manifest,
    parse_quarantine_manifest,
)

CATALOG_DIRECTORY = "artwork_quarantine_catalog"
MANIFEST_FILENAME = "manifest.json"
MAX_MANIFEST_BYTES = 1024 * 1024


def _require_directory(path):
    path = Path(path)

    status = _inspect_directory(path)

    if status != "accessible":
        raise ArtworkQuarantineError(
            "Directory is unavailable or protected: "
            + str(path)
        )

    return path


def _ensure_directory(path):
    path = Path(path)

    _require_directory(path.parent)

    try:
        path.mkdir(exist_ok=True)
    except OSError as exc:
        raise ArtworkQuarantineError(
            "Unable to create recovery directory: "
            + str(path)
        ) from exc

    return _require_directory(path)


def _catalog_directory(userdata_directory):
    path = _local_path(str(userdata_directory))

    if path is None:
        raise ArtworkQuarantineError(
            "Invalid userdata directory."
        )

    return path / CATALOG_DIRECTORY


def _catalog_manifest_path(userdata_directory, manifest):
    validate_quarantine_manifest(manifest)

    return (
        _catalog_directory(userdata_directory)
        / (manifest["entry_id"] + ".json")
    )


def _local_manifest_path(manifest):
    directory = validate_quarantine_manifest(manifest)

    return directory / MANIFEST_FILENAME


def _write_exclusive(path, content):
    path = Path(path)

    _require_directory(path.parent)

    encoded = content.encode("utf-8")

    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ArtworkQuarantineError(
            "Recovery manifest exceeds size limit."
        )

    with path.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def _read_manifest(path):
    path = Path(path)

    _require_directory(path.parent)

    status, info = _inspect_file(path)

    if status != "existing":
        raise ArtworkQuarantineError(
            "Recovery manifest unavailable or protected: "
            + str(path)
        )

    if info.st_size > MAX_MANIFEST_BYTES:
        raise ArtworkQuarantineError(
            "Recovery manifest exceeds size limit."
        )

    def identity(value):
        return (
            value.st_dev,
            value.st_ino,
            value.st_size,
            value.st_mtime_ns,
            getattr(value, "st_birthtime_ns", None),
            value.st_nlink,
            value.st_mode,
            getattr(value, "st_file_attributes", 0),
        )

    expected_identity = identity(info)

    with path.open("rb") as stream:

        if identity(os.fstat(stream.fileno())) != expected_identity:
            raise ArtworkQuarantineError(
                "Recovery manifest changed before reading."
            )

        content = stream.read(MAX_MANIFEST_BYTES + 1)

        if identity(os.fstat(stream.fileno())) != expected_identity:
            raise ArtworkQuarantineError(
                "Recovery manifest changed during reading."
            )

    status, current = _inspect_file(path)

    if (
        status != "existing"
        or identity(current) != expected_identity
        or len(content) != info.st_size
    ):
        raise ArtworkQuarantineError(
            "Recovery manifest changed during verification."
        )

    if len(content) > MAX_MANIFEST_BYTES:
        raise ArtworkQuarantineError(
            "Recovery manifest exceeds size limit."
        )

    try:
        decoded = content.decode("utf-8")
    except UnicodeError as exc:
        raise ArtworkQuarantineError(
            "Invalid recovery manifest encoding."
        ) from exc

    return parse_quarantine_manifest(decoded)


def prepare_quarantine_storage(userdata_directory, manifest):
    """Persist recovery information before artwork movement."""

    directory = validate_quarantine_manifest(manifest)

    if manifest["state"] != "prepared":
        raise ArtworkQuarantineError(
            "Only prepared manifests may create storage."
        )

    content = serialize_quarantine_manifest(manifest)

    catalog = _ensure_directory(
        _catalog_directory(userdata_directory)
    )

    catalog_path = _catalog_manifest_path(
        userdata_directory,
        manifest,
    )

    # Record the central entry first. If preparation is
    # interrupted, it remains discoverable for recovery.
    _write_exclusive(catalog_path, content)

    if _read_manifest(catalog_path) != manifest:
        raise ArtworkQuarantineError(
            "Central recovery manifest verification failed."
        )

    _ensure_directory(directory.parent)

    # Never reuse an existing quarantine entry directory.
    directory.mkdir(exist_ok=False)

    _require_directory(directory)

    local_path = _local_manifest_path(manifest)

    _write_exclusive(local_path, content)

    if _read_manifest(local_path) != manifest:
        raise ArtworkQuarantineError(
            "Local recovery manifest verification failed."
        )

    return {
        "entry_id": manifest["entry_id"],
        "catalog_path": str(catalog_path),
        "local_manifest_path": str(local_path),
        "quarantine_path": manifest["quarantine_path"],
    }


def load_quarantine_entry(userdata_directory, entry_id):
    """Load and compare the two recovery manifest copies."""

    from resources.lib.artwork_quarantine import (
        _validate_entry_id,
    )

    entry_id = _validate_entry_id(entry_id)

    catalog_path = (
        _catalog_directory(userdata_directory)
        / (entry_id + ".json")
    )

    central = _read_manifest(catalog_path)

    if central["entry_id"] != entry_id:
        raise ArtworkQuarantineError(
            "Catalog entry identifier mismatch."
        )

    local_path = _local_manifest_path(central)

    local = _read_manifest(local_path)

    if local != central:
        raise ArtworkQuarantineError(
            "Recovery manifest copies disagree."
        )

    return central


def list_quarantine_catalog(userdata_directory):
    """Discover catalog entries without modifying recovery data."""

    directory = _catalog_directory(userdata_directory)

    try:
        directory.lstat()
    except FileNotFoundError:
        return {
            "entries": [],
            "issues": [],
        }

    _require_directory(directory)

    entries = []
    issues = []

    for path in sorted(
        directory.iterdir(),
        key=lambda item: item.name.casefold(),
    ):
        if path.suffix != ".json":
            continue

        try:
            manifest = _read_manifest(path)

            expected = _catalog_manifest_path(
                userdata_directory,
                manifest,
            )

            if path != expected:
                raise ArtworkQuarantineError(
                    "Unexpected catalog manifest filename."
                )

            try:
                local = _read_manifest(
                    _local_manifest_path(manifest)
                )

                if local != manifest:
                    raise ArtworkQuarantineError(
                        "Recovery manifest copies disagree."
                    )

                consistent = True

            except (OSError, ArtworkQuarantineError) as exc:
                consistent = False

                issues.append({
                    "filepath": str(path),
                    "entry_id": manifest["entry_id"],
                    "error": str(exc),
                })

            entries.append({
                "manifest": manifest,
                "consistent": consistent,
            })

        except (OSError, ArtworkQuarantineError) as exc:
            issues.append({
                "filepath": str(path),
                "entry_id": None,
                "error": str(exc),
            })

    return {
        "entries": entries,
        "issues": issues,
    }
