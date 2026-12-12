"""Recovery manifest foundation for unused artwork quarantine."""

import hashlib
import json
import os
import uuid

from datetime import datetime, timezone
from pathlib import Path

from resources.lib.artwork_file_audit import (
    _local_path,
    _inspect_file,
    _inspect_directory,
    _file_record,
)

MANIFEST_VERSION = 1
QUARANTINE_DIRECTORY = ".akl-quarantine"

VALID_STATES = frozenset({
    "prepared",
    "quarantined",
    "restored",
    "deleting", "deleted",
})


class ArtworkQuarantineError(RuntimeError):
    """Unsafe or invalid artwork quarantine operation."""


def _utc_timestamp():
    return datetime.now(timezone.utc).isoformat()


def _sha256(path):
    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for block in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(block)

    return digest.hexdigest()


def _validate_entry_id(entry_id):
    if not isinstance(entry_id, str):
        raise ArtworkQuarantineError(
            "Invalid quarantine entry identifier."
        )

    try:
        parsed = uuid.UUID(hex=entry_id)
    except (ValueError, AttributeError) as exc:
        raise ArtworkQuarantineError(
            "Invalid quarantine entry identifier."
        ) from exc

    if parsed.hex != entry_id:
        raise ArtworkQuarantineError(
            "Invalid quarantine entry identifier."
        )

    return entry_id


def _entry_directory(original_path, entry_id):
    path = _local_path(original_path)

    if path is None:
        raise ArtworkQuarantineError(
            "Invalid original artwork path."
        )

    if any(
        part.casefold() == QUARANTINE_DIRECTORY.casefold()
        for part in path.parts
    ):
        raise ArtworkQuarantineError(
            "Artwork is already inside quarantine."
        )

    return (
        path.parent
        / QUARANTINE_DIRECTORY
        / _validate_entry_id(entry_id)
    )


def build_quarantine_manifest(candidate):
    """Prepare recovery information without modifying files."""

    path = _local_path(candidate.get("filepath"))

    if path is None:
        raise ArtworkQuarantineError(
            "Invalid selected artwork path."
        )

    kind = candidate.get("kind")

    if kind not in ("recoverable", "unregistered"):
        raise ArtworkQuarantineError(
            "Invalid artwork classification."
        )

    asset_ids = candidate.get("asset_ids")

    if not isinstance(asset_ids, list):
        raise ArtworkQuarantineError(
            "Invalid artwork asset references."
        )

    if any(
        not isinstance(value, str) or not value.strip()
        for value in asset_ids
    ):
        raise ArtworkQuarantineError(
            "Invalid artwork asset identifier."
        )

    if len(set(asset_ids)) != len(asset_ids):
        raise ArtworkQuarantineError(
            "Duplicate artwork asset identifiers."
        )

    if bool(asset_ids) != (kind == "recoverable"):
        raise ArtworkQuarantineError(
            "Artwork classification does not match references."
        )

    status, info = _inspect_file(path)

    if status != "existing":
        raise ArtworkQuarantineError(
            "Selected artwork is unavailable or protected."
        )

    current = _file_record(path, info)

    for field in (
        "size",
        "mtime_ns",
        "device",
        "inode",
    ):
        if current[field] != candidate.get(field):
            raise ArtworkQuarantineError(
                "Selected artwork changed after review."
            )

    digest = _sha256(path)

    status, info = _inspect_file(path)

    if (
        status != "existing"
        or _file_record(path, info) != current
    ):
        raise ArtworkQuarantineError(
            "Artwork changed during verification."
        )

    entry_id = uuid.uuid4().hex

    directory = _entry_directory(
        str(path),
        entry_id,
    )

    timestamp = _utc_timestamp()

    manifest = {
        "version": MANIFEST_VERSION,
        "entry_id": entry_id,
        "state": "prepared",
        "created_at": timestamp,
        "updated_at": timestamp,
        "original_path": str(path),
        "quarantine_path": str(directory / "artwork"),
        "kind": kind,
        "asset_ids": sorted(asset_ids),
        "size": current["size"],
        "mtime_ns": current["mtime_ns"],
        "device": current["device"],
        "inode": current["inode"],
        "sha256": digest,
    }

    validate_quarantine_manifest(manifest)

    return manifest


def validate_quarantine_manifest(manifest):
    """Validate manifest structure and derived storage paths."""

    if not isinstance(manifest, dict):
        raise ArtworkQuarantineError(
            "Invalid quarantine manifest."
        )

    required = {
        "version",
        "entry_id",
        "state",
        "created_at",
        "updated_at",
        "original_path",
        "quarantine_path",
        "kind",
        "asset_ids",
        "size",
        "mtime_ns",
        "device",
        "inode",
        "sha256",
    }

    if set(manifest) != required:
        raise ArtworkQuarantineError(
            "Unexpected quarantine manifest fields."
        )

    if (
        type(manifest["version"]) is not int
        or manifest["version"] != MANIFEST_VERSION
    ):
        raise ArtworkQuarantineError(
            "Unsupported quarantine manifest version."
        )

    if (
        not isinstance(manifest["state"], str)
        or manifest["state"] not in VALID_STATES
    ):
        raise ArtworkQuarantineError(
            "Invalid quarantine state."
        )

    if manifest["kind"] not in (
        "recoverable",
        "unregistered",
    ):
        raise ArtworkQuarantineError(
            "Invalid artwork classification."
        )

    ids = manifest["asset_ids"]

    if (
        not isinstance(ids, list)
        or any(
            not isinstance(value, str)
            or not value.strip()
            for value in ids
        )
        or len(set(ids)) != len(ids)
    ):
        raise ArtworkQuarantineError(
            "Invalid artwork asset references."
        )

    if bool(ids) != (manifest["kind"] == "recoverable"):
        raise ArtworkQuarantineError(
            "Artwork classification mismatch."
        )

    for field in (
        "size",
        "mtime_ns",
        "device",
        "inode",
    ):
        if (
            type(manifest[field]) is not int
            or manifest[field] < 0
        ):
            raise ArtworkQuarantineError(
                "Invalid artwork file identity."
            )

    digest = manifest["sha256"]

    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(
            char not in "0123456789abcdef"
            for char in digest
        )
    ):
        raise ArtworkQuarantineError(
            "Invalid artwork SHA256 digest."
        )

    for field in ("created_at", "updated_at"):
        try:
            timestamp = datetime.fromisoformat(
                manifest[field]
            )
        except (ValueError, TypeError) as exc:
            raise ArtworkQuarantineError(
                "Invalid manifest timestamp."
            ) from exc

        if timestamp.tzinfo is None:
            raise ArtworkQuarantineError(
                "Manifest timestamp has no timezone."
            )

    directory = _entry_directory(
        manifest["original_path"],
        manifest["entry_id"],
    )

    expected = str(directory / "artwork")

    if manifest["quarantine_path"] != expected:
        raise ArtworkQuarantineError(
            "Unexpected quarantine destination."
        )

    return directory


def serialize_quarantine_manifest(manifest):
    validate_quarantine_manifest(manifest)

    return json.dumps(
        manifest,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"


def parse_quarantine_manifest(content):
    def reject_duplicate_keys(pairs):
        result = {}

        for key, value in pairs:
            if key in result:
                raise ArtworkQuarantineError(
                    "Duplicate manifest field."
                )

            result[key] = value

        return result

    try:
        manifest = json.loads(
            content,
            object_pairs_hook=reject_duplicate_keys,
        )
    except (ValueError, TypeError, RecursionError) as exc:
        raise ArtworkQuarantineError(
            "Invalid quarantine manifest JSON."
        ) from exc

    validate_quarantine_manifest(manifest)

    return manifest
