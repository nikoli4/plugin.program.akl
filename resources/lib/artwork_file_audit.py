"""Read-only physical artwork inventory for library maintenance."""

import os
import stat

from collections import defaultdict
from pathlib import Path

from resources.lib.dead_rom_detection import (
    classify_rom_file,
    MISSING,
)


ARTWORK_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".webp", ".tbn", ".mp4", ".mkv", ".avi",
    ".mov", ".webm", ".m4v", ".pdf",
})


def _local_path(value):
    if not isinstance(value, str) or not value.strip():
        return None

    if any(ord(c) < 32 for c in value):
        return None

    if "://" in value:
        return None

    if value.startswith(("\\\\?\\", "\\\\.\\")):
        return None

    path = Path(value)

    if not path.is_absolute():
        return None

    if ".." in path.parts:
        return None

    return path


def _path_key(path):
    return os.path.normcase(
        os.path.normpath(str(path))
    )


def _is_reparse(info):
    return bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _protected_path(path):
    for component in (path, *path.parents):
        info = component.lstat()

        if stat.S_ISLNK(info.st_mode) or _is_reparse(info):
            return True

    return False


def _inspect_file(path):
    try:
        info = path.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or _is_reparse(info)
            or _protected_path(path)
        ):
            return "protected", None

        return "existing", info

    except FileNotFoundError:
        status = classify_rom_file(str(path))

        if status == MISSING:
            return "missing", None

        return "unavailable", None

    except (OSError, ValueError):
        return "unavailable", None


def _inspect_directory(path):
    try:
        info = path.lstat()

        if (
            not stat.S_ISDIR(info.st_mode)
            or _is_reparse(info)
            or _protected_path(path)
            or path == path.parent
        ):
            return "protected"

        return "accessible"

    except (OSError, ValueError):
        return "unavailable"


def _file_record(path, info):
    return {
        "filepath": str(path),
        "size": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "device": info.st_dev,
        "inode": info.st_ino,
    }


def build_artwork_file_inventory(
    database_inventory,
    additional_directories=None,
    progress=None,
):
    """Inspect known local artwork paths without changing files."""

    result = {
        "registered_existing": [],
        "recoverable_existing": [],
        "registered_missing": [],
        "registered_unavailable": [],
        "registered_protected": [],
        "remote_or_unsupported": [],
        "unregistered_files": [],
        "temporary_files": [],
        "recovery_backup_files": [],
        "protected_files": [],
        "configured_directories": [],
        "discovered_directories": [],
        "additional_directories": [],
        "accessible_directories": [],
        "unavailable_directories": [],
        "protected_directories": [],
        "existing_bytes": 0,
        "recoverable_bytes": 0,
        "unregistered_bytes": 0,
        "temporary_bytes": 0,
    }

    registered = defaultdict(list)
    directories = {}
    seen_files = set()

    for category in (
        "active_paths",
        "shared_paths",
        "unassociated_paths",
        "conflicting_paths",
    ):
        for group in database_inventory[category]:
            path = _local_path(group["filepath"])

            if path is None:
                result["remote_or_unsupported"].append({
                    "filepath": group["filepath"],
                    "category": category,
                })
                continue

            registered[_path_key(path)].append({
                "path": path,
                "category": category,
                "records": group["records"],
            })

    for group in database_inventory["directory_groups"]:
        path = _local_path(group["path"])

        if path is None:
            result["protected_directories"].append(
                group["path"]
            )
            continue

        directories[_path_key(path)] = path

    # Preserve the distinction between configured directories
    # and directories inferred from registered artwork references.
    result["configured_directories"] = [
        str(path)
        for _, path in sorted(directories.items())
    ]

    discovered = {}

    for groups in registered.values():
        for group in groups:
            parent = group["path"].parent
            key = _path_key(parent)

            if key not in directories:
                discovered[key] = parent

    result["discovered_directories"] = [
        str(path)
        for _, path in sorted(discovered.items())
    ]

    directories.update(discovered)

    additional = {}

    for value in additional_directories or []:
        path = _local_path(value)

        if path is not None:
            key = _path_key(path)

            if key not in directories:
                additional[key] = path

    result["additional_directories"] = [
        str(path)
        for _, path in sorted(additional.items())
    ]

    directories.update(additional)

    total = len(registered) + len(directories)
    completed = 0

    def report(path):
        if progress is not None:
            if progress(completed, total, str(path)) is False:
                raise ArtworkAuditCancelled()

    for key, groups in sorted(registered.items()):
        path = groups[0]["path"]

        report(path)

        status, info = _inspect_file(path)

        records = [
            record
            for group in groups
            for record in group["records"]
        ]

        owned = any(record["owners"] for record in records)

        entry = {
            "filepath": str(path),
            "asset_ids": sorted({
                record["id"] for record in records
            }),
            "associated": owned,
        }

        if status == "existing":
            entry.update(_file_record(path, info))

            result["registered_existing"].append(entry)
            result["existing_bytes"] += info.st_size

            seen_files.add(key)

            if (
                not owned
                and all(
                    group["category"] == "unassociated_paths"
                    for group in groups
                )
            ):
                result["recoverable_existing"].append(entry)
                result["recoverable_bytes"] += info.st_size

        elif status == "missing":
            result["registered_missing"].append(entry)

        elif status == "protected":
            result["registered_protected"].append(entry)

        else:
            result["registered_unavailable"].append(entry)

        completed += 1

    for key, directory in sorted(directories.items()):
        report(directory)

        status = _inspect_directory(directory)

        if status == "protected":
            result["protected_directories"].append(
                str(directory)
            )

        elif status == "unavailable":
            result["unavailable_directories"].append(
                str(directory)
            )

        else:
            try:
                with os.scandir(directory) as iterator:
                    entries = sorted(
                        iterator,
                        key=lambda entry: entry.name.casefold(),
                    )

            except OSError:
                result["unavailable_directories"].append(
                    str(directory)
                )
                completed += 1
                continue

            result["accessible_directories"].append(
                str(directory)
            )

            for item in entries:
                path = Path(item.path)

                report(path)

                file_key = _path_key(path)

                if (
                    file_key in registered
                    or file_key in seen_files
                ):
                    continue

                name = path.name.casefold()

                is_temp = (
                    name.startswith(".akl-artwork-")
                    and name.endswith(".tmp")
                )

                is_recovery = (
                    is_temp
                    and name.startswith(".akl-artwork-backup-")
                )

                if (
                    not is_temp
                    and path.suffix.casefold()
                    not in ARTWORK_EXTENSIONS
                ):
                    continue

                file_status, info = _inspect_file(path)

                if file_status != "existing":
                    result["protected_files"].append({
                        "filepath": str(path),
                        "status": file_status,
                    })
                    continue

                seen_files.add(file_key)

                record = _file_record(path, info)

                if is_recovery:
                    result["recovery_backup_files"].append(
                        record
                    )

                elif is_temp:
                    result["temporary_files"].append(record)
                    result["temporary_bytes"] += info.st_size

                else:
                    result["unregistered_files"].append(record)
                    result["unregistered_bytes"] += info.st_size

        completed += 1

    if progress is not None:
        if progress(total, total, "") is False:
            raise ArtworkAuditCancelled()

    return result


class ArtworkAuditCancelled(Exception):
    """The user cancelled the read-only artwork inventory."""
