"""Read-only duplicate ROM audit.

Matching records are evidence for review, not authorization
to merge or remove ROMs.
"""

import ntpath
import re

from collections import defaultdict


def _text(value):
    if isinstance(value, str):
        return value.strip()
    return ""


def normalize_rom_path(value):
    value = _text(value)

    if not value:
        return None

    if any(ord(character) < 32 for character in value):
        return None

    if "://" in value:
        # Preserve URI spelling. Do not infer network aliases.
        return value

    if value.startswith(("\\\\?\\", "\\\\.\\")):
        return None

    drive, tail = ntpath.splitdrive(value)

    if not drive or not ntpath.isabs(value):
        return None

    return ntpath.normcase(ntpath.normpath(value))


def normalize_steam_id(value):
    if isinstance(value, bool):
        return None

    if isinstance(value, int):
        return str(value) if 0 < value <= 4294967295 else None

    if not isinstance(value, str):
        return None

    value = value.strip()

    if not re.fullmatch(r"[0-9]{1,10}", value):
        return None

    number = int(value)

    if not 0 < number <= 4294967295:
        return None

    return str(number)


def _single_value(data, key):
    values = set(data.get(key, []))

    if len(values) != 1:
        return None

    return next(iter(values))


def _steam_identity(data):
    scanner = _single_value(data, "scanner")

    if scanner != "script.akl.steam":
        return None

    steam_id = normalize_steam_id(
        _single_value(data, "steamid")
    )

    identifier = normalize_steam_id(
        _single_value(data, "identifier")
    )

    if steam_id is None or steam_id != identifier:
        return None

    return steam_id


def _verify_connection(connection):
    if not connection.in_transaction:
        raise RuntimeError(
            "Duplicate ROM audit requires an active transaction."
        )

    integrity = connection.execute(
        "PRAGMA integrity_check"
    ).fetchall()

    if [tuple(row) for row in integrity] != [("ok",)]:
        raise RuntimeError("Database integrity failure.")

    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall():
        raise RuntimeError("Foreign key violations detected.")


def _load_records(connection):
    sources = dict(
        connection.execute(
            "SELECT id, name FROM sources"
        ).fetchall()
    )

    scanner_data = defaultdict(
        lambda: defaultdict(list)
    )

    for rom_id, key, value in connection.execute(
        "SELECT rom_id, data_key, data_value "
        "FROM scanned_roms_data "
        "ORDER BY rom_id, data_key, data_value"
    ):
        scanner_data[rom_id][key].append(value)

    memberships = defaultdict(list)

    for rom_id, collection_id, name in connection.execute(
        "SELECT m.rom_id, c.id, c.name "
        "FROM roms_in_romcollection AS m "
        "JOIN romcollections AS c "
        "ON c.id = m.romcollection_id "
        "ORDER BY c.name, c.id"
    ):
        memberships[rom_id].append({
            "id": collection_id,
            "name": name,
        })

    records = {}

    for row in connection.execute(
        "SELECT id, name, platform, scanned_by_id, "
        "launch_count, last_launch_timestamp, is_favourite "
        "FROM roms ORDER BY id"
    ):
        (
            rom_id, name, platform, source_id,
            launch_count, last_played, favourite
        ) = row

        data = scanner_data[rom_id]
        marker = _single_value(data, "source_detached")

        if source_id is not None:
            source_status = "attached"
        elif marker == "1":
            source_status = "detached"
        elif data.get("source_detached"):
            source_status = "unknown"
        else:
            source_status = "standalone"

        ambiguous_fields = sorted(
            key for key in (
                "file",
                "identifier",
                "scanner",
                "steamid",
                "source_detached",
            )
            if len(set(data.get(key, []))) > 1
        )

        records[rom_id] = {
            "id": rom_id,
            "name": name,
            "platform": platform,
            "source_id": source_id,
            "source_name": sources.get(source_id),
            "source_status": source_status,
            "launch_count": launch_count,
            "last_played": last_played,
            "is_favourite": bool(favourite),
            "collections": memberships[rom_id],
            "files": list(data.get("file", [])),
            "identifiers": list(data.get("identifier", [])),
            "steam_id": _steam_identity(data),
            "ambiguous_fields": ambiguous_fields,
        }

    return records


def _build_groups(index, records, kind):
    groups = []

    for key, rom_ids in sorted(
        index.items(),
        key=lambda item: str(item[0]).casefold(),
    ):
        if len(rom_ids) < 2:
            continue

        members = [
            records[rom_id]
            for rom_id in sorted(rom_ids)
        ]

        platforms = {
            _text(record["platform"]).casefold()
            for record in members
            if _text(record["platform"])
        }

        groups.append({
            "kind": kind,
            "key": key,
            "rom_ids": sorted(rom_ids),
            "records": members,
            "record_count": len(members),
            "platform_conflict": len(platforms) > 1,
            "detached_count": sum(
                record["source_status"] == "detached"
                for record in members
            ),
        })

    return groups


def build_duplicate_rom_inventory(connection):
    _verify_connection(connection)

    records = _load_records(connection)

    paths = defaultdict(set)
    identifiers = defaultdict(set)
    steam = defaultdict(set)
    titles = defaultdict(set)

    for rom_id, record in records.items():

        for value in record["files"]:
            key = normalize_rom_path(value)

            if key is not None:
                paths[key].add(rom_id)

        if (
            record["source_id"] is not None
            and "identifier" not in record["ambiguous_fields"]
        ):
            for value in record["identifiers"]:
                if _text(value):
                    identifiers[
                        (record["source_id"], value)
                    ].add(rom_id)

        if record["steam_id"] is not None:
            steam[record["steam_id"]].add(rom_id)

        platform = _text(record["platform"]).casefold()
        title = _text(record["name"]).casefold()

        if platform and title:
            titles[(platform, title)].add(rom_id)

    path_groups = _build_groups(
        paths, records, "matching_path"
    )

    identifier_groups = _build_groups(
        identifiers, records, "matching_source_identifier"
    )

    steam_groups = _build_groups(
        steam, records, "matching_steam_id"
    )

    title_groups = _build_groups(
        titles, records, "matching_platform_title"
    )

    groups = (
        path_groups
        + identifier_groups
        + steam_groups
        + title_groups
    )

    flagged_ids = {
        rom_id
        for group in groups
        for rom_id in group["rom_ids"]
    }

    return {
        "rom_count": len(records),
        "records": records,
        "path_groups": path_groups,
        "identifier_groups": identifier_groups,
        "steam_groups": steam_groups,
        "title_groups": title_groups,
        "flagged_rom_ids": sorted(flagged_ids),
        "flagged_count": len(flagged_ids),
        "unflagged_count": len(records) - len(flagged_ids),
        "detached_count": sum(
            record["source_status"] == "detached"
            for record in records.values()
        ),
        "standalone_count": sum(
            record["source_status"] == "standalone"
            for record in records.values()
        ),
        "steam_record_count": sum(
            record["steam_id"] is not None
            for record in records.values()
        ),
        "ambiguous_record_count": sum(
            bool(record["ambiguous_fields"])
            for record in records.values()
        ),
        "platform_conflict_groups": [
            group for group in groups
            if group["platform_conflict"]
        ],
    }
