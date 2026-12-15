"""Use the same VM harness as the dashboard; exhaust the HTTP pages, never the SSE sequence gaps."""
import pytest

from test_dashboard_behavior import run_dashboard


SETUP = r"""
const tick=()=>new Promise(setImmediate);
const run={id:'r',project_id:'p',mode:PAGE_MODE,status:'active'};
const msg=(seq,channel='main',run_id='r')=>({seq,run_id,channel,sender:'a',summary:'m'+seq,mentions:['beta']});
const page=(rows,direction='newer',has_more=false)=>({run_id:'r',messages:rows,
  message_page:{direction,first_seq:rows.at(0)?.seq??null,last_seq:rows.at(-1)?.seq??null,has_more}});
const snapshot=(rows,latest_seq,direction='newer',more=false)=>({run,latest_seq,message_count:12,...page(rows,direction,more)});
state.selectedProjectId='p';
const select=selectRun('r');
requests[0].resolve(snapshot([msg(100),msg(102)],102,'older',true));
await select;
const stream=streams[0];
const emit=(name,payload)=>stream.events[name]({data:JSON.stringify(payload)});
"""


@pytest.mark.parametrize("mode", ["swarm", "boost", "teamwork"])
def test_overflow_reconnect_and_burst_refresh_share_confirmed_cursor(mode):
    run_dashboard("(async()=>{" + SETUP + r"""
      emit('board_message',{run_id:'r',message:msg(199)});
      emit('board_message',{run_id:'r',message:msg(130),resync_required:true});
      assert.equal(requests[1].url,'/api/runs/r/snapshot?since_seq=102');
      stream.onerror();stream.onopen();
      for (let i=0; i<20; i++) emit('workflow_updated',{run_id:'r'});
      assert.equal(requests.length,2);
      requests[1].resolve(snapshot([msg(109),msg(130)],199,'newer',true));await tick();
      assert.equal(requests[2].url,'/api/runs/r/messages?since_seq=130&through_seq=199');
      emit('board_message',{run_id:'r',message:msg(245)});
      requests[2].resolve(page([msg(160),msg(199)]));await tick();
      assert.equal(requests.length,4);
      assert.equal(requests[3].url,'/api/runs/r/snapshot?since_seq=199');
      requests[3].resolve({...snapshot([msg(221),msg(245)],245),workers:[{id:'w',name:'latest'}]});await tick();
      assert.equal(requests.length,4);
      assert.equal(state.workers[0].name,'latest');
      assert.equal(state.messages.map(m=>m.seq).join(','),'100,102,109,130,160,199,221,245');
      assert.equal(state.boardConfirmedSeq,245);
      assert.equal(state.boardBeforeSeq,100);
    })()""", path="/" + mode)


def test_faulted_or_cross_run_catchup_does_not_confirm_incomplete_pages():
    run_dashboard("(async()=>{" + SETUP + r"""
      const request=refreshSnapshot('r');
      requests[1].resolve(snapshot([msg(115)],150,'newer',true));await tick();
      requests[2].resolve(page([msg(150,'main','foreign')]));
      assert.equal(await request,false);
      assert.equal(state.boardConfirmedSeq,102);assert.ok(state.snapshotSyncError);
      assert.equal(state.messages.map(m=>m.seq).join(','),'100,102');
      const retry=refreshSnapshot('r');
      assert.equal(requests[3].url,'/api/runs/r/snapshot?since_seq=102');
      requests[3].resolve(snapshot([msg(115)],150));assert.equal(await retry,false);
      assert.equal(state.boardConfirmedSeq,102);
      const success=refreshSnapshot('r');
      requests[4].resolve(snapshot([msg(115),msg(150)],150));assert.ok(await success);
      assert.equal(state.boardConfirmedSeq,150);assert.equal(state.snapshotSyncError,'');
    })()""")


def test_history_scroll_filter_jump_and_session_switch():
    run_dashboard("(async()=>{" + SETUP + r"""
      state.activeTab='board';state.activeChannel='main';state.mentionFilter='beta';
      state.graphStep=100;
      el.boardFeed.scrollTop=33;
      const anchor=testNode();anchor.dataset.seq='100';
      anchor.getBoundingClientRect=()=>({bottom:50,top:state.messages.length*100});
      el.boardFeed.getBoundingClientRect=()=>({top:5});
      el.boardFeed.querySelectorAll=()=>[anchor];el.boardFeed.querySelector=()=>anchor;
      const older=loadOlderMessages();loadOlderMessages();
      assert.equal(requests.length,2);assert.equal(requests[1].url,'/api/runs/r/messages?before_seq=100');
      requests[1].resolve(page([msg(44),msg(80,'team')],'older',true));await older;
      assert.equal(el.boardFeed.scrollTop,233);
      assert.equal(state.activeChannel,'main');assert.equal(state.mentionFilter,'beta');
      assert.equal(getFilteredMessages().map(m=>m.seq).join(','),'44,100,102');
      assert.equal(state.graphStep,100);
      const row=testNode();row.scrollIntoView=()=>{};el.boardFeed.querySelector=()=>row;
      const jump=jumpToSeqRow('12');
      assert.equal(requests[2].url,'/api/runs/r/messages?since_seq=11&through_seq=12');
      requests[2].resolve(page([msg(12)]));await jump;
      assert.equal(document.activeElement,row);
      assert.equal(state.boardBeforeSeq,44);assert.equal(state.boardConfirmedSeq,102);
      const missing=jumpToSeqRow('13');requests[3].resolve(page([]));await missing;
      assert.match(el.boardNotice.textContent,/找不到 #13/);
      const next=loadOlderMessages();
      assert.ok(requests[4].url.endsWith('before_seq=44'));
      clearRunState();requests[4].resolve(page([msg(11),msg(12)],'older'));await next;
      assert.equal(state.messages.length,0);assert.equal(state.boardBeforeSeq,null);
      assert.equal(state.boardConfirmedSeq,null);
    })()""")


def test_burst_paints_one_append_and_late_frame_cannot_write_a_different_run():
    run_dashboard("(async()=>{" + SETUP + r"""
      const frames=[],painted=[];
      globalThis.requestAnimationFrame=fn=>frames.push(fn);
      el.boardFeed.childElementCount=2;
      el.boardFeed.lastElementChild={dataset:{seq:'102'}};
      el.boardFeed.insertAdjacentHTML=(where,html)=>{assert.equal(where,'beforeend');painted.push(html)};
      for (let seq=103;seq<=125;seq++) upsertBoardMessage(msg(seq));
      assert.equal(frames.length,1);assert.equal(state.messages.length,25);
      frames.shift()();assert.equal(painted.length,1);
      assert.ok(!painted[0].includes('data-seq="102"') && painted[0].includes('data-seq="125"'));
      upsertBoardMessage(msg(200));
      const late=frames.shift();
      clearRunState();late();
      assert.equal(painted.length,1);assert.equal(state.messages.length,0);
    })()""")
