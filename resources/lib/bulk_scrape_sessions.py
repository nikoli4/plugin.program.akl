"""Session tracking for bulk ROM scraping operations."""

import copy
import threading
import uuid
from datetime import datetime, timezone


class BulkScrapeSessionError(RuntimeError):
    """Invalid bulk scrape session operation."""


class BulkScrapeSessionManager:
    """Track one active bulk ROM scrape session."""

    ACTIVE_STATES = (
        'prepared',
        'running',
        'storing',
        'recovery_required',
    )
    TERMINAL_STATES = ('completed', 'cancelled', 'failed')

    def __init__(self, require_readiness=False):
        if type(require_readiness) is not bool:
            raise TypeError('Invalid readiness requirement.')

        self._lock = threading.RLock()
        self._session = None
        self._storage_token = None
        self._ready = not require_readiness
        self._readiness_message = (
            '' if self._ready else
            'Bulk storage startup checks are pending.'
        )

    @staticmethod
    def _timestamp():
        return datetime.now(timezone.utc).isoformat()

    def _require_active(self, session_id):
        session = self._session

        if (
            session is None
            or session['session_id'] != session_id
            or session['status'] not in self.ACTIVE_STATES
        ):
            raise BulkScrapeSessionError(
                'Unknown, stale or inactive bulk scrape session.'
            )

        return session

    def set_readiness(self, ready, message=''):
        """Publish the service's bulk storage readiness state."""

        if type(ready) is not bool:
            raise BulkScrapeSessionError(
                'Invalid bulk storage readiness state.'
            )

        if not isinstance(message, str):
            raise BulkScrapeSessionError(
                'Invalid bulk storage readiness message.'
            )

        with self._lock:
            if (
                ready
                and self._session is not None
                and self._session['status'] == 'recovery_required'
            ):
                raise BulkScrapeSessionError(
                    'An existing session requires recovery.'
                )

            self._ready = ready
            self._readiness_message = (
                message if ready or message else
                'Bulk storage is not ready.'
            )

    def get_readiness(self):
        """Return a detached readiness snapshot."""

        with self._lock:
            return {
                'ready': self._ready,
                'message': self._readiness_message,
            }

    def _require_ready(self):
        if not self._ready:
            raise BulkScrapeSessionError(
                self._readiness_message
                or 'Bulk storage is not ready.'
            )

    def create(self, scraper_id, rom_ids, approved_settings=None):
        if not isinstance(scraper_id, str) or not scraper_id:
            raise BulkScrapeSessionError('Invalid scraper ID.')

        if not isinstance(rom_ids, (list, tuple)):
            raise BulkScrapeSessionError('Invalid ROM ID list.')

        if not rom_ids or not all(
            isinstance(rom_id, str) and rom_id
            for rom_id in rom_ids
        ):
            raise BulkScrapeSessionError('Invalid or empty ROM ID list.')

        unique_rom_ids = tuple(dict.fromkeys(rom_ids))

        settings_snapshot = self._copy_approved_settings(
            approved_settings
        )

        with self._lock:
            self._require_ready()

            if (
                self._session is not None
                and self._session['status'] in self.ACTIVE_STATES
            ):
                raise BulkScrapeSessionError(
                    'A bulk scrape session is already active.'
                )

            self._storage_token = None

            self._session = {
                'session_id': uuid.uuid4().hex,
                'scraper_id': scraper_id,
                'rom_ids': unique_rom_ids,
                'approved_settings': settings_snapshot,
                'status': 'prepared',
                'created_at': self._timestamp(),
                'finished_at': None,
                'stored_count': 0,
                'message': '',
            }

            return self._session['session_id']

    @staticmethod
    def _copy_approved_settings(approved_settings):
        """Validate and detach the approved scraper configuration.

        None remains supported for existing session preparation
        and retrieval workflows. The storage coordinator must
        require an approved configuration before accepting results.
        """
        if approved_settings is None:
            return None

        if not isinstance(approved_settings, dict):
            raise BulkScrapeSessionError(
                'Invalid approved scraper settings.'
            )

        policy_fields = (
            'scrape_metadata_policy',
            'scrape_assets_policy',
            'search_term_mode',
            'game_selection_mode',
            'asset_selection_mode',
        )

        selection_fields = (
            'metadata_IDs_to_scrape',
            'asset_IDs_to_scrape',
        )

        boolean_fields = (
            'overwrite_existing_meta',
            'overwrite_existing_assets',
            'ignore_scrap_title',
            'clean_tags',
            'update_nfo_files',
            'show_info_verbose',
        )

        required_fields = set(
            policy_fields
            + selection_fields
            + boolean_fields
        )

        if not required_fields.issubset(approved_settings):
            raise BulkScrapeSessionError(
                'Incomplete approved scraper settings.'
            )

        snapshot = {}

        for field in policy_fields:
            value = approved_settings[field]

            if not isinstance(value, int) or isinstance(value, bool):
                raise BulkScrapeSessionError(
                    'Invalid approved scraper policy: ' + field
                )

            snapshot[field] = int(value)

        for field in selection_fields:
            values = approved_settings[field]

            if not isinstance(values, (list, tuple)):
                raise BulkScrapeSessionError(
                    'Invalid approved scraper selection: ' + field
                )

            if not all(
                isinstance(value, str) and value.strip()
                for value in values
            ):
                raise BulkScrapeSessionError(
                    'Invalid approved scraper selection ID: ' + field
                )

            snapshot[field] = list(dict.fromkeys(values))

        for field in boolean_fields:
            value = approved_settings[field]

            if not isinstance(value, bool):
                raise BulkScrapeSessionError(
                    'Invalid approved scraper option: ' + field
                )

            snapshot[field] = value

        return snapshot

    def get_approved_settings(self, session_id):
        """Return an independent copy of the approved configuration."""
        with self._lock:
            session = self._require_active(session_id)

            if session['status'] not in ('running', 'storing'):
                raise BulkScrapeSessionError(
                    'Session is not accepting settings retrieval.'
                )

            approved_settings = session.get('approved_settings')

            if approved_settings is None:
                raise BulkScrapeSessionError(
                    'Session has no approved scraper settings.'
                )

            return copy.deepcopy(approved_settings)

    def snapshot(self):
        with self._lock:
            if self._session is None:
                return None

            return copy.deepcopy(self._session)

    def start(self, session_id):
        with self._lock:
            self._require_ready()
            session = self._require_active(session_id)

            if session['status'] != 'prepared':
                raise BulkScrapeSessionError(
                    'Session is not in the prepared state.'
                )

            session['status'] = 'running'

    def get_rom_ids(self, session_id):
        with self._lock:
            session = self._require_active(session_id)

            if session['status'] != 'running':
                raise BulkScrapeSessionError(
                    'Session is not accepting ROM retrieval.'
                )

            return session['rom_ids']

    def begin_storage(self, session_id, scraper_id, rom_ids):
        """Validate the complete result batch before allowing storage."""

        with self._lock:
            session = self._require_active(session_id)

            if session['status'] != 'running':
                raise BulkScrapeSessionError(
                    'Session is not accepting results.'
                )

            if scraper_id != session['scraper_id']:
                raise BulkScrapeSessionError(
                    'Scraper provider does not match session.'
                )

            if not isinstance(rom_ids, (list, tuple)):
                raise BulkScrapeSessionError('Invalid result ID list.')

            if not all(
                isinstance(rom_id, str) and rom_id
                for rom_id in rom_ids
            ):
                raise BulkScrapeSessionError('Invalid result ROM ID.')

            if len(rom_ids) != len(set(rom_ids)):
                raise BulkScrapeSessionError(
                    'Duplicate ROM IDs in scrape results.'
                )

            if not set(rom_ids).issubset(session['rom_ids']):
                raise BulkScrapeSessionError(
                    'Results contain unauthorized ROM IDs.'
                )

            storage_token = uuid.uuid4().hex

            self._storage_token = storage_token
            session['status'] = 'storing'
            session['pending_count'] = len(rom_ids)

            return storage_token

    def require_recovery(
        self,
        session_id,
        storage_token,
        message='Database transaction outcome is uncertain.',
        *,
        transaction_outcome='unknown',
        stored_count=None,
        connection_closure_confirmed=None,
        persistent_recovery_required=False,
    ):
        """Block further bulk storage while recovery is required."""

        with self._lock:
            session = self._require_active(session_id)

            if session['status'] != 'storing':
                raise BulkScrapeSessionError(
                    'Recovery requires an active storage operation.'
                )

            if (
                not isinstance(storage_token, str)
                or self._storage_token is None
                or storage_token != self._storage_token
            ):
                raise BulkScrapeSessionError(
                    'Invalid or missing storage ownership token.'
                )

            if (
                not isinstance(message, str)
                or not message.strip()
            ):
                raise BulkScrapeSessionError(
                    'Invalid recovery message.'
                )

            if (
                not isinstance(transaction_outcome, str)
                or transaction_outcome not in (
                    'unknown',
                    'committed',
                    'not_committed',
                )
            ):
                raise BulkScrapeSessionError(
                    'Invalid recovery transaction outcome.'
                )

            if (
                connection_closure_confirmed is not None
                and type(connection_closure_confirmed) is not bool
            ):
                raise BulkScrapeSessionError(
                    'Invalid connection closure confirmation.'
                )

            if type(persistent_recovery_required) is not bool:
                raise BulkScrapeSessionError(
                    'Invalid persistent recovery requirement.'
                )

            if transaction_outcome == 'unknown':
                if stored_count is not None:
                    raise BulkScrapeSessionError(
                        'Unknown transaction requires unknown stored count.'
                    )

            elif transaction_outcome == 'committed':
                if (
                    type(stored_count) is not int
                    or stored_count != session['pending_count']
                ):
                    raise BulkScrapeSessionError(
                        'Committed recovery count must match the batch.'
                    )

            elif transaction_outcome == 'not_committed':
                if (
                    type(stored_count) is not int
                    or stored_count != 0
                ):
                    raise BulkScrapeSessionError(
                        'Uncommitted recovery requires zero stored results.'
                    )

            # A known transaction outcome may still require
            # connection cleanup or persistent recovery.
            if (
                transaction_outcome != 'unknown'
                and connection_closure_confirmed is not False
                and not persistent_recovery_required
            ):
                raise BulkScrapeSessionError(
                    'Known transaction recovery requires unconfirmed closure.'
                )

            recovery_at = self._timestamp()

            session['status'] = 'recovery_required'
            session['stored_count'] = stored_count
            session['message'] = message
            session['recovery_required_at'] = recovery_at
            session['transaction_outcome'] = transaction_outcome
            session['connection_closure_confirmed'] = (
                connection_closure_confirmed
            )

            # Preserve the existing snapshot structure for legacy
            # recovery callers. Record the new flag when required.
            if persistent_recovery_required:
                session['persistent_recovery_required'] = True

            # Retain storage ownership and the authorized inventory.
            # Ordinary session operations cannot resolve recovery.

            return copy.deepcopy(session)


    def finish(
        self,
        session_id,
        status,
        stored_count=0,
        message='',
        storage_token=None,
    ):
        with self._lock:
            session = self._require_active(session_id)

            if session['status'] == 'recovery_required':
                raise BulkScrapeSessionError(
                    'Database recovery is required before continuing.'
                )

            if status not in self.TERMINAL_STATES:
                raise BulkScrapeSessionError('Invalid terminal state.')

            if (
                session['status'] == 'storing'
                and status == 'cancelled'
            ):
                raise BulkScrapeSessionError(
                    'Cannot cancel a session during result storage.'
                )

            if session['status'] == 'storing':
                if (
                    not isinstance(storage_token, str)
                    or self._storage_token is None
                    or storage_token != self._storage_token
                ):
                    raise BulkScrapeSessionError(
                        'Invalid or missing storage ownership token.'
                    )
            elif storage_token is not None:
                raise BulkScrapeSessionError(
                    'Storage ownership token is not applicable.'
                )

            if type(stored_count) is not int or stored_count < 0:
                raise BulkScrapeSessionError('Invalid stored ROM count.')

            if stored_count > session.get('pending_count', 0):
                raise BulkScrapeSessionError(
                    'Stored count exceeds validated result count.'
                )

            if status == 'completed' and session['status'] != 'storing':
                raise BulkScrapeSessionError(
                    'Completion requires validated storage.'
                )

            if status == 'completed' and stored_count != session['pending_count']:
                raise BulkScrapeSessionError(
                    'Completed storage count does not match validated results.'
                )

            if status == 'failed' and stored_count:
                raise BulkScrapeSessionError(
                    'Failed session cannot report committed results.'
                )

            final_message = str(message)
            finished_at = self._timestamp()

            session['status'] = status
            session['stored_count'] = stored_count
            session['message'] = final_message
            session['finished_at'] = finished_at

            self._storage_token = None

            return copy.deepcopy(session)


bulk_scrape_sessions = BulkScrapeSessionManager(
    require_readiness=True
)
