"""Shared Kodi interface for protected dead ROM removal."""

import collections
import logging

from akl.utils import kodi

from resources.lib import globals
from resources.lib.review_dialog import (
    confirm_review,
    show_information_review,
)
from resources.lib.repositories import (
    UnitOfWork,
    ROMCollectionRepository,
    ROMsRepository,
    SourcesRepository,
)

logger = logging.getLogger(__name__)

TITLE = "Remove Dead / Invalid ROMs"


def confirm_storage_available():
    return confirm_review(
        TITLE,
        "Before checking for missing ROMs, please ensure "
        "that all storage containing your games is connected "
        "and accessible.\n\n"
        "This includes:\n"
        " - Network drives and NAS devices\n"
        " - External hard drives\n"
        " - USB drives and removable storage\n\n"
        "Unavailable or unverifiable storage will be "
        "protected wherever possible.\n\n"
        "This operation removes missing ROM entries from "
        "the AKL database, including their collection "
        "memberships and launch history.\n\n"
        "Physical game files and artwork files will NOT "
        "be deleted.\n\n"
        "You will be able to review the results before "
        "any ROM entries are removed.",
        continue_label="Continue",
        cancel_label="Cancel",
    )




def _find_unassigned_rom_ids():
    """Return ROMs outside all sources and collections."""

    import sqlite3
    from pathlib import Path

    database = Path(
        globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
    ).resolve(strict=True)

    connection = sqlite3.connect(
        database.as_uri() + "?mode=ro",
        uri=True,
        timeout=30,
    )

    try:
        rows = connection.execute("""
            SELECT r.id
            FROM roms AS r
            WHERE NOT EXISTS (
                SELECT 1 FROM sources AS s
                WHERE s.id = r.scanned_by_id
            )
            AND NOT EXISTS (
                SELECT 1
                FROM roms_in_romcollection AS rc
                JOIN romcollections AS c
                    ON c.id = rc.romcollection_id
                WHERE rc.rom_id = r.id
            )
            ORDER BY r.name COLLATE NOCASE, r.id
        """).fetchall()

        return [row[0] for row in rows]

    finally:
        connection.close()


def select_removal_targets():
    """Display alphabetically grouped library targets."""

    options = collections.OrderedDict()

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

    with uow:
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)

        for collection in sorted(
            collection_repository.find_all_romcollections(),
            key=lambda item: (
                item.get_name().casefold(),
                item.get_id(),
            ),
        ):
            options[("collection", collection.get_id())] = (
                "[Collection] " + collection.get_name()
            )

        for source in sorted(
            source_repository.find_all(),
            key=lambda item: (
                item.get_name().casefold(),
                item.get_id(),
            ),
        ):
            options[("source", source.get_id())] = (
                "[Source] " + source.get_name()
            )

    unassigned_ids = _find_unassigned_rom_ids()

    if unassigned_ids:
        options[("unassigned", "all")] = (
            f"[Unassigned] ROMs without a source ({len(unassigned_ids)})"
        )

    if not options:
        kodi.dialog_OK(
            "No collections or sources are available.",
            TITLE,
        )
        return None

    selected = kodi.MultiSelectDialog().select(
        "Select Sources and Collections",
        options,
        allow_select_all_none=True,
    )

    if not selected:
        logger.info(
            "DEAD_ROM_REMOVAL: Target selection cancelled or empty."
        )
        return None

    if any(target not in options for target in selected):
        raise ValueError("Invalid removal target selection")

    return list(dict.fromkeys(selected))


def resolve_removal_targets(targets):
    """Resolve selected sources and collections to unique ROM IDs."""

    if not isinstance(targets, list):
        raise ValueError("Invalid removal targets")

    rom_ids = {}
    target_names = []

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

    with uow:
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)
        roms_repository = ROMsRepository(uow)

        for target in targets:
            if not isinstance(target, tuple) or len(target) != 2:
                raise ValueError("Invalid removal target")

            target_type, target_id = target

            if not isinstance(target_id, str) or not target_id.strip():
                raise ValueError("Invalid target ID")

            if target_type == "unassigned":
                if target_id != "all":
                    raise ValueError(
                        "Invalid unassigned ROM target"
                    )

                unassigned_ids = _find_unassigned_rom_ids()

                target_names.append(
                    f"[Unassigned] ROMs without a source ({len(unassigned_ids)})"
                )

                for rom_id in unassigned_ids:
                    rom_ids.setdefault(rom_id, None)

                continue

            if target_type == "collection":
                entity = collection_repository.find_romcollection(
                    target_id
                )

                if entity is None:
                    raise RuntimeError(
                        "Selected collection no longer exists"
                    )

                roms = roms_repository.find_roms_by_romcollection(
                    entity
                )

                prefix = "[Collection] "

            elif target_type == "source":
                entity = source_repository.find(target_id)

                if entity is None:
                    raise RuntimeError(
                        "Selected source no longer exists"
                    )

                roms = roms_repository.find_roms_by_source(
                    entity
                )

                prefix = "[Source] "

            else:
                raise ValueError("Unsupported removal target")

            target_names.append(prefix + entity.get_name())

            for rom in roms:
                rom_ids.setdefault(rom.get_id(), None)

    return {
        "rom_ids": list(rom_ids),
        "target_names": target_names,
    }


def _display_text(value):
    """Prevent database text from injecting Kodi formatting."""

    return (
        str(value or "")
        .replace("[", "(")
        .replace("]", ")")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def _record_label(record):
    name = _display_text(record.get("name"))
    source = _display_text(record.get("source_name"))

    if not source:
        source = "Detached / standalone"

    return f"{name} ({source})"


def select_rom_scan_mode():
    """Return explicit scan options, or None on cancellation."""

    import xbmcgui

    selected = xbmcgui.Dialog().multiselect(
        "Remove Dead / Invalid ROMs",
        [
            "Missing ROMs",
            "Invalid ROMs",
        ],
        preselect=[0],
    )

    if selected is None:
        return None

    if not isinstance(selected, list):
        return None

    if not selected:
        return None

    if any(
        type(index) is not int
        or index not in (0, 1)
        for index in selected
    ):
        return None

    if len(set(selected)) != len(selected):
        return None

    return {
        "include_missing": 0 in selected,
        "include_invalid": 1 in selected,
    }


def _approved_removal_records(inventory):
    """Return only records eligible under the selected mode."""

    return (
        list(inventory["missing"])
        + list(inventory.get("invalid", []))
    )


def format_removal_review(inventory, target_names):
    """Build a scrollable review of the complete inventory."""

    lines = [
        "SCAN RESULTS",
        "",
        f"Unique ROMs examined: {inventory['selected_count']}",
        f"Present: {len(inventory['present'])}",
        f"Confirmed missing: {len(inventory['missing'])}",
        f"Storage unavailable: {len(inventory['unavailable'])}",
        f"Non-file-based / unverifiable: {len(inventory['unsupported'])}",
        f"No longer in database: {len(inventory['not_found'])}",
    ]

    sections = (
        (
            "missing",
            "ROM ENTRIES PROPOSED FOR REMOVAL",
        ),
        (
            "unavailable",
            "PROTECTED - STORAGE UNAVAILABLE",
        ),
        (
            "unsupported",
            "PROTECTED - NON-FILE-BASED OR UNVERIFIABLE",
        ),
    )

    for status, heading in sections:
        records = inventory[status]

        if not records:
            continue

        lines.extend(["", heading, ""])

        if status == "unsupported":
            lines.extend([
                "Games without verifiable physical ROM paths "
                "(including Steam games) are excluded from "
                "file-based removal.",
                "",
            ])

        for record in sorted(
            records,
            key=lambda item: (
                str(item.get("name") or "").casefold(),
                item["rom_id"],
            ),
        ):
            lines.append(" - " + _record_label(record))

            if status == "missing":
                lines.append(
                    "   " + _display_text(record.get("file_path"))
                )

    if "invalid" in inventory:
        invalid_records = inventory["invalid"]

        lines.extend([
            "",
            f"Invalid ROM entries: {len(invalid_records)}",
        ])

        if "missing_not_selected" in inventory:
            lines.append(
                "Missing ROMs excluded by scan mode: "
                f"{len(inventory['missing_not_selected'])}"
            )

        if invalid_records:
            lines.extend([
                "",
                "ELIGIBLE - INVALID ROM ENTRIES",
                "",
            ])

            for record in invalid_records:
                evidence = record["invalid_evidence"]

                lines.append(
                    " - " + _record_label(record)
                )

                lines.append(
                    "   File: "
                    + _display_text(record.get("file_path"))
                )

                lines.append(
                    "   Reason: PS3 supplemental content, "
                    "not a standalone playable game."
                )

                lines.append(
                    "   Recognition: "
                    + _display_text(evidence.get("reason"))
                )

            lines.extend([
                "",
                "Only the AKL database entries will be removed.",
                "Existing supplemental game files will be preserved.",
            ])

    if _approved_removal_records(inventory):
        lines.extend([
            "",
            "IMPORTANT",
            "",
            "Removal applies to the ROM entries throughout "
            "the AKL library, not just the selected collections.",
            "",
            "A verified database backup will be created before "
            + (
                "removal. Missing files and invalid-ROM "
                "recognition will be checked again."
                if "invalid" in inventory
                else "removal. Missing files will be checked again."
            ),
            "",
            "Physical ROM files and artwork files will be preserved.",
        ])
    else:
        lines.extend([
            "",
            "No ROM entries are eligible for removal.",
            "No database changes are required.",
        ])

    lines.extend([
        "",
        "SELECTED LIBRARIES",
        "",
    ])

    lines.extend(
        " - " + _display_text(name)
        for name in target_names
    )

    return "\n".join(lines)


def confirm_removal_inventory(inventory, target_names):
    """Return True only for an explicitly approved removal."""

    text = format_removal_review(inventory, target_names)
    removal_count = len(_approved_removal_records(inventory))

    if not removal_count:
        show_information_review(
            (
                "Dead / Invalid ROM Scan Results"
                if "invalid" in inventory
                else "Dead ROM Scan Results"
            ),
            text,
            button_label="OK",
        )
        return False

    return confirm_review(
        (
            "Review Dead / Invalid ROM Removal"
            if "invalid" in inventory
            else "Review Dead ROM Removal"
        ),
        text,
        continue_label=(
            f"Remove {removal_count} "
            f"{'ROM' if removal_count == 1 else 'ROMs'}"
        ),
        cancel_label="Cancel",
    )


def show_removal_outcome(outcome):
    """Report committed results separately from view rendering."""

    removal = outcome.get("removal") or {}
    revalidation = outcome.get("revalidation") or {}

    removed_count = removal.get("removed_count", 0)

    lines = [
        f"ROM entries removed: {removed_count}",
        "",
        "Physical game and artwork files were preserved.",
    ]

    skipped = (
        ("present", "Files restored or present"),
        ("unavailable", "Storage unavailable"),
        ("unsupported", "Unsupported / unverifiable"),
        ("changed", "Records changed after review"),
        ("not_found", "Records already removed"),
    )

    for key, label in skipped:
        count = len(revalidation.get(key, []))

        if count:
            lines.append(f"{label}: {count}")

    if outcome.get("backup_path"):
        lines.extend([
            "",
            "Database backup:",
            str(outcome["backup_path"]),
        ])

    if not removed_count:
        lines.extend([
            "",
            "No ROM entries were removed.",
        ])

    show_information_review(
        "Dead / Invalid ROM Removal Results",
        "\n".join(lines),
        button_label="OK",
    )




def _removal_operation_blocker():
    """Return the reason removal must currently be blocked."""

    from resources.lib import collection_scan_queue
    from resources.lib.bulk_scrape_sessions import bulk_scrape_sessions
    from resources.lib.system_scrape_sessions import system_scrape_sessions

    if collection_scan_queue.has_active_update(
        kodi.get_windowprop
    ):
        return "A ROM library update is already in progress."

    if any(
        kodi.get_windowprop(marker)
        for marker in (
            "AKL.SetupWizard.ScannerSourceID",
            "AKL.SetupWizard.CollectionID",
            "AKL.SetupWizard.SystemScrapeCollectionID",
            "AKL.SetupWizard.GameScrapeCollectionID",
        )
    ):
        return "Please finish the Setup Assistant first."

    if bulk_scrape_sessions.snapshot() is not None:
        return "A bulk ROM scrape is already in progress."

    if system_scrape_sessions.snapshot() is not None:
        return "A system scrape is already in progress."

    readiness = bulk_scrape_sessions.get_readiness()

    if readiness.get("ready") is not True:
        return (
            "Database maintenance is currently unavailable. "
            "Check the Kodi log before retrying."
        )

    return None


def _check_removal_allowed():
    """Display the blocker and fail closed when necessary."""

    blocker = _removal_operation_blocker()

    if blocker:
        logger.warning(
            "DEAD_ROM_REMOVAL: Blocked: %s",
            blocker,
        )

        kodi.dialog_OK(blocker, TITLE)
        return False

    return True


def run_dead_rom_removal(targets=None):
    """Run the shared, explicitly confirmed removal workflow."""

    scan_options = select_rom_scan_mode()
    if scan_options is None:
        return


    import sqlite3
    import xbmc
    import xbmcvfs

    from pathlib import Path

    from resources.lib.dead_rom_coordinator import (
        DeadRomScanCancelled,
        build_review_inventory,
        execute_approved_removal,
    )

    from resources.lib.commands.mediator import AppMediator

    try:
        if not _check_removal_allowed():
            return

        if not confirm_storage_available():
            logger.info(
                "DEAD_ROM_REMOVAL: Storage warning cancelled."
            )
            return

        if targets is None:
            targets = select_removal_targets()

        if not targets:
            return

        if not _check_removal_allowed():
            return

        selection = resolve_removal_targets(targets)

        rom_ids = selection["rom_ids"]
        target_names = selection["target_names"]

        if not rom_ids:
            kodi.dialog_OK(
                "The selected libraries contain no ROM entries.",
                TITLE,
            )
            return

        database = Path(
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        ).resolve(strict=True)

        logger.info(
            "DEAD_ROM_REMOVAL: Checking %d unique ROMs "
            "across %d selected libraries.",
            len(rom_ids),
            len(target_names),
        )

        progress = kodi.ProgressDialog()
        progress.title = "Checking for Dead ROMs"

        monitor = xbmc.Monitor()
        connection = None

        def report_progress(index, total, record, result):
            if monitor.abortRequested() or progress.isCanceled():
                return False

            if index < total:
                name = (
                    _record_label(record)
                    if record is not None
                    else "ROM record unavailable"
                )

                heading = f"Checking ROM {index + 1} of {total}"
            else:
                name = "Scan complete"
                heading = f"Checked {total} of {total} ROMs"

            message = (
                f"{heading}\n"
                f"{name}\n"
                f"Present: {len(result['present'])} | "
                f"Missing: {len(result['missing'])} | "
                f"Unavailable: {len(result['unavailable'])} | "
                f"Unsupported: {len(result['unsupported'])}"
            )

            progress.updateProgress(index, message)

            return not (
                monitor.abortRequested()
                or progress.isCanceled()
            )

        try:
            progress.startProgress(
                "Preparing ROM inventory...",
                num_steps=len(rom_ids),
            )

            connection = sqlite3.connect(
                database.as_uri() + "?mode=ro",
                uri=True,
                timeout=30,
            )

            connection.execute("BEGIN")

            inventory = build_review_inventory(
                connection,
                rom_ids,
                xbmcvfs,
                progress=report_progress,
                **scan_options,
            )

        except DeadRomScanCancelled:
            logger.info(
                "DEAD_ROM_REMOVAL: Inventory scan cancelled."
            )
            return

        finally:
            try:
                if connection is not None:
                    connection.close()
            finally:
                if progress.dialog_active:
                    progress.close()

        if progress.flag_dialog_canceled or monitor.abortRequested():
            logger.info(
                "DEAD_ROM_REMOVAL: Scan cancelled before review."
            )
            return

        logger.info(
            "DEAD_ROM_REMOVAL: Review inventory "
            "selected=%d present=%d missing=%d "
            "invalid=%d unavailable=%d unsupported=%d not_found=%d",
            inventory["selected_count"],
            len(inventory["present"]),
            len(inventory["missing"]),
            len(inventory.get("invalid", [])),
            len(inventory["unavailable"]),
            len(inventory["unsupported"]),
            len(inventory["not_found"]),
        )

        if not confirm_removal_inventory(
            inventory,
            target_names,
        ):
            logger.info(
                "DEAD_ROM_REMOVAL: No removal approved."
            )
            return

        if xbmc.Monitor().abortRequested():
            logger.info(
                "DEAD_ROM_REMOVAL: Kodi shutdown requested."
            )
            return

        kodi.notify(
            "Backing up and verifying selected ROMs...",
            time=3000,
        )

        with globals.collection_scan_lock:
            blocker = _removal_operation_blocker()

            if not blocker:
                outcome = execute_approved_removal(
                    database,
                    _approved_removal_records(inventory),
                    xbmcvfs,
                )

        if blocker:
            logger.warning(
                "DEAD_ROM_REMOVAL: Approval blocked: %s",
                blocker,
            )

            kodi.dialog_OK(
                blocker + " No ROM entries were removed.",
                TITLE,
            )
            return

    except Exception:
        logger.exception(
            "DEAD_ROM_REMOVAL: Workflow failed."
        )

        kodi.dialog_OK(
            "The removal operation could not be completed. "
            "Check the Kodi log for details before retrying.",
            TITLE,
        )
        return

    # Removal is already committed at this point.
    # Rendering failures must not be reported as rollback.
    if outcome.get("status") == "removed":
        removal = outcome["removal"]

        try:
            rendered = AppMediator.sync_cmd(
                "RENDER_DEAD_ROM_REMOVAL_VIEWS",
                removal,
            )

            if rendered is not True:
                raise RuntimeError(
                    "Post-removal rendering was not confirmed"
                )

        except Exception:
            logger.exception(
                "DEAD_ROM_REMOVAL: Removal committed, "
                "but view refresh failed."
            )

            kodi.notify_warn(
                "ROMs removed. Rebuild views if needed."
            )

    show_removal_outcome(outcome)
