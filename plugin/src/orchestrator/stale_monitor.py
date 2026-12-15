"""Advisory stale-evidence verdicts for the session hooks, bounded by the hook's client timeout.

The authoritative gates (complete, workflow_closeout_run) always rehash live trees and 409 with the
full stale list; this monitor only decides what the Stop / UserPromptSubmit / SessionStart hook says
once every step is done.  Without an executor (in-process dispatchers, tests) it runs the v1.0.3
bounded inline scan.  With an executor (the daemon) it caches complete scan results per run, keyed by
a DB fingerprint of everything the scan reads from SQLite, and finishes scans the hook budget cannot
fit on one background thread, so a large repository never pushes the hook past its timeout and the
closeout / reverify reminder is never dropped.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger(__name__)

StaleCheck = Literal['fresh', 'stale', 'partial', 'pending', 'skipped']
COMPLETE_CHECKS = frozenset({'fresh', 'stale', 'skipped'})


@dataclass(frozen=True)
class StaleVerdict:
    entries: list[dict]
    check: StaleCheck
    age_sec: float | None


@dataclass(frozen=True)
class _Entry:
    fingerprint: str
    entries: list[dict]
    complete: bool
    computed_at: float


def _scan(workflow: Any, run_id: str, deadline: float) -> tuple[list[dict], bool]:
    # stale_completion_evidence() returns StaleEntries (a list carrying ``complete``); a replacement that
    # returns a plain list is treated as a complete scan.
    result = workflow.stale_completion_evidence(run_id, deadline=deadline)
    return list(result), bool(getattr(result, 'complete', True))


class StaleEvidenceMonitor:
    def __init__(
        self,
        workflow: Any,
        fingerprint_fn: Callable[[str], str | None],
        *,
        executor: Executor | None = None,
        closeout_due_fn: Callable[[str], bool] | None = None,
        clean_ttl: float = 10.0,
        stale_ttl: float = 60.0,
        min_interval: float = 3.0,
        inline_deadline_sec: float = 0.45,
        projection_guard_sec: float = 0.25,
        legacy_deadline_sec: float = 0.55,
        bg_deadline_sec: float = 120.0,
    ) -> None:
        self.workflow = workflow
        self.fingerprint_fn = fingerprint_fn
        self.executor = executor
        self.closeout_due_fn = closeout_due_fn
        self.clean_ttl = float(clean_ttl)
        self.stale_ttl = float(stale_ttl)
        self.min_interval = float(min_interval)
        self.inline_deadline_sec = float(inline_deadline_sec)
        self.projection_guard_sec = float(projection_guard_sec)
        self.legacy_deadline_sec = float(legacy_deadline_sec)
        self.bg_deadline_sec = float(bg_deadline_sec)
        self._lock = threading.Condition()
        self._cache: dict[str, _Entry] = {}
        self._inflight: set[str] = set()
        self._rerun: dict[str, bool] = {}
        self._last_bg_start: dict[str, float] = {}
        self._closed = False

    @staticmethod
    def _clock() -> float:
        return time.monotonic()

    # ------------------------------------------------------------------
    # Hook entry point
    # ------------------------------------------------------------------
    def evaluate(self, run_id: str, fingerprint: str, *, hook_started: float) -> StaleVerdict:
        if self.executor is None:
            entries, complete = _scan(self.workflow, run_id, hook_started + self.legacy_deadline_sec)
            if complete:
                return StaleVerdict(entries, 'stale' if entries else 'fresh', 0.0)
            return StaleVerdict(entries, 'partial' if entries else 'pending', None)

        now = self._clock()
        with self._lock:
            cached = self._cache.get(run_id)
            inflight = run_id in self._inflight
        if cached is not None and cached.fingerprint == fingerprint and cached.complete:
            age = max(0.0, now - cached.computed_at)
            if cached.entries:
                if age > self.stale_ttl:
                    self._schedule(run_id, check_closeout=False)
                return StaleVerdict(list(cached.entries), 'stale', age)
            if age <= self.clean_ttl:
                return StaleVerdict([], 'fresh', age)
        if inflight:
            return StaleVerdict([], 'pending', None)
        # hook_started is the RPC's time.monotonic() stamp (the cache clock may be substituted in tests).
        if time.monotonic() - hook_started > self.projection_guard_sec:
            self._schedule(run_id, check_closeout=False)
            return StaleVerdict([], 'pending', None)
        entries, complete = _scan(self.workflow, run_id, hook_started + self.inline_deadline_sec)
        if complete:
            with self._lock:
                self._cache[run_id] = _Entry(fingerprint, list(entries), True, self._clock())
            return StaleVerdict(entries, 'stale' if entries else 'fresh', 0.0)
        self._schedule(run_id, check_closeout=False)
        return StaleVerdict(entries, 'partial' if entries else 'pending', None)

    # ------------------------------------------------------------------
    # Background scans
    # ------------------------------------------------------------------
    def kick(self, run_id: str) -> None:
        """Event-driven prewarm after writes that can make earlier evidence stale (no-op without executor)."""
        if self.executor is None or not run_id:
            return
        self.invalidate(run_id)
        self._schedule(run_id, check_closeout=True)

    def invalidate(self, run_id: str) -> None:
        with self._lock:
            self._cache.pop(run_id, None)

    def fingerprint(self, run_id: str) -> str | None:
        """The run's current DB fingerprint (None without an executor or when it cannot be read)."""
        if self.executor is None or not run_id:
            return None
        try:
            return self.fingerprint_fn(run_id)
        except Exception as exc:  # advisory only
            logger.debug('Stale fingerprint unavailable for %s: %s', run_id, exc)
            return None

    def record_complete(self, run_id: str, fingerprint: str | None, entries: list[dict]) -> None:
        """Cache an authoritative, unbounded result (the workflow_closeout_run precheck that just 409ed).

        ``fingerprint`` is taken before that check read anything; if the DB moved meanwhile the result may
        not match the current fingerprint, so fall back to a background rescan.  Keeping the proven stale
        list (instead of dropping the cache and waiting for a rescan) means the next Stop reports the same
        stale steps under the same block key, rather than a "pending" closeout reminder.
        """
        if self.executor is None or not run_id:
            return
        current = self.fingerprint(run_id)
        if fingerprint is None or current != fingerprint:
            self.kick(run_id)
            return
        with self._lock:
            self._cache[run_id] = _Entry(current, list(entries), True, self._clock())

    def _schedule(self, run_id: str, *, check_closeout: bool) -> None:
        if self.executor is None:
            return
        with self._lock:
            if self._closed:
                return
            if run_id in self._inflight:
                # The running scan may be discarded by a fingerprint change: run once more afterwards.
                self._rerun[run_id] = self._rerun.get(run_id, True) and check_closeout
                return
            self._inflight.add(run_id)
        try:
            self.executor.submit(self._background, run_id, check_closeout)
        except RuntimeError:  # executor already shut down
            with self._lock:
                self._inflight.discard(run_id)

    def _background(self, run_id: str, check_closeout: bool) -> None:
        try:
            with self._lock:
                last = self._last_bg_start.get(run_id)
                if last is not None:
                    wait = self.min_interval - (self._clock() - last)
                    self._lock.wait_for(lambda: self._closed, timeout=wait)
                if self._closed:
                    return
            if check_closeout and self.closeout_due_fn is not None and not self.closeout_due_fn(run_id):
                return
            with self._lock:
                self._last_bg_start[run_id] = self._clock()
            before = self.fingerprint_fn(run_id)
            if before is None:
                return
            scan_started = self._clock()
            # Capture deadlines are time.monotonic() stamps (the cache clock may be substituted in tests).
            entries, complete = _scan(self.workflow, run_id, time.monotonic() + self.bg_deadline_sec)
            after = self.fingerprint_fn(run_id)
            if after != before:
                logger.debug('Discarding stale scan for %s: DB changed during the scan', run_id)
                return
            with self._lock:
                current = self._cache.get(run_id)
                if (current is not None and current.fingerprint == before and current.complete
                        and current.computed_at >= scan_started):
                    return  # a newer authoritative result (record_complete) landed during this scan
                self._cache[run_id] = _Entry(before, list(entries), complete, self._clock())
        except Exception as exc:  # advisory only: the gates stay authoritative
            logger.warning('Background stale-evidence scan failed for %s: %s', run_id, exc)
        finally:
            with self._lock:
                self._inflight.discard(run_id)
                rerun = self._rerun.pop(run_id, None)
            if rerun is not None:
                self._schedule(run_id, check_closeout=rerun)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._rerun.clear()
            self._lock.notify_all()
