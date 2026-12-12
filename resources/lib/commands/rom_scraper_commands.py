# -*- coding: utf-8 -*-
#
# Advanced Kodi Launcher: Commands (ROM scraper management)
#
# Copyright (c) Wintermute0110 <wintermute0110@gmail.com> / Chrisism <crizizz@gmail.com>
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; version 2 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.

# --- Python standard library ---
from __future__ import unicode_literals
from __future__ import division

import logging
import collections
import typing
import json

from akl import constants
from akl.utils import kodi, io
from akl.scrapers import ScraperSettings

from resources.lib.commands.mediator import AppMediator
from resources.lib import globals
from resources.lib.repositories import UnitOfWork, AklAddonRepository, ROMsRepository
from resources.lib.repositories import ROMCollectionRepository, SourcesRepository
from resources.lib.domain import AssetPath, ScraperAddon, g_assetFactory

logger = logging.getLogger(__name__)


SCRAPE_ROMS = 'SCRAPE_ROMS'
SCRAPE_ROMS_WITH_SETTINGS = 'SCRAPE_ROMS_WITH_SETTINGS'
SCRAPE_SYSTEM = 'SCRAPE_SYSTEM'
SCRAPE_SYSTEM_WITH_SETTINGS = 'SCRAPE_SYSTEM_WITH_SETTINGS'
PREPARE_WIZARD_GAME_SCRAPE = 'PREPARE_WIZARD_GAME_SCRAPE'
PREPARE_WIZARD_SYSTEM_SCRAPE = 'PREPARE_WIZARD_SYSTEM_SCRAPE'
SCRAPE_PREPARED_WIZARD_GAMES = 'SCRAPE_PREPARED_WIZARD_GAMES'
PROCESS_BULK_SYSTEM_SCRAPE_QUEUE = 'PROCESS_BULK_SYSTEM_SCRAPE_QUEUE'

@AppMediator.register(PROCESS_BULK_SYSTEM_SCRAPE_QUEUE)
def cmd_process_bulk_system_scrape_queue(args):

    from ..system_scrape_sessions import (
        system_scrape_sessions,
        system_queue_lock,
    )

    if not isinstance(args, dict):
        return False

    queue_id = args.get("queue_id")

    if not isinstance(queue_id, str) or not queue_id.strip():
        logger.warning(
            "BULK_SYSTEM_SCRAPE: Missing queue identity."
        )
        return False

    prefix = "AKL.BulkSystemScrape."

    def clear_owned_queue():

        if kodi.get_windowprop(prefix + "QueueID") != queue_id:
            return False

        kodi.clear_windowprops(
            [
                "QueueID",
                "Queue",
                "ScraperID",
                "ScraperSettings",
                "CurrentCollectionID",
                "CurrentOperationID",
            ],
            prefix=prefix,
        )

        return True

    with system_queue_lock:

        if kodi.get_windowprop(prefix + "QueueID") != queue_id:

            logger.warning(
                "BULK_SYSTEM_SCRAPE: Stale queue command rejected."
            )

            return False

        if (
            system_scrape_sessions.snapshot() is not None
            or kodi.get_windowprop(
                prefix + "CurrentCollectionID"
            )
            or kodi.get_windowprop(
                prefix + "CurrentOperationID"
            )
        ):

            logger.warning(
                "BULK_SYSTEM_SCRAPE: Queue dispatch already active."
            )

            return False

        try:

            collection_ids = json.loads(
                kodi.get_windowprop(prefix + "Queue")
            )

            scraper_id = kodi.get_windowprop(
                prefix + "ScraperID"
            )

            scraper_settings = json.loads(
                kodi.get_windowprop(
                    prefix + "ScraperSettings"
                )
            )

            if (
                not isinstance(collection_ids, list)
                or not all(
                    isinstance(value, str) and value.strip()
                    for value in collection_ids
                )
                or len(collection_ids) != len(set(collection_ids))
                or not isinstance(scraper_id, str)
                or not scraper_id.strip()
                or not isinstance(scraper_settings, dict)
            ):

                raise ValueError(
                    "Invalid prepared system queue."
                )

        except (TypeError, ValueError):

            logger.exception(
                "BULK_SYSTEM_SCRAPE: Invalid queue configuration."
            )

            clear_owned_queue()

            kodi.notify_warn(
                kodi.translate(44156)
            )

            return False

        if not collection_ids:

            clear_owned_queue()

            logger.info(
                "BULK_SYSTEM_SCRAPE: All queued system "
                "scrapes completed. queue=%s.",
                queue_id,
            )

            kodi.notify(
                kodi.translate(44155)
            )

            return True

        collection_id = collection_ids[0]

        kodi.set_windowprop(
            prefix + "CurrentCollectionID",
            collection_id,
        )

        logger.info(
            "BULK_SYSTEM_SCRAPE: Preparing queue=%s "
            "collection=%s remaining=%d.",
            queue_id,
            collection_id,
            len(collection_ids) - 1,
        )

        try:

            operation_id = AppMediator.sync_cmd(
                SCRAPE_SYSTEM,
                {
                    "romcollection_id": collection_id,
                    "prepared_scraper_id": scraper_id,
                    "prepared_scraper_settings": scraper_settings,
                    "system_queue_id": queue_id,
                },
            )

            active = system_scrape_sessions.snapshot()

            if (
                not isinstance(operation_id, str)
                or not operation_id.strip()
                or active is None
                or active["operation_id"] != operation_id
                or active["collection_id"] != collection_id
                or active["scraper_id"] != scraper_id
            ):

                raise RuntimeError(
                    "System provider dispatch was not confirmed."
                )

            if kodi.get_windowprop(
                prefix + "QueueID"
            ) != queue_id:

                raise RuntimeError(
                    "Queue ownership changed during dispatch."
                )

            kodi.set_windowprop(
                prefix + "CurrentOperationID",
                operation_id,
            )

            kodi.set_windowprop(
                prefix + "Queue",
                json.dumps(collection_ids[1:]),
            )

            logger.info(
                "BULK_SYSTEM_SCRAPE: Dispatch confirmed "
                "queue=%s operation=%s collection=%s.",
                queue_id,
                operation_id,
                collection_id,
            )

            return True

        except Exception:

            logger.exception(
                "BULK_SYSTEM_SCRAPE: Collection dispatch failed."
            )

            # Never release active storage or remove recovery
            # evidence from a queue dispatch failure.
            clear_owned_queue()

            kodi.notify_warn(
                kodi.translate(44156)
            )

            return False


@AppMediator.register(SCRAPE_SYSTEM)
def cmd_scrape_system(args):

    from ..system_scrape_sessions import (
        system_scrape_sessions,
        system_queue_lock,
    )

    if not isinstance(args, dict):
        return False

    prefix = "AKL.BulkSystemScrape."

    with system_queue_lock:

        active_queue_id = kodi.get_windowprop(
            prefix + "QueueID"
        )

        requested_queue_id = args.get(
            "system_queue_id"
        )

        if requested_queue_id is not None:

            if (
                not isinstance(requested_queue_id, str)
                or not requested_queue_id.strip()
                or requested_queue_id != active_queue_id
                or not args.get("romcollection_id")
                or not args.get("prepared_scraper_id")
                or kodi.get_windowprop(
                    prefix + "CurrentCollectionID"
                ) != args.get("romcollection_id")
                or kodi.get_windowprop(
                    prefix + "ScraperID"
                ) != args.get("prepared_scraper_id")
                or kodi.get_windowprop(
                    prefix + "CurrentOperationID"
                )
            ):

                logger.warning(
                    "SYSTEM_SCRAPE: Unauthorized queue "
                    "dispatch rejected."
                )

                return False

        elif (
            active_queue_id
            or kodi.get_windowprop(prefix + "Queue")
            or kodi.get_windowprop(
                prefix + "CurrentCollectionID"
            )
            or kodi.get_windowprop(
                prefix + "CurrentOperationID"
            )
        ):

            logger.warning(
                "SYSTEM_SCRAPE: Independent dispatch "
                "blocked by active bulk queue."
            )

            kodi.notify_warn(
                "A bulk system scrape is already active."
            )

            return False

        if system_scrape_sessions.snapshot() is not None:

            logger.warning(
                "SYSTEM_SCRAPE: Dispatch blocked by "
                "active system operation."
            )

            kodi.notify_warn(
                "Another system scrape is already active."
            )

            return False

        wizard_request_id = args.get(
            "system_wizard_request_id"
        )

        wizard_collection_id = kodi.get_windowprop(
            "AKL.SetupWizard.SystemScrapeCollectionID"
        )

        if wizard_request_id is not None:

            if (
                requested_queue_id is not None
                or not isinstance(wizard_request_id, str)
                or not wizard_request_id.strip()
                or wizard_request_id != kodi.get_windowprop(
                    "AKL.SetupWizard.SystemScrapeRequestID"
                )
                or wizard_collection_id != args.get(
                    "romcollection_id"
                )
                or not args.get("prepared_scraper_id")
                or kodi.get_windowprop(
                    "AKL.SetupWizard.SystemScrapeOperationID"
                )
            ):

                logger.warning(
                    "SYSTEM_SCRAPE: Invalid wizard ownership."
                )

                return False

        elif wizard_collection_id:

            logger.warning(
                "SYSTEM_SCRAPE: Dispatch blocked by "
                "active Setup Assistant continuation."
            )

            return False

        return _dispatch_owned_system_scrape(args)


def _dispatch_owned_system_scrape(args):
    romcollection_id: str = (
        args['romcollection_id']
        if 'romcollection_id' in args
        else None
    )

    logger.info(
        f'SYSTEM_SCRAPE: Preparing system scrape for collection '
        f'"{romcollection_id}".'
    )

    from ..system_scrape_sessions import (
        SystemScrapeSessionError,
        system_scrape_sessions,
    )

    from ..bulk_scrape_sessions import (
        bulk_scrape_sessions,
    )

    readiness = bulk_scrape_sessions.get_readiness()

    if readiness.get('ready') is not True:
        message = (
            readiness.get('message')
            or 'System scraping is unavailable.'
        )

        logger.warning(
            'SYSTEM_SCRAPE: Preparation blocked: %s',
            message,
        )

        kodi.notify_warn(message)
        return

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)

        collection = collection_repository.find_romcollection(
            romcollection_id
        )

        if collection is None:
            logger.error(
                f'SYSTEM_SCRAPE: Collection "{romcollection_id}" '
                f'was not found.'
            )
            return

        rulesets = [
            *collection_repository.find_import_rules_by_collection(
                collection
            )
        ]

        source_ids = []
        for ruleset in rulesets:
            source_id = ruleset.get_source_id()

            if source_id and source_id not in source_ids:
                source_ids.append(source_id)

        if len(source_ids) == 0:
            logger.error(
                f'SYSTEM_SCRAPE: Collection "{collection.get_name()}" '
                f'has no associated source.'
            )
            return

        sources = []
        artwork_roots = {}

        for source_id in source_ids:
            source = source_repository.find(source_id)

            if source is None:
                logger.error(
                    f'SYSTEM_SCRAPE: Source "{source_id}" was not found.'
                )
                return

            assets_root = source.get_assets_root_path()

            if assets_root is None:
                logger.error(
                    f'SYSTEM_SCRAPE: Source "{source.get_name()}" '
                    f'has no artwork root.'
                )
                return

            artwork_root = io.FileName(
                assets_root.getPath().rstrip('/\\')
            ).getDirAsFileName()

            artwork_root.set_isdir(True)

            artwork_root_path = artwork_root.getPath().rstrip('/\\').lower()

            sources.append((source, assets_root, artwork_root))
            artwork_roots[artwork_root_path] = artwork_root

        if len(artwork_roots) > 1:
            logger.error(
                f'SYSTEM_SCRAPE: Collection "{collection.get_name()}" '
                f'uses sources with different artwork roots. Cannot '
                f'determine system artwork destination automatically.'
            )
            kodi.notify_warn(
                kodi.translate(44157)
            )
            return

        source, assets_root, artwork_root = sources[0]

        systems_root = artwork_root.pjoin(
            'Systems',
            isdir=True
        )

        if not systems_root.exists():
            systems_root.makedirs()

        logger.info(
            f'SYSTEM_SCRAPE: Collection="{collection.get_name()}" '
            f'Platform="{collection.get_platform()}" '
            f'Source="{source.get_name()}" '
            f'AssetsRoot="{assets_root.getPath()}".'
        )

        logger.info(
            f'SYSTEM_SCRAPE: ArtworkRoot="'
            f'{artwork_root.getPath()}".'
        )

        logger.info(
            f'SYSTEM_SCRAPE: SystemsRoot="'
            f'{systems_root.getPath()}".'
        )

        system_asset_paths = {}

        for asset_id in collection.get_asset_ids_list():
            asset_info = g_assetFactory.get_asset_info(
                asset_id
            )

            system_asset_path = systems_root.pjoin(
                asset_info.plural.lower(),
                isdir=True
            )

            if not system_asset_path.exists():
                system_asset_path.makedirs()

            system_asset_paths[asset_id] = (
                system_asset_path.getPath()
            )

            logger.info(
                f'SYSTEM_SCRAPE: System asset destination '
                f'{asset_id}="'
                f'{system_asset_path.getPath()}".'
            )

        prepared_scraper_settings = args.get(
            'prepared_scraper_settings'
        )

        if prepared_scraper_settings:
            scraper_settings = ScraperSettings.from_settings_dict(
                prepared_scraper_settings
            )

            logger.info(
                'SETUP_WIZARD: Restored prepared system scrape settings.'
            )
        else:
            scraper_settings = ScraperSettings.from_addon_settings()

        prepared_scraper_id = args.get(
            'prepared_scraper_id'
        )

        if prepared_scraper_id:
            addon_repository = AklAddonRepository(uow)
            addon = addon_repository.find(
                prepared_scraper_id
            )

            if addon is None:
                logger.error(
                    f'SYSTEM_SCRAPE: Prepared scraper '
                    f'"{prepared_scraper_id}" was not found.'
                )
                return

            selected_addon = ScraperAddon(
                addon,
                scraper_settings
            )

            logger.info(
                f'SETUP_WIZARD: Using prepared system scraper '
                f'"{selected_addon.get_name()}" for collection '
                f'"{romcollection_id}".'
            )
        else:
            dialog_title = kodi.translate(44158)
            selected_addon = _select_scraper(
                uow,
                dialog_title,
                scraper_settings
            )

        if selected_addon is None:
            logger.info(
                'SYSTEM_SCRAPE: System scrape cancelled.'
            )

            setup_wizard_collection_id = kodi.get_windowprop(
                'AKL.SetupWizard.SystemScrapeCollectionID'
            )

            if setup_wizard_collection_id == romcollection_id:
                kodi.clear_windowprops([
                    'AKL.SetupWizard.SystemScrapeCollectionID'
                ])

                logger.info(
                    f'SETUP_WIZARD: Cleared system scrape continuation '
                    f'marker after cancellation for collection '
                    f'"{romcollection_id}".'
                )

            return

        if not prepared_scraper_settings:
            scraper_settings.asset_IDs_to_scrape = (
                selected_addon.get_supported_system_assets()
            )
            scraper_settings.metadata_IDs_to_scrape = (
                selected_addon.get_supported_metadata()
            )

            args['scraper_settings'] = scraper_settings
            args['scraper_id'] = selected_addon.addon.get_id()
            args['scraper_supported_metadata'] = (
                selected_addon.get_supported_metadata()
            )
            args['scraper_supported_assets'] = (
                selected_addon.get_supported_system_assets()
            )

            AppMediator.sync_cmd(
                SCRAPE_SYSTEM_WITH_SETTINGS,
                args
            )
            return

        # Provide immediate feedback while preparing system artwork.
        try:
            kodi.notify(
                f"Preparing system scrape: {collection.get_name()}",
                time=3000,
            )
        except Exception:
            logger.warning(
                "SYSTEM_SCRAPE: Unable to display preparation notification.",
                exc_info=True,
            )

        # Restrict provider destinations before any artwork is downloaded.
        remote_artwork_enabled = (
            scraper_settings.scrape_assets_policy in (
                constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
                constants.SCRAPE_POLICY_SCRAPE_ONLY,
            )
        )

        selected_asset_ids = set(
            scraper_settings.asset_IDs_to_scrape or []
        )

        supported_asset_ids = set(
            selected_addon.get_supported_system_assets() or []
        )

        from pathlib import Path
        import os
        from akl.bulk_artwork import bulk_asset_extension_supported
        from akl.utils import text
        from ..bulk_artwork_ownership import (
            ArtworkOwnershipError,
            require_exclusive_collection_artwork_owner,
            artwork_paths_match,
        )

        from ..system_artwork_storage import (
            prepare_superseded_system_artwork,
            _regular_file_info,
        )

        # Reuse existing registered system artwork before remote scraping.
        # This transaction changes associations only, never physical files.
        from ..bulk_artwork_ownership import (
            associate_reusable_collection_artwork,
            find_reusable_collection_artwork,
        )
        from akl.bulk_artwork import (
            BULK_MAX_FILE_BYTES,
            validate_bulk_asset_file,
        )

        reused_artwork = 0

        if remote_artwork_enabled:
            reuse_uow = UnitOfWork(
                globals.g_PATHS.DATABASE_FILE_PATH
            )

            with reuse_uow:
                reuse_uow.begin_immediate()

                reuse_repository = ROMCollectionRepository(
                    reuse_uow
                )

                current_collection = (
                    reuse_repository.find_romcollection(
                        romcollection_id
                    )
                )

                if (
                    current_collection is None
                    or current_collection.get_name()
                    != collection.get_name()
                ):
                    raise ArtworkOwnershipError(
                        "Collection changed during artwork preparation."
                    )

                filename = text.str_to_filename_str(
                    current_collection.get_name()
                )

                if (
                    not filename
                    or filename in (".", "..")
                    or "/" in filename
                    or chr(92) in filename
                    or ":" in filename
                ):
                    raise ArtworkOwnershipError(
                        "Invalid collection artwork filename."
                    )

                translate_local = lambda value: (
                    io.FileName(value).getPathTranslated()
                )

                for asset_id, destination in system_asset_paths.items():

                    if (
                        asset_id not in selected_asset_ids
                        or asset_id not in supported_asset_ids
                    ):
                        continue

                    current_asset = current_collection.get_asset(
                        asset_id
                    )

                    if (
                        current_asset is not None
                        and current_asset.get_path()
                    ):
                        continue

                    candidates = []

                    try:
                        directory = Path(
                            io.FileName(
                                destination,
                                isdir=True
                            ).getPathTranslated()
                        )

                        if (
                            not directory.is_absolute()
                            or not directory.is_dir()
                        ):
                            continue

                        directory = directory.resolve(strict=True)

                        for extension in (
                            ".png", ".jpg", ".jpeg",
                            ".gif", ".webp", ".bmp", ".mp4",
                        ):
                            if not bulk_asset_extension_supported(
                                asset_id, extension
                            ):
                                continue

                            candidate = directory / (
                                filename + extension
                            )

                            info = _regular_file_info(candidate)

                            if info is None:
                                continue

                            if (
                                info.st_size <= 0
                                or info.st_size > BULK_MAX_FILE_BYTES
                            ):
                                raise ArtworkOwnershipError(
                                    "Invalid existing artwork size."
                                )

                            reusable_id = (
                                find_reusable_collection_artwork(
                                    reuse_uow.conn,
                                    str(candidate),
                                    romcollection_id,
                                    asset_id,
                                    translate=translate_local,
                                )
                            )

                            if reusable_id is None:
                                raise ArtworkOwnershipError(
                                    "Existing artwork is not eligible "
                                    "for reassociation."
                                )

                            with candidate.open("rb") as stream:
                                payload = stream.read(
                                    BULK_MAX_FILE_BYTES + 1
                                )

                            if (
                                not payload
                                or len(payload) > BULK_MAX_FILE_BYTES
                            ):
                                raise ArtworkOwnershipError(
                                    "Invalid existing artwork payload."
                                )

                            validate_bulk_asset_file(
                                payload,
                                extension.lstrip(".")
                            )

                            candidates.append(candidate)

                        if len(candidates) > 1:
                            raise ArtworkOwnershipError(
                                "Multiple existing artwork candidates."
                            )

                    except (ArtworkOwnershipError, OSError, ValueError) as exc:
                        logger.warning(
                            "SYSTEM_ARTWORK: Existing %s protected: %s",
                            asset_id,
                            exc,
                        )
                        continue

                    if len(candidates) != 1:
                        continue

                    associated_id = (
                        associate_reusable_collection_artwork(
                            reuse_uow.conn,
                            str(candidates[0]),
                            romcollection_id,
                            asset_id,
                            translate=translate_local,
                        )
                    )

                    if associated_id is not None:
                        reused_artwork += 1

                        logger.info(
                            "SYSTEM_ARTWORK: Reassociated %s: %s",
                            asset_id,
                            str(candidates[0]),
                        )

                if reused_artwork:
                    reuse_uow.commit()

            if reused_artwork:
                collection = (
                    collection_repository.find_romcollection(
                        romcollection_id
                    )
                )

                if collection is None:
                    raise ArtworkOwnershipError(
                        "Collection missing after artwork reassociation."
                    )

        logger.info(
            "SYSTEM_ARTWORK: Existing artwork reassociated=%d.",
            reused_artwork,
        )

        authorized_asset_paths = {}
        original_artwork = {}
        protected_assets = 0
        ownership_conflicts = 0

        if remote_artwork_enabled:
            for asset_id, destination in system_asset_paths.items():
                if asset_id not in selected_asset_ids:
                    continue

                if asset_id not in supported_asset_ids:
                    continue

                existing_asset = collection.get_asset(asset_id)

                existing_path = (
                    existing_asset.get_path()
                    if existing_asset is not None
                    else None
                )

                if (
                    scraper_settings.overwrite_existing_assets is not True
                    and existing_path
                    and str(existing_path).strip()
                ):
                    protected_assets += 1

                    logger.info(
                        'SYSTEM_SCRAPE: Protecting existing artwork '
                        'association for asset "%s".',
                        asset_id
                    )
                    continue

                try:
                    directory = Path(
                        io.FileName(
                            destination,
                            isdir=True
                        ).getPathTranslated()
                    )

                    filename = text.str_to_filename_str(
                        collection.get_name()
                    )

                    if (
                        not filename
                        or filename in (".", "..")
                        or Path(filename).name != filename
                        or "/" in filename
                        or chr(92) in filename
                        or not directory.is_absolute()
                        or not directory.is_dir()
                    ):
                        raise ArtworkOwnershipError(
                            "Invalid system artwork destination."
                        )

                    translate = lambda value: (
                        io.FileName(value).getPathTranslated()
                    )

                    if existing_path and str(existing_path).strip():
                        original_local_path = translate(
                            str(existing_path)
                        )

                        if (
                            "://" not in original_local_path
                            and os.path.isabs(original_local_path)
                        ):
                            require_exclusive_collection_artwork_owner(
                                uow.conn,
                                original_local_path,
                                romcollection_id,
                                asset_id,
                                translate=translate,
                            )

                    for extension in (
                        ".png", ".jpg", ".jpeg",
                        ".gif", ".webp", ".bmp", ".mp4",
                    ):
                        candidate = directory / (
                            filename + extension
                        )

                        if not bulk_asset_extension_supported(
                            asset_id, extension
                        ):
                            continue

                        if _regular_file_info(candidate) is None:
                            continue

                        owner_id = (
                            require_exclusive_collection_artwork_owner(
                                uow.conn,
                                str(candidate),
                                romcollection_id,
                                asset_id,
                                translate=translate,
                            )
                        )

                        if candidate.is_symlink():
                            raise ArtworkOwnershipError(
                                "Symbolic link destination."
                            )

                        if candidate.exists():
                            if not candidate.is_file():
                                raise ArtworkOwnershipError(
                                    "Destination is not a regular file."
                                )

                            if candidate.stat().st_nlink != 1:
                                raise ArtworkOwnershipError(
                                    "Destination has shared hard links."
                                )

                            _regular_file_info(candidate)

                            if owner_id is None:
                                superseded = prepare_superseded_system_artwork(
                                    uow.conn,
                                    {
                                        "collection_id": romcollection_id,
                                        "asset_id": asset_id,
                                        "original_path": (
                                            str(existing_path)
                                            if existing_path is not None
                                            else ""
                                        ),
                                        "final_path": str(candidate),
                                        "overwrite": (
                                            scraper_settings.overwrite_existing_assets
                                            is True
                                        ),
                                    },
                                )

                                if superseded is None:
                                    raise ArtworkOwnershipError(
                                        "Existing unreferenced artwork."
                                    )

                                logger.info(
                                    "SYSTEM_ARTWORK: Safe alternate-extension "
                                    "destination authorized for %s: %s",
                                    asset_id,
                                    str(candidate),
                                )

                                continue

                            if (
                                not existing_path
                                or not artwork_paths_match(
                                    str(candidate),
                                    str(existing_path),
                                    translate=translate,
                                )
                            ):
                                raise ArtworkOwnershipError(
                                    "Destination differs from "
                                    "current collection artwork."
                                )

                except (ArtworkOwnershipError, OSError, ValueError) as exc:
                    ownership_conflicts += 1

                    logger.warning(
                        'SYSTEM_SCRAPE: Protecting asset "%s": %s',
                        asset_id,
                        exc
                    )

                    continue

                authorized_asset_paths[asset_id] = destination
                original_artwork[asset_id] = (
                    str(existing_path)
                    if existing_path is not None
                    else ""
                )

        logger.info(
            'SYSTEM_SCRAPE: Artwork dispatch authorized=%d '
            'protected=%d remote_enabled=%s.',
            len(authorized_asset_paths),
            protected_assets,
            remote_artwork_enabled
        )

        logger.info(
            'SYSTEM_SCRAPE: Ownership conflicts=%d.',
            ownership_conflicts
        )

        system_asset_paths = authorized_asset_paths

        selected_addon.set_scraper_settings(
            scraper_settings
        )

        logger.info(
            f'SYSTEM_SCRAPE: Starting scraper '
            f'"{selected_addon.get_name()}" for '
            f'"{collection.get_name()}".'
        )

        readiness = bulk_scrape_sessions.get_readiness()

        if readiness.get('ready') is not True:
            message = (
                readiness.get('message')
                or 'System scraping is unavailable.'
            )

            logger.warning(
                'SYSTEM_SCRAPE: Dispatch blocked: %s',
                message,
            )

            kodi.notify_warn(message)
            return

        try:
            system_operation_id = system_scrape_sessions.create(
                collection_id=romcollection_id,
                scraper_id=selected_addon.addon.get_id(),
                collection_name=collection.get_name(),
                approved_settings=selected_addon.get_settings(),
                artwork_directories=system_asset_paths,
                original_artwork=original_artwork,
            )

        except SystemScrapeSessionError as exc:
            logger.warning(
                'SYSTEM_SCRAPE: Cannot create operation: %s',
                exc
            )
            kodi.notify_warn(
                'Unable to start system scrape. '
                'Another operation may already be active.'
            )
            return

        logger.info(
            'SYSTEM_SCRAPE: Trusted operation created: '
            'operation=%s collection=%s provider=%s assets=%d.',
            system_operation_id,
            romcollection_id,
            selected_addon.addon.get_id(),
            len(system_asset_paths)
        )

        wizard_operation_owned = False

        if (
            not args.get("system_queue_id")
            and args.get("system_wizard_request_id")
            and args.get(
                "system_wizard_request_id"
            ) == kodi.get_windowprop(
                "AKL.SetupWizard.SystemScrapeRequestID"
            )
            and kodi.get_windowprop(
                "AKL.SetupWizard.SystemScrapeCollectionID"
            ) == romcollection_id
        ):

            existing_wizard_operation = kodi.get_windowprop(
                "AKL.SetupWizard.SystemScrapeOperationID"
            )

            if existing_wizard_operation:

                system_scrape_sessions.cancel(
                    system_operation_id
                )

                logger.warning(
                    "SETUP_WIZARD: Existing system operation "
                    "marker prevents replacement."
                )

                return

            try:

                kodi.set_windowprop(
                    "AKL.SetupWizard.SystemScrapeOperationID",
                    system_operation_id,
                )

                wizard_operation_owned = True

            except Exception:

                system_scrape_sessions.cancel(
                    system_operation_id
                )

                raise

        try:
            selected_addon.scrape_system(
                collection,
                collection.get_platform(),
                collection.get_name(),
                system_asset_paths,
                system_operation_id=system_operation_id
            )

        except Exception:
            logger.exception(
                'SYSTEM_SCRAPE: Provider dispatch failed: '
                'operation=%s.',
                system_operation_id
            )

            try:
                system_scrape_sessions.cancel(
                    system_operation_id
                )
            except SystemScrapeSessionError:
                logger.exception(
                    'SYSTEM_SCRAPE: Unable to release failed '
                    'dispatch operation.'
                )

            if (
                wizard_operation_owned
                and kodi.get_windowprop(
                    "AKL.SetupWizard.SystemScrapeOperationID"
                ) == system_operation_id
            ):

                active = system_scrape_sessions.snapshot()

                if (
                    active is None
                    or active["operation_id"] != system_operation_id
                ):

                    kodi.clear_windowprops([
                        "AKL.SetupWizard.SystemScrapeCollectionID",
                        "AKL.SetupWizard.SystemScrapeOperationID",
                    ])

            kodi.notify_error(
                'Unable to start system scraper.'
            )
            return

        return system_operation_id

@AppMediator.register(SCRAPE_SYSTEM_WITH_SETTINGS)
def cmd_scrape_system_with_settings(args):
    romcollection_id: str = args.get('romcollection_id')
    scraper_id: str = args.get('scraper_id')
    scraper_settings: ScraperSettings = args.get(
        'scraper_settings',
        ScraperSettings.from_addon_settings()
    )

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        addon_repository = AklAddonRepository(uow)
        collection_repository = ROMCollectionRepository(uow)

        collection = collection_repository.find_romcollection(
            romcollection_id
        )
        addon = addon_repository.find(scraper_id)

        if collection is None or addon is None:
            logger.error(
                f'SYSTEM_SCRAPE: Unable to configure system scrape for '
                f'collection "{romcollection_id}".'
            )
            return

        selected_addon = ScraperAddon(
            addon,
            scraper_settings
        )

        assets_to_scrape = g_assetFactory.get_asset_list_by_IDs(
            scraper_settings.asset_IDs_to_scrape
        )
        metadata_to_scrape = [
            constants.METADATA_DESCRIPTIONS[meta_id]
            for meta_id in scraper_settings.metadata_IDs_to_scrape
        ]

        options = collections.OrderedDict()

        options['SCRAPER_METADATA_POLICY'] = (
            kodi.translate(41115).format(
                kodi.translate(scraper_settings.scrape_metadata_policy)
            )
        )
        options['SCRAPER_ASSET_POLICY'] = (
            kodi.translate(41116).format(
                kodi.translate(scraper_settings.scrape_assets_policy)
            )
        )
        options['SCRAPER_META_TO_SCRAPE'] = (
            kodi.translate(42030).format(
                ', '.join(metadata_to_scrape)
            )
        )
        options['SCRAPER_ASSETS_TO_SCRAPE'] = (
            kodi.translate(42031).format(
                ', '.join([a.plural for a in assets_to_scrape])
            )
        )
        options['SCRAPER_OVERWRITE_META_MODE'] = (
            kodi.translate(42032).format(
                kodi.translate(42035)
                if scraper_settings.overwrite_existing_meta
                else kodi.translate(42036)
            )
        )
        options['SCRAPER_OVERWRITE_ASSETS_MODE'] = (
            kodi.translate(42033).format(
                kodi.translate(42035)
                if scraper_settings.overwrite_existing_assets
                else kodi.translate(42036)
            )
        )
        options['SCRAPE'] = kodi.translate(40881)

        dialog_title = kodi.translate(44159).format(
            collection.get_name(),
            selected_addon.get_name()
        )

        selected_option = kodi.OrdDictionaryDialog().select(
            dialog_title,
            options,
            preselect='SCRAPE'
        )

        if selected_option is None:
            logger.info(
                'SYSTEM_SCRAPE: System scrape settings cancelled.'
            )
            return

        if selected_option != 'SCRAPE':
            args['ret_cmd'] = SCRAPE_SYSTEM_WITH_SETTINGS
            AppMediator.sync_cmd(
                selected_option,
                args
            )
            return

    bulk_system_scrape_queue = args.get(
        'bulk_system_scrape_queue'
    )

    if bulk_system_scrape_queue:

        from uuid import uuid4

        from ..system_scrape_sessions import (
            system_scrape_sessions,
            system_queue_lock,
        )

        if (
            not isinstance(bulk_system_scrape_queue, list)
            or not all(
                isinstance(value, str) and value.strip()
                for value in bulk_system_scrape_queue
            )
            or not isinstance(scraper_id, str)
            or not scraper_id.strip()
        ):

            logger.warning(
                "BULK_SYSTEM_SCRAPE: Invalid queue inventory."
            )

            kodi.notify_warn(
                kodi.translate(44156)
            )

            return

        collection_ids = list(
            dict.fromkeys(bulk_system_scrape_queue)
        )

        # Review the complete bulk operation before reserving a queue.
        review_uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
        collection_names = []

        with review_uow:
            review_repository = ROMCollectionRepository(review_uow)

            for collection_id in collection_ids:
                review_collection = review_repository.find_romcollection(
                    collection_id
                )

                if review_collection is None:
                    logger.warning(
                        "BULK_SYSTEM_SCRAPE: Collection missing during review: %s",
                        collection_id,
                    )
                    kodi.notify_warn(kodi.translate(44156))
                    return

                collection_names.append(
                    review_collection.get_name()
                )

        review_lines = [
            "BULK SYSTEM SCRAPING",
            "",
            "Scraper: " + selected_addon.get_name(),
            "Selected collections: " + str(len(collection_ids)),
            "",
            "COLLECTIONS",
        ]

        review_lines.extend(
            "  " + name
            for name in sorted(
                collection_names,
                key=str.casefold,
            )
        )

        review_lines.extend([
            "",
            "METADATA",
            "Policy: " + kodi.translate(
                scraper_settings.scrape_metadata_policy
            ),
            "Overwrite existing: " + (
                "Yes" if scraper_settings.overwrite_existing_meta
                else "No"
            ),
            "",
            "Selected fields:",
        ])

        review_lines.extend(
            ["  " + name for name in metadata_to_scrape]
            or ["  None"]
        )

        review_lines.extend([
            "",
            "ARTWORK",
            "Policy: " + kodi.translate(
                scraper_settings.scrape_assets_policy
            ),
            "Overwrite existing: " + (
                "Yes" if scraper_settings.overwrite_existing_assets
                else "No"
            ),
            "",
            "Selected artwork types:",
        ])

        review_lines.extend(
            ["  " + asset.plural for asset in assets_to_scrape]
            or ["  None"]
        )

        review_lines.extend([
            "",
            "Close this review to confirm or cancel.",
        ])

        kodi.display_text_window_mono(
            "Review Bulk System Scrape",
            "\n".join(review_lines),
        )

        if not kodi.dialog_yesno(
            "Scrape system information and artwork for "
            "{} collection(s)?".format(len(collection_ids)),
            "Confirm Bulk System Scrape",
        ):
            logger.info(
                "BULK_SYSTEM_SCRAPE: User cancelled final confirmation."
            )
            return

        queue_json = json.dumps(collection_ids)

        settings_json = json.dumps(
            scraper_settings.get_data_dic()
        )

        with system_queue_lock:

            if (
                system_scrape_sessions.snapshot() is not None
                or kodi.get_windowprop(
                    "AKL.BulkSystemScrape.QueueID"
                )
                or kodi.get_windowprop(
                    "AKL.BulkSystemScrape.Queue"
                )
                or kodi.get_windowprop(
                    "AKL.BulkSystemScrape.CurrentCollectionID"
                )
                or kodi.get_windowprop(
                    "AKL.SetupWizard.SystemScrapeCollectionID"
                )
            ):

                logger.warning(
                    "BULK_SYSTEM_SCRAPE: Another system "
                    "operation or queue is already active."
                )

                kodi.notify_warn(
                    "Another system scrape is already active."
                )

                return

            queue_id = uuid4().hex

            try:

                kodi.set_windowprop(
                    "AKL.BulkSystemScrape.QueueID",
                    queue_id,
                )

                kodi.set_windowprop(
                    "AKL.BulkSystemScrape.Queue",
                    queue_json,
                )

                kodi.set_windowprop(
                    "AKL.BulkSystemScrape.ScraperID",
                    scraper_id,
                )

                kodi.set_windowprop(
                    "AKL.BulkSystemScrape.ScraperSettings",
                    settings_json,
                )

                kodi.clear_windowprops(
                    [
                        "CurrentCollectionID",
                        "CurrentOperationID",
                    ],
                    prefix="AKL.BulkSystemScrape.",
                )

                logger.info(
                    "BULK_SYSTEM_SCRAPE: Queue created "
                    "queue=%s collections=%d scraper=%s.",
                    queue_id,
                    len(collection_ids),
                    scraper_id,
                )

                AppMediator.async_cmd(
                    PROCESS_BULK_SYSTEM_SCRAPE_QUEUE,
                    {"queue_id": queue_id},
                )

            except Exception:

                logger.exception(
                    "BULK_SYSTEM_SCRAPE: Queue initialization failed."
                )

                if kodi.get_windowprop(
                    "AKL.BulkSystemScrape.QueueID"
                ) == queue_id:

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

                kodi.notify_warn(
                    kodi.translate(44156)
                )

        return

    # Re-enter SCRAPE_SYSTEM as a prepared operation so it executes rather
    # than reopening the manual settings screen.
    args['prepared_scraper_id'] = scraper_id
    args['prepared_scraper_settings'] = (
        scraper_settings.get_data_dic()
    )

    AppMediator.sync_cmd(
        SCRAPE_SYSTEM,
        args
    )

@AppMediator.register(PREPARE_WIZARD_SYSTEM_SCRAPE)
def cmd_prepare_wizard_system_scrape(args):
    romcollection_id = args.get('romcollection_id')

    logger.info(
        f'SETUP_WIZARD: Preparing system scrape settings for '
        f'collection "{romcollection_id}".'
    )

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)

        collection = collection_repository.find_romcollection(
            romcollection_id
        )

        if collection is None:
            logger.error(
                f'SETUP_WIZARD: Collection "{romcollection_id}" '
                f'was not found while preparing system scraping.'
            )
            return

        scraper_settings = ScraperSettings.from_addon_settings()

        shared_system_scraper_id = kodi.get_windowprop(
            'AKL.SetupWizard.SystemScraperID'
        )
        reuse_scraper_providers = kodi.get_windowprop(
            'AKL.SetupWizard.ReuseScraperProviders'
        )

        if (
            shared_system_scraper_id
            and reuse_scraper_providers == 'true'
        ):
            addon_repository = AklAddonRepository(uow)
            addon = addon_repository.find(
                shared_system_scraper_id
            )

            if addon is None:
                logger.error(
                    f'SETUP_WIZARD: Shared system scraper '
                    f'"{shared_system_scraper_id}" could not be found.'
                )
                return

            selected_addon = ScraperAddon(
                addon,
                scraper_settings
            )

            logger.info(
                f'SETUP_WIZARD: Reusing shared system scraper provider '
                f'"{selected_addon.get_name()}" for '
                f'"{collection.get_name()}".'
            )
        else:
            dialog_title = (
                kodi.translate(44160).format(collection.get_name())
            )

            selected_addon = _select_scraper(
                uow,
                dialog_title,
                scraper_settings
            )

            if selected_addon is None:
                logger.info(
                    'SETUP_WIZARD: System scraper preparation cancelled.'
                )
                return

            if not shared_system_scraper_id:
                kodi.set_windowprop(
                    'AKL.SetupWizard.SystemScraperID',
                    selected_addon.addon.get_id()
                )

                logger.info(
                    f'SETUP_WIZARD: Saved shared system scraper provider '
                    f'"{selected_addon.get_name()}" for this setup batch.'
                )

        shared_system_settings_json = kodi.get_windowprop(
            'AKL.SetupWizard.SystemScrapeSettings'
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
                'SETUP_WIZARD: Invalid scrape queue while advancing '
                'scrape preparation.'
            )
            scrape_queue = []

        reuse_scrape_settings = kodi.get_windowprop(
            'AKL.SetupWizard.ReuseScrapeSettings'
        )

        reuse_shared_settings = (
            reuse_scrape_settings == 'true'
        )

        if shared_system_settings_json and reuse_shared_settings:
            try:
                scraper_settings = ScraperSettings.from_settings_dict(
                    json.loads(shared_system_settings_json)
                )

                logger.info(
                    'SETUP_WIZARD: Reusing shared system scrape '
                    'settings for this setup batch.'
                )
            except (TypeError, ValueError):
                logger.warning(
                    'SETUP_WIZARD: Shared system scrape settings '
                    'were invalid. Configuring them again.'
                )
                shared_system_settings_json = ''
                scraper_settings = ScraperSettings.from_addon_settings()

        scraper_settings.asset_IDs_to_scrape = (
            selected_addon.get_supported_system_assets()
        )
        scraper_settings.metadata_IDs_to_scrape = (
            selected_addon.get_supported_metadata()
        )

        if not (
            shared_system_settings_json
            and reuse_shared_settings
        ):
            system_options = collections.OrderedDict()

            system_options['OVERWRITE_META'] = (
                kodi.translate(44129).format(
                    kodi.translate(44131)
                    if scraper_settings.overwrite_existing_meta
                    else kodi.translate(44132)
                )
            )

            system_options['OVERWRITE_ASSETS'] = (
                kodi.translate(44130).format(
                    kodi.translate(44131)
                    if scraper_settings.overwrite_existing_assets
                    else kodi.translate(44132)
                )
            )

            system_options['SAVE'] = kodi.translate(44133)

            while True:
                selected_system_option = (
                    kodi.OrdDictionaryDialog().select(
                        kodi.translate(44134).format(
                            collection.get_name()
                        ),
                        system_options,
                        preselect='SAVE'
                    )
                )

                if selected_system_option is None:
                    logger.info(
                        'SETUP_WIZARD: System scrape settings '
                        'cancelled.'
                    )
                    return

                if selected_system_option == 'OVERWRITE_META':
                    scraper_settings.overwrite_existing_meta = (
                        not scraper_settings.overwrite_existing_meta
                    )

                    system_options['OVERWRITE_META'] = (
                        kodi.translate(44129).format(
                            kodi.translate(44131)
                            if scraper_settings.overwrite_existing_meta
                            else kodi.translate(44132)
                        )
                    )
                    continue

                if selected_system_option == 'OVERWRITE_ASSETS':
                    scraper_settings.overwrite_existing_assets = (
                        not scraper_settings.overwrite_existing_assets
                    )

                    system_options['OVERWRITE_ASSETS'] = (
                        kodi.translate(44130).format(
                            kodi.translate(44131)
                            if scraper_settings.overwrite_existing_assets
                            else kodi.translate(44132)
                        )
                    )
                    continue

                if selected_system_option == 'SAVE':
                    break

            kodi.set_windowprop(
                'AKL.SetupWizard.SystemScrapeSettings',
                json.dumps(scraper_settings.get_data_dic())
            )

            logger.info(
                'SETUP_WIZARD: Saved shared system scrape settings '
                'for this setup batch.'
            )

        prepared_scrapes_json = kodi.get_windowprop(
            'AKL.SetupWizard.PreparedScrapes'
        )

        try:
            prepared_scrapes = (
                json.loads(prepared_scrapes_json)
                if prepared_scrapes_json
                else {}
            )
        except (TypeError, ValueError):
            logger.warning(
                'SETUP_WIZARD: Invalid prepared scrape data found. '
                'Starting new prepared scrape data.'
            )
            prepared_scrapes = {}

        if romcollection_id not in prepared_scrapes:
            prepared_scrapes[romcollection_id] = {}

        prepared_scrapes[romcollection_id][
            'system_scraper_id'
        ] = selected_addon.addon.get_id()

        prepared_scrapes[romcollection_id][
            'system_scraper_settings'
        ] = scraper_settings.get_data_dic()

        kodi.set_windowprop(
            'AKL.SetupWizard.PreparedScrapes',
            json.dumps(prepared_scrapes)
        )

        logger.info(
            f'SETUP_WIZARD: Saved prepared system scraper '
            f'"{selected_addon.get_name()}" for collection '
            f'"{romcollection_id}".'
        )

        logger.info(
            f'SETUP_WIZARD: Continuing to game scrape preparation '
            f'for collection "{romcollection_id}".'
        )

        AppMediator.async_cmd(
            PREPARE_WIZARD_GAME_SCRAPE,
            {'romcollection_id': romcollection_id}
        )

# -------------------------------------------------------------------------------------------------
# Start scraping
# -------------------------------------------------------------------------------------------------
@AppMediator.register(SCRAPE_ROMS)
def cmd_scrape_romcollection(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)
        collection = collection_repository.find_romcollection(romcollection_id)

        scraper_settings: ScraperSettings = ScraperSettings.from_addon_settings()

        dialog_title = kodi.translate(41124).format(collection.get_name())
        selected_addon = _select_scraper(uow, dialog_title, scraper_settings)
        if selected_addon is None:
            # >> Exits context menu
            logger.debug(
                'SCRAPE_ROMS: cmd_scrape_romcollection() '
                'Selected None. Closing context menu'
            )

            setup_wizard_collection_id = kodi.get_windowprop(
                'AKL.SetupWizard.GameScrapeCollectionID'
            )

            if setup_wizard_collection_id == romcollection_id:
                kodi.clear_windowprops([
                    'AKL.SetupWizard.GameScrapeCollectionID'
                ])

                logger.info(
                    f'SETUP_WIZARD: Cleared game scrape continuation '
                    f'marker after cancellation for collection '
                    f'"{romcollection_id}".'
                )

                return

            AppMediator.sync_cmd(
                'ROMCOLLECTION_MANAGE_ROMS',
                args
            )
            return

        scraper_settings.asset_IDs_to_scrape = selected_addon.get_supported_assets()
        scraper_settings.metadata_IDs_to_scrape = selected_addon.get_supported_metadata()

        logger.debug(f'cmd_scrape_romcollection() Selected scraper#{selected_addon.get_name()}')
        args['scraper_settings'] = scraper_settings
        args['scraper_id'] = selected_addon.addon.get_id()
        args['scraper_supported_metadata'] = selected_addon.get_supported_metadata()
        args['scraper_supported_assets'] = selected_addon.get_supported_assets()

    AppMediator.sync_cmd(SCRAPE_ROMS_WITH_SETTINGS, args)


@AppMediator.register('SCRAPE_SOURCE_ROMS')
def cmd_scrape_source(args):
    source_id: str = args['source_id'] if 'source_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        source_repository = SourcesRepository(uow)
        source = source_repository.find(source_id)

        scraper_settings: ScraperSettings = ScraperSettings.from_addon_settings()

        dialog_title = kodi.translate(41110).format(source.get_name())
        selected_addon = _select_scraper(uow, dialog_title, scraper_settings)
        if selected_addon is None:
            # >> Exits context menu
            logger.debug('SCRAPE_SOURCE_ROMS: cmd_scrape_source() Selected None. Closing context menu')
            AppMediator.sync_cmd('SOURCE_MANAGE_ROMS', args)
            return

        scraper_settings.asset_IDs_to_scrape = selected_addon.get_supported_assets()
        scraper_settings.metadata_IDs_to_scrape = selected_addon.get_supported_metadata()

        logger.debug(f'cmd_scrape_source() Selected scraper#{selected_addon.get_name()}')
        args['scraper_settings'] = scraper_settings
        args['scraper_id'] = selected_addon.addon.get_id()
        args['scraper_supported_metadata'] = selected_addon.get_supported_metadata()
        args['scraper_supported_assets'] = selected_addon.get_supported_assets()

    AppMediator.sync_cmd(SCRAPE_ROMS_WITH_SETTINGS, args)


# Scrape ROM - Select scraper to use
@AppMediator.register('SCRAPE_ROM')
def cmd_scrape_rom(args):
    rom_id: str = args['rom_id'] if 'rom_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        roms_repository = ROMsRepository(uow)
        rom = roms_repository.find_rom(rom_id)

        scraper_settings: ScraperSettings = ScraperSettings.from_addon_settings()

        dialog_title = kodi.translate(41123).format(rom.get_name())
        selected_addon = _select_scraper(uow, dialog_title, scraper_settings)
        if selected_addon is None:
            # >> Exits context menu
            logger.debug('SCRAPE_ROM: Selected None. Closing context menu')
            AppMediator.sync_cmd('EDIT_ROM', args)
            return

        scraper_settings.asset_IDs_to_scrape = selected_addon.get_supported_assets()
        scraper_settings.metadata_IDs_to_scrape = selected_addon.get_supported_metadata()

        logger.debug(f'Selected scraper#{selected_addon.get_addon_name()}')
        args['scraper_settings'] = scraper_settings
        args['scraper_id'] = selected_addon.addon.get_id()
        args['scraper_supported_metadata'] = selected_addon.get_supported_metadata()
        args['scraper_supported_assets'] = selected_addon.get_supported_assets()

    AppMediator.sync_cmd('SCRAPE_ROM_WITH_SETTINGS', args)

@AppMediator.register(PREPARE_WIZARD_GAME_SCRAPE)
def cmd_prepare_wizard_game_scrape(args):
    romcollection_id = args.get('romcollection_id')

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)
        addon_repository = AklAddonRepository(uow)

        collection = collection_repository.find_romcollection(
            romcollection_id
        )

        if collection is None:
            logger.error(
                f'SETUP_WIZARD: Collection "{romcollection_id}" '
                f'was not found while preparing game scraping.'
            )
            return

        scraper_settings = args.get('scraper_settings')

        shared_game_settings_json = kodi.get_windowprop(
            'AKL.SetupWizard.GameScrapeSettings'
        )
        reuse_scrape_settings = kodi.get_windowprop(
            'AKL.SetupWizard.ReuseScrapeSettings'
        )

        reuse_shared_settings = (
            reuse_scrape_settings == 'true'
        )

        if scraper_settings is None:
            if shared_game_settings_json and reuse_shared_settings:
                try:
                    scraper_settings = (
                        ScraperSettings.from_settings_dict(
                            json.loads(shared_game_settings_json)
                        )
                    )

                    logger.info(
                        'SETUP_WIZARD: Reusing shared game scrape '
                        'settings for this setup batch.'
                    )
                except (TypeError, ValueError):
                    logger.warning(
                        'SETUP_WIZARD: Shared game scrape settings '
                        'were invalid. Using addon defaults.'
                    )
                    shared_game_settings_json = ''
                    scraper_settings = (
                        ScraperSettings.from_addon_settings()
                    )
            else:
                scraper_settings = ScraperSettings.from_addon_settings()

            shared_game_scraper_id = kodi.get_windowprop(
                'AKL.SetupWizard.GameScraperID'
            )
            reuse_scraper_providers = kodi.get_windowprop(
                'AKL.SetupWizard.ReuseScraperProviders'
            )

            if (
                shared_game_scraper_id
                and reuse_scraper_providers == 'true'
            ):
                addon = addon_repository.find(
                    shared_game_scraper_id
                )

                if addon is None:
                    logger.error(
                        f'SETUP_WIZARD: Shared game scraper '
                        f'"{shared_game_scraper_id}" could not be found.'
                    )
                    return

                selected_addon = ScraperAddon(
                    addon,
                    scraper_settings
                )

                logger.info(
                    f'SETUP_WIZARD: Reusing shared game scraper provider '
                    f'"{selected_addon.get_name()}" for '
                    f'"{collection.get_name()}".'
                )
            else:
                dialog_title = (
                    f'Select Game Scraper - {collection.get_name()}'
                )

                selected_addon = _select_scraper(
                    uow,
                    dialog_title,
                    scraper_settings
                )

                if selected_addon is None:
                    logger.info(
                        'SETUP_WIZARD: Game scraper preparation cancelled.'
                    )
                    return

                if not shared_game_scraper_id:
                    kodi.set_windowprop(
                        'AKL.SetupWizard.GameScraperID',
                        selected_addon.addon.get_id()
                    )

                    logger.info(
                        f'SETUP_WIZARD: Saved shared game scraper provider '
                        f'"{selected_addon.get_name()}" for this setup batch.'
                    )

            supported_assets = selected_addon.get_supported_assets()
            supported_metadata = selected_addon.get_supported_metadata()

            if shared_game_settings_json and reuse_shared_settings:
                scraper_settings.asset_IDs_to_scrape = [
                    asset_id
                    for asset_id in scraper_settings.asset_IDs_to_scrape
                    if asset_id in supported_assets
                ]

                scraper_settings.metadata_IDs_to_scrape = [
                    metadata_id
                    for metadata_id
                    in scraper_settings.metadata_IDs_to_scrape
                    if metadata_id in supported_metadata
                ]
            else:
                scraper_settings.asset_IDs_to_scrape = supported_assets
                scraper_settings.metadata_IDs_to_scrape = supported_metadata

            args['scraper_settings'] = scraper_settings
            args['scraper_id'] = selected_addon.addon.get_id()
            args['scraper_supported_metadata'] = (
                selected_addon.get_supported_metadata()
            )
            args['scraper_supported_assets'] = (
                selected_addon.get_supported_assets()
            )
        else:
            addon = addon_repository.find(
                args.get('scraper_id')
            )

            if addon is None:
                logger.error(
                    'SETUP_WIZARD: Prepared game scraper '
                    'could not be found.'
                )
                return

            selected_addon = ScraperAddon(
                addon,
                scraper_settings
            )

        assets_to_scrape = (
            g_assetFactory.get_asset_list_by_IDs(
                scraper_settings.asset_IDs_to_scrape
            )
        )

        metadata_to_scrape = [
            constants.METADATA_DESCRIPTIONS[metadata_id]
            for metadata_id
            in scraper_settings.metadata_IDs_to_scrape
        ]

        options = collections.OrderedDict()

        options['SCRAPER_METADATA_POLICY'] = (
            kodi.translate(41115).format(
                kodi.translate(
                    scraper_settings.scrape_metadata_policy
                )
            )
        )
        options['SCRAPER_ASSET_POLICY'] = (
            kodi.translate(41116).format(
                kodi.translate(
                    scraper_settings.scrape_assets_policy
                )
            )
        )
        options['SCRAPER_SEARCH_TERM_MODE'] = (
            kodi.translate(41117).format(
                kodi.translate(
                    scraper_settings.search_term_mode
                )
            )
        )
        options['SCRAPER_GAME_SELECTION_MODE'] = (
            kodi.translate(41118).format(
                kodi.translate(
                    scraper_settings.game_selection_mode
                )
            )
        )
        options['SCRAPER_ASSET_SELECTION_MODE'] = (
            kodi.translate(41119).format(
                kodi.translate(
                    scraper_settings.asset_selection_mode
                )
            )
        )
        options['SCRAPER_META_TO_SCRAPE'] = (
            kodi.translate(42030).format(
                ', '.join(metadata_to_scrape)
            )
        )
        options['SCRAPER_ASSETS_TO_SCRAPE'] = (
            kodi.translate(42031).format(
                ', '.join([
                    asset.plural
                    for asset in assets_to_scrape
                ])
            )
        )
        options['SCRAPER_OVERWRITE_META_MODE'] = (
            kodi.translate(42032).format(
                kodi.translate(
                    42035
                    if scraper_settings.overwrite_existing_meta
                    else 42036
                )
            )
        )
        options['SCRAPER_OVERWRITE_ASSETS_MODE'] = (
            kodi.translate(42033).format(
                kodi.translate(
                    42035
                    if scraper_settings.overwrite_existing_assets
                    else 42036
                )
            )
        )
        options['SCRAPER_IGNORE_TITLES_MODE'] = (
            kodi.translate(42034).format(
                kodi.translate(
                    42035
                    if scraper_settings.ignore_scrap_title
                    else 42036
                )
            )
        )

        options['SAVE'] = 'Save Settings'

        dialog_title = (
            f'Game Scrape Settings - '
            f'{collection.get_name()} - '
            f'{selected_addon.get_name()}'
        )

        if shared_game_settings_json and reuse_shared_settings:
            logger.info(
                'SETUP_WIZARD: Reusing shared game scrape settings '
                f'for "{collection.get_name()}"; skipping settings dialog.'
            )
            selected_option = 'SAVE'
        else:
            selected_option = kodi.OrdDictionaryDialog().select(
                dialog_title,
                options,
                preselect='SAVE'
            )

            if selected_option is None:
                logger.info(
                    'SETUP_WIZARD: Game scrape settings '
                    'preparation cancelled.'
                )
                return

            if selected_option != 'SAVE':
                args['ret_cmd'] = PREPARE_WIZARD_GAME_SCRAPE
                AppMediator.sync_cmd(
                    selected_option,
                    args
                )
                return

        logger.info(
            f'SETUP_WIZARD: Game scrape settings prepared for '
            f'"{collection.get_name()}" using scraper '
            f'"{selected_addon.get_name()}".'
        )

        prepared_scrapes_json = kodi.get_windowprop(
            'AKL.SetupWizard.PreparedScrapes'
        )

        try:
            prepared_scrapes = (
                json.loads(prepared_scrapes_json)
                if prepared_scrapes_json
                else {}
            )
        except (TypeError, ValueError):
            logger.warning(
                'SETUP_WIZARD: Invalid prepared scrape data found. '
                'Starting new prepared scrape data.'
            )
            prepared_scrapes = {}

        if romcollection_id not in prepared_scrapes:
            prepared_scrapes[romcollection_id] = {}

        prepared_scrapes[romcollection_id][
            'game_scraper_id'
        ] = args.get('scraper_id')

        prepared_scrapes[romcollection_id][
            'game_scraper_settings'
        ] = scraper_settings.get_data_dic()

        kodi.set_windowprop(
            'AKL.SetupWizard.GameScrapeSettings',
            json.dumps(scraper_settings.get_data_dic())
        )

        logger.info(
            'SETUP_WIZARD: Saved shared game scrape settings '
            'for this setup batch.'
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
                'SETUP_WIZARD: Invalid scrape queue while advancing '
                'scrape preparation.'
            )
            scrape_queue = []

        reuse_scraper_providers = kodi.get_windowprop(
            'AKL.SetupWizard.ReuseScraperProviders'
        )

        if not reuse_scraper_providers and len(scrape_queue) > 1:
            reuse_providers = kodi.dialog_yesno(
                kodi.translate(44135),
                kodi.translate(44137)
            )

            kodi.set_windowprop(
                'AKL.SetupWizard.ReuseScraperProviders',
                'true' if reuse_providers else 'false'
            )

            logger.info(
                f'SETUP_WIZARD: Reuse scraper providers for batch: '
                f'{reuse_providers}.'
            )

        reuse_scrape_settings = kodi.get_windowprop(
            'AKL.SetupWizard.ReuseScrapeSettings'
        )

        if not reuse_scrape_settings and len(scrape_queue) > 1:
            reuse_settings = kodi.dialog_yesno(
                kodi.translate(44136),
                kodi.translate(44137)
            )

            kodi.set_windowprop(
                'AKL.SetupWizard.ReuseScrapeSettings',
                'true' if reuse_settings else 'false'
            )

            logger.info(
                f'SETUP_WIZARD: Reuse scrape settings for batch: '
                f'{reuse_settings}.'
            )

        kodi.set_windowprop(
            'AKL.SetupWizard.PreparedScrapes',
            json.dumps(prepared_scrapes)
        )

        logger.info(
            f'SETUP_WIZARD: Saved prepared game scrape settings '
            f'for collection "{romcollection_id}".'
        )

        logger.info(
            f'SETUP_WIZARD: Prepared game scraper settings: '
            f'{scraper_settings.get_data_dic()}'
        )

        prepare_index_str = kodi.get_windowprop(
            'AKL.SetupWizard.PrepareIndex'
        )

        try:
            prepare_index = int(prepare_index_str)
        except (TypeError, ValueError):
            prepare_index = 0

        prepare_index += 1

        kodi.set_windowprop(
            'AKL.SetupWizard.PrepareIndex',
            str(prepare_index)
        )

        if prepare_index < len(scrape_queue):
            next_collection_id = scrape_queue[prepare_index]

            logger.info(
                f'SETUP_WIZARD: Advancing scrape preparation to '
                f'collection {prepare_index + 1} of '
                f'{len(scrape_queue)}: "{next_collection_id}".'
            )

            AppMediator.async_cmd(
                PREPARE_WIZARD_SYSTEM_SCRAPE,
                {
                    'romcollection_id': next_collection_id
                }
            )
            return

        logger.info(
            f'SETUP_WIZARD: Scrape preparation complete for '
            f'{len(scrape_queue)} queued collection(s).'
        )

        kodi.clear_windowprops([
            'AKL.SetupWizard.PrepareIndex'
        ])

        kodi.dialog_OK(
            kodi.translate(44138),
            kodi.translate(44139)
        )

        logger.info(
            'SETUP_WIZARD: All scrape preparation is complete. '
            'Starting queued scraping.'
        )

        AppMediator.async_cmd(
            'PROCESS_SCRAPE_QUEUE',
            {}
        )

@AppMediator.register(SCRAPE_PREPARED_WIZARD_GAMES)
def cmd_scrape_prepared_wizard_games(args):
    romcollection_id = args.get('romcollection_id')

    if not romcollection_id:
        logger.warning(
            'SETUP_WIZARD: No collection ID supplied for '
            'prepared game scrape.'
        )
        return

    prepared_scrapes_json = kodi.get_windowprop(
        'AKL.SetupWizard.PreparedScrapes'
    )

    try:
        prepared_scrapes = (
            json.loads(prepared_scrapes_json)
            if prepared_scrapes_json
            else {}
        )
    except (TypeError, ValueError):
        logger.warning(
            'SETUP_WIZARD: Invalid prepared scrape data while '
            'starting prepared game scrape.'
        )
        return

    prepared_scrape = prepared_scrapes.get(
        romcollection_id,
        {}
    )

    scraper_id = prepared_scrape.get(
        'game_scraper_id'
    )
    settings_dic = prepared_scrape.get(
        'game_scraper_settings'
    )

    if not scraper_id or not settings_dic:
        logger.warning(
            f'SETUP_WIZARD: Prepared game scrape data is incomplete '
            f'for collection "{romcollection_id}".'
        )
        return

    scraper_settings = ScraperSettings.from_settings_dict(
        settings_dic
    )

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        addon_repository = AklAddonRepository(uow)
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)

        collection = collection_repository.find_romcollection(
            romcollection_id
        )

        if collection is None:
            logger.warning(
                f'SETUP_WIZARD: Collection "{romcollection_id}" '
                f'was not found for prepared game scrape.'
            )
            return

        addon = addon_repository.find(
            scraper_id
        )

        if addon is None:
            logger.warning(
                f'SETUP_WIZARD: Prepared game scraper '
                f'"{scraper_id}" was not found.'
            )
            return

        selected_addon = ScraperAddon(
            addon,
            scraper_settings
        )

        sources = source_repository.find_sources_by_collection(
            romcollection_id
        )

        for source in sources:
            _check_unset_asset_dirs(
                source.get_asset_paths(),
                scraper_settings
            )

    logger.info(
        f'SETUP_WIZARD: Starting prepared game scrape for '
        f'"{collection.get_name()}" using scraper '
        f'"{selected_addon.get_name()}".'
    )

    selected_addon.set_scraper_settings(
        scraper_settings
    )

    kodi.notify(
        kodi.translate(40979)
    )

    selected_addon.scrape(
        collection
    )

@AppMediator.register(SCRAPE_ROMS_WITH_SETTINGS)
def cmd_scrape_roms_in_collection_or_source(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    source_id: str = args['source_id'] if 'source_id' in args else None
    scraper_id: str = args['scraper_id'] if 'scraper_id' in args else None
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    logger.info(f'cmd_scrape_roms_in_collection_or_source(): SourceID {source_id}, CollectionID {romcollection_id}')
    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        addon_repository = AklAddonRepository(uow)
        collection_repository = ROMCollectionRepository(uow)
        source_repository = SourcesRepository(uow)

        collection = collection_repository.find_romcollection(romcollection_id)
        source = source_repository.find(source_id)
        addon = addon_repository.find(scraper_id)
        selected_addon = ScraperAddon(addon, scraper_settings)

        assets_to_scrape = g_assetFactory.get_asset_list_by_IDs(scraper_settings.asset_IDs_to_scrape)
        metadata_to_scrape = [constants.METADATA_DESCRIPTIONS[meta_id] for meta_id in scraper_settings.metadata_IDs_to_scrape]

        options = collections.OrderedDict()
        options['SCRAPER_METADATA_POLICY'] = kodi.translate(41115).format(kodi.translate(scraper_settings.scrape_metadata_policy))
        options['SCRAPER_ASSET_POLICY'] = kodi.translate(41116).format(kodi.translate(scraper_settings.scrape_assets_policy))
        options['SCRAPER_SEARCH_TERM_MODE'] = kodi.translate(41117).format(kodi.translate(scraper_settings.search_term_mode))
        options['SCRAPER_GAME_SELECTION_MODE'] = kodi.translate(41118).format(kodi.translate(scraper_settings.game_selection_mode))
        options['SCRAPER_ASSET_SELECTION_MODE'] = kodi.translate(41119).format(kodi.translate(scraper_settings.asset_selection_mode))
        options['SCRAPER_META_TO_SCRAPE'] = kodi.translate(42030).format(', '.join(metadata_to_scrape))
        options['SCRAPER_ASSETS_TO_SCRAPE'] = kodi.translate(42031).format(', '.join([a.plural for a in assets_to_scrape]))
        options['SCRAPER_OVERWRITE_META_MODE'] = kodi.translate(42032).format(kodi.translate(42035) if scraper_settings.overwrite_existing_meta else kodi.translate(42036))
        options['SCRAPER_OVERWRITE_ASSETS_MODE'] = kodi.translate(42033).format(kodi.translate(42035) if scraper_settings.overwrite_existing_assets else kodi.translate(42036))
        options['SCRAPER_IGNORE_TITLES_MODE'] = kodi.translate(42034).format(kodi.translate(42035) if scraper_settings.ignore_scrap_title else kodi.translate(42036))
        options['SCRAPE'] = kodi.translate(40881)

        dialog_title = kodi.translate(41000 if source is None else 41111).format(
            collection.get_name() if collection is not None else source.get_name(),
            selected_addon.get_name())
        selected_option = kodi.OrdDictionaryDialog().select(dialog_title, options, preselect='SCRAPE')
        if selected_option is None:
            logger.debug('cmd_scrape_roms_in_collection_or_source() Selected None. Closing context menu')
            del args['scraper_settings']
            ret_cmd = 'SCRAPE_ROMS' if collection is not None else 'SCRAPE_SOURCE_ROMS'
            AppMediator.sync_cmd(ret_cmd, args)
            return

        if selected_option != 'SCRAPE':
            args['ret_cmd'] = SCRAPE_ROMS_WITH_SETTINGS
            AppMediator.sync_cmd(selected_option, args)
            return

        if not source:
            sources = source_repository.find_sources_by_collection(romcollection_id)
            for source in sources:
                _check_unset_asset_dirs(source.get_asset_paths(), scraper_settings)
        else:
            _check_unset_asset_dirs(source.get_asset_paths(), scraper_settings)

    selected_addon.set_scraper_settings(scraper_settings)
    kodi.notify(kodi.translate(40979))
    entity = collection if collection else source

    selected_addon.scrape(entity)


# Scrape ROM - Apply settings and run scrape action
@AppMediator.register('SCRAPE_ROM_WITH_SETTINGS')
def cmd_scrape_rom_with_settings(args):
    rom_id: str = args['rom_id'] if 'rom_id' in args else None
    scraper_id: str = args['scraper_id'] if 'scraper_id' in args else None
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        addon_repository = AklAddonRepository(uow)
        roms_repository = ROMsRepository(uow)

        rom = roms_repository.find_rom(rom_id)
        addon = addon_repository.find(scraper_id)
        selected_addon = ScraperAddon(addon, scraper_settings)

        assets_to_scrape = g_assetFactory.get_asset_list_by_IDs(scraper_settings.asset_IDs_to_scrape)
        metadata_to_scrape = [constants.METADATA_DESCRIPTIONS[meta_id] for meta_id in scraper_settings.metadata_IDs_to_scrape]

        options = collections.OrderedDict()
        options['SCRAPER_METADATA_POLICY'] = kodi.translate(41115).format(kodi.translate(scraper_settings.scrape_metadata_policy))
        options['SCRAPER_ASSET_POLICY'] = kodi.translate(41116).format(kodi.translate(scraper_settings.scrape_assets_policy))
        options['SCRAPER_SEARCH_TERM_MODE'] = kodi.translate(41117).format(kodi.translate(scraper_settings.search_term_mode))
        options['SCRAPER_GAME_SELECTION_MODE'] = kodi.translate(41118).format(kodi.translate(scraper_settings.game_selection_mode))
        options['SCRAPER_ASSET_SELECTION_MODE'] = kodi.translate(41119).format(kodi.translate(scraper_settings.asset_selection_mode))
        options['SCRAPER_META_TO_SCRAPE'] = kodi.translate(42030).format(', '.join(metadata_to_scrape))
        options['SCRAPER_ASSETS_TO_SCRAPE'] = kodi.translate(42031).format(', '.join([a.plural for a in assets_to_scrape]))
        options['SCRAPER_OVERWRITE_META_MODE'] = kodi.translate(42032).format(kodi.translate(42035) if scraper_settings.overwrite_existing_meta else kodi.translate(42036))
        options['SCRAPER_OVERWRITE_ASSETS_MODE'] = kodi.translate(42033).format(kodi.translate(42035) if scraper_settings.overwrite_existing_assets else kodi.translate(42036))
        options['SCRAPER_IGNORE_TITLES_MODE'] = kodi.translate(42034).format(kodi.translate(42035) if scraper_settings.ignore_scrap_title else kodi.translate(42036))
        options['SCRAPE'] = kodi.translate(40881)

        s = kodi.translate(41112).format(rom.get_name(),selected_addon.get_name())
        selected_option = kodi.OrdDictionaryDialog().select(s, options, preselect='SCRAPE')
        if selected_option is None:
            logger.debug('cmd_scrape_rom_with_settings() Selected None. Closing context menu')
            del args['scraper_settings']
            AppMediator.sync_cmd('SCRAPE_ROM', args)
            return

        if selected_option != 'SCRAPE':
            args['ret_cmd'] = 'SCRAPE_ROM_WITH_SETTINGS'
            AppMediator.sync_cmd(selected_option, args)
            return

        # check asset dirs
        source = None
        if rom.get_scanned_by():
            source_repository = SourcesRepository(uow)
            source = source_repository.find(rom.get_scanned_by())

        fallback_asset_paths = g_assetFactory.get_rom_asset_paths(source=source)
        rom.update_missing_asset_paths(fallback_asset_paths)

        _check_unset_asset_dirs(rom.get_asset_paths(), scraper_settings)

        # >> Execute scraper
        selected_addon.set_scraper_settings(scraper_settings)
        kodi.notify(kodi.translate(40979))
        selected_addon.scrape(rom)


@AppMediator.register('SCRAPE_ROM_METADATA')
def cmd_scrape_rom_metadata(args):
    rom_id: str = args['rom_id'] if 'rom_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        roms_repository = ROMsRepository(uow)
        rom = roms_repository.find_rom(rom_id)

        scraper_settings = ScraperSettings().from_addon_settings()
        scraper_settings.scrape_metadata_policy = constants.SCRAPE_POLICY_SCRAPE_ONLY
        scraper_settings.scrape_assets_policy = constants.SCRAPE_ACTION_NONE
        scraper_settings.search_term_mode = constants.SCRAPE_MANUAL
        scraper_settings.game_selection_mode = constants.SCRAPE_MANUAL
        scraper_settings.overwrite_existing_meta = True

        selected_addon = _select_scraper(uow, kodi.translate(41122), scraper_settings)
        if selected_addon is None:
            # >> Exits context menu
            logger.debug('SCRAPE_ROM_METADATA: Selected None. Closing context menu')
            AppMediator.sync_cmd('ROM_EDIT_METADATA', args)
            return

        logger.debug(f'SCRAPE_ROM_METADATA: Selected scraper#{selected_addon.get_name()}')
        scraper_settings.metadata_IDs_to_scrape = selected_addon.get_supported_metadata()

        options = collections.OrderedDict()
        for metadata_id in constants.METADATA_IDS:
            if selected_addon.is_metadata_supported(metadata_id):
                options[metadata_id] = constants.METADATA_DESCRIPTIONS[metadata_id]

        selected_options = kodi.MultiSelectDialog().select(kodi.translate(41113), options, preselected=scraper_settings.metadata_IDs_to_scrape, allow_select_all_none=True)

        if not selected_options:
            AppMediator.sync_cmd('ROM_EDIT_METADATA', args)
            return

        scraper_settings.metadata_IDs_to_scrape = selected_options

        # check asset dirs
        source = None
        if rom.get_scanned_by():
            source_repository = SourcesRepository(uow)
            source = source_repository.find(rom.get_scanned_by())

        fallback_asset_paths = g_assetFactory.get_rom_asset_paths(source=source)
        rom.update_missing_asset_paths(fallback_asset_paths)

        _check_unset_asset_dirs(rom.get_asset_paths(), scraper_settings)

    # >> Execute scraper
    selected_addon.set_scraper_settings(scraper_settings)
    kodi.notify(kodi.translate(40979))
    selected_addon.scrape(rom)


@AppMediator.register('SCRAPE_ROM_ASSET')
def cmd_scrape_rom_asset(args):
    rom_id: str = args['rom_id'] if 'rom_id' in args else None
    asset_id: str = args['selected_asset'] if 'selected_asset' in args else None

    asset_to_scrape = g_assetFactory.get_asset_info(asset_id)

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        roms_repository = ROMsRepository(uow)
        rom = roms_repository.find_rom(rom_id)

        scraper_settings = ScraperSettings()
        scraper_settings.scrape_assets_policy = constants.SCRAPE_POLICY_SCRAPE_ONLY
        scraper_settings.scrape_metadata_policy = constants.SCRAPE_ACTION_NONE
        scraper_settings.search_term_mode = constants.SCRAPE_MANUAL
        scraper_settings.game_selection_mode = constants.SCRAPE_MANUAL
        scraper_settings.asset_selection_mode = constants.SCRAPE_MANUAL
        scraper_settings.asset_IDs_to_scrape = [asset_id]
        scraper_settings.overwrite_existing_assets = True

        selected_addon = _select_scraper(uow, kodi.translate(41121).format(asset_to_scrape.name), scraper_settings)
        if selected_addon is None:
            # >> Exits context menu
            logger.debug('SCRAPE_ROM_ASSET: cmd_scrape_rom_asset() Selected None. Closing context menu')
            AppMediator.sync_cmd('ROM_EDIT_ASSETS', args)
            return

        # check asset dirs
        source = None
        if rom.get_scanned_by():
            source_repository = SourcesRepository(uow)
            source = source_repository.find(rom.get_scanned_by())

        fallback_asset_paths = g_assetFactory.get_rom_asset_paths(source=source)
        rom.update_missing_asset_paths(fallback_asset_paths)

        _check_unset_asset_dirs(rom.get_asset_paths(), scraper_settings)

    # >> Execute scraper
    logger.debug(f'SCRAPE_ROM_ASSET: Selected scraper#{selected_addon.get_name()}')

    kodi.notify(kodi.translate(40979))
    selected_addon.scrape(rom)


@AppMediator.register('SCRAPE_ROM_ASSETS')
def cmd_scrape_rom_assets(args):
    rom_id: str = args['rom_id'] if 'rom_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        roms_repository = ROMsRepository(uow)
        rom = roms_repository.find_rom(rom_id)

        scraper_settings = ScraperSettings.from_addon_settings()
        scraper_settings.scrape_assets_policy = constants.SCRAPE_POLICY_SCRAPE_ONLY
        scraper_settings.scrape_metadata_policy = constants.SCRAPE_ACTION_NONE
        scraper_settings.search_term_mode = constants.SCRAPE_MANUAL
        scraper_settings.asset_selection_mode = constants.SCRAPE_MANUAL

        selected_addon = _select_scraper(uow, kodi.translate(41120), scraper_settings)
        if selected_addon is None:
            # >> Exits context menu
            logger.debug('SCRAPE_ROM_ASSETS: Selected None. Closing context menu')
            AppMediator.sync_cmd('ROM_EDIT_ASSETS', args)
            return

        logger.debug('SCRAPE_ROM_ASSETS: Selected scraper#{}'.format(selected_addon.get_name()))
        scraper_settings.asset_IDs_to_scrape = selected_addon.get_supported_assets()

        asset_options = g_assetFactory.get_all()
        options = collections.OrderedDict()
        for asset_option in asset_options:
            if selected_addon.is_asset_supported(asset_option.id):
                options[asset_option.id] = kodi.translate(asset_option.name_id)

        selected_options = kodi.MultiSelectDialog().select(
            kodi.translate(41114), options, preselected=scraper_settings.asset_IDs_to_scrape, allow_select_all_none=True)

        if not selected_options:
            AppMediator.sync_cmd('ROM_EDIT_ASSETS', args)
            return

        scraper_settings.asset_IDs_to_scrape = selected_options

        scraper_settings.overwrite_existing_assets = kodi.dialog_yesno(kodi.translate(41061))

        # check asset dirs
        source = None
        if rom.get_scanned_by():
            source_repository = SourcesRepository(uow)
            source = source_repository.find(rom.get_scanned_by())

        fallback_asset_paths = g_assetFactory.get_rom_asset_paths(source=source)
        rom.update_missing_asset_paths(fallback_asset_paths)

        _check_unset_asset_dirs(rom.get_asset_paths(), scraper_settings)

    selected_addon.set_scraper_settings(scraper_settings)
    kodi.notify(kodi.translate(40979))
    # >> Execute scraper
    selected_addon.scrape(rom)


# -------------------------------------------------------------------------------------------------
# Scraper settings configuration
# -------------------------------------------------------------------------------------------------
@AppMediator.register('SCRAPER_METADATA_POLICY')
def cmd_configure_scraper_metadata_policy(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    options = collections.OrderedDict()
    options[constants.SCRAPE_ACTION_NONE] = kodi.translate(constants.SCRAPE_ACTION_NONE)
    options[constants.SCRAPE_POLICY_TITLE_ONLY] = kodi.translate(constants.SCRAPE_POLICY_TITLE_ONLY)
    options[constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE] = kodi.translate(constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE)
    options[constants.SCRAPE_POLICY_SCRAPE_ONLY] = kodi.translate(constants.SCRAPE_POLICY_SCRAPE_ONLY)

    s = kodi.translate(41115).format(kodi.translate(scraper_settings.scrape_metadata_policy))
    selected_option = kodi.OrdDictionaryDialog().select(s, options, preselect=scraper_settings.scrape_metadata_policy)

    if selected_option is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.scrape_metadata_policy = selected_option
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)
    return


@AppMediator.register('SCRAPER_ASSET_POLICY')
def cmd_configure_scraper_asset_policy(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    options = collections.OrderedDict()
    options[constants.SCRAPE_ACTION_NONE] = kodi.translate(constants.SCRAPE_ACTION_NONE)
    options[constants.SCRAPE_POLICY_LOCAL_ONLY] = kodi.translate(constants.SCRAPE_POLICY_LOCAL_ONLY)
    options[constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE] = kodi.translate(constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE)
    options[constants.SCRAPE_POLICY_SCRAPE_ONLY] = kodi.translate(constants.SCRAPE_POLICY_SCRAPE_ONLY)

    s = kodi.translate(41116).format(kodi.translate(scraper_settings.scrape_assets_policy))
    selected_option = kodi.OrdDictionaryDialog().select(s, options, preselect=scraper_settings.scrape_assets_policy)

    if selected_option is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.scrape_assets_policy = selected_option
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)


@AppMediator.register('SCRAPER_SEARCH_TERM_MODE')
def cmd_configure_scraper_search_term_mode(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    options = collections.OrderedDict()
    options[constants.SCRAPE_MANUAL] = kodi.translate(constants.SCRAPE_MANUAL)
    options[constants.SCRAPE_AUTOMATIC] = kodi.translate(constants.SCRAPE_AUTOMATIC)
    s = kodi.translate(41117).format(kodi.translate(scraper_settings.search_term_mode))
    selected_option = kodi.OrdDictionaryDialog().select(s, options, preselect=scraper_settings.search_term_mode)

    if selected_option is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.search_term_mode = selected_option
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)
    return


@AppMediator.register('SCRAPER_GAME_SELECTION_MODE')
def cmd_configure_scraper_game_selection_mode(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    options = collections.OrderedDict()
    options[constants.SCRAPE_MANUAL] = kodi.translate(constants.SCRAPE_MANUAL)
    options[constants.SCRAPE_AUTOMATIC] = kodi.translate(constants.SCRAPE_AUTOMATIC)
    s = kodi.translate(41118).format(kodi.translate(scraper_settings.game_selection_mode))
    selected_option = kodi.OrdDictionaryDialog().select(s, options, preselect=scraper_settings.game_selection_mode)

    if selected_option is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.game_selection_mode = selected_option
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)
    return


@AppMediator.register('SCRAPER_ASSET_SELECTION_MODE')
def cmd_configure_scraper_asset_selection_mode(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()

    options = collections.OrderedDict()
    options[constants.SCRAPE_MANUAL] = kodi.translate(constants.SCRAPE_MANUAL)
    options[constants.SCRAPE_AUTOMATIC] = kodi.translate(constants.SCRAPE_AUTOMATIC)
    s = kodi.translate(41119).format(kodi.translate(scraper_settings.asset_selection_mode))
    selected_option = kodi.OrdDictionaryDialog().select(s, options, preselect=scraper_settings.asset_selection_mode)

    if selected_option is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.asset_selection_mode = selected_option
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)
    return


@AppMediator.register('SCRAPER_META_TO_SCRAPE')
def cmd_configure_scraper_metadata_to_scrape(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()
    scraper_supported_metadata: list = args['scraper_supported_metadata'] if 'scraper_supported_metadata' in args else []

    options = collections.OrderedDict()
    for metadata_id in constants.METADATA_IDS:
        if scraper_supported_metadata is None or metadata_id in scraper_supported_metadata:
            options[metadata_id] = constants.METADATA_DESCRIPTIONS[metadata_id]

    selected_options = kodi.MultiSelectDialog().select(kodi.translate(41113), options, preselected=scraper_settings.metadata_IDs_to_scrape, allow_select_all_none=True)

    if selected_options is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.metadata_IDs_to_scrape = selected_options
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)
    return


@AppMediator.register('SCRAPER_ASSETS_TO_SCRAPE')
def cmd_configure_scraper_assets_to_scrape(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()
    supported_assets: list = args['scraper_supported_assets'] if 'scraper_supported_assets' in args else []

    asset_options = g_assetFactory.get_all()
    options = collections.OrderedDict()
    for asset_option in asset_options:
        if supported_assets is None or asset_option.id in supported_assets:
            options[asset_option.id] = kodi.translate(asset_option.name_id)

    selected_options = kodi.MultiSelectDialog().select(kodi.translate(41114), options, preselected=scraper_settings.asset_IDs_to_scrape, allow_select_all_none=True)

    if selected_options is None:
        AppMediator.sync_cmd(args['ret_cmd'], args)
        return

    scraper_settings.asset_IDs_to_scrape = selected_options
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)
    return


@AppMediator.register('SCRAPER_OVERWRITE_META_MODE')
def cmd_configure_scraper_overwrite_meta_mode(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()
    scraper_settings.overwrite_existing_meta = not scraper_settings.overwrite_existing_meta
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)


@AppMediator.register('SCRAPER_OVERWRITE_ASSETS_MODE')
def cmd_configure_scraper_overwrite_assets_mode(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()
    scraper_settings.overwrite_existing_assets = not scraper_settings.overwrite_existing_assets
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)


@AppMediator.register('SCRAPER_IGNORE_TITLES_MODE')
def cmd_configure_scraper_ignore_mode(args):
    scraper_settings: ScraperSettings = args['scraper_settings'] if 'scraper_settings' in args else ScraperSettings.from_addon_settings()
    scraper_settings.ignore_scrap_title = not scraper_settings.ignore_scrap_title
    args['scraper_settings'] = scraper_settings
    AppMediator.sync_cmd(args['ret_cmd'], args)


def _select_scraper(uow: UnitOfWork, title: str, scraper_settings: ScraperSettings) -> ScraperAddon:
    selected_addon = None
    repository = AklAddonRepository(uow)
    addons = repository.find_all_scraper_addons()

    # --- Make a menu list of available metadata scrapers ---
    options = {}
    for addon in addons:
        scraper_addon = ScraperAddon(addon, scraper_settings)
        if scraper_addon.settings_are_applicable():
            options[scraper_addon] = addon.get_name()

    selected_addon: ScraperAddon = kodi.OrdDictionaryDialog().select(title, options)
    return selected_addon


def _check_unset_asset_dirs(asset_paths: typing.List[AssetPath], scraper_settings: ScraperSettings) -> bool:
    logger.debug('_check_launcher_unset_asset_sdirs() ...')

    unconfigured_name_list = []
    not_existing_list: typing.List[AssetPath] = []
    enabled_asset_list = []
    for asset_id in scraper_settings.asset_IDs_to_scrape:
        rom_asset = g_assetFactory.get_asset_info(asset_id)
        asset_path = next((ap for ap in asset_paths if ap.asset_info.id == rom_asset.id), None)

        if asset_path is None:
            logger.debug(f'Directory not set. Asset "{rom_asset}" will be disabled')
            unconfigured_name_list.append(rom_asset.name)
        elif not asset_path.get_path_FN().exists():
            logger.debug(f'Directory not existing. If not created asset "{rom_asset}" will be disabled')
            not_existing_list.append(asset_path)
        else:
            enabled_asset_list.append(rom_asset.id)

    if not_existing_list:
        not_existing_names = ', '.join([n.get_asset_info().name for n in not_existing_list])
        msg = kodi.translate(41198).format(not_existing_names)
        logger.debug(msg)
        if kodi.dialog_yesno(msg):
            for ap in not_existing_list:
                ap.get_path_FN().makedirs()
                enabled_asset_list.append(ap.get_asset_info().id)
        else:
            unconfigured_name_list.extend([ap.get_asset_info().name for ap in not_existing_list])

    scraper_settings.asset_IDs_to_scrape = enabled_asset_list
    if unconfigured_name_list:
        unconfigured_asset_srt = ', '.join(unconfigured_name_list)
        msg = kodi.translate(41149).format(unconfigured_asset_srt)
        logger.debug(msg)
        kodi.dialog_OK(msg)
        return False
    return True
