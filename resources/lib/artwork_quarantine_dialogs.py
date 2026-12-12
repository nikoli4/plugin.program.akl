"""Kodi interface for safe artwork quarantine maintenance."""

import logging
from pathlib import Path

import xbmc
import xbmcgui
import xbmcvfs

from akl.utils import kodi

from resources.lib import globals
from resources.lib import artwork_quarantine_coordinator as coordinator

from resources.lib.review_dialog import confirm_review
from resources.lib.artwork_file_audit import ArtworkAuditCancelled

from resources.lib.maintenance_dialogs import (
    _display_text,
    _format_size,
    _check_maintenance_allowed,
)

from resources.lib.dead_rom_dialogs import (
    _removal_operation_blocker,
)

logger = logging.getLogger(__name__)

TITLE = "Clean Up Unused Artwork"

OPERATIONS = {
    "quarantine": "Review & Quarantine Artwork",
    "restore": "Restore Quarantined Artwork",
    "delete": "Permanently Delete Quarantined Artwork",
    "recover": "Recover Interrupted Operations",
}

WARNINGS = {
    "quarantine": (
        "Selected artwork will be moved into recoverable "
        "quarantine on its existing storage volume.\n\n"
        "No physical artwork will be permanently deleted. "
        "Database artwork records will be retained.\n\n"
        "Quarantine does not reclaim disk space."
    ),
    "restore": (
        "Selected artwork will be returned to its original "
        "location.\n\n"
        "Existing files will never be overwritten."
    ),
    "delete": (
        "WARNING: PERMANENT DELETION\n\n"
        "Selected quarantined artwork will be permanently "
        "deleted from disk.\n\n"
        "This cannot be undone using AKL's restoration tool.\n\n"
        "Database artwork records will be retained. "
        "Active artwork references remain protected."
    ),
    "recover": (
        "Selected interrupted operations will be reconciled "
        "using their existing recovery manifests.\n\n"
        "Recovery does not permanently delete artwork. "
        "Conflicting or damaged entries remain protected."
    ),
}


def _database_path():

    return Path(
        globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
    ).resolve(strict=True)


def _record_path(record):

    return (
        record.get("filepath")
        or record.get("original_path")
        or record.get("manifest", {}).get("original_path")
        or record.get("entry_id")
        or "Unknown artwork"
    )


def _record_label(record):

    path = _record_path(record)

    kind = record.get(
        "kind",
        record.get("status", ""),
    )

    if not kind:
        kind = record.get(
            "manifest", {}
        ).get("kind", "")

    description = {
        "recoverable": "Unassociated artwork",
        "unregistered": "Unregistered artwork",
        "quarantined": "Quarantined",
        "pending_quarantine": "Interrupted quarantine",
        "pending_restoration": "Interrupted restoration",
        "pending_deletion_cancel": "Interrupted deletion intent",
        "pending_deletion_finalize": "Interrupted deletion receipt",
    }.get(kind, kind)

    return (
        _display_text(path)
        + " | "
        + _format_size(record.get("size", 0))
        + (" | " + description if description else "")
    )


def _selection_preview_art(record):

    manifest = record.get("manifest") or {}

    original = _record_path(record)

    extension = Path(original).suffix.lower()

    image_extensions = {
        ".jpg", ".jpeg", ".png", ".gif",
        ".bmp", ".webp", ".tbn",
    }

    video_extensions = {
        ".mp4", ".mkv", ".avi", ".mov",
        ".webm", ".m4v",
    }

    if extension in video_extensions:

        return {
            "icon": "DefaultVideo.png",
            "thumb": "DefaultVideo.png",
        }

    if extension == ".pdf":

        return {
            "icon": "DefaultFile.png",
            "thumb": "DefaultFile.png",
        }

    fallback = {
        "icon": "DefaultPicture.png",
        "thumb": "DefaultPicture.png",
    }

    if extension not in image_extensions:
        return fallback

    # Quarantined files have an extensionless payload.
    # Determine their media type from the original name.
    preview = (
        record.get("quarantine_path")
        or manifest.get("quarantine_path")
        or record.get("filepath")
        or original
    )

    try:

        if not Path(preview).is_file():

            # Interrupted restoration may already have
            # returned the artwork to its original path.
            if (
                record.get("status") == "pending_restoration"
                and Path(original).is_file()
            ):
                preview = original
            else:
                return fallback

    except (OSError, ValueError):
        return fallback

    return {
        "icon": preview,
        "thumb": preview,
        "poster": preview,
        "fanart": preview,
    }


def _selection_list_item(record):

    path = Path(_record_path(record))

    filename = path.name or str(path)

    # Show the two closest directory names instead
    # of repeating the entire absolute path.
    folders = [
        part
        for part in path.parent.parts
        if part != path.anchor
    ]

    location = " / ".join(folders[-2:])

    if not location:
        location = str(path.parent)

    kind = record.get(
        "kind",
        record.get("status", ""),
    )

    if not kind:
        kind = record.get(
            "manifest", {}
        ).get("kind", "")

    description = {
        "recoverable": "Unassociated",
        "unregistered": "Unregistered",
        "quarantined": "Quarantined",
        "pending_quarantine": "Interrupted quarantine",
        "pending_restoration": "Interrupted restoration",
        "pending_deletion_cancel": "Interrupted deletion",
        "pending_deletion_finalize": "Pending deletion receipt",
    }.get(kind, kind)

    details = [
        _display_text(location),
        _display_text(description),
        _format_size(record.get("size", 0)),
    ]

    item = xbmcgui.ListItem(
        label=_display_text(filename),
        label2=" | ".join(
            detail for detail in details if detail
        ),
    )

    item.setArt(
        _selection_preview_art(record)
    )

    return item


def _select_records(title, records):

    if not records:
        return []

    # Native multiselect, with nothing preselected.
    # First entry provides a convenient explicit Select All.
    select_all = xbmcgui.ListItem(
        label=f"Select All ({len(records)} files)",
        label2=_format_size(
            sum(
                record.get("size", 0)
                for record in records
            )
        ),
    )

    select_all.setArt({
        "icon": "DefaultPicture.png",
        "thumb": "DefaultPicture.png",
    })

    labels = [select_all]

    labels.extend(
        _selection_list_item(record)
        for record in records
    )

    selected = xbmcgui.Dialog().multiselect(
        title,
        labels,
        preselect=[],
        useDetails=True,
    )

    if not selected:
        return []

    if any(
        type(index) is not int
        or index < 0
        or index >= len(labels)
        for index in selected
    ):
        raise RuntimeError(
            "Invalid artwork selection."
        )

    if 0 in selected:
        return list(records)

    return [
        records[index - 1]
        for index in sorted(set(selected))
    ]


def _review_text(operation, records, inventory):

    total = sum(
        record.get("size", 0)
        for record in records
    )

    lines = [
        OPERATIONS[operation].upper(),
        "",
        WARNINGS[operation],
        "",
        f"Selected files: {len(records)}",
        "Selected artwork size: " + _format_size(total),
    ]

    if operation == "quarantine":
        lines.append(
            "Immediate disk space reclaimed: 0 B"
        )

    elif operation == "delete":
        lines.append(
            "Potential disk space reclaimed: "
            + _format_size(total)
        )

    excluded = inventory.get("excluded", [])

    if excluded:
        lines.append(
            f"Excluded candidates: {len(excluded)}"
        )

    protected = inventory.get("protected_count", 0)

    if protected:
        lines.append(
            f"Protected recovery entries: {protected}"
        )

    issues = inventory.get("issues", [])

    if issues:
        lines.append(
            f"Recovery catalog issues: {len(issues)}"
        )

    lines.extend([
        "",
        "SELECTED ARTWORK",
        "",
    ])

    for record in records:
        lines.append(
            " - " + _record_label(record)
        )

    return "\n".join(lines)


def _result_text(operation, result):

    count = result["completed_count"]
    size = result["completed_bytes"]

    lines = [
        OPERATIONS[operation].upper(),
        "",
        f"Approved: {result['approved_count']}",
        f"Completed: {count}",
        f"Remaining: {result['remaining_count']}",
        f"Failed: {len(result['failed'])}",
        "Completed artwork size: " + _format_size(size),
        "",
    ]

    if operation == "quarantine":

        lines.extend([
            "Files moved to quarantine: " + str(count),
            "Immediate disk space reclaimed: 0 B",
            "Quarantined artwork can be restored.",
        ])

    elif operation == "delete":

        lines.extend([
            "Files permanently deleted: " + str(count),
            "Deleted artwork size: " + _format_size(size),
            "Actual free space depends on the filesystem.",
        ])

    elif operation == "restore":

        lines.append(
            "Completed restoration entries: " + str(count)
        )

    else:

        lines.append(
            "Recovery did not perform physical deletion."
        )

    if result["cancelled"]:

        lines.extend([
            "",
            "Operation cancelled.",
            "Completed operations remain completed.",
            "Remaining files were not processed.",
        ])

    if result["completed"]:

        lines.extend(["", "COMPLETED ENTRIES", ""])

        for record in result["completed"]:

            lines.append(
                " - " + _display_text(
                    _record_path(record)
                )
            )

    if result["failed"]:

        lines.extend([
            "",
            "OPERATION STOPPED",
            "",
            "A failed entry may have partially completed.",
            "Review interrupted operations before retrying.",
            "Recovery evidence has been retained.",
            "",
        ])

        for record in result["failed"]:

            lines.append(
                _display_text(record["identity"])
                + "\n"
                + _display_text(record["error"])
            )

    lines.extend([
        "",
        "Database artwork records were not removed.",
    ])

    return "\n".join(lines)


def _empty_inventory_text(operation, inventory):

    lines = [
        "No eligible artwork entries were found.",
        "",
        "No cleanup was performed.",
    ]

    for key, heading in (
        ("excluded", "EXCLUDED ENTRIES"),
        ("protected", "PROTECTED ENTRIES"),
        ("issues", "CATALOG ISSUES"),
    ):

        records = inventory.get(key, [])

        if not records:
            continue

        lines.extend([
            "",
            heading,
            f"Entries: {len(records)}",
            "",
        ])

        for record in records:

            if not isinstance(record, dict):
                lines.append(_display_text(record))
                continue

            lines.append(
                _display_text(_record_path(record))
            )

            reason = (
                record.get("reason")
                or record.get("error")
            )

            if reason:
                lines.append(_display_text(reason))

    if inventory.get("pending_count", 0):

        lines.extend([
            "",
            "Interrupted operations are available through "
            "Restore Quarantined Artwork.",
        ])

    return "\n".join(lines)


def _run_operation(operation):

    title = OPERATIONS[operation]

    progress = None
    execution_started = False

    try:

        if not _check_maintenance_allowed():
            return False

        database = _database_path()
        monitor = xbmc.Monitor()

        progress = xbmcgui.DialogProgress()
        progress.create(
            title,
            "Preparing artwork inventory...",
        )

        def cancelled():

            return (
                monitor.abortRequested()
                or progress.iscanceled()
            )

        def report_progress(completed, total, identity):

            if cancelled():
                return False

            percent = min(
                100,
                int(completed * 100 / max(total, 1)),
            )

            progress.update(
                percent,
                f"Processing {completed} of {total}\n"
                + _display_text(identity),
            )

            return not cancelled()

        if operation == "quarantine":

            inventory = coordinator.review_unused_artwork(
                database,
                progress=report_progress,
                translate=xbmcvfs.translatePath,
            )

            records = inventory["candidates"]

        elif operation == "delete":

            inventory = coordinator.review_permanent_deletion(
                database,
                translate=xbmcvfs.translatePath,
            )

            records = inventory["candidates"]

        else:

            inventory = coordinator.review_quarantined_artwork(
                database
            )

            records = inventory[
                "quarantined"
                if operation == "restore"
                else "pending"
            ]

        was_cancelled = cancelled()

        progress.close()
        progress = None

        if was_cancelled:
            return False

        if not records:

            xbmcgui.Dialog().textviewer(
                title,
                _empty_inventory_text(
                    operation,
                    inventory,
                ),
            )

            return False

        approved = _select_records(
            title,
            records,
        )

        if not approved or monitor.abortRequested():
            return False

        if not confirm_review(
            title,
            _review_text(
                operation,
                approved,
                inventory,
            ),
            continue_label=(
                "Delete"
                if operation == "delete"
                else "Continue"
            ),
            cancel_label="Cancel",
        ):
            return False

        if monitor.abortRequested():
            return False

        if operation == "delete":

            # Additional explicit confirmation for irreversible
            # physical deletion. No is the first/default choice.
            confirmed = xbmcgui.Dialog().yesno(
                title,
                f"Permanently delete {len(approved)} "
                "selected artwork files?\n\n"
                "This cannot be undone.",
                nolabel="Cancel",
                yeslabel="Delete",
            )

            if not confirmed:
                return False

        if monitor.abortRequested():
            return False

        progress = xbmcgui.DialogProgress()

        progress.create(
            title,
            "Revalidating selected artwork...",
        )

        outcome = None
        blocker = None

        with globals.collection_scan_lock:

            blocker = _removal_operation_blocker()

            if not blocker and not cancelled():

                execution_started = True

                if operation == "quarantine":

                    outcome = coordinator.execute_quarantine(
                        database,
                        approved,
                        translate=xbmcvfs.translatePath,
                        progress=report_progress,
                    )

                elif operation == "restore":

                    outcome = coordinator.execute_restoration(
                        database,
                        approved,
                        translate=xbmcvfs.translatePath,
                        progress=report_progress,
                    )

                elif operation == "delete":

                    outcome = coordinator.execute_permanent_deletion(
                        database,
                        approved,
                        translate=xbmcvfs.translatePath,
                        progress=report_progress,
                    )

                else:

                    outcome = coordinator.execute_recovery(
                        database,
                        approved,
                        progress=report_progress,
                    )

        progress.close()
        progress = None

        if blocker:

            kodi.dialog_OK(
                blocker,
                title,
            )

            return False

        if outcome is None:
            return False

        logger.info(
            "ARTWORK_QUARANTINE_UI: operation=%s "
            "approved=%d completed=%d remaining=%d "
            "failed=%d cancelled=%s",
            operation,
            outcome["approved_count"],
            outcome["completed_count"],
            outcome["remaining_count"],
            len(outcome["failed"]),
            outcome["cancelled"],
        )

        if not monitor.abortRequested():

            xbmcgui.Dialog().textviewer(
                title + " Results",
                _result_text(
                    operation,
                    outcome,
                ),
            )

        return bool(outcome["completed_count"])

    except ArtworkAuditCancelled:

        logger.info(
            "ARTWORK_QUARANTINE_UI: Inventory cancelled."
        )

        return False

    except Exception:

        logger.exception(
            "ARTWORK_QUARANTINE_UI: Failed: %s",
            operation,
        )

        if progress is not None:
            progress.close()
            progress = None

        message = (
            "The artwork operation could not be completed. "
            "Check the Kodi log for details."
        )

        if execution_started:

            message += (
                "\n\nSome operations may have completed. "
                "Review quarantined artwork and interrupted "
                "operations before retrying."
            )

        kodi.dialog_OK(
            message,
            title,
        )

        return False

    finally:

        if progress is not None:
            progress.close()


def _restore_menu():

    selected = xbmcgui.Dialog().select(
        "Restore Quarantined Artwork",
        [
            "Restore Selected Artwork",
            "Recover Interrupted Operations",
        ],
    )

    if selected == 0:
        return _run_operation("restore")

    if selected == 1:
        return _run_operation("recover")

    return False


def run_unused_artwork_cleanup():

    if not _check_maintenance_allowed():
        return False

    selected = xbmcgui.Dialog().select(
        TITLE,
        [
            OPERATIONS["quarantine"],
            OPERATIONS["restore"],
            OPERATIONS["delete"],
        ],
    )

    if selected == 0:
        return _run_operation("quarantine")

    if selected == 1:
        return _restore_menu()

    if selected == 2:
        return _run_operation("delete")

    return False
