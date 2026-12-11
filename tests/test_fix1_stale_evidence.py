"""FIX 1: earlier integrated evidence made stale by a later whole-tree merge is named and actionable.

Workspace-step integrated scope is the whole tree, so when a coordinator merges, integrated-verifies and
completes steps one after another, every later merge invalidates the earlier steps' integrated PASS.  The
gate must keep blocking completion, but closeout, run_update(completed), the Stop hook and the merge result
must name the stale steps and the exact recovery.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from orchestrator.artifacts import CaptureDeadlineExceeded, capture_content
from orchestrator.board import BoardService
from orchestrator.config import Settings
from orchestrator.daemon import _map_exception_to_response
from orchestrator.db import Database
from orchestrator.hook_runner import evaluate_rpc_hook_response_for_stop
from orchestrator.rpc_handlers import EventBus, RpcDispatcher
from orchestrator.verify_runner import collect
from orchestrator.workflow import StaleVerificationEvidence, WorkflowConflictError, WorkflowService
from orchestrator.workspace_mgr import WorkspaceManager

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")



@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "lib.py").write_text("LIB = 1\n", encoding="utf-8")
    (project / "util.py").write_text("UTIL = 1\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", port_range=(29300, 29340))
    with Database(settings=settings) as db:
        board = BoardService(db, settings)
        mgr = WorkspaceManager(db, settings)
        dispatcher = RpcDispatcher(db, board, mgr, EventBus())

        def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
            return dispatcher.dispatch(tool, kwargs)

        rpc.dispatcher = dispatcher  # type: ignore[attr-defined]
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


def _deliver_and_merge(rpc, project: Path, tmp_path: Path, run_id: str, *, key: str, owner: str, verifier: str,
                       criterion: str, filename: str, content: str) -> tuple[dict[str, Any], dict[str, Any]]:
    prep = rpc("workflow_prepare_dispatch", run_id=run_id, create_workspace=True, copy_env=False, owner=owner,
               task_name=owner, verifier=verifier, verifier_task_name=verifier, step_key=key,
               criteria=[criterion], instruction=f"Implement {criterion}")
    _record_native(rpc, run_id, prep)
    step_id, ws = prep["step"]["id"], prep["workspace"]
    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="accept")
    (Path(ws["path"]) / filename).write_text(content, encoding="utf-8")
    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="submit",
        summary=f"Updated {filename}")
    result = _verify(rpc, tmp_path, run_id, step_id, scope="candidate", cwd=Path(ws["path"]), verifier=verifier,
                     criterion=criterion, filename=filename, expected=content.strip(), tag=f"{key}-candidate")
    assert result["step"]["state"] == "ready_to_merge"
    merge = rpc("workspace_merge", workspace_id=ws["id"])
    assert merge["merged"] is True
    return prep["step"], merge


def _integrate_and_complete(rpc, db, project: Path, tmp_path: Path, run_id: str, step_id: str, *, key: str,
                            verifier: str, criterion: str, filename: str, expected: str, tag: str) -> None:
    _verify(rpc, tmp_path, run_id, step_id, scope="integrated", cwd=project, verifier=verifier,
            criterion=criterion, filename=filename, expected=expected, tag=tag)
    current = WorkflowService(db).get_step(step_id)
    done = rpc("workflow_step_advance", step_id=step_id, action="complete", expected_revision=current["revision"])
    assert done["state"] == "done"


# (key, owner, verifier, criterion, file, new content) delivered one after another, as teamwork/SKILL.md prescribes.
_STEPS = (
    ("s1", "coder_1", "verifier_1", "AC-1", "app.py", "VALUE = 2"),
    ("s2", "coder_2", "verifier_2", "AC-2", "lib.py", "LIB = 2"),
    ("s3", "coder_3", "verifier_3", "AC-3", "util.py", "UTIL = 2"),
)


def _sequential_run(env, tmp_path, count: int, session_id: str):
    """Merge + integrated PASS + complete each step before merging the next one."""
    project, db, rpc = env
    plan = _STEPS[:count]
    run = rpc("run_create", mode="boost", title="Sequential", project_root=str(project), session_id=session_id)
    rid = run["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={owner: [filename] for _key, owner, _v, _c, filename, _t in plan},
        acceptance_criteria=[criterion for _key, _o, _v, criterion, _f, _t in plan])
    steps, merges = [], []
    for key, owner, verifier, criterion, filename, text in plan:
        step, merge = _deliver_and_merge(rpc, project, tmp_path, rid, key=key, owner=owner, verifier=verifier,
                                         criterion=criterion, filename=filename, content=text + "\n")
        _integrate_and_complete(rpc, db, project, tmp_path, rid, step["id"], key=key, verifier=verifier,
                                criterion=criterion, filename=filename, expected=text, tag=f"{key}-integrated")
        steps.append(step)
        merges.append(merge)
    return rid, steps, merges


@pytest.fixture
def stale_run(env, tmp_path):
    """s1 merged + integrated PASS + complete, then s2 merged (whole-tree change) + integrated PASS + complete."""
    rid, (s1, s2), (merge1, merge2) = _sequential_run(env, tmp_path, 2, "sess-stale")
    assert "stale_evidence_warning" not in merge1
    return rid, s1, s2, merge2


def test_merge_result_warns_about_earlier_steps_made_stale(stale_run):
    _rid, s1, s2, merge2 = stale_run
    warning = merge2["stale_evidence_warning"]
    assert [item["step_key"] for item in warning["steps"]] == ["s1"]
    assert warning["steps"][0]["step_id"] == s1["id"]
    assert warning["steps"][0]["state"] == "done"
    assert warning["steps"][0]["changed_paths"] == ["lib.py"]
    assert all(item["step_id"] != s2["id"] for item in warning["steps"])
    assert f'workflow_step_advance(step_id="{s1["id"]}", action="reverify"' in warning["hint"]
    assert "Merge every remaining workspace first" in warning["hint"]
    json.dumps(warning)  # MCP/JSON serialisable


def test_closeout_and_run_update_name_stale_step_and_recovery(env, stale_run):
    _project, db, rpc = env
    rid, s1, s2, _ = stale_run
    revision = WorkflowService(db).get_step(s1["id"])["revision"]
    for tool, args in (("workflow_closeout_run", {}), ("run_update", {"status": "completed"})):
        with pytest.raises(StaleVerificationEvidence) as info:
            rpc(tool, run_id=rid, **args)
        message = str(info.value)
        assert message.startswith("Approved artifact or evidence is stale"), tool
        assert f"s1 ({s1['id']}, done; changed: lib.py)" in message, tool
        assert (f'workflow_step_advance(step_id="{s1["id"]}", action="reverify", '
                f'expected_revision={revision})') in message
        assert 'scope="integrated"' in message and message.endswith("then workflow_closeout_run.")
        assert s2["id"] not in message
        assert _map_exception_to_response(info.value).status_code == 409
        assert db.get_run(rid)["status"] == "active"
    # The gate inside the write transaction names the step too (paths are added only outside it).
    with pytest.raises(StaleVerificationEvidence, match=s1["id"]) as info:
        db.update_run(rid, status="completed")
    assert "action=\"reverify\"" in str(info.value) and "changed:" not in str(info.value)
    assert WorkflowService(db).get_step(s1["id"])["state"] == "done"
    assert db.get_run(rid)["status"] == "active"


def test_stop_hook_names_stale_step_instead_of_awaiting_closeout(env, stale_run):
    project, _db, rpc = env
    rid, s1, _s2, _ = stale_run
    res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
              mark_stop_blocked=False)
    assert res["run_id"] == rid
    assert res["progress_classification"] == "completed"
    assert res["awaiting_closeout"] is False
    assert [item["step_key"] for item in res["stale_evidence"]] == ["s1"]
    assert res["should_block_stop"] is True
    assert "等待 closeout" not in res["stop_reason"]
    assert "reverify -> s1:" in res["stop_reason"] and s1["id"] in res["stop_reason"]
    assert "stale_evidence=s1" in res["resume_context"]
    assert evaluate_rpc_hook_response_for_stop(res)[0] is True
    # Non-Stop events report the same state through the resume context.
    prompt = rpc("session_hook_check", session_id="sess-stale", event_name="SessionStart", cwd=str(project))
    assert "stale_evidence=s1" in prompt["resume_context"]
    # Once per blocked_key: a marked Stop is not repeated for the same state.
    first = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project))
    assert first["should_block_stop"] is True
    again = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project))
    assert again["should_block_stop"] is False and again["blocked_key"] == first["blocked_key"]


def test_reverify_and_fresh_integrated_pass_allow_closeout(env, tmp_path, stale_run, monkeypatch):
    project, db, rpc = env
    rid, s1, _s2, _ = stale_run
    current = WorkflowService(db).get_step(s1["id"])
    reopened = rpc("workflow_step_advance", step_id=s1["id"], action="reverify", expected_revision=current["revision"])
    assert reopened["state"] == "integrated_review"
    # Still blocked until a fresh integrated verification exists (gate not weakened).
    with pytest.raises(WorkflowConflictError):
        rpc("workflow_closeout_run", run_id=rid)
    # Every step is done or in integrated_review, so the hook rehashes (1.0.5: a stale PASS awaiting `complete`
    # is named too); the reopened step has no current PASS yet, so nothing is stale and it points at its gate.
    calls: list[str] = []
    workflow = rpc.dispatcher.workflow
    original = workflow.stale_completion_evidence
    monkeypatch.setattr(workflow, "stale_completion_evidence",
                        lambda run_id, **kw: calls.append(run_id) or original(run_id, **kw))
    pending = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
                  mark_stop_blocked=False)
    assert calls and set(calls) == {rid} and pending["stale_evidence"] == [] and pending["awaiting_closeout"] is False
    assert "integrated_review -> s1" in pending["stop_reason"]
    calls.clear()
    _verify(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
            criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="s1-reverify")
    current = WorkflowService(db).get_step(s1["id"])
    rpc("workflow_step_advance", step_id=s1["id"], action="complete", expected_revision=current["revision"])
    res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
              mark_stop_blocked=False)
    assert calls == [rid]
    assert res["stale_evidence"] == [] and res["awaiting_closeout"] is True
    assert "等待 closeout" in res["stop_reason"]
    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert db.get_run(rid)["status"] == "completed"


def test_every_stale_step_is_named(env, tmp_path):
    project, db, rpc = env
    rid, (s1, s2, s3), merges = _sequential_run(env, tmp_path, 3, "sess-three")
    assert [item["step_key"] for item in merges[2]["stale_evidence_warning"]["steps"]] == ["s1", "s2"]
    with pytest.raises(StaleVerificationEvidence) as info:
        rpc("workflow_closeout_run", run_id=rid)
    message = str(info.value)
    for step in (s1, s2):
        assert f'workflow_step_advance(step_id="{step["id"]}", action="reverify"' in message
    assert "changed: lib.py, util.py" in message and "changed: util.py" in message
    assert s3["id"] not in message
    res = rpc("session_hook_check", session_id="sess-three", event_name="Stop", cwd=str(project),
              mark_stop_blocked=False)
    assert [item["step_key"] for item in res["stale_evidence"]] == ["s1", "s2"]
    assert "reverify -> s1, s2:" in res["stop_reason"]
    # Recover both, then closeout succeeds; no step was skipped or auto-completed.
    for step, (key, _o, verifier, criterion, filename, text) in zip((s1, s2), _STEPS):
        current = WorkflowService(db).get_step(step["id"])
        rpc("workflow_step_advance", step_id=step["id"], action="reverify", expected_revision=current["revision"])
        _verify(rpc, tmp_path, rid, step["id"], scope="integrated", cwd=project, verifier=verifier,
                criterion=criterion, filename=filename, expected=text, tag=f"{key}-reverify")
    assert WorkflowService(db).stale_completion_evidence(rid) == []
    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert sorted(result["advanced_steps"]) == sorted([s1["id"], s2["id"]])


def test_uncompleted_integrated_pass_is_warned_and_needs_only_a_fresh_verify(env, tmp_path):
    project, db, rpc = env
    run = rpc("run_create", mode="boost", title="Not completed", project_root=str(project), session_id="sess-ir")
    rid = run["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, _ = _deliver_and_merge(rpc, project, tmp_path, rid, key="s1", owner="coder_1", verifier="verifier_1",
                               criterion="AC-1", filename="app.py", content="VALUE = 2\n")
    _verify(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
            criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="ir-s1")
    s2, merge2 = _deliver_and_merge(rpc, project, tmp_path, rid, key="s2", owner="coder_2", verifier="verifier_2",
                                    criterion="AC-2", filename="lib.py", content="LIB = 2\n")
    (entry,) = merge2["stale_evidence_warning"]["steps"]
    assert entry["step_key"] == "s1" and entry["state"] == "integrated_review"
    hint = merge2["stale_evidence_warning"]["hint"]
    assert 'action="reverify"' not in hint
    assert f'workflow_prepare_dispatch(dispatch_action="request_verify", step_id="{s1["id"]}")' in hint
    _verify(rpc, tmp_path, rid, s2["id"], scope="integrated", cwd=project, verifier="verifier_2",
            criterion="AC-2", filename="lib.py", expected="LIB = 2", tag="ir-s2")
    with pytest.raises(StaleVerificationEvidence, match=s1["id"]) as info:
        rpc("workflow_closeout_run", run_id=rid)
    assert 'action="reverify"' not in str(info.value) and s2["id"] not in str(info.value)
    assert WorkflowService(db).get_step(s1["id"])["state"] == "integrated_review"
    _verify(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
            criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="ir-s1-fresh")
    assert rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"


def test_stale_helper_is_empty_when_evidence_is_current(env, tmp_path):
    project, db, rpc = env
    run = rpc("run_create", mode="boost", title="Merge first", project_root=str(project), session_id="sess-ok")
    rid = run["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    # Recommended order: merge all workspaces first, then integrated verification.
    s1, _ = _deliver_and_merge(rpc, project, tmp_path, rid, key="s1", owner="coder_1", verifier="verifier_1",
                               criterion="AC-1", filename="app.py", content="VALUE = 2\n")
    s2, merge2 = _deliver_and_merge(rpc, project, tmp_path, rid, key="s2", owner="coder_2", verifier="verifier_2",
                                    criterion="AC-2", filename="lib.py", content="LIB = 2\n")
    assert "stale_evidence_warning" not in merge2
    _verify(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
            criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="ok-s1")
    _verify(rpc, tmp_path, rid, s2["id"], scope="integrated", cwd=project, verifier="verifier_2",
            criterion="AC-2", filename="lib.py", expected="LIB = 2", tag="ok-s2")
    assert WorkflowService(db).stale_completion_evidence(rid) == []
    assert rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"


def test_human_paused_worker_suppresses_stale_stop_block_but_not_plain_closeout(env, tmp_path, stale_run):
    project, db, rpc = env
    rid, s1, _s2, _ = stale_run

    # Pause the stale step's verifier via dashboard control.
    verifier = db.get_worker_by_name(rid, "verifier_1")
    ctrl = db.request_worker_control(verifier["id"], "stopped")
    db.worker_control_ack(ctrl["id"], "applied", "operator paused verifier_1")
    assert db.get_worker_by_name(rid, "verifier_1")["status"] == "stopped"

    res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project))
    assert res["awaiting_closeout"] is False
    assert [item["step_key"] for item in res["stale_evidence"]] == ["s1"]
    assert res["should_block_stop"] is False
    assert evaluate_rpc_hook_response_for_stop(res)[0] is False
    assert "stale_evidence=s1" in res["resume_context"]
    assert "verifier_1" in res["resume_context"]
    assert len(res["resume_context"]) <= 800

    # Also verify a paused owner of a stale step is surfaced in resume_context and suppresses Stop block.
    owner = db.get_worker_by_name(rid, "coder_1")
    ctrl2 = db.request_worker_control(owner["id"], "stopped")
    db.worker_control_ack(ctrl2["id"], "applied", "operator paused coder_1")
    res_both = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
                   mark_stop_blocked=False)
    assert res_both["should_block_stop"] is False
    assert "verifier_1" in res_both["resume_context"] and "coder_1" in res_both["resume_context"]

    # Plain awaiting_closeout (no stale evidence) needs no worker dispatch, so paused workers do not suppress it.
    project2 = tmp_path / "project2"
    project2.mkdir()
    (project2 / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    out2 = tmp_path / "run2"
    run2 = rpc("run_create", mode="boost", title="Merge first paused", project_root=str(project2),
               session_id="sess-ok-paused")
    rid2 = run2["id"]
    rpc("task_packet_save", run_id=rid2, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    s_ok, _ = _deliver_and_merge(rpc, project2, out2, rid2, key="s1", owner="coder_1", verifier="verifier_1",
                                 criterion="AC-1", filename="app.py", content="VALUE = 3\n")
    _integrate_and_complete(rpc, db, project2, out2, rid2, s_ok["id"], key="s1", verifier="verifier_1",
                            criterion="AC-1", filename="app.py", expected="VALUE = 3", tag="ok-paused")
    v_ok = db.get_worker_by_name(rid2, "verifier_1")
    ctrl3 = db.request_worker_control(v_ok["id"], "stopped")
    db.worker_control_ack(ctrl3["id"], "applied", "operator paused verifier_1 after done")
    closeout_res = rpc("session_hook_check", session_id="sess-ok-paused", event_name="Stop", cwd=str(project2),
                       mark_stop_blocked=False)
    assert closeout_res["awaiting_closeout"] is True
    assert closeout_res["should_block_stop"] is True
    assert "等待 closeout" in closeout_res["stop_reason"]


def test_capture_deadline_fallback_preserves_db_proven_stale_and_awaiting_closeout(
    env, tmp_path, stale_run, monkeypatch
):
    project, db, rpc = env
    rid, s1, _s2, _ = stale_run

    # Bounded scan matches unbounded scan identically (including .triignore, root .env, excluded dirs).
    (project / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (project / ".triignore").write_text("ignored.tmp\nignored_dir/\n", encoding="utf-8")
    (project / "ignored.tmp").write_text("x\n", encoding="utf-8")
    (project / "ignored_dir").mkdir()
    (project / "ignored_dir" / "a.py").write_text("y\n", encoding="utf-8")
    (project / "__pycache__").mkdir()
    (project / "__pycache__" / "c.pyc").write_bytes(b"z")
    unbounded = capture_content(project)
    bounded = capture_content(project, deadline=time.monotonic() + 30.0)
    assert bounded["manifest"] == unbounded["manifest"]
    with pytest.raises(CaptureDeadlineExceeded):
        capture_content(project, deadline=time.monotonic() - 1.0)

    # Restore clean project without extra files so current-evidence test below stays clean.
    for extra in (project / ".env", project / ".triignore", project / "ignored.tmp",
                  project / "ignored_dir" / "a.py", project / "__pycache__" / "c.pyc"):
        extra.unlink()
    (project / "ignored_dir").rmdir()
    (project / "__pycache__").rmdir()

    # Simulate live recapture hitting CaptureDeadlineExceeded: sequential-merge stale step is STILL proven via DB pass.
    import orchestrator.workflow as wf_mod

    orig_recapture = wf_mod.recapture

    def _always_timeout(descriptor, *, deadline=None):
        if deadline is not None:
            raise CaptureDeadlineExceeded("simulated large tree timeout")
        return orig_recapture(descriptor, deadline=deadline)

    monkeypatch.setattr(wf_mod, "recapture", _always_timeout)
    stale_res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project),
                    mark_stop_blocked=False)
    assert [item["step_key"] for item in stale_res["stale_evidence"]] == ["s1"]
    assert stale_res["stale_evidence"][0]["step_id"] == s1["id"]
    assert stale_res["stale_evidence"][0]["changed_paths"] == ["lib.py"]
    assert stale_res["should_block_stop"] is True
    assert "reverify -> s1:" in stale_res["stop_reason"]

    # When evidence is current (no DB-proven drift) and live recapture exceeds deadline, awaiting_closeout is preserved.
    project2 = tmp_path / "project2"
    project2.mkdir()
    (project2 / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project2 / "lib.py").write_text("LIB = 1\n", encoding="utf-8")
    out2 = tmp_path / "run2"
    run2 = rpc("run_create", mode="boost", title="Current large", project_root=str(project2),
               session_id="sess-current-large")
    rid2 = run2["id"]
    rpc("task_packet_save", run_id=rid2, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    cs1, _ = _deliver_and_merge(rpc, project2, out2, rid2, key="s1", owner="coder_1", verifier="verifier_1",
                                criterion="AC-1", filename="app.py", content="VALUE = 4\n")
    cs2, _ = _deliver_and_merge(rpc, project2, out2, rid2, key="s2", owner="coder_2", verifier="verifier_2",
                                criterion="AC-2", filename="lib.py", content="LIB = 4\n")
    _integrate_and_complete(rpc, db, project2, out2, rid2, cs1["id"], key="s1", verifier="verifier_1",
                            criterion="AC-1", filename="app.py", expected="VALUE = 4", tag="cur-s1")
    _integrate_and_complete(rpc, db, project2, out2, rid2, cs2["id"], key="s2", verifier="verifier_2",
                            criterion="AC-2", filename="lib.py", expected="LIB = 4", tag="cur-s2")
    ok_res = rpc("session_hook_check", session_id="sess-current-large", event_name="Stop", cwd=str(project2),
                 mark_stop_blocked=False)
    assert ok_res["stale_evidence"] == []
    assert ok_res["awaiting_closeout"] is True
    assert ok_res["should_block_stop"] is True
    assert "等待 closeout" in ok_res["stop_reason"]


def test_slow_hook_does_not_consume_last_stop_blocked_key(env, stale_run, monkeypatch):
    project, db, rpc = env
    rid, _s1, _s2, _ = stale_run

    import orchestrator.rpc_handlers as rh_mod

    # Simulate elapsed wall time >= 1.05s between hook entry and mark_stop_blocked write.
    clock = [100.0]
    orig_stale = rpc.dispatcher.workflow.stale_completion_evidence

    def _slow_stale(run_id, **kw):
        res = orig_stale(run_id, **kw)
        clock[0] += 1.2
        return res

    monkeypatch.setattr(rh_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(rpc.dispatcher.workflow, "stale_completion_evidence", _slow_stale)

    slow_res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project))
    assert slow_res["should_block_stop"] is True
    binding = db.get_session_binding("sess-stale", rid)
    assert binding is not None and binding["last_stop_blocked_key"] != slow_res["blocked_key"]

    # Subsequent fast Stop hook still delivers the block and consumes last_stop_blocked_key once.
    monkeypatch.setattr(rpc.dispatcher.workflow, "stale_completion_evidence", orig_stale)
    fast_res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project))
    assert fast_res["should_block_stop"] is True
    binding_after = db.get_session_binding("sess-stale", rid)
    assert binding_after is not None and binding_after["last_stop_blocked_key"] == fast_res["blocked_key"]
    repeat_res = rpc("session_hook_check", session_id="sess-stale", event_name="Stop", cwd=str(project))
    assert repeat_res["should_block_stop"] is False
