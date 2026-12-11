"""Fix 5 (review item 06): the web manual-close endpoint must not rewrite a finished run.

POST /api/runs/{id}/status is the console's "archive / mark failed" dialog.  A dialog opened before the
run finished (closed by the coordinator, another tab, or an earlier click) used to overwrite the terminal
status and close_reason with 200.  The endpoint now acts only on a run that is still 'active', checked in
the same transaction as the write, and answers 409 otherwise.  The coordinator's run_update RPC keeps its
recovery semantics.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from orchestrator.workflow import WorkflowConflictError
from test_dashboard_behavior import run_dashboard
from test_p0_daemon_and_web import _make_app
from test_p0_lifecycle_fixes import _complete_step_through_integrated_pass

# Pins the pre-1.0.5 per-step integrated gate (run_final has its own tests).
pytestmark = pytest.mark.usefixtures("per_step_default")



@pytest.fixture
def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused-codex-home"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _, app = _make_app(tmp_path)
    events: list[tuple[str, dict[str, Any]]] = []
    with TestClient(app) as client:
        bus = app.state.event_bus
        publish = bus.publish

        def recording(event: str, data: dict[str, Any], *, run_id: str | None = None) -> int:
            events.append((event, data))
            return publish(event, data, run_id=run_id)

        monkeypatch.setattr(bus, "publish", recording)

        def rpc(tool: str, **kwargs: Any) -> dict[str, Any]:
            return app.state.dispatcher.dispatch(tool, kwargs)

        yield SimpleNamespace(app=app, client=client, db=app.state.db, rpc=rpc, events=events, project=project)


def _close_reason(run: dict[str, Any]) -> Any:
    return (run.get("metadata") or {}).get("close_reason")


def _assert_terminal_conflict(resp: Any, current_status: str) -> None:
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["error_type"] == "WorkflowConflictError"
    assert "任务已结束" in body["detail"] and "请刷新后查看" in body["detail"]
    assert current_status in body["detail"]


def test_archive_via_endpoint_then_stale_failed_post_is_409_and_keeps_terminal_state(daemon):
    db, client, rpc = daemon.db, daemon.client, daemon.rpc
    rid = rpc("run_create", mode="swarm", title="Close once", project_root=str(daemon.project),
              session_id="sess-close")["id"]
    idle = rpc("worker_register", run_id=rid, name="idle", role="verifier", status="waiting")
    live = rpc("worker_register", run_id=rid, name="live", role="coder", status="working", agent_id="/root/live")
    url = f"/api/runs/{rid}/status"

    first = client.post(url, json={"status": "archived", "confirm": True, "reason": "first close"})
    assert first.status_code == 200, first.text
    assert first.json()["run"]["status"] == "archived"
    assert db.get_worker(idle["id"])["status"] == "stopped"
    assert db.get_worker(live["id"])["status"] == "working"  # review item 03: never auto-stopped
    archived = db.get_run(rid)
    assert archived["status"] == "archived" and _close_reason(archived) == "first close"

    # A second dialog (opened while the run was still active) submits 'failed'.
    daemon.events.clear()
    stale = client.post(url, json={"status": "failed", "confirm": True, "reason": "stale dialog"})
    _assert_terminal_conflict(stale, "archived")
    assert "已归档" in stale.json()["detail"]
    # Even with the worker confirmation from the old snapshot it cannot stop the live member.
    stale_confirm = client.post(url, json={
        "status": "failed", "confirm": True, "reason": "stale dialog", "confirm_workers_stopped": True,
        "expected_working_workers": {live["id"]: db.get_worker(live["id"])["updated_at"]},
    })
    _assert_terminal_conflict(stale_confirm, "archived")
    # Re-submitting the same target is rejected too: nothing about a finished run is rewritten.
    same = client.post(url, json={"status": "archived", "confirm": True, "reason": "again"})
    _assert_terminal_conflict(same, "archived")

    after = db.get_run(rid)
    assert after["status"] == "archived"
    assert _close_reason(after) == "first close"
    assert after["updated_at"] == archived["updated_at"]
    assert after["metadata"] == archived["metadata"]
    assert db.get_worker(live["id"])["status"] == "working"
    assert [name for name, _ in daemon.events if name in {"run_updated", "session_updated", "worker_updated"}] == []


@pytest.mark.parametrize("target", ["archived", "failed"])
def test_manual_close_of_completed_run_is_409(daemon, tmp_path, target):
    db, client, rpc = daemon.db, daemon.client, daemon.rpc
    rid = rpc("run_create", mode="boost", title="Done", project_root=str(daemon.project), session_id="sess-done")["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    _complete_step_through_integrated_pass(rpc, daemon.project, tmp_path, rid)
    assert rpc("workflow_closeout_run", run_id=rid)["run"]["status"] == "completed"
    completed = db.get_run(rid)

    resp = client.post(f"/api/runs/{rid}/status", json={"status": target, "confirm": True, "reason": "late click"})
    _assert_terminal_conflict(resp, "completed")
    assert "已完成" in resp.json()["detail"]
    after = db.get_run(rid)
    assert after["status"] == "completed"
    assert after["metadata"] == completed["metadata"]
    assert _close_reason(after) is None
    assert after["updated_at"] == completed["updated_at"]


def test_endpoint_still_closes_active_runs_and_missing_run_stays_404(daemon):
    db, client, rpc = daemon.db, daemon.client, daemon.rpc
    rid = rpc("run_create", mode="swarm", title="Fail me", project_root=str(daemon.project))["id"]
    ok = client.post(f"/api/runs/{rid}/status", json={"status": "failed", "confirm": True, "reason": "host gone"})
    assert ok.status_code == 200, ok.text
    assert db.get_run(rid)["status"] == "failed" and _close_reason(db.get_run(rid)) == "host gone"
    missing = client.post("/api/runs/run_missing/status", json={"status": "archived", "confirm": True})
    assert missing.status_code == 404, missing.text


def test_guard_is_endpoint_only_rpc_run_update_keeps_recovery_semantics(daemon):
    db, rpc = daemon.db, daemon.rpc
    rid = rpc("run_create", mode="swarm", title="Recover", project_root=str(daemon.project))["id"]
    rpc("run_update", run_id=rid, status="archived", reason="first")
    # The coordinator RPC may still re-label a finished run (unchanged behaviour)...
    relabeled = rpc("run_update", run_id=rid, status="failed", reason="actually failed")
    assert relabeled["status"] == "failed" and _close_reason(db.get_run(rid)) == "actually failed"
    # ...and the RPC schema does not expose the console-only guard.
    with pytest.raises(ValueError, match="Unknown arguments"):
        rpc("run_update", run_id=rid, status="archived", require_active=True)
    # The guard itself lives in the writing transaction.
    with pytest.raises(WorkflowConflictError, match="任务已结束"):
        db.update_run_with_effects(rid, status="archived", reason="x", require_active=True)
    assert db.get_run(rid)["status"] == "failed" and _close_reason(db.get_run(rid)) == "actually failed"


def test_web_dialog_on_409_for_finished_run_closes_and_refreshes_instead_of_staying_broken() -> None:
    run_dashboard(r'''(async () => {
      const toasts = [];
      el.toastContainer.appendChild = (n) => toasts.push(n);
      const run = {
        id: 'run-x', project_id: 'p1', session_id: 'sess-1', session_seq: 1,
        mode: 'swarm', status: 'active', workflow_version: 5, title: 'Stale Close',
      };
      state.projects = [{ id: 'p1', name: 'Repo', project_kind: 'workspace' }];
      state.selectedProjectId = 'p1';
      state.runs = [run];
      state.globalActiveRuns = [run];
      state.selectedRunId = 'run-x';
      state.run = run;
      state.workflow = { steps: [], verifications: [], artifacts: [], blockers: [] };
      state.workers = [];
      state.workspaces = [];
      state.controlRequests = [];
      state.loadState = 'ready';
      updateTopRunControls();

      await openRunStatusModal('run-x');
      assert.equal(state.runStatusModalOpen, true);
      state.runStatusDoubleConfirm = true;
      const submitting = submitRunStatusChange();
      assert.equal(requests.at(-1).url, '/api/runs/run-x/status');
      const detail = '任务已结束（当前状态：已归档 archived），请刷新后查看';
      requests.at(-1).resolve({ ok: false, detail, error: detail, error_type: 'WorkflowConflictError' }, 409);
      await new Promise((resolve) => setImmediate(resolve));
      assert.equal(requests.at(-1).url, '/api/runs/run-x/snapshot');
      requests.at(-1).resolve({ run: { ...run, status: 'archived' }, workers: [], workspaces: [], control_requests: [] });
      await submitting;

      // The dialog is gone (not left offering to close a finished run) and the page shows the real state.
      assert.equal(state.runStatusModalOpen, false);
      assert.equal(state.runStatusSubmitting, false);
      assert.equal(el.runStatusModalBackdrop.classList.contains('hidden'), true);
      assert.equal(state.run.status, 'archived');
      assert.equal(state.runs[0].status, 'archived');
      assert.equal(state.globalActiveRuns.length, 0);
      assert.equal(el.runArchiveBtn.classList.contains('hidden'), true);
      assert.ok(toasts.some((t) => t.innerHTML.includes(detail)), 'the 409 message is shown');
      const urls = requests.map((r) => r.url);
      assert.equal(urls.filter((u) => u === '/api/runs/run-x/snapshot').length, 2, 'the run is refreshed');
      assert.ok(urls.includes('/api/sessions'));
    })()''')


def test_web_dialog_on_409_for_still_active_run_keeps_reviewing_flow() -> None:
    run_dashboard(r'''(async () => {
      const run = {
        id: 'run-y', project_id: 'p1', session_id: 'sess-1', session_seq: 1,
        mode: 'swarm', status: 'active', workflow_version: 5, title: 'Still Active',
      };
      state.projects = [{ id: 'p1', name: 'Repo', project_kind: 'workspace' }];
      state.selectedProjectId = 'p1';
      state.runs = [run];
      state.globalActiveRuns = [run];
      state.selectedRunId = 'run-y';
      state.run = run;
      state.workflow = { steps: [], verifications: [], artifacts: [], blockers: [] };
      state.workers = [];
      state.workspaces = [];
      state.controlRequests = [];
      state.loadState = 'ready';

      await openRunStatusModal('run-y');
      state.runStatusNextStatus = 'failed';
      state.runStatusDoubleConfirm = true;
      const submitting = submitRunStatusChange();
      requests.at(-1).resolve({ ok: false, detail: 'Working workers changed' }, 409);
      await new Promise((resolve) => setImmediate(resolve));
      requests.at(-1).resolve({ run, workers: [], workspaces: [], control_requests: [] });
      await submitting;
      assert.equal(state.runStatusModalOpen, true);
      assert.equal(state.runStatusNextStatus, 'failed');
      assert.equal(state.runStatusSubmitError, 'Working workers changed');
      assert.equal(state.run.status, 'active');
    })()''')
