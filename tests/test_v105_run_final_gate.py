"""v1.0.5: run-level final integration gate (integration_gate="run_final") and small UX follow-ups.

Each step is accepted on its own delivery: a merged workspace step reuses its candidate PASS plus the merge
proof, a workspace-less step its current candidate PASS.  One independent verification of the whole merged
tree against every criterion closes the run, so a later merge never invalidates an earlier step.  Runs
created before keep integration_gate="per_step" and the old behaviour.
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
from orchestrator.native_actions import NativeActionConflictError
from orchestrator.rpc_handlers import EventBus, RpcDispatcher
from orchestrator.verify_runner import collect
from orchestrator.workflow import (
    FINAL_INTEGRATION_KEY,
    FINAL_INTEGRATION_PREFIX,
    StaleVerificationEvidence,
    WorkflowConflictError,
    WorkflowService,
)
from orchestrator.workspace_mgr import WorkspaceManager


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "lib.py").write_text("LIB = 1\n", encoding="utf-8")
    (project / "other.txt").write_text("unowned\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", port_range=(29350, 29390))
    with Database(settings=settings) as db:
        board = BoardService(db, settings)
        mgr = WorkspaceManager(db, settings)
        dispatcher = RpcDispatcher(db, board, mgr, EventBus())

        def rpc(tool: str, /, **kwargs: Any) -> dict[str, Any]:
            return dispatcher.dispatch(tool, dispatcher.validate_arguments(tool, kwargs))

        yield project, db, rpc


def _record_native(rpc, run_id: str, action: dict[str, Any]) -> None:
    raw = {"task_name": action["target_agent_path"]} if action["action_type"] == "spawn_agent" else {"status": "queued"}
    rpc("native_action_record_call", run_id=run_id, action_id=action["action_id"], claim_token=action["claim_token"],
        expected_revision=action["expected_revision"], outcome="confirmed", raw_response=raw)


def _check(criterion: str, filename: str, expected: str, cwd: Path, tag: str) -> dict[str, Any]:
    return {"id": f"check-{tag}-{criterion}", "cwd": str(cwd), "timeout_sec": 15, "criteria": [criterion],
            "argv": [sys.executable, "-c",
                     f"from pathlib import Path; assert {expected!r} in Path({filename!r}).read_text()"]}


def _turn(rpc, tmp_path: Path, run_id: str, step_id: str, message_id: str, *, scope: str,
          commands: list[dict[str, Any]], verdict: str = "PASS", tag: str) -> dict[str, Any]:
    turn = rpc("workflow_verifier_turn", run_id=run_id, step_id=step_id, message_id=message_id, phase="prepare",
               scope=scope, env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py",
               verification_commands=commands)
    out_dir = tmp_path / f"receipt-{tag}"
    receipt = collect(Path(turn["artifact"]["manifest_path"]), out_dir)
    assert receipt["status"] == "finished", receipt
    args: dict[str, Any] = {}
    if verdict == "FAIL":
        args["criteria_results"] = [
            {"criterion": c, "status": "PASS" if result["exit_code"] == 0 else "FAIL"}
            for cmd, result in zip(commands, receipt["commands"], strict=True) for c in cmd["criteria"]
        ]
        assert any(item["status"] == "FAIL" for item in args["criteria_results"])
    record = rpc("workflow_verifier_turn", run_id=run_id, step_id=step_id, phase="record",
                 artifact_id=turn["artifact"]["id"], verdict=verdict, receipt_files=[str(out_dir / "receipt.json")],
                 **args)
    record["artifact"] = turn["artifact"]
    return record


def _verify_step(rpc, tmp_path, run_id, step_id, *, scope, cwd, verifier, criterion, filename, expected, tag):
    req = rpc("workflow_prepare_dispatch", run_id=run_id, step_id=step_id, dispatch_action="request_verify",
              task_name=verifier, instruction=f"Verify {scope}")
    _record_native(rpc, run_id, req)
    return _turn(rpc, tmp_path, run_id, step_id, req["message_id"], scope=scope,
                 commands=[_check(criterion, filename, expected, cwd, tag)], tag=tag)


def _deliver_and_merge(rpc, tmp_path, run_id, *, key, owner, verifier, criterion, filename, content):
    prep = rpc("workflow_prepare_dispatch", run_id=run_id, create_workspace=True, copy_env=False, owner=owner,
               task_name=owner, verifier=verifier, verifier_task_name=verifier, step_key=key,
               criteria=[criterion], instruction=f"Implement {criterion}")
    _record_native(rpc, run_id, prep)
    step_id, ws = prep["step"]["id"], prep["workspace"]
    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="accept")
    (Path(ws["path"]) / filename).write_text(content, encoding="utf-8")
    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="submit",
        summary=f"Updated {filename}")
    result = _verify_step(rpc, tmp_path, run_id, step_id, scope="candidate", cwd=Path(ws["path"]),
                          verifier=verifier, criterion=criterion, filename=filename, expected=content.strip(),
                          tag=f"{key}-candidate")
    assert result["step"]["state"] == "ready_to_merge"
    merge = rpc("workspace_merge", workspace_id=ws["id"])
    assert merge["merged"] is True
    return prep["step"], merge


def _complete(rpc, db, step_id: str) -> dict[str, Any]:
    current = WorkflowService(db).get_step(step_id)
    return rpc("workflow_step_advance", step_id=step_id, action="complete", expected_revision=current["revision"])


PLAN = (
    ("s1", "coder_1", "verifier_1", "AC-1", "app.py", "VALUE = 2"),
    ("s2", "coder_2", "verifier_2", "AC-2", "lib.py", "LIB = 2"),
)


def _two_step_run(env, tmp_path, session_id: str, *, complete: bool = True):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Run final", project_root=str(project), session_id=session_id)["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={owner: [filename] for _k, owner, _v, _c, filename, _t in PLAN},
        acceptance_criteria=[criterion for _k, _o, _v, criterion, _f, _t in PLAN])
    steps, merges = [], []
    for key, owner, verifier, criterion, filename, text in PLAN:
        step, merge = _deliver_and_merge(rpc, tmp_path, rid, key=key, owner=owner, verifier=verifier,
                                         criterion=criterion, filename=filename, content=text + "\n")
        if complete:
            assert _complete(rpc, db, step["id"])["state"] == "done"
        steps.append(step)
        merges.append(merge)
    return rid, steps, merges


def _final_commands(project: Path, tag: str) -> list[dict[str, Any]]:
    return [_check(criterion, filename, text, project, tag) for _k, _o, _v, criterion, filename, text in PLAN]


def _request_final(rpc, run_id: str, verifier: str = "verifier_1") -> dict[str, Any]:
    req = rpc("workflow_prepare_dispatch", run_id=run_id, dispatch_action="request_final_verify",
              verifier=verifier, verifier_task_name=verifier, instruction="Final integration review")
    _record_native(rpc, run_id, req)
    return req


# --------------------------------------------------------------------------- policy


def test_new_runs_default_to_run_final_and_the_gate_is_frozen(env):
    project, db, rpc = env
    run = rpc("run_create", mode="boost", title="Default", project_root=str(project))
    assert run["metadata"]["integration_gate"] == "run_final"
    rpc("run_update", run_id=run["id"], metadata={"note": "x"})
    assert db.get_run(run["id"])["metadata"] == {"note": "x", "integration_gate": "run_final"}
    with pytest.raises(ValueError, match="frozen"):
        rpc("run_update", run_id=run["id"], metadata={"integration_gate": "per_step"})
    legacy = rpc("run_create", mode="swarm", title="Legacy", project_root=str(project),
                 metadata={"integration_gate": "per_step"})
    assert legacy["metadata"]["integration_gate"] == "per_step"
    with pytest.raises(ValueError, match="integration_gate"):
        rpc("run_create", mode="swarm", title="Bad", project_root=str(project), metadata={"integration_gate": "x"})


def test_run_metadata_must_be_an_object_and_cannot_erase_the_gate(env):
    project, db, rpc = env
    run = rpc("run_create", mode="boost", title="Default", project_root=str(project))
    for invalid in ([], False, "[]", "null"):
        with pytest.raises(ValueError, match="metadata must be a JSON object"):
            rpc("run_create", mode="boost", title="Invalid", project_root=str(project), metadata=invalid)
        with pytest.raises(ValueError, match="metadata must be a JSON object"):
            rpc("run_update", run_id=run["id"], metadata=invalid)
    with pytest.raises(ValueError, match="integration_gate"):
        rpc("run_create", mode="boost", title="Invalid", project_root=str(project), metadata={"integration_gate": []})
    assert db.get_run(run["id"])["metadata"] == {"integration_gate": "run_final"}
    assert db.update_run(run["id"], metadata='{"note":"kept"}')["metadata"] == {
        "note": "kept", "integration_gate": "run_final",
    }


def test_runs_without_a_recorded_gate_keep_per_step_semantics(env):
    project, db, rpc = env
    run = rpc("run_create", mode="boost", title="Old", project_root=str(project))
    with db.transaction() as conn:  # a run created by 1.0.4 has no integration_gate key
        conn.execute("UPDATE runs SET metadata_json='{}' WHERE id=?", (run["id"],))
    from orchestrator.workflow import run_integration_gate
    assert run_integration_gate(db.get_run(run["id"])) == "per_step"
    rpc("run_update", run_id=run["id"], metadata={"note": "still old"})
    assert "integration_gate" not in db.get_run(run["id"])["metadata"]


# --------------------------------------------------------------------------- the main flow


def _native_plan(rpc, rid):
    status = rpc("board_status", run_id=rid, compact=True)
    assert status["run_id"] == rid
    payload = status["native_plan"]
    assert set(payload) == {"plan", "explanation"}
    assert all(set(item) == {"step", "status"} and item["status"] in {"pending", "in_progress", "completed"}
               for item in payload["plan"])
    assert sum(item["status"] == "in_progress" for item in payload["plan"]) <= 1
    return payload


@pytest.mark.parametrize("mode", ["boost", "teamwork", "swarm"])
def test_native_plan_is_run_scoped_and_archiving_is_not_completion(env, mode):
    project, db, rpc = env
    rid = rpc("run_create", mode=mode, title="Progress", project_root=str(project))["id"]
    initial = _native_plan(rpc, rid)
    assert initial["plan"][0]["status"] == "in_progress"
    assert "native_plan" not in rpc("board_status", run_id=rid, controls_only=True, compact=True)
    assert "native_plan" not in rpc("board_status", run_id=rid)
    rpc("task_packet_save", run_id=rid, title="P", goal="G")
    assert _native_plan(rpc, rid)["plan"][0]["status"] == "in_progress"
    rpc("task_packet_save", run_id=rid, title="P", goal="G", status="draft",
        file_ownership={"dev": ["app.py"]}, acceptance_criteria=["AC"])
    assert _native_plan(rpc, rid)["plan"][0]["status"] == "in_progress"
    rpc("task_packet_save", run_id=rid, title="P", goal="G", file_ownership={"dev": ["app.py"]},
        acceptance_criteria=["AC"])
    frozen = _native_plan(rpc, rid)
    assert frozen["plan"][0]["status"] == "completed" and frozen["plan"][1]["status"] == "in_progress"
    assert _native_plan(rpc, rid) == frozen
    rpc("run_update", run_id=rid, status="archived", reason="stop")
    archived = _native_plan(rpc, rid)
    assert archived["plan"][-1]["status"] == "pending" and "归档" in archived["explanation"]
    assert all(item["status"] != "in_progress" for item in archived["plan"])


def test_merges_never_stale_earlier_steps_and_one_final_review_closes_the_run(env, tmp_path):
    project, db, rpc = env
    rid, (s1, s2), (merge1, merge2) = _two_step_run(env, tmp_path, "sess-final")
    # A merged workspace step is accepted on its candidate PASS + merge proof; no per-step integrated review.
    for merge in (merge1, merge2):
        assert merge["integration_gate"] == "run_final"
        assert "request_final_verify" in merge["next"]
        assert "stale_evidence_warning" not in merge
    assert WorkflowService(db).stale_completion_evidence(rid) == []
    # classify_run can already say "completed" here, but the run still needs its final gate.
    before_final = _native_plan(rpc, rid)
    assert before_final["plan"][-1]["status"] == "in_progress"
    assert "整轮" in before_final["plan"][-1]["step"]

    # Closeout and run_update(completed) demand the final whole-tree review.
    for tool, extra in (("workflow_closeout_run", {}), ("run_update", {"status": "completed"})):
        with pytest.raises(WorkflowConflictError, match=FINAL_INTEGRATION_PREFIX) as info:
            rpc(tool, run_id=rid, **extra)
        assert "request_final_verify" in str(info.value)
        assert _map_exception_to_response(info.value).status_code == 409

    # The Stop hook asks for it instead of "等待 closeout".
    hook = rpc("session_hook_check", session_id="sess-final", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert hook["should_block_stop"] is True and hook["awaiting_closeout"] is False
    assert hook["stop_reason"].count("request_final_verify") >= 1 and "等待 closeout" not in hook["stop_reason"]
    assert "final_integration=pending" in hook["resume_context"]
    assert hook["stale_evidence"] == [] and hook["final_integration_pending"] is True
    assert evaluate_rpc_hook_response_for_stop(hook)[0] is True  # the client adapter lets the block through

    # The final verifier must be independent of every author.
    with pytest.raises(WorkflowConflictError, match="independent"):
        rpc("workflow_prepare_dispatch", run_id=rid, dispatch_action="request_final_verify",
            verifier="coder_1", verifier_task_name="coder_1", instruction="x")

    req = _request_final(rpc, rid)
    final = req["step"]
    assert final["step_key"] == FINAL_INTEGRATION_KEY and final["kind"] == "integration"
    assert final["state"] == "integrated_review" and final["owner"] == "coordinator"
    assert set(final["criteria"]) == {"AC-1", "AC-2"} and final["dependencies"] == [s1["id"], s2["id"]]

    # Commands must cover every acceptance criterion.
    with pytest.raises(ValueError, match="cover exactly"):
        rpc("workflow_verifier_turn", run_id=rid, step_id=final["id"], phase="prepare", scope="integrated",
            env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py",
            verification_commands=[_check("AC-1", "app.py", "VALUE = 2", project, "partial")])
    record = _turn(rpc, tmp_path, rid, final["id"], req["message_id"], scope="integrated",
                   commands=_final_commands(project, "final"), tag="final")
    assert record["artifact"]["descriptor"]["paths"] is None  # the whole merged tree
    assert _native_plan(rpc, rid)["plan"][-1]["status"] == "in_progress"
    hook = rpc("session_hook_check", session_id="sess-final", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert "整轮集成验收已通过" in hook["stop_reason"]

    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert result["advanced_steps"] == [final["id"]]
    assert all(item["status"] == "completed" for item in _native_plan(rpc, rid)["plan"])
    assert {s["state"] for s in WorkflowService(db)._steps(rid)} == {"done"}


@pytest.mark.parametrize("finish", ["completed", "archived"])
def test_terminal_native_control_failure_requires_explicit_disposition(env, tmp_path, finish):
    project, db, rpc = env
    rid, _, _ = _two_step_run(env, tmp_path, "sess-native-failure")
    req = _request_final(rpc, rid)
    _turn(rpc, tmp_path, rid, req["step"]["id"], req["message_id"], scope="integrated",
          commands=_final_commands(project, "native-failure"), tag="native-failure")
    if finish == "archived":
        assert _complete(rpc, db, req["step"]["id"])["state"] == "done"

    worker = db.get_worker_by_name(rid, "coder_1")
    control = db.request_worker_control(worker["id"], "stopped")
    assert "待处理的控制请求" in _native_plan(rpc, rid)["explanation"]
    item = next(a for a in rpc("board_status", run_id=rid)["native_actions"]["next_actions"]
                if a["source_id"] == control["id"])
    claim = rpc("native_action_update", action="claim", **{key: item[key] for key in
                ("run_id", "source_type", "source_id", "recipient", "action_type", "source_digest")})
    begun = rpc("native_action_update", action="begin", action_id=claim["action_id"],
                expected_revision=claim["revision"], claim_token=claim["claim_token"])
    failed = rpc("native_action_record_call", run_id=rid, action_id=begun["action_id"],
                 expected_revision=begun["revision"], claim_token=begun["claim_token"],
                 outcome="failed", raw_response={"fixture": "host stop failed"})
    rpc("worker_control_ack", request_id=control["id"], outcome="failed", result="Host stop failed")

    snapshot = rpc("board_status", run_id=rid, compact=True)
    progress = snapshot["progress_status"]
    assert progress["classification"] == "user_decision"
    assert "native_failure" in snapshot["native_plan"]["explanation"]
    assert snapshot["native_plan"]["plan"][-1]["status"] != "completed"
    assert any(b["kind"] == "native_failure" and b["action_id"] == failed["action_id"]
               for b in progress["blockers"])
    assert failed["action_id"] in {a["action_id"] for a in snapshot["resume_context"]["unresolved"]["native_actions"]}
    for tool, extra in (("workflow_closeout_run", {}), ("run_update", {"status": "completed"})):
        with pytest.raises(WorkflowConflictError, match=failed["action_id"]) as info:
            rpc(tool, run_id=rid, **extra)
        assert _map_exception_to_response(info.value).status_code == 409
    assert db.get_run(rid)["status"] == "active"
    if finish == "archived":
        hook = rpc("session_hook_check", session_id="sess-native-failure", event_name="Stop",
                   cwd=str(project), mark_stop_blocked=False)
        assert not hook["awaiting_closeout"]
        assert not hook["should_block_stop"]
        assert failed["action_id"] in hook["resume_context"]
        archived = rpc("run_update", run_id=rid, status="archived", reason="Leave the failure for review")
        assert failed["action_id"] in {a["action_id"] for a in archived["residuals"]["native_actions"]}
        return

    assert WorkflowService(db).get_step(req["step"]["id"])["state"] == "integrated_review"
    resolve = {"run_id": rid, "action_id": failed["action_id"], "action": "ack_failure"}
    with pytest.raises(ValueError, match="reason"):
        rpc("native_action_update", **resolve, expected_revision=failed["revision"], reason=" ")
    with pytest.raises(NativeActionConflictError, match="revision"):
        rpc("native_action_update", **resolve, expected_revision=failed["revision"] - 1, reason="Reviewed")
    resolved = rpc("tool_advanced", tool="native_action_update",
                   arguments={**resolve, "expected_revision": failed["revision"],
                              "reason": "Checked host; original agent has already ended"})
    assert resolved["status"] == resolved["outcome"] == "failed"
    assert resolved["evidence_digest"] == failed["evidence_digest"]
    assert resolved["history"][:-1] == failed["history"]
    assert resolved["history"][-1]["operation"] == "ack_failure"
    assert resolved["history"][-1]["reason"] == "Checked host; original agent has already ended"
    assert db.get_worker_by_name(rid, "coder_1")["status"] == worker["status"]
    with pytest.raises(NativeActionConflictError, match="not an unresolved definitive failure"):
        rpc("native_action_update", **resolve, expected_revision=resolved["revision"], reason="Already handled")
    after = rpc("board_status", run_id=rid, compact=True)
    assert not any(b["kind"] == "native_failure" for b in after["progress_status"]["blockers"])
    assert not after["resume_context"]["unresolved"]["native_actions"]
    closed = rpc("workflow_closeout_run", run_id=rid)
    assert closed["run"]["status"] == "completed"
    assert closed["residuals"]["native_actions"] == []


def test_steps_may_skip_complete_before_the_final_review(env, tmp_path):
    project, db, rpc = env
    rid, (s1, s2), _ = _two_step_run(env, tmp_path, "sess-skip", complete=False)
    workspace = db.get_workspace(s1["workspace_id"])
    with pytest.raises(WorkflowConflictError, match="until closeout"):
        rpc("workspace_cleanup", workspace_id=workspace["id"])
    assert Path(workspace["path"]).is_dir()
    assert db.get_workspace(workspace["id"])["status"] == "merged"
    for step in (s1, s2):
        assert WorkflowService(db).get_step(step["id"])["state"] == "integrated_review"
    hook = rpc("session_hook_check", session_id="sess-skip", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert "request_final_verify" in hook["stop_reason"]
    req = _request_final(rpc, rid, "verifier_2")
    _turn(rpc, tmp_path, rid, req["step"]["id"], req["message_id"], scope="integrated",
          commands=_final_commands(project, "skip"), tag="skip")
    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert result["advanced_steps"][-1] == req["step"]["id"]
    assert sorted(result["advanced_steps"][:2]) == sorted([s1["id"], s2["id"]])
    assert workspace["id"] in result["cleaned_workspaces"]
    assert not Path(workspace["path"]).exists()


def test_final_review_waits_for_every_step(env, tmp_path):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Early", project_root=str(project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    _deliver_and_merge(rpc, tmp_path, rid, key="s1", owner="coder_1", verifier="verifier_1", criterion="AC-1",
                       filename="app.py", content="VALUE = 2\n")
    prep = rpc("workflow_prepare_dispatch", run_id=rid, create_workspace=True, copy_env=False, owner="coder_2",
               task_name="coder_2", verifier="verifier_2", verifier_task_name="verifier_2", step_key="s2",
               criteria=["AC-2"], instruction="Implement AC-2")
    _record_native(rpc, rid, prep)
    with pytest.raises(WorkflowConflictError, match=r"not ready: s2"):
        _request_final(rpc, rid)
    assert all(s["kind"] != "integration" for s in WorkflowService(db)._steps(rid))


def test_final_review_waits_for_reopened_step_to_pass_again(env, tmp_path):
    project, db, rpc = env
    rid, (s1, _), _ = _two_step_run(env, tmp_path, "sess-reopened")
    reopened = WorkflowService(db).get_step(s1["id"])
    rpc("workflow_step_advance", step_id=s1["id"], action="reverify", expected_revision=reopened["revision"])

    with pytest.raises(WorkflowConflictError, match=r"Step s1.*No current integrated independent PASS"):
        _request_final(rpc, rid)
    hook = rpc("session_hook_check", session_id="sess-reopened", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert hook["should_block_stop"] is True and hook["final_integration_pending"] is False
    assert "所有步骤已各自验收通过" not in hook["stop_reason"]
    assert all(s["kind"] != "integration" for s in WorkflowService(db)._steps(rid))

    _verify_step(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
                 criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="reopened")
    assert _request_final(rpc, rid)["step"]["kind"] == "integration"


def test_stale_final_pass_needs_only_a_fresh_final_review(env, tmp_path):
    project, db, rpc = env
    rid, (s1, s2), _ = _two_step_run(env, tmp_path, "sess-stale-final")
    req = _request_final(rpc, rid)
    final_id = req["step"]["id"]
    _turn(rpc, tmp_path, rid, final_id, req["message_id"], scope="integrated",
          commands=_final_commands(project, "f1"), tag="f1")
    (project / "other.txt").write_text("edited after the final review\n", encoding="utf-8")
    with pytest.raises(StaleVerificationEvidence) as info:
        rpc("workflow_closeout_run", run_id=rid)
    message = str(info.value)
    assert f"{FINAL_INTEGRATION_KEY} ({final_id}" in message and "changed: other.txt" in message
    assert "request_final_verify" in message and 'action="reverify"' not in message
    assert s1["id"] not in message and s2["id"] not in message
    hook = rpc("session_hook_check", session_id="sess-stale-final", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert [e["step_key"] for e in hook["stale_evidence"]] == [FINAL_INTEGRATION_KEY]
    assert "整轮集成 PASS" in hook["stop_reason"] and "request_final_verify" in hook["stop_reason"]
    # Re-requesting keeps the same step; a fresh PASS closes the run.
    again = _request_final(rpc, rid)
    assert again["step"]["id"] == final_id
    _turn(rpc, tmp_path, rid, final_id, again["message_id"], scope="integrated",
          commands=_final_commands(project, "f2"), tag="f2")
    assert rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"


def test_stop_requests_fresh_final_review_when_membership_changes(env, tmp_path):
    project, db, rpc = env
    rid, (s1, _), _ = _two_step_run(env, tmp_path, "sess-membership")
    req = _request_final(rpc, rid)
    final_id = req["step"]["id"]
    _turn(rpc, tmp_path, rid, final_id, req["message_id"], scope="integrated",
          commands=_final_commands(project, "initial"), tag="initial")
    assert _complete(rpc, db, final_id)["state"] == "done"
    original = WorkflowService(db).get_step(s1["id"])
    rpc("workflow_step_advance", step_id=s1["id"], action="observe", expected_revision=original["revision"],
        observation={"agent_id": original["owner_agent_id"], "state": "idle", "observed_at": time.time(),
                     "evidence": "test original author idle"})
    prep = rpc("workflow_prepare_dispatch", run_id=rid, owner=s1["owner"], verifier=s1["verifier"],
               step_key="audit", dependencies=[s1["id"]], criteria=s1["criteria"],
               instruction="Audit the first delivery without changing files")
    _record_native(rpc, rid, prep)
    sid = prep["step"]["id"]
    for phase in ("accept", "submit"):
        rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=prep["message_id"], phase=phase)
    _verify_step(rpc, tmp_path, rid, sid, scope="candidate", cwd=project, verifier=s1["verifier"],
                 criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="audit")
    current = WorkflowService(db).get_step(sid)
    rpc("workflow_step_advance", step_id=sid, action="begin_integrated_review", expected_revision=current["revision"])
    assert _complete(rpc, db, sid)["state"] == "done"
    with pytest.raises(WorkflowConflictError, match="steps changed"):
        rpc("workflow_closeout_run", run_id=rid)
    hook = rpc("session_hook_check", session_id="sess-membership", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert hook["final_integration_pending"] is True and hook["awaiting_closeout"] is False
    assert "request_final_verify" in hook["stop_reason"]
    assert _request_final(rpc, rid)["step"]["id"] == final_id


def test_final_fail_keeps_the_run_open_for_same_author_rework(env, tmp_path):
    project, db, rpc = env
    rid, (s1, _), _ = _two_step_run(env, tmp_path, "sess-fail")
    req = _request_final(rpc, rid)
    final_id = req["step"]["id"]
    commands = [_check("AC-1", "app.py", "VALUE = 3", project, "ff"), _final_commands(project, "ff")[1]]
    out = _turn(rpc, tmp_path, rid, final_id, req["message_id"], scope="integrated",
                commands=commands, verdict="FAIL", tag="ff")
    assert out["step"]["state"] == "integrated_review" and out["step"]["attempt"] == 0
    assert "整轮验收未通过" in _native_plan(rpc, rid)["explanation"]
    with pytest.raises(WorkflowConflictError, match="not PASS"):
        rpc("workflow_closeout_run", run_id=rid)
    assert db.get_run(rid)["status"] == "active"

    sid = s1["id"]
    reopened = WorkflowService(db).get_step(sid)
    rpc("workflow_step_advance", step_id=sid, action="reverify", expected_revision=reopened["revision"])
    review = rpc("workflow_prepare_dispatch", run_id=rid, step_id=sid, dispatch_action="request_verify",
                 task_name="verifier_1", instruction="Verify AC-1 on the merged tree")
    _record_native(rpc, rid, review)
    failed = _turn(rpc, tmp_path, rid, sid, review["message_id"], scope="integrated",
                   commands=commands[:1], verdict="FAIL", tag="ff-member")
    assert failed["step"]["state"] == "rework"
    repair_plan = _native_plan(rpc, rid)
    assert "返工" in repair_plan["explanation"]
    assert repair_plan["plan"][1]["status"] == "in_progress"
    assert repair_plan["plan"][-1]["status"] == "pending"
    rework = rpc("workflow_prepare_dispatch", run_id=rid, step_id=sid, dispatch_action="start_rework",
                 instruction="Fix AC-1", observation={"state": "idle", "evidence": "test native idle observation"})
    _record_native(rpc, rid, rework)
    rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=rework["message_id"], phase="accept")
    workspace = db.get_workspace(s1["workspace_id"])
    cwd = Path(workspace["path"])
    (cwd / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=rework["message_id"], phase="submit",
        summary="Fixed AC-1 in the original workspace")
    _verify_step(rpc, tmp_path, rid, sid, scope="candidate", cwd=cwd, verifier="verifier_1",
                 criterion="AC-1", filename="app.py", expected="VALUE = 3", tag="ff-rework")
    assert rpc("workspace_merge", workspace_id=workspace["id"])["merged"] is True
    assert _complete(rpc, db, sid)["state"] == "done"

    again = _request_final(rpc, rid)
    assert again["step"]["id"] == final_id
    _turn(rpc, tmp_path, rid, final_id, again["message_id"], scope="integrated", commands=commands, tag="ff-fixed")
    assert rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"


def test_final_step_is_managed_only_by_request_final_verify(env, tmp_path):
    project, db, rpc = env
    rid, (s1, _), _ = _two_step_run(env, tmp_path, "sess-managed")
    final = _request_final(rpc, rid)["step"]
    for action in ("dispatch", "submit", "begin_integrated_review", "start_rework"):
        with pytest.raises(WorkflowConflictError, match="final integration step only supports"):
            rpc("workflow_step_advance", step_id=final["id"], action=action,
                expected_revision=WorkflowService(db).get_step(final["id"])["revision"])
    with pytest.raises(WorkflowConflictError, match="managed by request_final_verify"):
        WorkflowService(db).step_save(rid, FINAL_INTEGRATION_KEY, "coder_1", "verifier_1", step_id=final["id"],
                                      expected_revision=WorkflowService(db).get_step(final["id"])["revision"])
    with pytest.raises(ValueError, match="cannot depend on final integration"):
        WorkflowService(db).step_save(rid, "after-final", s1["owner"], s1["verifier"],
                                      dependencies=[final["id"]], criteria=s1["criteria"])
    rid2 = rpc("run_create", mode="boost", title="Reserved", project_root=str(project))["id"]
    rpc("task_packet_save", run_id=rid2, title="P", goal="G", file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"])
    with pytest.raises(ValueError, match="reserved"):
        rpc("workflow_prepare_dispatch", run_id=rid2, owner="coder_1", task_name="coder_1", verifier="verifier_1",
            verifier_task_name="verifier_1", step_key=FINAL_INTEGRATION_KEY, criteria=["AC-1"], instruction="x")


def test_explicit_step_integrated_review_is_scoped_to_owned_paths(env, tmp_path):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Scoped", project_root=str(project), session_id="sess-scoped")["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, _ = _deliver_and_merge(rpc, tmp_path, rid, key="s1", owner="coder_1", verifier="verifier_1",
                               criterion="AC-1", filename="app.py", content="VALUE = 2\n")
    record = _verify_step(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
                          criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="s1-int")
    assert record["artifact"]["descriptor"]["paths"] == ["app.py"]
    _deliver_and_merge(rpc, tmp_path, rid, key="s2", owner="coder_2", verifier="verifier_2", criterion="AC-2",
                       filename="lib.py", content="LIB = 2\n")
    # The other step's merge leaves s1's own integrated PASS current; it completes normally.
    assert WorkflowService(db).stale_completion_evidence(rid) == []
    assert _complete(rpc, db, s1["id"])["state"] == "done"


def test_single_workspace_less_step_needs_no_final_review(env, tmp_path):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Solo", project_root=str(project), session_id="sess-solo")["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G", file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"])
    prep = rpc("workflow_prepare_dispatch", run_id=rid, owner="coder_1", task_name="coder_1",
               verifier="verifier_1", verifier_task_name="verifier_1", step_key="s1", criteria=["AC-1"],
               instruction="Implement AC-1")
    _record_native(rpc, rid, prep)
    sid = prep["step"]["id"]
    rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=prep["message_id"], phase="accept")
    (project / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=prep["message_id"], phase="submit",
        summary="Updated app.py")
    _verify_step(rpc, tmp_path, rid, sid, scope="candidate", cwd=project, verifier="verifier_1", criterion="AC-1",
                 filename="app.py", expected="VALUE = 2", tag="solo")
    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert all(s["kind"] != "integration" for s in WorkflowService(db)._steps(rid))


def test_per_step_runs_keep_whole_tree_integrated_gates(env, tmp_path):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="Legacy", project_root=str(project), metadata={"integration_gate": "per_step"})["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, merge1 = _deliver_and_merge(rpc, tmp_path, rid, key="s1", owner="coder_1", verifier="verifier_1",
                                    criterion="AC-1", filename="app.py", content="VALUE = 2\n")
    assert "next" not in merge1
    assert not WorkflowService(db).get_step(s1["id"])["checkpoint"].get("integrated_reuse")
    with pytest.raises(WorkflowConflictError, match="No current integrated"):
        _complete(rpc, db, s1["id"])
    record = _verify_step(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
                          criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="legacy-int")
    assert record["artifact"]["descriptor"]["paths"] is None
    with pytest.raises(WorkflowConflictError, match="per-step integrated gates"):
        _request_final(rpc, rid)


# --------------------------------------------------------------------------- item 3: hook + session_bind


def test_stop_hook_names_a_stale_step_still_in_integrated_review(env, tmp_path):
    project, db, rpc = env
    rid = rpc("run_create", mode="boost", title="IR", project_root=str(project), session_id="sess-ir",
              metadata={"integration_gate": "per_step"})["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"], "coder_2": ["lib.py"]}, acceptance_criteria=["AC-1", "AC-2"])
    s1, _ = _deliver_and_merge(rpc, tmp_path, rid, key="s1", owner="coder_1", verifier="verifier_1",
                               criterion="AC-1", filename="app.py", content="VALUE = 2\n")
    _verify_step(rpc, tmp_path, rid, s1["id"], scope="integrated", cwd=project, verifier="verifier_1",
                 criterion="AC-1", filename="app.py", expected="VALUE = 2", tag="ir1")
    s2, _ = _deliver_and_merge(rpc, tmp_path, rid, key="s2", owner="coder_2", verifier="verifier_2",
                               criterion="AC-2", filename="lib.py", content="LIB = 2\n")
    _verify_step(rpc, tmp_path, rid, s2["id"], scope="integrated", cwd=project, verifier="verifier_2",
                 criterion="AC-2", filename="lib.py", expected="LIB = 2", tag="ir2")
    # Neither step is completed: before 1.0.5 the hook said "集成验收已通过，等待 complete" for the stale s1.
    hook = rpc("session_hook_check", session_id="sess-ir", event_name="Stop", cwd=str(project),
               mark_stop_blocked=False)
    assert [e["step_key"] for e in hook["stale_evidence"]] == ["s1"]
    assert hook["should_block_stop"] is True
    assert hook["stop_reason"].startswith(f"Run {rid} ")
    assert "reverify -> s1" in hook["stop_reason"] and "仍在集成验收" in hook["stop_reason"]
    assert f'step_id="{s1["id"]}"' in hook["stop_reason"]
    assert "stale_evidence=s1" in hook["resume_context"]


def test_session_bind_accepts_allow_parallel_alias(env):
    project, db, rpc = env
    rpc("run_create", mode="swarm", title="A", project_root=str(project), session_id="sess-bind")
    b = rpc("run_create", mode="swarm", title="B", project_root=str(project))["id"]
    with pytest.raises(WorkflowConflictError):
        rpc("session_bind", session_id="sess-bind", run_id=b, project_root=str(project))
    with pytest.raises(ValueError, match="conflicts"):
        rpc("session_bind", session_id="sess-bind", run_id=b, project_root=str(project), allow_parallel=True,
            on_active_session_run="reject")
    with pytest.raises(ValueError, match="boolean"):
        rpc("session_bind", session_id="sess-bind", run_id=b, project_root=str(project), allow_parallel="yes")
    bound = rpc("session_bind", session_id="sess-bind", run_id=b, project_root=str(project), allow_parallel=True)
    assert bound["bound"] is True and bound["other_active_session_runs"]
