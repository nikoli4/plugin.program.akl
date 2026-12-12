"""Protected execution of approved scraper temporary file cleanup.

The caller must exclude active Kodi scraping and scanning
operations for the entire execution scope.

Physical deletion is irreversible. Completed deletions
are reported independently of later failures or cancellation.
No database records are modified.
"""

import logging
import sqlite3
import time

from pathlib import Path

from resources.lib.bulk_scrape_maintenance import (
    database_maintenance_guard,
)

from resources.lib.artwork_file_audit import (
    ArtworkAuditCancelled,
    _local_path,
    _path_key,
)

from resources.lib.unused_artwork_cleanup import (
    _ArtworkReferenceIndex,
)

from resources.lib.temporary_file_cleanup import (
    DEFAULT_MINIMUM_AGE_HOURS,
    _validate_minimum_age,
    _verify_connection,
    _inspect_candidate,
    build_temporary_file_review,
    revalidate_temporary_file_selection,
)


logger = logging.getLogger(__name__)


def _connect(database_path, mode):
    connection = sqlite3.connect(
        database_path.as_uri() + "?mode=" + mode,
        uri=True,
        timeout=10,
    )

    try:
        connection.execute("PRAGMA foreign_keys=ON")

        if connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone() != (1,):
            raise RuntimeError(
                "Foreign key enforcement unavailable."
            )

        return connection

    except BaseException:
        connection.close()
        raise


def _copy_approvals(approved_records):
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
        approved.append(dict(record))

    return approved


def _new_result(approved):
    return {
        "approved_count": len(approved),
        "removed_count": 0,
        "removed_bytes": 0,
        "removed_files": [],
        "remaining_count": len(approved),
        "remaining_files": [
            record["filepath"]
            for record in approved
        ],
        "cancelled": False,
        "failed": False,
        "failed_file": None,
        "error": None,
        "database_verified": False,
    }


def _record_removal(result, record):
    result["removed_files"].append(
        dict(record)
    )

    result["removed_count"] += 1
    result["removed_bytes"] += record["size"]

    result["remaining_files"].remove(
        record["filepath"]
    )

    result["remaining_count"] = len(
        result["remaining_files"]
    )


def _record_failure(result, filepath, error):
    result["failed"] = True
    result["failed_file"] = filepath
    result["error"] = str(error)

    logger.error(
        "TEMPORARY_FILE_CLEANUP: Failed. "
        "path=%s removed=%d error=%s",
        filepath,
        result["removed_count"],
        error,
    )


def review_temporary_files(
    database_path,
    additional_directories=None,
    minimum_age_hours=DEFAULT_MINIMUM_AGE_HOURS,
    progress=None,
    translate=None,
):
    """Build a fresh read-only cleanup review."""

    path = Path(database_path).resolve(strict=True)

    connection = _connect(path, "ro")

    try:
        connection.execute("BEGIN")

        return build_temporary_file_review(
            connection,
            additional_directories=additional_directories,
            minimum_age_hours=minimum_age_hours,
            progress=progress,
            translate=translate,
        )

    finally:
        connection.close()


def execute_temporary_file_cleanup(
    database_path,
    approved_records,
    additional_directories=None,
    minimum_age_hours=DEFAULT_MINIMUM_AGE_HOURS,
    progress=None,
    translate=None,
    operation_allowed=None,
):
    """Permanently remove only freshly verified approved files.

    operation_allowed must confirm that the caller's
    active-operation exclusion remains in effect.

    progress receives completed, total and filepath.
    Returning False cancels before the next deletion.

    The database reservation and recovery guard are retained
    throughout revalidation and physical deletion.
    """

    minimum_age_ns = _validate_minimum_age(
        minimum_age_hours
    )

    approved = _copy_approvals(approved_records)

    result = _new_result(approved)

    if not approved:
        return result

    if not callable(operation_allowed):
        raise RuntimeError(
            "Active-operation protection is required."
        )

    if not operation_allowed():
        raise RuntimeError(
            "Temporary file cleanup is currently blocked."
        )

    path = Path(database_path).resolve(strict=True)

    if additional_directories is not None:
        additional_directories = tuple(
            additional_directories
        )

    try:
        with database_maintenance_guard(path.parent):

            if not operation_allowed():
                raise RuntimeError(
                    "Temporary file cleanup is currently blocked."
                )

            connection = _connect(path, "rw")

            try:
                connection.execute("BEGIN IMMEDIATE")

                _verify_connection(connection)

                try:
                    verified = (
                        revalidate_temporary_file_selection(
                            connection,
                            approved,
                            additional_directories=(
                                additional_directories
                            ),
                            minimum_age_hours=(
                                minimum_age_hours
                            ),
                            translate=translate,
                        )
                    )

                except ArtworkAuditCancelled:
                    result["cancelled"] = True
                    return result

                if verified != approved:
                    raise RuntimeError(
                        "Approved temporary file selection changed."
                    )

                reference_index = _ArtworkReferenceIndex(
                    connection,
                    translate=translate,
                )

                cutoff_ns = (
                    time.time_ns() - minimum_age_ns
                )

                total = len(verified)

                for index, record in enumerate(verified):

                    filepath = record["filepath"]

                    try:
                        if not operation_allowed():
                            raise RuntimeError(
                                "Active-operation protection "
                                "is no longer available."
                            )

                        if progress is not None:
                            if progress(
                                index,
                                total,
                                filepath,
                            ) is False:
                                result["cancelled"] = True
                                break

                        if not operation_allowed():
                            raise RuntimeError(
                                "Temporary file cleanup "
                                "is currently blocked."
                            )

                        candidate, reason = (
                            _inspect_candidate(
                                record,
                                reference_index,
                                cutoff_ns,
                            )
                        )

                        if candidate != record or reason:
                            raise RuntimeError(
                                "Temporary file changed or "
                                "is protected: "
                                + str(reason)
                            )

                        temporary_path = Path(filepath)

                        # This is the only physical deletion
                        # operation in this module.
                        temporary_path.unlink()

                        _record_removal(
                            result,
                            record,
                        )

                        logger.info(
                            "TEMPORARY_FILE_CLEANUP: "
                            "Removed path=%s bytes=%d",
                            filepath,
                            record["size"],
                        )

                    except Exception as exc:
                        _record_failure(
                            result,
                            filepath,
                            exc,
                        )
                        break

                _verify_connection(connection)

                result["database_verified"] = True

                # No database changes are intended.
                # Release the reservation without committing.
                connection.rollback()

            finally:
                try:
                    if connection.in_transaction:
                        connection.rollback()
                finally:
                    connection.close()

    except Exception as exc:

        # Physical deletions cannot be rolled back.
        # Never discard the result of completed deletions.

        if result["removed_count"]:
            _record_failure(
                result,
                None,
                exc,
            )
        else:
            raise

    logger.info(
        "TEMPORARY_FILE_CLEANUP: Finished. "
        "approved=%d removed=%d bytes=%d "
        "remaining=%d cancelled=%s failed=%s",
        result["approved_count"],
        result["removed_count"],
        result["removed_bytes"],
        result["remaining_count"],
        result["cancelled"],
        result["failed"],
    )

    return result
