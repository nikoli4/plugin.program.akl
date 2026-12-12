"""Verified quarantine lifecycle transitions and reconciliation."""

import os
import uuid

from pathlib import Path

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
    validate_quarantine_manifest,
    serialize_quarantine_manifest,
    _utc_timestamp,
    _validate_entry_id,
)

from resources.lib.artwork_quarantine_storage import (
    _catalog_directory,
    _catalog_manifest_path,
    _local_manifest_path,
    _require_directory,
    _read_manifest,
    _write_exclusive,
    load_quarantine_entry,
)

from resources.lib.artwork_quarantine_operations import (
    _verify_artwork,
    _require_absent,
)


def _immutable_fields(manifest):
    """Return fields that must never change during a transition."""

    validate_quarantine_manifest(manifest)

    return {
        key: value
        for key, value in manifest.items()
        if key not in ("state", "updated_at")
    }


def _load_manifest_pair(userdata_directory, entry_id):
    """Load both copies, allowing an interrupted state transition."""

    entry_id = _validate_entry_id(entry_id)

    central_path = (
        _catalog_directory(userdata_directory)
        / (entry_id + ".json")
    )

    central = _read_manifest(central_path)

    if central["entry_id"] != entry_id:
        raise ArtworkQuarantineError(
            "Catalog entry identifier mismatch."
        )

    local_path = _local_manifest_path(central)
    local = _read_manifest(local_path)

    if _immutable_fields(central) != _immutable_fields(local):
        raise ArtworkQuarantineError(
            "Recovery manifests disagree on immutable fields."
        )

    return central, local


def _replace_manifest(path, expected, replacement):
    """Replace only a verified recovery manifest.

    Temporary recovery files are retained if an update fails.
    Artwork payloads are never modified by this function.
    """

    path = Path(path)

    if (
        _immutable_fields(expected)
        != _immutable_fields(replacement)
    ):
        raise ArtworkQuarantineError(
            "Immutable recovery information cannot change."
        )

    _require_directory(path.parent)

    if _read_manifest(path) != expected:
        raise ArtworkQuarantineError(
            "Recovery manifest changed before update."
        )

    temporary = path.parent / (
        ".akl-manifest-"
        + uuid.uuid4().hex
        + ".tmp"
    )

    _write_exclusive(
        temporary,
        serialize_quarantine_manifest(replacement),
    )

    if _read_manifest(temporary) != replacement:
        raise ArtworkQuarantineError(
            "Temporary recovery manifest verification failed."
        )

    if _read_manifest(path) != expected:
        raise ArtworkQuarantineError(
            "Recovery manifest changed during update."
        )

    # Replacement is restricted to the verified manifest.
    # Never use this operation for artwork payloads.
    os.replace(temporary, path)

    if _read_manifest(path) != replacement:
        raise ArtworkQuarantineError(
            "Published recovery manifest verification failed."
        )


def _verify_quarantined_payload(manifest):
    """Verify that physical movement completed successfully."""

    validate_quarantine_manifest(manifest)

    original = Path(manifest["original_path"])
    payload = Path(manifest["quarantine_path"])

    _require_absent(original)

    return _verify_artwork(
        payload,
        manifest,
        original_identity=True,
    )


def finalize_quarantined_artwork(
    userdata_directory,
    entry_id,
):
    """Finalize or reconcile a completed quarantine movement.

    Caller must hold AKL's maintenance/recovery guard.

    Only prepared-to-quarantined transitions are supported
    here. Restoration and deletion use separate operations.
    """

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    permitted = {"prepared", "quarantined"}

    if (
        central["state"] not in permitted
        or local["state"] not in permitted
    ):
        raise ArtworkQuarantineError(
            "Unsupported quarantine lifecycle transition."
        )

    # Never infer successful movement from manifest state alone.
    _verify_quarantined_payload(central)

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
        central["state"] == "quarantined"
        and local["state"] == "quarantined"
        and central != local
    ):
        raise ArtworkQuarantineError(
            "Conflicting finalized recovery manifests."
        )

    if central["state"] == "quarantined":
        replacement = dict(central)

    elif local["state"] == "quarantined":
        replacement = dict(local)

    else:
        if central != local:
            raise ArtworkQuarantineError(
                "Conflicting prepared recovery manifests."
            )

        replacement = dict(central)
        replacement["state"] = "quarantined"
        replacement["updated_at"] = _utc_timestamp()

    validate_quarantine_manifest(replacement)

    local_path = _local_manifest_path(central)

    central_path = _catalog_manifest_path(
        userdata_directory,
        central,
    )

    # Publish the local recovery copy first. The central
    # catalog remains discoverable if publication stops.
    if local != replacement:
        _replace_manifest(
            local_path,
            local,
            replacement,
        )

    # Verify the physical payload again before publishing
    # the final central catalog state.
    _verify_quarantined_payload(replacement)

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
            "Final recovery manifest verification failed."
        )

    return {
        "manifest": confirmed,
        "changed": True,
        "reconciled": inconsistent,
    }
