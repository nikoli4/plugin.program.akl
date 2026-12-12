"""Guarded maintenance coordinator for artwork quarantine."""

import sqlite3
import copy

from contextlib import contextmanager
from pathlib import Path

from resources.lib.bulk_scrape_maintenance import (
    database_maintenance_guard,
)

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
)

from resources.lib.artwork_quarantine_operations import (
    quarantine_approved_artwork,
)

from resources.lib.artwork_quarantine_lifecycle import (
    finalize_quarantined_artwork,
)

from resources.lib.artwork_quarantine_restore import (
    restore_quarantined_artwork,
)

from resources.lib.artwork_quarantine_recovery import (
    inspect_quarantine_entry,
    build_quarantine_recovery_inventory,
    reconcile_quarantine_entry,
)

from resources.lib.artwork_quarantine_delete import (
    permanently_delete_approved_artwork,
)

from resources.lib.artwork_quarantine_delete_review import (
    build_permanent_deletion_review,
    revalidate_permanent_deletion_selection,
)

from resources.lib.unused_artwork_cleanup import (
    build_unused_artwork_review,
    revalidate_unused_artwork_selection,
    _verify_connection,
    _ArtworkReferenceIndex,
)


@contextmanager
def _maintenance_connection(database_path, writable=False):
    """Open a verified database snapshot or write reservation."""

    path = Path(database_path).resolve(strict=True)

    mode = "rw" if writable else "ro"

    connection = sqlite3.connect(
        path.as_uri() + "?mode=" + mode,
        uri=True,
        timeout=10,
    )

    try:

        connection.execute("PRAGMA foreign_keys = ON")

        if connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] != 1:

            raise ArtworkQuarantineError(
                "Foreign key enforcement unavailable."
            )

        connection.execute(
            "BEGIN IMMEDIATE" if writable else "BEGIN"
        )

        _verify_connection(connection)

        yield connection

        _verify_connection(connection)

    finally:

        try:

            if connection.in_transaction:
                connection.rollback()

        finally:

            connection.close()


@contextmanager
def _guarded_operation(database_path):
    """Hold recovery ownership and database write reservation."""

    path = Path(database_path).resolve(strict=True)

    with database_maintenance_guard(path.parent):

        with _maintenance_connection(
            path,
            writable=True,
        ) as connection:

            yield connection


def _approved_records(records, key):
    """Reject malformed or duplicate approval records."""

    approved = []
    seen = set()

    for record in records:

        if not isinstance(record, dict):

            raise ArtworkQuarantineError(
                "Invalid approval record."
            )

        value = record.get(key)

        if not isinstance(value, str) or not value:

            raise ArtworkQuarantineError(
                "Missing approval identity."
            )

        identity = (
            value.casefold()
            if key == "filepath"
            else value
        )

        if identity in seen:

            raise ArtworkQuarantineError(
                "Duplicate maintenance approval."
            )

        seen.add(identity)
        approved.append(record)

    return approved


def _batch_result(operation, approved):
    """Create a result without claiming unperformed work."""

    return {
        "operation": operation,
        "approved_count": len(approved),
        "completed_count": 0,
        "completed_bytes": 0,
        "completed": [],
        "failed": [],
        "cancelled": False,
        "remaining_count": len(approved),
    }


def _execute_batch(
    operation,
    approved,
    action,
    identity_key,
    progress=None,
):
    """Execute approved operations and stop on failure."""

    result = _batch_result(
        operation,
        approved,
    )

    for index, record in enumerate(approved):

        identity = record[identity_key]

        if progress is not None:

            if progress(
                index,
                len(approved),
                identity,
            ) is False:

                result["cancelled"] = True
                break

        try:

            completed = action(record)

        except Exception as exc:

            result["failed"].append({
                "identity": identity,
                "error": str(exc),
                "recovery_required": True,
            })

            break

        result["completed"].append(completed)
        result["completed_count"] += 1
        result["completed_bytes"] += completed.get(
            "size",
            0,
        )

    result["remaining_count"] = (
        result["approved_count"]
        - result["completed_count"]
    )

    return result


def review_unused_artwork(
    database_path,
    additional_directories=None,
    progress=None,
    translate=None,
):
    """Build a fresh read-only quarantine selection."""

    with _maintenance_connection(
        database_path,
    ) as connection:

        return build_unused_artwork_review(
            connection,
            additional_directories=additional_directories,
            progress=progress,
            translate=translate,
        )


def review_quarantined_artwork(database_path):
    """Build a fresh read-only recovery inventory."""

    path = Path(database_path).resolve(strict=True)

    with _maintenance_connection(path):

        return build_quarantine_recovery_inventory(
            path.parent
        )


def review_permanent_deletion(
    database_path,
    translate=None,
):
    """Build a fresh read-only deletion selection."""

    path = Path(database_path).resolve(strict=True)

    with _maintenance_connection(path) as connection:

        return build_permanent_deletion_review(
            connection,
            path.parent,
            translate=translate,
        )


def execute_quarantine(
    database_path,
    approved_records,
    additional_directories=None,
    translate=None,
    progress=None,
):
    """Quarantine explicitly approved unused artwork."""

    path = Path(database_path).resolve(strict=True)

    approved = _approved_records(
        approved_records,
        "filepath",
    )

    if not approved:
        return _batch_result("quarantine", approved)

    with _guarded_operation(path) as connection:

        verified = revalidate_unused_artwork_selection(
            connection,
            approved,
            additional_directories=additional_directories,
            translate=translate,
        )

        # Preserve independent verified approval snapshots.
        verified_batch = {
            record["filepath"]: copy.deepcopy(record)
            for record in verified
        }

        def action(record):

            moved = quarantine_approved_artwork(
                connection,
                path.parent,
                record,
                additional_directories=additional_directories,
                translate=translate,
                _verified_batch_record=verified_batch[
                    record["filepath"]
                ],
            )

            finalized = finalize_quarantined_artwork(
                path.parent,
                moved["entry_id"],
            )

            return {
                "entry_id": moved["entry_id"],
                "filepath": record["filepath"],
                "size": moved["size"],
                "manifest": finalized["manifest"],
            }

        return _execute_batch(
            "quarantine",
            verified,
            action,
            "filepath",
            progress,
        )


def _validate_recovery_selection(
    userdata_directory,
    approved,
    required_status=None,
):
    """Revalidate exact recovery inventory records."""

    verified = []

    for record in approved:

        current = inspect_quarantine_entry(
            userdata_directory,
            record["entry_id"],
        )

        if current != record:

            raise ArtworkQuarantineError(
                "Recovery approval is stale: "
                + record["entry_id"]
            )

        if required_status is not None:

            if current["status"] != required_status:

                raise ArtworkQuarantineError(
                    "Recovery entry is not eligible."
                )

        elif not current["reconcilable"]:

            raise ArtworkQuarantineError(
                "Recovery entry cannot be reconciled."
            )

        verified.append(current)

    return verified


def _verify_restore_references(
    connection,
    record,
    translate=None,
):
    """Protect any database reference to a quarantine payload."""

    index = _ArtworkReferenceIndex(
        connection,
        translate,
    )

    payload_ids = index.reference_ids(
        record["manifest"]["quarantine_path"]
    )

    if payload_ids:

        raise ArtworkQuarantineError(
            "Quarantine payload has database references."
        )


def execute_restoration(
    database_path,
    approved_records,
    translate=None,
    progress=None,
):
    """Restore explicitly approved quarantine entries."""

    path = Path(database_path).resolve(strict=True)

    approved = _approved_records(
        approved_records,
        "entry_id",
    )

    if not approved:
        return _batch_result("restore", approved)

    with _guarded_operation(path) as connection:

        verified = _validate_recovery_selection(
            path.parent,
            approved,
            required_status="quarantined",
        )

        for record in verified:

            _verify_restore_references(
                connection,
                record,
                translate=translate,
            )

        def action(record):

            current = _validate_recovery_selection(
                path.parent,
                [record],
                required_status="quarantined",
            )[0]

            _verify_restore_references(
                connection,
                current,
                translate=translate,
            )

            restored = restore_quarantined_artwork(
                path.parent,
                current["entry_id"],
            )

            return {
                "entry_id": current["entry_id"],
                "size": current["size"],
                "manifest": restored["manifest"],
                "physical_move_performed": restored[
                    "physical_move_performed"
                ],
            }

        return _execute_batch(
            "restore",
            verified,
            action,
            "entry_id",
            progress,
        )


def execute_permanent_deletion(
    database_path,
    approved_records,
    translate=None,
    progress=None,
):
    """Permanently remove explicitly approved payloads."""

    path = Path(database_path).resolve(strict=True)

    approved = _approved_records(
        approved_records,
        "entry_id",
    )

    if not approved:
        return _batch_result("delete", approved)

    with _guarded_operation(path) as connection:

        verified = revalidate_permanent_deletion_selection(
            connection,
            path.parent,
            approved,
            translate=translate,
        )

        def action(record):

            deleted = permanently_delete_approved_artwork(
                connection,
                path.parent,
                record,
                translate=translate,
            )

            return {
                "entry_id": record["entry_id"],
                "size": deleted["size"],
                "manifest": deleted["manifest"],
                "physical_delete_performed": deleted[
                    "physical_delete_performed"
                ],
            }

        return _execute_batch(
            "delete",
            verified,
            action,
            "entry_id",
            progress,
        )


def execute_recovery(
    database_path,
    approved_records,
    progress=None,
):
    """Reconcile explicitly selected interrupted operations.

    Recovery never performs physical artwork deletion.
    """

    path = Path(database_path).resolve(strict=True)

    approved = _approved_records(
        approved_records,
        "entry_id",
    )

    if not approved:
        return _batch_result("recover", approved)

    with _guarded_operation(path):

        verified = _validate_recovery_selection(
            path.parent,
            approved,
        )

        def action(record):

            current = _validate_recovery_selection(
                path.parent,
                [record],
            )[0]

            recovered = reconcile_quarantine_entry(
                path.parent,
                current["entry_id"],
            )

            return {
                "entry_id": current["entry_id"],
                "size": current["size"],
                "manifest": recovered["manifest"],
                "previous_status": recovered[
                    "previous_status"
                ],
                "status": recovered["status"],
                "changed": recovered["changed"],
            }

        return _execute_batch(
            "recover",
            verified,
            action,
            "entry_id",
            progress,
        )
