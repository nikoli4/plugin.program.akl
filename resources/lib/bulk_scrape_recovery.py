"""Persistent database foundation for bulk scrape recovery.

This module does not initialize Kodi, modify ROM records,
or enable live scraping.
"""

import re
import uuid
from datetime import datetime, timezone


class BulkScrapeRecoveryError(RuntimeError):
    """Persistent recovery infrastructure cannot be trusted."""


IDENTITY_TABLE = "bulk_scrape_recovery_identity"
RECEIPT_TABLE = "bulk_scrape_receipts"
RECOVERY_SCHEMA_VERSION = 1


_IDENTITY_SQL = """
CREATE TABLE IF NOT EXISTS bulk_scrape_recovery_identity (
    singleton INTEGER NOT NULL PRIMARY KEY
        CHECK (singleton = 1),
    database_id TEXT NOT NULL UNIQUE,
    schema_version INTEGER NOT NULL
        CHECK (schema_version = 1)
)
"""


_RECEIPT_SQL = """
CREATE TABLE IF NOT EXISTS bulk_scrape_receipts (
    operation_id TEXT NOT NULL PRIMARY KEY,
    database_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    scraper_id TEXT NOT NULL,
    batch_digest TEXT NOT NULL,
    stored_count INTEGER NOT NULL
        CHECK (stored_count >= 0),
    committed_at TEXT NOT NULL,
    FOREIGN KEY (database_id)
        REFERENCES bulk_scrape_recovery_identity(database_id)
        ON DELETE RESTRICT
        ON UPDATE RESTRICT
)
"""


def _valid_identifier(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{32}", value) is not None
    )


def _query_rows(connection, sql, parameters=()):
    """Read tuple rows without changing the caller's row factory."""

    cursor = connection.cursor()

    try:
        cursor.row_factory = None
        cursor.execute(sql, parameters)
        return cursor.fetchall()
    finally:
        cursor.close()


def _schema_signature(connection, table):
    rows = _query_rows(
        connection,
        "PRAGMA table_info(" + table + ")"
    )

    return tuple(
        (row[1], row[2].upper(), row[3], row[5])
        for row in rows
    )


def _normalized_schema(sql):
    return "".join(
        sql.upper().split()
    ).replace("IFNOTEXISTS", "").rstrip(";")


def _validate_table_definition(connection, table, expected):
    rows = _query_rows(
        connection,
        "SELECT type, sql FROM sqlite_master WHERE name = ?",
        (table,)
    )

    row = rows[0] if len(rows) == 1 else None

    if (
        row is None
        or row[0] != "table"
        or not isinstance(row[1], str)
        or _normalized_schema(row[1])
            != _normalized_schema(expected)
    ):
        raise BulkScrapeRecoveryError(
            "Unexpected recovery table definition: " + table
        )


def _validate_schema(connection):
    _validate_table_definition(
        connection, IDENTITY_TABLE, _IDENTITY_SQL
    )

    _validate_table_definition(
        connection, RECEIPT_TABLE, _RECEIPT_SQL
    )

    expected_identity = (
        ("singleton", "INTEGER", 1, 1),
        ("database_id", "TEXT", 1, 0),
        ("schema_version", "INTEGER", 1, 0),
    )

    expected_receipt = (
        ("operation_id", "TEXT", 1, 1),
        ("database_id", "TEXT", 1, 0),
        ("session_id", "TEXT", 1, 0),
        ("scraper_id", "TEXT", 1, 0),
        ("batch_digest", "TEXT", 1, 0),
        ("stored_count", "INTEGER", 1, 0),
        ("committed_at", "TEXT", 1, 0),
    )

    if (
        _schema_signature(connection, IDENTITY_TABLE)
        != expected_identity
    ):
        raise BulkScrapeRecoveryError(
            "Invalid recovery identity schema."
        )

    if (
        _schema_signature(connection, RECEIPT_TABLE)
        != expected_receipt
    ):
        raise BulkScrapeRecoveryError(
            "Invalid recovery receipt schema."
        )

    foreign_keys = _query_rows(
        connection,
        "PRAGMA foreign_key_list(bulk_scrape_receipts)"
    )

    if len(foreign_keys) != 1:
        raise BulkScrapeRecoveryError(
            "Invalid receipt foreign key definition."
        )

    key = foreign_keys[0]

    if tuple(key[2:7]) != (
        IDENTITY_TABLE,
        "database_id",
        "database_id",
        "RESTRICT",
        "RESTRICT",
    ):
        raise BulkScrapeRecoveryError(
            "Invalid receipt identity relationship."
        )

    triggers = _query_rows(
        connection,
        """
        SELECT name FROM sqlite_master
        WHERE type = 'trigger'
          AND tbl_name IN (?, ?)
        """,
        (IDENTITY_TABLE, RECEIPT_TABLE)
    )

    if triggers:
        raise BulkScrapeRecoveryError(
            "Unexpected recovery table triggers."
        )


def read_database_identity(connection):
    """Read an existing identity without creating or repairing it."""

    _validate_schema(connection)

    rows = _query_rows(
        connection,
        """
        SELECT singleton, database_id, schema_version
        FROM bulk_scrape_recovery_identity
        """
    )

    if len(rows) != 1:
        raise BulkScrapeRecoveryError(
            "Missing or ambiguous recovery database identity."
        )

    singleton, database_id, schema_version = rows[0]

    if (
        singleton != 1
        or not _valid_identifier(database_id)
        or schema_version != RECOVERY_SCHEMA_VERSION
    ):
        raise BulkScrapeRecoveryError(
            "Invalid recovery database identity."
        )

    return database_id


def initialize_recovery_schema(connection):
    """Initialize recovery tables in an independent transaction.

    Requires a fresh, idle SQLite connection.
    The caller owns connection closure and its row factory.
    """

    if connection.in_transaction:
        raise BulkScrapeRecoveryError(
            "Recovery initialization requires an idle connection."
        )

    if _query_rows(
        connection,
        "PRAGMA foreign_keys"
    ) != [(1,)]:
        raise BulkScrapeRecoveryError(
            "Recovery initialization requires foreign keys."
        )

    try:
        connection.execute("BEGIN IMMEDIATE")

        existing = _query_rows(
            connection,
            """
            SELECT name FROM sqlite_master
            WHERE name IN (?, ?)
            """,
            (IDENTITY_TABLE, RECEIPT_TABLE)
        )

        existing_names = {row[0] for row in existing}

        if existing_names:
            if existing_names != {
                IDENTITY_TABLE, RECEIPT_TABLE
            }:
                raise BulkScrapeRecoveryError(
                    "Incomplete recovery schema."
                )

            database_id = read_database_identity(
                connection
            )

        else:
            connection.execute(_IDENTITY_SQL)
            connection.execute(_RECEIPT_SQL)

            database_id = uuid.uuid4().hex

            connection.execute(
                """
                INSERT INTO bulk_scrape_recovery_identity
                    (singleton, database_id, schema_version)
                VALUES (1, ?, ?)
                """,
                (
                    database_id,
                    RECOVERY_SCHEMA_VERSION,
                )
            )

            if read_database_identity(
                connection
            ) != database_id:
                raise BulkScrapeRecoveryError(
                    "Recovery identity verification failed."
                )

        violations = _query_rows(
            connection,
            "PRAGMA foreign_key_check(bulk_scrape_receipts)"
        )

        if violations:
            raise BulkScrapeRecoveryError(
                "Recovery receipt foreign key violations."
            )

        connection.commit()

        return database_id

    except BaseException:
        connection.rollback()
        raise


_RECEIPT_FIELDS = (
    "operation_id",
    "database_id",
    "session_id",
    "scraper_id",
    "batch_digest",
    "stored_count",
    "committed_at",
)


def _validate_receipt_fields(
    operation_id,
    database_id,
    session_id,
    scraper_id,
    batch_digest,
    stored_count,
    committed_at,
):
    for value in (
        operation_id,
        database_id,
        session_id,
    ):
        if not _valid_identifier(value):
            raise BulkScrapeRecoveryError(
                "Invalid receipt identifier."
            )

    if (
        not isinstance(scraper_id, str)
        or not scraper_id
        or scraper_id != scraper_id.strip()
        or any(
            ord(character) < 32 or ord(character) == 127
            for character in scraper_id
        )
    ):
        raise BulkScrapeRecoveryError(
            "Invalid receipt scraper identifier."
        )

    if (
        not isinstance(batch_digest, str)
        or re.fullmatch(
            r"[0-9a-f]{64}", batch_digest
        ) is None
    ):
        raise BulkScrapeRecoveryError(
            "Invalid receipt batch digest."
        )

    if (
        type(stored_count) is not int
        or stored_count < 0
        or stored_count > 9223372036854775807
    ):
        raise BulkScrapeRecoveryError(
            "Invalid receipt stored count."
        )

    if not isinstance(committed_at, str):
        raise BulkScrapeRecoveryError(
            "Invalid receipt timestamp."
        )

    try:
        timestamp = datetime.fromisoformat(committed_at)

        if (
            timestamp.tzinfo is None
            or timestamp.utcoffset()
                != timezone.utc.utcoffset(timestamp)
            or timestamp.isoformat() != committed_at
        ):
            raise ValueError("Noncanonical UTC timestamp.")

    except (ValueError, TypeError, OverflowError) as exc:
        raise BulkScrapeRecoveryError(
            "Invalid receipt timestamp."
        ) from exc

    return dict(zip(
        _RECEIPT_FIELDS,
        (
            operation_id,
            database_id,
            session_id,
            scraper_id,
            batch_digest,
            stored_count,
            committed_at,
        )
    ))


def read_transaction_receipt(
    connection,
    operation_id,
    expected_database_id,
):
    """Read a receipt without modifying or committing the database."""

    if not _valid_identifier(operation_id):
        raise BulkScrapeRecoveryError(
            "Invalid operation identifier."
        )

    if not _valid_identifier(expected_database_id):
        raise BulkScrapeRecoveryError(
            "Invalid expected database identifier."
        )

    if read_database_identity(
        connection
    ) != expected_database_id:
        raise BulkScrapeRecoveryError(
            "Recovery database identity mismatch."
        )

    rows = _query_rows(
        connection,
        """
        SELECT operation_id, database_id, session_id,
               scraper_id, batch_digest, stored_count,
               committed_at
        FROM bulk_scrape_receipts
        WHERE operation_id = ?
        """,
        (operation_id,)
    )

    if not rows:
        return None

    if len(rows) != 1:
        raise BulkScrapeRecoveryError(
            "Ambiguous transaction receipt."
        )

    receipt = _validate_receipt_fields(*rows[0])

    if (
        receipt["operation_id"] != operation_id
        or receipt["database_id"] != expected_database_id
    ):
        raise BulkScrapeRecoveryError(
            "Transaction receipt identity mismatch."
        )

    return receipt


def write_transaction_receipt(
    connection,
    operation_id,
    database_id,
    session_id,
    scraper_id,
    batch_digest,
    stored_count,
):
    """Insert a receipt into the caller's active transaction.

    This function never begins, commits, rolls back, or closes
    the caller's transaction. Any exception must be handled
    by the transaction owner.
    """

    if not connection.in_transaction:
        raise BulkScrapeRecoveryError(
            "Receipt insertion requires an active transaction."
        )

    if _query_rows(
        connection,
        "PRAGMA foreign_keys"
    ) != [(1,)]:
        raise BulkScrapeRecoveryError(
            "Receipt insertion requires foreign keys."
        )

    receipt = _validate_receipt_fields(
        operation_id,
        database_id,
        session_id,
        scraper_id,
        batch_digest,
        stored_count,
        datetime.now(timezone.utc).isoformat(),
    )

    existing = read_transaction_receipt(
        connection,
        operation_id,
        database_id,
    )

    if existing is not None:
        raise BulkScrapeRecoveryError(
            "Transaction receipt already exists."
        )

    connection.execute(
        """
        INSERT INTO bulk_scrape_receipts (
            operation_id,
            database_id,
            session_id,
            scraper_id,
            batch_digest,
            stored_count,
            committed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        tuple(
            receipt[field]
            for field in _RECEIPT_FIELDS
        )
    )

    persisted = read_transaction_receipt(
        connection,
        operation_id,
        database_id,
    )

    if persisted != receipt:
        raise BulkScrapeRecoveryError(
            "Transaction receipt verification failed."
        )

    if not connection.in_transaction:
        raise BulkScrapeRecoveryError(
            "Receipt transaction unexpectedly ended."
        )

    return dict(receipt)


# Recovery operation format is independent of the
# database recovery schema version.

import hashlib
import json


RECOVERY_OPERATION_VERSION = 1
ARTWORK_RECOVERY_OPERATION_VERSION = 2
VFS_ARTWORK_RECOVERY_OPERATION_VERSION = 3

_OPERATION_FIELDS = frozenset((
    "version",
    "operation_id",
    "database_id",
    "session_id",
    "scraper_id",
    "batch_digest",
    "expected_count",
    "created_at",
))

_OPERATION_INTEGER_SETTINGS = (
    "scrape_metadata_policy",
    "scrape_assets_policy",
    "search_term_mode",
    "game_selection_mode",
    "asset_selection_mode",
)

_OPERATION_SELECTION_SETTINGS = (
    "metadata_IDs_to_scrape",
    "asset_IDs_to_scrape",
)

_OPERATION_BOOLEAN_SETTINGS = (
    "overwrite_existing_meta",
    "overwrite_existing_assets",
    "ignore_scrap_title",
    "clean_tags",
    "update_nfo_files",
    "show_info_verbose",
)


def _validate_operation_text(value, description):
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(
            ord(character) < 32
            or ord(character) == 127
            or 55296 <= ord(character) <= 57343
            for character in value
        )
    ):
        raise BulkScrapeRecoveryError(
            "Invalid " + description + "."
        )

    return value


def _validate_operation_rom_ids(rom_ids):
    if not isinstance(rom_ids, (list, tuple)):
        raise BulkScrapeRecoveryError(
            "Invalid recovery ROM inventory."
        )

    validated = []
    seen = set()

    for rom_id in rom_ids:
        _validate_operation_text(
            rom_id, "recovery ROM identifier"
        )

        if rom_id in seen:
            raise BulkScrapeRecoveryError(
                "Duplicate recovery ROM identifier."
            )

        seen.add(rom_id)
        validated.append(rom_id)

    return validated


def _validate_operation_settings(approved_settings):
    if not isinstance(approved_settings, dict):
        raise BulkScrapeRecoveryError(
            "Invalid approved recovery settings."
        )

    expected_fields = set(
        _OPERATION_INTEGER_SETTINGS
        + _OPERATION_SELECTION_SETTINGS
        + _OPERATION_BOOLEAN_SETTINGS
    )

    if set(approved_settings) != expected_fields:
        raise BulkScrapeRecoveryError(
            "Unexpected approved recovery settings fields."
        )

    validated = {}

    for field in _OPERATION_INTEGER_SETTINGS:
        value = approved_settings[field]

        if (
            type(value) is not int
            or value < 0
            or value > 9223372036854775807
        ):
            raise BulkScrapeRecoveryError(
                "Invalid recovery setting: " + field
            )

        validated[field] = value

    for field in _OPERATION_SELECTION_SETTINGS:
        values = approved_settings[field]

        if not isinstance(values, (list, tuple)):
            raise BulkScrapeRecoveryError(
                "Invalid recovery selection: " + field
            )

        selected = []
        seen = set()

        for value in values:
            _validate_operation_text(
                value, "recovery selection identifier"
            )

            if value in seen:
                raise BulkScrapeRecoveryError(
                    "Duplicate recovery selection: " + field
                )

            seen.add(value)
            selected.append(value)

        validated[field] = selected

    for field in _OPERATION_BOOLEAN_SETTINGS:
        value = approved_settings[field]

        if type(value) is not bool:
            raise BulkScrapeRecoveryError(
                "Invalid recovery setting: " + field
            )

        validated[field] = value

    return validated


def calculate_batch_digest(
    database_id,
    session_id,
    scraper_id,
    rom_ids,
    approved_settings,
):
    """Fingerprint an ordered batch and its approved settings.

    This is an operation fingerprint, not a hash of the
    complete scraped result payload.
    """

    if (
        not _valid_identifier(database_id)
        or not _valid_identifier(session_id)
    ):
        raise BulkScrapeRecoveryError(
            "Invalid recovery batch identity."
        )

    scraper_id = _validate_operation_text(
        scraper_id, "recovery scraper identifier"
    )

    validated_ids = _validate_operation_rom_ids(rom_ids)

    settings = _validate_operation_settings(
        approved_settings
    )

    payload = {
        "version": RECOVERY_OPERATION_VERSION,
        "database_id": database_id,
        "session_id": session_id,
        "scraper_id": scraper_id,
        "rom_ids": validated_ids,
        "approved_settings": settings,
    }

    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(serialized).hexdigest()



def _validate_artwork_recovery_records(records):
    """Validate server-prepared physical artwork recovery evidence."""

    from akl.standard_media import STANDARD_FILE_EXTENSIONS

    if not isinstance(records, list) or not records:
        raise BulkScrapeRecoveryError(
            "Invalid artwork recovery inventory."
        )

    fields = {
        "temporary_path",
        "final_path",
        "backup_path",
        "original_digest",
        "staged_digest",
        "original_existed",
    }

    validated = []
    used_paths = set()

    def checked_path(value):
        if (
            not isinstance(value, str)
            or not value.strip()
            or any(ord(character) < 32 for character in value)
            or "://" in value
        ):
            raise BulkScrapeRecoveryError(
                "Invalid artwork recovery path."
            )

        path = Path(value)

        if not path.is_absolute() or ".." in path.parts:
            raise BulkScrapeRecoveryError(
                "Artwork recovery path must be absolute."
            )

        return path

    def checked_digest(value):
        if (
            not isinstance(value, str)
            or re.fullmatch(r"[0-9a-f]{64}", value) is None
        ):
            raise BulkScrapeRecoveryError(
                "Invalid artwork recovery digest."
            )

    for record in records:
        if not isinstance(record, dict) or set(record) != fields:
            raise BulkScrapeRecoveryError(
                "Invalid artwork recovery record fields."
            )

        temporary = checked_path(record["temporary_path"])
        final = checked_path(record["final_path"])

        if (
            not temporary.name.startswith(".akl-artwork-")
            or temporary.name.startswith(".akl-artwork-backup-")
            or temporary.suffix != ".tmp"
            or temporary.parent != final.parent
            or final.name.lower().startswith(".akl-artwork-")
            or final.suffix.lower().lstrip(".") not in STANDARD_FILE_EXTENSIONS
        ):
            raise BulkScrapeRecoveryError(
                "Invalid staged artwork recovery location."
            )

        checked_digest(record["staged_digest"])

        if type(record["original_existed"]) is not bool:
            raise BulkScrapeRecoveryError(
                "Invalid original artwork state."
            )

        paths = [temporary, final]

        if record["original_existed"]:
            backup = checked_path(record["backup_path"])

            if (
                not backup.name.startswith(".akl-artwork-backup-")
                or backup.suffix != ".tmp"
                or backup.parent != final.parent
            ):
                raise BulkScrapeRecoveryError(
                    "Invalid artwork backup location."
                )

            checked_digest(record["original_digest"])
            paths.append(backup)

        elif (
            record["backup_path"] is not None
            or record["original_digest"] is not None
        ):
            raise BulkScrapeRecoveryError(
                "Unexpected original artwork recovery evidence."
            )

        for path in paths:
            identity = os.path.normcase(
                os.path.normpath(str(path))
            )

            if identity in used_paths:
                raise BulkScrapeRecoveryError(
                    "Duplicate artwork recovery path."
                )

            used_paths.add(identity)

        validated.append(dict(record))

    return validated



def _validate_vfs_artwork_recovery_records(records):
    """Validate mixed native and SMB recovery records."""

    from .vfs_artwork_paths import (
        parse_smb_path,
        smb_identity,
        unc_identity,
    )

    if not isinstance(records, list) or not records:
        raise BulkScrapeRecoveryError(
            "Invalid artwork recovery inventory."
        )

    fields = {
        "temporary_path",
        "final_path",
        "backup_path",
        "original_digest",
        "staged_digest",
        "original_existed",
    }

    native = []
    validated = []
    identities = set()
    has_vfs = False

    def fail(message):
        raise BulkScrapeRecoveryError(message)

    def is_smb(value):
        return (
            isinstance(value, str)
            and value.lower().startswith("smb://")
        )

    def valid_digest(value):
        return (
            isinstance(value, str)
            and re.fullmatch(r"[0-9a-f]{64}", value)
                is not None
        )

    def register(identity):
        if identity in identities:
            fail("Duplicate artwork recovery path.")
        identities.add(identity)

    def native_identity(value):
        if value.startswith(("\\\\", "//")):
            try:
                return ("network", unc_identity(value))
            except ValueError as exc:
                raise BulkScrapeRecoveryError(
                    "Invalid UNC recovery identity."
                ) from exc

        return (
            "native",
            os.path.normcase(os.path.normpath(value)),
        )

    for record in records:

        if not isinstance(record, dict) or set(record) != fields:
            fail("Invalid artwork recovery record fields.")

        paths = [
            record["temporary_path"],
            record["final_path"],
            record["backup_path"],
        ]

        if not any(is_smb(path) for path in paths):
            native.append(record)
            validated.append(dict(record))
            continue

        has_vfs = True

        if not all(is_smb(path) for path in paths):
            fail("Mixed filesystem paths in SMB recovery record.")

        parsed = []

        for path in paths:
            try:
                host, parts = parse_smb_path(path)

                if len(parts) < 2 or path.endswith("/"):
                    fail("Expected an SMB recovery file.")

                identity = smb_identity(path)

            except ValueError as exc:
                raise BulkScrapeRecoveryError(
                    "Invalid SMB recovery path."
                ) from exc

            parsed.append((host, parts))
            register(("network", identity))

        parents = {
            (host.casefold(), tuple(
                part.casefold() for part in parts[:-1]
            ))
            for host, parts in parsed
        }

        if len(parents) != 1:
            fail("SMB recovery paths must share a directory.")

        temporary, final, backup = [
            parts[-1] for host, parts in parsed
        ]

        if (
            not temporary.startswith("akl-artwork-")
            or temporary.startswith("akl-artwork-backup-")
            or not temporary.endswith(".tmp")
            or not backup.startswith("akl-artwork-backup-")
            or not backup.endswith(".tmp")
            or final.lower().startswith(
                ("akl-artwork-", ".akl-artwork-")
            )
            or Path(final).suffix.lower() not in (
                ".png", ".jpg", ".jpeg", ".gif", ".bmp",
                ".tif", ".tiff", ".webp",
                ".pdf", ".cbz", ".cbr",
                ".mov", ".divx", ".xvid", ".wmv",
                ".avi", ".mpg", ".mpeg", ".mp4",
                ".mkv", ".avc", ".webm", ".strm", ".url",
            )
        ):
            fail("Invalid SMB artwork recovery filename.")

        if not valid_digest(record["staged_digest"]):
            fail("Invalid staged artwork digest.")

        if type(record["original_existed"]) is not bool:
            fail("Invalid original artwork state.")

        if record["original_existed"]:
            if not valid_digest(record["original_digest"]):
                fail("Invalid original artwork digest.")
        elif record["original_digest"] is not None:
            fail("Unexpected original artwork digest.")

        validated.append(dict(record))

    if native:
        for record in _validate_artwork_recovery_records(native):
            for field in (
                "temporary_path",
                "final_path",
                "backup_path",
            ):
                if record[field] is not None:
                    register(native_identity(record[field]))

    if not has_vfs:
        fail("Version 3 requires SMB artwork.")

    return validated


def validate_recovery_operation(operation):
    """Validate and detach a persistent operation record."""

    if not isinstance(operation, dict):
        raise BulkScrapeRecoveryError(
            "Invalid recovery operation fields."
        )

    version = operation.get("version")

    if type(version) is not int or version not in (
        RECOVERY_OPERATION_VERSION,
        ARTWORK_RECOVERY_OPERATION_VERSION,
        VFS_ARTWORK_RECOVERY_OPERATION_VERSION,
    ):
        raise BulkScrapeRecoveryError(
            "Unsupported recovery operation version."
        )

    expected_fields = _OPERATION_FIELDS

    if version in (
        ARTWORK_RECOVERY_OPERATION_VERSION,
        VFS_ARTWORK_RECOVERY_OPERATION_VERSION,
    ):
        expected_fields = expected_fields | {"artwork_replacements"}

    if set(operation) != expected_fields:
        raise BulkScrapeRecoveryError(
            "Invalid recovery operation fields."
        )

    _validate_operation_text(
        operation["scraper_id"],
        "recovery scraper identifier"
    )

    # Reuse the receipt validator for common fields.
    # The operation creation timestamp uses the same
    # canonical UTC format as the receipt timestamp.

    _validate_receipt_fields(
        operation["operation_id"],
        operation["database_id"],
        operation["session_id"],
        operation["scraper_id"],
        operation["batch_digest"],
        operation["expected_count"],
        operation["created_at"],
    )

    validated = dict(operation)

    if version == ARTWORK_RECOVERY_OPERATION_VERSION:
        validated["artwork_replacements"] = (
            _validate_artwork_recovery_records(
                operation["artwork_replacements"]
            )
        )

    if version == VFS_ARTWORK_RECOVERY_OPERATION_VERSION:
        validated["artwork_replacements"] = (
            _validate_vfs_artwork_recovery_records(
                operation["artwork_replacements"]
            )
        )

    return validated


def create_recovery_operation(
    database_id,
    session_id,
    scraper_id,
    rom_ids,
    approved_settings,
    artwork_replacements=None,
):
    """Create a unique operation without touching disk."""

    validated_ids = _validate_operation_rom_ids(rom_ids)

    batch_digest = calculate_batch_digest(
        database_id,
        session_id,
        scraper_id,
        validated_ids,
        approved_settings,
    )

    operation = {
        "version": RECOVERY_OPERATION_VERSION,
        "operation_id": uuid.uuid4().hex,
        "database_id": database_id,
        "session_id": session_id,
        "scraper_id": scraper_id,
        "batch_digest": batch_digest,
        "expected_count": len(validated_ids),
        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),
    }

    if artwork_replacements is not None:
        if not isinstance(artwork_replacements, list):
            raise BulkScrapeRecoveryError(
                "Invalid artwork recovery inventory."
            )

        if artwork_replacements:
            has_vfs = any(
                isinstance(record, dict)
                and any(
                    isinstance(record.get(field), str)
                    and record[field].lower().startswith("smb://")
                    for field in (
                        "temporary_path",
                        "final_path",
                        "backup_path",
                    )
                )
                for record in artwork_replacements
            )

            if has_vfs:
                records = _validate_vfs_artwork_recovery_records(
                    artwork_replacements
                )
                operation["version"] = (
                    VFS_ARTWORK_RECOVERY_OPERATION_VERSION
                )
            else:
                records = _validate_artwork_recovery_records(
                    artwork_replacements
                )
                operation["version"] = (
                    ARTWORK_RECOVERY_OPERATION_VERSION
                )

            operation["artwork_replacements"] = records

            digest_payload = json.dumps(
                {
                    "metadata_batch_digest": batch_digest,
                    "artwork_replacements": records,
                },
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")

            operation["batch_digest"] = hashlib.sha256(
                digest_payload
            ).hexdigest()

    return validate_recovery_operation(operation)


import os
import stat
from pathlib import Path


MAX_RECOVERY_JOURNAL_BYTES = 16 * 1024 * 1024


def _journal_unique_keys(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise BulkScrapeRecoveryError(
                "Duplicate recovery journal field."
            )

        result[key] = value

    return result


def _journal_path(path):
    if not isinstance(path, (str, os.PathLike)):
        raise BulkScrapeRecoveryError(
            "Invalid recovery journal path."
        )

    try:
        raw_path = os.fspath(path)

        if (
            not isinstance(raw_path, str)
            or not raw_path.strip()
            or chr(0) in raw_path
        ):
            raise ValueError("Invalid journal path.")

        journal = Path(raw_path)

        if not journal.is_absolute():
            raise ValueError(
                "Journal path must be absolute."
            )

        if not journal.name:
            raise ValueError(
                "Journal filename missing."
            )

        return journal

    except (TypeError, ValueError, OSError) as exc:
        raise BulkScrapeRecoveryError(
            "Invalid recovery journal path."
        ) from exc


def _serialize_recovery_journal(operation):
    validated = validate_recovery_operation(operation)

    payload = (
        json.dumps(
            validated,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ) + chr(10)
    ).encode("utf-8")

    if len(payload) > MAX_RECOVERY_JOURNAL_BYTES:
        raise BulkScrapeRecoveryError(
            "Recovery journal exceeds size limit."
        )

    return payload


def read_recovery_journal(path):
    """Read and validate a journal without changing it.

    Missing journal returns None. Invalid or inaccessible
    journal evidence must not be treated as missing.
    """

    journal = _journal_path(path)

    try:
        parent_info = journal.parent.stat()

        if not stat.S_ISDIR(parent_info.st_mode):
            raise BulkScrapeRecoveryError(
                "Recovery journal parent is not a directory."
            )

        try:
            info = journal.lstat()
        except FileNotFoundError:
            return None

        if not stat.S_ISREG(info.st_mode):
            raise BulkScrapeRecoveryError(
                "Recovery journal is not a regular file."
            )

        if (
            info.st_size == 0
            or info.st_size > MAX_RECOVERY_JOURNAL_BYTES
        ):
            raise BulkScrapeRecoveryError(
                "Invalid recovery journal size."
            )

        with journal.open("rb") as stream:
            payload = stream.read(
                MAX_RECOVERY_JOURNAL_BYTES + 1
            )

        if (
            not payload
            or len(payload) > MAX_RECOVERY_JOURNAL_BYTES
        ):
            raise BulkScrapeRecoveryError(
                "Invalid recovery journal size."
            )

        operation = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_journal_unique_keys,
        )

        return validate_recovery_operation(operation)

    except BulkScrapeRecoveryError:
        raise

    except (
        OSError,
        UnicodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise BulkScrapeRecoveryError(
            "Recovery journal could not be read safely."
        ) from exc


def write_recovery_journal(path, operation):
    """Create a new journal without replacing existing evidence.

    The caller must establish exclusive operation ownership
    before using this function in production.

    Failed or interrupted writes deliberately leave any
    created journal in place for conservative recovery.
    """

    journal = _journal_path(path)
    validated = validate_recovery_operation(operation)
    payload = _serialize_recovery_journal(validated)

    try:
        with journal.open("xb") as stream:

            written = stream.write(payload)

            if written != len(payload):
                raise BulkScrapeRecoveryError(
                    "Incomplete recovery journal write."
                )

            stream.flush()
            os.fsync(stream.fileno())

        persisted = read_recovery_journal(journal)

        if persisted != validated:
            raise BulkScrapeRecoveryError(
                "Recovery journal verification failed."
            )

        return dict(persisted)

    except FileExistsError as exc:
        raise BulkScrapeRecoveryError(
            "An existing recovery journal must be resolved."
        ) from exc

    except BulkScrapeRecoveryError:
        raise

    except OSError as exc:
        raise BulkScrapeRecoveryError(
            "Recovery journal could not be persisted."
        ) from exc


import threading


class RecoveryOperationLock:
    """Non-blocking operating-system recovery ownership.

    All cooperating callers must use the same stable lock
    path. The lock file must never be deleted or replaced.

    Ownership lasts until the descriptor is closed or the
    owning process terminates.
    """

    def __init__(self, path):
        self._path = _journal_path(path)
        self._descriptor = None
        self._owner_pid = None
        self._guard = threading.RLock()

    @property
    def path(self):
        return self._path

    @property
    def acquired(self):
        with self._guard:
            return (
                self._descriptor is not None
                and self._owner_pid == os.getpid()
            )

    def require_ownership(self):
        if not self.acquired:
            raise BulkScrapeRecoveryError(
                "Exclusive recovery ownership required."
            )

    @staticmethod
    def _lock_descriptor(descriptor):
        if os.name == "nt":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)

            msvcrt.locking(
                descriptor,
                msvcrt.LK_NBLCK,
                1,
            )

        elif os.name == "posix":
            import fcntl

            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        else:
            raise BulkScrapeRecoveryError(
                "Unsupported recovery locking platform."
            )

    def acquire(self):
        with self._guard:

            if self._descriptor is not None:
                raise BulkScrapeRecoveryError(
                    "Recovery lock already associated "
                    "with this object."
                )

            descriptor = None

            try:
                if not self._path.parent.is_dir():
                    raise BulkScrapeRecoveryError(
                        "Recovery lock directory missing."
                    )

                try:
                    info = self._path.lstat()
                except FileNotFoundError:
                    info = None

                if (
                    info is not None
                    and not stat.S_ISREG(info.st_mode)
                ):
                    raise BulkScrapeRecoveryError(
                        "Recovery lock is not a regular file."
                    )

                flags = os.O_CREAT | os.O_RDWR

                flags |= getattr(os, "O_BINARY", 0)
                flags |= getattr(os, "O_NOINHERIT", 0)
                flags |= getattr(os, "O_NOFOLLOW", 0)

                descriptor = os.open(
                    str(self._path),
                    flags,
                    0o600,
                )

                os.set_inheritable(descriptor, False)

                opened_info = os.fstat(descriptor)

                if not stat.S_ISREG(opened_info.st_mode):
                    raise BulkScrapeRecoveryError(
                        "Invalid recovery lock descriptor."
                    )

                path_info = self._path.lstat()

                if (
                    not stat.S_ISREG(path_info.st_mode)
                    or not os.path.samestat(
                        opened_info, path_info
                    )
                ):
                    raise BulkScrapeRecoveryError(
                        "Recovery lock path changed."
                    )

                self._lock_descriptor(descriptor)

                if not os.path.samestat(
                    os.fstat(descriptor),
                    self._path.lstat(),
                ):
                    raise BulkScrapeRecoveryError(
                        "Recovery lock identity changed."
                    )

                self._descriptor = descriptor
                self._owner_pid = os.getpid()

                descriptor = None

                return self

            except BulkScrapeRecoveryError:
                raise

            except OSError as exc:
                raise BulkScrapeRecoveryError(
                    "Exclusive recovery ownership "
                    "could not be acquired."
                ) from exc

            finally:
                if descriptor is not None:
                    os.close(descriptor)

    def release(self):
        with self._guard:

            if self._descriptor is None:
                raise BulkScrapeRecoveryError(
                    "Recovery lock is not acquired."
                )

            if self._owner_pid != os.getpid():
                raise BulkScrapeRecoveryError(
                    "Recovery lock belongs to another process."
                )

            descriptor = self._descriptor

            # Closing the descriptor releases the OS lock.
            # Never unlink or replace the lock file.

            try:
                os.close(descriptor)

            except OSError as exc:
                raise BulkScrapeRecoveryError(
                    "Recovery lock closure "
                    "could not be confirmed."
                ) from exc

            self._descriptor = None
            self._owner_pid = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False


RECOVERY_LOCK_FILENAME = "bulk-scrape-recovery.lock"
RECOVERY_JOURNAL_FILENAME = "bulk-scrape-recovery.json"


# Strong references prevent uncertain internal connections and their
# operating-system ownership from being discarded by a caller.
# Entries are removed only after verified connection closure.
_retained_internal_recovery_owners = {}


def _internal_recovery_connection_closed(connection):
    """Verify actual SQLite closure, not merely a close return value."""

    try:
        cursor = connection.execute("SELECT 1")

    except sqlite3.ProgrammingError as exc:
        return "closed database" in str(exc).lower()

    except BaseException:
        return False

    try:
        cursor.close()
    except BaseException:
        pass

    return False


def _require_internal_recovery_connections_closed(owner):
    """Reject further recovery work while a tracked connection is open."""

    with owner._guard:
        owner.require_ownership()

        connections = owner._internal_recovery_connections

        connections[:] = [
            connection
            for connection in connections
            if not _internal_recovery_connection_closed(connection)
        ]

        if connections:
            raise BulkScrapeRecoveryError(
                "Internal recovery connection closure is unconfirmed. "
                "Recovery ownership retained; restart required."
            )

        _retained_internal_recovery_owners.pop(
            id(owner),
            None,
        )


def _track_internal_recovery_connection(owner, connection):
    """Associate a newly opened connection with its current owner."""

    with owner._guard:
        owner.require_ownership()

        owner._internal_recovery_connections.append(connection)

        _retained_internal_recovery_owners[id(owner)] = owner


def _close_internal_recovery_connection(owner, connection):
    """Attempt closure twice and preserve any closure anomaly.

    A successful retry permits ownership release, but does not authorize
    journal cleanup during the operation that encountered the anomaly.
    """

    with owner._guard:
        first_error = None

        for attempt in range(2):
            try:
                connection.close()

            except BaseException as exc:
                if first_error is None:
                    first_error = exc

            if _internal_recovery_connection_closed(connection):
                owner._internal_recovery_connections[:] = [
                    tracked
                    for tracked in owner._internal_recovery_connections
                    if tracked is not connection
                ]

                if not owner._internal_recovery_connections:
                    _retained_internal_recovery_owners.pop(
                        id(owner),
                        None,
                    )

                if first_error is not None:
                    raise first_error

                return

            if first_error is None:
                first_error = BulkScrapeRecoveryError(
                    "Internal recovery connection closure is unconfirmed."
                )

        _retained_internal_recovery_owners[id(owner)] = owner

        raise BulkScrapeRecoveryError(
            "Internal recovery connection closure is unconfirmed. "
            "Recovery ownership retained; restart required."
        ) from first_error


class OwnedRecoveryJournal:
    """Recovery journal access under exclusive OS ownership.

    All cooperating callers must use the same trusted local
    recovery directory.

    This interface does not authorize journal deletion or
    determine whether a database transaction committed.
    """

    def __init__(self, directory):
        directory = _journal_path(directory)

        try:
            directory = directory.resolve(strict=True)

            if not directory.is_dir():
                raise BulkScrapeRecoveryError(
                    "Recovery directory is not a directory."
                )

        except BulkScrapeRecoveryError:
            raise

        except (OSError, RuntimeError, ValueError) as exc:
            raise BulkScrapeRecoveryError(
                "Recovery directory could not be resolved."
            ) from exc

        self._directory = directory

        self._journal = (
            directory / RECOVERY_JOURNAL_FILENAME
        )

        self._lock = RecoveryOperationLock(
            directory / RECOVERY_LOCK_FILENAME
        )

        self._guard = threading.RLock()
        self._owner_thread = None
        self._poisoned = False
        self._ownership_lifetime = None
        self._internal_recovery_connections = []

    @property
    def directory(self):
        return self._directory

    @property
    def journal_path(self):
        return self._journal

    @property
    def lock_path(self):
        return self._lock.path

    @property
    def acquired(self):
        with self._guard:
            return (
                not self._poisoned
                and self._ownership_lifetime is not None
                and self._owner_thread
                    is threading.current_thread()
                and self._lock.acquired
            )

    def require_ownership(self):
        with self._guard:

            if not self.acquired:
                raise BulkScrapeRecoveryError(
                    "Owned recovery journal access "
                    "requires active ownership."
                )

            self._lock.require_ownership()

            try:
                descriptor_info = os.fstat(
                    self._lock._descriptor
                )

                path_info = self.lock_path.lstat()

                if (
                    not stat.S_ISREG(path_info.st_mode)
                    or not os.path.samestat(
                        descriptor_info,
                        path_info,
                    )
                ):
                    raise BulkScrapeRecoveryError(
                        "Recovery lock identity changed."
                    )

            except BulkScrapeRecoveryError:
                raise

            except OSError as exc:
                raise BulkScrapeRecoveryError(
                    "Recovery lock identity "
                    "could not be verified."
                ) from exc

    def acquire(self):
        with self._guard:

            if self._poisoned:
                raise BulkScrapeRecoveryError(
                    "Recovery ownership state is uncertain."
                )

            if self._owner_thread is not None:
                raise BulkScrapeRecoveryError(
                    "Recovery journal already acquired."
                )

            self._lock.acquire()

            self._owner_thread = (
                threading.current_thread()
            )
            self._ownership_lifetime = object()

            try:
                self.require_ownership()

            except BaseException:
                try:
                    self.release()
                except BaseException:
                    self._poisoned = True
                    raise
                raise

            return self

    def release(self):
        with self._guard:

            if (
                self._poisoned
                or self._owner_thread
                    is not threading.current_thread()
                or not self._lock.acquired
            ):
                raise BulkScrapeRecoveryError(
                    "Recovery journal release "
                    "requires confirmed ownership."
                )

            # Never release operating-system ownership while an
            # associated internal SQLite connection remains open.
            if self._internal_recovery_connections:
                _require_internal_recovery_connections_closed(self)

            # Invalidate lifetime authorization before
            # attempting to release operating-system ownership.
            self._ownership_lifetime = None

            try:
                self._lock.release()

            except BaseException:
                self._poisoned = True
                raise

            self._owner_thread = None

    def read(self):
        with self._guard:

            self.require_ownership()

            return read_recovery_journal(
                self._journal
            )

    def create(self, operation):
        with self._guard:

            self.require_ownership()

            return write_recovery_journal(
                self._journal,
                operation,
            )

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False

    def capture_ownership_lifetime(self):
        """Return an opaque, process-local ownership identity.

        This identity is valid only for the current uninterrupted
        acquisition. It is not a persistent recovery credential.
        """

        with self._guard:

            self.require_ownership()

            return self._ownership_lifetime

    def require_ownership_lifetime(self, lifetime):
        """Require the exact original ownership acquisition."""

        with self._guard:

            self.require_ownership()

            if (
                lifetime is None
                or lifetime is not self._ownership_lifetime
            ):
                raise BulkScrapeRecoveryError(
                    "Recovery ownership lifetime changed."
                )



def _reconciliation_result(
    status,
    operation=None,
    receipt=None,
    message="",
):
    """Return detached recovery evidence.

    No reconciliation result independently authorizes
    journal deletion or new bulk storage.
    """

    return {
        "status": status,
        "operation": (
            dict(operation)
            if operation is not None
            else None
        ),
        "receipt": (
            dict(receipt)
            if receipt is not None
            else None
        ),
        "stored_count": (
            receipt["stored_count"]
            if status == "committed"
            else None
        ),
        "message": message,
    }


def _receipt_matches_operation(operation, receipt):
    """Compare the complete shared operation identity."""

    operation = validate_recovery_operation(operation)

    if not isinstance(receipt, dict):
        return False

    if set(receipt) != set(_RECEIPT_FIELDS):
        return False

    receipt = _validate_receipt_fields(
        *(receipt[field] for field in _RECEIPT_FIELDS)
    )

    for field in (
        "operation_id",
        "database_id",
        "session_id",
        "scraper_id",
        "batch_digest",
    ):
        if receipt[field] != operation[field]:
            return False

    return (
        receipt["stored_count"]
        == operation["expected_count"]
    )


def reconcile_recovery_journal(
    owned_journal,
    database_path,
):
    """Inspect persistent recovery evidence without changing it.

    Requires an exclusively owned recovery journal and opens
    its own read-only SQLite connection.

    A missing receipt is unresolved, not proof of rollback.
    The database schema is never created or repaired here.
    No journal or receipt is deleted by this function.

    All cooperating callers must use the same trusted local
    recovery directory and database path.
    """

    import sqlite3

    if not isinstance(
        owned_journal,
        OwnedRecoveryJournal,
    ):
        raise BulkScrapeRecoveryError(
            "An owned recovery journal is required."
        )

    with owned_journal._guard:

        owned_journal.require_ownership()

        operation = None

        try:
            _require_internal_recovery_connections_closed(
                owned_journal
            )

            operation = owned_journal.read()

            if operation is None:
                return _reconciliation_result(
                    "no_journal",
                    message=(
                        "No outstanding recovery journal."
                    ),
                )

            operation = validate_recovery_operation(
                operation
            )

            database = _journal_path(database_path)

            database = database.resolve(strict=True)

            if not database.is_file():
                raise BulkScrapeRecoveryError(
                    "Recovery database is not a file."
                )

            database_uri = (
                database.as_uri() + "?mode=ro"
            )

            connection = sqlite3.connect(
                database_uri,
                uri=True,
                timeout=5.0,
            )

            try:
                _track_internal_recovery_connection(
                    owned_journal,
                    connection,
                )

                connection.execute(
                    "PRAGMA query_only = ON"
                )

                connection.execute(
                    "PRAGMA foreign_keys = ON"
                )

                if _query_rows(
                    connection,
                    "PRAGMA query_only",
                ) != [(1,)]:
                    raise BulkScrapeRecoveryError(
                        "Read-only verification failed."
                    )

                if _query_rows(
                    connection,
                    "PRAGMA foreign_keys",
                ) != [(1,)]:
                    raise BulkScrapeRecoveryError(
                        "Foreign key verification failed."
                    )

                connection.execute("BEGIN")

                temporary_objects = _query_rows(
                    connection,
                    """
                    SELECT name
                    FROM sqlite_temp_master
                    WHERE name IN (?, ?)
                    """,
                    (IDENTITY_TABLE, RECEIPT_TABLE),
                )

                if temporary_objects:
                    raise BulkScrapeRecoveryError(
                        "Unexpected temporary recovery objects."
                    )

                database_id = read_database_identity(
                    connection
                )

                if database_id != operation["database_id"]:

                    result = _reconciliation_result(
                        "database_mismatch",
                        operation=operation,
                        message=(
                            "Recovery database identity "
                            "does not match the journal."
                        ),
                    )

                else:

                    violations = _query_rows(
                        connection,
                        "PRAGMA foreign_key_check("
                        "bulk_scrape_receipts)",
                    )

                    if violations:
                        raise BulkScrapeRecoveryError(
                            "Recovery receipt foreign key "
                            "violations detected."
                        )

                    receipt = read_transaction_receipt(
                        connection,
                        operation["operation_id"],
                        database_id,
                    )

                    if receipt is None:

                        result = _reconciliation_result(
                            "receipt_missing",
                            operation=operation,
                            message=(
                                "No committed receipt found. "
                                "Transaction outcome remains "
                                "unresolved."
                            ),
                        )

                    elif not _receipt_matches_operation(
                        operation,
                        receipt,
                    ):

                        result = _reconciliation_result(
                            "receipt_mismatch",
                            operation=operation,
                            receipt=receipt,
                            message=(
                                "Transaction receipt does "
                                "not match recovery journal."
                            ),
                        )

                    else:

                        result = _reconciliation_result(
                            "committed",
                            operation=operation,
                            receipt=receipt,
                            message=(
                                "Matching committed "
                                "transaction receipt verified."
                            ),
                        )

                if not connection.in_transaction:
                    raise BulkScrapeRecoveryError(
                        "Recovery read snapshot ended "
                        "unexpectedly."
                    )

                connection.rollback()

                if connection.in_transaction:
                    raise BulkScrapeRecoveryError(
                        "Recovery read snapshot could "
                        "not be closed."
                    )

            finally:
                _close_internal_recovery_connection(
                    owned_journal,
                    connection,
                )

            _require_internal_recovery_connections_closed(
                owned_journal
            )

            owned_journal.require_ownership()

            if owned_journal.read() != operation:
                raise BulkScrapeRecoveryError(
                    "Recovery journal changed "
                    "during reconciliation."
                )

            return result

        except (
            BulkScrapeRecoveryError,
            sqlite3.Error,
            OSError,
            ValueError,
            RuntimeError,
        ) as exc:

            return _reconciliation_result(
                "recovery_error",
                operation=operation,
                message=(
                    "Recovery evidence could not be "
                    "verified: " + str(exc)
                ),
            )


def _cleanup_file_identity(path):
    """Capture the identity of an existing regular file."""

    try:
        information = path.lstat()

        if not stat.S_ISREG(information.st_mode):
            raise BulkScrapeRecoveryError(
                "Recovery cleanup requires a regular file."
            )

        return (
            information.st_dev,
            information.st_ino,
            information.st_size,
            information.st_mtime_ns,
            information.st_ctime_ns,
        )

    except OSError as exc:
        raise BulkScrapeRecoveryError(
            "Recovery cleanup file identity "
            "could not be verified."
        ) from exc


def _sync_recovery_cleanup_directory(directory):
    """Synchronize directory metadata where supported.

    Windows does not expose portable directory fsync
    through this interface. Report that limitation
    rather than claiming confirmed power-loss durability.
    """

    if os.name == "nt":
        return False

    descriptor = os.open(
        str(directory),
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )

    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

    return True



def _recover_artwork_record(record, action):
    """Route a validated journal record to its filesystem backend."""

    if action not in ("rollback", "finalize"):
        raise BulkScrapeRecoveryError(
            "Invalid artwork recovery action."
        )

    if record["final_path"].lower().startswith("smb://"):

        from .vfs_artwork_backend import KodiVFSArtworkBackend
        from .vfs_artwork_transaction import VFSArtworkTransaction

        transaction = VFSArtworkTransaction(
            KodiVFSArtworkBackend()
        )

        if action == "rollback":
            transaction.rollback(record)
        else:
            transaction.finalize(record)

        return

    from .bulk_artwork_files import (
        rollback_artwork_replacement,
        finalize_artwork_replacement,
    )

    if action == "rollback":
        rollback_artwork_replacement(record)
    else:
        finalize_artwork_replacement(record)


def clear_committed_recovery_journal(
    owned_journal,
    database_path,
    expected_operation_id,
):
    """Remove only a freshly verified committed journal.

    The caller must retain exclusive recovery ownership.

    This function never accepts a cached reconciliation
    result as cleanup authorization.

    Database receipts are retained. No database writes
    are performed.

    All cooperating database replacement and recovery
    operations must use the same recovery ownership lock.
    File identity checks detect observable replacement
    but do not eliminate races with noncooperating tools.
    """

    if not isinstance(
        owned_journal,
        OwnedRecoveryJournal,
    ):
        raise BulkScrapeRecoveryError(
            "An owned recovery journal is required."
        )

    if not _valid_identifier(expected_operation_id):
        raise BulkScrapeRecoveryError(
            "Invalid expected cleanup operation."
        )

    with owned_journal._guard:

        owned_journal.require_ownership()

        operation = owned_journal.read()

        if operation is None:
            raise BulkScrapeRecoveryError(
                "No recovery journal exists to clear."
            )

        operation = validate_recovery_operation(
            operation
        )

        if (
            operation["operation_id"]
            != expected_operation_id
        ):
            raise BulkScrapeRecoveryError(
                "Recovery cleanup operation mismatch."
            )

        journal_path = owned_journal.journal_path

        journal_identity = _cleanup_file_identity(
            journal_path
        )

        try:
            requested_database = _journal_path(
                database_path
            )

            database = requested_database.resolve(
                strict=True
            )

        except (OSError, RuntimeError, ValueError) as exc:
            raise BulkScrapeRecoveryError(
                "Recovery cleanup database unavailable."
            ) from exc

        database_identity = _cleanup_file_identity(
            database
        )

        result = reconcile_recovery_journal(
            owned_journal,
            database,
        )

        if result["status"] != "committed":
            raise BulkScrapeRecoveryError(
                "Recovery cleanup not authorized: "
                + result["status"]
            )

        if result["operation"] != operation:
            raise BulkScrapeRecoveryError(
                "Recovery cleanup evidence changed."
            )

        if not _receipt_matches_operation(
            operation,
            result["receipt"],
        ):
            raise BulkScrapeRecoveryError(
                "Recovery cleanup receipt mismatch."
            )

        owned_journal.require_ownership()

        if owned_journal.read() != operation:
            raise BulkScrapeRecoveryError(
                "Recovery journal changed before cleanup."
            )

        if (
            _cleanup_file_identity(journal_path)
            != journal_identity
        ):
            raise BulkScrapeRecoveryError(
                "Recovery journal identity changed."
            )

        try:
            current_database = requested_database.resolve(
                strict=True
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise BulkScrapeRecoveryError(
                "Recovery database path changed."
            ) from exc

        if (
            current_database != database
            or _cleanup_file_identity(database)
                != database_identity
        ):
            raise BulkScrapeRecoveryError(
                "Recovery database identity changed "
                "before cleanup."
            )

        owned_journal.require_ownership()

        _require_internal_recovery_connections_closed(
            owned_journal
        )

        if operation.get("artwork_replacements"):
            for record in operation["artwork_replacements"]:
                owned_journal.require_ownership()
                _recover_artwork_record(record, "finalize")

            if owned_journal.read() != operation:
                raise BulkScrapeRecoveryError(
                    "Artwork recovery evidence changed."
                )

        try:
            journal_path.unlink()

        except OSError as exc:
            raise BulkScrapeRecoveryError(
                "Committed recovery journal "
                "could not be removed."
            ) from exc

        # Do not remove the stable ownership lock.
        # Do not remove the committed database receipt.

        if owned_journal.read() is not None:
            raise BulkScrapeRecoveryError(
                "Recovery journal removal "
                "could not be verified."
            )

        owned_journal.require_ownership()

        directory_sync_confirmed = False
        warnings = []

        try:
            directory_sync_confirmed = (
                _sync_recovery_cleanup_directory(
                    owned_journal.directory
                )
            )

        except OSError:
            warnings.append(
                "Journal removed, but directory "
                "synchronization failed."
            )

        if (
            not directory_sync_confirmed
            and not warnings
        ):
            warnings.append(
                "Journal removed, but portable directory "
                "synchronization is unavailable."
            )

        outcome = {
            "status": "cleared",
            "operation": dict(operation),
            "receipt": dict(result["receipt"]),
            "stored_count": result["stored_count"],
            "directory_sync_confirmed": (
                directory_sync_confirmed
            ),
        }

        if warnings:
            outcome["warnings"] = warnings

        return outcome


import sqlite3


class RecoveryRollbackScope:
    """Internal rollback lifecycle for one fresh journal.

    The coordinator must supply a fresh UOW with an active
    transaction, before performing any bulk ROM writes.

    The coordinator must not commit, replace or restart
    that transaction and subsequently request rollback
    cleanup through this scope.

    This is an internal correctness contract, not a security
    boundary against arbitrary Python or external processes.
    """

    def __init__(
        self,
        owned_journal,
        database_path,
        operation,
        unit_of_work,
    ):

        if not isinstance(
            owned_journal,
            OwnedRecoveryJournal,
        ):
            raise BulkScrapeRecoveryError(
                "Owned recovery journal required."
            )

        self._owner = owned_journal
        self._operation = validate_recovery_operation(
            operation
        )
        self._uow = unit_of_work
        self._used = False
        self._commit_started = False

        with owned_journal._guard:

            self._lifetime = (
                owned_journal.capture_ownership_lifetime()
            )

            if owned_journal.read() is not None:
                raise BulkScrapeRecoveryError(
                    "Existing recovery evidence must be resolved."
                )

            try:
                self._requested_database = _journal_path(
                    database_path
                )

                self._database = (
                    self._requested_database.resolve(
                        strict=True
                    )
                )

                self._connection = unit_of_work.conn

                if not self._connection.in_transaction:
                    raise BulkScrapeRecoveryError(
                        "Active transaction required."
                    )

                if (
                    unit_of_work.connection_closure_confirmed
                    is not False
                ):
                    raise BulkScrapeRecoveryError(
                        "Open connection evidence required."
                    )

                if unit_of_work._commit is not False:
                    raise BulkScrapeRecoveryError(
                        "Deferred commit is not permitted."
                    )

                self._verify_database_binding()

                identity = read_database_identity(
                    self._connection
                )

                if (
                    identity
                    != self._operation["database_id"]
                ):
                    raise BulkScrapeRecoveryError(
                        "Rollback database identity mismatch."
                    )

                receipt = read_transaction_receipt(
                    self._connection,
                    self._operation["operation_id"],
                    identity,
                )

                if receipt is not None:
                    raise BulkScrapeRecoveryError(
                        "Operation already has a receipt."
                    )

                self._database_identity = (
                    _cleanup_file_identity(
                        self._database
                    )[:2]
                )

            except BulkScrapeRecoveryError:
                raise

            except (
                OSError,
                RuntimeError,
                ValueError,
                AttributeError,
                sqlite3.Error,
            ) as exc:
                raise BulkScrapeRecoveryError(
                    "Rollback scope could not be initialized."
                ) from exc

            # Only a newly created journal can receive
            # in-process rollback authorization.

            owned_journal.create(self._operation)

            self._journal_identity = (
                _cleanup_file_identity(
                    owned_journal.journal_path
                )
            )

            self._verify_evidence()

    def _verify_database_binding(self):

        rows = _query_rows(
            self._connection,
            "PRAGMA database_list",
        )

        main = [
            row[2]
            for row in rows
            if row[1] == "main"
        ]

        if (
            len(main) != 1
            or not main[0]
            or Path(main[0]).resolve(strict=True)
                != self._database
        ):
            raise BulkScrapeRecoveryError(
                "Transaction belongs to another database."
            )

    def _verify_database_file(self):

        try:
            current = (
                self._requested_database.resolve(
                    strict=True
                )
            )

            if (
                current != self._database
                or _cleanup_file_identity(current)[:2]
                    != self._database_identity
            ):
                raise BulkScrapeRecoveryError(
                    "Rollback database file changed."
                )

        except (OSError, RuntimeError, ValueError) as exc:
            raise BulkScrapeRecoveryError(
                "Rollback database file could not be verified."
            ) from exc

    def _verify_evidence(self):

        self._owner.require_ownership_lifetime(
            self._lifetime
        )

        if self._owner.read() != self._operation:
            raise BulkScrapeRecoveryError(
                "Rollback journal evidence changed."
            )

        if (
            _cleanup_file_identity(
                self._owner.journal_path
            )
            != self._journal_identity
        ):
            raise BulkScrapeRecoveryError(
                "Rollback journal identity changed."
            )

        self._verify_database_file()

    def mark_commit_started(self):
        """Permanently disable this rollback cleanup path."""

        with self._owner._guard:

            self._verify_evidence()

            if self._used or self._commit_started:
                raise BulkScrapeRecoveryError(
                    "Rollback scope is no longer available."
                )

            self._commit_started = True

    def _verify_no_committed_receipt(self):

        # Use an independent, read-only connection.
        # Never create a missing database.

        _require_internal_recovery_connections_closed(
            self._owner
        )

        connection = sqlite3.connect(
            self._database.as_uri() + "?mode=ro",
            uri=True,
        )

        try:
            _track_internal_recovery_connection(
                self._owner,
                connection,
            )

            connection.execute(
                "PRAGMA query_only = ON"
            )

            connection.execute("BEGIN")

            identity = read_database_identity(
                connection
            )

            if (
                identity
                != self._operation["database_id"]
            ):
                raise BulkScrapeRecoveryError(
                    "Rollback database identity changed."
                )

            receipt = read_transaction_receipt(
                connection,
                self._operation["operation_id"],
                identity,
            )

            if receipt is not None:
                raise BulkScrapeRecoveryError(
                    "Committed receipt prohibits rollback cleanup."
                )

        finally:
            _close_internal_recovery_connection(
                self._owner,
                connection,
            )

        _require_internal_recovery_connections_closed(
            self._owner
        )

    def rollback_and_clear(self):
        """Rollback, close and verify before journal removal.

        Any failure consumes this authorization.
        Uncertain evidence is retained for recovery.
        """

        with self._owner._guard:

            self._verify_evidence()

            if self._used or self._commit_started:
                raise BulkScrapeRecoveryError(
                    "Rollback cleanup is not authorized."
                )

            self._used = True

            try:
                if (
                    self._uow.conn
                    is not self._connection
                ):
                    raise BulkScrapeRecoveryError(
                        "Rollback connection changed."
                    )

                if not self._connection.in_transaction:
                    raise BulkScrapeRecoveryError(
                        "Original transaction is not active."
                    )

                if (
                    self._uow.connection_closure_confirmed
                    is not False
                ):
                    raise BulkScrapeRecoveryError(
                        "Original connection state changed."
                    )

                self._verify_database_binding()

                # Perform the actual rollback through the UOW.
                # This also clears deferred commit authorization.

                self._uow.rollback()

                if (
                    self._connection.in_transaction
                    or self._uow._commit is not False
                ):
                    raise BulkScrapeRecoveryError(
                        "Rollback could not be confirmed."
                    )

                self._uow.close_session()

                if (
                    self._uow.connection_closure_confirmed
                    is not True
                ):
                    raise BulkScrapeRecoveryError(
                        "Connection closure could not be confirmed."
                    )

                # Verify that the original SQLite connection
                # actually rejects further operations.

                try:
                    self._connection.execute("SELECT 1")
                except sqlite3.ProgrammingError:
                    pass
                else:
                    raise BulkScrapeRecoveryError(
                        "Original connection remains usable."
                    )

                self._verify_evidence()

                self._verify_no_committed_receipt()

                self._verify_evidence()

                _require_internal_recovery_connections_closed(
                    self._owner
                )

                if self._operation.get("artwork_replacements"):
                    for record in reversed(
                        self._operation["artwork_replacements"]
                    ):
                        self._owner.require_ownership_lifetime(
                            self._lifetime
                        )

                        _recover_artwork_record(record, "rollback")

                    self._verify_evidence()

                self._owner.journal_path.unlink()

                if self._owner.read() is not None:
                    raise BulkScrapeRecoveryError(
                        "Rollback journal removal unconfirmed."
                    )

                self._owner.require_ownership_lifetime(
                    self._lifetime
                )

            except BulkScrapeRecoveryError:
                raise

            except (
                OSError,
                RuntimeError,
                ValueError,
                AttributeError,
                sqlite3.Error,
            ) as exc:
                raise BulkScrapeRecoveryError(
                    "Rollback cleanup could not be confirmed."
                ) from exc

            synchronized = False
            warnings = []

            try:
                synchronized = (
                    _sync_recovery_cleanup_directory(
                        self._owner.directory
                    )
                )
            except OSError:
                warnings.append(
                    "Journal removed, but directory "
                    "synchronization failed."
                )

            if not synchronized and not warnings:
                warnings.append(
                    "Journal removed, but portable directory "
                    "synchronization is unavailable."
                )

            outcome = {
                "status": "cleared",
                "transaction_outcome": "not_committed",
                "operation": dict(self._operation),
                "stored_count": 0,
                "directory_sync_confirmed": synchronized,
            }

            if warnings:
                outcome["warnings"] = warnings

            return outcome


class RecoveryTransactionGuard:
    """Prevent unintended SQLite transaction-control statements.

    Intended for a fresh, dedicated storage connection with
    no pre-existing authorizer.

    This is protection against accidental transaction-control
    operations, not a sandbox for arbitrary Python code.

    The coordinator must retain exclusive lifecycle control
    of the connection and its authorizer.
    """

    def __init__(self, connection):
        self._connection = connection
        self._installed = False
        self._used = False
        self._violated = False
        self._violation = None

    @property
    def active(self):
        return self._installed

    @property
    def violated(self):
        return self._violated

    @property
    def violation(self):
        return self._violation

    def _authorize(
        self,
        action,
        argument1,
        argument2,
        database,
        trigger,
    ):
        import sqlite3

        if action in (
            sqlite3.SQLITE_TRANSACTION,
            sqlite3.SQLITE_SAVEPOINT,
        ):
            self._violated = True

            if self._violation is None:
                self._violation = (
                    action,
                    argument1,
                    argument2,
                )

            return sqlite3.SQLITE_DENY

        return sqlite3.SQLITE_OK

    def install(self):
        if self._used:
            raise BulkScrapeRecoveryError(
                "Transaction guard cannot be reused."
            )

        if not self._connection.in_transaction:
            raise BulkScrapeRecoveryError(
                "An active storage transaction is required."
            )

        self._used = True

        self._connection.set_authorizer(
            self._authorize
        )

        self._installed = True

        return self

    def require_intact(self, connection):
        if not self._installed:
            raise BulkScrapeRecoveryError(
                "Transaction guard is not active."
            )

        if connection is not self._connection:
            raise BulkScrapeRecoveryError(
                "Storage connection was replaced."
            )

        if self._violated:
            raise BulkScrapeRecoveryError(
                "Unauthorized transaction control was attempted."
            )

        if not connection.in_transaction:
            raise BulkScrapeRecoveryError(
                "Original storage transaction is no longer active."
            )

    def release(self):
        if not self._installed:
            raise BulkScrapeRecoveryError(
                "Transaction guard is not active."
            )

        # Python before 3.11 cannot reliably remove
        # an SQLite authorizer by passing None.
        # Restore normal authorization only at the
        # coordinator-controlled transaction boundary.
        import sqlite3

        self._connection.set_authorizer(
            lambda *args: sqlite3.SQLITE_OK
        )

        self._installed = False

    def __enter__(self):
        return self.install()

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback,
    ):
        self.release()

        return False
