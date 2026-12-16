"""Conservative recognition of existing but invalid ROM entries.

Read-only eligibility evaluation. Never authorizes or performs removal.
"""

import hashlib
import json
import os
import stat

from akl import rom_recognition


INVALID = "invalid"

SUPPORTED_SCANNER = "script.akl.defaults"
SUPPORTED_PLATFORM = "Sony PlayStation 3"


def _local_path(value):
    if not isinstance(value, str) or not value.strip():
        return None

    if any(ord(char) < 32 for char in value):
        return None

    if "://" in value:
        return None

    if value.startswith(("\\\\", "//")):
        return None

    if not os.path.isabs(value):
        return None

    if any(
        part in (".", "..")
        for part in value.replace("\\", "/").split("/")
    ):
        return None

    try:
        return os.path.normcase(os.path.abspath(value))
    except (OSError, ValueError):
        return None


def _contained(path, root):
    try:
        return (
            path != root
            and os.path.commonpath([path, root]) == root
        )
    except (OSError, ValueError):
        return False


def _regular_file(path):
    try:
        info = os.stat(path)

        if not stat.S_ISREG(info.st_mode):
            return False

        with open(path, "rb") as stream:
            stream.read(1)

        return True

    except (OSError, ValueError):
        return False


def _accessible_directory(path):
    try:
        with os.scandir(path) as entries:
            next(entries, None)

        return True

    except (OSError, ValueError):
        return False


def _resolved_inside(path, root):
    try:
        resolved_path = os.path.normcase(
            os.path.realpath(path)
        )

        resolved_root = os.path.normcase(
            os.path.realpath(root)
        )

        return _contained(resolved_path, resolved_root)

    except (OSError, ValueError):
        return False


def _source_root(settings):
    try:
        configuration = json.loads(settings)

        if not isinstance(configuration, dict):
            return None

        return _local_path(configuration.get("rompath"))

    except (TypeError, ValueError):
        return None


def _file_paths(connection, rom_id):
    return [
        row[0]
        for row in connection.execute(
            "SELECT data_value FROM scanned_roms_data "
            "WHERE rom_id=? AND data_key='file'",
            (rom_id,),
        )
    ]


def _detached_markers(connection, rom_id):
    return [
        row[0]
        for row in connection.execute(
            "SELECT data_value FROM scanned_roms_data "
            "WHERE rom_id=? AND data_key='source_detached'",
            (rom_id,),
        )
    ]


def _source_inventory(connection):
    return connection.execute(
        "SELECT s.id, s.platform, a.addon_id, s.settings "
        "FROM sources s "
        "LEFT JOIN akl_addon a ON a.id=s.akl_addon_id "
        "ORDER BY s.id"
    ).fetchall()


def _canonical_neighbors(connection, source_id, platform, game_root):
    expected = _local_path(
        os.path.join(
            game_root,
            "PS3_GAME",
            "USRDIR",
            "EBOOT.BIN",
        )
    )

    neighbors = []

    # Count all matching source-associated records before
    # filtering by platform, marker or file validity.
    matching = [
        row
        for row in connection.execute(
            "SELECT r.id, r.updated_on, d.data_value, r.platform "
            "FROM roms r "
            "JOIN scanned_roms_data d ON d.rom_id=r.id "
            "WHERE r.scanned_by_id=? AND d.data_key='file' "
            "ORDER BY r.id",
            (source_id,),
        )
        if _local_path(row[2]) == expected
    ]

    if len(matching) != 1:
        return []

    for row in matching:
        rom_id, updated_on, raw_path, neighbor_platform = row

        if neighbor_platform != platform:
            continue

        if not rom_recognition.is_canonical_ps3_eboot(raw_path):
            continue

        if len(_file_paths(connection, rom_id)) != 1:
            continue

        if _detached_markers(connection, rom_id):
            continue

        if not _regular_file(raw_path):
            continue

        if not _resolved_inside(raw_path, game_root):
            continue

        neighbors.append({
            "rom_id": rom_id,
            "updated_on": updated_on,
            "file_path": raw_path,
        })

    return neighbors


def _source_counterpart(
    connection, source_id, platform, path
):
    """Require one unambiguous associated record for this file."""

    matching = [
        row
        for row in connection.execute(
            "SELECT r.id, r.updated_on, d.data_value, r.platform "
            "FROM roms r "
            "JOIN scanned_roms_data d ON d.rom_id=r.id "
            "WHERE r.scanned_by_id=? AND d.data_key='file' "
            "ORDER BY r.id",
            (source_id,),
        )
        if _local_path(row[2]) == path
    ]

    if len(matching) != 1:
        return None

    rom_id, updated_on, raw_path, counterpart_platform = matching[0]

    if counterpart_platform != platform:
        return None

    if len(_file_paths(connection, rom_id)) != 1:
        return None

    if _detached_markers(connection, rom_id):
        return None

    return {
        "rom_id": rom_id,
        "updated_on": updated_on,
        "file_path": raw_path,
    }


def evaluate_invalid_rom(connection, rom_id):
    """Return positive recognition evidence, or None.

    The caller must independently establish PRESENT status
    and repeat this evaluation before any removal.
    """

    row = connection.execute(
        "SELECT platform, scanned_by_id, updated_on, "
        "is_favourite, launch_count, last_launch_timestamp "
        "FROM roms WHERE id=?",
        (rom_id,),
    ).fetchone()

    if row is None:
        return None

    (
        platform,
        source_id,
        updated_on,
        is_favourite,
        launch_count,
        last_launch_timestamp,
    ) = row

    if platform != SUPPORTED_PLATFORM:
        return None

    # Positive recognition never overrides user history.
    # Unexpected favourite or launch-count values fail closed.
    if is_favourite != 0 or launch_count != 0:
        return None

    if last_launch_timestamp not in (None, "", 0, "0"):
        return None

    # Managed launch history is independent of ROM counters.
    if connection.execute(
        "SELECT 1 FROM managed_launches "
        "WHERE rom_id=? LIMIT 1",
        (rom_id,),
    ).fetchone() is not None:
        return None

    paths = _file_paths(connection, rom_id)

    if len(paths) != 1:
        return None

    raw_path = paths[0]
    path = _local_path(raw_path)

    if path is None:
        return None

    # Cheap structural prefilter before filesystem access.
    normalized = path.replace("\\", "/").lower()

    if normalized.count("/ps3_extra/") != 1:
        return None

    # Canonical launch records are explicitly protected.
    if rom_recognition.is_canonical_ps3_eboot(raw_path):
        return None

    if not _regular_file(raw_path):
        return None

    components = path.replace("\\", "/").split("/")

    marker_index = next(
        index for index, component in enumerate(components)
        if component.lower() == "ps3_extra"
    )

    game_root = _local_path(
        "/".join(components[:marker_index])
    )

    if game_root is None:
        return None

    if not _resolved_inside(path, game_root):
        return None

    markers = _detached_markers(connection, rom_id)

    if source_id is None:
        if markers != ["1"]:
            return None
    elif markers:
        return None

    candidates = []

    for candidate_id, candidate_platform, scanner, settings in (
        _source_inventory(connection)
    ):
        root = _source_root(settings)

        if root is None:
            continue

        if not _contained(path, root):
            continue

        # Count overlapping configured sources before
        # filtering by scanner or platform.
        candidates.append({
            "source_id": candidate_id,
            "platform": candidate_platform,
            "scanner": scanner,
            "settings": settings,
            "root": root,
        })

    if len(candidates) != 1:
        return None

    source = candidates[0]

    if source_id is not None:
        if source["source_id"] != source_id:
            return None

    if source["scanner"] != SUPPORTED_SCANNER:
        return None

    if source["platform"] != platform:
        return None

    counterpart = None

    if source_id is None:
        counterpart = _source_counterpart(
            connection,
            source["source_id"],
            platform,
            path,
        )

        if counterpart is None:
            return None

    root = source["root"]

    if not _accessible_directory(root):
        return None

    if not _accessible_directory(game_root):
        return None

    if not _resolved_inside(path, root):
        return None

    if not _resolved_inside(game_root, root):
        return None

    neighbors = _canonical_neighbors(
        connection,
        source["source_id"],
        platform,
        game_root,
    )

    if len(neighbors) != 1:
        return None

    neighbor = neighbors[0]

    if not _resolved_inside(neighbor["file_path"], root):
        return None

    # Positive disc-folder context comes from the verified
    # canonical neighbor, not from a guessed platform name.
    reason = rom_recognition.recognize_ps3_path(
        raw_path,
        os.path.splitext(raw_path)[1],
        ps3_disc_folder_source=True,
    )

    if reason != rom_recognition.PS3_SUPPLEMENTAL:
        return None

    return {
        "rom_id": rom_id,
        "file_path": raw_path,
        "platform": platform,
        "updated_on": updated_on,
        "original_source_id": source_id,
        "detached": source_id is None,
        "compatible_source_id": source["source_id"],
        "scanner": source["scanner"],
        "source_root": root,
        "source_settings_sha256": hashlib.sha256(
            source["settings"].encode("utf-8")
        ).hexdigest(),
        "canonical_neighbor": neighbor,
        "source_counterpart": counterpart,
        "reason": reason,
    }
