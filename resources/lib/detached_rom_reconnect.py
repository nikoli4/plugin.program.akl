"""Read-only eligibility inventory for explicitly detached ROMs."""

import hashlib
import json
import ntpath
import os
import stat

from collections import defaultdict
from pathlib import Path

from .duplicate_rom_audit import normalize_rom_path


FOLDER_SCANNER = "script.akl.defaults"


def _verify_connection(connection):
    if not connection.in_transaction:
        raise RuntimeError("An active database transaction is required.")

    if connection.execute(
        "PRAGMA integrity_check"
    ).fetchall() != [("ok",)]:
        raise RuntimeError("Database integrity verification failed.")

    if connection.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("Database contains foreign key violations.")


def _is_reserved_windows_component(component):
    """Conservative Windows filename validation across Python versions."""

    if not isinstance(component, str) or not component:
        return True

    if component.endswith((" ", ".")):
        return True

    if any(
        ord(character) < 32 or character in '<>:"/\\|?*'
        for character in component
    ):
        return True

    stem = component.partition(".")[0].rstrip(" ").upper()

    reserved = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
    }

    for prefix in ("COM", "LPT"):
        for suffix in "123456789\u00b9\u00b2\u00b3":
            reserved.add(prefix + suffix)

    if stem in reserved:
        return True

    native = getattr(ntpath, "isreserved", None)

    if callable(native):
        return bool(native(component))

    return False


def _local_windows_path(value):
    if not isinstance(value, str) or not value.strip():
        return None

    if any(ord(character) < 32 for character in value):
        return None

    if "://" in value:
        return None

    value = value.replace("/", "\\")

    if value.startswith("\\\\"):
        return None

    drive, tail = ntpath.splitdrive(value)

    if (
        len(drive) != 2
        or drive[1] != ":"
        or not drive[0].isascii()
        or not drive[0].isalpha()
        or not tail.startswith("\\")
    ):
        return None

    if ".." in tail.split("\\"):
        return None

    if ":" in tail:
        return None

    for component in tail.split("\\"):
        if not component:
            continue

        if component.endswith((" ", ".")):
            return None

        if any(character in component for character in '<>"|?*'):
            return None

        if _is_reserved_windows_component(component):
            return None

    return ntpath.normcase(ntpath.normpath(value))


def _local_file_identity(value):
    path = Path(value)

    try:
        for item in (path, *path.parents):
            info = item.lstat()

            if stat.S_ISLNK(info.st_mode):
                return None

            if getattr(info, "st_file_attributes", 0) & 0x400:
                return None

        info = path.lstat()

        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
        ):
            return None

        return {
            "size": info.st_size,
            "mtime_ns": info.st_mtime_ns,
            "device": info.st_dev,
            "inode": info.st_ino,
        }

    except (OSError, ValueError):
        return None


def _is_regular_local_file(value):
    return _local_file_identity(value) is not None


def _source_configuration(raw):
    try:
        settings = json.loads(raw)
    except (TypeError, ValueError):
        return None

    if not isinstance(settings, dict):
        return None

    root = _local_windows_path(settings.get("rompath"))
    extensions = settings.get("romext")

    if root is None or not isinstance(extensions, str):
        return None

    extensions = {
        item.lower()
        for item in extensions.split("|")
        if item
    }

    if not extensions:
        return None

    recursive = settings.get("scan_recursive", False)
    multidisc = settings.get("multidisc", False)
    ignore_bios = settings.get("ignore_bios", True)

    if type(ignore_bios) is not bool:
        return None

    if (
        "addon_id" in settings
        and settings["addon_id"] != FOLDER_SCANNER
    ):
        return None

    if type(recursive) is not bool:
        return None

    if type(multidisc) is not bool:
        return None

    return {
        "root": root,
        "extensions": extensions,
        "recursive": recursive,
        "multidisc": multidisc,
        "ignore_bios": ignore_bios,
    }


def _source_is_compatible(record, source):
    if source["scanner"] != FOLDER_SCANNER:
        return False

    if record["platform"] != source["platform"]:
        return False

    configuration = source["configuration"]

    if configuration is None:
        return False

    if configuration["multidisc"]:
        return False

    path = _local_windows_path(record["file"])

    if path is None:
        return False

    root = configuration["root"]

    try:
        if ntpath.commonpath([root, path]) != root:
            return False
    except ValueError:
        return False

    if path == root:
        return False

    if (
        not configuration["recursive"]
        and ntpath.dirname(path) != root
    ):
        return False

    extension = ntpath.splitext(path)[1].lower().lstrip(".")

    if extension not in configuration["extensions"]:
        return False

    # These formats require additional scanner-specific validation.
    if extension in {"bin", "cue", "m3u", "m3u8", "ccd", "sub"}:
        return False

    # Conservatively exclude BIOS files even when the
    # destination scanner permits them.
    if "[bios]" in ntpath.basename(path).casefold():
        return False

    # Protect supplemental PlayStation 3 disc content.
    # Apply conservatively regardless of platform spelling.
    if "ps3_extra" in path.split("\\"):
        return False

    expected_identifier = ntpath.splitext(
        ntpath.basename(record["file"])
    )[0]

    if record["identifier"] != expected_identifier:
        return False

    return True


def build_detached_rom_reconnect_inventory(connection):
    """Return a deterministic inventory without modifying the database."""

    _verify_connection(connection)

    scanner_data = defaultdict(lambda: defaultdict(list))

    for rom_id, key, value in connection.execute(
        "SELECT rom_id, data_key, data_value "
        "FROM scanned_roms_data "
        "ORDER BY rom_id, data_key, data_value"
    ):
        scanner_data[rom_id][key].append(value)

    records = {}
    path_index = defaultdict(set)
    identifier_index = defaultdict(set)

    for row in connection.execute(
        "SELECT id, name, platform, scanned_by_id, "
        "launch_count, last_launch_timestamp, is_favourite, "
        "metadata_id, updated_on "
        "FROM roms ORDER BY id"
    ):
        (
            rom_id, name, platform, source_id,
            launch_count, last_played, favourite,
            metadata_id, updated_on,
        ) = row

        data = scanner_data[rom_id]

        record = {
            "id": rom_id,
            "name": name,
            "platform": platform,
            "source_id": source_id,
            "launch_count": launch_count,
            "last_played": last_played,
            "favourite": favourite,
            "metadata_id": metadata_id,
            "updated_on": updated_on,
            "scanner_data": {
                key: list(values)
                for key, values in data.items()
            },
        }

        records[rom_id] = record

        for value in data.get("file", []):
            normalized = normalize_rom_path(value)

            if normalized is not None:
                path_index[normalized].add(rom_id)

        for value in data.get("identifier", []):
            if isinstance(value, str) and value.strip():
                identifier_index[
                    (platform, value.casefold())
                ].add(rom_id)

    sources = []

    for row in connection.execute(
        "SELECT s.id, s.name, s.platform, "
        "a.addon_id, s.settings "
        "FROM sources s "
        "LEFT JOIN akl_addon a ON a.id=s.akl_addon_id "
        "ORDER BY s.name, s.id"
    ):
        source_id, name, platform, scanner, settings = row

        sources.append({
            "id": source_id,
            "name": name,
            "platform": platform,
            "scanner": scanner,
            "configuration": _source_configuration(settings),
            "settings_sha256": hashlib.sha256(
                repr(settings).encode("utf-8")
            ).hexdigest(),
        })

    result = {
        "rom_count": len(records),
        "detached_count": 0,
        "eligible": [],
        "conflicting": [],
        "no_compatible_source": [],
        "ambiguous_source": [],
        "unavailable": [],
        "unsupported": [],
    }

    for record in records.values():
        if record["source_id"] is not None:
            continue

        data = record["scanner_data"]
        markers = data.get("source_detached", [])

        if "1" not in markers:
            continue

        result["detached_count"] += 1

        entry = {
            "rom_id": record["id"],
            "name": record["name"],
            "platform": record["platform"],
            "launch_count": record["launch_count"],
            "last_played": record["last_played"],
            "favourite": record["favourite"],
        }

        files = data.get("file", [])
        identifiers = data.get("identifier", [])

        if (
            markers != ["1"]
            or len(files) != 1
            or len(identifiers) != 1
            or not isinstance(files[0], str)
            or not isinstance(identifiers[0], str)
            or not files[0].strip()
            or not identifiers[0].strip()
        ):
            entry["reason"] = "Ambiguous scanner data"
            result["unsupported"].append(entry)
            continue

        entry["file"] = files[0]
        entry["identifier"] = identifiers[0]

        conflicts = set()
        normalized = normalize_rom_path(files[0])

        if normalized is not None:
            conflicts.update(path_index[normalized])

        conflicts.update(identifier_index[
            (record["platform"], identifiers[0].casefold())
        ])

        conflicts.discard(record["id"])

        if conflicts:
            entry["reason"] = "Conflicting ROM identity"
            entry["conflicts"] = [
                {
                    "rom_id": other_id,
                    "name": records[other_id]["name"],
                    "platform": records[other_id]["platform"],
                    "source_id": records[other_id]["source_id"],
                    "launch_count": records[other_id]["launch_count"],
                }
                for other_id in sorted(conflicts)
            ]

            result["conflicting"].append(entry)
            continue

        # Only the known ordinary folder-scanner record shape
        # is supported by this initial implementation.
        if set(data) != {
            "file", "identifier", "source_detached"
        }:
            entry["reason"] = "Additional scanner data requires validation"
            result["unsupported"].append(entry)
            continue

        if _local_windows_path(files[0]) is None:
            entry["reason"] = "Unsupported or non-local ROM path"
            result["unsupported"].append(entry)
            continue

        compatible = [
            source for source in sources
            if _source_is_compatible(entry, source)
        ]

        if not compatible:
            entry["reason"] = "No compatible folder source"
            result["no_compatible_source"].append(entry)
            continue

        if len(compatible) > 1:
            entry["reason"] = "Multiple compatible sources"
            entry["sources"] = [
                {"id": source["id"], "name": source["name"]}
                for source in compatible
            ]

            result["ambiguous_source"].append(entry)
            continue

        file_identity = _local_file_identity(files[0])

        if file_identity is None:
            entry["reason"] = "ROM file unavailable or protected"
            result["unavailable"].append(entry)
            continue

        source = compatible[0]

        entry["source_id"] = source["id"]
        entry["source_name"] = source["name"]
        entry["file_identity"] = file_identity

        entry["rom_snapshot"] = {
            "metadata_id": record["metadata_id"],
            "updated_on": record["updated_on"],
            "source_id": record["source_id"],
            "scanner_data": record["scanner_data"],
        }

        configuration = source["configuration"]

        entry["source_snapshot"] = {
            "id": source["id"],
            "name": source["name"],
            "platform": source["platform"],
            "scanner": source["scanner"],
            "settings_sha256": source["settings_sha256"],
            "root": configuration["root"],
            "extensions": sorted(configuration["extensions"]),
            "recursive": configuration["recursive"],
            "multidisc": configuration["multidisc"],
            "ignore_bios": configuration["ignore_bios"],
        }

        entry["reason"] = "Eligible for further validation"

        result["eligible"].append(entry)

    categories = (
        "eligible",
        "conflicting",
        "no_compatible_source",
        "ambiguous_source",
        "unavailable",
        "unsupported",
    )

    for category in categories:
        result[category].sort(
            key=lambda item: (
                str(item["platform"]).casefold(),
                str(item["name"]).casefold(),
                item["rom_id"],
            )
        )

        result[category + "_count"] = len(result[category])

    if sum(len(result[key]) for key in categories) != result["detached_count"]:
        raise RuntimeError("Detached ROM classification mismatch.")

    return result



def validate_detached_rom_reconnect_selection(
    connection,
    approved_records,
):
    """Revalidate exact approvals against a fresh eligibility inventory."""

    import copy

    _verify_connection(connection)

    approvals = list(approved_records)

    if not approvals:
        return []

    seen = set()

    for approved in approvals:
        if not isinstance(approved, dict):
            raise RuntimeError("Invalid reconnection approval.")

        rom_id = approved.get("rom_id")

        if not isinstance(rom_id, str) or not rom_id.strip():
            raise RuntimeError("Invalid approved ROM identifier.")

        if rom_id in seen:
            raise RuntimeError("Duplicate reconnection approval.")

        seen.add(rom_id)

    inventory = build_detached_rom_reconnect_inventory(connection)

    eligible = {
        entry["rom_id"]: entry
        for entry in inventory["eligible"]
    }

    validated = []

    for approved in approvals:
        rom_id = approved["rom_id"]
        current = eligible.get(rom_id)

        if current is None:
            raise RuntimeError(
                "ROM is no longer eligible: " + rom_id
            )

        if current != approved:
            raise RuntimeError(
                "Reconnection approval is stale: " + rom_id
            )

        validated.append(copy.deepcopy(current))

    return validated
