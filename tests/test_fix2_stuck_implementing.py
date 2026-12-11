"""FIX 2: a step stuck in 'implementing' (subagent ended without submit) is named, not silently active forever.

s1 is done; s2 was dispatched and accepted (owner 'working', task inbox message 'accepted'), but the host subagent
never called workflow_author_turn(submit).  Completion must keep refusing, but name the step, its owner and the
message with the recovery options.  Once the owner's heartbeat expires (host_unknown) or the host is observed idle
or ended, the Stop hook blocks once per stuck episode with the same named reason, and never for human-gated blockers.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from orchestrator.board import BoardService
from orchestrator.config import Settings
from orchestrator.daemon import _map_exception_to_response
from orchestrator.db import Database
from orchestrator.hook_runner import evaluate_rpc_hook_response_for_stop
from orchestrator.rpc_handlers import EventBus, RpcDispatcher
from orchestrator.verify_runner import collect
from orchestrator.watchdog import StallWatchdog
from orchestrator.workflow import SETTLED_WORK_PREFIX, WorkflowConflictError, WorkflowService
from orchestrator.workspace_mgr import WorkspaceManager

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")


SESSION = "sess-stuck"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "lib.py").write_text("LIB = 1\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", port_range=(29350, 29390))
    with Database(settings=settings) as db:
        board = BoardService(db, settings)
        mgr = WorkspaceManager(db, settings)
        dispatcher = RpcDispatcher(db, board, mgr, EventBus())

        def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
            return dispatcher.dispatch(tool, kwargs)

        rpc.board = board  # type: ignore[attr-defined]
        yield project, db, rpc


def _record_native(rpc, run_id: str, action: dict[str, Any]) -> None:
    raw = {"task_name": action["target_agent_path"]} if action["action_type"] == "spawn_agent" else {"status": "queued"}
    rpc("native_action_record_call", run_id=run_id, action_id=action["action_id"], claim_token=action["claim_token"],
        expected_revision=action["expected_revision"], outcome="confirmed", raw_response=raw)


def _verify(rpc, tmp_path: Path, run_id: str, step_id: str, *, scope: str, cwd: Path, verifier: str,
            criterion: str, filename: str, expected: str, tag: str) -> dict[str, Any]:
    req = rpc("workflow_prepare_dispatch", run_id=run_id, step_id=step_id, dispatch_action="request_verify",
              task_name=verifier, instruction=f"Verify {scope}")
    _record_native(rpc, run_id, req)
    turn = rpc(
        "workflow_verifier_turn", run_id=run_id, step_id=step_id, message_id=req["message_id"], phase="prepare",
        scope=scope, env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py",
        verification_commands=[{
            "id": f"check-{tag}", "cwd": str(cwd), "timeout_sec": 15, "criteria": [criterion],
            "argv": [sys.executable, "-c",
                     f"from pathlib import Path; assert {expected!r} in Path({filename!r}).read_text()"],
        }],
    )
    out_dir = tmp_path / f"receipt-{tag}"
    receipt = collect(Path(turn["artifact"]["manifest_path"]), out_dir)
    assert receipt["status"] == "finished", receipt
    return rpc("workflow_verifier_turn", run_id=run_id, step_id=step_id, phase="record",
               artifact_id=turn["artifact"]["id"], verdict="PASS", receipt_files=[str(out_dir / "receipt.json")])


def _dispatch_and_accept(rpc, run_id: str, *, key: str, owner: str, verifier: str, criterion: str):
    prep = rpc("workflow_prepare_dispatch", run_id=run_id, create_workspace=True, copy_env=False, owner=owner,
               task_name=owner, verifier=verifier, verifier_task_name=verifier, step_key=key,
               criteria=[criterion], instruction=f"Implement {criterion}")
    _record_native(rpc, run_id, prep)
    accepted = rpc("workflow_author_turn", run_id=run_id, step_id=prep["step"]["id"], message_id=prep["message_id"],
                   phase="accept")
    assert accepted["step"]["state"] == "implementing"
    return prep


@pytest.fixture
def stuck_run(env, tmp_path):
    """s1 delivered, merged, integrated PASS and done; s2 accepted by coder_2 but never submitted."""
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Stuck", project_root=str(project), session_id=SESSION)["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    prep1 = _dispatch_and_accept(rpc, rid, key="s1", owner="coder_1", verifier="verifier_1", criterion="AC-1")
    s1_id, ws1 = prep1["step"]["id"], prep1["workspace"]
    (Path(ws1["path"]) / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    rpc("workflow_author_turn", run_id=rid, step_id=s1_id, message_id=prep1["message_id"], phase="submit",
        summary="Updated app.py")
    _verify(rpc, tmp_path, rid, s1_id, scope="candidate", cwd=Path(ws1["path"]), verifier="verifier_1",
            criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="s1-candidate")
    assert rpc("workspace_merge", workspace_id=ws1["id"])["merged"] is True
    _verify(rpc, tmp_path, rid, s1_id, scope="integrated", cwd=project, verifier="verifier_1",
            criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="s1-integrated")
    current = WorkflowService(db).get_step(s1_id)
    assert rpc("workflow_step_advance", step_id=s1_id, action="complete",
               expected_revision=current["revision"])["state"] == "done"

    prep2 = _dispatch_and_accept(rpc, rid, key="s2", owner="coder_2", verifier="verifier_2", criterion="AC-2")
    assert db.get_worker_by_name(rid, "coder_2")["status"] == "working"
    return rid, s1_id, prep2


def _expire_heartbeat(db, run_id: str, worker: str) -> None:
    with db.transaction() as conn:
        conn.execute("UPDATE workers SET last_heartbeat_at=? WHERE run_id=? AND name=?",
                     (time.time() - 100_000, run_id, worker))


def _stop(rpc, project: Path, **kwargs: Any) -> dict[str, Any]:
    return rpc("session_hook_check", session_id=SESSION, event_name="Stop", cwd=str(project), **kwargs)


def test_closeout_and_run_update_name_the_stuck_step_owner_and_message(env, stuck_run):
    _project, db, rpc = env
    rid, s1_id, prep2 = stuck_run
    s2_id, msg_id = prep2["step"]["id"], prep2["message_id"]
    for tool, args in (("workflow_closeout_run", {}), ("run_update", {"status": "completed"})):
        with pytest.raises(WorkflowConflictError) as info:
            rpc(tool, run_id=rid, **args)
        message = str(info.value)
        assert message.startswith(SETTLED_WORK_PREFIX + ": "), tool
        assert f"step s2 ({s2_id}, implementing) owner @coder_2 (working, heartbeat " in message, tool
        assert f"holds inbox task {msg_id} (accepted)" in message, tool
        assert s1_id not in message
        for option in ("list_agents", 'workflow_step_advance(action="observe")', 'workflow_author_turn phase="submit"',
                       "followup_task", f'"run_id": "{rid}", "status": "archived"', "confirm_workers_stopped=True",
                       "(with expected_working_workers={worker_id: updated_at})",
                       "Never open a new run on the same root"):
            assert option in message, (tool, option)
        assert "not accepted yet" not in message and "workflow_verifier_turn" not in message  # author-only
        assert _map_exception_to_response(info.value).status_code == 409
        assert db.get_run(rid)["status"] == "active"
    # The live subagent is untouched: no worker is stopped and the step is not advanced.
    assert db.get_worker_by_name(rid, "coder_2")["status"] == "working"
    assert WorkflowService(db).get_step(s2_id)["state"] == "implementing"
    # After heartbeat expiry the message says so.
    _expire_heartbeat(db, rid, "coder_2")
    with pytest.raises(WorkflowConflictError, match=r"heartbeat \d+s ago \(expired\)"):
        rpc("workflow_closeout_run", run_id=rid)


def test_stop_hook_blocks_once_after_heartbeat_expiry(env, stuck_run):
    project, db, rpc = env
    rid, _s1_id, prep2 = stuck_run
    s2_id = prep2["step"]["id"]
    # A live author with a fresh heartbeat is normal waiting: never nag.
    fresh = _stop(rpc, project)
    assert fresh["should_block_stop"] is False and fresh["stuck_steps"] == []

    _expire_heartbeat(db, rid, "coder_2")
    preview = _stop(rpc, project, mark_stop_blocked=False)
    assert preview["progress_classification"] == "host_unknown"
    (entry,) = preview["stuck_steps"]
    assert entry["step_id"] == s2_id and entry["worker"] == "coder_2" and entry["cause"] == "heartbeat_expired"
    assert entry["message_ids"] == [prep2["message_id"]]
    assert "stuck=s2@coder_2(heartbeat_expired)" in preview["resume_context"]
    reason = preview["stop_reason"]
    assert preview["should_block_stop"] is True
    assert reason.startswith(f"Run {rid} 有步骤卡住：s2(implementing, step_id=\"{s2_id}\") @coder_2 心跳已超时")
    for option in ("list_agents", 'workflow_step_advance(action="observe")', 'workflow_author_turn(phase="submit")',
                   "followup_task", 'run_update(status="archived")', "不要在同一目录新开 run"):
        assert option in reason, option
    assert "workflow_verifier_turn" not in reason
    assert evaluate_rpc_hook_response_for_stop(preview)[0] is True
    assert evaluate_rpc_hook_response_for_stop(preview)[1] == reason  # fits the hook's 500-char cap

    first = _stop(rpc, project)
    assert first["should_block_stop"] is True and first["stop_reason"] == reason
    again = _stop(rpc, project)
    assert again["should_block_stop"] is False and again["stop_reason"] == ""
    assert again["blocked_key"] == first["blocked_key"]
    # Board chatter (including the watchdog's own heartbeat hint) does not re-arm the same stuck episode.
    alerts = StallWatchdog(db, rpc.board).scan_once()
    assert [a["message"]["summary"].split(" [")[0] for a in alerts] == ["Heartbeat hint: host_unknown"]
    rpc("board_post", run_id=rid, sender="coordinator", msg_type="info", summary="still waiting", body_md="waiting")
    later = _stop(rpc, project)
    assert later["should_block_stop"] is False and later["blocked_key"] == first["blocked_key"]
    assert db.get_worker_by_name(rid, "coder_2")["status"] == "working"  # never auto-stopped


def test_observed_ended_or_idle_agent_is_named_once_per_observation(env, stuck_run):
    project, db, rpc = env
    rid, _s1_id, prep2 = stuck_run
    s2_id = prep2["step"]["id"]
    flow = WorkflowService(db)
    observed: list[str] = []
    for state, cls, cause, text in (("idle", "no_progress", "observed_idle", "宿主观测为空闲/中断"),
                                    ("ended", "user_decision", "observed_ended", "宿主观测为已结束")):
        step = flow.get_step(s2_id)
        rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
            observation={"agent_id": step["owner_agent_id"], "state": state,
                         "observed_at": time.time() + len(observed) * 0.01, "evidence": f"list_agents: {state}"})
        observed.append(state)
        res = _stop(rpc, project)
        assert res["progress_classification"] == cls
        assert [e["cause"] for e in res["stuck_steps"]] == [cause]
        assert res["should_block_stop"] is True and text in res["stop_reason"] and "@coder_2" in res["stop_reason"]
        assert _stop(rpc, project)["should_block_stop"] is False
    assert db.get_worker_by_name(rid, "coder_2")["status"] == "working"


def test_human_gated_blockers_are_not_overridden(env, stuck_run):
    project, db, rpc = env
    rid, _s1_id, _prep2 = stuck_run
    _expire_heartbeat(db, rid, "coder_2")
    # A pending human control must be handled first; the stuck step does not override it.
    control = db.request_worker_control(db.get_worker_by_name(rid, "coder_2")["id"], "stopped")
    res = _stop(rpc, project, mark_stop_blocked=False)
    assert res["should_block_stop"] is False
    db.worker_control_ack(control["id"], "applied", "operator stopped the author")
    # A stopped original worker is a human decision: no stuck entry, no block, no client override.
    stopped = _stop(rpc, project, mark_stop_blocked=False)
    assert stopped["progress_classification"] == "user_decision"
    assert stopped["stuck_steps"] == [] and stopped["should_block_stop"] is False
    assert evaluate_rpc_hook_response_for_stop(dict(stopped, should_block_stop=True, stop_reason="x"))[0] is False


def test_client_veto_still_applies_without_daemon_stuck_flag():
    base = {"bound": True, "run_id": "run-1", "run_status": "active", "should_block_stop": True,
            "stop_reason": "named", "blocked_key": "k"}
    for cls in ("host_unknown", "no_progress", "user_decision"):
        assert evaluate_rpc_hook_response_for_stop(dict(base, progress_classification=cls))[0] is False
        flagged = dict(base, progress_classification=cls, stuck_steps=[{"step_id": "s"}])
        assert evaluate_rpc_hook_response_for_stop(flagged) == (True, "named")
        assert evaluate_rpc_hook_response_for_stop(dict(flagged, run_status="archived"))[0] is False
    for cls in ("needs_reconciliation", "needs_clarification", "inactive", "dependency_wait"):
        flagged = dict(base, progress_classification=cls, stuck_steps=[{"step_id": "s"}])
        assert evaluate_rpc_hook_response_for_stop(flagged)[0] is False


def test_submitting_clears_the_stuck_state(env, tmp_path, stuck_run):
    project, db, rpc = env
    rid, _s1_id, prep2 = stuck_run
    s2_id = prep2["step"]["id"]
    _expire_heartbeat(db, rid, "coder_2")
    assert _stop(rpc, project)["should_block_stop"] is True
    # The woken original author finishes: the step leaves 'implementing' and the normal path takes over.
    ws = prep2["workspace"]
    (Path(ws["path"]) / "lib.py").write_text("LIB = 2\n", encoding="utf-8")
    rpc("workflow_author_turn", run_id=rid, step_id=s2_id, message_id=prep2["message_id"], phase="submit",
        summary="Updated lib.py")
    res = _stop(rpc, project, mark_stop_blocked=False)
    assert res["stuck_steps"] == []
    assert res["should_block_stop"] is True and "candidate_review -> s2" in res["stop_reason"]
    with pytest.raises(WorkflowConflictError, match=r"Step s2 is not ready for closeout \(state='candidate_review'") as info:
        rpc("workflow_closeout_run", run_id=rid)
    assert f"step_id={s2_id}, owner @coder_2, verifier @verifier_2" in str(info.value)
    # A delivered but not yet accepted review names the verifier and its own submit tool.
    req = rpc("workflow_prepare_dispatch", run_id=rid, step_id=s2_id, dispatch_action="request_verify",
              task_name="verifier_2", instruction="Verify candidate")
    _record_native(rpc, rid, req)
    with pytest.raises(WorkflowConflictError) as info:
        rpc("workflow_closeout_run", run_id=rid)
    message = str(info.value)
    assert f"step s2 ({s2_id}, candidate_review) verifier @verifier_2 (working, heartbeat " in message
    assert f"holds inbox review {req['message_id']} (pending)" in message
    assert 'workflow_verifier_turn phase="record"' in message and "workflow_author_turn" not in message
    assert "not accepted yet" in message


def test_slow_alive_author_observed_running_is_not_reblocked_across_stall_windows(env, stuck_run):
    project, db, rpc = env
    rid, _s1_id, prep2 = stuck_run
    s2_id = prep2["step"]["id"]
    flow = WorkflowService(db)
    with db.transaction() as conn:
        conn.execute("UPDATE workers SET stall_threshold_sec=1 WHERE run_id=? AND name='coder_2'", (rid,))
    _expire_heartbeat(db, rid, "coder_2")

    # Turn 0: initial heartbeat_expired blocks once.
    first = _stop(rpc, project, stop_hook_active=False)
    assert first["should_block_stop"] is True
    assert first["progress_classification"] == "host_unknown"
    assert [e["cause"] for e in first["stuck_steps"]] == ["heartbeat_expired"]
    assert not first["stuck_steps"][0].get("acknowledged_running")

    # Coordinator obeys: observes the slow author still running, then stops (stop_hook_active=True).
    step = flow.get_step(s2_id)
    rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
        observation={"agent_id": step["owner_agent_id"], "state": "running",
                     "observed_at": time.time(), "evidence": "list_agents: running (long build)"})
    assert _stop(rpc, project, stop_hook_active=True)["should_block_stop"] is False

    # Even after the stall window elapses AND even if another event overwrote last_stop_blocked_key,
    # heartbeat_expired must NOT nag the slow alive author again in the same dispatch/wake epoch.
    time.sleep(1.2)
    db.update_session_stop_blocked_key(SESSION, "other-step-overwrote-key", run_id=rid)
    for _ in range(2):
        later = _stop(rpc, project, stop_hook_active=False)
        assert later["progress_classification"] == "host_unknown"
        assert later["stuck_steps"][0]["cause"] == "heartbeat_expired"
        assert later["stuck_steps"][0].get("acknowledged_running") is True
        assert later["should_block_stop"] is False
        assert evaluate_rpc_hook_response_for_stop(later)[0] is False
        time.sleep(1.15)

    # Transitioning to observed idle or ended still blocks once per distinct cause.
    step = flow.get_step(s2_id)
    rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
        observation={"agent_id": step["owner_agent_id"], "state": "idle",
                     "observed_at": time.time(), "evidence": "list_agents: idle"})
    idle_res = _stop(rpc, project, stop_hook_active=False)
    assert idle_res["should_block_stop"] is True
    assert [e["cause"] for e in idle_res["stuck_steps"]] == ["observed_idle"]
    assert db.get_worker_by_name(rid, "coder_2")["status"] == "working"


def test_repeated_observe_ended_does_not_reblock_while_idle_to_ended_blocks_once(env, stuck_run):
    project, db, rpc = env
    rid, _s1_id, prep2 = stuck_run
    s2_id = prep2["step"]["id"]
    flow = WorkflowService(db)
    base_ts = time.time()

    # Observe idle -> blocks once.
    step = flow.get_step(s2_id)
    rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
        observation={"agent_id": step["owner_agent_id"], "state": "idle",
                     "observed_at": base_ts, "evidence": "list_agents: idle #1"})
    r_idle = _stop(rpc, project)
    assert r_idle["should_block_stop"] is True
    assert [e["cause"] for e in r_idle["stuck_steps"]] == ["observed_idle"]

    # Repeated observe(idle) bumps step revision but must NOT re-block.
    step = flow.get_step(s2_id)
    rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
        observation={"agent_id": step["owner_agent_id"], "state": "idle",
                     "observed_at": base_ts + 0.05, "evidence": "list_agents: idle #2"})
    r_idle_repeat = _stop(rpc, project)
    assert r_idle_repeat["should_block_stop"] is False
    assert r_idle_repeat["blocked_key"] == r_idle["blocked_key"]

    # Transition idle -> ended changes cause -> blocks once.
    step = flow.get_step(s2_id)
    rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
        observation={"agent_id": step["owner_agent_id"], "state": "ended",
                     "observed_at": base_ts + 0.1, "evidence": "list_agents: ended #1"})
    r_ended = _stop(rpc, project)
    assert r_ended["should_block_stop"] is True
    assert [e["cause"] for e in r_ended["stuck_steps"]] == ["observed_ended"]
    assert r_ended["blocked_key"] != r_idle["blocked_key"]

    # Repeated observe(ended) bumps step revision again -> must NOT re-block.
    step = flow.get_step(s2_id)
    rpc("workflow_step_advance", step_id=s2_id, action="observe", expected_revision=step["revision"],
        observation={"agent_id": step["owner_agent_id"], "state": "ended",
                     "observed_at": base_ts + 0.15, "evidence": "list_agents: ended #2"})
    r_ended_repeat = _stop(rpc, project)
    assert r_ended_repeat["should_block_stop"] is False
    assert r_ended_repeat["blocked_key"] == r_ended["blocked_key"]
