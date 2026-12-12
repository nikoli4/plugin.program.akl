"""Restricted read-only scraper temporary file inventory.

Eligibility does not authorize deletion. Execution must hold
the maintenance recovery guard, exclude active operations,
and revalidate the complete approved selection.
"""

import math
import time

from pathlib import Path

from resources.lib.artwork_audit import (
    build_artwork_database_inventory,
)

from resources.lib.artwork_file_audit import (
    build_artwork_file_inventory,
    ArtworkAuditCancelled,
    _local_path,
    _path_key,
    _inspect_file,
    _file_record,
)

from resources.lib.unused_artwork_cleanup import (
    _ArtworkReferenceIndex,
)


DEFAULT_MINIMUM_AGE_HOURS = 24


def _validate_minimum_age(value):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < DEFAULT_MINIMUM_AGE_HOURS
    ):
        raise ValueError(
            "Temporary file minimum age must be "
            "at least 24 hours."
        )

    return int(value * 3600 * 1_000_000_000)


def _verify_connection(connection):
    if not connection.in_transaction:
        raise RuntimeError(
            "Temporary file inventory requires "
            "an active database transaction."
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


def _is_temporary_name(path):
    name = path.name

    return (
        name.startswith(".akl-artwork-")
        and name.endswith(".tmp")
        and not name.casefold().startswith(
            ".akl-artwork-backup-"
        )
        and len(name) > len(".akl-artwork-.tmp")
    )


def _is_protected_location(path):
    return any(
        component.casefold().startswith(".akl-")
        for component in path.parent.parts
    )


def _inspect_candidate(
    record,
    reference_index,
    cutoff_ns,
):
    path = _local_path(record.get("filepath"))

    if path is None:
        return None, "unsupported_path"

    if not _is_temporary_name(path):
        return None, "unrecognized_name"

    if _is_protected_location(path):
        return None, "protected_location"

    status, info = _inspect_file(path)

    if status != "existing":
        return None, status

    current = _file_record(path, info)

    if current != record:
        return None, "file_changed"

    if info.st_mtime_ns > cutoff_ns:
        return None, "too_recent"

    if reference_index.reference_ids(str(path)):
        return None, "registered_artwork"

    return current, None


def build_temporary_file_review(
    connection,
    additional_directories=None,
    minimum_age_hours=DEFAULT_MINIMUM_AGE_HOURS,
    progress=None,
    translate=None,
):
    """Return eligible files and exclusions without mutations."""

    minimum_age_ns = _validate_minimum_age(
        minimum_age_hours
    )

    _verify_connection(connection)

    cutoff_ns = time.time_ns() - minimum_age_ns

    database_inventory = (
        build_artwork_database_inventory(connection)
    )

    file_inventory = build_artwork_file_inventory(
        database_inventory,
        additional_directories=additional_directories,
        progress=progress,
    )

    reference_index = _ArtworkReferenceIndex(
        connection,
        translate=translate,
    )

    candidates = []
    excluded = []
    seen = set()

    records = file_inventory["temporary_files"]

    for index, record in enumerate(records):

        if progress is not None:
            if progress(
                index,
                len(records),
                record["filepath"],
            ) is False:
                raise ArtworkAuditCancelled()

        candidate, reason = _inspect_candidate(
            record,
            reference_index,
            cutoff_ns,
        )

        if candidate is None:
            excluded.append({
                "filepath": record["filepath"],
                "reason": reason,
            })
            continue

        key = _path_key(Path(candidate["filepath"]))

        if key in seen:
            continue

        seen.add(key)
        candidates.append(candidate)

    candidates.sort(
        key=lambda record: (
            record["filepath"].casefold()
        )
    )

    if progress is not None:
        if progress(
            len(records),
            len(records),
            "",
        ) is False:
            raise ArtworkAuditCancelled()

    return {
        "candidates": candidates,
        "excluded": excluded,
        "candidate_count": len(candidates),
        "candidate_bytes": sum(
            record["size"] for record in candidates
        ),
        "excluded_count": len(excluded),
        "minimum_age_hours": minimum_age_hours,
        "recovery_backup_files": (
            file_inventory["recovery_backup_files"]
        ),
        "protected_files": (
            file_inventory["protected_files"]
        ),
        "unavailable_directories": (
            file_inventory["unavailable_directories"]
        ),
        "protected_directories": (
            file_inventory["protected_directories"]
        ),
    }


def revalidate_temporary_file_selection(
    connection,
    approved_records,
    additional_directories=None,
    minimum_age_hours=DEFAULT_MINIMUM_AGE_HOURS,
    progress=None,
    translate=None,
):
    """Reject stale, duplicate or unrecognized approvals."""

    inventory = build_temporary_file_review(
        connection,
        additional_directories=additional_directories,
        minimum_age_hours=minimum_age_hours,
        progress=progress,
        translate=translate,
    )

    available = {
        _path_key(Path(record["filepath"])): record
        for record in inventory["candidates"]
    }

    approved = []
    seen = set()

    for record in approved_records:

        if not isinstance(record, dict):
            raise RuntimeError(
                "Invalid temporary file approval."
            )

        path = _local_path(record.get("filepath"))

        if path is None:
            raise RuntimeError(
                "Invalid approved temporary file path."
            )

        key = _path_key(path)

        if key in seen:
            raise RuntimeError(
                "Duplicate temporary file approval."
            )

        seen.add(key)

        if available.get(key) != record:
            raise RuntimeError(
                "Approved temporary file is no longer "
                "eligible or has changed: " + str(path)
            )

        approved.append(dict(record))

    return approved
