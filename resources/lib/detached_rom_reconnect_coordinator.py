'''Verified persistence coordinator for detached ROM reconnection.'''

import sqlite3

from copy import deepcopy
from pathlib import Path

from .artwork_cleanup_coordinator import (
    _connect,
    _verify_database,
    _create_verified_backup,
)

from .bulk_scrape_maintenance import (
    database_maintenance_guard,
)

from .detached_rom_reconnect import (
    build_detached_rom_reconnect_inventory,
    validate_detached_rom_reconnect_selection,
)

from .detached_rom_reconnect_transaction import (
    reconnect_approved_detached_roms,
    _verify_physical_identity,
)


def review_detached_rom_reconnections(database_path):
    '''Build a fresh read-only reconnection inventory.'''

    database_path = Path(database_path).resolve(strict=True)

    connection = sqlite3.connect(
        database_path.as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )

    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")

        _verify_database(connection)

        return build_detached_rom_reconnect_inventory(
            connection
        )

    finally:
        connection.close()


def _empty_result():
    return {
        "reconnected_count": 0,
        "reconnected_rom_ids": [],
        "source_ids": [],
        "reconnected_records": [],
        "backup_path": None,
        "backup_size": 0,
        "backup_sha256": None,
    }


def _require_operation_allowed(operation_allowed):
    if not callable(operation_allowed):
        raise RuntimeError(
            "A maintenance readiness callback is required."
        )

    if operation_allowed() is not True:
        raise RuntimeError(
            "Detached ROM reconnection is currently blocked."
        )


def execute_detached_rom_reconnection(
    database_path,
    approved_records,
    operation_allowed=None,
):
    '''Execute an explicitly approved reconnection batch.

    The caller must hold the collection scan lock for the
    complete operation and provide a readiness callback.

    A verified maintenance backup is required before any
    reconnection writes are permitted.
    '''

    _require_operation_allowed(operation_allowed)

    approvals = deepcopy(list(approved_records))

    database_path = Path(database_path).resolve(strict=True)

    with database_maintenance_guard(database_path.parent):

        _require_operation_allowed(operation_allowed)

        connection = _connect(database_path, "rw")

        try:
            connection.execute("BEGIN IMMEDIATE")

            _verify_database(connection)

            validated = validate_detached_rom_reconnect_selection(
                connection,
                approvals,
            )

            if not validated:
                connection.rollback()
                return _empty_result()

            if validated != approvals:
                raise RuntimeError(
                    "Reconnection approval mismatch."
                )

            _require_operation_allowed(operation_allowed)

            backup = _create_verified_backup(
                database_path,
                validated,
                approval_validator=(
                    validate_detached_rom_reconnect_selection
                ),
                backup_prefix="akl-before-detached-rom-reconnection-",
            )

            backup_path = Path(
                backup["backup_path"]
            ).resolve(strict=True)

            expected_directory = (
                database_path.parent / "maintenance_backups"
            ).resolve(strict=True)

            if backup_path.parent != expected_directory:
                raise RuntimeError(
                    "Unexpected maintenance backup location."
                )

            if backup_path == database_path:
                raise RuntimeError(
                    "Backup cannot be the active database."
                )

            if not backup_path.is_file():
                raise RuntimeError(
                    "Verified maintenance backup is missing."
                )

            if backup["backup_size"] <= 0:
                raise RuntimeError(
                    "Verified maintenance backup is empty."
                )

            if backup_path.stat().st_size != backup["backup_size"]:
                raise RuntimeError(
                    "Maintenance backup size changed."
                )

            digest = backup["backup_sha256"]

            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(
                    character not in "0123456789abcdef"
                    for character in digest.lower()
                )
            ):
                raise RuntimeError(
                    "Invalid maintenance backup digest."
                )

            _require_operation_allowed(operation_allowed)

            current = validate_detached_rom_reconnect_selection(
                connection,
                validated,
            )

            if current != validated:
                raise RuntimeError(
                    "Approvals changed during backup creation."
                )

            result = reconnect_approved_detached_roms(
                connection,
                current,
            )

            expected_ids = [
                approved["rom_id"]
                for approved in current
            ]

            if result["reconnected_count"] != len(current):
                raise RuntimeError(
                    "Unexpected reconnection count."
                )

            if result["reconnected_rom_ids"] != expected_ids:
                raise RuntimeError(
                    "Unexpected reconnected ROM identities."
                )

            _verify_database(connection)

            _require_operation_allowed(operation_allowed)

            for approved in current:
                _verify_physical_identity(approved)

            result.update(backup)

            connection.commit()

            return result

        except BaseException:

            if connection.in_transaction:
                connection.rollback()

            raise

        finally:
            connection.close()
