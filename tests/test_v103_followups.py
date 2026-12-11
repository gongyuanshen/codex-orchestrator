"""v1.0.3 follow-ups to the v1.0.2 review (old runs not closing / stale evidence / stuck steps / leftovers).

1. The Stop/UserPromptSubmit stale-evidence scan honours its hook deadline end to end (not only inside the
   live recapture), and bounded captures check the deadline inside a single large file.
2. An unrelated stopped member does not silence the stale-evidence Stop block; a stopped owner/verifier of
   the stale step still does (human decision).
3. A stuck step's block does not re-arm every turn when a recorded idle/ended observation ages out of the
   stall window (heartbeat_expired is acknowledged by any observation of the same dispatch epoch).
4. The post-close confirmed-spawn workspace guard is explicit state: unrelated worker writes never lift it;
   only an explicit stop confirmation does.
5. A stale console 暂停 click on a finished run gets 'Run is not active' and the view resyncs.
6. The console offers 标记已停止 for a member guarded by a post-close confirmed spawn.
7. The stuck-step stop reason keeps its archive / no-second-run guidance within the hook's 500-char cap.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest

from orchestrator import artifacts
from orchestrator.artifacts import CaptureDeadlineExceeded, _sha256_file_bounded, capture_content
from orchestrator.hook_runner import MAX_STOP_REASON_CHARS, evaluate_rpc_hook_response_for_stop
from orchestrator.rpc_handlers import RpcDispatcher
from orchestrator.workflow import WorkflowService
from orchestrator.workspace_mgr import _sha256_file

from test_dashboard_behavior import run_dashboard
from test_fix1_stale_evidence import env, stale_run  # noqa: F401  (pytest fixtures)
from test_fix2_stuck_implementing import _expire_heartbeat, _stop, stuck_run  # noqa: F401
from test_fix3_terminal_members import _fenced_spawn, _reconcile_found, daemon  # noqa: F401

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")



def _stale_stop(rpc, project: Path) -> dict:
    return rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)


# ---------------------------------------------------------------------------
# 1. Stale scan honours the hook deadline
# ---------------------------------------------------------------------------


def test_stale_scan_returns_immediately_when_deadline_already_passed(env, stale_run, monkeypatch):
    _project, db, rpc = env
    rid = stale_run[0]
    flow = WorkflowService(db)
    assert [e["step_key"] for e in flow.stale_completion_evidence(rid)] == ["s1"]

    def forbidden(*_a, **_k):
        raise AssertionError("no DB/tree work may start once the deadline has passed")

    monkeypatch.setattr(flow, "_steps_light", forbidden)
    assert flow.stale_completion_evidence(rid, deadline=time.monotonic() - 1) == []


def test_stale_scan_stops_between_steps_when_deadline_passes_in_db_pass(env, stale_run, monkeypatch):
    _project, db, rpc = env
    rid = stale_run[0]
    flow = WorkflowService(db)
    calls: list[str] = []
    original = flow._packet

    def slow_packet(step):
        calls.append(step["id"])
        time.sleep(0.15)
        return original(step)

    monkeypatch.setattr(flow, "_packet", slow_packet)
    assert flow.stale_completion_evidence(rid, deadline=time.monotonic() + 0.05) == []
    assert len(calls) == 1  # the second done step is never examined after the deadline


def test_hook_skips_stale_scan_work_when_board_status_used_the_budget(env, stale_run, monkeypatch):
    project, db, rpc = env
    board = rpc.dispatcher.board
    flow_calls: list[str] = []
    # Counts internal reads: the debug equivalence check would add a board_status call.
    monkeypatch.delenv("TRI_ORCH_HOOK_PROJECTION_CHECK", raising=False)
    # The hook reads the run through hook_projection (v1.0.4 fast path, formerly board_status).
    original_status = board.hook_projection

    def slow_board_status(*a, **k):
        result = original_status(*a, **k)
        time.sleep(0.6)  # past the 0.55s stale-scan deadline
        flow_calls.clear()
        return result

    monkeypatch.setattr(board, "hook_projection", slow_board_status)
    original_steps_light = WorkflowService._steps_light

    def counting_steps_light(self, run_id):
        flow_calls.append(run_id)
        return original_steps_light(self, run_id)

    monkeypatch.setattr(WorkflowService, "_steps_light", counting_steps_light)
    res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
              mark_stop_blocked=False)
    assert res["stale_evidence"] == []
    # No stale proof within budget: the hook falls back to the closeout reminder, whose 409 names the steps.
    assert res["awaiting_closeout"] is True
    assert flow_calls == []


def test_bounded_hash_matches_and_checks_deadline_inside_one_large_file(tmp_path, monkeypatch):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * (3 * 1024 * 1024 + 17))
    expected = hashlib.sha256(big.read_bytes()).hexdigest()
    assert _sha256_file_bounded(big, None) == expected == _sha256_file(big)
    assert _sha256_file_bounded(big, time.monotonic() + 60) == expected

    reads: list[int] = []
    clock = iter(range(1000))
    monkeypatch.setattr(artifacts.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(artifacts, "_BOUNDED_HASH_CHUNK", 1024 * 1024)
    real_open = Path.open

    class CountingFile:
        def __init__(self, fh):
            self._fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._fh.close()

        def read(self, n):
            reads.append(n)
            return self._fh.read(n)

    monkeypatch.setattr(Path, "open", lambda self, *a, **k: CountingFile(real_open(self, *a, **k)))
    with pytest.raises(CaptureDeadlineExceeded):
        _sha256_file_bounded(big, 1.5)  # monotonic() yields 0, 1, 2 -> expires before the third chunk
    assert len(reads) == 2


def test_bounded_capture_uses_the_chunked_hasher(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("A\n", encoding="utf-8")
    seen: list[object] = []
    real = artifacts._sha256_file_bounded

    def spy(path, deadline):
        seen.append(deadline)
        return real(path, deadline)

    monkeypatch.setattr(artifacts, "_sha256_file_bounded", spy)
    deadline = time.monotonic() + 60
    bounded = capture_content(root, deadline=deadline)
    scoped = capture_content(root, paths=["a.txt"], deadline=deadline)
    unbounded = capture_content(root)
    assert bounded["manifest"] == unbounded["manifest"] == scoped["manifest"]
    assert seen == [deadline, deadline]


# ---------------------------------------------------------------------------
# 2. Unrelated stopped member does not silence the stale-evidence block
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["status_update", "control"])
def test_unrelated_stopped_member_keeps_stale_stop_block(env, stale_run, how):
    project, db, rpc = env
    rid, s1, _s2, _ = stale_run
    assert _stale_stop(rpc, project)["should_block_stop"] is True
    if how == "status_update":
        rpc("worker_status_update", run_id=rid, worker_name="coder_2", status="stopped")
    else:
        worker = db.get_worker_by_name(rid, "coder_2")
        ctrl = db.request_worker_control(worker["id"], "stopped")
        db.worker_control_ack(ctrl["id"], "applied", "human stopped the finished coder_2")
    res = _stale_stop(rpc, project)
    assert [e["step_key"] for e in res["stale_evidence"]] == ["s1"]
    assert res["should_block_stop"] is True
    blocked, reason = evaluate_rpc_hook_response_for_stop(res)
    assert blocked is True and "reverify -> s1" in reason
    assert "paused_workers" not in res["resume_context"]

    # The stale step's own verifier being stopped is a human decision: no block, named in resume_context.
    verifier = db.get_worker_by_name(rid, "verifier_1")
    ctrl = db.request_worker_control(verifier["id"], "stopped")
    db.worker_control_ack(ctrl["id"], "applied", "operator paused verifier_1")
    gated = _stale_stop(rpc, project)
    assert gated["should_block_stop"] is False
    assert "paused_workers=verifier_1" in gated["resume_context"]


# ---------------------------------------------------------------------------
# 3. Stuck block does not alternate keys as observations age
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("obs_state", ["ended", "idle"])
def test_stuck_block_does_not_rearm_when_observation_ages_out(env, stuck_run, obs_state):
    project, db, rpc = env
    rid, _s1, prep2 = stuck_run
    s2 = prep2["step"]["id"]
    flow = WorkflowService(db)
    with db.transaction() as conn:
        conn.execute("UPDATE workers SET stall_threshold_sec=1 WHERE run_id=? AND name='coder_2'", (rid,))
    _expire_heartbeat(db, rid, "coder_2")
    blocks: list[int] = []
    for turn in range(6):
        res = _stop(rpc, project, stop_hook_active=False)
        if res["should_block_stop"] and evaluate_rpc_hook_response_for_stop(res)[0]:
            blocks.append(turn)
            step = flow.get_step(s2)
            rpc("workflow_step_advance", step_id=s2, action="observe", expected_revision=step["revision"],
                observation={"agent_id": step["owner_agent_id"], "state": obs_state,
                             "observed_at": time.time(), "evidence": f"list_agents: {obs_state}"})
            _stop(rpc, project, stop_hook_active=True)
        elif res["stuck_steps"] and res["stuck_steps"][0]["cause"] == "heartbeat_expired" and turn:
            assert res["stuck_steps"][0]["acknowledged"] is True
            assert res["stuck_steps"][0]["acknowledged_observation"] == obs_state
            assert not res["stuck_steps"][0].get("acknowledged_running")
        if turn % 2 == 1:
            time.sleep(1.3)  # every other user turn lands after the stall window
    # heartbeat_expired once, then (if the next turn lands inside the stall window) the coordinator's own
    # observation once; never again in this episode, however turns alternate around the window.
    assert blocks[:1] == [0] and set(blocks) <= {0, 1}, blocks


def test_observation_before_a_new_dispatch_epoch_does_not_acknowledge():
    step = {"id": "st", "step_key": "s2", "state": "implementing", "revision": 3, "attempt": 1, "owner": "coder_2",
            "owner_agent_id": "/root/coder_2", "created_at": 1.0,
            "checkpoint": {"owner_last_dispatch_at": 200.0,
                           "native_observations": {"/root/coder_2": {"state": "ended", "observed_at": 150.0}}}}
    worker = {"name": "coder_2", "status": "working", "heartbeat_age_sec": 900}
    progress = {"blockers": [{"kind": "observe_host", "step_id": "st", "worker": "coder_2"}]}
    [entry] = RpcDispatcher._stuck_steps(progress, [step], [worker], [])
    assert entry["cause"] == "heartbeat_expired" and not entry.get("acknowledged")
    step["checkpoint"]["owner_last_dispatch_at"] = 100.0
    [entry] = RpcDispatcher._stuck_steps(progress, [step], [worker], [])
    assert entry["acknowledged"] is True and entry["acknowledged_observation"] == "ended"


# ---------------------------------------------------------------------------
# 4. Post-close confirmed-spawn guard is explicit state
# ---------------------------------------------------------------------------


def _post_close_spawn(daemon):
    rpc, db, mgr = daemon.rpc, daemon.db, daemon.mgr
    rid = rpc("run_create", mode="boost", title="Lost spawn", project_root=str(daemon.project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    fenced = _fenced_spawn(daemon, rid, "coder_1")
    ws = db.list_workspaces(run_id=rid)[0]
    rpc("run_update", run_id=rid, status="archived", reason="abandoned")
    assert _reconcile_found(daemon, rid, fenced)["status"] == "confirmed"
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is False
    return rid, ws, fenced


@pytest.mark.parametrize("write", ["worker_register", "status_waiting", "workspace_create", "status_working"])
def test_unrelated_worker_writes_never_lift_post_close_spawn_guard(daemon, write):
    rpc, db, mgr, client = daemon.rpc, daemon.db, daemon.mgr, daemon.client
    rid, ws, _fenced = _post_close_spawn(daemon)
    if write == "worker_register":
        rpc("worker_register", run_id=rid, name="coder_1", role="coder")
    elif write == "status_waiting":
        rpc("worker_status_update", run_id=rid, worker_name="coder_1", status="waiting")
    elif write == "workspace_create":
        rpc("workspace_create", run_id=rid, worker_name="coder_1", copy_env=False)
    else:
        rpc("worker_status_update", run_id=rid, worker_name="coder_1", status="working")
    check = mgr.workspace_discard_check(ws["id"])
    assert check["discardable"] is False, check
    refused = client.post(f"/api/workspaces/{ws['id']}/discard", json={"confirm": True, "reason": "panel"})
    assert refused.status_code == 409, refused.text
    assert Path(ws["path"]).exists()

    # Only an explicit stop confirmation lifts it, and it stays lifted.
    rpc("worker_status_update", run_id=rid, worker_name="coder_1", status="stopped")
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is True
    rpc("worker_status_update", run_id=rid, worker_name="coder_1", status="waiting")
    assert db.post_close_spawn_unconfirmed_names(rid) == set()


def test_post_close_spawn_guard_message_points_at_the_console(daemon):
    _rid, ws, _fenced = _post_close_spawn(daemon)
    reason = daemon.mgr.workspace_discard_check(ws["id"])["reason"]
    assert "标记已停止" in reason and "worker_status_update(status='stopped')" in reason


# ---------------------------------------------------------------------------
# 5/6. Console: stale 暂停 on an ended run, and 标记已停止 for a post-close spawn
# ---------------------------------------------------------------------------


def test_plain_stop_on_ended_run_says_run_not_active(daemon):
    rpc, db, client = daemon.rpc, daemon.db, daemon.client
    rid = rpc("run_create", mode="swarm", title="Ended", project_root=str(daemon.project))["id"]
    worker = rpc("worker_register", run_id=rid, name="live", role="coder", status="working", agent_id="/root/live")
    rpc("run_update", run_id=rid, status="archived", reason="done")
    for status in ("stopped", "killed"):
        refused = client.post(f"/api/workers/{worker['id']}/status", json={"status": status})
        assert refused.status_code == 400, refused.text
        assert "Run is not active" in refused.json()["detail"]
    assert db.list_worker_controls(rid) == []


def test_snapshot_flags_post_close_spawn_and_web_confirm_clears_it(daemon):
    rpc, db, client = daemon.rpc, daemon.db, daemon.client
    rid, ws, _fenced = _post_close_spawn(daemon)
    snap = client.get(f"/api/runs/{rid}/snapshot").json()
    [coder] = [w for w in snap["workers"] if w["name"] == "coder_1"]
    assert coder["status"] == "stopped" and coder["post_close_spawn_unconfirmed"] is True
    cleared = client.post(f"/api/workers/{coder['id']}/status",
                          json={"status": "stopped", "confirm": True, "expected_updated_at": coder["updated_at"]})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["worker"]["post_close_spawn_unconfirmed"] is False
    snap = client.get(f"/api/runs/{rid}/snapshot").json()
    assert all(w["post_close_spawn_unconfirmed"] is False for w in snap["workers"])
    assert daemon.mgr.workspace_discard_check(ws["id"])["discardable"] is True


def test_console_offers_mark_stopped_for_post_close_spawn_member():
    run_dashboard(r'''(async()=>{
      state.loadState='ready';state.selectedRunId='A';
      state.workflow={steps:[],verifications:[],artifacts:[],blockers:[]};
      state.workers=[
        {id:'w1',name:'coder_1',role:'coder',status:'stopped',agent_id:'/root/coder_1',updated_at:7.5,post_close_spawn_unconfirmed:true},
        {id:'w2',name:'done',role:'coder',status:'stopped',updated_at:8},
      ];
      state.run={id:'A',mode:'boost',status:'archived'};
      state.selectedWorkerId='w1';renderInspector();
      let html=el.inspectorBody.innerHTML;
      assert.ok(html.includes('data-action="mark-ended-stopped"'),html);
      assert.ok(html.includes('结束后派生待确认'));
      state.selectedWorkerId='w2';renderInspector();
      assert.ok(!el.inspectorBody.innerHTML.includes('mark-ended-stopped'));
      // The same flag on an active run offers nothing extra.
      state.run.status='active';state.selectedWorkerId='w1';renderInspector();
      assert.ok(!el.inspectorBody.innerHTML.includes('mark-ended-stopped'));
      state.run.status='archived';

      const button=testNode();button.setAttribute('data-worker-id','w1');
      const prompts=[];window.confirm=(text)=>{prompts.push(text);return true};
      const pending=runInspectorAction('mark-ended-stopped',button);
      assert.equal(prompts.length,1);assert.ok(prompts[0].includes('派生'));
      const sent=requests.at(-1);assert.equal(sent.url,'/api/workers/w1/status');
      sent.resolve({ok:true,record_only:true,workspace_preserved:true,worker:{id:'w1',name:'coder_1',role:'coder',status:'stopped',updated_at:9}});
      await pending;
      assert.equal(state.workers[0].post_close_spawn_unconfirmed,false);
      state.selectedWorkerId='w1';renderInspector();
      assert.ok(!el.inspectorBody.innerHTML.includes('mark-ended-stopped'));
    })()''')


def test_refused_stop_from_stale_view_resyncs_snapshot():
    run_dashboard(r'''(async()=>{
      state.loadState='ready';state.selectedRunId='A';state.selectedProjectId='p';
      state.workflow={steps:[],verifications:[],artifacts:[],blockers:[]};
      state.workers=[{id:'w1',name:'live',role:'coder',status:'working',agent_id:'/root/live',updated_at:5}];
      state.run={id:'A',project_id:'p',mode:'swarm',status:'active'};
      const button=testNode();button.setAttribute('data-worker-id','w1');
      const before=requests.length;
      const pending=runInspectorAction('status-stopped',button);
      const sent=requests.at(-1);assert.equal(sent.url,'/api/workers/w1/status');
      sent.resolve({detail:'Run is not active (任务已归档，请刷新页面)'},400);
      await pending;
      const snaps=requests.slice(before).filter((r)=>r.url==='/api/runs/A/snapshot');
      assert.equal(snaps.length,1);
    })()''')


# ---------------------------------------------------------------------------
# 7. Stuck stop reason fits the hook cap
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 2, 3, 6])
def test_stuck_stop_reason_keeps_recovery_guidance_within_hook_cap(count):
    stuck = [
        {"step_key": f"implement-feature-{i}", "state": "implementing", "step_id": f"step_{i:016x}",
         "worker": f"coder_with_long_name_{i}", "cause": "heartbeat_expired", "heartbeat_age_sec": 12345,
         "role": "owner" if i % 2 else "verifier"}
        for i in range(count)
    ]
    reason = RpcDispatcher._stuck_stop_reason("run_0123456789ab", stuck)
    assert len(reason) <= MAX_STOP_REASON_CHARS
    blocked, delivered = evaluate_rpc_hook_response_for_stop(
        {"bound": True, "run_id": "run_0123456789ab", "should_block_stop": True, "stop_reason": reason,
         "run_status": "active", "progress_classification": "host_unknown", "stuck_steps": stuck})
    assert blocked is True
    assert delivered == reason
    assert 'run_update(status="archived")' in delivered and "不要在同一目录新开 run" in delivered
    assert "implement-feature-0" in delivered
    if count > 2:
        assert f"另有 {count - 2} 项" in delivered or "…" in delivered
