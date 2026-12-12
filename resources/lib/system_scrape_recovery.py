"""Persistent recovery operation construction for system scraping."""

import hashlib
import json
import uuid

from datetime import datetime, timezone

from .bulk_scrape_recovery import (
    BulkScrapeRecoveryError,
    RECOVERY_OPERATION_VERSION,
    ARTWORK_RECOVERY_OPERATION_VERSION,
    _valid_identifier,
    _validate_operation_text,
    _validate_operation_settings,
    _validate_artwork_recovery_records,
    validate_recovery_operation,
)


def create_system_recovery_operation(
    database_id,
    session_id,
    scraper_id,
    collection_id,
    approved_settings,
    artwork_replacements=None,
):
    """Create a validated recovery record for one system scrape.

    The system fingerprint is independent of ROM batch fingerprints.
    Persistent journal and receipt formats remain unchanged.

    This function performs no database or filesystem writes.
    """

    if (
        not _valid_identifier(database_id)
        or not _valid_identifier(session_id)
    ):
        raise BulkScrapeRecoveryError(
            "Invalid system recovery identity."
        )

    scraper_id = _validate_operation_text(
        scraper_id,
        "system recovery scraper identifier",
    )

    collection_id = _validate_operation_text(
        collection_id,
        "system recovery collection identifier",
    )

    settings = _validate_operation_settings(
        approved_settings
    )

    if artwork_replacements is None:
        artwork_replacements = []

    if not isinstance(artwork_replacements, list):
        raise BulkScrapeRecoveryError(
            "Invalid system artwork recovery inventory."
        )

    records = (
        _validate_artwork_recovery_records(
            artwork_replacements
        )
        if artwork_replacements
        else []
    )

    payload = {
        "operation_type": "system_scrape",
        "fingerprint_version": 1,
        "database_id": database_id,
        "session_id": session_id,
        "scraper_id": scraper_id,
        "collection_id": collection_id,
        "approved_settings": settings,
        "artwork_replacements": records,
    }

    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")

    operation = {
        "version": RECOVERY_OPERATION_VERSION,
        "operation_id": uuid.uuid4().hex,
        "database_id": database_id,
        "session_id": session_id,
        "scraper_id": scraper_id,
        "batch_digest": hashlib.sha256(
            serialized
        ).hexdigest(),
        "expected_count": 1,
        "created_at": datetime.now(
            timezone.utc
        ).isoformat(),
    }

    if records:
        operation["version"] = (
            ARTWORK_RECOVERY_OPERATION_VERSION
        )

        operation["artwork_replacements"] = records

    return validate_recovery_operation(operation)
