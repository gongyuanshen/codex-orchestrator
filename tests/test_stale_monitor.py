"""v1.0.4 StaleEvidenceMonitor: the hook's stale-evidence verdict stays within the hook budget.

Without an executor the monitor is the v1.0.3 bounded inline scan.  With one (the daemon) complete scans
are cached per DB fingerprint, slow scans finish in the background, and a "pending" verdict keeps the
closeout reminder (whose 409 names every stale step) until the background result is in.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from orchestrator.stale_monitor import StaleEvidenceMonitor, _Entry
from orchestrator.workflow import StaleVerificationEvidence
from orchestrator.workflow import StaleEntries, WorkflowService

from test_fix1_stale_evidence import _sequential_run, env, stale_run  # noqa: F401  (pytest fixtures)
from test_fix2_stuck_implementing import _expire_heartbeat, stuck_run  # noqa: F401

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")


PENDING_TEXT = "后台复核"
CLOSEOUT_TEXT = "workflow_closeout_run -> 所有步骤已完成，等待 closeout 收尾"


class ManualExecutor:
    def __init__(self):
        self.tasks = []

    def submit(self, fn, *args, **kwargs):
        self.tasks.append((fn, args, kwargs))

    def run_all(self):
        while self.tasks:
            fn, args, kwargs = self.tasks.pop(0)
            fn(*args, **kwargs)


class SyncExecutor:
    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)


def _install(rpc, executor, **kwargs):
    d = rpc.dispatcher
    kwargs.setdefault("min_interval", 0.0)
    monitor = StaleEvidenceMonitor(d.workflow, d.board.stale_fingerprint, executor=executor,
                                   closeout_due_fn=d._closeout_due, **kwargs)
    d.stale_monitor = monitor
    return monitor


def _count_scans(monkeypatch, rpc):
    workflow = rpc.dispatcher.workflow
    original = workflow.stale_completion_evidence
    calls = []

    def counting(run_id, **kw):
        calls.append(kw.get("deadline"))
        return original(run_id, **kw)

    monkeypatch.setattr(workflow, "stale_completion_evidence", counting)
    return calls


def _stop(rpc, project, session, **kw):
    kw.setdefault("mark_stop_blocked", False)
    return rpc("session_hook_check", session_id=session, event_name="Stop", cwd=str(project), **kw)


@pytest.fixture
def fresh_run(env, tmp_path):
    rid, steps, _ = _sequential_run(env, tmp_path, 1, "sess-fresh")
    return rid, steps


# ---------------------------------------------------------------------------
# No executor: the v1.0.3 bounded inline scan
# ---------------------------------------------------------------------------


def test_without_executor_keeps_v103_output(env, stale_run, tmp_path):
    project, db, rpc = env
    assert rpc.dispatcher.stale_monitor.executor is None
    res = _stop(rpc, project, "sess-stale")
    assert [e["step_key"] for e in res["stale_evidence"]] == ["s1"]
    assert res["awaiting_closeout"] is False and res["should_block_stop"] is True
    assert "reverify -> s1:" in res["stop_reason"] and PENDING_TEXT not in res["stop_reason"]
    assert res["stale_check"] == "stale" and res["stale_check_complete"] is True
    assert res["stale_check_age_sec"] == 0.0 and res["hook_elapsed_ms"] >= 0
    assert "stale_check=pending" not in res["resume_context"]


def test_without_executor_fresh_and_skipped(env, fresh_run):
    project, db, rpc = env
    res = _stop(rpc, project, "sess-fresh")
    assert res["stale_evidence"] == [] and res["awaiting_closeout"] is True
    assert CLOSEOUT_TEXT in res["stop_reason"] and PENDING_TEXT not in res["stop_reason"]
    assert res["stale_check"] == "fresh" and res["stale_check_complete"] is True


def test_steps_not_done_skip_the_scan(env, stuck_run, monkeypatch):
    project, db, rpc = env
    calls = _count_scans(monkeypatch, rpc)
    _install(rpc, ManualExecutor())
    _expire_heartbeat(db, stuck_run[0], "coder_2")
    res = rpc("session_hook_check", session_id="sess-stuck", event_name="Stop", cwd=str(project),
              mark_stop_blocked=False)
    assert calls == [] and res["stale_check"] == "skipped" and res["stale_check_complete"] is True
    # The stuck-step reminder is independent of the stale verdict.
    assert res["should_block_stop"] is True and [e["cause"] for e in res["stuck_steps"]] == ["heartbeat_expired"]


def test_without_executor_incomplete_scan_is_pending_and_keeps_closeout_reminder(env, fresh_run):
    project, db, rpc = env
    rpc.dispatcher.stale_monitor.legacy_deadline_sec = -1.0
    res = _stop(rpc, project, "sess-fresh")
    assert res["stale_check"] == "pending" and res["stale_check_complete"] is False
    assert res["awaiting_closeout"] is True and res["should_block_stop"] is True
    assert "workflow_closeout_run" in res["stop_reason"] and PENDING_TEXT in res["stop_reason"]
    assert "stale_check=pending" in res["resume_context"]


# ---------------------------------------------------------------------------
# Executor: cache, fingerprints and background scans
# ---------------------------------------------------------------------------


def test_inline_complete_result_is_cached_for_clean_ttl(env, fresh_run, monkeypatch):
    project, db, rpc = env
    calls = _count_scans(monkeypatch, rpc)
    monitor = _install(rpc, ManualExecutor())
    first = _stop(rpc, project, "sess-fresh")
    assert first["stale_check"] == "fresh" and len(calls) == 1
    second = _stop(rpc, project, "sess-fresh")
    assert second["stale_check"] == "fresh" and len(calls) == 1 and second["stale_check_age_sec"] >= 0
    assert second["blocked_key"] == first["blocked_key"]
    real = time.monotonic
    monitor._clock = lambda: real() + 11.0
    third = _stop(rpc, project, "sess-fresh")
    assert third["stale_check"] == "fresh" and len(calls) == 2


def test_stale_result_is_cached_and_refreshed_after_stale_ttl(env, stale_run, monkeypatch):
    project, db, rpc = env
    calls = _count_scans(monkeypatch, rpc)
    executor = ManualExecutor()
    monitor = _install(rpc, executor)
    assert _stop(rpc, project, "sess-stale")["stale_check"] == "stale" and len(calls) == 1
    again = _stop(rpc, project, "sess-stale")
    assert again["stale_check"] == "stale" and [e["step_key"] for e in again["stale_evidence"]] == ["s1"]
    assert len(calls) == 1 and executor.tasks == []
    real = time.monotonic
    monitor._clock = lambda: real() + 61.0
    later = _stop(rpc, project, "sess-stale")
    assert later["stale_check"] == "stale" and len(executor.tasks) == 1  # still reported, refreshed in background
    executor.run_all()
    assert len(calls) == 2


def _clone_row(conn, table: str, row_id: str, new_id: str, **overrides) -> None:
    overrides["id"] = new_id
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    select = ", ".join("?" if c in overrides else c for c in cols)
    params = [overrides[c] for c in cols if c in overrides]
    conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {select} FROM {table} WHERE id=?",
                 (*params, row_id))


def test_fingerprint_tracks_every_fact_the_scan_reads(env, stale_run, monkeypatch):
    project, db, rpc = env
    rid, s1, s2, _ = stale_run
    board = rpc.dispatcher.board
    calls = _count_scans(monkeypatch, rpc)
    _install(rpc, ManualExecutor())
    _stop(rpc, project, "sess-stale")
    seen = {board.stale_fingerprint(rid)}

    def changed() -> None:
        fp = board.stale_fingerprint(rid)
        assert fp not in seen
        seen.add(fp)
        before = len(calls)
        _stop(rpc, project, "sess-stale")
        assert len(calls) == before + 1  # cache invalidated by the new fingerprint

    with db.transaction() as conn:  # findings recorded without a revision bump
        cp = json.loads(conn.execute("SELECT checkpoint_json FROM workflow_steps WHERE id=?", (s2["id"],)).fetchone()[0])
        cp["findings"] = [{"status": "resolved", "criterion": "AC-2", "evidence": "x"}]
        conn.execute("UPDATE workflow_steps SET checkpoint_json=? WHERE id=?", (json.dumps(cp), s2["id"]))
    changed()
    with db.transaction() as conn:
        art = conn.execute("SELECT id FROM workflow_artifacts WHERE step_id=? LIMIT 1", (s2["id"],)).fetchone()[0]
        _clone_row(conn, "workflow_artifacts", art, "art_clone_fp")
    changed()
    with db.transaction() as conn:
        vr = conn.execute("SELECT id FROM verification_records WHERE step_id=? LIMIT 1", (s2["id"],)).fetchone()[0]
        _clone_row(conn, "verification_records", vr, "vr_clone_fp", key="clone-key")
    changed()
    step = WorkflowService(db).get_step(s1["id"])
    rpc("workflow_step_advance", step_id=s1["id"], action="reverify", expected_revision=step["revision"])
    assert board.stale_fingerprint(rid) not in seen


def test_pending_when_inline_budget_is_exhausted_then_background_fresh(env, fresh_run):
    project, db, rpc = env
    executor = ManualExecutor()
    _install(rpc, executor, inline_deadline_sec=0.0)
    pending = _stop(rpc, project, "sess-fresh")
    assert pending["stale_check"] == "pending" and pending["stale_check_complete"] is False
    assert pending["awaiting_closeout"] is True and pending["should_block_stop"] is True
    assert "workflow_closeout_run" in pending["stop_reason"] and PENDING_TEXT in pending["stop_reason"]
    assert len(executor.tasks) == 1
    executor.run_all()
    fresh = _stop(rpc, project, "sess-fresh")
    assert fresh["stale_check"] == "fresh" and fresh["blocked_key"] == pending["blocked_key"]
    assert PENDING_TEXT not in fresh["stop_reason"] and CLOSEOUT_TEXT in fresh["stop_reason"]


def test_pending_then_fresh_does_not_block_twice(env, fresh_run):
    project, db, rpc = env
    executor = ManualExecutor()
    _install(rpc, executor, inline_deadline_sec=0.0)
    first = _stop(rpc, project, "sess-fresh", mark_stop_blocked=True)
    assert first["should_block_stop"] is True and first["stale_check"] == "pending"
    executor.run_all()
    second = _stop(rpc, project, "sess-fresh", mark_stop_blocked=True)
    assert second["stale_check"] == "fresh" and second["should_block_stop"] is False


def test_background_stale_rekeys_the_block_and_reminds_once(env, stale_run):
    project, db, rpc = env
    executor = ManualExecutor()
    _install(rpc, executor, inline_deadline_sec=0.0)
    first = _stop(rpc, project, "sess-stale", mark_stop_blocked=True)
    assert first["stale_check"] == "pending" and first["should_block_stop"] is True
    assert _stop(rpc, project, "sess-stale", mark_stop_blocked=True)["should_block_stop"] is False
    executor.run_all()
    proven = _stop(rpc, project, "sess-stale", mark_stop_blocked=True)
    assert proven["stale_check"] == "stale" and proven["blocked_key"] != first["blocked_key"]
    assert proven["should_block_stop"] is True and "reverify -> s1:" in proven["stop_reason"]
    assert _stop(rpc, project, "sess-stale", mark_stop_blocked=True)["should_block_stop"] is False


def test_background_failure_stays_pending(env, fresh_run, monkeypatch, caplog):
    project, db, rpc = env
    executor = ManualExecutor()
    monitor = _install(rpc, executor, inline_deadline_sec=0.0)
    workflow = rpc.dispatcher.workflow
    original = workflow.stale_completion_evidence

    def failing(run_id, **kw):
        if kw.get("deadline", 0) > time.monotonic() + 5:  # only the background scan
            raise RuntimeError("disk vanished")
        return original(run_id, **kw)

    monkeypatch.setattr(workflow, "stale_completion_evidence", failing)
    assert _stop(rpc, project, "sess-fresh")["stale_check"] == "pending"
    with caplog.at_level(logging.WARNING, logger="orchestrator.stale_monitor"):
        executor.run_all()
    assert "disk vanished" in caplog.text
    assert monitor._cache == {} and monitor._inflight == set()
    assert _stop(rpc, project, "sess-fresh")["stale_check"] == "pending"


def test_inflight_scan_suppresses_inline_scan(env, fresh_run, monkeypatch):
    project, db, rpc = env
    executor = ManualExecutor()
    monitor = _install(rpc, executor, inline_deadline_sec=0.0)
    _stop(rpc, project, "sess-fresh")
    assert len(executor.tasks) == 1
    calls = _count_scans(monkeypatch, rpc)
    monitor.inline_deadline_sec = 0.45
    res = _stop(rpc, project, "sess-fresh")
    assert res["stale_check"] == "pending" and calls == [] and len(executor.tasks) == 1


class _FakeWorkflow:
    def __init__(self, entries=(), complete=True, delay=0.0):
        self.entries, self.complete, self.delay, self.calls = list(entries), complete, delay, []

    def stale_completion_evidence(self, run_id, *, deadline=None):
        self.calls.append((run_id, deadline))
        time.sleep(self.delay)
        return StaleEntries(self.entries, complete=self.complete)


def test_projection_guard_returns_pending_without_scanning():
    flow = _FakeWorkflow()
    executor = ManualExecutor()
    monitor = StaleEvidenceMonitor(flow, lambda rid: "fp", executor=executor, min_interval=0)
    verdict = monitor.evaluate("r1", "fp", hook_started=time.monotonic() - 1.0)
    assert verdict.check == "pending" and flow.calls == [] and len(executor.tasks) == 1


def test_runs_share_one_hook_budget():
    flow = _FakeWorkflow(delay=0.3)
    executor = ManualExecutor()
    monitor = StaleEvidenceMonitor(flow, lambda rid: "fp", executor=executor, min_interval=0)
    started = time.monotonic()
    assert monitor.evaluate("r1", "fp", hook_started=started).check == "fresh"
    assert monitor.evaluate("r2", "fp", hook_started=started).check == "pending"
    assert [c[0] for c in flow.calls] == ["r1"]


def test_fingerprint_change_during_background_scan_discards_result():
    flow = _FakeWorkflow(entries=[{"step_id": "s"}])
    fps = iter(["a", "b"])
    monitor = StaleEvidenceMonitor(flow, lambda rid: next(fps), executor=SyncExecutor(), min_interval=0)
    monitor.kick("r1")
    assert flow.calls and monitor._cache == {} and monitor._inflight == set()


def test_kick_skips_runs_that_are_not_closeout_due():
    flow = _FakeWorkflow()
    monitor = StaleEvidenceMonitor(flow, lambda rid: "fp", executor=SyncExecutor(), min_interval=0,
                                   closeout_due_fn=lambda rid: False)
    monitor.kick("r1")
    assert flow.calls == [] and monitor._cache == {}


def test_kick_after_completion_prewarms_the_cache(env, stale_run, monkeypatch):
    project, db, rpc = env
    rid = stale_run[0]
    monitor = _install(rpc, SyncExecutor())
    monitor.kick(rid)
    entry = monitor._cache[rid]
    assert entry.complete and [e["step_key"] for e in entry.entries] == ["s1"]
    calls = _count_scans(monkeypatch, rpc)
    res = _stop(rpc, project, "sess-stale")
    assert calls == [] and res["stale_check"] == "stale"  # served from the prewarmed cache


def test_closeout_409_hands_its_stale_list_to_the_monitor(env, stale_run):
    project, db, rpc = env
    rid = stale_run[0]
    recorded = []
    monitor = rpc.dispatcher.stale_monitor
    monitor.record_complete = lambda run_id, fp, entries: recorded.append((run_id, fp, entries))
    with pytest.raises(Exception):
        rpc("workflow_closeout_run", run_id=rid)
    assert [(r[0], [e["step_key"] for e in r[2]]) for r in recorded] == [(rid, ["s1"])]


def test_stop_after_closeout_409_keeps_the_proven_stale_verdict(env, stale_run):
    """Regression: the 409 used to drop the cached stale list, so the next Stop was a contradictory
    "pending, call workflow_closeout_run" block, followed by another re-keyed reverify block."""
    project, db, rpc = env
    rid = stale_run[0]
    executor = ManualExecutor()
    _install(rpc, executor)
    first = _stop(rpc, project, "sess-stale", mark_stop_blocked=True)
    assert first["stale_check"] == "stale" and first["should_block_stop"] is True
    assert _stop(rpc, project, "sess-stale", mark_stop_blocked=True)["should_block_stop"] is False
    with pytest.raises(StaleVerificationEvidence):
        rpc("workflow_closeout_run", run_id=rid)
    after = _stop(rpc, project, "sess-stale", mark_stop_blocked=True)
    assert after["stale_check"] == "stale" and [e["step_key"] for e in after["stale_evidence"]] == ["s1"]
    assert after["blocked_key"] == first["blocked_key"] and after["should_block_stop"] is False
    assert PENDING_TEXT not in after["stop_reason"] and executor.tasks == []
    executor.run_all()
    assert _stop(rpc, project, "sess-stale", mark_stop_blocked=True)["should_block_stop"] is False


def test_closeout_409_corrects_a_cached_fresh_verdict_immediately(env, stale_run):
    project, db, rpc = env
    rid = stale_run[0]
    executor = ManualExecutor()
    monitor = _install(rpc, executor)
    # A clean result cached just before a direct disk edit (the clean_ttl window).
    monitor._cache[rid] = _Entry(rpc.dispatcher.board.stale_fingerprint(rid), [], True, monitor._clock())
    assert _stop(rpc, project, "sess-stale")["stale_check"] == "fresh"
    with pytest.raises(StaleVerificationEvidence):
        rpc("workflow_closeout_run", run_id=rid)
    res = _stop(rpc, project, "sess-stale")
    assert res["stale_check"] == "stale" and "reverify -> s1:" in res["stop_reason"]
    assert executor.tasks == []


def test_record_complete_rescans_when_the_db_moved_during_the_check():
    flow = _FakeWorkflow(entries=[{"step_id": "s"}])
    executor = ManualExecutor()
    monitor = StaleEvidenceMonitor(flow, lambda rid: "new", executor=executor, min_interval=0)
    monitor._cache["r1"] = _Entry("new", [], True, monitor._clock())
    monitor.record_complete("r1", "old", [{"step_id": "x"}])
    assert "r1" not in monitor._cache and len(executor.tasks) == 1  # invalidated + rescheduled
    executor.run_all()
    assert monitor._cache["r1"].entries == [{"step_id": "s"}]


def test_record_complete_is_a_noop_without_executor():
    monitor = StaleEvidenceMonitor(_FakeWorkflow(), lambda rid: "fp")
    assert monitor.fingerprint("r1") is None
    monitor.record_complete("r1", "fp", [{"step_id": "s"}])
    assert monitor._cache == {}


def test_background_scan_does_not_overwrite_a_newer_authoritative_result():
    holder = {}

    class Flow(_FakeWorkflow):
        def stale_completion_evidence(self, run_id, *, deadline=None):
            # The closeout precheck finishes while this (older) background scan is still running.
            holder["monitor"].record_complete(run_id, "fp", [{"step_id": "proven"}])
            return StaleEntries([], complete=True)

    monitor = StaleEvidenceMonitor(Flow(), lambda rid: "fp", executor=SyncExecutor(), min_interval=0)
    holder["monitor"] = monitor
    monitor._schedule("r1", check_closeout=False)
    assert monitor._cache["r1"].entries == [{"step_id": "proven"}]


class _LockSpy:
    def __init__(self, lock):
        self.lock, self.threads = lock, []

    def __enter__(self):
        self.threads.append(threading.current_thread().name)
        return self.lock.__enter__()

    def __exit__(self, *exc):
        return self.lock.__exit__(*exc)

    def acquire(self, *a, **k):
        self.threads.append(threading.current_thread().name)
        return self.lock.acquire(*a, **k)

    def release(self):
        return self.lock.release()


def test_background_scan_never_takes_the_write_lock(env, stale_run):
    project, db, rpc = env
    rid = stale_run[0]
    spy = _LockSpy(db._write_lock)
    db._write_lock = spy
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tri-stale")
    try:
        monitor = _install(rpc, executor)
        monitor.kick(rid)
        executor.shutdown(wait=True)
    finally:
        db._write_lock = spy.lock
    assert not any(name.startswith("tri-stale") for name in spy.threads)
    assert [e["step_key"] for e in monitor._cache[rid].entries] == ["s1"]


def test_merge_step_done_and_checkpoint_writers_kick_the_monitor(env, tmp_path):
    project, db, rpc = env
    monitor = _install(rpc, ManualExecutor())
    kicked: list[str] = []
    monitor.kick = kicked.append
    rid, _steps, merges = _sequential_run(env, tmp_path, 1, "sess-kick")
    assert merges[0].get("merged") is True
    # workflow_prepare_dispatch, both workflow_author_turn phases, the merge and complete each prewarm.
    assert kicked and set(kicked) == {rid}
    assert len(kicked) >= 5


def test_kick_helper_resolves_the_run_and_is_a_noop_without_executor(env, stale_run):
    project, db, rpc = env
    rid, s1, _s2, _ = stale_run
    d = rpc.dispatcher
    kicked: list[str] = []
    d.stale_monitor.kick = kicked.append
    d._kick_stale_monitor({"step_id": s1["id"]}, {})
    assert kicked == []  # in-process dispatcher: no executor, no prewarm
    _install(rpc, ManualExecutor()).kick = kicked.append
    d._kick_stale_monitor({"step_id": s1["id"]}, {})
    d._kick_stale_monitor({"run_id": rid}, {})
    d._kick_stale_monitor({}, {"step": {"run_id": rid}})
    d._kick_stale_monitor({"step_id": "step_missing"}, {})  # advisory: never raises
    assert kicked == [rid, rid, rid]


def test_daemon_joins_inflight_stale_read_before_closing_owned_db(tmp_path, monkeypatch):
    import asyncio
    from starlette.testclient import TestClient
    from orchestrator.config import Settings
    from orchestrator.daemon import create_app

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TRI_ORCH_STALE_BACKGROUND", raising=False)
    app = create_app(Settings(data_dir=tmp_path / "data"), start_watchdog=False, start_gc=False,
                     stale_background=True)
    entered, release = threading.Event(), threading.Event()
    observed = []
    try:
        with TestClient(app):
            db = app.state.db
            run = db.create_run(project_root=tmp_path, mode="boost", title="inflight", is_git=False)
            monitor = app.state.dispatcher.stale_monitor
            shutdown = monitor.shutdown

            def finish_read(rid):
                entered.set()
                assert release.wait(3)
                observed.append(db.get_run(rid)["id"])
                return None

            def stopping():
                shutdown()
                # The event loop must remain free to finish the read while the executor drains.
                asyncio.get_running_loop().call_later(.05, release.set)

            monkeypatch.setattr(monitor, "fingerprint_fn", finish_read)
            monkeypatch.setattr(monitor, "shutdown", stopping)
            monitor._schedule(run["id"], check_closeout=False)
            assert entered.wait(3)
        assert observed == [run["id"]]
        assert not monitor._inflight
    finally:
        release.set()


def test_daemon_lifespan_wires_and_shuts_down_the_background_monitor(env, monkeypatch):
    from starlette.testclient import TestClient
    from orchestrator.daemon import create_app

    project, db, rpc = env
    monkeypatch.delenv("TRI_ORCH_STALE_BACKGROUND", raising=False)
    app = create_app(db.settings, db=db, start_watchdog=False, start_gc=False, stale_background=True)
    with TestClient(app):
        monitor = app.state.dispatcher.stale_monitor
        assert monitor.executor is not None and not monitor._closed
    assert monitor._closed
    with pytest.raises(RuntimeError):
        monitor.executor.submit(lambda: None)
    app = create_app(db.settings, db=db, start_watchdog=False, start_gc=False)
    with TestClient(app):
        assert app.state.dispatcher.stale_monitor.executor is None  # tests / in-process: v1.0.3 behaviour
    monkeypatch.setenv("TRI_ORCH_STALE_BACKGROUND", "0")
    app = create_app(db.settings, db=db, start_watchdog=False, start_gc=False, stale_background=True)
    with TestClient(app):
        assert app.state.dispatcher.stale_monitor.executor is None


def test_stuck_reminder_is_independent_of_the_stale_verdict(env, stuck_run):
    project, db, rpc = env
    rid = stuck_run[0]
    _expire_heartbeat(db, rid, "coder_2")
    baseline = rpc("session_hook_check", session_id="sess-stuck", event_name="Stop", cwd=str(project),
                   mark_stop_blocked=False)
    for executor, kwargs in ((ManualExecutor(), {"inline_deadline_sec": 0.0}), (SyncExecutor(), {})):
        _install(rpc, executor, **kwargs)
        res = rpc("session_hook_check", session_id="sess-stuck", event_name="Stop", cwd=str(project),
                  mark_stop_blocked=False)
        for key in ("should_block_stop", "stop_reason", "blocked_key", "stuck_steps", "awaiting_closeout"):
            assert res[key] == baseline[key]
