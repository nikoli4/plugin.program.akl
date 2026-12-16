"""Persistent coordination of required startup view rebuilds.

This module does not access the ROM database or invoke Kodi directly.
The startup service supplies the rendering and shutdown callbacks.
"""

import json
import os
import tempfile
from pathlib import Path


VIEW_CACHE_VERSION = 4
STATE_FILENAME = "startup_view_sync.json"


class ViewSyncInterrupted(RuntimeError):
    """A required view rebuild did not reach completion."""


class StartupViewSync:
    def __init__(self, userdata_directory):
        self.directory = Path(userdata_directory)
        self.path = self.directory / STATE_FILENAME

    def _default_state(self):
        return {
            "completed_version": 0,
            "pending": True,
            "reasons": ["cache_format_upgrade"],
        }

    def _read_state(self):
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                state = json.load(stream)

        except FileNotFoundError:
            return self._default_state()

        except (ValueError, UnicodeError):
            return {
                "completed_version": 0,
                "pending": True,
                "reasons": ["invalid_sync_state"],
            }

        valid = (
            isinstance(state, dict)
            and type(state.get("completed_version")) is int
            and state["completed_version"] >= 0
            and type(state.get("pending")) is bool
            and isinstance(state.get("reasons"), list)
            and all(
                isinstance(reason, str)
                for reason in state["reasons"]
            )
        )

        if not valid:
            return {
                "completed_version": 0,
                "pending": True,
                "reasons": ["invalid_sync_state"],
            }

        if state["completed_version"] > VIEW_CACHE_VERSION:
            raise RuntimeError(
                "Unsupported newer startup view state version"
            )

        return state

    def _write_state(self, state):
        self.directory.mkdir(parents=True, exist_ok=True)

        fd, temporary = tempfile.mkstemp(
            prefix=".startup_view_sync-",
            suffix=".tmp",
            dir=str(self.directory),
        )

        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(
                    state,
                    stream,
                    ensure_ascii=False,
                    sort_keys=True,
                )
                stream.flush()
                os.fsync(stream.fileno())

            os.replace(temporary, self.path)

        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def is_required(self):
        state = self._read_state()

        return (
            state["pending"]
            or state["completed_version"] < VIEW_CACHE_VERSION
        )

    def reasons(self):
        state = self._read_state()
        reasons = list(state["reasons"])

        if state["completed_version"] < VIEW_CACHE_VERSION:
            if "cache_format_upgrade" not in reasons:
                reasons.append("cache_format_upgrade")

        return tuple(reasons)

    def require(self, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A rebuild reason is required")

        state = self._read_state()

        if reason not in state["reasons"]:
            state["reasons"].append(reason)

        state["pending"] = True

        self._write_state(state)

    def rebuild_if_required(self, render, abort_requested):
        if not self.is_required():
            return False

        # Persist the requirement before rendering starts.
        state = self._read_state()
        state["pending"] = True
        state["reasons"] = list(self.reasons())

        self._write_state(state)

        if abort_requested():
            raise ViewSyncInterrupted(
                "Shutdown requested before view rebuild"
            )

        result = render()

        if result is not True:
            raise ViewSyncInterrupted(
                "Required view rebuild did not confirm success"
            )

        if abort_requested():
            raise ViewSyncInterrupted(
                "Shutdown requested during view rebuild"
            )

        self._write_state({
            "completed_version": VIEW_CACHE_VERSION,
            "pending": False,
            "reasons": [],
        })

        return True