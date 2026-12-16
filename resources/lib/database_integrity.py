"""Conservative repair of historical AKL database relationships."""

import hashlib
import logging
import pathlib
import sqlite3
import uuid

from collections import defaultdict
from datetime import datetime


logger = logging.getLogger(__name__)


REPAIRABLE_ASSOCIATIONS = {
    "rom_assetpaths",
    "rom_assets",
    "rom_launchers",
    "romcollection_assets",
    "romcollection_launchers",
    "roms_in_romcollection",
    "roms_in_category",
    "scanned_roms_data",
    "source_assetpaths",
    "source_launchers",
    "category_assets",
}


def _quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _check_integrity(connection):
    results = connection.execute(
        "PRAGMA integrity_check"
    ).fetchall()

    if len(results) != 1 or results[0][0] != "ok":
        raise RuntimeError("SQLite integrity check failed")


def _foreign_key_inventory(connection):
    inventory = defaultdict(set)

    for row in connection.execute("PRAGMA foreign_key_check"):
        table, rowid, parent, foreign_key_id = row

        if rowid is None:
            raise RuntimeError(
                "Unsupported foreign key record in " + table
            )

        if table == "roms":
            if parent != "sources":
                raise RuntimeError(
                    "Unsupported ROM foreign key violation: "
                    + parent
                )

            foreign_keys = connection.execute(
                "PRAGMA foreign_key_list(roms)"
            ).fetchall()

            matching = [
                fk for fk in foreign_keys
                if fk[0] == foreign_key_id
                and fk[2] == "sources"
                and fk[3] == "scanned_by_id"
            ]

            if len(matching) != 1:
                raise RuntimeError(
                    "Unexpected ROM source constraint"
                )

        elif table not in REPAIRABLE_ASSOCIATIONS:
            raise RuntimeError(
                "Unsupported foreign key violation: "
                + table + " -> " + parent
            )

        inventory[table].add(rowid)

    return inventory


def _invalid_rulesets(connection):
    return connection.execute(
        """
        SELECT csr.rowid, csr.ruleset_id
        FROM collection_source_ruleset csr
        LEFT JOIN sources s ON s.id = csr.source_id
        LEFT JOIN romcollections c ON c.id = csr.collection_id
        WHERE s.id IS NULL OR c.id IS NULL
        """
    ).fetchall()


def _orphan_import_rules(connection):
    return connection.execute(
        """
        SELECT COUNT(*)
        FROM import_rule ir
        LEFT JOIN collection_source_ruleset csr
            ON csr.ruleset_id = ir.ruleset_id
        WHERE csr.ruleset_id IS NULL
        """
    ).fetchone()[0]


def _create_backup(database):
    backup_directory = database.parent / "integrity_backups"
    backup_directory.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    backup = backup_directory / (
        "akl-before-integrity-repair-"
        + timestamp
        + "-"
        + uuid.uuid4().hex[:8]
        + ".db"
    )

    source = None
    destination = None

    try:
        source = sqlite3.connect(
            database.as_uri() + "?mode=ro",
            uri=True
        )

        destination = sqlite3.connect(str(backup))

        source.backup(destination)

        _check_integrity(destination)

    finally:
        if destination is not None:
            destination.close()

        if source is not None:
            source.close()

    checksum = hashlib.sha256(
        backup.read_bytes()
    ).hexdigest()

    logger.info(
        "DB_INTEGRITY: Backup created: %s SHA256=%s",
        backup,
        checksum
    )

    return backup


def _recover_source_configuration(
    connection,
    rom_id,
    source_id,
    changes
):
    launchers = connection.execute(
        """
        SELECT DISTINCT sl.launcher_id
        FROM source_launchers sl
        JOIN launchers l ON l.id = sl.launcher_id
        WHERE sl.source_id = ?
        """,
        (source_id,)
    ).fetchall()

    for row in launchers:
        launcher_id = row[0]

        existing = connection.execute(
            """
            SELECT 1
            FROM rom_launchers
            WHERE rom_id = ? AND launcher_id = ?
            """,
            (rom_id, launcher_id)
        ).fetchone()

        if existing is None:
            connection.execute(
                """
                INSERT INTO rom_launchers
                    (rom_id, launcher_id, is_default)
                VALUES (?, ?, 0)
                """,
                (rom_id, launcher_id)
            )

            changes["recovered_launchers"] += 1

    source_paths = connection.execute(
        """
        SELECT DISTINCT ap.id, ap.asset_type, ap.path
        FROM source_assetpaths sap
        JOIN assetpaths ap ON ap.id = sap.assetpaths_id
        WHERE sap.source_id = ?
        """,
        (source_id,)
    ).fetchall()

    paths_by_type = defaultdict(list)

    for assetpath_id, asset_type, path in source_paths:
        paths_by_type[asset_type].append(
            (assetpath_id, path)
        )

    for asset_type, candidates in paths_by_type.items():
        existing = connection.execute(
            """
            SELECT 1
            FROM rom_assetpaths rap
            JOIN assetpaths ap
                ON ap.id = rap.assetpaths_id
            WHERE rap.rom_id = ?
                AND ap.asset_type = ?
            """,
            (rom_id, asset_type)
        ).fetchone()

        if existing is not None:
            continue

        distinct_paths = {
            path for _, path in candidates
        }

        if len(distinct_paths) != 1:
            raise RuntimeError(
                "Ambiguous historical artwork directory "
                "for ROM " + rom_id
                + ", type " + asset_type
            )

        path = next(iter(distinct_paths))

        if not path or not path.strip():
            raise RuntimeError(
                "Invalid historical artwork directory"
            )

        assetpath_id = sorted(
            item[0] for item in candidates
        )[0]

        connection.execute(
            """
            INSERT INTO rom_assetpaths
                (rom_id, assetpaths_id)
            VALUES (?, ?)
            """,
            (rom_id, assetpath_id)
        )

        changes["recovered_artwork_paths"] += 1


def _detach_rom(connection, rowid, changes):
    row = connection.execute(
        """
        SELECT r.id, r.scanned_by_id
        FROM roms r
        LEFT JOIN sources s ON s.id = r.scanned_by_id
        WHERE r.rowid = ?
            AND r.scanned_by_id IS NOT NULL
            AND s.id IS NULL
        """,
        (rowid,)
    ).fetchone()

    if row is None:
        raise RuntimeError(
            "Unexpected ROM source relationship"
        )

    rom_id, source_id = row

    if source_id.strip():
        _recover_source_configuration(
            connection,
            rom_id,
            source_id,
            changes
        )

        connection.execute(
            """
            DELETE FROM scanned_roms_data
            WHERE rom_id = ?
                AND data_key = 'source_detached'
            """,
            (rom_id,)
        )

        connection.execute(
            """
            INSERT INTO scanned_roms_data
                (rom_id, data_key, data_value)
            VALUES (?, 'source_detached', '1')
            """,
            (rom_id,)
        )

        changes["detachment_markers"] += 1

    cursor = connection.execute(
        """
        UPDATE roms
        SET scanned_by_id = NULL
        WHERE rowid = ?
        """,
        (rowid,)
    )

    if cursor.rowcount != 1:
        raise RuntimeError("ROM detachment failed")

    changes["detached_roms"] += 1


def repair_database_integrity(database_path, before_change=None):
    """Repair supported historical relationships transactionally.

    An affected database is backed up before modification.
    Unsupported or ambiguous relationships abort the repair.
    No physical ROM or artwork files are modified.
    """

    database = pathlib.Path(database_path).resolve()

    if not database.is_file():
        raise RuntimeError("Database file does not exist")

    connection = sqlite3.connect(
        database.as_uri() + "?mode=rw",
        uri=True,
        isolation_level=None,
        timeout=30
    )

    backup = None
    changes = defaultdict(int)

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        if connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] != 1:
            raise RuntimeError(
                "Foreign key enforcement unavailable"
            )

        connection.execute("BEGIN IMMEDIATE")

        _check_integrity(connection)

        inventory = _foreign_key_inventory(connection)
        rulesets = _invalid_rulesets(connection)

        if _orphan_import_rules(connection):
            raise RuntimeError(
                "Unattached import rules require review"
            )

        if not inventory and not rulesets:
            connection.commit()

            logger.info(
                "DB_INTEGRITY: Database already clean"
            )

            return {
                "status": "clean",
                "backup": None,
                "changes": {},
            }

        for _, ruleset_id in rulesets:
            dependent = connection.execute(
                """
                SELECT 1
                FROM import_rule
                WHERE ruleset_id = ?
                """,
                (ruleset_id,)
            ).fetchone()

            if dependent is not None:
                raise RuntimeError(
                    "Invalid ruleset contains import rules"
                )

        # The write reservation prevents concurrent database
        # writers while the separate read connection backs up
        # the original committed database.
        if before_change is not None:
            before_change("integrity_repair")

        backup = _create_backup(database)

        protected_tables = (
            "roms",
            "sources",
            "romcollections",
            "categories",
            "launchers",
            "assets",
            "assetpaths",
            "metadata",
        )

        before_counts = {
            table: connection.execute(
                "SELECT COUNT(*) FROM " + _quote(table)
            ).fetchone()[0]
            for table in protected_tables
        }

        # Recover useful source configuration before removing
        # historical source associations.
        for rowid in sorted(inventory.get("roms", ())):
            _detach_rom(connection, rowid, changes)

        for table in sorted(REPAIRABLE_ASSOCIATIONS):
            for rowid in sorted(inventory.get(table, ())):
                cursor = connection.execute(
                    "DELETE FROM " + _quote(table)
                    + " WHERE rowid = ?",
                    (rowid,)
                )

                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "Unexpected repair count in " + table
                    )

                changes["removed_" + table] += 1

        for rowid, _ in rulesets:
            cursor = connection.execute(
                """
                DELETE FROM collection_source_ruleset
                WHERE rowid = ?
                """,
                (rowid,)
            )

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Ruleset repair failed"
                )

            changes["removed_rulesets"] += 1

        for table, before_count in before_counts.items():
            after_count = connection.execute(
                "SELECT COUNT(*) FROM " + _quote(table)
            ).fetchone()[0]

            if before_count != after_count:
                raise RuntimeError(
                    "Protected record count changed: "
                    + table
                )

        if _foreign_key_inventory(connection):
            raise RuntimeError(
                "Foreign key violations remain after repair"
            )

        if _invalid_rulesets(connection):
            raise RuntimeError(
                "Invalid collection source rulesets remain"
            )

        if _orphan_import_rules(connection):
            raise RuntimeError(
                "Unattached import rules remain"
            )

        _check_integrity(connection)

        connection.commit()

        logger.info(
            "DB_INTEGRITY: Repair committed: %s",
            dict(changes)
        )

        return {
            "status": "repaired",
            "backup": str(backup),
            "changes": dict(changes),
        }

    except Exception:
        if connection.in_transaction:
            connection.rollback()

        logger.exception(
            "DB_INTEGRITY: Repair aborted; backup=%s",
            backup
        )

        raise

    finally:
        connection.close()