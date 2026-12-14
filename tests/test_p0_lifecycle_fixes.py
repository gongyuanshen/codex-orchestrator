"""Comprehensive regression tests for P0-1..P0-6, B5 (db/rpc), B6, B8, and B13."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from orchestrator import codex_bridge, rpc_handlers as rpc_mod
from orchestrator.board import BoardService
from orchestrator.config import Settings
from orchestrator.daemon import create_app
from orchestrator.db import Database
from orchestrator.rpc_handlers import (
    ADVANCED_TOOL_NAMES,
    EventBus,
    RpcDispatcher,
    get_mcp_tool_definitions,
)
from orchestrator.verify_runner import collect
from orchestrator.workflow import WorkflowConflictError, WorkflowService
from orchestrator.workspace_mgr import WORKSPACES_DIRNAME, WorkspaceManager

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")



@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", port_range=(29300, 29340))
    bus = EventBus()
    with Database(settings=settings) as db:
        board = BoardService(db, settings)
        mgr = WorkspaceManager(db, settings)
        dispatcher = RpcDispatcher(db, board, mgr, bus)

        def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
            return dispatcher.dispatch(tool, kwargs)

        yield project, db, mgr, dispatcher, bus, rpc


def _drain_events(queue: asyncio.Queue[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def _git(path: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def _record_native(rpc, run_id: str, action: dict[str, Any]) -> dict[str, Any]:
    raw = (
        {"task_name": action["target_agent_path"]}
        if action["action_type"] == "spawn_agent"
        else {"status": "queued"}
    )
    return rpc(
        "native_action_record_call",
        run_id=run_id,
        action_id=action["action_id"],
        claim_token=action["claim_token"],
        expected_revision=action["expected_revision"],
        outcome="confirmed",
        raw_response=raw,
    )


def _complete_step_through_integrated_pass(
    rpc,
    project: Path,
    tmp_path: Path,
    run_id: str,
    *,
    step_key: str = "s1",
    criterion: str = "AC-1",
    create_workspace: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    prep = rpc(
        "workflow_prepare_dispatch",
        run_id=run_id,
        create_workspace=create_workspace,
        copy_env=False,
        owner="coder_1",
        task_name="coder_1",
        verifier="verifier_1",
        verifier_task_name="verifier_1",
        step_key=step_key,
        criteria=[criterion],
        instruction=f"Implement {criterion}",
    )
    _record_native(rpc, run_id, prep)
    step_id = prep["step"]["id"]
    ws = prep["workspace"]
    rpc(
        "workflow_author_turn",
        run_id=run_id,
        step_id=step_id,
        message_id=prep["message_id"],
        phase="accept",
    )
    target_dir = Path(ws["path"]) if ws else project
    (target_dir / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    rpc(
        "workflow_author_turn",
        run_id=run_id,
        step_id=step_id,
        message_id=prep["message_id"],
        phase="submit",
        summary="Updated app.py",
    )

    def _verify(scope: str, cwd: Path) -> dict[str, Any]:
        req = rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            step_id=step_id,
            dispatch_action="request_verify",
            task_name="verifier_1",
            instruction=f"Verify {scope}",
        )
        _record_native(rpc, run_id, req)
        turn = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req["message_id"],
            phase="prepare",
            scope=scope,
            env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py",
            verification_commands=[
                {
                    "id": f"check-{step_key}-{scope}",
                    "cwd": str(cwd),
                    "timeout_sec": 15,
                    "criteria": [criterion],
                    "argv": [
                        sys.executable,
                        "-c",
                        "from pathlib import Path; assert 'VALUE = 2' in Path('app.py').read_text()",
                    ],
                }
            ],
        )
        out_dir = tmp_path / f"receipt-{step_key}-{scope}"
        receipt = collect(Path(turn["artifact"]["manifest_path"]), out_dir)
        assert receipt["status"] == "finished", receipt
        return rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            phase="record",
            artifact_id=turn["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(out_dir / "receipt.json")],
        )

    assert _verify("candidate", target_dir)["step"]["state"] == "ready_to_merge"
    if ws is not None:
        rpc("workspace_merge", workspace_id=ws["id"])
        _verify("integrated", project)
    else:
        rpc(
            "workflow_step_advance",
            step_id=step_id,
            action="begin_integrated_review",
            expected_revision=WorkflowService(rpc.__self__.db if hasattr(rpc, "__self__") else None),  # unused
        )
    return prep["step"], ws


# ---------------------------------------------------------------------------
# P0-1: Single primary binding, anti-inversion ordering & offline migration rule
# ---------------------------------------------------------------------------


def test_p0_1_single_primary_binding_ordering_and_migration_immutability(env):
    project, db, _mgr, _disp, _bus, rpc = env
    r1 = rpc("run_create", mode="swarm", title="Run 1", project_root=str(project), session_id="sess-p01")
    r2 = rpc(
        "run_create",
        mode="swarm",
        title="Run 2",
        project_root=str(project),
        session_id="sess-p01",
        on_active_session_run="allow_parallel",
    )

    b1 = db.get_session_binding("sess-p01", r1["id"])
    b2 = db.get_session_binding("sess-p01", r2["id"])
    assert b1 is not None and b1["is_primary"] is False
    assert b2 is not None and b2["is_primary"] is True
    assert [b["run_id"] for b in db.list_session_bindings("sess-p01")] == [r2["id"], r1["id"]]

    # Seed legacy multi-primary rows directly (simulating historical state.db before P0-1).
    with db.transaction() as conn:
        conn.execute(
            "UPDATE session_run_bindings SET is_primary = 1, updated_at = ? WHERE session_id = ? AND run_id = ?;",
            (time.time() + 1000.0, "sess-p01", r1["id"]),
        )
    # Even when older run has a newer updated_at and both have is_primary=1, higher session_seq wins!
    ordered = db.list_session_bindings("sess-p01")
    assert [b["run_id"] for b in ordered] == [r2["id"], r1["id"]]

    # Offline migration rule: migrate() MUST NEVER bulk-UPDATE existing session_run_bindings rows!
    before_rows = db.connect().execute(
        "SELECT session_id, run_id, project_root, last_stop_blocked_key, updated_at, is_primary "
        "FROM session_run_bindings ORDER BY rowid;"
    ).fetchall()
    before_tuples = [tuple(r) for r in before_rows]
    assert db.migrate() == 11
    after_rows = db.connect().execute(
        "SELECT session_id, run_id, project_root, last_stop_blocked_key, updated_at, is_primary "
        "FROM session_run_bindings ORDER BY rowid;"
    ).fetchall()
    assert [tuple(r) for r in after_rows] == before_tuples

    # Archiving the primary run when another active run exists promotes the remaining active run,
    # and touching the archived run via upsert_session_binding must NOT demote the active primary!
    db.update_run(r2["id"], status="archived")
    assert db.get_session_binding("sess-p01", r2["id"])["is_primary"] is False
    assert db.get_session_binding("sess-p01", r1["id"])["is_primary"] is True
    assert db.get_session_binding("sess-p01")["run_id"] == r1["id"]
    db.upsert_session_binding("sess-p01", r2["id"])
    assert db.get_session_binding("sess-p01", r2["id"])["is_primary"] is False
    assert db.get_session_binding("sess-p01", r1["id"])["is_primary"] is True
    assert db.get_session_binding("sess-p01")["run_id"] == r1["id"]


def test_p0_1_stop_blocked_key_preserves_updated_at_and_userpromptsubmit_sort(env):
    project, db, _mgr, _disp, _bus, rpc = env
    slice_a = project / "slice_a"
    slice_a.mkdir()

    r1 = rpc("run_create", mode="swarm", title="Run 1", project_root=str(project), session_id="sess-sort")
    r2 = rpc(
        "run_create",
        mode="swarm",
        title="Run 2",
        project_root=str(project),
        session_id="sess-sort",
        on_active_session_run="allow_parallel",
    )
    r3 = rpc(
        "run_create",
        mode="swarm",
        title="Slice A",
        project_root=str(project),
        execution_root=str(slice_a),
        session_id="sess-sort",
    )

    b1_before = db.get_session_binding("sess-sort", r1["id"])
    assert b1_before is not None
    updated_at_before = b1_before["updated_at"]
    time.sleep(0.02)
    b1_after = db.update_session_stop_blocked_key("sess-sort", "key-1", run_id=r1["id"])
    assert b1_after["last_stop_blocked_key"] == "key-1"
    assert b1_after["updated_at"] == updated_at_before

    # Make r2 primary while keeping r3 in deeper slice_a; cwd inside slice_a still routes to r3 (deepest scope).
    db.upsert_session_binding("sess-sort", r2["id"], is_primary=True)
    deep_check = rpc(
        "session_hook_check",
        session_id="sess-sort",
        event_name="UserPromptSubmit",
        cwd=str(slice_a),
        turn_id="t-deep",
        prompt_preview="slice work",
        has_mode_invocation=False,
    )
    assert deep_check["run_id"] == r3["id"]

    # At equal scope depth (project root), primary + higher session_seq wins (r2 over r1).
    root_check = rpc(
        "session_hook_check",
        session_id="sess-sort",
        event_name="UserPromptSubmit",
        cwd=str(project),
        turn_id="t-root",
        prompt_preview="root work",
        has_mode_invocation=False,
    )
    assert root_check["run_id"] == r2["id"]

    for event in ("SessionStart", "PostCompact"):
        for cwd, expected in ((slice_a, r3), (project, r2)):
            resumed = rpc("session_hook_check", session_id="sess-sort", event_name=event, cwd=str(cwd))
            assert resumed["run_id"] == expected["id"]
            assert expected["id"] in resumed["resume_context"]
        outside = rpc("session_hook_check", session_id="sess-sort", event_name=event, cwd=str(project.parent))
        assert not outside["bound"] and not outside["resume_context"]


# ---------------------------------------------------------------------------
# P0-2: run_create same-root active conflict guard
# ---------------------------------------------------------------------------


def test_p0_2_run_create_reject_default_and_http_409_guidance(env):
    project, db, _mgr, _disp, _bus, rpc = env
    r1 = rpc("run_create", mode="boost", title="First Active Run", project_root=str(project), session_id="sess-p02")
    rpc(
        "task_packet_save",
        run_id=r1["id"],
        title="P1",
        goal="G1",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )
    rpc(
        "workflow_prepare_dispatch",
        run_id=r1["id"],
        owner="coder_1",
        task_name="coder_1",
        verifier="verifier_1",
        step_key="step-1",
        criteria=["AC-1"],
        instruction="Work on AC-1",
    )

    with pytest.raises(WorkflowConflictError) as exc_info:
        rpc("run_create", mode="boost", title="Second Active Run", project_root=str(project), session_id="sess-p02")
    msg = str(exc_info.value)
    assert r1["id"] in msg
    assert "First Active Run" in msg
    assert "step-1:dispatched" in msg
    assert 'on_active_session_run="archive_previous"' in msg
    assert 'tool_advanced(tool="run_update"' in msg
    assert len(db.list_runs()) == 1

    # Verify HTTP /api/rpc maps rejection to 409 Conflict.
    app = create_app(db.settings, db=db, start_watchdog=False, manage_pid_file=False)
    with TestClient(app) as client:
        resp = client.post(
            "/api/rpc",
            json={
                "tool": "run_create",
                "arguments": {
                    "mode": "boost",
                    "title": "Blocked via HTTP",
                    "project_root": str(project),
                    "session_id": "sess-p02",
                },
            },
        )
        assert resp.status_code == 409
        body = resp.json()
        assert r1["id"] in body["detail"]
        assert "archive_previous" in body["detail"]


def test_p0_2_run_create_allows_distinct_execution_roots_and_projects(env, tmp_path):
    project, db, _mgr, _disp, _bus, rpc = env
    _git(project, "init")
    _git(project, "add", "app.py")
    _git(project, "-c", "user.email=t@e.test", "-c", "user.name=T", "commit", "-m", "seed")

    slice1 = project / "slice1"
    slice2 = project / "slice2"
    other_proj = tmp_path / "other-project"
    for d in (slice1, slice2, other_proj):
        d.mkdir()

    r_root = rpc("run_create", mode="swarm", title="Root", project_root=str(project), session_id="sess-par")
    r_s1 = rpc(
        "run_create",
        mode="swarm",
        title="Slice 1",
        project_root=str(project),
        execution_root=str(slice1),
        session_id="sess-par",
    )
    r_s2 = rpc(
        "run_create",
        mode="swarm",
        title="Slice 2",
        project_root=str(project),
        execution_root=str(slice2),
        session_id="sess-par",
    )
    r_other = rpc("run_create", mode="swarm", title="Other", project_root=str(other_proj), session_id="sess-par")
    assert len({r_root["id"], r_s1["id"], r_s2["id"], r_other["id"]}) == 4

    # Repeating the exact same execution_root MUST reject!
    with pytest.raises(WorkflowConflictError, match=r_s1["id"]):
        rpc(
            "run_create",
            mode="swarm",
            title="Duplicate Slice 1",
            project_root=str(project),
            execution_root=str(slice1),
            session_id="sess-par",
        )


def test_p0_2_run_create_archive_previous_and_allow_parallel(env):
    project, db, mgr, _disp, bus, rpc = env

    async def exercise():
        _, queue = bus.subscribe()
        old = rpc("run_create", mode="swarm", title="Old Run", project_root=str(project), session_id="sess-arch")
        rpc("worker_register", run_id=old["id"], name="idle_w", role="coder", status="waiting")
        rpc("worker_register", run_id=old["id"], name="busy_w", role="coder", status="working", agent_id="/root/busy")
        ws = mgr.workspace_create(old["id"], "busy_w", copy_env=False)
        (Path(ws["path"]) / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
        await asyncio.sleep(0)
        _drain_events(queue)

        new_run = rpc(
            "run_create",
            mode="swarm",
            title="New Run",
            project_root=str(project),
            session_id="sess-arch",
            on_active_session_run="archive_previous",
        )
        await asyncio.sleep(0)
        events = _drain_events(queue)

        assert db.get_run(old["id"])["status"] == "archived"
        assert db.get_session_binding("sess-arch", old["id"])["is_primary"] is False
        assert db.get_session_binding("sess-arch", new_run["id"])["is_primary"] is True
        assert db.get_worker_by_name(old["id"], "idle_w")["status"] == "stopped"
        # Safety red line: working worker NEVER auto-stopped and unmerged workspace NEVER deleted!
        assert db.get_worker_by_name(old["id"], "busy_w")["status"] == "working"
        assert Path(ws["path"]).exists()
        assert db.get_workspace(ws["id"])["status"] == "active"

        assert len(new_run["superseded_runs"]) == 1
        sup = new_run["superseded_runs"][0]
        assert sup["run_id"] == old["id"]
        assert sup["stopped_workers"] == ["idle_w"]
        assert [w["name"] for w in sup["residuals"]["working_workers"]] == ["busy_w"]
        assert [w["workspace_id"] for w in sup["residuals"]["workspaces"]] == [ws["id"]]
        assert sup["residuals"]["clean"] is False

        # Verify SSE broadcasts for superseded run and new run.
        evt_pairs = [(e["event"], e["data"].get("run_id")) for e in events]
        assert ("worker_updated", old["id"]) in evt_pairs
        assert ("run_updated", old["id"]) in evt_pairs
        assert ("session_updated", old["id"]) in evt_pairs
        assert ("run_updated", new_run["id"]) in evt_pairs
        assert ("session_updated", new_run["id"]) in evt_pairs

        # allow_parallel succeeds and attaches other_active_session_runs reminder.
        par_run = rpc(
            "run_create",
            mode="swarm",
            title="Parallel Run",
            project_root=str(project),
            session_id="sess-arch",
            on_active_session_run="allow_parallel",
        )
        assert [item["run_id"] for item in par_run["other_active_session_runs"]] == [new_run["id"]]
        assert db.get_run(new_run["id"])["status"] == "active"

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# P0-3: update_run safe closeout, confirm_workers_stopped & force_resolve_controls
# ---------------------------------------------------------------------------


def test_p0_3_update_run_protects_working_workers_and_supports_confirm(env):
    project, db, mgr, _disp, bus, rpc = env

    async def exercise():
        _, queue = bus.subscribe()
        run = rpc("run_create", mode="swarm", title="Safe Close", project_root=str(project), session_id="sess-p03")
        rpc("worker_register", run_id=run["id"], name="w_wait", role="coder", status="waiting")
        rpc("worker_register", run_id=run["id"], name="w_work", role="coder", status="working", agent_id="/root/w_work")
        ws = mgr.workspace_create(run["id"], "w_work", copy_env=False)
        await asyncio.sleep(0)
        _drain_events(queue)

        archived = rpc("run_update", run_id=run["id"], status="archived", reason="partial finish")
        await asyncio.sleep(0)
        events = _drain_events(queue)

        assert archived["status"] == "archived"
        assert archived["metadata"]["close_reason"] == "partial finish"
        assert archived["stopped_workers"] == ["w_wait"]
        assert db.get_session_binding("sess-p03", run["id"])["is_primary"] is False
        assert db.get_worker_by_name(run["id"], "w_wait")["status"] == "stopped"
        assert db.get_worker_by_name(run["id"], "w_work")["status"] == "working"
        assert [w["name"] for w in archived["residuals"]["working_workers"]] == ["w_work"]
        assert archived["residuals"]["clean"] is False

        # workspace_discard MUST remain blocked while w_work is still working!
        check = mgr.workspace_discard_check(ws["id"])
        assert check["discardable"] is False
        assert "still recorded as working" in check["reason"]

        evt_names = [e["event"] for e in events]
        assert "worker_updated" in evt_names
        assert "run_updated" in evt_names
        assert "session_updated" in evt_names

        # After confirming host subagent ended, confirm_workers_stopped=True stops w_work too.
        with pytest.raises(ValueError, match="expected_working_workers"):
            rpc("run_update", run_id=run["id"], status="archived", confirm_workers_stopped=True)
        w = db.get_worker_by_name(run["id"], "w_work")
        confirmed = rpc("run_update", run_id=run["id"], status="archived", confirm_workers_stopped=True,
                        expected_working_workers={w["id"]: w["updated_at"]})
        await asyncio.sleep(0)
        events2 = _drain_events(queue)
        assert confirmed["stopped_workers"] == ["w_work"]
        assert db.get_worker_by_name(run["id"], "w_work")["status"] == "stopped"
        assert confirmed["residuals"]["working_workers"] == []
        assert any(e["event"] == "worker_updated" for e in events2)
        assert mgr.workspace_discard_check(ws["id"])["discardable"] is True

    asyncio.run(exercise())


def test_p0_3_force_resolve_controls_guard_and_audit(env):
    project, db, _mgr, _disp, bus, rpc = env

    async def exercise():
        _, queue = bus.subscribe()
        run = rpc("run_create", mode="boost", title="Dangling Ctrl", project_root=str(project), session_id="sess-ctl")
        w = rpc("worker_register", run_id=run["id"], name="coder_1", role="coder", status="working", agent_id="/root/c1")
        ctl = db.request_worker_control(w["id"], "stopped")

        # Without force_resolve_controls, archive fails.
        with pytest.raises(ValueError, match="Acknowledge pending controls"):
            rpc("run_update", run_id=run["id"], status="archived")

        # NEVER allowed for completed!
        with pytest.raises(ValueError, match="archived.*failed"):
            rpc("run_update", run_id=run["id"], status="completed", force_resolve_controls=True)
        assert db.list_worker_controls(run["id"])[0]["status"] == "pending"

        await asyncio.sleep(0)
        _drain_events(queue)

        # Allowed for archived with audit note.
        res = rpc(
            "run_update",
            run_id=run["id"],
            status="archived",
            force_resolve_controls=True,
            reason="subagent host crashed", expected_pending_control_ids=[ctl["id"]],
        )
        await asyncio.sleep(0)
        events = _drain_events(queue)

        assert res["status"] == "archived"
        ctrls = db.list_worker_controls(run["id"])
        assert len(ctrls) == 1
        assert ctrls[0]["id"] == ctl["id"]
        assert ctrls[0]["status"] == "failed"
        assert "subagent host crashed" in ctrls[0]["result"]
        assert ctrls[0]["resolved_at"] is not None
        assert res["resolved_controls"][0]["id"] == ctl["id"]
        assert any(e["event"] == "worker_control_updated" for e in events)

        # Also verify force_resolve_controls works for status="failed".
        run2 = rpc("run_create", mode="boost", title="Fail Ctrl", project_root=str(project), session_id="sess-ctl2")
        w2 = rpc("worker_register", run_id=run2["id"], name="coder_2", role="coder", status="working", agent_id="/root/c2")
        ctl2 = db.request_worker_control(w2["id"], "killed")
        res2 = rpc("run_update", run_id=run2["id"], status="failed", force_resolve_controls=True,
                   expected_pending_control_ids=[ctl2["id"]])
        assert res2["status"] == "failed"
        assert db.list_worker_controls(run2["id"])[0]["status"] == "failed"

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# P0-4: rpc_handlers wiring for board_post guard & dismiss_clarification
# ---------------------------------------------------------------------------


def test_p0_4_rpc_board_post_guard_and_dismiss_clarification_via_tool_advanced(env):
    project, db, _mgr, dispatcher, bus, rpc = env

    async def exercise():
        _, queue = bus.subscribe()
        run = rpc("run_create", mode="swarm", title="Clarify", project_root=str(project), session_id="sess-p04")
        rpc("worker_register", run_id=run["id"], name="coder_1", role="coder", agent_id="/root/coder_1")

        # Coordinator cannot post msg_type="human"
        with pytest.raises(ValueError, match="msg_type='info'"):
            rpc(
                "board_post",
                run_id=run["id"],
                sender="coordinator",
                sender_role="coordinator",
                msg_type="human",
                summary="Self note",
                body_md="Note without mention",
            )

        # Real human post without @mention enters needs_clarification
        posted = rpc(
            "board_post",
            run_id=run["id"],
            sender="human",
            sender_role="human",
            channel="human",
            msg_type="human",
            summary="Ambiguous guidance",
            body_md="Please double check",
        )
        status_before = rpc("board_status", run_id=run["id"], compact=True)
        assert status_before["native_actions"]["needs_clarification_count"] == 1

        await asyncio.sleep(0)
        _drain_events(queue)

        dismissed = dispatcher.dispatch(
            "tool_advanced",
            {
                "tool": "native_action_update",
                "arguments": {
                    "action": "dismiss_clarification",
                    "run_id": run["id"],
                    "source_id": str(posted["seq"]),
                    "reason": "Handled directly by coordinator",
                },
            },
        )
        await asyncio.sleep(0)
        events = _drain_events(queue)

        assert dismissed["status"] == "cancelled"
        assert dismissed["outcome"] == "dismissed"
        assert any(e["event"] == "native_action_updated" for e in events)
        status_after = rpc("board_status", run_id=run["id"], compact=True)
        assert status_after["native_actions"]["needs_clarification_count"] == 0

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# P0-5: workflow_closeout_run atomicity & awaiting_closeout fixes
# ---------------------------------------------------------------------------


def test_p0_5_closeout_requires_task_packet(env):
    project, _db, _mgr, _disp, _bus, rpc = env
    run = rpc("run_create", mode="boost", title="No Packet", project_root=str(project))
    with pytest.raises(WorkflowConflictError, match="Task packet is required before closeout"):
        rpc("workflow_closeout_run", run_id=run["id"])



@pytest.fixture
def ready_to_close(env, tmp_path):
    project, db, mgr, _, _, rpc = env
    run = rpc("run_create", mode="boost", title="Closeout", project_root=str(project), session_id="session")
    rid = run["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    step, ws = _complete_step_through_integrated_pass(rpc, project, tmp_path, rid)
    return rid, step, ws


def test_normal_closeout_preserves_live_workers_and_their_workspaces(env, ready_to_close):
    from orchestrator.workspace_mgr import WorkspaceCleanupGuardError
    _, db, mgr, _, _, rpc = env
    rid, _, merged = ready_to_close
    extra = mgr.workspace_create(rid, "extra")
    workers = [("extra", extra), ("inspector", merged)]
    for name, workspace in workers:
        rpc("worker_register", run_id=rid, name=name, role="coder", status="working", agent_id=f"/root/{name}",
            workspace_id=workspace["id"])
    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert set(result["stopped_workers"]) == {"coder_1", "verifier_1"}
    assert {w["name"] for w in result["residuals"]["working_workers"]} == {"extra", "inspector"}
    assert not result["residuals"]["clean"]
    assert not mgr.workspace_discard_check(extra["id"])["discardable"]
    assert not mgr.workspace_gc_safety(merged["id"])["safe_to_clean"]
    with pytest.raises(WorkspaceCleanupGuardError, match="inspector"):
        mgr.workspace_gc_cleanup(merged["id"])
    for name, workspace in workers:
        assert Path(workspace["path"]).is_dir()
        assert db.get_worker_by_name(rid, name)["status"] == "working"
        rpc("worker_status_update", run_id=rid, worker_name=name, status="stopped")
    assert mgr.workspace_discard_check(extra["id"])["discardable"]
    assert mgr.workspace_gc_cleanup(merged["id"])["cleaned"]


def test_unhandled_human_message_blocks_both_completion_paths(env, ready_to_close):
    _, db, _, _, _, rpc = env
    rid, step, ws = ready_to_close
    msg = rpc("board_post", run_id=rid, sender="human", msg_type="human", summary="Hold: new failing case")
    for tool, args in (("workflow_closeout_run", {}), ("run_update", {"status": "completed"})):
        with pytest.raises(WorkflowConflictError, match=f"human message #{msg['seq']}"):
            rpc(tool, run_id=rid, **args)
        assert db.get_run(rid)["status"] == "active"
        assert db.get_session_binding("session", rid)["is_primary"]
        assert WorkflowService(db).get_step(step["id"])["state"] == "integrated_review"
        assert Path(ws["path"]).is_dir()
    rpc("native_action_update", action="dismiss_clarification", run_id=rid,
        source_id=str(msg["seq"]), reason="Checked the failing case with the operator")
    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    assert ws["id"] in result["cleaned_workspaces"]
    with pytest.raises(WorkflowConflictError, match="not active"):
        rpc("board_post", run_id=rid, sender="human", msg_type="human", summary="Too late")


def test_p0_5_closeout_atomic_commit_survives_workspace_cleanup_permission_error(env, tmp_path, monkeypatch):
    project, db, mgr, _disp, _bus, rpc = env
    run = rpc("run_create", mode="boost", title="Closeout Lock", project_root=str(project), session_id="sess-close")
    run_id = run["id"]
    rpc(
        "task_packet_save",
        run_id=run_id,
        title="P",
        goal="G",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )
    step, ws = _complete_step_through_integrated_pass(rpc, project, tmp_path, run_id, create_workspace=True)
    assert ws is not None

    def failing_cleanup(workspace_id: str, force: bool = False):
        raise PermissionError(f"[WinError 32] Simulated lock on {workspace_id}")

    monkeypatch.setattr(mgr, "workspace_cleanup", failing_cleanup)
    closeout = rpc("workflow_closeout_run", run_id=run_id, summary="All verified")

    assert closeout["run"]["status"] == "completed"
    assert db.get_run(run_id)["status"] == "completed"
    assert db.get_session_binding("sess-close", run_id)["is_primary"] is False
    assert WorkflowService(db).get_step(step["id"])["state"] == "done"
    assert db.get_worker_by_name(run_id, "coder_1")["status"] == "stopped"
    assert db.get_worker_by_name(run_id, "verifier_1")["status"] == "stopped"
    assert closeout["cleaned_workspaces"] == []
    assert len(closeout["cleanup_warnings"]) == 1
    assert closeout["cleanup_warnings"][0]["workspace_id"] == ws["id"]
    assert "PermissionError" in closeout["cleanup_warnings"][0]["error"]
    assert closeout["residuals"]["workspaces"][0]["workspace_id"] == ws["id"]


def test_p0_5_awaiting_closeout_stopped_workers_and_uncovered_criteria_guidance(env, tmp_path):
    project, db, _mgr, _disp, _bus, rpc = env
    run = rpc("run_create", mode="boost", title="Stop Guidance", project_root=str(project), session_id="sess-await")
    run_id = run["id"]
    rpc(
        "task_packet_save",
        run_id=run_id,
        title="P",
        goal="G",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1", "AC-2"],
    )
    step, _ws = _complete_step_through_integrated_pass(rpc, project, tmp_path, run_id, step_key="s1", criterion="AC-1")
    wf = WorkflowService(db)
    s1 = wf.get_step(step["id"])
    wf.step_advance(s1["id"], "complete", s1["revision"])

    # All built steps are done, but AC-2 is uncovered -> awaiting_closeout MUST be False and guidance clear!
    stop_uncovered = rpc(
        "session_hook_check",
        session_id="sess-await",
        event_name="Stop",
        cwd=str(project),
        mark_stop_blocked=False,
    )
    assert stop_uncovered["awaiting_closeout"] is False
    assert stop_uncovered["should_block_stop"] is True
    assert "AC-2" in stop_uncovered["stop_reason"] or "未覆盖" in stop_uncovered["stop_reason"]
    assert "run_update" in stop_uncovered["stop_reason"]

    # Now update packet so AC-1 is the sole criterion and re-complete s1, then stop a completed worker.
    run2 = rpc(
        "run_create",
        mode="boost",
        title="Ready Closeout",
        project_root=str(project),
        session_id="sess-await-2",
    )
    r2_id = run2["id"]
    rpc(
        "task_packet_save",
        run_id=r2_id,
        title="P2",
        goal="G2",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )
    step2, _ws2 = _complete_step_through_integrated_pass(
        rpc, project, tmp_path, r2_id, step_key="s2", criterion="AC-1"
    )
    s2 = wf.get_step(step2["id"])
    wf.step_advance(s2["id"], "complete", s2["revision"])
    # Mark completed worker as stopped -> awaiting_closeout MUST NOT suppress closeout block!
    db.update_worker_status(run_id=r2_id, worker_name="coder_1", status="stopped")
    stop_closeout = rpc(
        "session_hook_check",
        session_id="sess-await-2",
        event_name="Stop",
        cwd=str(project),
        mark_stop_blocked=False,
    )
    assert stop_closeout["awaiting_closeout"] is True
    assert stop_closeout["should_block_stop"] is True
    assert "workflow_closeout_run" in stop_closeout["stop_reason"]

    # Pending control request MUST still suppress closeout blocking.
    v_worker = db.get_worker_by_name(r2_id, "verifier_1")
    assert v_worker is not None
    db.request_worker_control(v_worker["id"], "stopped")
    stop_ctrl = rpc(
        "session_hook_check",
        session_id="sess-await-2",
        event_name="Stop",
        cwd=str(project),
        mark_stop_blocked=False,
    )
    assert stop_ctrl["should_block_stop"] is False


# ---------------------------------------------------------------------------
# P0-6: 22 KB tool budget & skill doc coverage
# ---------------------------------------------------------------------------


def test_p0_6_tool_budget_and_docs():
    from skill_docs import reference_text, shared_text, skill_text

    assert "run_update" in ADVANCED_TOOL_NAMES
    core = get_mcp_tool_definitions("core")
    core_bytes = len(json.dumps(core, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    shared = shared_text()
    boost = skill_text("boost")
    total = core_bytes + len(shared.encode("utf-8")) + len(boost.encode("utf-8"))
    assert total <= 22_000, f"Budget exceeded: {total} > 22000"
    assert 'on_active_session_run="archive_previous"' in shared

    recovery = reference_text("transfers-and-recovery")
    for term in ("archive_previous", "confirm_workers_stopped", "force_resolve_controls", "dismiss_clarification"):
        assert term in recovery


# ---------------------------------------------------------------------------
# B5: Off-lock I/O for ensure_project, verifier_turn(prepare), prepare_dispatch
# ---------------------------------------------------------------------------


def test_b5_ensure_project_calls_codex_bridge_outside_transaction(env, monkeypatch):
    project, db, _mgr, _disp, _bus, rpc = env
    observed_depths: list[int] = []

    def spy_list_codex_projects():
        observed_depths.append(int(getattr(db._local, "tx_depth", 0)))
        return []

    monkeypatch.setattr(codex_bridge, "list_codex_projects", spy_list_codex_projects)
    db.ensure_project(project)
    db.create_run(mode="swarm", title="Direct", project_root=project)
    rpc("run_create", mode="swarm", title="RPC", project_root=str(project))
    assert observed_depths
    assert all(depth == 0 for depth in observed_depths), observed_depths


def test_b5_verifier_turn_prepare_off_lock_capture_and_cas_conflict(env, monkeypatch):
    project, db, _mgr, _disp, _bus, rpc = env
    run = rpc("run_create", mode="boost", title="B5 Verifier", project_root=str(project))
    run_id = run["id"]
    rpc(
        "task_packet_save",
        run_id=run_id,
        title="P",
        goal="G",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )
    prep = rpc(
        "workflow_prepare_dispatch",
        run_id=run_id,
        create_workspace=True,
        copy_env=False,
        owner="coder_1",
        task_name="coder_1",
        verifier="verifier_1",
        verifier_task_name="verifier_1",
        step_key="s1",
        criteria=["AC-1"],
        instruction="Do work",
    )
    _record_native(rpc, run_id, prep)
    step_id = prep["step"]["id"]
    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="accept")
    rpc("workflow_author_turn", run_id=run_id, step_id=step_id, message_id=prep["message_id"], phase="submit")
    req = rpc(
        "workflow_prepare_dispatch",
        run_id=run_id,
        step_id=step_id,
        dispatch_action="request_verify",
        task_name="verifier_1",
        instruction="Verify",
    )
    _record_native(rpc, run_id, req)

    real_capture = rpc_mod.capture_content
    depths: list[int] = []
    inject_cas_bump = {"enabled": False}

    def spy_capture(*args, **kwargs):
        depths.append(int(getattr(db._local, "tx_depth", 0)))
        res = real_capture(*args, **kwargs)
        if inject_cas_bump["enabled"]:
            with db.transaction() as conn:
                conn.execute("UPDATE workflow_steps SET revision = revision + 1 WHERE id = ?;", (step_id,))
        return res

    monkeypatch.setattr(rpc_mod, "capture_content", spy_capture)

    cmd = [
        {
            "id": "c1",
            "cwd": prep["workspace"]["path"],
            "timeout_sec": 10,
            "env_keys": [],
            "criteria": ["AC-1"],
            "argv": [sys.executable, "-c", "print('ok')"],
        }
    ]
    # 1) Normal prepare runs capture_content at tx_depth == 0.
    turn = rpc(
        "workflow_verifier_turn",
        run_id=run_id,
        step_id=step_id,
        message_id=req["message_id"],
        phase="prepare",
        scope="candidate",
        verification_commands=cmd,
    )
    assert depths == [0]
    assert Path(turn["artifact"]["manifest_path"]).exists()

    # 2) Concurrent step mutation during off-lock capture triggers CAS Conflict and unlinks manifest!
    manifests_dir = db.db_path.parent / "verification-manifests"
    before_manifests = set(manifests_dir.iterdir())
    inject_cas_bump["enabled"] = True
    with pytest.raises(WorkflowConflictError, match="changed during artifact capture"):
        rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step_id,
            message_id=req["message_id"],
            phase="prepare",
            scope="candidate",
            verification_commands=cmd,
        )
    assert set(manifests_dir.iterdir()) == before_manifests


def test_b5_prepare_dispatch_prepares_workspace_outside_tx_and_cleans_on_failure(env, monkeypatch):
    project, db, mgr, _disp, _bus, rpc = env
    run = rpc("run_create", mode="boost", title="B5 Dispatch", project_root=str(project))
    run_id = run["id"]
    rpc(
        "task_packet_save",
        run_id=run_id,
        title="P",
        goal="G",
        file_ownership={"coder_1": ["app.py"]},
        acceptance_criteria=["AC-1"],
    )

    depths: list[int] = []
    real_prepare = mgr.prepare_workspace_checkout

    def spy_prepare(*args, **kwargs):
        depths.append(int(getattr(db._local, "tx_depth", 0)))
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(mgr, "prepare_workspace_checkout", spy_prepare)

    # Trigger an in-transaction failure (invalid/missing criterion) after prepare_workspace_checkout succeeds.
    with pytest.raises(ValueError, match="frozen task packet"):
        rpc(
            "workflow_prepare_dispatch",
            run_id=run_id,
            create_workspace=True,
            copy_env=False,
            owner="coder_1",
            task_name="coder_1",
            verifier="verifier_1",
            step_key="bad-step",
            criteria=["NONEXISTENT-CRITERION"],
            instruction="Should fail in tx",
        )
    assert depths == [0]
    assert db.list_workspaces(run_id=run_id) == []
    assert not (project / WORKSPACES_DIRNAME).exists()


# ---------------------------------------------------------------------------
# B6: save_task_packet retains checkpoint["source_root"]
# ---------------------------------------------------------------------------


def test_b6_save_task_packet_retains_source_root_and_admission_fallback(env, legacy_inline_writes):
    project, db, _mgr, _disp, _bus, rpc = env
    slice_dir = project / "subslice"
    slice_dir.mkdir()
    run = rpc(
        "run_create",
        mode="boost",
        title="B6 Source Root",
        project_root=str(project),
        execution_root=str(slice_dir),
    )
    run_id = run["id"]
    rpc(
        "task_packet_save",
        run_id=run_id,
        title="v1",
        goal="g1",
        file_ownership={"a": ["a.py"], "b": ["b.py"]},
        acceptance_criteria=["AC-A", "AC-B"],
    )
    rpc("worker_register", run_id=run_id, name="a", role="coder", agent_id="/root/a")
    rpc("worker_register", run_id=run_id, name="b", role="coder", agent_id="/root/b")
    rpc("worker_register", run_id=run_id, name="v", role="verifier", agent_id="/root/v")
    wf = WorkflowService(db)
    s_top = wf.step_save(run_id, "step-top", "a", "v", criteria=["AC-A"])
    s_adm = wf.step_save(run_id, "step-adm", "b", "v", criteria=["AC-B"])

    with db.transaction() as conn:
        cp_top = json.loads(conn.execute("SELECT checkpoint_json FROM workflow_steps WHERE id=?;", (s_top["id"],)).fetchone()[0])
        cp_top["source_root"] = str(slice_dir)
        conn.execute("UPDATE workflow_steps SET checkpoint_json=? WHERE id=?;", (json.dumps(cp_top), s_top["id"]))

        cp_adm = json.loads(conn.execute("SELECT checkpoint_json FROM workflow_steps WHERE id=?;", (s_adm["id"],)).fetchone()[0])
        cp_adm.pop("source_root", None)
        cp_adm["admission"] = {"source_root": str(slice_dir)}
        conn.execute("UPDATE workflow_steps SET checkpoint_json=? WHERE id=?;", (json.dumps(cp_adm), s_adm["id"]))

    # Save packet v2 -> both steps MUST retain source_root!
    db.save_task_packet(
        run_id,
        title="v2",
        goal="g2",
        file_ownership={"a": ["a.py"], "b": ["b.py"]},
        acceptance_criteria=["AC-A", "AC-B"],
    )
    assert wf.get_step(s_top["id"])["checkpoint"].get("source_root") == str(slice_dir)
    assert wf.get_step(s_adm["id"])["checkpoint"].get("source_root") == str(slice_dir)


# ---------------------------------------------------------------------------
# B8: Strip giant manifests on SSE/RPC & emit workflow_updated on workspace_merge
# ---------------------------------------------------------------------------


def test_b8_strip_manifests_and_merge_emits_workflow_updated(env, tmp_path):
    project, db, _mgr, _disp, bus, rpc = env

    async def exercise():
        _, queue = bus.subscribe()
        run = rpc("run_create", mode="boost", title="B8 Compact", project_root=str(project))
        run_id = run["id"]
        rpc(
            "task_packet_save",
            run_id=run_id,
            title="P",
            goal="G",
            file_ownership={"coder_1": ["app.py"]},
            acceptance_criteria=["AC-1"],
        )
        rpc("worker_register", run_id=run_id, name="coder_1", role="coder", agent_id="/root/coder_1")
        rpc("worker_register", run_id=run_id, name="verifier_1", role="verifier", agent_id="/root/verifier_1")

        # 1) workspace_create keeps snapshot_manifest.project_root on RPC, strips on SSE!
        await asyncio.sleep(0)
        _drain_events(queue)
        ws = rpc("workspace_create", run_id=run_id, worker_name="coder_1", copy_env=False)
        await asyncio.sleep(0)
        ws_evts = [e for e in _drain_events(queue) if e["event"] == "workspace_updated"]
        assert ws["snapshot_manifest"]["project_root"] == str(project)
        assert ws_evts and "snapshot_manifest" not in ws_evts[-1]["data"]["workspace"]

        # 2) workflow_step_save / workflow_step_advance strip base_manifest on RPC & SSE!
        step = rpc(
            "workflow_step_save",
            run_id=run_id,
            step_key="s1",
            owner="coder_1",
            verifier="verifier_1",
            workspace_id=ws["id"],
            criteria=["AC-1"],
        )
        dispatched = rpc(
            "workflow_step_advance",
            step_id=step["id"],
            action="dispatch",
            expected_revision=step["revision"],
        )
        await asyncio.sleep(0)
        wf_evts = [e for e in _drain_events(queue) if e["event"] == "workflow_updated"]
        assert "base_manifest" not in dispatched["checkpoint"].get("admission", {})
        assert dispatched["checkpoint"]["admission"]["base_manifest_file_count"] >= 1
        assert wf_evts
        assert "base_manifest" not in wf_evts[-1]["data"]["step"]["checkpoint"].get("admission", {})

        # Advance through candidate PASS -> workspace_merge -> verify workflow_updated SSE & compact workspace SSE!
        accepted = rpc("workflow_step_advance", step_id=step["id"], action="accept", expected_revision=dispatched["revision"])
        (Path(ws["path"]) / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        rpc("workflow_step_advance", step_id=step["id"], action="submit", expected_revision=accepted["revision"])
        turn = rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step["id"],
            phase="prepare",
            scope="candidate",
            env_profile="windows_minimal_py" if os.name == "nt" else "posix_minimal_py",
            verification_commands=[
                {
                    "id": "cand",
                    "cwd": ws["path"],
                    "timeout_sec": 15,
                    "criteria": ["AC-1"],
                    "argv": [sys.executable, "-c", "from pathlib import Path; assert 'VALUE = 2' in Path('app.py').read_text()"],
                }
            ],
        )
        out_cand = tmp_path / "b8-cand"
        collect(Path(turn["artifact"]["manifest_path"]), out_cand)
        rpc(
            "workflow_verifier_turn",
            run_id=run_id,
            step_id=step["id"],
            phase="record",
            artifact_id=turn["artifact"]["id"],
            verdict="PASS",
            receipt_files=[str(out_cand / "receipt.json")],
        )

        await asyncio.sleep(0)
        _drain_events(queue)
        rpc("workspace_merge", workspace_id=ws["id"])
        await asyncio.sleep(0)
        merge_evts = _drain_events(queue)
        ws_upd = [e for e in merge_evts if e["event"] == "workspace_updated"]
        wf_upd = [e for e in merge_evts if e["event"] == "workflow_updated"]
        assert ws_upd and "snapshot_manifest" not in ws_upd[-1]["data"]["workspace"]
        assert wf_upd and wf_upd[-1]["data"]["step"]["state"] == "integrated_review"
        assert "merge_history" not in wf_upd[-1]["data"]["step"]["checkpoint"]

        # 3) workspace_cleanup & workspace_discard strip SSE manifests.
        rpc("run_update", run_id=run_id, status="archived")
        await asyncio.sleep(0)
        _drain_events(queue)
        rpc("workspace_cleanup", workspace_id=ws["id"])
        await asyncio.sleep(0)
        clean_evts = [e for e in _drain_events(queue) if e["event"] == "workspace_updated"]
        assert clean_evts and "snapshot_manifest" not in clean_evts[-1]["data"]["workspace"]

        # Unmerged workspace_discard SSE stripping
        run2 = rpc("run_create", mode="swarm", title="B8 Discard", project_root=str(project))
        ws2 = rpc("workspace_create", run_id=run2["id"], worker_name="idle", copy_env=False)
        rpc("run_update", run_id=run2["id"], status="archived")
        await asyncio.sleep(0)
        _drain_events(queue)
        rpc("workspace_discard", workspace_id=ws2["id"], reason="unused")
        await asyncio.sleep(0)
        disc_evts = [e for e in _drain_events(queue) if e["event"] == "workspace_updated"]
        assert disc_evts and "snapshot_manifest" not in disc_evts[-1]["data"]["workspace"]

    asyncio.run(exercise())


# ---------------------------------------------------------------------------
# B13: update_worker_heartbeat reports actual status dynamically
# ---------------------------------------------------------------------------


def test_b13_update_worker_heartbeat_error_text_matches_actual_status(env):
    project, db, _mgr, _disp, _bus, rpc = env
    run = rpc("run_create", mode="swarm", title="B13", project_root=str(project))
    w_stop = rpc("worker_register", run_id=run["id"], name="stopped_w", role="coder", status="stopped")
    w_kill = rpc("worker_register", run_id=run["id"], name="killed_w", role="coder", status="killed")

    with pytest.raises(ValueError, match="Cannot record heartbeat for stopped worker 'stopped_w'"):
        db.update_worker_heartbeat(worker_id=w_stop["id"])
    with pytest.raises(ValueError, match="Cannot record heartbeat for killed worker 'killed_w'"):
        db.update_worker_heartbeat(worker_id=w_kill["id"])
