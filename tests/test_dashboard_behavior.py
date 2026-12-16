import pathlib
import re
import subprocess
from html.parser import HTMLParser

import pytest

APP = pathlib.Path(__file__).parents[1] / 'plugin/src/orchestrator/web/app.js'

def test_dashboard_control_behavior():
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync(process.argv[1], 'utf8');
function fn(name) {
 const start = source.indexOf('  function ' + name + '(');
 const end = source.indexOf('\n  function ', start + 1);
 assert.ok(start >= 0, name + ' missing');
 return source.slice(start, end);
}
const state = {run:{status:'active'}, workers:[{id:'w',status:'working',agent_id:'a'}], controlRequests:[]};
const ctx = {state, PAGE_MODE:'boost', getHeartbeatAgeSec:()=>400, renderInspector:()=>{}};
vm.createContext(ctx);
for (const name of ['escapeHtml','isSwarmDashboard','isWorkerStalled','upsertControlRequest','renderWorkerControl','acceptControlResponse']) vm.runInContext(fn(name),ctx);
const req={id:'r',run_id:'run',worker_id:'w',agent_id:'a',requested_status:'stopped',status:'pending',result:null};
ctx.acceptControlResponse({ok:true,control_request:req,workspace_preserved:true},'w','stopped');
assert.equal(state.workers[0].status,'working');
assert.equal(state.controlRequests[0].status,'pending');
ctx.upsertControlRequest({...req,status:'failed',result:'<img onerror="bad">'});
assert.ok(ctx.renderWorkerControl(state.workers[0]).includes('&lt;img'));
assert.ok(!ctx.renderWorkerControl(state.workers[0]).includes('<img'));
assert.throws(()=>ctx.acceptControlResponse({ok:true},'w','stopped'));
assert.equal(ctx.isWorkerStalled({status:'stopped',stalled_alerted:1}),false);
const toggles = {};
const node = {getAttribute:(key)=>({'data-status':'stopped','data-alerted':'1'}[key]),classList:{toggle:(key,value)=>toggles[key]=value},closest:()=>null};
ctx.el = {workersList:{querySelectorAll:()=>[node]}};
ctx.formatAge = String;
vm.runInContext(fn('tickHeartbeats'),ctx);
ctx.tickHeartbeats();
assert.equal(toggles['tint-danger'],false);
state.run.status='completed';
node.getAttribute=(key)=>({'data-status':'working','data-alerted':'1'}[key]);
ctx.tickHeartbeats();
assert.equal(toggles['tint-danger'],false);
assert.equal(ctx.isWorkerStalled({status:'working',stalled_alerted:1}),false);
'''
    result = subprocess.run(['node', '-e', script, str(APP)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

def test_switch_run_refreshes_heading():
    run_dashboard(r'''(async()=>{
      state.run={id:'old',title:'Old title',status:'active'};
      state.selectedRunId='old';state.runs=[state.run,{id:'new',title:'New title',status:'completed'}];
      const selected=selectRun('new');
      requests[0].resolve({run:{id:'new',project_id:'p',mode:'swarm',title:'Snapshot title',status:'completed'},workers:[],control_requests:[]});
      await selected;
      assert.equal(state.run.id,'new');
      assert.equal(el.runTitleHeading.textContent,'Snapshot title');
      assert.equal(el.runTitleHeading.title,'Snapshot title (new)');
      assert.equal(el.runStatusBadge.textContent,labelRunStatus('completed'));
      assert.ok(streams[0].url.includes('run_id=new'));
    })()''')


# Load the real browser module in a tiny DOM shell; only browser IO is substituted.
HARNESS = r"""
const fs=require('fs'), vm=require('vm'), assert=require('assert');
const source=fs.readFileSync(process.argv[1],'utf8');
function node() {
 const classes=new Set(), attributes={}, events={};
 return {innerHTML:'',textContent:'',value:'',style:{},dataset:{},disabled:false,isConnected:true,inert:false,scrollTop:0,scrollHeight:0,clientHeight:100,
 classList:{add:(x)=>classes.add(x),remove:(x)=>classes.delete(x),contains:(x)=>classes.has(x),toggle:(x,v)=>v?classes.add(x):classes.delete(x)},
 setAttribute(k,v){attributes[k]=String(v)},removeAttribute(k){delete attributes[k]},getAttribute(k){return attributes[k]??null},
 addEventListener(type,listener){(events[type]??=[]).push(listener)},dispatchEvent(event){for(const listener of events[event.type]||[])listener(event)},
 querySelectorAll(){return []},querySelector(q){return q==='.toast-close'?node():null},matches(){return false},
 appendChild(){},getBoundingClientRect(){return {width:1000,height:600}},getClientRects(){return [{}]},closest(){return null},focus(){document.activeElement=this},contains(target){return this===target}};
}
const nodes=new Map(), requests=[], streams=[], intervals=new Map();let nextInterval=0;
const links=['boost','teamwork','swarm'].flatMap(mode=>['chooser','nav'].map(kind=>{const link=node();link.dataset.modeLink=mode;nodes.set(kind+'-'+mode,link);return link}));
const tabs=['overview','board','members','graph'].map(name=>{const tab=node();tab.setAttribute('data-tab',name);return tab});
const background=[node(),node(),node()];
const document=Object.assign(node(),{activeElement:null,getElementById:(id)=>{if(!nodes.has(id))nodes.set(id,node());return nodes.get(id)},querySelectorAll:(selector)=>selector==='[data-mode-link]'?links:selector==='.tab-item'?tabs:selector==='.mode-bar, .topbar, .main-pane'?background:[],createElement:node,documentElement:node()});
document.getElementById('exportMenu').classList.add('hidden');
class EventSource {static CONNECTING=0;constructor(url){this.url=url;this.events={};streams.push(this)}addEventListener(n,f){this.events[n]=f}close(){this.closed=true}}
const ctx={document,URLSearchParams,EventSource,console,Map,Set,Date,encodeURIComponent,setImmediate,requestAnimationFrame:(f)=>f(),setTimeout:()=>0,clearTimeout(){},setInterval:(f)=>{intervals.set(++nextInterval,f);return nextInterval},clearInterval:(id)=>intervals.delete(id),CSS:{escape:String},
 window:Object.assign(node(),{location:{search:process.argv[3]||'',pathname:process.argv[2]||'/swarm',replace(url){this.redirected=url}},history:{replaceState(_a,_b,url){ctx.window.location.pathname=url.split('?')[0];ctx.window.location.search=url.includes('?')?'?'+url.split('?')[1]:''}},matchMedia:()=>({matches:ctx.window.reducedMotion===true}),innerWidth:1200}),
 fetch:(url,options)=>new Promise((resolve,reject)=>requests.push({url,options,resolve:(data,status=200)=>resolve({ok:status>=200&&status<300,status,headers:{get:()=> 'application/json'},json:async()=>data}),reject}))};
vm.createContext(ctx);
vm.runInContext(source.replace('  init();','  globalThis.runTest = (code) => eval(code);'),ctx);
ctx.assert=assert;ctx.requests=requests;ctx.streams=streams;ctx.nodes=nodes;ctx.intervals=intervals;ctx.testNode=node;ctx.background=background;ctx.readTestJson=(p)=>JSON.parse(fs.readFileSync(p,'utf8'));
async function run(code){await ctx.runTest(code)}
"""


def run_dashboard(code, path='/swarm', search=''):
    result = subprocess.run(
        ['node', '-e', HARNESS + '\nconst timeout=setTimeout(()=>{console.error("Unresolved test");process.exit(1)},1500);run(' + repr(code) + ').then(()=>clearTimeout(timeout)).catch(e=>{clearTimeout(timeout);console.error(e);process.exitCode=1});', str(APP), path, search],
        capture_output=True, text=True, encoding='utf-8',
    )
    assert result.returncode == 0, result.stderr


def test_open_explorer_toasts_distinguish_acceptance_pending_and_failure():
    run_dashboard(r'''(async()=>{
      const button=testNode(), toasts=[];
      button.setAttribute('data-workspace-id','ws a');
      el.toastContainer.appendChild=node=>toasts.push(node);
      for (const [data,status,variant,message] of [
        [{ok:false,status:'pending',path:'/test'},202,'info','尚未确认目录打开结果'],
        [{ok:true,status:'accepted',path:'/test'},200,'success','已提交打开请求'],
        [{ok:false,detail:'xdg-open exited with status 4'},500,'error','xdg-open exited with status 4'],
      ]) {
        const opening=runInspectorAction('open-explorer',button);
        const request=requests.at(-1);
        assert.equal(request.url,'/api/workspaces/ws%20a/open-explorer');
        request.resolve(data,status);
        await opening;
        assert.equal(toasts.at(-1).className,'toast toast-'+variant);
        assert.ok(toasts.at(-1).innerHTML.includes(message));
        assert.ok(!toasts.at(-1).innerHTML.includes('已打开本地目录'));
      }
    })()''')


def test_selection_clears_old_details_and_owns_aba_responses():
    run_dashboard(r'''(async()=>{
      state.selectedProjectId='p'; state.runs=[{id:'A',title:'A'},{id:'B',title:'B'}];
      state.run={id:'old',title:'Old'};state.messages=[{seq:1,body_md:'old'}];
      const a1=selectRun('A');
      assert.equal(state.run,null);assert.equal(state.messages.length,0);
      assert.equal(el.humanSendBtn.disabled,true);assert.equal(state.loadState,'loading');
      const b=selectRun('B'), a2=selectRun('A');
      requests[2].resolve({run:{id:'A',project_id:'p',mode:'swarm',title:'Newest A'},workers:[],messages:[]});await a2;
      requests[1].resolve({run:{id:'B',project_id:'p',mode:'swarm',title:'Late B'},workers:[],messages:[]});await b;
      requests[0].resolve({run:{id:'A',project_id:'p',mode:'swarm',title:'Old A'},workers:[],messages:[]});await a1;
      assert.equal(state.run.title,'Newest A');assert.equal(streams.length,1);assert.ok(streams[0].url.includes('run_id=A'));
      const oldStream=streams[0];const next=selectRun('B');assert.equal(oldStream.closed,true);
      oldStream.events.board_message({data:JSON.stringify({seq:9,run_id:'B',body_md:'stale stream'})});
      assert.equal(state.messages.length,0);
      requests[3].reject(new Error('snapshot offline'));await next;
      assert.equal(state.loadState,'error');assert.ok(el.contextStatus.textContent.includes('snapshot offline'));
      assert.equal(el.humanSendBtn.disabled,true);assert.equal(state.run,null);assert.equal(streams.length,1);
    })()''')


def test_project_lists_ignore_late_a_b_a_requests():
    run_dashboard(r'''(async()=>{
      const a1=loadRuns('A'), b=loadRuns('B'), a2=loadRuns('A');
      requests[2].resolve({runs:[]});await a2;
      requests[1].resolve({runs:[{id:'B-old'}]});await b;
      requests[0].resolve({runs:[{id:'A-old'}]});await a1;
      assert.equal(state.selectedProjectId,'A');assert.equal(state.runs.length,0);assert.equal(requests.length,3);
    })()''')


def test_log_is_summary_first_expandable_escaped_and_persistent():
    for mode_path in ('/boost', '/teamwork', '/swarm'):
        run_dashboard(r'''(()=>{
          assert.equal(state.activeTab,'overview');
          assert.equal(isSwarmDashboard(),true);
          state.messages=[{seq:1,sender:'coder',summary:'<img src=x onerror=alert(1)>',body_md:'A'.repeat(260)+'<img src=x onerror=alert(2)>',channel:'main'}];
          renderBoardFeed();
          assert.ok(!el.boardFeed.innerHTML.includes('<img'));
          assert.ok(el.boardFeed.innerHTML.includes('&lt;img'));
          assert.ok(el.boardFeed.innerHTML.includes('is-clamped'));
          assert.ok(el.boardFeed.innerHTML.includes('展开全文'));
          state.expandedMessages.add('1');renderBoardFeed();
          assert.ok(!el.boardFeed.innerHTML.includes('is-clamped'));
          assert.ok(el.boardFeed.innerHTML.includes('收起全文'));
          upsertBoardMessage({seq:2,sender_role:'verifier',summary:'verified',body_md:'second'});
          assert.ok(el.boardFeed.innerHTML.includes('收起全文'));
          assert.equal(inferSenderRole({sender:'coder'}),'unknown');
          assert.equal(getWorkspaceUnmergedCount({id:'w'},{}),null);
          assert.ok(renderMemberRow({id:2,name:'x',workspace_id:'w'}).includes('职责未知'));
          assert.equal(messageSummary({body_md:'x'.repeat(500)}).length,161);
          assert.equal(messageSummary({}),'未填写摘要或正文');
        })()''', path=mode_path)


def test_boost_and_teamwork_zero_step_overview_and_worker_hive():
    for mode_path, mode_name in (('/boost', 'boost'), ('/teamwork', 'teamwork')):
        run_dashboard(r'''(()=>{
          const mode=window.location.pathname.slice(1);
          state.loadState='ready';
          state.run={id:'r1',mode,status:'completed',title:'Focus run',codex_model:'gpt-6.2-sol',codex_reasoning_effort:'ultra'};
          state.taskPacket={status:'active',title:'Focus goal',goal:'Deliver clean fix',acceptance_criteria:['Tests pass']};
          state.workflow={steps:[],artifacts:[],verifications:[],blockers:[]};
          state.workers=[{id:'w1',name:'coder1',role:'coder',status:'stopped',model:'gpt-6.2-sol',reasoning_effort:'high'}];
          state.messages=[{seq:1,sender:'coordinator',summary:'Done',channel:'main'}];
          renderOverview();
          assert.ok(el.overviewContent.innerHTML.includes('ag-overview'));
          assert.ok(el.overviewContent.innerHTML.includes('验收标准'));
          assert.ok(el.overviewContent.innerHTML.includes('Tests pass'));
          assert.ok(el.overviewContent.innerHTML.includes('gpt-6.2-sol'));
          const hive=renderSwarmHive();
          assert.ok(hive.includes('data-worker-id="w1"'));
          assert.ok(hive.includes('coder1'));
          assert.ok(hive.includes('gpt-6.2-sol'));
        })()''', path=mode_path)


def test_invalid_json_is_not_success():
    run_dashboard(r'''(async()=>{
      // Override the transport, preserving the production response parser.
      fetch=async()=>({ok:true,headers:{get:()=> 'application/json'},json:async()=>{throw new SyntaxError('bad JSON')}});
      await assert.rejects(apiRequest('/bad'),/bad JSON/);
    })()''')


def test_old_human_receipt_cannot_clear_new_context_draft():
    run_dashboard(r'''(async()=>{
      state.selectedRunId='A';state.run={id:'A',status:'active'};state.loadState='ready';
      el.humanChannelSelect.value='human';el.humanMessageInput.value='old draft';
      const sent=handleHumanSubmit({preventDefault(){}});
      const next=selectRun('B');el.humanMessageInput.value='new draft';
      requests[0].resolve({message:{seq:7,run_id:'A',body_md:'old draft'}});await sent;
      assert.equal(state.messages.length,0);assert.equal(el.humanMessageInput.value,'new draft');assert.equal(el.humanSendBtn.disabled,true);
      requests[1].resolve({run:{id:'B',project_id:'p',mode:'swarm',status:'active'},workers:[],messages:[]});await next;
      assert.equal(state.loadState,'ready');
    })()''')


def test_overview_prioritizes_current_members_and_bounds_goal():
    run_dashboard(r'''(()=>{
      state.run={id:'A',status:'active'};state.loadState='ready';state.taskPacket={goal:'long goal '.repeat(300)};
      state.workers=[{id:1,role:'coder',name:'live',status:'working',current_task:'Fix'}, {id:2,role:'verifier',name:'paused',status:'stopped'}];
      renderOverview();
      assert.ok(el.overviewContent.innerHTML.includes('overview-goal-details'));
      assert.ok(el.overviewContent.innerHTML.includes('retired-members'));
      assert.ok(el.overviewContent.innerHTML.includes('overview-columns'));
      assert.ok(el.overviewContent.innerHTML.indexOf('@live') < el.overviewContent.innerHTML.indexOf('retired-members'));
    })()''')


def test_default_entry_selects_active_project_and_explicit_url_wins():
    run_dashboard(r'''(async()=>{
      const urls=[];
      const active={id:'active',project_id:'busy',mode:'swarm',status:'active'};
      const archive={id:'archive',project_id:'old',mode:'swarm',status:'completed'};
      const data={
        '/api/projects':{projects:[{id:'old',name:'Old'},{id:'busy',name:'Busy'}]},
        '/api/runs?status=active&mode=swarm':{runs:[active]},
        '/api/runs?project_id=busy&mode=swarm':{runs:[active]},
        '/api/runs?project_id=old&mode=swarm':{runs:[archive]},
        '/api/runs/archive':{run:archive,project:{id:'old'}},
        '/api/runs/active/snapshot':{run:active,workers:[],messages:[]},
        '/api/runs/archive/snapshot':{run:archive,workers:[],messages:[]},
      };
      fetch=async(url)=>{urls.push(url);assert.ok(url in data,url);return {ok:true,headers:{get:()=> 'application/json'},json:async()=>data[url]}};
      await loadProjects();assert.equal(state.selectedProjectId,'busy');assert.equal(state.selectedRunId,'active');
      assert.equal(urls.filter(u=>u.endsWith('/snapshot')).length,1);
      state.selectedProjectId=null;state.selectedRunId=null;window.location.search='?project_id=old&run_id=archive';urls.length=0;
      await loadProjects();assert.equal(state.selectedProjectId,'old');assert.equal(state.selectedRunId,'archive');
      assert.ok(!urls.includes('/api/runs?status=active&mode=swarm'));
      assert.equal(state.loadState,'ready');
    })()''')


def test_late_project_list_cannot_overwrite_user_selection():
    run_dashboard(r'''(async()=>{
      const projects=loadProjects();const selected=selectRun('manual');
      requests[1].resolve({run:{id:'manual',project_id:'p',mode:'swarm'},workers:[],messages:[]});await selected;
      requests[0].resolve({projects:[{id:'other'}]});await projects;
      assert.equal(state.selectedRunId,'manual');assert.equal(requests.length,2);
      assert.equal(state.loadState,'ready');
    })()''')


def test_diff_is_unknown_until_requested_and_failure_is_visible():
    run_dashboard(r'''(async()=>{
      state.workers=[{id:'w',name:'w',workspace_id:'ws'}];state.selectedWorkerId='w';state.workspaces=[{id:'ws'}];
      renderInspector();assert.ok(!el.inspectorBody.innerHTML.includes('工作树干净'));
      upsertWorkspace({id:'ws',status:'active'});assert.equal(requests.length,0);
      const diff=loadWorkspaceDiff('ws');requests[0].reject(new Error('permission denied'));await diff;
      assert.ok(el.inspectorBody.innerHTML.includes('permission denied'));assert.ok(!el.inspectorBody.innerHTML.includes('工作树干净'));
    })()''')


def test_successful_human_send_preserves_new_text_in_same_task():
    run_dashboard(r'''(async()=>{
      state.run={id:'A',status:'active'};state.selectedRunId='A';state.loadState='ready';el.humanMessageInput.value='sent';
      const sent=handleHumanSubmit({preventDefault(){}});el.humanMessageInput.value='next draft';
      requests[0].resolve({message:{seq:1,body_md:'sent'}});await sent;
      assert.equal(el.humanMessageInput.value,'next draft');assert.equal(state.messages.length,1);
    })()''')


def test_inspected_diff_overrides_old_backend_summary_count():
    run_dashboard(r'''(()=>{
      const ws={id:'ws',unmerged_files_count:0};const worker={id:'w',name:'w',workspace_id:'ws',unmerged_files_count:0};
      state.workspaces=[ws];state.diffByWorkspace.set('ws',{dirty_count:2,files:[{path:'a.py'},{path:'b.py'}]});
      assert.equal(getWorkspaceUnmergedCount(ws,worker),2);
      assert.ok(renderMemberRow(worker).includes('2 处变更'));
      assert.ok(!renderMemberRow(worker).includes('上次检查无变更'));
    })()''')


def test_root_chooser_does_not_load_dashboard_and_keeps_project_context():
    run_dashboard(r'''(async()=>{
      await init();
      assert.equal(requests.length,0);assert.equal(streams.length,0);
      assert.equal(el.dashboardShell.classList.contains('hidden'),true);
      assert.equal(el.modeChooser.classList.contains('hidden'),false);
      for(const mode of ['boost','teamwork','swarm']) {
        assert.equal(nodes.get('chooser-'+mode).getAttribute('href'),'/'+mode+'?project_id=project-one');
      }
    })()''', path='/', search='?project_id=project-one')


@pytest.mark.parametrize('mode', ['boost', 'teamwork', 'swarm'])
def test_each_mode_filters_active_and_project_lists(mode):
    run_dashboard(r'''(async()=>{
      const mode=window.location.pathname.slice(1), urls=[];
      const run={id:'r',project_id:'p',mode,status:'active'};
      fetch=async(url)=>{
        urls.push(url);let data;
        if(url==='/api/projects')data={projects:[{id:'p'}]};
        else if(url==='/api/runs?status=active&mode='+mode)data={runs:[run]};
        else if(url==='/api/runs?project_id=p&mode='+mode)data={runs:[run]};
        else if(url==='/api/runs/r/snapshot')data={run};
        else throw Error('Unexpected URL '+url);
        return {ok:true,headers:{get:()=> 'application/json'},json:async()=>data};
      };
      await loadProjects();
      assert.equal(state.loadState,'ready');assert.equal(state.run.mode,mode);
      assert.equal(window.location.pathname,'/'+mode);assert.equal(streams.length,1);
      assert.equal(urls.filter(url=>url.startsWith('/api/runs?')).length,2);
    })()''', path='/'+mode)


@pytest.mark.parametrize('mode', ['boost', 'teamwork', 'swarm'])
def test_legacy_root_run_link_resolves_exact_id_to_canonical_mode(mode):
    run_dashboard(r'''(async()=>{
      const mode=new URLSearchParams(window.location.search).get('test_mode');
      const boot=init();assert.equal(requests.length,1);
      assert.equal(requests[0].url,'/api/runs/old');
      requests[0].resolve({run:{id:'old',project_id:'p',mode},project:{id:'p'}});
      await boot;
      const redirected=window.location.redirected;
      assert.equal(redirected.split('?')[0],'/'+mode);
      const q=new URLSearchParams(redirected.split('?')[1]);
      assert.equal(q.get('run_id'),'old');assert.equal(q.get('project_id'),'p');
      assert.equal(requests.length,1);assert.equal(streams.length,0);
    })()''', path='/', search='?run_id=old&project_id=p&test_mode='+mode)


def test_explicit_old_run_outside_latest_100_is_loaded_without_changing_mode():
    run_dashboard(r'''(async()=>{
      const old={id:'old',project_id:'p',mode:'boost',status:'completed'}, urls=[];
      const recent=Array.from({length:100},(_,i)=>({id:'new-'+i,project_id:'p',mode:'boost',status:'completed'}));
      const data={
        '/api/projects':{projects:[{id:'p'}]},
        '/api/runs/old':{run:old,project:{id:'p'}},
        '/api/runs?project_id=p&mode=boost':{runs:recent},
        '/api/runs/old/snapshot':{run:old,messages:[{seq:1,body_md:'old log'}]},
      };
      fetch=async(url)=>{urls.push(url);assert.ok(url in data,url);return {ok:true,headers:{get:()=> 'application/json'},json:async()=>data[url]}};
      await loadProjects();
      assert.equal(state.loadState,'ready');assert.equal(state.run.id,'old');
      assert.equal(state.runs.length,101);assert.ok(el.runSelect.innerHTML.includes('value="old" selected'));
      assert.equal(window.location.pathname,'/boost');assert.equal(state.selectedProjectId,'p');
      assert.equal(urls.filter(url=>url.endsWith('/snapshot')).length,1);
      assert.equal(streams.length,1);assert.ok(streams[0].url.includes('run_id=old'));
    })()''', path='/boost', search='?run_id=old')


@pytest.mark.parametrize('fault', ['mode', 'project', 'id', 'metadata', 'missing'])
def test_invalid_explicit_link_never_applies_other_task_or_opens_stream(fault):
    run_dashboard(r'''(async()=>{
      const fault=new URLSearchParams(window.location.search).get('fault');
      const run={id:'r',project_id:'p',mode:'teamwork'};
      if(fault==='mode')run.mode='swarm';
      if(fault==='project')run.project_id='other';
      if(fault==='id')run.id='other';
      fetch=async(url)=>{
        if(url==='/api/projects')return {ok:true,headers:{get:()=> 'application/json'},json:async()=>({projects:[{id:'p'}]})};
        assert.equal(url,'/api/runs/r');
        if(fault==='missing')throw Error('Run not found: r');
        return {ok:true,headers:{get:()=> 'application/json'},json:async()=>({run,project:{id:fault==='metadata'?'wrong':run.project_id}})};
      };
      state.run={id:'previous'};state.messages=[{seq:10,body_md:'previous'}];
      await loadProjects();
      assert.equal(state.loadState,'error');assert.equal(state.run,null);
      assert.equal(state.messages.length,0);assert.equal(state.runs.length,0);
      assert.equal(streams.length,0);assert.equal(el.humanSendBtn.disabled,true);
      assert.ok(el.contextStatus.textContent.includes('加载失败'));
      assert.ok(!el.overviewContent.innerHTML.includes('previous'));
    })()''', path='/teamwork', search='?run_id=r&project_id=p&fault='+fault)


@pytest.mark.parametrize('fault', ['mode', 'project', 'id'])
def test_snapshot_scope_failure_does_not_render_body_or_connect_sse(fault):
    run_dashboard(r'''(async()=>{
      const fault=new URLSearchParams(window.location.search).get('fault');
      state.selectedProjectId='p';
      const run={id:'r',project_id:'p',mode:'boost'};
      if(fault==='mode')run.mode='swarm';
      if(fault==='project')run.project_id='other';
      if(fault==='id')run.id='other';
      const selected=selectRun('r');
      requests[0].resolve({run,messages:[{seq:99,body_md:'OTHER MODE SECRET'}]});await selected;
      assert.equal(state.loadState,'error');assert.equal(state.run,null);assert.equal(state.messages.length,0);
      assert.equal(streams.length,0);assert.equal(el.humanSendBtn.disabled,true);
      assert.ok(!el.overviewContent.innerHTML.includes('OTHER MODE SECRET'));
    })()''', path='/boost', search='?fault='+fault)


def test_late_exact_link_resolution_cannot_replace_new_project_selection():
    run_dashboard(r'''(async()=>{
      const loading=loadProjects();
      requests[0].resolve({projects:[{id:'p'},{id:'other'}]});
      await new Promise(resolve=>setImmediate(resolve));
      assert.equal(requests[1].url,'/api/runs/old');
      const selected=loadRuns('other');
      requests[2].resolve({runs:[]});await selected;
      requests[1].resolve({run:{id:'old',project_id:'p',mode:'swarm'},project:{id:'p'}});await loading;
      assert.equal(state.selectedProjectId,'other');assert.equal(state.selectedRunId,null);
      assert.equal(state.runs.length,0);assert.equal(state.run,null);assert.equal(streams.length,0);
      assert.equal(requests.length,3);assert.equal(window.location.search,'?project_id=other');
    })()''', search='?project_id=p&run_id=old')


def test_empty_project_stays_empty_in_its_mode_and_manual_refresh_discovers_new_run():
    run_dashboard(r'''(async()=>{
      const urls=[];let created=false;
      const run={id:'new',project_id:'p',mode:'boost',status:'active'};
      fetch=async(url)=>{
        urls.push(url);let data;
        if(url==='/api/projects')data={projects:[{id:'p'}]};
        else if(url==='/api/runs?project_id=p&mode=boost')data={runs:created?[run]:[]};
        else if(url==='/api/runs/new')data={run,project:{id:'p'}};
        else if(url==='/api/runs/new/snapshot')data={run};
        else throw Error('Unexpected unscoped URL '+url);
        return {ok:true,headers:{get:()=> 'application/json'},json:async()=>data};
      };
      await loadProjects();
      assert.equal(state.loadState,'idle');assert.equal(state.runs.length,0);assert.equal(streams.length,0);
      assert.ok(el.overviewContent.innerHTML.includes('Boost'));assert.ok(el.runSelect.innerHTML.includes('暂无'));
      created=true;await loadProjects();
      assert.equal(state.loadState,'ready');assert.equal(state.selectedRunId,'new');
      assert.equal(window.location.pathname,'/boost');
      await loadProjects();
      assert.equal(state.selectedRunId,'new');assert.equal(state.runs.length,1);
      assert.ok(streams[0].closed);assert.equal(streams.length,2);
      assert.equal(nodes.get('nav-teamwork').getAttribute('href'),'/teamwork?project_id=p');
      assert.equal(nodes.get('nav-boost').getAttribute('aria-current'),'page');
      assert.equal(nodes.get('nav-teamwork').getAttribute('aria-current'),null);
    })()''', path='/boost', search='?project_id=p')


def test_no_active_run_chooses_latest_project_with_tasks_in_current_mode():
    run_dashboard(r'''(async()=>{
      const run={id:'recent',project_id:'busy',mode:'teamwork',status:'completed'};
      const data={
        '/api/projects':{projects:[{id:'empty'},{id:'busy'}]},
        '/api/runs?status=active&mode=teamwork':{runs:[]},
        '/api/runs?mode=teamwork':{runs:[run]},
        '/api/runs?project_id=busy&mode=teamwork':{runs:[run]},
        '/api/runs/recent/snapshot':{run},
      };
      fetch=async(url)=>{assert.ok(url in data,url);return {ok:true,headers:{get:()=> 'application/json'},json:async()=>data[url]}};
      await loadProjects();
      assert.equal(state.loadState,'ready');assert.equal(state.selectedProjectId,'busy');
      assert.equal(state.selectedRunId,'recent');
    })()''', path='/teamwork')


@pytest.mark.parametrize('fault', ['mode', 'project', 'id'])
def test_nested_run_updated_cannot_switch_selected_mode_project_or_run(fault):
    run_dashboard(r'''(async()=>{
      const fault=new URLSearchParams(window.location.search).get('fault');
      state.selectedProjectId='p';
      const run={id:'r',project_id:'p',mode:'swarm',status:'active'};
      const selected=selectRun('r');requests[0].resolve({run});await selected;
      const update={...run,title:'WRONG TASK'};
      if(fault==='mode')update.mode='teamwork';
      if(fault==='project')update.project_id='other';
      if(fault==='id')update.id='other';
      streams[0].events.run_updated({data:JSON.stringify({run_id:'r',run:update})});
      assert.equal(state.loadState,'error');assert.equal(state.run,null);assert.equal(state.runs.length,0);
      assert.equal(streams[0].closed,true);assert.equal(el.humanSendBtn.disabled,true);
      assert.ok(!el.runTitleHeading.textContent.includes('WRONG TASK'));
    })()''', search='?fault='+fault)


def test_reconnect_snapshot_uses_same_scope_and_ignores_prior_stream_after_switch():
    run_dashboard(r'''(async()=>{
      state.selectedProjectId='p';
      const run={id:'r',project_id:'p',mode:'swarm',status:'active'};
      const selected=selectRun('r');requests[0].resolve({run});await selected;
      const oldStream=streams[0];oldStream.onerror();oldStream.onopen();
      assert.equal(requests[1].url,'/api/runs/r/snapshot');
      const next=loadRuns('other');requests[2].resolve({runs:[]});await next;
      requests[1].resolve({run,messages:[{seq:9,body_md:'old message'}]});
      await new Promise(resolve=>setImmediate(resolve));
      oldStream.onerror();oldStream.onopen();
      assert.equal(requests.length,3);assert.equal(state.messages.length,0);assert.equal(state.run,null);
      assert.equal(state.selectedProjectId,'other');
    })()''')


def test_wrong_mode_list_response_is_visible_failure_not_silent_filtering():
    run_dashboard(r'''(async()=>{
      const loading=loadRuns('p');
      requests[0].resolve({runs:[{id:'other',project_id:'p',mode:'teamwork',title:'WRONG TASK'}]});
      await loading;
      assert.equal(state.loadState,'error');assert.equal(state.runs.length,0);assert.equal(state.run,null);
      assert.equal(streams.length,0);assert.equal(requests.length,1);
      assert.ok(el.contextStatus.textContent.includes('Teamwork'));
      assert.ok(!el.runSelect.innerHTML.includes('WRONG TASK'));
    })()''')


@pytest.mark.parametrize('fault', ['missing', 'project', 'mode'])
def test_invalid_legacy_root_link_stays_on_chooser_with_visible_error(fault):
    run_dashboard(r'''(async()=>{
      const fault=new URLSearchParams(window.location.search).get('fault');
      const boot=init();
      if(fault==='missing')requests[0].reject(Error('Run not found'));
      else requests[0].resolve({run:{id:'r',project_id:fault==='project'?'other':'p',mode:fault==='mode'?'invalid':'swarm'},project:{id:'p'}});
      await boot;
      assert.ok(el.modeChooserStatus.textContent.includes('打开失败'));
      assert.equal(window.location.redirected,undefined);assert.equal(requests.length,1);assert.equal(streams.length,0);
      assert.equal(el.dashboardShell.classList.contains('hidden'),true);
    })()''', path='/', search='?run_id=r&project_id=p&fault='+fault)


def test_bootstrap_error_replaces_loading_selectors_with_recoverable_controls():
    run_dashboard(r'''(async()=>{
      el.projectSelect.innerHTML='<option>加载项目中...</option>';
      el.runSelect.innerHTML='<option>暂无运行任务</option>';
      fetch=async(url)=>{
        const data=url==='/api/projects'?{projects:[{id:'p',name:'Project'}]}:{run:{id:'r',project_id:'p',mode:'swarm'},project:{id:'p'}};
        return {ok:true,headers:{get:()=> 'application/json'},json:async()=>data};
      };
      await loadProjects();
      assert.equal(state.loadState,'error');
      assert.ok(el.projectSelect.innerHTML.includes('请选择项目'));
      assert.ok(el.projectSelect.innerHTML.includes('Project'));
      assert.ok(!el.projectSelect.innerHTML.includes('加载项目中'));
      assert.equal(el.projectSelect.disabled,false);assert.equal(el.runSelect.disabled,true);
      assert.ok(el.runSelect.innerHTML.includes('未加载'));
      assert.equal(state.selectedProjectId,null);
    })()''', path='/boost', search='?run_id=r')


@pytest.mark.parametrize('older_result', ['success', 'failure'])
@pytest.mark.parametrize('newer_result', ['success', 'failure'])
def test_diff_latest_request_owns_success_and_error(older_result, newer_result):
    run_dashboard(r'''(async()=>{
      const params=new URLSearchParams(window.location.search);
      state.workers=[{id:'w',name:'w',workspace_id:'ws'}];state.selectedWorkerId='w';state.workspaces=[{id:'ws'}];
      const older=loadWorkspaceDiff('ws'), newer=loadWorkspaceDiff('ws');
      if(params.get('newer')==='failure')requests[1].reject(Error('new inspection denied'));
      else requests[1].resolve({dirty_count:2,files:[{path:'new-a.py'},{path:'new-b.py'}]});
      await newer;
      if(params.get('older')==='failure')requests[0].reject(Error('old inspection denied'));
      else requests[0].resolve({dirty_count:0,files:[]});
      await older;
      if(params.get('newer')==='failure'){
        assert.equal(state.diffByWorkspace.has('ws'),false,'stale success must not replace newer error');
        assert.equal(state.diffErrors.get('ws'),'new inspection denied');
        assert.ok(el.inspectorBody.innerHTML.includes('new inspection denied'));
      }else{
        assert.equal(state.diffByWorkspace.get('ws')?.dirty_count,2,'stale response must not replace newer diff');
        assert.equal(state.diffErrors.has('ws'),false);
        assert.ok(el.inspectorBody.innerHTML.includes('new-a.py'));
      }
      assert.ok(!el.inspectorBody.innerHTML.includes('old inspection denied'));
      assert.ok(!el.inspectorBody.innerHTML.includes('工作树干净'));
    })()''', search=f'?older={older_result}&newer={newer_result}')


@pytest.mark.parametrize('first_result', ['success', 'failure'])
def test_diff_completion_does_not_clear_other_workspace_loading(first_result):
    run_dashboard(r'''(async()=>{
      state.workers=[{id:'a',name:'a',workspace_id:'A'},{id:'b',name:'b',workspace_id:'B'}];
      state.workspaces=[{id:'A'},{id:'B'}];state.selectedWorkerId='a';
      const a=loadWorkspaceDiff('A');state.selectedWorkerId='b';const b=loadWorkspaceDiff('B');
      assert.ok(el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
      if(window.location.search.includes('failure'))requests[0].reject(Error('A denied'));
      else requests[0].resolve({dirty_count:0,files:[]});
      await a;
      assert.ok(el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'),'A completion must not clear pending B');
      assert.ok(!el.inspectorBody.innerHTML.includes('A denied'));
      requests[1].resolve({dirty_count:1,files:[{path:'B.py'}]});await b;
      assert.ok(el.inspectorBody.innerHTML.includes('B.py'));
      assert.ok(!el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
    })()''', search='?first='+first_result)


@pytest.mark.parametrize('old_result', ['success', 'failure'])
def test_diff_stale_completion_preserves_newer_pending_inspection(old_result):
    run_dashboard(r'''(async()=>{
      state.workers=[{id:'w',name:'w',workspace_id:'ws'}];state.workspaces=[{id:'ws'}];state.selectedWorkerId='w';
      const older=loadWorkspaceDiff('ws'), newer=loadWorkspaceDiff('ws');
      if(window.location.search.includes('failure'))requests[0].reject(Error('stale failure'));
      else requests[0].resolve({dirty_count:0,files:[]});
      await older;
      assert.equal(state.diffByWorkspace.has('ws'),false,'stale completion must not populate the current inspection');
      assert.equal(state.diffErrors.has('ws'),false);
      assert.ok(el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
      requests[1].resolve({dirty_count:1,files:[{path:'latest.py'}]});await newer;
      assert.ok(el.inspectorBody.innerHTML.includes('latest.py'));
      assert.ok(!el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
    })()''', search='?old='+old_result)


@pytest.mark.parametrize('renderer', ['renderWorkers', 'renderInspector'])
def test_diff_render_exception_is_not_discarded_as_a_stale_request(renderer):
    run_dashboard(r'''(async()=>{
      const renderer=new URLSearchParams(window.location.search).get('renderer');
      if(renderer==='renderWorkers')renderWorkers=()=>{throw Error('worker rendering failed')};
      else renderInspector=()=>{throw Error('inspector rendering failed')};
      const loading=loadWorkspaceDiff('ws',{silent:true});
      requests[0].resolve({dirty_count:1,files:[{path:'valid.py'}]});
      await assert.rejects(loading,/rendering failed/);
      assert.equal(state.diffByWorkspace.get('ws').dirty_count,1);
      assert.equal(state.diffErrors.has('ws'),false,'a renderer failure is not an inspection failure');
    })()''', search='?renderer='+renderer)


def test_diff_loading_survives_switch_back_to_an_earlier_pending_workspace():
    run_dashboard(r'''(async()=>{
      state.workers=[{id:'a',name:'a',workspace_id:'A'},{id:'b',name:'b',workspace_id:'B'}];
      state.workspaces=[{id:'A'},{id:'B'}];state.selectedWorkerId='a';const a=loadWorkspaceDiff('A');
      state.selectedWorkerId='b';const b=loadWorkspaceDiff('B');state.selectedWorkerId='a';renderInspector();
      assert.ok(el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'),'returning to A must still show its pending load');
      requests[1].resolve({dirty_count:0,files:[]});await b;
      assert.ok(el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
      requests[0].resolve({dirty_count:1,files:[{path:'A.py'}]});await a;
      assert.ok(el.inspectorBody.innerHTML.includes('A.py'));
    })()''')


@pytest.mark.parametrize('old_result', ['success', 'failure'])
def test_diff_context_reset_rejects_old_result_and_preserves_new_loading(old_result):
    run_dashboard(r'''(async()=>{
      const old=loadWorkspaceDiff('ws');clearRunState();
      state.workers=[{id:'w',name:'w',workspace_id:'ws'}];state.workspaces=[{id:'ws'}];state.selectedWorkerId='w';
      renderInspector();assert.ok(!el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
      const current=loadWorkspaceDiff('ws');
      if(window.location.search.includes('failure'))requests[0].reject(Error('old context failed'));
      else requests[0].resolve({dirty_count:0,files:[]});
      await old;
      assert.equal(state.diffByWorkspace.has('ws'),false);assert.equal(state.diffErrors.has('ws'),false);
      assert.ok(el.inspectorBody.innerHTML.includes('正在加载工作区文件状态'));
      requests[1].resolve({dirty_count:1,files:[{path:'current.py'}]});await current;
      assert.ok(el.inspectorBody.innerHTML.includes('current.py'));
    })()''', search='?old='+old_result)


@pytest.mark.parametrize('auto_scroll', ['true', 'false'])
def test_leaving_graph_for_board_always_stops_replay(auto_scroll):
    run_dashboard(r'''(()=>{
      state.messages=[{seq:1,sender:'coder'},{seq:2,sender:'coder'}];state.activeTab='graph';
      state.autoScroll=window.location.search.includes('true');el.boardFeed.scrollHeight=200;
      startGraphReplay();assert.equal(state.graphPlaying,true);assert.equal(intervals.size,1);
      const step=state.graphStep;switchTab('board');
      assert.equal(state.graphPlaying,false,'leaving graph must stop replay even when board auto-scrolls');
      assert.equal(state.graphPlayTimer,null);assert.equal(intervals.size,0);assert.equal(state.graphStep,step);
      assert.equal(el.graphPlayIcon.classList.contains('hidden'),false);
      assert.equal(el.graphPauseIcon.classList.contains('hidden'),true);
      assert.equal(el.boardFeed.scrollTop,state.autoScroll?200:0);
    })()''', search='?auto_scroll='+auto_scroll)


def test_graph_play_button_accessible_name_tracks_replay_state():
    run_dashboard(r'''(()=>{
      state.messages=[{seq:1,sender:'coder'},{seq:2,sender:'coder'}];
      startGraphReplay();
      assert.equal(el.graphPlayBtn.getAttribute('aria-label'),'暂停回放');
      assert.equal(el.graphPlayBtn.title,'暂停回放');
      stopGraphReplay();
      assert.equal(el.graphPlayBtn.getAttribute('aria-label'),'回放协作流');
      assert.equal(el.graphPlayBtn.title,'回放协作流');
    })()''')


def test_worker_updates_preserve_model_only_for_the_same_thread():
    run_dashboard(r'''(()=>{
      const worker={id:'a',codex_thread_id:'old',model:'gpt-6.2-sol',reasoning_effort:'low',subagents:[{thread_id:'old-helper'}]};
      const partial=mergeWorkerPreserveModel(worker,{id:'a',status:'waiting'});
      assert.equal(partial.model,worker.model);
      assert.equal(partial.reasoning_effort,'low');
      const fresh=mergeWorkerPreserveModel(worker,{id:'a',codex_thread_id:'new',model:'gpt-6.3-astra'});
      assert.equal(fresh.model,'gpt-6.3-astra');
      assert.equal(fresh.codex_thread_id,'new');
      assert.equal(fresh.reasoning_effort,null);
      assert.equal(fresh.subagents,null);
    })()''')


def test_graph_nodes_render_as_named_focusable_toggle_buttons():
    run_dashboard(r'''(()=>{
      state.workers=[{id:'w',name:'long-member-name',role:'coder',status:'working'}];renderGraph();
      const svg=el.graphCanvasHost.innerHTML.match(/<svg\b[^>]*>/)[0];
      const renderedNode=el.graphCanvasHost.innerHTML.match(/<g class="graph-node"[^>]*>/)[0];
      assert.ok(svg.includes('role="group"'),'interactive descendants must not be hidden by image semantics');
      assert.ok(renderedNode.includes('tabindex="0"'),'graph member must be keyboard focusable');
      assert.ok(renderedNode.includes('role="button"'));
      assert.ok(renderedNode.includes('aria-label="@long-member-name 开发实现 · 执行中"'));
      assert.ok(renderedNode.includes('aria-pressed="false"'));
      state.graphSelectedNode='long-member-name';renderGraph();
      assert.ok(el.graphCanvasHost.innerHTML.match(/<g class="graph-node"[^>]*>/)[0].includes('aria-pressed="true"'));
    })()''')


def test_graph_keyboard_and_mouse_share_toggle_without_page_space_scroll():
    run_dashboard(r'''(()=>{
      state.workers=[{id:'w',name:'coder',role:'coder',status:'working'}];renderGraph();bindEvents();
      const attrs={'data-node-id':'coder','data-default-stroke':'var(--primary)'}, rectAttrs={};
      const graphNode={style:{},getAttribute:k=>attrs[k]??null,setAttribute:(k,v)=>attrs[k]=v,
        closest:selector=>selector==='.graph-node'?graphNode:null,
        querySelector:selector=>selector==='rect'?{style:{},setAttribute:(k,v)=>rectAttrs[k]=v}:null};
      const svg={querySelectorAll:selector=>selector==='.graph-node'?[graphNode]:[]};
      el.graphCanvasHost.querySelector=selector=>selector==='.graph-svg'?svg:null;
      function activate(key){
        let prevented=false,stopped=false;
        el.graphCanvasHost.dispatchEvent({type:'keydown',key,target:graphNode,
          preventDefault(){prevented=true},stopPropagation(){stopped=true}});
        return {prevented,stopped};
      }
      assert.equal(activate('ArrowRight').prevented,false);assert.equal(state.graphSelectedNode,null);
      assert.equal(activate('Enter').prevented,true,'Enter must activate the focused graph member');
      assert.equal(state.graphSelectedNode,'coder');assert.equal(attrs['aria-pressed'],'true');
      assert.equal(rectAttrs.fill,'var(--bg-subtle)');
      const space=activate(' ');assert.equal(space.prevented,true,'Space must not scroll the page');assert.equal(space.stopped,true);
      assert.equal(state.graphSelectedNode,null);assert.equal(attrs['aria-pressed'],'false');
      el.graphCanvasHost.dispatchEvent({type:'mouseover',target:graphNode});
      assert.equal(state.graphHoverNode,'coder');assert.equal(attrs['aria-pressed'],'false','hover is not selection');
      el.graphCanvasHost.dispatchEvent({type:'click',target:graphNode});
      assert.equal(state.graphSelectedNode,'coder');assert.equal(attrs['aria-pressed'],'true');
      activate('Enter');assert.equal(state.graphSelectedNode,null);assert.equal(attrs['aria-pressed'],'false');
      el.graphCanvasHost.dispatchEvent({type:'mouseleave'});assert.equal(state.graphHoverNode,null);
      el.graphCanvasHost.dispatchEvent({type:'click',target:graphNode});
      el.graphCanvasHost.dispatchEvent({type:'click',target:{closest:()=>null}});
      assert.equal(state.graphSelectedNode,null);assert.equal(attrs['aria-pressed'],'false');
    })()''')


def test_main_tabs_roving_focus_and_arrow_home_end_navigation():
    run_dashboard(r'''(()=>{
      bindEvents();switchTab('overview');
      function key(index,key){let prevented=false;el.tabButtons[index].dispatchEvent({type:'keydown',key,preventDefault(){prevented=true}});assert.equal(prevented,true)}
      assert.deepEqual(el.tabButtons.map(tab=>tab.getAttribute('tabindex')),['0','-1','-1','-1']);
      key(0,'ArrowRight');assert.equal(state.activeTab,'board');assert.equal(document.activeElement,el.tabButtons[1]);
      key(1,'End');assert.equal(state.activeTab,'graph');assert.equal(document.activeElement,el.tabButtons[3]);
      key(3,'ArrowRight');assert.equal(state.activeTab,'overview');
      key(0,'ArrowLeft');assert.equal(state.activeTab,'graph');
      key(3,'Home');assert.equal(state.activeTab,'overview');
      assert.deepEqual(el.tabButtons.map(tab=>tab.getAttribute('tabindex')),['0','-1','-1','-1']);
      document.activeElement=el.overviewContent;switchTab('members');
      assert.equal(document.activeElement,el.tabButtons[2],'a hidden overview action must not retain focus');
    })()''')


def test_channel_filters_are_toggle_buttons_and_keep_focus_when_refreshed():
    run_dashboard(r'''(()=>{
      const old=testNode(),replacement=testNode();old.setAttribute('data-channel','human');old.focus();
      el.channelTabs.contains=target=>target===old;el.channelTabs.querySelector=selector=>selector.includes('human')?replacement:null;
      state.activeChannel='human';renderChannelTabsOnly();
      const buttons=[...el.channelTabs.innerHTML.matchAll(/<button\b[^>]*>/g)].map(match=>match[0]);
      assert.ok(buttons.every(button=>!button.includes('role="tab"')),'filters do not own tabpanels');
      assert.ok(buttons.find(button=>button.includes('data-channel="human"')).includes('aria-pressed="true"'));
      assert.ok(buttons.find(button=>button.includes('data-channel="all"')).includes('aria-pressed="false"'));
      assert.equal(document.activeElement,replacement,'SSE refresh must preserve the focused filter');
    })()''')


def test_members_keep_native_button_role_and_refreshed_worker_focus():
    run_dashboard(r'''(()=>{
      state.workers=[{id:'w',name:'coder',role:'coder',status:'working'}];
      const old=testNode(),replacement=testNode();old.setAttribute('data-worker-id','w');old.closest=()=>old;old.focus();
      el.workersList.contains=target=>target===old;el.workersList.querySelector=selector=>selector.includes('w')?replacement:null;
      renderWorkers();
      assert.ok(!renderMemberRow(state.workers[0]).match(/<button\b[^>]*role="listitem"/));
      assert.ok(renderMemberRow(state.workers[0]).match(/<div[^>]*role="listitem"[^>]*>\s*<button/));
      assert.ok(el.workersList.innerHTML.includes('role="list"'));
      assert.equal(document.activeElement,replacement,'refresh must focus the replacement member button');
    })()''')


def test_inspector_repaint_restores_action_focus_and_removed_action_uses_heading():
    run_dashboard(r'''(()=>{
      state.workers=[{id:'w',name:'coder',role:'coder',status:'working'}];state.selectedWorkerId='w';
      const old=testNode(),replacement=testNode();old.setAttribute('data-action','status-stopped');old.focus();
      el.inspectorDrawer.contains=target=>target===old;el.inspectorDrawer.querySelector=selector=>selector.includes('status-stopped')?replacement:null;
      renderInspector();assert.equal(document.activeElement,replacement);
      old.focus();el.inspectorDrawer.querySelector=()=>null;renderInspector();
      assert.equal(document.activeElement,el.inspectorTitle,'a removed/disabled action has an explicit stable destination');
    })()''')


def test_inspector_refresh_focus_moves_to_heading_when_workspace_disappears():
    run_dashboard(r'''(()=>{
      state.workers=[{id:'w',name:'coder',status:'working'}];state.selectedWorkerId='w';
      el.refreshDiffBtn.setAttribute('id','refreshDiffBtn');el.refreshDiffBtn.focus();
      el.inspectorDrawer.contains=target=>target===el.refreshDiffBtn;
      el.inspectorDrawer.querySelector=selector=>selector==='#refreshDiffBtn'?el.refreshDiffBtn:null;
      el.refreshDiffBtn.closest=selector=>selector==='.hidden'&&el.refreshDiffBtn.classList.contains('hidden')?el.refreshDiffBtn:null;
      renderInspector();assert.equal(document.activeElement,el.inspectorTitle,'a now-hidden header action must not retain focus');
    })()''')


@pytest.mark.parametrize('width', [800, 1200])
def test_inspector_entry_close_escape_and_responsive_modal_focus(width):
    run_dashboard(r'''(async()=>{
      bindEvents();window.innerWidth=Number(new URLSearchParams(window.location.search).get('width'));
      const trigger=testNode(),replacement=testNode();trigger.setAttribute('data-worker-id','w');trigger.closest=selector=>selector==='[data-worker-id]'?trigger:null;
      trigger.focus();state.workers=[{id:'w',name:'coder',status:'working'}];
      el.workersList.querySelector=()=>replacement;
      await selectWorkerAndOpenInspector('w');trigger.isConnected=false;
      assert.equal(document.activeElement,el.inspectorTitle,'opening must enter inspector after member repaint');
      const modal=window.innerWidth<=1080;
      assert.equal(el.inspectorDrawer.getAttribute('role'),modal?'dialog':'complementary');
      assert.equal(el.inspectorDrawer.getAttribute('aria-modal'),modal?'true':null);
      assert.ok(background.every(node=>node.inert===modal));
      document.dispatchEvent({type:'keydown',key:'Escape',preventDefault(){}});
      assert.equal(state.inspectorOpen,false);assert.equal(document.activeElement,replacement);
      assert.equal(el.inspectorDrawer.getAttribute('role'),'complementary');
      assert.ok(background.every(node=>node.inert===false));
      el.toggleInspectorBtn.focus();setInspectorOpen(true);window.innerWidth=800;window.dispatchEvent({type:'resize'});
      assert.equal(el.inspectorDrawer.getAttribute('aria-modal'),'true');assert.ok(background.every(node=>node.inert));
      window.innerWidth=1200;window.dispatchEvent({type:'resize'});
      assert.equal(el.inspectorDrawer.getAttribute('role'),'complementary');
      assert.equal(el.inspectorDrawer.getAttribute('aria-modal'),null);assert.ok(background.every(node=>!node.inert));
      setInspectorOpen(false);assert.equal(document.activeElement,el.toggleInspectorBtn);
    })()''', search='?width='+str(width))


def test_inspector_container_can_switch_from_landmark_to_modal_dialog():
    class DrawerParser(HTMLParser):
        drawer = None

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if attributes.get('id') == 'inspectorDrawer':
                self.drawer = (tag, attributes)

    parser = DrawerParser()
    parser.feed(APP.with_name('index.html').read_text(encoding='utf-8'))
    tag, attributes = parser.drawer
    assert tag == 'div', 'The responsive dialog needs a neutral container, not an aside with a prohibited role override'
    assert attributes['role'] == 'complementary'
    assert attributes['aria-label'] == '工作区检查器与安全操作'


def test_modal_inspector_tab_wraps_and_desktop_does_not_trap():
    run_dashboard(r'''(()=>{
      bindEvents();window.innerWidth=800;el.toggleInspectorBtn.focus();setInspectorOpen(true);
      const first=testNode(),last=testNode();el.inspectorDrawer.querySelectorAll=()=>[first,last];
      function tab(shift){let prevented=false;document.dispatchEvent({type:'keydown',key:'Tab',shiftKey:shift,preventDefault(){prevented=true}});return prevented}
      last.focus();assert.equal(tab(false),true);assert.equal(document.activeElement,first);
      first.focus();assert.equal(tab(true),true);assert.equal(document.activeElement,last);
      window.innerWidth=1200;window.dispatchEvent({type:'resize'});assert.equal(tab(false),false);
    })()''')


def test_export_menu_keyboard_navigation_escape_and_tab_exit():
    run_dashboard(r'''(()=>{
      bindEvents();el.exportMenu.classList.add('hidden');el.exportMdBtn.disabled=false;el.exportJsonBtn.disabled=false;
      el.exportMenu.querySelectorAll=()=>[el.exportMdBtn,el.exportJsonBtn];el.exportMenu.contains=target=>[el.exportMdBtn,el.exportJsonBtn].includes(target);
      function key(node,key){let prevented=false;node.dispatchEvent({type:'keydown',key,preventDefault(){prevented=true}});return prevented}
      assert.equal(key(el.exportMenuBtn,'Enter'),true);assert.equal(document.activeElement,el.exportMdBtn);
      key(el.exportMenu,'ArrowDown');assert.equal(document.activeElement,el.exportJsonBtn);
      key(el.exportMenu,'ArrowDown');assert.equal(document.activeElement,el.exportMdBtn);
      key(el.exportMenu,'End');assert.equal(document.activeElement,el.exportJsonBtn);
      key(el.exportMenu,'Home');assert.equal(document.activeElement,el.exportMdBtn);
      key(el.exportMenu,'ArrowUp');assert.equal(document.activeElement,el.exportJsonBtn);
      document.dispatchEvent({type:'keydown',key:'Escape',preventDefault(){}});
      assert.equal(el.exportMenu.classList.contains('hidden'),true);assert.equal(document.activeElement,el.exportMenuBtn);
      key(el.exportMenuBtn,' ');assert.equal(document.activeElement,el.exportMdBtn);
      assert.equal(key(el.exportMenu,'Tab'),false);assert.equal(el.exportMenu.classList.contains('hidden'),true);
      assert.equal(document.activeElement,el.exportMenuBtn,'native Tab starts from trigger, not a now-hidden item');
    })()''')


def test_reduced_motion_uses_immediate_jump_without_flash():
    run_dashboard(r'''(()=>{
      state.messages=[{seq:1,sender:'coder'}];
      window.reducedMotion=true;const row=testNode();let behavior;
      row.scrollIntoView=options=>behavior=options.behavior;el.boardFeed.querySelector=()=>row;
      jumpToSeqRow(1);assert.equal(behavior,'auto');assert.equal(row.classList.contains('msg-highlight'),false);
      assert.equal(document.activeElement,row);assert.equal(row.getAttribute('tabindex'),'-1');
      window.reducedMotion=false;jumpToSeqRow(1);assert.equal(behavior,'smooth');assert.equal(row.classList.contains('msg-highlight'),true);
    })()''')


def test_unchanged_health_and_sse_labels_do_not_rebuild_live_subtrees():
    run_dashboard(r'''(()=>{
      let healthWrites=0,sseWrites=0,healthHtml='',sseHtml='';
      Object.defineProperty(el.healthBadge,'innerHTML',{get:()=>healthHtml,set:value=>{healthWrites++;healthHtml=value}});
      Object.defineProperty(el.sseBadge,'innerHTML',{get:()=>sseHtml,set:value=>{sseWrites++;sseHtml=value}});
      state.healthOk=true;renderHealthPill();renderHealthPill();assert.equal(healthWrites,1);
      setSseBadge('connected','已连接');setSseBadge('connected','已连接');assert.equal(sseWrites,1);assert.equal(healthWrites,2);
      setSseBadge('reconnecting','重连中');assert.equal(sseWrites,2);
      state.healthOk=false;renderHealthPill();renderHealthPill();assert.equal(healthWrites,4);
    })()''')


def test_graph_deemphasis_keeps_all_labels_opaque():
    run_dashboard(r'''(()=>{
      state.workers=['a','b','isolated'].map(name=>({id:name,name,role:'coder',status:'working'}));
      state.messages=[{seq:1,sender:'a',mentions:['b']}];state.graphSelectedNode='isolated';renderGraph();
      const groups=[...el.graphCanvasHost.innerHTML.matchAll(/<g class="graph-(?:node|edge)"[^>]*>/g)].map(match=>match[0]);
      assert.ok(groups.every(group=>!group.includes('opacity:')),'text must not inherit group opacity');
      const attrs={'data-node-id':'a','data-default-stroke':'var(--primary)'},rect={style:{},setAttribute(){}};
      const graphNode={style:{},getAttribute:k=>attrs[k],setAttribute:(k,v)=>attrs[k]=v,querySelector:()=>rect};
      const edgePath={style:{},setAttribute(){}};const edge={style:{},getAttribute:k=>({'data-from':'a','data-to':'b'}[k]),querySelector:q=>q==='path'?edgePath:{setAttribute(){}}};
      el.graphCanvasHost.querySelector=()=>({querySelectorAll:q=>q==='.graph-node'?[graphNode]:[edge]});
      applyGraphHighlightInPlace();assert.ok(!graphNode.style.opacity||graphNode.style.opacity==='1');assert.ok(!edge.style.opacity||edge.style.opacity==='1');
      assert.equal(rect.style.opacity,'0.28');assert.equal(edgePath.style.opacity,'0.16');
    })()''')


@pytest.mark.parametrize('format', ['md', 'json'])
def test_actual_export_selection_returns_focus_before_request_completes(format):
    run_dashboard(r'''(async()=>{
      state.selectedRunId='r';el.exportMenu.classList.remove('hidden');
      const format=new URLSearchParams(window.location.search).get('format');
      (format==='md'?el.exportMdBtn:el.exportJsonBtn).focus();
      const exported=handleExport(format);
      assert.equal(document.activeElement,el.exportMenuBtn,'export selection must return focus before awaiting the network');
      assert.equal(el.exportMenu.classList.contains('hidden'),true);
      assert.equal(requests[0].url,'/api/runs/r/export?format='+format);
      requests[0].reject(Error('download transport stopped by test'));await exported;
      assert.equal(document.activeElement,el.exportMenuBtn);
    })()''', search='?format='+format)


@pytest.mark.parametrize('caller', ['worker', 'message'])
@pytest.mark.parametrize('outcome', ['survives', 'removed', 'outside'])
def test_sse_graph_redraw_preserves_logical_node_focus(caller, outcome):
    run_dashboard(r'''(()=>{
      state.activeTab='graph';state.swarmGraphView='mentions';
      const params=new URLSearchParams(window.location.search),outcome=params.get('outcome');
      state.workers=[{id:'w',name:'coder',status:'working',role:'coder'}];
      const old=testNode(),replacement=testNode(),external=testNode();old.setAttribute('data-node-id','coder');old.closest=selector=>selector==='.graph-node'?old:null;
      el.graphCanvasHost.contains=target=>target===old;
      el.graphCanvasHost.querySelector=selector=>selector.includes('coder')&&outcome!=='removed'?replacement:null;
      Object.defineProperty(el.graphCanvasHost,'innerHTML',{get:()=>'',set(){if(document.activeElement===old)document.activeElement=null}});
      (outcome==='outside'?external:old).focus();
      if(outcome==='removed'){state.workers=[];state.graphHideInactive=true}
      if(params.get('caller')==='worker')upsertWorker({id:'other',name:'other',role:'coder',status:'working'});
      else upsertBoardMessage({seq:1,sender:'other',channel:'main',body_md:'update'});
      assert.equal(document.activeElement,outcome==='outside'?external:outcome==='removed'?el.tabButtons[3]:replacement);
    })()''', search=f'?caller={caller}&outcome={outcome}')


@pytest.mark.parametrize('outcome', ['survives', 'removed', 'outside'])
def test_sse_graph_detail_redraw_preserves_action_and_target_focus(outcome):
    run_dashboard(r'''(()=>{
      state.activeTab='graph';state.swarmGraphView='mentions';
      const outcome=new URLSearchParams(window.location.search).get('outcome');
      state.workers=[{id:'w',name:'coder',status:'working',role:'coder'}];state.graphSelectedNode='coder';
      const old=testNode(),replacement=testNode(),external=testNode();
      old.setAttribute('data-graph-action','inspect-worker');old.setAttribute('data-worker-id','w');
      el.graphDetailBar.contains=target=>target===old;
      el.graphDetailBar.querySelector=selector=>selector.includes('inspect-worker')&&selector.includes('w')&&outcome!=='removed'?replacement:null;
      Object.defineProperty(el.graphDetailBar,'innerHTML',{get:()=>'',set(){if(document.activeElement===old)document.activeElement=null}});
      (outcome==='outside'?external:old).focus();if(outcome==='removed')state.graphSelectedNode=null;
      upsertBoardMessage({seq:1,sender:'other',channel:'main',body_md:'update'});
      assert.equal(document.activeElement,outcome==='outside'?external:outcome==='removed'?el.tabButtons[3]:replacement);
    })()''', search='?outcome='+outcome)


@pytest.mark.parametrize('attribute', ['data-worker-id', 'data-view', 'data-open-seq', 'summary'])
@pytest.mark.parametrize('outcome', ['survives', 'removed', 'outside'])
def test_sse_overview_redraw_preserves_control_identity_without_stealing_focus(attribute, outcome):
    run_dashboard(r'''(()=>{
      const params=new URLSearchParams(window.location.search),attribute=params.get('attribute'),outcome=params.get('outcome');
      state.run={id:'r',status:'active'};state.loadState='ready';
      state.workers=[{id:'w',name:'coder',status:'working',role:'coder'}];
      const old=testNode(),replacement=testNode(),external=testNode();
      if(attribute==='summary'){
        old.tagName='SUMMARY';old.closest=selector=>selector==='[data-overview-detail]'?{getAttribute:()=> 'goal'}:null;
      }else old.setAttribute(attribute,attribute==='data-worker-id'?'w':attribute==='data-view'?'members':'1');
      el.overviewContent.contains=target=>target===old;
      let rendered='';
      el.overviewContent.querySelector=selector=>rendered.includes(attribute==='summary'?'data-overview-detail="goal"':selector.slice(1,-1))?replacement:null;
      Object.defineProperty(el.overviewContent,'innerHTML',{get:()=>rendered,set(value){rendered=value;if(document.activeElement===old)document.activeElement=null}});
      (outcome==='outside'?external:old).focus();
      if(attribute==='data-open-seq')state.messages=[{seq:1,sender:'coder',body_md:'old update'}];
      if(outcome==='removed'){
        if(attribute==='data-worker-id')state.workers=[];
        else if(attribute==='data-open-seq')state.messages=Array.from({length:7},(_,i)=>({seq:i+2,sender:'coder',body_md:'new update'}));
        else state.loadState='error';
      }
      upsertWorker({id:outcome==='removed'?'other':'w',name:outcome==='removed'?'other':'coder',status:'working'});
      assert.equal(document.activeElement,outcome==='outside'?external:outcome==='removed'?el.tabButtons[0]:replacement);
    })()''', search=f'?attribute={attribute}&outcome={outcome}')


def test_sse_overview_member_retired_into_closed_details_uses_visible_tab():
    run_dashboard(r'''(()=>{
      state.run={id:'r',status:'active'};state.loadState='ready';
      state.workers=[{id:'w',name:'coder',status:'working',role:'coder'}];
      const old=testNode(),retired=testNode();old.setAttribute('data-worker-id','w');retired.getClientRects=()=>[];
      el.overviewContent.contains=target=>target===old;el.overviewContent.querySelector=()=>retired;
      let rendered='';Object.defineProperty(el.overviewContent,'innerHTML',{get:()=>rendered,set(value){rendered=value;if(document.activeElement===old)document.activeElement=null}});
      old.focus();upsertWorker({id:'w',name:'coder',status:'stopped'});
      assert.ok(rendered.includes('retired-members'));assert.ok(!state.overviewExpanded.has('retired'));
      assert.equal(document.activeElement,el.tabButtons[0],'a target inside closed details is not a focus destination');
    })()''')


@pytest.mark.parametrize('target_type', ['member', 'summary'])
def test_overview_closed_details_semantics_override_chrome_nonzero_child_rects(target_type):
    run_dashboard(r'''(()=>{
      const isSummary=new URLSearchParams(window.location.search).get('target')==='summary';
      state.run={id:'r',status:'active'};state.loadState='ready';state.workers=[{id:'w',name:'coder',status:'working'}];
      const old=testNode(),replacement=testNode(),summary=testNode(),closed=testNode();
      closed.open=false;closed.setAttribute('data-overview-detail','retired');closed.parentElement=el.overviewContent;
      closed.querySelector=selector=>selector===':scope > summary'?(isSummary?replacement:summary):null;
      replacement.closest=selector=>selector==='details:not([open])'?closed:null;
      if(isSummary){old.tagName='SUMMARY';old.closest=()=>closed}else old.setAttribute('data-worker-id','w');
      el.overviewContent.contains=target=>target===old;el.overviewContent.querySelector=()=>replacement;
      Object.defineProperty(el.overviewContent,'innerHTML',{get:()=>'',set(){if(document.activeElement===old)document.activeElement=null}});
      // Chrome reports geometry even for a button in the non-summary content of closed details.
      assert.equal(replacement.getClientRects().length,1);
      old.focus();upsertWorker({id:'w',name:'coder',status:'stopped'});
      assert.equal(document.activeElement,isSummary?replacement:el.tabButtons[0]);
      assert.equal(closed.open,false,'restoring focus must not implicitly expand retired members');
    })()''', search='?target='+target_type)


def test_cyan_badge_text_contrast_on_real_theme_surfaces_preserves_dark_palette():
    css = APP.with_name('styles.css').read_text(encoding='utf-8')

    def rgb(value):
        return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))

    def luminance(color):
        channels = [channel / 255 for channel in color]
        linear = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4 for channel in channels]
        return sum(channel * weight for channel, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

    for theme in ('light', 'dark'):
        block = re.search(r'\[data-theme="' + theme + r'"\]\s*\{([^}]+)\}', css).group(1)
        tokens = dict(re.findall(r'(--[\w-]+):\s*([^;]+);', block))
        foreground = rgb(tokens['--cyan'])
        tint = tuple(float(component) for component in re.fullmatch(r'rgba\(([^)]+)\)', tokens['--cyan-tint']).group(1).split(','))
        if theme == 'dark':
            assert foreground == (103, 232, 249)
            assert tint == (34, 211, 238, 0.14)
        for surface in ('--bg-surface', '--bg-card'):
            background = tuple(round(channel * tint[3] + base * (1 - tint[3])) for channel, base in zip(tint[:3], rgb(tokens[surface])))
            high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
            ratio = (high + 0.05) / (low + 0.05)
            assert ratio >= 4.5, f'{theme} cyan badge on {surface}: {ratio:.3f}:1 is below 4.5:1'


def test_swarm_mentions_replay_anchors_a_message_seq_across_insert_and_snapshot():
    run_dashboard(r'''(async()=>{
      const run={id:'r',mode:'swarm',status:'active',codex_model:'current-coordinator-model'};
      const workers=[{id:'worker',name:'a',role:'coder',status:'working',model:'current-worker-model'}];
      const helper_subagents=[{thread_id:'helper-thread',agent_path:'/root/helper',edge_status:'working'}];
      const messages=[
        {seq:10,run_id:'r',sender:'a',sender_role:'coder',mentions:['all']},
        {seq:35,run_id:'r',sender:'a',sender_role:'coder',mentions:['all','b']},
        {seq:90,run_id:'r',sender:'b',sender_role:'coder',mentions:['a']},
      ];
      state.selectedRunId='r'; state.activeTab='graph'; state.swarmGraphView='mentions';
      applySnapshot({run,workers,helper_subagents,messages:[...messages,messages[1]]});
      bindEvents();
      renderGraph();
      assert.equal(el.graphShowHelpersToggle.checked,false);
      assert.ok(!el.graphCanvasHost.innerHTML.includes('data-spawn="1"'));
      el.graphShowHelpersToggle.checked=true;
      el.graphShowHelpersToggle.dispatchEvent({type:'change'});
      assert.equal(el.graphExpandAllToggle.checked,false);
      assert.ok(el.graphCanvasHost.innerHTML.includes('current-worker-model'));
      assert.ok(el.graphCanvasHost.innerHTML.includes('data-spawn="1"'));
      assert.ok(el.graphCanvasHost.innerHTML.includes('rx="19"'));
      const names=Array.from({length:11},(_,i)=>({id:'member-'+i,role:'coder'}));
      const {pos}=layoutGraphNodes([...names,{id:'coordinator',role:'coordinator'}]);
      assert.equal(pos.get('coordinator').y,50);
      for (const [i,a] of [...pos.values()].entries()) {
        for (const b of [...pos.values()].slice(i+1)) {
          assert.ok(Math.abs(a.x-b.x)>=a.w || Math.abs(a.y-b.y)>=a.h);
        }
      }
      assert.ok(el.graphDetailBar.innerHTML.includes('已加载广播 2 条'));
      assert.equal(buildGraphModel(3).edges.find(e=>e.from==='a'&&e.to==='b').count,1);
      assert.equal(buildGraphModel(3).edges.filter(e=>e.isBroadcast).length,0);

      el.graphSlider.value='2';el.graphSlider.dispatchEvent({type:'input'});
      assert.equal(state.graphStep,35);
      assert.equal(el.graphReadout.textContent,'正在看 #35 / 已加载 3 条');
      assert.ok(!el.graphCanvasHost.innerHTML.includes('current-worker-model'));
      assert.ok(!el.graphCanvasHost.innerHTML.includes('data-spawn="1"'));
      assert.ok(el.graphDetailBar.innerHTML.includes('原消息 #35'));

      const inserted={seq:20,run_id:'r',sender:'a',mentions:['b']};
      const queued={seq:120,run_id:'r',sender:'b',mentions:['a']};
      upsertBoardMessage(inserted);upsertBoardMessage(inserted);upsertBoardMessage(queued);
      assert.equal(state.graphStep,35);
      assert.equal(el.graphReadout.textContent,'正在看 #35 / 已加载 5 条');
      assert.equal(buildGraphModel(graphStepLimit()).edges.find(e=>e.from==='a'&&e.to==='b').count,2);

      applySnapshot({run,workers,helper_subagents,messages:[...messages,inserted,queued]});
      renderGraph();
      assert.equal(el.graphReadout.textContent,'正在看 #35 / 已加载 5 条');

      el.graphNextBtn.dispatchEvent({type:'click'});assert.equal(state.graphStep,90);
      startGraphReplay();
      [...intervals.values()][0]();
      assert.equal(state.graphStep,120);
      assert.equal(state.graphPlaying,false);
      assert.equal(el.graphReadout.textContent,'正在看 #120 / 已加载 5 条');
      el.graphPrevBtn.dispatchEvent({type:'click'});assert.equal(state.graphStep,90);
      el.graphFirstBtn.dispatchEvent({type:'click'});assert.equal(state.graphStep,10);
      el.graphLatestBtn.dispatchEvent({type:'click'});assert.equal(state.graphStep,null);
      assert.ok(el.graphReadout.title.includes('最新 · 当前登记'));
      assert.ok(el.graphReadout.innerHTML.includes('5 条消息'));

      el.graphExpandAllToggle.checked=true;el.graphExpandAllToggle.dispatchEvent({type:'change'});
      const allEdges=buildGraphModel(5).edges;
      assert.equal(allEdges.find(e=>!e.isBroadcast && e.from==='a' && e.to==='b').count,2);
      assert.equal(allEdges.find(e=>e.isBroadcast && e.from==='a' && e.to==='b').count,2);
      assert.ok(el.graphCanvasHost.innerHTML.includes('@all 当前可见名单映射'));
    })()''')


def test_swarm_task_graph_renders_real_edges_with_waits_and_separate_gate():
    run_dashboard(r'''(() => {
      const base = {kind:'implementation', run_id:'test', verifier:'verifier', dependencies:[], checkpoint:{}, attempt:0};
      const steps = [
        {...base,id:'z',step_key:'final-integration',kind:'integration',owner:'coordinator',state:'integrated_review',dependencies:['alpha','beta','gamma']},
        {...base,id:'gamma',step_key:'Gamma',owner:'gamma',state:'planned',dependencies:['alpha','beta']},
        {...base,id:'beta',step_key:'Beta <fixture>',owner:'beta',state:'rework'},
        {...base,id:'alpha',step_key:'Alpha',owner:'alpha',state:'done'},
      ];
      const dependency_waits=[{step_id:'gamma',dependencies:['beta']}];
      state.run={id:'test',mode:'swarm',workflow_version:5,metadata:{integration_gate:'run_final'},status:'active'};
      state.workflow={steps,artifacts:[],verifications:[],blockers:[]};
      state.progressStatus={dependency_waits,blockers:[],potential_candidates:[]};
      const layers = steps => buildTaskGraphModel(steps, dependency_waits).layers.map(col=>col.map(s=>s.id).join(',')).join('|');
      assert.equal(layers(steps),'alpha,beta|gamma');
      assert.equal(layers([...steps].reverse()),layers(steps));
      const html=renderSwarmTaskGraph();
      assert.match(html,/data-swarm-step="gamma" data-swarm-edge-from="alpha"[^>]+Alpha → Gamma"/);
      assert.match(html,/data-swarm-step="gamma" data-swarm-edge-from="beta"[^>]+Gamma（等待）/);
      assert.match(html,/data-swarm-step="z" data-swarm-edge-from="alpha"/);
      assert.equal(html.match(/data-swarm-edge-from=/g).length,5);
      assert.match(html,/swarm-task-layout/);
      assert.match(renderSwarmHive(),/协调者.*1\/3 步已完成.*最终集成/s);
      assert.match(html,/swarmTaskDetailHeading" tabindex="-1">Gamma/);
      assert.match(html,/swarm-task-list/);
      assert.match(html,/Beta &lt;fixture&gt;/);
      assert.doesNotMatch(html,/Beta <fixture>/);
      assert.match(html,/最终集成/);
      state.swarmStepId='beta';
      const beta=renderSwarmTaskGraph();
      assert.match(beta,/swarmTaskDetailHeading" tabindex="-1">Beta &lt;fixture&gt;/);
      assert.match(beta,/下一步/);
      state.workflow.steps=[];
      assert.match(renderSwarmTaskGraph(),/暂无任务图/);
    })()''')


def test_swarm_board_reconnect_keeps_same_run_sequences_and_explains_unloaded_jump():
    run_dashboard(r'''(() => {
      const run={id:'r',mode:'swarm',status:'active'};
      const message=(seq,run_id='r')=>({seq,run_id,sender:'alpha',channel:'main',summary:'message-'+seq});
      state.selectedRunId='r';
      applySnapshot({run,messages:[message(10),message(11,'other')],latest_seq:30});
      state.loadState='ready';
      upsertBoardMessage(message(40));
      upsertBoardMessage(message(40));
      upsertBoardMessage(message(41,'other'));
      applySnapshot({run,messages:[message(10),message(30)],latest_seq:35});
      assert.equal(state.messages.map(m=>m.seq).join(','),'10,30,40');
      assert.equal(state.boardNewCount,2);
      renderBoardFeed();
      assert.match(el.boardStatsSubtitle.textContent,/已加载 3 条 · 另有未加载历史/);
      state.activeChannel='human';
      jumpToSeqRow(11);
      assert.equal(state.activeChannel,'human');
      assert.match(el.boardNotice.textContent,/找不到 #11/);
      const row=testNode();row.scrollIntoView=()=>{};
      el.boardFeed.querySelector=()=>state.activeChannel==='all'?row:null;
      jumpToSeqRow(30);
      assert.equal(state.activeChannel,'all');
      assert.match(el.boardNotice.textContent,/已清除.*#30/);
      assert.equal(document.activeElement,row);
    })()''')


def test_swarm_overview_separates_gate_and_current_attempt_evidence():
    run_dashboard(r'''(() => {
      const base={kind:'implementation',verifier:'reviewer',packet_version:1,contract_revision:2,checkpoint:{}};
      const alpha={...base,id:'alpha',step_key:'Alpha',owner:'alpha',state:'done',attempt:0};
      const beta={...base,id:'beta',step_key:'Beta',owner:'beta',state:'rework',attempt:0};
      const receipt=(id,artifact_id,attempt,verdict)=>({id,artifact_id,attempt,verdict,step_id:'beta',packet_version:1,verifier:'reviewer',
        created_at:12,criteria_results:[{criterion:'check',status:verdict}],evidence_manifest:[{path:id+'-log'}]});
      state.loadState='ready';
      state.run={id:'r',mode:'swarm',workflow_version:5,metadata:{integration_gate:'run_final'},status:'active'};
      state.workflow={steps:[alpha,beta],blockers:[],artifacts:[{id:'a',contract_revision:2,scope:'candidate'},{id:'b',contract_revision:2,scope:'candidate'}],
        verifications:[receipt('first','a',0,'FAIL')]};
      state.progressStatus={classification:'normal_wait',incomplete:true,coordinator_required:true,blockers:[],dependency_waits:[],
        potential_candidates:[{kind:'workflow_gate_required',step_id:'beta',state:'rework',step_key:'Beta',owner:'beta',execution_kind:'native'}]};
      renderOverview();
      assert.match(el.overviewContent.innerHTML,/1 \/ 2<\/strong> 项任务已完成/);
      assert.match(el.overviewContent.innerHTML,/本轮集成：未启动/);
      assert.match(el.overviewContent.innerHTML,/尚未关单/);
      assert.match(el.overviewContent.innerHTML,/<h2>现在该处理<\/h2>.*<h3>需协调者处理<\/h3>.*待派发返工.*原作者 @beta.*先核对原作者的宿主状态/s);
      assert.match(el.overviewContent.innerHTML,/本次尝试 · FAIL · 查看证据/);
      assert.match(el.overviewContent.innerHTML,/first-log/);
      beta.attempt=1;beta.state='ready_to_merge';
      state.workflow.verifications.push(receipt('second','b',1,'PASS'));
      renderOverview();
      assert.doesNotMatch(el.overviewContent.innerHTML,/first-log/);
      assert.match(el.overviewContent.innerHTML,/second-log/);
      assert.match(renderSwarmStepEvidence(beta,true),/历史尝试或已更换的证据.*first-log/s);
      beta.state='done';
      state.workflow.steps.push({...base,id:'gate',step_key:'final-integration',kind:'integration',state:'done'});
      renderOverview();
      assert.match(el.overviewContent.innerHTML,/2 \/ 2<\/strong> 项任务已完成/);
      assert.match(el.overviewContent.innerHTML,/data-swarm-step="gate">集成通过/);
      assert.match(el.overviewContent.innerHTML,/尚未关单/);
      state.run.status='completed';renderOverview();
      assert.match(el.overviewContent.innerHTML,/<strong>已关单<\/strong>/);
    })()''')


def test_swarm_overview_distinguishes_waits_observation_and_decisions():
    run_dashboard(r'''(() => {
      state.loadState='ready';
      state.run={id:'r',mode:'swarm',status:'active'};
      const step=(id,state)=>({id,step_key:id,kind:'implementation',state,owner:'coder',verifier:'verifier'});
      state.workflow={steps:[step('Alpha','implementing'),step('Beta','planned')],blockers:[],artifacts:[],verifications:[]};
      state.progressStatus={classification:'normal_wait',potential_candidates:[],dependency_waits:[],blockers:[]};
      const front=()=>{renderOverview();return el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0]};
      assert.match(front(),/正常等待/);
      assert.doesNotMatch(front(),/class="swarm-attention-panel"/);

      state.progressStatus.classification='dependency_wait';
      state.progressStatus.dependency_waits=[{step_id:'Beta',dependencies:['Alpha']}];
      assert.match(front(),/等待前序步骤.*等待 <button[^>]+data-swarm-step="Alpha"/s);
      assert.doesNotMatch(front(),/class="swarm-attention-panel"|正常等待/);

      state.progressStatus.classification='host_unknown';
      state.progressStatus.blockers=[{kind:'observe_host',step_id:'Alpha',reason:'Expired',worker:'coder'}];
      assert.match(front(),/<h2>宿主待观察<\/h2>.*心跳过期.*不代表宿主已停止/s);
      assert.doesNotMatch(front(),/class="swarm-callout"|现在该处理/);

      state.progressStatus.blockers.push(
        {kind:'user_decision',step_id:'Beta',reason:'Original worker stopped',worker:'coder'},
        {kind:'reconcile_native',action_id:'a',recipient:'coder',reason:'Unknown result'});
      assert.match(front(),/<h3>需用户决策<\/h3>.*等待明确决定.*<h3>需协调者处理<\/h3>.*调用结果需核对/s);
      assert.ok(front().indexOf('data-overview-region="attention"') < front().indexOf('data-overview-region="tasks"'));
    })()''')


def test_swarm_overview_only_shows_real_closeout_residuals_and_preserves_links():
    run_dashboard(r'''(() => {
      state.loadState='ready';
      state.run={id:'r',mode:'swarm',status:'completed',workflow_version:5};
      const base={kind:'implementation',state:'done',checkpoint:{},owner:'owner',verifier:'reviewer'};
      state.workflow={steps:[{...base,id:'a',step_key:'Alpha'},{...base,id:'a',step_key:'Alpha'},
        {...base,id:'g',step_key:'final',kind:'integration'}],blockers:[],artifacts:[],verifications:[]};
      state.progressStatus={classification:'completed',blockers:[],potential_candidates:[],dependency_waits:[]};
      state.taskPacket={status:'active',goal:'Project goal'};
      state.messages=[{seq:23,sender:'reviewer',summary:'Final acceptance',channel:'main'}];
      const front=()=>{renderOverview();return el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0]};
      assert.match(front(),/1 \/ 1<\/strong> 项任务已完成.*已关单.*data-swarm-step="g">集成通过/s);
      assert.match(front(),/Project goal.*data-open-seq="23"/s);
      assert.doesNotMatch(front(),/swarm-attention-panel|已记录完成/);
      state.taskPacket.status='frozen';
      assert.doesNotMatch(front(),/目标未冻结/);
      state.taskPacket.status='draft';
      assert.match(front(),/目标未冻结/);

      state.workers=[
        {id:'w',name:'owner',status:'working'},
        {id:'late',name:'helper',status:'stopped',post_close_spawn_unconfirmed:true},
        {id:'confirmed',name:'retired',status:'killed',post_close_spawn_unconfirmed:true}];
      state.progressStatus.blockers=[
        {kind:'native_failure',action_id:'first',recipient:'owner',source_type:'human',source_id:23,reason:'Persisted failure'},
        {kind:'observe_host',step_id:'a',worker:'owner',reason:'Old heartbeat'}];
      state.overviewExpanded.add('blocker-native_failure-first');
      assert.match(front(),/<h2>收尾残留<\/h2>.*原生动作失败（未处置）.*结束后不再登记失败处置.*data-overview-detail="blocker-native_failure-first" open.*Persisted failure.*原始消息 #23.*data-worker-id="w".*登记残留.*data-worker-id="late".*结束后派生待确认/s);
      assert.doesNotMatch(front(),/现在该处理|Old heartbeat|data-worker-id="confirmed"/);
      for (const status of ['archived','failed']) {
        state.run.status=status;
        assert.ok(front().includes(labelRunStatus(status)));
        assert.doesNotMatch(front(),/已关单/);
        assert.match(front(),/收尾残留/);
      }
    })()''')


SWARM_CLOCK = r"""
    const jobs=new Map(), prefs=new Map();
    let now=0, nextId=0, hasFocus=true;
    globalThis.setTimeout=(callback, delay)=>{
      const id=++nextId; jobs.set(id,{callback, at:now+delay}); return id;
    };
    globalThis.clearTimeout=id=>jobs.delete(id);
    function tick(ms) {
      const end=now+ms;
      for (;;) {
        const due=[...jobs].filter(([,job])=>job.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];
        if (!due) break;
        const [id,job]=due; now=job.at; jobs.delete(id); job.callback();
      }
      now=end;
    }
    const mouse=testNode(), outside=testNode(), editor=testNode(), bottomEditor=testNode(), tool=testNode(), rail=testNode();
    outside.matches=rail.matches=()=>false;
    tool.matches=selector=>selector===':focus-visible';
    el.swarmMoreBtn.matches=()=>false;
    editor.matches=bottomEditor.matches=()=>true;
    el.swarmMorePanel.contains=target=>target===tool;
    el.dashboardTopbar.contains=target=>target===tool || target===el.swarmMoreBtn;
    el.contextSidebar.contains=target=>target===rail;
    el.humanComposerDock.contains=target=>target===bottomEditor;
    const hover={matches:true,addEventListener(){}};
    window.matchMedia=()=>hover;
    document.hasFocus=()=>hasFocus;
    document.hidden=false;
    globalThis.localStorage={getItem:key=>prefs.get(key)??null,setItem:(key,value)=>prefs.set(key,value)};
    state.loadState='ready';
    state.run={id:'r',project_id:'p',mode:'swarm',status:'active'};
    state.selectedRunId='r';
    state.swarmDisplayMounted=true;
    bindSwarmEdgeDisplay();
    const fire=(target,type,data={})=>target.dispatchEvent({type,preventDefault(){},stopPropagation(){},...data});
    const point=(target=mouse,pointerType='mouse')=>fire(document,'pointerover',{target,pointerType});
    const focus=(target=outside)=>{
      document.activeElement=target;
      fire(document,'focusin',{target});
    };
    const reveal=(edge,pointerType='mouse')=>fire(edge,'pointerenter',{pointerType});
    const open=()=>{focus();point();reveal(el.swarmTopEdge);reveal(el.swarmLeftEdge);reveal(el.swarmBottomEdge);reveal(el.swarmRightEdge);setSwarmMoreOpen(true);point()};
"""


def test_swarm_edges_are_default_and_auto_close_after_leaving_without_reflow():
    run_dashboard('(async()=>{' + SWARM_CLOCK + r"""
      assert.equal(state.swarmTopbarOpen,false);
      assert.equal(state.sidebarOpen,false);
      assert.equal(state.swarmBottomOpen,false);
      assert.equal(state.inspectorOpen,false);
      assert.equal(jobs.size,0);
      assert.equal(el.dashboardTopbar.inert,true);
      assert.equal(el.contextSidebar.inert,true);
      assert.equal(el.humanComposerDock.inert,true);
      reveal(el.swarmLeftEdge,'touch');
      assert.equal(state.sidebarOpen,false);
      reveal(el.swarmLeftEdge);
      el.runSidebarList.scrollTop=84;
      setSidebarOpen(false);
      assert.equal(prefs.has(SWARM_PINS_KEY),false);
      assert.equal(prefs.has(THEME_STORAGE_KEY),false);
      open();
      assert.equal(el.runSidebarList.scrollTop,84);
      assert.equal(jobs.size,4);
      tick(9900);
      assert.ok(state.swarmMoreOpen && state.sidebarOpen && state.swarmBottomOpen && state.inspectorOpen);
      const topTimer=swarmIdle.top.timer;
      const sidebarTimer=swarmIdle.sidebar.timer;
      state.selectedRunId='r';state.selectedProjectId='p';
      connectEventSource('r');
      const stream=streams.at(-1);
      stream.onerror();stream.onopen();
      requests.at(-1).resolve({run:{id:'r',project_id:'p',mode:'swarm',status:'active'},workers:[],messages:[]});
      await new Promise(setImmediate);
      applyTheme('dark');
      assert.equal(swarmIdle.top.timer,topTimer);
      assert.equal(swarmIdle.sidebar.timer,sidebarTimer);
      el.humanMessageInput.value='草稿';
      tick(100);
      assert.equal(state.swarmMoreOpen,false);
      assert.equal(state.swarmTopbarOpen,false);
      assert.equal(state.sidebarOpen,false);
      assert.equal(state.swarmBottomOpen,false);
      assert.equal(state.inspectorOpen,false);
      assert.equal(el.dashboardTopbar.inert,true);
      assert.equal(el.swarmMorePanel.inert,true);
      assert.equal(el.contextSidebar.inert,true);
      assert.equal(el.humanComposerDock.inert,true);
      assert.equal(document.activeElement,outside);
      assert.equal(el.humanMessageInput.value,'草稿');
      assert.equal(jobs.size,0);
      fire(el.swarmTopEdge,'click');
      assert.ok(state.swarmTopbarOpen);
      assert.equal(document.activeElement,el.cmdPaletteTrigger);
    })()""")


def test_swarm_edges_interrupt_only_related_timers_and_preserve_pinning_and_touch():
    run_dashboard('(()=>{' + SWARM_CLOCK + r"""
      open();tick(6000);
      const sidebarTimer=swarmIdle.sidebar.timer;
      point(el.swarmMoreBtn);
      assert.equal(swarmIdle.top.timer,null);
      assert.equal(swarmIdle.sidebar.timer,sidebarTimer);
      focus(tool);point();tick(4000);
      assert.ok(state.swarmMoreOpen && !state.sidebarOpen && !state.swarmBottomOpen && !state.inspectorOpen);
      focus();tick(9900);assert.ok(state.swarmMoreOpen);tick(100);assert.equal(state.swarmMoreOpen,false);
      open();tick(6000);
      el.exportMenu.classList.remove('hidden');
      syncSwarmIdleTimers();
      assert.equal(swarmIdle.top.timer,null);
      assert.notEqual(swarmIdle.sidebar.timer,null);
      tick(4000);
      assert.ok(state.swarmMoreOpen && !state.sidebarOpen);
      closeExportMenu();
      focus(el.swarmMoreBtn);
      tick(9900);assert.ok(state.swarmMoreOpen);tick(100);assert.equal(state.swarmMoreOpen,false);
      assert.equal(document.activeElement,el.swarmTopEdge);

      // Pin all four panels independently and verify they never auto-hide.
      open();tick(3000);
      fire(el.swarmPinTopBtn,'click');
      fire(el.swarmPinSidebarBtn,'click');
      fire(el.swarmPinBottomBtn,'click');
      fire(el.swarmPinRightBtn,'click');
      assert.deepEqual(JSON.parse(prefs.get(SWARM_PINS_KEY)),{top:true,left:true,bottom:true,right:true});
      tick(20000);
      assert.ok(state.swarmTopbarOpen && state.sidebarOpen && state.swarmBottomOpen && state.inspectorOpen);
      fire(el.swarmPinTopBtn,'click');
      fire(el.swarmPinSidebarBtn,'click');
      fire(el.swarmPinBottomBtn,'click');
      fire(el.swarmPinRightBtn,'click');
      point(mouse,'touch');
      tick(15000);
      assert.ok(state.swarmTopbarOpen && state.sidebarOpen && state.swarmBottomOpen && state.inspectorOpen);
      assert.equal(jobs.size,0);
      point();tick(10000);
      assert.ok(!state.swarmTopbarOpen && !state.sidebarOpen && !state.swarmBottomOpen && !state.inspectorOpen);
      setSidebarOpen(true);focus(rail);
      setSidebarOpen(false);
      assert.equal(document.activeElement,el.swarmLeftEdge);
    })()""")


def test_swarm_edges_resume_from_full_delay_after_editing_drag_and_background():
    run_dashboard('(()=>{' + SWARM_CLOCK + r"""
      open();tick(5000);
      // An editor outside any edge panel (e.g. main pane search) must NOT freeze edge auto-hide.
      focus(editor);assert.equal(jobs.size,4);
      // An editor inside the bottom composer pauses ONLY the bottom composer, not top/sidebar/right.
      focus(bottomEditor);assert.equal(swarmIdle.bottom.timer,null);assert.equal(jobs.size,3);
      focus();tick(5000);
      assert.ok(!state.swarmTopbarOpen && !state.sidebarOpen && !state.inspectorOpen && state.swarmBottomOpen);
      open();tick(4000);
      fire(document,'pointerdown',{pointerType:'mouse',pointerId:1,target:outside});
      fire(document,'dragstart');
      fire(window,'pointerup',{pointerId:1});
      assert.equal(jobs.size,0);tick(12000);
      fire(document,'dragend');
      fire(document,'compositionstart');
      assert.equal(jobs.size,0);
      fire(document,'compositionend');
      tick(4000);
      document.hidden=true;fire(document,'visibilitychange');assert.equal(jobs.size,0);tick(12000);
      document.hidden=false;fire(document,'visibilitychange');
      tick(9900);assert.ok(state.swarmMoreOpen && state.sidebarOpen && state.swarmBottomOpen && state.inspectorOpen);
      tick(100);assert.ok(!state.swarmMoreOpen && !state.sidebarOpen && !state.swarmBottomOpen && !state.inspectorOpen);
      // Leaving window / blur must still allow 10s auto-hide instead of locking open.
      open();hasFocus=false;fire(window,'blur');tick(10000);
      assert.ok(!state.swarmTopbarOpen && !state.sidebarOpen && !state.swarmBottomOpen && !state.inspectorOpen);
    })()""")


def test_swarm_edges_run_switch_reschedules_auto_hide_instead_of_locking_open():
    run_dashboard('(async()=>{' + SWARM_CLOCK + r"""
      open();tick(9000);
      state.selectedRunId='old';state.selectedProjectId='p';
      state.runs=[{id:'new',mode:'swarm',project_id:'p'}];
      const selecting=selectRun('new');
      requests.at(-1).resolve({run:{id:'new',mode:'swarm',project_id:'p',status:'active'},workers:[],messages:[]});
      await selecting;
      // Switching runs resets to a fresh full 10s deadline (does not close after 1s, DOES close after 10s without needing extra mousemove).
      tick(9000);
      assert.ok(state.swarmMoreOpen && state.sidebarOpen);
      tick(1000);
      assert.ok(!state.swarmMoreOpen && !state.sidebarOpen);
      open();
      await selectCodexThread('p','session-without-run');
      assert.equal(state.selectedRunId,null);
      tick(10000);assert.equal(state.swarmMoreOpen,false);
    })()""")


def test_swarm_risk_affordances_follow_live_data_and_return_focus_when_risk_clears():
    run_dashboard(r'''(() => {
      state.swarmDisplayMounted=true;
      state.run={id:'r',mode:'swarm',status:'active'};state.loadState='ready';
      state.workers=[{id:'w',name:'worker',workspace_id:'ws',status:'working'}];
      upsertWorkspace({id:'ws',status:'conflict'});
      assert.equal(el.swarmWorkspaceRisk.classList.contains('hidden'),false);
      upsertWorkspace({id:'ws',status:'merged'});
      assert.equal(el.swarmWorkspaceRisk.classList.contains('hidden'),true);
      state.storageReport={workspaces:{dirty_review_count:1}};
      renderStorageBadge();
      assert.equal(el.swarmStorageRisk.classList.contains('hidden'),false);
      state.storageModalOpen=true;
      state.storageReturnFocus=el.swarmStorageRisk;
      el.swarmStorageRisk.closest=()=>el.swarmStorageRisk.classList.contains('hidden')?el.swarmStorageRisk:null;
      state.storageReport={workspaces:{dirty_review_count:0}};
      renderStorageBadge();
      closeStorageModal();
      assert.equal(document.activeElement,el.swarmMoreBtn);
    })()''')


def test_antigravity_polish_workflow_filter_mentions_hive_residuals_and_floating_pill():
    run_dashboard(r'''(() => {
      const run={id:'r',mode:'swarm',workflow_version:5,status:'completed'};
      const workers=[
        {id:'w1',name:'alpha',role:'coder',status:'working',model:'gpt-6.2-sol',reasoning_effort:'ultra',current_task:'build module'},
        {id:'w2',name:'beta',role:'coder',status:'working',model:'gpt-6.2-sol',reasoning_effort:'high',current_task:'verify module'},
        {id:'w3',name:'gamma',role:'verifier',status:'waiting',model:'gpt-6.1-mini',reasoning_effort:'low',current_task:'check integration'},
        {id:'w4',name:'retired_w',role:'coder',status:'stopped',model:'gpt-6.2-sol',last_heartbeat_at:Date.now()/1000-3600},
      ];
      const steps=[
        {id:'s1',step_key:'Alpha',kind:'implementation',owner:'alpha',verifier:'gamma',state:'done',attempt:0,checkpoint:{}},
        {id:'s2',step_key:'Beta',kind:'implementation',owner:'beta',verifier:'gamma',state:'done',attempt:0,checkpoint:{}},
      ];
      const messages=[
        {seq:1,run_id:'r',channel:'main',sender:'coordinator',mentions:['alpha'],summary:'assign alpha'},
        {seq:2,run_id:'r',channel:'workflow',sender:'workflow',mentions:[],summary:'[workflow] step Alpha: planned -> done'},
        {seq:3,run_id:'r',channel:'main',sender:'alpha',mentions:['coordinator'],summary:'alpha done'},
      ];
      state.selectedRunId='r';
      applySnapshot({run,workers,messages,workflow:{steps,artifacts:[],verifications:[],blockers:[]},session_subagents:[{thread_id:'t1',agent_role:'explorer',model:'gpt-6.1-mini'}]});
      state.loadState='ready';

      // 1. Workflow system messages hidden by default in board and Mentions graph.
      renderBoardFeed();
      assert.equal(getFilteredMessages().map(m=>m.seq).join(','),'1,3');
      assert.match(el.boardStatsSubtitle.textContent,/已隐藏 1 条系统日志/);
      assert.equal(buildGraphModel(3).nodes.some(n=>n.id==='workflow'),false);

      // Jumping directly to a hidden workflow seq auto-enables workflow logs.
      const row=testNode();row.scrollIntoView=()=>{};
      el.boardFeed.querySelector=(sel)=>sel.includes('2') && state.boardShowWorkflow ? row : null;
      jumpToSeqRow(2);
      assert.equal(state.boardShowWorkflow,true);
      assert.equal(getFilteredMessages().map(m=>m.seq).join(','),'1,2,3');
      assert.equal(buildGraphModel(3).nodes.some(n=>n.id==='workflow'),true);

      // 2. Adaptive Mentions pill widths differ by label length.
      const {pos}=layoutGraphNodes([{id:'coordinator',role:'coordinator'},{id:'a',role:'coder'},{id:'very_long_verifier',role:'verifier'}]);
      assert.ok(pos.get('very_long_verifier').w > pos.get('a').w);

      // 3. Overview collapses >2 leftover workers into ag-residual-details while preserving all links & compact thread row.
      renderOverview();
      assert.match(el.overviewContent.innerHTML,/ag-residual-details.*3 名登记未收尾成员.*data-worker-id="w1".*data-worker-id="w2".*data-worker-id="w3"/s);
      assert.match(el.overviewContent.innerHTML,/ag-thread-meta-row/);

      // 4. Members hides retired heartbeat pill & empty host observation, collapses unregistered subagents.
      const retiredHtml=renderMemberRow(workers[3]);
      assert.doesNotMatch(retiredHtml,/heartbeat-age/);
      assert.doesNotMatch(retiredHtml,/宿主：未观察/);
      const subHtml=renderSessionSubagentsSection();
      assert.match(subHtml,/<details class="ag-retired-group unregistered-subagents-wrap"/);
      assert.doesNotMatch(subHtml,/<details[^>]+ open>/);

      // 5. Hive playback draws blue sent arrow & frame bar, scrubber updates --scrub-pct.
      state.graphStep=1;
      syncGraphToolbar(1);
      const hiveHtml=renderSwarmHive();
      assert.match(hiveHtml,/ag-hive-sent-arrow/);
      assert.match(hiveHtml,/ag-hive-frame-bar.*#1.*@coordinator → @alpha/s);
    })()''')


def test_floating_bottom_pill_click_expands_composer_and_focuses_input():
    run_dashboard('(()=>{' + SWARM_CLOCK + r"""
      el.humanComposerDock.open=false;
      fire(el.swarmBottomEdge,'click',{detail:1});
      assert.equal(state.swarmBottomOpen,true);
      assert.equal(el.humanComposerDock.open,true);
      assert.equal(document.activeElement,el.humanMessageInput);
    })()""")


def test_pinned_sidebar_and_inspector_clear_unpinned_floating_topbar():
    css = (APP.parent / "styles.css").read_text(encoding="utf-8")
    assert ".swarm-auto-chrome.is-topbar-open:not(.is-topbar-pinned).is-sidebar-pinned .context-sidebar" in css
    assert ".swarm-auto-chrome.is-topbar-open:not(.is-topbar-pinned).is-inspector-pinned .inspector-drawer" in css
    assert "padding-top: var(--swarm-topbar-h);" in css


def test_f1_active_workspace_inspector_hierarchy_diff_focus_and_unbound():
    run_dashboard(r'''(async()=>{
      state.loadState='ready';
      state.run={id:'r1',mode:'swarm',status:'active',title:'Active run'};
      const boundWorker={
        id:'w1',name:'coder',role:'coder',status:'working',agent_id:'nat-1',
        workspace_id:'ws1',model:'gpt-5',reasoning_effort:'high',codex_thread_id:'th-1',
        subagents:[{thread_id:'sub-1',agent_role:'explorer',edge_status:'working'}],
      };
      const unboundWorker={
        id:'w2',name:'planner',role:'planner',status:'waiting',agent_id:null,
        current_task:'Draft integration spec',model:'gpt-5',codex_thread_id:'th-2',
        subagents:[{thread_id:'sub-2',agent_role:'explorer',edge_status:'completed'}],
      };
      const ws={
        id:'ws1',mode:'git_clone',status:'active',branch_name:'worker/coder',
        path:'/tmp/ws1',assigned_port:8787,base_commit:'abcdef1234567890',
      };
      const twoFileDiff=[
        'diff --git a/src/a.py b/src/a.py',
        '--- a/src/a.py',
        '+++ b/src/a.py',
        '@@ -1,2 +1,3 @@',
        ' line1',
        '-old_a',
        '+new_a1',
        '+new_a2',
        'diff --git a/src/b.py b/src/b.py',
        'new file mode 100644',
        '--- /dev/null',
        '+++ b/src/b.py',
        '@@ -0,0 +1,3 @@',
        '+def b():',
        '+    return 1',
        '+',
      ].join('\n');
      state.workers=[boundWorker,unboundWorker];
      state.workspaces=[ws];
      state.selectedWorkerId='w1';
      state.diffByWorkspace.set('ws1',{
        archived:false,archive_missing:false,commits_ahead:2,
        total_files:2,added_lines:5,deleted_lines:1,
        file_statuses:[{path:'src/a.py',status:'M'},{path:'src/b.py',status:'A'}],
        diff:twoFileDiff,
      });

      renderInspector();
      const html=el.inspectorBody.innerHTML;
      assert.equal(el.refreshDiffBtn.classList.contains('hidden'),false);
      // Region order: summary -> changes -> tech-details -> worker-controls
      const idxSummary=html.indexOf('data-inspector-region="summary"');
      const idxChanges=html.indexOf('data-inspector-region="changes"');
      const idxTech=html.indexOf('data-inspector-region="tech-details"');
      const idxControls=html.indexOf('data-inspector-region="worker-controls"');
      assert.ok(idxSummary>=0 && idxChanges>idxSummary && idxTech>idxChanges && idxControls>idxTech);

      // Summary stats + dynamic quick actions (active hides cleanup button; merged shows it)
      assert.ok(html.includes('@coder'));
      assert.ok(html.includes(labelWsMode('git_clone')));
      assert.ok(html.includes('2 个文件'));
      assert.ok(html.includes('+5') && html.includes('-1'));
      assert.ok(html.includes('领先 2 个提交'));
      for (const act of ['open-explorer','merge-preview','copy-path','reload-diff']) {
        assert.ok(html.includes(`data-action="${act}"`),`missing quick action ${act}`);
      }
      assert.ok(!html.includes('data-action="cleanup-workspace"'));

      // Tech details collapsed by default, containing low-frequency metadata
      const techTag=html.match(/<details[^>]*data-inspector-region="tech-details"[^>]*>/)[0];
      assert.ok(!/\bopen\b/.test(techTag),'tech-details must be collapsed by default');
      for (const meta of ['nat-1','gpt-5','th-1','/tmp/ws1','worker/coder','8787','abcdef12','下属辅助子代理']) {
        assert.ok(html.includes(meta),`missing tech detail ${meta}`);
      }

      // <=3 files default all open (including exact 3-file boundary)
      const twoBlocks=[...html.matchAll(/<details class="diff-file-block"[^>]*>/g)].map(m=>m[0]);
      assert.equal(twoBlocks.length,2);
      assert.ok(twoBlocks.every(tag=>/\bopen\b/.test(tag)),'<=3 files must default all open');
      const threeDiff=['t1.py','t2.py','t3.py'].map(f=>`diff --git a/${f} b/${f}\n--- a/${f}\n+++ b/${f}\n@@ -1,1 +1,1 @@\n-a\n+b`).join('\n');
      const threeHtml=renderUnifiedDiff(threeDiff,{statusFiles:['t1.py','t2.py','t3.py'].map(path=>({path,status:'M'}))});
      const threeBlocks=[...threeHtml.matchAll(/<details class="diff-file-block"[^>]*>/g)].map(m=>m[0]);
      assert.equal(threeBlocks.length,3);
      assert.ok(threeBlocks.every(tag=>/\bopen\b/.test(tag)),'exact 3 files must default all open');
      assert.ok(html.includes('data-action="focus-diff-file" data-file-path="src/b.py"'));

      // Clicking a file row opens & scrolls to its diff <details>, respecting reduced motion
      const blockA=testNode(), blockB=testNode();
      blockA.setAttribute('data-diff-file','src/a.py'); blockA.open=true;
      blockB.setAttribute('data-diff-file','src/b.py'); blockB.open=false;
      let scrolled=null;
      blockB.scrollIntoView=(opts)=>{scrolled=opts};
      el.inspectorBody.querySelectorAll=(sel)=>sel==='.diff-file-block'?[blockA,blockB]:[];
      const fileBtn=testNode();
      fileBtn.setAttribute('data-file-path','src/b.py');
      window.reducedMotion=false;
      await runInspectorAction('focus-diff-file',fileBtn);
      assert.equal(blockB.open,true);
      assert.deepEqual(scrolled,{behavior:'smooth',block:'start'});
      assert.equal(state.diffOpenFilesByWorkspace.get('ws1')?.get('src/b.py'),true);
      window.reducedMotion=true;
      await runInspectorAction('focus-diff-file',fileBtn);
      assert.deepEqual(scrolled,{behavior:'auto',block:'start'});

      // Synthetic --- / +++ snapshot diff does not false-split on -- / ++ inside hunks
      const syntheticDiff=[
        '--- a/snap.py',
        '+++ b/snap.py',
        '@@ -1,2 +1,2 @@',
        '--- removed-dashes',
        '+++ added-pluses',
        ' context',
      ].join('\n');
      const parsedSyn=parseUnifiedDiffFiles(syntheticDiff,[{path:'snap.py',status:'M'}]);
      assert.equal(parsedSyn.length,1);
      assert.equal(parsedSyn[0].normPath,'snap.py');
      assert.equal(parsedSyn[0].added,1);
      assert.equal(parsedSyn[0].deleted,1);

      // Merged (not cleaned) workspace shows cleanup button
      ws.status='merged';
      renderInspector();
      assert.ok(el.inspectorBody.innerHTML.includes('data-action="cleanup-workspace"'));
      assert.ok(el.inspectorBody.innerHTML.includes('清理已合入工作区'));

      // >3 files: first open, rest collapsed, expand-all / collapse-all controls work & persist
      const fourFiles=['f1.py','f2.py','f3.py','f4.py'];
      const fourDiff=fourFiles.map(f=>`diff --git a/${f} b/${f}\n--- a/${f}\n+++ b/${f}\n@@ -1,1 +1,1 @@\n-old\n+new`).join('\n');
      state.diffOpenFilesByWorkspace.delete('ws1');
      state.diffByWorkspace.set('ws1',{
        archived:false,archive_missing:false,total_files:4,added_lines:4,deleted_lines:4,
        file_statuses:fourFiles.map(path=>({path,status:'M'})),
        diff:fourDiff,
      });
      renderInspector();
      const fourHtml=el.inspectorBody.innerHTML;
      assert.ok(fourHtml.includes('data-action="expand-all-diffs"'));
      assert.ok(fourHtml.includes('data-action="collapse-all-diffs"'));
      const fourBlocks=[...fourHtml.matchAll(/<details class="diff-file-block"[^>]*>/g)].map(m=>m[0]);
      assert.equal(fourBlocks.length,4);
      assert.ok(/\bopen\b/.test(fourBlocks[0]),'first block open by default for >3 files');
      assert.ok(fourBlocks.slice(1).every(tag=>!/\bopen\b/.test(tag)),'blocks 2..4 collapsed by default for >3 files');

      const mockFour=fourFiles.map((f,i)=>{const n=testNode();n.setAttribute('data-diff-file',f);n.open=(i===0);return n});
      el.inspectorBody.querySelectorAll=(sel)=>sel==='.diff-file-block'?mockFour:[];
      const expBtn=testNode(); expBtn.setAttribute('data-workspace-id','ws1');
      await runInspectorAction('expand-all-diffs',expBtn);
      assert.ok(mockFour.every(n=>n.open===true));
      renderInspector();
      assert.ok([...el.inspectorBody.innerHTML.matchAll(/<details class="diff-file-block"[^>]*>/g)].every(m=>/\bopen\b/.test(m[0])));

      await runInspectorAction('collapse-all-diffs',expBtn);
      assert.ok(mockFour.every(n=>n.open===false));
      renderInspector();
      assert.ok([...el.inspectorBody.innerHTML.matchAll(/<details class="diff-file-block"[^>]*>/g)].every(m=>!/\bopen\b/.test(m[0])));

      // Unbound worker shows lightweight overview without empty workspace box
      state.selectedWorkerId='w2';
      renderInspector();
      const unboundHtml=el.inspectorBody.innerHTML;
      assert.equal(el.refreshDiffBtn.classList.contains('hidden'),true);
      assert.ok(unboundHtml.includes('data-inspector-region="unbound-overview"'));
      assert.ok(unboundHtml.includes('Draft integration spec'));
      assert.ok(unboundHtml.includes('架构规划'));
      assert.ok(unboundHtml.includes('下属辅助子代理'));
      assert.ok(!unboundHtml.includes('data-inspector-region="summary"'));
      assert.ok(!unboundHtml.includes('data-inspector-region="changes"'));
      assert.ok(!unboundHtml.includes('变更文件清单'));
      assert.ok(!unboundHtml.includes('合并冲突预检'));
    })()''')


def test_f2_cleaned_archived_truncated_and_missing_archive_inspector():
    run_dashboard(r'''(async()=>{
      state.loadState='ready';
      state.run={id:'r2',mode:'swarm',status:'completed',title:'Archived run'};
      const worker={id:'w1',name:'coder',role:'coder',status:'stopped',agent_id:'nat-1',workspace_id:'ws-arch'};
      const ws={id:'ws-arch',mode:'snapshot',status:'cleaned',path:'/tmp/ws-arch'};
      state.workers=[worker];
      state.workspaces=[ws];

      // Selecting a cleaned workspace still fetches /diff so archive or archive_missing loads
      const opening=selectWorkerAndOpenInspector('w1');
      assert.equal(requests.length,1);
      assert.equal(requests[0].url,'/api/workspaces/ws-arch/diff');
      requests[0].resolve({
        archived:true,archive_missing:false,archive_source:'merge',source:'merge',
        captured_at:1797408000,total_files:1,added_lines:12,deleted_lines:4,truncated:false,
        file_statuses:[{path:'src/app.py',status:'M'}],
        diff:'--- a/src/app.py\n+++ b/src/app.py\n@@ -1,1 +1,2 @@\n-old\n+new\n+more\n',
      });
      await opening;

      let html=el.inspectorBody.innerHTML;
      assert.equal(el.refreshDiffBtn.classList.contains('hidden'),true);
      assert.ok(html.includes('data-diff-archived="true"'));
      assert.match(html,/已归档的合入变更快照（采集于 \d{4}-\d{2}-\d{2} \d{2}:\d{2}，工作区目录已清理）/);
      assert.ok(html.includes('归档快照'));
      assert.ok(html.includes('src/app.py'));
      assert.ok(html.includes('+12') && html.includes('-4'));
      // Cleaned workspace hides cleanup button & directory action buttons (no disabled button wall)
      assert.ok(!html.includes('inspector-quick-actions'));
      assert.ok(!html.includes('data-action="cleanup-workspace"'));
      assert.ok(!html.includes('data-action="open-explorer"'));
      assert.ok(!html.includes('data-action="merge-preview"'));
      assert.ok(!/<button[^>]*\bdisabled\b/.test(html),'cleaned archive view must not render disabled button wall');

      // Truncated archive + truncated file_statuses
      state.diffByWorkspace.set('ws-arch',{
        archived:true,archive_missing:false,archive_source:'pre_cleanup',captured_at:1797408000,
        total_files:600,file_statuses_truncated:true,added_lines:1000,deleted_lines:200,
        truncated:true,file_statuses:[{path:'src/big.py',status:'M'}],
        diff:'--- a/src/big.py\n+++ b/src/big.py\n@@ -1,1 +1,1 @@\n-a\n+b\n',
      });
      renderInspector();
      html=el.inspectorBody.innerHTML;
      assert.ok(html.includes('data-diff-truncated="true"'));
      assert.ok(html.includes('差异已按上限截断，完整文件列表见上方清单'));
      assert.ok(html.includes('已归档的清理前变更快照'));
      assert.ok(html.includes('600 个文件'));
      assert.ok(html.includes('仅列前 1 条'));

      // Truncated with max_bytes=0 (empty diff body, metadata kept)
      state.diffByWorkspace.set('ws-arch',{
        archived:true,archive_missing:false,archive_source:'merge',captured_at:1797408000,
        total_files:2,added_lines:20,deleted_lines:5,truncated:true,
        file_statuses:[{path:'a.py',status:'M'},{path:'b.py',status:'A'}],diff:'',
      });
      renderInspector();
      html=el.inspectorBody.innerHTML;
      assert.ok(html.includes('该归档未保留 Diff 正文'));
      assert.ok(html.includes('data-diff-truncated="true"'));

      // Historical cleaned workspace with no archive shows honest empty state (never 工作树干净)
      state.diffByWorkspace.set('ws-arch',{
        archived:false,archive_missing:true,files:[],file_statuses:[],status_files:[],diff:'',
      });
      renderInspector();
      html=el.inspectorBody.innerHTML;
      assert.ok(html.includes('data-archive-missing="true"'));
      assert.ok(html.includes('该工作区在历史版本中已清理，未保留差异归档'));
      assert.ok(!html.includes('工作树干净'));
      assert.ok(!html.includes('data-action="cleanup-workspace"'));
      assert.ok(!html.includes('inspector-quick-actions'));
      assert.ok(!/<button[^>]*\bdisabled\b/.test(html));
    })()''')


def test_f5_ended_run_leftover_control_renders_above_fold_without_active_controls():
    run_dashboard(r'''(()=>{
      state.loadState='ready';
      state.run={id:'r-end',mode:'swarm',status:'completed',title:'Done run'};
      state.workers=[{id:'w1',name:'leftover',role:'coder',status:'working',agent_id:'nat-1',workspace_id:'ws1'}];
      state.workspaces=[{id:'ws1',mode:'snapshot',status:'cleaned'}];
      state.selectedWorkerId='w1';
      renderInspector();
      const html=el.inspectorBody.innerHTML;
      const idxAlerts=html.indexOf('data-inspector-region="alerts"');
      const idxSummary=html.indexOf('data-inspector-region="summary"');
      assert.ok(idxAlerts>=0 && idxSummary>idxAlerts,'leftover control must render in Block 0 above summary');
      assert.ok(html.includes('leftover-control'));
      assert.ok(html.includes('data-action="mark-ended-stopped"'));
      assert.ok(html.includes('标记已停止'));
      assert.ok(!html.includes('data-action="status-stopped"'));
      assert.ok(!html.includes('data-action="status-killed"'));
      assert.ok(!html.includes('data-inspector-region="worker-controls"'));
    })()''')


def test_f4_human_composer_gating_preserves_pin_and_per_run_drafts():
    run_dashboard('(async()=>{' + SWARM_CLOCK + r"""
      state.selectedProjectId='p';
      const activeRun={id:'run-a',project_id:'p',mode:'swarm',status:'active',title:'Active'};
      const endedRuns=['completed','archived','failed'].map(st=>({
        id:'run-'+st,project_id:'p',mode:'swarm',status:st,title:'Run '+st,
      }));
      state.runs=[activeRun,...endedRuns];
      state.selectedRunId='run-a';
      state.run=activeRun;
      state.humanDraftRunId='run-a';
      syncHumanComposerVisibility({forceResetOpen:true});

      // Pin bottom composer on active run and type an unsent draft
      fire(el.swarmPinBottomBtn,'click');
      assert.equal(state.swarmBottomPinned,true);
      assert.equal(JSON.parse(prefs.get(SWARM_PINS_KEY)).bottom,true);
      assert.equal(el.humanComposerDock.classList.contains('hidden'),false);
      assert.equal(el.swarmBottomEdge.classList.contains('hidden'),false);
      assert.equal(el.humanComposerDock.inert,false);
      el.humanMessageInput.value='draft for active A';
      saveHumanDraft('run-a');

      // Switching to completed / archived / failed hides dock & bottom edge without clobbering swarmBottomPinned
      for (const ended of endedRuns) {
        const switching=selectRun(ended.id);
        requests.at(-1).resolve({run:ended,workers:[],messages:[]});
        await switching;
        assert.equal(canSendHumanMessage(),false,`${ended.status} run must disallow human message`);
        assert.equal(el.humanComposerDock.classList.contains('hidden'),true,`${ended.status} must hide dock`);
        assert.equal(el.humanComposerDock.inert,true,`${ended.status} must mark dock inert`);
        assert.equal(el.humanComposerDock.open,false);
        assert.equal(el.swarmBottomEdge.classList.contains('hidden'),true,`${ended.status} must hide bottom edge`);
        assert.equal(el.swarmBottomEdge.getAttribute('aria-expanded'),'false');
        assert.equal(swarmIdle.bottom.timer,null);
        assert.equal(state.swarmBottomOpen,false);
        assert.equal(el.boardReadonlyNotice.classList.contains('hidden'),false);
        assert.equal(state.swarmBottomPinned,true,'must not clobber swarmBottomPinned in state');
        assert.equal(JSON.parse(prefs.get(SWARM_PINS_KEY)).bottom,true,'must not clobber swarmBottomPinned in localStorage');

        // Edge reveal, direct setSwarmBottomOpen, and submit are all gated off (zero 409)
        const reqBefore=requests.length;
        reveal(el.swarmBottomEdge);
        setSwarmBottomOpen(true);
        assert.equal(state.swarmBottomOpen,false);
        el.humanMessageInput.value='should not send';
        await handleHumanSubmit({preventDefault(){}});
        assert.equal(requests.length,reqBefore);
      }

      // Switching back to active run restores dock, bottom edge, preserved pin, and per-run_id draft
      const back=selectRun('run-a');
      requests.at(-1).resolve({run:activeRun,workers:[],messages:[]});
      await back;
      assert.equal(canSendHumanMessage(),true);
      assert.equal(el.humanComposerDock.classList.contains('hidden'),false);
      assert.equal(el.swarmBottomEdge.classList.contains('hidden'),false);
      assert.equal(state.swarmBottomPinned,true);
      assert.equal(state.swarmBottomOpen,true);
      assert.equal(el.dashboardShell.classList.contains('is-bottom-pinned'),true);
      assert.equal(el.humanComposerDock.inert,false);
      assert.equal(el.boardReadonlyNotice.classList.contains('hidden'),true);
      assert.equal(el.humanMessageInput.value,'draft for active A');

      // Non-Swarm layout (Boost/Teamwork) hides dock & shows readonly notice when ended, restores when active
      state.swarmDisplayMounted=false;
      state.run=endedRuns[0];
      syncHumanComposerVisibility();
      assert.equal(el.humanComposerDock.classList.contains('hidden'),true);
      assert.equal(el.humanComposerDock.inert,true);
      assert.equal(el.boardReadonlyNotice.classList.contains('hidden'),false);
      state.run=activeRun;
      syncHumanComposerVisibility();
      assert.equal(el.humanComposerDock.classList.contains('hidden'),false);
      assert.equal(el.humanComposerDock.inert,false);
      assert.equal(el.boardReadonlyNotice.classList.contains('hidden'),true);
    })()""")


def test_f4_human_composer_two_mode_target_and_advanced_channel():
    run_dashboard(r'''(async()=>{
      bindEvents();
      const workers=[
        {id:'w1',name:'alpha',role:'coder',status:'working',agent_id:'nat-a'},
        {id:'w2',name:'beta',role:'verifier',status:'waiting',agent_id:'nat-b'},
        {id:'w3',name:'unbound',role:'planner',status:'working',agent_id:null},
        {id:'w4',name:'paused',role:'coder',status:'stopped',agent_id:'nat-p'},
        {id:'w5',name:'terminated',role:'coder',status:'killed',agent_id:'nat-k'},
      ];
      state.selectedRunId='r1';
      applySnapshot({run:{id:'r1',project_id:'p1',mode:'swarm',status:'active'},workers,messages:[]});
      state.loadState='ready';
      renderAll();

      // 1. Default mode: 发给协调者 -> channel: "human", mentions: []
      assert.equal(state.humanTargetMode,'coordinator');
      assert.equal(el.humanTargetCoordinatorBtn.getAttribute('aria-checked'),'true');
      assert.equal(el.humanTargetMemberBtn.getAttribute('aria-checked'),'false');
      assert.equal(el.humanMemberField.classList.contains('hidden'),true);
      assert.equal(el.humanAdvancedChannelPanel.classList.contains('hidden'),true);
      assert.ok(el.humanTargetHint.textContent.includes('由协调者读取后统筹决策，不会直接发给单个子代理'));

      el.humanMessageInput.value='请协调者统一安排下一步';
      const sendCoord=handleHumanSubmit({preventDefault(){}});
      assert.equal(requests.length,1);
      assert.equal(requests[0].url,'/api/runs/r1/human-message');
      assert.deepEqual(JSON.parse(requests[0].options.body),{
        channel:'human',body_md:'请协调者统一安排下一步',mentions:[],
      });
      requests[0].resolve({message:{seq:10,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'请协调者统一安排下一步',mentions:[]}});
      await sendCoord;
      assert.equal(state.humanMessageStates['10']?.state,'pending_coordinator');
      assert.ok(el.boardFeed.innerHTML.includes('待协调者处理'));
      assert.equal(requests.at(-1).url,'/api/runs/r1/snapshot','optimistic submit triggers silent snapshot refresh');

      // 2. Member relay mode: only bound active workers (alpha, beta) appear; sends single mention
      setHumanTargetMode('member');
      assert.equal(el.humanTargetMemberBtn.getAttribute('aria-checked'),'true');
      assert.equal(el.humanMemberField.classList.contains('hidden'),false);
      assert.ok(el.humanMentionSelect.innerHTML.includes('alpha'));
      assert.ok(el.humanMentionSelect.innerHTML.includes('beta'));
      for (const excluded of ['unbound','paused','terminated']) {
        assert.ok(!el.humanMentionSelect.innerHTML.includes(excluded),`must exclude ${excluded}`);
      }
      el.humanMentionSelect.value='beta';
      syncHumanComposerControls();
      assert.ok(el.humanTargetHint.textContent.includes('将由协调者按序转达给 @beta（下次轮询生效）'));

      el.humanMessageInput.value='请优先核查边界用例';
      const reqIdx=requests.length;
      const sendMember=handleHumanSubmit({preventDefault(){}});
      assert.deepEqual(JSON.parse(requests[reqIdx].options.body),{
        channel:'human',body_md:'@beta 请优先核查边界用例',mentions:['beta'],
      });
      requests[reqIdx].resolve({message:{seq:11,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@beta 请优先核查边界用例',mentions:['beta']}});
      await sendMember;
      assert.equal(state.humanMessageStates['11']?.state,'pending_relay');
      assert.equal(state.humanMessageStates['11']?.target,'beta');
      assert.ok(el.boardFeed.innerHTML.includes('待转达 @beta'));

      // 3. No eligible bound active workers disables select & send button in member mode
      state.workers=workers.filter(w=>w.id==='w3'||w.id==='w4');
      renderHumanTargetWorkers();
      assert.equal(el.humanMentionSelect.disabled,true);
      assert.equal(el.humanSendBtn.disabled,true);
      assert.ok(el.humanTargetHint.textContent.includes('当前没有可转达的活跃绑定成员'));
      const blockedCount=requests.length;
      el.humanMessageInput.value='cannot relay';
      await handleHumanSubmit({preventDefault(){}});
      assert.equal(requests.length,blockedCount);

      // 4. Advanced channel toggle (hidden by default; allows main & custom channel)
      state.workers=workers;
      renderHumanTargetWorkers();
      setHumanTargetMode('coordinator');
      assert.equal(el.humanAdvancedChannelPanel.classList.contains('hidden'),true);
      setHumanAdvancedOpen(true);
      assert.equal(el.humanAdvancedChannelPanel.classList.contains('hidden'),false);
      assert.equal(el.humanAdvancedToggleBtn.getAttribute('aria-expanded'),'true');

      el.humanChannelSelect.value='main';
      syncHumanComposerControls();
      assert.equal(el.humanAdvancedToggleBtn.textContent,'高级 · #main');
      el.humanMessageInput.value='主频道通知';
      const mainIdx=requests.length;
      const sendMain=handleHumanSubmit({preventDefault(){}});
      assert.deepEqual(JSON.parse(requests[mainIdx].options.body),{
        channel:'main',body_md:'主频道通知',mentions:[],
      });
      requests[mainIdx].resolve({message:{seq:12,run_id:'r1',channel:'main',msg_type:'human',sender:'human',body_md:'主频道通知',mentions:[]}});
      await sendMain;

      el.humanChannelSelect.value='__custom__';
      el.humanChannelCustom.value='ops';
      syncHumanComposerControls();
      assert.equal(el.humanAdvancedToggleBtn.textContent,'高级 · #ops');
      el.humanMessageInput.value='运维频道通知';
      const opsIdx=requests.length;
      const sendOps=handleHumanSubmit({preventDefault(){}});
      assert.deepEqual(JSON.parse(requests[opsIdx].options.body),{
        channel:'ops',body_md:'运维频道通知',mentions:[],
      });
      requests[opsIdx].resolve({message:{seq:13,run_id:'r1',channel:'ops',msg_type:'human',sender:'human',body_md:'运维频道通知',mentions:[]}});
      await sendOps;
    })()''')


@pytest.mark.parametrize('mode_path', ['/swarm', '/boost', '/teamwork', '/'])
def test_f4_human_message_state_badges_both_templates_and_sse_update(mode_path):
    run_dashboard(r'''(async()=>{
      const isClassicTemplate = window.location.pathname === '/';
      assert.equal(isSwarmDashboard(), !isClassicTemplate);
      const run={id:'r1',project_id:'p1',mode:isClassicTemplate?'swarm':window.location.pathname.slice(1),status:'active'};
      const messages=[
        {seq:1,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@alpha m1',mentions:['alpha']},
        {seq:2,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'m2',mentions:[]},
        {seq:3,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@alpha m3',mentions:['alpha']},
        {seq:4,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@alpha m4',mentions:['alpha']},
        {seq:5,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@alpha m5',mentions:['alpha']},
        {seq:6,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'m6',mentions:[]},
        {seq:7,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@alpha m7',mentions:['alpha']},
        {seq:8,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'@alpha m8',mentions:['alpha']},
        {seq:9,run_id:'r1',channel:'human',msg_type:'human',sender:'human',body_md:'m9',mentions:[]},
        {seq:10,run_id:'r1',channel:'main',msg_type:'info',sender:'alpha',body_md:'worker reply',mentions:[]},
      ];
      const human_message_states={
        '1':{state:'pending_relay',target:'alpha',detail:'queued for relay',acked:false,error:null},
        '2':{state:'pending_coordinator',target:null,detail:'waiting coordinator',acked:false,error:null},
        '3':{state:'in_flight',target:'alpha',detail:'sending now',acked:false,error:null},
        '4':{state:'needs_reconciliation',target:'alpha',detail:'lease expired',acked:false,error:null},
        '5':{state:'delivered',target:'alpha',detail:'confirmed by host',acked:false,error:null},
        '6':{state:'handled',target:null,detail:'<b>已统筹采纳</b>',acked:false,error:null},
        '7':{state:'failed',target:'alpha',detail:'host busy',acked:false,error:'<img onerror=1> timeout'},
        '8':{state:'failed',target:'alpha',detail:'acked by coordinator',acked:true,error:'closed'},
        '9':{state:'unhandled_ended',target:null,detail:'ended before read',acked:false,error:null},
      };
      state.selectedRunId='r1';
      applySnapshot({run,workers:[{id:'w1',name:'alpha',role:'coder',status:'working',agent_id:'nat-a'}],messages,human_message_states});
      state.loadState='ready';
      renderBoardFeed();

      const html=el.boardFeed.innerHTML;
      if (isClassicTemplate) {
        assert.ok(html.includes('message-details'),'non-swarm path exercises collapsible feed-row template');
        assert.ok(html.includes('feed-meta-line'));
      } else {
        assert.ok(html.includes('ag-msg-row'),'swarm/boost/teamwork path exercises ag-msg-row template');
        assert.ok(html.includes('ag-msg-identity'));
      }

      for (const [st, expectedText] of [
        ['pending_relay','待转达 @alpha'],
        ['pending_coordinator','待协调者处理'],
        ['in_flight','转达中 @alpha'],
        ['needs_reconciliation','转达待核对'],
        ['delivered','已转达 @alpha'],
        ['handled','协调者已处理'],
        ['failed','转达失败'],
        ['unhandled_ended','任务结束前未处理'],
      ]) {
        assert.ok(html.includes(`data-human-state="${st}"`),`missing state attr ${st}`);
        assert.ok(html.includes(expectedText),`missing badge label ${expectedText}`);
      }
      // XSS escaped in tooltip; acked flag differentiated; non-human seq 10 gets no badge
      assert.ok(html.includes('&lt;b&gt;已统筹采纳&lt;/b&gt;'));
      assert.ok(!html.includes('<img onerror=1>'));
      assert.ok(html.includes('data-acked="false"'));
      assert.ok(html.includes('data-acked="true"'));
      assert.equal(html.match(/human-state-badge/g).length,9);

      // native_action_updated SSE refreshes snapshot and flips badges automatically
      if (!isClassicTemplate) {
        connectEventSource('r1');
        const stream=streams.at(-1);
        const reqBefore=requests.length;
        stream.events.native_action_updated({data:JSON.stringify({run_id:'r1'})});
        assert.equal(requests.length,reqBefore+1);
        assert.equal(requests.at(-1).url,'/api/runs/r1/snapshot');
        requests.at(-1).resolve({
          run,
          workers:[{id:'w1',name:'alpha',role:'coder',status:'working',agent_id:'nat-a'}],
          messages:messages.slice(0,2),
          human_message_states:{
            '1':{state:'delivered',target:'alpha',detail:'confirmed via SSE',acked:false,error:null},
            '2':{state:'handled',target:null,detail:'coordinator resolved via SSE',acked:false,error:null},
          },
        });
        await new Promise(setImmediate);
        const updatedHtml=el.boardFeed.innerHTML;
        assert.ok(updatedHtml.includes('已转达 @alpha'));
        assert.ok(updatedHtml.includes('协调者已处理'));
        assert.ok(updatedHtml.includes('coordinator resolved via SSE'));
        assert.ok(!updatedHtml.includes('待转达 @alpha'));
        assert.ok(!updatedHtml.includes('待协调者处理'));
      }
    })()''', path=mode_path)


def test_mode_chrome_mascot_icons_and_fallback_toggle_across_all_three_modes():
    html = (APP.parent / "index.html").read_text(encoding="utf-8")
    css = (APP.parent / "styles.css").read_text(encoding="utf-8")

    # Landing cards and topbar mode nav carry per-mode mascot mini-icons + SVG fallbacks
    for mode_cls, mode_key, variant in (
        ("mode-choice-boost", "boost", "worker-3"),
        ("mode-choice-teamwork", "teamwork", "worker-0"),
        ("mode-choice-swarm", "swarm", "coordinator"),
    ):
        card = html.split(f'class="mode-choice {mode_cls}"', 1)[1].split("</a>", 1)[0]
        assert f'class="mascot-mini-icon mascot-mini-24" data-mv="{variant}" data-mc="head"' in card
        assert 'class="mascot-fallback-svg"' in card
        nav_seg = html.split(f'data-mode-key="{mode_key}"', 1)[1].split("</a>", 1)[0]
        assert f'class="mascot-mini-icon" data-mv="{variant}" data-mc="head"' in nav_seg

    assert 'class="mascot-mini-icon sidebar-swarm-icon"' in html
    assert 'class="mascot-mini-icon swarm-tab-icon"' in html
    assert "http://" not in html and "https://" not in html

    # CSS generalizes landing & workbench mini-icon rules cleanly under data-avatar-style="mascot"
    assert 'html.has-mascot[data-avatar-style="mascot"] .mode-choice .mascot-mini-icon' in css
    assert 'html.has-mascot[data-avatar-style="mascot"] .mode-choice .mascot-fallback-svg' in css
    assert 'html.has-mascot[data-avatar-style="mascot"] #dashboardShell.swarm-display .swarm-tab-icon' in css
    assert 'html.has-mascot[data-avatar-style="mascot"] #dashboardShell.swarm-display .sidebar-swarm-icon' in css

    for mode_path, expected_mv in (("/boost", "worker-3"), ("/teamwork", "worker-0"), ("/swarm", "coordinator")):
        run_dashboard(r'''(() => {
          const tabIcon = testNode(), sideIcon = testNode();
          const origQsa = document.querySelectorAll;
          document.querySelectorAll = (sel) => sel === '.swarm-tab-icon, .sidebar-swarm-icon' ? [tabIcon, sideIcon] : origQsa(sel);
          const mode = window.location.pathname.slice(1);
          const expected = mode === 'boost' ? 'worker-3' : mode === 'teamwork' ? 'worker-0' : 'coordinator';
          assert.equal(modeMascotVariant(mode), expected);

          state.run = { id: 'r1', mode, status: 'active', title: 'Mode Icon Sync' };
          state.loadState = 'ready';
          updateTopRunControls();
          assert.equal(tabIcon.getAttribute('data-mv'), expected);
          assert.equal(sideIcon.getAttribute('data-mv'), expected);

          // Sidebar run cards render each mode's matching mascot variant
          assert.ok(renderRunSidebarCard({ id: 'rb', mode: 'boost', status: 'active' }, true).includes('data-mv="worker-3"'));
          assert.ok(renderRunSidebarCard({ id: 'rt', mode: 'teamwork', status: 'active' }, true).includes('data-mv="worker-0"'));
          assert.ok(renderRunSidebarCard({ id: 'rs', mode: 'swarm', status: 'active' }, true).includes('data-mv="coordinator"'));

          // Avatar style preference toggles document attribute cleanly
          setAvatarStyle('initials');
          assert.equal(document.documentElement.getAttribute('data-avatar-style'), 'initials');
          setAvatarStyle('mascot');
          assert.equal(document.documentElement.getAttribute('data-avatar-style'), 'mascot');
        })()''', path=mode_path)


def test_boost_solo_coordinator_dedup_and_step_mode_enrichment():
    run_dashboard(r'''(() => {
      state.loadState = 'ready';
      state.run = { id: 'b-solo', mode: 'boost', status: 'active', workflow_version: 5, title: 'Boost Solo Fix', session_seq: 2 };
      state.workflow = {
        steps: [
          {
            id: 'bs1', step_key: 'LocalPatch', kind: 'task', state: 'candidate_review', owner: 'coordinator', verifier: 'verifier', attempt: 1,
            criteria: ['Unit tests pass'], dependencies: [],
            checkpoint: {
              execution_kind: 'coordinator_local',
              local_revision_boundaries: [{ content_digest: 'd1' }, { content_digest: 'd2' }],
              challenge: { agent_id: '/root/verifier' },
              review_dimensions: { v1: { specification: 'PASS', code: 'PASS', stress: 'NOT_RUN', evidence: 'PASS' } },
            },
          },
          {
            id: 'bs2', step_key: 'PendingChallenge', kind: 'task', state: 'implementing', owner: 'coordinator', verifier: 'verifier', attempt: 0,
            criteria: ['Smoke pass'], dependencies: [],
            checkpoint: { execution_kind: 'coordinator_local' },
          },
        ],
        artifacts: [], verifications: [], blockers: [],
        stage_timings: {
          stage_order: ['author', 'candidate_review'],
          totals_sec: { author: 75, candidate_review: 30 },
          logged_span_sec: 105,
          steps: [{ step_id: 'bs1', step_key: 'LocalPatch', stages_sec: { author: 75, candidate_review: 30 } }],
        },
      };
      state.workers = [
        { id: 'wc', name: 'coordinator', role: 'coordinator', status: 'working', current_task: 'Applying local patch' },
        { id: 'wv', name: 'verifier', role: 'verifier', status: 'waiting', current_task: 'Standing by' },
      ];
      state.messages = [];

      renderAll();
      const front = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(front.includes('ag-goal-mode-pill') && front.includes('tint-boost'));
      assert.ok(front.includes('ag-mode-exec-pill') && front.includes('本地执行 · Solo'));
      assert.ok(front.includes('2 个步骤进行中'));
      assert.ok(front.includes('执行步骤'));
      assert.ok(front.includes('ag-solo-badge') && front.includes('本地执行') && front.includes('本地修订边界 2'));
      assert.ok(front.includes('ag-rework-badge') && front.includes('返工 1/3'));
      assert.ok(front.includes('ag-challenge-pill is-pass') && front.includes('独立质询 · 已记录'));
      assert.ok(front.includes('ag-challenge-pill is-pending') && front.includes('独立质询 · 待质询'));
      assert.ok(front.includes('ag-step-mode-meta-row') && front.includes('ag-timing-pill') && front.includes('作者实现 1分15秒'));
      assert.ok(front.includes('ag-review-dims') && front.includes('规格：PASS') && front.includes('反例：NOT_RUN'));

      // Coordinator deduplication: hero card owns data-worker-id="wc", no duplicate tile in strip
      assert.ok(front.includes('ag-team-hero-card is-coord" data-worker-id="wc"'));
      assert.ok(!front.includes('id="ag-team-tile-wc"'));
      assert.ok(front.includes('id="ag-team-tile-wv"'));
      assert.ok(front.includes('1 名活跃'));

      // Members tab merges active coordinator worker into pinned ag-coord-pin-card (single button, no duplicate)
      const membersHtml = el.workersList.innerHTML;
      assert.equal((membersHtml.match(/data-worker-id="wc"/g) || []).length, 1);
      assert.ok(membersHtml.includes('ag-coord-pin-card') && membersHtml.includes('Applying local patch'));
      assert.ok(membersHtml.includes('data-worker-id="wv"'));

      // Pure Solo (only coordinator registered): horizontal member strip is omitted
      state.workers = [{ id: 'wc', name: 'coordinator', role: 'coordinator', status: 'working', current_task: 'Pure solo' }];
      renderOverview();
      const pureSoloFront = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(pureSoloFront.includes('data-worker-id="wc"'));
      assert.ok(!pureSoloFront.includes('ag-team-strip'));

      // Ended run keeps unstopped coordinator worker visible in leftover block (never hidden)
      state.run.status = 'completed';
      renderWorkers();
      assert.ok(el.workersList.innerHTML.includes('任务已结束 · 登记未收尾 1'));
      assert.ok(el.workersList.innerHTML.includes('data-worker-id="wc"'));

      // Delegated Boost run shows 委派执行 pill instead of Solo
      state.run.status = 'active';
      state.workflow.steps = [{ id: 'd1', step_key: 'Delegated', kind: 'task', state: 'implementing', owner: 'coder1', verifier: 'verifier', attempt: 0, criteria: [], dependencies: [], checkpoint: { execution_kind: 'native' } }];
      state.workers = [{ id: 'w1', name: 'coder1', role: 'coder', status: 'working' }];
      renderOverview();
      assert.ok(el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0].includes('委派执行'));
    })()''', path='/boost')


def test_teamwork_contract_bar_handoff_milestone_ownership_and_board_accent():
    run_dashboard(r'''(() => {
      state.loadState = 'ready';
      state.run = { id: 'tw-1', mode: 'teamwork', status: 'active', workflow_version: 5, title: 'Teamwork Refactor', session_seq: 4 };
      state.taskPacket = {
        version: 3, status: 'active', title: 'Frozen Contract', goal: 'Deliver modular API safely',
        file_ownership: { coder1: ['src/api.py', 'src/models.py'], verifier: ['tests/test_api.py'] },
        acceptance_criteria: ['API contract green', 'Zero ownership conflicts'],
      };
      state.planReadiness = {
        ready: false,
        uncovered_criteria: ['Zero ownership conflicts'],
        ownership_conflicts: [{ step_id: 'm1', other_step_id: 'm2', paths: ['src/api.py'] }],
      };
      state.resumeContext = {
        facts_digest: 'facts-tw', frozen_packet_id: 'pkt-3', milestones: [],
        artifact_refs: [], verification_refs: [],
        unresolved: { inbox: [], controls: [], native_actions: [] },
        handoffs: [{ step_id: 'm1', digest: 'handoff-m1-dig', recipient_agent_id: 'coord_next', current: true, acknowledged: false }],
        forbidden_actions: [],
      };
      state.workflow = {
        steps: [{
          id: 'm1', step_key: 'Milestone-API', kind: 'milestone', state: 'handoff', owner: 'coder1', verifier: 'verifier', attempt: 2,
          criteria: ['API contract green'], dependencies: [],
          checkpoint: { review_dimensions: { v1: { specification: 'PASS', code: 'PASS', stress: 'PASS', evidence: 'FAIL' } } },
        }],
        artifacts: [], verifications: [], blockers: [],
        stage_timings: { stage_order: ['author'], totals_sec: { author: 120 }, logged_span_sec: 120, steps: [{ step_id: 'm1', step_key: 'Milestone-API', stages_sec: { author: 120 } }] },
      };
      state.workers = [
        { id: 'w1', name: 'coder1', role: 'coder', status: 'working', current_task: 'Wrapping milestone 1' },
        { id: 'w2', name: 'verifier', role: 'verifier', status: 'waiting', current_task: 'Waiting next milestone' },
      ];
      state.messages = [
        { seq: 1, sender: 'coder1', sender_role: 'coder', msg_type: 'handoff', channel: 'main', summary: 'Milestone 1 ready for handoff' },
        { seq: 2, sender: 'coordinator', sender_role: 'coordinator', msg_type: 'info', channel: 'main', summary: 'Acknowledged receipt' },
      ];

      renderAll();
      const fullOv = el.overviewContent.innerHTML;
      const front = fullOv.split('class="swarm-diagnostics"')[0];
      assert.ok(fullOv.includes('class="swarm-diagnostics"'), 'legacy diagnostics container preserved');
      assert.ok(front.includes('ag-goal-mode-pill') && front.includes('tint-teamwork'));
      assert.ok(front.includes('ag-contract-bar') && front.includes('任务包 v3'));
      assert.ok(front.includes('data-view="members" data-packet') && front.includes('文件归属 2 人 · 3 处路径'));
      assert.ok(front.includes('ag-readiness-pill is-warn') && front.includes('未覆盖验收项 1') && front.includes('范围冲突 1'));

      // Handoff milestone stays visible in In-Progress card AND Attention callout
      assert.ok(front.includes('ag-active-card') && front.includes('Milestone-API') && front.includes('ag-milestone-badge'));
      assert.ok(front.includes('1 个步骤进行中'));
      assert.ok(front.includes('分工步骤'));
      assert.ok(front.includes('<h2>现在该处理</h2>') && front.includes('等待交接确认') && front.includes('文件归属冲突'));

      // Step expand contains rework badge, timing, 4-dim review chips, and milestone handoff row
      assert.ok(front.includes('ag-rework-badge') && front.includes('返工 2/3'));
      assert.ok(front.includes('ag-step-mode-meta-row') && front.includes('ag-timing-pill'));
      assert.ok(front.includes('ag-review-dims') && front.includes('规格：PASS') && front.includes('证据：FAIL'));
      assert.ok(front.includes('ag-handoff-row') && front.includes('交接包待确认') && front.includes('handoff-m1-dig'));

      // Owned-paths pills appear in Team Hero (when member selected) and Members tab
      state.swarmTeamSelected = 'w1';
      renderOverview();
      assert.ok(el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0].includes('ag-owned-paths-pill'));
      assert.ok(el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0].includes('负责 2 处路径'));
      assert.ok(el.workersList.innerHTML.includes('ag-owned-paths-pill') && el.workersList.innerHTML.includes('负责 2 处路径'));

      // Message board tags handoff rows with .is-handoff (and not plain info rows)
      const boardRows = el.boardFeed.innerHTML.split('<article ').slice(1);
      assert.equal(boardRows.length, 2);
      assert.ok(boardRows[0].includes('ag-msg-row') && boardRows[0].includes('is-handoff'));
      assert.ok(!boardRows[1].includes('is-handoff'));

      // Clear readiness warnings -> displays 计划就绪 (.is-ok)
      state.planReadiness = { ready: true, uncovered_criteria: [], ownership_conflicts: [] };
      renderOverview();
      const readyFront = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(readyFront.includes('ag-readiness-pill is-ok') && readyFront.includes('计划就绪'));
      assert.ok(!readyFront.includes('文件归属冲突'));
    })()''', path='/teamwork')


def test_mascot_parity_empty_states_chips_hive_inspector_and_reduced_motion():
    run_dashboard(r'''(() => {
      // Load mock pixel sprite manifest so both mascot & initials paths exercise real branches
      window.ORCH_MASCOT = {
        crops: { head: { size: 24, frames: ['idle', 'blink', 'talk'] }, full: { size: 90, frames: ['idle', 'blink', 'w1', 'w2', 'w3', 'w4'] } },
        sheets: Object.fromEntries(
          ['coordinator', 'worker-0', 'worker-1', 'worker-2', 'worker-3', 'worker-4', 'worker-5'].map(
            (k) => [k, { head: 'data:image/png;base64,AA', full: 'data:image/png;base64,AA' }]
          )
        ),
        overlays: { z: 'data:image/png;base64,AA', alert: 'data:image/png;base64,AA' },
      };

      // 1. Empty states use renderMascotEmptyState (except loading overview)
      state.loadState = 'loading';
      renderOverview();
      assert.ok(!el.overviewContent.innerHTML.includes('empty-mascot'));
      state.loadState = 'empty';
      renderOverview();
      assert.ok(el.overviewContent.innerHTML.includes('empty-mascot'));

      state.taskPacket = null;
      renderTaskPacket();
      assert.ok(el.taskPacketBody.innerHTML.includes('empty-mascot'));

      state.workers = []; state.messages = []; state.workflow = { steps: [], artifacts: [], verifications: [], blockers: [] };
      renderGraph();
      assert.ok(el.graphCanvasHost.innerHTML.includes('empty-mascot'));
      const emptyDag = renderSwarmTaskGraph();
      assert.ok(emptyDag.includes('empty-mascot') && emptyDag.includes('暂无任务图') && emptyDag.includes('切到「Mentions」'));
      assert.ok(renderSwarmHive().includes('empty-mascot'));
      state.selectedWorkerId = null;
      renderInspector();
      assert.ok(el.inspectorBody.innerHTML.includes('empty-mascot'));

      // 2. Populated surfaces render mascot chips/avatars consistently
      state.loadState = 'ready';
      state.run = { id: 'p1', mode: 'teamwork', status: 'active', workflow_version: 5, title: 'Parity Run' };
      state.taskPacket = { version: 1, status: 'active', goal: 'G', file_ownership: { coder1: ['src/x.py'], shared: ['README.md'] }, acceptance_criteria: [] };
      state.workers = [
        { id: 'w1', name: 'coder1', role: 'coder', status: 'working', workspace_id: 'ws1' },
        { id: 'w2', name: 'verifier', role: 'verifier', status: 'waiting' },
      ];
      state.workspaces = [{ id: 'ws1', mode: 'git_clone', status: 'active', branch_name: 'worker/coder1', path: '/tmp/ws1' }];
      state.workflow = {
        steps: [{ id: 's1', step_key: 'SliceA', kind: 'task', state: 'rework', owner: 'coder1', verifier: 'verifier', attempt: 1, criteria: [], dependencies: [], checkpoint: {} }],
        artifacts: [], verifications: [], blockers: [],
      };
      state.progressStatus = {
        classification: 'normal_wait', incomplete: true, coordinator_required: true, blockers: [], dependency_waits: [],
        potential_candidates: [{ kind: 'workflow_gate_required', step_id: 's1', state: 'rework', step_key: 'SliceA', owner: 'coder1', execution_kind: 'native' }],
      };
      state.messages = [{ seq: 1, sender: 'coordinator', sender_role: 'coordinator', mentions: ['coder1'], channel: 'main', summary: 'Go' }];

      renderTaskPacket();
      assert.ok(el.taskPacketBody.innerHTML.includes('ag-member-chip') && el.taskPacketBody.innerHTML.includes('@coder1'));

      renderOverview();
      const attHtml = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(attHtml.includes('ag-member-chip') && attHtml.includes('data-worker-id="w1"'));

      const dagHtml = renderSwarmTaskGraph();
      assert.ok(dagHtml.includes('ag-member-chip') && dagHtml.includes('swarm-task-list-row') && dagHtml.includes('mascot-avatar'));
      assert.ok(dagHtml.includes('width:184px;height:84px'));

      state.graphSelectedNode = 'coder1';
      renderGraph();
      assert.ok(el.graphDetailBar.innerHTML.includes('graph-detail-avatar') && el.graphDetailBar.innerHTML.includes('mascot-avatar'));

      // Hive SVG: waiting blue dot (#60a5fa), localized legend, mode-aware aria-label (mascot & initials)
      const hiveMascot = renderSwarmHive();
      assert.ok(hiveMascot.includes('aria-label="Teamwork 协作视图"'));
      assert.ok(hiveMascot.includes('mascot-svg') && hiveMascot.includes('#60a5fa'));
      assert.ok(hiveMascot.includes('已完成') && hiveMascot.includes('刚刚发送') && hiveMascot.includes('等待前序'));
      assert.ok(!hiveMascot.includes('Tasks done'));

      // Inspector avatar on both bound workspace and unbound worker, refreshed immediately by setAvatarStyle
      state.selectedWorkerId = 'w1';
      renderInspector();
      assert.ok(el.inspectorBody.innerHTML.includes('inspector-summary-avatar') && el.inspectorBody.innerHTML.includes('mascot-avatar'));
      setAvatarStyle('initials');
      assert.ok(el.inspectorBody.innerHTML.includes('inspector-summary-avatar') && !el.inspectorBody.innerHTML.includes('mascot-avatar'));
      const hiveInitials = renderSwarmHive();
      assert.ok(!hiveInitials.includes('mascot-svg') && hiveInitials.includes('#60a5fa'));
      setAvatarStyle('mascot');
      assert.ok(el.inspectorBody.innerHTML.includes('mascot-avatar'));

      state.selectedWorkerId = 'w2';
      renderInspector();
      assert.ok(el.inspectorBody.innerHTML.includes('inspector-summary-avatar') && el.inspectorBody.innerHTML.includes('mascot-avatar'));

      // prefers-reduced-motion respected by #swarmPacketToggleBtn scrollIntoView
      initSwarmDisplay();
      const scrollCalls = [];
      el.taskPacketSection.scrollIntoView = (opts) => scrollCalls.push(opts);
      el.taskPacketSection.open = false;
      window.reducedMotion = true;
      el.swarmPacketToggleBtn.dispatchEvent({ type: 'click' });
      assert.deepEqual(scrollCalls.at(-1), { block: 'nearest', behavior: 'auto' });
      el.taskPacketSection.open = false;
      window.reducedMotion = false;
      el.swarmPacketToggleBtn.dispatchEvent({ type: 'click' });
      assert.deepEqual(scrollCalls.at(-1), { block: 'nearest', behavior: 'smooth' });
    })()''', path='/teamwork')


def test_swarm_display_mode_scoped_css_tokens_and_hero_glow():
    css = (APP.parent / "styles.css").read_text(encoding="utf-8")

    dark_base_idx = css.index('[data-theme="dark"] .swarm-display {')
    for theme in ("light", "dark"):
        for mode in ("boost", "teamwork", "swarm"):
            selector = f'[data-theme="{theme}"] .swarm-display[data-mode="{mode}"] {{'
            idx = css.index(selector)
            assert idx > dark_base_idx, f"{selector} must override .swarm-display cascade"
            block = css[idx : css.index("}", idx)]
            for token in (
                "--ag-mode-accent:",
                "--ag-mode-tint:",
                "--ag-hero-glow:",
                "--mode-accent:",
                "--mode-accent-strong:",
                "--mode-accent-tint:",
            ):
                assert token in block, f"{selector} missing {token}"

    assert "var(--ag-hero-glow" in css
    assert '.swarm-display[data-mode="boost"] .tab-item.active::after' in css
    assert '.swarm-display[data-mode="teamwork"] .tab-item.active::after' in css

    for cls in (
        ".ag-goal-mode-pill",
        ".ag-mode-exec-pill",
        ".ag-contract-bar",
        ".ag-readiness-pill",
        ".ag-milestone-badge",
        ".ag-solo-badge",
        ".ag-rework-badge",
        ".ag-step-mode-meta",
        ".ag-step-mode-meta-row",
        ".ag-challenge-pill",
        ".ag-timing-pill",
        ".ag-review-dims",
        ".ag-review-dim-chip",
        ".ag-handoff-row",
        ".ag-owned-paths-pill",
        ".ag-msg-row.is-handoff",
        ".swarm-task-node .ag-member-chip",
        ".swarm-task-list-row .ag-member-chip",
        ".graph-detail-avatar",
        ".inspector-summary-avatar",
    ):
        assert cls in css, f"Missing shared mode UI CSS class {cls}"

    reduced_tail = css[css.rindex("@media (prefers-reduced-motion: reduce)") :]
    assert ".ag-contract-bar button" in reduced_tail
    assert ".ag-msg-row.is-handoff" in reduced_tail


def test_snapshot_api_exposes_boost_evidence_packet_contracts_wave_handoffs_and_legacy_fallback(
    tmp_path: pathlib.Path,
):
    import asyncio
    import json
    import httpx

    from orchestrator.board import BoardService
    from orchestrator.config import Settings
    from orchestrator.daemon import create_app
    from orchestrator.db import Database
    from orchestrator.workflow import WorkflowService
    from orchestrator.workspace_mgr import WorkspaceManager

    project = tmp_path / "proj"
    project.mkdir()
    (project / "src").mkdir()
    (project / "src" / "orders.py").write_text("def export_csv():\n    return 'id,total\\n'\n", encoding="utf-8")
    (project / "src" / "auth.py").write_text("TOKEN_VERSION = 1\n", encoding="utf-8")

    settings = Settings(data_dir=tmp_path / "data", port_range=(29310, 29350))
    db = Database(settings=settings)
    board = BoardService(db, settings)
    ws_mgr = WorkspaceManager(db, settings)
    wf = WorkflowService(db)

    # 1) Populate a rich /boost run with repro_baseline, challenge findings, merge_equivalence & bakeoff
    boost_run = db.create_run(
        mode="boost",
        title="Boost Bakeoff & Challenge Run",
        project_root=project,
        metadata={
            "boost_bakeoff": {
                "variants": ["coder-a", "coder-b"],
                "winner_owner": "coder-a",
            }
        },
    )
    boost_id = boost_run["id"]
    db.save_task_packet(
        boost_id,
        title="Fix CSV rounding & empty export",
        goal="Eliminate empty input crash and decimal drift",
        file_ownership={"coder-a": ["src/orders.py"], "coder-b": ["src/orders.py"]},
        acceptance_criteria=["Empty orders emit BOM header", "Cents convert losslessly"],
    )
    w_ca = board.worker_register(boost_id, "coder-a", "coder", agent_id="/root/coder_a")
    board.worker_register(boost_id, "coder-b", "coder", agent_id="/root/coder_b")
    board.worker_register(boost_id, "verifier", "verifier", agent_id="/root/verifier")

    ws_a = ws_mgr.workspace_create(boost_id, "coder-a", copy_env=False)
    ws_b = ws_mgr.workspace_create(boost_id, "coder-b", copy_env=False)
    (pathlib.Path(ws_b["path"]) / "src" / "orders.py").write_text(
        "def export_csv():\n    # runner-up alternative implementation\n    return '\\ufeffid,total\\n'\n",
        encoding="utf-8",
    )
    ws_mgr.archive_bakeoff_runner_up(ws_b["id"], winning_workspace_id=ws_a["id"])
    db.update_workspace(ws_a["id"], status="merged")

    step_a = wf.step_save(
        boost_id,
        "impl_a",
        "coder-a",
        "verifier",
        workspace_id=ws_a["id"],
        criteria=["Empty orders emit BOM header", "Cents convert losslessly"],
    )
    step_b = wf.step_save(
        boost_id,
        "impl_b",
        "coder-b",
        "verifier",
        workspace_id=ws_b["id"],
        criteria=["Empty orders emit BOM header", "Cents convert losslessly"],
    )
    cp_a = {
        **(step_a.get("checkpoint") or {}),
        "duration_ms": 420,
        "repro_baseline": {
            "command_id": "repro_empty_orders",
            "exit_code": 1,
            "green_exit_code": 0,
            "receipt_file": str(tmp_path / "red_receipt.json"),
            "green_receipt_file": str(tmp_path / "green_receipt.json"),
            "sha256": "a" * 64,
            "summary": "IndexError on empty orders list",
        },
        "challenge": {
            "agent_id": "/root/verifier",
            "evidence_level": "challenge_fanout_v1",
            "report_file": str(tmp_path / "challenge_report.json"),
            "slices": ["spec_and_edge_cases", "regression_and_resource_safety"],
        },
        "findings": [
            {
                "id": "chf_crit_01",
                "source": "challenge_fanout_v1",
                "slice_id": "spec_and_edge_cases",
                "severity": "critical",
                "file": "src/orders.py",
                "line": 14,
                "criterion_id": "C1",
                "title": "Empty iterator raises StopIteration before BOM header",
                "counterexample": "orders=[]",
                "status": "resolved",
            },
            {
                "id": "chf_high_02",
                "source": "challenge_fanout_v1",
                "slice_id": "regression_and_resource_safety",
                "severity": "high",
                "file": "src/orders.py",
                "line": 29,
                "criterion_id": "C2",
                "title": "Suspected float input path",
                "counterexample": "total_cents='1999'",
                "status": "dismissed",
                "dismissal_reason": "Input schema enforces integer cents at boundary",
            },
            {
                "id": "chf_med_03",
                "source": "challenge_fanout_v1",
                "slice_id": "spec_and_edge_cases",
                "severity": "medium",
                "file": "src/orders.py",
                "line": 41,
                "criterion_id": "C2",
                "title": "Large batch newline flush granularity",
                "counterexample": "len(orders)=100000",
                "status": "open",
            },
        ],
        "merge_equivalence": {
            "single_workspace_equivalence_proof": True,
            "mode": "snapshot",
            "basis": "single-workspace clean fast-forward: merged tree matches approved candidate artifact",
            "zero_external_drift_before_merge": True,
            "target_matches_candidate_digest": True,
            "criteria_full_coverage": True,
        },
    }
    cp_b = {
        **(step_b.get("checkpoint") or {}),
        "duration_ms": 910,
    }
    with db.transaction() as conn:
        conn.execute(
            "UPDATE workflow_steps SET state = 'done', checkpoint_json = ? WHERE id = ?",
            (json.dumps(cp_a), step_a["id"]),
        )
        conn.execute(
            "UPDATE workflow_steps SET state = 'superseded', checkpoint_json = ? WHERE id = ?",
            (json.dumps(cp_b), step_b["id"]),
        )

    # 2) Populate a /teamwork run exercising draft_review -> frozen plan_gate, packet_contracts & wave_handoffs
    tw_run = db.create_run(
        mode="teamwork",
        title="Teamwork Contract Pipeline",
        project_root=project,
    )
    tw_id = tw_run["id"]
    contracts_spec = [
        {
            "id": "contract_order_export_api",
            "kind": "http_api",
            "title": "GET /api/orders/export CSV contract",
            "signature": "GET /api/orders/export -> text/csv (order_id,total_yuan)",
            "producer_step_key": "m1_backend_export",
            "consumer_step_keys": ["m2_frontend_download"],
            "contract_files": ["src/orders.py"],
            "verify_hint": "pytest tests/test_orders.py -q",
        }
    ]
    db.save_task_packet(
        tw_id,
        title="Cross-module CSV Export",
        goal="Deliver backend CSV endpoint and frontend downloader",
        file_ownership={"coder-api": ["src/orders.py"], "coder-ui": ["src/ui.js"]},
        acceptance_criteria=["Backend contract green", "Frontend consumer green"],
        status="draft_review",
        locked_decisions=["Empty export still outputs UTF-8 BOM header"],
        non_goals=["Do not touch legacy order import"],
        shared_readonly_paths=["src/auth.py"],
        interface_contracts=contracts_spec,
    )

    # 3) Populate a historical legacy run with ZERO new metadata keys
    legacy_run = db.create_run(
        mode="teamwork",
        title="Legacy Pre-Differentiation Run",
        project_root=project,
        metadata={},
    )
    legacy_id = legacy_run["id"]
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO task_packets (id, run_id, version, title, goal, file_ownership_json, acceptance_criteria_json, status, created_at)
            VALUES ('pkt_legacy_1', ?, 1, 'Legacy Goal', 'Old packet without metadata contracts', '{"coder":["src/orders.py"]}', '["Tests pass"]', 'active', 1700000000.0)
            """,
            (legacy_id,),
        )

    async def verify_http_snapshots():
        app = create_app(settings, db=db, start_watchdog=False, manage_pid_file=False, start_gc=False)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                # Check /boost snapshot projection
                r_boost = await client.get(f"/api/runs/{boost_id}/snapshot")
                assert r_boost.status_code == 200
                snap_b = r_boost.json()
                be = snap_b["boost_evidence"]
                assert be["has_evidence"] is True
                assert len(be["repro_baselines"]) == 1
                repro = be["repro_baselines"][0]
                assert repro["command_id"] == "repro_empty_orders"
                assert repro["red_exit_code"] == 1
                assert repro["green_exit_code"] == 0
                assert repro["green_passed"] is True
                assert be["challenge_summary"]["total"] == 3
                assert be["challenge_summary"]["by_severity"]["critical"] == 1
                assert be["challenge_summary"]["by_severity"]["high"] == 1
                assert be["challenge_summary"]["by_severity"]["medium"] == 1
                assert be["challenge_summary"]["by_status"] == {"open": 1, "resolved": 1, "dismissed": 1}
                assert be["merge_equivalence"]["single_workspace_equivalence_proof"] is True
                bo = be["bakeoff"]
                assert bo["enabled"] is True
                assert bo["status"] == "decided"
                assert bo["winner_owner"] == "coder-a"
                by_owner = {c["owner"]: c for c in bo["candidates"]}
                assert by_owner["coder-a"]["is_winner"] is True
                assert by_owner["coder-a"]["duration_ms"] == 420
                assert by_owner["coder-b"]["outcome"] == "runner_up"
                assert by_owner["coder-b"]["has_archived_diff"] is True
                assert by_owner["coder-b"]["archive_source"] == "bakeoff_runner_up"

                # Runner-up diff endpoint remains readable after directory cleanup
                r_diff = await client.get(f"/api/workspaces/{ws_b['id']}/diff")
                assert r_diff.status_code == 200
                diff_json = r_diff.json()
                assert diff_json.get("archived") is True or "orders.py" in json.dumps(diff_json)

                # Check /teamwork snapshot in draft_review plan_gate state
                r_tw_draft = await client.get(f"/api/runs/{tw_id}/snapshot")
                assert r_tw_draft.status_code == 200
                pc_draft = r_tw_draft.json()["packet_contracts"]
                assert pc_draft["status"] == "draft_review"
                assert pc_draft["plan_gate_pending"] is True
                assert pc_draft["plan_gate"]["status"] == "awaiting_confirmation"
                assert pc_draft["locked_decisions"] == ["Empty export still outputs UTF-8 BOM header"]
                assert pc_draft["non_goals"] == ["Do not touch legacy order import"]
                assert pc_draft["shared_readonly_paths"] == ["src/auth.py"]
                assert pc_draft["readonly_clean"] is True

                # Freeze packet v2, add Wave 1 + Wave 2 steps and wave_handoff_pack
                db.save_task_packet(
                    tw_id,
                    title="Cross-module CSV Export",
                    goal="Deliver backend CSV endpoint and frontend downloader",
                    file_ownership={"coder-api": ["src/orders.py"], "coder-ui": ["src/ui.js"]},
                    acceptance_criteria=["Backend contract green", "Frontend consumer green"],
                    status="frozen",
                    locked_decisions=["Empty export still outputs UTF-8 BOM header"],
                    non_goals=["Do not touch legacy order import"],
                    shared_readonly_paths=["src/auth.py"],
                    interface_contracts=contracts_spec,
                )
                board.worker_register(tw_id, "coder-api", "coder", agent_id="/root/coder_api")
                board.worker_register(tw_id, "coder-ui", "coder", agent_id="/root/coder_ui")
                board.worker_register(tw_id, "verifier", "verifier", agent_id="/root/tw_verifier")
                ws_m1 = ws_mgr.workspace_create(tw_id, "coder-api", copy_env=False)
                db.update_workspace(ws_m1["id"], status="merged")
                m1 = wf.step_save(
                    tw_id,
                    "m1_backend_export",
                    "coder-api",
                    "verifier",
                    workspace_id=ws_m1["id"],
                    kind="milestone",
                    criteria=["Backend contract green"],
                )
                m2 = wf.step_save(
                    tw_id,
                    "m2_frontend_download",
                    "coder-ui",
                    "verifier",
                    kind="milestone",
                    dependencies=[m1["id"]],
                    criteria=["Frontend consumer green"],
                )
                expected_sha = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
                m1_cp = {
                    **(m1.get("checkpoint") or {}),
                    "wave_handoff_pack": {
                        "step_key": "m1_backend_export",
                        "merged_commit": "abc1234def56",
                        "summary": "Export endpoint landed with BOM header",
                        "changed_files": [{"path": "src/orders.py", "status": "M"}],
                        "contract_file_digests": {"src/orders.py": expected_sha},
                    },
                }
                with db.transaction() as conn:
                    conn.execute(
                        "UPDATE workflow_steps SET state = 'done', checkpoint_json = ? WHERE id = ?",
                        (json.dumps(m1_cp), m1["id"]),
                    )

                r_tw_frozen = await client.get(f"/api/runs/{tw_id}/snapshot")
                assert r_tw_frozen.status_code == 200
                snap_tw = r_tw_frozen.json()
                pc_frozen = snap_tw["packet_contracts"]
                wh = snap_tw["wave_handoffs"]
                assert pc_frozen["status"] == "frozen"
                assert pc_frozen["plan_gate_pending"] is False
                assert pc_frozen["plan_gate"]["status"] == "confirmed"
                ic0 = pc_frozen["interface_contracts"][0]
                assert ic0["producer_step_key"] == "m1_backend_export"
                assert ic0["consumer_step_keys"] == ["m2_frontend_download"]
                assert ic0["upstream_merged_ready"] is True
                assert ic0["contract_file_digests"]["src/orders.py"] == expected_sha
                assert wh["has_waves"] is True
                assert [w["label"] for w in wh["waves"]] == ["Wave 1", "Wave 2"]
                assert wh["waves"][0]["status"] == "done"
                assert wh["waves"][1]["steps"][0]["step_id"] == m2["id"]
                assert wh["pipeline"][-1]["label"] == "整树终验"
                assert wh["pipeline"][-1]["kind"] == "final_verify"

                # Check historical legacy run snapshot compatibility
                r_leg = await client.get(f"/api/runs/{legacy_id}/snapshot")
                assert r_leg.status_code == 200
                snap_leg = r_leg.json()
                assert snap_leg["boost_evidence"]["has_evidence"] is False
                assert snap_leg["packet_contracts"]["has_contracts"] is False
                assert snap_leg["packet_contracts"]["locked_decisions"] == []
                assert snap_leg["packet_contracts"]["interface_contracts"] == []
                assert snap_leg["wave_handoffs"]["waves"] == []

    try:
        asyncio.run(verify_http_snapshots())
    finally:
        db.close()
        assert w_ca["name"] == "coder-a"


def test_boost_v2_focal_card_repro_challenge_bakeoff_and_noise_reduction():
    run_dashboard(r'''(async () => {
      bindEvents();
      const snapshot = {
        run: { id: 'b-v2', project_id: 'p1', mode: 'boost', status: 'active', workflow_version: 5, title: 'Boost Fastpath Challenge' },
        task_packet: { version: 1, status: 'frozen', title: 'CSV Rounding Fix', goal: 'Fix boundary rounding & empty crash', acceptance_criteria: ['AC-1', 'AC-2'] },
        workers: [
          { id: 'w-a', name: 'coder-a', role: 'coder', status: 'stopped', workspace_id: 'ws-a' },
          { id: 'w-b', name: 'coder-b', role: 'coder', status: 'stopped', workspace_id: 'ws-b' },
          { id: 'w-v', name: 'verifier', role: 'verifier', status: 'waiting' },
        ],
        workspaces: [
          { id: 'ws-a', worker_name: 'coder-a', status: 'merged', mode: 'git_clone', path: '/tmp/ws-a' },
          { id: 'ws-b', worker_name: 'coder-b', status: 'cleaned', mode: 'git_clone', path: '/tmp/ws-b' },
        ],
        channels: ['main', '#backend', '#verify', 'human'],
        messages: [
          { seq: 1, run_id: 'b-v2', sender: 'coordinator', sender_role: 'coordinator', channel: 'main', msg_type: 'info', summary: 'Started boost_begin' },
          { seq: 2, run_id: 'b-v2', sender: 'verifier', sender_role: 'verifier', channel: '#verify', msg_type: 'test', summary: 'Candidate A passed all slices' },
        ],
        workflow: {
          steps: [
            { id: 's-a', step_key: 'impl_a', kind: 'task', state: 'done', owner: 'coder-a', verifier: 'verifier', workspace_id: 'ws-a', attempt: 1, criteria: ['AC-1', 'AC-2'], dependencies: [], checkpoint: { execution_kind: 'native' } },
            { id: 's-b', step_key: 'impl_b', kind: 'task', state: 'superseded', owner: 'coder-b', verifier: 'verifier', workspace_id: 'ws-b', attempt: 0, criteria: ['AC-1', 'AC-2'], dependencies: [], checkpoint: { execution_kind: 'native' } },
          ],
          artifacts: [], verifications: [], blockers: [],
        },
        boost_evidence: {
          has_evidence: true,
          repro_baselines: [
            {
              step_id: 's-a', step_key: 'impl_a', command_id: 'repro_empty_csv',
              red_command_id: 'repro_empty_csv', red_exit_code: 2, red_summary: 'IndexError: list index out of range <img onerror=bad>',
              green_passed: true, green_exit_code: 0, green_verification_id: 'ver_green_991234',
              status: 'green',
            },
          ],
          findings: [
            {
              id: 'chf_1', step_id: 's-a', step_key: 'impl_a', source: 'challenge_fanout_v1',
              slice_id: 'spec_and_edge_cases', severity: 'critical', status: 'resolved',
              file: 'src/csv_export.py', line: 42, title: 'Empty rows crash header writer',
              counterexample: 'export_orders([])',
            },
            {
              id: 'chf_2', step_id: 's-a', step_key: 'impl_a', source: 'challenge_fanout_v1',
              slice_id: 'regression_and_resource_safety', severity: 'high', status: 'dismissed',
              file: 'src/csv_export.py', line: 88, title: 'Float rounding suspect',
              counterexample: 'amount=0.1+0.2', dismissal_reason: 'Cents integer validated upstream <script>bad()</script>',
            },
            {
              id: 'chf_3', step_id: 's-a', step_key: 'impl_a', source: 'challenge_fanout_v1',
              slice_id: 'spec_and_edge_cases', severity: 'medium', status: 'open',
              file: 'src/csv_export.py', line: 105, title: 'Trailing newline normalization note',
              counterexample: 'notes="a\\r\\nb"',
            },
          ],
          merge_equivalence: {
            step_id: 's-a', step_key: 'impl_a',
            single_workspace_equivalence_proof: true,
            mode: 'git_clone', base_commit: '1111111aaaa', merged_tree_sha: '2222222bbbb',
            basis: 'single-workspace clean fast-forward: merged tree matches approved candidate artifact',
          },
          bakeoff: {
            enabled: true, status: 'decided', winner_step_id: 's-a', winner_workspace_id: 'ws-a', winner_owner: 'coder-a',
            candidates: [
              {
                candidate_id: 's-a', label: 'coder-a', step_id: 's-a', step_key: 'impl_a', step_state: 'done',
                owner: 'coder-a', worker_name: 'coder-a', worker_id: 'w-a', workspace_id: 'ws-a',
                passed_criteria: 2, total_criteria: 2, all_criteria_passed: true, duration_ms: 420,
                open_high_findings: 0, outcome: 'winner', is_winner: true, merged: true,
              },
              {
                candidate_id: 's-b', label: 'coder-b', step_id: 's-b', step_key: 'impl_b', step_state: 'superseded',
                owner: 'coder-b', worker_name: 'coder-b', worker_id: 'w-b', workspace_id: 'ws-b',
                passed_criteria: 2, total_criteria: 2, all_criteria_passed: true, duration_ms: 910,
                open_high_findings: 1, outcome: 'runner_up', is_winner: false, merged: false,
                has_archived_diff: true, archive_source: 'bakeoff_runner_up',
                diff_stats: { total_files: 1, added_lines: 14, deleted_lines: 3 },
              },
            ],
          },
        },
      };

      state.selectedProjectId = 'p1';
      state.selectedRunId = 'b-v2';
      applySnapshot(snapshot);
      state.loadState = 'ready';
      renderAll();

      const front = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(front.includes('ag-boost-evidence-card') && front.includes('攻坚与反证证据卡'));
      assert.ok(front.includes('Red → Green 复现对照'));
      assert.ok(front.includes('exit 2') && front.includes('exit 0') && front.includes('GREEN 通过'));
      assert.ok(front.includes('Challenge Findings 多切片反例面板'));
      assert.ok(front.includes('CRITICAL 1') && front.includes('HIGH 1') && front.includes('MEDIUM 1'));
      assert.ok(front.includes('src/csv_export.py:42') && front.includes('export_orders([])'));
      assert.ok(front.includes('已修复') && front.includes('已驳回') && front.includes('待消项'));
      assert.ok(front.includes('单仓等树证明 · 已核验'));
      assert.ok(!front.includes('<img onerror=bad>') && !front.includes('<script>bad()</script>'));

      // Bake-off A/B comparison table + runner-up archived diff inspection
      assert.ok(front.includes('ag-bakeoff-table') && front.includes('A/B 双候选竞速评测'));
      assert.ok(front.includes('胜出已合入') && front.includes('落选已归档'));
      assert.ok(front.includes('查看落选归档 Diff (+14/-3)'));
      assert.ok(front.includes('data-bakeoff-diff-ws="ws-b"'));

      const diffPromise = selectWorkspaceForDiff('ws-b', 'w-b');
      assert.equal(requests.at(-1).url, '/api/workspaces/ws-b/diff');
      requests.at(-1).resolve({ archived: true, archive_source: 'bakeoff_runner_up', dirty_count: 1, files: [{ path: 'src/csv_export.py', status: 'M' }] });
      await diffPromise;
      assert.equal(state.selectedWorkspaceId, 'ws-b');
      assert.ok(el.inspectorBody.innerHTML.includes('src/csv_export.py'));

      // Boost noise reduction: multi-channel bar hidden (single timeline), default graph is execution/challenge chain
      assert.equal(el.channelTabs.classList.contains('hidden'), true);
      assert.equal(state.activeChannel, 'all');
      assert.equal(el.boardFeed.innerHTML.split('<article ').slice(1).length, 2, 'single timeline keeps all events visible');
      assert.equal(state.swarmGraphView, 'tasks');
      switchTab('graph');
      assert.equal(el.swarmGraphTasksBtn.textContent, '执行与反证链');
      assert.equal(el.swarmTaskGraph.classList.contains('hidden'), false);
      assert.equal(el.swarmHiveGraph.classList.contains('hidden'), true);
      assert.ok(el.swarmTaskGraph.innerHTML.includes('ag-boost-chain') && el.swarmTaskGraph.innerHTML.includes('① Red 失败复现'));
    })()''', path='/boost')


def test_teamwork_v2_plan_gate_contracts_wave_ribbon_and_default_dependency_dag():
    run_dashboard(r'''(() => {
      bindEvents();
      const baseRun = { id: 'tw-v2', project_id: 'p1', mode: 'teamwork', status: 'active', workflow_version: 5, title: 'Teamwork Wave Pipeline' };
      const contracts = [
        {
          id: 'c_orders', kind: 'http_api', title: 'GET /api/orders/export',
          signature: 'GET /api/orders/export -> text/csv (order_id,total_yuan)',
          producer_step_key: 'm1_backend_export', consumer_step_keys: ['m2_frontend_download', 'm2_worker_audit'],
          contract_files: ['src/api/orders.py'],
          upstream_merged_ready: false, producer_state: 'ready_to_merge',
          contract_file_digests: {},
        },
      ];

      // 1) Draft review plan_gate state: top confirmation banner prominently rendered
      state.selectedProjectId = 'p1';
      state.selectedRunId = 'tw-v2';
      applySnapshot({
        run: baseRun,
        task_packet: {
          version: 1, status: 'draft_review', title: 'Order Export Architecture',
          goal: 'Freeze backend/frontend CSV contract before Wave 1',
          file_ownership: { 'coder-api': ['src/api/orders.py'], 'coder-ui': ['src/web/export.js'] },
          acceptance_criteria: ['Contract green', 'UI download green'],
        },
        packet_contracts: {
          has_contracts: true, version: 1, status: 'draft_review', plan_gate_pending: true,
          plan_gate: { status: 'awaiting_confirmation', pending: true, required: true },
          locked_decisions: ['Empty export emits UTF-8 BOM header'],
          non_goals: ['No historical import changes'],
          shared_readonly_paths: ['src/core/auth.py', 'migrations/0001.sql'],
          readonly_clean: true, readonly_violations: [],
          interface_contracts: contracts,
        },
        wave_handoffs: { has_waves: false, waves: [], pipeline: [], packs: [], blocking_contract_step_ids: [] },
        workers: [], messages: [], workflow: { steps: [], artifacts: [], verifications: [], blockers: [] },
      });
      state.loadState = 'ready';
      renderAll();

      const draftFront = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(draftFront.includes('ag-plan-gate-card') && draftFront.includes('待确认架构契约与文件归属矩阵'));
      assert.ok(draftFront.includes('PLAN GATE · v1') && draftFront.includes('draft_review'));
      assert.ok(draftFront.indexOf('ag-plan-gate-card') < draftFront.indexOf('ag-goal-card'), 'plan_gate banner must sit above goal card');

      // 2) Frozen contract + Wave 1 candidate PASS (ready_to_merge, NOT yet merged) blocking Wave 2
      const stepsBeforeMerge = [
        { id: 'st-1', step_key: 'm1_backend_export', kind: 'milestone', state: 'ready_to_merge', owner: 'coder-api', verifier: 'verifier', workspace_id: 'ws-1', criteria: ['Contract green'], dependencies: [], checkpoint: {} },
        { id: 'st-2', step_key: 'm2_frontend_download', kind: 'milestone', state: 'planned', owner: 'coder-ui', verifier: 'verifier', criteria: ['UI download green'], dependencies: ['st-1'], checkpoint: {} },
      ];
      applySnapshot({
        run: baseRun,
        task_packet: {
          version: 2, status: 'frozen', title: 'Order Export Architecture',
          goal: 'Freeze backend/frontend CSV contract before Wave 1',
          file_ownership: { 'coder-api': ['src/api/orders.py'], 'coder-ui': ['src/web/export.js'] },
          acceptance_criteria: ['Contract green', 'UI download green'],
        },
        packet_contracts: {
          has_contracts: true, version: 2, status: 'frozen', plan_gate_pending: false,
          plan_gate: { status: 'confirmed', pending: false, required: false },
          locked_decisions: ['Empty export emits UTF-8 BOM header'],
          non_goals: ['No historical import changes'],
          shared_readonly_paths: ['src/core/auth.py', 'migrations/0001.sql'],
          readonly_clean: true, readonly_violations: [],
          interface_contracts: contracts,
        },
        wave_handoffs: {
          has_waves: true,
          waves: [
            { wave: 1, wave_index: 1, label: 'Wave 1', status: 'active', done_count: 0, total_count: 1, steps: [{ step_id: 'st-1', step_key: 'm1_backend_export', state: 'ready_to_merge' }] },
            { wave: 2, wave_index: 2, label: 'Wave 2', status: 'pending', done_count: 0, total_count: 1, steps: [{ step_id: 'st-2', step_key: 'm2_frontend_download', state: 'planned' }] },
          ],
          pipeline: [
            { wave: 1, label: 'Wave 1', kind: 'wave', status: 'active' },
            { wave: 2, label: 'Wave 2', kind: 'wave', status: 'pending' },
            { wave: 3, label: '整树终验', kind: 'final_verify', status: 'pending', done: false },
          ],
          packs: [],
          blocking_contract_step_ids: ['st-1'],
        },
        workers: [
          { id: 'w1', name: 'coder-api', role: 'coder', status: 'waiting', workspace_id: 'ws-1' },
          { id: 'w2', name: 'coder-ui', role: 'coder', status: 'waiting' },
        ],
        workspaces: [{ id: 'ws-1', worker_name: 'coder-api', status: 'active' }],
        messages: [],
        workflow: { steps: stepsBeforeMerge, artifacts: [], verifications: [], blockers: [] },
        progress_status: { classification: 'normal_wait', dependency_waits: [{ step_id: 'st-2', dependencies: ['st-1'] }], blockers: [], potential_candidates: [] },
      });
      renderAll();

      const preMergeFront = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(!preMergeFront.includes('ag-plan-gate-card'), 'frozen packet hides draft_review banner');
      assert.ok(preMergeFront.includes('ag-teamwork-contracts-card') && preMergeFront.includes('架构契约与波次门禁卡'));
      assert.ok(preMergeFront.includes('契约已冻结'));
      assert.ok(preMergeFront.includes('锁定决策 1') && preMergeFront.includes('Non-goals 1'));
      assert.ok(preMergeFront.includes('Empty export emits UTF-8 BOM header'));
      assert.ok(preMergeFront.includes('跨模块接口契约表') && preMergeFront.includes('GET /api/orders/export'));
      assert.ok(preMergeFront.includes('m1_backend_export') && preMergeFront.includes('m2_frontend_download, m2_worker_audit'));
      assert.ok(preMergeFront.includes('等待上游合入'), 'ready_to_merge step is NOT yet merged and must show 等待上游合入');
      assert.ok(preMergeFront.includes('shared_readonly_paths · 零越界（2 处受保护）'));
      assert.ok(preMergeFront.includes('Wave 1') && preMergeFront.includes('Wave 2') && preMergeFront.includes('整树终验'));

      // Teamwork default relationship graph is Dependency DAG (tasks), highlighting blocking upstream contract node st-1
      assert.equal(state.swarmGraphView, 'tasks');
      switchTab('graph');
      assert.equal(el.swarmGraphTasksBtn.textContent, '依赖与波次');
      assert.equal(el.swarmTaskGraph.classList.contains('hidden'), false);
      assert.equal(el.swarmHiveGraph.classList.contains('hidden'), true);
      const dagHtml = el.swarmTaskGraph.innerHTML;
      assert.ok(dagHtml.includes('is-contract-blocker') && dagHtml.includes('data-contract-blocker="true"'));
      assert.ok(dagHtml.includes('阻塞下游') && dagHtml.includes('当前阻塞下游契约节点 · 1'));

      // 3) Wave 1 merged with SHA-256 wave_handoff_pack -> shows fingerprint & 上游合入就绪, clears DAG blocker
      const sha = '9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08';
      state.packetContracts.interface_contracts[0].upstream_merged_ready = true;
      state.packetContracts.interface_contracts[0].contract_file_digests = { 'src/api/orders.py': sha };
      state.packetContracts.readonly_violations = [{ kind: 'modified_readonly_path', owner: 'coder-ui', path: 'src/core/auth.py' }];
      state.waveHandoffs.blocking_contract_step_ids = [];
      state.waveHandoffs.waves[0].status = 'done';
      state.waveHandoffs.waves[0].done_count = 1;
      state.workflow.steps[0].state = 'done';
      state.progressStatus.dependency_waits = [];
      renderAll();

      const postMergeFront = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
      assert.ok(postMergeFront.includes('上游合入就绪'));
      assert.ok(postMergeFront.includes('orders.py:9f86d081884c'));
      assert.ok(postMergeFront.includes('只读保护越界 1 处'));
      assert.ok(el.swarmTaskGraph.innerHTML.includes('上游契约节点均已畅通'));
    })()''', path='/teamwork')


@pytest.mark.parametrize('mode_path', ['/boost', '/teamwork', '/swarm'])
def test_legacy_runs_graceful_fallback_and_swarm_isolation_across_viewports_and_themes(mode_path):
    css = (APP.parent / "styles.css").read_text(encoding="utf-8")
    # Guard responsive & theme CSS contracts for 1440x900, 1024x768, 390x844 and light/dark themes
    assert '#dashboardShell[data-mode="boost"] #channelTabs' in css
    assert "@media (max-width: 640px)" in css
    assert ".ag-table-scroll" in css and "overflow-x: auto" in css
    assert '[data-theme="dark"] .ag-plan-gate-card' in css
    assert '[data-theme="dark"] .swarm-task-node.is-contract-blocker' in css

    run_dashboard(r'''(() => {
      bindEvents();
      const mode = window.location.pathname.slice(1);
      // Historical legacy snapshot: omits boost_evidence, packet_contracts, wave_handoffs completely
      const legacySnapshot = {
        run: { id: 'legacy-1', project_id: 'p-old', mode, status: 'completed', workflow_version: 4, title: 'Historical Legacy Run' },
        task_packet: {
          version: 1, status: 'active', title: 'Legacy Packet',
          goal: 'Complete legacy work cleanly without new metadata keys',
          file_ownership: { worker1: ['src/app.py'] },
          acceptance_criteria: ['Legacy tests pass'],
        },
        workers: [
          { id: 'w1', name: 'worker1', role: mode === 'swarm' ? 'swarm_worker' : 'coder', status: 'stopped' },
          { id: 'w2', name: 'verifier', role: 'verifier', status: 'stopped' },
        ],
        channels: ['main', '#backend', 'human'],
        messages: [
          { seq: 1, run_id: 'legacy-1', sender: 'worker1', channel: 'main', msg_type: 'info', summary: 'Legacy delivery complete' },
        ],
        workflow: {
          steps: [
            { id: 's1', step_key: 'legacy_slice', kind: 'task', state: 'done', owner: 'worker1', verifier: 'verifier', criteria: ['Legacy tests pass'], dependencies: [], checkpoint: {} },
          ],
          artifacts: [], verifications: [], blockers: [],
        },
      };

      for (const [width, height] of [[1440, 900], [1024, 768], [390, 844]]) {
        window.innerWidth = width;
        window.innerHeight = height;
        for (const theme of ['light', 'dark']) {
          applyTheme(theme);
          state.selectedProjectId = 'p-old';
          state.selectedRunId = 'legacy-1';
          applySnapshot(legacySnapshot);
          state.loadState = 'ready';
          renderAll();

          const front = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
          assert.ok(front.includes('ag-goal-card') && front.includes('Legacy Packet'));
          assert.ok(front.includes('ag-progress-card') && front.includes('legacy_slice'));
          // Legacy runs without new metadata must gracefully fallback without rendering empty v2 focal shells
          assert.ok(!front.includes('ag-boost-evidence-card'), `unexpected boost card on legacy ${mode}`);
          assert.ok(!front.includes('ag-teamwork-contracts-card'), `unexpected teamwork card on legacy ${mode}`);
          assert.ok(!front.includes('ag-plan-gate-card'), `unexpected plan_gate card on legacy ${mode}`);
          assert.ok(!front.includes('undefined') && !front.includes('NaN'));

          if (mode === 'swarm') {
            assert.equal(el.channelTabs.classList.contains('hidden'), false, 'swarm preserves multi-channel bar');
            assert.equal(state.swarmGraphView, 'hive', 'swarm preserves default hive graph');
          } else {
            assert.equal(state.swarmGraphView, 'tasks');
          }

          switchTab('graph');
          switchTab('members');
          switchTab('board');
          switchTab('overview');
        }
      }
    })()''', path=mode_path)


def test_live_rpc_boost_begin_and_teamwork_waves_project_cleanly_into_v2_dashboard(
    tmp_path: pathlib.Path,
):
    import asyncio
    import json
    import sys
    import httpx

    from orchestrator.board import BoardService
    from orchestrator.config import Settings
    from orchestrator.daemon import create_app
    from orchestrator.db import Database
    from orchestrator.rpc_handlers import RpcDispatcher
    from orchestrator.verify_runner import collect
    from orchestrator.workspace_mgr import WorkspaceManager

    project = tmp_path / "live_proj"
    project.mkdir()
    (project / "api.py").write_text("SCHEMA_VER = 1\n", encoding="utf-8")
    (project / "ui.py").write_text("CONSUMES = 1\n", encoding="utf-8")
    (project / "readonly.py").write_text("FROZEN = True\n", encoding="utf-8")

    settings = Settings(data_dir=tmp_path / "live_data", port_range=(29410, 29450))
    db = Database(settings=settings)
    board = BoardService(db, settings)
    ws_mgr = WorkspaceManager(db, settings)
    rpc = RpcDispatcher(db, board, ws_mgr)

    try:
        # 1) Real boost_begin (bakeoff_variants=["coder-a", "coder-b"]) -> snapshot -> /boost DOM
        b_res = rpc.dispatch(
            "workflow_prepare_dispatch",
            {
                "dispatch_action": "boost_begin",
                "project_root": str(project),
                "title": "Live Boost Bakeoff",
                "goal": "Pick fastest verified implementation",
                "file_ownership": {"coder-a": ["api.py"], "coder-b": ["api.py"]},
                "acceptance_criteria": ["API schema upgraded"],
                "execution_kind": "native",
                "bakeoff_variants": ["coder-a", "coder-b"],
                "message_key": "boost-begin-live-1",
                "session_id": "sess-live-boost",
            },
        )
        boost_run_id = b_res["run_id"]

        # 2) Real Teamwork Wave 1 -> merge (auto wave_handoff_pack) -> Wave 2 prepare_wave -> snapshot -> /teamwork DOM
        tw_run = rpc.dispatch(
            "run_create",
            {
                "mode": "teamwork",
                "title": "Live Teamwork Wave Pipeline",
                "project_root": str(project),
            },
        )
        tw_run_id = tw_run["id"]
        rpc.dispatch(
            "task_packet_save",
            {
                "run_id": tw_run_id,
                "title": "Wave Contract Delivery",
                "goal": "Upgrade api.py in Wave 1 and consume in Wave 2 without touching readonly.py",
                "file_ownership": {"coder-1": ["api.py"], "coder-2": ["ui.py"]},
                "acceptance_criteria": ["AC-API", "AC-UI"],
                "status": "frozen",
                "locked_decisions": ["Keep SCHEMA_VER integer"],
                "non_goals": ["No CLI changes"],
                "shared_readonly_paths": ["readonly.py"],
                "interface_contracts": [
                    {
                        "id": "ic_api",
                        "kind": "python_module",
                        "title": "api.SCHEMA_VER contract",
                        "signature": "SCHEMA_VER: int == 2",
                        "producer_step_key": "w1_api",
                        "consumer_step_keys": ["w2_ui"],
                        "contract_files": ["api.py"],
                    }
                ],
            },
        )
        w1_prep = rpc.dispatch(
            "workflow_prepare_dispatch",
            {
                "run_id": tw_run_id,
                "dispatch_action": "dispatch",
                "step_key": "w1_api",
                "owner": "coder-1",
                "task_name": "coder_1",
                "verifier": "verifier",
                "verifier_task_name": "verifier_1",
                "create_workspace": True,
                "criteria": ["AC-API"],
                "instruction": "Upgrade SCHEMA_VER to 2",
                "message_key": "tw-w1-dispatch",
                "options": {"step_kind": "milestone"},
            },
        )
        rpc.dispatch(
            "native_action_record_call",
            {
                "run_id": tw_run_id,
                "action_id": w1_prep["action_id"],
                "claim_token": w1_prep["claim_token"],
                "expected_revision": w1_prep["expected_revision"],
                "outcome": "confirmed",
                "raw_response": {"agent_id": "/root/coder_1"},
            },
        )
        w1_step_id = w1_prep["step"]["id"]
        w1_ws_id = w1_prep["workspace"]["id"]
        w1_ws_path = pathlib.Path(w1_prep["workspace"]["path"])
        w1_msg_id = w1_prep["message_id"]
        rpc.dispatch(
            "workflow_author_turn",
            {"run_id": tw_run_id, "step_id": w1_step_id, "message_id": w1_msg_id, "phase": "accept"},
        )
        (w1_ws_path / "api.py").write_text("SCHEMA_VER = 2\n", encoding="utf-8")
        rpc.dispatch(
            "workflow_author_turn",
            {
                "run_id": tw_run_id,
                "step_id": w1_step_id,
                "message_id": w1_msg_id,
                "phase": "submit",
                "summary": "Upgraded SCHEMA_VER to 2",
            },
        )
        req_ver = rpc.dispatch(
            "workflow_prepare_dispatch",
            {
                "run_id": tw_run_id,
                "dispatch_action": "request_verify",
                "step_id": w1_step_id,
                "task_name": "verifier_1",
                "message_key": "tw-w1-verify",
            },
        )
        rpc.dispatch(
            "native_action_record_call",
            {
                "run_id": tw_run_id,
                "action_id": req_ver["action_id"],
                "claim_token": req_ver["claim_token"],
                "expected_revision": req_ver["expected_revision"],
                "outcome": "confirmed",
                "raw_response": {"agent_id": "/root/verifier_1"},
            },
        )
        ver_prep = rpc.dispatch(
            "workflow_verifier_turn",
            {
                "run_id": tw_run_id,
                "step_id": w1_step_id,
                "phase": "prepare",
                "scope": "candidate",
                "env_profile": "windows_minimal_py",
                "verification_commands": [
                    {
                        "id": "chk_api",
                        "argv": [
                            sys.executable,
                            "-c",
                            "from pathlib import Path; assert 'SCHEMA_VER = 2' in Path('api.py').read_text()",
                        ],
                        "cwd": str(w1_ws_path),
                        "timeout_sec": 15,
                        "criteria": ["AC-API"],
                    }
                ],
            },
        )
        rec_dir = tmp_path / "w1_receipt"
        collect(ver_prep["artifact"]["manifest_path"], rec_dir)
        rpc.dispatch(
            "workflow_verifier_turn",
            {
                "run_id": tw_run_id,
                "step_id": w1_step_id,
                "phase": "record",
                "scope": "candidate",
                "verdict": "PASS",
                "artifact_id": ver_prep["artifact"]["id"],
                "receipt_files": [str(rec_dir / "receipt.json")],
                "criteria_results": [{"criterion": "AC-API", "status": "PASS"}],
                "summary": "Wave 1 candidate verified",
            },
        )
        rpc.dispatch(
            "workspace_merge",
            {"workspace_id": w1_ws_id, "complete_step": True},
        )
        rpc.dispatch(
            "workflow_prepare_dispatch",
            {
                "run_id": tw_run_id,
                "dispatch_action": "prepare_wave",
                "verifier": "verifier",
                "verifier_task_name": "verifier_1",
                "wave_items": [
                    {
                        "step_key": "w2_ui",
                        "owner": "coder-2",
                        "task_name": "coder_2",
                        "criteria": ["AC-UI"],
                        "dependencies": ["w1_api"],
                        "instruction": "Consume SCHEMA_VER == 2",
                        "message_key": "tw-w2-ui",
                    }
                ],
            },
        )

        async def fetch_live_snapshots():
            app = create_app(settings, db=db, start_watchdog=False, manage_pid_file=False, start_gc=False)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    rb = await client.get(f"/api/runs/{boost_run_id}/snapshot")
                    rt = await client.get(f"/api/runs/{tw_run_id}/snapshot")
                    assert rb.status_code == 200 and rt.status_code == 200
                    return rb.json(), rt.json()

        live_boost_snap, live_tw_snap = asyncio.run(fetch_live_snapshots())
        boost_snap_file = tmp_path / "live_boost_snap.json"
        tw_snap_file = tmp_path / "live_tw_snap.json"
        boost_snap_file.write_text(json.dumps(live_boost_snap), encoding="utf-8")
        tw_snap_file.write_text(json.dumps(live_tw_snap), encoding="utf-8")

        # Render real RPC-produced snapshots directly in web/app.js VM!
        run_dashboard(
            f"""(() => {{
              const snap = readTestJson({json.dumps(str(boost_snap_file))});
              state.selectedProjectId = snap.run.project_id;
              state.selectedRunId = snap.run.id;
              applySnapshot(snap);
              state.loadState = 'ready';
              renderAll();
              const front = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
              assert.ok(front.includes('ag-boost-evidence-card'));
              assert.ok(front.includes('ag-bakeoff-table'));
              assert.ok(front.includes('coder-a') && front.includes('coder-b'));
            }})()""",
            path="/boost",
        )
        run_dashboard(
            f"""(() => {{
              const snap = readTestJson({json.dumps(str(tw_snap_file))});
              state.selectedProjectId = snap.run.project_id;
              state.selectedRunId = snap.run.id;
              applySnapshot(snap);
              state.loadState = 'ready';
              renderAll();
              const front = el.overviewContent.innerHTML.split('class="swarm-diagnostics"')[0];
              assert.ok(front.includes('ag-teamwork-contracts-card'));
              assert.ok(front.includes('api.SCHEMA_VER contract'));
              assert.ok(front.includes('上游合入就绪'));
              assert.ok(front.includes('api.py:'));
              assert.ok(front.includes('shared_readonly_paths · 零越界（1 处受保护）'));
              assert.ok(front.includes('Wave 1') && front.includes('Wave 2') && front.includes('整树终验'));
            }})()""",
            path="/teamwork",
        )
    finally:
        db.close()







