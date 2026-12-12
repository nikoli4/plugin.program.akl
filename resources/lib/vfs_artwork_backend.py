"""Kodi SMB filesystem backend for artwork transactions.

Path authorization and persistent recovery are the caller's
responsibility. Original logical paths are retained for VFS
operations.

Kodi VFS cannot conclusively distinguish every network failure
from a missing file. Inconsistent observations raise an error
rather than allowing destructive recovery operations.
"""

from .vfs_artwork_paths import parse_smb_path, smb_identity
from .vfs_artwork_transaction import VFSArtworkError


class KodiVFSArtworkBackend:

    def __init__(self, vfs=None):

        if vfs is None:
            import xbmcvfs
            vfs = xbmcvfs

        self.vfs = vfs

    def _location(self, path):

        try:
            host, parts = parse_smb_path(path)
        except ValueError as exc:
            raise VFSArtworkError(
                "Invalid SMB artwork path."
            ) from exc

        if len(parts) < 2 or path.endswith("/"):
            raise VFSArtworkError(
                "Expected an SMB file path."
            )

        parent = path.rsplit("/", 1)[0] + "/"

        return parent, parts[-1]

    def _inventory(self, parent):

        if not self.vfs.exists(parent):
            raise VFSArtworkError(
                "SMB artwork directory unavailable."
            )

        directories, files = self.vfs.listdir(parent)

        if not self.vfs.exists(parent):
            raise VFSArtworkError(
                "SMB artwork directory became unavailable."
            )

        return directories, files

    def exists(self, path):

        parent, filename = self._location(path)

        directories, files = self._inventory(parent)

        expected = filename.casefold()

        directory_matches = [
            name for name in directories
            if name.casefold() == expected
        ]

        file_matches = [
            name for name in files
            if name.casefold() == expected
        ]

        if directory_matches:
            raise VFSArtworkError(
                "Artwork path identifies a directory."
            )

        if len(file_matches) > 1:
            raise VFSArtworkError(
                "Ambiguous SMB artwork filename."
            )

        listed = bool(file_matches)
        exists = self.vfs.exists(path)

        if listed != exists:
            raise VFSArtworkError(
                "SMB existence and directory listing disagree."
            )

        if not listed:

            # Confirm an apparently absent file with a second
            # directory observation before accepting absence.

            directories, files = self._inventory(parent)

            if any(
                name.casefold() == expected
                for name in directories + files
            ):
                raise VFSArtworkError(
                    "SMB artwork inventory changed."
                )

            if self.vfs.exists(path):
                raise VFSArtworkError(
                    "SMB artwork existence changed."
                )

        return listed

    def read(self, path):

        if not self.exists(path):
            raise VFSArtworkError(
                "SMB artwork file missing."
            )

        handle = self.vfs.File(path)

        try:

            expected_size = handle.size()

            if expected_size < 0:
                raise VFSArtworkError(
                    "Invalid SMB artwork size."
                )

            payload = bytes(handle.readBytes())

            if len(payload) != expected_size:
                raise VFSArtworkError(
                    "Incomplete SMB artwork read."
                )

            if handle.size() != expected_size:
                raise VFSArtworkError(
                    "SMB artwork size changed during read."
                )

        finally:
            handle.close()

        if not self.exists(path):
            raise VFSArtworkError(
                "SMB artwork disappeared during read."
            )

        return payload

    def _validate_pair(self, source, destination):

        self._location(source)
        self._location(destination)

        source_identity = smb_identity(source)
        destination_identity = smb_identity(destination)

        if source_identity == destination_identity:
            raise VFSArtworkError(
                "Overlapping SMB artwork paths."
            )

        source_host, source_parts = source_identity
        destination_host, destination_parts = destination_identity

        if (
            source_host != destination_host
            or source_parts[:-1] != destination_parts[:-1]
        ):
            raise VFSArtworkError(
                "SMB transaction paths must share a directory."
            )

        if not self.exists(source):
            raise VFSArtworkError(
                "SMB operation source missing."
            )

        if self.exists(destination):
            raise VFSArtworkError(
                "SMB operation destination already exists."
            )

    def copy(self, source, destination):

        self._validate_pair(source, destination)

        return self.vfs.copy(source, destination) is True

    def rename(self, source, destination):

        self._validate_pair(source, destination)

        return self.vfs.rename(source, destination) is True

    def delete(self, path):

        if not self.exists(path):
            raise VFSArtworkError(
                "SMB deletion target missing."
            )

        return self.vfs.delete(path) is True