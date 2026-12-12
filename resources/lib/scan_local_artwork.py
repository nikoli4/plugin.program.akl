# Additive local artwork association during ROM library scans.

import logging
import os
import stat
import uuid
from pathlib import Path

from resources.lib.bulk_artwork_ownership import (
    ArtworkOwnershipError,
    _query_rows,
    find_artwork_references,
    normalize_artwork_path,
)

logger = logging.getLogger(__name__)


def associate_local_rom_artwork(
    connection,
    rom_id,
    asset_type,
    filepath,
    translate=None,
):
    # Caller owns the transaction and validates discovery context.

    if not connection.in_transaction:
        raise ValueError(
            "Local artwork association requires an active transaction."
        )

    if not isinstance(rom_id, str) or not rom_id.strip():
        raise ValueError("Invalid ROM ID.")

    if not isinstance(asset_type, str) or not asset_type.strip():
        raise ValueError("Invalid artwork type.")

    if not isinstance(filepath, str) or not filepath.strip():
        return False

    if not _query_rows(
        connection,
        "SELECT id FROM roms WHERE id = ?",
        (rom_id,),
    ):
        raise ValueError("Artwork ROM does not exist.")

    existing = _query_rows(
        connection,
        '''
        SELECT a.id
        FROM assets a
        JOIN rom_assets ra ON ra.asset_id = a.id
        WHERE ra.rom_id = ?
          AND a.asset_type = ?
        ''',
        (rom_id, asset_type),
    )

    if existing:
        return False

    physical_path = filepath

    if filepath.lower().startswith("special://"):
        if translate is None:
            return False
        physical_path = translate(filepath)

    try:
        if not normalize_artwork_path(physical_path):
            return False

        info = Path(physical_path).lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size <= 0
            or getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        ):
            return False

        references = find_artwork_references(
            connection,
            filepath,
            translate=translate,
        )

    except (OSError, ArtworkOwnershipError, ValueError):
        logger.warning(
            "SCAN_LOCAL_ARTWORK: Unable to authorize %s",
            filepath,
        )
        return False

    reusable_ids = []

    for reference in references:
        if reference["asset_type"] != asset_type:
            return False

        asset_id = reference["asset_id"]

        for table in (
            "rom_assets",
            "romcollection_assets",
            "category_assets",
        ):
            if _query_rows(
                connection,
                "SELECT asset_id FROM " + table
                + " WHERE asset_id = ?",
                (asset_id,),
            ):
                return False

        reusable_ids.append(asset_id)

    if reusable_ids:
        # Identical unowned records are interchangeable here.
        # Leave duplicate cleanup to the maintenance tool.
        asset_id = sorted(reusable_ids)[0]

    else:
        asset_id = uuid.uuid4().hex

        connection.execute(
            '''
            INSERT INTO assets (id, filepath, asset_type)
            VALUES (?, ?, ?)
            ''',
            (asset_id, filepath, asset_type),
        )

    connection.execute(
        '''
        INSERT INTO rom_assets (rom_id, asset_id)
        VALUES (?, ?)
        ''',
        (rom_id, asset_id),
    )

    verified = _query_rows(
        connection,
        '''
        SELECT a.id, a.asset_type
        FROM assets a
        JOIN rom_assets ra ON ra.asset_id = a.id
        WHERE ra.rom_id = ?
          AND a.asset_type = ?
        ''',
        (rom_id, asset_type),
    )

    if verified != [(asset_id, asset_type)]:
        raise ValueError(
            "Local artwork association could not be verified."
        )

    return True


def restore_source_local_artwork(connection, repository, source):
    # Discover missing local artwork using existing AKL matching rules.
    # The caller owns the scan transaction.

    from akl import constants
    from akl.bulk_local_files import find_local_artwork
    from akl.utils import text

    if not connection.in_transaction:
        raise ValueError(
            "Local artwork recovery requires an active transaction."
        )

    cached_directories = set()
    restored = 0
    changed_roms = 0
    examined = 0

    roms = list(repository.find_roms_by_source(source))

    for rom in roms:
        examined += 1
        dto = rom.create_dto()

        eligible_assets = [
            asset_type
            for asset_type in constants.ROM_ASSET_ID_LIST
            if asset_type != constants.ASSET_MANUAL_ID
            and rom.get_asset(asset_type) is None
            and dto.get_asset_path(asset_type) is not None
        ]

        if not eligible_assets:
            continue

        identifier = text.str_to_filename_str(
            dto.get_identifier()
        )

        if not identifier:
            continue

        try:
            discovered = find_local_artwork(
                dto,
                eligible_assets,
                cached_directories=cached_directories,
            )
        except OSError:
            logger.warning(
                "SCAN_LOCAL_ARTWORK: Discovery failed for ROM %s",
                rom.get_id(),
                exc_info=True,
            )
            continue

        rom_changed = False

        for asset_type, asset in discovered.items():
            if asset_type not in eligible_assets:
                continue

            directory = dto.get_asset_path(asset_type)

            if directory is None:
                continue

            filepath = asset.getPath()
            directory_path = directory.getPath()

            extensions = constants.IMAGE_EXTENSION_LIST

            if asset_type == constants.ASSET_TRAILER_ID:
                extensions = constants.TRAILER_EXTENSION_LIST

            allowed_extensions = {
                "." + extension.lower().lstrip(".")
                for extension in extensions
            }

            try:
                candidate = Path(filepath)

                if not candidate.is_absolute():
                    continue

                if candidate.stem.casefold() != identifier.casefold():
                    continue

                if candidate.suffix.lower() not in allowed_extensions:
                    continue

                if (
                    normalize_artwork_path(str(candidate.parent))
                    != normalize_artwork_path(directory_path)
                ):
                    continue

            except (OSError, ValueError, ArtworkOwnershipError):
                continue

            if associate_local_rom_artwork(
                connection,
                rom.get_id(),
                asset_type,
                filepath,
            ):
                restored += 1
                rom_changed = True

        if rom_changed:
            changed_roms += 1

    logger.info(
        "SCAN_LOCAL_ARTWORK: Source %s: "
        "examined=%s changed_roms=%s restored_assets=%s",
        source.get_id(),
        examined,
        changed_roms,
        restored,
    )

    return restored

