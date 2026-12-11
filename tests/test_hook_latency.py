"""v1.0.4 hook latency: the session hook stays under the 1.2s client timeout on large trees.

The default test checks, machine-independently, that the hook never takes the slow paths that used to
scale with repository size (board_status, full step decode, workflow summary, workspace listing).

``test_closeout_due_40k_files_latency`` is the 40,000-file closeout-due benchmark (several minutes to
build).  It is opt-in so slow or loaded machines do not flake: set TRI_ORCH_LATENCY_BENCH=1 to run it.
TRI_ORCH_LATENCY_BENCH_FILES overrides the file count and TRI_ORCH_LATENCY_BENCH_SCALE multiplies the
latency thresholds (e.g. 1.5 on a slower machine).
"""

from __future__ import annotations

import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from orchestrator.board import BoardService
from orchestrator.db import Database
from orchestrator.stale_monitor import StaleEvidenceMonitor
from orchestrator.workflow import WorkflowService

from test_fix1_stale_evidence import _STEPS, _deliver_and_merge, _integrate_and_complete, env  # noqa: F401

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")


HOOK_EVENTS = ("Stop", "UserPromptSubmit", "SessionStart")
CLIENT_TIMEOUT_SEC = 1.2


def _populate(project: Path, n: int) -> None:
    for i in range(n):
        d = project / "bulk" / f"d{i // 500}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"f{i}.txt").write_text(f"{i}\n" * 20, encoding="utf-8")


def _closeout_due_run(env, tmp_path: Path, files: int, session: str) -> str:
    project, db, rpc = env
    _populate(project, files)
    rid = rpc("run_create", mode="boost", title="Big", project_root=str(project), session_id=session)["id"]
    plan = _STEPS[:2]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={o: [f] for _k, o, _v, _c, f, _t in plan},
        acceptance_criteria=[c for _k, _o, _v, c, _f, _t in plan])
    steps = []
    for key, owner, verifier, criterion, filename, text in plan:
        step, _ = _deliver_and_merge(rpc, project, tmp_path, rid, key=key, owner=owner, verifier=verifier,
                                     criterion=criterion, filename=filename, content=text + "\n")
        steps.append((step, key, verifier, criterion, filename, text))
    for step, key, verifier, criterion, filename, text in steps:
        _integrate_and_complete(rpc, db, project, tmp_path, rid, step["id"], key=key, verifier=verifier,
                                criterion=criterion, filename=filename, expected=text, tag=f"{key}-int")
    return rid


def _hook(rpc, project: Path, session: str, event: str) -> dict:
    return rpc("session_hook_check", session_id=session, event_name=event, cwd=str(project), mark_stop_blocked=False)


def test_hook_avoids_paths_that_scale_with_the_tree(env, tmp_path, monkeypatch):
    project, db, rpc = env
    monkeypatch.delenv("TRI_ORCH_HOOK_PROJECTION_CHECK", raising=False)
    _closeout_due_run(env, tmp_path, 300, "sess-lat")
    slow_calls: list[str] = []
    for owner, name in ((BoardService, "board_status"), (WorkflowService, "_steps"),
                        (WorkflowService, "summary"), (WorkflowService, "resume_context"),
                        (WorkflowService, "plan_readiness"), (Database, "list_workspaces")):
        original = getattr(owner, name)

        def spy(*a, _orig=original, _name=name, **k):
            slow_calls.append(_name)
            return _orig(*a, **k)

        monkeypatch.setattr(owner, name, spy)
    for event in HOOK_EVENTS:
        res = _hook(rpc, project, "sess-lat", event)
        assert res["awaiting_closeout"] is True and res["stale_check"] == "fresh"
    assert slow_calls == []


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]


@pytest.mark.skipif(os.environ.get("TRI_ORCH_LATENCY_BENCH") != "1",
                    reason="40k-file latency benchmark (minutes); set TRI_ORCH_LATENCY_BENCH=1")
def test_closeout_due_40k_files_latency(env, tmp_path, monkeypatch):
    project, db, rpc = env
    monkeypatch.delenv("TRI_ORCH_HOOK_PROJECTION_CHECK", raising=False)
    files = int(os.environ.get("TRI_ORCH_LATENCY_BENCH_FILES", "40000"))
    scale = float(os.environ.get("TRI_ORCH_LATENCY_BENCH_SCALE", "1.0"))
    rid = _closeout_due_run(env, tmp_path, files, "sess-big")
    board = rpc.dispatcher.board

    projection = [board.hook_projection(rid)["elapsed_ms"] / 1000.0 for _ in range(10)]
    assert _p95(projection) <= 0.25 * scale, projection

    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tri-stale")
    d = rpc.dispatcher
    d.stale_monitor = StaleEvidenceMonitor(d.workflow, board.stale_fingerprint, executor=executor,
                                           closeout_due_fn=d._closeout_due)
    try:
        timings: dict[str, list[float]] = {event: [] for event in HOOK_EVENTS}
        for _ in range(30):
            for event in HOOK_EVENTS:
                t0 = time.perf_counter()
                res = _hook(rpc, project, "sess-big", event)
                timings[event].append(time.perf_counter() - t0)
                # Never fail open: the closeout reminder survives every verdict.
                assert res["awaiting_closeout"] is True and res["stale_check"] in {"fresh", "pending"}
        for event, values in timings.items():
            assert max(values) < CLIENT_TIMEOUT_SEC, (event, values)
            assert _p95(values) <= 0.55 * scale, (event, statistics.median(values), _p95(values))

        # A direct edit after every PASS: only the live rehash can prove it.  The first Stop holds the
        # closeout reminder ("pending" or already "stale"); a later Stop names both steps for reverify.
        (project / "bulk" / "d0" / "f0.txt").write_text("changed\n", encoding="utf-8")
        d.stale_monitor.invalidate(rid)
        first = rpc("session_hook_check", session_id="sess-big", event_name="Stop", cwd=str(project),
                    mark_stop_blocked=True)
        assert first["should_block_stop"] is True and first["stale_check"] in {"pending", "partial", "stale"}
        deadline = time.monotonic() + 30.0
        while True:
            res = _hook(rpc, project, "sess-big", "Stop")
            if res["stale_check"] == "stale":
                break
            assert time.monotonic() < deadline, "background rehash did not finish within 30s"
            time.sleep(0.5)
        assert sorted(e["step_key"] for e in res["stale_evidence"]) == ["s1", "s2"]
        proven = rpc("session_hook_check", session_id="sess-big", event_name="Stop", cwd=str(project),
                     mark_stop_blocked=True)
        if first["stale_check"] == "stale":  # the inline rehash already proved it: reminded exactly once
            assert "reverify -> s1, s2" in first["stop_reason"] and proven["should_block_stop"] is False
        else:  # pending -> stale re-keys the block and names every stale step
            assert proven["blocked_key"] != first["blocked_key"]
            assert proven["should_block_stop"] is True and "reverify -> s1, s2" in proven["stop_reason"]
        cached = []
        for _ in range(10):
            t0 = time.perf_counter()
            _hook(rpc, project, "sess-big", "Stop")
            cached.append(time.perf_counter() - t0)
        assert _p95(cached) <= 0.55 * scale, cached
    finally:
        d.stale_monitor.shutdown()
        executor.shutdown(wait=True, cancel_futures=True)
