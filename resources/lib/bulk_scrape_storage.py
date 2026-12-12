"""Transactional storage coordinator for authorized bulk scrape results."""

import copy

from akl import constants

from .bulk_scrape_merge import (
    merge_scraped_rom_metadata,
    merge_scraped_rom_assets,
    merge_scraped_rom_tags,
)


class BulkScrapeStorageError(RuntimeError):
    """Bulk scrape result storage could not be completed."""


def _resolve_storage_settings(approved):
    """Resolve permitted storage operations from approved settings."""

    metadata_policy = approved["scrape_metadata_policy"]
    artwork_policy = approved["scrape_assets_policy"]

    metadata_policies = {
        constants.SCRAPE_ACTION_NONE,
        constants.SCRAPE_POLICY_TITLE_ONLY,
        constants.SCRAPE_POLICY_LOCAL_ONLY,
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        constants.SCRAPE_POLICY_SCRAPE_ONLY,
    }

    artwork_policies = {
        constants.SCRAPE_ACTION_NONE,
        constants.SCRAPE_POLICY_LOCAL_ONLY,
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        constants.SCRAPE_POLICY_SCRAPE_ONLY,
    }

    selection_modes = {
        constants.SCRAPE_AUTOMATIC,
        constants.SCRAPE_MANUAL,
    }

    if metadata_policy not in metadata_policies:
        raise BulkScrapeStorageError(
            "Unsupported approved metadata policy."
        )

    if artwork_policy not in artwork_policies:
        raise BulkScrapeStorageError(
            "Unsupported approved artwork policy."
        )

    for field in (
        "search_term_mode",
        "game_selection_mode",
        "asset_selection_mode",
    ):
        if approved[field] not in selection_modes:
            raise BulkScrapeStorageError(
                "Unsupported approved selection mode."
            )

    metadata_ids = list(
        approved["metadata_IDs_to_scrape"]
    )

    artwork_ids = list(
        approved["asset_IDs_to_scrape"]
    )

    if not set(metadata_ids).issubset(
        constants.METADATA_IDS
    ):
        raise BulkScrapeStorageError(
            "Unsupported approved metadata field."
        )

    if not set(artwork_ids).issubset(
        constants.ROM_ASSET_ID_LIST
    ):
        raise BulkScrapeStorageError(
            "Unsupported approved artwork type."
        )

    # Incoming bulk results do not yet carry verified local
    # versus remote provenance. Do not authorize remote
    # result storage under a local-only policy.
    if metadata_policy == constants.SCRAPE_ACTION_NONE:
        metadata_ids = []

    elif metadata_policy == constants.SCRAPE_POLICY_TITLE_ONLY:
        metadata_ids = [
            field_id
            for field_id in metadata_ids
            if field_id == constants.META_TITLE_ID
        ]

    if artwork_policy == constants.SCRAPE_ACTION_NONE:
        artwork_ids = []

    return {
        "metadata_ids": metadata_ids,
        "artwork_ids": artwork_ids,
        "tags_selected": (
            constants.META_TAGS_ID in metadata_ids
        ),
        "overwrite_metadata": (
            metadata_policy != constants.SCRAPE_ACTION_NONE
            and approved["overwrite_existing_meta"]
        ),
        "overwrite_artwork": (
            artwork_policy != constants.SCRAPE_ACTION_NONE
            and approved["overwrite_existing_assets"]
        ),
        "ignore_title": approved["ignore_scrap_title"],
    }


def _prepare_result_batch(results):
    """Detach incoming results and validate their identities."""

    if not isinstance(results, (list, tuple)):
        raise BulkScrapeStorageError(
            "Invalid bulk scrape result batch."
        )

    detached_results = []
    result_ids = []
    seen_ids = set()

    for result in results:
        if not callable(
            getattr(result, "get_custom_attribute", None)
        ):
            raise BulkScrapeStorageError(
                "Invalid scraper result object."
            )

        detached = copy.deepcopy(result)

        rom_id = detached.get_custom_attribute("id")

        if not isinstance(rom_id, str) or not rom_id.strip():
            raise BulkScrapeStorageError(
                "Invalid scraper result ROM ID."
            )

        if rom_id in seen_ids:
            raise BulkScrapeStorageError(
                "Duplicate ROM IDs in scrape results."
            )

        seen_ids.add(rom_id)
        result_ids.append(rom_id)
        detached_results.append(detached)

    return detached_results, result_ids


def _merge_and_persist(repository, original, result, policy):
    """Apply only approved changes to an existing ROM."""

    merged = merge_scraped_rom_metadata(
        original,
        result,
        policy["metadata_ids"],
        overwrite_existing_metadata=policy[
            "overwrite_metadata"
        ],
        ignore_scrap_title=policy["ignore_title"],
    )

    merged = merge_scraped_rom_assets(
        merged,
        result,
        policy["artwork_ids"],
        overwrite_existing_assets=policy[
            "overwrite_artwork"
        ],
    )

    merged = merge_scraped_rom_tags(
        merged,
        result,
        tags_selected=policy["tags_selected"],
    )

    metadata_changed = (
        repository.update_scraped_rom_metadata(
            original,
            merged
        )
    )

    artwork_changed = (
        repository.update_scraped_rom_assets(
            original,
            merged,
            policy["artwork_ids"],
            overwrite_existing_assets=policy[
                "overwrite_artwork"
            ],
        )
    )

    tags_changed = (
        repository.update_scraped_rom_tags(
            original,
            merged,
            tags_selected=policy["tags_selected"],
        )
    )

    return (
        metadata_changed,
        artwork_changed,
        tags_changed,
    )


def store_bulk_scrape_results(
    session_manager,
    session_id,
    scraper_id,
    results,
    unit_of_work_factory,
    repository_factory,
):
    """Store one authorized batch in a single transaction.

    Factories must provide a fresh unit of work and a repository
    bound to that unit of work.

    No caller-supplied scraper settings are accepted.

    Physical artwork files and NFO files are not modified.
    """

    detached_results, result_ids = _prepare_result_batch(
        results
    )

    approved = session_manager.get_approved_settings(
        session_id
    )

    policy = _resolve_storage_settings(approved)

    storage_token = session_manager.begin_storage(
        session_id,
        scraper_id,
        result_ids
    )

    uow = None
    opened = False
    committed = False
    commit_attempted = False
    rollback_confirmed = False
    transaction_uncertain = False

    operation_error = None
    rollback_error = None
    cleanup_error = None

    recovery_required = False
    recovery_message = None

    changed_count = 0
    metadata_count = 0
    artwork_count = 0
    tags_count = 0

    try:
        if detached_results:
            uow = unit_of_work_factory()

            uow.open_session()
            opened = True

            uow.begin_immediate()

            repository = repository_factory(uow)

            for rom_id, result in zip(
                result_ids,
                detached_results
            ):
                original = repository.find_rom(rom_id)

                if (
                    original is None
                    or original.get_id() != rom_id
                ):
                    raise BulkScrapeStorageError(
                        "Authorized ROM no longer exists."
                    )

                changes = _merge_and_persist(
                    repository,
                    original,
                    result,
                    policy
                )

                if any(changes):
                    changed_count += 1

                if changes[0]:
                    metadata_count += 1

                if changes[1]:
                    artwork_count += 1

                if changes[2]:
                    tags_count += 1

            # Commit explicitly before finalizing the session.
            commit_attempted = True

            uow.conn.commit()

        committed = True

    except BaseException as exc:
        operation_error = exc

        if opened:
            try:
                # If commit raised after ending the transaction,
                # rollback alone cannot establish whether the
                # preceding commit actually succeeded.
                if (
                    commit_attempted
                    and not uow.conn.in_transaction
                ):
                    transaction_uncertain = True
                    recovery_required = True
                    recovery_message = (
                        "Bulk storage commit outcome "
                        "could not be confirmed."
                    )

                # Use the UOW rollback operation so that any
                # deferred commit authorization is also cleared.
                uow.rollback()

                if uow.conn.in_transaction:
                    transaction_uncertain = True
                    recovery_required = True
                    recovery_message = (
                        "Bulk storage transaction "
                        "remains active after rollback."
                    )
                else:
                    rollback_confirmed = True

            except BaseException as exc_rollback:
                rollback_error = exc_rollback
                transaction_uncertain = True

                recovery_required = True
                recovery_message = (
                    "Bulk storage rollback "
                    "could not be confirmed."
                )

    finally:
        if opened:
            try:
                # Never allow cleanup to commit pending writes.
                uow._commit = False

                uow.close_session()

            except BaseException as exc_cleanup:
                cleanup_error = exc_cleanup

    # Determine resource closure separately from the
    # transaction outcome. A cleanup exception alone does
    # not establish whether the connection remains open.
    closure_confirmed = True

    if uow is not None:
        reported_closure = getattr(
            uow,
            "connection_closure_confirmed",
            None
        )

        if type(reported_closure) is bool:
            closure_confirmed = reported_closure

        elif opened:
            # Compatibility with isolated test adapters.
            # A successful close is sufficient; an exception
            # without explicit closure evidence is not.
            closure_confirmed = cleanup_error is None

        else:
            # An adapter that failed to open without exposing
            # closure evidence cannot establish safe cleanup.
            closure_confirmed = False

    if not closure_confirmed:
        recovery_required = True

        if recovery_message is None:
            recovery_message = (
                "Bulk storage database connection "
                "closure could not be confirmed."
            )

    # Finalize only after all transaction cleanup attempts.
    # The storage ownership token remains protected until here.

    if recovery_required:
        transaction_outcome = "unknown"
        recovery_count = None

        if not transaction_uncertain:
            if committed:
                transaction_outcome = "committed"
                recovery_count = len(result_ids)

            elif rollback_confirmed or not opened:
                transaction_outcome = "not_committed"
                recovery_count = 0

        # Keep unresolved resources alive outside this
        # function. Never include the UOW in session snapshots
        # or public storage responses.
        if not closure_confirmed:
            session_manager._recovery_uow = uow

        session_manager.require_recovery(
            session_id,
            storage_token,
            recovery_message,
            transaction_outcome=transaction_outcome,
            stored_count=recovery_count,
            connection_closure_confirmed=closure_confirmed
        )

        cause = (
            rollback_error
            if rollback_error is not None
            else cleanup_error
            if cleanup_error is not None
            else operation_error
        )

        raise BulkScrapeStorageError(
            recovery_message
        ) from cause

    if not committed:
        session_manager.finish(
            session_id,
            "failed",
            stored_count=0,
            message="Bulk result storage failed.",
            storage_token=storage_token
        )

        if (
            operation_error is not None
            and not isinstance(operation_error, Exception)
        ):
            raise operation_error

        raise BulkScrapeStorageError(
            "Bulk scrape results were not stored."
        ) from operation_error

    warnings = []

    if cleanup_error is not None:
        warnings.append(
            "Results committed; "
            "database cleanup reported an error."
        )

    completion_message = (
        warnings[0]
        if warnings
        else "Bulk result storage completed."
    )

    completed = session_manager.finish(
        session_id,
        "completed",
        stored_count=len(result_ids),
        message=completion_message,
        storage_token=storage_token
    )

    outcome = {
        "session": completed,
        "stored_count": len(result_ids),
        "changed_count": changed_count,
        "unchanged_count": len(result_ids) - changed_count,
        "metadata_changed_count": metadata_count,
        "artwork_changed_count": artwork_count,
        "tags_changed_count": tags_count,
    }

    # Preserve the existing successful response structure.
    # Only include warnings when an actual warning exists.
    if warnings:
        outcome["warnings"] = warnings

    return outcome




def _prepare_pending_artwork_batch(
    pending_artwork,
    result_ids,
    approved,
    policy,
):
    """Validate submitted artwork against the authorized batch."""

    if pending_artwork is None:
        return {}

    if not isinstance(pending_artwork, list):
        raise BulkScrapeStorageError(
            "Invalid pending artwork inventory."
        )

    if not pending_artwork:
        return {}

    if (
        approved["scrape_assets_policy"] not in (constants.SCRAPE_POLICY_SCRAPE_ONLY, constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE)
        or approved["asset_selection_mode"]
            not in (constants.SCRAPE_AUTOMATIC, constants.SCRAPE_MANUAL)
    ):
        raise BulkScrapeStorageError(
            "Pending artwork is not authorized by scrape settings."
        )

    required_fields = {
        "rom_id",
        "asset_id",
        "original_path",
        "final_path",
        "temporary_path",
    }

    authorized_ids = set(result_ids)
    authorized_assets = set(policy["artwork_ids"])

    grouped = {}
    seen = set()

    if len(pending_artwork) > (
        len(authorized_ids) * len(authorized_assets)
    ):
        raise BulkScrapeStorageError(
            "Pending artwork inventory exceeds authorized scope."
        )

    for item in pending_artwork:
        if not isinstance(item, dict) or set(item) != required_fields:
            raise BulkScrapeStorageError(
                "Invalid pending artwork record."
            )

        for field in required_fields:
            value = item[field]

            if (
                not isinstance(value, str)
                or any(ord(character) < 32 for character in value)
                or (
                    field != "original_path"
                    and not value.strip()
                )
            ):
                raise BulkScrapeStorageError(
                    "Invalid pending artwork value."
                )

        rom_id = item["rom_id"]
        asset_id = item["asset_id"]

        if rom_id not in authorized_ids:
            raise BulkScrapeStorageError(
                "Pending artwork ROM was not authorized."
            )

        if asset_id not in authorized_assets:
            raise BulkScrapeStorageError(
                "Pending artwork type was not authorized."
            )

        identity = (rom_id, asset_id)

        if identity in seen:
            raise BulkScrapeStorageError(
                "Duplicate pending artwork identity."
            )

        seen.add(identity)

        grouped.setdefault(rom_id, []).append(dict(item))

    return grouped



def _storage_artwork_identity(path):
    """Compare native and network transaction destinations."""
    from resources.lib.bulk_artwork_ownership import (
        network_artwork_identity,
        normalize_artwork_path,
    )

    network = network_artwork_identity(path)

    if network is not None:
        return ("network", network)

    native = normalize_artwork_path(path)

    if native is None:
        return None

    return ("native", native)


def _authorize_standard_smb_artwork(
    connection,
    item,
    original_path,
    expected_directory,
    expected_identifier,
    policy,
    translate,
):
    """Authorize SMB artwork without modifying physical files."""
    import logging
    from pathlib import PurePosixPath

    from akl.utils import io, text
    from akl.standard_media import (
        standard_asset_extension_supported,
        validate_standard_asset_file,
        validate_standard_media_url,
    )

    from resources.lib.vfs_artwork_paths import (
        parse_smb_path,
        smb_identity,
    )

    from resources.lib.vfs_artwork_backend import (
        KodiVFSArtworkBackend,
    )

    from resources.lib.bulk_artwork_ownership import (
        ArtworkOwnershipError,
        artwork_paths_match,
        require_exclusive_artwork_owner,
    )

    directory = translate(expected_directory)

    if not directory.lower().startswith("smb://"):
        raise BulkScrapeStorageError(
            "SMB destination requires a configured SMB directory."
        )

    submitted_final = item["final_path"]
    temporary = item["temporary_path"]

    if not all(
        value.lower().startswith("smb://")
        for value in (submitted_final, temporary)
    ):
        raise BulkScrapeStorageError(
            "Mixed SMB and native artwork paths."
        )

    try:
        directory_identity = smb_identity(directory)
        final_identity = smb_identity(submitted_final)
        temporary_identity = smb_identity(temporary)

        _, final_parts = parse_smb_path(submitted_final)
        _, temporary_parts = parse_smb_path(temporary)

    except ValueError as exc:
        raise BulkScrapeStorageError(
            "Invalid SMB artwork path."
        ) from exc

    if (
        len(final_parts) < 2
        or len(temporary_parts) < 2
        or submitted_final.endswith("/")
        or temporary.endswith("/")
    ):
        raise BulkScrapeStorageError(
            "Expected SMB artwork files."
        )

    filename = text.str_to_filename_str(expected_identifier)

    if (
        not filename
        or filename in (".", "..")
        or "/" in filename
        or chr(92) in filename
        or ":" in filename
    ):
        raise BulkScrapeStorageError(
            "Invalid server artwork identifier."
        )

    extension = PurePosixPath(
        final_parts[-1]
    ).suffix.lower()

    asset_type = item["asset_id"]

    if (
        extension == ".url"
        or not standard_asset_extension_supported(
            asset_type, extension
        )
    ):
        raise BulkScrapeStorageError(
            "Unsupported staged artwork extension."
        )

    expected = (
        io.FileName(expected_directory) + filename
    ).append(extension).getPath()

    expected_physical = translate(expected)

    try:
        expected_identity = smb_identity(expected_physical)
    except ValueError as exc:
        raise BulkScrapeStorageError(
            "Invalid configured SMB artwork destination."
        ) from exc

    if (
        expected_identity != final_identity
        or (
            expected_identity[0],
            expected_identity[1][:-1],
        ) != directory_identity
    ):
        raise BulkScrapeStorageError(
            "Artwork destination does not match configured filename."
        )

    if (
        temporary_identity[0],
        temporary_identity[1][:-1],
    ) != directory_identity:
        raise BulkScrapeStorageError(
            "Staged artwork is outside the configured directory."
        )

    temporary_name = temporary_parts[-1]

    if (
        not temporary_name.startswith("akl-artwork-")
        or temporary_name.startswith("akl-artwork-backup-")
        or not temporary_name.endswith(".tmp")
        or temporary_identity == expected_identity
    ):
        raise BulkScrapeStorageError(
            "Invalid SMB staging filename."
        )

    if final_parts[-1].lower().startswith(
        ("akl-artwork-", ".akl-artwork-")
    ):
        raise BulkScrapeStorageError(
            "Reserved artwork destination."
        )

    backend = KodiVFSArtworkBackend()

    if not backend.exists(temporary):
        raise BulkScrapeStorageError(
            "Staged SMB artwork is missing."
        )

    final_exists = backend.exists(expected_physical)

    if final_exists and not policy["overwrite_artwork"]:
        return None

    try:
        owner_id = require_exclusive_artwork_owner(
            connection,
            expected_physical,
            item["rom_id"],
            asset_type,
            translate=translate,
        )

        # Preserve the standard scraper's existing policy:
        # never overwrite an unreferenced destination.
        if final_exists:
            if owner_id is None or not original_path:
                return None

            if not artwork_paths_match(
                original_path,
                expected_physical,
                translate=translate,
            ):
                return None

        original_is_remote = False

        if original_path:
            try:
                validate_standard_media_url(
                    original_path,
                    allow_plugin=True,
                )
                original_is_remote = True
            except ValueError:
                pass

        if original_path and not original_is_remote:
            require_exclusive_artwork_owner(
                connection,
                original_path,
                item["rom_id"],
                asset_type,
                translate=translate,
            )

        # A staging file must never be referenced by the library.
        temporary_owner = require_exclusive_artwork_owner(
            connection,
            temporary,
            item["rom_id"],
            asset_type,
            translate=translate,
        )

        if temporary_owner is not None:
            return None

    except ArtworkOwnershipError as exc:
        logging.getLogger(__name__).warning(
            "STANDARD_SMB_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
            item["rom_id"],
            asset_type,
            str(exc),
        )
        return None

    payload = backend.read(temporary)

    validate_standard_asset_file(
        payload,
        asset_type,
        extension,
    )

    return {
        "rom_id": item["rom_id"],
        "asset_id": asset_type,
        "original_path": original_path or "",
        "final_path": expected,
        "physical_final_path": expected_physical,
        "temporary_path": temporary,
        "overwrite": policy["overwrite_artwork"],
    }


def _authorize_pending_artwork(
    connection,
    item,
    original_path,
    expected_directory,
    expected_identifier,
    policy,
    *,
    standard_media=False,
):
    """Authorize a staged image using server-derived ROM information.

    The caller must derive the original artwork reference,
    directory and identifier from the authorized ROM inventory,
    never from the submitted result.
    """

    import os
    from pathlib import Path

    from akl.utils import io, text
    from akl.bulk_artwork import (
        validate_bulk_asset_file,
        bulk_asset_extension_supported,
        BULK_MAX_FILE_BYTES,
    )

    from resources.lib.bulk_artwork_ownership import (
        ArtworkOwnershipError,
        normalize_artwork_path,
        require_exclusive_artwork_owner,
    )

    if type(standard_media) is not bool:
        raise BulkScrapeStorageError(
            "Invalid standard media mode."
        )

    if standard_media:
        from akl.standard_media import (
            standard_asset_extension_supported,
            validate_standard_asset_file,
            validate_standard_media_url,
        )

    required_fields = {
        "rom_id",
        "asset_id",
        "original_path",
        "final_path",
        "temporary_path",
    }

    if not isinstance(item, dict) or set(item) != required_fields:
        raise BulkScrapeStorageError(
            "Invalid pending artwork record."
        )

    for field in required_fields:
        value = item[field]

        if (
            not isinstance(value, str)
            or any(ord(character) < 32 for character in value)
            or (field != "original_path" and not value.strip())
        ):
            raise BulkScrapeStorageError(
                "Invalid pending artwork value."
            )

    asset_type = item["asset_id"]

    if asset_type not in policy["artwork_ids"]:
        raise BulkScrapeStorageError(
            "Artwork type was not approved."
        )

    if item["original_path"] != (original_path or ""):
        raise BulkScrapeStorageError(
            "Original artwork reference has changed."
        )

    if original_path and not policy["overwrite_artwork"]:
        __import__("logging").getLogger(__name__).warning(
            "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
            item["rom_id"], asset_type,
            'original_path and not policy["overwrite_artwork"]',
        )
        return None

    def translate(value):
        if not value:
            return value

        if (
            "://" in value
            and not value.lower().startswith("special://")
        ):
            return value

        return io.FileName(value).getPathTranslated()

    if not expected_directory:
        __import__("logging").getLogger(__name__).warning(
            "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
            item["rom_id"], asset_type,
            'not expected_directory',
        )
        return None

    if standard_media and any(
        value.lower().startswith("smb://")
        for value in (
            translate(expected_directory),
            translate(item["final_path"]),
            item["temporary_path"],
        )
    ):
        return _authorize_standard_smb_artwork(
            connection,
            item,
            original_path,
            expected_directory,
            expected_identifier,
            policy,
            translate,
        )

    directory = Path(translate(expected_directory))

    if not directory.is_absolute() or not directory.is_dir():
        __import__("logging").getLogger(__name__).warning(
            "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
            item["rom_id"], asset_type,
            'not directory.is_absolute() or not directory.is_dir()',
        )
        return None

    directory = directory.resolve(strict=True)

    filename = text.str_to_filename_str(
        expected_identifier
    )

    if (
        not filename
        or filename in (".", "..")
        or "/" in filename
        or chr(92) in filename
        or ":" in filename
    ):
        raise BulkScrapeStorageError(
            "Invalid server artwork identifier."
        )

    final = Path(translate(item["final_path"]))

    if not final.is_absolute():
        raise BulkScrapeStorageError(
            "Artwork destination must be absolute."
        )

    extension = final.suffix.lower()

    extension_supported = (
        standard_asset_extension_supported
        if standard_media
        else bulk_asset_extension_supported
    )

    if not extension_supported(
        asset_type, extension
    ):
        raise BulkScrapeStorageError(
            "Unsupported staged artwork extension."
        )

    expected = directory / (filename + extension)

    configured_directory = io.FileName(expected_directory)

    expected_FN = (
        configured_directory + filename
    ).append(extension)

    expected_logical_path = expected_FN.getPath()

    if (
        normalize_artwork_path(
            expected_logical_path,
            translate
        )
        != normalize_artwork_path(str(expected))
    ):
        raise BulkScrapeStorageError(
            "Configured artwork destination is inconsistent."
        )

    if (
        normalize_artwork_path(str(final))
        != normalize_artwork_path(str(expected))
    ):
        raise BulkScrapeStorageError(
            "Artwork destination does not match configured filename."
        )

    if final.is_symlink() or expected.is_symlink():
        raise BulkScrapeStorageError(
            "Artwork destination is a symbolic link."
        )

    final = expected

    temporary = Path(item["temporary_path"])

    if (
        not temporary.is_absolute()
        or temporary.parent.resolve(strict=True) != directory
        or not temporary.name.startswith(".akl-artwork-")
        or temporary.name.startswith(".akl-artwork-backup-")
        or temporary.suffix != ".tmp"
        or temporary.is_symlink()
        or not temporary.is_file()
    ):
        raise BulkScrapeStorageError(
            "Invalid staged artwork location."
        )

    temporary = directory / temporary.name

    if temporary.is_symlink() or not temporary.is_file():
        raise BulkScrapeStorageError(
            "Canonical staged artwork location is invalid."
        )

    if temporary.stat().st_nlink != 1:
        raise BulkScrapeStorageError(
            "Staged artwork has multiple physical links."
        )

    if final.exists():
        if not final.is_file() or final.stat().st_nlink != 1:
            __import__("logging").getLogger(__name__).warning(
                "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
                item["rom_id"], asset_type,
                'not final.is_file() or final.stat().st_nlink != 1',
            )
            return None

        if not policy["overwrite_artwork"]:
            __import__("logging").getLogger(__name__).warning(
                "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
                item["rom_id"], asset_type,
                'not policy["overwrite_artwork"]',
            )
            return None

    try:
        owner_id = require_exclusive_artwork_owner(
            connection,
            str(final),
            item["rom_id"],
            asset_type,
            translate=translate,
        )

    except ArtworkOwnershipError as artwork_error:
        # Shared or differently owned artwork is preserved.
        __import__("logging").getLogger(__name__).warning(
            "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
            item["rom_id"], asset_type,
            str(artwork_error),
        )
        return None

    if final.exists():
        if owner_id is None:
            if standard_media:
                __import__("logging").getLogger(__name__).warning(
                    "STANDARD_ARTWORK_AUTH: Preserving unreferenced "
                    "destination ROM=%s asset=%s",
                    item["rom_id"], asset_type,
                )
                return None

            # An unreferenced destination may be replaced only
            # when retiring exclusively owned artwork with a
            # different extension and the same standard filename.
            superseded = _prepare_superseded_artwork(
                connection,
                {
                    "rom_id": item["rom_id"],
                    "asset_id": asset_type,
                    "original_path": original_path or "",
                    "physical_final_path": str(final),
                    "overwrite": policy["overwrite_artwork"],
                },
            )

            if (
                superseded is None
                or not bulk_asset_extension_supported(
                    asset_type,
                    Path(superseded["old_path"]).suffix.lower(),
                )
            ):
                __import__("logging").getLogger(__name__).warning(
                    "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
                    item["rom_id"], asset_type,
                    "Unreferenced destination without safe superseded artwork",
                )
                return None

            __import__("logging").getLogger(__name__).info(
                "BULK_ARTWORK_AUTH: Allowing cross-extension replacement "
                "of unreferenced destination ROM=%s asset=%s",
                item["rom_id"], asset_type,
            )

        else:
            if not original_path:
                __import__("logging").getLogger(__name__).warning(
                    "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
                    item["rom_id"], asset_type,
                    "not original_path",
                )
                return None

            if (
                normalize_artwork_path(
                    original_path,
                    translate
                )
                != normalize_artwork_path(str(final))
            ):
                __import__("logging").getLogger(__name__).warning(
                    "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
                    item["rom_id"], asset_type,
                    "Existing destination differs from original artwork",
                )
                return None

    # Protect the original file even when the downloaded
    # image uses a different extension.
    original_is_remote = False

    if standard_media and original_path:
        try:
            validate_standard_media_url(
                original_path,
                allow_plugin=True,
            )
            original_is_remote = True
        except ValueError:
            pass

    if original_path and not original_is_remote:
        try:
            require_exclusive_artwork_owner(
                connection,
                original_path,
                item["rom_id"],
                asset_type,
                translate=translate,
            )

        except ArtworkOwnershipError as artwork_error:
            __import__("logging").getLogger(__name__).warning(
                "BULK_ARTWORK_AUTH: Rejected ROM=%s asset=%s reason=%s",
                item["rom_id"], asset_type,
                str(artwork_error),
            )
            return None

    if standard_media:
        # Standard scraping supports manuals and legacy videos.
        # Do not apply the bulk-specific file size restriction.
        with temporary.open("rb") as stream:
            payload = stream.read()

        validate_standard_asset_file(
            payload,
            asset_type,
            extension,
        )
    else:
        # Preserve existing bulk validation and size limits.
        maximum_bytes = BULK_MAX_FILE_BYTES

        with temporary.open("rb") as stream:
            payload = stream.read(maximum_bytes + 1)

        if not payload or len(payload) > maximum_bytes:
            raise BulkScrapeStorageError(
                "Invalid staged artwork size."
            )

        validate_bulk_asset_file(
            payload,
            extension.lstrip(".")
        )

    __import__("logging").getLogger(__name__).info(
        "BULK_ARTWORK_AUTH: Authorized ROM=%s asset=%s overwrite=%s",
        item["rom_id"], asset_type, policy["overwrite_artwork"],
    )
    return {
        "rom_id": item["rom_id"],
        "asset_id": asset_type,
        "original_path": original_path or "",
        "final_path": expected_logical_path,
        "physical_final_path": str(final),
        "temporary_path": str(temporary),
        "overwrite": policy["overwrite_artwork"],
    }



def _prepare_superseded_artwork(
    connection,
    authorized,
):
    """Identify an exclusively owned standard image to retire."""

    from pathlib import Path

    from akl.utils import io

    from resources.lib.bulk_artwork_files import (
        artwork_digest,
    )

    from resources.lib.bulk_artwork_ownership import (
        normalize_artwork_path,
        require_exclusive_artwork_owner,
    )

    if not authorized["overwrite"]:
        return None

    original_path = authorized["original_path"]

    if not original_path:
        return None

    def translate(value):
        if not value:
            return value

        if (
            "://" in value
            and not value.lower().startswith("special://")
        ):
            return value

        return io.FileName(value).getPathTranslated()

    try:
        old = Path(translate(original_path))
        new = Path(authorized["physical_final_path"])

        if not old.is_absolute():
            return None

        if old.is_symlink() or not old.is_file():
            return None

        if old.stat().st_nlink != 1:
            return None

        if old.parent.resolve() != new.parent.resolve():
            return None

        if old.stem.casefold() != new.stem.casefold():
            return None

        if old.suffix.lower() not in (
            ".png", ".jpg", ".jpeg", ".gif",
            ".bmp", ".webp", ".mp4",
        ):
            return None

        if old.suffix.lower() == new.suffix.lower():
            return None

        if (
            normalize_artwork_path(str(old))
            == normalize_artwork_path(str(new))
        ):
            return None

        owner_id = require_exclusive_artwork_owner(
            connection,
            original_path,
            authorized["rom_id"],
            authorized["asset_id"],
            translate=translate,
        )

        if owner_id is None:
            return None

        return {
            "old_path": str(old.resolve(strict=True)),
            "new_path": str(new),
            "digest": artwork_digest(old),
            "rom_id": authorized["rom_id"],
            "asset_id": authorized["asset_id"],
        }

    except Exception:
        # Cleanup is optional. Preserve the original file
        # whenever its ownership cannot be established.
        return None


def _cleanup_superseded_artwork(
    owner,
    database_path,
    database_id,
    candidates,
):
    """Remove obsolete images only after confirmed storage."""

    import sqlite3
    from pathlib import Path

    from akl.utils import io

    from resources.lib.bulk_artwork_files import (
        artwork_digest,
    )

    from resources.lib.bulk_artwork_ownership import (
        artwork_is_unreferenced,
        require_exclusive_artwork_owner,
    )

    from resources.lib.bulk_scrape_recovery import (
        read_database_identity,
    )

    warnings = []

    if not candidates:
        return warnings

    def translate(value):
        if not value:
            return value

        if (
            "://" in value
            and not value.lower().startswith("special://")
        ):
            return value

        return io.FileName(value).getPathTranslated()

    connection = None

    try:
        owner.require_ownership()

        database = Path(database_path).resolve(strict=True)

        connection = sqlite3.connect(
            database.as_uri() + "?mode=rw",
            uri=True,
            timeout=5.0,
        )

        connection.execute("BEGIN IMMEDIATE")

        if read_database_identity(connection) != database_id:
            raise BulkScrapeStorageError(
                "Database identity changed before artwork cleanup."
            )

        for candidate in candidates:
            try:
                owner.require_ownership()

                old = Path(candidate["old_path"])
                new = Path(candidate["new_path"])

                if not old.exists():
                    continue

                if (
                    old.is_symlink()
                    or not old.is_file()
                    or old.stat().st_nlink != 1
                ):
                    continue

                if (
                    new.is_symlink()
                    or not new.is_file()
                ):
                    continue

                if (
                    old.parent.resolve()
                    != new.parent.resolve()
                ):
                    continue

                if (
                    old.stem.casefold()
                    != new.stem.casefold()
                ):
                    continue

                if not artwork_is_unreferenced(
                    connection,
                    str(old),
                    translate=translate,
                ):
                    continue

                new_owner = require_exclusive_artwork_owner(
                    connection,
                    str(new),
                    candidate["rom_id"],
                    candidate["asset_id"],
                    translate=translate,
                )

                if new_owner is None:
                    continue

                if artwork_digest(old) != candidate["digest"]:
                    continue

                owner.require_ownership()

                old.unlink()

            except Exception as exc:
                warnings.append(
                    "Superseded artwork preserved: "
                    + type(exc).__name__
                )

    except Exception as exc:
        warnings.append(
            "Superseded artwork cleanup skipped: "
            + type(exc).__name__
        )

    finally:
        if connection is not None:
            try:
                connection.rollback()
            finally:
                connection.close()

    return warnings



def _prepare_bulk_nfo_export(rom):
    """Capture the existing AKL exporter without writing a file."""
    import os
    import xml.etree.ElementTree as ET

    destination = rom.get_nfo_file()

    if destination is None:
        return None

    path = destination.getPath()

    from resources.lib.vfs_nfo_export import (
        is_smb_nfo_path,
        validate_smb_nfo_path,
    )

    if is_smb_nfo_path(path):
        validate_smb_nfo_path(path)

    else:
        if not path or "://" in path or not os.path.isabs(path):
            raise ValueError("Unsupported NFO destination.")

        path = os.path.abspath(path)

        if os.path.splitext(path)[1].lower() != ".nfo":
            raise ValueError("Invalid NFO extension.")

    class ExportBuffer:
        def __init__(self):
            self.content = None

        def getPath(self):
            return path

        def writeAll(self, data):
            self.content = data

    buffer = ExportBuffer()
    rom.export_to_NFO_file(buffer)

    if not isinstance(buffer.content, str):
        raise ValueError("NFO exporter returned no content.")

    payload = buffer.content.encode("utf-8")
    document = ET.fromstring(payload)

    if document.tag != "ROM":
        raise ValueError("Invalid ROM NFO document.")

    return path, payload


def _publish_bulk_nfo_exports(exports):
    """Publish validated NFO files after database commit."""
    import os
    import stat
    import tempfile
    import xml.etree.ElementTree as ET
    from collections import Counter

    warnings = []
    written = 0

    from resources.lib.vfs_nfo_export import (
        is_smb_nfo_path,
        nfo_destination_identity,
        publish_smb_nfo,
    )

    destinations = Counter()
    validated_exports = []

    for path, payload in exports:
        try:
            key = nfo_destination_identity(path)
            destinations[key] += 1
            validated_exports.append((path, payload, key))
        except Exception as exc:
            warnings.append(
                "Invalid NFO destination {}: {}".format(
                    path, type(exc).__name__
                )
            )

    for path, payload, key in validated_exports:
        temporary = None

        try:
            if destinations[key] != 1:
                raise ValueError("Duplicate NFO destination.")

            if is_smb_nfo_path(path):
                warnings.extend(
                    publish_smb_nfo(path, payload)
                )
                written += 1
                continue

            directory = os.path.dirname(path)

            if not os.path.isdir(directory):
                raise ValueError("NFO directory unavailable.")

            if os.path.lexists(path):
                info = os.lstat(path)

                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                ):
                    raise ValueError("Unsafe existing NFO file.")

            descriptor, temporary = tempfile.mkstemp(
                prefix=".akl-nfo-",
                suffix=".tmp",
                dir=directory
            )

            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())

            with open(temporary, "rb") as handle:
                verified = handle.read()

            if verified != payload:
                raise ValueError("NFO verification failed.")

            if ET.fromstring(verified).tag != "ROM":
                raise ValueError("Invalid staged NFO.")

            os.replace(temporary, path)
            temporary = None
            written += 1

        except Exception as exc:
            warnings.append(
                "NFO update failed for {}: {}".format(
                    path, type(exc).__name__
                )
            )

            if is_smb_nfo_path(path):
                warnings.append(str(exc))

        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    warnings.append(
                        "Could not remove temporary NFO: "
                        + temporary
                    )

    return written, warnings


def store_bulk_scrape_results_persistent(
    session_manager,
    session_id,
    scraper_id,
    results,
    unit_of_work_factory,
    repository_factory,
    database_path,
    journal_directory,
    pending_artwork=None,
    *,
    persist_result=None,
    standard_media=False,
):
    """Internal persistent bulk storage coordinator.

    The database recovery schema must already exist.

    Factories must return a fresh production UnitOfWork
    and a repository bound to that UnitOfWork.

    Repository operations must not commit, roll back,
    close, replace or restart the storage transaction.

    All cooperating database replacement operations must
    respect the same recovery ownership lock.

    Physical artwork publication requires authorized
    replacement records and persistent recovery evidence.

    Physical artwork activation remains disabled pending
    integration verification and scraper activation.

    This coordinator does not modify NFO files.
    """
    if type(standard_media) is not bool:
        raise BulkScrapeStorageError(
            "Invalid standard media transaction mode."
        )

    if persist_result is not None and not callable(persist_result):
        raise BulkScrapeStorageError(
            "Invalid internal persistence callback."
        )

    if standard_media and persist_result is None:
        raise BulkScrapeStorageError(
            "Standard storage requires an internal persistence adapter."
        )

    persistence_writer = (
        _merge_and_persist
        if persist_result is None
        else persist_result
    )

    nfo_written = 0
    nfo_skipped = 0
    local_cached_directories = set()

    import sqlite3
    import os
    from pathlib import Path

    from resources.lib.bulk_artwork_files import (
        prepare_artwork_replacement,
        publish_artwork_replacement,
        rollback_artwork_replacement,
    )

    from resources.lib.bulk_scrape_recovery import (
        OwnedRecoveryJournal,
        RecoveryRollbackScope,
        RecoveryTransactionGuard,
        read_database_identity,
        create_recovery_operation,
        write_transaction_receipt,
        clear_committed_recovery_journal,
        _internal_recovery_connection_closed,
    )

    detached_results, result_ids = _prepare_result_batch(
        results
    )

    approved = session_manager.get_approved_settings(
        session_id
    )

    policy = _resolve_storage_settings(approved)

    from akl.bulk_local_files import (
        find_local_artwork,
        read_local_metadata,
    )

    local_metadata_enabled = (
        not standard_media
        and approved["scrape_metadata_policy"] in (
            constants.SCRAPE_POLICY_LOCAL_ONLY,
            constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        )
        and bool(approved["metadata_IDs_to_scrape"])
    )

    local_artwork_enabled = (
        not standard_media
        and approved["scrape_assets_policy"] in (
            constants.SCRAPE_POLICY_LOCAL_ONLY,
            constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        )
        and bool(approved["asset_IDs_to_scrape"])
    )

    local_asset_ids = [
        asset_id
        for asset_id in approved["asset_IDs_to_scrape"]
        if asset_id != constants.ASSET_MANUAL_ID
    ] if local_artwork_enabled else []

    local_artwork_updates = {}

    artwork_by_rom = _prepare_pending_artwork_batch(
        pending_artwork,
        result_ids,
        approved,
        policy,
    )

    __import__("logging").getLogger(__name__).info(
        "BULK_ARTWORK_AUTH: Received %s pending images for %s ROMs; overwrite=%s",
        sum(len(items) for items in artwork_by_rom.values()),
        len(artwork_by_rom),
        policy["overwrite_artwork"],
    )

    # Retain the activation restriction until physical artwork
    # preparation, publication and recovery are connected.
    physical_artwork_enabled = True

    if (
        artwork_by_rom or policy["artwork_ids"]
    ) and not physical_artwork_enabled:
        raise BulkScrapeStorageError(
            "Physical bulk artwork storage is not enabled yet."
        )

    owner = OwnedRecoveryJournal(journal_directory)

    storage_token = session_manager.begin_storage(
        session_id,
        scraper_id,
        result_ids,
    )

    uow = None
    scope = None
    guard = None
    storage_connection = None
    storage_connections = []
    operation = None
    artwork_replacements = []
    superseded_artwork = []
    artwork_updates = {}
    artwork_journal_attempted = False
    opened = False
    acquired = False

    closure_confirmed = True
    persistent_required = False
    transaction_outcome = "not_committed"

    operation_error = None
    recovery_error = None

    changed_count = 0
    changed_rom_ids = []
    metadata_count = 0
    artwork_count = 0
    tags_count = 0

    warnings = []

    def remember_connections():
        """Retain every observable dedicated storage connection."""

        candidates = [storage_connection]

        if uow is not None:
            candidates.extend([
                getattr(uow, "conn", None),
                getattr(uow, "_unclosed_connection", None),
            ])

        for connection in candidates:
            if connection is None:
                continue

            if not any(
                connection is known
                for known in storage_connections
            ):
                storage_connections.append(connection)

    def connection_is_closed():
        remember_connections()

        if uow is None:
            return not storage_connections

        if (
            getattr(
                uow,
                "connection_closure_confirmed",
                None,
            ) is not True
            or getattr(
                uow,
                "_unclosed_connection",
                None,
            ) is not None
        ):
            return False

        return all(
            _internal_recovery_connection_closed(connection)
            for connection in storage_connections
        )

    def record_cleanup_error(error):
        nonlocal recovery_error
        nonlocal persistent_required
        nonlocal transaction_outcome

        if recovery_error is None:
            recovery_error = error

        if scope is not None:
            persistent_required = True

        if transaction_outcome != "committed":
            transaction_outcome = "unknown"

    def emergency_close_connections():
        """Close dedicated connections without authorizing a commit.

        Rollback failure must never prevent a closure attempt.
        Emergency cleanup does not authorize journal removal.
        """

        remember_connections()

        uow._commit = False

        current = getattr(uow, "conn", None)

        if opened and current is not storage_connection:
            record_cleanup_error(
                BulkScrapeStorageError(
                    "Storage connection was replaced."
                )
            )

        if (
            not storage_connections
            and getattr(
                uow,
                "connection_closure_confirmed",
                None,
            ) is not True
        ):
            record_cleanup_error(
                BulkScrapeStorageError(
                    "Partial connection cannot be identified."
                )
            )
            return

        # Only invoke UOW rollback against the original
        # dedicated connection, never a replacement.
        if (
            opened
            and current is storage_connection
            and storage_connection is not None
            and not _internal_recovery_connection_closed(
                storage_connection
            )
        ):
            try:
                if storage_connection.in_transaction:
                    uow.rollback()

                    if storage_connection.in_transaction:
                        raise BulkScrapeStorageError(
                            "Rollback left an active transaction."
                        )

            except BaseException as exc:
                record_cleanup_error(exc)

        # Close the cursor independently. A cursor error must
        # not prevent closing any associated connection.
        cursor = getattr(uow, "cursor", None)

        if cursor is not None:
            try:
                cursor.close()

            except sqlite3.ProgrammingError as exc:
                if "closed database" not in str(exc).lower():
                    record_cleanup_error(exc)

            except BaseException as exc:
                record_cleanup_error(exc)

        remember_connections()

        # Never call commit on a replacement connection.
        # Closing a dedicated SQLite connection discards
        # its pending uncommitted transaction.
        for connection in storage_connections:
            if _internal_recovery_connection_closed(connection):
                continue

            for attempt in range(2):
                try:
                    connection.close()

                except BaseException as exc:
                    record_cleanup_error(exc)

                if _internal_recovery_connection_closed(connection):
                    break

                record_cleanup_error(
                    BulkScrapeStorageError(
                        "Database connection closure is unconfirmed."
                    )
                )

        remaining = [
            connection
            for connection in storage_connections
            if not _internal_recovery_connection_closed(
                connection
            )
        ]

        if remaining:
            uow.connection_closure_confirmed = False
            uow._unclosed_connection = remaining[0]

        else:
            uow._unclosed_connection = None
            uow.connection_closure_confirmed = True

        uow._commit = False

    def verify_transaction(for_rollback=False):
        remember_connections()

        if (
            uow.conn is not scope._connection
            or not uow.conn.in_transaction
            or uow._commit is not False
            or uow.connection_closure_confirmed is not False
            or getattr(
                uow,
                "_unclosed_connection",
                None,
            ) is not storage_connection
        ):
            raise BulkScrapeStorageError(
                "Original storage transaction was changed."
            )

        scope._verify_evidence()

        if guard is None or not guard.active:
            raise BulkScrapeStorageError(
                "Storage transaction guard is unavailable."
            )

        if not for_rollback:
            guard.require_intact(uow.conn)

    try:
        owner.acquire()
        acquired = True

        # Never begin a new operation while persistent
        # evidence from another operation exists.
        try:
            existing = owner.read()
        except BaseException:
            persistent_required = True
            raise

        if existing is not None:
            persistent_required = True

            raise BulkScrapeStorageError(
                "Existing bulk recovery evidence must be resolved."
            )

        if not detached_results:
            # An empty result batch performs no database
            # writes, but still respects recovery ownership.
            transaction_outcome = "committed"

        else:
            uow = unit_of_work_factory()

            try:
                uow.open_session()
                opened = True
                storage_connection = uow.conn

            finally:
                remember_connections()

            uow.begin_immediate()

            database_id = read_database_identity(
                uow.conn
            )

            import copy

            if artwork_by_rom or local_artwork_enabled:

                from resources.lib.apiqueries import (
                    resolve_bulk_rom_artwork_paths,
                )

                from resources.lib.repositories import (
                    SourcesRepository,
                )

                from resources.lib.bulk_artwork_ownership import (
                    normalize_artwork_path,
                )

                inventory_repository = repository_factory(uow)
                source_repository = SourcesRepository(uow)

                fallback_paths_by_source = {}
                authorized_artwork = []
                reserved_paths = set()

                # Authorize the complete inventory before
                # creating any temporary backup files.

                for rom_id in result_ids:
                    submitted_items = artwork_by_rom.get(
                        rom_id,
                        []
                    )

                    if not submitted_items and not local_artwork_enabled:
                        continue

                    from resources.lib import queries as qry

                    uow.execute(qry.SELECT_ROM, rom_id)

                    if uow.single_result() is None:
                        raise BulkScrapeStorageError(
                            "Authorized artwork ROM no longer exists."
                        )

                    inventory_rom = (
                        inventory_repository.find_rom(rom_id)
                    )

                    if (
                        inventory_rom is None
                        or inventory_rom.get_id() != rom_id
                    ):
                        raise BulkScrapeStorageError(
                            "Authorized artwork ROM no longer exists."
                        )

                    # Do not persist fallback paths or modify
                    # the original repository entity.

                    inventory_rom = copy.deepcopy(
                        inventory_rom
                    )

                    resolve_bulk_rom_artwork_paths(
                        inventory_rom,
                        source_repository,
                        fallback_paths_by_source,
                    )

                    inventory_dto = (
                        inventory_rom.create_dto()
                    )

                    identifier = inventory_dto.get_identifier()

                    discovered_assets = {}

                    if local_artwork_enabled:
                        eligible_assets = [
                            asset_id
                            for asset_id in local_asset_ids
                            if policy["overwrite_artwork"]
                            or not inventory_dto.get_asset(asset_id)
                        ]

                        discovered_assets = find_local_artwork(inventory_dto, eligible_assets, cached_directories=local_cached_directories)

                        for asset_id, asset in discovered_assets.items():
                            local_artwork_updates.setdefault(
                                rom_id, {}
                            )[asset_id] = asset.getPath()

                    for item in submitted_items:
                        # Local files take precedence over downloads.
                        if item["asset_id"] in discovered_assets:
                            continue
                        asset_id = item["asset_id"]

                        directory = inventory_dto.get_asset_path(
                            asset_id
                        )

                        original_path = inventory_dto.get_asset(
                            asset_id
                        )

                        expected_directory = (
                            directory.getPath()
                            if directory is not None
                            else None
                        )

                        authorized = _authorize_pending_artwork(
                            uow.conn,
                            item,
                            original_path,
                            expected_directory,
                            identifier,
                            policy,
                            standard_media=standard_media,
                        )

                        if authorized is None:
                            continue

                        # Reject collisions between different
                        # records in the same operation.

                        identities = [
                            _storage_artwork_identity(
                                authorized["physical_final_path"]
                            ),
                            _storage_artwork_identity(
                                authorized["temporary_path"]
                            ),
                        ]

                        if (
                            None in identities
                            or len(set(identities)) != len(identities)
                            or any(
                                identity in reserved_paths
                                for identity in identities
                            )
                        ):
                            raise BulkScrapeStorageError(
                                "Conflicting artwork replacement paths."
                            )

                        reserved_paths.update(identities)

                        authorized_artwork.append(authorized)

                __import__("logging").getLogger(__name__).info(
                    "BULK_ARTWORK_AUTH: Authorized %s of %s pending images",
                    len(authorized_artwork),
                    sum(len(items) for items in artwork_by_rom.values()),
                )

                # Prepare replacements before creating the
                # immutable recovery journal.

                for authorized in authorized_artwork:
                    superseded = None

                    if not standard_media:
                        superseded = _prepare_superseded_artwork(
                            uow.conn,
                            authorized,
                        )

                    if superseded is not None:
                        superseded_artwork.append(superseded)

                    replacement = prepare_artwork_replacement(
                        authorized["temporary_path"],
                        authorized["physical_final_path"],
                        overwrite=authorized["overwrite"],
                    )

                    artwork_replacements.append(replacement)

                    artwork_updates.setdefault(
                        authorized["rom_id"],
                        {}
                    )[authorized["asset_id"]] = (
                        authorized["final_path"]
                    )

            operation = create_recovery_operation(
                database_id,
                session_id,
                scraper_id,
                result_ids,
                approved,
                artwork_replacements=artwork_replacements,
            )

            # A constructor failure may leave a partial
            # or complete journal. Inspect it conservatively.
            persistent_required = True

            artwork_journal_attempted = bool(
                artwork_replacements
            )

            scope = RecoveryRollbackScope(
                owner,
                database_path,
                operation,
                uow,
            )

            guard = RecoveryTransactionGuard(
                storage_connection
            )

            guard.install()

            verify_transaction()

            repository = repository_factory(uow)

            verify_transaction()

            for replacement in artwork_replacements:
                verify_transaction()

                publish_artwork_replacement(
                    replacement
                )

                verify_transaction()

            for rom_id, result in zip(
                result_ids,
                detached_results,
            ):
                verify_transaction()

                original = repository.find_rom(rom_id)

                verify_transaction()

                if (
                    original is None
                    or original.get_id() != rom_id
                ):
                    raise BulkScrapeStorageError(
                        "Authorized ROM no longer exists."
                    )

                result_policy = dict(policy)

                if local_metadata_enabled:
                    local_result, local_fields = read_local_metadata(
                        original.create_dto(),
                        approved["metadata_IDs_to_scrape"],
                        ignore_title=policy["ignore_title"]
                    )

                    if local_result is not None:
                        result = local_result

                        result_policy["metadata_ids"] = local_fields
                        result_policy["tags_selected"] = False

                    elif (
                        approved["scrape_metadata_policy"]
                        == constants.SCRAPE_POLICY_LOCAL_ONLY
                    ):
                        result_policy["metadata_ids"] = []
                        result_policy["tags_selected"] = False

                if physical_artwork_enabled:
                    # Never accept arbitrary artwork references
                    # from the submitted ROM object.
                    authorized_updates = dict(
                        artwork_updates.get(rom_id, {})
                    )

                    authorized_updates.update(
                        local_artwork_updates.get(rom_id, {})
                    )

                    result_policy["artwork_ids"] = list(
                        authorized_updates
                    )

                    if standard_media:
                        # The dedicated standard persistence adapter
                        # must independently authorize local and remote
                        # references. Physical downloads remain limited
                        # to server-authorized replacement records.
                        result_policy["authorized_artwork_updates"] = dict(
                            authorized_updates
                        )

                        result_policy["standard_selected_artwork_ids"] = list(
                            policy["artwork_ids"]
                        )

                    for asset_id, final_path in (
                        authorized_updates.items()
                    ):
                        result.set_asset(
                            asset_id,
                            final_path
                        )

                if standard_media:
                    result_policy.setdefault(
                        "authorized_artwork_updates",
                        {},
                    )

                    result_policy.setdefault(
                        "standard_selected_artwork_ids",
                        list(policy["artwork_ids"]),
                    )


                    from .standard_scrape_storage import (
                        authorize_standard_artwork_reference,
                        resolve_standard_local_artwork,
                    )

                    authorized_references = result_policy[
                        "authorized_artwork_updates"
                    ]

                    staged_asset_ids = {
                        item["asset_id"]
                        for item in artwork_by_rom.get(rom_id, [])
                    }

                    reference_ids = [
                        asset_id
                        for asset_id in result_policy[
                            "standard_selected_artwork_ids"
                        ]
                        if asset_id not in authorized_references
                        and asset_id not in staged_asset_ids
                    ]

                    if reference_ids:
                        reference_rom = copy.deepcopy(original)

                        from resources.lib.repositories import SourcesRepository
                        from resources.lib.apiqueries import resolve_bulk_rom_artwork_paths
                        source_repository = SourcesRepository(uow)
                        fallback_paths_by_source = {}

                        resolve_bulk_rom_artwork_paths(
                            reference_rom,
                            source_repository,
                            fallback_paths_by_source,
                        )

                        reference_dto = reference_rom.create_dto()

                        for asset_id in reference_ids:
                            directory = reference_dto.get_asset_path(
                                asset_id
                            )

                            expected_directory = (
                                directory.getPath()
                                if directory is not None
                                else None
                            )

                            verified_reference = (
                                authorize_standard_artwork_reference(
                                    asset_id,
                                    result.get_asset(asset_id),
                                    reference_dto.get_asset(asset_id),
                                    expected_directory,
                                    reference_dto.get_identifier(),
                                    approved["scrape_assets_policy"],
                                    policy["overwrite_artwork"],
                                    resolve_standard_local_artwork,
                                )
                            )

                            if verified_reference is not None:
                                authorized_references[
                                    asset_id
                                ] = verified_reference

                    result_policy["artwork_ids"] = list(
                        result_policy["authorized_artwork_updates"]
                    )

                    result_policy["standard_metadata_policy"] = (
                        approved["scrape_metadata_policy"]
                    )

                    result_policy["standard_artwork_policy"] = (
                        approved["scrape_assets_policy"]
                    )

                    result_policy["standard_clean_tags"] = (
                        approved["clean_tags"]
                    )

                changes = persistence_writer(
                    repository,
                    original,
                    result,
                    result_policy,
                )

                if artwork_updates.get(rom_id):
                    changes = (
                        changes[0],
                        True,
                        changes[2],
                    )

                verify_transaction()

                if any(changes):
                    changed_count += 1
                    changed_rom_ids.append(rom_id)

                if changes[0]:
                    metadata_count += 1

                if changes[1]:
                    artwork_count += 1

                if changes[2]:
                    tags_count += 1

            verify_transaction()

            write_transaction_receipt(
                uow.conn,
                operation_id=operation["operation_id"],
                database_id=operation["database_id"],
                session_id=operation["session_id"],
                scraper_id=operation["scraper_id"],
                batch_digest=operation["batch_digest"],
                stored_count=len(result_ids),
            )

            verify_transaction()

            scope.mark_commit_started()

            # Once rollback authorization is disabled,
            # any subsequent failure requires recovery.
            transaction_outcome = "unknown"


            nfo_exports = []

            if (approved).get("update_nfo_files", False):
                for nfo_rom_id in result_ids:
                    try:
                        nfo_rom = repository.find_rom(nfo_rom_id)

                        if (
                            nfo_rom is None
                            or nfo_rom.get_id() != nfo_rom_id
                        ):
                            raise ValueError(
                                "NFO ROM identity mismatch."
                            )

                        nfo_export = _prepare_bulk_nfo_export(nfo_rom)

                        if nfo_export is None:
                            nfo_skipped += 1
                        else:
                            nfo_exports.append(nfo_export)

                    except Exception as exc_nfo:
                        warnings.append(
                            "NFO preparation failed for {}: {}".format(
                                nfo_rom_id,
                                type(exc_nfo).__name__
                            )
                        )

                verify_transaction()

            guard.release()

            # From this point, a raised commit cannot
            # establish whether the transaction succeeded.
            transaction_outcome = "unknown"

            storage_connection.commit()

            if storage_connection.in_transaction:
                raise BulkScrapeStorageError(
                    "Commit did not end the transaction."
                )

            transaction_outcome = "committed"

            uow._commit = False
            uow.close_session()

            closure_confirmed = connection_is_closed()

            if not closure_confirmed:
                raise BulkScrapeStorageError(
                    "Database connection closure is unconfirmed."
                )

            cleanup = clear_committed_recovery_journal(
                owner,
                database_path,
                operation["operation_id"],
            )

            warnings.extend(
                cleanup.get("warnings", [])
            )

            persistent_required = False

            if nfo_exports:
                try:
                    nfo_written, nfo_warnings = (
                        _publish_bulk_nfo_exports(nfo_exports)
                    )
                    warnings.extend(nfo_warnings)
                except Exception as exc_nfo:
                    warnings.append(
                        "NFO publication incomplete: "
                        + type(exc_nfo).__name__
                    )

            if superseded_artwork:
                try:
                    warnings.extend(
                        _cleanup_superseded_artwork(
                            owner,
                            database_path,
                            database_id,
                            superseded_artwork,
                        )
                    )
                except Exception as exc_cleanup:
                    warnings.append(
                        "Superseded artwork cleanup incomplete: "
                        + type(exc_cleanup).__name__
                    )

    except BaseException as exc:
        operation_error = exc

        if (
            artwork_replacements
            and not artwork_journal_attempted
        ):
            try:
                for replacement in reversed(
                    artwork_replacements
                ):
                    owner.require_ownership()

                    rollback_artwork_replacement(
                        replacement
                    )

            except BaseException as exc_artwork:
                recovery_error = exc_artwork
                persistent_required = True

        # Only the original active pre-commit transaction
        # can authorize automatic rollback journal cleanup.
        if (
            scope is not None
            and transaction_outcome == "not_committed"
        ):
            try:
                # A denied transaction statement may leave
                # the original transaction safely rollbackable.
                # Do not require an unviolated guard here.
                verify_transaction(for_rollback=True)

                guard.release()

                cleanup = scope.rollback_and_clear()

                warnings.extend(
                    cleanup.get("warnings", [])
                )

                persistent_required = False

            except BaseException as exc_recovery:
                recovery_error = exc_recovery
                persistent_required = True

                # The rollback scope may have closed the
                # connection before its verification failed.
                # Without a successful scope result, do not
                # claim that the original transaction rolled back.
                transaction_outcome = "unknown"

        # Release the guard before emergency cleanup.
        # Never use emergency cleanup as authorization
        # to remove persistent recovery evidence.
        if guard is not None and guard.active:
            try:
                guard.release()
            except BaseException as exc_guard:
                persistent_required = True

                if recovery_error is None:
                    recovery_error = exc_guard

                if transaction_outcome != "committed":
                    transaction_outcome = "unknown"

        if uow is not None and not connection_is_closed():
            try:
                emergency_close_connections()

            except BaseException as exc_cleanup:
                record_cleanup_error(exc_cleanup)

        closure_confirmed = connection_is_closed()

        # A failed journal constructor might not have
        # created any evidence. Only clear this requirement
        # when the journal is independently confirmed absent
        # and no rollback scope was established.
        if (
            acquired
            and operation is not None
            and scope is None
            and closure_confirmed
            and transaction_outcome == "not_committed"
        ):
            try:
                if owner.read() is None:
                    persistent_required = False

            except BaseException as exc_read:
                persistent_required = True

                if recovery_error is None:
                    recovery_error = exc_read

    finally:
        closure_confirmed = connection_is_closed()

        if acquired:
            if not closure_confirmed:
                persistent_required = True

                # Preserve the exact owner and every known
                # connection until explicit recovery or restart.
                session_manager._recovery_owner = owner
                session_manager._recovery_uow = uow
                session_manager._recovery_connections = tuple(
                    storage_connections
                )

                if recovery_error is None:
                    recovery_error = BulkScrapeStorageError(
                        "Storage connection closure is unconfirmed. "
                        "Recovery ownership retained; restart required."
                    )

            else:
                try:
                    owner.release()

                except BaseException as exc_release:
                    persistent_required = True

                    if recovery_error is None:
                        recovery_error = exc_release

                    # Includes failures caused by an unclosed
                    # independent recovery verification reader.
                    session_manager._recovery_owner = owner

        elif (
            getattr(owner, "_poisoned", False)
            or getattr(owner._lock, "acquired", False)
        ):
            persistent_required = True
            session_manager._recovery_owner = owner

    if persistent_required or not closure_confirmed or (
        transaction_outcome == "unknown"
    ):
        if not closure_confirmed:
            session_manager._recovery_uow = uow
            session_manager._recovery_connections = tuple(
                storage_connections
            )

        recovery_count = {
            "committed": len(result_ids),
            "not_committed": 0,
            "unknown": None,
        }[transaction_outcome]

        message = (
            "Persistent bulk storage recovery is required."
        )

        session_manager.require_recovery(
            session_id,
            storage_token,
            message,
            transaction_outcome=transaction_outcome,
            stored_count=recovery_count,
            connection_closure_confirmed=closure_confirmed,
            persistent_recovery_required=persistent_required,
        )

        cause = (
            recovery_error
            if recovery_error is not None
            else operation_error
        )

        raise BulkScrapeStorageError(message) from cause

    if transaction_outcome != "committed":
        session_manager.finish(
            session_id,
            "failed",
            stored_count=0,
            message="Bulk result storage failed.",
            storage_token=storage_token,
        )

        if (
            operation_error is not None
            and not isinstance(operation_error, Exception)
        ):
            raise operation_error

        raise BulkScrapeStorageError(
            "Bulk scrape results were not stored."
        ) from operation_error

    if operation_error is not None:
        warnings.append(
            "Results committed; cleanup reported an error."
        )

    completed = session_manager.finish(
        session_id,
        "completed",
        stored_count=len(result_ids),
        message=(
            warnings[0]
            if warnings
            else "Bulk result storage completed."
        ),
        storage_token=storage_token,
    )

    outcome = {
        "session": completed,
        "stored_count": len(result_ids),
        "changed_count": changed_count,
        "changed_rom_ids": changed_rom_ids,
        "unchanged_count": len(result_ids) - changed_count,
        "metadata_changed_count": metadata_count,
        "artwork_changed_count": artwork_count,
        "tags_changed_count": tags_count,
        "nfo_written_count": nfo_written,
        "nfo_skipped_count": nfo_skipped,
    }

    if warnings:
        outcome["warnings"] = warnings

    return outcome
