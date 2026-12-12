"""Restricted database removal of previously verified dead ROMs.

The caller must reserve write access, revalidate the approved
ROM inventory, create a backup, and manage commit or rollback.

This module never modifies physical ROM or artwork files.
"""

ROM_DEPENDENCIES = (
    "managed_launches",
    "rom_assetpaths",
    "rom_assets",
    "rom_launchers",
    "roms_in_category",
    "roms_in_romcollection",
    "scanned_roms_data",
)

METADATA_OWNERS = (
    "roms",
    "romcollections",
    "categories",
)

METADATA_DEPENDENCIES = (
    "metadata_assetmappings",
    "metatags",
)

PROTECTED_TABLES = (
    "assets",
    "assetpaths",
    "assetmappings",
    "tags",
    "launchers",
    "sources",
    "romcollections",
    "categories",
    "source_launchers",
    "source_assetpaths",
    "romcollection_launchers",
    "romcollection_assets",
    "category_assets",
    "collection_source_ruleset",
    "import_rule",
)


def _normalize_rom_ids(rom_ids):
    if not isinstance(rom_ids, (list, tuple)):
        raise ValueError("Invalid ROM removal inventory")

    result = []

    for rom_id in rom_ids:
        if (
            not isinstance(rom_id, str)
            or not rom_id.strip()
            or rom_id != rom_id.strip()
            or any(ord(char) < 32 for char in rom_id)
        ):
            raise ValueError("Invalid ROM ID")

        result.append(rom_id)

    return list(dict.fromkeys(result))


def _scalar(connection, sql, parameters=()):
    row = connection.execute(
        sql, parameters
    ).fetchone()

    if row is None:
        raise RuntimeError("Expected database result")

    return row[0]


def _protected_counts(connection):
    return {
        table: _scalar(
            connection,
            f"SELECT COUNT(*) FROM {table}"
        )
        for table in PROTECTED_TABLES
    }


def _verify_integrity(connection):
    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchone() is not None:
        raise RuntimeError(
            "Database contains foreign key violations"
        )

    results = connection.execute(
        "PRAGMA integrity_check"
    ).fetchall()

    if len(results) != 1 or results[0][0] != "ok":
        raise RuntimeError(
            "Database integrity verification failed"
        )


def _verify_dependencies(connection):
    """Reject unexpected ROM or metadata FK dependencies."""

    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()

    for row in tables:
        table = row[0]
        quoted = '"' + table.replace('"', '""') + '"'

        foreign_keys = connection.execute(
            f"PRAGMA foreign_key_list({quoted})"
        ).fetchall()

        for fk in foreign_keys:
            parent = fk[2]
            column = fk[3]

            if parent == "roms":
                if (
                    table not in ROM_DEPENDENCIES
                    or column != "rom_id"
                    or fk[4] != "id"
                ):
                    raise RuntimeError(
                        "Unexpected ROM dependency: " + table
                    )

            elif parent == "metadata":
                if (
                    table not in (
                        METADATA_OWNERS
                        + METADATA_DEPENDENCIES
                    )
                    or column != "metadata_id"
                    or fk[4] != "id"
                ):
                    raise RuntimeError(
                        "Unexpected metadata dependency: "
                        + table
                    )


def _remove_unowned_metadata(connection, metadata_id):
    if metadata_id is None:
        return False

    for table in METADATA_OWNERS:
        owner = connection.execute(
            f"SELECT 1 FROM {table} "
            "WHERE metadata_id = ? LIMIT 1",
            (metadata_id,)
        ).fetchone()

        if owner is not None:
            return False

    for table in METADATA_DEPENDENCIES:
        connection.execute(
            f"DELETE FROM {table} WHERE metadata_id = ?",
            (metadata_id,)
        )

    cursor = connection.execute(
        "DELETE FROM metadata WHERE id = ?",
        (metadata_id,)
    )

    if cursor.rowcount != 1:
        raise RuntimeError(
            "Metadata removal could not be verified"
        )

    return True


def remove_verified_roms(connection, rom_ids):
    """Remove approved ROM IDs within a caller-owned transaction.

    No filesystem checks, backups or commits are performed here.
    The caller must roll back if this function raises.
    """

    if not connection.in_transaction:
        raise RuntimeError(
            "ROM removal requires an active transaction"
        )

    if _scalar(connection, "PRAGMA foreign_keys") != 1:
        raise RuntimeError(
            "ROM removal requires foreign key enforcement"
        )

    rom_ids = _normalize_rom_ids(rom_ids)

    result = {
        "removed_count": 0,
        "removed_rom_ids": [],
        "removed_metadata_count": 0,
        "source_ids": [],
        "collection_ids": [],
        "category_ids": [],
        "root_category_affected": False,
    }

    if not rom_ids:
        return result

    _verify_integrity(connection)
    _verify_dependencies(connection)

    protected_before = _protected_counts(connection)

    rom_count_before = _scalar(
        connection, "SELECT COUNT(*) FROM roms"
    )

    metadata_count_before = _scalar(
        connection, "SELECT COUNT(*) FROM metadata"
    )

    metadata_ids = set()
    source_ids = set()
    collection_ids = set()
    category_ids = set()

    # Validate the complete inventory and capture affected
    # views before performing any destructive SQL.
    for rom_id in rom_ids:
        row = connection.execute(
            "SELECT metadata_id, scanned_by_id "
            "FROM roms WHERE id = ?",
            (rom_id,)
        ).fetchone()

        if row is None:
            raise RuntimeError(
                "Approved ROM no longer exists: " + rom_id
            )

        metadata_id, source_id = row[0], row[1]

        if metadata_id is not None:
            metadata_ids.add(metadata_id)

        if source_id:
            source_ids.add(source_id)

        for membership in connection.execute(
            "SELECT romcollection_id "
            "FROM roms_in_romcollection WHERE rom_id = ?",
            (rom_id,)
        ):
            if membership[0]:
                collection_ids.add(membership[0])

        for membership in connection.execute(
            "SELECT category_id "
            "FROM roms_in_category WHERE rom_id = ?",
            (rom_id,)
        ):
            if membership[0]:
                category_ids.add(membership[0])
            else:
                result["root_category_affected"] = True

    # Remove only associations belonging to approved ROMs.
    for rom_id in rom_ids:
        for table in ROM_DEPENDENCIES:
            connection.execute(
                f"DELETE FROM {table} WHERE rom_id = ?",
                (rom_id,)
            )

        cursor = connection.execute(
            "DELETE FROM roms WHERE id = ?",
            (rom_id,)
        )

        if cursor.rowcount != 1:
            raise RuntimeError(
                "ROM removal could not be verified: " + rom_id
            )

        result["removed_rom_ids"].append(rom_id)

    # Preserve metadata still owned by another library object.
    for metadata_id in sorted(metadata_ids):
        if _remove_unowned_metadata(
            connection, metadata_id
        ):
            result["removed_metadata_count"] += 1

    # Verify that every approved ROM and its dependencies
    # are absent before allowing the caller to commit.
    for rom_id in rom_ids:
        if connection.execute(
            "SELECT 1 FROM roms WHERE id = ?",
            (rom_id,)
        ).fetchone() is not None:
            raise RuntimeError("ROM remains after removal")

        for table in ROM_DEPENDENCIES:
            if connection.execute(
                f"SELECT 1 FROM {table} "
                "WHERE rom_id = ? LIMIT 1",
                (rom_id,)
            ).fetchone() is not None:
                raise RuntimeError(
                    "ROM dependency remains: " + table
                )

    if _protected_counts(connection) != protected_before:
        raise RuntimeError(
            "Protected library table counts changed"
        )

    if _scalar(
        connection, "SELECT COUNT(*) FROM roms"
    ) != rom_count_before - len(rom_ids):
        raise RuntimeError("Unexpected ROM count change")

    if _scalar(
        connection, "SELECT COUNT(*) FROM metadata"
    ) != (
        metadata_count_before
        - result["removed_metadata_count"]
    ):
        raise RuntimeError("Unexpected metadata count change")

    _verify_integrity(connection)

    result["removed_count"] = len(rom_ids)
    result["source_ids"] = sorted(source_ids)
    result["collection_ids"] = sorted(collection_ids)
    result["category_ids"] = sorted(category_ids)

    return result