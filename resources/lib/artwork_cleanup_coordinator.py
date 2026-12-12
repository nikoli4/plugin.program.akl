"""Transaction and backup coordinator for artwork record cleanup."""

import hashlib
import sqlite3
import uuid

from datetime import datetime
from pathlib import Path

from resources.lib.artwork_cleanup import (
    build_redundant_artwork_review,
    remove_redundant_artwork_records,
)


def _connect(database_path, mode):
    path = Path(database_path).resolve()

    connection = sqlite3.connect(
        path.as_uri() + "?mode=" + mode,
        uri=True,
        timeout=10.0,
    )

    try:
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    except BaseException:
        connection.close()
        raise


def _verify_database(connection):
    if connection.execute(
        "PRAGMA integrity_check"
    ).fetchall() != [("ok",)]:
        raise RuntimeError(
            "Database integrity verification failed"
        )

    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall():
        raise RuntimeError(
            "Database contains foreign key violations"
        )


def _file_sha256(path):
    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for block in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(block)

    return digest.hexdigest()


def _validate_approval(connection, approved_records):
    current = {
        record["id"]: record
        for record in build_redundant_artwork_review(
            connection
        )
    }

    seen = set()

    for record in approved_records:

        if not isinstance(record, dict):
            raise RuntimeError(
                "Invalid artwork cleanup approval"
            )

        record_id = record.get("id")

        if not isinstance(record_id, str) or not record_id.strip():
            raise RuntimeError(
                "Invalid approved artwork ID"
            )

        if record_id in seen:
            raise RuntimeError(
                "Duplicate approved artwork ID"
            )

        if current.get(record_id) != record:
            raise RuntimeError(
                "Artwork inventory changed. Run the review again."
            )

        seen.add(record_id)


def _create_verified_backup(
    database_path,
    approved_records,
    approval_validator=None,
    *,
    backup_prefix="akl-before-artwork-cleanup-",
):
    if backup_prefix not in (
        "akl-before-artwork-cleanup-",
        "akl-before-detached-rom-reconnection-",
    ):
        raise ValueError(
            "Unsupported maintenance backup prefix"
        )

    if approval_validator is None:
        approval_validator = _validate_approval

    database_path = Path(database_path).resolve()

    directory = (
        database_path.parent / "maintenance_backups"
    )

    directory.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )

    suffix = uuid.uuid4().hex[:8]

    backup_path = directory / (
        backup_prefix
        + timestamp
        + "-"
        + suffix
        + ".db"
    )

    source = None
    target = None
    created = False

    try:
        # Reserve a unique destination without overwriting
        # any existing backup.
        with backup_path.open("xb"):
            pass

        created = True

        source = _connect(database_path, "ro")
        target = _connect(backup_path, "rw")

        # The coordinator holds BEGIN IMMEDIATE on a separate
        # connection, preventing competing database writers.
        source.backup(target)

        target.execute("PRAGMA foreign_keys = ON")

        _verify_database(target)

        target.execute("BEGIN")

        approval_validator(
            target,
            approved_records,
        )

        target.rollback()

        target.close()
        target = None

        source.close()
        source = None

        size = backup_path.stat().st_size

        if size <= 0:
            raise RuntimeError(
                "Artwork cleanup backup is empty"
            )

        return {
            "backup_path": str(backup_path),
            "backup_size": size,
            "backup_sha256": _file_sha256(
                backup_path
            ),
        }

    except BaseException:
        if target is not None:
            target.close()
            target = None

        if source is not None:
            source.close()
            source = None

        # Only remove the incomplete backup created by
        # this invocation.
        if created:
            backup_path.unlink(missing_ok=True)

        raise

    finally:
        if target is not None:
            target.close()

        if source is not None:
            source.close()


def execute_approved_artwork_cleanup(
    database_path,
    approved_records,
):
    """Back up, revalidate, remove and commit approved records."""

    approved = [
        dict(record)
        for record in approved_records
    ]

    connection = _connect(database_path, "rw")

    try:
        connection.execute("BEGIN IMMEDIATE")

        _verify_database(connection)

        _validate_approval(
            connection,
            approved,
        )

        if not approved:
            connection.rollback()

            return {
                "removed_count": 0,
                "removed_asset_ids": [],
                "backup_path": None,
                "backup_size": 0,
                "backup_sha256": None,
            }

        backup = _create_verified_backup(
            database_path,
            approved,
        )

        # Revalidate after the backup and before any deletion.
        _validate_approval(
            connection,
            approved,
        )

        result = remove_redundant_artwork_records(
            connection,
            approved,
        )

        if result["removed_count"] != len(approved):
            raise RuntimeError(
                "Unexpected artwork cleanup count"
            )

        _verify_database(connection)

        result.update(backup)

        connection.commit()

        return result

    except BaseException:
        if connection.in_transaction:
            connection.rollback()

        # A successfully verified backup is intentionally
        # retained if a later cleanup operation fails.
        raise

    finally:
        connection.close()


def execute_approved_unassociated_artwork_cleanup(
    database_path,
    approved_records,
):
    """Back up and remove explicitly approved unassociated records.

    The caller must hold the AKL maintenance/recovery guard
    and prevent concurrent collection scans.
    """

    from resources.lib.unassociated_artwork_cleanup import (
        validate_unassociated_artwork_selection,
        remove_unassociated_artwork_records,
    )

    approved = []

    for record in approved_records:
        if not isinstance(record, dict):
            raise RuntimeError("Invalid cleanup approval.")

        approved.append(dict(record))

    database_path = Path(database_path).resolve(strict=True)

    connection = _connect(database_path, "rw")

    try:
        connection.execute("BEGIN IMMEDIATE")

        _verify_database(connection)

        approved = validate_unassociated_artwork_selection(
            connection,
            approved,
        )

        if not approved:
            connection.rollback()

            return {
                "removed_count": 0,
                "removed_asset_ids": [],
                "removed_directory_ids": [],
                "removed_asset_count": 0,
                "removed_directory_count": 0,
                "backup_path": None,
                "backup_size": 0,
                "backup_sha256": None,
            }

        backup = _create_verified_backup(
            database_path,
            approved,
            approval_validator=(
                validate_unassociated_artwork_selection
            ),
        )

        # Revalidate after backup creation.
        confirmed = validate_unassociated_artwork_selection(
            connection,
            approved,
        )

        if confirmed != approved:
            raise RuntimeError(
                "Cleanup approvals changed after backup."
            )

        result = remove_unassociated_artwork_records(
            connection,
            confirmed,
        )

        if result["removed_count"] != len(approved):
            raise RuntimeError(
                "Unexpected unassociated cleanup count."
            )

        _verify_database(connection)

        result.update(backup)

        connection.commit()

        return result

    except BaseException:
        if connection.in_transaction:
            connection.rollback()

        # Preserve any successfully verified backup.
        raise

    finally:
        connection.close()
