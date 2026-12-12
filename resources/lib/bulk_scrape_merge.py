"""Restricted result merging for AKL bulk scraping.

This module prepares independent ROM copies without writing to
the database or modifying existing scraping workflows.
"""

import copy
import re

from akl import constants
from akl.utils import io
from .domain import g_assetFactory


class BulkScrapeMergeError(ValueError):
    """Invalid bulk scrape merge request."""


_SCALAR_FIELDS = {
    constants.META_TITLE_ID: (
        "m_name",
        "get_name",
        "set_name",
        constants.DEFAULT_META_TITLE,
        "text",
    ),
    constants.META_YEAR_ID: (
        "m_year",
        "get_releaseyear",
        "set_releaseyear",
        constants.DEFAULT_META_YEAR,
        "year",
    ),
    constants.META_GENRE_ID: (
        "m_genre",
        "get_genre",
        "set_genre",
        constants.DEFAULT_META_GENRE,
        "text",
    ),
    constants.META_DEVELOPER_ID: (
        "m_developer",
        "get_developer",
        "set_developer",
        constants.DEFAULT_META_DEVELOPER,
        "text",
    ),
    constants.META_PLOT_ID: (
        "m_plot",
        "get_plot",
        "set_plot",
        constants.DEFAULT_META_PLOT,
        "text",
    ),
    constants.META_RATING_ID: (
        "m_rating",
        "get_rating",
        "set_rating",
        constants.DEFAULT_META_RATING,
        "rating",
    ),
    constants.META_NPLAYERS_ID: (
        "m_nplayers",
        "get_number_of_players",
        "set_number_of_players",
        constants.DEFAULT_META_NPLAYERS,
        "players",
    ),
    constants.META_NPLAYERS_ONLINE_ID: (
        "m_nplayers_online",
        "get_number_of_players_online",
        "set_number_of_players_online",
        constants.DEFAULT_META_NPLAYERS,
        "online_players",
    ),
    constants.META_ESRB_ID: (
        "m_esrb",
        "get_esrb_rating",
        "set_esrb_rating",
        constants.DEFAULT_META_ESRB,
        "text",
    ),
    constants.META_PEGI_ID: (
        "m_pegi",
        "get_pegi_rating",
        "set_pegi_rating",
        constants.DEFAULT_META_PEGI,
        "text",
    ),
}


def _normalize_integer(value):
    """Accept integers and integer strings without truncation."""

    if isinstance(value, bool):
        return None

    if isinstance(value, int):
        return value

    if isinstance(value, str):
        value = value.strip()

        if re.fullmatch(r"[+-]?[0-9]+", value):
            try:
                return int(value)
            except ValueError:
                return None

    return None


def _normalize_scalar(value, field_type):
    """Normalize supported scalar values without inventing data."""

    if value is None:
        return None

    if field_type == "text":
        if not isinstance(value, str):
            return None

        if not value.strip():
            return None

        return value

    if field_type == "year":
        if isinstance(value, bool):
            return None

        if isinstance(value, int):
            if value <= 0:
                return None

            return str(value)

        if isinstance(value, str) and value.strip():
            return value.strip()

        return None

    number = _normalize_integer(value)

    if number is None:
        return None

    if field_type == "rating":
        # Existing domain getter treats zero as an empty rating.
        if 1 <= number <= 100:
            return number

        return None

    if field_type == "players":
        if 1 <= number <= 9223372036854775807:
            return number

        return None

    if field_type == "online_players":
        if 0 <= number <= 9223372036854775807:
            return number

        return None

    raise BulkScrapeMergeError(
        "Unsupported scalar field type."
    )


def _is_missing_scalar(value, default, field_type):
    """Identify missing values and existing AKL placeholders."""

    if value is None:
        return True

    if isinstance(value, str) and not value.strip():
        return True

    if value == default:
        return True

    if field_type in {
        "rating",
        "players",
        "online_players",
    }:
        # Preserve the existing AKL policy that zero player
        # counts may be populated when overwrite is disabled.
        if _normalize_integer(value) == 0:
            return True

    return False


def _validate_metadata_selection(metadata_to_update):
    """Reject invalid or unsupported metadata selections."""

    if not isinstance(
        metadata_to_update,
        (list, tuple, set, frozenset)
    ):
        raise BulkScrapeMergeError(
            "Invalid selected metadata fields."
        )

    allowed = set(_SCALAR_FIELDS)
    allowed.add(constants.META_TAGS_ID)

    selected = set()

    for field_id in metadata_to_update:
        if (
            not isinstance(field_id, str)
            or field_id not in allowed
        ):
            raise BulkScrapeMergeError(
                "Unsupported selected metadata field."
            )

        selected.add(field_id)

    return selected


def merge_scraped_rom_metadata(
    original_rom,
    scraped_rom,
    metadata_to_update,
    overwrite_existing_metadata=False,
    ignore_scrap_title=False,
):
    """Return an independent ROM with approved scalar changes.

    Tags, artwork, extras, scanned data, launchers and other
    protected information are not modified by this function.

    The caller owns session validation and database persistence.
    """

    if not isinstance(overwrite_existing_metadata, bool):
        raise BulkScrapeMergeError(
            "Invalid metadata overwrite setting."
        )

    if not isinstance(ignore_scrap_title, bool):
        raise BulkScrapeMergeError(
            "Invalid ignore scraped title setting."
        )

    selected = _validate_metadata_selection(
        metadata_to_update
    )

    original_id = original_rom.get_id()

    metadata_id = original_rom.get_custom_attribute(
        "metadata_id"
    )

    if not original_id or not metadata_id:
        raise BulkScrapeMergeError(
            "Restricted merge requires an existing ROM."
        )

    scraped_id = scraped_rom.get_custom_attribute("id")

    if scraped_id != original_id:
        raise BulkScrapeMergeError(
            "Scraper result ROM ID mismatch."
        )

    merged_rom = copy.deepcopy(original_rom)

    for field_id, field in _SCALAR_FIELDS.items():

        if field_id not in selected:
            continue

        if (
            field_id == constants.META_TITLE_ID
            and ignore_scrap_title
        ):
            continue

        (
            api_key,
            getter,
            setter,
            default,
            field_type,
        ) = field

        # Read the raw API value to avoid getter coercion,
        # missing-key exceptions and loss of explicit zero.
        incoming = scraped_rom.get_custom_attribute(
            api_key
        )

        normalized = _normalize_scalar(
            incoming,
            field_type
        )

        if normalized is None:
            continue

        existing = getattr(
            original_rom,
            getter
        )()

        if (
            not overwrite_existing_metadata
            and not _is_missing_scalar(
                existing,
                default,
                field_type
            )
        ):
            continue

        if existing == normalized:
            continue

        getattr(
            merged_rom,
            setter
        )(normalized)

    return merged_rom


def _validate_merge_identity(original_rom, scraped_rom):
    """Require a scraper result for the existing ROM."""

    original_id = original_rom.get_id()

    metadata_id = original_rom.get_custom_attribute(
        "metadata_id"
    )

    if not original_id or not metadata_id:
        raise BulkScrapeMergeError(
            "Restricted merge requires an existing ROM."
        )

    if scraped_rom.get_custom_attribute("id") != original_id:
        raise BulkScrapeMergeError(
            "Scraper result ROM ID mismatch."
        )


def _validate_asset_selection(assets_to_update):
    """Allow only supported ROM artwork types."""

    if not isinstance(
        assets_to_update,
        (list, tuple, set, frozenset)
    ):
        raise BulkScrapeMergeError(
            "Invalid selected artwork types."
        )

    allowed = set(constants.ROM_ASSET_ID_LIST)

    selected = []
    seen = set()

    for asset_id in assets_to_update:
        if (
            not isinstance(asset_id, str)
            or asset_id not in allowed
        ):
            raise BulkScrapeMergeError(
                "Unsupported selected artwork type."
            )

        if asset_id not in seen:
            selected.append(asset_id)
            seen.add(asset_id)

    return selected


def merge_scraped_rom_assets(
    original_rom,
    scraped_rom,
    assets_to_update,
    overwrite_existing_assets=False,
):
    """Return an independent ROM with approved artwork changes.

    Existing asset identities, artwork directories and mappings
    are preserved. No physical artwork files are modified.

    The caller owns session validation, file validation and
    database persistence.
    """

    if not isinstance(overwrite_existing_assets, bool):
        raise BulkScrapeMergeError(
            "Invalid artwork overwrite setting."
        )

    selected = _validate_asset_selection(
        assets_to_update
    )

    _validate_merge_identity(
        original_rom,
        scraped_rom
    )

    merged_rom = copy.deepcopy(original_rom)

    if not selected:
        return merged_rom

    incoming_assets = scraped_rom.get_custom_attribute(
        "assets"
    )

    if incoming_assets is None:
        return merged_rom

    if not isinstance(incoming_assets, dict):
        raise BulkScrapeMergeError(
            "Invalid scraper artwork inventory."
        )

    for asset_id in selected:
        incoming = incoming_assets.get(asset_id)

        if not isinstance(incoming, str):
            continue

        if not incoming.strip():
            continue

        # Reject embedded control characters without altering
        # otherwise valid paths or URLs.
        if any(
            ord(character) < 32 or ord(character) == 127
            for character in incoming
        ):
            continue

        original_asset = original_rom.get_asset(asset_id)

        if original_asset is not None:
            if original_asset.get_asset_info_id() != asset_id:
                raise BulkScrapeMergeError(
                    "Original artwork type mismatch."
                )

            if original_asset.get_path() == incoming:
                continue

            if (
                original_asset.is_assigned()
                and not overwrite_existing_assets
            ):
                continue

        if asset_id == constants.ASSET_TRAILER_ID:
            merged_rom.set_trailer(incoming)

        else:
            asset_info = g_assetFactory.get_asset_info(
                asset_id
            )

            if asset_info.id != asset_id:
                raise BulkScrapeMergeError(
                    "Artwork factory returned an unexpected type."
                )

            merged_rom.set_asset(
                asset_info,
                io.FileName(incoming)
            )

        merged_asset = merged_rom.get_asset(asset_id)

        if merged_asset is None:
            raise BulkScrapeMergeError(
                "Merged artwork object was not created."
            )

        if merged_asset.get_asset_info_id() != asset_id:
            raise BulkScrapeMergeError(
                "Merged artwork type mismatch."
            )

        merged_path = merged_asset.get_path()

        if (
            not isinstance(merged_path, str)
            or not merged_path.strip()
        ):
            raise BulkScrapeMergeError(
                "Merged artwork path is invalid."
            )

        if original_asset is None:
            if merged_asset.get_id():
                raise BulkScrapeMergeError(
                    "New artwork contains an unexpected asset ID."
                )

        elif merged_asset.get_id() != original_asset.get_id():
            raise BulkScrapeMergeError(
                "Existing artwork identity changed."
            )

    return merged_rom


def merge_scraped_rom_tags(
    original_rom,
    scraped_rom,
    tags_selected=False,
):
    """Return an independent ROM with additive scraper tags.

    Existing tag names and database IDs are preserved.
    New tags remain without database IDs until persistence.
    Scraper-provided tag IDs are never accepted.
    """

    if not isinstance(tags_selected, bool):
        raise BulkScrapeMergeError(
            "Invalid scraper tag selection setting."
        )

    _validate_merge_identity(
        original_rom,
        scraped_rom
    )

    merged_rom = copy.deepcopy(original_rom)

    if not tags_selected:
        return merged_rom

    incoming_tags = scraped_rom.get_custom_attribute(
        "tags"
    )

    if incoming_tags is None:
        return merged_rom

    if not isinstance(incoming_tags, (list, tuple)):
        raise BulkScrapeMergeError(
            "Invalid scraper tag inventory."
        )

    for tag_name in incoming_tags:
        if not isinstance(tag_name, str):
            continue

        if not tag_name.strip():
            continue

        if any(
            ord(character) < 32 or ord(character) == 127
            for character in tag_name
        ):
            continue

        merged_rom.add_tag(tag_name)

    return merged_rom
