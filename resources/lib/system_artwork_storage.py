"""Server-side authorization for staged system artwork."""

import stat
from pathlib import Path

from akl.utils import io, text
from akl.bulk_artwork import (
    BULK_MAX_FILE_BYTES,
    bulk_asset_extension_supported,
    validate_bulk_asset_file,
)

from .bulk_artwork_ownership import (
    ArtworkOwnershipError,
    normalize_artwork_path,
    require_exclusive_collection_artwork_owner,
)


def _translate(value):
    if not value:
        return value

    if (
        "://" in value
        and not value.lower().startswith("special://")
    ):
        return value

    return io.FileName(value).getPathTranslated()


def _regular_file_info(path):
    """Reject links, reparse points and nonregular files."""

    try:
        info = path.lstat()
    except FileNotFoundError:
        return None

    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    ):
        raise ArtworkOwnershipError(
            "Unsafe physical artwork file."
        )

    return info


def authorize_pending_system_artwork(
    connection,
    item,
    collection_id,
    asset_id,
    original_path,
    expected_directory,
    collection_name,
    overwrite,
):
    """Authorize one staged system asset without modifying files.

    Expected directory, collection name, original reference and
    overwrite policy must come from trusted server-side state.

    The caller must hold the database write reservation.
    """

    required_fields = {
        "asset_id",
        "final_path",
        "temporary_path",
    }

    if not isinstance(item, dict) or set(item) != required_fields:
        raise ArtworkOwnershipError(
            "Invalid pending system artwork record."
        )

    for value in item.values():
        if (
            not isinstance(value, str)
            or not value.strip()
            or any(ord(character) < 32 for character in value)
        ):
            raise ArtworkOwnershipError(
                "Invalid pending artwork value."
            )

    if item["asset_id"] != asset_id:
        raise ArtworkOwnershipError(
            "Unexpected system artwork type."
        )

    if type(overwrite) is not bool:
        raise ArtworkOwnershipError(
            "Invalid overwrite policy."
        )

    if original_path and not overwrite:
        raise ArtworkOwnershipError(
            "Existing collection artwork is protected."
        )

    if not expected_directory:
        raise ArtworkOwnershipError(
            "No authorized artwork directory."
        )

    directory = Path(_translate(expected_directory))

    if not directory.is_absolute() or not directory.is_dir():
        raise ArtworkOwnershipError(
            "Invalid authorized artwork directory."
        )

    directory = directory.resolve(strict=True)

    filename = text.str_to_filename_str(collection_name)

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

    submitted_final = Path(item["final_path"])

    if not submitted_final.is_absolute():
        raise ArtworkOwnershipError(
            "Artwork destination must be absolute."
        )

    extension = submitted_final.suffix.lower()

    if not bulk_asset_extension_supported(
        asset_id,
        extension
    ):
        raise ArtworkOwnershipError(
            "Unsupported system artwork extension."
        )

    final = directory / (filename + extension)

    if (
        normalize_artwork_path(str(submitted_final))
        != normalize_artwork_path(str(final))
    ):
        raise ArtworkOwnershipError(
            "Artwork destination differs from authorized filename."
        )

    final_info = _regular_file_info(final)
    _regular_file_info(submitted_final)

    temporary = Path(item["temporary_path"])

    if (
        not temporary.is_absolute()
        or temporary.parent.resolve(strict=True) != directory
        or not temporary.name.startswith(".akl-artwork-")
        or temporary.name.startswith(".akl-artwork-backup-")
        or temporary.suffix != ".tmp"
    ):
        raise ArtworkOwnershipError(
            "Invalid staged artwork location."
        )

    _regular_file_info(temporary)

    temporary = directory / temporary.name

    temporary_info = _regular_file_info(temporary)

    if temporary_info is None:
        raise ArtworkOwnershipError(
            "Staged artwork file is missing."
        )

    if (
        temporary_info.st_size <= 0
        or temporary_info.st_size > BULK_MAX_FILE_BYTES
    ):
        raise ArtworkOwnershipError(
            "Invalid staged artwork size."
        )

    owner_id = require_exclusive_collection_artwork_owner(
        connection,
        str(final),
        collection_id,
        asset_id,
        translate=_translate,
    )

    if final_info is not None:
        if not overwrite:
            raise ArtworkOwnershipError(
                "Artwork overwrite is disabled."
            )

        if owner_id is None:
            superseded = prepare_superseded_system_artwork(
                connection,
                {
                    "collection_id": collection_id,
                    "asset_id": asset_id,
                    "original_path": original_path,
                    "final_path": str(final),
                    "overwrite": overwrite,
                },
            )

            if superseded is None:
                raise ArtworkOwnershipError(
                    "Existing unreferenced artwork is protected."
                )

    if owner_id is not None:
        if (
            not original_path
            or normalize_artwork_path(
                original_path,
                _translate
            ) != normalize_artwork_path(str(final))
        ):
            raise ArtworkOwnershipError(
                "Destination differs from current collection artwork."
            )

    if original_path:
        original_local = _translate(original_path)

        if "://" not in original_local:
            require_exclusive_collection_artwork_owner(
                connection,
                original_local,
                collection_id,
                asset_id,
                translate=_translate,
            )

    temporary_owner = require_exclusive_collection_artwork_owner(
        connection,
        str(temporary),
        collection_id,
        asset_id,
        translate=_translate,
    )

    if temporary_owner is not None:
        raise ArtworkOwnershipError(
            "Staged artwork is already referenced."
        )

    with temporary.open("rb") as stream:
        payload = stream.read(BULK_MAX_FILE_BYTES + 1)

    if not payload or len(payload) > BULK_MAX_FILE_BYTES:
        raise ArtworkOwnershipError(
            "Invalid staged artwork payload size."
        )

    validate_bulk_asset_file(
        payload,
        extension.lstrip(".")
    )

    return {
        "asset_id": asset_id,
        "collection_id": collection_id,
        "original_path": original_path or "",
        "final_path": str(final),
        "temporary_path": str(temporary),
        "overwrite": overwrite,
    }


def authorize_system_artwork_batch(
    connection,
    system_data,
    session,
    collection,
):
    """Authorize all staged artwork before physical publication.

    This function performs no database or filesystem writes.
    The caller must hold the database write reservation.
    """

    if not connection.in_transaction:
        raise ArtworkOwnershipError(
            "System artwork authorization requires a transaction."
        )

    if not isinstance(system_data, dict):
        raise ArtworkOwnershipError(
            "Invalid system result."
        )

    pending = system_data.get("pending_artwork", [])
    returned_assets = system_data.get("assets", {})

    if not isinstance(pending, list):
        raise ArtworkOwnershipError(
            "Invalid pending system artwork inventory."
        )

    if not isinstance(returned_assets, dict):
        raise ArtworkOwnershipError(
            "Invalid returned system artwork inventory."
        )

    collection_id = session["collection_id"]
    collection_name = session["collection_name"]
    directories = session["artwork_directories"]
    originals = session["original_artwork"]
    settings = session["approved_settings"]

    if collection.get_id() != collection_id:
        raise ArtworkOwnershipError(
            "Collection identity changed."
        )

    if collection.get_name() != collection_name:
        raise ArtworkOwnershipError(
            "Collection name changed during system scrape."
        )

    overwrite = settings.get("overwrite_existing_assets")
    selected_assets = settings.get("asset_IDs_to_scrape")

    if type(overwrite) is not bool:
        raise ArtworkOwnershipError(
            "Invalid approved overwrite policy."
        )

    if (
        not isinstance(selected_assets, list)
        or not all(
            isinstance(value, str)
            for value in selected_assets
        )
    ):
        raise ArtworkOwnershipError(
            "Invalid approved artwork selection."
        )

    if len(pending) > len(directories):
        raise ArtworkOwnershipError(
            "Pending artwork exceeds authorized inventory."
        )

    authorized = []
    seen_assets = set()
    seen_destinations = set()
    seen_temporary_files = set()

    for item in pending:
        if not isinstance(item, dict):
            raise ArtworkOwnershipError(
                "Invalid pending artwork record."
            )

        asset_id = item.get("asset_id")

        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ArtworkOwnershipError(
                "Invalid pending artwork identity."
            )

        if (
            asset_id not in directories
            or asset_id not in originals
            or asset_id not in selected_assets
        ):
            raise ArtworkOwnershipError(
                "Artwork type was not authorized."
            )

        if asset_id in seen_assets:
            raise ArtworkOwnershipError(
                "Duplicate pending artwork type."
            )

        existing_asset = collection.get_asset(asset_id)

        existing_path = (
            existing_asset.get_path()
            if existing_asset is not None
            else None
        )

        current_path = (
            str(existing_path)
            if existing_path is not None
            else ""
        )

        if current_path != originals[asset_id]:
            raise ArtworkOwnershipError(
                "Collection artwork changed during system scrape."
            )

        record = authorize_pending_system_artwork(
            connection,
            item,
            collection_id,
            asset_id,
            originals[asset_id],
            directories[asset_id],
            collection_name,
            overwrite,
        )

        returned_path = returned_assets.get(asset_id)

        if (
            not isinstance(returned_path, str)
            or not returned_path.strip()
        ):
            raise ArtworkOwnershipError(
                "Staged artwork has no matching result reference."
            )

        destination = normalize_artwork_path(
            record["final_path"]
        )

        returned_destination = normalize_artwork_path(
            returned_path,
            _translate,
        )

        if returned_destination != destination:
            raise ArtworkOwnershipError(
                "Returned artwork differs from staged destination."
            )

        temporary = normalize_artwork_path(
            record["temporary_path"]
        )

        if destination in seen_destinations:
            raise ArtworkOwnershipError(
                "Duplicate physical artwork destination."
            )

        if temporary in seen_temporary_files:
            raise ArtworkOwnershipError(
                "Temporary artwork file was reused."
            )

        if (
            destination in seen_temporary_files
            or temporary in seen_destinations
            or destination == temporary
        ):
            raise ArtworkOwnershipError(
                "Artwork paths overlap."
            )

        seen_assets.add(asset_id)
        seen_destinations.add(destination)
        seen_temporary_files.add(temporary)

        authorized.append(record)

    # Only authorized staged files may become local artwork
    # references. Remote artwork is handled separately.
    for asset_id, returned_path in returned_assets.items():
        if (
            not isinstance(asset_id, str)
            or not isinstance(returned_path, str)
            or not returned_path.strip()
        ):
            raise ArtworkOwnershipError(
                "Invalid returned artwork reference."
            )

        if (
            asset_id not in selected_assets
            or asset_id not in directories
            or asset_id not in originals
        ):
            raise ArtworkOwnershipError(
                "Returned artwork type was not authorized."
            )

        existing_asset = collection.get_asset(asset_id)

        existing_path = (
            existing_asset.get_path()
            if existing_asset is not None
            else None
        )

        current_path = (
            str(existing_path)
            if existing_path is not None
            else ""
        )

        if current_path != originals[asset_id]:
            raise ArtworkOwnershipError(
                "Collection artwork changed during system scrape."
            )

        if current_path and not overwrite:
            raise ArtworkOwnershipError(
                "Existing collection artwork is protected."
            )

        translated = _translate(returned_path)

        if "://" not in translated:
            if asset_id not in seen_assets:
                raise ArtworkOwnershipError(
                    "Local artwork has no authorized staged file."
                )

        elif asset_id in seen_assets:
            raise ArtworkOwnershipError(
                "Staged artwork cannot reference a remote URL."
            )

    return authorized


def rollback_system_artwork_replacements(replacements):
    """Attempt rollback of every prepared replacement.

    Preserve recovery information if any rollback fails.
    """

    from .bulk_artwork_files import (
        rollback_artwork_replacement,
    )

    failures = []

    for replacement in reversed(replacements):
        try:
            rollback_artwork_replacement(replacement)

        except Exception as exc:
            failures.append(exc)

    if failures:
        raise RuntimeError(
            "System artwork rollback incomplete: "
            f"{len(failures)} replacement(s) failed."
        ) from failures[0]


def prepare_system_artwork_replacements(
    authorized_artwork,
    replacements,
):
    """Prepare verified replacements without publishing artwork.

    The caller retains the replacement inventory for rollback
    and persistent recovery.

    Authorization must already have completed under the
    database write reservation.
    """

    from .bulk_artwork_files import (
        prepare_artwork_replacement,
    )

    if not isinstance(authorized_artwork, list):
        raise ValueError(
            "Invalid authorized artwork inventory."
        )

    if not isinstance(replacements, list) or replacements:
        raise ValueError(
            "Replacement inventory must be an empty list."
        )

    required_fields = {
        "asset_id",
        "collection_id",
        "original_path",
        "final_path",
        "temporary_path",
        "overwrite",
    }

    # Validate the complete inventory before creating backups.
    for item in authorized_artwork:
        if (
            not isinstance(item, dict)
            or set(item) != required_fields
        ):
            raise ValueError(
                "Invalid authorized artwork record."
            )

        if type(item["overwrite"]) is not bool:
            raise ValueError(
                "Invalid artwork overwrite policy."
            )

        for key in (
            "asset_id",
            "collection_id",
            "final_path",
            "temporary_path",
        ):
            if (
                not isinstance(item[key], str)
                or not item[key].strip()
            ):
                raise ValueError(
                    "Invalid authorized artwork value."
                )

        if not isinstance(item["original_path"], str):
            raise ValueError(
                "Invalid original artwork reference."
            )

    seen_assets = set()
    seen_paths = set()
    collection_ids = set()

    for item in authorized_artwork:
        collection_ids.add(item["collection_id"])

        asset_id = item["asset_id"]

        if asset_id in seen_assets:
            raise ValueError(
                "Duplicate authorized artwork type."
            )

        seen_assets.add(asset_id)

        for key in ("final_path", "temporary_path"):
            normalized = normalize_artwork_path(item[key])

            if normalized in seen_paths:
                raise ValueError(
                    "Overlapping authorized artwork paths."
                )

            seen_paths.add(normalized)

    if len(collection_ids) > 1:
        raise ValueError(
            "Artwork batch contains multiple collections."
        )

    try:
        for item in authorized_artwork:
            replacement = prepare_artwork_replacement(
                item["temporary_path"],
                item["final_path"],
                overwrite=item["overwrite"],
            )

            replacements.append(replacement)

    except Exception:
        # The caller retains the inventory if rollback fails.
        rollback_system_artwork_replacements(replacements)

        # Clear only after confirmed successful rollback.
        replacements.clear()
        raise

    return replacements

def publish_journaled_system_artwork(
    owner,
    operation,
    replacements,
    guard,
    connection,
):
    """Publish only artwork covered by an owned recovery journal.

    The caller retains responsibility for database rollback,
    commit verification and persistent recovery.
    """

    from .bulk_artwork_files import (
        publish_artwork_replacement,
    )
    from .bulk_scrape_recovery import (
        BulkScrapeRecoveryError,
        validate_recovery_operation,
    )

    owner.require_ownership()

    guard.require_intact(connection)

    if not connection.in_transaction:
        raise BulkScrapeRecoveryError(
            "System artwork publication requires an active transaction."
        )

    validated = validate_recovery_operation(operation)

    persisted = owner.read()

    if persisted != validated:
        raise BulkScrapeRecoveryError(
            "System artwork recovery journal does not match operation."
        )

    if not isinstance(replacements, list):
        raise BulkScrapeRecoveryError(
            "Invalid system artwork replacement inventory."
        )

    if replacements != validated.get(
        "artwork_replacements", []
    ):
        raise BulkScrapeRecoveryError(
            "System artwork inventory differs from recovery journal."
        )

    lifetime = owner.capture_ownership_lifetime()

    published_count = 0

    for replacement in replacements:
        owner.require_ownership_lifetime(lifetime)

        guard.require_intact(connection)

        publish_artwork_replacement(replacement)

        published_count += 1

        guard.require_intact(connection)

    owner.require_ownership_lifetime(lifetime)

    if owner.read() != validated:
        raise BulkScrapeRecoveryError(
            "System artwork recovery evidence changed during publication."
        )

    guard.require_intact(connection)

    return published_count


def prepare_superseded_system_artwork(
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
        require_exclusive_collection_artwork_owner,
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
        new = Path(authorized["final_path"])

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

        if not bulk_asset_extension_supported(
            authorized["asset_id"],
            old.suffix.lower(),
        ):
            return None

        if not bulk_asset_extension_supported(
            authorized["asset_id"],
            new.suffix.lower(),
        ):
            return None

        if _regular_file_info(old) is None:
            return None

        owner_id = require_exclusive_collection_artwork_owner(
            connection,
            original_path,
            authorized["collection_id"],
            authorized["asset_id"],
            translate=translate,
        )

        if owner_id is None:
            return None

        return {
            "old_path": str(old.resolve(strict=True)),
            "new_path": str(new),
            "digest": artwork_digest(old),
            "collection_id": authorized["collection_id"],
            "asset_id": authorized["asset_id"],
        }

    except Exception:
        # Cleanup is optional. Preserve the original file
        # whenever its ownership cannot be established.
        return None


def cleanup_superseded_system_artwork(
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
        require_exclusive_collection_artwork_owner,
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
            raise ArtworkOwnershipError(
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

                old_owner = require_exclusive_collection_artwork_owner(
                    connection,
                    str(old),
                    candidate["collection_id"],
                    candidate["asset_id"],
                    translate=translate,
                )

                if old_owner is not None:
                    continue

                new_owner = require_exclusive_collection_artwork_owner(
                    connection,
                    str(new),
                    candidate["collection_id"],
                    candidate["asset_id"],
                    translate=translate,
                )

                if new_owner is None:
                    continue

                if _regular_file_info(old) is None:
                    continue

                if _regular_file_info(new) is None:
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
