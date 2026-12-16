"""Review inventory and revalidation for dead ROM removal."""

import json

from resources.lib.dead_rom_detection import (
    PRESENT,
    MISSING,
    UNAVAILABLE,
    UNSUPPORTED,
    classify_rom_file,
)

from resources.lib.dead_rom_removal import (
    _normalize_rom_ids,
)


def _load_rom_record(connection, rom_id):
    row = connection.execute(
        "SELECT id, name, scanned_by_id, metadata_id, "
        "updated_on FROM roms WHERE id = ?",
        (rom_id,)
    ).fetchone()

    if row is None:
        return None

    record = {
        "rom_id": row[0],
        "name": row[1],
        "source_id": row[2],
        "metadata_id": row[3],
        "updated_on": row[4],
        "source_name": None,
        "source_settings": None,
        "source_root": None,
        "file_path": None,
        "verifiable": True,
    }

    paths = connection.execute(
        "SELECT data_value FROM scanned_roms_data "
        "WHERE rom_id = ? AND data_key = 'file'",
        (rom_id,)
    ).fetchall()

    unique_paths = list(dict.fromkeys(
        item[0] for item in paths
    ))

    if len(unique_paths) != 1:
        record["verifiable"] = False
    else:
        record["file_path"] = unique_paths[0]

    if record["source_id"]:
        source = connection.execute(
            "SELECT name, settings FROM sources "
            "WHERE id = ?",
            (record["source_id"],)
        ).fetchone()

        if source is None:
            record["verifiable"] = False
            return record

        record["source_name"] = source[0]
        record["source_settings"] = source[1]

        try:
            settings = json.loads(source[1])

            if not isinstance(settings, dict):
                raise ValueError("Invalid source settings")

            root = settings.get("rompath")

            if not isinstance(root, str) or not root.strip():
                record["verifiable"] = False
            else:
                record["source_root"] = root

        except (TypeError, ValueError):
            record["verifiable"] = False

    return record


def _classify_record(record, vfs=None):
    if not record["verifiable"]:
        return UNSUPPORTED

    return classify_rom_file(
        record["file_path"],
        record["source_root"],
        vfs
    )


INVALID = "invalid"


def _invalid_evidence(connection, record, vfs=None):
    """Require positive recognition and an existing file."""

    if _classify_record(record, vfs) != PRESENT:
        return None

    from resources.lib.invalid_rom_detection import (
        evaluate_invalid_rom,
    )

    evidence = evaluate_invalid_rom(
        connection, record["rom_id"]
    )

    if evidence is None:
        return None

    if evidence.get("rom_id") != record["rom_id"]:
        return None

    if evidence.get("file_path") != record["file_path"]:
        return None

    return evidence


class DeadRomScanCancelled(Exception):
    """The read-only inventory scan was cancelled."""


def build_review_inventory(
    connection, rom_ids, vfs=None, progress=None,
    include_invalid=False, include_missing=True
):
    """Inspect selected ROMs without modifying the database."""

    if type(include_invalid) is not bool:
        raise ValueError("Invalid recognition option")

    if type(include_missing) is not bool:
        raise ValueError("Invalid missing-file option")

    if not include_invalid and not include_missing:
        raise ValueError("No scan mode selected")

    rom_ids = _normalize_rom_ids(rom_ids)

    result = {
        "selected_count": len(rom_ids),
        "present": [],
        "missing": [],
        "unavailable": [],
        "unsupported": [],
        "not_found": [],
    }

    if include_invalid:
        result[INVALID] = []

    if not include_missing:
        result["missing_not_selected"] = []

    total = len(rom_ids)

    for index, rom_id in enumerate(rom_ids):
        record = _load_rom_record(connection, rom_id)

        if progress is not None:
            if progress(index, total, record, result) is False:
                raise DeadRomScanCancelled()

        if record is None:
            result["not_found"].append(rom_id)
            continue

        status = _classify_record(record, vfs)

        if status == PRESENT and include_invalid:
            evidence = _invalid_evidence(
                connection, record, vfs
            )

            if evidence is not None:
                status = INVALID
                record["invalid_evidence"] = evidence

        if status == MISSING and not include_missing:
            record["status"] = MISSING
            result["missing_not_selected"].append(record)
            continue

        record["status"] = status
        result[status].append(record)

    if progress is not None:
        if progress(total, total, None, result) is False:
            raise DeadRomScanCancelled()

    return result


def revalidate_review_inventory(
    connection, approved_records, vfs=None
):
    """Recheck previously reviewed missing ROMs.

    Requires a caller-owned transaction. Changed, restored,
    inaccessible or unverifiable records are not approved.
    """

    if not connection.in_transaction:
        raise RuntimeError(
            "Revalidation requires an active transaction"
        )

    if not isinstance(approved_records, list):
        raise ValueError("Invalid approved inventory")

    result = {
        "verified_rom_ids": [],
        "changed": [],
        "present": [],
        "unavailable": [],
        "unsupported": [],
        "not_found": [],
    }

    seen = set()

    for approved in approved_records:
        if not isinstance(approved, dict):
            raise ValueError("Invalid approved record")

        approved_status = approved.get("status")

        if approved_status not in (MISSING, INVALID):
            raise ValueError(
                "Only reviewed missing or invalid ROMs "
                "may be approved"
            )

        if approved_status == INVALID:
            if not isinstance(
                approved.get("invalid_evidence"), dict
            ):
                raise ValueError(
                    "Invalid ROM approval requires evidence"
                )
        elif "invalid_evidence" in approved:
            raise ValueError(
                "Unexpected invalid recognition evidence"
            )

        rom_id = approved.get("rom_id")
        _normalize_rom_ids([rom_id])

        if rom_id in seen:
            raise ValueError(
                "Duplicate approved ROM record"
            )

        seen.add(rom_id)

        current = _load_rom_record(connection, rom_id)

        if current is None:
            result["not_found"].append(rom_id)
            continue

        expected = {
            key: value
            for key, value in approved.items()
            if key not in ("status", "invalid_evidence")
        }

        if current != expected:
            result["changed"].append(rom_id)
            continue

        status = _classify_record(current, vfs)

        if approved_status == INVALID:
            if status != PRESENT:
                # Never convert an invalid-ROM approval
                # into authorization for a missing ROM.
                if status == MISSING:
                    result["changed"].append(rom_id)
                else:
                    result[status].append(rom_id)

                continue

            evidence = _invalid_evidence(
                connection, current, vfs
            )

            if (
                evidence is not None
                and evidence == approved["invalid_evidence"]
            ):
                result["verified_rom_ids"].append(rom_id)
            else:
                result["changed"].append(rom_id)

            continue

        if status == MISSING:
            result["verified_rom_ids"].append(rom_id)
        else:
            result[status].append(rom_id)

    return result


def execute_approved_removal(
    database_path, approved_records, vfs=None
):
    """Back up and remove previously reviewed missing ROMs.

    Owns the database connection and transaction.
    Never deletes physical ROM or artwork files.
    """

    import hashlib
    import logging
    import sqlite3
    import uuid

    from datetime import datetime
    from pathlib import Path

    from resources.lib.dead_rom_removal import (
        remove_verified_roms,
    )

    logger = logging.getLogger(__name__)

    database = Path(database_path).resolve(strict=True)

    if not database.is_file():
        raise ValueError("Invalid database path")

    if not isinstance(approved_records, list):
        raise ValueError("Invalid approved inventory")

    outcome = {
        "status": "no_changes",
        "backup_path": None,
        "backup_sha256": None,
        "revalidation": None,
        "removal": None,
    }

    connection = sqlite3.connect(
        database.as_uri() + "?mode=rw",
        uri=True,
        isolation_level=None,
        timeout=30,
    )

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        if connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] != 1:
            raise RuntimeError(
                "Foreign key enforcement unavailable"
            )

        connection.execute("BEGIN IMMEDIATE")

        if connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchone() is not None:
            raise RuntimeError(
                "Database contains foreign key violations"
            )

        if connection.execute(
            "PRAGMA integrity_check"
        ).fetchall() != [("ok",)]:
            raise RuntimeError(
                "Database integrity verification failed"
            )

        first_check = revalidate_review_inventory(
            connection, approved_records, vfs
        )

        outcome["revalidation"] = first_check

        if not first_check["verified_rom_ids"]:
            connection.rollback()

            logger.info(
                "DEAD_ROM_REMOVAL: No eligible ROMs remain."
            )

            return outcome

        # Create a consistent backup while write access
        # is reserved and before any destructive SQL.
        backup_directory = (
            database.parent / "maintenance_backups"
        )

        backup_directory.mkdir(
            parents=True, exist_ok=True
        )

        backup_path = backup_directory / (
            "akl-before-dead-rom-removal-"
            + datetime.now().strftime("%Y%m%d-%H%M%S")
            + "-"
            + uuid.uuid4().hex[:8]
            + ".db"
        )

        backup_source = None
        backup_destination = None

        try:
            backup_source = sqlite3.connect(
                database.as_uri() + "?mode=ro",
                uri=True,
                timeout=30,
            )

            backup_destination = sqlite3.connect(
                str(backup_path)
            )

            backup_source.backup(backup_destination)

            if backup_destination.execute(
                "PRAGMA integrity_check"
            ).fetchall() != [("ok",)]:
                raise RuntimeError(
                    "Removal backup integrity check failed"
                )

            if backup_destination.execute(
                "PRAGMA foreign_key_check"
            ).fetchone() is not None:
                raise RuntimeError(
                    "Removal backup foreign key check failed"
                )

        finally:
            if backup_destination is not None:
                backup_destination.close()

            if backup_source is not None:
                backup_source.close()

        digest = hashlib.sha256()

        with backup_path.open("rb") as backup_file:
            for block in iter(
                lambda: backup_file.read(1024 * 1024),
                b""
            ):
                digest.update(block)

        outcome["backup_path"] = str(backup_path)
        outcome["backup_sha256"] = digest.hexdigest()

        logger.info(
            "DEAD_ROM_REMOVAL: Backup created: %s SHA256=%s",
            backup_path,
            outcome["backup_sha256"],
        )

        # Storage may have changed while the backup
        # was being created. Recheck before deletion.
        first_verified = set(
            first_check["verified_rom_ids"]
        )

        final_candidates = [
            record for record in approved_records
            if record["rom_id"] in first_verified
        ]

        final_check = revalidate_review_inventory(
            connection, final_candidates, vfs
        )

        # Preserve all earlier skipped classifications.
        combined = {
            "verified_rom_ids":
                final_check["verified_rom_ids"]
        }

        for key in (
            "changed",
            "present",
            "unavailable",
            "unsupported",
            "not_found",
        ):
            combined[key] = (
                first_check[key] + final_check[key]
            )

        outcome["revalidation"] = combined

        if not combined["verified_rom_ids"]:
            connection.rollback()

            logger.info(
                "DEAD_ROM_REMOVAL: Final verification "
                "protected all remaining ROMs."
            )

            return outcome

        removal = remove_verified_roms(
            connection,
            combined["verified_rom_ids"],
        )

        connection.commit()

        outcome["removal"] = removal
        outcome["status"] = "removed"

        logger.info(
            "DEAD_ROM_REMOVAL: Committed removal of %d ROMs.",
            removal["removed_count"],
        )

        return outcome

    except Exception:
        if connection.in_transaction:
            connection.rollback()

        logger.exception(
            "DEAD_ROM_REMOVAL: Removal operation failed."
        )

        raise

    finally:
        connection.close()
