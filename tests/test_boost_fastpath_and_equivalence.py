"""Batch 0 (P1-1/P1-2) + Phase 1 ($boost) fastpath, single-workspace equivalence, Red-to-Green, challenge & bake-off gates."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator.artifacts import capture_content, digest
from orchestrator.board import BoardService
from orchestrator.challenge_runner import (
    EVIDENCE_LEVEL as CHALLENGE_EVIDENCE_LEVEL,
    SCHEMA_VERSION as CHALLENGE_SCHEMA_VERSION,
)
from orchestrator.config import Settings
from orchestrator.daemon import _map_exception_to_response, create_app
from orchestrator.db import Database
from orchestrator.rpc_handlers import EventBus, RpcDispatcher
from orchestrator.verify_runner import collect, extract_repro_baseline
from orchestrator.workflow import (
    FINAL_INTEGRATION_KEY,
    FINAL_INTEGRATION_PREFIX,
    SINGLE_WORKSPACE_EQUIVALENCE_BASIS,
    StaleVerificationEvidence,
    WorkflowConflictError,
    WorkflowService,
    final_integration_required,
    is_stale_evidence,
)
from orchestrator.workspace_mgr import (
    WORKSPACES_DIRNAME,
    WorkspaceConflictError,
    WorkspaceManager,
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", "main")
    _git(repo_dir, "config", "user.name", "Boost QA")
    _git(repo_dir, "config", "user.email", "boost-qa@example.com")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "README.md").write_text("# Boost Demo\n", encoding="utf-8")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def _init_snapshot_project(proj_dir: Path) -> Path:
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (proj_dir / "README.md").write_text("# Snapshot Demo\n", encoding="utf-8")
    return proj_dir


def _env_profile() -> str:
    return "windows_minimal_py" if os.name == "nt" else "posix_minimal_py"


def _make_runtime(tmp_path: Path, tag: str = "rt"):
    settings = Settings(data_dir=tmp_path / f"data-{tag}", port_range=(29400, 29480))
    db = Database(settings=settings)
    board = BoardService(db, settings)
    mgr = WorkspaceManager(db, settings)
    dispatcher = RpcDispatcher(db, board, mgr, EventBus())

    def rpc(tool: str, /, **kwargs: Any) -> dict[str, Any]:
        validated = dispatcher.validate_arguments(tool, kwargs)
        return dispatcher.dispatch(tool, validated)

    return settings, db, board, mgr, dispatcher, rpc


def _extract_run_id(result: dict[str, Any]) -> str:
    if isinstance(result.get("run_id"), str) and result["run_id"]:
        return result["run_id"]
    if isinstance(result.get("run"), dict) and result["run"].get("id"):
        return str(result["run"]["id"])
    return str(result["step"]["run_id"])


def _confirm_native_action(rpc, run_id: str, action_holder: dict[str, Any], agent_path: str | None = None) -> dict[str, Any]:
    ticket = action_holder.get("dispatch_ticket") if isinstance(action_holder.get("dispatch_ticket"), dict) else action_holder
    if "action_id" not in ticket and isinstance(action_holder.get("native_action"), dict):
        ticket = action_holder["native_action"]
    target_path = agent_path or ticket.get("target_agent_path") or "/root/worker"
    raw = (
        {"agent_id": target_path, "agent_path": target_path, "task_name": target_path}
        if ticket.get("action_type") == "spawn_agent"
        else {"status": "queued"}
    )
    return rpc(
        "native_action_record_call",
        run_id=run_id,
        action_id=ticket["action_id"],
        claim_token=ticket["claim_token"],
        expected_revision=ticket["expected_revision"],
        outcome="confirmed",
        raw_response=raw,
    )


def _confirm_any_spawn(rpc, db: Database, dispatcher: RpcDispatcher, run_id: str, prep: dict[str, Any]) -> None:
    """Confirm single or grouped spawn actions returned by boost_begin (including bake-off)."""
    if isinstance(prep.get("action_id"), str):
        _confirm_native_action(rpc, run_id, prep)
        return
    if isinstance(prep.get("dispatch_ticket"), dict) and isinstance(prep["dispatch_ticket"].get("action_id"), str):
        _confirm_native_action(rpc, run_id, prep["dispatch_ticket"])
        return
    if isinstance(prep.get("group_id"), str) and isinstance(prep.get("members"), list):
        rpc(
            "native_action_record_call",
            run_id=run_id,
            group_id=prep["group_id"],
            members=[
                {
                    "action_id": m["action_id"],
                    "claim_token": m["claim_token"],
                    "expected_revision": m.get("expected_revision", m.get("revision")),
                }
                for m in prep["members"]
            ],
            outcome="confirmed",
            raw_response={"spawned": len(prep["members"])},
        )
        return
    spawn_items = prep.get("spawn_plan") or prep.get("variants") or prep.get("dispatches") or []
    if isinstance(spawn_items, list) and spawn_items:
        if isinstance(prep.get("group_id"), str) and all(isinstance(x, dict) and "action_id" in x for x in spawn_items):
            rpc(
                "native_action_record_call",
                run_id=run_id,
                group_id=prep["group_id"],
                members=[
                    {
                        "action_id": m["action_id"],
                        "claim_token": m["claim_token"],
                        "expected_revision": m.get("expected_revision", m.get("revision")),
                    }
                    for m in spawn_items
                ],
                outcome="confirmed",
                raw_response={"spawned": len(spawn_items)},
            )
            return
        for item in spawn_items:
            if isinstance(item, dict) and ("action_id" in item or "dispatch_ticket" in item):
                _confirm_native_action(rpc, run_id, item)
        return
    # Fallback: settle any invoking spawn_agent actions in native_actions store
    with db.read_connection() as conn:
        rows = conn.execute(
            "SELECT action_id, claim_token, revision, target_agent_path, action_type "
            "FROM native_actions WHERE run_id=? AND status='invoking' ORDER BY created_at",
            (run_id,),
        ).fetchall()
    for row in rows:
        _confirm_native_action(
            rpc,
            run_id,
            {
                "action_id": row["action_id"],
                "claim_token": row["claim_token"],
                "expected_revision": row["revision"],
                "target_agent_path": row["target_agent_path"],
                "action_type": row["action_type"],
            },
        )


def _py_assert_cmd(
    cmd_id: str,
    cwd: Path,
    criteria: list[str],
    expr: str,
    *,
    expectation: str | None = None,
) -> dict[str, Any]:
    cmd: dict[str, Any] = {
        "id": cmd_id,
        "cwd": str(cwd),
        "timeout_sec": 15,
        "criteria": list(criteria),
        "argv": [sys.executable, "-c", expr],
    }
    if expectation is not None:
        cmd["expectation"] = expectation
    return cmd


def _write_challenge_report(
    out_dir: Path,
    *,
    target_dir: Path,
    findings: list[dict[str, Any]],
    artifact_id: str | None = None,
    run_id: str | None = None,
    step_id: str | None = None,
    packet_version: int = 1,
    attempt: int = 0,
    contract_revision: int = 0,
    override_post_digest: str | None = None,
    filename: str = "challenge_report.json",
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_digest = override_post_digest or digest(capture_content(target_dir.resolve()))
    bindings: dict[str, Any] = {
        "packet_version": packet_version,
        "attempt": attempt,
        "contract_revision": contract_revision,
    }
    if artifact_id is not None:
        bindings["artifact_id"] = artifact_id
    if run_id is not None:
        bindings["run_id"] = run_id
    if step_id is not None:
        bindings["step_id"] = step_id

    has_blocking = any(f.get("severity") in {"critical", "high"} for f in findings)
    report = {
        "schema_version": CHALLENGE_SCHEMA_VERSION,
        "evidence_level": CHALLENGE_EVIDENCE_LEVEL,
        "status": "completed",
        "valid": True,
        "source_tree_mutated": False,
        "verdict": "FAIL" if has_blocking else "PASS",
        "summary": f"Challenge scan completed with {len(findings)} finding(s).",
        "target_dir": str(target_dir.resolve()),
        "pre_scan_digest": snap_digest,
        "post_scan_digest": snap_digest,
        "bindings": bindings,
        "counts": {
            "slices_total": 2,
            "slices_succeeded": 2,
            "findings_total": len(findings),
        },
        "findings": findings,
    }
    report_path = (out_dir / filename).resolve()
    raw = (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    report_path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    Path(f"{report_path}.sha256").write_text(sha, encoding="ascii")
    return report_path


# ===========================================================================
# 1. boost_begin Solo & Native Single-Workspace + Retry Idempotency
# ===========================================================================


def test_boost_begin_solo_fastpath_and_retry_idempotency(tmp_path: Path):
    project = _init_snapshot_project(tmp_path / "solo_proj")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "solo")
    try:
        begin_args = {
            "dispatch_action": "boost_begin",
            "project_root": str(project),
            "session_id": "sess-boost-solo-1",
            "message_key": "boost-solo-init-1",
            "step_key": "fix-app",
            "title": "Fix VALUE constant",
            "goal": "Update VALUE from 1 to 99 in app.py",
            "file_ownership": {"coordinator": ["app.py"]},
            "acceptance_criteria": ["AC-SOLO-1"],
            "execution_kind": "coordinator_local",
            "verifier": "verifier_1",
        }
        first = rpc("workflow_prepare_dispatch", **begin_args)
        run_id = _extract_run_id(first)
        run = db.get_run(run_id)
        assert run is not None and run["mode"] == "boost" and run["status"] == "active"
        assert first["packet_version"] == 1
        step = first["step"]
        assert step["state"] == "implementing"
        assert step["workspace_id"] is None
        assert step["checkpoint"]["execution_kind"] == "coordinator_local"

        # Retry with identical (session_id, message_key) -> 100% idempotent, 0 duplicate runs / steps / workspaces.
        retry = rpc("workflow_prepare_dispatch", **begin_args)
        assert _extract_run_id(retry) == run_id
        assert retry["packet_version"] == 1
        assert retry["step"]["id"] == step["id"]
        assert len(db.list_runs()) == 1
        assert db.list_workspaces(run_id=run_id) == []
        assert len(dispatcher.workflow._steps(run_id)) == 1

        # Complete Solo fastpath end-to-end: edit -> submit_local_for_verify -> independent verify -> closeout.
        (project / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
        current_step = dispatcher.workflow.get_step(step["id"])
        req_ver = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            dispatch_action="submit_local_for_verify",
            step_id=step["id"],
            expected_step_revision=current_step["revision"],
            advance_agent_id=current_step["owner_agent_id"],
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key="solo-req-verify-1",
            instruction="Verify Solo fix",
        )
        _confirm_native_action(rpc, run_id, req_ver, "/root/verifier_1")

        prep_v = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step["id"],
            message_id=req_ver["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "cmd-solo",
                    project,
                    ["AC-SOLO-1"],
                    "from pathlib import Path; assert 'VALUE = 99' in Path('app.py').read_text()",
                )
            ],
        )
        out_dir = tmp_path / "receipt-solo"
        receipt = collect(Path(prep_v["artifact"]["manifest_path"]), out_dir)
        assert receipt["status"] == "finished"

        rec_v = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step["id"],
            phase="record",
            artifact_id=prep_v["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(out_dir / "receipt.json")],
            summary="Solo fix verified",
        )
        assert rec_v["step"]["state"] == "ready_to_merge"

        closed = rpc("workflow_closeout_run", run_id=run_id)
        assert closed["run"]["status"] == "completed"
    finally:
        db.close()


def test_boost_begin_native_single_workspace_and_retry_idempotency(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "nat_repo")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "nat-idem")
    try:
        begin_args = {
            "dispatch_action": "boost_begin",
            "project_root": str(repo),
            "session_id": "sess-boost-nat-1",
            "message_key": "boost-nat-init-1",
            "step_key": "impl-fix",
            "owner": "coder_1",
            "task_name": "coder_1",
            "verifier": "verifier_1",
            "verifier_task_name": "verifier_1",
            "title": "Delegated Boost Fix",
            "goal": "Set VALUE = 7 in isolated workspace",
            "file_ownership": {"coder_1": ["app.py"]},
            "acceptance_criteria": ["AC-NAT-1"],
            "execution_kind": "native",
            "instruction": "Implement VALUE = 7",
        }
        first = rpc("workflow_prepare_dispatch", **begin_args)
        run_id = _extract_run_id(first)
        ws = first["workspace"]
        assert ws is not None and Path(ws["path"]).is_dir()
        assert first["packet_version"] == 1
        assert first["step"]["state"] == "dispatched"
        assert first["step"]["workspace_id"] == ws["id"]

        ws_root = repo / WORKSPACES_DIRNAME
        dirs_after_first = sorted(p.name for p in ws_root.iterdir() if p.is_dir())
        assert len(dirs_after_first) == 1

        # Lost-response retry with identical (session_id, message_key) -> 0 duplicate runs, 0 duplicate workspaces!
        retry = rpc("workflow_prepare_dispatch", **begin_args)
        assert _extract_run_id(retry) == run_id
        assert retry["packet_version"] == 1
        assert retry["step"]["id"] == first["step"]["id"]
        assert retry["workspace"]["id"] == ws["id"]
        assert len(db.list_runs()) == 1
        assert len(db.list_workspaces(run_id=run_id)) == 1
        assert len(dispatcher.workflow._steps(run_id)) == 1
        assert sorted(p.name for p in ws_root.iterdir() if p.is_dir()) == dirs_after_first
    finally:
        db.close()


# ===========================================================================
# 2. Clean Single-Workspace Equivalence Proof (Git & Snapshot) + complete_step=True
# ===========================================================================


def _deliver_single_boost_candidate_pass(
    rpc,
    db: Database,
    dispatcher: RpcDispatcher,
    tmp_path: Path,
    project: Path,
    *,
    tag: str,
    new_content: str = "VALUE = 42\n",
    criteria: list[str] | None = None,
    step_criteria: list[str] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any], str]:
    pkt_criteria = criteria or ["AC-EQ-1"]
    begin_kwargs: dict[str, Any] = {
        "dispatch_action": "boost_begin",
        "project_root": str(project),
        "session_id": f"sess-{tag}",
        "message_key": f"msg-begin-{tag}",
        "step_key": f"step-{tag}",
        "owner": "coder_1",
        "task_name": "coder_1",
        "verifier": "verifier_1",
        "verifier_task_name": "verifier_1",
        "title": f"Boost {tag}",
        "goal": "Deliver single-workspace fix",
        "file_ownership": {"coder_1": ["app.py"]},
        "acceptance_criteria": pkt_criteria,
        "execution_kind": "native",
        "copy_env": False,
        "instruction": "Update app.py",
    }
    if step_criteria is not None:
        begin_kwargs["criteria"] = step_criteria
    prep = rpc("workflow_prepare_dispatch", **begin_kwargs)
    run_id = _extract_run_id(prep)
    _confirm_any_spawn(rpc, db, dispatcher, run_id, prep)

    step_id = prep["step"]["id"]
    ws = prep["workspace"]
    msg_id = prep.get("message_id") or prep["dispatch_ticket"]["message_id"]

    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=msg_id, phase="accept")
    (Path(ws["path"]) / "app.py").write_text(new_content, encoding="utf-8")
    rpc(
        "workflow_author_turn",
        run_id=run_id,
        step_id=step_id,
        message_id=msg_id,
        phase="submit",
        summary="Updated app.py",
    )

    req_v = rpc(
        "workflow_prepare_dispatch",
        run_id=run_id,
        step_id=step_id,
        dispatch_action="request_verify",
        verifier="verifier_1",
        task_name="verifier_1",
        verifier_task_name="verifier_1",
        message_key=f"msg-ver-{tag}",
        instruction="Verify candidate",
    )
    _confirm_native_action(rpc, run_id, req_v, "/root/verifier_1")

    eff_criteria = step_criteria or pkt_criteria
    expected_line = new_content.strip()
    prep_v = rpc(
        "workflow_verifier_turn",
        run_id=run_id,
        step_id=step_id,
        message_id=req_v["message_id"],
        phase="prepare",
        scope="candidate",
        env_profile=_env_profile(),
        verification_commands=[
            _py_assert_cmd(
                f"cmd-{tag}",
                Path(ws["path"]),
                eff_criteria,
                f"from pathlib import Path; assert {expected_line!r} in Path('app.py').read_text()",
            )
        ],
    )
    out_dir = tmp_path / f"rcpt-{tag}"
    receipt = collect(Path(prep_v["artifact"]["manifest_path"]), out_dir)
    assert receipt["status"] == "finished", receipt

    rec_v = rpc(
        "workflow_verifier_turn",
        run_id=run_id,
        step_id=step_id,
        phase="record",
        artifact_id=prep_v["artifact"]["id"],
        verdict="PASS",
        receipt_files=[str(out_dir / "receipt.json")],
        summary="Candidate passed",
    )
    assert rec_v["step"]["state"] == "ready_to_merge"
    return run_id, rec_v["step"], ws, prep_v["artifact"]["id"]


@pytest.mark.parametrize("use_git", [True, False], ids=["git_clone", "snapshot"])
def test_clean_single_workspace_equivalence_skips_final_verify(tmp_path: Path, use_git: bool):
    tag = "git-clean" if use_git else "snap-clean"
    project = _init_git_repo(tmp_path / tag) if use_git else _init_snapshot_project(tmp_path / tag)
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, tag)
    try:
        run_id, step, ws, _ = _deliver_single_boost_candidate_pass(
            rpc, db, dispatcher, tmp_path, project, tag=tag, new_content="VALUE = 2026\n"
        )

        merge_res = rpc("workspace_merge", workspace_id=ws["id"], complete_step=True)
        assert merge_res["merged"] is True
        assert "VALUE = 2026" in (project / "app.py").read_text(encoding="utf-8")

        eq = merge_res["merge_equivalence"]
        assert eq["single_workspace_equivalence_proof"] is True
        assert eq["criteria_full_coverage"] is True
        if use_git:
            assert eq["head_matches_base_commit"] is True
            assert eq["clean_main_repo_before_merge"] is True
            assert eq["tree_sha_matches_candidate"] is True
        else:
            assert eq["zero_external_drift_before_merge"] is True
            assert eq["target_matches_candidate_digest"] is True

        stored_step = dispatcher.workflow.get_step(step["id"])
        assert stored_step["state"] == "done"
        assert stored_step["checkpoint"]["merge_equivalence"]["single_workspace_equivalence_proof"] is True
        assert final_integration_required(db.get_run(run_id), dispatcher.workflow._steps(run_id)) is False

        # Closeout succeeds directly WITHOUT request_final_verify!
        closed = rpc("workflow_closeout_run", run_id=run_id)
        assert closed["run"]["status"] == "completed"
        steps_after = dispatcher.workflow._steps(run_id)
        assert not any(s["step_key"] == FINAL_INTEGRATION_KEY for s in steps_after)
        assert not Path(ws["path"]).exists()
    finally:
        db.close()


# ===========================================================================
# 3. Mandatory Negatives ①: Main repo advanced HEAD / Dirty main repo (P1-2) / Snapshot external drift
# ===========================================================================


def test_negative_1a_git_main_repo_new_commit_forbids_equivalence_and_requires_final_verify(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "git_head_drift")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "git-drift")
    try:
        run_id, step, ws, _ = _deliver_single_boost_candidate_pass(
            rpc, db, dispatcher, tmp_path, repo, tag="git-drift", new_content="VALUE = 77\n"
        )

        # Advance main repo HEAD after workspace was branched from base_commit (non-conflicting file).
        (repo / "README.md").write_text("# Main repo advanced externally\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "external main repo commit")

        merge_res = rpc("workspace_merge", workspace_id=ws["id"], complete_step=True)
        assert merge_res["merged"] is True
        eq = merge_res["merge_equivalence"]
        assert eq["head_matches_base_commit"] is False
        assert eq["single_workspace_equivalence_proof"] is False
        assert final_integration_required(db.get_run(run_id), dispatcher.workflow._steps(run_id)) is True

        # Direct closeout MUST be blocked with HTTP 409 demanding request_final_verify!
        with pytest.raises(WorkflowConflictError, match=FINAL_INTEGRATION_PREFIX) as exc_info:
            rpc("workflow_closeout_run", run_id=run_id)
        assert "request_final_verify" in str(exc_info.value)
        assert _map_exception_to_response(exc_info.value).status_code == 409

        # Performing request_final_verify over the whole merged tree unblocks closeout cleanly.
        req_final = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            dispatch_action="request_final_verify",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            message_key="msg-final-git-drift",
            instruction="Verify merged tree after external commit",
        )
        _confirm_native_action(rpc, run_id, req_final, "/root/verifier_1")
        final_step_id = req_final["step"]["id"]

        prep_f = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=final_step_id,
            message_id=req_final["message_id"],
            phase="prepare",
            scope="integrated",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "cmd-final-drift",
                    repo,
                    ["AC-EQ-1"],
                    "from pathlib import Path; assert 'VALUE = 77' in Path('app.py').read_text()",
                )
            ],
        )
        out_dir = tmp_path / "rcpt-final-drift"
        assert collect(Path(prep_f["artifact"]["manifest_path"]), out_dir)["status"] == "finished"
        rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=final_step_id,
            phase="record",
            artifact_id=prep_f["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(out_dir / "receipt.json")],
        )
        closed = rpc("workflow_closeout_run", run_id=run_id)
        assert closed["run"]["status"] == "completed"
    finally:
        db.close()


def test_negative_1b_p1_2_dirty_main_repo_preview_never_claims_clean_and_blocks_merge(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "git_dirty_main")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "dirty-main")
    try:
        run_id, step, ws, _ = _deliver_single_boost_candidate_pass(
            rpc, db, dispatcher, tmp_path, repo, tag="dirty-main", new_content="VALUE = 88\n"
        )

        # User edits an unrelated file in main repo without committing -> has_conflicts=False, dirty_main_repo=True.
        user_dirty_text = "# Uncommitted user notes — MUST NOT BE LOST\n"
        (repo / "README.md").write_text(user_dirty_text, encoding="utf-8")

        preview = rpc("workspace_merge_preview", workspace_id=ws["id"])
        review = rpc("workspace_diff", workspace_id=ws["id"], include_review=True)
        assert review["merge_preview"] == preview

        assert preview["has_conflicts"] is False
        assert preview["dirty_main_repo"] is True
        assert preview["can_merge"] is False
        assert preview["merge_blocked"] is True
        assert "Clean merge preview" not in preview.get("summary", "")
        assert all("Clean merge preview" not in m for m in preview.get("messages", []))
        assert preview.get("blockers"), "Expected structured blockers when dirty_main_repo=True"

        # Actual merge MUST reject with HTTP 409 and preserve user's uncommitted file untouched!
        with pytest.raises((WorkspaceConflictError, WorkflowConflictError)) as exc_info:
            rpc("workspace_merge", workspace_id=ws["id"], complete_step=True)
        assert _map_exception_to_response(exc_info.value).status_code == 409
        assert (repo / "README.md").read_text(encoding="utf-8") == user_dirty_text
        assert "VALUE = 1" in (repo / "app.py").read_text(encoding="utf-8")
        assert dispatcher.workflow.get_step(step["id"])["state"] == "ready_to_merge"
    finally:
        db.close()


def test_negative_1c_snapshot_external_baseline_drift_forbids_equivalence(tmp_path: Path):
    project = _init_snapshot_project(tmp_path / "snap_drift")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "snap-drift")
    try:
        run_id, step, ws, _ = _deliver_single_boost_candidate_pass(
            rpc, db, dispatcher, tmp_path, project, tag="snap-drift", new_content="VALUE = 55\n"
        )

        # External modification to non-overlapping file in non-Git main directory before merge.
        (project / "README.md").write_text("# Externally modified in snapshot root\n", encoding="utf-8")

        merge_res = rpc("workspace_merge", workspace_id=ws["id"], complete_step=True)
        assert merge_res["merged"] is True
        eq = merge_res["merge_equivalence"]
        assert eq["zero_external_drift_before_merge"] is False
        assert eq["single_workspace_equivalence_proof"] is False
        assert final_integration_required(db.get_run(run_id), dispatcher.workflow._steps(run_id)) is True

        with pytest.raises(WorkflowConflictError, match=FINAL_INTEGRATION_PREFIX) as exc_info:
            rpc("workflow_closeout_run", run_id=run_id)
        assert _map_exception_to_response(exc_info.value).status_code == 409
    finally:
        db.close()


# ===========================================================================
# 4. Mandatory Negative ②: Post-Merge Tampering Before Closeout -> StaleVerificationEvidence (HTTP 409)
# ===========================================================================


@pytest.mark.parametrize("use_git", [True, False], ids=["git_tamper", "snapshot_tamper"])
def test_negative_2_post_merge_tampering_before_closeout_raises_stale_evidence_409(tmp_path: Path, use_git: bool):
    tag = "tamper-git" if use_git else "tamper-snap"
    project = _init_git_repo(tmp_path / tag) if use_git else _init_snapshot_project(tmp_path / tag)
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, tag)
    try:
        run_id, step, ws, _ = _deliver_single_boost_candidate_pass(
            rpc, db, dispatcher, tmp_path, project, tag=tag, new_content="VALUE = 1234\n"
        )
        merge_res = rpc("workspace_merge", workspace_id=ws["id"], complete_step=True)
        assert merge_res["merge_equivalence"]["single_workspace_equivalence_proof"] is True
        assert dispatcher.workflow.get_step(step["id"])["state"] == "done"

        # Tamper with main repo file AFTER merge and BEFORE closeout (same byte length & same mtime!).
        target_file = project / "app.py"
        stat_before = target_file.stat()
        target_file.write_text("VALUE = 9999\n", encoding="utf-8")
        os.utime(target_file, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))

        with pytest.raises(StaleVerificationEvidence) as exc_info:
            rpc("workflow_closeout_run", run_id=run_id)
        assert is_stale_evidence(exc_info.value)
        assert _map_exception_to_response(exc_info.value).status_code == 409
        assert db.get_run(run_id)["status"] == "active"
    finally:
        db.close()


# ===========================================================================
# 5. Red-to-Green (fail_before_fix) & Challenge Report Negatives ③④
# ===========================================================================


def test_red_to_green_repro_baseline_rejects_exit_zero_and_forms_red_green_pair(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "r2g_repo")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "r2g")
    try:
        prep = rpc(
            "workflow_prepare_dispatch",
            dispatch_action="boost_begin",
            project_root=str(repo),
            session_id="sess-r2g",
            message_key="msg-r2g-begin",
            step_key="fix-r2g",
            owner="coder_1",
            task_name="coder_1",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            title="Red-to-Green Defect Fix",
            goal="Prove red failure before fix, then green pass after fix",
            file_ownership={"coder_1": ["app.py"]},
            acceptance_criteria=["AC-R2G"],
            execution_kind="native",
            copy_env=False,
            instruction="Fix bug in app.py",
        )
        run_id = _extract_run_id(prep)
        _confirm_any_spawn(rpc, db, dispatcher, run_id, prep)
        step_id = prep["step"]["id"]
        ws = prep["workspace"]
        ws_path = Path(ws["path"])
        msg_id = prep.get("message_id") or prep["dispatch_ticket"]["message_id"]

        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=msg_id, phase="accept")

        # Submit unfixed tree first (or capture pre-fix baseline) so verifier can run fail_before_fix check.
        # Negative ③a: A vacuous fail_before_fix command that exits 0 MUST be rejected as repro_baseline!
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=msg_id,
            phase="submit",
            summary="Pre-fix reproduction check",
        )
        req_v0 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key="msg-r2g-v0",
            instruction="Check baseline reproduction",
        )
        _confirm_native_action(rpc, run_id, req_v0, "/root/verifier_1")

        # Vacuous fail_before_fix command (exits 0 on VALUE == 1) -> MUST fail baseline extraction / recording!
        prep_vacuous = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_v0["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "repro-bug",
                    ws_path,
                    ["AC-R2G"],
                    "from pathlib import Path; assert 'VALUE = 1' in Path('app.py').read_text()",
                    expectation="fail_before_fix",
                )
            ],
        )
        vacuous_dir = tmp_path / "rcpt-vacuous"
        vacuous_rcpt = collect(Path(prep_vacuous["artifact"]["manifest_path"]), vacuous_dir)
        assert vacuous_rcpt["commands"][0]["exit_code"] == 0
        assert vacuous_rcpt["commands"][0]["expectation_met"] is False
        with pytest.raises(ValueError, match="fail_before_fix|repro"):
            extract_repro_baseline(
                vacuous_dir / "receipt.json",
                json.loads(Path(prep_vacuous["artifact"]["manifest_path"]).read_text(encoding="utf-8")),
            )

        # Real pre-fix Red baseline: asserts 'VALUE = 300' on unfixed tree -> exits non-zero (exit_code == 1)!
        prep_red = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_v0["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "repro-bug",
                    ws_path,
                    ["AC-R2G"],
                    "from pathlib import Path; assert 'VALUE = 300' in Path('app.py').read_text()",
                    expectation="fail_before_fix",
                )
            ],
        )
        red_dir = tmp_path / "rcpt-red"
        red_rcpt = collect(Path(prep_red["artifact"]["manifest_path"]), red_dir)
        assert red_rcpt["status"] == "finished"
        assert red_rcpt["commands"][0]["exit_code"] != 0
        assert red_rcpt["commands"][0]["expectation_met"] is True
        red_receipt_file = red_dir / "receipt.json"
        baseline_info = extract_repro_baseline(
            red_receipt_file,
            json.loads(Path(prep_red["artifact"]["manifest_path"]).read_text(encoding="utf-8")),
        )
        assert baseline_info["exit_code"] != 0
        assert baseline_info["command_id"] == "repro-bug"
        assert len(baseline_info["sha256"]) == 64

        # Cannot smuggle a fail_before_fix receipt as a PASS verification gate!
        with pytest.raises((ValueError, WorkflowConflictError)):
            rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=step_id,
                phase="record",
                artifact_id=prep_red["artifact"]["id"],
                verdict="PASS",
                receipt_files=[str(red_receipt_file)],
            )

        # Record FAIL (or record repro_baseline) to send author into rework for the actual fix.
        fail_kwargs: dict[str, Any] = {
            "run_id": run_id,
            "step_id": step_id,
            "phase": "record",
            "artifact_id": prep_red["artifact"]["id"],
            "verdict": "FAIL",
            "receipt_files": [str(red_receipt_file)],
            "criteria_results": [{"criterion": "AC-R2G", "status": "FAIL"}],
            "summary": "Confirmed red baseline reproduction before fix",
        }
        ver_props = dispatcher.get_tool_schema("workflow_verifier_turn")["properties"] if hasattr(dispatcher, "get_tool_schema") else {}
        if "repro_baseline_receipt" in ver_props:
            fail_kwargs["repro_baseline_receipt"] = str(red_receipt_file)
        rpc("workflow_verifier_turn", **fail_kwargs)

        step_after_red = dispatcher.workflow.get_step(step_id)
        assert step_after_red["state"] == "rework"
        assert step_after_red["checkpoint"].get("repro_baseline") is not None
        assert step_after_red["checkpoint"]["repro_baseline"]["exit_code"] != 0

        # Author applies the fix -> Green!
        rework_disp = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="start_rework",
            task_name="coder_1",
            message_key="msg-r2g-rework",
            instruction="Apply VALUE = 300 fix",
        )
        _confirm_native_action(rpc, run_id, rework_disp, "/root/coder_1")
        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=rework_disp["message_id"], phase="accept")
        (ws_path / "app.py").write_text("VALUE = 300\n", encoding="utf-8")
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=rework_disp["message_id"],
            phase="submit",
            summary="Fixed VALUE = 300",
        )

        req_v1 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key="msg-r2g-v1",
            instruction="Verify green fix",
        )
        _confirm_native_action(rpc, run_id, req_v1, "/root/verifier_1")

        prep_green = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_v1["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "repro-bug",
                    ws_path,
                    ["AC-R2G"],
                    "from pathlib import Path; assert 'VALUE = 300' in Path('app.py').read_text()",
                )
            ],
        )
        green_dir = tmp_path / "rcpt-green"
        green_rcpt = collect(Path(prep_green["artifact"]["manifest_path"]), green_dir)
        assert green_rcpt["status"] == "finished"
        assert green_rcpt["commands"][0]["exit_code"] == 0

        rec_green = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            phase="record",
            artifact_id=prep_green["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(green_dir / "receipt.json")],
            summary="Green after Red baseline",
        )
        assert rec_green["step"]["state"] == "ready_to_merge"
        stored_cp = dispatcher.workflow.get_step(step_id)["checkpoint"]
        assert stored_cp["repro_baseline"]["command_id"] == "repro-bug"
        assert stored_cp["repro_baseline"]["exit_code"] != 0
    finally:
        db.close()


def test_challenge_prepare_and_record_gates_blocking_findings_and_digest_mismatch(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "chal_repo")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "chal")
    try:
        prep = rpc(
            "workflow_prepare_dispatch",
            dispatch_action="boost_begin",
            project_root=str(repo),
            session_id="sess-chal",
            message_key="msg-chal-begin",
            step_key="chal-step",
            owner="coder_1",
            task_name="coder_1",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            title="Challenge Gate Test",
            goal="Enforce challenge_fanout_v1 findings & digest binding",
            file_ownership={"coder_1": ["app.py"]},
            acceptance_criteria=["AC-CHAL-1"],
            execution_kind="native",
            copy_env=False,
            instruction="Implement feature",
        )
        run_id = _extract_run_id(prep)
        _confirm_any_spawn(rpc, db, dispatcher, run_id, prep)
        step_id = prep["step"]["id"]
        ws_path = Path(prep["workspace"]["path"])
        msg_id = prep.get("message_id") or prep["dispatch_ticket"]["message_id"]

        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=msg_id, phase="accept")
        (ws_path / "app.py").write_text("VALUE = 500\n", encoding="utf-8")
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=msg_id,
            phase="submit",
            summary="Updated app.py",
        )

        req_v = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key="msg-chal-ver",
            instruction="Verify & challenge",
        )
        _confirm_native_action(rpc, run_id, req_v, "/root/verifier_1")

        prep_v = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_v["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "cmd-chal",
                    ws_path,
                    ["AC-CHAL-1"],
                    "from pathlib import Path; assert 'VALUE = 500' in Path('app.py').read_text()",
                )
            ],
        )
        artifact_id = prep_v["artifact"]["id"]

        # Assert prepare automatically generated challenge_manifest.json & challenge_argv_template (2 slices default).
        chal_manifest_path = Path(
            prep_v.get("challenge_manifest_path") or prep_v["artifact"]["challenge_manifest_path"]
        )
        chal_argv = prep_v.get("challenge_argv_template") or prep_v["artifact"]["challenge_argv_template"]
        assert chal_manifest_path.is_file()
        assert isinstance(chal_argv, list) and "--manifest" in chal_argv
        chal_manifest = json.loads(chal_manifest_path.read_text(encoding="utf-8"))
        assert [s["slice_id"] for s in chal_manifest["slices"]] == [
            "spec_and_edge_cases",
            "regression_and_resource_safety",
        ]

        rcpt_dir = tmp_path / "rcpt-chal"
        assert collect(Path(prep_v["artifact"]["manifest_path"]), rcpt_dir)["status"] == "finished"
        receipt_file = str(rcpt_dir / "receipt.json")

        # Negative ④a: Report source digest does not match current candidate tree / artifact_id -> HTTP 409!
        stale_report = _write_challenge_report(
            tmp_path / "chal-stale",
            target_dir=ws_path,
            artifact_id=artifact_id,
            run_id=run_id,
            step_id=step_id,
            findings=[],
            override_post_digest="0" * 64,
        )
        with pytest.raises(WorkflowConflictError) as mismatch_exc:
            rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=step_id,
                phase="record",
                artifact_id=artifact_id,
                verdict="PASS",
                receipt_files=[receipt_file],
                challenge_report_file=str(stale_report),
            )
        assert _map_exception_to_response(mismatch_exc.value).status_code == 409

        # Negative ④b: Report contains unhandled high/critical counterexample -> refuses PASS with HTTP 409!
        blocking_report = _write_challenge_report(
            tmp_path / "chal-blocking",
            target_dir=ws_path,
            artifact_id=artifact_id,
            run_id=run_id,
            step_id=step_id,
            findings=[
                {
                    "id": "chf_high_edge_01",
                    "slice_id": "spec_and_edge_cases",
                    "severity": "high",
                    "category": "boundary",
                    "file": "app.py",
                    "line": 1,
                    "criterion_id": "AC-CHAL-1",
                    "title": "Empty input crashes parser",
                    "evidence": "Passing empty payload raises ValueError",
                    "counterexample": "payload=''",
                },
                {
                    "id": "chf_med_note_02",
                    "slice_id": "regression_and_resource_safety",
                    "severity": "medium",
                    "category": "style",
                    "file": "app.py",
                    "line": 1,
                    "criterion_id": "AC-CHAL-1",
                    "title": "Constant naming note",
                    "evidence": "Advisory medium note",
                    "counterexample": None,
                },
            ],
        )
        with pytest.raises(WorkflowConflictError) as block_exc:
            rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=step_id,
                phase="record",
                artifact_id=artifact_id,
                verdict="PASS",
                receipt_files=[receipt_file],
                challenge_report_file=str(blocking_report),
            )
        assert _map_exception_to_response(block_exc.value).status_code == 409
        assert dispatcher.workflow.get_step(step_id)["state"] == "candidate_review"

        # Positive: Passing valid dismissed_finding_ids + empirical rebuttal evidence dismisses high finding & persists medium!
        rec_ok = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            phase="record",
            artifact_id=artifact_id,
            verdict="PASS",
            receipt_files=[receipt_file],
            challenge_report_file=str(blocking_report),
            dismissed_finding_ids=["chf_high_edge_01"],
            challenge_evidence="Empirically verified: app.py only exports integer constant VALUE, no parser input exists.",
            summary="Verified PASS with refuted false-positive high finding",
        )
        assert rec_ok["step"]["state"] == "ready_to_merge"
        persisted_findings = dispatcher.workflow.get_step(step_id)["checkpoint"]["findings"]
        by_id = {f["id"]: f for f in persisted_findings}
        assert by_id["chf_high_edge_01"]["source"] == CHALLENGE_EVIDENCE_LEVEL
        assert by_id["chf_high_edge_01"]["status"] == "dismissed"
        assert by_id["chf_med_note_02"]["source"] == CHALLENGE_EVIDENCE_LEVEL
        assert by_id["chf_med_note_02"]["severity"] == "medium"
    finally:
        db.close()


# ===========================================================================
# 6. Bake-Off Best-of-2 (bakeoff_variants=["coder-a", "coder-b"])
# ===========================================================================


def _prepare_verified_bakeoff_pair(tmp_path: Path, tag: str):
    repo = _init_git_repo(tmp_path / f"bakeoff_{tag}")
    settings, db, board, mgr, dispatcher, rpc = _make_runtime(tmp_path, f"bo-{tag}")
    prep = rpc(
        "workflow_prepare_dispatch",
        dispatch_action="boost_begin",
        project_root=str(repo),
        session_id=f"sess-bo-{tag}",
        message_key=f"msg-bo-{tag}",
        title="Bake-off Optimization",
        goal="Compare two competing implementations on app.py",
        file_ownership={"coder-a": ["app.py"], "coder-b": ["app.py"]},
        acceptance_criteria=["AC-BO-1"],
        execution_kind="native",
        bakeoff_variants=["coder-a", "coder-b"],
        verifier="verifier_1",
        verifier_task_name="verifier_1",
        copy_env=False,
        instruction="Implement competing candidate",
    )
    run_id = _extract_run_id(prep)
    _confirm_any_spawn(rpc, db, dispatcher, run_id, prep)

    run_meta = db.get_run(run_id)["metadata"]
    assert "boost_bakeoff" in run_meta
    steps = [s for s in dispatcher.workflow._steps(run_id) if s["owner"] in {"coder-a", "coder-b"}]
    assert {s["owner"] for s in steps} == {"coder-a", "coder-b"}
    assert dispatcher.workflow.plan_readiness(run_id)["ownership_conflicts"] == []

    by_owner: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for idx, step in enumerate(sorted(steps, key=lambda s: s["owner"])):
        owner = step["owner"]
        ws = db.get_workspace(step["workspace_id"])
        assert ws is not None and Path(ws["path"]).is_dir()
        with db.read_connection() as conn:
            msg_row = conn.execute(
                "SELECT id FROM inbox_messages WHERE run_id=? AND step_id=? AND recipient=? ORDER BY board_seq DESC LIMIT 1",
                (run_id, step["id"], owner),
            ).fetchone()
        assert msg_row is not None
        rpc("workflow_author_turn", run_id=run_id, step_id=step["id"], message_id=msg_row["id"], phase="accept")
        val = 101 if owner == "coder-a" else 202
        (Path(ws["path"]) / "app.py").write_text(f"VALUE = {val}  # {owner}\n", encoding="utf-8")
        rpc(
            "workflow_author_turn",
            run_id=run_id,
            step_id=step["id"],
            message_id=msg_row["id"],
            phase="submit",
            summary=f"Candidate from {owner}",
        )

        req_v = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step["id"],
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key=f"msg-bo-ver-{tag}-{idx}",
            instruction=f"Verify {owner}",
        )
        _confirm_native_action(rpc, run_id, req_v, "/root/verifier_1")

        prep_v = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step["id"],
            message_id=req_v["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    f"cmd-bo-{owner}",
                    Path(ws["path"]),
                    ["AC-BO-1"],
                    f"from pathlib import Path; assert 'VALUE = {val}' in Path('app.py').read_text()",
                )
            ],
        )
        out_dir = tmp_path / f"rcpt-bo-{tag}-{owner}"
        assert collect(Path(prep_v["artifact"]["manifest_path"]), out_dir)["status"] == "finished"
        rec_v = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step["id"],
            phase="record",
            artifact_id=prep_v["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(out_dir / "receipt.json")],
        )
        assert rec_v["step"]["state"] == "ready_to_merge"
        by_owner[owner] = (rec_v["step"], ws)

    return repo, db, dispatcher, rpc, run_id, by_owner


def test_bakeoff_mutex_forbids_merging_both_and_winner_archives_runner_up_for_clean_closeout(tmp_path: Path):
    # Part A: Mutex negative — merging coder-a without discarding peers MUST still forbid merging coder-b!
    _, db_m, _, rpc_m, _, by_owner_m = _prepare_verified_bakeoff_pair(tmp_path, "mutex")
    try:
        _, ws_a_m = by_owner_m["coder-a"]
        _, ws_b_m = by_owner_m["coder-b"]
        first_merge = rpc_m("workspace_merge", workspace_id=ws_a_m["id"], complete_step=True, discard_bakeoff_peers=False)
        assert first_merge["merged"] is True

        with pytest.raises((WorkflowConflictError, WorkspaceConflictError)) as mutex_exc:
            rpc_m("workspace_merge", workspace_id=ws_b_m["id"], complete_step=True)
        assert _map_exception_to_response(mutex_exc.value).status_code == 409
    finally:
        db_m.close()

    # Part B: Winner merge with discard_bakeoff_peers=True archives runner-up (source="bakeoff_runner_up"), marks superseded, and closes out!
    repo, db, dispatcher, rpc, run_id, by_owner = _prepare_verified_bakeoff_pair(tmp_path, "win")
    try:
        step_a, ws_a = by_owner["coder-a"]
        step_b, ws_b = by_owner["coder-b"]
        ws_b_path = Path(ws_b["path"])
        assert ws_b_path.is_dir()

        win_merge = rpc(
            "workspace_merge",
            workspace_id=ws_a["id"],
            complete_step=True,
            discard_bakeoff_peers=True,
        )
        assert win_merge["merged"] is True
        assert "VALUE = 101" in (repo / "app.py").read_text(encoding="utf-8")
        assert win_merge["merge_equivalence"]["single_workspace_equivalence_proof"] is True

        # Winner is done; runner-up is superseded, directory cleaned, and diff_archive preserved with source="bakeoff_runner_up"!
        assert dispatcher.workflow.get_step(step_a["id"])["state"] == "done"
        runner_up_step = dispatcher.workflow.get_step(step_b["id"])
        assert runner_up_step["state"] == "superseded"
        assert not ws_b_path.exists()

        runner_up_ws = db.get_workspace(ws_b["id"])
        diff_archive = runner_up_ws["snapshot_manifest"]["diff_archive"]
        assert diff_archive["source"] == "bakeoff_runner_up"
        assert "VALUE = 202" in diff_archive["diff"]

        # Equivalence holds with 1 effective step + 1 superseded peer -> direct closeout succeeds!
        assert final_integration_required(db.get_run(run_id), dispatcher.workflow._steps(run_id)) is False
        closed = rpc("workflow_closeout_run", run_id=run_id)
        assert closed["run"]["status"] == "completed"
    finally:
        db.close()


# ===========================================================================
# 7. Batch 0 P1-1 Parameter Validation Negatives (HTTP 400 + Zero Dirty Records)
# ===========================================================================


def test_p1_1_verifier_turn_rejects_relative_cwd_and_invalid_criteria_results_with_http_400(tmp_path: Path):
    project = _init_snapshot_project(tmp_path / "p1_1_proj")
    settings = Settings(data_dir=tmp_path / "data-p1-1", port_range=(29481, 29499))

    async def scenario() -> None:
        app = create_app(settings, start_watchdog=False, start_gc=False, manage_pid_file=False)
        async with app.router.lifespan_context(app):
            db: Database = app.state.db
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                async def post_rpc(tool: str, arguments: dict[str, Any]) -> httpx.Response:
                    return await client.post("/api/rpc", json={"tool": tool, "arguments": arguments})

                begin_res = await post_rpc(
                    "workflow_prepare_dispatch",
                    {
                        "dispatch_action": "boost_begin",
                        "project_root": str(project),
                        "session_id": "sess-p1-1",
                        "message_key": "msg-p1-1-begin",
                        "step_key": "p1-step",
                        "title": "P1-1 Validation",
                        "goal": "Reject malformed verifier inputs with 400",
                        "file_ownership": {"coordinator": ["app.py"]},
                        "acceptance_criteria": ["AC-1", "AC-2"],
                        "execution_kind": "coordinator_local",
                        "verifier": "verifier_1",
                    },
                )
                assert begin_res.status_code == 200, begin_res.text
                begin_payload = begin_res.json()["result"]
                run_id = _extract_run_id(begin_payload)
                step = begin_payload["step"]
                step_id = step["id"]

                (project / "app.py").write_text("VALUE = 11\n", encoding="utf-8")
                sub_res = await post_rpc(
                    "workflow_prepare_dispatch",
                    {
                        "run_id": run_id,
                        "dispatch_action": "submit_local_for_verify",
                        "step_id": step_id,
                        "expected_step_revision": step["revision"],
                        "advance_agent_id": step["owner_agent_id"],
                        "task_name": "verifier_1",
                        "verifier_task_name": "verifier_1",
                        "message_key": "msg-p1-1-sub",
                        "instruction": "Verify AC-1 and AC-2",
                    },
                )
                assert sub_res.status_code == 200, sub_res.text
                sub_ticket = sub_res.json()["result"]
                rec_call = await post_rpc(
                    "native_action_record_call",
                    {
                        "run_id": run_id,
                        "action_id": sub_ticket["action_id"],
                        "claim_token": sub_ticket["claim_token"],
                        "expected_revision": sub_ticket["expected_revision"],
                        "outcome": "confirmed",
                        "raw_response": {"agent_id": "/root/verifier_1", "task_name": "/root/verifier_1"},
                    },
                )
                assert rec_call.status_code == 200, rec_call.text

                # 1) Relative cwd -> HTTP 400 + explicit message + 0 workflow_artifacts rows!
                bad_cwd_res = await post_rpc(
                    "workflow_verifier_turn",
                    {
                        "run_id": run_id,
                        "step_id": step_id,
                        "message_id": sub_ticket["message_id"],
                        "phase": "prepare",
                        "scope": "candidate",
                        "env_profile": _env_profile(),
                        "verification_commands": [
                            {
                                "id": "rel-cmd",
                                "cwd": ".",
                                "timeout_sec": 10,
                                "criteria": ["AC-1", "AC-2"],
                                "argv": [sys.executable, "-c", "print('ok')"],
                            }
                        ],
                    },
                )
                assert bad_cwd_res.status_code == 400, bad_cwd_res.text
                err_detail = bad_cwd_res.json()["detail"]
                assert "cwd" in err_detail and "absolute" in err_detail.lower()
                with db.read_connection() as conn:
                    assert conn.execute(
                        "SELECT COUNT(*) FROM workflow_artifacts WHERE step_id=?", (step_id,)
                    ).fetchone()[0] == 0

                # Prepare a valid artifact + collect real receipt so we can isolate criteria_results validation.
                good_prep_res = await post_rpc(
                    "workflow_verifier_turn",
                    {
                        "run_id": run_id,
                        "step_id": step_id,
                        "message_id": sub_ticket["message_id"],
                        "phase": "prepare",
                        "scope": "candidate",
                        "env_profile": _env_profile(),
                        "verification_commands": [
                            _py_assert_cmd(
                                "good-cmd",
                                project,
                                ["AC-1", "AC-2"],
                                "from pathlib import Path; assert 'VALUE = 11' in Path('app.py').read_text()",
                            )
                        ],
                    },
                )
                assert good_prep_res.status_code == 200, good_prep_res.text
                artifact = good_prep_res.json()["result"]["artifact"]
                out_dir = tmp_path / "rcpt-p1-1"
                assert collect(Path(artifact["manifest_path"]), out_dir)["status"] == "finished"
                receipt_path = str(out_dir / "receipt.json")

                # 2) Extra field in criteria_results, 3) Missing criterion, 4) Duplicate criterion -> all HTTP 400!
                invalid_payloads = [
                    [
                        {"criterion": "AC-1", "status": "PASS", "evidence": "extra-illegal-field"},
                        {"criterion": "AC-2", "status": "PASS"},
                    ],
                    [
                        {"criterion": "AC-1", "status": "PASS"},
                    ],
                    [
                        {"criterion": "AC-1", "status": "PASS"},
                        {"criterion": "AC-1", "status": "PASS"},
                    ],
                ]
                for idx, bad_results in enumerate(invalid_payloads):
                    bad_rec = await post_rpc(
                        "workflow_verifier_turn",
                        {
                            "run_id": run_id,
                            "step_id": step_id,
                            "phase": "record",
                            "artifact_id": artifact["id"],
                            "verdict": "PASS",
                            "receipt_files": [receipt_path],
                            "criteria_results": bad_results,
                            "key": f"bad-key-{idx}",
                        },
                    )
                    assert bad_rec.status_code == 400, f"Case {idx} expected 400, got {bad_rec.status_code}: {bad_rec.text}"

                # Zero dirty verification_records written, step still in candidate_review!
                with db.read_connection() as conn:
                    rec_count = conn.execute(
                        "SELECT COUNT(*) FROM verification_records WHERE step_id=?", (step_id,)
                    ).fetchone()[0]
                assert rec_count == 0
                assert WorkflowService(db).get_step(step_id)["state"] == "candidate_review"

    asyncio.run(scenario())


# ===========================================================================
# 8. Core Tier Schema Compliance, Partial Criteria Guard & Challenge Rework Anti-Forgery
# ===========================================================================


def test_boost_begin_core_mcp_schema_and_partial_criteria_forbids_equivalence(tmp_path: Path):
    import jsonschema
    from orchestrator.rpc_handlers import get_mcp_tool_definitions

    core_tools = {t["name"]: t["inputSchema"] for t in get_mcp_tool_definitions("core")}
    assert len(core_tools) == 20
    prep_schema = core_tools["workflow_prepare_dispatch"]
    jsonschema.validate(
        instance={
            "dispatch_action": "boost_begin",
            "project_root": str(tmp_path),
            "session_id": "sess-core-schema",
            "message_key": "msg-core-schema",
            "title": "Schema check",
            "goal": "Ensure top-level goal & acceptance_criteria pass core schema",
            "file_ownership": {"coder-a": ["app.py"], "coder-b": ["app.py"]},
            "acceptance_criteria": ["AC-1", "AC-2"],
            "execution_kind": "native",
            "bakeoff_variants": ["coder-a", "coder-b"],
        },
        schema=prep_schema,
    )

    # Partial criteria coverage on single Git workspace -> criteria_full_coverage=False -> equivalence proof False!
    repo = _init_git_repo(tmp_path / "git_partial_crit")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "partial-crit")
    try:
        run_id, step, ws, _ = _deliver_single_boost_candidate_pass(
            rpc,
            db,
            dispatcher,
            tmp_path,
            repo,
            tag="partial-crit",
            new_content="VALUE = 66\n",
            criteria=["AC-1", "AC-2"],
            step_criteria=["AC-1"],
        )
        merge_res = rpc("workspace_merge", workspace_id=ws["id"], complete_step=True)
        eq = merge_res["merge_equivalence"]
        assert eq["criteria_full_coverage"] is False
        assert eq["single_workspace_equivalence_proof"] is False

        with pytest.raises(WorkflowConflictError) as exc_info:
            rpc("workflow_closeout_run", run_id=run_id)
        assert _map_exception_to_response(exc_info.value).status_code == 409
    finally:
        db.close()


def test_challenge_rework_resolution_advisory_only_and_anti_forgery_guards(tmp_path: Path):
    repo = _init_git_repo(tmp_path / "chal_rework_repo")
    _, db, _, _, dispatcher, rpc = _make_runtime(tmp_path, "chal-rework")
    try:
        prep = rpc(
            "workflow_prepare_dispatch",
            dispatch_action="boost_begin",
            project_root=str(repo),
            session_id="sess-chal-rw",
            message_key="msg-chal-rw-begin",
            step_key="chal-rw-step",
            owner="coder_1",
            task_name="coder_1",
            verifier="verifier_1",
            verifier_task_name="verifier_1",
            title="Challenge Rework & Anti-Forgery",
            goal="Verify anti-forgery + FAIL->rework->resolved_finding_ids PASS + advisory-only PASS",
            file_ownership={"coder_1": ["app.py"]},
            acceptance_criteria=["AC-RW-1"],
            execution_kind="native",
            copy_env=False,
            instruction="Initial implementation",
        )
        run_id = _extract_run_id(prep)
        _confirm_any_spawn(rpc, db, dispatcher, run_id, prep)
        step_id = prep["step"]["id"]
        ws_path = Path(prep["workspace"]["path"])
        msg_id = prep.get("message_id") or prep["dispatch_ticket"]["message_id"]

        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=msg_id, phase="accept")
        (ws_path / "app.py").write_text("VALUE = 10  # buggy v1\n", encoding="utf-8")
        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=msg_id, phase="submit", summary="v1")

        req_v0 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key="msg-chal-rw-v0",
            instruction="Audit v1",
        )
        _confirm_native_action(rpc, run_id, req_v0, "/root/verifier_1")

        prep_v0 = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_v0["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "cmd-rw-v0",
                    ws_path,
                    ["AC-RW-1"],
                    "from pathlib import Path; assert 'VALUE = 10' in Path('app.py').read_text()",
                )
            ],
        )
        art0_id = prep_v0["artifact"]["id"]
        rcpt0_dir = tmp_path / "rcpt-rw-0"
        assert collect(Path(prep_v0["artifact"]["manifest_path"]), rcpt0_dir)["status"] == "finished"
        rcpt0_file = str(rcpt0_dir / "receipt.json")

        # Anti-forgery 1: wrong artifact_id in report bindings -> HTTP 409!
        wrong_art_report = _write_challenge_report(
            tmp_path / "chal-wrong-art",
            target_dir=ws_path,
            artifact_id="art_forged_other_id",
            run_id=run_id,
            step_id=step_id,
            findings=[],
        )
        with pytest.raises(WorkflowConflictError) as wrong_art_exc:
            rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=step_id,
                phase="record",
                artifact_id=art0_id,
                verdict="PASS",
                receipt_files=[rcpt0_file],
                challenge_report_file=str(wrong_art_report),
            )
        assert _map_exception_to_response(wrong_art_exc.value).status_code == 409

        # Anti-forgery 2: missing .sha256 companion file -> HTTP 409!
        no_sha_report = _write_challenge_report(
            tmp_path / "chal-no-sha",
            target_dir=ws_path,
            artifact_id=art0_id,
            run_id=run_id,
            step_id=step_id,
            findings=[],
        )
        Path(f"{no_sha_report}.sha256").unlink()
        with pytest.raises(WorkflowConflictError) as no_sha_exc:
            rpc(
                "workflow_verifier_turn",
                run_id=run_id,
                step_id=step_id,
                phase="record",
                artifact_id=art0_id,
                verdict="PASS",
                receipt_files=[rcpt0_file],
                challenge_report_file=str(no_sha_report),
            )
        assert _map_exception_to_response(no_sha_exc.value).status_code == 409

        # Attempt 0 critical finding -> record verdict="FAIL" sends step to rework while keeping finding 'open'.
        crit_report = _write_challenge_report(
            tmp_path / "chal-crit-v0",
            target_dir=ws_path,
            artifact_id=art0_id,
            run_id=run_id,
            step_id=step_id,
            findings=[
                {
                    "id": "chf_crit_rework_01",
                    "slice_id": "spec_and_edge_cases",
                    "severity": "critical",
                    "category": "correctness",
                    "file": "app.py",
                    "line": 1,
                    "criterion_id": "AC-RW-1",
                    "title": "Critical boundary overflow",
                    "evidence": "Overflows on negative bound",
                    "counterexample": "x=-1",
                }
            ],
        )
        fail_res = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            phase="record",
            artifact_id=art0_id,
            verdict="FAIL",
            receipt_files=[rcpt0_file],
            challenge_report_file=str(crit_report),
            criteria_results=[{"criterion": "AC-RW-1", "status": "FAIL"}],
            summary="Substantiated critical counterexample",
        )
        assert fail_res["step"]["state"] == "rework"
        f_after_fail = {f["id"]: f for f in dispatcher.workflow.get_step(step_id)["checkpoint"]["findings"]}
        assert f_after_fail["chf_crit_rework_01"]["status"] == "open"

        # Attempt 1: rework fix -> clean challenge report (with medium/low advisory findings) + resolved_finding_ids -> PASS!
        rw_disp = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="start_rework",
            task_name="coder_1",
            message_key="msg-chal-rw-fix",
            instruction="Fix critical overflow",
        )
        _confirm_native_action(rpc, run_id, rw_disp, "/root/coder_1")
        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=rw_disp["message_id"], phase="accept")
        (ws_path / "app.py").write_text("VALUE = 20  # fixed v2\n", encoding="utf-8")
        rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=rw_disp["message_id"], phase="submit", summary="v2")

        req_v1 = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            verifier="verifier_1",
            task_name="verifier_1",
            verifier_task_name="verifier_1",
            message_key="msg-chal-rw-v1",
            instruction="Re-verify v2",
        )
        _confirm_native_action(rpc, run_id, req_v1, "/root/verifier_1")

        prep_v1 = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req_v1["message_id"],
            phase="prepare",
            scope="candidate",
            env_profile=_env_profile(),
            verification_commands=[
                _py_assert_cmd(
                    "cmd-rw-v1",
                    ws_path,
                    ["AC-RW-1"],
                    "from pathlib import Path; assert 'VALUE = 20' in Path('app.py').read_text()",
                )
            ],
        )
        art1_id = prep_v1["artifact"]["id"]
        rcpt1_dir = tmp_path / "rcpt-rw-1"
        assert collect(Path(prep_v1["artifact"]["manifest_path"]), rcpt1_dir)["status"] == "finished"

        step_now = dispatcher.workflow.get_step(step_id)
        advisory_v1_report = _write_challenge_report(
            tmp_path / "chal-advisory-v1",
            target_dir=ws_path,
            artifact_id=art1_id,
            run_id=run_id,
            step_id=step_id,
            packet_version=step_now["packet_version"],
            attempt=step_now["attempt"],
            contract_revision=step_now["contract_revision"],
            findings=[
                {
                    "id": "chf_low_advisory_02",
                    "slice_id": "regression_and_resource_safety",
                    "severity": "low",
                    "category": "doc",
                    "file": "app.py",
                    "line": 1,
                    "criterion_id": "AC-RW-1",
                    "title": "Minor comment suggestion",
                    "evidence": "Optional comment cleanup",
                    "counterexample": None,
                }
            ],
        )
        pass_res = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            phase="record",
            artifact_id=art1_id,
            verdict="PASS",
            receipt_files=[str(rcpt1_dir / "receipt.json")],
            challenge_report_file=str(advisory_v1_report),
            resolved_finding_ids=["chf_crit_rework_01"],
            summary="Critical fixed and verified; low advisory noted",
        )
        assert pass_res["step"]["state"] == "ready_to_merge"
        f_final = {f["id"]: f for f in dispatcher.workflow.get_step(step_id)["checkpoint"]["findings"]}
        assert f_final["chf_crit_rework_01"]["status"] == "resolved"
        assert f_final["chf_low_advisory_02"]["severity"] == "low"
        assert f_final["chf_low_advisory_02"]["source"] == CHALLENGE_EVIDENCE_LEVEL
    finally:
        db.close()


# ===========================================================================
# 9. End-to-End MCP Shim (_forward_rpc / _WRITE_RECEIPTS) Transport Regression (#36/#38/#39)
# ===========================================================================


def test_mcp_shim_forward_rpc_e2e_boost_begin_bakeoff_prepare_wave_and_recovery(tmp_path: Path, monkeypatch):
    import mcp.types as types
    from orchestrator import mcp_shim as shim
    from test_daemon_web import _RunningServer, _free_port

    settings = Settings(
        host="127.0.0.1",
        port=_free_port(),
        data_dir=tmp_path / "shim-runtime",
        port_range=(29500, 29540),
    )
    monkeypatch.setattr(shim, "Server", lambda name, **handlers: handlers)
    handler = shim.create_mcp_server(settings)["on_call_tool"]

    def call_mcp(tool_name: str, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        async def _invoke():
            try:
                return await handler(
                    None,
                    types.CallToolRequestParams(name=tool_name, arguments=arguments),
                )
            finally:
                await shim.aclose_rpc_clients()

        res = asyncio.run(_invoke())
        payload = json.loads(res.content[0].text)
        if isinstance(payload, dict) and payload.get("delivery") == "file":
            payload = json.loads(Path(payload["result_file"]).read_text(encoding="utf-8"))
        return bool(res.is_error), payload

    solo_proj = _init_snapshot_project(tmp_path / "shim_solo_proj")
    nat_repo = _init_git_repo(tmp_path / "shim_nat_repo")
    bo_repo = _init_git_repo(tmp_path / "shim_bo_repo")
    tw_repo = _init_git_repo(tmp_path / "shim_tw_repo")
    (tw_repo / "api.py").write_text("API = 1\n", encoding="utf-8")
    (tw_repo / "ui.py").write_text("UI = 1\n", encoding="utf-8")
    _git(tw_repo, "add", ".")
    _git(tw_repo, "commit", "-m", "add api and ui")

    with _RunningServer(settings) as server:
        # 1) boost_begin Solo via MCP shim (including options-folded goal/acceptance_criteria + idempotent replay after advance)
        solo_args = {
            "dispatch_action": "boost_begin",
            "project_root": str(solo_proj),
            "session_id": "sess-shim-solo",
            "message_key": "msg-shim-solo-1",
            "step_key": "shim-solo-step",
            "title": "Shim Solo Boost",
            "file_ownership": {"coordinator": ["app.py"]},
            "execution_kind": "coordinator_local",
            "verifier": "verifier_1",
            "options": {
                "goal": "Options-folded goal via mcp_shim",
                "acceptance_criteria": ["AC-SHIM-SOLO"],
            },
        }
        is_err, solo_out = call_mcp("workflow_prepare_dispatch", solo_args)
        assert not is_err, solo_out
        assert solo_out["run_id"] and solo_out["step"]["state"] == "implementing"

        # Advance Solo step to candidate_review, then replay boost_begin -> shim accepts idempotent_replay!
        (solo_proj / "app.py").write_text("VALUE = 707\n", encoding="utf-8")
        is_err, sub_out = call_mcp(
            "workflow_prepare_dispatch",
            {
                "run_id": solo_out["run_id"],
                "dispatch_action": "submit_local_for_verify",
                "step_id": solo_out["step"]["id"],
                "expected_step_revision": solo_out["step"]["revision"],
                "advance_agent_id": solo_out["step"]["owner_agent_id"],
                "task_name": "verifier_1",
                "verifier_task_name": "verifier_1",
                "message_key": "msg-shim-solo-ver",
                "instruction": "Verify shim solo",
            },
        )
        assert not is_err, sub_out
        is_err, solo_replay = call_mcp("workflow_prepare_dispatch", solo_args)
        assert not is_err, solo_replay
        assert solo_replay["run_id"] == solo_out["run_id"]
        assert solo_replay.get("idempotent_replay") is True

        # 2) boost_begin Native single-workspace full lifecycle -> workspace_merge(complete_step=True) -> workflow_closeout_run via MCP shim
        is_err, nat_out = call_mcp(
            "workflow_prepare_dispatch",
            {
                "dispatch_action": "boost_begin",
                "project_root": str(nat_repo),
                "session_id": "sess-shim-nat",
                "message_key": "msg-shim-nat-1",
                "step_key": "shim-nat-step",
                "owner": "coder_1",
                "task_name": "coder_1",
                "verifier": "verifier_1",
                "verifier_task_name": "verifier_1",
                "title": "Shim Native Boost",
                "goal": "Full MCP shim native equivalence closeout",
                "file_ownership": {"coder_1": ["app.py"]},
                "acceptance_criteria": ["AC-SHIM-NAT"],
                "execution_kind": "native",
                "options": {"copy_env": False},
                "instruction": "Set VALUE = 808",
            },
        )
        assert not is_err, nat_out
        nat_run_id = nat_out["run_id"]
        nat_step_id = nat_out["step"]["id"]
        nat_ws = nat_out["workspace"]

        is_err, _ = call_mcp(
            "native_action_record_call",
            {
                "run_id": nat_run_id,
                "action_id": nat_out["action_id"],
                "claim_token": nat_out["claim_token"],
                "expected_revision": nat_out["expected_revision"],
                "outcome": "confirmed",
                "raw_response": {"agent_id": "/root/coder_1", "task_name": "/root/coder_1"},
            },
        )
        assert not is_err
        is_err, _ = call_mcp(
            "workflow_author_turn",
            {"run_id": nat_run_id, "step_id": nat_step_id, "message_id": nat_out["message_id"], "phase": "accept"},
        )
        assert not is_err
        (Path(nat_ws["path"]) / "app.py").write_text("VALUE = 808\n", encoding="utf-8")
        is_err, _ = call_mcp(
            "workflow_author_turn",
            {
                "run_id": nat_run_id,
                "step_id": nat_step_id,
                "message_id": nat_out["message_id"],
                "phase": "submit",
                "summary": "Set VALUE = 808",
            },
        )
        assert not is_err
        is_err, req_v_nat = call_mcp(
            "workflow_prepare_dispatch",
            {
                "run_id": nat_run_id,
                "step_id": nat_step_id,
                "dispatch_action": "request_verify",
                "verifier": "verifier_1",
                "task_name": "verifier_1",
                "verifier_task_name": "verifier_1",
                "message_key": "msg-shim-nat-ver",
                "instruction": "Verify native shim",
            },
        )
        assert not is_err, req_v_nat
        is_err, _ = call_mcp(
            "native_action_record_call",
            {
                "run_id": nat_run_id,
                "action_id": req_v_nat["action_id"],
                "claim_token": req_v_nat["claim_token"],
                "expected_revision": req_v_nat["expected_revision"],
                "outcome": "confirmed",
                "raw_response": {"agent_id": "/root/verifier_1", "task_name": "/root/verifier_1"},
            },
        )
        assert not is_err
        is_err, prep_v_nat = call_mcp(
            "workflow_verifier_turn",
            {
                "run_id": nat_run_id,
                "step_id": nat_step_id,
                "message_id": req_v_nat["message_id"],
                "phase": "prepare",
                "scope": "candidate",
                "env_profile": _env_profile(),
                "verification_commands": [
                    _py_assert_cmd(
                        "cmd-shim-nat",
                        Path(nat_ws["path"]),
                        ["AC-SHIM-NAT"],
                        "from pathlib import Path; assert 'VALUE = 808' in Path('app.py').read_text()",
                    )
                ],
            },
        )
        assert not is_err, prep_v_nat
        rcpt_shim_dir = tmp_path / "rcpt-shim-nat"
        assert collect(Path(prep_v_nat["artifact"]["manifest_path"]), rcpt_shim_dir)["status"] == "finished"
        is_err, rec_v_nat = call_mcp(
            "workflow_verifier_turn",
            {
                "run_id": nat_run_id,
                "step_id": nat_step_id,
                "phase": "record",
                "artifact_id": prep_v_nat["artifact"]["id"],
                "verdict": "PASS",
                "receipt_files": [str(rcpt_shim_dir / "receipt.json")],
            },
        )
        assert not is_err and rec_v_nat["step"]["state"] == "ready_to_merge"
        is_err, merge_nat = call_mcp(
            "workspace_merge",
            {"workspace_id": nat_ws["id"], "complete_step": True},
        )
        assert not is_err and merge_nat["merge_equivalence"]["single_workspace_equivalence_proof"] is True
        is_err, close_nat = call_mcp("workflow_closeout_run", {"run_id": nat_run_id})
        assert not is_err and close_nat["run"]["status"] == "completed", close_nat

        # 3) boost_begin Bake-off (group_id + spawn_plan) + idempotent replay + grouped native_action_record_call via MCP shim
        bo_args = {
            "dispatch_action": "boost_begin",
            "project_root": str(bo_repo),
            "session_id": "sess-shim-bo",
            "message_key": "msg-shim-bo-1",
            "title": "Shim Bakeoff",
            "goal": "A/B bakeoff over mcp_shim",
            "file_ownership": {"coder-a": ["app.py"], "coder-b": ["app.py"]},
            "acceptance_criteria": ["AC-SHIM-BO"],
            "execution_kind": "native",
            "bakeoff_variants": ["coder-a", "coder-b"],
            "verifier": "verifier_1",
            "verifier_task_name": "verifier_1",
            "options": {"copy_env": False},
            "instruction": "Compete on app.py",
        }
        is_err, bo_out = call_mcp("workflow_prepare_dispatch", bo_args)
        assert not is_err, bo_out
        assert bo_out["run_id"] and bo_out["group_id"] and len(bo_out["spawn_plan"]) == 2
        is_err, bo_replay = call_mcp("workflow_prepare_dispatch", bo_args)
        assert not is_err, bo_replay
        assert bo_replay["run_id"] == bo_out["run_id"] and bo_replay["group_id"] == bo_out["group_id"]

        is_err, bo_rec = call_mcp(
            "native_action_record_call",
            {
                "run_id": bo_out["run_id"],
                "group_id": bo_out["group_id"],
                "members": [
                    {
                        "action_id": item["action_id"],
                        "claim_token": item["claim_token"],
                        "expected_revision": item["expected_revision"],
                    }
                    for item in bo_out["spawn_plan"]
                ],
                "outcome": "confirmed",
                "raw_response": {"spawned": 2},
            },
        )
        assert not is_err, bo_rec

        # 4) Teamwork task_packet_save(draft_review -> frozen) + prepare_wave + record_group via MCP shim
        is_err, tw_run = call_mcp(
            "run_create",
            {"mode": "teamwork", "title": "Shim Wave", "project_root": str(tw_repo), "session_id": "sess-shim-tw"},
        )
        assert not is_err, tw_run
        tw_run_id = tw_run["id"]
        for pkt_status in ("draft_review", "frozen"):
            is_err, pkt_out = call_mcp(
                "task_packet_save",
                {
                    "run_id": tw_run_id,
                    "title": "Wave Contract",
                    "goal": "Parallel wave via MCP shim",
                    "file_ownership": {"coder_api": ["api.py"], "coder_ui": ["ui.py"]},
                    "acceptance_criteria": ["AC-API", "AC-UI"],
                    "shared_readonly_paths": ["README.md"],
                    "status": pkt_status,
                },
            )
            assert not is_err and pkt_out["status"] == pkt_status, pkt_out

        is_err, wave_out = call_mcp(
            "workflow_prepare_dispatch",
            {
                "run_id": tw_run_id,
                "dispatch_action": "prepare_wave",
                "verifier": "verifier_1",
                "verifier_task_name": "verifier_1",
                "options": {"copy_env": False},
                "wave_items": [
                    {
                        "step_key": "w1-api",
                        "owner": "coder_api",
                        "task_name": "coder_api",
                        "criteria": ["AC-API"],
                        "message_key": "msg-w1-api",
                        "instruction": "Implement api.py",
                    },
                    {
                        "step_key": "w1-ui",
                        "owner": "coder_ui",
                        "task_name": "coder_ui",
                        "criteria": ["AC-UI"],
                        "message_key": "msg-w1-ui",
                        "instruction": "Implement ui.py",
                    },
                ],
            },
        )
        assert not is_err, wave_out
        assert wave_out["run_id"] == tw_run_id and wave_out["group_id"] and len(wave_out["spawn_plan"]) == 2

        wave_receipt = tmp_path / "wave_group_receipt.json"
        wave_receipt.write_text(json.dumps({"spawned_wave": 2}), encoding="utf-8")
        wave_receipt_sha = hashlib.sha256(wave_receipt.read_bytes()).hexdigest()
        is_err, rec_grp = call_mcp(
            "tool_advanced",
            {
                "tool": "native_action_update",
                "arguments": {
                    "action": "record_group",
                    "group_id": wave_out["group_id"],
                    "outcome": "confirmed",
                    "evidence_ref": str(wave_receipt),
                    "evidence_digest": wave_receipt_sha,
                    "members": [
                        {
                            "action_id": item["action_id"],
                            "claim_token": item["claim_token"],
                            "expected_revision": item["expected_revision"],
                            "agent_id": item["target_agent_path"],
                        }
                        for item in wave_out["spawn_plan"]
                    ],
                },
            },
        )
        assert not is_err, rec_grp
        assert all(m["status"] == "confirmed" for m in rec_grp["members"])

        # 5) Malformed response defense & tailored _dispatch_recovery guidance on boost_begin and prepare_wave
        rpc_dispatcher = server.app.state.dispatcher
        orig_dispatch = rpc_dispatcher.dispatch

        def drop_fields(name: str, arguments: dict[str, Any]):
            res = orig_dispatch(name, arguments)
            if name == "workflow_prepare_dispatch":
                mutated = dict(res)
                if arguments.get("dispatch_action") == "boost_begin":
                    mutated.pop("run_id", None)
                else:
                    mutated.pop("group_id", None)
                return mutated
            return res

        monkeypatch.setattr(rpc_dispatcher, "dispatch", drop_fields)

        is_err, bad_boost = call_mcp(
            "workflow_prepare_dispatch",
            {
                "dispatch_action": "boost_begin",
                "project_root": str(_init_snapshot_project(tmp_path / "shim_malformed_boost")),
                "session_id": "sess-mal-boost",
                "message_key": "msg-mal-boost",
                "title": "Malformed Boost",
                "goal": "Trigger shim recovery",
                "file_ownership": {"coordinator": ["app.py"]},
                "acceptance_criteria": ["AC-MAL"],
                "execution_kind": "coordinator_local",
                "verifier": "verifier_1",
            },
        )
        assert is_err is True, bad_boost
        assert bad_boost["dispatch_outcome"] == "unknown"
        assert bad_boost["recovery"]["tool"] == "run_list"
        assert "(session_id, message_key)" in bad_boost["recovery_instructions"]

        tw_repo2 = _init_git_repo(tmp_path / "shim_tw_repo2")
        is_err, tw_run2 = call_mcp(
            "run_create",
            {"mode": "teamwork", "title": "Malformed Wave", "project_root": str(tw_repo2)},
        )
        assert not is_err, tw_run2
        is_err, _ = call_mcp(
            "task_packet_save",
            {
                "run_id": tw_run2["id"],
                "title": "Malformed Wave Packet",
                "goal": "Trigger prepare_wave recovery",
                "file_ownership": {"coder_1": ["app.py"]},
                "acceptance_criteria": ["AC-MW"],
                "status": "frozen",
            },
        )
        assert not is_err
        is_err, bad_wave = call_mcp(
            "workflow_prepare_dispatch",
            {
                "run_id": tw_run2["id"],
                "dispatch_action": "prepare_wave",
                "verifier": "verifier_1",
                "verifier_task_name": "verifier_1",
                "options": {"copy_env": False},
                "wave_items": [
                    {
                        "step_key": "mw-1",
                        "owner": "coder_1",
                        "task_name": "coder_1",
                        "criteria": ["AC-MW"],
                        "message_key": "msg-mw-1",
                        "instruction": "Implement app.py",
                    }
                ],
            },
        )
        assert is_err is True, bad_wave
        assert bad_wave["dispatch_outcome"] == "unknown"
        assert bad_wave["recovery"]["tool"] == "board_status"
        assert bad_wave["recovery"]["arguments"]["run_id"] == tw_run2["id"]


