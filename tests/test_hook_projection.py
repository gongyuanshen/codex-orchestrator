"""v1.0.4 hook fast path: BoardService.hook_projection equals board_status(compact) where the hook reads.

Also covers the small v1.0.4 fixes the fast path relies on:
  A. _steps_light strips merge.source_manifest too.
  B. bounded hashing reads 64 KiB chunks (same digest, deadline honoured inside one large file).
  C. stale_scan() reports whether the deadline cut the scan short.
  D. the receipt check inside a bounded/shared stale scan reuses the shared recapture and honours the deadline.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from pathlib import Path

import pytest

from orchestrator import artifacts, verify_runner
from orchestrator import workflow as wf_mod
from orchestrator.artifacts import CaptureDeadlineExceeded, _sha256_file_bounded
from orchestrator.rpc_handlers import RpcDispatcher
from orchestrator.watchdog import classify_run
from orchestrator.workflow import StaleEntries, StaleScan, WorkflowService, uncovered_criteria_from
from orchestrator.workspace_mgr import _sha256_file

from test_fix1_stale_evidence import _sequential_run, env, stale_run  # noqa: F401  (pytest fixtures)
from test_fix2_stuck_implementing import _expire_heartbeat, stuck_run  # noqa: F401

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")


view = RpcDispatcher._hook_projection_view


def _assert_equivalent(board, run_id: str) -> dict:
    now = time.time()
    projection = board.hook_projection(run_id, now=now)
    full = board.board_status(run_id, compact=True, now=now)
    assert view(projection) == view(full)
    return projection


def _set_checkpoint(db, step_id: str, text: str) -> None:
    with db.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET checkpoint_json=? WHERE id=?", (text, step_id))


def _steps(db, run_id: str) -> list[dict]:
    with db.read_connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM workflow_steps WHERE run_id=? ORDER BY created_at,id", (run_id,))]


# ---------------------------------------------------------------------------
# Projection == board_status(compact) on the fields the hook reads
# ---------------------------------------------------------------------------


def test_projection_matches_board_status_on_closeout_due_run(env, stale_run):
    _project, db, rpc = env
    rid = stale_run[0]
    projection = _assert_equivalent(rpc.dispatcher.board, rid)
    assert projection["stale_fingerprint"] and len(projection["stale_fingerprint"]) == 32
    assert projection["elapsed_ms"] >= 0
    # Manifests never reach the hook: only the small keys survive.
    for step in projection["workflow"]["steps"]:
        assert set(step["checkpoint"]) <= {
            "execution_kind", "state_entered_at", "owner_last_dispatch_at", "native_observations", "findings",
            "integrated_generation", "integrated_reuse",
        }
    assert rpc.dispatcher.board.stale_fingerprint(rid) == projection["stale_fingerprint"]


def test_projection_keeps_summary_order_for_equal_created_at(env, tmp_path):
    _project, db, rpc = env
    rid, steps, _ = _sequential_run(env, tmp_path, 3, "sess-ties")
    with db.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET created_at=? WHERE run_id=?", (1_700_000_000.0, rid))
    board = rpc.dispatcher.board
    projection = _assert_equivalent(board, rid)
    summary_ids = [s["id"] for s in WorkflowService(db).summary(rid)["steps"]]
    assert [s["id"] for s in projection["workflow"]["steps"]] == summary_ids


def test_missing_key_and_null_value_stay_distinct(env, stale_run):
    _project, db, rpc = env
    rid, s1, s2, _ = stale_run
    row = next(r for r in _steps(db, rid) if r["id"] == s1["id"])
    cp = json.loads(row["checkpoint_json"])
    cp.pop("state_entered_at", None)
    cp["integrated_reuse"] = None
    cp["owner_last_dispatch_at"] = 1_700_000_000.123456789
    _set_checkpoint(db, s1["id"], json.dumps(cp, sort_keys=True))
    projection = _assert_equivalent(rpc.dispatcher.board, rid)
    sub = next(s for s in projection["workflow"]["steps"] if s["id"] == s1["id"])["checkpoint"]
    assert "state_entered_at" not in sub
    assert "integrated_reuse" in sub and sub["integrated_reuse"] is None
    assert sub["owner_last_dispatch_at"] == cp["owner_last_dispatch_at"]
    assert ("findings" in sub) is ("findings" in cp)
    assert {k: cp[k] for k in sub} == sub


@pytest.mark.parametrize("text", ["not json", "{", "", "[]", "NaN", '{"findings": NaN}'])
def test_corrupt_done_checkpoint_matches_plan_readiness(env, stale_run, text):
    _project, db, rpc = env
    rid, s1, _s2, _ = stale_run
    _set_checkpoint(db, s1["id"], text)
    board = rpc.dispatcher.board
    projection = board.hook_projection(rid)
    readiness = WorkflowService(db).plan_readiness(rid)
    assert projection["plan_readiness"]["uncovered_criteria"] == readiness["uncovered_criteria"]
    corrupt = {m["step_id"] for m in readiness["contract_mismatches"] if m.get("reason") == "corrupt_step_record"}
    decodable = text in {"[]", "NaN", '{"findings": NaN}'}
    assert (s1["id"] in corrupt) is (not decodable)
    try:
        full = board.board_status(rid, compact=True)
    except (ValueError, AttributeError, TypeError):
        # board_status (summary / resume_context) raises on any undecodable or non-object step checkpoint,
        # even a done one; the hook projection does not.
        pass
    else:
        assert view(projection)["uncovered_criteria"] == view(full)["uncovered_criteria"]
        assert view(projection)["progress_status"]["classification"] == view(full)["progress_status"]["classification"]


@pytest.mark.parametrize("text", ["not json", "{", "", "[]", "NaN"])
def test_corrupt_pending_checkpoint_raises_like_board_status(env, stale_run, text):
    _project, db, rpc = env
    rid, s1, _s2, _ = stale_run
    with db.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='rework' WHERE id=?", (s1["id"],))
    _set_checkpoint(db, s1["id"], text)
    board = rpc.dispatcher.board
    errors = []
    for call in (lambda: board.board_status(rid, compact=True), lambda: board.hook_projection(rid)):
        try:
            call()
            errors.append(None)
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc))
    assert errors[1] is not None
    assert errors[0] is not None and issubclass(errors[1], (ValueError, AttributeError, TypeError))
    assert issubclass(errors[0], errors[1]) or issubclass(errors[1], errors[0])


def test_no_packet_and_invalid_packet_criteria(env, stale_run):
    _project, db, rpc = env
    rid = stale_run[0]
    board = rpc.dispatcher.board
    with db.transaction() as conn:
        conn.execute("UPDATE task_packets SET acceptance_criteria_json='not json' WHERE run_id=?", (rid,))
    projection = _assert_equivalent(board, rid)
    assert projection["plan_readiness"]["uncovered_criteria"] == []
    with db.transaction() as conn:
        conn.execute("UPDATE task_packets SET acceptance_criteria_json='{\"a\": 1}' WHERE run_id=?", (rid,))
    _assert_equivalent(board, rid)
    with db.transaction() as conn:
        conn.execute("DELETE FROM task_packets WHERE run_id=?", (rid,))
    projection = _assert_equivalent(board, rid)
    assert projection["latest_task_packet"] is None and projection["plan_readiness"]["uncovered_criteria"] == []


def test_integrated_review_findings_and_reuse_gates_match(env, stale_run):
    _project, db, rpc = env
    rid, s1, s2, _ = stale_run
    board = rpc.dispatcher.board
    with db.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='integrated_review' WHERE id IN (?, ?)", (s1["id"], s2["id"]))
    projection = _assert_equivalent(board, rid)
    gates = {c["step_id"]: c.get("gate") for c in projection["progress_status"]["potential_candidates"]}
    assert gates.get(s1["id"]) == "verified"
    row = next(r for r in _steps(db, rid) if r["id"] == s1["id"])
    cp = json.loads(row["checkpoint_json"])
    cp["findings"] = [{"status": "open", "criterion": "AC-1", "evidence": "x"}]
    _set_checkpoint(db, s1["id"], json.dumps(cp))
    projection = _assert_equivalent(board, rid)
    gates = {c["step_id"]: c.get("gate") for c in projection["progress_status"]["potential_candidates"]}
    assert s1["id"] not in gates
    # integrated_reuse without an integrated record: drop the integrated artifacts' records for s2.
    step2 = WorkflowService(db).get_step(s2["id"])
    cp2 = json.loads(next(r for r in _steps(db, rid) if r["id"] == s2["id"])["checkpoint_json"])
    cp2["integrated_reuse"] = {k: step2[k] for k in ("attempt", "packet_version", "contract_revision", "verifier_agent_id")}
    _set_checkpoint(db, s2["id"], json.dumps(cp2))
    with db.transaction() as conn:
        conn.execute("UPDATE workflow_artifacts SET scope='candidate' WHERE step_id=?", (s2["id"],))
    projection = _assert_equivalent(board, rid)
    gates = {c["step_id"]: c.get("gate") for c in projection["progress_status"]["potential_candidates"]}
    assert gates.get(s2["id"]) == "reused"


def test_stuck_causes_match(env, stuck_run):
    project, db, rpc = env
    rid, _s1_id, prep2 = stuck_run
    board = rpc.dispatcher.board
    _expire_heartbeat(db, rid, "coder_2")
    projection = _assert_equivalent(board, rid)
    assert {b["kind"] for b in projection["progress_status"]["blockers"]} == {"observe_host"}
    s2_id = prep2["step"]["id"]
    flow = WorkflowService(db)
    for state, kind in (("idle", "idle_incomplete"), ("ended", "user_decision")):
        step = flow.get_step(s2_id)
        rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
            observation={"agent_id": step["owner_agent_id"], "state": state, "observed_at": time.time(),
                         "evidence": f"list_agents: {state}"})
        projection = _assert_equivalent(board, rid)
        assert kind in {b["kind"] for b in projection["progress_status"]["blockers"]}


def test_classify_run_precomputed_inputs_give_identical_result(env, stale_run):
    _project, db, rpc = env
    rid = stale_run[0]
    now = time.time()
    plain = classify_run(db, rid, now=now)
    rows = _steps(db, rid)
    pre = classify_run(db, rid, now=now, precomputed_steps=rows, precomputed_workers=db.list_workers(run_id=rid))
    assert pre == plain
    projection = rpc.dispatcher.board.hook_projection(rid, now=now)
    plain.pop("plan_readiness")
    progress = dict(projection["progress_status"])
    progress.pop("plan_readiness")
    assert progress == plain


def test_uncovered_criteria_from_matches_plan_readiness_randomised(env, stale_run):
    _project, db, rpc = env
    rid = stale_run[0]
    board = rpc.dispatcher.board
    rng = random.Random(1042)
    pool = ["AC-1", "AC-2", "AC-3", " ", "", 7, None]
    rows = _steps(db, rid)
    originals = {r["id"]: (r["criteria_json"], r["checkpoint_json"], r["dependencies_json"]) for r in rows}
    for _ in range(40):
        packet = rng.choice([
            json.dumps(rng.sample(pool, rng.randint(0, len(pool)))), "not json", '{"x": 1}', "null",
        ])
        with db.transaction() as conn:
            conn.execute("UPDATE task_packets SET acceptance_criteria_json=? WHERE run_id=?", (packet, rid))
            for r in rows:
                crit, cp, deps = originals[r["id"]]
                crit = rng.choice([crit, json.dumps(rng.sample(["AC-1", "AC-2", "AC-3"], rng.randint(0, 3))),
                                   "not json", '"AC-1"'])
                cp = rng.choice([cp, cp, "{", "[]"])
                deps = rng.choice([deps, deps, "not json"])
                conn.execute("UPDATE workflow_steps SET criteria_json=?, checkpoint_json=?, dependencies_json=? "
                             "WHERE id=?", (crit, cp, deps, r["id"]))
        with db.read_connection() as conn:
            packet_row = conn.execute("SELECT * FROM task_packets WHERE run_id=? ORDER BY version DESC LIMIT 1",
                                      (rid,)).fetchone()
        expected = WorkflowService(db).plan_readiness(rid)["uncovered_criteria"]
        assert uncovered_criteria_from(packet_row, _steps(db, rid)) == expected
        assert board.hook_projection(rid)["plan_readiness"]["uncovered_criteria"] == expected
    assert uncovered_criteria_from(None, rows) == []


# ---------------------------------------------------------------------------
# Small fixes A-D
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 1, 65535, 65536, 65537, 3 * 1024 * 1024])
def test_bounded_hash_matches_for_chunk_boundaries(tmp_path, size):
    path = tmp_path / f"f{size}.bin"
    path.write_bytes(bytes(i % 251 for i in range(size)))
    assert _sha256_file_bounded(path, None) == _sha256_file(path) == hashlib.sha256(path.read_bytes()).hexdigest()
    assert _sha256_file_bounded(path, time.monotonic() + 60) == _sha256_file(path)


def test_bounded_hash_deadline_fires_inside_a_large_file(tmp_path, monkeypatch):
    path = tmp_path / "big.bin"
    path.write_bytes(b"y" * (3 * 1024 * 1024))
    assert artifacts._BOUNDED_HASH_CHUNK == 1 << 16
    clock = [0.0]

    def tick():
        clock[0] += 1.0
        return clock[0]

    monkeypatch.setattr(artifacts.time, "monotonic", tick)
    with pytest.raises(CaptureDeadlineExceeded):
        _sha256_file_bounded(path, 10.0)  # expires after ~10 of the 48 chunks
    assert clock[0] < 20


def test_steps_light_strips_merge_source_manifest(env, stale_run):
    _project, db, _rpc = env
    rid = stale_run[0]
    flow = WorkflowService(db)
    full = [s for s in flow._steps(rid) if "source_manifest" in (s["checkpoint"].get("merge") or {})]
    assert full, "a snapshot merge records merge.source_manifest"
    for step in flow._steps_light(rid):
        assert "source_manifest" not in (step["checkpoint"].get("merge") or {})
        assert "before_manifest" not in (step["checkpoint"].get("merge") or {})


def test_stale_scan_complete_flag_on_every_exit(env, stale_run, monkeypatch):
    _project, db, _rpc = env
    rid, s1, _s2, _ = stale_run
    flow = WorkflowService(db)
    full = flow.stale_scan(rid)
    assert isinstance(full, StaleScan) and full.complete is True
    assert [e["step_key"] for e in full.entries] == ["s1"]
    listed = flow.stale_completion_evidence(rid)
    assert isinstance(listed, StaleEntries) and listed.complete is True and listed == full.entries
    assert flow.stale_scan(rid, deadline=time.monotonic() - 1) == StaleScan([], False)
    # Nothing to check: complete.
    assert flow.stale_scan(rid, exclude={s["id"] for s in flow._steps(rid)}) == StaleScan([], True)
    # Deadline passes during the DB-only pass.
    original = flow._packet

    def slow_packet(step):
        time.sleep(0.15)
        return original(step)

    monkeypatch.setattr(flow, "_packet", slow_packet)
    assert flow.stale_scan(rid, deadline=time.monotonic() + 0.05) == StaleScan([], False)
    monkeypatch.setattr(flow, "_packet", original)
    # Live pass times out: the DB-proven entry survives, complete=False.
    orig_recapture = wf_mod.recapture

    def timeout(descriptor, *, deadline=None):
        if deadline is not None:
            raise CaptureDeadlineExceeded("simulated")
        return orig_recapture(descriptor, deadline=deadline)

    monkeypatch.setattr(wf_mod, "recapture", timeout)
    partial = flow.stale_scan(rid, deadline=time.monotonic() + 30)
    assert partial.complete is False and [e["step_key"] for e in partial.entries] == ["s1"]


def _spy(monkeypatch, module, name):
    calls = []
    original = getattr(module, name)

    def spy(*a, **k):
        calls.append(k.get("deadline"))
        return original(*a, **k)

    monkeypatch.setattr(module, name, spy)
    return calls


def test_receipt_check_uses_plain_recapture_at_the_gate(env, stale_run, monkeypatch):
    _project, db, _rpc = env
    rid, _s1, s2, _ = stale_run
    flow = WorkflowService(db)
    step = flow.get_step(s2["id"])
    vr_calls = _spy(monkeypatch, verify_runner, "recapture")
    wf_calls = _spy(monkeypatch, wf_mod, "recapture")
    flow._valid_verification(step, "integrated")
    assert vr_calls == [None] and wf_calls == [None]


def test_receipt_check_reuses_shared_recapture_and_honours_deadline(env, stale_run, monkeypatch):
    _project, db, _rpc = env
    rid, _s1, s2, _ = stale_run
    flow = WorkflowService(db)
    step = flow.get_step(s2["id"])
    vr_calls = _spy(monkeypatch, verify_runner, "recapture")
    wf_calls = _spy(monkeypatch, wf_mod, "recapture")
    deadline = time.monotonic() + 60
    flow._valid_verification(step, "integrated", recaptures={}, deadline=deadline)
    assert vr_calls == [] and wf_calls == [deadline]  # one shared, bounded scan; the receipt hit the cache
    monkeypatch.setattr(wf_mod, "recapture", lambda d, *, deadline=None: (_ for _ in ()).throw(
        CaptureDeadlineExceeded("late")))
    with pytest.raises(CaptureDeadlineExceeded):
        flow._valid_verification(step, "integrated", recaptures={}, deadline=time.monotonic() + 60)
    assert vr_calls == []  # never an unbounded rescan inside a bounded scan
