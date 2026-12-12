"""Conservative, read-only detection of missing ROM files."""

import os
import re
import stat
from urllib.parse import urlsplit

PRESENT = "present"
MISSING = "missing"
UNAVAILABLE = "unavailable"
UNSUPPORTED = "unsupported"


def _path_kind(path):
    if not isinstance(path, str) or not path.strip():
        return None

    if any(ord(char) < 32 for char in path):
        return None

    if path.lower().startswith("smb://"):
        try:
            parts = urlsplit(path)
            segments = [
                item for item in parts.path.split("/") if item
            ]

            if (
                parts.hostname
                and len(segments) >= 2
                and not parts.query
                and not parts.fragment
                and not any(
                    item in (".", "..") for item in segments
                )
            ):
                return "smb"

        except ValueError:
            pass

        return None

    if "://" in path:
        return None

    if path.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
        return None

    if os.path.isabs(path):
        return "local"

    return None


def _local_directory_accessible(path):
    try:
        info = os.stat(path)

        if not stat.S_ISDIR(info.st_mode):
            return False

        with os.scandir(path) as entries:
            next(entries, None)

        return True

    except (OSError, ValueError):
        return False


def _check_local(path, source_root=None):
    try:
        os.stat(path)
        return PRESENT

    except FileNotFoundError as exc:
        # Windows network and device errors must not be
        # interpreted as ordinary missing files.
        if getattr(exc, "winerror", None) not in (
            None, 2, 3
        ):
            return UNAVAILABLE

    except (OSError, ValueError):
        return UNAVAILABLE

    parent = os.path.dirname(path)

    if not parent:
        return UNAVAILABLE

    if source_root:
        try:
            root = os.path.normcase(
                os.path.abspath(source_root)
            )

            target = os.path.normcase(
                os.path.abspath(path)
            )

            if os.path.commonpath(
                [root, target]
            ) != root:
                return UNAVAILABLE

            if not _local_directory_accessible(root):
                return UNAVAILABLE

        except (OSError, ValueError):
            return UNAVAILABLE

    if not _local_directory_accessible(parent):
        return UNAVAILABLE

    # Recheck after confirming directory access.
    try:
        os.stat(path)
        return PRESENT

    except FileNotFoundError as exc:
        if getattr(exc, "winerror", None) not in (
            None, 2, 3
        ):
            return UNAVAILABLE

        return MISSING

    except (OSError, ValueError):
        return UNAVAILABLE


def _smb_directory_listing(path, vfs):
    directory = path.rstrip("/") + "/"

    if not vfs.exists(directory):
        return None

    directories, files = vfs.listdir(directory)

    if not isinstance(directories, (list, tuple)):
        return None

    if not isinstance(files, (list, tuple)):
        return None

    # Kodi VFS can return empty results when access fails.
    # Require positive evidence before trusting the listing.
    if not directories and not files:
        return None

    return directories, files


def _check_smb(path, source_root, vfs):
    if vfs is None:
        return UNAVAILABLE

    try:
        if vfs.exists(path):
            return PRESENT

        parent, separator, filename = path.rpartition("/")

        if not separator or not filename:
            return UNSUPPORTED

        if source_root:
            root = source_root.rstrip("/") + "/"

            if not path.casefold().startswith(
                root.casefold()
            ):
                return UNAVAILABLE

            if _smb_directory_listing(root, vfs) is None:
                return UNAVAILABLE

        listing = _smb_directory_listing(parent, vfs)

        if listing is None:
            return UNAVAILABLE

        directories, files = listing

        names = {
            name.casefold()
            for name in (*directories, *files)
            if isinstance(name, str)
        }

        if filename.casefold() in names:
            return PRESENT

        if vfs.exists(path):
            return PRESENT

        if not vfs.exists(parent.rstrip("/") + "/"):
            return UNAVAILABLE

        return MISSING

    except Exception:
        return UNAVAILABLE


def classify_rom_file(path, source_root=None, vfs=None):
    """Classify a file without modifying files or the database."""

    kind = _path_kind(path)

    if kind is None:
        return UNSUPPORTED

    if source_root:
        if _path_kind(source_root) != kind:
            return UNAVAILABLE

    if kind == "local":
        return _check_local(path, source_root)

    if kind == "smb":
        return _check_smb(path, source_root, vfs)

    return UNSUPPORTED