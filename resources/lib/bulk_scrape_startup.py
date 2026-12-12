"""Independent startup recovery for bulk scrape storage.

Reconciliation runs before database maintenance. Recovery schema
initialization runs after normal AKL database setup and migration.

A successful preflight is not authorization to start bulk scraping.
Only successful post-maintenance initialization establishes readiness.

All cooperating callers must use the same translated local database
path and recovery ownership directory.
"""

import sqlite3
from contextlib import contextmanager

from pathlib import Path

from resources.lib.bulk_scrape_recovery import (
    BulkScrapeRecoveryError,
    OwnedRecoveryJournal,
    initialize_recovery_schema,
    read_database_identity,
    reconcile_recovery_journal,
    clear_committed_recovery_journal,
)



# Retained resources deliberately survive a failed startup call.
# They must not be released while SQLite closure is unconfirmed.
# Process termination is the recovery boundary for these resources.
_retained_startup_resources = []


def _startup_connection_closed(connection):
    """Independently verify that a SQLite connection is closed."""

    if connection is None:
        return True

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


def _close_startup_connection(connection):
    """Attempt closure twice, preserving the first closure error."""

    first_error = None

    for attempt in range(2):
        try:
            connection.close()
        except BaseException as exc:
            if first_error is None:
                first_error = exc

        if _startup_connection_closed(connection):
            if first_error is not None:
                raise first_error

            return

        if first_error is None:
            first_error = BulkScrapeRecoveryError(
                "Startup database closure is unconfirmed."
            )

    raise first_error


@contextmanager
def _startup_ownership(owner, resources):
    """Release ownership only after all tracked connections close."""

    owner.acquire()
    operation_failed = False

    try:
        yield

    except BaseException:
        operation_failed = True
        raise

    finally:
        unclosed = tuple(
            connection
            for connection in resources
            if not _startup_connection_closed(connection)
        )

        if unclosed:
            _retained_startup_resources.append(
                (owner, unclosed)
            )

            # Preserve an existing operation exception, including
            # KeyboardInterrupt. Reject an unexpected normal exit.
            if not operation_failed:
                raise BulkScrapeRecoveryError(
                    "Startup database closure is unconfirmed. "
                    "Recovery ownership retained; restart required."
                )
        else:
            try:
                owner.release()

            except BaseException:
                # Release may have failed before the underlying lock
                # was closed. Retain the owner rather than discard it.
                _retained_startup_resources.append(
                    (owner, ())
                )

                raise


def _startup_result(
    status,
    message,
    *,
    maintenance_allowed=False,
    ready=False,
    database_id=None,
    operation=None,
    stored_count=None,
    warnings=None,
):
    """Return detached startup state without live resources."""

    return {
        "status": status,
        "message": message,
        "maintenance_allowed": maintenance_allowed,
        "ready": ready,
        "database_id": database_id,
        "operation": (
            dict(operation)
            if operation is not None
            else None
        ),
        "stored_count": stored_count,
        "warnings": list(warnings or ()),
    }


def _startup_database_path(database_path):
    """Validate the local database path without creating a file."""

    database = Path(database_path)

    if not database.is_absolute():
        raise BulkScrapeRecoveryError(
            "Startup recovery requires an absolute database path."
        )

    directory = database.parent.resolve(strict=True)

    if not directory.is_dir():
        raise BulkScrapeRecoveryError(
            "Startup recovery directory is unavailable."
        )

    database = directory / database.name

    if database.is_symlink():
        raise BulkScrapeRecoveryError(
            "Startup recovery requires a direct database path."
        )

    return database


def reconcile_startup_recovery(database_path):
    """Inspect recovery evidence before database maintenance.

    A missing database is permitted only when no recovery
    evidence exists. This function never initializes the
    database or recovery schema.

    Only a verified committed receipt authorizes journal
    cleanup. Unresolved evidence is preserved.
    """

    try:
        database = _startup_database_path(database_path)

        owner = OwnedRecoveryJournal(database.parent)
        resources = []

        with _startup_ownership(owner, resources):
            lifetime = owner.capture_ownership_lifetime()

            result = reconcile_recovery_journal(
                owner,
                database,
            )

            status = result["status"]

            if status == "no_journal":
                owner.require_ownership_lifetime(lifetime)

                outcome = _startup_result(
                    "no_journal",
                    "No outstanding bulk recovery evidence.",
                    maintenance_allowed=True,
                )

            elif status == "committed":
                operation = result["operation"]

                cleanup = clear_committed_recovery_journal(
                    owner,
                    database,
                    operation["operation_id"],
                )

                if (
                    cleanup["status"] != "cleared"
                    or owner.read() is not None
                ):
                    raise BulkScrapeRecoveryError(
                        "Startup journal cleanup was not confirmed."
                    )

                owner.require_ownership_lifetime(lifetime)

                outcome = _startup_result(
                    "committed_reconciled",
                    "Committed bulk operation reconciled.",
                    maintenance_allowed=True,
                    database_id=operation["database_id"],
                    operation=operation,
                    stored_count=cleanup["stored_count"],
                    warnings=cleanup.get("warnings", ()),
                )

            else:
                outcome = _startup_result(
                    status,
                    result["message"],
                    operation=result.get("operation"),
                )

        # Do not publish a successful result until ownership
        # has also been released successfully.
        return outcome

    except Exception as exc:
        return _startup_result(
            "recovery_error",
            "Startup recovery failed: " + str(exc),
        )


def initialize_startup_recovery(database_path):
    """Initialize recovery schema after normal database setup.

    Requires an existing AKL database. Rechecks the journal
    under exclusive ownership rather than trusting an earlier
    preflight result.

    This function never creates a missing AKL database and
    never clears recovery evidence.
    """

    owner = None

    try:
        database = _startup_database_path(database_path)

        owner = OwnedRecoveryJournal(database.parent)
        resources = []

        with _startup_ownership(owner, resources):
            lifetime = owner.capture_ownership_lifetime()

            if owner.read() is not None:
                return _startup_result(
                    "recovery_required",
                    "Unresolved recovery evidence blocks initialization.",
                )

            if not database.is_file():
                return _startup_result(
                    "database_missing",
                    "AKL database is unavailable.",
                )

            # mode=rw prevents SQLite from creating a missing
            # database if it disappears before connection.
            connection = sqlite3.connect(
                database.as_uri() + "?mode=rw",
                uri=True,
                timeout=5.0,
            )

            resources.append(connection)

            try:
                connection.execute(
                    "PRAGMA foreign_keys = ON"
                )

                # Reject an empty or unrelated SQLite database.
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM main.sqlite_master "
                        "WHERE type = 'table'"
                    )
                }

                if not {
                    "akl_version",
                    "roms",
                    "metadata",
                }.issubset(tables):
                    raise BulkScrapeRecoveryError(
                        "Expected AKL database tables are missing."
                    )

                if not connection.execute(
                    "SELECT 1 FROM main.akl_version LIMIT 1"
                ).fetchone():
                    raise BulkScrapeRecoveryError(
                        "AKL database version record is missing."
                    )

                database_id = initialize_recovery_schema(
                    connection
                )

                if connection.in_transaction:
                    raise BulkScrapeRecoveryError(
                        "Recovery initialization left an active transaction."
                    )

                if (
                    read_database_identity(connection)
                    != database_id
                ):
                    raise BulkScrapeRecoveryError(
                        "Recovery identity verification failed."
                    )

            except BaseException as operation_error:
                try:
                    _close_startup_connection(connection)
                except BaseException as cleanup_error:
                    raise operation_error from cleanup_error

                raise

            else:
                _close_startup_connection(connection)

            if not _startup_connection_closed(connection):
                raise BulkScrapeRecoveryError(
                    "Startup database closure is unconfirmed. "
                    "Recovery ownership retained; restart required."
                )

            if owner.read() is not None:
                raise BulkScrapeRecoveryError(
                    "Recovery evidence appeared during initialization."
                )

            owner.require_ownership_lifetime(lifetime)

            outcome = _startup_result(
                "ready",
                "Bulk recovery schema is ready.",
                maintenance_allowed=True,
                ready=True,
                database_id=database_id,
            )

        return outcome

    except Exception as exc:
        message = (
            "Startup recovery initialization failed: " + str(exc)
        )

        if any(
            retained_owner is owner
            for retained_owner, retained_connections
            in _retained_startup_resources
            if retained_connections
        ):
            message += (
                " Recovery ownership retained; restart required."
            )

        return _startup_result(
            "initialization_error",
            message,
        )
