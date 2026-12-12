"""Read-only quarantine recovery inventory and safe reconciliation."""

from pathlib import Path

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
)

from resources.lib.artwork_quarantine_storage import (
    list_quarantine_catalog,
    _require_directory,
)

from resources.lib.artwork_quarantine_lifecycle import (
    _load_manifest_pair,
    finalize_quarantined_artwork,
)

from resources.lib.artwork_quarantine_restore import (
    finalize_restored_artwork,
    _path_exists,
)

from resources.lib.artwork_quarantine_operations import (
    _verify_artwork,
)


RECOVERABLE_STATUSES = frozenset({
    "pending_quarantine",
    "pending_restoration",
})


def _result(manifest, status, reason=""):
    """Build a consistent recovery inventory record."""

    return {
        "entry_id": manifest["entry_id"],
        "manifest": dict(manifest),
        "status": status,
        "reason": reason,
        "reconcilable": status in RECOVERABLE_STATUSES,
        "restorable": status == "quarantined",
        "deletion_candidate": status == "quarantined",
        "size": manifest["size"],
    }


def _inspect_quarantine_entry_legacy(
    userdata_directory,
    entry_id,
):
    """Classify one entry without changing files or manifests."""

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    states = {
        central["state"],
        local["state"],
    }

    if (
        central["state"] == local["state"]
        and central != local
    ):
        return _result(
            central,
            "protected",
            "Conflicting manifests in the same lifecycle state.",
        )

    original = Path(central["original_path"])
    payload = Path(central["quarantine_path"])

    try:
        _require_directory(original.parent)
        _require_directory(payload.parent)

        original_exists = _path_exists(original)
        payload_exists = _path_exists(payload)

    except (OSError, ArtworkQuarantineError) as exc:
        return _result(
            central,
            "protected",
            "Storage unavailable or protected: " + str(exc),
        )

    # Completed history is not eligible for physical cleanup.
    # Original artwork may legitimately change after restoration.
    if central == local and states == {"restored"}:

        if payload_exists:
            return _result(
                central,
                "protected",
                "Unexpected payload in restored entry.",
            )

        return _result(central, "restored")

    if central == local and states == {"deleted"}:

        if payload_exists:
            return _result(
                central,
                "protected",
                "Unexpected payload in deleted entry.",
            )

        return _result(central, "deleted")

    if original_exists and payload_exists:
        return _result(
            central,
            "protected",
            "Both original and quarantine payload exist.",
        )

    if not original_exists and not payload_exists:
        return _result(
            central,
            "protected",
            "Neither original nor payload could be located.",
        )

    try:

        if payload_exists:

            _verify_artwork(
                payload,
                central,
                original_identity=True,
            )

            if states == {"quarantined"}:
                return _result(
                    central,
                    "quarantined",
                )

            if states in (
                {"prepared"},
                {"prepared", "quarantined"},
            ):
                return _result(
                    central,
                    "pending_quarantine",
                )

        if original_exists:

            _verify_artwork(
                original,
                central,
                original_identity=True,
            )

            if states == {"prepared"}:
                return _result(
                    central,
                    "prepared_unmoved",
                    "Original artwork remains in place.",
                )

            if states in (
                {"quarantined"},
                {"quarantined", "restored"},
            ):
                return _result(
                    central,
                    "pending_restoration",
                )

    except (OSError, ArtworkQuarantineError) as exc:
        return _result(
            central,
            "protected",
            "Artwork verification failed: " + str(exc),
        )

    return _result(
        central,
        "protected",
        "Unsupported or conflicting recovery state.",
    )


def build_quarantine_recovery_inventory(
    userdata_directory,
):
    """Build a fresh, read-only recovery inventory."""

    catalog = list_quarantine_catalog(
        userdata_directory
    )

    entries = []
    issues = list(catalog["issues"])

    for item in catalog["entries"]:

        manifest = item["manifest"]

        try:
            record = inspect_quarantine_entry(
                userdata_directory,
                manifest["entry_id"],
            )

        except (
            OSError,
            ArtworkQuarantineError,
            ValueError,
            TypeError,
        ) as exc:

            record = _result(
                manifest,
                "protected",
                "Recovery information unavailable: "
                + str(exc),
            )

        entries.append(record)

    entries.sort(
        key=lambda record: (
            record["manifest"]["original_path"].casefold(),
            record["entry_id"],
        )
    )

    counts = {}

    for record in entries:

        status = record["status"]

        counts[status] = counts.get(status, 0) + 1

    quarantined = [
        record
        for record in entries
        if record["status"] == "quarantined"
    ]

    pending = [
        record
        for record in entries
        if record["reconcilable"]
    ]

    protected = [
        record
        for record in entries
        if record["status"] == "protected"
    ]

    return {
        "entries": entries,
        "issues": issues,
        "counts": counts,
        "quarantined": quarantined,
        "pending": pending,
        "protected": protected,
        "quarantined_count": len(quarantined),
        "quarantined_bytes": sum(
            record["size"]
            for record in quarantined
        ),
        "pending_count": len(pending),
        "protected_count": len(protected),
    }


def _reconcile_quarantine_entry_legacy(
    userdata_directory,
    entry_id,
):
    """Reconcile a verified interrupted lifecycle operation.

    Caller must hold AKL's maintenance/recovery guard.

    This function never moves or deletes artwork.
    """

    record = inspect_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    status = record["status"]

    if status == "pending_quarantine":

        result = finalize_quarantined_artwork(
            userdata_directory,
            entry_id,
        )

    elif status == "pending_restoration":

        result = finalize_restored_artwork(
            userdata_directory,
            entry_id,
        )

    elif status in (
        "quarantined",
        "restored",
        "deleted",
    ):

        return {
            "entry_id": entry_id,
            "previous_status": status,
            "status": status,
            "changed": False,
            "manifest": record["manifest"],
        }

    else:

        raise ArtworkQuarantineError(
            "Entry is not eligible for reconciliation: "
            + status
            + ". "
            + record["reason"]
        )

    confirmed = inspect_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    expected_status = (
        "quarantined"
        if status == "pending_quarantine"
        else "restored"
    )

    if confirmed["status"] != expected_status:
        raise ArtworkQuarantineError(
            "Reconciled recovery state could not be verified."
        )

    return {
        "entry_id": entry_id,
        "previous_status": status,
        "status": confirmed["status"],
        "changed": result["changed"],
        "manifest": confirmed["manifest"],
    }


# Extend recovery eligibility without changing the existing
# quarantine and restoration classifications.

RECOVERABLE_STATUSES = RECOVERABLE_STATUSES.union({
    "pending_deletion_cancel",
    "pending_deletion_finalize",
})


def _inspect_deletion_recovery(central, local):
    """Classify interrupted deletion without modifying storage."""

    states = {
        central["state"],
        local["state"],
    }

    if (
        central["state"] == local["state"]
        and central != local
    ):
        return _result(
            central,
            "protected",
            "Conflicting deletion lifecycle manifests.",
        )

    original = Path(central["original_path"])
    payload = Path(central["quarantine_path"])

    try:

        _require_directory(original.parent)
        _require_directory(payload.parent)

        original_exists = _path_exists(original)
        payload_exists = _path_exists(payload)

        if original_exists:

            return _result(
                central,
                "protected",
                "Original artwork location is occupied.",
            )

        if payload_exists:

            if not states.issubset({
                "quarantined",
                "deleting",
            }):
                return _result(
                    central,
                    "protected",
                    "Unexpected payload after deletion receipt.",
                )

            _verify_artwork(
                payload,
                central,
                original_identity=True,
            )

            return _result(
                central,
                "pending_deletion_cancel",
                "Interrupted deletion can return to quarantine.",
            )

        # A partial intent is not sufficient evidence
        # to finalize an absent physical payload.
        if states in (
            {"deleting"},
            {"deleting", "deleted"},
        ):

            return _result(
                central,
                "pending_deletion_finalize",
                "Recorded deletion requires receipt finalization.",
            )

        return _result(
            central,
            "protected",
            "Missing artwork without complete deletion intent.",
        )

    except (
        OSError,
        ArtworkQuarantineError,
    ) as exc:

        return _result(
            central,
            "protected",
            "Deletion recovery verification failed: "
            + str(exc),
        )


def inspect_quarantine_entry(
    userdata_directory,
    entry_id,
):
    """Inspect all supported quarantine lifecycle states."""

    central, local = _load_manifest_pair(
        userdata_directory,
        entry_id,
    )

    states = {
        central["state"],
        local["state"],
    }

    if "deleting" in states:

        return _inspect_deletion_recovery(
            central,
            local,
        )

    return _inspect_quarantine_entry_legacy(
        userdata_directory,
        entry_id,
    )


def reconcile_quarantine_entry(
    userdata_directory,
    entry_id,
):
    """Reconcile interrupted operations without deleting artwork.

    Caller must hold the maintenance/recovery guard.
    """

    before = inspect_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    previous_status = before["status"]

    if previous_status not in {
        "pending_deletion_cancel",
        "pending_deletion_finalize",
    }:

        return _reconcile_quarantine_entry_legacy(
            userdata_directory,
            entry_id,
        )

    # Local imports avoid circular module dependencies.
    from resources.lib.artwork_quarantine_delete import (
        cancel_interrupted_deletion,
        finalize_deleted_artwork,
    )

    if previous_status == "pending_deletion_cancel":

        result = cancel_interrupted_deletion(
            userdata_directory,
            entry_id,
        )

        expected_status = "quarantined"

    else:

        result = finalize_deleted_artwork(
            userdata_directory,
            entry_id,
        )

        expected_status = "deleted"

    after = inspect_quarantine_entry(
        userdata_directory,
        entry_id,
    )

    if after["status"] != expected_status:

        raise ArtworkQuarantineError(
            "Deletion recovery state verification failed."
        )

    return {
        "entry_id": entry_id,
        "previous_status": previous_status,
        "status": after["status"],
        "changed": result["changed"],
        "manifest": after["manifest"],
    }

