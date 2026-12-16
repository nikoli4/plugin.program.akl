# -*- coding: utf-8 -*-
#
# Advanced Kodi Launcher: Commands (API actions)
##
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; version 2 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# Commands executed by the webservice API
#

# --- Python standard library ---
from __future__ import unicode_literals
from __future__ import division

import logging
import json
import uuid
from akl.scrapers import ScraperSettings

from akl.utils import kodi, io
from akl.api import ROMObj, MetaDataObj
from akl import constants, platforms

from resources.lib.commands.mediator import AppMediator
from resources.lib import globals
from resources.lib import collection_scan_queue
from resources.lib.repositories import (
    UnitOfWork,
    CategoryRepository,
    ROMCollectionRepository,
    ROMsRepository,
    SourcesRepository
)
from resources.lib.repositories import AklAddonRepository, LaunchersRepository
from resources.lib.domain import (
    ROM,
    ROMCollection,
    ROMLauncherAddon,
    RuleSet,
    g_assetFactory
)

logger = logging.getLogger(__name__)


# -------------------------------------------------------------------------------------------------
# ROMCollection API commands
# -------------------------------------------------------------------------------------------------
def cmd_set_launcher_args(args) -> bool:
    launcher_id: str = args['launcher_id'] if 'launcher_id' in args else None
    addon_id: str = args['addon_id'] if 'addon_id' in args else None
    launcher_settings = args['settings'] if 'settings' in args else None

    entity_type = args['entity_type'] if 'entity_type' in args else None
    entity_id: str = args['entity_id'] if 'entity_id' in args else None

    redirect_to_action = None
    args = None
    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        addon_repository = AklAddonRepository(uow)
        launchers_repository = LaunchersRepository(uow)

        addon = addon_repository.find_by_addon_id(addon_id, constants.AddonType.LAUNCHER)
        launcher = launchers_repository.find(launcher_id)

        if launcher is None:
            launcher = ROMLauncherAddon(None, addon)
            launcher.set_settings(launcher_settings)
            launchers_repository.insert_launcher(launcher)
        else:
            launcher.set_settings(launcher_settings)
            launchers_repository.update_launcher(launcher)

        if entity_type:
            if entity_type == constants.OBJ_ROM:
                entity_repo = ROMsRepository(uow)
                rom = entity_repo.find_rom(entity_id)
                rom.add_launcher(launcher)
                entity_repo.update_rom(rom)
                redirect_to_action = "EDIT_ROM_LAUNCHERS"
                args = {'rom_id': entity_id}

            if entity_type == constants.OBJ_ROMCOLLECTION:
                entity_repo = ROMCollectionRepository(uow)
                collection = entity_repo.find_romcollection(entity_id)
                collection.add_launcher(launcher)
                entity_repo.update_romcollection(collection)
                redirect_to_action = "EDIT_ROMCOLLECTION_LAUNCHERS"
                args = {'romcollection_id': entity_id}

            if entity_type == constants.OBJ_SOURCE:
                entity_repo = SourcesRepository(uow)
                source = entity_repo.find(entity_id)
                source.add_launcher(launcher)
                entity_repo.update_source(source)
                redirect_to_action = "EDIT_SOURCE_LAUNCHERS"
                args = {'source_id': entity_id}

        uow.commit()

    kodi.refresh_container()
    kodi.notify(kodi.translate(41005).format(launcher.get_name()))

    setup_wizard_source_id = kodi.get_windowprop(
        'AKL.SetupWizard.SourceID'
    )

    if (
        entity_type == constants.OBJ_SOURCE
        and entity_id
        and setup_wizard_source_id == entity_id
    ):

        kodi.clear_windowprops([
            'AKL.SetupWizard.SourceID'
        ])

        logger.info(
            f'SETUP_WIZARD: Cleared launcher continuation marker for '
            f'source "{entity_id}".'
        )

        kodi.set_windowprop(
            'AKL.SetupWizard.ScannerSourceID',
            entity_id
        )

        logger.info(
            f'SETUP_WIZARD: Set scanner continuation marker for '
            f'source "{entity_id}".'
        )

        logger.info(
            f'SETUP_WIZARD: Continuing to scanner configuration for '
            f'source "{entity_id}".'
        )

        AppMediator.async_cmd(
            'SOURCE_EDIT_SCANNER',
            {'source_id': entity_id}
        )

    elif entity_type:
        AppMediator.async_cmd(redirect_to_action, args)

    return True


# -------------------------------------------------------------------------------------------------
# Source scanner API commands
# -------------------------------------------------------------------------------------------------
def cmd_set_scanner_settings(args) -> bool:
    # TODO: backwards compatiblity
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    source_id: str = args['source_id'] if 'source_id' in args else None
    source_id = romcollection_id if not source_id else source_id

    settings: dict = args['settings'] if 'settings' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        src_repository = SourcesRepository(uow)
        source = src_repository.find(source_id)

        source.set_settings(settings)

        src_repository.update_source(source)
        uow.commit()

    kodi.notify(kodi.translate(41006).format(source.addon.get_name()))
    AppMediator.async_cmd('RENDER_SOURCES_VIEW')

    if kodi.dialog_yesno(kodi.translate(41051)):
        setup_wizard_source_id = kodi.get_windowprop(
            'AKL.SetupWizard.ScannerSourceID'
        )

        if setup_wizard_source_id == source_id:
            logger.info(
                f'SETUP_WIZARD: Scanner configuration completed for '
                f'source "{source_id}". Starting ROM scan.'
            )

        AppMediator.async_cmd(
            'SCAN_ROMS',
            {'source_id': source_id}
        )
    else:
        setup_wizard_source_id = kodi.get_windowprop(
            'AKL.SetupWizard.ScannerSourceID'
        )

        if setup_wizard_source_id == source_id:
            logger.info(
                f'SETUP_WIZARD: ROM scan declined for source '
                f'"{source_id}". Continuing setup without scanning.'
            )

            cmd_store_scanned_roms({
                'source_id': source_id,
                'roms': []
            })
        else:
            AppMediator.async_cmd(
                'SOURCE_MANAGE_ROMS',
                {'source_id': source_id}
            )

    return True


def cmd_store_scanned_roms(args) -> bool:
    with globals.collection_scan_lock:
        # TODO: backwards compatiblity
        romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
        source_id: str = args['source_id'] if 'source_id' in args else None
        source_id = romcollection_id if not source_id else source_id

        new_roms: list = args['roms'] if 'roms' in args else None
        scan_operation_id = args.get('scan_operation_id')

        # Validate collection scan callbacks before opening a database transaction.
        # A stale callback must never overwrite ROM metadata or advance the queue.
        update_collection_id = kodi.get_windowprop(
            'AKL.UpdateCollection.CollectionID'
        )
        update_source_queue_json = kodi.get_windowprop(
            'AKL.UpdateCollection.SourceQueue'
        )
        expected_operation_id = kodi.get_windowprop(
            'AKL.UpdateCollection.OperationID'
        )

        bulk_operation_id = kodi.get_windowprop(
            'AKL.UpdateCollection.BulkOperationID'
        )
        bulk_collection_queue_json = kodi.get_windowprop(
            'AKL.UpdateCollection.BulkCollectionQueue'
        )

        bulk_state_present = bool(
            bulk_operation_id or bulk_collection_queue_json
        )

        bulk_collection_queue = []

        if bulk_state_present:
            if (
                not bulk_operation_id
                or not bulk_collection_queue_json
                or update_collection_id != 'bulk:' + bulk_operation_id
            ):
                logger.warning(
                    'BULK_SCAN_ROMS: Invalid bulk scanner ownership. '
                    'Rejecting callback.'
                )
                return False

            try:
                bulk_collection_queue = (
                    collection_scan_queue.decode_queue(
                        bulk_collection_queue_json,
                        allow_empty=True
                    )
                )
            except (TypeError, ValueError):
                logger.warning(
                    'BULK_SCAN_ROMS: Invalid collection queue.'
                )
                return False

        collection_state_present = bool(
            update_collection_id
            or update_source_queue_json
            or expected_operation_id
        )

        if collection_state_present:
            # A partially initialized queue must not authorize database writes.
            if not (
                update_collection_id
                and update_source_queue_json
                and expected_operation_id
            ):
                logger.warning(
                    'UPDATE_ROMCOLLECTION: Incomplete scan queue state. '
                    'Rejecting scanner callback.'
                )
                return False

            try:
                expected_source_queue = json.loads(
                    update_source_queue_json
                )
            except (TypeError, ValueError):
                logger.warning(
                    'UPDATE_ROMCOLLECTION: Invalid scan queue JSON. '
                    'Rejecting scanner callback.'
                )
                return False

            if (
                not isinstance(expected_source_queue, list)
                or not expected_source_queue
                or not all(
                    isinstance(item, str) and item
                    for item in expected_source_queue
                )
            ):
                logger.warning(
                    'UPDATE_ROMCOLLECTION: Invalid scan queue contents. '
                    'Rejecting scanner callback.'
                )
                return False

            if (
                not isinstance(scan_operation_id, str)
                or not scan_operation_id
                or scan_operation_id != expected_operation_id
                or source_id != expected_source_queue[0]
            ):
                logger.warning(
                    'UPDATE_ROMCOLLECTION: Stale or mismatched scanner '
                    'callback rejected for source "{}".'.format(source_id)
                )
                return False

        elif scan_operation_id is not None:
            # A tracked callback arriving after its collection queue completed
            # must not be treated as an ordinary standalone scan.
            logger.warning(
                'UPDATE_ROMCOLLECTION: Unexpected tracked scanner callback '
                'without an active collection update.'
            )
            return False

        if new_roms is None and bulk_state_present:
            logger.warning(
                'BULK_SCAN_ROMS: Source scan returned no ROM data. '
                'Stopping bulk update.'
            )
            kodi.clear_windowprops(
                list(collection_scan_queue.ALL_MARKERS),
                prefix=collection_scan_queue.PREFIX
            )
            kodi.notify_warn(
                'Bulk ROM library update stopped. '
                'Previously completed scans have been preserved.'
            )
            return True

        if new_roms is None:
            update_collection_id = kodi.get_windowprop(
                'AKL.UpdateCollection.CollectionID'
            )

            if update_collection_id:
                logger.warning(
                    'UPDATE_ROMCOLLECTION: Scan did not return ROM data. '
                    'Cancelling collection update.'
                )
                kodi.clear_windowprops(
                    [
                        'CollectionID',
                        'SourceQueue',
                        'OperationID'
                    ],
                    prefix='AKL.UpdateCollection.'
                )
                kodi.notify_warn('ROM collection update was not completed.')
                return False

            AppMediator.async_cmd(
                'SOURCE_MANAGE_ROMS',
                {'source_id': source_id}
            )
            return

        try:
            uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
            with uow:
                rom_repository = ROMsRepository(uow)
                src_repository = SourcesRepository(uow)
                source = src_repository.find(source_id)

                for rom_data in new_roms:
                    api_rom_obj = ROMObj(rom_data)

                    rom_obj = ROM()
                    rom_obj.update_with(api_rom_obj, overwrite_existing_metadata=True, update_scanned_data=True)
                    rom_obj.set_platform(source.get_platform())
                    rom_obj.scanned_by(source.get_id())
                    rom_obj.apply_source_asset_paths(source)

                    rom_repository.insert_rom(rom_obj)

                from resources.lib.scan_local_artwork import (
                    restore_source_local_artwork,
                )

                if not uow.conn.in_transaction:
                    uow.conn.execute('BEGIN IMMEDIATE')

                restore_source_local_artwork(
                    uow.conn,
                    rom_repository,
                    source,
                )

                uow.commit()

            kodi.notify(kodi.translate(41007).format(source.get_name()))

            AppMediator.async_cmd('RENDER_SOURCE_VIEW', {'source_id': source_id})
            AppMediator.async_cmd(
                'RENDER_VCATEGORY_VIEW',
                {'vcategory_id': constants.VCATEGORY_TITLE_ID}
            )
            AppMediator.async_cmd('RENDER_UNASSIGNED_ROMS_VIEW')

            # --- Update ROM Collection continuation ---
            update_collection_id = kodi.get_windowprop(
                'AKL.UpdateCollection.CollectionID'
            )
            update_source_queue_json = kodi.get_windowprop(
                'AKL.UpdateCollection.SourceQueue'
            )

            if update_collection_id and update_source_queue_json:
                try:
                    update_source_queue = json.loads(update_source_queue_json)
                except (TypeError, ValueError):
                    logger.exception(
                        'UPDATE_ROMCOLLECTION: Could not decode source queue.'
                    )
                    kodi.clear_windowprops(
                        [
                            'CollectionID',
                            'SourceQueue',
                            'OperationID'
                        ],
                        prefix='AKL.UpdateCollection.'
                    )
                    return False

                # Only consume the callback if it belongs to the source currently
                # expected by the Update ROM Collection workflow.
                if update_source_queue and update_source_queue[0] == source_id:
                    completed_source_id = update_source_queue.pop(0)

                    logger.info(
                        'UPDATE_ROMCOLLECTION: Completed source "{}". {} source(s) remaining.'.format(
                            completed_source_id,
                            len(update_source_queue)
                        )
                    )

                    if update_source_queue:
                        # Save the shortened queue before launching the next scanner.
                        kodi.set_windowprop(
                            'AKL.UpdateCollection.SourceQueue',
                            json.dumps(update_source_queue)
                        )

                        next_source_id = update_source_queue[0]
                        next_operation_id = uuid.uuid4().hex

                        kodi.set_windowprop(
                            'AKL.UpdateCollection.OperationID',
                            next_operation_id
                        )

                        logger.info(
                            'UPDATE_ROMCOLLECTION: Scanning next source "{}".'.format(
                                next_source_id
                            )
                        )

                        AppMediator.async_cmd(
                            'SCAN_ROMS',
                            {
                                'source_id': next_source_id,
                                'force': True,
                                'scan_operation_id': next_operation_id
                            }
                        )
                        return True

                    if bulk_state_present:
                        logger.info(
                            'BULK_SCAN_ROMS: All source scans completed. '
                            '%d collection(s) awaiting import.',
                            len(bulk_collection_queue)
                        )

                        if not bulk_collection_queue:
                            kodi.clear_windowprops(
                                list(collection_scan_queue.ALL_MARKERS),
                                prefix=collection_scan_queue.PREFIX
                            )
                            AppMediator.async_cmd(
                                'RENDER_UNASSIGNED_ROMS_VIEW'
                            )
                            kodi.notify(
                                'Bulk ROM source scanning completed.'
                            )
                            return True

                        next_collection_id = bulk_collection_queue[0]
                        import_operation_id = uuid.uuid4().hex

                        kodi.set_windowprop(
                            'AKL.UpdateCollection.ImportCollectionID',
                            next_collection_id
                        )
                        kodi.set_windowprop(
                            'AKL.UpdateCollection.ImportOperationID',
                            import_operation_id
                        )

                        kodi.clear_windowprops(
                            list(collection_scan_queue.SCAN_MARKERS),
                            prefix=collection_scan_queue.PREFIX
                        )

                        logger.info(
                            'BULK_SCAN_ROMS: Starting collection import %s.',
                            next_collection_id
                        )

                        AppMediator.async_cmd(
                            'EXECUTE_ALL_RULESETS',
                            {
                                'romcollection_id': next_collection_id,
                                'import_operation_id': import_operation_id,
                                'bulk_operation_id': bulk_operation_id
                            }
                        )
                        return True

                    # All source scans are complete. Retain collection ownership
                    # through the final import, but retire the scanner queue so
                    # late callbacks cannot resume it.
                    import_operation_id = uuid.uuid4().hex
                    kodi.set_windowprop(
                        'AKL.UpdateCollection.ImportCollectionID',
                        update_collection_id
                    )
                    kodi.set_windowprop(
                        'AKL.UpdateCollection.ImportOperationID',
                        import_operation_id
                    )
                    kodi.clear_windowprops(
                        [
                            'CollectionID',
                            'SourceQueue',
                            'OperationID'
                        ],
                        prefix='AKL.UpdateCollection.'
                    )

                    logger.info(
                        'UPDATE_ROMCOLLECTION: All source scans completed. '
                        'Executing import rulesets for collection "{}".'.format(
                            update_collection_id
                        )
                    )

                    AppMediator.async_cmd(
                        'EXECUTE_ALL_RULESETS',
                        {
                            'romcollection_id': update_collection_id,
                            'import_operation_id': import_operation_id
                        }
                    )
                    return True

            setup_wizard_source_id = kodi.get_windowprop(
                'AKL.SetupWizard.ScannerSourceID'
            )

            if setup_wizard_source_id != source_id:
                AppMediator.async_cmd(
                    'SOURCE_MANAGE_ROMS',
                    {'source_id': source_id}
                )
                return True

            category_id = kodi.get_windowprop(
                'AKL.SetupWizard.CategoryID'
            )

            logger.info(
                f'SETUP_WIZARD: ROM scan completed for source '
                f'"{source.get_name()}" ({source_id}).'
            )

            logger.info(
                f'SETUP_WIZARD: Creating game collection in category '
                f'"{category_id}".'
            )

            uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
            with uow:
                category_repository = CategoryRepository(uow)
                romcollection_repository = ROMCollectionRepository(uow)

                parent_category = category_repository.find_category(
                    category_id
                )

                romcollection = ROMCollection()
                romcollection.set_name(source.get_name())
                romcollection.set_platform(source.get_platform())

                platform = platforms.get_AKL_platform(
                    source.get_platform()
                )
                romcollection.set_box_sizing(
                    platform.default_box_size
                )

                romcollection_repository.insert_romcollection(
                    romcollection,
                    parent_category
                )

                ruleset = RuleSet()
                ruleset.apply_source(source)

                romcollection_repository.add_ruleset_to_romcollection(
                    romcollection.get_id(),
                    ruleset
                )

                uow.commit()

            AppMediator.async_cmd(
                'RENDER_ROMCOLLECTION_VIEW',
                {'romcollection_id': romcollection.get_id()}
            )

            AppMediator.async_cmd(
                'RENDER_CATEGORY_VIEW',
                {'category_id': category_id}
            )

            logger.info(
                f'SETUP_WIZARD: Created game collection '
                f'"{romcollection.get_name()}" '
                f'({romcollection.get_id()}) from source "{source_id}".'
            )

            logger.info(
                f'SETUP_WIZARD: Created import ruleset for source '
                f'"{source_id}".'
            )

            kodi.clear_windowprops([
                'AKL.SetupWizard.ScannerSourceID',
                'AKL.SetupWizard.CategoryID'
            ])

            logger.info(
                'SETUP_WIZARD: Cleared scanner and category '
                'continuation markers.'
            )

            kodi.set_windowprop(
                'AKL.SetupWizard.CollectionID',
                romcollection.get_id()
            )

            logger.info(
                f'SETUP_WIZARD: Set collection continuation marker for '
                f'"{romcollection.get_id()}".'
            )

            AppMediator.async_cmd(
                'EXECUTE_ALL_RULESETS',
                {'romcollection_id': romcollection.get_id()}
            )

            return True

        except Exception:
            if bulk_state_present:
                if kodi.get_windowprop(
                    collection_scan_queue.PREFIX + 'BulkOperationID'
                ) == bulk_operation_id:
                    kodi.clear_windowprops(
                        list(collection_scan_queue.ALL_MARKERS),
                        prefix=collection_scan_queue.PREFIX
                    )

                logger.exception(
                    'BULK_SCAN_ROMS: Scanner storage or continuation failed.'
                )

                kodi.notify_warn(
                    'Bulk library update stopped. '
                    'Previously committed work has been preserved.'
                )
                return False

            raise


def cmd_remove_roms(args) -> bool:
    # TODO: backwards compatiblity
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    source_id: str = args['source_id'] if 'source_id' in args else None
    source_id = romcollection_id if not source_id else source_id

    rom_ids: list = args['rom_ids'] if 'rom_ids' in args else None

    if not isinstance(source_id, str) or not source_id.strip():
        logger.warning('cmd_remove_roms(): Missing or invalid source ID.')
        return False

    if (
        not isinstance(rom_ids, list)
        or not rom_ids
        or any(not isinstance(rom_id, str) or not rom_id.strip() for rom_id in rom_ids)
        or len(set(rom_ids)) != len(rom_ids)
    ):
        logger.warning('cmd_remove_roms(): Invalid ROM ID list.')
        return False

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        sources_repository = SourcesRepository(uow)
        romcollections_repository = ROMCollectionRepository(uow)
        rom_repository = ROMsRepository(uow)

        source = sources_repository.find(source_id)
        if source is None:
            logger.warning('cmd_remove_roms(): Source not found: %s', source_id)
            return False

        # Validate the entire batch before deleting any ROM records.
        for rom_id in rom_ids:
            row = uow.execute(
                'SELECT scanned_by_id FROM roms WHERE id = ?',
                rom_id
            ).fetchone()

            if row is None or row['scanned_by_id'] != source_id:
                logger.warning(
                    'cmd_remove_roms(): Rejected ROM %s for source %s.',
                    rom_id, source_id
                )
                return False

        romcollections = [
            *romcollections_repository.find_romcollections_by_source(source_id)
        ]

        for rom_id in rom_ids:
            rom_repository.delete_rom(rom_id)

        uow.commit()

    kodi.notify(kodi.translate(41010).format(source.get_name()))

    if source_id:
        AppMediator.async_cmd('RENDER_SOURCE_VIEW', {'source_id': source_id})
    for collection in romcollections:
        AppMediator.async_cmd('RENDER_ROMCOLLECTION_VIEW', {'romcollection_id': collection.get_id()})
    AppMediator.async_cmd('RENDER_VCATEGORY_VIEWS')
    for romcollection in romcollections:
        AppMediator.async_cmd('RENDER_ROMCOLLECTION_VIEW', {'romcollection_id': romcollection.get_id()})
    AppMediator.async_cmd('RENDER_UNASSIGNED_ROMS_VIEW')
    AppMediator.async_cmd('EDIT_SOURCE', {'source_id': source_id})
    return True


def _store_standard_rom_transaction(
    args,
    authorized_rom_ids,
    results,
    entity_type=None,
    entity_id=None,
):
    """Submit validated standard results to persistent storage."""

    from pathlib import Path

    from resources.lib.standard_scrape_storage import (
        store_standard_scrape_results,
    )

    scraper_id = args.get("akl_addon_id")

    if not isinstance(scraper_id, str) or not scraper_id.strip():
        raise ValueError("Invalid standard scraper ID.")

    settings = args.get("applied_settings")

    if not isinstance(settings, dict):
        raise ValueError("Invalid standard scraper settings.")

    pending_artwork = args.get("pending_artwork")

    if (
        pending_artwork is not None
        and not isinstance(pending_artwork, list)
    ):
        raise ValueError("Invalid pending standard artwork.")

    authorized = set(authorized_rom_ids)

    submitted = [result.get_id() for result in results]

    if not submitted:
        raise ValueError("No standard scraper results submitted.")

    if not all(
        isinstance(rom_id, str) and rom_id.strip()
        for rom_id in submitted
    ):
        raise ValueError("Invalid submitted ROM ID.")

    if len(submitted) != len(set(submitted)):
        raise ValueError("Duplicate submitted ROM ID.")

    if not set(submitted).issubset(authorized):
        raise ValueError("Unauthorized standard scraper result.")

    database_file = globals.g_PATHS.DATABASE_FILE_PATH

    database_path = Path(
        database_file.getPathTranslated()
    )

    if not database_path.is_absolute():
        raise ValueError(
            "Standard storage requires an absolute database path."
        )

    class StandardROMRepository(ROMsRepository):
        """Recheck entity membership inside the write transaction."""

        def __init__(self, uow):
            super().__init__(uow)
            self._standard_uow = uow
            self._standard_membership = None

        def find_rom(self, rom_id, *args, **kwargs):
            if entity_type is not None:
                if self._standard_membership is None:
                    if entity_type == constants.OBJ_SOURCE:
                        source_repository = SourcesRepository(
                            self._standard_uow
                        )

                        source = source_repository.find(entity_id)

                        if source is None:
                            raise ValueError(
                                "Standard scraper source no longer exists."
                            )

                        members = self.find_roms_by_source(source)

                    elif entity_type == constants.OBJ_ROMCOLLECTION:
                        collection_repository = ROMCollectionRepository(
                            self._standard_uow
                        )

                        collection = (
                            collection_repository.find_romcollection(
                                entity_id
                            )
                        )

                        if collection is None:
                            raise ValueError(
                                "Standard scraper collection no longer exists."
                            )

                        members = self.find_roms_by_romcollection(
                            collection
                        )

                    else:
                        raise ValueError("Invalid standard scraper entity.")

                    self._standard_membership = {
                        member.get_id()
                        for member in members
                    }

                    if not set(submitted).issubset(
                        self._standard_membership
                    ):
                        raise ValueError(
                            "Standard scraper entity membership changed."
                        )

                if rom_id not in self._standard_membership:
                    raise ValueError(
                        "ROM is outside the authorized entity."
                    )

            return super().find_rom(rom_id, *args, **kwargs)

    return store_standard_scrape_results(
        scraper_id,
        submitted,
        settings,
        results,
        lambda: UnitOfWork(database_file),
        StandardROMRepository,
        database_path,
        database_path.parent,
        pending_artwork=pending_artwork,
    )


def _refresh_standard_scrape_views(outcome):
    """Rendering failures must not invalidate committed storage."""

    try:
        changed_rom_ids = outcome.get("changed_rom_ids", [])

        if changed_rom_ids:
            AppMediator.async_cmd(
                "RENDER_BULK_ROM_VIEWS",
                {"rom_ids": changed_rom_ids},
            )

        logger.info(
            "STANDARD_STORAGE: Completed stored=%s changed=%s",
            outcome.get("stored_count"),
            outcome.get("changed_count"),
        )

    except Exception:
        logger.exception(
            "STANDARD_STORAGE: Results committed, "
            "but view regeneration dispatch failed."
        )


def cmd_store_scraped_roms(args) -> bool:
    """Store collection or source scrape results transactionally."""

    try:
        if not isinstance(args, dict):
            raise ValueError("Invalid standard scraper request.")

        entity_type = args.get("entity_type")
        entity_id = args.get("entity_id")
        scraped_roms = args.get("roms")

        if entity_type not in (
            constants.OBJ_SOURCE,
            constants.OBJ_ROMCOLLECTION,
        ):
            raise ValueError("Invalid standard scraper entity type.")

        if not isinstance(entity_id, str) or not entity_id.strip():
            raise ValueError("Invalid standard scraper entity ID.")

        if (
            not isinstance(scraped_roms, list)
            or not scraped_roms
            or not all(
                isinstance(item, dict)
                for item in scraped_roms
            )
        ):
            raise ValueError("Invalid standard scraper result list.")

        results = [
            ROMObj(rom_data)
            for rom_data in scraped_roms
        ]

        uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

        with uow:
            rom_repository = ROMsRepository(uow)

            if entity_type == constants.OBJ_SOURCE:
                source_repository = SourcesRepository(uow)

                source = source_repository.find(entity_id)

                if source is None:
                    raise ValueError("Scraper source not found.")

                existing_roms = (
                    rom_repository.find_roms_by_source(source)
                )

                entity_name = source.get_name()

            else:
                collection_repository = ROMCollectionRepository(uow)

                collection = (
                    collection_repository.find_romcollection(
                        entity_id
                    )
                )

                if collection is None:
                    raise ValueError("Scraper collection not found.")

                existing_roms = (
                    rom_repository.find_roms_by_romcollection(
                        collection
                    )
                )

                entity_name = collection.get_name()

            authorized_rom_ids = [
                rom.get_id()
                for rom in existing_roms
            ]

        outcome = _store_standard_rom_transaction(
            args,
            authorized_rom_ids,
            results,
            entity_type=entity_type,
            entity_id=entity_id,
        )

    except Exception:
        logger.exception(
            "STANDARD_STORAGE: Collection or source storage failed."
        )
        return False

    # Storage has committed. Completion actions are independent.

    _refresh_standard_scrape_views(outcome)

    try:
        kodi.notify(kodi.translate(41008).format(entity_name))

    except Exception:
        logger.exception(
            "STANDARD_STORAGE: Completion notification failed."
        )

    try:
        if entity_type == constants.OBJ_ROMCOLLECTION:
            setup_wizard_collection_id = kodi.get_windowprop(
                'AKL.SetupWizard.GameScrapeCollectionID'
            )

            if setup_wizard_collection_id == entity_id:
                kodi.clear_windowprops([
                    'AKL.SetupWizard.GameScrapeCollectionID'
                ])

                logger.info(
                    f'SETUP_WIZARD: Game scrape completed for collection '
                    f'"{entity_id}".'
                )

                logger.info(
                    f'SETUP_WIZARD: Cleared game scrape continuation marker '
                    f'for collection "{entity_id}".'
                )

                scrape_queue_json = kodi.get_windowprop(
                    'AKL.SetupWizard.ScrapeQueue'
                )

                try:
                    scrape_queue = (
                        json.loads(scrape_queue_json)
                        if scrape_queue_json
                        else []
                    )
                except (TypeError, ValueError):
                    logger.warning(
                        'SETUP_WIZARD: Invalid scrape queue found '
                        'after game scrape.'
                    )
                    scrape_queue = []

                if entity_id in scrape_queue:
                    scrape_queue.remove(entity_id)

                kodi.set_windowprop(
                    'AKL.SetupWizard.ScrapeQueue',
                    json.dumps(scrape_queue)
                )

                logger.info(
                    f'SETUP_WIZARD: Removed completed collection '
                    f'"{entity_id}" from scrape queue. '
                    f'{len(scrape_queue)} collection(s) remain.'
                )

                if scrape_queue:
                    logger.info(
                        'SETUP_WIZARD: Continuing to next queued collection.'
                    )

                    AppMediator.async_cmd(
                        'PROCESS_SCRAPE_QUEUE',
                        {}
                    )
                else:
                    kodi.clear_windowprops([
                        'AKL.SetupWizard.ScrapeQueue',
                        'AKL.SetupWizard.PreparedScrapes',
                        'AKL.SetupWizard.PrepareIndex',
                        'AKL.SetupWizard.SystemScrapeSettings',
                        'AKL.SetupWizard.GameScrapeSettings',
                        'AKL.SetupWizard.ReuseScrapeSettings',
                        'AKL.SetupWizard.SystemScrapeCollectionID',
                        'AKL.SetupWizard.GameScrapeCollectionID'
                    ])

                    logger.info(
                        'SETUP_WIZARD: All queued scraping is complete.'
                    )

                    kodi.dialog_OK(
                        kodi.translate(44126),
                        kodi.translate(44117)
                    )

                    AppMediator.sync_cmd(
                        'SHOW_AKL_SETUP_COMPLETE',
                        {}
                    )

        if entity_type == constants.OBJ_SOURCE:
            kodi.dialog_OK(
                kodi.translate(44127).format(
                    entity_name
                ),
                kodi.translate(44128)
            )

    except Exception:
        logger.exception(
            "STANDARD_STORAGE: Results committed, "
            "but completion actions failed."
        )

    return True


def cmd_store_scraped_system(args) -> bool:
    """Accept results only from an authorized system operation."""

    from ..system_scrape_sessions import (
        SystemScrapeSessionError,
        system_scrape_sessions,
    )

    from pathlib import Path

    from ..bulk_scrape_sessions import (
        bulk_scrape_sessions,
    )

    from ..system_scrape_storage import (
        SystemStorageRecoveryRequired,
        store_system_transaction,
    )

    if not isinstance(args, dict):
        logger.error(
            'SYSTEM_SCRAPE: Invalid result payload.'
        )
        return False

    operation_id = args.get('system_operation_id')
    collection_id = args.get('romcollection_id')
    scraper_id = args.get('akl_addon_id')

    if not all(
        isinstance(value, str) and value.strip()
        for value in (
            operation_id,
            collection_id,
            scraper_id,
        )
    ):
        logger.error(
            'SYSTEM_SCRAPE: Missing operation or result identity.'
        )
        return False

    try:
        session = system_scrape_sessions.begin_storage(
            operation_id,
            collection_id,
            scraper_id,
        )

    except SystemScrapeSessionError as exc:
        logger.warning(
            'SYSTEM_SCRAPE: Unauthorized submission rejected: %s',
            exc
        )
        return False

    logger.info(
        'SYSTEM_SCRAPE: Authorized storage operation=%s '
        'collection=%s provider=%s.',
        operation_id,
        collection_id,
        scraper_id
    )

    # The provider cannot expand the approved scrape settings.
    if args.get('applied_settings') != session['approved_settings']:
        logger.warning(
            'SYSTEM_SCRAPE: Provider settings differ from '
            'approved settings. Using trusted settings.'
        )

    readiness = bulk_scrape_sessions.get_readiness()

    if readiness.get('ready') is not True:
        logger.warning(
            'SYSTEM_SCRAPE: Result storage blocked: %s',
            readiness.get('message')
            or 'System storage is unavailable.',
        )

        system_scrape_sessions.mark_failed(operation_id)
        _process_deferred_system_outcome(operation_id)
        return False

    try:
        database_file = globals.g_PATHS.DATABASE_FILE_PATH

        database_path = str(
            Path(
                database_file.getPathTranslated()
            ).resolve()
        )

        journal_directory = str(
            Path(database_path).resolve().parent
        )

        result = store_system_transaction(
            args=args,
            session=session,
            database_path=database_path,
            journal_directory=journal_directory,
            unit_of_work_factory=lambda: UnitOfWork(
                database_file
            ),
            storage_callback=_store_authorized_system,
        )

    except SystemStorageRecoveryRequired as exc:
        # Do not release the session or advance the queue.
        # Persistent recovery evidence must remain untouched.
        logger.exception(
            'SYSTEM_SCRAPE: Recovery required for '
            'operation=%s collection=%s.',
            operation_id,
            collection_id,
        )

        bulk_scrape_sessions.set_readiness(
            False,
            'System scrape transaction requires recovery.'
        )

        system_scrape_sessions.require_recovery(
            operation_id
        )
        _process_deferred_system_outcome(operation_id)

        return False

    except Exception:
        # The coordinator reports ordinary failures only
        # after its rollback path has completed.
        logger.exception(
            'SYSTEM_SCRAPE: Storage failed for '
            'operation=%s collection=%s.',
            operation_id,
            collection_id,
        )

        system_scrape_sessions.mark_failed(
            operation_id
        )
        _process_deferred_system_outcome(operation_id)

        return False

    # Storage has committed and recovery finalization
    # has completed. Continuation failures must never
    # be reported as a rolled-back database transaction.

    logger.info(
        'SYSTEM_SCRAPE: Confirmed storage operation=%s '
        'collection=%s metadata=%d artwork=%d '
        'published=%d verified=%d.',
        operation_id,
        collection_id,
        result['metadata_changed'],
        result['artwork_changed'],
        result['artwork_published'],
        result['artwork_verified'],
    )

    try:
        _complete_system_scrape(
            result['romcollection_id'],
            result['category_id'],
        )

    except Exception:
        logger.exception(
            'SYSTEM_SCRAPE: Storage committed, but '
            'post-commit continuation failed.'
        )

    try:
        system_scrape_sessions.mark_completed(
            operation_id
        )

    except Exception:
        logger.exception(
            'SYSTEM_SCRAPE: Committed storage could not '
            'release its system session.'
        )

        bulk_scrape_sessions.set_readiness(
            False,
            'Committed system session requires attention.'
        )

        return True


    _process_deferred_system_outcome(operation_id)

    return True


def _store_authorized_system(
    args,
    session,
    uow,
    publish_authorized_artwork,
):
    romcollection_id: str = (
        args['romcollection_id']
        if 'romcollection_id' in args
        else None
    )
    system_data: dict = (
        args['system']
        if 'system' in args
        else None
    )

    if not romcollection_id or system_data is None:
        logger.error(
            'SYSTEM_SCRAPE: Missing ROM collection ID or system data.'
        )
        return False

    logger.info(
        f'SYSTEM_SCRAPE: Storing scraped system data for '
        f'collection "{romcollection_id}".'
    )

    applied_settings = session['approved_settings']

    if not isinstance(applied_settings, dict):
        logger.error(
            'SYSTEM_SCRAPE: Missing or invalid applied settings.'
        )
        return False

    selected_metadata = applied_settings.get(
        'metadata_IDs_to_scrape'
    )
    selected_artwork = applied_settings.get(
        'asset_IDs_to_scrape'
    )
    overwrite_metadata = applied_settings.get(
        'overwrite_existing_meta'
    )
    overwrite_artwork = applied_settings.get(
        'overwrite_existing_assets'
    )

    if (
        not isinstance(selected_metadata, list)
        or not all(isinstance(item, str) for item in selected_metadata)
        or not isinstance(selected_artwork, list)
        or not all(isinstance(item, str) for item in selected_artwork)
        or type(overwrite_metadata) is not bool
        or type(overwrite_artwork) is not bool
    ):
        logger.error(
            'SYSTEM_SCRAPE: Invalid field selection or overwrite settings.'
        )
        return False

    remote_policies = (
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        constants.SCRAPE_POLICY_SCRAPE_ONLY,
    )

    metadata_enabled = (
        applied_settings.get('scrape_metadata_policy')
        in remote_policies
    )
    artwork_enabled = (
        applied_settings.get('scrape_assets_policy')
        in remote_policies
    )

    if (
        not isinstance(system_data, dict)
        or not isinstance(system_data.get('assets', {}), dict)
    ):
        logger.error(
            'SYSTEM_SCRAPE: Invalid system result.'
        )
        return False

    system_data = dict(system_data)
    system_data.setdefault('assets', {})

    system_obj = MetaDataObj(system_data)

    def has_value(value):
        if value is None:
            return False
        if isinstance(value, str):
            return bool(value.strip())
        return bool(value)


    from ..system_artwork_storage import (
        authorize_system_artwork_batch,
    )

    import os
    from pathlib import Path
    from ..bulk_artwork_ownership import (
        ArtworkOwnershipError,
        require_exclusive_collection_artwork_owner,
    )

    # The recovery coordinator owns the connection and
    # transaction lifecycle. Storage must never commit it.
    if uow.conn is None or not uow.conn.in_transaction:
        raise RuntimeError(
            "Active system storage transaction required."
        )


    romcollection_repository = ROMCollectionRepository(uow)
    romcollection = romcollection_repository.find_romcollection(
        romcollection_id
    )

    if romcollection is None:
        logger.error(
            f'SYSTEM_SCRAPE: ROM collection '
            f'"{romcollection_id}" was not found.'
        )
        return False

    # Authorize staged artwork while the database
    # write reservation is held and before any mutation.
    try:
        authorized_artwork = authorize_system_artwork_batch(
            uow.conn,
            system_data,
            session,
            romcollection,
        )

    except (ArtworkOwnershipError, ValueError, OSError) as exc:
        logger.warning(
            'SYSTEM_SCRAPE: Artwork batch rejected: %s',
            exc
        )
        return False

    logger.info(
        'SYSTEM_SCRAPE: Artwork batch authorized: '
        'collection=%s staged=%d.',
        romcollection_id,
        len(authorized_artwork)
    )

    if authorized_artwork and not artwork_enabled:
        raise ArtworkOwnershipError(
            "Artwork publication is disabled by approved settings."
        )

    supported_assets = set(
        romcollection.get_asset_ids_list()
    )

    if any(
        item["asset_id"] not in supported_assets
        for item in authorized_artwork
    ):
        raise ArtworkOwnershipError(
            "Authorized artwork type is not supported by collection."
        )

    # The callback prepares backups, persists recovery evidence
    # and publishes artwork under the coordinator's transaction.
    # It is also invoked for metadata-only operations.
    published_count = publish_authorized_artwork(
        authorized_artwork
    )

    if (
        type(published_count) is not int
        or published_count != len(authorized_artwork)
    ):
        raise RuntimeError(
            "Incomplete system artwork publication."
        )

    # Do not replace the user-selected collection/display name.

    metadata_fields = (
        (
            constants.META_YEAR_ID,
            system_obj.get_releaseyear,
            romcollection.get_releaseyear,
            romcollection.set_releaseyear,
        ),
        (
            constants.META_DEVELOPER_ID,
            system_obj.get_developer,
            romcollection.get_developer,
            romcollection.set_developer,
        ),
        (
            constants.META_PLOT_ID,
            system_obj.get_plot,
            romcollection.get_plot,
            romcollection.set_plot,
        ),
    )

    metadata_changed = 0
    artwork_changed = 0
    published_asset_ids = {
        item["asset_id"]
        for item in authorized_artwork
    }
    associated_asset_ids = set()
    artwork_conflicts = 0

    if metadata_enabled:
        for field_id, incoming, current, setter in metadata_fields:
            if field_id not in selected_metadata:
                continue

            value = incoming()
            existing = current()

            if not has_value(value):
                continue

            if not overwrite_metadata and has_value(existing):
                continue

            if value == existing:
                continue

            setter(value)
            metadata_changed += 1

    if artwork_enabled:
        for asset_id in romcollection.get_asset_ids_list():
            if asset_id not in selected_artwork:
                continue

            new_asset = system_obj.get_asset(asset_id)

            if (
                not isinstance(new_asset, str)
                or not new_asset.strip()
            ):
                continue

            existing_asset = romcollection.get_asset(asset_id)

            existing_path = (
                existing_asset.get_path()
                if existing_asset is not None
                else None
            )

            if (
                not overwrite_artwork
                and has_value(existing_path)
            ):
                continue

            try:
                translate = lambda value: (
                    io.FileName(value).getPathTranslated()
                )

                # Protect existing asset records, including
                # records whose artwork is a remote URL.
                rows = uow.conn.execute(
                    """
                    SELECT a.id
                    FROM assets AS a
                    JOIN romcollection_assets AS ca
                        ON ca.asset_id = a.id
                    WHERE ca.romcollection_id = ?
                      AND a.asset_type = ?
                      AND (
                          (
                              SELECT COUNT(*)
                              FROM romcollection_assets
                              WHERE asset_id = a.id
                          ) != 1
                          OR EXISTS (
                              SELECT 1 FROM rom_assets
                              WHERE asset_id = a.id
                          )
                          OR EXISTS (
                              SELECT 1 FROM category_assets
                              WHERE asset_id = a.id
                          )
                      )
                    """,
                    (romcollection_id, asset_id)
                ).fetchall()

                if rows:
                    raise ArtworkOwnershipError(
                        "Existing asset record is shared."
                    )

                for candidate in (existing_path, new_asset):
                    if not candidate:
                        continue

                    local_path = translate(str(candidate))

                    if "://" in local_path:
                        continue

                    if not os.path.isabs(local_path):
                        raise ArtworkOwnershipError(
                            "Relative artwork path."
                        )

                    require_exclusive_collection_artwork_owner(
                        uow.conn,
                        local_path,
                        romcollection_id,
                        asset_id,
                        translate=translate,
                    )

                new_local_path = translate(new_asset)

                if "://" not in new_local_path:
                    destination = Path(new_local_path)

                    if (
                        destination.is_symlink()
                        or not destination.is_file()
                        or destination.stat().st_nlink != 1
                    ):
                        raise ArtworkOwnershipError(
                            "Unsafe or missing artwork file."
                        )

            except (
                ArtworkOwnershipError,
                OSError,
                ValueError
            ) as exc:
                artwork_conflicts += 1

                logger.warning(
                    'SYSTEM_SCRAPE: Storage rejected asset "%s": %s',
                    asset_id,
                    exc
                )

                raise ArtworkOwnershipError(
                    f"Authorized system artwork could not be stored: "
                    f"{asset_id}"
                ) from exc

            if new_asset == existing_path:
                if asset_id in published_asset_ids:
                    associated_asset_ids.add(asset_id)
                continue

            if asset_id == constants.ASSET_TRAILER_ID:
                romcollection.set_trailer(new_asset)
            else:
                asset_info = g_assetFactory.get_asset_info(
                    asset_id
                )
                asset_path = io.FileName(new_asset)
                romcollection.set_asset(
                    asset_info,
                    asset_path
                )

            artwork_changed += 1

            if asset_id in published_asset_ids:
                associated_asset_ids.add(asset_id)

    logger.info(
        'SYSTEM_SCRAPE: Accepted metadata changes=%d '
        'artwork association changes=%d.',
        metadata_changed,
        artwork_changed
    )

    logger.info(
        'SYSTEM_SCRAPE: Storage ownership conflicts=%d.',
        artwork_conflicts
    )

    if associated_asset_ids != published_asset_ids:
        raise ArtworkOwnershipError(
            "Not all published system artwork was associated "
            "with the selected collection."
        )

    romcollection_repository.update_romcollection(
        romcollection
    )

    # Verify actual persisted artwork associations before
    # the coordinator writes its transaction receipt.
    if not uow.conn.in_transaction:
        raise RuntimeError(
            "System storage transaction ended unexpectedly."
        )

    from ..bulk_artwork_ownership import (
        artwork_paths_match,
    )
    from ..bulk_artwork_files import (
        artwork_digest,
    )

    translate = lambda value: (
        io.FileName(value).getPathTranslated()
    )

    verified_artwork_count = 0

    for item in authorized_artwork:
        asset_id = item["asset_id"]
        final_path = item["final_path"]

        rows = uow.conn.execute(
            '''
            SELECT a.id, a.filepath
            FROM assets AS a
            JOIN romcollection_assets AS ca
                ON ca.asset_id = a.id
            WHERE ca.romcollection_id = ?
              AND a.asset_type = ?
            ''',
            (romcollection_id, asset_id)
        ).fetchall()

        if len(rows) != 1:
            raise ArtworkOwnershipError(
                f"Unexpected stored artwork association count: "
                f"{asset_id}"
            )

        stored_asset_id = rows[0]["id"]
        stored_path = rows[0]["filepath"]

        if not artwork_paths_match(
            stored_path,
            final_path,
            translate=translate,
        ):
            raise ArtworkOwnershipError(
                f"Stored artwork path does not match "
                f"published destination: {asset_id}"
            )

        owner_id = require_exclusive_collection_artwork_owner(
            uow.conn,
            final_path,
            romcollection_id,
            asset_id,
            translate=translate,
        )

        if owner_id != stored_asset_id:
            raise ArtworkOwnershipError(
                f"Stored artwork ownership verification failed: "
                f"{asset_id}"
            )

        destination = Path(final_path)

        if (
            destination.is_symlink()
            or not destination.is_file()
            or destination.stat().st_nlink != 1
        ):
            raise ArtworkOwnershipError(
                f"Published artwork is missing or unsafe: "
                f"{asset_id}"
            )

        # Ensure the published file remains readable.
        artwork_digest(destination)

        verified_artwork_count += 1

    if verified_artwork_count != published_count:
        raise ArtworkOwnershipError(
            "Persisted artwork verification count mismatch."
        )

    logger.info(
        'SYSTEM_SCRAPE: Verified persisted artwork associations=%d.',
        verified_artwork_count
    )

    logger.info(
        'SYSTEM_SCRAPE: Physical artwork replacements=%d.',
        published_count
    )

    return {
        'romcollection_id': romcollection_id,
        'category_id': romcollection.get_parent_id(),
        'metadata_changed': metadata_changed,
        'artwork_changed': artwork_changed,
        'artwork_published': published_count,
        'artwork_verified': verified_artwork_count,
    }


def _complete_system_scrape(romcollection_id, category_id):
    """Refresh views after confirmed storage."""

    AppMediator.async_cmd(
        'RENDER_ROMCOLLECTION_VIEW',
        {'romcollection_id': romcollection_id}
    )

    AppMediator.async_cmd(
        'RENDER_CATEGORY_VIEW',
        {'category_id': category_id}
    )

    logger.info(
        f'SYSTEM_SCRAPE: Stored scraped system data for '
        f'collection "{romcollection_id}".'
    )

    return True


def _continue_system_scrape(
    romcollection_id,
    operation_id,
    scraper_id,
):
    """Continue only after verified provider completion."""

    setup_wizard_collection_id = kodi.get_windowprop(
        'AKL.SetupWizard.SystemScrapeCollectionID'
    )

    if (
        setup_wizard_collection_id == romcollection_id
        and kodi.get_windowprop(
            "AKL.SetupWizard.SystemScrapeOperationID"
        ) == operation_id
    ):
        kodi.clear_windowprops([
            'AKL.SetupWizard.SystemScrapeCollectionID',
            'AKL.SetupWizard.SystemScrapeOperationID'
        ])

        logger.info(
            f'SETUP_WIZARD: Cleared system scrape continuation marker '
            f'for collection "{romcollection_id}".'
        )

        kodi.set_windowprop(
            'AKL.SetupWizard.GameScrapeCollectionID',
            romcollection_id
        )

        logger.info(
            f'SETUP_WIZARD: Set game scrape continuation marker '
            f'for collection "{romcollection_id}".'
        )

        logger.info(
            f'SETUP_WIZARD: System scrape completed. Continuing to '
            f'game scrape for collection "{romcollection_id}".'
        )

        AppMediator.async_cmd(
            'SCRAPE_PREPARED_WIZARD_GAMES',
            {'romcollection_id': romcollection_id}
        )

    prefix = "AKL.BulkSystemScrape."

    queue_id = kodi.get_windowprop(
        prefix + "QueueID"
    )

    if (
        queue_id
        and kodi.get_windowprop(
            prefix + "CurrentCollectionID"
        ) == romcollection_id
        and kodi.get_windowprop(
            prefix + "CurrentOperationID"
        ) == operation_id
        and kodi.get_windowprop(
            prefix + "ScraperID"
        ) == scraper_id
    ):

        logger.info(
            "BULK_SYSTEM_SCRAPE: Verified completion "
            "queue=%s operation=%s collection=%s.",
            queue_id,
            operation_id,
            romcollection_id,
        )

        kodi.clear_windowprops(
            [
                "CurrentCollectionID",
                "CurrentOperationID",
            ],
            prefix=prefix,
        )

        AppMediator.async_cmd(
            "PROCESS_BULK_SYSTEM_SCRAPE_QUEUE",
            {"queue_id": queue_id},
        )

    return True


def _stop_system_scrape_continuation(
    collection_id,
    scraper_id,
    reason,
    operation_id,
):
    """Stop matching continuation without modifying stored data."""

    bulk_collection_id = kodi.get_windowprop(
        "AKL.BulkSystemScrape.CurrentCollectionID"
    )

    bulk_scraper_id = kodi.get_windowprop(
        "AKL.BulkSystemScrape.ScraperID"
    )

    if (
        bulk_collection_id == collection_id
        and bulk_scraper_id == scraper_id
        and kodi.get_windowprop(
            "AKL.BulkSystemScrape.QueueID"
        )
        and kodi.get_windowprop(
            "AKL.BulkSystemScrape.CurrentOperationID"
        ) == operation_id
    ):

        kodi.clear_windowprops(
            [
                "QueueID",
                "Queue",
                "ScraperID",
                "ScraperSettings",
                "CurrentCollectionID",
                "CurrentOperationID",
            ],
            prefix="AKL.BulkSystemScrape.",
        )

        logger.warning(
            "BULK_SYSTEM_SCRAPE: Queue stopped for "
            "collection=%s reason=%s.",
            collection_id,
            reason,
        )

    wizard_collection_id = kodi.get_windowprop(
        "AKL.SetupWizard.SystemScrapeCollectionID"
    )

    if (
        wizard_collection_id == collection_id
        and kodi.get_windowprop(
            "AKL.SetupWizard.SystemScrapeOperationID"
        ) == operation_id
    ):

        kodi.clear_windowprops([
            "AKL.SetupWizard.SystemScrapeCollectionID",
            "AKL.SetupWizard.SystemScrapeOperationID"
        ])

        logger.warning(
            "SETUP_WIZARD: System scrape continuation "
            "stopped for collection=%s reason=%s.",
            collection_id,
            reason,
        )


@AppMediator.register("SYSTEM_SCRAPE_PROVIDER_OUTCOME")
def cmd_system_scrape_provider_outcome(args):

    from ..system_scrape_sessions import system_queue_lock

    with system_queue_lock:

        return _handle_system_scrape_provider_outcome(args)


def _handle_system_scrape_provider_outcome(args):
    """Resolve provider completion using trusted session state."""

    from resources.lib.system_scrape_sessions import (
        system_scrape_sessions,
        SystemScrapeSessionError,
    )

    if not isinstance(args, dict):

        logger.warning(
            "SYSTEM_OUTCOME: Invalid notification payload."
        )

        return False

    operation_id = args.get("operation_id")
    collection_id = args.get("collection_id")
    scraper_id = args.get("scraper_id")
    reported = args.get("outcome")

    if (
        not all(
            isinstance(value, str) and value.strip()
            for value in (
                operation_id,
                collection_id,
                scraper_id,
            )
        )
        or reported not in (
            "submitted",
            "cancelled",
            "failed",
            "submission_unconfirmed",
        )
    ):

        logger.warning(
            "SYSTEM_OUTCOME: Invalid notification identity or outcome."
        )

        return False

    try:

        result = system_scrape_sessions.accept_provider_outcome(
            operation_id,
            collection_id,
            scraper_id,
            reported,
        )

    except SystemScrapeSessionError as exc:

        logger.warning(
            "SYSTEM_OUTCOME: Notification rejected: %s",
            exc,
        )

        return False

    action = result["action"]
    state = result["state"]
    session = result["session"]

    logger.info(
        "SYSTEM_OUTCOME: operation=%s reported=%s "
        "state=%s action=%s.",
        operation_id,
        reported,
        state,
        action,
    )

    if action == "preserve":

        if state == "recovery_required":

            _stop_system_scrape_continuation(session['collection_id'], session['scraper_id'], 'recovery_required', operation_id)

        return True

    if action == "continue":

        try:

            _continue_system_scrape(session['collection_id'], operation_id, scraper_id)

        except Exception:

            logger.exception(
                "SYSTEM_OUTCOME: Confirmed storage preserved, "
                "but continuation failed."
            )

            _stop_system_scrape_continuation(session['collection_id'], session['scraper_id'], 'continuation_failed', operation_id)

        return True

    if action == "stop":

        _stop_system_scrape_continuation(session['collection_id'], session['scraper_id'], state, operation_id)

        if state == "cancelled":

            logger.info(
                "SYSTEM_OUTCOME: System scrape cancelled."
            )

            kodi.notify(
                "System scraping cancelled."
            )

        else:

            logger.warning(
                "SYSTEM_OUTCOME: System scrape ended "
                "without verified storage."
            )

            kodi.notify_warn(
                "System scraping stopped. Storage was not confirmed."
            )

        return True

    logger.error(
        "SYSTEM_OUTCOME: Unexpected session action: %s",
        action,
    )

    return False


def _process_deferred_system_outcome(operation_id):
    """Replay an early provider notification after storage resolves."""

    from resources.lib.system_scrape_sessions import (
        system_scrape_sessions,
        SystemScrapeSessionError,
    )

    try:

        pending = (
            system_scrape_sessions.get_pending_provider_outcome(
                operation_id
            )
        )

    except SystemScrapeSessionError:

        # A concurrent outcome may already have released
        # this operation. Never act on a replacement session.
        return False

    if pending is None:
        return False

    logger.info(
        "SYSTEM_OUTCOME: Processing deferred notification "
        "for operation=%s.",
        operation_id,
    )

    try:

        return cmd_system_scrape_provider_outcome(
            pending
        )

    except Exception:

        logger.exception(
            "SYSTEM_OUTCOME: Deferred notification processing failed."
        )

        return False


@AppMediator.register("ABANDON_SYSTEM_SCRAPE")
def cmd_abandon_system_scrape(args):

    import xbmcgui

    from ..system_scrape_sessions import (
        SystemScrapeSessionError,
        system_scrape_sessions,
        system_queue_lock,
    )

    from ..bulk_scrape_sessions import (
        bulk_scrape_sessions,
    )

    if not isinstance(args, dict):
        return False

    with system_queue_lock:

        readiness = bulk_scrape_sessions.get_readiness()

        if readiness.get("ready") is not True:

            kodi.notify_warn(
                "System scrape recovery is unavailable "
                "while storage recovery is required."
            )

            return False

        active = system_scrape_sessions.snapshot()

        if active is None:

            kodi.notify_warn(
                "No active system scrape to abandon."
            )

            return False

        if active["state"] not in (
            "running",
            "completed",
            "failed",
        ):

            kodi.notify_warn(
                "Active storage or unresolved recovery "
                "cannot be interrupted."
            )

            return False

        operation_id = active["operation_id"]

        requested_id = args.get("operation_id")

        if (
            requested_id is not None
            and requested_id != operation_id
        ):

            return False

    confirmed = xbmcgui.Dialog().yesno(
        "Abandon system scrape",
        (
            "Only continue if the scraper has stopped "
            "or is no longer responding.\n\n"
            "Previously saved results will be preserved. "
            "Remaining queued system scrapes will stop. "
            "Any late results will be rejected."
        ),
    )

    if not confirmed:
        return False

    with system_queue_lock:

        readiness = bulk_scrape_sessions.get_readiness()

        if readiness.get("ready") is not True:
            return False

        current = system_scrape_sessions.snapshot()

        if (
            current is None
            or current["operation_id"] != operation_id
            or current["state"] not in (
                "running",
                "completed",
                "failed",
            )
        ):

            logger.warning(
                "SYSTEM_SCRAPE: Abandonment rejected because "
                "the operation changed during confirmation."
            )

            return False

        try:

            abandoned = system_scrape_sessions.abandon(
                operation_id
            )

        except SystemScrapeSessionError:

            logger.exception(
                "SYSTEM_SCRAPE: Abandonment rejected."
            )

            return False

        _stop_system_scrape_continuation(
            abandoned["collection_id"],
            abandoned["scraper_id"],
            "abandoned",
            operation_id,
        )

        logger.info(
            "SYSTEM_SCRAPE: Operation explicitly abandoned "
            "operation=%s collection=%s previous_state=%s.",
            operation_id,
            abandoned["collection_id"],
            abandoned["state"],
        )

        kodi.notify(
            "System scrape abandoned. Saved results preserved."
        )

        return True




def cmd_store_scraped_single_rom(args) -> bool:
    """Store a single ROM scrape result transactionally."""

    try:
        if not isinstance(args, dict):
            raise ValueError("Invalid standard scraper request.")

        rom_id = args.get("rom_id")
        scraped_rom_data = args.get("rom")

        if not isinstance(rom_id, str) or not rom_id.strip():
            raise ValueError("Invalid standard scraper ROM ID.")

        if not isinstance(scraped_rom_data, dict):
            raise ValueError("Invalid standard scraper ROM result.")

        scraped_rom = ROMObj(scraped_rom_data)

        if scraped_rom.get_id() != rom_id:
            raise ValueError("Standard scraper ROM ID mismatch.")

        uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

        with uow:
            rom_repository = ROMsRepository(uow)

            rom = rom_repository.find_rom(rom_id)

            if rom is None:
                raise ValueError("Standard scraper ROM not found.")

            authorized_rom_ids = [rom.get_id()]
            rom_name = rom.get_name()

        outcome = _store_standard_rom_transaction(
            args,
            authorized_rom_ids,
            [scraped_rom],
        )

    except Exception:
        logger.exception(
            "STANDARD_STORAGE: Single ROM storage failed."
        )
        return False

    # Storage has committed. Completion actions are independent.

    _refresh_standard_scrape_views(outcome)

    try:
        kodi.notify(kodi.translate(41009).format(rom_name))

    except Exception:
        logger.exception(
            "STANDARD_STORAGE: Completion notification failed."
        )

    return True


def cmd_store_bulk_scraped_roms(args) -> bool:
    """Store authorized bulk results using persistent recovery."""

    from pathlib import Path

    from resources.lib.bulk_scrape_sessions import (
        bulk_scrape_sessions,
    )
    from resources.lib.bulk_scrape_storage import (
        store_bulk_scrape_results_persistent,
    )

    if not isinstance(args, dict):
        return False

    session_id = args.get("session_id")
    scraper_id = args.get("scraper_id")
    roms = args.get("roms")
    pending_artwork = args.get("pending_artwork")

    if (
        not isinstance(session_id, str)
        or not session_id.strip()
        or not isinstance(scraper_id, str)
        or not scraper_id.strip()
        or not isinstance(roms, list)
        or not all(isinstance(rom, dict) for rom in roms)
        or (
            pending_artwork is not None
            and not isinstance(pending_artwork, list)
        )
    ):
        logger.warning(
            "BULK_STORAGE: Invalid result payload."
        )
        return False

    try:
        if not bulk_scrape_sessions.get_readiness()["ready"]:
            logger.warning(
                "BULK_STORAGE: Storage is not ready."
            )
            return False

        # Validate the running session before converting results.
        selected_rom_ids = tuple(
            bulk_scrape_sessions.get_rom_ids(session_id)
        )

        results = [ROMObj(rom_data) for rom_data in roms]

        database_file = globals.g_PATHS.DATABASE_FILE_PATH
        database_path = Path(
            database_file.getPathTranslated()
        )

        if not database_path.is_absolute():
            raise ValueError(
                "Bulk storage requires an absolute database path."
            )

        # The coordinator obtains approved settings directly
        # from the session. Callback settings are never trusted.
        outcome = store_bulk_scrape_results_persistent(
            bulk_scrape_sessions,
            session_id,
            scraper_id,
            results,
            lambda: UnitOfWork(database_file),
            ROMsRepository,
            database_path,
            database_path.parent,
            pending_artwork=pending_artwork,
        )

    except Exception:
        logger.exception(
            "BULK_STORAGE: Result storage rejected or failed."
        )
        return False

    logger.info(
        "BULK_STORAGE: Completed session=%s stored=%s changed=%s",
        session_id,
        outcome.get("stored_count"),
        outcome.get("changed_count"),
    )

    # Storage has already committed successfully.
    # Rendering must not change the storage result.
    try:
        changed_rom_ids = outcome.get("changed_rom_ids", [])

        if changed_rom_ids:
            logger.info(
                "BULK_STORAGE: Requesting view regeneration for %s changed ROMs.",
                len(changed_rom_ids),
            )

            AppMediator.async_cmd(
                "RENDER_BULK_ROM_VIEWS",
                {"rom_ids": changed_rom_ids},
            )
        else:
            logger.debug(
                "BULK_STORAGE: No changed ROMs; skipping view regeneration."
            )

    except Exception:
        logger.exception(
            "BULK_STORAGE: Results committed, but view regeneration dispatch failed."
        )

    # Reporting is deliberately outside the storage transaction.
    # Failure here must never turn a committed submission into a failure.
    try:
        diagnostics = _validate_bulk_retrieval_diagnostics(
            args.get("retrieval_diagnostics"),
            selected_rom_ids,
        )

        summary = _format_bulk_completion_summary(
            len(selected_rom_ids),
            outcome,
            diagnostics,
        )

        _queue_bulk_scrape_completion(session_id, summary)

    except Exception:
        logger.exception(
            "BULK_STORAGE: Results committed, but completion reporting failed."
        )

    return True

def _format_bulk_completion_summary(
        selected_count,
        outcome,
        retrieval_diagnostics=None):
    """Format verified committed results without changing storage state."""
    nfo_skipped = outcome.get("nfo_skipped_count", 0)
    if type(nfo_skipped) is not int or nfo_skipped < 0:
        raise ValueError("Invalid skipped NFO count.")
    if nfo_skipped > selected_count:
        raise ValueError("Skipped NFO count exceeds selection.")


    if type(selected_count) is not int or selected_count < 0:
        raise ValueError("Invalid selected ROM count.")

    if not isinstance(outcome, dict):
        raise ValueError("Invalid committed storage outcome.")

    def count(key, maximum=None, default=None):
        value = outcome.get(key, default)

        if type(value) is not int or value < 0:
            raise ValueError("Invalid committed count: " + key)

        if maximum is not None and value > maximum:
            raise ValueError("Committed count exceeds limit: " + key)

        return value

    stored = count("stored_count", selected_count)
    changed = count("changed_count", stored)

    metadata = count("metadata_changed_count", changed)
    artwork = count("artwork_changed_count", changed)
    tags = count("tags_changed_count", changed)

    nfo_written = count("nfo_written_count", default=0)

    changed_ids = outcome.get("changed_rom_ids")

    if not isinstance(changed_ids, list):
        raise ValueError("Invalid changed ROM inventory.")

    if not all(
        isinstance(value, str) and value.strip()
        for value in changed_ids
    ):
        raise ValueError("Invalid changed ROM identifier.")

    if len(set(changed_ids)) != changed:
        raise ValueError("Changed ROM count does not match inventory.")

    if len(changed_ids) != changed:
        raise ValueError("Duplicate changed ROM identifiers.")

    warnings = outcome.get("warnings", [])

    if not isinstance(warnings, list):
        raise ValueError("Invalid storage warnings.")

    # Keep the original storage outcome intact. Only classify the known
    # Windows cleanup limitation differently in this completion report.
    import os

    platform_note = False
    if os.name == "nt":
        limitation = (
            "Journal removed, but portable directory "
            "synchronization is unavailable."
        )
        platform_note = limitation in warnings
        warnings = [warning for warning in warnings if warning != limitation]

    error_ids = set()
    no_match_ids = set()
    diagnostics_available = retrieval_diagnostics is not None

    if diagnostics_available:
        if not isinstance(retrieval_diagnostics, dict):
            raise ValueError("Invalid retrieval diagnostics.")

        def diagnostic_ids(key):
            values = retrieval_diagnostics.get(key, [])

            if not isinstance(values, list):
                raise ValueError("Invalid diagnostic inventory.")

            if not all(
                isinstance(value, str) and value.strip()
                for value in values
            ):
                raise ValueError("Invalid diagnostic ROM identifier.")

            unique = set(values)

            if len(unique) > selected_count:
                raise ValueError("Diagnostic count exceeds selection.")

            return unique

        error_ids = diagnostic_ids("error_rom_ids")
        no_match_ids = diagnostic_ids("no_match_rom_ids")

        if len(error_ids | no_match_ids | set(changed_ids)) > selected_count:
            raise ValueError("Combined diagnostic inventory exceeds selection.")

    updated_despite_errors = len(error_ids & set(changed_ids))

    has_warnings = bool(warnings or error_ids)

    lines = [
        "Completed with warnings" if has_warnings else "Completed",
        "",
        "Library results",
        "Games selected: {}".format(selected_count),
        "Games submitted: {}".format(stored),
        "Games updated: {}".format(changed),
        "Games not changed: {}".format(selected_count - changed),
        "",
        "Metadata updated: {} games".format(metadata),
        "Artwork updated: {} games".format(artwork),
        "Tags updated: {} games".format(tags),
        "NFO files written: {}".format(nfo_written),
        f"NFO exports skipped (no associated file): {nfo_skipped}",
    ]

    if diagnostics_available:
        lines.extend([
            "",
            "Scraping issues",
            "Games with retrieval errors: {}".format(len(error_ids)),
            "Games with no match: {}".format(len(no_match_ids)),
            "Games updated despite errors: {}".format(updated_despite_errors),
        ])
    else:
        lines.extend([
            "",
            "Detailed retrieval diagnostics unavailable.",
        ])

    if warnings:
        lines.extend([
            "",
            "Storage warnings: {}".format(len(warnings)),
        ])

        for warning in warnings:
            lines.append("- {}".format(str(warning)))

    if platform_note:
        lines.extend([
            "",
            "Platform note",
            "Recovery journal removed. Windows portable directory "
            "synchronization is unavailable; power-loss durability "
            "of journal removal is not confirmed.",
        ])

    if changed:
        lines.extend([
            "",
            "Successfully saved changes have been retained.",
        ])
    else:
        lines.extend([
            "",
            "No library changes were committed.",
        ])

    return "\n".join(lines)


def _validate_bulk_retrieval_diagnostics(
        diagnostics, selected_rom_ids):
    """Accept reporting information only for authorized session ROMs."""

    if diagnostics is None:
        return None

    if not isinstance(diagnostics, dict):
        return None

    keys = {"error_rom_ids", "no_match_rom_ids"}

    if set(diagnostics) != keys:
        return None

    authorized = set(selected_rom_ids)
    validated = {}

    for key in keys:
        values = diagnostics[key]

        if not isinstance(values, list):
            return None

        if not all(
            isinstance(value, str) and value in authorized
            for value in values
        ):
            return None

        validated[key] = sorted(set(values))

    return validated


# Reporting state is shared by the service and webservice threads.
# Never accept completion report text from notification payloads.
from threading import Lock as _BulkCompletionLock

_bulk_completion_lock = _BulkCompletionLock()
_bulk_completion_pending = {}
_bulk_completion_seen = {}
_bulk_completion_limit = 128


def _bulk_completion_is_current(session_id):
    """Check whether the report belongs to the current completed session."""
    from resources.lib.bulk_scrape_sessions import bulk_scrape_sessions

    snapshot = bulk_scrape_sessions.snapshot()

    return (
        isinstance(snapshot, dict)
        and snapshot.get("session_id") == session_id
        and snapshot.get("status") == "completed"
    )


def _queue_bulk_scrape_completion(session_id, summary):
    """Queue a verified report after successful persistent storage."""

    if (
        not isinstance(session_id, str)
        or not session_id.strip()
        or not isinstance(summary, str)
        or not summary.strip()
    ):
        return False

    with _bulk_completion_lock:
        if not _bulk_completion_is_current(session_id):
            logger.info(
                "BULK_STORAGE: Skipping superseded completion report."
            )
            return False

        if session_id in _bulk_completion_seen:
            return True

        _bulk_completion_seen[session_id] = None
        _bulk_completion_pending[session_id] = summary

        while len(_bulk_completion_seen) > _bulk_completion_limit:
            oldest = next(iter(_bulk_completion_seen))
            del _bulk_completion_seen[oldest]
            _bulk_completion_pending.pop(oldest, None)

    try:
        AppMediator.async_cmd(
            "SHOW_BULK_SCRAPE_COMPLETION",
            {"session_id": session_id},
        )
    except Exception:
        with _bulk_completion_lock:
            _bulk_completion_pending.pop(session_id, None)

        raise

    return True


@AppMediator.register("SHOW_BULK_SCRAPE_COMPLETION")
def cmd_show_bulk_scrape_completion(args):
    """Consume a trusted committed report at most once."""

    if not isinstance(args, dict):
        return False

    if set(args) != {"session_id"}:
        return False

    session_id = args.get("session_id")

    if not isinstance(session_id, str) or not session_id.strip():
        return False

    with _bulk_completion_lock:
        if session_id not in _bulk_completion_pending:
            return session_id in _bulk_completion_seen

        if not _bulk_completion_is_current(session_id):
            _bulk_completion_pending.pop(session_id, None)

            logger.info(
                "BULK_STORAGE: Ignoring superseded completion notification."
            )
            return False

        summary = _bulk_completion_pending.pop(session_id)

    # Never hold the reporting lock while displaying a modal dialog.
    try:
        from resources.lib.review_dialog import show_information_review

        show_information_review(
            "Bulk Scrape Results",
            summary,
        )

    except Exception:
        logger.exception(
            "BULK_STORAGE: Could not display committed completion report."
        )
        return False

    return True
