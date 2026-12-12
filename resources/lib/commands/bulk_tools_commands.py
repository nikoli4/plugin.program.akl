# -*- coding: utf-8 -*-
#
# Advanced Kodi Launcher: Revival - Bulk Tools menu.
#

import collections
import logging
import uuid

from akl import constants
from akl.utils import kodi
from akl.scrapers import ScraperSettings
from resources.lib.domain import ScraperAddon, g_assetFactory
from resources.lib.commands.mediator import AppMediator
from resources.lib import globals
from resources.lib import collection_scan_queue
from resources.lib.repositories import (
    UnitOfWork,
    AklAddonRepository,
    ROMCollectionRepository,
    ROMsRepository,
    SourcesRepository,
)

logger = logging.getLogger(__name__)


@AppMediator.register('BULK_TOOLS')
def cmd_bulk_tools(args):
    """Display the main-screen Bulk Tools submenu."""

    options = collections.OrderedDict()
    options['SCRAPE_SYSTEMS'] = kodi.translate(44175)
    options['BULK_SCRAPE_ROMS'] = kodi.translate(44176)
    options['BULK_SCAN_ROMS'] = kodi.translate(44177)
    options['BULK_REMOVE_DEAD_ROMS'] = kodi.translate(44178)
    options['BULK_CLEANUP'] = kodi.translate(44179)

    selected = kodi.OrdDictionaryDialog().select(kodi.translate(44174), options)

    if selected is None:
        logger.info('BULK_TOOLS: Menu cancelled.')
        return

    if selected == 'SCRAPE_SYSTEMS':
        logger.info('BULK_TOOLS: Opening existing system scraper.')
        AppMediator.sync_cmd('SCRAPE_SYSTEMS', {})
        return

    if selected == 'BULK_SCRAPE_ROMS':
        AppMediator.sync_cmd('BULK_SCRAPE_ROMS', {})
        return
    if selected == 'BULK_SCAN_ROMS':
        AppMediator.sync_cmd('BULK_SCAN_ROMS', {})
        return

    if selected == 'BULK_REMOVE_DEAD_ROMS':
        AppMediator.sync_cmd('BULK_REMOVE_DEAD_ROMS', {})
        return

    if selected == 'BULK_CLEANUP':
        AppMediator.sync_cmd('BULK_CLEANUP', {})
        return

    logger.info(
        'BULK_TOOLS: %s selected; implementation pending.',
        selected
    )
    kodi.notify('This Bulk Tool is not yet implemented.')


@AppMediator.register('BULK_SCRAPE_ROMS')
def cmd_bulk_scrape_roms(args):
    """Preview a multi-source/collection ROM scrape.

    This command is intentionally read-only.
    No scraping or database changes are performed.
    """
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
            options[('collection', collection.get_id())] = (
                '[Collection] ' + collection.get_name()
            )

        for source in sorted(
            source_repository.find_all(),
            key=lambda item: (
                item.get_name().casefold(),
                item.get_id(),
            ),
        ):
            options[('source', source.get_id())] = (
                '[Source] ' + source.get_name()
            )

    if not options:
        kodi.dialog_OK(
            'No ROM sources or collections are available.',
            'Bulk ROM Scraping'
        )
        return

    selected = kodi.MultiSelectDialog().select(
        'Select Sources and Collections',
        options,
        allow_select_all_none=True
    )

    if selected is None:
        logger.info('BULK_SCRAPE_ROMS: Selection cancelled.')
        return

    if not selected:
        logger.info('BULK_SCRAPE_ROMS: Nothing selected.')
        return

    unique_rom_ids = set()
    total_entries = 0
    selected_sources = 0
    selected_collections = 0

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

    with uow:
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)
        rom_repository = ROMsRepository(uow)

        for entity_type, entity_id in selected:
            if entity_type == 'collection':
                entity = collection_repository.find_romcollection(
                    entity_id
                )

                if entity is None:
                    continue

                selected_collections += 1
                roms = rom_repository.find_roms_by_romcollection(
                    entity
                )

            elif entity_type == 'source':
                entity = source_repository.find(entity_id)

                if entity is None:
                    continue

                selected_sources += 1
                roms = rom_repository.find_roms_by_source(
                    entity
                )

            else:
                continue

            for rom in roms:
                total_entries += 1
                unique_rom_ids.add(rom.get_id())

    overlapping_entries = total_entries - len(unique_rom_ids)

    summary = (
        'Selected collections: {0}\n'
        'Selected sources: {1}\n'
        'Total ROM entries: {2}\n'
        'Unique ROMs: {3}\n'
        'Overlapping entries: {4}\n\n'
        'Select Continue to configure scraping or Cancel to exit.'
    ).format(
        selected_collections,
        selected_sources,
        total_entries,
        len(unique_rom_ids),
        overlapping_entries
    )

    logger.info(
        'BULK_SCRAPE_ROMS: Preview collections=%d sources=%d '
        'entries=%d unique=%d overlaps=%d',
        selected_collections,
        selected_sources,
        total_entries,
        len(unique_rom_ids),
        overlapping_entries
    )

    if not unique_rom_ids:
        kodi.dialog_OK(
            'The selected libraries contain no ROMs.',
            'Bulk ROM Scraping'
        )
        return

    from ..review_dialog import confirm_review

    if confirm_review(
        'Bulk ROM Scraping Preview',
        summary,
        continue_label='Continue',
        cancel_label='Cancel',
    ) is not True:
        logger.info('BULK_SCRAPE_ROMS: Preview confirmation declined.')
        return

    AppMediator.sync_cmd(
        'BULK_SCRAPE_SELECT_PROVIDER',
        {
            'bulk_rom_ids': sorted(unique_rom_ids),
            'bulk_selected_sources': selected_sources,
            'bulk_selected_collections': selected_collections,
            'bulk_total_entries': total_entries,
            'bulk_overlapping_entries': overlapping_entries,
        }
    )


BULK_SUPPORTED_PROVIDER_ADDONS = frozenset((
    "script.akl.screenscraper",
    "script.akl.tgdbscraper",
    "script.akl.steamgriddb",
    "script.akl.steam",
    "script.akl.arcadedb",
    "script.akl.defaults",
))


def _bulk_local_provider(args):
    return args.get("bulk_provider_addon_id") == "script.akl.defaults"


def _bulk_local_policies_valid(metadata_policy, artwork_policy):
    return (
        metadata_policy in (
            constants.SCRAPE_ACTION_NONE,
            constants.SCRAPE_POLICY_TITLE_ONLY,
            constants.SCRAPE_POLICY_LOCAL_ONLY,
        )
        and artwork_policy in (
            constants.SCRAPE_ACTION_NONE,
            constants.SCRAPE_POLICY_LOCAL_ONLY,
        )
    )


@AppMediator.register('BULK_SCRAPE_SELECT_PROVIDER')
def cmd_bulk_scrape_select_provider(args):
    """Choose a scraper for the prepared bulk ROM selection."""
    rom_ids = args.get('bulk_rom_ids', [])

    if not rom_ids:
        logger.warning('BULK_SCRAPE_ROMS: Empty ROM selection.')
        return

    scraper_settings = ScraperSettings.from_addon_settings()

    # Safe defaults for bulk operations.
    scraper_settings.overwrite_existing_meta = False
    scraper_settings.overwrite_existing_assets = False

    # Bulk operations should start in automatic mode.
    scraper_settings.search_term_mode = constants.SCRAPE_AUTOMATIC
    scraper_settings.game_selection_mode = constants.SCRAPE_AUTOMATIC
    scraper_settings.asset_selection_mode = constants.SCRAPE_AUTOMATIC

    options = collections.OrderedDict()
    providers = {}

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

    with uow:
        addon_repository = AklAddonRepository(uow)

        for addon in addon_repository.find_all_scraper_addons():
            if addon.get_addon_id() not in BULK_SUPPORTED_PROVIDER_ADDONS:
                continue

            scraper_addon = ScraperAddon(addon, scraper_settings)

            if not scraper_addon.settings_are_applicable():
                continue

            addon_id = addon.get_id()
            options[addon_id] = addon.get_name()

            providers[addon_id] = {
                'name': addon.get_name(),
                'addon_id': addon.get_addon_id(),
                'metadata': list(
                    scraper_addon.get_supported_metadata() or []
                ),
                'assets': [
                    item for item in (
                        scraper_addon.get_supported_assets() or []
                    )
                    if item in constants.ROM_ASSET_ID_LIST
                    and item != constants.ASSET_MANUAL_ID
                ],
            }

    if not options:
        kodi.dialog_OK(
            'No applicable ROM scraper providers are available.',
            'Bulk ROM Scraping'
        )
        return

    selected = kodi.OrdDictionaryDialog().select(
        'Select Bulk ROM Scraper',
        options
    )

    if selected is None:
        logger.info('BULK_SCRAPE_ROMS: Provider selection cancelled.')
        return

    provider = providers.get(selected)

    if provider is None:
        logger.warning('BULK_SCRAPE_ROMS: Invalid scraper selection.')
        return

    scraper_settings.metadata_IDs_to_scrape = list(
        provider['metadata']
    )

    scraper_settings.asset_IDs_to_scrape = list(
        provider['assets']
    )

    args['scraper_id'] = selected
    args['bulk_provider_addon_id'] = provider['addon_id']

    if _bulk_local_provider(args):
        if scraper_settings.scrape_metadata_policy not in (
            constants.SCRAPE_ACTION_NONE,
            constants.SCRAPE_POLICY_TITLE_ONLY,
            constants.SCRAPE_POLICY_LOCAL_ONLY,
        ):
            scraper_settings.scrape_metadata_policy = constants.SCRAPE_POLICY_LOCAL_ONLY

        if scraper_settings.scrape_assets_policy != constants.SCRAPE_ACTION_NONE:
            scraper_settings.scrape_assets_policy = constants.SCRAPE_POLICY_LOCAL_ONLY

    args['scraper_settings'] = scraper_settings
    args['scraper_supported_metadata'] = provider['metadata']
    args['scraper_supported_assets'] = provider['assets']
    args['bulk_scraper_name'] = provider['name']

    logger.info(
        'BULK_SCRAPE_ROMS: Selected provider=%s unique_roms=%d',
        provider['name'],
        len(rom_ids)
    )

    AppMediator.sync_cmd('BULK_SCRAPE_CONFIGURE', args)


@AppMediator.register('BULK_SCRAPE_CONFIGURE')
def cmd_bulk_scrape_configure(args):
    """Configure bulk scraping using existing AKL settings commands.

    Execution requires a supported configuration and confirmation.
    """
    scraper_settings = args.get('scraper_settings')
    rom_ids = args.get('bulk_rom_ids', [])
    scraper_name = args.get('bulk_scraper_name', 'Unknown')

    if scraper_settings is None or not rom_ids:
        logger.warning(
            'BULK_SCRAPE_ROMS: Missing configuration state.'
        )
        return

    assets_to_scrape = g_assetFactory.get_asset_list_by_IDs(
        scraper_settings.asset_IDs_to_scrape
    )

    metadata_to_scrape = [
        constants.METADATA_DESCRIPTIONS[meta_id]
        for meta_id in scraper_settings.metadata_IDs_to_scrape
    ]

    options = collections.OrderedDict()

    options['SCRAPER_METADATA_POLICY'] = kodi.translate(41115).format(
        kodi.translate(scraper_settings.scrape_metadata_policy)
    )

    options['SCRAPER_ASSET_POLICY'] = kodi.translate(41116).format(
        kodi.translate(scraper_settings.scrape_assets_policy)
    )

    options['SCRAPER_SEARCH_TERM_MODE'] = kodi.translate(41117).format(
        kodi.translate(scraper_settings.search_term_mode)
    )

    options['SCRAPER_GAME_SELECTION_MODE'] = kodi.translate(41118).format(
        kodi.translate(scraper_settings.game_selection_mode)
    )

    options['SCRAPER_ASSET_SELECTION_MODE'] = kodi.translate(41119).format(
        kodi.translate(scraper_settings.asset_selection_mode)
    )

    options['SCRAPER_META_TO_SCRAPE'] = kodi.translate(42030).format(
        ', '.join(metadata_to_scrape)
    )

    options['SCRAPER_ASSETS_TO_SCRAPE'] = kodi.translate(42031).format(
        ', '.join([asset.plural for asset in assets_to_scrape])
    )

    options['SCRAPER_OVERWRITE_META_MODE'] = kodi.translate(42032).format(
        kodi.translate(
            42035 if scraper_settings.overwrite_existing_meta else 42036
        )
    )

    options['SCRAPER_OVERWRITE_ASSETS_MODE'] = kodi.translate(42033).format(
        kodi.translate(
            42035 if scraper_settings.overwrite_existing_assets else 42036
        )
    )

    options['SCRAPER_IGNORE_TITLES_MODE'] = kodi.translate(42034).format(
        kodi.translate(
            42035 if scraper_settings.ignore_scrap_title else 42036
        )
    )

    options['BULK_UPDATE_NFO_FILES'] = "{}: '{}'".format(
        kodi.translate(40105),
        kodi.translate(
            42035 if scraper_settings.update_nfo_files else 42036
        )
    )

    if _bulk_local_provider(args):
        for key in (
            'SCRAPER_SEARCH_TERM_MODE',
            'SCRAPER_GAME_SELECTION_MODE',
            'SCRAPER_ASSET_SELECTION_MODE',
        ):
            options.pop(key, None)

    options['BULK_REVIEW_CONFIGURATION'] = 'Review Configuration'

    dialog_title = 'Bulk Scrape: {0} ({1} ROMs)'.format(
        scraper_name,
        len(rom_ids)
    )

    selected = kodi.OrdDictionaryDialog().select(
        dialog_title,
        options,
        preselect='BULK_REVIEW_CONFIGURATION'
    )

    if selected is None:
        logger.info('BULK_SCRAPE_ROMS: Configuration cancelled.')
        return

    if _bulk_local_provider(args) and selected in (
        'SCRAPER_METADATA_POLICY',
        'SCRAPER_ASSET_POLICY',
    ):
        policies = collections.OrderedDict()

        policies[constants.SCRAPE_ACTION_NONE] = kodi.translate(
            constants.SCRAPE_ACTION_NONE
        )

        if selected == 'SCRAPER_METADATA_POLICY':
            policies[constants.SCRAPE_POLICY_TITLE_ONLY] = kodi.translate(
                constants.SCRAPE_POLICY_TITLE_ONLY
            )

        policies[constants.SCRAPE_POLICY_LOCAL_ONLY] = kodi.translate(
            constants.SCRAPE_POLICY_LOCAL_ONLY
        )

        policy = kodi.OrdDictionaryDialog().select(
            'Select Local Scraping Policy',
            policies
        )

        if policy in policies:
            if selected == 'SCRAPER_METADATA_POLICY':
                scraper_settings.scrape_metadata_policy = policy
            else:
                scraper_settings.scrape_assets_policy = policy

        args['scraper_settings'] = scraper_settings
        AppMediator.sync_cmd('BULK_SCRAPE_CONFIGURE', args)
        return

    if selected == 'BULK_UPDATE_NFO_FILES':
        scraper_settings.update_nfo_files = (
            not scraper_settings.update_nfo_files
        )
        args['scraper_settings'] = scraper_settings
        AppMediator.sync_cmd('BULK_SCRAPE_CONFIGURE', args)
        return

    if selected == 'BULK_REVIEW_CONFIGURATION':
        AppMediator.sync_cmd(
            'BULK_SCRAPE_REVIEW_CONFIGURATION',
            args
        )
        return

    if selected in options:
        args['ret_cmd'] = 'BULK_SCRAPE_CONFIGURE'
        AppMediator.sync_cmd(selected, args)


@AppMediator.register('BULK_SCRAPE_REVIEW_CONFIGURATION')
def cmd_bulk_scrape_review_configuration(args):
    """Review and explicitly confirm a prepared bulk operation."""
    scraper_settings = args.get('scraper_settings')
    rom_ids = args.get('bulk_rom_ids', [])
    scraper_name = args.get('bulk_scraper_name', 'Unknown')

    if scraper_settings is None or not rom_ids:
        return

    metadata_policy = kodi.translate(
        scraper_settings.scrape_metadata_policy
    )

    artwork_policy = kodi.translate(
        scraper_settings.scrape_assets_policy
    )

    overwrite_metadata = (
        'Yes' if scraper_settings.overwrite_existing_meta else 'No'
    )

    overwrite_artwork = (
        'Yes' if scraper_settings.overwrite_existing_assets else 'No'
    )

    summary = (
        'Scraper: {0}\n'
        'Unique ROMs: {1}\n'
        'Metadata: {2}\n'
        'Artwork: {3}\n'
        'Overwrite metadata: {4}\n'
        'Overwrite artwork: {5}'
    ).format(
        scraper_name,
        len(rom_ids),
        metadata_policy,
        artwork_policy,
        overwrite_metadata,
        overwrite_artwork
    )

    logger.info(
        'BULK_SCRAPE_ROMS: Configuration review '
        'provider=%s unique_roms=%d '
        'metadata_policy=%s artwork_policy=%s '
        'overwrite_metadata=%s overwrite_artwork=%s '
        'metadata_fields=%d artwork_types=%d '
        'search_mode=%s game_mode=%s asset_mode=%s '
        'execution=AWAITING_CONFIRMATION',
        scraper_name,
        len(rom_ids),
        metadata_policy,
        artwork_policy,
        overwrite_metadata,
        overwrite_artwork,
        len(scraper_settings.metadata_IDs_to_scrape),
        len(scraper_settings.asset_IDs_to_scrape),
        scraper_settings.search_term_mode,
        scraper_settings.game_selection_mode,
        scraper_settings.asset_selection_mode
    )

    approved = scraper_settings.get_data_dic()

    restrictions = []

    if _bulk_local_provider(args) and not _bulk_local_policies_valid(
        approved["scrape_metadata_policy"],
        approved["scrape_assets_policy"],
    ):
        restrictions.append(
            "Local Files does not support remote scraping."
        )

    supported_policies = (constants.SCRAPE_ACTION_NONE, constants.SCRAPE_POLICY_LOCAL_ONLY, constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE, constants.SCRAPE_POLICY_SCRAPE_ONLY)
    metadata_policies = supported_policies + (
        constants.SCRAPE_POLICY_TITLE_ONLY,
    )

    if approved["scrape_metadata_policy"] not in metadata_policies:
        restrictions.append(
            "Unsupported metadata policy."
        )

    if approved["scrape_assets_policy"] not in supported_policies:
        restrictions.append(
            "Unsupported artwork policy."
        )

    metadata_enabled = (
        approved["scrape_metadata_policy"] in (constants.SCRAPE_POLICY_TITLE_ONLY, constants.SCRAPE_POLICY_LOCAL_ONLY, constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE, constants.SCRAPE_POLICY_SCRAPE_ONLY)
        and bool(approved["metadata_IDs_to_scrape"])
    )

    artwork_enabled = (
        approved["scrape_assets_policy"] in (constants.SCRAPE_POLICY_LOCAL_ONLY, constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE, constants.SCRAPE_POLICY_SCRAPE_ONLY)
        and bool(approved["asset_IDs_to_scrape"])
    )

    if not metadata_enabled and not artwork_enabled:
        restrictions.append(
            "Select at least one metadata field or artwork type."
        )

    if artwork_enabled:
        if (
            approved["asset_selection_mode"]
            not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
        ):
            restrictions.append(
                "Unsupported artwork selection mode."
            )

        unsupported_artwork = [
            item
            for item in approved["asset_IDs_to_scrape"]
            if (
                item not in constants.ROM_ASSET_ID_LIST
                or item.lower() == "manual"
            )
        ]

        if unsupported_artwork:
            restrictions.append(
                "Bulk artwork supports images, MP4 and streaming trailers. "
                "Deselect unsupported artwork types."
            )

    if (
        approved["search_term_mode"]
        not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
    ):
        restrictions.append(
            "Unsupported search term selection mode."
        )

    if (
        approved["game_selection_mode"]
        not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
    ):
        restrictions.append(
            "Unsupported game selection mode."
        )


    if restrictions:
        kodi.dialog_OK(
            "Scrape not started.\n"
            + "\n".join(restrictions),
            "Bulk Scrape: Configuration Required"
        )

        logger.info(
            "BULK_SCRAPE_ROMS: Unsupported execution configuration: %s",
            "; ".join(restrictions)
        )

        return False

    metadata_fields = ", ".join(
        constants.METADATA_DESCRIPTIONS.get(item, item)
        for item in approved["metadata_IDs_to_scrape"]
    )

    if not metadata_enabled:
        metadata_fields = "None"

    artwork_fields = (
        ", ".join(approved["asset_IDs_to_scrape"])
        if artwork_enabled
        else "None"
    )

    confirmation_summary = (
        summary
        + "\n\nSelected metadata: "
        + metadata_fields
        + "\nSelected artwork: "
        + artwork_fields
        + ("\nNFO updates enabled."
           if approved["update_nfo_files"]
           else "\nNo NFO updates.")
        + ("\nAutomatic matching may select an incorrect game."
           if approved["game_selection_mode"] == constants.SCRAPE_AUTOMATIC
           else "\nManual game selection enabled.")
    )

    from ..review_dialog import confirm_review

    if confirm_review(
        "Review Bulk Scrape",
        confirmation_summary
        + "\n\nSelect Start Scrape to begin or Cancel to exit.",
        continue_label="Start Scrape",
        cancel_label="Cancel",
    ) is not True:
        logger.info(
            "BULK_SCRAPE_ROMS: Execution not confirmed."
        )
        return False

    import json

    payload = {
        "scraper_id": args.get("scraper_id"),
        "bulk_rom_ids": list(rom_ids),
        "scraper_settings": approved,
    }

    if (
        not isinstance(payload["scraper_id"], str)
        or not payload["scraper_id"].strip()
        or not all(
            isinstance(item, str) and item.strip()
            for item in payload["bulk_rom_ids"]
        )
    ):
        kodi.dialog_OK(
            "Invalid scraper or ROM selection.",
            "Bulk ROM Scraping"
        )
        return False

    # Detach the approved settings and verify that the
    # complete event payload is JSON serializable.
    payload = json.loads(json.dumps(payload))

    logger.info(
        "BULK_SCRAPE_ROMS: Dispatching confirmed bulk operation."
    )

    AppMediator.async_cmd(
        "BULK_SCRAPE_EXECUTE_SERVICE",
        payload
    )

    return True


@AppMediator.register('BULK_SCRAPE_EXECUTE_SERVICE')
def cmd_bulk_scrape_execute_service(args):
    """Execute an authorized bulk scrape in the AKL service."""
    from akl import addons, settings
    from resources.lib.bulk_scrape_sessions import bulk_scrape_sessions

    session_id = None

    try:
        if not isinstance(args, dict):
            raise ValueError("Invalid bulk execution arguments.")

        scraper_id = args.get("scraper_id")
        rom_ids = args.get("bulk_rom_ids")
        approved = args.get("scraper_settings")

        if not isinstance(scraper_id, str) or not scraper_id.strip():
            raise ValueError("Invalid bulk scraper ID.")

        if not isinstance(rom_ids, (list, tuple)) or not rom_ids:
            raise ValueError("No bulk ROMs selected.")

        if not all(
            isinstance(item, str) and item.strip()
            for item in rom_ids
        ):
            raise ValueError("Invalid bulk ROM identifier.")

        if not isinstance(approved, dict):
            raise ValueError("Invalid bulk scraper settings.")

        required = {
            "scrape_metadata_policy",
            "scrape_assets_policy",
            "search_term_mode",
            "game_selection_mode",
            "asset_selection_mode",
            "metadata_IDs_to_scrape",
            "asset_IDs_to_scrape",
            "overwrite_existing_meta",
            "overwrite_existing_assets",
            "ignore_scrap_title",
            "clean_tags",
            "update_nfo_files",
            "show_info_verbose",
        }

        if not required.issubset(approved):
            raise ValueError("Incomplete bulk scraper settings.")

        # Detach the submitted settings before normalization.
        approved = dict(approved)

        supported_policies = (constants.SCRAPE_ACTION_NONE, constants.SCRAPE_POLICY_LOCAL_ONLY, constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE, constants.SCRAPE_POLICY_SCRAPE_ONLY)
        metadata_policies = supported_policies + (
            constants.SCRAPE_POLICY_TITLE_ONLY,
        )

        policy_fields = (
            "scrape_metadata_policy",
            "scrape_assets_policy",
            "search_term_mode",
            "game_selection_mode",
            "asset_selection_mode",
        )

        for field in policy_fields:
            if type(approved[field]) is not int:
                raise ValueError(
                    "Invalid bulk scraper policy: " + field
                )

        selection_fields = (
            "metadata_IDs_to_scrape",
            "asset_IDs_to_scrape",
        )

        for field in selection_fields:
            values = approved[field]

            if not isinstance(values, (list, tuple)):
                raise ValueError(
                    "Invalid bulk scraper selection: " + field
                )

            if not all(
                isinstance(item, str) and item.strip()
                for item in values
            ):
                raise ValueError(
                    "Invalid bulk scraper selection ID: " + field
                )

            approved[field] = list(dict.fromkeys(values))

        boolean_fields = (
            "overwrite_existing_meta",
            "overwrite_existing_assets",
            "ignore_scrap_title",
            "clean_tags",
            "update_nfo_files",
            "show_info_verbose",
        )

        for field in boolean_fields:
            if type(approved[field]) is not bool:
                raise ValueError(
                    "Invalid bulk scraper option: " + field
                )

        if (
            approved["scrape_metadata_policy"]
                not in metadata_policies
            or approved["scrape_assets_policy"]
                not in supported_policies
            or approved["search_term_mode"]
                not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
            or approved["game_selection_mode"]
                not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
        ):
            raise ValueError(
                "Unsupported bulk scraper configuration."
            )

        # A skipped policy must not authorize persistence
        # of fields retained in the settings dialog.
        if (
            approved["scrape_metadata_policy"]
            == constants.SCRAPE_ACTION_NONE
        ):
            approved["metadata_IDs_to_scrape"] = []
            approved["overwrite_existing_meta"] = False

        if (
            approved["scrape_assets_policy"]
            == constants.SCRAPE_ACTION_NONE
        ):
            approved["asset_IDs_to_scrape"] = []
            approved["overwrite_existing_assets"] = False

        if (
            approved["scrape_metadata_policy"]
            == constants.SCRAPE_POLICY_TITLE_ONLY
        ):
            approved["metadata_IDs_to_scrape"] = [
                item
                for item in approved["metadata_IDs_to_scrape"]
                if item == constants.META_TITLE_ID
            ]

        metadata_enabled = bool(
            approved["metadata_IDs_to_scrape"]
        )

        artwork_enabled = bool(
            approved["asset_IDs_to_scrape"]
        )

        if not metadata_enabled and not artwork_enabled:
            raise ValueError(
                "No metadata or artwork selected."
            )

        if artwork_enabled:
            if (
                approved["asset_selection_mode"]
                not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
            ):
                raise ValueError(
                    "Unsupported bulk artwork selection mode."
                )

            if any(
                item not in constants.ROM_ASSET_ID_LIST
                or item.lower() == "manual"
                for item in approved["asset_IDs_to_scrape"]
            ):
                raise ValueError(
                    "Bulk artwork supports images, MP4 and streaming trailers."
                )

        readiness = bulk_scrape_sessions.get_readiness()

        if readiness.get("ready") is not True:
            raise RuntimeError(
                readiness.get("message")
                or "Bulk scraping is unavailable."
            )

        provider_addon = None

        uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

        with uow:
            repository = AklAddonRepository(uow)

            for addon in repository.find_all_scraper_addons():
                if addon.get_id() == scraper_id:
                    provider_addon = addon
                    break

        if provider_addon is None:
            raise ValueError("Selected bulk scraper is unavailable.")

        addon_id = provider_addon.get_addon_id()

        if addon_id not in BULK_SUPPORTED_PROVIDER_ADDONS:
            raise ValueError(
                "Selected provider does not support Revival bulk scraping."
            )

        if addon_id == "script.akl.defaults":
            if not _bulk_local_policies_valid(
                approved["scrape_metadata_policy"],
                approved["scrape_assets_policy"],
            ):
                raise ValueError(
                    "Local Files does not support remote scraping."
                )

        configured = ScraperSettings.from_settings_dict(approved)
        scraper = ScraperAddon(provider_addon, configured)

        supported = set(scraper.get_supported_metadata() or [])

        if not set(approved["metadata_IDs_to_scrape"]).issubset(supported):
            raise ValueError("Unsupported bulk metadata field.")

        if artwork_enabled:
            supported_assets = set(
                scraper.get_supported_assets() or []
            )

            if not set(
                approved["asset_IDs_to_scrape"]
            ).issubset(supported_assets):
                raise ValueError(
                    "Unsupported bulk artwork type."
                )

        session_id = bulk_scrape_sessions.create(
            scraper_id,
            rom_ids,
            approved
        )

        bulk_scrape_sessions.start(session_id)

        command = addons.create_bulk_scraper_command(
            globals.WEBSERVER_HOST,
            settings.getSettingAsInt("webserver_port"),
            scraper_id,
            session_id,
            bulk_scrape_sessions.get_approved_settings(session_id)
        )

        logger.info(
            "BULK_EXECUTION: Starting session=%s provider=%s "
            "metadata=%s artwork=%s",
            session_id,
            scraper_id,
            metadata_enabled,
            artwork_enabled
        )

        # RunScript dispatch is asynchronous in Kodi.
        # The provider reports its outcome through a separate event.
        # Only the storage coordinator may declare completion.
        kodi.run_script(
            addon_id,
            command,
            wait_for_execution=False
        )

        logger.info(
            "BULK_EXECUTION: Dispatched session=%s; awaiting provider outcome.",
            session_id
        )

        return True

    except Exception:
        logger.exception("BULK_EXECUTION: Execution failed.")

        if session_id is not None:
            try:
                outcome = bulk_scrape_sessions.snapshot()

                if (
                    outcome
                    and outcome.get("session_id") == session_id
                    and outcome.get("status") in ("prepared", "running")
                ):
                    bulk_scrape_sessions.finish(
                        session_id,
                        "failed",
                        0,
                        "Bulk scraper execution failed."
                    )

            except Exception:
                logger.exception(
                    "BULK_EXECUTION: Session finalization failed."
                )

        return False


@AppMediator.register('BULK_SCRAPE_PROVIDER_OUTCOME')
def cmd_bulk_scrape_provider_outcome(args):
    """Handle a provider outcome without overriding storage ownership."""
    from resources.lib.bulk_scrape_sessions import (
        bulk_scrape_sessions,
        BulkScrapeSessionError,
    )

    if not isinstance(args, dict):
        return False

    session_id = args.get("session_id")
    scraper_id = args.get("scraper_id")
    reported = args.get("outcome")

    if (
        not isinstance(session_id, str)
        or not session_id.strip()
        or not isinstance(scraper_id, str)
        or not scraper_id.strip()
        or not isinstance(reported, str)
        or reported not in (
            "submitted",
            "cancelled",
            "failed",
            "submission_unconfirmed",
        )
    ):
        logger.warning("BULK_OUTCOME: Invalid provider notification.")
        return False

    current = bulk_scrape_sessions.snapshot()

    if (
        not current
        or current.get("session_id") != session_id
        or current.get("scraper_id") != scraper_id
    ):
        logger.warning("BULK_OUTCOME: Stale or mismatched notification.")
        return False

    state = current.get("status")

    logger.info(
        "BULK_OUTCOME: session=%s reported=%s state=%s",
        session_id,
        reported,
        state
    )

    if state == "completed":
        logger.info(
            "BULK_OUTCOME: Verified completed session=%s stored=%s",
            session_id,
            current.get("stored_count")
        )
        return True

    if state in ("cancelled", "failed"):
        # Duplicate or delayed notification. Preserve terminal state.
        return True

    if state in ("storing", "recovery_required"):
        logger.warning(
            "BULK_OUTCOME: Storage owns session=%s state=%s",
            session_id,
            state
        )
        return True

    if state not in ("prepared", "running"):
        return False

    messages = {
        "cancelled": "Bulk scraping cancelled before storage.",
        "failed": "Bulk scraper execution failed before storage.",
        "submission_unconfirmed": (
            "Bulk submission was not confirmed before storage began."
        ),
        "submitted": (
            "Provider reported submission without verified storage."
        ),
    }

    terminal = (
        "cancelled" if reported == "cancelled" else "failed"
    )

    try:
        bulk_scrape_sessions.finish(
            session_id,
            terminal,
            0,
            messages[reported]
        )

    except BulkScrapeSessionError:
        # Storage may have acquired ownership after our snapshot.
        # Never retry finalization with a storage token.
        latest = bulk_scrape_sessions.snapshot()

        if (
            latest
            and latest.get("session_id") == session_id
            and latest.get("scraper_id") == scraper_id
            and latest.get("status") in (
                "storing",
                "recovery_required",
                "completed",
                "cancelled",
                "failed",
            )
        ):
            logger.info(
                "BULK_OUTCOME: Concurrent state preserved: %s",
                latest.get("status")
            )
            return True

        logger.exception("BULK_OUTCOME: Finalization rejected.")
        return False

    logger.info(
        "BULK_OUTCOME: Finalized session=%s status=%s",
        session_id,
        terminal
    )

    return True



@AppMediator.register('BULK_SCAN_ROMS')
def cmd_bulk_scan_roms(args):
    """Select, start or cancel a bulk ROM library update."""
    active_bulk_id = kodi.get_windowprop(
        collection_scan_queue.PREFIX + 'BulkOperationID'
    )

    if active_bulk_id:
        return _cancel_bulk_scan(active_bulk_id)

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
            options[('collection', collection.get_id())] = (
                '[Collection] ' + collection.get_name()
            )

        for source in sorted(
            source_repository.find_all(),
            key=lambda item: (
                item.get_name().casefold(),
                item.get_id(),
            ),
        ):
            options[('source', source.get_id())] = (
                '[Source] ' + source.get_name()
            )

    if not options:
        kodi.notify_warn('No ROM libraries are available.')
        return False

    selected = kodi.MultiSelectDialog().select(
        'Select Libraries to Scan / Update',
        options,
        allow_select_all_none=True
    )

    if not selected:
        logger.info('BULK_SCAN_ROMS: No libraries selected.')
        return False

    source_ids = {}
    collection_ids = {}
    skipped_collections = []
    source_entries = 0

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)

        for selection in selected:
            if selection not in options:
                logger.warning('BULK_SCAN_ROMS: Invalid selection.')
                return False

            entity_type, entity_id = selection

            if entity_type == 'source':
                source = source_repository.find(entity_id)

                if source is None:
                    kodi.notify_warn('A selected source is unavailable.')
                    return False

                source_entries += 1
                source_ids[source.get_id()] = source.get_name()
                continue

            collection = collection_repository.find_romcollection(
                entity_id
            )

            if collection is None:
                kodi.notify_warn('A selected collection is unavailable.')
                return False

            sources = list(
                source_repository.find_scan_sources_by_collection(entity_id)
            )

            if not sources:
                skipped_collections.append(collection.get_name())
                continue

            collection_ids[entity_id] = collection.get_name()

            for source in sources:
                source_entries += 1
                source_ids[source.get_id()] = source.get_name()

    if not source_ids:
        kodi.notify_warn('No scannable ROM sources were selected.')
        return False

    summary = (
        'Collections to update: {}\n'
        'Unique sources to scan: {}\n'
        'Duplicate source selections avoided: {}'
    ).format(
        len(collection_ids),
        len(source_ids),
        source_entries - len(source_ids)
    )

    if skipped_collections:
        summary += (
            '\n\nCollections without sources: '
            + ', '.join(sorted(skipped_collections, key=str.casefold))
        )

    summary += (
        '\n\nSources:\n'
        + '\n'.join(sorted(source_ids.values(), key=str.casefold))
    )

    if collection_ids:
        summary += (
            '\n\nCollections:\n'
            + '\n'.join(sorted(collection_ids.values(), key=str.casefold))
        )

    summary += '\n\nSelect Continue to begin or Cancel to exit.'

    logger.info(
        'BULK_SCAN_ROMS: Preview collections=%d sources=%d '
        'overlaps=%d skipped=%d',
        len(collection_ids),
        len(source_ids),
        source_entries - len(source_ids),
        len(skipped_collections)
    )

    from ..review_dialog import confirm_review

    if not confirm_review(
        'Review Bulk Library Update',
        summary,
        continue_label='Continue',
    ):
        logger.info('BULK_SCAN_ROMS: Confirmation declined.')
        return False

    scan_plan = {
        'source_ids': list(source_ids.keys()),
        'collection_ids': list(collection_ids.keys()),
    }

    logger.info(
        'BULK_SCAN_ROMS: Confirmed plan sources=%s collections=%s',
        scan_plan['source_ids'],
        scan_plan['collection_ids']
    )

    return _start_bulk_scan(scan_plan)



def _start_bulk_scan(scan_plan):
    """Reserve the shared scanner queue for a confirmed bulk update."""
    try:
        plan = collection_scan_queue.normalize_scan_plan(scan_plan)
    except ValueError:
        logger.exception('BULK_SCAN_ROMS: Invalid scan plan.')
        return False

    with globals.collection_scan_lock:
        if collection_scan_queue.has_active_update(
            kodi.get_windowprop
        ):
            kodi.notify_warn(
                'A ROM library update is already in progress.'
            )
            return False

        if any(
            kodi.get_windowprop(marker)
            for marker in (
                'AKL.SetupWizard.ScannerSourceID',
                'AKL.SetupWizard.CollectionID',
                'AKL.SetupWizard.SystemScrapeCollectionID',
                'AKL.SetupWizard.GameScrapeCollectionID',
            )
        ):
            kodi.notify_warn(
                'Please finish the Setup Assistant first.'
            )
            return False

        bulk_operation_id = uuid.uuid4().hex
        scan_operation_id = uuid.uuid4().hex

        source_queue = collection_scan_queue.encode_queue(
            plan['source_ids']
        )
        collection_queue = collection_scan_queue.encode_queue(
            plan['collection_ids'],
            allow_empty=True
        )

        prefix = collection_scan_queue.PREFIX

        try:
            kodi.set_windowprop(
                prefix + 'BulkOperationID',
                bulk_operation_id
            )
            kodi.set_windowprop(
                prefix + 'BulkCollectionQueue',
                collection_queue
            )
            kodi.set_windowprop(
                prefix + 'CollectionID',
                'bulk:' + bulk_operation_id
            )
            kodi.set_windowprop(
                prefix + 'SourceQueue',
                source_queue
            )
            kodi.set_windowprop(
                prefix + 'OperationID',
                scan_operation_id
            )

            logger.info(
                'BULK_SCAN_ROMS: Reserved operation %s '
                'with %d source(s) and %d collection(s).',
                bulk_operation_id,
                len(plan['source_ids']),
                len(plan['collection_ids'])
            )

            logger.info(
                'BULK_SCAN_ROMS: Starting first source %s.',
                plan['source_ids'][0]
            )

            AppMediator.async_cmd(
                'SCAN_ROMS',
                {
                    'source_id': plan['source_ids'][0],
                    'force': True,
                    'scan_operation_id': scan_operation_id
                }
            )

            return True

        except Exception:
            logger.exception(
                'BULK_SCAN_ROMS: Could not initialize scanner queue.'
            )

            kodi.clear_windowprops(
                list(collection_scan_queue.ALL_MARKERS),
                prefix=prefix
            )

            kodi.notify_warn(
                'Bulk ROM library update could not be started.'
            )
            return False



def _cancel_bulk_scan(expected_bulk_id):
    """Cancel remaining bulk work without interrupting a commit."""
    prefix = collection_scan_queue.PREFIX

    if not kodi.dialog_yesno(
        'Cancel the remaining bulk ROM library update? '
        'Completed work will be preserved.',
        'Bulk Scan / Update ROM Libraries'
    ):
        return False

    with globals.collection_scan_lock:
        active_bulk_id = kodi.get_windowprop(
            prefix + 'BulkOperationID'
        )

        if active_bulk_id != expected_bulk_id:
            kodi.notify_warn(
                'This bulk library update is no longer active.'
            )
            return False

        active_import_id = kodi.get_windowprop(
            prefix + 'ImportOperationID'
        )

        if active_import_id:
            kodi.set_windowprop(
                prefix + 'BulkCancelRequested',
                expected_bulk_id
            )

            logger.info(
                'BULK_SCAN_ROMS: Cancellation requested during import.'
            )

            kodi.notify(
                'Stopping after the current collection import.'
            )
            return True

        kodi.clear_windowprops(
            list(collection_scan_queue.ALL_MARKERS),
            prefix=prefix
        )

        logger.info(
            'BULK_SCAN_ROMS: Scan queue cancelled by user.'
        )

        kodi.notify_warn(
            'Bulk library update cancelled. '
            'Completed work has been preserved.'
        )
        return True


@AppMediator.register('BULK_REMOVE_DEAD_ROMS')
def cmd_bulk_remove_dead_roms(args):
    """Check multiple libraries using protected ROM removal."""

    from resources.lib.dead_rom_dialogs import (
        run_dead_rom_removal,
    )

    return run_dead_rom_removal()


@AppMediator.register('BULK_CLEANUP')
def cmd_bulk_cleanup(args):
    """Display the Cleanup & Maintenance submenu."""

    from resources.lib.maintenance_dialogs import (
        run_cleanup_maintenance,
    )

    return run_cleanup_maintenance()
