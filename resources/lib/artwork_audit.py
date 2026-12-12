"""Read-only artwork ownership inventory for library maintenance."""

from collections import defaultdict


ASSET_OWNERS = (
    ("rom_assets", "rom_id"),
    ("romcollection_assets", "romcollection_id"),
    ("category_assets", "category_id"),
)

PATH_OWNERS = (
    ("rom_assetpaths", "rom_id"),
    ("source_assetpaths", "source_id"),
)


def _load_owners(connection, tables, reference_column):
    owners = defaultdict(list)

    for table, owner_column in tables:
        rows = connection.execute(
            f'SELECT "{reference_column}", "{owner_column}" '
            f'FROM "{table}"'
        )

        for reference_id, owner_id in rows:
            owners[reference_id].append({
                "table": table,
                "owner_id": owner_id,
            })

    return owners


def _validate_reference_schema(connection):
    expected = {
        "assets": {
            (table, "asset_id", "id")
            for table, _ in ASSET_OWNERS
        },
        "assetpaths": {
            (table, "assetpaths_id", "id")
            for table, _ in PATH_OWNERS
        },
    }

    actual = {
        "assets": set(),
        "assetpaths": set(),
    }

    tables = connection.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    ).fetchall()

    for (table,) in tables:
        quoted = table.replace('"', '""')

        for fk in connection.execute(
            f'PRAGMA foreign_key_list("{quoted}")'
        ):
            parent = fk[2]

            if parent in actual:
                actual[parent].add(
                    (table, fk[3], fk[4])
                )

    if actual != expected:
        raise RuntimeError(
            "Artwork reference schema differs from "
            "the supported maintenance schema."
        )


def build_artwork_database_inventory(connection):
    """Inventory exact stored paths without changing the database."""

    if not connection.in_transaction:
        raise RuntimeError(
            "Artwork audit requires a consistent database transaction."
        )

    _validate_reference_schema(connection)

    if connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchone() is not None:
        raise RuntimeError(
            "Artwork audit requires a healthy database."
        )

    asset_owners = _load_owners(
        connection,
        ASSET_OWNERS,
        "asset_id",
    )

    path_owners = _load_owners(
        connection,
        PATH_OWNERS,
        "assetpaths_id",
    )

    result = {
        "asset_count": 0,
        "associated_asset_count": 0,
        "unassociated_asset_count": 0,
        "distinct_asset_paths": 0,
        "active_paths": [],
        "redundant_records": [],
        "shared_paths": [],
        "unassociated_paths": [],
        "conflicting_paths": [],
        "invalid_asset_records": [],
        "directory_record_count": 0,
        "directory_groups": [],
        "unassociated_directory_records": [],
        "unassociated_directory_groups": [],
        "invalid_directory_records": [],
    }

    groups = defaultdict(list)

    rows = connection.execute(
        "SELECT id, filepath, asset_type "
        "FROM assets ORDER BY id"
    )

    for asset_id, filepath, asset_type in rows:
        record = {
            "id": asset_id,
            "filepath": filepath,
            "asset_type": asset_type,
            "owners": asset_owners.get(asset_id, []),
        }

        result["asset_count"] += 1

        if record["owners"]:
            result["associated_asset_count"] += 1
        else:
            result["unassociated_asset_count"] += 1

        if (
            not isinstance(filepath, str)
            or not filepath.strip()
            or not isinstance(asset_type, str)
            or not asset_type.strip()
        ):
            result["invalid_asset_records"].append(record)

        if not isinstance(filepath, str) or not filepath.strip():
            continue

        groups[filepath].append(record)

    result["distinct_asset_paths"] = len(groups)

    for filepath, records in sorted(groups.items()):
        associated = [
            r for r in records if r["owners"]
        ]

        unassociated = [
            r for r in records if not r["owners"]
        ]

        types = {
            r["asset_type"] for r in records
        }

        group = {
            "filepath": filepath,
            "records": records,
        }

        if (
            len(types) != 1
            or any(
                not isinstance(t, str) or not t.strip()
                for t in types
            )
        ):
            result["conflicting_paths"].append(group)
            continue

        owner_count = sum(
            len(r["owners"]) for r in associated
        )

        if len(associated) > 1 or owner_count > 1:
            result["shared_paths"].append(group)
            continue

        if len(associated) == 1:
            result["active_paths"].append(group)

            for record in unassociated:
                result["redundant_records"].append({
                    "id": record["id"],
                    "retained_id": associated[0]["id"],
                    "filepath": filepath,
                    "asset_type": record["asset_type"],
                })

        else:
            result["unassociated_paths"].append(group)

    directories = defaultdict(list)

    rows = connection.execute(
        "SELECT id, path, asset_type "
        "FROM assetpaths ORDER BY id"
    )

    for path_id, path, asset_type in rows:
        record = {
            "id": path_id,
            "path": path,
            "asset_type": asset_type,
            "owners": path_owners.get(path_id, []),
        }

        result["directory_record_count"] += 1

        if (
            not isinstance(path, str)
            or not path.strip()
            or not isinstance(asset_type, str)
            or not asset_type.strip()
        ):
            result["invalid_directory_records"].append(record)
            continue

        directories[(path, asset_type)].append(record)

        if not record["owners"]:
            result["unassociated_directory_records"].append(
                record
            )

    for (path, asset_type), records in sorted(
        directories.items()
    ):
        group = {
            "path": path,
            "asset_type": asset_type,
            "records": records,
        }

        result["directory_groups"].append(group)

        if not any(r["owners"] for r in records):
            result["unassociated_directory_groups"].append(
                group
            )

    return result
