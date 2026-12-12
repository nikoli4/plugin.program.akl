"""Transactional storage coordinator for system scraping."""

import logging
from pathlib import Path

from .bulk_artwork_files import (
    artwork_digest,
)

from .bulk_scrape_recovery import (
    BulkScrapeRecoveryError,
    OwnedRecoveryJournal,
    RecoveryRollbackScope,
    RecoveryTransactionGuard,
    read_database_identity,
    write_transaction_receipt,
    clear_committed_recovery_journal,
)

from .system_artwork_storage import (
    prepare_system_artwork_replacements,
    rollback_system_artwork_replacements,
    publish_journaled_system_artwork,
    prepare_superseded_system_artwork,
    cleanup_superseded_system_artwork,
)

from .system_scrape_recovery import (
    create_system_recovery_operation,
)


logger = logging.getLogger(__name__)


class SystemStorageRecoveryRequired(RuntimeError):
    """Storage outcome or recovery evidence requires attention."""


def store_system_transaction(
    args,
    session,
    database_path,
    journal_directory,
    unit_of_work_factory,
    storage_callback,
):
    """Store one authorized system scrape transaction.

    Completion actions are intentionally outside this function.
    The caller must not advance the queue until storage succeeds.
    """

    with OwnedRecoveryJournal(journal_directory) as owner:
        if owner.read() is not None:
            raise SystemStorageRecoveryRequired(
                "An unresolved recovery journal already exists."
            )

        uow = unit_of_work_factory()
        replacements = []
        superseded_artwork = []
        operation = None
        scope = None
        guard = None
        commit_started = False

        try:
            uow.open_session()
            uow.begin_immediate()

            connection = uow.conn

            database_id = read_database_identity(
                connection
            )

            guard = RecoveryTransactionGuard(
                connection
            )

            def publish_authorized_artwork(
                authorized_artwork
            ):
                nonlocal operation, scope

                if operation is not None:
                    raise BulkScrapeRecoveryError(
                        "Repeated system publication request."
                    )

                owner.require_ownership()

                if (
                    uow.conn is not connection
                    or not connection.in_transaction
                ):
                    raise BulkScrapeRecoveryError(
                        "System transaction is no longer active."
                    )

                for authorized in authorized_artwork:
                    candidate = prepare_superseded_system_artwork(
                        connection,
                        authorized,
                    )

                    if candidate is not None:
                        superseded_artwork.append(candidate)

                    elif Path(authorized["final_path"]).exists():
                        from .bulk_artwork_ownership import (
                            require_exclusive_collection_artwork_owner,
                        )
                        from .system_artwork_storage import _translate

                        current_owner = (
                            require_exclusive_collection_artwork_owner(
                                connection,
                                authorized["final_path"],
                                authorized["collection_id"],
                                authorized["asset_id"],
                                translate=_translate,
                            )
                        )

                        if current_owner is None:
                            raise BulkScrapeRecoveryError(
                                "Alternate-extension ownership "
                                "could not be reconfirmed."
                            )

                prepare_system_artwork_replacements(
                    authorized_artwork,
                    replacements,
                )

                operation = create_system_recovery_operation(
                    database_id=database_id,
                    session_id=session["operation_id"],
                    scraper_id=session["scraper_id"],
                    collection_id=session["collection_id"],
                    approved_settings=session[
                        "approved_settings"
                    ],
                    artwork_replacements=replacements,
                )

                scope = RecoveryRollbackScope(
                    owner,
                    database_path,
                    operation,
                    uow,
                )

                guard.install()

                return publish_journaled_system_artwork(
                    owner,
                    operation,
                    replacements,
                    guard,
                    connection,
                )

            result = storage_callback(
                args,
                session,
                uow,
                publish_authorized_artwork,
            )

            if not isinstance(result, dict):
                raise BulkScrapeRecoveryError(
                    "System storage did not return a valid result."
                )

            if operation is None or scope is None:
                raise BulkScrapeRecoveryError(
                    "System storage did not establish recovery evidence."
                )

            guard.require_intact(uow.conn)

            if (
                result.get("romcollection_id")
                != session["collection_id"]
            ):
                raise BulkScrapeRecoveryError(
                    "Stored collection identity mismatch."
                )

            if (
                result.get("artwork_published")
                != len(replacements)
                or result.get("artwork_verified")
                != len(replacements)
            ):
                raise BulkScrapeRecoveryError(
                    "System artwork verification count mismatch."
                )

            for replacement in replacements:
                if artwork_digest(
                    replacement["final_path"]
                ) != replacement["staged_digest"]:
                    raise BulkScrapeRecoveryError(
                        "Published system artwork digest mismatch."
                    )

            owner.require_ownership()

            if owner.read() != operation:
                raise BulkScrapeRecoveryError(
                    "System recovery journal changed before commit."
                )

            write_transaction_receipt(
                connection,
                operation_id=operation["operation_id"],
                database_id=operation["database_id"],
                session_id=operation["session_id"],
                scraper_id=operation["scraper_id"],
                batch_digest=operation["batch_digest"],
                stored_count=1,
            )

            guard.require_intact(uow.conn)

            scope.mark_commit_started()
            commit_started = True

            guard.release()

            connection.commit()

            if connection.in_transaction:
                raise BulkScrapeRecoveryError(
                    "System database transaction remains active."
                )

            uow.close_session()

            if (
                uow.connection_closure_confirmed is not True
                or uow._unclosed_connection is not None
            ):
                raise BulkScrapeRecoveryError(
                    "System database connection closure unconfirmed."
                )

            cleanup = clear_committed_recovery_journal(
                owner,
                database_path,
                operation["operation_id"],
            )

            if owner.read() is not None:
                raise BulkScrapeRecoveryError(
                    "Committed system recovery journal remains."
                )

            if superseded_artwork:
                try:
                    cleanup_warnings = (
                        cleanup_superseded_system_artwork(
                            owner,
                            database_path,
                            database_id,
                            superseded_artwork,
                        )
                    )

                    for warning in cleanup_warnings:
                        logger.warning(
                            "SYSTEM_ARTWORK: %s",
                            warning,
                        )

                    logger.info(
                        "SYSTEM_ARTWORK: Superseded cleanup "
                        "candidates=%d warnings=%d.",
                        len(superseded_artwork),
                        len(cleanup_warnings),
                    )

                except Exception:
                    logger.exception(
                        "SYSTEM_ARTWORK: Optional superseded "
                        "artwork cleanup failed."
                    )

            logger.info(
                "SYSTEM_SCRAPE: Transaction confirmed "
                "collection=%s operation=%s artwork=%d.",
                session["collection_id"],
                operation["operation_id"],
                len(replacements),
            )

            return result

        except Exception as exc:
            logger.exception(
                "SYSTEM_SCRAPE: Transaction failed."
            )

            try:
                if guard is not None and guard.active:
                    guard.release()

                if commit_started:
                    # Never restore old artwork when the database
                    # commit may already have succeeded.
                    if (
                        uow.connection_closure_confirmed is not True
                        or uow._unclosed_connection is not None
                    ):
                        uow.close_session()

                    raise SystemStorageRecoveryRequired(
                        "System commit or finalization requires recovery."
                    ) from exc

                if scope is not None:
                    scope.rollback_and_clear()

                    if owner.read() is not None:
                        raise BulkScrapeRecoveryError(
                            "Rollback recovery journal remains."
                        )

                else:
                    if (
                        uow.connection_closure_confirmed is not True
                        or uow._unclosed_connection is not None
                    ):
                        uow.rollback()
                        uow.close_session()

                    if (
                        uow.connection_closure_confirmed is not True
                        or uow._unclosed_connection is not None
                    ):
                        raise BulkScrapeRecoveryError(
                            "System rollback connection remains open."
                        )

                    # A scope constructor may have failed after
                    # persisting evidence. Preserve that evidence.
                    if owner.read() is not None:
                        raise SystemStorageRecoveryRequired(
                            "System recovery evidence requires attention."
                        ) from exc

                    rollback_system_artwork_replacements(
                        replacements
                    )

                if (
                    uow.connection_closure_confirmed is not True
                    or uow._unclosed_connection is not None
                ):
                    raise BulkScrapeRecoveryError(
                        "System rollback connection closure unconfirmed."
                    )

            except SystemStorageRecoveryRequired:
                raise

            except Exception as recovery_error:
                logger.exception(
                    "SYSTEM_SCRAPE: Recovery could not be confirmed."
                )

                raise SystemStorageRecoveryRequired(
                    "System rollback or recovery could not be confirmed."
                ) from recovery_error

            logger.info(
                "SYSTEM_SCRAPE: Transaction rolled back."
            )

            raise
