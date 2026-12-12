"""Verified post-commit NFO publication through Kodi SMB VFS.

NFO exports are independent of committed database transactions.
Failed publication attempts restore the original where possible.
Uncertain recovery files are retained for manual inspection.
"""

import os
import uuid
import xml.etree.ElementTree as ET

from .vfs_artwork_paths import (
    parse_smb_path,
    smb_identity,
    unc_identity,
)

from .vfs_artwork_backend import KodiVFSArtworkBackend

from .vfs_artwork_transaction import (
    VFSArtworkTransaction,
    digest,
)


def is_smb_nfo_path(path):
    return (
        isinstance(path, str)
        and path.lower().startswith("smb://")
    )


def validate_smb_nfo_path(path):
    host, parts = parse_smb_path(path)

    if len(parts) < 2 or path.endswith("/"):
        raise ValueError("Expected SMB NFO file path.")

    filename = parts[-1].casefold()

    if not filename.endswith(".nfo"):
        raise ValueError("Invalid SMB NFO extension.")

    if filename.startswith(("akl-nfo-", ".akl-nfo-")):
        raise ValueError("Reserved SMB NFO filename.")

    return path


def nfo_destination_identity(path):
    """Detect duplicate native, SMB and equivalent UNC paths."""

    if is_smb_nfo_path(path):
        validate_smb_nfo_path(path)
        return ("network", smb_identity(path))

    normalized = os.path.normcase(os.path.realpath(path))

    if normalized.startswith(("\\\\", "//")):
        return ("network", unc_identity(normalized))

    return ("native", normalized)


def publish_smb_nfo(path, payload, backend=None):
    """Return cleanup warnings after verified NFO publication."""

    validate_smb_nfo_path(path)

    if not isinstance(payload, bytes):
        raise ValueError("Invalid NFO payload.")

    if ET.fromstring(payload).tag != "ROM":
        raise ValueError("Invalid ROM NFO document.")

    if backend is None:
        backend = KodiVFSArtworkBackend()

    transaction = VFSArtworkTransaction(backend)

    parent = path.rsplit("/", 1)[0] + "/"
    token = uuid.uuid4().hex

    temporary = parent + "akl-nfo-" + token + ".tmp"

    backup = (
        parent + "akl-nfo-backup-" + token + ".tmp"
    )

    expected_digest = digest(payload)

    record = None
    transfer_started = False
    publication_started = False

    warnings = []

    transaction.require_absent(temporary)
    transaction.require_absent(backup)

    # Observe the original before staging any replacement.
    original_digest = transaction.file_digest(path)

    try:
        transfer_started = True

        handle = backend.vfs.File(temporary, "w")

        try:
            written = handle.write(bytearray(payload))
        finally:
            handle.close()

        if written is not True:
            raise IOError("SMB NFO write failed.")

        verified = backend.read(temporary)

        if verified != payload:
            raise IOError("SMB NFO verification failed.")

        if ET.fromstring(verified).tag != "ROM":
            raise ValueError("Invalid staged NFO.")

        record = transaction.prepare(
            temporary,
            path,
            backup,
        )

        if record["original_digest"] != original_digest:
            raise IOError("Original NFO changed during staging.")

        if record["staged_digest"] != expected_digest:
            raise IOError("Staged NFO changed before publication.")

        publication_started = True

        transaction.publish(record)

    except Exception as exc:

        try:
            if publication_started:

                transaction.rollback(record)

            elif transfer_started:

                # Do not delete uncertain or unexpected content.
                observed = transaction.file_digest(temporary)

                if observed == expected_digest:
                    transaction.delete_verified(
                        temporary,
                        expected_digest,
                    )

                elif observed is not None:
                    raise IOError(
                        "Unverified temporary NFO retained."
                    )

        except Exception as recovery_error:

            raise IOError(
                "SMB NFO publication failed; recovery incomplete. "
                "Temporary: {}; backup: {}; recovery error: {}"
                .format(
                    temporary,
                    backup,
                    type(recovery_error).__name__,
                )
            ) from exc

        raise

    # Publication succeeded. Cleanup failure must not roll back
    # the verified replacement or invalidate database storage.
    try:
        transaction.finalize(record)

    except Exception as exc:

        warnings.append(
            "SMB NFO published; cleanup incomplete for {}. "
            "Backup: {}; error: {}".format(
                path,
                backup,
                type(exc).__name__,
            )
        )

    return warnings
