"""Restricted persistence helpers for standard ROM scraping."""

import copy

from akl import constants


def resolve_standard_metadata_result(
    original,
    submitted,
    policy,
):
    """Resolve local metadata independently of submitted artwork."""
    from akl.utils import io, text

    resolved_policy = dict(policy)

    # Never inherit NFO provenance from a caller.
    resolved_policy.pop("standard_nfo_trailer", None)

    metadata_policy = policy.get("standard_metadata_policy")

    if metadata_policy not in (
        constants.SCRAPE_POLICY_TITLE_ONLY,
        constants.SCRAPE_POLICY_LOCAL_ONLY,
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
    ):
        return submitted, resolved_policy

    selected = list(policy["metadata_ids"])

    if not selected:
        return submitted, resolved_policy

    trusted = copy.deepcopy(original.create_dto())
    rom_path = trusted.get_scanned_data_element_as_file("file")

    if metadata_policy != constants.SCRAPE_POLICY_TITLE_ONLY:
        if rom_path:
            nfo_path = io.FileName(
                rom_path.getPathNoExt() + ".nfo"
            )
        else:
            nfo_path = io.FileName(
                trusted.get_identifier() + ".nfo"
            )

        if nfo_path.exists():
            original_trailer = trusted.get_asset(
                constants.ASSET_TRAILER_ID
            )

            trusted.update_with_nfo_file(nfo_path)

            imported_trailer = trusted.get_asset(
                constants.ASSET_TRAILER_ID
            )

            if (
                isinstance(imported_trailer, str)
                and imported_trailer.strip()
                and imported_trailer != original_trailer
            ):
                resolved_policy["standard_nfo_trailer"] = (
                    imported_trailer
                )

            # The standard NFO format does not import tags
            # or online player counts.
            resolved_policy["metadata_ids"] = [
                field for field in selected
                if field not in (
                    constants.META_TAGS_ID,
                    constants.META_NPLAYERS_ONLINE_ID,
                )
            ]

            resolved_policy["tags_selected"] = False

            return trusted, resolved_policy

        if metadata_policy == constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE:
            return submitted, resolved_policy

    # Title-only and local-only without an NFO must never
    # authorize unrelated submitted metadata.
    resolved_policy["metadata_ids"] = [
        field for field in selected
        if field == constants.META_TITLE_ID
    ]

    resolved_policy["tags_selected"] = False

    if rom_path:
        trusted.set_name(
            text.format_ROM_title(
                rom_path.getBaseNoExt(),
                policy.get("standard_clean_tags", False),
            )
        )

    return trusted, resolved_policy


def merge_standard_scraped_metadata(original, result, policy):
    """Preserve standard metadata selection without unrelated ROM updates.

    The returned object is detached from the original database ROM.
    Artwork authorization and persistence are handled separately.
    """

    rom_id = original.get_id()

    if not isinstance(rom_id, str) or not rom_id.strip():
        raise ValueError("Invalid original ROM ID.")

    if result.get_id() != rom_id:
        raise ValueError("Standard scraper result ROM ID mismatch.")

    if not isinstance(policy, dict):
        raise ValueError("Invalid standard scraper policy.")

    metadata_ids = policy["metadata_ids"]
    overwrite = policy["overwrite_metadata"]
    ignore_title = policy["ignore_title"]
    tags_selected = policy["tags_selected"]

    if not isinstance(metadata_ids, (list, tuple, set, frozenset)):
        raise ValueError("Invalid selected metadata fields.")

    if not set(metadata_ids).issubset(constants.METADATA_IDS):
        raise ValueError("Unsupported selected metadata field.")

    if any(type(value) is not bool for value in (
        overwrite,
        ignore_title,
        tags_selected,
    )):
        raise ValueError("Invalid standard metadata policy flag.")

    selected = list(dict.fromkeys(metadata_ids))

    if ignore_title:
        selected = [
            field for field in selected
            if field != constants.META_TITLE_ID
        ]

    if not tags_selected:
        selected = [
            field for field in selected
            if field != constants.META_TAGS_ID
        ]

    merged = copy.deepcopy(original)

    # Preserve the established standard scalar and additive tag
    # merge semantics without accepting extras or scanned data.
    safe_result = copy.deepcopy(result)

    safe_result.get_data_dic().pop("extra", None)

    merged.update_with(
        safe_result,
        metadata_to_update=selected,
        assets_to_update=[],
        overwrite_existing_metadata=overwrite,
        overwrite_existing_assets=False,
        update_scanned_data=False,
    )

    return merged


def authorize_standard_nfo_trailer(
    original,
    policy,
    authorized,
):
    """Authorize a trailer obtained from the server-read local NFO."""
    from akl.standard_media import validate_standard_media_url

    trailer_id = constants.ASSET_TRAILER_ID

    if trailer_id not in policy["standard_selected_artwork_ids"]:
        return None

    if trailer_id in authorized:
        return None

    if policy.get("standard_artwork_policy") not in (
        constants.SCRAPE_POLICY_LOCAL_ONLY,
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        constants.SCRAPE_POLICY_SCRAPE_ONLY,
    ):
        return None

    candidate = policy.get("standard_nfo_trailer")

    if not isinstance(candidate, str) or not candidate.strip():
        return None

    original_dto = original.create_dto()
    original_path = original_dto.get_asset(trailer_id)

    if candidate == original_path:
        return None

    if original_path and not policy["overwrite_artwork"]:
        return None

    if candidate.lower().startswith((
        "http://",
        "https://",
        "plugin://",
    )):
        try:
            validate_standard_media_url(
                candidate,
                allow_plugin=True,
            )
        except ValueError:
            return None

        return candidate

    # Physical trailer references remain subject to the
    # existing local artwork directory and filename checks.
    directory = original_dto.get_asset_path(trailer_id)

    if directory is None:
        return None

    return resolve_standard_local_artwork(
        trailer_id,
        candidate,
        directory.getPath(),
        original_dto.get_identifier(),
    )


def persist_standard_scraped_rom(repository, original, result, policy):
    """Persist selected standard metadata and authorized artwork.

    Called only inside the persistent storage transaction.
    This adapter does not open, commit or close transactions.
    """

    selected = policy["standard_selected_artwork_ids"]
    authorized = policy["authorized_artwork_updates"]
    overwrite = policy["overwrite_artwork"]

    if not isinstance(selected, (list, tuple)):
        raise ValueError("Invalid standard artwork selection.")

    if not isinstance(authorized, dict):
        raise ValueError("Invalid authorized artwork inventory.")

    if type(overwrite) is not bool:
        raise ValueError("Invalid standard artwork overwrite flag.")

    if any(
        not isinstance(asset_id, str)
        or asset_id not in constants.ROM_ASSET_ID_LIST
        for asset_id in selected
    ):
        raise ValueError("Unsupported standard artwork selection.")

    if not set(authorized).issubset(selected):
        raise ValueError("Unauthorized standard artwork field.")

    if any(
        not isinstance(path, str)
        or not path.strip()
        for path in authorized.values()
    ):
        raise ValueError("Invalid authorized artwork path.")

    if set(policy["artwork_ids"]) != set(authorized):
        raise ValueError("Inconsistent authorized artwork inventory.")

    metadata_result, metadata_policy = (
        resolve_standard_metadata_result(
            original,
            result,
            policy,
        )
    )

    merged = merge_standard_scraped_metadata(
        original,
        metadata_result,
        metadata_policy,
    )

    # Preserve the caller's authorization inventory.
    authorized = dict(authorized)

    nfo_trailer = authorize_standard_nfo_trailer(
        original,
        metadata_policy,
        authorized,
    )

    if nfo_trailer is not None:
        authorized[constants.ASSET_TRAILER_ID] = nfo_trailer

    artwork_ids = list(authorized)

    if artwork_ids:
        artwork_result = copy.deepcopy(result)

        # Only server-authorized paths may reach the domain
        # artwork merge. Do not merge unrelated extras.
        artwork_result.get_data_dic().pop("extra", None)

        for asset_id in artwork_ids:
            artwork_result.set_asset(
                asset_id,
                authorized[asset_id],
            )

        merged.update_with(
            artwork_result,
            metadata_to_update=[],
            assets_to_update=artwork_ids,
            overwrite_existing_metadata=False,
            overwrite_existing_assets=overwrite,
            update_scanned_data=False,
        )

    metadata_changed = repository.update_scraped_rom_metadata(
        original,
        merged,
    )

    artwork_changed = repository.update_scraped_rom_assets(
        original,
        merged,
        artwork_ids,
        overwrite_existing_assets=overwrite,
    )

    tags_changed = repository.update_scraped_rom_tags(
        original,
        merged,
        tags_selected=metadata_policy["tags_selected"],
    )

    return (
        metadata_changed,
        artwork_changed,
        tags_changed,
    )


def authorize_standard_artwork_reference(
    asset_id,
    submitted_path,
    original_path,
    expected_directory,
    identifier,
    artwork_policy,
    overwrite,
    resolve_local_reference,
):
    """Authorize a reference without modifying physical artwork.

    The local resolver must use server-owned directory and identifier
    information and return the verified existing path, or None.
    """

    from akl.standard_media import validate_standard_media_url

    if asset_id not in constants.ROM_ASSET_ID_LIST:
        raise ValueError("Unsupported artwork reference type.")

    if type(overwrite) is not bool:
        raise ValueError("Invalid artwork overwrite flag.")

    if not callable(resolve_local_reference):
        raise ValueError("Invalid local artwork resolver.")

    if artwork_policy not in (
        constants.SCRAPE_ACTION_NONE,
        constants.SCRAPE_POLICY_LOCAL_ONLY,
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        constants.SCRAPE_POLICY_SCRAPE_ONLY,
    ):
        raise ValueError("Unsupported standard artwork policy.")

    if artwork_policy == constants.SCRAPE_ACTION_NONE:
        return None

    if not isinstance(submitted_path, str):
        return None

    if not submitted_path or not submitted_path.strip():
        return None

    if submitted_path == original_path:
        return None

    if original_path and not overwrite:
        return None

    if any(
        ord(character) < 32 or ord(character) == 127
        for character in submitted_path
    ):
        return None

    remote_allowed = artwork_policy in (
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
        constants.SCRAPE_POLICY_SCRAPE_ONLY,
    )

    local_allowed = artwork_policy in (
        constants.SCRAPE_POLICY_LOCAL_ONLY,
        constants.SCRAPE_POLICY_LOCAL_AND_SCRAPE,
    )

    lower_path = submitted_path.lower()

    if lower_path.startswith((
        "http://",
        "https://",
        "plugin://",
    )):
        if not remote_allowed:
            return None

        if asset_id != constants.ASSET_TRAILER_ID:
            return None

        try:
            validate_standard_media_url(
                submitted_path,
                allow_plugin=True,
            )
        except ValueError:
            return None

        return submitted_path

    if not local_allowed:
        return None

    if not expected_directory or not identifier:
        return None

    verified_path = resolve_local_reference(
        asset_id,
        submitted_path,
        expected_directory,
        identifier,
    )

    if verified_path is None:
        return None

    if not isinstance(verified_path, str) or not verified_path:
        raise ValueError("Invalid verified local artwork reference.")

    return verified_path


def resolve_standard_local_artwork(
    asset_id,
    submitted_path,
    expected_directory,
    identifier,
):
    """Resolve an existing local artwork reference.

    Only the expected server-owned artwork filename may be accepted.
    This function never writes, moves or deletes artwork.
    """

    import os
    import stat
    from pathlib import Path

    from akl.utils import io, text
    from akl.standard_media import standard_asset_extension_supported

    if asset_id not in constants.ROM_ASSET_ID_LIST:
        return None

    if not all(
        isinstance(value, str) and value.strip()
        for value in (
            submitted_path,
            expected_directory,
            identifier,
        )
    ):
        return None

    if any(
        ord(character) < 32 or ord(character) == 127
        for character in submitted_path
    ):
        return None

    filename = text.str_to_filename_str(identifier)

    if (
        not isinstance(filename, str)
        or not filename.strip()
        or filename in (".", "..")
        or any(
            character in filename
            for character in ("/", chr(92), ":")
        )
    ):
        return None

    submitted = io.FileName(submitted_path)
    extension = submitted.getExt()

    if not isinstance(extension, str):
        return None

    if not standard_asset_extension_supported(
        asset_id,
        extension,
    ):
        return None

    if extension.lower().lstrip(".") == "url":
        return None

    directory = io.FileName(
        expected_directory,
        isdir=True,
    )

    expected = directory.pjoin(
        filename + extension,
    )

    submitted_logical = submitted.getPath()
    expected_logical = expected.getPath()

    if expected_logical.lower().startswith("smb://"):
        # Do not normalize away traversal components or accept
        # alternate servers, shares or directory locations.
        if submitted_logical != expected_logical:
            return None

        if not expected.exists():
            return None

        import xbmcvfs

        # Confirm the expected filename is listed as a file,
        # rather than accepting a directory with a media suffix.
        _, files = xbmcvfs.listdir(directory.getPath())

        if filename + extension not in files:
            return None

        return expected_logical

    submitted_native = Path(
        submitted.getPathTranslated()
    )

    expected_native = Path(
        expected.getPathTranslated()
    )

    directory_native = Path(
        directory.getPathTranslated()
    )

    if not all(
        path.is_absolute()
        for path in (
            submitted_native,
            expected_native,
            directory_native,
        )
    ):
        return None

    if ".." in submitted_native.parts:
        return None

    if os.path.normcase(
        os.path.normpath(str(submitted_native))
    ) != os.path.normcase(
        os.path.normpath(str(expected_native))
    ):
        return None

    try:
        info = expected_native.lstat()

        if not stat.S_ISREG(info.st_mode):
            return None

        if getattr(
            info,
            "st_file_attributes",
            0,
        ) & getattr(
            stat,
            "FILE_ATTRIBUTE_REPARSE_POINT",
            0,
        ):
            return None

        if expected_native.resolve().parent != (
            directory_native.resolve()
        ):
            return None

    except (OSError, RuntimeError):
        return None

    return expected_logical


def store_standard_scrape_results(
    scraper_id,
    authorized_rom_ids,
    approved_settings,
    results,
    unit_of_work_factory,
    repository_factory,
    database_path,
    journal_directory,
    pending_artwork=None,
):
    """Store standard scrape results using persistent ROM storage.

    The caller must obtain authorized_rom_ids from the server's
    current ROM inventory, never from submitted scrape results.

    Standard requests use independent session state but share
    service readiness and persistent recovery ownership.
    """

    from resources.lib.bulk_scrape_sessions import (
        BulkScrapeSessionManager,
        bulk_scrape_sessions,
    )
    from resources.lib.bulk_scrape_storage import (
        BulkScrapeStorageError,
        store_bulk_scrape_results_persistent,
    )

    def require_service_ready():
        readiness = bulk_scrape_sessions.get_readiness()

        if readiness.get("ready") is not True:
            raise BulkScrapeStorageError(
                readiness.get("message")
                or "ROM storage service is not ready."
            )

    require_service_ready()

    class StandardStorageSession(BulkScrapeSessionManager):

        def begin_storage(self, session_id, scraper_id, rom_ids):
            require_service_ready()

            return super().begin_storage(
                session_id,
                scraper_id,
                rom_ids,
            )

        def require_recovery(self, *args, **kwargs):
            # Block the shared service before publishing the
            # operation-specific recovery state.
            bulk_scrape_sessions.set_readiness(
                False,
                "Standard scrape transaction requires recovery.",
            )

            return super().require_recovery(
                *args,
                **kwargs,
            )

    manager = StandardStorageSession(
        require_readiness=True
    )

    manager.set_readiness(True)

    session_id = manager.create(
        scraper_id,
        authorized_rom_ids,
        approved_settings=approved_settings,
    )

    manager.start(session_id)

    try:
        return store_bulk_scrape_results_persistent(
            manager,
            session_id,
            scraper_id,
            results,
            unit_of_work_factory,
            repository_factory,
            database_path,
            journal_directory,
            pending_artwork=pending_artwork,
            persist_result=persist_standard_scraped_rom,
            standard_media=True,
        )

    except BaseException:
        snapshot = manager.snapshot()

        if snapshot is not None:
            status = snapshot.get("status")

            if status in ("prepared", "running"):
                manager.finish(
                    session_id,
                    "failed",
                    stored_count=0,
                    message="Standard scrape storage failed.",
                )

            elif status in ("storing", "recovery_required"):
                bulk_scrape_sessions.set_readiness(
                    False,
                    "Standard scrape storage requires attention.",
                )

        raise
