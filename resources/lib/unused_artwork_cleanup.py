"""Restricted selection inventory for unused physical artwork."""

import os
from collections import defaultdict
from pathlib import Path

from resources.lib.artwork_audit import (
    build_artwork_database_inventory,
)

from resources.lib.artwork_file_audit import (
    ARTWORK_EXTENSIONS,
    _local_path,
    _path_key,
    _inspect_file,
    _file_record,
    build_artwork_file_inventory,
)

from resources.lib.bulk_artwork_ownership import (
    normalize_artwork_path,
)


def _verify_connection(connection):
    if not connection.in_transaction:
        raise RuntimeError(
            "Unused artwork review requires an active transaction."
        )

    if connection.execute(
        "PRAGMA integrity_check"
    ).fetchall() != [("ok",)]:
        raise RuntimeError(
            "Database integrity verification failed."
        )

    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall():
        raise RuntimeError(
            "Database contains foreign key violations."
        )


class _ArtworkReferenceIndex:
    """Transaction-local normalized path and physical identity index."""

    def __init__(self, connection, translate=None):
        self.translate = translate
        self.by_path = defaultdict(set)
        self.by_identity = defaultdict(set)
        self.owned_ids = set()

        for table in (
            "rom_assets",
            "romcollection_assets",
            "category_assets",
        ):
            self.owned_ids.update(
                row[0]
                for row in connection.execute(
                    "SELECT asset_id FROM " + table
                )
            )

        for asset_id, filepath in connection.execute(
            "SELECT id, filepath FROM assets"
        ):
            normalized = normalize_artwork_path(
                filepath,
                translate,
            )

            if normalized is None:
                continue

            self.by_path[normalized].add(asset_id)

            identity = self._identity(normalized)

            if identity is not None:
                self.by_identity[identity].add(asset_id)

    @staticmethod
    def _identity(path):
        try:
            info = os.stat(path)
        except FileNotFoundError:
            return None

        return (info.st_dev, info.st_ino)

    def reference_ids(self, path):
        normalized = normalize_artwork_path(
            path,
            self.translate,
        )

        if normalized is None:
            raise RuntimeError(
                "Invalid artwork reference path."
            )

        references = set(
            self.by_path.get(normalized, ())
        )

        identity = self._identity(normalized)

        if identity is not None:
            references.update(
                self.by_identity.get(identity, ())
            )

        return sorted(references)


def _candidate_is_safe(
    reference_index,
    candidate,
):
    path = _local_path(candidate["filepath"])

    if path is None:
        return False

    if path.suffix.casefold() not in ARTWORK_EXTENSIONS:
        return False

    if path.name.casefold().startswith(".akl-"):
        return False

    status, info = _inspect_file(path)

    if status != "existing":
        return False

    current = _file_record(path, info)

    for field in (
        "size",
        "mtime_ns",
        "device",
        "inode",
    ):
        if current[field] != candidate[field]:
            return False

    actual_ids = reference_index.reference_ids(
        str(path)
    )

    if actual_ids != candidate["asset_ids"]:
        return False

    if candidate["kind"] == "unregistered":
        return not actual_ids

    if candidate["kind"] != "recoverable":
        return False

    if not actual_ids:
        return False

    return not any(
        asset_id in reference_index.owned_ids
        for asset_id in actual_ids
    )


def build_unused_artwork_review(
    connection,
    additional_directories=None,
    progress=None,
    translate=None,
):
    """Build a fresh, read-only inventory of cleanup candidates."""

    _verify_connection(connection)

    database = build_artwork_database_inventory(
        connection
    )

    files = build_artwork_file_inventory(
        database,
        additional_directories=additional_directories,
        progress=progress,
    )

    result = {
        "candidates": [],
        "excluded": [],
        "recoverable_count": 0,
        "recoverable_bytes": 0,
        "unregistered_count": 0,
        "unregistered_bytes": 0,
        "total_count": 0,
        "total_bytes": 0,
    }

    seen = set()

    groups = (
        ("unregistered", files["unregistered_files"]),
        ("recoverable", files["recoverable_existing"]),
    )

    reference_index = _ArtworkReferenceIndex(
        connection,
        translate=translate,
    )

    total = sum(len(records) for _, records in groups)
    completed = 0

    for kind, records in groups:

        for record in records:

            if progress is not None:
                if progress(
                    completed,
                    total,
                    record["filepath"],
                ) is False:
                    from resources.lib.artwork_file_audit import (
                        ArtworkAuditCancelled,
                    )

                    raise ArtworkAuditCancelled()

            completed += 1

            path = Path(record["filepath"])
            key = _path_key(path)

            candidate = {
                "filepath": str(path),
                "kind": kind,
                "size": record["size"],
                "mtime_ns": record["mtime_ns"],
                "device": record["device"],
                "inode": record["inode"],
                "asset_ids": sorted(
                    record.get("asset_ids", [])
                ),
            }

            if key in seen:
                continue

            seen.add(key)

            if not _candidate_is_safe(
                reference_index,
                candidate,
            ):
                result["excluded"].append(candidate)
                continue

            result["candidates"].append(candidate)

            result[kind + "_count"] += 1
            result[kind + "_bytes"] += candidate["size"]

            result["total_count"] += 1
            result["total_bytes"] += candidate["size"]

    result["candidates"].sort(
        key=lambda record: (
            record["kind"] != "unregistered",
            record["filepath"].casefold(),
        )
    )

    return result


def revalidate_unused_artwork_selection(
    connection,
    approved_records,
    additional_directories=None,
    translate=None,
):
    """Reject stale, changed or newly associated selections."""

    current = build_unused_artwork_review(
        connection,
        additional_directories=additional_directories,
        translate=translate,
    )

    available = {
        _path_key(Path(record["filepath"])): record
        for record in current["candidates"]
    }

    validated = []
    seen = set()

    for record in approved_records:

        if not isinstance(record, dict):
            raise RuntimeError(
                "Invalid unused artwork selection."
            )

        path = _local_path(record.get("filepath"))

        if path is None:
            raise RuntimeError(
                "Invalid selected artwork path."
            )

        key = _path_key(path)

        if key in seen:
            raise RuntimeError(
                "Duplicate artwork selection."
            )

        if available.get(key) != record:
            raise RuntimeError(
                "Artwork inventory changed. "
                "Run the cleanup review again."
            )

        seen.add(key)
        validated.append(dict(record))

    return validated


def revalidate_verified_artwork_candidate(
    connection,
    approved_record,
    verified_record,
    translate=None,
):
    """Recheck a candidate from a freshly verified batch.

    Caller must retain the same guarded database write
    reservation used for the full batch inventory.

    Rebuild the reference index for every invocation.
    Never cache filesystem alias or ownership information.
    """

    _verify_connection(connection)

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise RuntimeError(
            "Foreign key enforcement is required."
        )

    if (
        not isinstance(approved_record, dict)
        or not isinstance(verified_record, dict)
        or approved_record != verified_record
    ):
        raise RuntimeError(
            "Artwork approval differs from verified batch."
        )

    path = _local_path(
        approved_record.get("filepath")
    )

    if path is None:
        raise RuntimeError(
            "Invalid selected artwork path."
        )

    if any(
        part.casefold() == ".akl-quarantine"
        for part in path.parts
    ):
        raise RuntimeError(
            "Quarantine contents cannot be quarantined again."
        )

    reference_index = _ArtworkReferenceIndex(
        connection,
        translate=translate,
    )

    if not _candidate_is_safe(
        reference_index,
        approved_record,
    ):
        raise RuntimeError(
            "Artwork changed or is no longer eligible. "
            "Run the cleanup review again."
        )

    return [dict(approved_record)]
