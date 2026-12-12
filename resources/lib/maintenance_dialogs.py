"""Shared Kodi interface for library maintenance."""

import collections
import logging
import sqlite3

from pathlib import Path

import xbmc
import xbmcgui

from akl.utils import kodi

from resources.lib import globals
from resources.lib.review_dialog import confirm_review
from resources.lib.dead_rom_dialogs import (
    _removal_operation_blocker,
)
from resources.lib.artwork_audit import (
    build_artwork_database_inventory,
)
from resources.lib.artwork_file_audit import (
    build_artwork_file_inventory,
    ArtworkAuditCancelled,
)


logger = logging.getLogger(__name__)

TITLE = "Cleanup & Maintenance"


def _display_text(value):
    return (
        str(value or "")
        .replace("[", "(")
        .replace("]", ")")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def _format_size(size):
    size = float(size)

    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:,.2f} {unit}"

        size /= 1024


def _check_maintenance_allowed():
    blocker = _removal_operation_blocker()

    if blocker:
        logger.warning(
            "AKL_MAINTENANCE: Blocked: %s",
            blocker,
        )

        kodi.dialog_OK(blocker, TITLE)
        return False

    return True


def format_artwork_audit(database, files):
    """Format a read-only artwork inventory for review."""

    lines = [
        "ARTWORK AUDIT SUMMARY",
        "",
        "This audit is read-only.",
        "No database records or physical files have been removed.",
        "",
        "DATABASE INVENTORY",
        "",
        f"Artwork records: {database['asset_count']}",
        f"Associated records: {database['associated_asset_count']}",
        f"Unassociated records: {database['unassociated_asset_count']}",
        f"Redundant records: {len(database['redundant_records'])}",
        f"Shared artwork paths: {len(database['shared_paths'])}",
        f"Unassociated paths: {len(database['unassociated_paths'])}",
        f"Conflicting paths: {len(database['conflicting_paths'])}",
        f"Invalid records: {len(database['invalid_asset_records'])}",
        "",
        "PHYSICAL ARTWORK INVENTORY",
        "",
        f"Existing registered files: {len(files['registered_existing'])}",
        f"Recoverable files: {len(files['recoverable_existing'])}",
        f"Unregistered files: {len(files['unregistered_files'])}",
        f"Confirmed missing: {len(files['registered_missing'])}",
        f"Unavailable references: {len(files['registered_unavailable'])}",
        f"Protected references: {len(files['registered_protected'])}",
        f"Remote or unsupported: {len(files['remote_or_unsupported'])}",
        f"Protected files: {len(files['protected_files'])}",
        "",
        "DISK SPACE",
        "",
        "Registered artwork: "
        + _format_size(files["existing_bytes"]),
        "Recoverable artwork: "
        + _format_size(files["recoverable_bytes"]),
        "Unregistered artwork: "
        + _format_size(files["unregistered_bytes"]),
        "Temporary files: "
        + _format_size(files["temporary_bytes"]),
        "",
        "Recoverable and unregistered artwork may still "
        "be useful. These totals do not establish that "
        "the files are safe to remove.",
        "",
        "DIRECTORY INVENTORY",
        "",
        f"Directory records: {database['directory_record_count']}",
        f"Unassociated records: {len(database['unassociated_directory_records'])}",
        f"Configured paths: {len(files['configured_directories'])}",
        f"Discovered paths: {len(files['discovered_directories'])}",
        f"Additional paths: {len(files['additional_directories'])}",
        f"Accessible directories: {len(files['accessible_directories'])}",
        f"Unavailable directories: {len(files['unavailable_directories'])}",
        f"Protected directories: {len(files['protected_directories'])}",
        "",
        "SCRAPER FILES",
        "",
        f"Temporary files: {len(files['temporary_files'])}",
        f"Recovery backup files: {len(files['recovery_backup_files'])}",
        "",
        "Temporary files are not necessarily abandoned. "
        "Recovery files must be preserved.",
    ]

    sections = (
        ("recoverable_existing", "RECOVERABLE ARTWORK"),
        ("unregistered_files", "UNREGISTERED ARTWORK"),
        ("registered_missing", "MISSING ARTWORK REFERENCES"),
        ("registered_unavailable", "UNAVAILABLE ARTWORK"),
        ("registered_protected", "PROTECTED ARTWORK"),
        ("remote_or_unsupported", "REMOTE OR UNSUPPORTED ARTWORK"),
        ("protected_files", "PROTECTED FILES"),
        ("temporary_files", "SCRAPER TEMPORARY FILES"),
        ("recovery_backup_files", "RECOVERY BACKUP FILES"),
        ("unavailable_directories", "UNAVAILABLE DIRECTORIES"),
        ("protected_directories", "PROTECTED DIRECTORIES"),
    )

    for key, heading in sections:
        records = files[key]

        if not records:
            continue

        lines.extend(["", heading, ""])

        for record in records[:100]:
            if isinstance(record, dict):
                label = _display_text(record.get("filepath"))

                if "size" in record:
                    label += " (" + _format_size(record["size"]) + ")"

                if "associated" in record:
                    label += (
                        " - Associated"
                        if record["associated"]
                        else " - Unassociated"
                    )
            else:
                label = _display_text(record)

            lines.append(" - " + label)

        if len(records) > 100:
            lines.append(
                f" ... {len(records) - 100} additional entries"
            )

    lines.extend([
        "",
        "END OF AUDIT",
        "",
        "No cleanup has been performed.",
    ])

    return "\n".join(lines)


def run_artwork_audit():
    """Run the read-only database and filesystem inventory."""

    connection = None
    progress = None

    try:
        if not _check_maintenance_allowed():
            return

        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        monitor = xbmc.Monitor()

        progress = kodi.ProgressDialog()
        progress.title = "Artwork Audit"

        progress.startProgress(
            "Preparing artwork inventory...",
            num_steps=100,
        )

        connection = sqlite3.connect(
            database_path.as_uri() + "?mode=ro",
            uri=True,
            timeout=30,
        )

        connection.execute("BEGIN")

        database_inventory = build_artwork_database_inventory(
            connection
        )

        connection.close()
        connection = None

        last_percent = -1

        def report_progress(completed, total, path):
            nonlocal last_percent

            if monitor.abortRequested() or progress.isCanceled():
                return False

            percent = min(
                100,
                int(completed * 100 / max(total, 1)),
            )

            if percent != last_percent:
                progress.updateProgress(
                    percent,
                    f"Checking artwork and directories: {percent}%\n"
                    + _display_text(path),
                )

                last_percent = percent

            return not (
                monitor.abortRequested()
                or progress.isCanceled()
            )

        file_inventory = build_artwork_file_inventory(
            database_inventory,
            progress=report_progress,
        )

        if monitor.abortRequested() or progress.isCanceled():
            return

        progress.close()

        if progress.flag_dialog_canceled:
            return

        logger.info(
            "ARTWORK_AUDIT: Complete. "
            "assets=%d redundant=%d existing=%d "
            "recoverable=%d unregistered=%d unavailable=%d",
            database_inventory["asset_count"],
            len(database_inventory["redundant_records"]),
            len(file_inventory["registered_existing"]),
            len(file_inventory["recoverable_existing"]),
            len(file_inventory["unregistered_files"]),
            len(file_inventory["registered_unavailable"]),
        )

        report = format_artwork_audit(
            database_inventory,
            file_inventory,
        )

        # Native skin-controlled read-only text viewer.
        xbmcgui.Dialog().textviewer(
            "Artwork Audit Results",
            report,
        )

        return True

    except ArtworkAuditCancelled:
        logger.info("ARTWORK_AUDIT: Cancelled.")
        return

    except Exception:
        logger.exception("ARTWORK_AUDIT: Workflow failed.")

        if progress is not None and progress.dialog_active:
            progress.close()

        kodi.dialog_OK(
            "The artwork audit could not be completed. "
            "Check the Kodi log for details.",
            TITLE,
        )

    finally:
        try:
            if connection is not None:
                connection.close()
        finally:
            if progress is not None and progress.dialog_active:
                progress.close()



def run_artwork_record_cleanup():
    """Review and remove only verified redundant artwork records."""

    from resources.lib.artwork_cleanup import (
        build_redundant_artwork_review,
    )

    from resources.lib.artwork_cleanup_coordinator import (
        execute_approved_artwork_cleanup,
    )

    from resources.lib.bulk_scrape_maintenance import (
        database_maintenance_guard,
    )

    title = "Clean Up Artwork Records"
    outcome = None

    try:
        if not _check_maintenance_allowed():
            return False

        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        monitor = xbmc.Monitor()

        connection = sqlite3.connect(
            database_path.as_uri() + "?mode=ro",
            uri=True,
            timeout=30,
        )

        try:
            connection.execute("BEGIN")

            approved = build_redundant_artwork_review(
                connection
            )

        finally:
            connection.close()

        count = len(approved)

        logger.info(
            "ARTWORK_RECORD_CLEANUP: Review candidates=%d",
            count,
        )

        if monitor.abortRequested():
            return False

        if not count:
            xbmcgui.Dialog().textviewer(
                title,
                "No redundant artwork records were found.\n\n"
                "No database changes were made.\n"
                "No backup was required.",
            )

            return False

        lines = [
            "REDUNDANT ARTWORK RECORDS",
            "",
            f"Database records eligible for cleanup: {count}",
            "",
            "Only redundant, unassociated database records "
            "will be removed.",
            "",
            "The actively associated artwork records will "
            "be retained.",
            "",
            "All physical artwork files will be preserved.",
            "Shared and recoverable artwork will be preserved.",
            "Artwork directory records will not be changed.",
            "",
            "A verified database backup will be created "
            "before cleanup begins.",
            "",
            "RECORDS TO REMOVE",
            "",
        ]

        grouped = collections.Counter(
            (record["filepath"], record["asset_type"])
            for record in approved
        )

        for (filepath, asset_type), duplicates in sorted(
            grouped.items()
        ):
            lines.append(
                " - "
                + _display_text(filepath)
                + " ("
                + _display_text(asset_type)
                + f", redundant records: {duplicates})"
            )

        lines.extend([
            "",
            f"Total redundant records: {count}",
            "",
            "Continue to back up the database and "
            "remove these records.",
        ])

        if not confirm_review(
            title,
            "\n".join(lines),
            continue_label="Continue",
            cancel_label="Cancel",
        ):
            logger.info(
                "ARTWORK_RECORD_CLEANUP: Review cancelled."
            )

            return False

        if monitor.abortRequested():
            return False

        kodi.notify(
            "Backing up and cleaning artwork records...",
            time=3000,
        )

        blocker = None

        with globals.collection_scan_lock:

            blocker = _removal_operation_blocker()

            if not blocker and not monitor.abortRequested():

                with database_maintenance_guard(
                    database_path.parent
                ):

                    blocker = _removal_operation_blocker()

                    if not blocker:
                        blocker = _artwork_record_quarantine_blocker(
                            database_path
                        )

                    if not blocker and not monitor.abortRequested():

                        outcome = execute_approved_artwork_cleanup(
                            database_path,
                            approved,
                        )

        if blocker:
            logger.warning(
                "ARTWORK_RECORD_CLEANUP: Blocked: %s",
                blocker,
            )

            kodi.dialog_OK(
                blocker + " No artwork records were removed.",
                title,
            )

            return False

        if outcome is None:
            return False

        logger.info(
            "ARTWORK_RECORD_CLEANUP: Committed. "
            "removed=%d backup=%s sha256=%s",
            outcome["removed_count"],
            outcome["backup_path"],
            outcome["backup_sha256"],
        )

    except Exception:
        logger.exception(
            "ARTWORK_RECORD_CLEANUP: Workflow failed."
        )

        if outcome is None:
            message = (
                "Artwork record cleanup could not be completed. "
                "Check the Kodi log before retrying."
            )
        else:
            message = (
                "Artwork cleanup committed, but a subsequent "
                "maintenance check failed. "
                "Check the Kodi log before continuing."
            )

        kodi.dialog_OK(message, title)

        return False

    # Reporting is separate from the committed transaction.
    lines = [
        "ARTWORK RECORD CLEANUP COMPLETE",
        "",
        f"Redundant records removed: {outcome['removed_count']}",
        "",
        "All associated artwork records were preserved.",
        "All physical artwork files were preserved.",
        "Shared and recoverable artwork was preserved.",
        "",
        "Database integrity: Verified",
        "Foreign key violations: 0",
        "",
        "DATABASE BACKUP",
        "",
        _display_text(outcome["backup_path"]),
        "",
        "Backup size: "
        + _format_size(outcome["backup_size"]),
        "",
        "SHA256:",
        str(outcome["backup_sha256"]),
    ]

    try:
        xbmcgui.Dialog().textviewer(
            "Artwork Cleanup Results",
            "\n".join(lines),
        )

    except Exception:
        logger.exception(
            "ARTWORK_RECORD_CLEANUP: "
            "Cleanup committed but result display failed."
        )

    return True




def _artwork_record_quarantine_blocker(database_path):
    """Protect active and unresolved artwork quarantine entries."""

    from resources.lib.artwork_quarantine_recovery import (
        build_quarantine_recovery_inventory,
    )

    inventory = build_quarantine_recovery_inventory(
        database_path.parent
    )

    if inventory["issues"]:
        return (
            "Artwork quarantine contains unresolved catalog "
            "issues. Resolve these before cleaning artwork "
            "database records."
        )

    unfinished = [
        entry
        for entry in inventory["entries"]
        if entry["status"] not in ("restored", "deleted")
    ]

    if unfinished:
        return (
            "Artwork quarantine contains active or unfinished "
            "entries. Restore or permanently delete quarantined "
            "artwork and resolve pending operations before "
            "cleaning artwork database records."
        )

    return None


def _review_unassociated_records(database_path):
    """Build a fresh read-only artwork record inventory."""

    from resources.lib.unassociated_artwork_cleanup import (
        build_unassociated_artwork_review,
    )

    connection = sqlite3.connect(
        database_path.as_uri() + "?mode=ro",
        uri=True,
        timeout=30,
    )

    try:
        connection.execute("BEGIN")

        return build_unassociated_artwork_review(
            connection
        )

    finally:
        connection.close()


def run_unassociated_artwork_record_cleanup(
    include_artwork=True,
    include_directories=True,
):
    """Review and remove selected unassociated database records."""

    from resources.lib.unassociated_artwork_cleanup import (
        ARTWORK_RECORDS,
        DIRECTORY_RECORDS,
    )

    from resources.lib.artwork_cleanup_coordinator import (
        execute_approved_unassociated_artwork_cleanup,
    )

    from resources.lib.bulk_scrape_maintenance import (
        database_maintenance_guard,
    )

    title = "Clean Up Artwork Records"
    outcome = None

    try:
        if not _check_maintenance_allowed():
            return False

        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        monitor = xbmc.Monitor()

        blocker = _artwork_record_quarantine_blocker(
            database_path
        )

        if blocker:
            kodi.dialog_OK(blocker, title)
            return False

        inventory = _review_unassociated_records(
            database_path
        )

        if monitor.abortRequested():
            return False

        artwork = (
            inventory[ARTWORK_RECORDS]
            if include_artwork else []
        )

        directories = (
            inventory[DIRECTORY_RECORDS]
            if include_directories else []
        )

        if include_artwork and include_directories:
            categories = []
            records = []

            if artwork:
                categories.append(
                    f"Unassociated artwork records ({len(artwork)})"
                )
                records.append(artwork)

            if directories:
                categories.append(
                    f"Unassociated directory records ({len(directories)})"
                )
                records.append(directories)

            if categories:
                selected = xbmcgui.Dialog().multiselect(
                    "Select Artwork Record Categories",
                    categories,
                    preselect=[],
                )

                if not selected:
                    return False

                if any(
                    type(index) is not int
                    or index < 0
                    or index >= len(records)
                    for index in selected
                ):
                    raise RuntimeError(
                        "Invalid artwork category selection."
                    )

                if len(set(selected)) != len(selected):
                    raise RuntimeError(
                        "Duplicate artwork category selection."
                    )

                approved = [
                    record
                    for index in selected
                    for record in records[index]
                ]

            else:
                approved = []

        else:
            approved = artwork + directories

        if not approved:
            xbmcgui.Dialog().textviewer(
                title,
                "No eligible artwork records were found.\n\n"
                "No database changes were made.\n"
                "No backup was required.",
            )

            return False

        artwork_count = sum(
            record["kind"] == ARTWORK_RECORDS
            for record in approved
        )

        directory_count = sum(
            record["kind"] == DIRECTORY_RECORDS
            for record in approved
        )

        lines = [
            "UNASSOCIATED ARTWORK RECORD CLEANUP",
            "",
            f"Artwork records: {artwork_count}",
            f"Directory records: {directory_count}",
            f"Total records: {len(approved)}",
            "",
            "Only unassociated database records will be removed.",
            "All physical artwork files and directories "
            "will be preserved.",
            "",
            "A verified database backup will be created "
            "before cleanup.",
            "",
        ]

        if artwork_count:
            lines.extend([
                "Removing artwork records may reduce AKL's "
                "ability to automatically reuse existing artwork.",
                "",
            ])

        if directory_count:
            lines.extend([
                "Removing directory records may reduce the "
                "scope of future artwork discovery.",
                "",
            ])

        lines.extend([
            "If you intend to clean up physical artwork, "
            "review Clean Up Unused Artwork first.",
            "",
        ])

        for kind, heading, path_key in (
            (
                ARTWORK_RECORDS,
                "ARTWORK RECORDS",
                "filepath",
            ),
            (
                DIRECTORY_RECORDS,
                "DIRECTORY RECORDS",
                "path",
            ),
        ):
            grouped = collections.Counter(
                (record[path_key], record["asset_type"])
                for record in approved
                if record["kind"] == kind
            )

            if not grouped:
                continue

            lines.extend([heading, ""])

            for (filepath, asset_type), count in sorted(
                grouped.items()
            ):
                lines.append(
                    " - "
                    + _display_text(filepath)
                    + " ("
                    + _display_text(asset_type)
                    + f", records: {count})"
                )

            lines.append("")

        lines.extend([
            f"Total approved records: {len(approved)}",
            "",
            "Continue to back up the database and "
            "remove these records.",
        ])

        if not confirm_review(
            title,
            "\n".join(lines),
            continue_label="Continue",
            cancel_label="Cancel",
        ):
            return False

        if monitor.abortRequested():
            return False

        kodi.notify(
            "Backing up and cleaning artwork records...",
            time=3000,
        )

        blocker = None

        with globals.collection_scan_lock:

            blocker = _removal_operation_blocker()

            if not blocker and not monitor.abortRequested():

                with database_maintenance_guard(
                    database_path.parent
                ):
                    blocker = _removal_operation_blocker()

                    if not blocker:
                        blocker = (
                            _artwork_record_quarantine_blocker(
                                database_path
                            )
                        )

                    if not blocker and not monitor.abortRequested():

                        outcome = (
                            execute_approved_unassociated_artwork_cleanup(
                                database_path,
                                approved,
                            )
                        )

        if blocker:
            logger.warning(
                "UNASSOCIATED_ARTWORK_CLEANUP: Blocked: %s",
                blocker,
            )

            kodi.dialog_OK(
                blocker + " No artwork records were removed.",
                title,
            )

            return False

        if outcome is None:
            return False

        logger.info(
            "UNASSOCIATED_ARTWORK_CLEANUP: Committed. "
            "artwork=%d directories=%d backup=%s sha256=%s",
            outcome["removed_asset_count"],
            outcome["removed_directory_count"],
            outcome["backup_path"],
            outcome["backup_sha256"],
        )

    except Exception:
        logger.exception(
            "UNASSOCIATED_ARTWORK_CLEANUP: Workflow failed."
        )

        if outcome is None:
            message = (
                "Artwork record cleanup could not be completed. "
                "Check the Kodi log before retrying."
            )

        else:
            message = (
                "Artwork record cleanup committed, but a "
                "subsequent maintenance check failed. "
                "Check the Kodi log before continuing."
            )

        kodi.dialog_OK(message, title)

        return False

    lines = [
        "ARTWORK RECORD CLEANUP COMPLETE",
        "",
        f"Artwork records removed: {outcome['removed_asset_count']}",
        f"Directory records removed: {outcome['removed_directory_count']}",
        f"Total records removed: {outcome['removed_count']}",
        "",
        "All associated artwork records were preserved.",
        "All physical artwork files were preserved.",
        "All physical directories were preserved.",
        "",
        "Database integrity: Verified",
        "Foreign key violations: 0",
        "",
        "DATABASE BACKUP",
        "",
        _display_text(outcome["backup_path"]),
        "",
        "Backup size: "
        + _format_size(outcome["backup_size"]),
        "",
        "SHA256:",
        str(outcome["backup_sha256"]),
    ]

    try:
        xbmcgui.Dialog().textviewer(
            "Artwork Cleanup Results",
            "\n".join(lines),
        )

    except Exception:
        logger.exception(
            "UNASSOCIATED_ARTWORK_CLEANUP: "
            "Cleanup committed but result display failed."
        )

    return True


def run_artwork_record_cleanup_menu():
    """Display independent artwork database cleanup operations."""

    title = "Clean Up Artwork Records"

    if not _check_maintenance_allowed():
        return False

    try:
        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        blocker = _artwork_record_quarantine_blocker(
            database_path
        )

        if blocker:
            kodi.dialog_OK(blocker, title)
            return False

        options = collections.OrderedDict((
            (
                "REDUNDANT",
                "Remove Redundant Artwork Records",
            ),
            (
                "UNASSOCIATED_ARTWORK",
                "Remove Unassociated Artwork Records",
            ),
            (
                "UNASSOCIATED_DIRECTORIES",
                "Remove Unassociated Directory Records",
            ),
            (
                "ALL_UNASSOCIATED",
                "Review All Unassociated Records",
            ),
        ))

        selected = kodi.OrdDictionaryDialog().select(
            title,
            options,
        )

        if selected == "REDUNDANT":
            return run_artwork_record_cleanup()

        if selected == "UNASSOCIATED_ARTWORK":
            return run_unassociated_artwork_record_cleanup(
                include_artwork=True,
                include_directories=False,
            )

        if selected == "UNASSOCIATED_DIRECTORIES":
            return run_unassociated_artwork_record_cleanup(
                include_artwork=False,
                include_directories=True,
            )

        if selected == "ALL_UNASSOCIATED":
            return run_unassociated_artwork_record_cleanup(
                include_artwork=True,
                include_directories=True,
            )

        return False

    except Exception:
        logger.exception(
            "ARTWORK_RECORD_CLEANUP: Menu failed."
        )

        kodi.dialog_OK(
            "Artwork record cleanup could not be opened. "
            "Check the Kodi log for details.",
            title,
        )

        return False



def run_temporary_file_cleanup():
    """Review and remove approved abandoned scraper files."""

    import xbmcvfs

    from resources.lib.temporary_file_cleanup import (
        DEFAULT_MINIMUM_AGE_HOURS,
    )

    from resources.lib.temporary_file_cleanup_coordinator import (
        review_temporary_files,
        execute_temporary_file_cleanup,
    )

    title = "Clean Up Temporary Files"

    progress = None
    outcome = None

    try:
        if not _check_maintenance_allowed():
            return False

        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        monitor = xbmc.Monitor()

        minimum_age = DEFAULT_MINIMUM_AGE_HOURS

        def operation_allowed():
            return not _removal_operation_blocker()

        progress = kodi.ProgressDialog()
        progress.title = title

        progress.startProgress(
            "Checking for abandoned scraper temporary files...",
            num_steps=100,
        )

        last_percent = -1

        def inventory_progress(completed, total, filepath):
            nonlocal last_percent

            if (
                monitor.abortRequested()
                or progress.isCanceled()
            ):
                return False

            percent = min(
                99,
                int(completed * 100 / max(total, 1)),
            )

            if percent > last_percent:
                progress.updateProgress(
                    percent,
                    "Checking artwork directories...\n"
                    + _display_text(filepath),
                )

                last_percent = percent

            return not (
                monitor.abortRequested()
                or progress.isCanceled()
            )

        inventory = review_temporary_files(
            database_path,
            minimum_age_hours=minimum_age,
            progress=inventory_progress,
            translate=xbmcvfs.translatePath,
        )

        if (
            monitor.abortRequested()
            or progress.isCanceled()
        ):
            return False

        progress.close()

        if progress.flag_dialog_canceled:
            return False

        progress = None

        approved = inventory["candidates"]

        count = inventory["candidate_count"]
        size = inventory["candidate_bytes"]

        logger.info(
            "TEMPORARY_FILE_CLEANUP: Review. "
            "eligible=%d bytes=%d excluded=%d "
            "recovery_backups=%d unavailable_directories=%d",
            count,
            size,
            inventory["excluded_count"],
            len(inventory["recovery_backup_files"]),
            len(inventory["unavailable_directories"]),
        )

        lines = [
            "TEMPORARY FILE CLEANUP",
            "",
            f"Eligible temporary files: {count}",
            "Estimated recoverable space: "
            + _format_size(size),
            f"Minimum file age: {minimum_age} hours",
            "",
            "Excluded temporary files: "
            + str(inventory["excluded_count"]),
            "Protected recovery backups: "
            + str(len(inventory["recovery_backup_files"])),
            "Protected files: "
            + str(len(inventory["protected_files"])),
            "Unavailable directories: "
            + str(len(inventory["unavailable_directories"])),
            "Protected directories: "
            + str(len(inventory["protected_directories"])),
            "",
        ]

        if not approved:
            lines.extend([
                "No eligible abandoned scraper temporary "
                "files were found.",
                "",
                "No files were removed.",
                "No database records were changed.",
            ])

            xbmcgui.Dialog().textviewer(
                title,
                "\n".join(lines),
            )

            return False

        lines.extend([
            "Only verified abandoned AKL scraper "
            "temporary files will be removed.",
            "",
            "Registered artwork, recovery backups, "
            "recent files and protected files "
            "will be preserved.",
            "",
            "Unavailable directories will be skipped.",
            "",
            "No database records will be changed.",
            "",
            "FILES TO REMOVE",
            "",
        ])

        for record in approved:
            lines.append(
                " - "
                + _display_text(record["filepath"])
                + " ("
                + _format_size(record["size"])
                + ")"
            )

        lines.extend([
            "",
            f"Total approved files: {count}",
            "Estimated recoverable space: "
            + _format_size(size),
            "",
            "Temporary files will be permanently removed.",
            "This operation cannot be undone.",
            "",
            "Continue to remove the listed files.",
        ])

        if not confirm_review(
            title,
            "\n".join(lines),
            continue_label="Continue",
            cancel_label="Cancel",
        ):
            logger.info(
                "TEMPORARY_FILE_CLEANUP: Review cancelled."
            )

            return False

        if monitor.abortRequested():
            return False

        progress = kodi.ProgressDialog()
        progress.title = title

        progress.startProgress(
            "Revalidating approved temporary files...",
            num_steps=100,
        )

        def removal_progress(completed, total, filepath):
            if (
                monitor.abortRequested()
                or progress.isCanceled()
            ):
                return False

            percent = min(
                99,
                int(completed * 100 / max(total, 1)),
            )

            progress.updateProgress(
                percent,
                f"Removing temporary files: "
                f"{completed} of {total}\n"
                + _display_text(filepath),
            )

            return not (
                monitor.abortRequested()
                or progress.isCanceled()
            )

        blocker = None

        with globals.collection_scan_lock:

            blocker = _removal_operation_blocker()

            if (
                not blocker
                and not monitor.abortRequested()
                and not progress.isCanceled()
            ):
                # The coordinator acquires its own
                # recovery guard. Do not acquire it twice.

                outcome = execute_temporary_file_cleanup(
                    database_path,
                    approved,
                    minimum_age_hours=minimum_age,
                    progress=removal_progress,
                    translate=xbmcvfs.translatePath,
                    operation_allowed=operation_allowed,
                )

        progress.close()
        progress = None

        if blocker:
            kodi.dialog_OK(
                blocker + " No temporary files were removed.",
                title,
            )

            return False

        if outcome is None:
            return False

    except ArtworkAuditCancelled:
        logger.info(
            "TEMPORARY_FILE_CLEANUP: Inventory cancelled."
        )

        return False

    except Exception:
        logger.exception(
            "TEMPORARY_FILE_CLEANUP: Workflow failed."
        )

        if progress is not None and progress.dialog_active:
            progress.close()

        if outcome is None:
            message = (
                "Temporary file cleanup could not be "
                "completed. Check the Kodi log before "
                "retrying."
            )

        else:
            message = (
                f"Temporary files removed: "
                f"{outcome['removed_count']}.\n\n"
                "A subsequent maintenance check failed. "
                "Check the Kodi log before continuing."
            )

        kodi.dialog_OK(message, title)

        return False

    finally:
        if progress is not None and progress.dialog_active:
            progress.close()

    if outcome["failed"]:
        heading = "TEMPORARY FILE CLEANUP STOPPED"

    elif outcome["cancelled"]:
        heading = "TEMPORARY FILE CLEANUP CANCELLED"

    else:
        heading = "TEMPORARY FILE CLEANUP COMPLETE"

    lines = [
        heading,
        "",
        f"Approved files: {outcome['approved_count']}",
        f"Files removed: {outcome['removed_count']}",
        f"Files remaining: {outcome['remaining_count']}",
        "Removed file size: "
        + _format_size(outcome["removed_bytes"]),
        "",
    ]

    if outcome["failed"]:
        lines.extend([
            "Cleanup stopped after a failure.",
            "",
            "Error: "
            + _display_text(outcome["error"]),
            "",
        ])

        if outcome["failed_file"]:
            lines.extend([
                "Failed file:",
                _display_text(outcome["failed_file"]),
                "",
            ])

    elif outcome["cancelled"]:
        lines.extend([
            "Cleanup was cancelled.",
            "Completed deletions cannot be undone.",
            "",
        ])

    lines.extend([
        "No database records were changed.",
        "No database backup was required.",
        "",
    ])

    if outcome["database_verified"]:
        lines.extend([
            "Database integrity: Verified",
            "Foreign key violations: 0",
            "",
        ])

    else:
        lines.extend([
            "Final database verification was not completed.",
            "",
        ])

    if outcome["removed_files"]:
        lines.extend([
            "REMOVED FILES",
            "",
        ])

        for record in outcome["removed_files"]:
            lines.append(
                " - "
                + _display_text(record["filepath"])
                + " ("
                + _format_size(record["size"])
                + ")"
            )

        lines.append("")

    if outcome["remaining_files"]:
        lines.extend([
            "REMAINING APPROVED FILES",
            "",
        ])

        for filepath in outcome["remaining_files"]:
            lines.append(
                " - " + _display_text(filepath)
            )

    try:
        xbmcgui.Dialog().textviewer(
            "Temporary File Cleanup Results",
            "\n".join(lines),
        )

    except Exception:
        logger.exception(
            "TEMPORARY_FILE_CLEANUP: "
            "Result display failed after execution. "
            "removed=%d bytes=%d remaining=%d",
            outcome["removed_count"],
            outcome["removed_bytes"],
            outcome["remaining_count"],
        )

    return (
        not outcome["failed"]
        and not outcome["cancelled"]
    )



def format_duplicate_rom_audit(inventory):
    """Format a read-only duplicate ROM inventory."""

    lines = [
        "LIBRARY SUMMARY",
        "",
        "Total ROM records: " + str(inventory["rom_count"]),
        "Unique flagged ROMs: " + str(inventory["flagged_count"]),
        "Unflagged ROMs: " + str(inventory["unflagged_count"]),
        "Detached ROMs: " + str(inventory["detached_count"]),
        "Standalone ROMs: " + str(inventory["standalone_count"]),
        "Recognized Steam ROMs: " + str(inventory["steam_record_count"]),
        "Ambiguous scanner records: " + str(inventory["ambiguous_record_count"]),
        "",
        "MATCHING SUMMARY",
        "",
        "Matching path groups: " + str(len(inventory["path_groups"])),
        "Matching source identifier groups: " + str(len(inventory["identifier_groups"])),
        "Matching Steam ID groups: " + str(len(inventory["steam_groups"])),
        "Matching title groups: " + str(len(inventory["title_groups"])),
        "Platform conflict groups: " + str(len(inventory["platform_conflict_groups"])),
        "",
        "Records may appear in more than one matching group.",
        "Matching records are not necessarily unwanted duplicates.",
        "No ROMs, files or database records have been changed.",
        "",
    ]

    def display(value, fallback="Unknown"):
        if value is None or value == "":
            return fallback

        return _display_text(str(value))

    def describe_record(record):
        status = record["source_status"]

        if status == "attached":
            source = display(record["source_name"])
        elif status == "detached":
            source = "Detached"
        elif status == "standalone":
            source = "Standalone"
        else:
            source = "Unknown source status"

        collections = ", ".join(
            display(item["name"])
            for item in record["collections"]
        ) or "None"

        result = [
            "  " + display(record["name"]),
            "    Platform: " + display(record["platform"]),
            "    Source: " + source,
            "    Collections: " + collections,
            "    Play count: " + display(record["launch_count"], "0"),
            "    Last played: " + display(record["last_played"], "Never recorded"),
            "    Favourite: " + ("Yes" if record["is_favourite"] else "No"),
            "    ROM ID: " + display(record["id"]),
        ]

        if record["steam_id"] is not None:
            result.append(
                "    Steam App ID: " + display(record["steam_id"])
            )

        for value in record["files"]:
            result.append("    File: " + display(value))

        for value in record["identifiers"]:
            result.append("    Identifier: " + display(value))

        if record["ambiguous_fields"]:
            result.append(
                "    Ambiguous fields: "
                + ", ".join(record["ambiguous_fields"])
            )

        return result

    sections = (
        (
            "MATCHING ROM PATHS",
            "path_groups",
            "Records referencing the same normalized path.",
        ),
        (
            "MATCHING SOURCE IDENTIFIERS",
            "identifier_groups",
            "Records sharing an identifier within the same source.",
        ),
        (
            "MATCHING STEAM APP IDS",
            "steam_groups",
            "Records sharing a recognized Steam application ID.",
        ),
        (
            "POTENTIAL DUPLICATE TITLES",
            "title_groups",
            "Matching titles on the same platform. Different editions "
            "or launch methods may be intentional.",
        ),
    )

    for heading, key, explanation in sections:
        groups = inventory[key]

        lines.extend([
            heading,
            "",
            explanation,
            "",
        ])

        if not groups:
            lines.extend(["None found.", ""])
            continue

        for number, group in enumerate(groups, 1):
            names = sorted(
                {
                    display(record["name"])
                    for record in group["records"]
                },
                key=str.casefold,
            )

            lines.append(
                str(number) + ". " + " / ".join(names)
            )

            lines.append(
                "Records: " + str(group["record_count"])
                + " | Detached: " + str(group["detached_count"])
            )

            if group["platform_conflict"]:
                lines.append(
                    "WARNING: Conflicting platform assignments"
                )

            matching_key = group["key"]

            if isinstance(matching_key, tuple):
                matching_key = " / ".join(
                    display(value)
                    for value in matching_key
                )

            lines.append(
                "Matching key: " + display(matching_key)
            )

            lines.append("")

            for record in group["records"]:
                lines.extend(describe_record(record))
                lines.append("")

    ambiguous = [
        record
        for record in inventory["records"].values()
        if record["ambiguous_fields"]
    ]

    if ambiguous:
        lines.extend([
            "AMBIGUOUS SCANNER DATA",
            "",
            "These records require manual inspection.",
            "",
        ])

        for record in ambiguous:
            lines.extend(describe_record(record))
            lines.append("")

    lines.extend([
        "AUDIT LIMITATIONS",
        "",
        "No physical ROM files were inspected or hashed.",
        "Local paths and network aliases are not assumed equivalent.",
        "Shortcut targets are not resolved.",
        "Title matching does not remove region, revision or disc labels.",
        "No automatic removal or merging is performed.",
    ])

    return "\n".join(lines)


def run_duplicate_rom_audit():
    """Run the duplicate ROM audit without modifying the library."""

    from resources.lib.duplicate_rom_audit import (
        build_duplicate_rom_inventory,
    )

    title = "Duplicate ROM Audit"

    if not _check_maintenance_allowed():
        return False

    try:
        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        monitor = xbmc.Monitor()

        if monitor.abortRequested():
            return False

        connection = sqlite3.connect(
            database_path.as_uri() + "?mode=ro",
            uri=True,
            timeout=10,
        )

        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")

            inventory = build_duplicate_rom_inventory(connection)

            if connection.total_changes:
                raise RuntimeError(
                    "Unexpected database changes during duplicate audit."
                )

        finally:
            connection.close()

        if monitor.abortRequested():
            return False

        report = format_duplicate_rom_audit(inventory)

        xbmcgui.Dialog().textviewer(title, report)

        return True

    except Exception as exc:
        logging.getLogger(__name__).exception(
            "Duplicate ROM audit failed"
        )

        kodi.dialog_OK(
            "Duplicate ROM audit failed: " + _display_text(str(exc)),
            title,
        )

        return False


def run_cleanup_maintenance():
    """Display the library maintenance submenu."""

    options = collections.OrderedDict((
        ("ARTWORK_AUDIT", "Artwork Audit"),
        ("ARTWORK_RECORDS", "Clean Up Artwork Records"),
        ("UNUSED_ARTWORK", "Clean Up Unused Artwork"),
        ("TEMPORARY_FILES", "Clean Up Temporary Files"),
        ("DUPLICATE_ROMS", "Duplicate ROM Audit"),
        ("RECONNECT_ROMS", "Reconnect Detached ROMs"),
    ))

    selected = kodi.OrdDictionaryDialog().select(
        TITLE,
        options,
    )

    if selected is None:
        logger.info("AKL_MAINTENANCE: Menu cancelled.")
        return

    if selected == "ARTWORK_AUDIT":
        return run_artwork_audit()

    if selected == "ARTWORK_RECORDS":
        return run_artwork_record_cleanup_menu()

    if selected == "TEMPORARY_FILES":
        return run_temporary_file_cleanup()
    if selected == "DUPLICATE_ROMS":
        return run_duplicate_rom_audit()

    if selected == "UNUSED_ARTWORK":
        from resources.lib.artwork_quarantine_dialogs import (
            run_unused_artwork_cleanup,
        )
        return run_unused_artwork_cleanup()

    if selected == "RECONNECT_ROMS":
        from resources.lib.detached_rom_reconnect_dialogs import (
            run_detached_rom_reconnection,
        )
        return run_detached_rom_reconnection()

    if selected not in options:
        logger.warning("AKL_MAINTENANCE: Invalid selection.")
        return

    logger.info(
        "AKL_MAINTENANCE: %s implementation pending.",
        selected,
    )

    kodi.dialog_OK(
        options[selected] + " is not yet implemented.",
        TITLE,
    )
