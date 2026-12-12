"""Persistent recovery protection for database maintenance.

Database creation, reset and migration must not overlap
bulk result storage or destroy unresolved recovery evidence.

The caller must hold this guard for the entire maintenance
operation. Nested maintenance must reuse the outer scope
rather than acquiring a second independent guard.
"""

from contextlib import contextmanager

from resources.lib.bulk_scrape_recovery import (
    BulkScrapeRecoveryError,
    OwnedRecoveryJournal,
)


@contextmanager
def database_maintenance_guard(journal_directory):
    """Permit maintenance only while recovery evidence is absent.

    The same ownership lock used by bulk storage is retained
    until the protected maintenance operation exits.

    Existing or unreadable recovery evidence is never removed
    by this guard.
    """
    owner = OwnedRecoveryJournal(journal_directory)

    with owner:
        lifetime = owner.capture_ownership_lifetime()

        if owner.read() is not None:
            raise BulkScrapeRecoveryError(
                "Database maintenance is blocked by unresolved "
                "bulk storage recovery evidence."
            )

        owner.require_ownership_lifetime(lifetime)

        yield

        owner.require_ownership_lifetime(lifetime)
