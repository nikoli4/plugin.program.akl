# -*- coding: utf-8 -*-
#
# Advanced Kodi Launcher: Commands (romcollection roms management)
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
import json
import uuid

from akl import constants
from akl.utils import kodi

from resources.lib.commands.mediator import AppMediator
from resources.lib import globals
from resources.lib import collection_scan_queue
from resources.lib.repositories import UnitOfWork, ROMCollectionRepository, ROMsRepository, SourcesRepository
from resources.lib.domain import g_assetFactory, RuleSet, Rule, ROM, RuleOperator, Source

logger = logging.getLogger(__name__)


# -------------------------------------------------------------------------------------------------
# ROMCollection ROM management.
# -------------------------------------------------------------------------------------------------

# --- Submenu menu command ---
@AppMediator.register('ROMCOLLECTION_MANAGE_ROMS')
def cmd_manage_roms(args):
    logger.debug('ROMCOLLECTION_MANAGE_ROMS: cmd_manage_roms() SHOW MENU')
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    if romcollection_id is None:
        logger.warning('cmd_manage_roms(): No romcollection id supplied.')
        kodi.notify_warn(kodi.translate(40951))
        return

    selected_option = None
    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        romcollection = repository.find_romcollection(romcollection_id)

    has_roms = romcollection.has_roms()

    options = collections.OrderedDict()
    options['UPDATE_ROMCOLLECTION'] = kodi.translate(44151)
    active_collection_id = kodi.get_windowprop(
        'AKL.UpdateCollection.CollectionID'
    )
    if active_collection_id == romcollection_id:
        options['CANCEL_ROMCOLLECTION_UPDATE'] = 'Cancel Collection Update'
    options['SET_ROMS_DEFAULT_ARTWORK'] = kodi.translate(42044)
    options['IMPORT_ROMS'] = kodi.translate(42082)
    if has_roms:
        options['SCRAPE_ROMS'] = kodi.translate(42052)
        options['REMOVE_DEAD_ROMS_COLLECTION'] = kodi.translate(42047)
        options['CLEAR_ROMS'] = kodi.translate(42054)

    s = kodi.translate(41128).format(romcollection.get_name())
    selected_option = kodi.OrdDictionaryDialog().select(s, options)
    if selected_option is None:
        # >> Exits context menu
        logger.debug('ROMCOLLECTION_MANAGE_ROMS: cmd_manage_roms() Selected None. Closing context menu')
        if 'scraper_settings' in args:
            del args['scraper_settings']
        AppMediator.sync_cmd('EDIT_ROMCOLLECTION', args)
        return

    # >> Execute subcommand. May be atomic, maybe a submenu.
    logger.debug('ROMCOLLECTION_MANAGE_ROMS: cmd_manage_roms() Selected {}'.format(selected_option))
    AppMediator.sync_cmd(selected_option, args)


# --- Explicitly cancel an active collection scan without deleting ROMs ---
@AppMediator.register('CANCEL_ROMCOLLECTION_UPDATE')
def cmd_cancel_romcollection_update(args):
    romcollection_id = args.get('romcollection_id') if args else None

    if not romcollection_id:
        logger.warning(
            'CANCEL_ROMCOLLECTION_UPDATE: No collection ID supplied.'
        )
        kodi.notify_warn('No ROM collection was selected.')
        return False

    # A confirmation dialog must not hold the shared scanner lock.
    active_collection_id = kodi.get_windowprop(
        'AKL.UpdateCollection.CollectionID'
    )

    if active_collection_id != romcollection_id:
        kodi.notify_warn(
            'This ROM collection does not have an active update.'
        )
        return False

    if not kodi.dialog_yesno(
        'Cancel the current ROM collection update? '
        'Already imported ROMs will be preserved.'
    ):
        return False

    # The callback may have completed while the dialog was open.
    # Recheck ownership while holding the same lock as the callback.
    with globals.collection_scan_lock:
        active_collection_id = kodi.get_windowprop(
            'AKL.UpdateCollection.CollectionID'
        )

        if active_collection_id != romcollection_id:
            kodi.notify_warn(
                'This ROM collection update is no longer active.'
            )
            return False

        kodi.clear_windowprops(
            [
                'CollectionID',
                'SourceQueue',
                'OperationID'
            ],
            prefix='AKL.UpdateCollection.'
        )

    logger.info(
        'CANCEL_ROMCOLLECTION_UPDATE: Cancelled update for collection "{}".'.format(
            romcollection_id
        )
    )

    kodi.notify_warn(
        'ROM collection update cancelled. Existing ROMs were preserved.'
    )

    return True


# --- Scan collection sources and then import newly discovered ROMs by ruleset ---
@AppMediator.register('UPDATE_ROMCOLLECTION')
def cmd_update_romcollection(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    if romcollection_id is None:
        logger.warning('UPDATE_ROMCOLLECTION: No ROM collection id supplied.')
        kodi.notify_warn(kodi.translate(40951))
        return

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        source_repository = SourcesRepository(uow)

        # Use AKL's existing collection/source relationship. This is also used
        # by the collection-level ROM scraping workflow.
        sources = list(
            source_repository.find_scan_sources_by_collection(romcollection_id)
        )

        # Preserve repository order while protecting against duplicate sources.
        source_ids = []
        for source in sources:
            source_id = source.get_id()
            if source_id and source_id not in source_ids:
                source_ids.append(source_id)

    if not source_ids:
        logger.warning(
            'UPDATE_ROMCOLLECTION: No sources available for collection "{}".'.format(
                romcollection_id
            )
        )
        kodi.notify_warn('No ROM sources are available to update this collection.')
        return

    logger.info(
        'UPDATE_ROMCOLLECTION: Starting update for collection "{}" using {} source(s).'.format(
            romcollection_id,
            len(source_ids)
        )
    )
    with globals.collection_scan_lock:

        # Do not replace an existing asynchronous collection scan queue.
        # Both markers are checked so incomplete legacy state fails closed.
        active_collection_id = kodi.get_windowprop(
            'AKL.UpdateCollection.CollectionID'
        )
        active_source_queue = kodi.get_windowprop(
            'AKL.UpdateCollection.SourceQueue'
        )
        active_operation_id = kodi.get_windowprop(
            'AKL.UpdateCollection.OperationID'
        )
        active_import_collection_id = kodi.get_windowprop(
            'AKL.UpdateCollection.ImportCollectionID'
        )
        active_import_operation_id = kodi.get_windowprop(
            'AKL.UpdateCollection.ImportOperationID'
        )

        if collection_scan_queue.has_active_update(
            kodi.get_windowprop
        ):
            logger.warning(
                'UPDATE_ROMCOLLECTION: Another collection scan is already active. '
                'Refusing to replace its queue.'
            )
            kodi.notify_warn(
                'A ROM collection update is already in progress.'
            )
            return

        # Each source scan receives its own unique operation ID.
        # The callback handler will validate this ID before writing ROMs.
        scan_operation_id = uuid.uuid4().hex

        # The external ROM scanner is asynchronous. Store enough state for
        # cmd_store_scanned_roms() to continue with the next source when the
        # current scan completes.
        kodi.set_windowprop(
            'AKL.UpdateCollection.CollectionID',
            romcollection_id
        )
        kodi.set_windowprop(
            'AKL.UpdateCollection.SourceQueue',
            json.dumps(source_ids)
        )
        kodi.set_windowprop(
            'AKL.UpdateCollection.OperationID',
            scan_operation_id
        )

        # Start the first source. The scanner callback will advance the queue.
        AppMediator.async_cmd(
            'SCAN_ROMS',
            {
                'source_id': source_ids[0],
                'force': True,
                'scan_operation_id': scan_operation_id
            }
        )


# --- Choose default ROMs assets/artwork ---
@AppMediator.register('SET_ROMS_DEFAULT_ARTWORK')
def cmd_set_roms_default_artwork(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        romcollection = repository.find_romcollection(romcollection_id)

        # --- Build Dialog.select() list ---
        default_assets_list = romcollection.get_ROM_mappable_asset_list()
        options = collections.OrderedDict()
        for default_asset_info in default_assets_list:
            # >> Label is the string 'Choose asset for XXXX (currently YYYYY)'
            mapped_asset_info = romcollection.get_ROM_asset_mapping(default_asset_info)
            # --- Append to list of ListItems ---
            options[default_asset_info] = kodi.translate(42055).format(
                kodi.translate(default_asset_info.name_id),
                kodi.translate(mapped_asset_info.name_id))

        dialog = kodi.OrdDictionaryDialog()
        selected_asset_info = dialog.select(kodi.translate(41077).format("ROM"), options)

        if selected_asset_info is None:
            # >> Return to parent menu.
            logger.debug('Main selected NONE. Returning to parent menu.')
            AppMediator.sync_cmd('ROMCOLLECTION_MANAGE_ROMS', args)
            return

        logger.debug(f'Main select() returned {selected_asset_info.name}')
        mapped_asset_info = romcollection.get_ROM_asset_mapping(selected_asset_info)
        mappable_asset_list = g_assetFactory.get_asset_list_by_IDs(constants.ROM_ASSET_ID_LIST, 'image')
        logger.debug(f'{selected_asset_info.name} currently is mapped to {mapped_asset_info.name}')

        # --- Create ListItems ---
        options = collections.OrderedDict()
        for mappable_asset_info in mappable_asset_list:
            # >> Label is the asset name (Icon, Fanart, etc.)
            options[mappable_asset_info] = kodi.translate(mappable_asset_info.name_id)

        dialog = kodi.OrdDictionaryDialog()
        dialog_title_str = kodi.translate(41078).format(romcollection.get_object_name(),
                                                        kodi.translate(selected_asset_info.name_id))
        new_selected_asset_info = dialog.select(dialog_title_str, options, mapped_asset_info)

        if new_selected_asset_info is None:
            # >> Return to this method recursively to previous menu.
            logger.debug('Mapable selected NONE. Returning to previous menu.')
            AppMediator.sync_cmd('ROMCOLLECTION_MANAGE_ROMS', args)
            return

        logger.debug(f'Mapable selected {new_selected_asset_info.name}.')
        romcollection.set_mapped_ROM_asset(selected_asset_info, new_selected_asset_info)
        kodi.notify(kodi.translate(40983).format(
            romcollection.get_object_name(),
            kodi.translate(selected_asset_info.name_id),
            kodi.translate(new_selected_asset_info.name_id)
        ))

        repository.update_romcollection(romcollection)
        uow.commit()
        AppMediator.async_cmd('RENDER_ROMCOLLECTION_VIEW', {'romcollection_id': romcollection.get_id()})
        AppMediator.async_cmd('RENDER_CATEGORY_VIEW', {'category_id': romcollection.get_parent_id()})

    AppMediator.sync_cmd('SET_ROMS_DEFAULT_ARTWORK', {
        'romcollection_id': romcollection.get_id(),
        'selected_asset': selected_asset_info.id})


@AppMediator.register('IMPORT_ROMS')
def cmd_import_roms(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    selected_option = None
    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        romcollection = repository.find_romcollection(romcollection_id)
        import_rules = repository.find_import_rules_by_collection(romcollection)

        options = collections.OrderedDict()
        for import_rule in import_rules:
            options[import_rule.get_ruleset_id()] = kodi.get_listitem(
                label=kodi.translate(41174).format(import_rule.get_source_name()),
                label2=f"{import_rule.get_rules_description()}",
                art={'icon': 'DefaultPlaylist.png'})

        options['NEW_IMPORT_RULESET'] = kodi.get_listitem(label=kodi.translate(40921), label2='',
                                                          art={'icon': 'DefaultAddSource.png'})

    s = kodi.translate(41130).format(romcollection.get_name())
    selected_option = kodi.OrdDictionaryDialog().select(s, options, use_details=True)
    if selected_option is None:
        # >> Exits context menu
        logger.debug('IMPORT_ROMS: Selected None. Closing context menu')
        AppMediator.sync_cmd('ROMCOLLECTION_MANAGE_ROMS', args)
        return

    if selected_option == 'NEW_IMPORT_RULESET':
        AppMediator.sync_cmd(selected_option, args)
        return

    logger.debug(f'IMPORT_ROMS: Selected set {selected_option}')
    args['ruleset_id'] = selected_option
    AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)


@AppMediator.register('NEW_IMPORT_RULESET')
def cmd_new_import_ruleset(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        romcollection = repository.find_romcollection(romcollection_id)

        selected_source = _select_source_for_rules(uow)
        if selected_source is None:
            # >> Exits context menu
            logger.debug('NEW_IMPORT_RULESET: No source selected. Closing context menu')
            AppMediator.sync_cmd('IMPORT_ROMS', args)
            return

        logger.debug(f'NEW_IMPORT_RULESET: Selected source {selected_source.get_id()}')

        ruleset = RuleSet()
        ruleset.apply_source(selected_source)

        repository.add_ruleset_to_romcollection(romcollection.get_id(), ruleset)
        uow.commit()

    args['ruleset_id'] = ruleset.get_ruleset_id()
    AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)


@AppMediator.register('EDIT_IMPORT_RULESET')
def cmd_edit_import_ruleset(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    ruleset_id: str = args['ruleset_id'] if 'ruleset_id' in args else None

    selected_option = None
    next_command = None
    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        ruleset = repository.find_ruleset(ruleset_id)

        options = collections.OrderedDict()
        options["EXECUTE_RULESET"] = kodi.get_listitem(kodi.translate(42089), "",
                                                       art={'icon': 'DefaultAddonsUpdates.png'})
        options["SET_RULESET_SOURCE"] = kodi.get_listitem(kodi.translate(42506), ruleset.get_source_name(),
                                                          art={'icon': 'DefaultPlaylist.png'})
        options["CHANGE_RULESET_OPERATOR"] = kodi.get_listitem(kodi.translate(41060), ruleset.get_set_operator_str(),
                                                               art={'icon': 'DefaultMimetypeInfo.png'})
        for rule in ruleset.get_rules():
            options[rule.get_id()] = kodi.get_listitem(kodi.translate(42511), rule.get_description(),
                                                       art={'icon': 'DefaultScript.png'})
        options["ADD_RULE_TO_RULESET"] = kodi.get_listitem(label=kodi.translate(42086), label2='',
                                                           art={'icon': 'DefaultAddSource.png'})
        if ruleset.has_rules():
            options["REMOVE_ALL_RULES"] = kodi.get_listitem(kodi.translate(41173), kodi.translate(41189).format(
                                                            ruleset.get_rules_shortdescription()))
        options["REMOVE_RULESET"] = kodi.get_listitem(kodi.translate(41193), label2='')

        s = kodi.translate(41184)
        selected_option = kodi.OrdDictionaryDialog().select(s, options, use_details=True)
        if selected_option is None:
            # >> Exits context menu
            logger.debug('EDIT_IMPORT_RULESET: No action selected. Closing context menu')
            args.pop('ruleset_id')
            next_command = 'IMPORT_ROMS'

        elif selected_option == 'SET_RULESET_SOURCE':
            source = _select_source_for_rules(uow)
            if source:
                ruleset.apply_source(source)
                repository.update_ruleset_in_romcollection(romcollection_id, ruleset)
                uow.commit()
            next_command = 'EDIT_IMPORT_RULESET'

        elif selected_option == 'CHANGE_RULESET_OPERATOR':
            ruleset.change_operator()
            repository.update_ruleset_in_romcollection(romcollection_id, ruleset)
            uow.commit()
            kodi.notify(kodi.translate(41180))
            next_command = 'EDIT_IMPORT_RULESET'

        elif selected_option == 'REMOVE_ALL_RULES':
            if kodi.dialog_yesno(kodi.translate(41175)):
                ruleset.clear_rules()
                repository.delete_all_rules_from_ruleset(ruleset)
                uow.commit()
                kodi.notify(kodi.translate(41176))
            next_command = 'EDIT_IMPORT_RULESET'

        elif selected_option == 'REMOVE_RULESET':
            if kodi.dialog_yesno(kodi.translate(41194)):
                repository.delete_ruleset(ruleset)
                uow.commit()
                kodi.notify(kodi.translate(41195))
            next_command = 'IMPORT_ROMS'

        elif selected_option == 'EXECUTE_RULESET' or selected_option == 'ADD_RULE_TO_RULESET':
            next_command = selected_option

        else:
            args['rule_id'] = selected_option
            next_command = 'EDIT_RULE'

    AppMediator.sync_cmd(next_command, args)


@AppMediator.register('ADD_RULE_TO_RULESET')
def cmd_add_rule_to_ruleset(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    ruleset_id: str = args['ruleset_id'] if 'ruleset_id' in args else None

    field_options = collections.OrderedDict()
    fields = ROM.get_fields_with_translations()
    for fieldkey, fieldname in fields.items():
        field_options[fieldkey] = kodi.translate(fieldname)

    operator_options = collections.OrderedDict()
    operator_options[RuleOperator.Equals] = kodi.translate(30918)
    operator_options[RuleOperator.NotEquals] = kodi.translate(30919)
    operator_options[RuleOperator.Contains] = kodi.translate(30920)
    operator_options[RuleOperator.DoesNotContain] = kodi.translate(30921)
    operator_options[RuleOperator.MoreThan] = kodi.translate(30922)
    operator_options[RuleOperator.LessThan] = kodi.translate(30923)

    wizard = kodi.WizardDialog_DictionarySelection(None, 'property', kodi.translate(41177), field_options)
    wizard = kodi.WizardDialog_DictionarySelection(wizard, 'operator', kodi.translate(41178), operator_options)
    wizard = kodi.WizardDialog_Keyboard(wizard, 'value', kodi.translate(41179))

    rule = Rule()
    rule.set_ruleset(ruleset_id)

    entity_data = rule.get_data_dic()
    entity_data = wizard.runWizard(entity_data)
    if entity_data is None:
        AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)
        return

    rule.import_data_dic(entity_data)
    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        ruleset = repository.find_ruleset(ruleset_id)

        ruleset.add_rule(rule)
        repository.update_ruleset_in_romcollection(romcollection_id, ruleset)
        uow.commit()

    AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)
    kodi.notify(kodi.translate(41180))


@AppMediator.register('EDIT_RULE')
def cmd_edit_rule(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    ruleset_id: str = args['ruleset_id'] if 'ruleset_id' in args else None
    rule_id: str = args['rule_id'] if 'rule_id' in args else None

    dialog = kodi.ListDialog()
    selected_action = dialog.select(kodi.translate(41182), [
        kodi.translate('42087'),
        kodi.translate('42088')
    ])

    field_options = collections.OrderedDict()
    fields = ROM.get_fields_with_translations()
    for fieldkey, fieldname in fields.items():
        field_options[fieldkey] = kodi.translate(fieldname)

    operator_options = collections.OrderedDict()
    operator_options[RuleOperator.Equals] = kodi.translate(30918)
    operator_options[RuleOperator.NotEquals] = kodi.translate(30919)
    operator_options[RuleOperator.Contains] = kodi.translate(30920)
    operator_options[RuleOperator.DoesNotContain] = kodi.translate(30921)
    operator_options[RuleOperator.MoreThan] = kodi.translate(30922)
    operator_options[RuleOperator.LessThan] = kodi.translate(30923)

    wizard = kodi.WizardDialog_DictionarySelection(None, 'property', kodi.translate(41177), field_options)
    wizard = kodi.WizardDialog_DictionarySelection(wizard, 'operator', kodi.translate(41178), operator_options)
    wizard = kodi.WizardDialog_Keyboard(wizard, 'value', kodi.translate(41179))

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        ruleset = repository.find_ruleset(ruleset_id)

        rule = ruleset.get_rule(rule_id)
        if rule is None:
            kodi.notify_error(kodi.translate(41181))
            return

        if selected_action == 1:
            repository.delete_rule_from_ruleset(ruleset, rule)
            uow.commit()

        if selected_action == 0:
            entity_data = rule.get_data_dic()
            entity_data = wizard.runWizard(entity_data)
            if entity_data is None:
                AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)
                return

            rule.import_data_dic(entity_data)
            repository.update_ruleset_in_romcollection(romcollection_id, ruleset)
            uow.commit()

    kodi.notify(kodi.translate(41180))
    AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)


def _select_source_for_rules(uow: UnitOfWork):
    src_repository = SourcesRepository(uow)
    sources = src_repository.find_all()

    options = collections.OrderedDict()
    for source in sources:
        options[source] = source.get_name()

    # All
    empty_source = Source()
    empty_source.set_id(None)
    empty_source.set_name(kodi.translate(42508))
    options[empty_source] = kodi.translate(42508)

    s = kodi.translate(41172)
    selected_option = kodi.OrdDictionaryDialog().select(s, options)
    return selected_option


@AppMediator.register('EXECUTE_RULESET')
def cmd_execute_ruleset(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    ruleset_id: str = args['ruleset_id'] if 'ruleset_id' in args else None

    # Prevent manual imports during an active collection update.
    # Service commands are serialized, but scanner callbacks run separately.
    with globals.collection_scan_lock:
        active_update_markers = (
            kodi.get_windowprop('AKL.UpdateCollection.CollectionID'),
            kodi.get_windowprop('AKL.UpdateCollection.SourceQueue'),
            kodi.get_windowprop('AKL.UpdateCollection.OperationID'),
            kodi.get_windowprop('AKL.UpdateCollection.ImportCollectionID'),
            kodi.get_windowprop('AKL.UpdateCollection.ImportOperationID'),
        )
        if collection_scan_queue.has_active_update(
            kodi.get_windowprop
        ):
            logger.warning(
                'EXECUTE_RULESET: Manual import blocked while a collection '
                'update is active.'
            )
            kodi.notify_warn(
                'A ROM collection update is already in progress. '
                'Please try the import again after it finishes.'
            )
            return False


    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        repository = ROMCollectionRepository(uow)
        roms_repository = ROMsRepository(uow)
        src_repository = SourcesRepository(uow)

        ruleset = repository.find_ruleset(ruleset_id)
        collection = repository.find_romcollection(romcollection_id)

        sources = []
        if ruleset.get_source_id() is None:
            sources = src_repository.find_all()
        else:
            sources.append(src_repository.find(ruleset.get_source_id()))

        for source in sources:
            kodi.notify(kodi.translate(41190).format(collection.get_name(), source.get_name()))

            roms_in_collection = roms_repository.find_roms_by_romcollection(collection)
            collection_rom_ids = [rom.get_id() for rom in roms_in_collection]
            roms = [*roms_repository.find_roms_by_source(source)]
            logger.info(f"Processing {len(roms)} ROMs for ruleset")
            counter = 0
            progress_dialog = kodi.ProgressDialog()
            progress_dialog.startProgress(kodi.translate(41185), num_steps=len(roms))
            for rom in roms:
                progress_dialog.incrementStep()
                if rom.get_id() in collection_rom_ids:
                    logger.debug(f"ROM {rom.get_name()} already in collection.Skipping")
                    continue

                if not ruleset.applies_to(rom):
                    continue

                logger.debug(f"Adding ROM {rom.get_name()} to ROM Collection {collection.get_name()}")
                repository.add_rom_to_romcollection(romcollection_id, rom.get_id())
                collection_rom_ids.append(rom.get_id())
                counter += 1

            progress_dialog.endProgress()
            progress_dialog.close()
        uow.commit()

    AppMediator.async_cmd('RENDER_ROMCOLLECTION_VIEW', {'romcollection_id': romcollection_id})
    AppMediator.async_cmd('RENDER_UNASSIGNED_ROMS_VIEW')
    kodi.notify(kodi.translate(41183).format(counter))
    AppMediator.sync_cmd('EDIT_IMPORT_RULESET', args)


@AppMediator.register('EXECUTE_ALL_RULESETS')
def cmd_execute_all_rulesets(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None
    import_operation_id = args.get('import_operation_id')
    bulk_operation_id = args.get('bulk_operation_id')
    bulk_collection_queue = []
    import_committed = False

    if bulk_operation_id is not None and not import_operation_id:
        logger.warning('BULK_SCAN_ROMS: Missing import operation ID.')
        return False

    # Untracked imports must not overlap a collection update.
    # Setup Wizard imports remain allowed when no update is active.
    if import_operation_id is None:
        with globals.collection_scan_lock:
            active_update_markers = (
                kodi.get_windowprop('AKL.UpdateCollection.CollectionID'),
                kodi.get_windowprop('AKL.UpdateCollection.SourceQueue'),
                kodi.get_windowprop('AKL.UpdateCollection.OperationID'),
                kodi.get_windowprop('AKL.UpdateCollection.ImportCollectionID'),
                kodi.get_windowprop('AKL.UpdateCollection.ImportOperationID'),
            )
            if collection_scan_queue.has_active_update(
                kodi.get_windowprop
            ):
                logger.warning(
                    'EXECUTE_ALL_RULESETS: Untracked import blocked while '
                    'a collection update is active.'
                )
                kodi.notify_warn(
                    'A ROM collection update is already in progress. '
                    'Please try the import again after it finishes.'
                )
                return False


    # Only collection-update imports carry an operation ID.
    # Reject stale or mismatched tracked imports before opening the database.
    if import_operation_id is not None:
        with globals.collection_scan_lock:
            active_import_collection_id = kodi.get_windowprop(
                'AKL.UpdateCollection.ImportCollectionID'
            )
            active_import_operation_id = kodi.get_windowprop(
                'AKL.UpdateCollection.ImportOperationID'
            )
            if (
                not import_operation_id
                or active_import_collection_id != romcollection_id
                or active_import_operation_id != import_operation_id
            ):
                logger.warning(
                    'UPDATE_ROMCOLLECTION: Rejecting stale or mismatched '
                    'final import for collection "{}".'.format(romcollection_id)
                )
                return False

            active_bulk_id = kodi.get_windowprop(
                'AKL.UpdateCollection.BulkOperationID'
            )
            active_bulk_queue = kodi.get_windowprop(
                'AKL.UpdateCollection.BulkCollectionQueue'
            )

            if active_bulk_id or active_bulk_queue or bulk_operation_id:
                if (
                    not bulk_operation_id
                    or active_bulk_id != bulk_operation_id
                ):
                    logger.warning(
                        'BULK_SCAN_ROMS: Mismatched bulk import ownership.'
                    )
                    return False

                try:
                    bulk_collection_queue = (
                        collection_scan_queue.decode_queue(
                            active_bulk_queue
                        )
                    )
                except (TypeError, ValueError):
                    logger.warning(
                        'BULK_SCAN_ROMS: Invalid bulk import queue.'
                    )
                    return False

                if bulk_collection_queue[0] != romcollection_id:
                    logger.warning(
                        'BULK_SCAN_ROMS: Unexpected collection import.'
                    )
                    return False

    # The import phase owns this collection until its database work ends.
    # Do not hold the scanner lock during database processing or dialogs.
    try:
        uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
        with uow:
            repository = ROMCollectionRepository(uow)
            roms_repository = ROMsRepository(uow)
            src_repository = SourcesRepository(uow)

            collection = repository.find_romcollection(romcollection_id)

            if collection is None:
                logger.warning(
                    'EXECUTE_ALL_RULESETS: Collection no longer exists.'
                )
                return False

            rulesets = [*repository.find_import_rules_by_collection(collection)]

            if not rulesets:
                kodi.notify_warn(kodi.translate(41191))
                return

            roms_in_collection = roms_repository.find_roms_by_romcollection(collection)
            collection_rom_ids = [rom.get_id() for rom in roms_in_collection]

            counter = 0
            for ruleset in rulesets:
                sources = []
                if ruleset.get_source_id() is None:
                    sources = src_repository.find_all()
                else:
                    sources.append(src_repository.find(ruleset.get_source_id()))

                for source in sources:
                    if source is None:
                        logger.warning(
                            'EXECUTE_ALL_RULESETS: Import source is missing.'
                        )
                        return False

                    kodi.notify(kodi.translate(41190).format(collection.get_name(), source.get_name()))

                    roms = [*roms_repository.find_roms_by_source(source)]
                    logger.info(f"Processing {len(roms)} ROMs for ruleset")
                    set_counter = 0
                    progress_dialog = kodi.ProgressDialog()
                    progress_dialog.startProgress(kodi.translate(41185), num_steps=len(roms))
                    for rom in roms:
                        progress_dialog.incrementStep()
                        if rom.get_id() in collection_rom_ids:
                            logger.debug(f"ROM {rom.get_name()} already in collection.Skipping")
                            continue

                        if not ruleset.applies_to(rom):
                            continue

                        logger.debug(f"Adding ROM {rom.get_name()} to ROM Collection {collection.get_name()}")
                        repository.add_rom_to_romcollection(romcollection_id, rom.get_id())
                        collection_rom_ids.append(rom.get_id())
                        set_counter += 1

                    progress_dialog.endProgress()
                    progress_dialog.close()
                    counter += set_counter
            uow.commit()

        import_committed = True
    finally:
        if import_operation_id is not None:
            with globals.collection_scan_lock:
                active_import_collection_id = kodi.get_windowprop(
                    'AKL.UpdateCollection.ImportCollectionID'
                )
                active_import_operation_id = kodi.get_windowprop(
                    'AKL.UpdateCollection.ImportOperationID'
                )
                if (
                    active_import_collection_id == romcollection_id
                    and active_import_operation_id == import_operation_id
                ):
                    if bulk_operation_id is not None:
                        if not import_committed:
                            kodi.clear_windowprops(
                                list(collection_scan_queue.ALL_MARKERS),
                                prefix=collection_scan_queue.PREFIX
                            )
                            logger.warning(
                                'BULK_SCAN_ROMS: Import failed or stopped. '
                                'Remaining collection imports cancelled.'
                            )
                            kodi.notify_warn(
                                'Bulk library update stopped. '
                                'Completed work has been preserved.'
                            )
                    else:
                        kodi.clear_windowprops(
                            ['ImportCollectionID', 'ImportOperationID'],
                            prefix='AKL.UpdateCollection.'
                        )
                    if bulk_operation_id is None:
                        logger.info(
                            'UPDATE_ROMCOLLECTION: Final import ownership released '
                            'for collection "{}".'.format(romcollection_id)
                        )

    try:
        AppMediator.async_cmd(
            'RENDER_ROMCOLLECTION_VIEW',
            {'romcollection_id': romcollection_id}
        )

        AppMediator.async_cmd('RENDER_UNASSIGNED_ROMS_VIEW')
        kodi.notify(kodi.translate(41183).format(counter))

    except Exception:
        if bulk_operation_id is None:
            raise

        logger.exception(
            'BULK_SCAN_ROMS: Import committed, but view refresh '
            'or notification dispatch failed.'
        )

    if bulk_operation_id is not None:
        return _continue_bulk_collection_import(
            bulk_operation_id,
            import_operation_id,
            romcollection_id,
            counter
        )

    setup_wizard_collection_id = kodi.get_windowprop(
        'AKL.SetupWizard.CollectionID'
    )

    if setup_wizard_collection_id == romcollection_id:
        logger.info(
            f'SETUP_WIZARD: ROM import completed for collection '
            f'"{romcollection_id}" with {counter} imported ROM(s).'
        )

        kodi.clear_windowprops([
            'AKL.SetupWizard.CollectionID'
        ])

        logger.info(
            f'SETUP_WIZARD: Cleared collection continuation marker '
            f'for "{romcollection_id}".'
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
                'SETUP_WIZARD: Invalid scrape queue found. '
                'Starting a new queue.'
            )
            scrape_queue = []

        if romcollection_id not in scrape_queue:
            scrape_queue.append(romcollection_id)

        kodi.set_windowprop(
            'AKL.SetupWizard.ScrapeQueue',
            json.dumps(scrape_queue)
        )

        logger.info(
            f'SETUP_WIZARD: Added collection "{romcollection_id}" '
            f'to scrape queue. Queue contains '
            f'{len(scrape_queue)} collection(s).'
        )

        setup_another = kodi.dialog_yesno(
            kodi.translate(44116),
            kodi.translate(44117)
        )

        if setup_another:
            logger.info(
                'SETUP_WIZARD: User selected Set Up Another System.'
            )

            AppMediator.async_cmd(
                'SETUP_WIZARD',
                {
                    'setup_wizard_continue': True
                }
            )
            return

        logger.info(
            'SETUP_WIZARD: User finished adding systems. '
            f'{len(scrape_queue)} collection(s) are queued for scraping.'
        )

        scrape_options = collections.OrderedDict()
        scrape_options['SCRAPE_ALL'] = kodi.translate(44118)
        scrape_options['CHOOSE'] = kodi.translate(44119)
        scrape_options['FINISH'] = kodi.translate(44120)

        selected_scrape_option = kodi.OrdDictionaryDialog().select(
            kodi.translate(44121),
            scrape_options
        )

        if selected_scrape_option is None:
            logger.info(
                'SETUP_WIZARD: User cancelled queued scraping menu. '
                'Preserving wizard scrape state.'
            )
            return

        if selected_scrape_option == 'SCRAPE_ALL':
            logger.info(
                'SETUP_WIZARD: User selected Scrape All Now.'
            )

            kodi.set_windowprop(
                'AKL.SetupWizard.PrepareIndex',
                '0'
            )

            first_collection_id = scrape_queue[0]

            logger.info(
                f'SETUP_WIZARD: Starting scrape preparation for '
                f'collection "{first_collection_id}".'
            )

            AppMediator.async_cmd(
                'PREPARE_WIZARD_SYSTEM_SCRAPE',
                {
                    'romcollection_id': first_collection_id
                }
            )
            return

        if selected_scrape_option == 'CHOOSE':
            logger.info(
                'SETUP_WIZARD: User selected Choose What to Scrape.'
            )

            collection_options = collections.OrderedDict()

            uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
            with uow:
                collection_repository = ROMCollectionRepository(uow)

                for queued_collection_id in scrape_queue:
                    romcollection = collection_repository.find_romcollection(
                        queued_collection_id
                    )

                    if romcollection is not None:
                        collection_options[queued_collection_id] = (
                            romcollection.get_name()
                        )

            selected_collections = kodi.MultiSelectDialog().select(
                kodi.translate(44122),
                collection_options,
                preselected=list(collection_options.keys())
            )

            if selected_collections is None:
                logger.info(
                    'SETUP_WIZARD: User cancelled system scrape selection.'
                )
                return

            if not selected_collections:
                logger.info(
                    'SETUP_WIZARD: User selected no systems for scraping.'
                )

                kodi.dialog_OK(
                    kodi.translate(44123),
                    kodi.translate(44121)
                )
                return

            scrape_queue = selected_collections

            kodi.set_windowprop(
                'AKL.SetupWizard.ScrapeQueue',
                json.dumps(scrape_queue)
            )

            logger.info(
                f'SETUP_WIZARD: Updated scrape queue with '
                f'{len(scrape_queue)} selected collection(s).'
            )

            kodi.set_windowprop(
                'AKL.SetupWizard.PrepareIndex',
                '0'
            )

            first_collection_id = scrape_queue[0]

            logger.info(
                f'SETUP_WIZARD: Starting scrape preparation for '
                f'collection "{first_collection_id}".'
            )

            AppMediator.async_cmd(
                'PREPARE_WIZARD_SYSTEM_SCRAPE',
                {
                    'romcollection_id': first_collection_id
                }
            )
            return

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
            'SETUP_WIZARD: User finished setup without '
            'starting queued scraping. Cleared wizard scrape state.'
        )

        AppMediator.sync_cmd(
            'SHOW_AKL_SETUP_COMPLETE',
            {}
        )

# --- Select multiple ROM collections for bulk scraping ---
@AppMediator.register('SCRAPE_SYSTEMS')
def cmd_scrape_systems(args):
    logger.info('SCRAPE_SYSTEMS: Starting bulk system scrape selection.')

    collection_options = collections.OrderedDict()

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)

        for romcollection in sorted(
            collection_repository.find_all_romcollections(),
            key=lambda item: (
                item.get_name().casefold(),
                item.get_id(),
            ),
        ):
            collection_options[romcollection.get_id()] = romcollection.get_name()

    if not collection_options:
        logger.warning('SCRAPE_SYSTEMS: No ROM collections are available.')
        kodi.notify_warn(kodi.translate(44154))
        return

    selected_collections = kodi.MultiSelectDialog().select(
        kodi.translate(44153),
        collection_options,
        preselected=list(collection_options.keys()),
        allow_select_all_none=True
    )

    if selected_collections is None:
        logger.info('SCRAPE_SYSTEMS: User cancelled system selection.')
        return

    if not selected_collections:
        logger.info('SCRAPE_SYSTEMS: User selected no systems.')
        return

    logger.info(
        f'SCRAPE_SYSTEMS: User selected '
        f'{len(selected_collections)} collection(s): '
        f'{selected_collections}'
    )

    first_collection_id = selected_collections[0]

    logger.info(
        f'SCRAPE_SYSTEMS: Starting bulk scrape configuration using '
        f'collection "{first_collection_id}".'
    )

    AppMediator.async_cmd(
        'SCRAPE_SYSTEM',
        {
            'romcollection_id': first_collection_id,
            'bulk_system_scrape_queue': selected_collections
        }
    )


# --- Remove dead/missing ROMs from collection ---
@AppMediator.register('REMOVE_DEAD_ROMS_COLLECTION')
def cmd_remove_dead_roms_collection(args):
    """Check one collection using protected dead ROM removal."""

    from resources.lib.dead_rom_dialogs import (
        run_dead_rom_removal,
    )

    collection_id = args.get("romcollection_id")

    if (
        not isinstance(collection_id, str)
        or not collection_id.strip()
    ):
        logger.warning(
            "REMOVE_DEAD_ROMS_COLLECTION: "
            "No valid collection ID supplied."
        )
        kodi.notify_warn(kodi.translate(40951))
        return

    return run_dead_rom_removal(
        [("collection", collection_id)]
    )

@AppMediator.register('CLEAR_ROMS')
def cmd_clear_roms(args):
    romcollection_id: str = args['romcollection_id'] if 'romcollection_id' in args else None

    uow = UnitOfWork(globals.g_PATHS.DATABASE_FILE_PATH)
    with uow:
        collection_repository = ROMCollectionRepository(uow)
        roms_repository = ROMsRepository(uow)

        romcollection = collection_repository.find_romcollection(romcollection_id)
        roms = roms_repository.find_roms_by_romcollection(romcollection)

        # If collection is empty (no ROMs) do nothing
        num_roms = len([*roms])
        if num_roms == 0:
            kodi.dialog_OK(kodi.translate(41151))
            return

        # Confirm user wants to delete ROMs
        ret = kodi.dialog_yesno(kodi.translate(41142).format(romcollection.get_name(), num_roms))
        if not ret:
            return

        # --- If there is a No-Intro XML DAT configured remove it ---
        # TODO fix
        # romcollection.reset_nointro_xmldata()
        collection_repository.remove_all_roms_in_collection(romcollection_id)
        uow.commit()

    AppMediator.async_cmd('RENDER_ROMCOLLECTION_VIEW', {'romcollection_id': romcollection_id})
    AppMediator.async_cmd('RENDER_CATEGORY_VIEW', {'category_id': romcollection.get_parent_id()})
    AppMediator.async_cmd('RENDER_UNASSIGNED_ROMS_VIEW')
    kodi.notify(kodi.translate(40977))



def _continue_bulk_collection_import(
    bulk_operation_id,
    import_operation_id,
    romcollection_id,
    imported_count
):
    """Advance the bulk queue after a committed collection import."""
    prefix = collection_scan_queue.PREFIX

    with globals.collection_scan_lock:
        if (
            kodi.get_windowprop(prefix + 'BulkOperationID')
                != bulk_operation_id
            or kodi.get_windowprop(prefix + 'ImportOperationID')
                != import_operation_id
            or kodi.get_windowprop(prefix + 'ImportCollectionID')
                != romcollection_id
        ):
            logger.warning(
                'BULK_SCAN_ROMS: Stale import continuation rejected.'
            )
            return False

        try:
            queue = collection_scan_queue.decode_queue(
                kodi.get_windowprop(prefix + 'BulkCollectionQueue')
            )

            if queue[0] != romcollection_id:
                raise ValueError('Unexpected completed collection.')

            queue.pop(0)

            if kodi.get_windowprop(
                prefix + 'BulkCancelRequested'
            ) == bulk_operation_id:
                kodi.clear_windowprops(
                    list(collection_scan_queue.ALL_MARKERS),
                    prefix=prefix
                )

                logger.info(
                    'BULK_SCAN_ROMS: Cancellation completed after '
                    'collection %s committed.',
                    romcollection_id
                )

                kodi.notify_warn(
                    'Bulk library update cancelled. '
                    'Completed work has been preserved.'
                )
                return False

            logger.info(
                'BULK_SCAN_ROMS: Completed collection %s; '
                '%d ROM(s) imported; %d collection(s) remaining.',
                romcollection_id,
                imported_count,
                len(queue)
            )

            if not queue:
                kodi.clear_windowprops(
                    list(collection_scan_queue.ALL_MARKERS),
                    prefix=prefix
                )

                logger.info(
                    'BULK_SCAN_ROMS: All selected library updates completed.'
                )
                kodi.notify('Bulk ROM library update completed.')
                return True

            next_collection_id = queue[0]
            next_operation_id = uuid.uuid4().hex

            kodi.set_windowprop(
                prefix + 'BulkCollectionQueue',
                collection_scan_queue.encode_queue(queue)
            )
            kodi.set_windowprop(
                prefix + 'ImportCollectionID',
                next_collection_id
            )
            kodi.set_windowprop(
                prefix + 'ImportOperationID',
                next_operation_id
            )

            AppMediator.async_cmd(
                'EXECUTE_ALL_RULESETS',
                {
                    'romcollection_id': next_collection_id,
                    'import_operation_id': next_operation_id,
                    'bulk_operation_id': bulk_operation_id
                }
            )

            return True

        except Exception:
            logger.exception(
                'BULK_SCAN_ROMS: Collection continuation failed.'
            )

            kodi.clear_windowprops(
                list(collection_scan_queue.ALL_MARKERS),
                prefix=prefix
            )

            kodi.notify_warn(
                'Bulk library update stopped. '
                'Completed work has been preserved.'
            )
            return False
