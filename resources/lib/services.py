import threading



import logging



import sys



import json



import os



import re







import xbmcvfs







from datetime import datetime



from distutils.version import LooseVersion







import xbmc







from resources.lib import globals



from resources.lib.repositories import UnitOfWork



from resources.lib.webservice import WebService
from resources.lib.bulk_scrape_sessions import bulk_scrape_sessions
from resources.lib.bulk_scrape_startup import (
    reconcile_startup_recovery,
    initialize_startup_recovery,
)



from resources.lib.commands.mediator import AppMediator



import resources.lib.commands







from akl.utils import io, kodi



from akl import settings







logger = logging.getLogger(__name__)











def _verify_managed_steam_launch_ack(addon_data_dir, launch_id, rom_id):


    """Check whether managed Steam launch bookkeeping completed."""


    if not isinstance(addon_data_dir, str) or not addon_data_dir.strip():


        return False





    if not isinstance(launch_id, str) or not re.fullmatch(


        r"[A-Za-z0-9_-]{1,128}", launch_id


    ):


        return False





    if not isinstance(rom_id, str) or not rom_id:


        return False





    path = os.path.join(


        addon_data_dir,


        "managed_launch_ack_{}.json".format(launch_id)


    )





    try:


        with open(path, "r", encoding="utf-8-sig") as handle:


            payload = json.load(handle)


    except (OSError, ValueError, UnicodeError):


        return False





    return (


        isinstance(payload, dict)


        and payload.get("launch_id") == launch_id


        and payload.get("rom_id") == rom_id


        and payload.get("status") == "complete"


    )








class AppService(object):







    def __init__(self):







        threading.Thread.name = 'akl'







        globals.g_bootstrap_instances()







        self.queue = []



        self.monitor = AppMonitor(addon_id=globals.addon_id, action=self.queue.append)







    def _execute_service_actions(self, action_data):



        cmd = action_data['action']



        args = action_data['data']



        if cmd == 'MANAGED_ROM_WAS_LAUNCHED':
            args = dict(args)
            args['_service_monitor'] = self.monitor

        AppMediator.sync_cmd(cmd, args)







    def run(self):



        kodi.set_windowprop('akl_server_state', 'STARTING')
        bulk_scrape_sessions.set_readiness(
            False,
            "Bulk storage startup checks are pending."
        )



        os_name = io.is_which_os()







        # --- Some debug stuff for development ---



        logger.info('------------ Called Advanced Kodi Launcher : Service ------------')



        logger.debug(f'sys.platform   "{sys.platform}"')



        logger.debug(f'OS             "{os_name}"')



        logger.debug('Python version "' + sys.version.replace('\n', '') + '"')



        logger.debug(f'addon.id       "{globals.addon_id}"')



        logger.debug(f'addon.version  "{globals.addon_version}"')



        logger.debug("Starting AKL service")







        database_path = (
            globals.g_PATHS.DATABASE_FILE_PATH.getPathTranslated()
        )

        from resources.lib.startup_view_sync import StartupViewSync

        view_sync = StartupViewSync(
            globals.g_PATHS.ADDON_DATA_DIR.getPathTranslated()
        )

        recovery = reconcile_startup_recovery(database_path)

        maintenance_allowed = (
            recovery.get("maintenance_allowed") is True
        )

        migration_failed = False

        logger.info(
            "BULK_RECOVERY: Startup status=%s; %s",
            recovery.get("status"),
            recovery.get("message"),
        )

        for warning in recovery.get("warnings", ()):
            logger.warning("BULK_RECOVERY: %s", warning)

        if not maintenance_allowed:
            bulk_scrape_sessions.set_readiness(
                False,
                recovery.get("message")
                or "Unresolved bulk recovery evidence."
            )

            logger.warning(
                "BULK_RECOVERY: Database maintenance and "
                "bulk scraping are disabled."
            )

        uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

        if not uow.check_database():
            if not maintenance_allowed:
                logger.error(
                    "BULK_RECOVERY: Database setup is blocked "
                    "by unresolved recovery evidence."
                )
                kodi.notify_error(kodi.translate(40954))
                kodi.set_windowprop(
                    'akl_server_state', 'STOPPED'
                )
                return

            logger.info(
                "No database present. Going to create database file."
            )
            view_sync.require("database_initialization")
            self._initial_setup(uow)

        db_version = uow.get_database_version()

        logger.debug(f'db.version       "{db_version}"')

        if (
            db_version is None
            or LooseVersion(db_version)
                < LooseVersion(globals.addon_version)
        ):
            if not maintenance_allowed:
                logger.error(
                    "BULK_RECOVERY: Required database upgrade "
                    "is blocked by unresolved recovery evidence."
                )
                kodi.notify_error(kodi.translate(40954))
                kodi.set_windowprop(
                    'akl_server_state', 'STOPPED'
                )
                return

            try:
                self._do_version_upgrade(
                    uow, LooseVersion(db_version),
                    before_change=view_sync.require
                )
            except Exception:
                migration_failed = True
                logger.exception(
                    "Failure while doing database migration"
                )
                kodi.notify_error(kodi.translate(40954))

        if maintenance_allowed and not migration_failed:
            initialization = initialize_startup_recovery(
                database_path
            )

            ready = (
                initialization.get("ready") is True
                and initialization.get("maintenance_allowed") is True
                and initialization.get("status") == "ready"
            )

            bulk_scrape_sessions.set_readiness(
                ready,
                initialization.get("message")
                or "Bulk storage initialization is incomplete."
            )

            logger.info(
                "BULK_RECOVERY: Initialization status=%s; %s",
                initialization.get("status"),
                initialization.get("message"),
            )

            for warning in initialization.get("warnings", ()):
                logger.warning("BULK_RECOVERY: %s", warning)

            # Respect recovery initialization's maintenance decision.
            maintenance_allowed = (
                maintenance_allowed
                and initialization.get("maintenance_allowed") is True
            )


            if not ready:
                logger.warning(
                    "BULK_RECOVERY: Bulk scraping remains disabled."
                )

        elif migration_failed:
            bulk_scrape_sessions.set_readiness(
                False,
                "Database migration failed."
            )

        # Repair historical database relationships before automatic
        # scanning or webservice startup.
        if maintenance_allowed and not migration_failed:
            try:
                from resources.lib.database_integrity import (
                    repair_database_integrity
                )

                integrity_result = repair_database_integrity(
                    database_path,
                    before_change=view_sync.require
                )

                logger.info(
                    "DB_INTEGRITY: Startup status=%s; changes=%s",
                    integrity_result.get("status"),
                    integrity_result.get("changes", {})
                )

            except Exception:
                logger.exception(
                    "DB_INTEGRITY: Startup blocked because "
                    "database integrity could not be verified."
                )

                bulk_scrape_sessions.set_readiness(
                    False,
                    "Database integrity repair failed."
                )

                kodi.notify_error(kodi.translate(40954))

                kodi.set_windowprop(
                    'akl_server_state', 'STOPPED'
                )

                return


        if not maintenance_allowed or migration_failed:
            reason = (
                "Database migration failed."
                if migration_failed
                else "Unresolved database recovery prevents maintenance."
            )

            logger.error(
                "DB_STARTUP: Service startup blocked: %s",
                reason
            )

            bulk_scrape_sessions.set_readiness(
                False,
                reason
            )

            kodi.set_windowprop(
                'akl_server_state', 'STOPPED'
            )

            if not migration_failed:
                kodi.notify_error(kodi.translate(40954))

            return

        # Finish database migrations before automatic scanning or
        # exposing generated views through the running service.
        try:
            if self.monitor.abortRequested():
                raise RuntimeError("Startup shutdown requested")

            self._run_standalone_source_migration(
                before_change=view_sync.require
            )

            if self.monitor.abortRequested():
                raise RuntimeError("Startup shutdown requested")

            self._run_collection_launcher_inheritance_migration(
                before_change=view_sync.require
            )

            if self.monitor.abortRequested():
                raise RuntimeError("Startup shutdown requested")

        except Exception:
            logger.exception(
                "VIEW_SYNC: Database startup migrations incomplete."
            )
            bulk_scrape_sessions.set_readiness(
                False, "Database startup migrations incomplete."
            )
            kodi.set_windowprop('akl_server_state', 'STOPPED')
            if not self.monitor.abortRequested():
                kodi.notify_error(kodi.translate(40954))
            return

        # Scan queues are runtime-only. Never resume an abandoned
        # operation using stale Kodi window properties.
        from resources.lib import collection_scan_queue

        with globals.collection_scan_lock:
            if collection_scan_queue.has_active_update(
                kodi.get_windowprop
            ):
                kodi.clear_windowprops(
                    list(collection_scan_queue.ALL_MARKERS),
                    prefix=collection_scan_queue.PREFIX
                )

                logger.info(
                    "BULK_SCAN_ROMS: Cleared abandoned startup "
                    "library update markers."
                )
            else:
                logger.info(
                    "BULK_SCAN_ROMS: Startup scan queue is idle."
                )

        if (
            maintenance_allowed
            and not migration_failed
            and self._last_time_scanned_is_too_long_ago()
        ):



            self._perform_scans()







        try:
            self._synchronize_startup_views(view_sync)

            if self.monitor.abortRequested():
                raise RuntimeError("Startup shutdown requested")

        except Exception:
            logger.exception(
                "VIEW_SYNC: Required startup rebuild incomplete; "
                "will retry on next startup."
            )
            bulk_scrape_sessions.set_readiness(
                False, "Required startup view rebuild incomplete."
            )
            kodi.set_windowprop('akl_server_state', 'STOPPED')
            if not self.monitor.abortRequested():
                kodi.notify_error(kodi.translate(40954))
            return

        # WEBSERVICE



        self.webservice = WebService()



        self.webservice.start()







        logger.debug("Processing service events")



        kodi.set_windowprop('akl_server_state', 'STARTED')







        # Restore an AKL collection after an external game launcher restarts Kodi.



        # Complete verified Steam launch bookkeeping before restoring the UI.
        try:
            if maintenance_allowed and not migration_failed:
                self._process_pending_managed_steam_launches()
        except Exception:
            logger.exception(
                'Managed Steam startup: unexpected processing failure'
            )

        self._restore_pending_collection()









        while not self.monitor.abortRequested():







            self.monitor.process_events()



            while len(self.queue) and (not self.monitor.abortRequested()):



                data = self.queue.pop(0)



                self._execute_service_actions(data)







            if self.monitor.waitForAbort(0.5):



                # abort requested, end service



                break







        self.shutdown()







    def _process_pending_managed_steam_launches(self):

        """Process verified Steam startup records after Kodi restarts."""

        try:

            from resources.lib.commands.stats_commands import (

                _read_managed_steam_started

            )



            addon_data = xbmcvfs.translatePath(

                'special://profile/addon_data/plugin.program.akl/'

            )



            if not isinstance(addon_data, str) or not os.path.isdir(addon_data):

                return



            prefix = 'managed_steam_started_'

            suffix = '.json'



            with os.scandir(addon_data) as entries:

                candidates = sorted(

                    entry.name

                    for entry in entries

                    if entry.name.startswith(prefix)

                    and entry.name.endswith(suffix)

                    and entry.is_file(follow_symlinks=False)

                )



            pending_processed = 0



            for filename in candidates:

                if self.monitor.abortRequested():

                    return



                try:

                    launch_id = filename[len(prefix):-len(suffix)]



                    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', launch_id):

                        logger.warning(

                            'Managed Steam startup: invalid launch filename %s',

                            filename

                        )

                        continue



                    path = os.path.join(addon_data, filename)



                    with open(path, 'r', encoding='utf-8-sig') as handle:

                        payload = json.load(handle)



                    if not isinstance(payload, dict):

                        logger.warning(

                            'Managed Steam startup: invalid record %s',

                            filename

                        )

                        continue



                    rom_id = payload.get('rom_id')



                    if not isinstance(rom_id, str) or not rom_id:

                        logger.warning(

                            'Managed Steam startup: missing ROM ID for %s',

                            launch_id

                        )

                        continue



                    confirmation = _read_managed_steam_started(

                        addon_data, launch_id, rom_id

                    )



                    if confirmation is None:

                        logger.warning(

                            'Managed Steam startup: unverified record %s',

                            launch_id

                        )

                        continue



                    if _verify_managed_steam_launch_ack(

                        addon_data, launch_id, rom_id

                    ):

                        continue



                    if pending_processed >= 100:
                        logger.warning(
                            'Managed Steam startup: pending processing limit reached'
                        )
                        break

                    pending_processed += 1

                    AppMediator.sync_cmd(

                        'MANAGED_STEAM_ROM_WAS_LAUNCHED',

                        {

                            'launch_id': launch_id,

                            'rom_id': rom_id

                        }

                    )



                    if not _verify_managed_steam_launch_ack(

                        addon_data, launch_id, rom_id

                    ):

                        logger.warning(

                            'Managed Steam startup: bookkeeping not acknowledged for %s',

                            launch_id

                        )



                except Exception:

                    logger.exception(

                        'Managed Steam startup: failed processing %s',

                        filename

                    )



        except Exception:

            logger.exception(

                'Managed Steam startup: deferred processing failed'

            )



    def _restore_pending_collection(self):



        try:



            addon_data = xbmcvfs.translatePath(



                'special://profile/addon_data/plugin.program.akl/'



            )



            return_file = os.path.join(



                addon_data, 'pending_collection_return.txt'



            )







            if not os.path.isfile(return_file):



                return







            with open(return_file, 'r', encoding='utf-8') as handle:



                collection_url = handle.read().strip()







            if not re.fullmatch(



                r'plugin://plugin\.program\.akl/collection/[A-Za-z0-9_-]+/?',



                collection_url



            ):



                logger.warning(



                    'AKL collection restore: invalid URL %s', collection_url



                )



                os.remove(return_file)



                return







            logger.info(



                'AKL collection restore: waiting for Kodi UI %s',



                collection_url



            )







            # Give Kodi and the skin time to finish their startup.



            for attempt in range(60):



                if self.monitor.abortRequested():



                    return







                if xbmc.getCondVisibility('Window.IsActive(home)'):



                    break







                if self.monitor.waitForAbort(0.5):



                    return



            else:



                logger.warning(



                    'AKL collection restore: home window not detected'



                )



                return







            # Short grace period for skin startup actions.



            if self.monitor.waitForAbort(2.0):



                return







            request = {



                'jsonrpc': '2.0',



                'method': 'GUI.ActivateWindow',



                'params': {



                    'window': 'programs',



                    'parameters': [collection_url]



                },



                'id': 1



            }







            response = json.loads(xbmc.executeJSONRPC(json.dumps(request)))







            if 'error' in response:



                logger.error(



                    'AKL collection restore: JSON-RPC error %s',



                    response['error']



                )



                return







            os.remove(return_file)







            logger.info(



                'AKL collection restore: activated %s', collection_url



            )







        except Exception:



            logger.exception('AKL collection restore: failed')



    def shutdown(self):



        bulk_scrape_sessions.set_readiness(
            False,
            "AKL service is shutting down."
        )

        logger.debug("Shutting down AKL service")



        kodi.set_windowprop('akl_server_state', 'STOPPING')







        self.webservice.stop()



        del self.monitor



        del self.webservice







        kodi.set_windowprop('akl_server_state', 'STOPPED')



        logger.debug("AKL service stopped")







    def _initial_setup(self, uow: UnitOfWork):



        kodi.notify(kodi.translate(40981))



        uow.create_empty_database(globals.g_PATHS.DATABASE_SCHEMA_PATH)



        logger.info("Database created.")







        self._perform_scans()







    def _do_version_upgrade(self, uow: UnitOfWork, db_version: LooseVersion, before_change=None):



        migrations_files_to_execute = uow.get_migration_files(db_version)



        if len(migrations_files_to_execute) == 0:



            logger.debug('No migrations to execute')



            return







        migrations_executed = uow.get_migrations_history()



        executed_files = [f["migration_file"] for f in migrations_executed if f["applied"] == 1]



        new_migration_files_to_execute = [f for f in migrations_files_to_execute if f.getBase() not in executed_files]







        logger.info(f"Found {len(new_migration_files_to_execute)} migration files to process.")



        if len(new_migration_files_to_execute) == 0:



            logger.debug('No new migrations to execute')



            return







        version_to_store = LooseVersion(globals.addon_version)



        file_version = uow.get_version_from_migration_file(new_migration_files_to_execute[-1])



        if file_version > version_to_store:



            version_to_store = file_version







        if before_change is not None:
            before_change("database_version_upgrade")

        uow.migrate_database(new_migration_files_to_execute, version_to_store)







    def _run_standalone_source_migration(self, before_change=None):
        """Normalize legacy standalone ROMs using an atomic DB migration."""
        marker = 'standalone_source_null_v1'

        if self.monitor.abortRequested():
            logger.info(
                'STANDALONE_SOURCE_MIGRATION: Shutdown requested; deferred.'
            )
            return

        uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)

        try:
            with uow:
                existing = uow.execute(
                    """
                    SELECT applied
                    FROM akl_migrations
                    WHERE migration_file = ?
                    """,
                    marker
                ).fetchone()

                if existing and existing['applied'] == 1:
                    logger.debug(
                        'STANDALONE_SOURCE_MIGRATION: Already completed.'
                    )
                    return

                logger.info(
                    'STANDALONE_SOURCE_MIGRATION: Starting one-time migration.'
                )

                if before_change is not None:
                    before_change("standalone_source_migration")

                before = {
                    tuple(row.values())
                    for row in uow.execute(
                        'PRAGMA foreign_key_check'
                    ).fetchall()
                }

                changed = uow.execute(
                    """
                    UPDATE roms
                    SET scanned_by_id = NULL
                    WHERE scanned_by_id = ''
                    """
                ).rowcount

                remaining = uow.execute(
                    """
                    SELECT COUNT(*) AS total
                    FROM roms
                    WHERE scanned_by_id = ''
                    """
                ).fetchone()['total']

                if remaining:
                    raise RuntimeError(
                        'Legacy standalone source IDs remain after migration'
                    )

                after = {
                    tuple(row.values())
                    for row in uow.execute(
                        'PRAGMA foreign_key_check'
                    ).fetchall()
                }

                introduced = after - before

                if introduced:
                    raise RuntimeError(
                        'Migration introduced new foreign-key violations: '
                        + str(len(introduced))
                    )

                if self.monitor.abortRequested():
                    logger.info(
                        'STANDALONE_SOURCE_MIGRATION: Shutdown requested; '
                        'rolling back.'
                    )
                    uow.rollback()
                    return

                uow.execute(
                    """
                    INSERT OR REPLACE INTO akl_migrations
                        (migration_file, applied_version,
                         execution_date, applied)
                    VALUES (?, ?, CURRENT_TIMESTAMP, 1)
                    """,
                    marker,
                    globals.addon_version
                )

                uow.commit()

            logger.info(
                'STANDALONE_SOURCE_MIGRATION: Completed. '
                'Converted=%d.',
                changed
            )

        except Exception:
            logger.exception(
                'STANDALONE_SOURCE_MIGRATION: Failed; '
                'will retry on next startup.'
            )
            if before_change is not None:
                raise

    def _synchronize_startup_views(self, view_sync):
        """Complete pending cache upgrades using verified rendering."""
        from resources.lib.startup_view_sync import ViewSyncInterrupted
        from resources.lib.commands.view_rendering_commands import (
            cmd_render_views_data,
            cmd_render_virtual_views
        )

        setting_id = 'rom_url_view_migration_version'

        try:
            completed_version = int(
                settings.getSetting(setting_id) or '0'
            )
        except (TypeError, ValueError):
            completed_version = 0

        if completed_version < 1:
            view_sync.require("rom_url_view_migration")

        def render():
            logger.info(
                "VIEW_SYNC: Starting required rebuild; reasons=%s",
                view_sync.reasons()
            )

            cmd_render_views_data({
                'force': True,
                'strict': True,
            })

            if self.monitor.abortRequested():
                raise ViewSyncInterrupted(
                    "Shutdown after regular view rendering"
                )

            cmd_render_virtual_views({
                'strict': True,
            })

            if self.monitor.abortRequested():
                raise ViewSyncInterrupted(
                    "Shutdown after virtual view rendering"
                )

            if completed_version < 1:
                settings.setSetting(setting_id, '1')

                if settings.getSetting(setting_id) != '1':
                    raise RuntimeError(
                        "ROM URL migration setting was not persisted"
                    )

            return True

        rebuilt = view_sync.rebuild_if_required(
            render,
            self.monitor.abortRequested
        )

        if rebuilt:
            logger.info(
                "VIEW_SYNC: Required rebuild completed successfully."
            )
        else:
            logger.debug(
                "VIEW_SYNC: No required startup rebuild."
            )

        return rebuilt

    def _run_rom_url_view_migration(self):
        """Rebuild generated views once after the ROM URL format upgrade."""
        migration_version = 1
        setting_id = 'rom_url_view_migration_version'

        try:
            completed_version = int(
                settings.getSetting(setting_id) or '0'
            )
        except (TypeError, ValueError):
            completed_version = 0

        if completed_version >= migration_version:
            logger.debug(
                'ROM_URL_MIGRATION: View migration already completed.'
            )
            return

        logger.info(
            'ROM_URL_MIGRATION: Starting one-time view rebuild.'
        )

        try:
            from resources.lib.commands.view_rendering_commands import (
                cmd_render_views_data,
                cmd_render_virtual_views
            )

            if self.monitor.abortRequested():
                logger.info(
                    'ROM_URL_MIGRATION: Kodi shutdown requested; '
                    'migration deferred.'
                )
                return

            cmd_render_views_data({'force': True})

            if self.monitor.abortRequested():
                logger.info(
                    'ROM_URL_MIGRATION: Kodi shutdown requested after '
                    'regular views; migration deferred.'
                )
                return

            cmd_render_virtual_views({})

            if self.monitor.abortRequested():
                logger.info(
                    'ROM_URL_MIGRATION: Kodi shutdown requested after '
                    'virtual views; migration deferred.'
                )
                return

            settings.setSetting(
                setting_id,
                str(migration_version)
            )

            logger.info(
                'ROM_URL_MIGRATION: View migration completed successfully.'
            )

        except Exception:
            logger.exception(
                'ROM_URL_MIGRATION: View rebuild failed; '
                'will retry on next startup.'
            )

    def _run_collection_launcher_inheritance_migration(self, before_change=None):
        """Populate missing collection launchers from associated sources once."""
        migration_version = 1
        setting_id = 'collection_launcher_inheritance_migration_version'

        try:
            completed_version = int(settings.getSetting(setting_id) or '0')
        except (TypeError, ValueError):
            completed_version = 0

        if completed_version >= migration_version:
            logger.debug(
                'COLLECTION_LAUNCHER_MIGRATION: Already completed.'
            )
            return

        if self.monitor.abortRequested():
            logger.info(
                'COLLECTION_LAUNCHER_MIGRATION: Shutdown requested; deferred.'
            )
            return

        logger.info(
            'COLLECTION_LAUNCHER_MIGRATION: Starting one-time migration.'
        )

        try:
            from resources.lib.repositories import (
                ROMCollectionRepository,
                LaunchersRepository
            )

            inherited = 0
            preserved = 0
            ambiguous = 0
            unavailable = 0

            uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
            with uow:
                repository = ROMCollectionRepository(uow)
                launcher_repository = LaunchersRepository(uow)

                if before_change is not None:
                    before_change("collection_launcher_migration")

                # Load IDs separately. find_all_romcollections() does not
                # populate launcher associations.
                collection_ids = [
                    collection.get_id()
                    for collection in repository.find_all_romcollections()
                ]

                available_launcher_ids = {
                    launcher.get_id()
                    for launcher in launcher_repository.find_all()
                }

                for collection_id in collection_ids:
                    if self.monitor.abortRequested():
                        logger.info(
                            'COLLECTION_LAUNCHER_MIGRATION: Shutdown requested; '
                            'transaction will be rolled back.'
                        )
                        uow.rollback()
                        return

                    collection = repository.find_romcollection(collection_id)

                    if collection is None:
                        continue

                    if collection.has_launchers():
                        preserved += 1
                        continue

                    # Inspect source relationships directly. Missing sources
                    # are ignored; no source rules are modified.
                    rows = uow.execute(
                        'SELECT DISTINCT r.source_id '
                        'FROM collection_source_ruleset r '
                        'INNER JOIN sources s ON s.id = r.source_id '
                        'WHERE r.collection_id = ?',
                        collection_id
                    ).fetchall()

                    candidates = set()

                    for row in rows:
                        source_id = row['source_id']

                        source_launchers = uow.execute(
                            'SELECT sl.launcher_id, sl.is_default '
                            'FROM source_launchers sl '
                            'INNER JOIN launchers l '
                            'ON l.id = sl.launcher_id '
                            'WHERE sl.source_id = ? '
                            'ORDER BY sl.is_default DESC, sl.rowid ASC',
                            source_id
                        ).fetchall()

                        if not source_launchers:
                            continue

                        launcher_id = source_launchers[0]['launcher_id']

                        if launcher_id in available_launcher_ids:
                            candidates.add(launcher_id)

                    if len(candidates) == 0:
                        unavailable += 1
                        logger.info(
                            'COLLECTION_LAUNCHER_MIGRATION: No valid source '
                            'launcher for collection %s (%s).',
                            collection.get_name(), collection_id
                        )
                        continue

                    if len(candidates) > 1:
                        ambiguous += 1
                        logger.warning(
                            'COLLECTION_LAUNCHER_MIGRATION: Conflicting '
                            'source launchers for collection %s (%s): %s',
                            collection.get_name(),
                            collection_id,
                            sorted(candidates)
                        )
                        continue

                    launcher_id = next(iter(candidates))

                    # Obtain an independent launcher object for this
                    # collection. add_launcher() modifies is_default.
                    launcher = launcher_repository.find(launcher_id)

                    if launcher is None:
                        unavailable += 1
                        continue

                    # Insert only the missing launcher association.
                    # Do not rewrite collection metadata, artwork, or
                    # any existing ROM-specific launcher overrides.
                    uow.execute(
                        'INSERT INTO romcollection_launchers '
                        '(launcher_id, romcollection_id, is_default) '
                        'VALUES (?, ?, ?)',
                        launcher_id,
                        collection_id,
                        1
                    )
                    inherited += 1

                    logger.info(
                        'COLLECTION_LAUNCHER_MIGRATION: Inherited launcher '
                        '%s for collection %s.',
                        launcher.get_name(),
                        collection.get_name()
                    )

                uow.commit()

            settings.setSetting(setting_id, str(migration_version))

            logger.info(
                'COLLECTION_LAUNCHER_MIGRATION: Completed. '
                'Inherited=%d Preserved=%d Ambiguous=%d Unavailable=%d',
                inherited, preserved, ambiguous, unavailable
            )

        except Exception:
            logger.exception(
                'COLLECTION_LAUNCHER_MIGRATION: Failed; '
                'will retry on next startup.'
            )
            if before_change is not None:
                raise
    def _perform_scans(self):



        # SCAN FOR ADDONS



        self._execute_service_actions({'action': 'SCAN_FOR_ADDONS', 'data': None})







        # REBUILD VIEWS



        modification_time = self._get_modification_timestamp()



        self._execute_service_actions({'action': 'RENDER_VIEWS', 'data': {



            'force': False,



            'changed_since_date': modification_time



        }})



        # Write to scan indicator



        globals.g_PATHS.SCAN_INDICATOR_FILE.writeAll(f'last scan all on {datetime.now()} ')







    def _last_time_scanned_is_too_long_ago(self):



        if not globals.g_PATHS.SCAN_INDICATOR_FILE.exists():



            return True







        min_days_ago = settings.getSettingAsInt('regeneration_days_period')



        if not min_days_ago or min_days_ago == 0:



            logger.info('Automatic scan and view generation disabled.')



            return







        modification_time = self._get_modification_timestamp()



        if modification_time is not None:



            then = modification_time.toordinal()



            now = datetime.now().toordinal()



            too_long_ago = (now - then) >= min_days_ago



        else:



            too_long_ago = True







        if too_long_ago:



            logger.info(f'Triggering automatic scan and view generation. Last scan was {now-then} days ago')



        else:



            logger.info(f'Skipping automatic scan and view generation. Last scan was {now-then} days ago')



        return too_long_ago







    def _get_modification_timestamp(self):



        if not globals.g_PATHS.SCAN_INDICATOR_FILE.exists():



            return None



        modification_timestamp = globals.g_PATHS.SCAN_INDICATOR_FILE.stat().st_mtime



        modification_time = datetime.fromtimestamp(modification_timestamp)







        return modification_time











class AppMonitor(xbmc.Monitor):







    def __init__(self, *args, **kwargs):



        self.addon_id = kwargs['addon_id']



        self.action = kwargs['action']



        logger.debug("[AKL Monitor] Initalized.")







    def process_events(self):



        pass







    def onNotification(self, sender, method, data):



        if sender != self.addon_id:



            return







        logger.info(data)



        data_obj = None



        try:



            data_obj = json.loads(data)



        except Exception:



            logger.error('Failed to load arguments as json')







        action_data = {



            'action': method.split('.')[1].upper(),



            'data': data_obj



        }



        self.action(action_data)
