"""Restricted cleanup of unassociated artwork database records."""

from resources.lib.artwork_audit import (
    ASSET_OWNERS,
    PATH_OWNERS,
    build_artwork_database_inventory,
)


ARTWORK_RECORDS = "unassociated_artwork"
DIRECTORY_RECORDS = "unassociated_directories"

_RECORD_TYPES = {
    ARTWORK_RECORDS: (
        "assets",
        "filepath",
        "asset_id",
        ASSET_OWNERS,
    ),
    DIRECTORY_RECORDS: (
        "assetpaths",
        "path",
        "assetpaths_id",
        PATH_OWNERS,
    ),
}


def _verify_connection(connection, writable=False):
    if not connection.in_transaction:
        raise RuntimeError(
            "Artwork cleanup requires an active transaction."
        )

    if writable and connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise RuntimeError(
            "Foreign key enforcement is required."
        )

    if connection.execute(
        "PRAGMA integrity_check"
    ).fetchall() != [("ok",)]:
        raise RuntimeError("Database integrity check failed.")

    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall():
        raise RuntimeError("Foreign key violations detected.")


def build_unassociated_artwork_review(connection):
    """Return independent, non-overlapping cleanup categories."""

    _verify_connection(connection)

    inventory = build_artwork_database_inventory(connection)

    artwork = []

    for group in inventory["unassociated_paths"]:
        for record in group["records"]:
            if record["owners"]:
                raise RuntimeError(
                    "Unexpected associated artwork candidate."
                )

            artwork.append({
                "kind": ARTWORK_RECORDS,
                "id": record["id"],
                "filepath": record["filepath"],
                "asset_type": record["asset_type"],
            })

    directories = []

    for record in inventory["unassociated_directory_records"]:
        if record["owners"]:
            raise RuntimeError(
                "Unexpected associated directory candidate."
            )

        directories.append({
            "kind": DIRECTORY_RECORDS,
            "id": record["id"],
            "path": record["path"],
            "asset_type": record["asset_type"],
        })

    artwork.sort(
        key=lambda r: (
            r["filepath"].casefold(),
            r["asset_type"],
            r["id"],
        )
    )

    directories.sort(
        key=lambda r: (
            r["path"].casefold(),
            r["asset_type"],
            r["id"],
        )
    )

    return {
        ARTWORK_RECORDS: artwork,
        DIRECTORY_RECORDS: directories,
        "artwork_count": len(artwork),
        "directory_count": len(directories),
        "total_count": len(artwork) + len(directories),
    }


def validate_unassociated_artwork_selection(
    connection,
    approved_records,
):
    """Reject malformed, duplicate, or stale approvals."""

    review = build_unassociated_artwork_review(connection)

    current = {
        (record["kind"], record["id"]): record
        for kind in _RECORD_TYPES
        for record in review[kind]
    }

    approved = {}

    for record in approved_records:
        if not isinstance(record, dict):
            raise RuntimeError("Invalid cleanup approval.")

        kind = record.get("kind")
        record_id = record.get("id")

        if not isinstance(kind, str) or kind not in _RECORD_TYPES:
            raise RuntimeError("Invalid cleanup category.")

        if not isinstance(record_id, str) or not record_id.strip():
            raise RuntimeError("Invalid cleanup record ID.")

        key = (kind, record_id)

        if key in approved:
            raise RuntimeError("Duplicate cleanup approval.")

        if current.get(key) != record:
            raise RuntimeError(
                "Cleanup inventory changed. Run the review again."
            )

        approved[key] = dict(record)

    return list(approved.values())


def _quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def _table_counts(connection):
    tables = connection.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()

    return {
        table: connection.execute(
            "SELECT COUNT(*) FROM " + _quote_identifier(table)
        ).fetchone()[0]
        for (table,) in tables
    }


def _protected_rows(connection):
    tables = (
        "assets",
        "assetpaths",
        "rom_assets",
        "romcollection_assets",
        "category_assets",
        "rom_assetpaths",
        "source_assetpaths",
    )

    result = {}

    for table in tables:
        quoted = _quote_identifier(table)

        cursor = connection.execute(
            "SELECT * FROM " + quoted + " ORDER BY rowid"
        )

        columns = tuple(
            description[0]
            for description in cursor.description
        )

        result[table] = (
            columns,
            cursor.fetchall(),
        )

    return result


def remove_unassociated_artwork_records(
    connection,
    approved_records,
):
    """Remove approved database records without touching artwork files.

    The caller owns the transaction, backup, and final commit.
    """

    _verify_connection(connection, writable=True)

    approved = validate_unassociated_artwork_selection(
        connection,
        approved_records,
    )

    result = {
        "removed_count": 0,
        "removed_asset_ids": [],
        "removed_directory_ids": [],
        "removed_asset_count": 0,
        "removed_directory_count": 0,
    }

    if not approved:
        return result

    counts_before = _table_counts(connection)
    rows_before = _protected_rows(connection)

    connection.execute(
        "SAVEPOINT akl_unassociated_artwork_cleanup"
    )

    try:
        for record in approved:
            kind = record["kind"]

            table, path_column, reference_column, owners = (
                _RECORD_TYPES[kind]
            )

            conditions = [
                "id = ?",
                path_column + " = ?",
                "asset_type = ?",
            ]

            for owner_table, _ in owners:
                conditions.append(
                    "NOT EXISTS (SELECT 1 FROM "
                    + owner_table
                    + " WHERE "
                    + reference_column
                    + " = "
                    + table
                    + ".id)"
                )

            cursor = connection.execute(
                "DELETE FROM "
                + table
                + " WHERE "
                + " AND ".join(conditions),
                (
                    record["id"],
                    record[path_column],
                    record["asset_type"],
                ),
            )

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Artwork ownership changed during cleanup."
                )

            if kind == ARTWORK_RECORDS:
                result["removed_asset_ids"].append(record["id"])
            else:
                result["removed_directory_ids"].append(record["id"])

        result["removed_asset_count"] = len(
            result["removed_asset_ids"]
        )

        result["removed_directory_count"] = len(
            result["removed_directory_ids"]
        )

        result["removed_count"] = (
            result["removed_asset_count"]
            + result["removed_directory_count"]
        )

        removed = {
            "assets": set(result["removed_asset_ids"]),
            "assetpaths": set(result["removed_directory_ids"]),
        }

        rows_after = _protected_rows(connection)

        for table, (columns, rows) in rows_before.items():
            expected = rows

            if table in removed:
                id_index = columns.index("id")

                expected = [
                    row
                    for row in rows
                    if row[id_index] not in removed[table]
                ]

            if rows_after[table] != (columns, expected):
                raise RuntimeError(
                    "Unexpected protected record change: " + table
                )

        expected_counts = dict(counts_before)

        expected_counts["assets"] -= (
            result["removed_asset_count"]
        )

        expected_counts["assetpaths"] -= (
            result["removed_directory_count"]
        )

        if _table_counts(connection) != expected_counts:
            raise RuntimeError(
                "Unexpected database table count changes."
            )

        if result["removed_count"] != len(approved):
            raise RuntimeError("Unexpected cleanup count.")

        _verify_connection(connection, writable=True)

        build_artwork_database_inventory(connection)

        connection.execute(
            "RELEASE SAVEPOINT akl_unassociated_artwork_cleanup"
        )

    except BaseException:
        connection.execute(
            "ROLLBACK TO SAVEPOINT akl_unassociated_artwork_cleanup"
        )

        connection.execute(
            "RELEASE SAVEPOINT akl_unassociated_artwork_cleanup"
        )

        raise

    return result
