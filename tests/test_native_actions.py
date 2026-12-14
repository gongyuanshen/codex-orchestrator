import json

import pytest
from orchestrator.native_actions import NativeActionStore, NativeActionConflictError
from orchestrator.db import Database
from orchestrator.config import Settings
from orchestrator.board import BoardService
from orchestrator.inbox import InboxStore

@pytest.fixture
def setup(tmp_path):
    db = Database(settings=Settings(data_dir=tmp_path/'state'))
    board = BoardService(db)
    run = db.create_run(mode='boost',title='native',project_root=tmp_path)
    with db.transaction() as conn:
        conn.execute('UPDATE runs SET workflow_version=3 WHERE id=?', (run['id'],))
    board.worker_register(run['id'],'author','coder',agent_id='/root/author')
    message = InboxStore(db,board).send(run['id'],'root','author','one','notice','hello','original') ['message']
    store = NativeActionStore(db)
    yield db,board,run,message,store
    db.close()

def claim_args(setup):
    db,board,run,message,store = setup
    item = store.project(run['id'])['next_actions'][0]
    return {k:item[k] for k in ('run_id','source_type','source_id','recipient','action_type','source_digest')}

def test_claim_begin_record_and_no_business_ack(setup):
    db,board,run,message,store = setup
    args=claim_args(setup)
    claimed=store.update(action='claim',**args)
    with pytest.raises(NativeActionConflictError): store.update(action='claim',**args)
    begun=store.update(action='begin',action_id=claimed['action_id'],expected_revision=claimed['revision'],claim_token=claimed['claim_token'])
    result=store.update(action='record',action_id=begun['action_id'],expected_revision=begun['revision'],claim_token=begun['claim_token'],outcome='confirmed',evidence_ref='native:test',evidence_digest='a'*64,result='delivered')
    assert result['status']=='confirmed'
    assert InboxStore(db,board).get(message['id'])['status']=='pending'


def test_human_delivery_blocks_legacy_completion_until_confirmed_even_after_rejection(setup):
    from orchestrator.workflow import WorkflowConflictError
    db, board, run, _, store = setup
    rid = run["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE runs SET workflow_version=0 WHERE id=?", (rid,))
    msg = board.board_post(rid, "human", msg_type="human", summary="@author verify result")
    def complete():
        return db.update_run(rid, status="completed")
    for outcome in ("rejected", "confirmed"):
        with pytest.raises(WorkflowConflictError, match=f"human message #{msg['seq']}"):
            complete()
        item = next(a for a in store.project(rid)["next_actions"] if a["source_type"] == "human")
        args = {k: item[k] for k in ("run_id", "source_type", "source_id", "recipient", "action_type", "source_digest")}
        claim = store.update(action="claim", **args)
        begun = store.update(action="begin", action_id=claim["action_id"], expected_revision=claim["revision"],
                             claim_token=claim["claim_token"])
        with pytest.raises(WorkflowConflictError, match="human message"):
            complete()
        store.update(action="record", action_id=begun["action_id"], expected_revision=begun["revision"],
                     claim_token=begun["claim_token"], outcome=outcome, evidence_ref="host:result",
                     evidence_digest="a"*64, result=outcome)
    assert complete()["status"] == "completed"


def test_ack_failure_records_manually_handled_human_source_without_replaying(setup):
    from orchestrator.workflow import WorkflowConflictError, WorkflowService

    db, board, run, _, store = setup
    rid = run["id"]
    msg = board.board_post(rid, "human", msg_type="human", summary="@author verify result")
    item = next(a for a in store.project(rid)["next_actions"] if a["source_type"] == "human")
    args = {k: item[k] for k in ("run_id", "source_type", "source_id", "recipient", "action_type", "source_digest")}
    claim = store.update(action="claim", **args)
    begun = store.update(action="begin", action_id=claim["action_id"], expected_revision=claim["revision"],
                         claim_token=claim["claim_token"])
    failed = store.update(action="record", action_id=begun["action_id"], expected_revision=begun["revision"],
                          claim_token=begun["claim_token"], outcome="failed", evidence_ref="host:result",
                          evidence_digest="a"*64, result="Host rejected message delivery")
    with db.read_connection() as conn:
        with pytest.raises(WorkflowConflictError, match=f"human message #{msg['seq']}"):
            WorkflowService.require_handled_human_messages(conn, rid)
    with pytest.raises(NativeActionConflictError, match="original active run"):
        store.update(action="ack_failure", run_id="different-run", action_id=failed["action_id"],
                     expected_revision=failed["revision"], reason="Handled manually")
    store.update(action="ack_failure", run_id=rid, action_id=failed["action_id"],
                 expected_revision=failed["revision"], reason="Handled the guidance directly without resending")
    with db.read_connection() as conn:
        WorkflowService.require_handled_human_messages(conn, rid)
    assert not any(a["source_type"] == "human" for a in store.project(rid)["next_actions"])
    with pytest.raises(NativeActionConflictError):
        store.update(action="claim", **args)


def test_legacy_direct_completion_requires_disposition_of_native_failure(setup):
    from orchestrator.workflow import WorkflowConflictError

    db, _, run, _, store = setup
    rid = run["id"]
    with db.transaction() as conn:
        conn.execute("UPDATE runs SET workflow_version=0 WHERE id=?", (rid,))
    claim = store.update(action="claim", **claim_args(setup))
    begun = store.update(action="begin", action_id=claim["action_id"], expected_revision=claim["revision"],
                         claim_token=claim["claim_token"])
    failed = store.update(action="record", action_id=begun["action_id"], expected_revision=begun["revision"],
                          claim_token=begun["claim_token"], outcome="failed", evidence_ref="host:result",
                          evidence_digest="a"*64, result="Host rejected notice delivery")
    with pytest.raises(WorkflowConflictError, match=failed["action_id"]):
        db.update_run(rid, status="completed")
    store.update(action="ack_failure", run_id=rid, action_id=failed["action_id"],
                 expected_revision=failed["revision"], reason="Notice no longer needed; confirmed by coordinator")
    assert db.update_run(rid, status="completed")["status"] == "completed"


def test_restart_fences_token_and_unknown_never_replays(setup):
    db,board,run,message,store=setup
    args=claim_args(setup)
    claimed=store.update(action='claim',**args)
    store.recover()
    row=store.get(claimed['action_id'])
    assert row['status']=='needs_reconciliation'
    with pytest.raises(NativeActionConflictError): store.update(action='begin',action_id=row['action_id'],expected_revision=claimed['revision'],claim_token=claimed['claim_token'])
    with pytest.raises(NativeActionConflictError): store.update(action='claim',**args)

def test_source_change_rejected(setup):
    db,board,run,message,store=setup
    args=claim_args(setup)
    with db.transaction() as conn: conn.execute("UPDATE inbox_messages SET body_md='changed' WHERE id=?",(message['id'],))
    with pytest.raises(NativeActionConflictError,match='source'): store.update(action='claim',**args)

def test_begin_rechecks_stop_and_record_preserves_race(setup):
    db,board,run,message,store=setup
    claimed=store.update(action='claim',**claim_args(setup))
    worker=db.get_worker_by_name(run['id'],'author')
    db.request_worker_control(worker['id'],'stopped')
    with pytest.raises(NativeActionConflictError,match='control'):
        store.update(action='begin',action_id=claimed['action_id'],expected_revision=claimed['revision'],claim_token=claimed['claim_token'])

def test_unknown_and_definite_no_call_reconciliation(setup):
    db,board,run,message,store=setup
    args=claim_args(setup)
    claimed=store.update(action='claim',**args)
    store.recover()
    row=store.get(claimed['action_id'])
    evidence=dict(evidence_ref='fixture:observed',evidence_digest='b'*64,result='host inspected')
    unknown=store.update(action='reconcile',action_id=row['action_id'],expected_revision=row['revision'],outcome='unknown',**evidence)
    assert unknown['status']=='needs_reconciliation'
    with pytest.raises(NativeActionConflictError): store.update(action='claim',**args)
    rejected=store.update(action='reconcile',action_id=row['action_id'],expected_revision=unknown['revision'],outcome='rejected',**evidence)
    assert rejected['status']=='failed'
    assert store.update(action='claim',**args)['claim_token']!=claimed['claim_token']

def test_expired_late_receipt_persists_fence(setup):
    db,board,run,message,store=setup
    row=store.update(action='claim',**claim_args(setup))
    row=store.update(action='begin',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'])
    with db.transaction() as conn: conn.execute('UPDATE native_actions SET lease_expires_at=0 WHERE action_id=?',(row['action_id'],))
    with pytest.raises(NativeActionConflictError):
        store.update(action='record',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'],outcome='confirmed',evidence_ref='fixture:late',evidence_digest='c'*64,result='late')
    assert store.get(row['action_id'])['status']=='needs_reconciliation'
    assert store.get(row['action_id'])['history'][-1]['reason']=='lease_expired'

def test_reclaim_after_definite_rejection_preserves_dispatch_workspace(setup):
    db, board, run, message, store = setup
    args = claim_args(setup)
    claimed = store.update(action='claim', **args)
    frozen = claimed['snapshot'] | {'dispatch_workspace_id': 'ws_original'}
    with db.transaction() as conn:
        conn.execute('UPDATE native_actions SET snapshot_json=? WHERE action_id=?',
                     (json.dumps(frozen), claimed['action_id']))
    begun = store.update(action='begin', action_id=claimed['action_id'],
                         expected_revision=claimed['revision'], claim_token=claimed['claim_token'])
    rejected = store.update(action='record', action_id=begun['action_id'], expected_revision=begun['revision'],
                            claim_token=begun['claim_token'], outcome='rejected',
                            evidence_ref='fixture:rejected', evidence_digest='a'*64, result='Explicit host rejection')
    assert rejected['status'] == 'failed'
    reclaimed = store.update(action='claim', **args)
    assert reclaimed['action_id'] == begun['action_id']
    assert reclaimed['snapshot']['dispatch_workspace_id'] == 'ws_original'

def test_control_uses_original_id_and_does_not_ack(setup):
    db,board,run,message,store=setup
    worker=db.get_worker_by_name(run['id'],'author')
    control=db.request_worker_control(worker['id'],'stopped')
    item=store.project(run['id'])['next_actions'][0]
    assert item['source_type']=='control' and item['source_id']==control['id']
    row=store.update(action='claim',**{k:item[k] for k in ('run_id','source_type','source_id','recipient','action_type','source_digest')})
    row=store.update(action='begin',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'])
    store.update(action='record',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'],outcome='confirmed',evidence_ref='fixture:interrupt',evidence_digest='d'*64,result='interrupted')
    assert db.list_worker_controls(run['id'])[0]['status']=='pending'

def test_human_ambiguity_read_only_and_no_starvation(setup):
    db,board,run,message,store=setup
    pointer=board.board_post(run['id'],'human',body_md='original ambiguous text',msg_type='human')
    before=db.connect().total_changes
    projection=store.project(run['id'])
    assert projection['needs_clarification'][0]['seq']==pointer['seq']
    assert projection['needs_clarification'][0]['body_md']=='original ambiguous text'
    assert db.connect().total_changes==before


def test_claim_is_atomic_between_threads(setup):
    from concurrent.futures import ThreadPoolExecutor
    db,board,run,message,store=setup
    args=claim_args(setup)
    def claim():
        try: return store.update(action='claim',**args)['action_id']
        except NativeActionConflictError: return 'conflict'
    with ThreadPoolExecutor(2) as pool: results=list(pool.map(lambda _:claim(),range(2)))
    assert results.count('conflict')==1


def test_business_requires_admitted_step_even_old_inbox_api(setup):
    db,board,run,message,store=setup
    InboxStore(db,board).send(run['id'],'root','author','business','task','work','unadmitted')
    projected=store.project(run['id'])
    assert any('admitted workflow step' in r['reason'] for r in projected['needs_clarification'])


def test_record_after_control_race_keeps_actual_result(setup):
    db,board,run,message,store=setup
    row=store.update(action='claim',**claim_args(setup))
    row=store.update(action='begin',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'])
    worker=db.get_worker_by_name(run['id'],'author')
    db.request_worker_control(worker['id'],'stopped')
    result=store.update(action='record',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'],outcome='confirmed',evidence_ref='native:race',evidence_digest='e'*64,result='actual external delivery')
    assert result['status']=='needs_reconciliation'
    assert result['result']=='actual external delivery'
    assert 'control' in result['history'][-1]['source_race']

def test_ambiguous_sources_cannot_hide_later_valid_human(setup):
    db,board,run,message,store=setup
    for i in range(51): board.board_post(run['id'],'human',body_md=f'ambiguous {i}',msg_type='human')
    pointer=board.board_post(run['id'],'human',body_md='exact target',mentions=['author'],msg_type='human')
    projection=store.project(run['id'])
    assert any(r['source_id']==str(pointer['seq']) for r in projection['next_actions'])
    assert len(projection['needs_clarification'])==50
    assert projection['needs_clarification_count']==51
    assert projection['counts_complete'] is True


def test_normal_ack_before_record_is_not_race(setup):
    db,board,run,message,store=setup
    row=store.update(action='claim',**claim_args(setup))
    row=store.update(action='begin',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'])
    InboxStore(db,board).ack(message['id'],'author','accepted','actual receive')
    result=store.update(action='record',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'],outcome='confirmed',evidence_ref='native:received',evidence_digest='f'*64,result='received')
    assert result['status']=='confirmed'


def test_cancel_requires_definite_no_call(setup):
    db,board,run,message,store=setup
    row=store.update(action='claim',**claim_args(setup))
    store.recover(); row=store.get(row['action_id'])
    args=dict(action='reconcile',action_id=row['action_id'],expected_revision=row['revision'],evidence_ref='native:inspected',evidence_digest='1'*64,result='never invoked',cancel=True)
    with pytest.raises(ValueError): store.update(outcome='unknown',**args)
    result=store.update(outcome='not_called',**args)
    assert result['status']=='cancelled'
    assert store.project(run['id'])['next_actions']==[]

@pytest.mark.parametrize('mode',['boost','teamwork'])
def test_business_context_frozen_at_send_across_modes(tmp_path,mode):
    from orchestrator.workflow import WorkflowService
    db=Database(settings=Settings(data_dir=tmp_path/'state'))
    try:
        run=db.create_run(mode=mode,title='frozen',project_root=tmp_path)
        with db.transaction() as conn:
            conn.execute('UPDATE runs SET workflow_version=3 WHERE id=?', (run['id'],))
        board=BoardService(db)
        for name,role in [('author','coder'),('verifier','verifier')]: board.worker_register(run['id'],name,role,agent_id='/root/'+name)
        db.save_task_packet(run['id'],title='one',goal='one',file_ownership={'author':['source.txt']},acceptance_criteria=['one'])
        flow=WorkflowService(db)
        step=flow.step_save(run['id'],'one','author','verifier')
        step=flow.step_advance(step['id'],'dispatch',step['revision'])
        inbox=InboxStore(db,board)
        message=inbox.send(run['id'],'root','author','frozen','task','one','obsolete v1 body',step_id=step['id'])['message']
        assert message['step_packet_version']==1
        assert message['step_attempt']==step['attempt']
        db.save_task_packet(run['id'],title='two',goal='two',file_ownership={'author':['source.txt']},acceptance_criteria=['one'])
        current=flow.get_step(step['id'])
        flow.step_advance(current['id'],'dispatch',current['revision'])
        projected=NativeActionStore(db).project(run['id'])
        assert projected['next_actions']==[]
        assert projected['needs_clarification']
    finally: db.close()


def test_lease_is_checked_inside_cas_transaction(setup,monkeypatch):
    import time
    db,board,run,message,store=setup
    row=store.update(action='claim',**claim_args(setup))
    with db.transaction() as conn: conn.execute('UPDATE native_actions SET lease_expires_at=? WHERE action_id=?',(time.time()+0.05,row['action_id']))
    original=store.expire
    def delayed_expire(): original(); time.sleep(0.1)
    monkeypatch.setattr(store,'expire',delayed_expire)
    with pytest.raises(NativeActionConflictError,match='expired'):
        store.update(action='begin',action_id=row['action_id'],expected_revision=row['revision'],claim_token=row['claim_token'])
    assert store.get(row['action_id'])['status']=='needs_reconciliation'

@pytest.mark.parametrize('alias',['01','+1','1.0','1e0'])
def test_human_seq_alias_does_not_create_second_action(setup,alias):
    db,board,run,message,store=setup
    pointer=board.board_post(run['id'],'human',body_md='single source',mentions=['author'],msg_type='human')
    item=next(r for r in store.project(run['id'])['next_actions'] if r['source_type']=='human')
    args={k:item[k] for k in ('run_id','source_type','source_id','recipient','action_type','source_digest')}
    store.update(action='claim',**args)
    with pytest.raises(ValueError,match='canonical'):
        store.update(action='claim',**(args|{'source_id':alias.replace('1',str(pointer['seq']))}))


def test_coordinator_cannot_post_human_msg_type_and_legacy_rows_never_self_lock(setup):
    db, board, run, message, store = setup
    with pytest.raises(ValueError, match="msg_type='info'"):
        board.board_post(run['id'], 'coordinator', body_md='coordinator note', msg_type='human')
    with pytest.raises(ValueError, match="msg_type='info'"):
        board.board_post(
            run['id'], 'root', sender_role='coordinator', body_md='coordinator role note', msg_type='human'
        )
    # Coordinator notes using msg_type='info' succeed normally and never block clarification.
    info_ptr = board.board_post(run['id'], 'coordinator', body_md='coordinator note', msg_type='info')
    assert info_ptr['seq'] >= 1

    # Simulate a legacy DB row created before the board_post guard: must NOT enter needs_clarification
    # or next_actions, and cannot be claimed as a human source.
    legacy = db.insert_board_message(
        run['id'],
        sender='coordinator',
        sender_role='coordinator',
        channel='main',
        mentions=[],
        msg_type='human',
        summary='legacy note',
        body_md='legacy coordinator note without mention',
    )
    legacy_with_mention = db.insert_board_message(
        run['id'],
        sender='coordinator',
        sender_role='coordinator',
        channel='main',
        mentions=['author'],
        msg_type='human',
        summary='legacy note with mention',
        body_md='@author legacy coordinator note',
    )
    projection = store.project(run['id'])
    assert projection['needs_clarification'] == []
    assert projection['needs_clarification_count'] == 0
    assert all(a['source_type'] != 'human' for a in projection['next_actions'])
    with pytest.raises(Exception, match='Human source not found'):
        store.update(
            action='dismiss_clarification',
            run_id=run['id'],
            source_id=str(legacy['seq']),
            reason='should not match coordinator row',
        )
    with pytest.raises(Exception, match='Human source not found'):
        store.update(
            action='claim',
            run_id=run['id'],
            source_type='human',
            source_id=str(legacy_with_mention['seq']),
            recipient='author',
            action_type='send_message',
            source_digest='0' * 64,
        )


def test_dismiss_clarification_resolves_ambiguous_and_unroutable_human_messages(setup):
    from orchestrator.watchdog import classify_run

    db, board, run, message, store = setup
    ambiguous = board.board_post(run['id'], 'human', body_md='General guidance for coordinator', msg_type='human')
    to_coord = board.board_post(
        run['id'], 'human', body_md='@coordinator please prioritize P0', mentions=['coordinator'], msg_type='human'
    )
    multi = board.board_post(
        run['id'], 'human', body_md='@author @verifier align', mentions=['author', 'verifier'], msg_type='human'
    )

    before = store.project(run['id'])
    assert before['needs_clarification_count'] == 3
    assert {item['source_id'] for item in before['needs_clarification']} == {
        str(ambiguous['seq']),
        str(to_coord['seq']),
        str(multi['seq']),
    }

    # Dismiss via explicit reason
    dismissed_1 = store.update(
        action='dismiss_clarification',
        run_id=run['id'],
        source_type='human',
        source_id=str(ambiguous['seq']),
        reason='Handled directly by coordinator in task packet update',
    )
    assert dismissed_1['status'] == 'cancelled'
    assert dismissed_1['outcome'] == 'dismissed'
    assert dismissed_1['action_type'] == 'dismiss_clarification'
    assert dismissed_1['result'] == 'Handled directly by coordinator in task packet update'
    assert dismissed_1['history'][-1]['operation'] == 'dismiss_clarification'
    assert dismissed_1['history'][-1]['outcome'] == 'dismissed'
    assert dismissed_1['history'][-1]['reason'] == 'Handled directly by coordinator in task packet update'

    # Dismiss via result fallback alias & omitted source_type
    dismissed_2 = store.update(
        action='dismiss_clarification',
        run_id=run['id'],
        source_id=str(to_coord['seq']),
        result='Coordinator acknowledged guidance directly',
    )
    assert dismissed_2['status'] == 'cancelled'
    assert dismissed_2['outcome'] == 'dismissed'
    assert dismissed_2['result'] == 'Coordinator acknowledged guidance directly'

    # Dismiss multi-mention message via direct method
    dismissed_3 = store.dismiss_clarification(
        run_id=run['id'],
        source_id=str(multi['seq']),
        reason='Split into individual step dispatches',
    )
    assert dismissed_3['status'] == 'cancelled'
    assert dismissed_3['outcome'] == 'dismissed'

    after = store.project(run['id'])
    assert after['needs_clarification'] == []
    assert after['needs_clarification_count'] == 0
    assert after['counts']['cancelled'] == 3

    # Watchdog no longer sees clarify_source blockers
    classification = classify_run(db, run['id'])
    assert all(b['kind'] != 'clarify_source' for b in classification['blockers'])

    # Re-dismissing an already dismissed message conflicts
    with pytest.raises(NativeActionConflictError, match='already has a settled'):
        store.update(
            action='dismiss_clarification',
            run_id=run['id'],
            source_id=str(ambiguous['seq']),
            reason='duplicate dismissal',
        )


def test_dismiss_clarification_validation_and_actionable_guard(setup):
    db, board, run, message, store = setup
    ambiguous = board.board_post(run['id'], 'human', body_md='clarify me', msg_type='human')
    valid_target = board.board_post(
        run['id'], 'human', body_md='@author check edge case', mentions=['author'], msg_type='human'
    )

    # Validation errors
    with pytest.raises(ValueError, match='reason'):
        store.update(action='dismiss_clarification', run_id=run['id'], source_id=str(ambiguous['seq']), reason='   ')
    with pytest.raises(ValueError, match="source_type='human'"):
        store.update(
            action='dismiss_clarification',
            run_id=run['id'],
            source_type='inbox',
            source_id=str(ambiguous['seq']),
            reason='wrong type',
        )
    with pytest.raises(ValueError, match='canonical'):
        store.update(action='dismiss_clarification', run_id=run['id'], source_id='01', reason='bad seq')
    with pytest.raises(ValueError, match='conflicting'):
        store.update(
            action='dismiss_clarification',
            run_id=run['id'],
            source_id=str(ambiguous['seq']),
            reason='one',
            result='two',
        )

    # Valid bound single-worker human message is in next_actions, not needs_clarification -> cannot dismiss
    with pytest.raises(NativeActionConflictError, match='does not need clarification'):
        store.update(
            action='dismiss_clarification',
            run_id=run['id'],
            source_id=str(valid_target['seq']),
            reason='trying to skip valid delivery',
        )

    # If that worker later stops, the unhandled human message enters needs_clarification and CAN be dismissed
    board.worker_status_update(run['id'], 'author', 'stopped')
    proj = store.project(run['id'])
    assert any(item['source_id'] == str(valid_target['seq']) for item in proj['needs_clarification'])
    dismissed = store.update(
        action='dismiss_clarification',
        run_id=run['id'],
        source_id=str(valid_target['seq']),
        reason='Worker already stopped; coordinator absorbed instruction',
    )
    assert dismissed['status'] == 'cancelled'
    assert dismissed['outcome'] == 'dismissed'
    assert not any(item['source_id'] == str(valid_target['seq']) for item in store.project(run['id'])['needs_clarification'])
