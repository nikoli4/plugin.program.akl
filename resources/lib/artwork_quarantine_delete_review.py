"""Read-only approval engine for permanent artwork deletion."""

from pathlib import Path

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
)

from resources.lib.artwork_quarantine_recovery import (
    build_quarantine_recovery_inventory,
    inspect_quarantine_entry,
)

from resources.lib.artwork_quarantine_storage import (
    _require_directory,
)

from resources.lib.artwork_quarantine_operations import (
    _require_absent,
    _verify_artwork,
)

from resources.lib.artwork_file_audit import (
    ARTWORK_EXTENSIONS,
    _local_path,
)

from resources.lib.unused_artwork_cleanup import (
    _verify_connection,
    _ArtworkReferenceIndex,
)


def _build_deletion_candidate(
    record,
    reference_index,
):
    """Validate physical and database deletion eligibility."""

    if record["status"] != "quarantined":
        raise ArtworkQuarantineError(
            "Entry is not in finalized quarantine."
        )

    if not record["deletion_candidate"]:
        raise ArtworkQuarantineError(
            "Entry is not a deletion candidate."
        )

    manifest = record["manifest"]

    original = _local_path(
        manifest["original_path"]
    )

    payload = _local_path(
        manifest["quarantine_path"]
    )

    if original is None or payload is None:
        raise ArtworkQuarantineError(
            "Unsupported artwork location."
        )

    if (
        original.suffix.lower() not in ARTWORK_EXTENSIONS
        or original.name.lower().startswith(".akl-")
    ):
        raise ArtworkQuarantineError(
            "Original file is not eligible artwork."
        )

    _require_directory(original.parent)
    _require_directory(payload.parent)

    _require_absent(original)

    _verify_artwork(
        payload,
        manifest,
        original_identity=True,
    )

    original_ids = reference_index.reference_ids(
        str(original)
    )

    payload_ids = reference_index.reference_ids(
        str(payload)
    )

    # No database asset should reference the internal
    # quarantine payload, even if currently unassociated.
    if payload_ids:
        raise ArtworkQuarantineError(
            "Quarantine payload has database references."
        )

    active_ids = sorted(
        set(original_ids)
        .intersection(reference_index.owned_ids)
    )

    if active_ids:
        raise ArtworkQuarantineError(
            "Original artwork is now actively referenced."
        )

    return {
        "entry_id": manifest["entry_id"],
        "manifest": dict(manifest),
        "original_path": str(original),
        "quarantine_path": str(payload),
        "size": manifest["size"],
        "original_asset_ids": sorted(original_ids),
        "payload_asset_ids": sorted(payload_ids),
    }


def build_permanent_deletion_review(
    connection,
    userdata_directory,
    translate=None,
):
    """Build a fresh, read-only permanent deletion review."""

    _verify_connection(connection)

    reference_index = _ArtworkReferenceIndex(
        connection,
        translate,
    )

    inventory = build_quarantine_recovery_inventory(
        userdata_directory
    )

    candidates = []
    excluded = []

    for record in inventory["entries"]:

        if record["status"] in {
            "restored",
            "deleted",
        }:
            continue

        if record["status"] != "quarantined":

            excluded.append({
                "entry_id": record["entry_id"],
                "original_path": record[
                    "manifest"
                ]["original_path"],
                "status": record["status"],
                "reason": (
                    record["reason"]
                    or "Recovery must be resolved first."
                ),
            })

            continue

        try:

            candidate = _build_deletion_candidate(
                record,
                reference_index,
            )

        except (
            ArtworkQuarantineError,
            OSError,
            ValueError,
        ) as exc:

            excluded.append({
                "entry_id": record["entry_id"],
                "original_path": record[
                    "manifest"
                ]["original_path"],
                "status": "protected",
                "reason": str(exc),
            })

            continue

        candidates.append(candidate)

    candidates.sort(
        key=lambda record: (
            record["original_path"].casefold(),
            record["entry_id"],
        )
    )

    return {
        "candidates": candidates,
        "excluded": excluded,
        "issues": list(inventory["issues"]),
        "candidate_count": len(candidates),
        "excluded_count": len(excluded),
        "candidate_bytes": sum(
            record["size"]
            for record in candidates
        ),
    }


def revalidate_permanent_deletion_selection(
    connection,
    userdata_directory,
    approved_records,
    translate=None,
):
    """Revalidate exact approved records against current state.

    The caller must hold the maintenance guard and a database
    write reservation before performing permanent deletion.

    This function does not delete files or update manifests.
    """

    _verify_connection(connection)

    approved = list(approved_records)

    if not approved:
        return []

    seen = set()

    for record in approved:

        if not isinstance(record, dict):
            raise ArtworkQuarantineError(
                "Invalid deletion approval record."
            )

        entry_id = record.get("entry_id")

        if (
            not isinstance(entry_id, str)
            or not entry_id
        ):
            raise ArtworkQuarantineError(
                "Invalid approved recovery entry ID."
            )

        if entry_id in seen:
            raise ArtworkQuarantineError(
                "Duplicate deletion approval."
            )

        seen.add(entry_id)

    reference_index = _ArtworkReferenceIndex(
        connection,
        translate,
    )

    verified = []

    for approved_record in approved:

        record = inspect_quarantine_entry(
            userdata_directory,
            approved_record["entry_id"],
        )

        current = _build_deletion_candidate(
            record,
            reference_index,
        )

        if current != approved_record:
            raise ArtworkQuarantineError(
                "Deletion approval is stale: "
                + current["original_path"]
            )

        verified.append(current)

    return verified
