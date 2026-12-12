"""Trusted operation state for system scraping."""

import copy
import threading
import uuid


class SystemScrapeSessionError(RuntimeError):
    pass


class SystemScrapeSessionManager:

    def __init__(self):
        self._lock = threading.RLock()
        self._active = None

    def create(
        self,
        collection_id,
        scraper_id,
        collection_name,
        approved_settings,
        artwork_directories,
        original_artwork,
    ):
        for value in (
            collection_id,
            scraper_id,
            collection_name,
        ):
            if not isinstance(value, str) or not value.strip():
                raise SystemScrapeSessionError(
                    "Invalid system scrape identity."
                )

        for value in (
            approved_settings,
            artwork_directories,
            original_artwork,
        ):
            if not isinstance(value, dict):
                raise SystemScrapeSessionError(
                    "Invalid system scrape configuration."
                )

        if set(artwork_directories) != set(original_artwork):
            raise SystemScrapeSessionError(
                "Artwork authorization inventory mismatch."
            )

        for asset_id, directory in artwork_directories.items():
            if (
                not isinstance(asset_id, str)
                or not asset_id.strip()
                or not isinstance(directory, str)
                or not directory.strip()
            ):
                raise SystemScrapeSessionError(
                    "Invalid authorized artwork directory."
                )

            original = original_artwork[asset_id]

            if not isinstance(original, str):
                raise SystemScrapeSessionError(
                    "Invalid original artwork reference."
                )

        with self._lock:
            if self._active is not None:
                raise SystemScrapeSessionError(
                    "Another system scrape is already active."
                )

            operation_id = uuid.uuid4().hex

            self._active = {
                "operation_id": operation_id,
                "collection_id": collection_id,
                "scraper_id": scraper_id,
                "collection_name": collection_name,
                "approved_settings": copy.deepcopy(
                    approved_settings
                ),
                "artwork_directories": copy.deepcopy(
                    artwork_directories
                ),
                "original_artwork": copy.deepcopy(
                    original_artwork
                ),
                "state": "running",
            }

            return operation_id

    def _require_active(self, operation_id):
        if (
            self._active is None
            or self._active["operation_id"] != operation_id
        ):
            raise SystemScrapeSessionError(
                "Unknown or stale system scrape operation."
            )

        return self._active

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._active)

    def begin_storage(
        self,
        operation_id,
        collection_id,
        scraper_id,
    ):
        with self._lock:
            active = self._require_active(operation_id)

            if active["state"] != "running":
                raise SystemScrapeSessionError(
                    "System scrape is not available for storage."
                )

            if (
                active["collection_id"] != collection_id
                or active["scraper_id"] != scraper_id
            ):
                raise SystemScrapeSessionError(
                    "System scrape submission identity mismatch."
                )

            result = copy.deepcopy(active)
            active["state"] = "storing"
            result["state"] = "storing"

            return result

    def cancel(self, operation_id):
        with self._lock:
            active = self._require_active(operation_id)

            if active["state"] != "running":
                raise SystemScrapeSessionError(
                    "Cannot cancel system storage in progress."
                )

            self._active = None

    def require_recovery(self, operation_id):
        with self._lock:
            active = self._require_active(operation_id)

            if active["state"] != "storing":
                raise SystemScrapeSessionError(
                    "No system storage operation to recover."
                )

            active["state"] = "recovery_required"

    def finish(self, operation_id):
        with self._lock:
            active = self._require_active(operation_id)

            if active["state"] != "storing":
                raise SystemScrapeSessionError(
                    "System storage cannot be finalized."
                )

            self._active = None


    def mark_completed(self, operation_id):
        """Retain confirmed storage until provider completion."""

        with self._lock:
            active = self._require_active(operation_id)

            if active["state"] != "storing":
                raise SystemScrapeSessionError(
                    "System storage cannot be marked completed."
                )

            active["state"] = "completed"


    def accept_provider_outcome(
        self,
        operation_id,
        collection_id,
        scraper_id,
        reported,
    ):
        """Resolve a provider outcome without overriding storage."""

        for value in (
            operation_id,
            collection_id,
            scraper_id,
        ):
            if not isinstance(value, str) or not value.strip():
                raise SystemScrapeSessionError(
                    "Invalid system provider outcome identity."
                )

        if reported not in (
            "submitted",
            "cancelled",
            "failed",
            "submission_unconfirmed",
        ):
            raise SystemScrapeSessionError(
                "Invalid system provider outcome."
            )

        with self._lock:

            active = self._require_active(operation_id)

            if (
                active["collection_id"] != collection_id
                or active["scraper_id"] != scraper_id
            ):
                raise SystemScrapeSessionError(
                    "System provider outcome identity mismatch."
                )

            state = active["state"]

            if state in (
                "storing",
                "recovery_required",
            ):

                if state == "storing":

                    # Retain the first valid provider notification.
                    # Storage remains the sole authority over the
                    # eventual transaction result.
                    if "pending_provider_outcome" not in active:
                        active["pending_provider_outcome"] = reported

                return {
                    "action": "preserve",
                    "state": state,
                    "session": copy.deepcopy(active),
                }

            if state == "completed":

                # Confirmed database storage takes precedence
                # over the provider's reported outcome.
                result = {
                    "action": "continue",
                    "state": "completed",
                    "session": copy.deepcopy(active),
                }

                self._active = None

                return result

            if state == "failed":

                result = {
                    "action": "stop",
                    "state": "failed",
                    "session": copy.deepcopy(active),
                }

                self._active = None

                return result

            if state != "running":
                raise SystemScrapeSessionError(
                    "Unexpected system scrape state."
                )

            # No verified storage exists. A provider report
            # alone cannot establish successful completion.
            result = {
                "action": "stop",
                "state": (
                    "cancelled"
                    if reported == "cancelled"
                    else "failed"
                ),
                "session": copy.deepcopy(active),
            }

            self._active = None

            return result


    def mark_failed(self, operation_id):
        """Retain confirmed storage failure until provider completion."""

        with self._lock:

            active = self._require_active(operation_id)

            if active["state"] != "storing":
                raise SystemScrapeSessionError(
                    "System storage cannot be marked failed."
                )

            active["state"] = "failed"


    def get_pending_provider_outcome(self, operation_id):
        """Return a deferred notification after storage resolves."""

        with self._lock:

            active = self._require_active(operation_id)

            if active["state"] not in (
                "completed",
                "failed",
                "recovery_required",
            ):
                return None

            reported = active.get(
                "pending_provider_outcome"
            )

            if reported is None:
                return None

            return {
                "operation_id": active["operation_id"],
                "collection_id": active["collection_id"],
                "scraper_id": active["scraper_id"],
                "outcome": reported,
            }




    def abandon(self, operation_id):
        """Release an explicitly abandoned non-storage session."""

        with self._lock:

            active = self._require_active(operation_id)

            if active["state"] not in (
                "running",
                "completed",
                "failed",
            ):

                raise SystemScrapeSessionError(
                    "Active storage or recovery cannot be abandoned."
                )

            result = copy.deepcopy(active)

            self._active = None

            return result


# Coordinate queue markers and session dispatch.
system_queue_lock = threading.RLock()

system_scrape_sessions = SystemScrapeSessionManager()
