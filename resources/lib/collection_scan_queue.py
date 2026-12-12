"""Shared state helpers for ROM library scan operations."""

import json


PREFIX = "AKL.UpdateCollection."

SCAN_MARKERS = (
    "CollectionID",
    "SourceQueue",
    "OperationID",
)

IMPORT_MARKERS = (
    "ImportCollectionID",
    "ImportOperationID",
)

BULK_MARKERS = (
    "BulkOperationID",
    "BulkCollectionQueue",
    "BulkCancelRequested",
)

ALL_MARKERS = SCAN_MARKERS + IMPORT_MARKERS + BULK_MARKERS


def normalize_ids(values, allow_empty=False):
    """Validate identifiers and preserve their first-seen order."""
    if not isinstance(values, list):
        raise ValueError("Expected a list of identifiers.")

    result = []

    for value in values:
        if (
            not isinstance(value, str)
            or not value.strip()
            or value != value.strip()
            or any(ord(char) < 32 for char in value)
        ):
            raise ValueError("Invalid identifier.")

        if value not in result:
            result.append(value)

    if not result and not allow_empty:
        raise ValueError("Identifier list cannot be empty.")

    return result


def normalize_scan_plan(plan):
    """Validate a confirmed bulk scan plan."""
    if not isinstance(plan, dict):
        raise ValueError("Invalid scan plan.")

    if set(plan) != {"source_ids", "collection_ids"}:
        raise ValueError("Unexpected scan plan fields.")

    return {
        "source_ids": normalize_ids(plan["source_ids"]),
        "collection_ids": normalize_ids(
            plan["collection_ids"],
            allow_empty=True
        ),
    }


def encode_queue(values, allow_empty=False):
    return json.dumps(
        normalize_ids(values, allow_empty=allow_empty)
    )


def decode_queue(value, allow_empty=False):
    if not isinstance(value, str) or not value:
        raise ValueError("Missing queue state.")

    return normalize_ids(
        json.loads(value),
        allow_empty=allow_empty
    )


def has_active_update(get_windowprop):
    """Include incomplete state when checking operation ownership."""
    return any(
        get_windowprop(PREFIX + marker)
        for marker in ALL_MARKERS
    )
