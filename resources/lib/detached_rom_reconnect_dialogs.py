"""Kodi interface for explicit detached ROM reconnection."""

import logging
from pathlib import Path

import xbmc
import xbmcgui

from akl.utils import kodi

from resources.lib import globals
from resources.lib.commands.mediator import AppMediator
from resources.lib.dead_rom_dialogs import (
    _removal_operation_blocker,
)
from resources.lib.review_dialog import (
    confirm_review,
    show_information_review,
)
from resources.lib.detached_rom_reconnect_coordinator import (
    review_detached_rom_reconnections,
    execute_detached_rom_reconnection,
)


logger = logging.getLogger(__name__)

TITLE = "Reconnect Detached ROMs"

CLASSIFICATIONS = (
    ("eligible", "ELIGIBLE FOR RECONNECTION"),
    ("conflicting", "CONFLICTING ROM IDENTITIES"),
    ("no_compatible_source", "NO COMPATIBLE SOURCE"),
    ("ambiguous_source", "MULTIPLE COMPATIBLE SOURCES"),
    ("unavailable", "UNAVAILABLE OR PROTECTED ROM FILES"),
    ("unsupported", "UNSUPPORTED SCANNER DATA"),
)


def _display(value):
    return (
        str(value if value is not None else "")
        .replace("[", "(")
        .replace("]", ")")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def _rom_label(record):
    return (
        _display(record["name"])
        + " | "
        + _display(record["platform"])
    )


def format_reconnection_inventory(inventory):
    """Format all eligibility classifications for read-only review."""

    lines = [
        "DETACHED ROM INVENTORY",
        "",
        f"Total library ROMs: {inventory['rom_count']}",
        f"Detached ROMs: {inventory['detached_count']}",
        f"Eligible ROMs: {inventory['eligible_count']}",
        f"Conflicting ROMs: {inventory['conflicting_count']}",
        "No compatible source: "
        + str(inventory["no_compatible_source_count"]),
        "Multiple compatible sources: "
        + str(inventory["ambiguous_source_count"]),
        "Unavailable or protected: "
        + str(inventory["unavailable_count"]),
        "Unsupported: "
        + str(inventory["unsupported_count"]),
        "",
        "Only unambiguous local folder-scanner ROMs "
        "are eligible for reconnection.",
        "",
        "Conflicting ROMs will not be merged or removed.",
        "Unsupported and unavailable ROMs will be preserved.",
        "",
        "This inventory is read-only.",
        "No database records have been changed.",
    ]

    for key, heading in CLASSIFICATIONS:

        records = inventory[key]

        if not records:
            continue

        lines.extend([
            "",
            heading + f" ({len(records)})",
            "",
        ])

        for record in records:

            lines.append(_rom_label(record))

            lines.append(
                "ROM ID: " + _display(record["rom_id"])
            )

            lines.append(
                "Play count: "
                + str(record["launch_count"])
            )

            if record.get("last_played"):
                lines.append(
                    "Last played: "
                    + _display(record["last_played"])
                )

            if record.get("favourite"):
                lines.append("Favourite: Yes")

            if record.get("file"):
                lines.append(
                    "File: " + _display(record["file"])
                )

            lines.append(
                "Status: " + _display(record["reason"])
            )

            if key == "eligible":
                lines.append(
                    "Destination: "
                    + _display(record["source_name"])
                )

            for conflict in record.get("conflicts", []):

                state = (
                    "Attached"
                    if conflict.get("source_id")
                    else "No source"
                )

                lines.append(
                    " - Conflict: "
                    + _rom_label(conflict)
                    + f" | {state}"
                    + " | Plays: "
                    + str(conflict["launch_count"])
                )

                lines.append(
                    "   ROM ID: "
                    + _display(conflict["rom_id"])
                )

            for destination in record.get("sources", []):
                lines.append(
                    " - Possible source: "
                    + _display(destination["name"])
                    + " | "
                    + _display(destination["id"])
                )

            lines.append("")

    if not inventory["eligible_count"]:
        lines.extend([
            "",
            "No ROMs are currently eligible for reconnection.",
            "No database backup is required.",
        ])

    return "\n".join(lines)


def _select_eligible_roms(records):
    """Return only explicitly selected eligible records."""

    if not records:
        return []

    dialog = xbmcgui.Dialog()

    labels = [
        _rom_label(record)
        + " -> "
        + _display(record["source_name"])
        for record in records
    ]

    selected = dialog.multiselect(
        "Select ROMs to Reconnect",
        ["Select All Eligible ROMs"] + labels,
        preselect=[],
    )

    if not selected:
        return []

    if any(
        type(index) is not int
        or index < 0
        or index > len(records)
        for index in selected
    ):
        raise RuntimeError(
            "Invalid detached ROM selection."
        )

    if len(set(selected)) != len(selected):
        raise RuntimeError(
            "Duplicate detached ROM selection."
        )

    if 0 in selected:
        return list(records)

    return [
        records[index - 1]
        for index in sorted(selected)
    ]


def format_reconnection_confirmation(approved):
    """Describe the exact approved reconnection batch."""

    lines = [
        "RECONNECT DETACHED ROMS",
        "",
        f"Selected ROMs: {len(approved)}",
        "",
        "The selected ROMs will be assigned to their "
        "verified destination sources.",
        "",
        "Existing ROM IDs, metadata, artwork, play history, "
        "favourites, explicit launcher assignments and "
        "collection memberships will be preserved.",
        "",
        "Source-inherited launcher and artwork defaults "
        "may apply after reconnection.",
        "",
        "No ROMs will be merged or deleted.",
        "No physical files will be modified.",
        "",
        "A verified database backup will be created "
        "before any changes are committed.",
        "",
        "ROMS TO RECONNECT",
        "",
    ]

    for record in approved:

        lines.extend([
            _rom_label(record),
            "ROM ID: " + _display(record["rom_id"]),
            "File: " + _display(record["file"]),
            "Destination: "
            + _display(record["source_name"]),
            "Source ID: "
            + _display(record["source_id"]),
            "Play count: "
            + str(record["launch_count"]),
            "",
        ])

    lines.extend([
        "Existing collection memberships will not "
        "be changed automatically.",
        "",
        "Continue to back up the database and "
        "reconnect the selected ROMs.",
    ])

    return "\n".join(lines)


def format_reconnection_outcome(outcome, refresh_failed=False):
    """Report committed reconnections independently of rendering."""

    lines = [
        "DETACHED ROM RECONNECTION COMPLETE",
        "",
        f"ROMs reconnected: {outcome['reconnected_count']}",
        f"Destination sources: {len(outcome['source_ids'])}",
        "",
        "Original ROM IDs and stored user data preserved.",
        "Existing collection memberships preserved.",
        "No physical ROM or artwork files modified.",
        "",
        "Database integrity: Verified",
        "Foreign key violations: 0",
        "",
    ]

    if refresh_failed:
        lines.extend([
            "VIEW REFRESH WARNING",
            "",
            "Reconnection committed successfully, "
            "but automatic view regeneration failed.",
            "Rebuild all views if needed.",
            "",
        ])
    else:
        lines.extend([
            "Automatic view regeneration requested.",
            "",
        ])

    lines.extend([
        "DATABASE BACKUP",
        "",
        _display(outcome["backup_path"]),
        "",
        f"Backup size: {outcome['backup_size']:,} bytes",
        "",
        "SHA256:",
        str(outcome["backup_sha256"]),
    ])

    return "\n".join(lines)


def run_detached_rom_reconnection():
    """Review, approve and safely reconnect detached ROMs."""

    outcome = None
    progress = None

    try:

        blocker = _removal_operation_blocker()

        if blocker:
            kodi.dialog_OK(blocker, TITLE)
            return False

        monitor = xbmc.Monitor()

        if monitor.abortRequested():
            return False

        database_path = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        progress = kodi.ProgressDialog()
        progress.title = TITLE

        progress.startProgress(
            "Checking detached ROMs and compatible sources...",
            num_steps=100,
        )

        inventory = review_detached_rom_reconnections(
            database_path
        )

        if monitor.abortRequested() or progress.isCanceled():
            return False

        progress.close()

        cancelled = progress.flag_dialog_canceled
        progress = None

        if cancelled or monitor.abortRequested():
            return False

        logger.info(
            "DETACHED_ROM_RECONNECT: Review. "
            "detached=%d eligible=%d conflicting=%d",
            inventory["detached_count"],
            inventory["eligible_count"],
            inventory["conflicting_count"],
        )

        eligible = inventory["eligible"]

        report = format_reconnection_inventory(inventory)

        if not eligible:

            show_information_review(TITLE, report)

            return False

        while True:

            selected = xbmcgui.Dialog().select(
                TITLE,
                [
                    f"Select ROMs to Reconnect ({len(eligible)})",
                    "View Complete Eligibility Report",
                ],
            )

            if monitor.abortRequested():
                return False

            if selected == 1:
                show_information_review(TITLE, report)
                continue

            if selected != 0:
                return False

            break

        approved = _select_eligible_roms(eligible)

        if not approved or monitor.abortRequested():
            return False

        if not confirm_review(
            TITLE,
            format_reconnection_confirmation(approved),
            continue_label="Continue",
            cancel_label="Cancel",
        ):
            logger.info(
                "DETACHED_ROM_RECONNECT: Approval cancelled."
            )
            return False

        if monitor.abortRequested():
            return False

        progress = kodi.ProgressDialog()
        progress.title = TITLE

        progress.startProgress(
            "Backing up database and verifying reconnections...",
            num_steps=100,
        )

        def operation_allowed():

            return (
                not monitor.abortRequested()
                and not progress.isCanceled()
                and not _removal_operation_blocker()
            )

        with globals.collection_scan_lock:

            blocker = _removal_operation_blocker()

            if not blocker and operation_allowed():

                # The coordinator owns the recovery guard.
                # Do not acquire that guard a second time.

                outcome = execute_detached_rom_reconnection(
                    database_path,
                    approved,
                    operation_allowed=operation_allowed,
                )

        progress.close()
        progress = None

        if blocker:

            kodi.dialog_OK(
                blocker + " No ROMs were reconnected.",
                TITLE,
            )

            return False

        if outcome is None:
            return False

    except Exception:

        logger.exception(
            "DETACHED_ROM_RECONNECT: Workflow failed."
        )

        if progress is not None and progress.dialog_active:
            progress.close()

        if outcome is None:

            kodi.dialog_OK(
                "Reconnection could not be completed. "
                "Check the Kodi log before retrying.",
                TITLE,
            )

            return False

        # A returned outcome represents a committed operation.
        # Continue to post-commit reporting.

    finally:

        if progress is not None and progress.dialog_active:
            progress.close()

    if not outcome or not outcome["reconnected_count"]:
        return False

    logger.info(
        "DETACHED_ROM_RECONNECT: Committed. "
        "reconnected=%d backup=%s sha256=%s",
        outcome["reconnected_count"],
        outcome["backup_path"],
        outcome["backup_sha256"],
    )

    refresh_failed = False

    try:

        AppMediator.sync_cmd(
            "RENDER_BULK_ROM_VIEWS",
            {"rom_ids": outcome["reconnected_rom_ids"]},
        )

    except Exception:

        refresh_failed = True

        logger.exception(
            "DETACHED_ROM_RECONNECT: Reconnection committed "
            "but view regeneration failed."
        )

    try:

        show_information_review(
            "ROM Reconnection Results",
            format_reconnection_outcome(
                outcome,
                refresh_failed=refresh_failed,
            ),
        )

    except Exception:

        logger.exception(
            "DETACHED_ROM_RECONNECT: Reconnection committed "
            "but result display failed."
        )

    return True
