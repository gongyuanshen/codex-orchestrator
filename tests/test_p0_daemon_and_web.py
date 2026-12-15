"""Tests for P0-6 (run closeout endpoint & web UI), B2-UI, B5, B8, B11, and B12."""

from __future__ import annotations

import asyncio
import json
import subprocess
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from orchestrator import daemon as daemon_mod
from orchestrator import gc as storage_gc
from orchestrator.config import Settings
from orchestrator.daemon import create_app
from orchestrator.db import Database
from orchestrator.workspace_mgr import WorkspaceManager
from test_dashboard_behavior import APP, run_dashboard

WEB_DIR = APP.parent
INDEX_HTML = WEB_DIR / "index.html"
STYLES_CSS = WEB_DIR / "styles.css"


def _make_app(tmp_path: Path, *, start_gc: bool = False, gc_interval_sec: float = 3600.0):
    settings = Settings(
        data_dir=tmp_path / "data",
        port_range=(29400, 29499),
    )
    app = create_app(
        settings,
        start_watchdog=False,
        start_gc=start_gc,
        gc_interval_sec=gc_interval_sec,
        manage_pid_file=False,
        codex_watch_interval_sec=0.0,
    )
    return settings, app


# ---------------------------------------------------------------------------
# P0-6: POST /api/runs/{run_id}/status validation, delegation, & response
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"status": "completed", "confirm": True},
        {"status": "active", "confirm": True},
        {"status": "unknown", "confirm": True},
        {"status": 123, "confirm": True},
        {"status": "archived"},
        {"status": "archived", "confirm": False},
        {"status": "archived", "confirm": "true"},
        {"status": "failed", "confirm": True, "reason": 42},
        {"status": "archived", "confirm": True, "force_resolve_controls": "yes"},
        {"status": "archived", "confirm": True, "confirm_workers_stopped": 1},
    ],
)
def test_api_run_status_rejects_invalid_inputs_with_400(tmp_path: Path, payload: dict[str, Any]) -> None:
    _, app = _make_app(tmp_path)
    project = tmp_path / "proj"
    project.mkdir()
    with TestClient(app) as client:
        run = app.state.db.create_run(mode="swarm", title="Validation Run", project_root=project, is_git=False)
        resp = client.post(f"/api/runs/{run['id']}/status", json=payload)
        assert resp.status_code == 400, resp.text
        data = resp.json()
        assert data["ok"] is False
        assert data["error_type"] == "ValueError"
        # Run status must remain unchanged
        assert app.state.db.get_run(run["id"])["status"] == "active"


def test_api_run_status_returns_404_for_missing_run(tmp_path: Path) -> None:
    _, app = _make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.post(
            "/api/runs/run_nonexistent_404/status",
            json={"status": "archived", "confirm": True},
        )
        assert resp.status_code == 404, resp.text
        assert resp.json()["error_type"] == "NotFoundError"


def test_api_run_status_delegates_parameters_and_returns_run_and_residuals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, app = _make_app(tmp_path)
    project = tmp_path / "proj"
    project.mkdir()
    with TestClient(app) as client:
        run = app.state.db.create_run(mode="boost", title="Delegate Run", project_root=project, is_git=False)
        captured: list[tuple[str, dict[str, Any]]] = []

        def fake_dispatch(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            captured.append((tool_name, dict(arguments)))
            updated = app.state.db.update_run(arguments["run_id"], status=arguments["status"])
            return {
                **updated,
                "cli_executables": {},
                "stopped_workers": ["coder-waiting"],
                "resolved_controls": [{"id": "ctrl_1", "status": "failed"}],
                "residuals": {
                    "workspaces": [{"workspace_id": "ws_1", "status": "active"}],
                    "native_actions": [],
                    "working_workers": [{"worker_id": "w_1", "name": "coder-live", "status": "working"}],
                    "clean": False,
                },
            }

        # The endpoint delegates to run_update through the active-only manual-close entry point.
        monkeypatch.setattr(app.state.dispatcher, "close_active_run", lambda arguments: fake_dispatch("run_update", arguments))

        resp = client.post(
            f"/api/runs/{run['id']}/status",
            json={
                "status": "archived",
                "confirm": True,
                "reason": "  Replaced by next round  ",
                "expected_working_workers": {"w_1": 2.0}, "expected_pending_control_ids": ["ctrl_1"],
                "force_resolve_controls": True,
                "confirm_workers_stopped": True,
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["run"]["id"] == run["id"]
        assert body["run"]["status"] == "archived"
        assert body["stopped_workers"] == ["coder-waiting"]
        assert body["resolved_controls"] == [{"id": "ctrl_1", "status": "failed"}]
        assert body["residuals"]["workspaces"] == [{"workspace_id": "ws_1", "status": "active"}]
        assert body["residuals"]["working_workers"] == [{"worker_id": "w_1", "name": "coder-live", "status": "working"}]
        assert captured == [
            (
                "run_update",
                {
                    "run_id": run["id"],
                    "status": "archived",
                    "reason": "Replaced by next round",
                    "expected_working_workers": {"w_1": 2.0}, "expected_pending_control_ids": ["ctrl_1"],
                    "force_resolve_controls": True,
                    "confirm_workers_stopped": True,
                },
            )
        ]

        # Test failed status with omitted optional fields
        run2 = app.state.db.create_run(mode="swarm", title="Fail Run", project_root=project, is_git=False)
        captured.clear()
        resp2 = client.post(
            f"/api/runs/{run2['id']}/status",
            json={"status": "failed", "confirm": True, "reason": "   "},
        )
        assert resp2.status_code == 200, resp2.text
        assert resp2.json()["run"]["status"] == "failed"
        assert captured == [
            (
                "run_update",
                {
                    "run_id": run2["id"],
                    "status": "failed",
                    "force_resolve_controls": False,
                    "confirm_workers_stopped": False,
                },
            )
        ]


def test_api_run_status_end_to_end_real_run_update(tmp_path: Path) -> None:
    """Real integration check against rpc_handlers.run_update + db.update_run."""
    _, app = _make_app(tmp_path)
    project = tmp_path / "proj_e2e"
    project.mkdir()
    (project / "main.py").write_text("print('hi')\n", encoding="utf-8")

    with TestClient(app) as client:
        db: Database = app.state.db
        ws_mgr: WorkspaceManager = app.state.workspace_mgr

        run = db.create_run(
            mode="swarm",
            title="Live Closeout Run",
            project_root=project,
            is_git=False,
            session_id="sess-e2e-1",
        )
        ws = ws_mgr.workspace_create(run["id"], "coder-live", copy_env=False)
        w_live = db.upsert_worker(run["id"], "coder-live", role="coder", status="working", agent_id="/root/coder-live")
        w_wait = db.upsert_worker(run["id"], "helper-wait", role="verifier", status="waiting", agent_id="/root/helper")

        # Archive without confirm_workers_stopped: waiting worker stopped, working worker preserved!
        resp = client.post(
            f"/api/runs/{run['id']}/status",
            json={"status": "archived", "confirm": True, "reason": "Manual dashboard archive"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["run"]["status"] == "archived"
        assert db.get_worker(w_wait["id"])["status"] == "stopped"
        assert db.get_worker(w_live["id"])["status"] == "working"
        assert Path(ws["path"]).is_dir()
        assert any(item["workspace_id"] == ws["id"] for item in data["residuals"]["workspaces"])
        if "working_workers" in data["residuals"]:
            assert any(item["name"] == "coder-live" for item in data["residuals"]["working_workers"])

        # Second run with pending control + working worker + explicit flags
        run2 = db.create_run(
            mode="teamwork",
            title="Force Resolve Run",
            project_root=project,
            is_git=False,
            session_id="sess-e2e-2",
        )
        w2 = db.upsert_worker(run2["id"], "coder-2", role="coder", status="working", agent_id="/root/coder-2")
        ctrl = db.request_worker_control(w2["id"], "stopped")

        # Without force_resolve_controls, pending control blocks closing the run
        blocked = client.post(
            f"/api/runs/{run2['id']}/status",
            json={"status": "failed", "confirm": True},
        )
        assert blocked.status_code in {400, 409}, blocked.text

        # With force_resolve_controls=True and confirm_workers_stopped=True, closeout succeeds
        forced = client.post(
            f"/api/runs/{run2['id']}/status",
            json={
                "status": "failed",
                "confirm": True,
                "reason": "Host agent disconnected",
                "expected_working_workers": {w2["id"]: db.get_worker(w2["id"])["updated_at"]},
                "expected_pending_control_ids": [ctrl["id"]],
                "force_resolve_controls": True,
                "confirm_workers_stopped": True,
            },
        )
        assert forced.status_code == 200, forced.text
        fdata = forced.json()
        assert fdata["ok"] is True
        assert fdata["run"]["status"] == "failed"
        assert db.get_worker(w2["id"])["status"] == "stopped"
        controls_after = db.list_worker_controls(run2["id"])
        ctrl_after = next(c for c in controls_after if c["id"] == ctrl["id"])
        assert ctrl_after["status"] == "failed"


# ---------------------------------------------------------------------------
# B12: api_sessions sorts group["runs"] BEFORE sorting sessions
# ---------------------------------------------------------------------------



@pytest.mark.parametrize("change", ["new_worker", "same_worker_new_turn", "new_control"])
def test_manual_closeout_confirmation_is_bound_to_reviewed_snapshot(tmp_path, change):
    _, app = _make_app(tmp_path)
    with TestClient(app) as client:
        db = app.state.db
        run = db.create_run(mode="swarm", title="Confirm", project_root=tmp_path)
        rid = run["id"]
        a = db.upsert_worker(rid, "a", role="coder", status="working", agent_id="/root/a")
        b = db.upsert_worker(rid, "b", role="coder", status="waiting", agent_id="/root/b")
        control_target = b if change == "same_worker_new_turn" else a
        c = db.request_worker_control(control_target["id"], "stopped")

        def confirmation():
            snap = client.get(f"/api/runs/{rid}/snapshot").json()
            return dict(status="archived", confirm=True, confirm_workers_stopped=True, force_resolve_controls=True,
                        expected_working_workers={w["id"]: w["updated_at"] for w in snap["workers"] if w["status"] == "working"},
                        expected_pending_control_ids=[ctrl["id"] for ctrl in snap["control_requests"] if ctrl["status"] == "pending"])
        before = confirmation()
        if change == "new_worker":
            db.update_worker_status(worker_id=b["id"], status="working")
        elif change == "same_worker_new_turn":
            db.update_worker_status(worker_id=a["id"], status="waiting")
            db.update_worker_status(worker_id=a["id"], status="working", current_task="new turn")
        else:
            db.request_worker_control(b["id"], "killed")
        url = f"/api/runs/{rid}/status"
        blocked = client.post(url, json=before)
        assert blocked.status_code == 409, blocked.text
        assert db.get_run(rid)["status"] == "active"
        assert db.get_worker(a["id"])["status"] == "working"
        assert all(ctrl["status"] == "pending" for ctrl in db.list_worker_controls(rid))
        refreshed = confirmation()
        assert refreshed != before
        result = client.post(url, json=refreshed)
        assert result.status_code == 200, result.text
        assert db.get_worker(a["id"])["status"] == "stopped"
        assert c["id"] in [ctrl["id"] for ctrl in result.json()["resolved_controls"]]


def test_api_sessions_sorts_runs_before_sorting_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    _, app = _make_app(tmp_path)
    project = tmp_path / "proj_b12"
    project.mkdir()

    with TestClient(app) as client:
        db: Database = app.state.db
        r_a1 = db.create_run(mode="swarm", title="A1", project_root=project, is_git=False, session_id="sess-A")
        r_a2 = db.create_run(mode="swarm", title="A2", project_root=project, is_git=False, session_id="sess-A")
        r_b1 = db.create_run(mode="swarm", title="B1", project_root=project, is_git=False, session_id="sess-B")
        r_c1 = db.create_run(mode="swarm", title="C1", project_root=project, is_git=False, session_id="sess-C")
        db.update_run(r_c1["id"], status="archived")

        with db.transaction() as conn:
            conn.execute("UPDATE runs SET updated_at = 100.0 WHERE id = ?", (r_a1["id"],))
            conn.execute("UPDATE runs SET updated_at = 300.0 WHERE id = ?", (r_a2["id"],))
            conn.execute("UPDATE runs SET updated_at = 200.0 WHERE id = ?", (r_b1["id"],))
            conn.execute("UPDATE runs SET updated_at = 999.0 WHERE id = ?", (r_c1["id"],))

        # Force list_runs to return older run first (r_a1 before r_a2) so pre-sort group["runs"][0] would be stale (100.0).
        real_list_runs = db.list_runs

        def reversed_list_runs(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return list(reversed(real_list_runs(*args, **kwargs)))

        monkeypatch.setattr(db, "list_runs", reversed_list_runs)

        resp = client.get("/api/sessions")
        assert resp.status_code == 200, resp.text
        sessions = resp.json()["sessions"]
        # sess-A has newest run at 300.0 (> sess-B at 200.0); sess-C is inactive so last despite 999.0.
        assert [s["session_id"] for s in sessions] == ["sess-A", "sess-B", "sess-C"]
        assert [r["id"] for r in sessions[0]["runs"]] == [r_a2["id"], r_a1["id"]]


def _dashboard_rpc(client: TestClient, tool: str, /, **arguments):
    response = client.post("/api/rpc", json={"tool": tool, "arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_swarm_snapshot_tracks_real_rework_and_separate_final_gate(tmp_path):
    from test_v105_run_final_gate import (
        _check, _complete, _deliver_and_merge, _record_native, _request_final, _turn, _verify_step,
    )

    project = tmp_path / "project"
    project.mkdir()
    (project / "alpha.txt").write_text("alpha baseline", encoding="utf-8")
    (project / "beta.txt").write_text("beta baseline", encoding="utf-8")
    _, app = _make_app(tmp_path)
    with TestClient(app) as client:
        db = app.state.db

        rpc = partial(_dashboard_rpc, client)

        rid = rpc("run_create", mode="swarm", title="Release", project_root=str(project))["id"]

        def snapshot():
            response = client.get(f"/api/runs/{rid}/snapshot")
            assert response.status_code == 200, response.text
            return response.json()

        assert snapshot()["task_packet"] is None
        rpc("task_packet_save", run_id=rid, title="Release", goal="Deliver Alpha and Beta",
            file_ownership={"alpha": ["alpha.txt"], "beta": ["beta.txt"]},
            acceptance_criteria=["AC-A", "AC-B"])
        alpha, _ = _deliver_and_merge(rpc, tmp_path, rid, key="alpha", owner="alpha",
                                      verifier="reviewer_a", criterion="AC-A", filename="alpha.txt",
                                      content="alpha accepted")
        _complete(rpc, db, alpha["id"])

        beta = rpc("workflow_prepare_dispatch", run_id=rid, create_workspace=True, copy_env=False,
                   owner="beta", task_name="beta", verifier="reviewer_b", verifier_task_name="reviewer_b",
                   step_key="beta", criteria=["AC-B"], instruction="Deliver Beta")
        sid, workspace = beta["step"]["id"], beta["workspace"]
        # This is the persisted host boundary; the actual verifier subprocess and merges are not stubbed.
        _record_native(rpc, rid, beta)
        rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=beta["message_id"], phase="accept")
        cwd = Path(workspace["path"])
        (cwd / "beta.txt").write_text("beta broken", encoding="utf-8")
        rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=beta["message_id"], phase="submit",
            summary="First Beta delivery")
        review = rpc("workflow_prepare_dispatch", run_id=rid, step_id=sid, dispatch_action="request_verify",
                     task_name="reviewer_b", instruction="Review Beta")
        _record_native(rpc, rid, review)
        before = snapshot()
        assert before["run"]["status"] == "active"
        assert before["task_packet"]["goal"] == "Deliver Alpha and Beta"
        assert {s["state"] for s in before["workflow"]["steps"]} == {"done", "candidate_review"}
        failed = _turn(rpc, tmp_path, rid, sid, review["message_id"], scope="candidate",
                       commands=[_check("AC-B", "beta.txt", "beta repaired", cwd, "beta-fail")],
                       verdict="FAIL", tag="beta-fail")
        fail_id = failed["verification"]["id"]
        facts = snapshot()
        step = next(s for s in facts["workflow"]["steps"] if s["id"] == sid)
        assert (step["state"], step["owner"], step["owner_agent_id"], step["attempt"]) == (
            "rework", "beta", "/root/beta", 0,
        )
        assert any(c["step_id"] == sid and c["state"] == "rework" and c["owner"] == "beta"
                   for c in facts["progress_status"]["potential_candidates"])
        fail_record = next(v for v in facts["workflow"]["verifications"] if v["id"] == fail_id)
        assert (fail_record["step_id"], fail_record["attempt"], fail_record["verdict"]) == (sid, 0, "FAIL")
        assert any(a["id"] == fail_record["artifact_id"] and a["step_id"] == sid and a["scope"] == "candidate"
                   for a in facts["workflow"]["artifacts"])

        rework = rpc("workflow_prepare_dispatch", run_id=rid, step_id=sid, dispatch_action="start_rework",
                     instruction="Repair Beta", observation={"state": "idle", "evidence": "Test host observation"})
        assert rework["action_type"] == "followup_task" and rework["target_agent_path"] == "/root/beta"
        _record_native(rpc, rid, rework)
        rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=rework["message_id"], phase="accept")
        (cwd / "beta.txt").write_text("beta repaired", encoding="utf-8")
        rpc("workflow_author_turn", run_id=rid, step_id=sid, message_id=rework["message_id"], phase="submit",
            summary="Same author repaired Beta")
        passed = _verify_step(rpc, tmp_path, rid, sid, scope="candidate", cwd=cwd, verifier="reviewer_b",
                              criterion="AC-B", filename="beta.txt", expected="beta repaired", tag="beta-pass")
        candidate_pass = snapshot()
        assert candidate_pass["run"]["status"] == "active"
        assert next(s for s in candidate_pass["workflow"]["steps"] if s["id"] == sid)["state"] == "ready_to_merge"
        assert (passed["verification"]["attempt"], passed["verification"]["verdict"]) == (1, "PASS")
        assert {(v["id"], v["attempt"], v["verdict"]) for v in candidate_pass["workflow"]["verifications"]
                if v["step_id"] == sid} == {(fail_id, 0, "FAIL"), (passed["verification"]["id"], 1, "PASS")}

        assert rpc("workspace_merge", workspace_id=workspace["id"])["merged"]
        _complete(rpc, db, sid)
        business_done = snapshot()
        assert {(s["id"], s["state"]) for s in business_done["workflow"]["steps"]} == {
            (alpha["id"], "done"), (sid, "done"),
        }
        assert business_done["run"]["metadata"]["integration_gate"] == "run_final"
        assert business_done["run"]["status"] == "active"
        blocked = client.post("/api/rpc", json={"tool": "workflow_closeout_run", "arguments": {"run_id": rid}})
        assert blocked.status_code == 409 and "request_final_verify" in blocked.text

        final = _request_final(rpc, rid, verifier="reviewer_a")
        final_id = final["step"]["id"]
        final_step = next(s for s in snapshot()["workflow"]["steps"] if s["id"] == final_id)
        assert final_step["kind"] == "integration" and final_step["state"] == "integrated_review"
        assert set(final_step["dependencies"]) == {alpha["id"], sid}
        result = _turn(rpc, tmp_path, rid, final_id, final["message_id"], scope="integrated",
                       commands=[_check("AC-A", "alpha.txt", "alpha accepted", project, "integrated"),
                                 _check("AC-B", "beta.txt", "beta repaired", project, "integrated")],
                       tag="integrated")
        integrated = snapshot()
        assert any(v["id"] == result["verification"]["id"] and v["step_id"] == final_id and v["verdict"] == "PASS"
                   for v in integrated["workflow"]["verifications"])
        assert integrated["run"]["status"] == "active"
        assert rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"
        closed = snapshot()
        assert closed["run"]["status"] == "completed"
        assert {s["state"] for s in closed["workflow"]["steps"]} == {"done"}


def test_swarm_snapshot_and_archive_keep_native_stop_failure_evidence(tmp_path):
    _, app = _make_app(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    with TestClient(app) as client:
        db = app.state.db

        rpc = partial(_dashboard_rpc, client)

        rid = rpc("run_create", mode="swarm", title="Failed Stop", project_root=str(project))["id"]
        rpc("task_packet_save", run_id=rid, title="Failed Stop", goal="Observe closeout", acceptance_criteria=["AC"])
        worker = db.upsert_worker(rid, "beta", role="coder", status="working", agent_id="/root/beta")
        control = db.request_worker_control(worker["id"], "stopped")
        item = next(a for a in rpc("board_status", run_id=rid)["native_actions"]["next_actions"]
                    if a["source_id"] == control["id"])
        claim = rpc("native_action_update", action="claim", **{key: item[key] for key in
                    ("run_id", "source_type", "source_id", "recipient", "action_type", "source_digest")})
        begun = rpc("native_action_update", action="begin", action_id=claim["action_id"],
                    expected_revision=claim["revision"], claim_token=claim["claim_token"])
        failure = rpc("native_action_record_call", run_id=rid, action_id=begun["action_id"], outcome="failed",
                      expected_revision=begun["revision"], claim_token=claim["claim_token"],
                      raw_response={"error": "Host stop failed"})
        rpc("worker_control_ack", request_id=control["id"], outcome="failed", result="Host stop failed")

        def assert_snapshot(status):
            response = client.get(f"/api/runs/{rid}/snapshot")
            assert response.status_code == 200, response.text
            snap = response.json()
            assert snap["run"]["status"] == status
            assert any(b["kind"] == "native_failure" and b["action_id"] == failure["action_id"]
                       and b["recipient"] == "beta" for b in snap["progress_status"]["blockers"])
            assert any(a["action_id"] == failure["action_id"]
                       for a in snap["resume_context"]["unresolved"]["native_actions"])

        assert_snapshot("active")
        blocked = client.post("/api/rpc", json={"tool": "workflow_closeout_run", "arguments": {"run_id": rid}})
        assert blocked.status_code == 409 and failure["action_id"] in blocked.text
        archive = client.post(f"/api/runs/{rid}/status", json={"status": "archived", "confirm": True})
        assert archive.status_code == 200, archive.text
        assert failure["action_id"] in {a["action_id"] for a in archive.json()["residuals"]["native_actions"]}
        assert_snapshot("archived")


def test_swarm_snapshot_separates_waiting_dependency_and_host_observation(tmp_path):
    from test_v105_run_final_gate import _record_native

    project = tmp_path / "project"
    project.mkdir()
    _, app = _make_app(tmp_path)
    with TestClient(app) as client:
        db = app.state.db
        rpc = partial(_dashboard_rpc, client)
        rid = rpc("run_create", mode="swarm", title="Release", project_root=str(project))["id"]

        def snapshot():
            response = client.get(f"/api/runs/{rid}/snapshot")
            assert response.status_code == 200, response.text
            return response.json()

        rpc("task_packet_save", run_id=rid, title="Release", goal="Release sequentially",
            file_ownership={"alpha": ["alpha.txt"], "beta": ["beta.txt"]},
            acceptance_criteria=["AC-A", "AC-B"])
        alpha = rpc("workflow_prepare_dispatch", run_id=rid, create_workspace=True, copy_env=False,
                    owner="alpha", task_name="alpha", verifier="reviewer", verifier_task_name="reviewer",
                    step_key="alpha", criteria=["AC-A"], instruction="Deliver Alpha")
        aid = alpha["step"]["id"]
        _record_native(rpc, rid, alpha)
        accepted = rpc("workflow_author_turn", run_id=rid, step_id=aid, message_id=alpha["message_id"], phase="accept")
        beta = rpc("worker_register", run_id=rid, name="beta", role="coder", task_name="beta")
        waiting = snapshot()
        assert waiting["progress_status"]["classification"] == "normal_wait"
        assert next(w for w in waiting["workers"] if w["id"] == beta["id"])["status"] == "waiting"
        assert not waiting["stalled_workers"]

        dependent = rpc("workflow_step_save", run_id=rid, step_key="beta", owner="beta", verifier="reviewer",
                        criteria=["AC-B"], dependencies=[aid])
        facts = snapshot()["progress_status"]
        assert facts["classification"] == "dependency_wait"
        assert facts["dependency_waits"] == [{"step_id": dependent["id"], "dependencies": [aid]}]
        assert not facts["blockers"]

        with db.transaction() as conn:
            conn.execute("UPDATE workers SET last_heartbeat_at=1 WHERE run_id=? AND name='alpha'", (rid,))
        expired = snapshot()
        facts = expired["progress_status"]
        assert facts["classification"] == "host_unknown"
        assert [b["kind"] for b in facts["blockers"]] == ["observe_host"]
        assert next(w for w in expired["workers"] if w["name"] == "alpha")["status"] == "working"

        rpc("workflow_step_advance", step_id=aid, action="observe", expected_revision=accepted["step"]["revision"],
            observation={"agent_id": "/root/alpha", "state": "ended", "observed_at": time.time(),
                         "evidence": "Test host ended observation"})
        ended = snapshot()
        facts = ended["progress_status"]
        assert facts["classification"] == "user_decision"
        assert [(b["kind"], b["step_id"], b["worker"]) for b in facts["blockers"]] == [
            ("user_decision", aid, "alpha"),
        ]
        assert not facts["executable_candidates"]


def test_swarm_snapshot_message_cap_preserves_global_sequence_gaps_and_reader_cursor(tmp_path):
    _, app = _make_app(tmp_path)
    with TestClient(app) as client:
        db = app.state.db
        rid = db.create_run(mode="swarm", title="Large board", project_root=tmp_path)["id"]
        other = db.create_run(mode="swarm", title="Other board", project_root=tmp_path)["id"]
        first = app.state.board.board_post(rid, "alpha", "First @beta")["seq"]
        foreign = app.state.board.board_post(other, "other", "Other run only")["seq"]
        db.set_read_cursor(rid, "coordinator", last_seq=first)
        # Cross the former 10,000-row cap without paying for 10,000 separate write commits.
        with db.transaction() as conn:
            conn.executemany("INSERT INTO board_messages(run_id,sender,summary,created_at) VALUES (?,?,?,?)",
                             ((rid, "alpha", f"Message {n}", time.time()) for n in range(10000)))
        response = client.get(f"/api/runs/{rid}/snapshot")
        assert response.status_code == 200, response.text
        data = response.json()
        loaded = data["messages"]
        assert len(loaded) == 100 and loaded[0]["summary"] == "Message 9900"
        start = client.get(f"/api/runs/{rid}/messages?since_seq=0").json()["messages"]
        assert start[0]["seq"] == first and start[1]["seq"] == foreign + 1
        assert all(message["run_id"] == rid for message in loaded)
        assert loaded[-1]["summary"] == "Message 9999"
        assert data["latest_seq"] == loaded[-1]["seq"]
        assert db.get_board_message(data["latest_seq"])["summary"] == "Message 9999"
        assert db.get_read_cursor(rid, "coordinator") == first


# ---------------------------------------------------------------------------
# B8: POST /api/workspaces/{id}/cleanup strips snapshot manifests (HTTP & SSE)
# ---------------------------------------------------------------------------


def test_api_workspace_cleanup_strips_snapshot_manifest_from_http_and_sse(tmp_path: Path, monkeypatch) -> None:
    from orchestrator import workspace_mgr

    project = tmp_path / "proj_b8"
    project.mkdir()
    for i in range(15):
        (project / f"file_{i}.txt").write_text(f"payload {i}\n" * 10, encoding="utf-8")

    _, app = _make_app(tmp_path)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            db: Database = app.state.db
            ws_mgr: WorkspaceManager = app.state.workspace_mgr

            run = db.create_run(mode="swarm", title="Cleanup B8", project_root=project, is_git=False)
            with db.transaction() as conn:
                conn.execute("UPDATE runs SET workflow_version = 0 WHERE id = ?", (run["id"],))
            ws = ws_mgr.workspace_create(run["id"], "coder-b8", copy_env=False)
            assert ws["snapshot_manifest"] is not None
            merge_res = ws_mgr.workspace_merge(ws["id"])
            assert merge_res["merged"] is True

            scans = []
            scan = workspace_mgr._scan_snapshot_files

            def trace(root, **kwargs):
                scans.append(root)
                return scan(root, **kwargs)

            monkeypatch.setattr(workspace_mgr, "_scan_snapshot_files", trace)
            sub_id, queue = app.state.event_bus.subscribe(run_id=run["id"])
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    resp = await client.post(f"/api/workspaces/{ws['id']}/cleanup", json={})
                    assert resp.status_code == 200, resp.text
                    assert scans == [Path(ws["path"])]
                    payload = resp.json()
                    assert payload["ok"] is True
                    assert payload["workspace"]["id"] == ws["id"]
                    assert payload["workspace"]["status"] == "cleaned"
                    assert "snapshot_manifest" not in payload["workspace"]
                    assert "snapshot_manifest_json" not in payload["workspace"]
                    assert payload["workspace"]["source_root"] == str(project.resolve())

                events: list[dict[str, Any]] = []
                while not queue.empty():
                    events.append(queue.get_nowait())
                ws_events = [e for e in events if e["event"] == "workspace_updated"]
                assert len(ws_events) == 1
                sse_ws = ws_events[0]["data"]["workspace"]
                assert sse_ws["id"] == ws["id"]
                assert sse_ws["status"] == "cleaned"
                assert "snapshot_manifest" not in sse_ws
                assert "snapshot_manifest_json" not in sse_ws
            finally:
                app.state.event_bus.unsubscribe(sub_id)

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# B5: asyncio.to_thread offloading for _publish_gc_events and inbox_wait record_activity
# ---------------------------------------------------------------------------


def test_b5_background_gc_publish_events_runs_off_event_loop_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish_threads: list[int] = []
    publish_done = threading.Event()
    real_publish = daemon_mod._publish_gc_events

    def spy_publish(database: Any, event_bus: Any, result: dict[str, Any]) -> None:
        publish_threads.append(threading.get_ident())
        try:
            real_publish(database, event_bus, result)
        finally:
            publish_done.set()

    monkeypatch.setattr(daemon_mod, "_publish_gc_events", spy_publish)
    monkeypatch.setattr(
        storage_gc,
        "run_gc",
        lambda *a, **kw: {
            "ok": True,
            "dry_run": False,
            "freed_bytes": 0,
            "cleaned_results": [],
            "cleaned_workspaces": [],
        },
    )

    _, app = _make_app(tmp_path, start_gc=True, gc_interval_sec=3600.0)

    async def scenario() -> None:
        loop_tid = threading.get_ident()
        async with app.router.lifespan_context(app):
            deadline = time.monotonic() + 3.0
            while not publish_done.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert publish_done.is_set(), "_publish_gc_events was not called"
            assert publish_threads[0] != loop_tid, "_publish_gc_events ran on the asyncio event loop thread!"

    asyncio.run(scenario())


def test_b5_inbox_wait_record_activity_runs_off_event_loop_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, app = _make_app(tmp_path)
    project = tmp_path / "proj_b5"
    project.mkdir()

    async def scenario() -> None:
        loop_tid = threading.get_ident()
        activity_threads: list[int] = []

        async with app.router.lifespan_context(app):
            run = app.state.db.create_run(mode="swarm", title="Inbox B5", project_root=project, is_git=False)
            app.state.db.upsert_worker(run["id"], "coder-b5", role="coder", status="working", agent_id="/root/coder-b5")

            real_record = app.state.dispatcher.record_activity

            def spy_record(tool_name: str, arguments: dict[str, Any]) -> None:
                activity_threads.append(threading.get_ident())
                real_record(tool_name, arguments)

            async def fake_request_wait(request: Any, arguments: dict[str, Any]) -> dict[str, Any]:
                return {"messages": [], "timed_out": True}

            monkeypatch.setattr(app.state.dispatcher, "record_activity", spy_record)
            monkeypatch.setattr(daemon_mod, "request_wait", fake_request_wait)

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.post(
                    "/api/rpc",
                    json={
                        "tool": "inbox_wait",
                        "arguments": {
                            "run_id": run["id"],
                            "recipient": "coder-b5",
                            "timeout_ms": 100,
                        },
                    },
                )
                assert resp.status_code == 200, resp.text
                assert len(activity_threads) == 1
                assert activity_threads[0] != loop_tid, "record_activity ran on the asyncio event loop thread!"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Web UI static & behavioral checks: B11, B2-UI, and P0-6 closeout controls
# ---------------------------------------------------------------------------


def test_web_assets_syntax_zero_cdn_and_p0_6_elements() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")
    css = STYLES_CSS.read_text(encoding="utf-8")
    js = APP.read_text(encoding="utf-8")

    # Zero-CDN invariant
    assert "http://" not in html and "https://" not in html

    # P0-6 DOM elements
    for elem_id in (
        "runArchiveBtn",
        "runAlertsBanner",
        "runStatusModalBackdrop",
        "runStatusModalDialog",
        "runStatusModalTitle",
        "runStatusModalBody",
        "runStatusCancelBtn",
        "runStatusConfirmBtn",
    ):
        assert f'id="{elem_id}"' in html, f"Missing #{elem_id} in index.html"

    # CSS hooks
    for selector in (
        ".run-sidebar-card",
        ".run-closeout-trigger",
        ".run-alerts-banner",
        ".run-status-dialog",
    ):
        assert selector in css, f"Missing CSS rule {selector}"

    # JS symbols for B11, B2-UI, and P0-6
    assert "'stall_hint'" in js
    assert "/status" in js
    assert "工作区尚未完成合入或存在未提交变更，服务端拒绝清理以保护代码" not in js

    syntax = subprocess.run(["node", "--check", str(APP)], capture_output=True, text=True, encoding="utf-8")
    assert syntax.returncode == 0, syntax.stderr


def test_b11_stall_hint_sse_listener_refreshes_ui_live() -> None:
    run_dashboard(r'''(() => {
      const toasts = [];
      el.toastContainer.appendChild = (n) => toasts.push(n);
      state.selectedRunId = 'run-h1';
      state.run = { id: 'run-h1', project_id: 'p1', mode: 'swarm', status: 'active', workflow_version: 5 };
      state.loadState = 'ready';
      connectEventSource('run-h1');
      assert.equal(streams.length, 1);
      const es = streams[0];
      assert.equal(typeof es.events.stall_hint, 'function', 'stall_hint listener must be registered');

      const classification = {
        classification: 'host_unknown',
        incomplete: true,
        potential_candidates: [],
        coordinator_required: true,
        blockers: [{ kind: 'observe_host', reason: 'Heartbeat expired for coder-1' }],
      };
      const hintMsg = {
        seq: 42,
        run_id: 'run-h1',
        sender: 'watchdog',
        sender_role: 'system',
        msg_type: 'info',
        channel: 'main',
        summary: 'Heartbeat hint: host_unknown [abcd]',
        body_md: 'Observe host before acting.',
        created_at: Date.now() / 1000,
      };
      es.events.stall_hint({
        data: JSON.stringify({ run_id: 'run-h1', classification, message: hintMsg }),
      });

      assert.equal(state.progressStatus.classification, 'host_unknown');
      assert.ok(state.messages.some((m) => Number(m.seq) === 42));
      assert.ok(requests.some((r) => r.url === '/api/runs/run-h1/snapshot'));
      assert.ok(toasts.some((t) => t.innerHTML.includes('Heartbeat hint: host_unknown')));
    })()''')


def test_b2_ui_cleanup_409_displays_real_server_error_message() -> None:
    run_dashboard(r'''(async () => {
      const btn = testNode();
      btn.setAttribute('data-workspace-id', 'ws-409');
      const toasts = [];
      el.toastContainer.appendChild = (n) => toasts.push(n);

      const serverMsg = 'Refusing cleanup: run is archived; use static GC safety check';
      const pending = runInspectorAction('cleanup-workspace', btn);
      assert.equal(requests.length, 1);
      assert.equal(requests[0].url, '/api/workspaces/ws-409/cleanup');
      requests[0].resolve({ ok: false, detail: serverMsg }, 409);
      await pending;

      const banner = state.inspectorBannerByWorkspace.get('ws-409');
      assert.ok(banner, 'Inspector banner should be set on 409');
      assert.equal(banner.variant, 'warning');
      assert.equal(banner.message, serverMsg);
      assert.ok(!banner.message.includes('工作区尚未完成合入或存在未提交变更'));
      assert.ok(toasts.some((t) => t.innerHTML.includes(serverMsg)));
    })()''')


def test_p0_6_ui_sidebar_topbar_buttons_modal_and_alerts_banner() -> None:
    run_dashboard(r'''(async () => {
      const calls = [];
      const queue = [];
      fetch = (url, options = {}) => new Promise((resolve, reject) => {
        calls.push({ url, options });
        queue.push({
          resolve: (data, status = 200) => resolve({
            ok: status >= 200 && status < 300,
            status,
            statusText: status < 300 ? 'OK' : 'Error',
            headers: { get: () => 'application/json' },
            json: async () => data,
          }),
          reject,
        });
      });

      const oldCreatedAt = Math.floor(Date.now() / 1000) - 900;
      const runActive1 = {
        id: 'run-a1', project_id: 'p1', session_id: 'sess-dup', session_seq: 1,
        mode: 'swarm', status: 'active', workflow_version: 5,
        title: 'Old Active <script>x</script>', created_at: oldCreatedAt, updated_at: oldCreatedAt,
      };
      const runActive2 = {
        id: 'run-a2', project_id: 'p1', session_id: 'sess-dup', session_seq: 2,
        mode: 'swarm', status: 'active', workflow_version: 5,
        title: 'New Active', created_at: Math.floor(Date.now() / 1000), updated_at: Math.floor(Date.now() / 1000),
      };
      const runDone = {
        id: 'run-done', project_id: 'p1', session_id: 'sess-other', session_seq: 1,
        mode: 'swarm', status: 'completed', workflow_version: 5, title: 'Finished Run',
        created_at: oldCreatedAt, updated_at: oldCreatedAt,
      };

      state.projects = [{ id: 'p1', name: 'Repo', project_kind: 'workspace' }];
      state.selectedProjectId = 'p1';
      state.runs = [runActive1, runActive2, runDone];
      state.globalActiveRuns = [runActive1, runActive2];
      state.selectedRunId = 'run-a1';
      state.run = runActive1;
      state.workflow = { steps: [], verifications: [], artifacts: [], blockers: [] };
      state.workers = [
        { id: 'w-live', name: 'coder-1', role: 'coder', status: 'working', updated_at: 22, current_task: 'Compiling', last_heartbeat_at: Date.now() / 1000 },
        { id: 'w-wait', name: 'ver-1', role: 'verifier', status: 'waiting' },
      ];
      state.workspaces = [
        { id: 'ws-res', worker_name: 'coder-1', mode: 'snapshot', status: 'active', path: 'G:\\repo\\.swarm-workspaces\\ws-res' },
        { id: 'ws-clean', worker_name: 'ver-1', mode: 'snapshot', status: 'cleaned', path: 'G:\\repo\\.swarm-workspaces\\ws-clean' },
      ];
      state.controlRequests = [
        { id: 'ctrl-1', worker_id: 'w-live', requested_status: 'stopped', status: 'pending' },
      ];
      state.loadState = 'ready';

      bindEvents();
      renderRunSidebar();
      updateTopRunControls();

      // 1. Sidebar renders close button ONLY on active runs
      const sidebarHtml = el.runSidebarList.innerHTML;
      assert.ok(sidebarHtml.includes('data-close-run="run-a1"'));
      assert.ok(sidebarHtml.includes('data-close-run="run-a2"'));
      assert.ok(!sidebarHtml.includes('data-close-run="run-done"'));

      // 2. Top bar shows archive button for active run
      assert.equal(el.runArchiveBtn.classList.contains('hidden'), false);
      assert.equal(el.runArchiveBtn.getAttribute('data-close-run'), 'run-a1');

      // 3. Top alert banner shows BOTH multi-active session AND empty active run warnings (with XSS escaped)
      assert.equal(el.runAlertsBanner.classList.contains('hidden'), false);
      const alertHtml = el.runAlertsBanner.innerHTML;
      assert.ok(alertHtml.includes('multi-active-session'));
      assert.ok(alertHtml.includes('empty-active-run'));
      assert.ok(!alertHtml.includes('<script>'));
      assert.ok(alertHtml.includes('&lt;script&gt;x&lt;/script&gt;'));

      // 4. Open modal for currently selected active run
      await openRunStatusModal('run-a1');
      assert.equal(state.runStatusModalOpen, true);
      assert.equal(el.runStatusModalBackdrop.classList.contains('hidden'), false);
      assert.equal(el.runStatusConfirmBtn.disabled, true, 'Confirm button must require double-confirm');

      const modalHtml = el.runStatusModalBody.innerHTML;
      assert.ok(modalHtml.includes('@coder-1'));
      assert.ok(modalHtml.includes('ws-res'));
      assert.ok(!modalHtml.includes('ws-clean'));
      assert.ok(modalHtml.includes('ctrl-1'));
      assert.ok(modalHtml.includes('runStatusConfirmWorkersStopped'));
      assert.ok(modalHtml.includes('runStatusForceResolveControls'));
      assert.ok(modalHtml.includes('runStatusReasonInput'));
      assert.ok(modalHtml.includes('runStatusDoubleConfirm'));

      // 5. Toggle status -> failed, set reason, toggles, double confirm -> submit
      const failBtn = testNode();
      failBtn.setAttribute('data-run-status-choice', 'failed');
      failBtn.closest = (s) => (s === '[data-run-status-choice]' ? failBtn : null);
      el.runStatusModalBody.dispatchEvent({ type: 'click', target: failBtn });
      assert.equal(state.runStatusNextStatus, 'failed');

      el.runStatusModalBody.dispatchEvent({ type: 'input', target: { id: 'runStatusReasonInput', value: 'Stuck worker' } });
      el.runStatusModalBody.dispatchEvent({ type: 'change', target: { id: 'runStatusConfirmWorkersStopped', checked: true } });
      el.runStatusModalBody.dispatchEvent({ type: 'change', target: { id: 'runStatusForceResolveControls', checked: true } });
      assert.equal(el.runStatusConfirmBtn.disabled, true);
      el.runStatusModalBody.dispatchEvent({ type: 'change', target: { id: 'runStatusDoubleConfirm', checked: true } });
      assert.equal(el.runStatusConfirmBtn.disabled, false);

      // A live event arrives after the operator has read the modal.
      upsertWorker({ id: 'new', name: 'late-worker', status: 'working', updated_at: 30, run_id: 'run-a1' });
      const submitting = submitRunStatusChange();
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, '/api/runs/run-a1/status');
      assert.equal(calls[0].options.method, 'POST');
      assert.deepEqual(JSON.parse(calls[0].options.body), {
        status: 'failed',
        confirm: true,
        reason: 'Stuck worker',
        force_resolve_controls: true,
        confirm_workers_stopped: true,
        expected_working_workers: { 'w-live': 22 },
        expected_pending_control_ids: ['ctrl-1'],
      });

      queue[0].resolve({detail: 'Working workers changed'}, 409);
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(calls.at(-1).url, '/api/runs/run-a1/snapshot');
      queue.at(-1).resolve({run: runActive1, workers: state.workers, workspaces: [], control_requests: []});
      await submitting;
      assert.equal(state.runStatusDoubleConfirm, false);
      assert.equal(state.runStatusConfirmWorkersStopped, false);
      assert.equal(state.runStatusForceResolveControls, false);
      assert.ok(el.runStatusModalBody.innerHTML.includes('@late-worker'));
      assert.equal(state.runStatusNextStatus, 'failed');
      assert.equal(state.runStatusReason, 'Stuck worker');
      el.runStatusModalBody.dispatchEvent({ type: 'change', target: { id: 'runStatusDoubleConfirm', checked: true } });
      const retry = submitRunStatusChange();
      queue.at(-1).resolve({
        ok: true,
        run: { ...runActive1, status: 'failed' },
        residuals: { workspaces: [{ workspace_id: 'ws-res' }], working_workers: [] },
      });
      await retry;

      assert.equal(state.runStatusModalOpen, false);
      assert.equal(state.run.status, 'failed');
      assert.equal(el.runArchiveBtn.classList.contains('hidden'), true);
      // Now only 1 active run remains in sess-dup and current run is failed -> alert banner hides!
      assert.equal(el.runAlertsBanner.classList.contains('hidden'), true);

      // 6. Opening modal for a DIFFERENT sidebar active run fetches its snapshot and Escape closes it
      const openingOther = openRunStatusModal('run-a2');
      assert.equal(state.runStatusModalOpen, true);
      assert.equal(state.runStatusLoading, true);
      assert.equal(calls.at(-1).url, '/api/runs/run-a2/snapshot');
      queue.at(-1).resolve({
        run: runActive2,
        workers: [{ id: 'w2', name: 'coder-2', role: 'coder', status: 'working' }],
        workspaces: [{ id: 'ws-2', worker_name: 'coder-2', mode: 'git_clone', status: 'active', path: 'G:\\repo\\.swarm-workspaces\\ws-2' }],
        control_requests: [],
      });
      await openingOther;
      assert.equal(state.runStatusLoading, false);
      assert.ok(el.runStatusModalBody.innerHTML.includes('@coder-2'));
      assert.ok(el.runStatusModalBody.innerHTML.includes('ws-2'));
      document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
      assert.equal(state.runStatusModalOpen, false);
    })()''')
