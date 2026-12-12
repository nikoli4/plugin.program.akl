
"""Physical artwork reference checks for bulk scraping.

All checks must run against the coordinator's active database
transaction before physical artwork publication or deletion.
"""

import os
import ntpath
from pathlib import Path


class ArtworkOwnershipError(RuntimeError):
    pass


def _query_rows(connection, sql, parameters=()):
    """Read tuple rows without changing the caller's row factory."""

    cursor = connection.cursor()

    try:
        cursor.row_factory = None
        cursor.execute(sql, parameters)
        return cursor.fetchall()
    finally:
        cursor.close()


def normalize_artwork_path(path, translate=None):
    """Return a comparable absolute local artwork path."""

    if not isinstance(path, str) or not path.strip():
        return None

    if any(ord(character) < 32 for character in path):
        raise ArtworkOwnershipError("Invalid artwork path.")

    # Native filesystem paths do not require Kodi translation.
    # Translate only Kodi special paths before normalization.
    if (
        translate is not None
        and path.lower().startswith("special://")
    ):
        path = translate(path)

    if not isinstance(path, str) or not path.strip():
        return None

    if "://" in path:
        return None

    if not os.path.isabs(path):
        return None

    return ntpath.normcase(
        ntpath.normpath(
            str(Path(path).resolve())
        )
    )



def network_artwork_identity(path, translate=None):
    """Return a conservative SMB or UNC ownership identity.

    This identity is for ownership comparison only. It does not
    authorize native filesystem access to a Kodi VFS destination.
    """

    from .vfs_artwork_paths import smb_identity, unc_identity

    if not isinstance(path, str) or not path.strip():
        return None

    if any(ord(character) < 32 for character in path):
        raise ArtworkOwnershipError("Invalid artwork path.")

    if (
        translate is not None
        and path.lower().startswith("special://")
    ):
        path = translate(path)

    if not isinstance(path, str) or not path.strip():
        return None

    if path.lower().startswith("smb://"):
        try:
            identity = smb_identity(path)
        except ValueError:
            raise ArtworkOwnershipError(
                "Unsupported SMB artwork identity."
            ) from None

        if identity is None:
            raise ArtworkOwnershipError(
                "Unsupported SMB artwork identity."
            )

        return identity

    if path.startswith(("\\\\", "//")):
        try:
            identity = unc_identity(path)
        except ValueError:
            raise ArtworkOwnershipError(
                "Unsupported UNC artwork identity."
            ) from None

        if identity is None:
            raise ArtworkOwnershipError(
                "Unsupported UNC artwork identity."
            )

        return identity

    return None


def artwork_paths_match(first, second, translate=None):
    """Compare normalized paths and existing physical file identity."""

    first_network = network_artwork_identity(
        first, translate
    )

    second_network = network_artwork_identity(
        second, translate
    )

    if first_network is not None and second_network is not None:
        if first_network == second_network:
            return True

    # Do not pass SMB URLs to native filesystem functions.
    # Preserve native comparisons for ordinary paths and UNC.
    first_normalized = normalize_artwork_path(
        first, translate
    )

    second_normalized = normalize_artwork_path(
        second, translate
    )

    if first_normalized is None or second_normalized is None:
        return False

    if first_normalized == second_normalized:
        return True

    try:
        return os.path.samefile(
            first_normalized,
            second_normalized
        )
    except FileNotFoundError:
        return False


def find_artwork_references(connection, path, translate=None):
    """Find all asset records referencing the same physical path."""

    network_identity = network_artwork_identity(
        path, translate
    )

    if (
        network_identity is None
        and normalize_artwork_path(path, translate) is None
    ):
        raise ArtworkOwnershipError(
            "Artwork destination is not a supported physical path."
        )

    references = []

    rows = _query_rows(connection,
        "SELECT id, filepath, asset_type FROM assets"
    )

    for asset_id, filepath, asset_type in rows:

        if artwork_paths_match(
            path,
            filepath,
            translate
        ):
            references.append({
                "asset_id": asset_id,
                "filepath": filepath,
                "asset_type": asset_type,
            })

    return references


def require_exclusive_artwork_owner(
    connection,
    path,
    rom_id,
    asset_type,
    translate=None,
):
    """Authorize an unreferenced path or an exclusively owned asset.

    This does not authorize arbitrary filesystem destinations.
    The caller must separately verify the configured directory,
    expected filename, selected asset type and overwrite policy.
    """

    references = find_artwork_references(
        connection,
        path,
        translate
    )

    if not references:
        return None

    if len(references) != 1:
        raise ArtworkOwnershipError(
            "Physical artwork is shared by multiple asset records."
        )

    reference = references[0]

    if reference["asset_type"] != asset_type:
        raise ArtworkOwnershipError(
            "Artwork belongs to a different asset type."
        )

    asset_id = reference["asset_id"]

    rom_owners = _query_rows(connection,
        "SELECT rom_id FROM rom_assets WHERE asset_id = ?",
        (asset_id,)
    )

    collection_owners = _query_rows(connection,
        "SELECT romcollection_id FROM romcollection_assets "
        "WHERE asset_id = ?",
        (asset_id,)
    )

    category_owners = _query_rows(connection,
        "SELECT category_id FROM category_assets "
        "WHERE asset_id = ?",
        (asset_id,)
    )

    if (
        len(rom_owners) != 1
        or rom_owners[0][0] != rom_id
        or collection_owners
        or category_owners
    ):
        raise ArtworkOwnershipError(
            "Artwork is not exclusively owned by the selected ROM."
        )

    return asset_id


def artwork_is_unreferenced(connection, path, translate=None):
    """Check whether any asset record still references a path."""

    return not find_artwork_references(
        connection,
        path,
        translate
    )


def require_exclusive_collection_artwork_owner(
    connection,
    path,
    collection_id,
    asset_type,
    translate=None,
):
    """Check physical artwork ownership for a ROM collection.

    An unreferenced path returns None. This does not authorize
    overwriting an existing unreferenced physical file.

    The caller must separately validate the configured destination,
    filename, selected asset type and overwrite policy.
    """

    if (
        not isinstance(collection_id, str)
        or not collection_id.strip()
    ):
        raise ArtworkOwnershipError(
            "Invalid collection identifier."
        )

    if (
        not isinstance(asset_type, str)
        or not asset_type.strip()
    ):
        raise ArtworkOwnershipError(
            "Invalid artwork asset type."
        )

    collections = _query_rows(
        connection,
        "SELECT id FROM romcollections WHERE id = ?",
        (collection_id,)
    )

    if len(collections) != 1:
        raise ArtworkOwnershipError(
            "Selected collection does not exist."
        )

    references = find_artwork_references(
        connection,
        path,
        translate
    )

    if not references:
        return None

    owned_asset_ids = []

    for reference in references:

        if reference["asset_type"] != asset_type:

            raise ArtworkOwnershipError(
                "Artwork belongs to a different asset type."
            )

        asset_id = reference["asset_id"]

        rom_owners = _query_rows(
            connection,
            "SELECT rom_id FROM rom_assets WHERE asset_id = ?",
            (asset_id,)
        )

        collection_owners = _query_rows(
            connection,
            "SELECT romcollection_id FROM romcollection_assets "
            "WHERE asset_id = ?",
            (asset_id,)
        )

        category_owners = _query_rows(
            connection,
            "SELECT category_id FROM category_assets "
            "WHERE asset_id = ?",
            (asset_id,)
        )

        if rom_owners or category_owners:

            raise ArtworkOwnershipError(
                "Artwork is owned by a ROM or category."
            )

        if not collection_owners:
            continue

        if (
            len(collection_owners) != 1
            or collection_owners[0][0] != collection_id
        ):

            raise ArtworkOwnershipError(
                "Artwork is owned by another collection."
            )

        owned_asset_ids.append(asset_id)

    if not owned_asset_ids:
        return None

    if len(owned_asset_ids) != 1:

        raise ArtworkOwnershipError(
            "Collection has multiple owned asset records "
            "for the same physical artwork."
        )

    return owned_asset_ids[0]


def find_reusable_collection_artwork(
    connection,
    path,
    collection_id,
    asset_type,
    translate=None,
):
    """Identify a single unowned asset record eligible for reuse.

    The caller must validate the expected directory, filename,
    extension and physical file before creating an association.

    This function performs no database or filesystem writes.
    """

    owner_id = require_exclusive_collection_artwork_owner(
        connection,
        path,
        collection_id,
        asset_type,
        translate=translate,
    )

    if owner_id is not None:
        return None

    references = find_artwork_references(
        connection,
        path,
        translate=translate,
    )

    if not references:
        return None

    if len(references) != 1:
        raise ArtworkOwnershipError(
            "Ambiguous unowned artwork records."
        )

    reference = references[0]

    if reference["asset_type"] != asset_type:
        raise ArtworkOwnershipError(
            "Artwork belongs to a different asset type."
        )

    asset_id = reference["asset_id"]

    for table in (
        "rom_assets",
        "romcollection_assets",
        "category_assets",
    ):
        owners = _query_rows(
            connection,
            "SELECT asset_id FROM " + table
            + " WHERE asset_id = ?",
            (asset_id,),
        )

        if owners:
            raise ArtworkOwnershipError(
                "Artwork already has an owner."
            )

    return asset_id


def associate_reusable_collection_artwork(
    connection,
    path,
    collection_id,
    asset_type,
    translate=None,
):
    """Associate an existing unowned asset within a caller transaction.

    The caller must validate the physical file and expected destination.
    No asset records or physical files are created, changed or deleted.
    """

    if not connection.in_transaction:
        raise ArtworkOwnershipError(
            "Artwork reassociation requires an active transaction."
        )

    existing = _query_rows(
        connection,
        """
        SELECT a.id
        FROM assets a
        JOIN romcollection_assets ca ON ca.asset_id = a.id
        WHERE ca.romcollection_id = ?
          AND a.asset_type = ?
        """,
        (collection_id, asset_type),
    )

    if existing:
        return None

    asset_id = find_reusable_collection_artwork(
        connection,
        path,
        collection_id,
        asset_type,
        translate=translate,
    )

    if asset_id is None:
        return None

    connection.execute(
        """
        INSERT INTO romcollection_assets
            (romcollection_id, asset_id)
        VALUES (?, ?)
        """,
        (collection_id, asset_id),
    )

    verified_id = require_exclusive_collection_artwork_owner(
        connection,
        path,
        collection_id,
        asset_type,
        translate=translate,
    )

    if verified_id != asset_id:
        raise ArtworkOwnershipError(
            "Artwork reassociation verification failed."
        )

    return asset_id
