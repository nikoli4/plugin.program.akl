"""Protected physical artwork quarantine operations."""

import os

from pathlib import Path

from resources.lib.artwork_file_audit import (
    _inspect_file,
    _file_record,
    _inspect_directory,
    ARTWORK_EXTENSIONS,
)

from resources.lib.artwork_quarantine import (
    ArtworkQuarantineError,
    build_quarantine_manifest,
    validate_quarantine_manifest,
    _sha256,
)

from resources.lib.artwork_quarantine_storage import (
    prepare_quarantine_storage,
    load_quarantine_entry,
)

from resources.lib.unused_artwork_cleanup import (
    revalidate_unused_artwork_selection,
    revalidate_verified_artwork_candidate,
)


def _require_absent(path):
    """Require an unused destination, including broken links."""

    path = Path(path)

    try:
        path.lstat()
    except FileNotFoundError:
        return

    raise ArtworkQuarantineError(
        "Destination already exists: " + str(path)
    )


def _verify_artwork(path, manifest, original_identity=False):
    """Verify physical safety, size, contents and identity."""

    path = Path(path)

    status, info = _inspect_file(path)

    if status != "existing":
        raise ArtworkQuarantineError(
            "Artwork is unavailable or protected: "
            + str(path)
        )

    before = _file_record(path, info)

    if before["size"] != manifest["size"]:
        raise ArtworkQuarantineError(
            "Artwork size verification failed."
        )

    if original_identity:
        for field in ("mtime_ns", "device", "inode"):
            if before[field] != manifest[field]:
                raise ArtworkQuarantineError(
                    "Original artwork identity changed."
                )

    if _sha256(path) != manifest["sha256"]:
        raise ArtworkQuarantineError(
            "Artwork SHA256 verification failed."
        )

    status, info = _inspect_file(path)

    if (
        status != "existing"
        or _file_record(path, info) != before
    ):
        raise ArtworkQuarantineError(
            "Artwork changed during verification."
        )

    return before


def _move_without_overwrite(source, destination):
    """Use Windows rename semantics without replacing files."""

    source = Path(source)
    destination = Path(destination)

    if os.name != "nt":
        raise ArtworkQuarantineError(
            "Physical quarantine currently requires Windows."
        )

    for directory in (source.parent, destination.parent):
        if _inspect_directory(directory) != "accessible":
            raise ArtworkQuarantineError(
                "Artwork directory is unavailable or protected."
            )

    status, info = _inspect_file(source)

    if status != "existing":
        raise ArtworkQuarantineError(
            "Artwork source is unavailable or protected."
        )

    _require_absent(destination)

    if info.st_dev != destination.parent.stat().st_dev:
        raise ArtworkQuarantineError(
            "Cross-volume quarantine movement is not permitted."
        )

    # On Windows, os.rename raises FileExistsError if
    # the destination already exists. Never use os.replace
    # for artwork movement.
    os.rename(source, destination)


def quarantine_approved_artwork(
    connection,
    userdata_directory,
    approved_record,
    additional_directories=None,
    translate=None,
    _verified_batch_record=None,
):
    """Move one approved file under a reserved DB transaction.

    The caller must hold AKL's maintenance/recovery guard
    and a BEGIN IMMEDIATE transaction with foreign keys on.

    Prepared recovery manifests remain intact after movement.
    Lifecycle finalization is performed separately.
    """

    if os.name != "nt":
        raise ArtworkQuarantineError(
            "Physical quarantine currently requires Windows."
        )

    if not connection.in_transaction:
        raise ArtworkQuarantineError(
            "An active maintenance transaction is required."
        )

    if connection.execute(
        "PRAGMA foreign_keys"
    ).fetchone()[0] != 1:
        raise ArtworkQuarantineError(
            "Foreign key enforcement is required."
        )

    def validate_selection():

        if _verified_batch_record is None:
            return revalidate_unused_artwork_selection(
                connection,
                [approved_record],
                additional_directories=additional_directories,
                translate=translate,
            )

        return revalidate_verified_artwork_candidate(
            connection,
            approved_record,
            _verified_batch_record,
            translate=translate,
        )

    approved = validate_selection()

    if len(approved) != 1:
        raise ArtworkQuarantineError(
            "Artwork approval could not be verified."
        )

    manifest = build_quarantine_manifest(approved[0])

    directory = validate_quarantine_manifest(manifest)

    original = Path(manifest["original_path"])
    payload = Path(manifest["quarantine_path"])

    if (
        original.suffix.lower() not in ARTWORK_EXTENSIONS
        or original.name.casefold().startswith(".akl-")
    ):
        raise ArtworkQuarantineError(
            "Unsupported artwork cleanup target."
        )

    prepare_quarantine_storage(
        userdata_directory,
        manifest,
    )

    if load_quarantine_entry(
        userdata_directory,
        manifest["entry_id"],
    ) != manifest:
        raise ArtworkQuarantineError(
            "Recovery manifest verification failed."
        )

    # Revalidate ownership after manifest preparation.
    confirmed = validate_selection()

    if confirmed != approved:
        raise ArtworkQuarantineError(
            "Artwork approval changed during preparation."
        )

    _verify_artwork(
        original,
        manifest,
        original_identity=True,
    )

    if _inspect_directory(directory) != "accessible":
        raise ArtworkQuarantineError(
            "Quarantine entry directory is protected."
        )

    _move_without_overwrite(original, payload)

    # If verification fails after movement, retain the
    # payload and both manifests for recovery.
    _verify_artwork(
        payload,
        manifest,
        original_identity=True,
    )

    _require_absent(original)

    return {
        "entry_id": manifest["entry_id"],
        "manifest": manifest,
        "physical_move_verified": True,
        "lifecycle_finalized": False,
        "size": manifest["size"],
    }
