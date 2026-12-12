"""Verified VFS artwork replacement and recovery operations.

Callers must authorize paths and persist recovery intent
before publication. The backend must distinguish missing
files from inaccessible files.

This module does not independently authorize artwork paths,
manage recovery journals or commit database transactions.
"""

import hashlib


class VFSArtworkError(RuntimeError):
    pass


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


class VFSArtworkTransaction:

    def __init__(self, backend):
        self.backend = backend

    def file_digest(self, path):

        if not self.backend.exists(path):
            return None

        return digest(self.backend.read(path))

    def require_digest(self, path, expected):

        if self.file_digest(path) != expected:
            raise VFSArtworkError(
                "Unexpected file content: " + path
            )

    def require_absent(self, path):

        if self.backend.exists(path):
            raise VFSArtworkError(
                "Destination already exists: " + path
            )

    def copy_verified(self, source, destination, expected):

        self.require_digest(source, expected)
        self.require_absent(destination)

        if self.backend.copy(source, destination) is not True:
            raise VFSArtworkError("VFS copy failed.")

        self.require_digest(destination, expected)
        self.require_digest(source, expected)

    def rename_verified(self, source, destination, expected):

        self.require_digest(source, expected)
        self.require_absent(destination)

        if self.backend.rename(source, destination) is not True:
            raise VFSArtworkError("VFS rename failed.")

        self.require_digest(destination, expected)
        self.require_absent(source)

    def delete_verified(self, path, expected):

        self.require_digest(path, expected)

        if self.backend.delete(path) is not True:
            raise VFSArtworkError("VFS deletion failed.")

        self.require_absent(path)

    def prepare(self, temporary, final, backup):

        if len({temporary, final, backup}) != 3:
            raise VFSArtworkError("Overlapping recovery paths.")

        self.require_absent(backup)

        staged_digest = self.file_digest(temporary)

        if staged_digest is None:
            raise VFSArtworkError("Missing staged artwork.")

        original_digest = self.file_digest(final)

        return {
            "temporary_path": temporary,
            "final_path": final,
            "backup_path": backup,
            "original_digest": original_digest,
            "staged_digest": staged_digest,
            "original_existed": original_digest is not None,
        }

    def publish(self, record):

        temporary = record["temporary_path"]
        final = record["final_path"]
        backup = record["backup_path"]

        original = record["original_digest"]
        staged = record["staged_digest"]

        self.require_digest(temporary, staged)
        self.require_digest(final, original)
        self.require_absent(backup)

        if record["original_existed"]:

            # Recovery intent must already be persistent.
            # Move the original into its recovery filename.
            self.rename_verified(
                final,
                backup,
                original,
            )

        self.rename_verified(
            temporary,
            final,
            staged,
        )

    def inspect(self, record):

        temporary = self.file_digest(
            record["temporary_path"]
        )

        final = self.file_digest(
            record["final_path"]
        )

        backup = self.file_digest(
            record["backup_path"]
        )

        original = record["original_digest"]
        staged = record["staged_digest"]

        if temporary not in (None, staged):
            raise VFSArtworkError(
                "Unexpected staged artwork content."
            )

        if final not in (None, original, staged):
            raise VFSArtworkError(
                "Unexpected destination artwork content."
            )

        if backup not in (None, original):
            raise VFSArtworkError(
                "Unexpected backup artwork content."
            )

        if not record["original_existed"] and backup is not None:
            raise VFSArtworkError(
                "Unexpected backup for new artwork."
            )

        return temporary, final, backup

    def rollback(self, record):

        temporary_path = record["temporary_path"]
        final_path = record["final_path"]
        backup_path = record["backup_path"]

        original = record["original_digest"]
        staged = record["staged_digest"]

        temporary, final, backup = self.inspect(record)

        if record["original_existed"]:

            if final != original:

                if backup != original:
                    raise VFSArtworkError(
                        "Original artwork recovery unavailable."
                    )

                if final is not None:
                    self.delete_verified(
                        final_path,
                        staged,
                    )

                self.rename_verified(
                    backup_path,
                    final_path,
                    original,
                )

            self.require_digest(
                final_path,
                original,
            )

            if self.backend.exists(backup_path):
                self.delete_verified(
                    backup_path,
                    original,
                )

        elif final is not None:

            self.delete_verified(
                final_path,
                staged,
            )

        if self.backend.exists(temporary_path):

            self.delete_verified(
                temporary_path,
                staged,
            )

        self.require_digest(
            final_path,
            original,
        )

        self.require_absent(temporary_path)
        self.require_absent(backup_path)

    def finalize(self, record):

        temporary, final, backup = self.inspect(record)

        if final != record["staged_digest"]:
            raise VFSArtworkError(
                "Committed artwork is unavailable."
            )

        if temporary is not None:
            raise VFSArtworkError(
                "Unexpected remaining staged artwork."
            )

        if backup is not None:

            self.delete_verified(
                record["backup_path"],
                record["original_digest"],
            )

        self.require_digest(
            record["final_path"],
            record["staged_digest"],
        )

        self.require_absent(
            record["backup_path"]
        )