"""Protected restoration of quarantined artwork."""

from pathlib import Path

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
    validate_quarantine_manifest,
    _utc_timestamp,
)

from resources.lib.artwork_quarantine_storage import (
    _catalog_manifest_path,
    _local_manifest_path,
    _require_directory,
    load_quarantine_entry,
)

from resources.lib.artwork_quarantine_lifecycle import (
    _load_manifest_pair,
    _replace_manifest,
)

from resources.lib.artwork_quarantine_operations import (
    _verify_artwork,
    _require_absent,
    _move_without_overwrite,
)


def _path_exists(path):
    """Check existence without following broken symbolic links."""

    try:
        Path(path).lstat()
    except FileNotFoundError:
        return False

    return True


def _verify_restored_artwork(manifest):
    """Verify that the original artwork has been restored."""

    validate_quarantine_manifest(manifest)

    original = Path(manifest["original_path"])
    payload = Path(manifest["quarantine_path"])

    _require_directory(original.parent)
    _require_directory(payload.parent)

    _require_absent(payload)

    return _verify_artwork(
        original,
        manifest,
        original_identity=True,
    )


def finalize_restored_artwork(
    userdata_directory,
    entry_id,
):
    """Finalize or reconcile an interrupted restoration.

    Caller must hold AKL's maintenance/recovery guard.
    """

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    permitted = {"quarantined", "restored"}

    if (
        central["state"] not in permitted
        or local["state"] not in permitted
    ):
        raise ArtworkQuarantineError(
            "Unsupported restoration lifecycle transition."
        )

    _verify_restored_artwork(central)

    if (
        central == local
        and central["state"] == "restored"
    ):
        return {
            "manifest": central,
            "changed": False,
            "reconciled": False,
        }

    inconsistent = central != local

    if (
        central["state"] == local["state"]
        and inconsistent
    ):
        raise ArtworkQuarantineError(
            "Conflicting restoration manifests."
        )

    if central["state"] == "restored":
        replacement = dict(central)

    elif local["state"] == "restored":
        replacement = dict(local)

    else:
        replacement = dict(central)
        replacement["state"] = "restored"
        replacement["updated_at"] = _utc_timestamp()

    validate_quarantine_manifest(replacement)

    local_path = _local_manifest_path(central)

    central_path = _catalog_manifest_path(
        userdata_directory,
        central,
    )

    if local != replacement:
        _replace_manifest(
            local_path,
            local,
            replacement,
        )

    _verify_restored_artwork(replacement)

    if central != replacement:
        _replace_manifest(
            central_path,
            central,
            replacement,
        )

    confirmed = load_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    if confirmed != replacement:
        raise ArtworkQuarantineError(
            "Final restoration verification failed."
        )

    return {
        "manifest": confirmed,
        "changed": True,
        "reconciled": inconsistent,
    }


def restore_quarantined_artwork(
    userdata_directory,
    entry_id,
):
    """Restore artwork without overwriting an existing file.

    Caller must hold AKL's maintenance/recovery guard.
    This operation does not modify database records.
    """

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    permitted = {"quarantined", "restored"}

    if (
        central["state"] not in permitted
        or local["state"] not in permitted
    ):
        raise ArtworkQuarantineError(
            "Artwork is not eligible for restoration."
        )

    original = Path(central["original_path"])
    payload = Path(central["quarantine_path"])

    _require_directory(original.parent)
    _require_directory(payload.parent)

    original_exists = _path_exists(original)
    payload_exists = _path_exists(payload)

    if original_exists and payload_exists:
        raise ArtworkQuarantineError(
            "Original artwork location is occupied. "
            "Existing artwork will not be overwritten."
        )

    if not original_exists and not payload_exists:
        raise ArtworkQuarantineError(
            "Neither original nor quarantined artwork "
            "could be located."
        )

    if original_exists and not payload_exists:

        # Physical restoration may have completed before
        # lifecycle publication was interrupted.
        result = finalize_restored_artwork(
            userdata_directory,
            entry_id,
        )

        result["physical_move_performed"] = False
        result["size"] = central["size"]

        return result

    if (
        central != local
        or central["state"] != "quarantined"
    ):
        raise ArtworkQuarantineError(
            "Recovery manifests must agree before restoration."
        )

    _verify_artwork(
        payload,
        central,
        original_identity=True,
    )

    _require_absent(original)

    # Confirm that recovery information has not changed
    # during physical verification.
    if load_quarantine_entry(
        userdata_directory,
        entry_id,
    ) != central:
        raise ArtworkQuarantineError(
            "Recovery information changed before restoration."
        )

    _move_without_overwrite(payload, original)

    # If interrupted here, the original artwork remains
    # recoverable through the existing manifests.
    _verify_restored_artwork(central)

    result = finalize_restored_artwork(
        userdata_directory,
        entry_id,
    )

    result["physical_move_performed"] = True
    result["size"] = central["size"]

    return result
