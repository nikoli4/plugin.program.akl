
"""Physical artwork replacement primitives for bulk scraping.

The storage coordinator must authorize destinations, verify
ownership, and persist recovery evidence before publication.
"""

import hashlib
import os
import shutil
import tempfile
from pathlib import Path



def _is_smb_artwork_path(path):
    return (
        isinstance(path, str)
        and path.lower().startswith("smb://")
    )


def _vfs_artwork_transaction():
    from .vfs_artwork_backend import KodiVFSArtworkBackend
    from .vfs_artwork_transaction import VFSArtworkTransaction

    return VFSArtworkTransaction(KodiVFSArtworkBackend())


def _prepare_vfs_artwork_replacement(
    temporary_path,
    final_path,
    overwrite,
):
    import uuid

    from .vfs_artwork_paths import parse_smb_path, smb_identity

    if type(overwrite) is not bool:
        raise ValueError("Invalid overwrite setting.")

    if not (
        _is_smb_artwork_path(temporary_path)
        and _is_smb_artwork_path(final_path)
    ):
        raise ValueError("Mixed artwork filesystem paths.")

    temp_host, temp_parts = parse_smb_path(temporary_path)
    final_host, final_parts = parse_smb_path(final_path)

    if (
        len(temp_parts) < 2
        or len(final_parts) < 2
        or temporary_path.endswith("/")
        or final_path.endswith("/")
    ):
        raise ValueError("Expected SMB artwork files.")

    temporary_identity = smb_identity(temporary_path)
    final_identity = smb_identity(final_path)

    if (
        temporary_identity[0] != final_identity[0]
        or temporary_identity[1][:-1]
            != final_identity[1][:-1]
        or temporary_identity == final_identity
    ):
        raise ValueError("Invalid SMB artwork destination.")

    name = temp_parts[-1]

    if (
        not name.startswith("akl-artwork-")
        or name.startswith("akl-artwork-backup-")
        or not name.endswith(".tmp")
    ):
        raise ValueError("Invalid SMB staging filename.")

    if final_parts[-1].lower().startswith(
        ("akl-artwork-", ".akl-artwork-")
    ):
        raise ValueError("Reserved artwork destination.")

    backup_path = (
        final_path.rsplit("/", 1)[0]
        + "/akl-artwork-backup-"
        + uuid.uuid4().hex
        + ".tmp"
    )

    transaction = _vfs_artwork_transaction()

    record = transaction.prepare(
        temporary_path,
        final_path,
        backup_path,
    )

    if record["original_existed"] and not overwrite:
        raise FileExistsError(
            "Artwork destination already exists."
        )

    return record


def artwork_digest(path):
    digest = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)

    return digest.hexdigest()


def _regular_file(path):
    path = Path(path)

    return (
        path.is_file()
        and not path.is_symlink()
    )


def prepare_artwork_replacement(
    temporary_path,
    final_path,
    overwrite=False,
):
    """Prepare a reversible replacement without publishing it."""

    if (
        _is_smb_artwork_path(temporary_path)
        or _is_smb_artwork_path(final_path)
    ):
        return _prepare_vfs_artwork_replacement(
            temporary_path,
            final_path,
            overwrite,
        )


    temporary = Path(temporary_path)
    final = Path(final_path)

    if not isinstance(overwrite, bool):
        raise ValueError("Invalid overwrite setting.")

    if not temporary.is_absolute() or not final.is_absolute():
        raise ValueError("Artwork paths must be absolute.")

    if temporary.parent.resolve() != final.parent.resolve():
        raise ValueError("Artwork must be staged beside its destination.")

    if temporary.resolve() == final.resolve():
        raise ValueError("Temporary and final paths must differ.")

    if (
        not temporary.name.startswith(".akl-artwork-")
        or temporary.suffix != ".tmp"
        or not _regular_file(temporary)
    ):
        raise ValueError("Invalid staged artwork file.")

    if final.is_symlink():
        raise ValueError("Artwork destination is a symbolic link.")

    if not final.parent.is_dir():
        raise ValueError("Artwork destination directory is missing.")

    existed = final.exists()

    if existed and not _regular_file(final):
        raise ValueError("Artwork destination is not a regular file.")

    if existed and not overwrite:
        raise FileExistsError("Artwork overwrite is disabled.")

    new_digest = artwork_digest(temporary)
    old_digest = artwork_digest(final) if existed else None

    backup = None

    try:
        if existed:
            fd, name = tempfile.mkstemp(
                prefix=".akl-artwork-backup-",
                suffix=".tmp",
                dir=str(final.parent),
            )

            os.close(fd)
            backup = Path(name)

            shutil.copy2(final, backup)

            with backup.open("r+b") as stream:
                os.fsync(stream.fileno())

            if artwork_digest(backup) != old_digest:
                raise IOError("Artwork backup verification failed.")

            if artwork_digest(final) != old_digest:
                raise IOError("Original artwork changed during preparation.")

        return {
            "temporary_path": str(temporary),
            "final_path": str(final),
            "backup_path": str(backup) if backup else None,
            "original_digest": old_digest,
            "staged_digest": new_digest,
            "original_existed": existed,
        }

    except BaseException:
        if backup is not None:
            backup.unlink(missing_ok=True)
        raise


def publish_artwork_replacement(record):
    """Publish prepared artwork at its normal final filename."""

    if _is_smb_artwork_path(record["final_path"]):
        return _vfs_artwork_transaction().publish(record)


    temporary = Path(record["temporary_path"])
    final = Path(record["final_path"])

    if not _regular_file(temporary):
        raise IOError("Staged artwork is unavailable.")

    if artwork_digest(temporary) != record["staged_digest"]:
        raise IOError("Staged artwork changed before publication.")

    if final.is_symlink():
        raise IOError("Artwork destination changed.")

    if record["original_existed"]:
        backup = Path(record["backup_path"])

        if not _regular_file(backup):
            raise IOError("Original artwork backup is unavailable.")

        if artwork_digest(backup) != record["original_digest"]:
            raise IOError("Original artwork backup changed.")

        if (
            not _regular_file(final)
            or artwork_digest(final) != record["original_digest"]
        ):
            raise IOError("Original artwork changed before publication.")

    elif final.exists():
        raise FileExistsError("Artwork destination appeared unexpectedly.")

    os.replace(str(temporary), str(final))

    if artwork_digest(final) != record["staged_digest"]:
        raise IOError("Published artwork verification failed.")


def rollback_artwork_replacement(record):
    """Restore original artwork or remove a newly published image."""

    if _is_smb_artwork_path(record["final_path"]):
        return _vfs_artwork_transaction().rollback(record)


    temporary = Path(record["temporary_path"])
    final = Path(record["final_path"])

    backup = (
        Path(record["backup_path"])
        if record["backup_path"]
        else None
    )

    if final.is_symlink():
        raise IOError("Artwork destination changed.")

    if final.exists() and not _regular_file(final):
        raise IOError("Unexpected artwork destination type.")

    current = artwork_digest(final) if final.exists() else None

    if record["original_existed"]:
        original = record["original_digest"]

        if current != original:
            if current not in (None, record["staged_digest"]):
                raise IOError("Unexpected artwork contents; recovery required.")

            if (
                backup is None
                or not _regular_file(backup)
                or artwork_digest(backup) != original
            ):
                raise IOError("Original artwork backup is unavailable.")

            os.replace(str(backup), str(final))

            if artwork_digest(final) != original:
                raise IOError("Restored artwork verification failed.")

    elif current is not None:
        if current != record["staged_digest"]:
            raise IOError("Unexpected artwork contents; recovery required.")

        final.unlink()

    if temporary.exists():
        if (
            not _regular_file(temporary)
            or artwork_digest(temporary) != record["staged_digest"]
        ):
            raise IOError("Unexpected temporary artwork contents.")

        temporary.unlink()

    if backup is not None and backup.exists():
        if (
            not _regular_file(backup)
            or artwork_digest(backup) != record["original_digest"]
        ):
            raise IOError("Unexpected artwork backup contents.")

        backup.unlink()


def finalize_artwork_replacement(record):
    """Discard temporary backup after confirmed successful storage."""

    if _is_smb_artwork_path(record["final_path"]):
        return _vfs_artwork_transaction().finalize(record)


    final = Path(record["final_path"])
    temporary = Path(record["temporary_path"])

    if (
        not _regular_file(final)
        or artwork_digest(final) != record["staged_digest"]
    ):
        raise IOError("Published artwork cannot be verified.")

    if temporary.exists():
        raise IOError("Unexpected staged file remains after publication.")

    if record["backup_path"]:
        backup = Path(record["backup_path"])

        if backup.exists():
            if (
                not _regular_file(backup)
                or artwork_digest(backup) != record["original_digest"]
            ):
                raise IOError("Unexpected artwork backup contents.")

            backup.unlink()
