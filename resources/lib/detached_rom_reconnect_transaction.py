'''Restricted transaction for reconnecting explicitly detached ROMs.'''

from collections import Counter
from copy import deepcopy

from .detached_rom_reconnect import (
    _verify_connection,
    _local_file_identity,
    validate_detached_rom_reconnect_selection,
)


def _quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def _verify_write_connection(connection):
    _verify_connection(connection)

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise RuntimeError(
            "Foreign key enforcement must be enabled."
        )

    if connection.execute(
        "PRAGMA query_only"
    ).fetchone()[0] != 0:
        raise RuntimeError(
            "A writable database connection is required."
        )


def _database_snapshot(connection):
    schema = tuple(
        tuple(row)
        for row in connection.execute(
            "SELECT type, name, tbl_name, sql "
            "FROM sqlite_master "
            "ORDER BY type, name"
        )
    )

    tables = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' "
            "ORDER BY name"
        )
    ]

    contents = {}

    for table in tables:
        quoted = _quote_identifier(table)

        cursor = connection.execute(
            "SELECT * FROM " + quoted
        )

        columns = tuple(
            item[0] for item in cursor.description
        )

        rows = Counter(
            tuple(row) for row in cursor
        )

        contents[table] = {
            "columns": columns,
            "rows": rows,
        }

    return {
        "schema": schema,
        "tables": contents,
    }


def _remove_expected_row(rows, row):
    if rows[row] != 1:
        raise RuntimeError(
            "Expected exactly one matching database row."
        )

    del rows[row]


def _expected_reconnected_snapshot(before, approvals):
    expected = deepcopy(before)

    roms = expected["tables"]["roms"]
    scanner_data = expected["tables"]["scanned_roms_data"]

    rom_id_index = roms["columns"].index("id")
    source_index = roms["columns"].index("scanned_by_id")

    scanner_rom_index = scanner_data["columns"].index(
        "rom_id"
    )

    scanner_key_index = scanner_data["columns"].index(
        "data_key"
    )

    scanner_value_index = scanner_data["columns"].index(
        "data_value"
    )

    for approved in approvals:
        rom_id = approved["rom_id"]
        source_id = approved["source_id"]

        matching_roms = [
            row for row in roms["rows"]
            if row[rom_id_index] == rom_id
        ]

        if len(matching_roms) != 1:
            raise RuntimeError(
                "Expected exactly one original ROM."
            )

        original = matching_roms[0]

        if original[source_index] is not None:
            raise RuntimeError(
                "Original ROM is no longer detached."
            )

        updated = list(original)
        updated[source_index] = source_id

        _remove_expected_row(
            roms["rows"], original
        )

        roms["rows"][tuple(updated)] += 1

        matching_markers = [
            row for row in scanner_data["rows"]
            if (
                row[scanner_rom_index] == rom_id
                and row[scanner_key_index] == "source_detached"
                and row[scanner_value_index] == "1"
            )
        ]

        if len(matching_markers) != 1:
            raise RuntimeError(
                "Expected exactly one detachment marker."
            )

        _remove_expected_row(
            scanner_data["rows"],
            matching_markers[0],
        )

    return expected


def _verify_expected_snapshot(connection, expected):
    actual = _database_snapshot(connection)

    if actual["schema"] != expected["schema"]:
        raise RuntimeError(
            "Unexpected database schema change."
        )

    if set(actual["tables"]) != set(expected["tables"]):
        raise RuntimeError(
            "Unexpected database table inventory change."
        )

    for table in sorted(expected["tables"]):
        if actual["tables"][table] != expected["tables"][table]:
            raise RuntimeError(
                "Unexpected database changes in table: " + table
            )


def _verify_physical_identity(approved):
    current = _local_file_identity(approved["file"])

    if current != approved["file_identity"]:
        raise RuntimeError(
            "Physical ROM identity changed: "
            + approved["rom_id"]
        )


def reconnect_approved_detached_roms(
    connection,
    approved_records,
):
    '''Reconnect exact approved ROMs inside a caller-owned transaction.

    The caller must hold the database write reservation and
    maintenance guards, create a verified backup, and commit
    only after successful completion.

    This function never commits the outer transaction.
    '''

    _verify_write_connection(connection)

    approvals = validate_detached_rom_reconnect_selection(
        connection,
        deepcopy(list(approved_records)),
    )

    result = {
        "reconnected_count": 0,
        "reconnected_rom_ids": [],
        "source_ids": [],
        "reconnected_records": [],
    }

    if not approvals:
        return result

    connection.execute(
        "SAVEPOINT akl_detached_rom_reconnect"
    )

    try:
        before = _database_snapshot(connection)

        expected = _expected_reconnected_snapshot(
            before,
            approvals,
        )

        # Repeat eligibility validation immediately before
        # permitting any database changes.
        current = validate_detached_rom_reconnect_selection(
            connection,
            approvals,
        )

        if current != approvals:
            raise RuntimeError(
                "Reconnection approvals changed."
            )

        for approved in approvals:
            rom_id = approved["rom_id"]
            source_id = approved["source_id"]

            _verify_physical_identity(approved)

            cursor = connection.execute(
                "UPDATE roms "
                "SET scanned_by_id=? "
                "WHERE id=? "
                "AND scanned_by_id IS NULL",
                (source_id, rom_id),
            )

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "ROM source assignment failed: " + rom_id
                )

            cursor = connection.execute(
                "DELETE FROM scanned_roms_data "
                "WHERE rom_id=? "
                "AND data_key='source_detached' "
                "AND data_value='1'",
                (rom_id,),
            )

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Detachment marker removal failed: " + rom_id
                )

            result["reconnected_rom_ids"].append(rom_id)

            result["reconnected_records"].append({
                "rom_id": rom_id,
                "name": approved["name"],
                "platform": approved["platform"],
                "source_id": source_id,
                "source_name": approved["source_name"],
            })

        result["reconnected_count"] = len(
            result["reconnected_rom_ids"]
        )

        result["source_ids"] = sorted({
            approved["source_id"]
            for approved in approvals
        })

        if result["reconnected_count"] != len(approvals):
            raise RuntimeError(
                "Reconnection count mismatch."
            )

        _verify_expected_snapshot(
            connection,
            expected,
        )

        _verify_write_connection(connection)

        # Reject a batch if a physical ROM changed during
        # database processing.
        for approved in approvals:
            _verify_physical_identity(approved)

        connection.execute(
            "RELEASE SAVEPOINT akl_detached_rom_reconnect"
        )

        return result

    except BaseException:
        connection.execute(
            "ROLLBACK TO SAVEPOINT akl_detached_rom_reconnect"
        )

        connection.execute(
            "RELEASE SAVEPOINT akl_detached_rom_reconnect"
        )

        raise
