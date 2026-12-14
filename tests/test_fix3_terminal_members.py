"""Fix 3: members left 'working'/'waiting' on a finished run.

Closeout/archive deliberately keep live 'working' workers 'working' (review item 03).  The web console
must not present them as live, and a human must be able to clear the stale record after confirming the
host agent ended.  A late native reconcile must never revive a member of a finished run.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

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

        yield SimpleNamespace(
            app=app, client=client, db=app.state.db, mgr=app.state.workspace_mgr,
            rpc=rpc, events=events, project=project,
        )


def _worker_events(events: list[tuple[str, dict[str, Any]]], worker_id: str) -> list[dict[str, Any]]:
    return [data["worker"] for name, data in events if name == "worker_updated" and data["worker"]["id"] == worker_id]


def test_closeout_keeps_live_member_then_confirmed_web_stop_clears_only_the_record(daemon, tmp_path):
    rpc, db, mgr, client = daemon.rpc, daemon.db, daemon.mgr, daemon.client
    rid = rpc("run_create", mode="boost", title="Closeout", project_root=str(daemon.project), session_id="session")["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    _complete_step_through_integrated_pass(rpc, daemon.project, tmp_path, rid)
    extra = mgr.workspace_create(rid, "extra")
    (Path(extra["path"]) / "draft.py").write_text("UNMERGED = True\n", encoding="utf-8")
    live = rpc("worker_register", run_id=rid, name="extra", role="coder", status="working",
               agent_id="/root/extra", workspace_id=extra["id"])

    result = rpc("workflow_closeout_run", run_id=rid)
    assert result["run"]["status"] == "completed"
    # Review item 03 is kept: closeout never auto-stops a live 'working' member.
    assert db.get_worker(live["id"])["status"] == "working"
    assert {w["name"] for w in result["residuals"]["working_workers"]} == {"extra"}

    url = f"/api/workers/{live['id']}/status"
    for body in ({"status": "stopped"}, {"status": "stopped", "confirm": False}, {"status": "stopped", "confirm": "true"}):
        refused = client.post(url, json=body)
        assert refused.status_code == 400, refused.text
        assert "confirm" in refused.json()["detail"]
    # Other actions on a finished run keep the old rejection; nothing is queued.
    killed = client.post(url, json={"status": "killed", "confirm": True})
    assert killed.status_code == 400
    assert "Run is not active" in killed.json()["detail"]
    reviewed = db.get_worker(live["id"])
    stale = client.post(url, json={"status": "stopped", "confirm": True,
                                   "expected_updated_at": reviewed["updated_at"] - 1})
    assert stale.status_code == 409, stale.text
    assert db.get_worker(live["id"])["status"] == "working"
    assert db.list_worker_controls(rid) == []

    daemon.events.clear()
    seq_before = max(m["seq"] for m in db.query_board_messages(rid, limit=None))
    cleared = client.post(url, json={"status": "stopped", "confirm": True, "reason": "host list_agents shows it ended",
                                     "expected_updated_at": reviewed["updated_at"]})
    assert cleared.status_code == 200, cleared.text
    payload = cleared.json()
    assert payload["ok"] is True and payload["record_only"] is True and payload["workspace_preserved"] is True
    assert payload["worker"]["status"] == "stopped"
    assert db.get_worker(live["id"])["status"] == "stopped"
    assert db.get_run(rid)["status"] == "completed"
    assert db.list_worker_controls(rid) == []  # record-only: no control delivery for a finished run
    assert [w["status"] for w in _worker_events(daemon.events, live["id"])] == ["stopped"]
    audit = [m for m in db.query_board_messages(rid, since_seq=seq_before, limit=None)]
    assert len(audit) == 1
    assert audit[0]["msg_type"] == "info" and audit[0]["sender"] == "human"
    assert "extra" in audit[0]["summary"] and "host list_agents shows it ended" in audit[0]["body_md"]
    assert ("board_message", {"run_id": rid, "message": audit[0]}) in daemon.events
    # The unmerged workspace is untouched and still protected from discard.
    assert (Path(extra["path"]) / "draft.py").read_text(encoding="utf-8") == "UNMERGED = True\n"
    assert not mgr.workspace_discard_check(extra["id"])["discardable"]

    again = client.post(url, json={"status": "stopped", "confirm": True})
    assert again.status_code == 409


def test_waiting_member_on_archived_run_and_rpc_status_update_still_work(daemon):
    rpc, db, client = daemon.rpc, daemon.db, daemon.client
    rid = rpc("run_create", mode="swarm", title="Archive", project_root=str(daemon.project))["id"]
    idle = rpc("worker_register", run_id=rid, name="idle", role="verifier", status="waiting")
    rpc("run_update", run_id=rid, status="archived", reason="done")
    assert db.get_worker(idle["id"])["status"] == "stopped"
    # The coordinator RPC path keeps working on a finished run.
    rpc("worker_status_update", run_id=rid, worker_name="idle", status="waiting")
    assert db.get_worker(idle["id"])["status"] == "waiting"
    # No native binding is needed to clear a finished run's record.
    cleared = client.post(f"/api/workers/{idle['id']}/status", json={"status": "stopped", "confirm": True})
    assert cleared.status_code == 200, cleared.text
    assert db.get_worker(idle["id"])["status"] == "stopped"
    assert rpc("worker_status_update", run_id=rid, worker_name="idle", status="stopped")["status"] == "stopped"


def test_active_run_stop_still_goes_through_the_control_path(daemon):
    rpc, db, client = daemon.rpc, daemon.db, daemon.client
    rid = rpc("run_create", mode="swarm", title="Live", project_root=str(daemon.project))["id"]
    worker = rpc("worker_register", run_id=rid, name="live", role="coder", status="working", agent_id="/root/live")
    response = client.post(f"/api/workers/{worker['id']}/status", json={"status": "stopped", "confirm": True})
    assert response.status_code == 202, response.text
    control = response.json()["control_request"]
    assert control["status"] == "pending" and control["requested_status"] == "stopped"
    assert db.get_worker(worker["id"])["status"] == "working"
    assert not _worker_events(daemon.events, worker["id"])[1:]  # only registration, no direct status change


def _fenced_spawn(daemon, rid: str, owner: str) -> dict[str, Any]:
    rpc = daemon.rpc
    prep = rpc("workflow_prepare_dispatch", run_id=rid, create_workspace=True, copy_env=False,
               owner=owner, task_name=owner, verifier=f"ver_{owner}", step_key=f"step-{owner}",
               criteria=["AC-1"], instruction="Implement")
    assert prep["action_type"] == "spawn_agent"
    natives = daemon.app.state.dispatcher.native_actions
    natives.recover()  # host session lost mid-spawn: invoking -> needs_reconciliation
    fenced = natives.get(prep["action_id"])
    assert fenced["status"] == "needs_reconciliation"
    return fenced


def _reconcile_found(daemon, rid: str, fenced: dict[str, Any]) -> dict[str, Any]:
    path = fenced["snapshot"]["pending_agent_path"]
    return daemon.rpc("native_action_record_call", run_id=rid, action_id=fenced["action_id"],
                      expected_revision=fenced["revision"], reconcile=True, outcome="confirmed",
                      raw_response={"agents": [{"agent_id": path, "agent_path": path}]})


def test_reconcile_after_archive_binds_agent_but_never_revives_the_member(daemon):
    rpc, db = daemon.rpc, daemon.db
    rid = rpc("run_create", mode="boost", title="Lost spawn", project_root=str(daemon.project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    fenced = _fenced_spawn(daemon, rid, "coder_1")
    rpc("run_update", run_id=rid, status="archived", reason="abandoned")
    assert db.get_worker_by_name(rid, "coder_1")["status"] == "stopped"

    result = _reconcile_found(daemon, rid, fenced)
    assert result["status"] == "confirmed"
    worker = db.get_worker_by_name(rid, "coder_1")
    assert worker["status"] == "stopped"  # was flipped back to 'working' before the fix
    assert worker["agent_id"] == fenced["snapshot"]["pending_agent_path"]
    assert "archived" in daemon.app.state.dispatcher.native_actions.get(fenced["action_id"])["history"][-1]["worker_status_kept"]


def test_reconcile_on_active_run_still_marks_member_working(daemon):
    rpc, db = daemon.rpc, daemon.db
    rid = rpc("run_create", mode="boost", title="Live spawn", project_root=str(daemon.project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    fenced = _fenced_spawn(daemon, rid, "coder_1")
    _reconcile_found(daemon, rid, fenced)
    assert db.get_worker_by_name(rid, "coder_1")["status"] == "working"
    assert "worker_status_kept" not in daemon.app.state.dispatcher.native_actions.get(fenced["action_id"])["history"][-1]


def test_post_close_confirmed_spawn_guards_workspace_until_web_stop_confirmed(daemon):
    rpc, db, mgr, client = daemon.rpc, daemon.db, daemon.mgr, daemon.client
    rid = rpc("run_create", mode="boost", title="Post-close spawn web clear", project_root=str(daemon.project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    fenced = _fenced_spawn(daemon, rid, "coder_1")
    ws = db.list_workspaces(run_id=rid)[0]
    rpc("run_update", run_id=rid, status="archived", reason="abandoned")
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is False

    reconciled = _reconcile_found(daemon, rid, fenced)
    assert reconciled["status"] == "confirmed"
    worker = db.get_worker_by_name(rid, "coder_1")
    assert worker["status"] == "stopped"
    assert worker["agent_id"] == fenced["snapshot"]["pending_agent_path"]
    assert reconciled["updated_at"] >= worker["updated_at"]

    check = mgr.workspace_discard_check(ws["id"])
    assert check["discardable"] is False
    assert "coder_1" in check["reason"]

    refused_discard = client.post(
        f"/api/workspaces/{ws['id']}/discard",
        json={"confirm": True, "reason": "storage panel"},
    )
    assert refused_discard.status_code == 409, refused_discard.text
    assert Path(ws["path"]).exists()

    # Stale expected_updated_at is rejected and keeps the guard active.
    url = f"/api/workers/{worker['id']}/status"
    stale = client.post(url, json={"status": "stopped", "confirm": True,
                                   "expected_updated_at": worker["updated_at"] - 1})
    assert stale.status_code == 409, stale.text
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is False

    seq_before = max((m["seq"] for m in db.query_board_messages(rid, limit=None)), default=0)
    cleared = client.post(url, json={"status": "stopped", "confirm": True,
                                     "reason": "verified via list_agents",
                                     "expected_updated_at": worker["updated_at"]})
    assert cleared.status_code == 200, cleared.text
    payload = cleared.json()
    assert payload["ok"] is True and payload["record_only"] is True and payload["workspace_preserved"] is True
    assert payload["worker"]["status"] == "stopped"
    assert payload["worker"]["updated_at"] > reconciled["updated_at"]
    audit = db.query_board_messages(rid, since_seq=seq_before, limit=None)
    assert len(audit) == 1
    assert audit[0]["sender"] == "human" and audit[0]["msg_type"] == "info"
    assert "coder_1" in audit[0]["summary"] and "verified via list_agents" in audit[0]["body_md"]

    # Clearing again has nothing left to clear (409).
    again = client.post(url, json={"status": "stopped", "confirm": True})
    assert again.status_code == 409, again.text

    # Workspace is now discardable and web discard succeeds.
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is True
    discarded = client.post(
        f"/api/workspaces/{ws['id']}/discard",
        json={"confirm": True, "reason": "confirmed stopped"},
    )
    assert discarded.status_code == 200, discarded.text
    assert not Path(ws["path"]).exists()


def test_post_close_confirmed_spawn_guard_survives_metadata_sync_and_clears_via_rpc(daemon):
    rpc, db, mgr, client = daemon.rpc, daemon.db, daemon.mgr, daemon.client
    rid = rpc("run_create", mode="boost", title="Post-close spawn RPC clear", project_root=str(daemon.project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    fenced = _fenced_spawn(daemon, rid, "coder_1")
    ws = db.list_workspaces(run_id=rid)[0]
    rpc("run_update", run_id=rid, status="archived", reason="abandoned")

    path = fenced["snapshot"]["pending_agent_path"]
    reconciled = rpc(
        "native_action_record_call",
        run_id=rid,
        action_id=fenced["action_id"],
        expected_revision=fenced["revision"],
        reconcile=True,
        outcome="confirmed",
        raw_response={"agents": [{"agent_id": path, "agent_path": path}]},
        observed_effort={
            "observed_effort": "high",
            "observed_source": "explicit",
            "evidence_ref": "list_agents #1",
            "evidence_kind": "first_turn",
        },
    )
    assert reconciled["status"] == "confirmed"
    worker = db.get_worker_by_name(rid, "coder_1")
    assert worker["status"] == "stopped"
    # Simulating Codex subagent model sync after bind must not disarm the guard.
    db.update_worker_model_meta(
        worker["id"], codex_thread_id="tid-live", model="gpt-6.2", reasoning_effort="high"
    )
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is False
    refused = client.post(f"/api/workspaces/{ws['id']}/discard", json={"confirm": True, "reason": "panel"})
    assert refused.status_code == 409
    assert Path(ws["path"]).exists()

    # GC safety on a merged workspace also enforces the same guard.
    db.update_workspace(ws["id"], status="merged")
    gc_blocked = mgr.workspace_gc_safety(ws["id"])
    assert gc_blocked["safe_to_clean"] is False
    assert "coder_1" in gc_blocked["reason"]
    db.update_workspace(ws["id"], status="active")

    # Explicit worker_status_update(status='stopped') advances updated_at past the reconcile and clears the guard.
    updated = rpc("worker_status_update", run_id=rid, worker_name="coder_1", status="stopped")
    assert updated["status"] == "stopped"
    assert updated["updated_at"] > reconciled["updated_at"]
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is True
    assert client.post(f"/api/workers/{worker['id']}/status", json={"status": "stopped", "confirm": True}).status_code == 409


def test_post_close_cancelled_spawn_does_not_guard_workspace(daemon):
    rpc, db, mgr, client = daemon.rpc, daemon.db, daemon.mgr, daemon.client
    rid = rpc("run_create", mode="boost", title="Cancelled spawn", project_root=str(daemon.project))["id"]
    rpc("task_packet_save", run_id=rid, title="P", goal="G",
        file_ownership={"coder_1": ["app.py"]}, acceptance_criteria=["AC-1"])
    fenced = _fenced_spawn(daemon, rid, "coder_1")
    ws = db.list_workspaces(run_id=rid)[0]
    rpc("run_update", run_id=rid, status="archived", reason="abandoned")

    cancelled = rpc(
        "native_action_record_call",
        run_id=rid,
        action_id=fenced["action_id"],
        expected_revision=fenced["revision"],
        reconcile=True,
        outcome="not_called",
        cancel=True,
        raw_response={"agents": []},
    )
    assert cancelled["status"] == "cancelled"
    worker = db.get_worker_by_name(rid, "coder_1")
    assert worker["status"] == "stopped"
    assert mgr.workspace_discard_check(ws["id"])["discardable"] is True
    assert client.post(f"/api/workers/{worker['id']}/status", json={"status": "stopped", "confirm": True}).status_code == 409


# ---------------------------------------------------------------------------
# Web console
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["boost", "teamwork", "swarm"])
def test_finished_run_members_render_as_leftovers_not_live(mode):
    run_dashboard(r'''(()=>{
      state.loadState='ready';
      const observedAt=Date.now()/1000-2;
      state.workflow={steps:[{checkpoint:{native_observation:{agent_id:'/root/live',state:'running',observed_at:observedAt,evidence:'list'}}}],verifications:[],artifacts:[],blockers:[]};
      state.workers=[
        {id:'w1',name:'live',role:'coder',status:'working',agent_id:'/root/live',updated_at:5,last_heartbeat_at:observedAt},
        {id:'w2',name:'idle',role:'verifier',status:'waiting',updated_at:6},
        {id:'w3',name:'done',role:'coder',status:'stopped',updated_at:7},
        {id:'w4',name:'killed',role:'coder',status:'killed',updated_at:8},
      ];
      state.run={id:'A',mode:PAGE_MODE,status:'completed'};
      renderWorkers();
      let html=el.workersList.innerHTML;
      assert.ok(html.includes('任务已结束 · 登记未收尾 2'),html);
      assert.ok(html.includes('残留：执行中（待核实）'));assert.ok(html.includes('残留：待命'));
      assert.ok(!html.includes('登记：执行中'));assert.ok(!html.includes('登记：待命'));
      assert.ok(!html.includes('登记为执行中 / 待命 · '));
      assert.ok(html.includes('已退役 2'));
      const row=(id)=>html.split('data-worker-id="'+id+'"')[1].split('</button>')[0];
      assert.ok(row('w3').includes('登记：已暂停'));
      assert.ok(row('w4').includes('登记：已终止'));
      assert.ok(!row('w3').includes('heartbeat-age') && !row('w4').includes('heartbeat-age'));
      assert.ok(html.includes('最近观察：执行中 · 任务已结束'));
      renderOverview();
      const overview=el.overviewContent.innerHTML;
      assert.ok(overview.includes('0 执行 · 0 待命'));assert.ok(overview.includes('2 名登记未收尾'));
      assert.ok(overview.includes('leftover-members'));assert.ok(!overview.includes('登记：执行中'));
      assert.ok(!overview.includes('没有登记为执行中或待命的成员'));
      state.selectedWorkerId='w1';renderInspector();
      let inspector=el.inspectorBody.innerHTML;
      assert.ok(inspector.includes('data-action="mark-ended-stopped"'));assert.ok(inspector.includes('标记已停止'));
      assert.ok(inspector.includes('不会中断或终止任何宿主进程'));
      state.selectedWorkerId='w3';renderInspector();
      assert.ok(!el.inspectorBody.innerHTML.includes('mark-ended-stopped'));

      // Members of an active run render exactly as before.
      state.run.status='active';
      renderWorkers();html=el.workersList.innerHTML;
      assert.ok(row('w1').includes('登记：执行中'));assert.ok(row('w2').includes('登记：待命'));
      assert.ok(!html.includes('残留'));assert.ok(!html.includes('任务已结束'));
      renderOverview();assert.ok(el.overviewContent.innerHTML.includes('1 执行 · 1 待命'));
      assert.ok(!el.overviewContent.innerHTML.includes('leftover-members'));
      state.selectedWorkerId='w1';renderInspector();
      assert.ok(!el.inspectorBody.innerHTML.includes('mark-ended-stopped'));
    })()''', path='/'+mode)


def test_mark_stopped_requires_confirmation_and_sends_record_only_request():
    run_dashboard(r'''(async()=>{
      state.loadState='ready';state.selectedRunId='A';
      state.workflow={steps:[],verifications:[],artifacts:[],blockers:[]};
      state.workers=[{id:'w1',name:'live',role:'coder',status:'working',agent_id:'/root/live',updated_at:5.25}];
      state.run={id:'A',mode:'boost',status:'archived'};
      const sent=[];const fetchImpl=globalThis.fetch;
      globalThis.fetch=(url,opts)=>{sent.push({url,opts});return fetchImpl(url,opts)};
      const button=testNode();button.setAttribute('data-worker-id','w1');
      const prompts=[];
      window.confirm=(text)=>{prompts.push(text);return false};
      await runInspectorAction('mark-ended-stopped',button);
      assert.equal(prompts.length,1);assert.ok(prompts[0].includes('不会中断或终止任何宿主进程'));
      assert.equal(sent.length,0);assert.equal(state.workers[0].status,'working');
      window.confirm=()=>true;
      const pending=runInspectorAction('mark-ended-stopped',button);
      assert.equal(sent.length,1);assert.equal(sent[0].url,'/api/workers/w1/status');
      const body=JSON.parse(sent[0].opts.body);
      assert.equal(body.status,'stopped');assert.equal(body.confirm,true);assert.equal(body.expected_updated_at,5.25);
      requests[requests.length-1].resolve({ok:true,record_only:true,workspace_preserved:true,worker:{id:'w1',name:'live',role:'coder',status:'stopped',updated_at:9}});
      await pending;
      assert.equal(state.workers[0].status,'stopped');assert.equal(state.actionBusy,false);
      renderWorkers();assert.ok(!el.workersList.innerHTML.includes('残留'));
    })()''')


@pytest.mark.parametrize("mode", ["boost", "teamwork", "swarm"])
def test_sse_run_update_to_ended_rerenders_workers_graph_and_inspector(mode):
    run_dashboard(r'''(()=>{
      state.loadState='ready';
      state.selectedProjectId='p1';
      state.selectedRunId='r1';
      state.projects=[{id:'p1',name:'Proj',root_path:'/proj'}];
      const baseRun={id:'r1',project_id:'p1',mode:PAGE_MODE,title:'No Session Run',status:'active'};
      state.run={...baseRun};
      state.runs=[{...baseRun}];
      state.workflow={steps:[],verifications:[],artifacts:[],blockers:[]};
      state.workers=[{id:'w1',name:'live',role:'coder',status:'working',agent_id:'/root/live',updated_at:10}];
      state.selectedWorkerId='w1';
      state.activeTab='graph';state.swarmGraphView='mentions';state.graphSelectedNode='live';
      renderAll();

      assert.ok(el.workersList.innerHTML.includes('登记：执行中'));
      assert.ok(!el.workersList.innerHTML.includes('任务已结束 · 登记未收尾'));
      const activeStopBtn=el.inspectorBody.innerHTML.match(/<button[^>]*data-action="status-stopped"[^>]*>/)?.[0]||'';
      assert.ok(activeStopBtn && !activeStopBtn.includes('disabled'), activeStopBtn);
      assert.ok(!el.inspectorBody.innerHTML.includes('data-action="mark-ended-stopped"'));
      assert.ok(el.graphCanvasHost.innerHTML.includes('aria-label="@live 开发实现 · 执行中"'));
      assert.ok(el.graphDetailBar.innerHTML.includes('开发实现 · 执行中'));

      // SSE run_updated transitions the run to archived without session_updated.
      applyRunUpdate({...baseRun,status:'archived'});

      assert.ok(el.workersList.innerHTML.includes('任务已结束 · 登记未收尾 1'));
      assert.ok(el.workersList.innerHTML.includes('残留：执行中（待核实）'));
      assert.ok(!el.workersList.innerHTML.includes('登记：执行中'));
      assert.ok(el.inspectorBody.innerHTML.includes('data-action="mark-ended-stopped"'));
      const endedStopBtn=el.inspectorBody.innerHTML.match(/<button[^>]*data-action="status-stopped"[^>]*>/)?.[0]||'';
      assert.ok(endedStopBtn.includes('disabled'), endedStopBtn);
      assert.ok(el.graphCanvasHost.innerHTML.includes('aria-label="@live 开发实现 · 残留：执行中（待核实）"'));
      assert.ok(el.graphDetailBar.innerHTML.includes('残留：执行中（待核实）'));
      assert.ok(el.graphCanvasHost.innerHTML.includes('<title>@live | 开发实现 · 残留：执行中（待核实）'));
    })()''', path='/'+mode)


@pytest.mark.parametrize("size", [12, 13])
def test_graph_subtext_stays_compact_for_leftover_and_long_roles(size):
    run_dashboard(r'''(()=>{
      state.loadState='ready';
      state.run={id:'r1',project_id:'p1',mode:'boost',status:'archived'};
      state.workflow={steps:[],verifications:[],artifacts:[],blockers:[]};
      state.workers=[
        {id:'w1',name:'coder_1',role:'coder',status:'working',updated_at:5},
        {id:'w2',name:'dog_1',role:'watchdog',status:'working',updated_at:6},
        {id:'w3',name:'custom_1',role:'super_long_custom_role_name',status:'working',updated_at:7},
      ];
      const size=Number(window.location.search.slice(1));
      for(let i=4;i<=size;i++)state.workers.push({id:'w'+i,name:'dev_'+i,role:'coder',status:'working'});
      state.graphSelectedNode='coder_1';
      renderGraph();

      const svg=el.graphCanvasHost.innerHTML;
      assert.equal((svg.match(/class="graph-node"/g)||[]).length,size);
      // Full status remains accessible in <title>, aria-label, and graph detail bar.
      assert.ok(svg.includes('<title>@coder_1 | 开发实现 · 残留：执行中（待核实）'));
      assert.ok(svg.includes('aria-label="@coder_1 开发实现 · 残留：执行中（待核实）"'));
      assert.ok(el.graphDetailBar.innerHTML.includes('残留：执行中（待核实）'));

      const subTexts=[...svg.matchAll(/font-size="10"[^>]*>([^<]+)</g)].map((m)=>m[1]);
      if(size===12){
        // Compact pills show the name; the full status remains in the accessible label and details.
        assert.ok(svg.includes('>coder_1</text>'));
        assert.ok(svg.includes('aria-label="@custom_1 职责未知（super_long_custom_role_name） · 残留：执行中（待核实）"'));
        assert.equal(subTexts.length,0);
        return;
      }
      // Larger graphs show a second line, within the visual budget for boxW=156.
      assert.equal(subTexts.length,size);
      assert.ok(subTexts.includes('开发实现 · 残留：执行中'), subTexts);
      assert.ok(subTexts.includes('监控看门狗 · 残留：执行中'), subTexts);
      assert.ok(!subTexts.some((t)=>t.includes('（待核实）')), subTexts);
      const unitWidth=(str)=>[...str].reduce((acc,ch)=>acc+(ch.codePointAt(0)>0xff?2:1),0);
      for (const txt of subTexts) {
        assert.ok(unitWidth(txt)<=25, `subText too wide (${unitWidth(txt)}): ${txt}`);
      }
      assert.ok(subTexts.some((t)=>t.endsWith('…')), 'long custom role should be truncated with ellipsis');
    })()''', path='/boost', search=f'?{size}')
