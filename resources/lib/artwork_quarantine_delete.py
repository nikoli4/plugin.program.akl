"""Protected permanent deletion of quarantined artwork."""

import os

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
    _require_absent,
    _verify_artwork,
)

from resources.lib.artwork_quarantine_delete_review import (
    revalidate_permanent_deletion_selection,
)

from resources.lib.unused_artwork_cleanup import (
    _verify_connection,
    _ArtworkReferenceIndex,
)


def _verify_deletion_locations(
    manifest,
    require_payload,
):
    """Verify accessible storage and expected physical state."""

    validate_quarantine_manifest(manifest)

    original = Path(manifest["original_path"])
    payload = Path(manifest["quarantine_path"])

    _require_directory(original.parent)
    _require_directory(payload.parent)

    _require_absent(original)

    if require_payload:

        _verify_artwork(
            payload,
            manifest,
            original_identity=True,
        )

    else:

        _require_absent(payload)

    return original, payload


def _verify_deletion_ownership(
    connection,
    manifest,
    translate=None,
):
    """Protect current database references."""

    _verify_connection(connection)

    index = _ArtworkReferenceIndex(
        connection,
        translate,
    )

    original_ids = index.reference_ids(
        manifest["original_path"]
    )

    payload_ids = index.reference_ids(
        manifest["quarantine_path"]
    )

    if payload_ids:
        raise ArtworkQuarantineError(
            "Quarantine payload has database references."
        )

    if set(original_ids).intersection(index.owned_ids):
        raise ArtworkQuarantineError(
            "Original artwork is actively referenced."
        )

    return sorted(original_ids)


def _publish_deletion_intent(
    userdata_directory,
    manifest,
):
    """Publish persistent intent before physical deletion."""

    if manifest["state"] != "quarantined":
        raise ArtworkQuarantineError(
            "Deletion requires finalized quarantine."
        )

    entry_id = manifest["entry_id"]

    if load_quarantine_entry(
        userdata_directory,
        entry_id,
    ) != manifest:
        raise ArtworkQuarantineError(
            "Recovery manifests changed before deletion."
        )

    _verify_deletion_locations(
        manifest,
        require_payload=True,
    )

    replacement = dict(manifest)
    replacement["state"] = "deleting"
    replacement["updated_at"] = _utc_timestamp()

    validate_quarantine_manifest(replacement)

    _replace_manifest(
        _local_manifest_path(manifest),
        manifest,
        replacement,
    )

    _verify_deletion_locations(
        replacement,
        require_payload=True,
    )

    _replace_manifest(
        _catalog_manifest_path(
            userdata_directory,
            manifest,
        ),
        manifest,
        replacement,
    )

    confirmed = load_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    if confirmed != replacement:
        raise ArtworkQuarantineError(
            "Persistent deletion intent could not be verified."
        )

    return confirmed


def finalize_deleted_artwork(
    userdata_directory,
    entry_id,
):
    """Finalize an already completed physical deletion.

    Never removes a physical artwork file.

    Caller must hold the maintenance/recovery guard.
    """

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    permitted = {"deleting", "deleted"}

    if (
        central["state"] not in permitted
        or local["state"] not in permitted
    ):
        raise ArtworkQuarantineError(
            "Verified deletion intent is required."
        )

    _verify_deletion_locations(
        central,
        require_payload=False,
    )

    if (
        central == local
        and central["state"] == "deleted"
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
            "Conflicting deletion lifecycle manifests."
        )

    if central["state"] == "deleted":
        replacement = dict(central)

    elif local["state"] == "deleted":
        replacement = dict(local)

    else:
        replacement = dict(central)
        replacement["state"] = "deleted"
        replacement["updated_at"] = _utc_timestamp()

    validate_quarantine_manifest(replacement)

    if local != replacement:

        _replace_manifest(
            _local_manifest_path(central),
            local,
            replacement,
        )

    _verify_deletion_locations(
        replacement,
        require_payload=False,
    )

    if central != replacement:

        _replace_manifest(
            _catalog_manifest_path(
                userdata_directory,
                central,
            ),
            central,
            replacement,
        )

    confirmed = load_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    if confirmed != replacement:
        raise ArtworkQuarantineError(
            "Final deletion receipt verification failed."
        )

    return {
        "manifest": confirmed,
        "changed": True,
        "reconciled": inconsistent,
    }


def permanently_delete_approved_artwork(
    connection,
    userdata_directory,
    approved_record,
    translate=None,
):
    """Permanently delete one explicitly approved payload.

    Caller must hold the maintenance/recovery guard and
    a BEGIN IMMEDIATE database write reservation.

    No database records are modified.
    """

    if os.name != "nt":
        raise ArtworkQuarantineError(
            "Physical deletion currently requires Windows."
        )

    _verify_connection(connection)

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise ArtworkQuarantineError(
            "Foreign key enforcement is required."
        )

    verified = revalidate_permanent_deletion_selection(
        connection,
        userdata_directory,
        [approved_record],
        translate=translate,
    )[0]

    manifest = verified["manifest"]

    intent = _publish_deletion_intent(
        userdata_directory,
        manifest,
    )

    original_ids = _verify_deletion_ownership(
        connection,
        intent,
        translate=translate,
    )

    if original_ids != verified["original_asset_ids"]:
        raise ArtworkQuarantineError(
            "Database references changed before deletion."
        )

    if load_quarantine_entry(
        userdata_directory,
        intent["entry_id"],
    ) != intent:
        raise ArtworkQuarantineError(
            "Deletion intent changed before physical removal."
        )

    original, payload = _verify_deletion_locations(
        intent,
        require_payload=True,
    )

    # The only permanent artwork removal operation.
    # Never delete the original artwork path.
    payload.unlink()

    _verify_deletion_locations(
        intent,
        require_payload=False,
    )

    result = finalize_deleted_artwork(
        userdata_directory,
        intent["entry_id"],
    )

    result["physical_delete_performed"] = True
    result["size"] = intent["size"]

    return result


def cancel_interrupted_deletion(
    userdata_directory,
    entry_id,
):
    """Return an interrupted deletion to finalized quarantine.

    Requires intact original quarantine contents and identity.
    Never moves or deletes physical artwork.

    Caller must hold the maintenance/recovery guard.
    Any subsequent permanent deletion requires fresh approval.
    """

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    permitted = {"quarantined", "deleting"}

    if (
        central["state"] not in permitted
        or local["state"] not in permitted
    ):
        raise ArtworkQuarantineError(
            "Unsupported interrupted deletion state."
        )

    _verify_deletion_locations(
        central,
        require_payload=True,
    )

    if (
        central == local
        and central["state"] == "quarantined"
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
            "Conflicting deletion intent manifests."
        )

    # Always generate a new quarantine timestamp.
    # This invalidates approvals issued before deletion intent.
    replacement = dict(central)
    replacement["state"] = "quarantined"
    replacement["updated_at"] = _utc_timestamp()

    if replacement["updated_at"] in {
        central["updated_at"],
        local["updated_at"],
    }:
        raise ArtworkQuarantineError(
            "Unable to establish a fresh quarantine timestamp."
        )

    validate_quarantine_manifest(replacement)

    _replace_manifest(
        _local_manifest_path(central),
        local,
        replacement,
    )

    _verify_deletion_locations(
        replacement,
        require_payload=True,
    )

    _replace_manifest(
        _catalog_manifest_path(
            userdata_directory,
            central,
        ),
        central,
        replacement,
    )

    confirmed = load_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    if confirmed != replacement:
        raise ArtworkQuarantineError(
            "Recovered quarantine state could not be verified."
        )

    _verify_deletion_locations(
        confirmed,
        require_payload=True,
    )

    return {
        "manifest": confirmed,
        "changed": True,
        "reconciled": inconsistent,
    }

