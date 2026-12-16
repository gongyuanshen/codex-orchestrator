import pytest
from orchestrator.db import Database, SCHEMA_VERSION

def test_control(tmp_path):
    db = Database(tmp_path / 'db')
    run = db.create_run(mode='boost', title='test', project_root=tmp_path)
    w = db.upsert_worker(run['id'], 'coder', role='coder', status='working', agent_id='native-1')
    req = db.request_worker_control(w['id'], 'stopped')
    assert db.get_worker(w['id'])['status'] == 'working'
    assert db.request_worker_control(w['id'], 'stopped') == req
    with pytest.raises(ValueError): db.request_worker_control(w['id'], 'killed')
    with pytest.raises(ValueError): db.update_worker_status(worker_id=w['id'], status='waiting')
    with pytest.raises(ValueError): db.upsert_worker(run['id'], 'coder', role='coder', agent_id='other')
    db.close()
    db = Database(tmp_path / 'db')
    assert db.list_worker_controls(run['id']) == [req]
    with pytest.raises(ValueError): db.worker_control_ack(req['id'], 'applied', '')
    ack = db.worker_control_ack(req['id'], 'applied', 'interrupt_agent native-1 returned interrupted')
    assert db.get_worker(w['id'])['status'] == 'stopped'
    assert db.worker_control_ack(req['id'], 'applied', ack['result']) == ack
    with pytest.raises(ValueError): db.worker_control_ack(req['id'], 'failed', 'error')
    with pytest.raises(ValueError): db.update_worker_heartbeat(worker_id=w['id'], status='working')
    db.close()

def test_failed_and_terminal(tmp_path):
    from orchestrator.board import BoardService
    db = Database(tmp_path / 'db')
    r = db.create_run(mode='boost', title='test', project_root=tmp_path)
    w = db.upsert_worker(r['id'], 'coder', role='coder', status='working', heartbeat_at=1)
    with pytest.raises(ValueError): db.request_worker_control(w['id'], 'stopped')
    w = db.upsert_worker(r['id'], 'coder', role='coder', status='working', agent_id='native', heartbeat_at=1)
    req = db.request_worker_control(w['id'], 'killed')
    with pytest.raises(ValueError): db.update_run(r['id'], status='completed')
    failed = db.worker_control_ack(req['id'], 'failed', 'native target unavailable')
    assert failed['status'] == 'failed'
    assert db.list_worker_controls(r['id']) == [failed]
    assert db.get_worker(w['id'])['status'] == 'working'
    # This test isolates legacy control semantics, not strict workflow acceptance.
    db.connect().execute("UPDATE runs SET workflow_version=0 WHERE id=?", (r["id"],))
    db.update_run(r['id'], status='completed')
    assert not db.find_stalled_workers(now=10000)
    assert not BoardService(db).board_status(r['id'], now=10000)['stalled_workers']
    with pytest.raises(ValueError): db.request_worker_control(w['id'], 'stopped')
    db.close()

def test_legacy_migration(tmp_path):
    import sqlite3
    from contextlib import closing
    path = tmp_path / 'legacy'
    # Pin the pre-control tables rather than seeding an already-upgraded database.
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL);
            INSERT INTO schema_migrations VALUES (1, 0);
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, root_path TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL, is_git INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL
            );
            INSERT INTO projects VALUES ('old', 'old-root', 'preserved', 0, 0);
            CREATE TABLE workers (
                id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                name TEXT NOT NULL, role TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
                workspace_id TEXT, current_task TEXT NOT NULL DEFAULT '', last_heartbeat_at REAL NOT NULL,
                stall_threshold_sec INTEGER NOT NULL DEFAULT 300, stalled_alerted INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE (run_id, name)
            );
        """)
    with Database(path) as db:
        assert db.migrate() == SCHEMA_VERSION
        assert db.get_project('old')['name'] == 'preserved'
    with Database(path) as db:
        assert db.get_project('old')['name'] == 'preserved'
        assert 'agent_id' in {r['name'] for r in db.connect().execute('PRAGMA table_info(workers)')}

def test_binding_and_control_boundaries(tmp_path):
    db = Database(tmp_path / 'db')
    r = db.create_run(mode='boost', title='test', project_root=tmp_path)
    w = db.upsert_worker(r['id'], 'coder', role='coder', agent_id='native')
    with pytest.raises(ValueError): db.request_worker_control(w['id'], 'working')
    with pytest.raises(ValueError): db.upsert_worker(r['id'], 'coder', role='coder', agent_id='other')
    req = db.request_worker_control(w['id'], 'killed')
    for result in (123, {}, [], None, ' '):
        with pytest.raises(ValueError): db.worker_control_ack(req['id'], 'applied', result)
    ack = db.worker_control_ack(req['id'], 'applied', 'native interrupt confirmed')
    with pytest.raises(ValueError): db.upsert_worker(r['id'], 'coder', role='coder', status='working')
    # This test isolates legacy control semantics, not strict workflow acceptance.
    db.connect().execute("UPDATE runs SET workflow_version=0 WHERE id=?", (r["id"],))
    db.update_run(r['id'], status='completed')
    assert db.worker_control_ack(req['id'], 'applied', ack['result']) == ack
    db.close()

@pytest.mark.parametrize('outcome', ['applied', 'failed'])
def test_ack_publishes_persisted_worker(tmp_path, outcome):
    import asyncio
    from orchestrator.board import BoardService
    from orchestrator.rpc_handlers import EventBus, RpcDispatcher
    from orchestrator.workspace_mgr import WorkspaceManager

    async def exercise():
        db = Database(tmp_path / 'events.db')
        try:
            run = db.create_run(mode='boost', title='events', project_root=tmp_path)
            worker = db.upsert_worker(run['id'], 'coder', role='coder', status='working', agent_id='native')
            request = db.request_worker_control(worker['id'], 'stopped')
            bus = EventBus()
            _, queue = bus.subscribe(run['id'])
            dispatcher = RpcDispatcher(db, BoardService(db), WorkspaceManager(db), bus)
            args = dict(request_id=request['id'], outcome=outcome, result='native tool evidence')
            for _ in range(2):
                ack = dispatcher.dispatch('worker_control_ack', args)
                await asyncio.sleep(0)
                events = []
                while not queue.empty():
                    events.append(queue.get_nowait())
                assert events[0]['event'] == 'worker_control_updated'
                assert events[0]['data']['control_request'] == ack
                persisted = db.get_worker(worker['id'])
                assert persisted['status'] == ('stopped' if outcome == 'applied' else 'working')
                assert [e['event'] for e in events] == (['worker_control_updated', 'worker_updated'] if outcome == 'applied' else ['worker_control_updated'])
                if outcome == 'applied':
                    assert events[1]['data'] == {'run_id': run['id'], 'worker': persisted}
        finally:
            db.close()

    asyncio.run(exercise())


def test_f3_worker_control_visibility_and_demotion():
    from test_dashboard_behavior import run_dashboard

    run_dashboard(r'''(()=>{
      state.loadState='ready';
      state.workspaces=[{id:'ws1',mode:'snapshot',status:'active',path:'/tmp/ws1'}];
      state.selectedWorkerId='w1';
      state.controlRequests=[];

      // 1. Inactive runs completely hide pause/stop buttons & control area
      for (const runStatus of ['completed','archived','failed']) {
        state.run={id:'r',mode:'swarm',status:runStatus};
        state.workers=[{id:'w1',name:'coder',role:'coder',status:'working',agent_id:'nat-1',workspace_id:'ws1'}];
        renderInspector();
        const html=el.inspectorBody.innerHTML;
        assert.ok(!html.includes('data-action="status-stopped"'),`${runStatus} run must hide pause button`);
        assert.ok(!html.includes('data-action="status-killed"'),`${runStatus} run must hide kill button`);
        assert.ok(!html.includes('data-inspector-region="worker-controls"'),`${runStatus} run must hide control panel`);
      }

      // 2. Active run with unbound worker hides control buttons completely
      state.run={id:'r',mode:'swarm',status:'active'};
      state.workers=[{id:'w1',name:'coder',role:'coder',status:'working',agent_id:null,workspace_id:'ws1'}];
      renderInspector();
      assert.ok(!el.inspectorBody.innerHTML.includes('data-action="status-stopped"'));
      assert.ok(!el.inspectorBody.innerHTML.includes('data-action="status-killed"'));
      assert.ok(!el.inspectorBody.innerHTML.includes('data-inspector-region="worker-controls"'));

      // 3. Active run with stopped or killed worker hides control buttons completely
      for (const st of ['stopped','killed']) {
        state.workers=[{id:'w1',name:'coder',role:'coder',status:st,agent_id:'nat-1',workspace_id:'ws1'}];
        renderInspector();
        assert.ok(!el.inspectorBody.innerHTML.includes('data-action="status-stopped"'),`${st} worker must hide pause`);
        assert.ok(!el.inspectorBody.innerHTML.includes('data-action="status-killed"'),`${st} worker must hide kill`);
        assert.ok(!el.inspectorBody.innerHTML.includes('data-inspector-region="worker-controls"'));
      }

      // 4. Active bound working/waiting worker demotes buttons into collapsed secondary <details>
      for (const st of ['working','waiting']) {
        state.workers=[{id:'w1',name:'coder',role:'coder',status:st,agent_id:'nat-1',workspace_id:'ws1'}];
        renderInspector();
        const html=el.inspectorBody.innerHTML;
        const idxChanges=html.indexOf('data-inspector-region="changes"');
        const idxTech=html.indexOf('data-inspector-region="tech-details"');
        const idxControls=html.indexOf('data-inspector-region="worker-controls"');
        assert.ok(idxControls>idxTech && idxTech>idxChanges,'controls must be demoted below changes & tech-details');
        const detailsTag=html.match(/<details[^>]*data-inspector-region="worker-controls"[^>]*>/)[0];
        assert.ok(!/\bopen\b/.test(detailsTag),'worker-controls <details> must be collapsed by default');
        assert.ok(html.includes('成员控制（紧急干预）'));
        assert.ok(html.includes('data-action="status-stopped"'));
        assert.ok(html.includes('data-action="status-killed"'));
      }
    })()''')


def test_f3_worker_control_202_pending_elapsed_tick_and_sse_receipts():
    from test_dashboard_behavior import run_dashboard

    run_dashboard(r'''(async()=>{
      state.loadState='ready';
      state.selectedRunId='r1';
      state.run={id:'r1',project_id:'p1',mode:'swarm',status:'active'};
      state.workers=[{id:'w1',name:'coder',role:'coder',status:'working',agent_id:'nat-1',workspace_id:'ws1'}];
      state.workspaces=[{id:'ws1',mode:'snapshot',status:'active',path:'/tmp/ws1'}];
      state.selectedWorkerId='w1';
      connectEventSource('r1');
      const stream=streams.at(-1);

      // Submit pause control request and validate HTTP 202 + acceptControlResponse contract
      const btn=testNode();
      btn.setAttribute('data-worker-id','w1');
      const reqPromise=runInspectorAction('status-stopped',btn);
      assert.equal(requests.length,1);
      assert.equal(requests[0].url,'/api/workers/w1/status');
      assert.equal(requests[0].options?.method,'POST');
      assert.deepEqual(JSON.parse(requests[0].options?.body || '{}'),{status:'stopped'});

      const createdSec=Math.floor(Date.now()/1000)-15;
      const pendingReq={
        id:'cr1',run_id:'r1',worker_id:'w1',agent_id:'nat-1',
        requested_status:'stopped',status:'pending',result:null,created_at:createdSec,
      };
      requests[0].resolve({ok:true,workspace_preserved:true,control_request:pendingReq},202);
      await reqPromise;

      // Worker stays working while pending; control buttons disabled while pending
      assert.equal(state.workers[0].status,'working');
      assert.equal(state.controlRequests.length,1);
      let html=el.inspectorBody.innerHTML;
      const idxAlerts=html.indexOf('data-inspector-region="alerts"');
      const idxSummary=html.indexOf('data-inspector-region="summary"');
      assert.ok(idxAlerts>=0 && idxSummary>idxAlerts,'pending status bar must appear at top in alerts region');
      assert.ok(html.includes('control-status-bar is-pending'));
      assert.ok(html.includes('已提交暂停请求 · 等待协调者下一次轮询执行原生中断'));
      assert.ok(html.includes('通常 ≤30 秒，已等待'));
      assert.ok(html.includes('工作区文件保留；暂停生效后需在 Codex 终端指示恢复或重派'));
      assert.match(html,/class="control-wait-elapsed[^"]*" data-control-created="[^"]+">\d+s<\/strong>/);
      assert.match(html,/data-action="status-stopped"[^>]*disabled/);
      assert.match(html,/data-action="status-killed"[^>]*disabled/);

      // tickHeartbeats updates pending elapsed seconds in place without full re-render
      const elapsedNode=testNode();
      elapsedNode.setAttribute('data-control-created',String(Math.floor(Date.now()/1000)-42));
      el.inspectorBody.querySelectorAll=(sel)=>sel==='.control-wait-elapsed[data-control-created]'?[elapsedNode]:[];
      tickHeartbeats();
      assert.match(elapsedNode.textContent,/^(42|43)s$/);

      // SSE worker_control_updated flips pending -> applied receipt
      stream.events.worker_control_updated({data:JSON.stringify({
        run_id:'r1',
        control_request:{...pendingReq,status:'applied',result:'interrupt_agent confirmed',resolved_at:Math.floor(Date.now()/1000)},
      })});
      html=el.inspectorBody.innerHTML;
      assert.ok(!html.includes('control-status-bar is-pending'));
      assert.ok(html.includes('control-receipt is-applied'));
      assert.ok(html.includes('已执行'));
      assert.ok(html.includes('interrupt_agent confirmed'));

      // SSE worker_control_updated flips -> failed receipt (XSS escaped + Codex terminal hint)
      stream.events.worker_control_updated({data:JSON.stringify({
        run_id:'r1',
        control_request:{...pendingReq,id:'cr2',status:'failed',result:'<img src=x onerror=1> target missing',resolved_at:Math.floor(Date.now()/1000)},
      })});
      html=el.inspectorBody.innerHTML;
      assert.ok(html.includes('control-receipt is-failed'));
      assert.ok(html.includes('执行失败'));
      assert.ok(html.includes('&lt;img src=x onerror=1&gt; target missing'));
      assert.ok(!html.includes('<img src=x'));
      assert.ok(html.includes('Codex 终端'));

      // Historical control receipts still render when run ends, while buttons stay hidden
      state.run.status='completed';
      state.workers[0].status='stopped';
      renderInspector();
      html=el.inspectorBody.innerHTML;
      assert.ok(html.includes('control-receipt is-applied'));
      assert.ok(html.includes('control-receipt is-failed'));
      assert.ok(!html.includes('data-action="status-stopped"'));
      assert.ok(!html.includes('data-inspector-region="worker-controls"'));

      // acceptControlResponse strictly preserves 202 contract validation
      assert.throws(()=>acceptControlResponse({ok:true,workspace_preserved:false,control_request:pendingReq},'w1','stopped'));
      assert.throws(()=>acceptControlResponse({ok:true,workspace_preserved:true,control_request:{...pendingReq,status:'applied'}},'w1','stopped'));
    })()''')
