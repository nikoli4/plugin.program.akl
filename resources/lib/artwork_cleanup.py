"""Restricted database cleanup for redundant artwork records."""

from resources.lib.artwork_audit import (
    build_artwork_database_inventory,
)


def build_redundant_artwork_review(connection):
    """Return the current verified redundant artwork candidates."""

    inventory = build_artwork_database_inventory(connection)

    return [
        dict(record)
        for record in inventory["redundant_records"]
    ]


def remove_redundant_artwork_records(
    connection,
    approved_records,
):
    """Remove approved redundant records inside a caller-owned transaction.

    This function never commits, creates backups, or modifies physical
    artwork files. The transaction coordinator must handle backup,
    commit, and rollback.
    """

    if not connection.in_transaction:
        raise RuntimeError(
            "Artwork cleanup requires an active transaction"
        )

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise RuntimeError(
            "Artwork cleanup requires foreign key enforcement"
        )

    if connection.execute(
        "PRAGMA integrity_check"
    ).fetchall() != [("ok",)]:
        raise RuntimeError(
            "Database integrity check failed"
        )

    before = build_artwork_database_inventory(connection)

    current = {
        record["id"]: record
        for record in before["redundant_records"]
    }

    approved = {}

    for record in approved_records:
        if not isinstance(record, dict):
            raise RuntimeError(
                "Invalid approved artwork record"
            )

        record_id = record.get("id")

        if not isinstance(record_id, str) or not record_id.strip():
            raise RuntimeError(
                "Invalid approved artwork record ID"
            )

        if record_id in approved:
            raise RuntimeError(
                "Duplicate approved artwork record"
            )

        if current.get(record_id) != record:
            raise RuntimeError(
                "Artwork cleanup inventory has changed"
            )

        approved[record_id] = dict(record)

    if not approved:
        return {
            "removed_count": 0,
            "removed_asset_ids": [],
        }

    tables = [
        row[0]
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name NOT LIKE 'sqlite_%'
            ORDER BY name
            """
        )
    ]

    def table_counts():
        counts = {}

        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'

            counts[table] = connection.execute(
                "SELECT COUNT(*) FROM " + quoted
            ).fetchone()[0]

        return counts

    counts_before = table_counts()

    assets_before = connection.execute(
        """
        SELECT id, filepath, asset_type
        FROM assets
        ORDER BY id
        """
    ).fetchall()

    owners_before = {}

    for table in (
        "rom_assets",
        "romcollection_assets",
        "category_assets",
    ):
        owners_before[table] = connection.execute(
            "SELECT * FROM " + table + " ORDER BY rowid"
        ).fetchall()

    removed_ids = []

    # A savepoint also protects callers from partial cleanup
    # if an exception occurs after the first deletion.
    connection.execute(
        "SAVEPOINT akl_redundant_artwork_cleanup"
    )

    try:
        for record_id, record in approved.items():

            cursor = connection.execute(
                """
                DELETE FROM assets
                WHERE id = ?
                  AND filepath = ?
                  AND asset_type = ?
                  AND NOT EXISTS (
                      SELECT 1
                      FROM rom_assets
                      WHERE asset_id = assets.id
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM romcollection_assets
                      WHERE asset_id = assets.id
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM category_assets
                      WHERE asset_id = assets.id
                  )
                  AND EXISTS (
                      SELECT 1
                      FROM assets AS retained
                      WHERE retained.id = ?
                        AND retained.id != assets.id
                        AND retained.filepath = assets.filepath
                        AND retained.asset_type = assets.asset_type
                        AND (
                            EXISTS (
                                SELECT 1
                                FROM rom_assets
                                WHERE asset_id = retained.id
                            )
                            OR EXISTS (
                                SELECT 1
                                FROM romcollection_assets
                                WHERE asset_id = retained.id
                            )
                            OR EXISTS (
                                SELECT 1
                                FROM category_assets
                                WHERE asset_id = retained.id
                            )
                        )
                  )
                """,
                (
                    record_id,
                    record["filepath"],
                    record["asset_type"],
                    record["retained_id"],
                ),
            )

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Artwork ownership changed during cleanup"
                )

            removed_ids.append(record_id)

        after = build_artwork_database_inventory(connection)

        expected_count = len(removed_ids)

        if after["asset_count"] != (
            before["asset_count"] - expected_count
        ):
            raise RuntimeError(
                "Unexpected artwork record count"
            )

        if after["unassociated_asset_count"] != (
            before["unassociated_asset_count"] - expected_count
        ):
            raise RuntimeError(
                "Unexpected unassociated artwork count"
            )

        if after["associated_asset_count"] != (
            before["associated_asset_count"]
        ):
            raise RuntimeError(
                "Associated artwork count changed"
            )

        for key in (
            "shared_paths",
            "unassociated_paths",
            "conflicting_paths",
            "invalid_asset_records",
            "directory_groups",
            "unassociated_directory_records",
            "unassociated_directory_groups",
            "invalid_directory_records",
        ):
            if before[key] != after[key]:
                raise RuntimeError(
                    "Protected inventory changed: " + key
                )

        if after["distinct_asset_paths"] != (
            before["distinct_asset_paths"]
        ):
            raise RuntimeError(
                "Distinct artwork paths changed"
            )

        removed_set = set(removed_ids)

        expected_assets = [
            row
            for row in assets_before
            if row[0] not in removed_set
        ]

        actual_assets = connection.execute(
            """
            SELECT id, filepath, asset_type
            FROM assets
            ORDER BY id
            """
        ).fetchall()

        if actual_assets != expected_assets:
            raise RuntimeError(
                "Unexpected artwork record changes"
            )

        for table, rows in owners_before.items():
            actual = connection.execute(
                "SELECT * FROM " + table + " ORDER BY rowid"
            ).fetchall()

            if actual != rows:
                raise RuntimeError(
                    "Artwork ownership changed: " + table
                )

        counts_after = table_counts()

        for table, count in counts_before.items():
            expected = count

            if table == "assets":
                expected -= expected_count

            if counts_after[table] != expected:
                raise RuntimeError(
                    "Unexpected table count change: " + table
                )

        if connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall():
            raise RuntimeError(
                "Foreign key violations detected"
            )

        if connection.execute(
            "PRAGMA integrity_check"
        ).fetchall() != [("ok",)]:
            raise RuntimeError(
                "Post-cleanup integrity check failed"
            )

        connection.execute(
            "RELEASE SAVEPOINT akl_redundant_artwork_cleanup"
        )

    except BaseException:
        connection.execute(
            "ROLLBACK TO SAVEPOINT akl_redundant_artwork_cleanup"
        )

        connection.execute(
            "RELEASE SAVEPOINT akl_redundant_artwork_cleanup"
        )

        raise

    return {
        "removed_count": len(removed_ids),
        "removed_asset_ids": removed_ids,
    }
