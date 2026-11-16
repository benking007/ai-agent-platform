"""Real SQLite retention authority, durable proof, replay and bounded GC."""
from datetime import timedelta
import json
import copy

import pytest
from app.db import get_conn,transaction_scope
from app.time_semantics import utc_now,format_utc_storage
from invstbot_api.retention import RetentionPolicy,RetentionStore,retention_schema,session_retirement,RETIRED_BODY
from invstbot_api.agent_gateway.contract import digest,GatewayError,decode
from invstbot_api.agent_gateway.microapp_tools import microapp_schema
from invstbot_api.harness.children import child_schema
from invstbot_api.harness.child_runtime_store import child_runtime_schema
from invstbot_api.harness.store import EngineStore,engine_schema
from test_harness_engine import engine
from test_harness_children import children
from test_gateway_app import gateway


@pytest.fixture
def retired(engine):
    e=engine;store=e['gateway'];body=e['prepared']['body'];eid=body['execution_id'];rid=e['rid']
    with get_conn() as conn:conn.executescript(microapp_schema()+child_schema()+child_runtime_schema()+retention_schema())
    blob=store.publish_blob(e['uid'],e['bid'],rid,'model_payload',b'private model context '*100,key='payload-once')
    evidence=store.publish_blob(e['uid'],e['bid'],rid,'tool_result',b'private tool source '*100,key='source-once')
    artifact=store.publish_blob(e['uid'],e['bid'],rid,'artifact',b'retained product attachment')
    for item in (blob,evidence,artifact):store.grant_ref(eid,item['object_id'],'blob')
    claims={k:body[k] for k in ('user_id','bot_id','run_id','execution_id','session_id','execution_owner','fencing_token','goal_revision','plan_version','capabilities_ref','policy_ref','limits_ref')}
    call={'action_id':'old_tool','tool_call_id':'old_tool','model_step_id':'old_step','tool':'qa_echo','schema_version':'1','task_binding':{'task_id':'respond','task_revision':1,'task_state_version':1},
          'arguments':{'private':'generated html'*100},'budget_phase':'research','stage':'main'}
    permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(call),'call':call},'old_tool')
    row,_=store.accept_call(claims,'tool',{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'gateway')
    receipt={'action_id':'old_tool','tool_call_id':'old_tool','status':'succeeded','executed':True,'receipt_ref':evidence['object_id'],'result':{'data':'private source'*100},'approval_id':None,'error_code':None}
    store.update_call(row['call_key'],'succeeded',receipt,{'facts':['private fact'*100]})
    with get_conn() as conn:
        stamp=format_utc_storage(utc_now())
        conn.execute("UPDATE mybot_run SET status='succeeded',finished_at=? WHERE id=?",(stamp,rid))
        conn.execute("UPDATE mybot_turn_state SET phase='completed',updated_at=? WHERE run_id=?",(stamp,rid))
        conn.execute("UPDATE invstbot_harness_binding SET status='closed',event_seq=3,updated_at=? WHERE execution_id=?",(stamp,eid))
        conn.execute('UPDATE invstbot_engine_session SET writer_execution_id=NULL WHERE session_id=?',(body['session_id'],))
        conn.execute("UPDATE invstbot_engine_delivery SET status='acked'")
        event={'plan_version':body['plan_version']}
        conn.execute('INSERT INTO invstbot_engine_event VALUES(?,?,?,?,?,?,?)',(eid,3,rid,digest(event),json.dumps(event),0,stamp))
        e['store'].enqueue_ack(conn,dict(conn.execute('SELECT * FROM invstbot_harness_binding WHERE execution_id=?',(eid,)).fetchone()),3)
        conn.execute("UPDATE invstbot_engine_delivery SET status='acked'")
        conn.execute('INSERT INTO invstbot_micro_workspace VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,e['uid'],e['bid'],'a'*32,'b'*32,1,1,json.dumps({'index.html':'private source'}),'{}','{}','{}',None,stamp))
        conn.execute('INSERT INTO invstbot_micro_action VALUES(?,?,?,?,?,?)',(rid,'old_action','a'*64,json.dumps({'private':'source'}),1,stamp))
    gc=RetentionStore(RetentionPolicy(enabled=True),clock=lambda:utc_now()+timedelta(days=60))
    return dict(e,claims=claims,blob=blob,evidence=evidence,artifact=artifact,call=row,receipt=receipt,gc=gc)


def accept_retirement(e,owner='gc'):
    rows=e['gc'].claim_retirements(owner,eligible_instances={e['endpoint'].instance_id})
    assert len(rows)==1
    row=rows[0]
    ack={'execution_id':row['anchor']['execution_id'],'control_id':row['control_id'],'accepted':True}
    assert e['gc'].finish_retirement(row['session_id'],owner,row['control_id'],ack)
    return row,ack


def test_default_disabled_does_not_touch_unmigrated_database():
    assert RetentionStore().sweep()['examined_roots']==0
    assert RetentionStore().claim_retirements('gc',eligible_instances={'native'})==[]
    with pytest.raises(ValueError):RetentionPolicy.from_environment({'INVSTBOT_RETENTION_ENABLED':'true'})


def test_null_checkpoint_still_requires_native_retirement_and_preserves_snapshots_artifacts(retired):
    e=retired
    assert e['gc'].sweep()['objects']==0
    assert e['gc'].claim_retirements('unsupported',eligible_instances=set())==[]
    row,ack=accept_retirement(e)
    assert row['retirement']['expected_checkpoint'] is None
    assert e['gc'].finish_retirement(row['session_id'],'gc',row['control_id'],ack)
    before=e['gateway'].read_owned_blob(e['uid'],e['bid'],e['rid'],row['anchor']['execution_id'],e['artifact'])
    result=e['gc'].sweep()
    assert result['objects']==2 and result['calls']==1 and result['workspaces']==1 and result['actions']==1
    assert e['gateway'].read_owned_blob(e['uid'],e['bid'],e['rid'],row['anchor']['execution_id'],e['artifact'])==before
    assert e['gateway'].control_read_snapshot(e['uid'],e['bid'],e['rid'],row['anchor']['execution_id'],e['prepared']['body']['model_binding_ref'])
    with pytest.raises(GatewayError,match='OBJECT_RETIRED'):
        e['gateway'].read_owned_blob(e['uid'],e['bid'],e['rid'],row['anchor']['execution_id'],e['blob'])
    with pytest.raises(GatewayError,match='OBJECT_RETIRED'):e['gateway'].grant_ref(row['anchor']['execution_id'],e['blob']['object_id'],'blob')
    with pytest.raises(GatewayError,match='OBJECT_RETIRED'):e['gateway'].publish_blob(e['uid'],e['bid'],e['rid'],'model_payload',b'private model context '*100,key='payload-once')
    with pytest.raises(GatewayError,match='OBJECT_RETIRED'):e['gateway'].stream_events(e['call']['call_key'],0)
    receipt=e['gateway'].read_tool_receipt_by_ref(e['uid'],e['bid'],e['rid'],e['evidence']['object_id'])
    assert receipt['status']=='succeeded' and receipt['executed'] is True and receipt['result']['retired'] is True
    assert e['gc'].sweep()['bytes']==0
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM invstbot_retention_tombstone').fetchone()[0]==5
        assert conn.execute('SELECT answer FROM mybot_run WHERE id=?',(e['rid'],)).fetchone()
        assert conn.execute('SELECT request_hash FROM invstbot_gateway_call').fetchone()[0]==e['call']['request_hash']


@pytest.mark.parametrize('barrier',['active','waiting_user','ack_pending','ack_dead','closed_unacked','native_running','tool_running','tool_uncertain','too_recent'])
def test_never_gc_a_live_resumable_uncertain_or_unacked_root(retired,barrier):
    e=retired;eid=e['claims']['execution_id']
    with get_conn() as conn:
        if barrier=='active':conn.execute("UPDATE mybot_turn_state SET phase='running'")
        elif barrier=='waiting_user':conn.execute("UPDATE mybot_turn_state SET phase='waiting_user'")
        elif barrier in {'ack_pending','ack_dead'}:conn.execute("UPDATE invstbot_engine_delivery SET status=? WHERE kind='ack'",('pending' if barrier=='ack_pending' else 'dead',))
        elif barrier=='closed_unacked':conn.execute("DELETE FROM invstbot_engine_delivery WHERE kind='ack'")
        elif barrier=='native_running':conn.execute("UPDATE invstbot_harness_binding SET status='running'")
        elif barrier.startswith('tool_'):conn.execute('UPDATE invstbot_gateway_call SET status=?',(barrier.removeprefix('tool_'),))
        else:e['gc']=RetentionStore(RetentionPolicy(enabled=True))
    assert e['gc'].claim_retirements('gc',eligible_instances={e['endpoint'].instance_id})==[]
    assert e['gc'].sweep()['bytes']==0


def test_unknown_sending_reserved_models_and_durable_funds_are_never_released(retired):
    e=retired
    with get_conn() as conn:
        conn.execute("INSERT INTO invstbot_model_root_hold VALUES(?,?,?,?,?,?,?,?,?)",(e['rid'],e['uid'],e['bid'],'synthetic','{}',9,9,'held',format_utc_storage()))
    assert e['gc'].claim_retirements('gc',eligible_instances={e['endpoint'].instance_id})==[]
    assert e['gc'].sweep()['bytes']==0
    with get_conn() as conn:assert conn.execute('SELECT held_points FROM invstbot_model_root_hold').fetchone()[0]==9


def test_retiring_generation_is_never_reused_even_before_ack_or_after_worker_crash(retired):
    e=retired;rows=e['gc'].claim_retirements('first',eligible_instances={e['endpoint'].instance_id});assert len(rows)==1
    original=e['prepared']['body']['session_id'];root=e['prepared']['body']
    with transaction_scope() as conn:
        newer=e['store'].session(conn,user_id=e['uid'],bot_id=e['bid'],generation_key=conn.execute('SELECT generation_key FROM invstbot_engine_session WHERE session_id=?',(original,)).fetchone()[0],
            runtime_pin=e['settings'].runtime_pin(e['endpoint']),instance_id=e['endpoint'].instance_id,new_user_run_id=e['rid']+1)
        assert newer['session_id']!=original
    assert e['gc'].sweep()['objects']==0
    assert not e['gc'].finish_retirement(rows[0]['session_id'],'different_worker',rows[0]['control_id'],{'execution_id':root['execution_id'],'control_id':rows[0]['control_id'],'accepted':True})
    e['gc'].finish_retirement(rows[0]['session_id'],'first',rows[0]['control_id'],None)
    e['gc'].clock=lambda:utc_now()+timedelta(days=61)
    replay=e['gc'].claim_retirements('second',eligible_instances={e['endpoint'].instance_id})
    assert replay[0]['control_id']==rows[0]['control_id']


def test_cross_run_explicit_active_grant_protects_source_and_receipt_without_changing_contract(retired):
    e=retired;accept_retirement(e);eid=e['claims']['execution_id']
    with get_conn() as conn:
        old=dict(conn.execute('SELECT * FROM invstbot_harness_binding WHERE execution_id=?',(eid,)).fetchone())
        old.update(execution_id='historical-reader',session_id='live-history-session',run_id=e['rid']+10)
        conn.execute('INSERT INTO invstbot_harness_binding('+','.join(old)+') VALUES('+','.join('?' for _ in old)+')',tuple(old.values()))
    # Historical raw grants remain legal; the new session has no retirement
    # proof, so neither the source nor its durable receipt is compacted.
    e['gateway'].grant_ref('historical-reader',e['evidence']['object_id'],'blob')
    result=e['gc'].sweep()
    assert result['objects']==1 and result['calls']==0
    assert e['gateway'].read_owned_blob(e['uid'],e['bid'],e['rid'],eid,e['evidence']).startswith(b'private tool source')
    assert e['gateway'].read_tool_receipt_by_ref(e['uid'],e['bid'],e['rid'],e['evidence']['object_id'])['result']==e['receipt']['result']


def test_deleted_bot_is_not_implicitly_native_closed_and_safe(retired):
    e=retired
    with get_conn() as conn:
        conn.execute('DELETE FROM mybot_turn_state WHERE run_id=?',(e['rid'],))
        conn.execute('DELETE FROM mybot_run WHERE id=?',(e['rid'],))
        conn.execute('DELETE FROM mybot WHERE id=?',(e['bid'],))
        conn.execute("UPDATE invstbot_engine_delivery SET status='pending' WHERE kind='ack'")
    assert e['gc'].claim_retirements('gc',eligible_instances={e['endpoint'].instance_id})==[]
    assert e['gc'].sweep()['bytes']==0
    with get_conn() as conn:conn.execute("UPDATE invstbot_engine_delivery SET status='acked'")
    accept_retirement(e)
    assert e['gc'].sweep()['objects']==2


def test_batch_limits_make_progress_without_erasing_payload_audit(retired):
    e=retired;accept_retirement(e)
    e['gc'].policy=RetentionPolicy(enabled=True,batch_objects=1,batch_calls=1,batch_actions=1)
    first=e['gc'].sweep();second=e['gc'].sweep()
    assert first['objects']==second['objects']==1
    assert first['bytes']<=e['gc'].policy.batch_bytes and second['bytes']<=e['gc'].policy.batch_bytes
    assert e['gc'].sweep()['bytes']==0


def test_retirement_freezes_latest_plan_and_entire_retry_body(retired):
    e=retired
    with get_conn() as conn:conn.execute('UPDATE mybot_turn_state SET active_plan_version=5 WHERE run_id=?',(e['rid'],))
    first=e['gc'].claim_retirements('one',eligible_instances={e['endpoint'].instance_id})[0]
    assert first['control']['committed_plan_version']==5
    assert first['control']['previous_fencing_token']==e['claims']['fencing_token']
    e['gc'].finish_retirement(first['session_id'],'one',first['control_id'])
    e['gc'].clock=lambda:utc_now()+timedelta(days=62)
    second=e['gc'].claim_retirements('two',eligible_instances={e['endpoint'].instance_id})[0]
    assert second['control']==first['control']
    with pytest.raises(ValueError):e['gc'].finish_retirement(first['session_id'],'two',first['control_id'],{'execution_id':e['claims']['execution_id'],'control_id':'wrong','accepted':True})


@pytest.mark.parametrize('status',['reserved','sending','unknown'])
def test_actual_attempt_unknown_holds_survive_and_late_usage_remains_settleable(retired,status):
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
    from app.mybot_turn_budget import TurnBudgetLimits
    e=retired;body=e['prepared']['body'];store=e['gateway']
    with get_conn() as conn:
        conn.execute("UPDATE mybot_turn_state SET phase='running'")
        conn.execute("UPDATE mybot_run SET status='running'")
        conn.execute("UPDATE invstbot_harness_binding SET status='running'")
        conn.execute('INSERT OR IGNORE INTO user_point_account(user_id,balance,reserved,total_granted) VALUES(?,10000000,0,0)',(e['uid'],))
        conn.execute('UPDATE user_point_account SET balance=10000000 WHERE user_id=?',(e['uid'],))
    model=store.get_snapshot(e['claims'],body['model_binding_ref'])['body'];limits=store.root_limits(e['claims'])
    ledger=ModelAttemptLedger()
    ticket=ledger.reserve(e['ctrl'],http_attempt_id='uncertain_attempt',model_step_id='real_step',model_call_id='real_call',execution_id=e['claims']['execution_id'],request_sha256='a'*64,
        model_key=model['model'],input_tokens=100,max_output_tokens=100,final_input_tokens=100,limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__}),frozen_pricing=store.model_pricing(e['claims'],body['model_binding_ref']))
    if status!='reserved':assert ledger.begin_send(e['ctrl'],'uncertain_attempt')
    if status=='unknown':ledger.mark_unknown('uncertain_attempt')
    with get_conn() as conn:
        conn.execute("UPDATE mybot_turn_state SET phase='completed'")
        conn.execute("UPDATE mybot_run SET status='succeeded'")
        conn.execute("UPDATE invstbot_harness_binding SET status='closed'")
    ledger.release_final_hold(e['uid'],e['bid'],e['rid'])
    with get_conn() as conn:before=tuple(conn.execute('SELECT balance,reserved FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone())
    assert e['gc'].claim_retirements('gc',eligible_instances={e['endpoint'].instance_id})==[]
    assert e['gc'].sweep()['bytes']==0
    with get_conn() as conn:assert tuple(conn.execute('SELECT balance,reserved FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone())==before
    if status=='unknown':
        ledger.settle('uncertain_attempt',input_tokens=80,output_tokens=20,cached_input_tokens=0,receipt_sha256='b'*64,provider_request_id='late_known')
        accept_retirement(e)
        assert e['gc'].sweep()['objects']==2
        with get_conn() as conn:
            assert conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()[0]=='settled'
            assert conn.execute('SELECT COUNT(*) FROM invstbot_model_settlement').fetchone()[0]==1
        # Provider corrections are still audited after raw-body retirement;
        # neither the immutable attempt nor the price/usage ledger is deleted.
        ledger.settle('uncertain_attempt',input_tokens=70,output_tokens=15,cached_input_tokens=0,receipt_sha256='c'*64,provider_request_id='late_known',receipt_revision=2)
        with get_conn() as conn:
            assert conn.execute('SELECT settlement_revision FROM invstbot_model_attempt').fetchone()[0]==2
            assert conn.execute('SELECT COUNT(*) FROM invstbot_model_settlement').fetchone()[0]==2
            assert conn.execute('SELECT phase FROM mybot_turn_state WHERE run_id=?',(e['rid'],)).fetchone()[0]=='completed'


def test_cross_second_prepare_is_claimed_immediately_with_stable_commit_time(retired):
    e=retired;counter=0;base=utc_now()+timedelta(days=60)
    def advancing():
        nonlocal counter
        counter+=1
        return base+timedelta(seconds=counter)
    e['gc'].clock=advancing
    row=e['gc'].claim_retirements('gc',eligible_instances={e['endpoint'].instance_id})
    assert len(row)==1 and row[0]['control']['committed_at']==row[0]['committed_at']


def test_byte_budget_is_checked_before_fetching_wide_call_workspace_and_action_bodies(retired,monkeypatch):
    from contextlib import contextmanager
    import invstbot_api.retention as module
    e=retired;accept_retirement(e);large='private body '*200000
    e['gc'].policy=RetentionPolicy(enabled=True,batch_bytes=1024*1024)
    with get_conn() as conn:
        conn.execute('UPDATE invstbot_gateway_call SET context_json=?',(json.dumps({'large':large}),))
        conn.execute('UPDATE invstbot_micro_workspace SET files_json=?',(json.dumps({'index.html':large}),))
        conn.execute('UPDATE invstbot_micro_action SET result_json=?',(json.dumps({'large':large}),))
    queries=[];original=module.transaction_scope
    class Recording:
        def __init__(self,conn):self.conn=conn
        def __getattr__(self,name):return getattr(self.conn,name)
        def execute(self,sql,args=()):queries.append(sql);return self.conn.execute(sql,args)
    @contextmanager
    def recording():
        with original() as conn:yield Recording(conn)
    monkeypatch.setattr(module,'transaction_scope',recording)
    result=e['gc'].sweep()
    assert result['bytes']<=1024*1024 and result['calls']==result['actions']==result['workspaces']==0
    assert not any(sql.startswith('SELECT * FROM invstbot_gateway_call') for sql in queries)
    assert not any(sql.startswith('SELECT files_json,state_json') for sql in queries)
    assert not any(sql.startswith('SELECT action_id,result_json') for sql in queries)


def test_many_retired_generations_use_compressed_route_without_resuming_old_native_state(retired):
    e=retired;sid=e['claims']['session_id'];seen={sid};stamp=format_utc_storage()
    with transaction_scope() as conn:
        origin=conn.execute('SELECT generation_key FROM invstbot_engine_session WHERE session_id=?',(sid,)).fetchone()[0]
        anchor=dict(conn.execute('SELECT * FROM invstbot_harness_binding WHERE execution_id=?',(e['claims']['execution_id'],)).fetchone())
        for number in range(40):
            session=dict(conn.execute('SELECT * FROM invstbot_engine_session WHERE session_id=?',(sid,)).fetchone())
            conn.execute("INSERT INTO invstbot_retention_session(session_id,user_id,bot_id,generation_key,session_revision,anchor_json,control_id,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'retiring',?,?,?)",
                (sid,e['uid'],e['bid'],session['generation_key'],0,json.dumps(anchor),'retire_cycle_'+str(number),stamp,stamp,stamp))
            next_session=e['store'].session(conn,user_id=e['uid'],bot_id=e['bid'],generation_key=origin,runtime_pin=e['settings'].runtime_pin(e['endpoint']),instance_id=e['endpoint'].instance_id,new_user_run_id=e['rid']+number+1)
            sid=next_session['session_id'];assert sid not in seen;seen.add(sid)
            assert conn.execute('SELECT successor_generation_key FROM invstbot_engine_session WHERE generation_key=?',(origin,)).fetchone()[0]==next_session['generation_key']
        # Both the fixed original routing key and the current key reach the
        # exact same fresh session; no linear history replay or silent fallback.
        assert e['store'].session(conn,user_id=e['uid'],bot_id=e['bid'],generation_key=origin,runtime_pin=e['settings'].runtime_pin(e['endpoint']),instance_id=e['endpoint'].instance_id,new_user_run_id=e['rid']+100)['session_id']==sid


def test_terminal_before_first_model_can_release_nothing_without_creating_an_account(retired):
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger,LedgerConflict
    e=retired
    with get_conn() as conn:conn.execute('DELETE FROM user_point_account WHERE user_id=?',(e['uid'],))
    assert ModelAttemptLedger().release_final_hold(e['uid'],e['bid'],e['rid'])==0
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone()[0]==0
        conn.execute('INSERT INTO invstbot_model_root_hold VALUES(?,?,?,?,?,?,?,?,?)',(e['rid'],e['uid'],e['bid'],'synthetic','{}',0,0,'released',format_utc_storage()))
    with pytest.raises(LedgerConflict,match='points account'):ModelAttemptLedger().release_final_hold(e['uid'],e['bid'],e['rid'])


def test_protected_first_object_does_not_starve_later_collectable_objects(retired):
    e=retired;accept_retirement(e);store=e['gateway'];eid=e['claims']['execution_id']
    first=store.publish_blob(e['uid'],e['bid'],e['rid'],'tool_result',b'must retain',ref='0_protected')
    second=store.publish_blob(e['uid'],e['bid'],e['rid'],'tool_result',b'may collect',ref='1_collectable')
    for obj in (first,second):store.grant_ref(eid,obj['object_id'],'blob')
    with get_conn() as conn:
        row=dict(conn.execute('SELECT * FROM invstbot_harness_binding WHERE execution_id=?',(eid,)).fetchone())
        row.update(execution_id='active-historical-reader',run_id=e['rid']+10,session_id='another-unretired-session')
        conn.execute('INSERT INTO invstbot_harness_binding('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
    store.grant_ref('active-historical-reader',first['object_id'],'blob')
    e['gc'].policy=RetentionPolicy(enabled=True,batch_objects=1)
    assert e['gc'].sweep()['objects']==0
    assert e['gc'].sweep()['objects']==1
    assert store.read_owned_blob(e['uid'],e['bid'],e['rid'],eid,first)==b'must retain'
    with pytest.raises(GatewayError,match='OBJECT_RETIRED'):store.read_owned_blob(e['uid'],e['bid'],e['rid'],eid,second)


def test_cancelled_child_closed_and_acked_still_requires_parent_retirement_proof(children):
    c=children;child=c['manager'].cancel(c['row']['execution_id']);eid=child['execution_id'];stamp=format_utc_storage()
    with get_conn() as conn:
        conn.executescript(engine_schema()+child_runtime_schema()+retention_schema())
        conn.execute("INSERT INTO invstbot_child_runtime(execution_id,user_id,bot_id,run_id,descriptor_json,descriptor_sha256,event_seq,answer_text,native_status,created_at,updated_at) VALUES(?,1,10,100,'{}',?,2,'','closed',?,?)",(eid,'a'*64,stamp,stamp))
        conn.execute("INSERT INTO invstbot_child_delivery(message_id,execution_id,user_id,bot_id,run_id,kind,payload_json,payload_sha256,status,next_attempt_at,created_at,updated_at) VALUES('closed-child-ack',?,1,10,100,'ack',?,?,'acked',?,?,?)",(eid,json.dumps({'execution_id':eid,'acked_seq':2}),'a'*64,stamp,stamp,stamp))
        gc=RetentionStore(RetentionPolicy(enabled=True))
        assert not gc._session_safe(conn,eid)
        proof={'execution_id':c['execution_id'],'control_id':'parent_retire','accepted':True}
        conn.execute("INSERT INTO invstbot_retention_session(session_id,user_id,bot_id,generation_key,session_revision,anchor_json,control_id,status,next_attempt_at,accepted_json,created_at,updated_at) VALUES('session_1',1,10,?,0,?,'parent_retire','retired',?,?,?,?)",('a'*64,json.dumps({'execution_id':c['execution_id']}),stamp,json.dumps(proof),stamp,stamp))
        assert gc._session_safe(conn,eid)
        conn.execute("UPDATE invstbot_harness_child SET status='unknown' WHERE execution_id=?",(eid,))
        assert not gc._session_safe(conn,eid)
