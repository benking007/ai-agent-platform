"""Depth-one execution authority and budgets use actual SQLite transactions."""
import copy
import json
import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_gateway_app import gateway,fixture_body
from app.db import get_conn,transaction_scope
from app.mybot_turn_budget import TurnBudgetLimits,TurnBudgetExceeded
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import TurnConflict
from invstbot_api.harness.children import ChildStore,child_schema
from invstbot_api.harness.authority import resolve_execution
from invstbot_api.harness.store import EngineConflict
from invstbot_api.agent_gateway.contract import controller,digest,GatewayError,plan_snapshot_body,scoped_action_id
from invstbot_api.agent_gateway.ledger import ModelAttemptLedger,LedgerConflict
from invstbot_api.agent_gateway.model_proxy import ModelProxy
from invstbot_api.agent_gateway.service import GatewayService
from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter


@pytest.fixture
def children(gateway,monkeypatch):
    with get_conn() as conn:conn.executescript(child_schema())
    ctrl=gateway['ctrl'];store=gateway['store']
    definition={'schema_version':1,'goal':'Find reliable facts','must_answer':['user_request'],'input_ids':['initial'],'tasks':[
        {'task_id':'facts','task_revision':1,'title':'Gather facts','kind':'evidence','question_ids':['user_request'],'depends_on':[],'required':True,'acceptance':['Has evidence']},
        {'task_id':'respond','task_revision':1,'title':'Answer','kind':'report','question_ids':['user_request'],'depends_on':[],'required':True,'acceptance':['Answer based on verified facts']}]}
    ctrl.revise_plan(definition,expected_plan_version=1,goal_revision=1,reason='research')
    binding=ctrl.start_task('facts',expected_plan_version=2)
    gateway['claims']['plan_version']=2
    root_limits=fixture_body('limits')
    ModelAttemptLedger().observe_final_projection(ctrl,execution_id=gateway['execution_id'],model_key='synthetic',final_input_tokens=100,
        limits=TurnBudgetLimits(**{k:v for k,v in root_limits.items() if k in TurnBudgetLimits.__dataclass_fields__}))
    caps=store.get_snapshot(gateway['claims'],'caps_1')['body'];caps['profile']='subagent_slice'
    monkeypatch.setattr(PlatformToolAdapter,'describe',lambda self,name:copy.deepcopy(next(t for t in caps['tools'] if t['name']==name)))
    local={**root_limits,'input_tokens':1000,'output_tokens':500,'model_steps':3,'api_attempts':4,'tool_calls':2,'parallel_reads':2,
           'active_seconds':300,'final_seconds':30,'expires_seconds':600,'final_input_tokens':100,'final_output_tokens':50,
           'max_children':0,'max_parallel_children':0,'max_child_depth':0}
    plan=plan_snapshot_body(ctrl.snapshot());plan['definition']['tasks']=plan['definition']['tasks'][:1];plan['tasks']=[t for t in plan['tasks'] if t['task_id']=='facts']
    inputs=fixture_body('input');inputs.update(text='Gather objective facts',origin='child')
    refs={}
    for kind,body in [('input',inputs),('plan',plan),('capabilities',caps),('limits',local)]:
        refs[kind+'_ref']=store.publish_snapshot(1,10,100,kind,body)['ref']
    refs.update(policy_ref='policy_1',model_binding_ref='model_1')
    manager=ChildStore()
    def admit(name='child_a',**overrides):
        values=dict(parent_execution_id=gateway['execution_id'],child_id=name,command_id=name,task_binding=binding,request_hash=digest({'task_binding':{k:binding[k] for k in ('task_id','task_revision','task_state_version')},'objective':name,'capability_names':['echo']}),**refs)
        values.update(overrides)
        return manager.admit(ctrl,**values)
    row=admit();row=manager.claim_for_control(row['execution_id'],'monitor_a')
    return {**gateway,'manager':manager,'row':row,'child_claims':row['identity'],'admit':admit,'binding':binding,'refs':refs,'limits':local}


def request(child,name='attempt_a',**extra):
    values=dict(http_attempt_id=name,model_step_id='step_a',model_call_id='call_a',execution_id=child['row']['execution_id'],request_sha256=digest(name),model_key='synthetic',input_tokens=100,max_output_tokens=50,final_input_tokens=100,budget_phase='research',stage='child')
    values.update(extra)
    return ModelAttemptLedger().reserve(controller(child['child_claims']),**values)


def test_authority_frozen_identity_parent_controller_and_private_grants(children):
    c=children;claims=c['child_claims'];ctrl=controller(claims)
    assert ctrl.owner==c['ctrl'].owner and ctrl.fencing_token==c['ctrl'].fencing_token
    assert claims['execution_owner']!=ctrl.owner and claims['fencing_token']==1
    with get_conn() as conn:
        grant=resolve_execution(conn,claims['execution_id'])
        assert grant.active and grant.identity==claims
    assert c['store'].get_snapshot(claims,c['refs']['input_ref'])['body']['origin']=='child'
    obj=c['store'].publish_blob(1,10,100,'artifact',b'parent private')
    c['store'].grant_ref(c['execution_id'],obj['object_id'],'blob')
    with pytest.raises(GatewayError):c['store'].get_blob(claims,obj)
    c['store'].grant_ref(claims['execution_id'],obj['object_id'],'blob')
    assert c['store'].read_owned_blob(1,10,100,claims['execution_id'],obj)==b'parent private'
    with pytest.raises(GatewayError):controller({**claims,'parent_fencing_token':claims['parent_fencing_token']+1})


@pytest.mark.parametrize('sql',[
    'UPDATE user SET enabled=0 WHERE id=1',
    'UPDATE mybot SET enabled=0 WHERE id=10',
    "UPDATE mybot_turn_state SET phase='finalizing' WHERE run_id=100",
    'UPDATE mybot_turn_state SET fencing_token=fencing_token+1 WHERE run_id=100',
    'UPDATE mybot_turn_task SET task_state_version=task_state_version+1 WHERE task_id=\'facts\'',
    "UPDATE mybot_turn_task SET status='completed' WHERE task_id='facts'",
    "UPDATE invstbot_harness_binding SET status='closed'",
    "UPDATE invstbot_harness_binding SET lease_until='2000-01-01T00:00:00.000Z'",
    "UPDATE invstbot_harness_child SET active_deadline='2000-01-01T00:00:00.000Z'",
])
def test_live_parent_and_own_revocation_never_sends(children,sql):
    c=children;ticket=request(c)
    with get_conn() as conn:conn.execute(sql)
    with pytest.raises((EngineConflict,LedgerConflict,GatewayError,TurnConflict)):
        ModelAttemptLedger().begin_send(controller(c['child_claims']),ticket['http_attempt_id'])
    with get_conn() as conn:
        assert conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()[0]=='reserved'
        assert not resolve_execution(conn,c['row']['execution_id']).active


def test_idempotent_dispatch_sql_replicas_and_frozen_command(children):
    c=children
    with ThreadPoolExecutor(max_workers=6) as pool:rows=list(pool.map(lambda _:c['admit']('replayed'),range(12)))
    assert len({r['execution_id'] for r in rows})==1
    with pytest.raises(EngineConflict):c['admit']('replayed',request_hash='f'*64)
    with transaction_scope() as conn:
        conn.execute('UPDATE mybot_turn_state SET fencing_token=fencing_token+1 WHERE run_id=100')
        fence=conn.execute('SELECT fencing_token FROM mybot_turn_state WHERE run_id=100').fetchone()[0]
    newer=TurnController(1,10,100,c['ctrl'].owner,fence)
    row=c['manager'].admit(newer,parent_execution_id=c['execution_id'],child_id='unused',command_id='replayed',task_binding=c['binding'],request_hash=rows[0]['request_hash'],**c['refs'])
    assert row['execution_id']==rows[0]['execution_id']
    assert row['parent_fencing_token']!=fence


def test_queued_child_and_cancelled_late_candidate_have_no_authority(children):
    c=children;row=c['admit']('queued')
    with transaction_scope() as conn:
        with pytest.raises(EngineConflict):ChildStore.guard(conn,row['execution_id'])
    old=c['manager'].cancel(c['row']['execution_id'])
    assert old['fencing_token']==2 and old['issued_fencing_token']==1
    with transaction_scope() as conn:
        late=c['manager'].terminal(conn,old['execution_id'],'closed',candidate={'answer':'late'})
    assert late['status']=='cancelled' and not late['candidate_live'] and not late['candidate_json']


def test_child_ledger_shared_root_holds_unknown_and_late_usage(children):
    c=children;ledger=ModelAttemptLedger()
    with get_conn() as conn:before=dict(conn.execute('SELECT * FROM invstbot_model_root_hold').fetchone())
    with pytest.raises(LedgerConflict):ledger.observe_final_projection(controller(c['child_claims']),execution_id=c['row']['execution_id'],model_key='synthetic',final_input_tokens=100000)
    ticket=request(c,final_input_tokens=9000000)
    assert ledger.begin_send(controller(c['child_claims']),ticket['http_attempt_id'])
    ledger.mark_unknown(ticket['http_attempt_id']);c['manager'].cancel(c['row']['execution_id'])
    with get_conn() as conn:
        assert dict(conn.execute('SELECT * FROM invstbot_model_root_hold').fetchone())==before
        reserved=conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()[0]
    ledger.settle(ticket['http_attempt_id'],input_tokens=80,output_tokens=10,cached_input_tokens=0,receipt_sha256='b'*64,provider_request_id='provider')
    with get_conn() as conn:
        attempt=dict(conn.execute('SELECT * FROM invstbot_model_attempt').fetchone())
        assert attempt['run_id']==100 and attempt['fencing_token']==c['ctrl'].fencing_token
        assert attempt['status']=='settled' and conn.execute('SELECT COUNT(*) FROM user_point_transaction').fetchone()[0]==1
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=1').fetchone()[0]<reserved
        assert json.loads(conn.execute('SELECT budget_json FROM mybot_turn_state').fetchone()[0])['final_input_reservation']==100


@pytest.mark.parametrize('change',[{'budget_phase':'final','stage':'final'},{'stage':'main'}])
def test_child_cannot_select_final_or_other_stage(children,change):
    with pytest.raises(LedgerConflict):request(children,**change)


def test_child_local_tokens_counts_and_root_steps_are_distinct(children):
    c=children;ledger=ModelAttemptLedger()
    first=request(c,input_tokens=600,max_output_tokens=400)
    with pytest.raises(TurnBudgetExceeded):request(c,'attempt_b',input_tokens=600)
    second=c['admit']('second');second=c['manager'].claim_for_control(second['execution_id'],'monitor_b')
    other={**c,'row':second,'child_claims':second['identity']}
    request(other,'attempt_c',input_tokens=100)
    with get_conn() as conn:
        state=json.loads(conn.execute('SELECT budget_json FROM mybot_turn_state').fetchone()[0])
        assert len(state['proxy_model_steps'])==2
        assert state['limits']['input_tokens']>c['limits']['input_tokens']
    assert ledger.begin_send(controller(c['child_claims']),first['http_attempt_id'])
    ledger.settle(first['http_attempt_id'],input_tokens=600,output_tokens=490,cached_input_tokens=0,receipt_sha256='a'*64,provider_request_id='provider')
    last=request(c,'attempt_d',input_tokens=100,max_output_tokens=50)
    assert last['reserved_output']==10


def test_child_calls_namespace_but_receipts_keep_wire_ids_and_root_final_cancels(children):
    c=children;store=c['store'];wire={'action_id':'same','tool_call_id':'same','model_step_id':None,'tool':'echo','schema_version':'1','task_binding':{k:c['binding'][k] for k in ('task_id','task_revision','task_state_version')},'arguments':{},'budget_phase':'research','stage':'child'}
    claims=c['child_claims'];permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(wire),'call':wire},'p1')
    row,new=store.accept_call(claims,'tool',{**wire,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'gateway')
    assert new and row['action_id']==scoped_action_id(claims,'same')
    assert json.loads(row['descriptor_json'])['action_id']=='same'
    assert store.call('same','tool',claims=claims)['execution_id']==claims['execution_id']
    with pytest.raises(GatewayError):store.call('same','tool',claims=c['claims'])
    service=GatewayService(store,provider=c['provider'],tool_adapter=c['tools'])
    command={'command_id':'done','operation':'complete_task','expected_plan_version':2,'payload':{'task_binding':wire['task_binding'],'proposed_status':'completed','evidence_refs':[],'answer_ref':None}}
    with pytest.raises(GatewayError,match='CHILDREN_PENDING'):service.plan_command(c['claims'],command)
    with pytest.raises(GatewayError):service.plan_command(claims,command)
    respond=c['ctrl'].start_task('respond',expected_plan_version=2)
    # Final transition itself is server guarded even if preflight is injected.
    service.models.preflight=lambda *_:None
    descriptor={'model_step_id':'final_step','model_call_id':'final_call','model_binding_ref':'model_1','budget_phase':'final','stage':'final','task_binding':{k:respond[k] for k in ('task_id','task_revision','task_state_version')},'payload_ref':{'object_id':'ref','sha256':'a'*64,'bytes':1},'final_projection_ref':{'object_id':'ref','sha256':'a'*64,'bytes':1},'protocol':'openai_chat','stream':True}
    service.permit(c['claims'],{'kind':'model','request_sha256':digest(descriptor),'call':descriptor},'final')
    with get_conn() as conn:
        child=ChildStore.get(conn,claims['execution_id'])
        assert child['status']=='cancelled' and child['fencing_token']==2
    assert c['ctrl'].snapshot()['phase']=='finalizing'


def test_only_accepted_explicit_child_evidence_and_models_reach_parent(children):
    from app.research_evidence import init_research_evidence,record_observation
    c=children;store=c['store'];claims=c['child_claims']
    context={'surface':'mybot_local','user_id':1,'bot_id':10,'run_id':100,'_mybot_research':True,'_mybot_research_tools':['echo']}
    init_research_evidence(context)
    selected=[]
    for number in range(2):
        before=copy.deepcopy(context)
        text=json.dumps({'ok':True,'price':100+number})
        observed=record_observation(context,'echo',{'number':number},text)
        assert observed['ok']
        blob=store.publish_blob(1,10,100,'tool_result',text.encode(),ref=observed['receipt_id'])
        store.grant_ref(claims['execution_id'],blob['object_id'],'blob')
        call={'action_id':'obs_'+str(number),'tool_call_id':'obs_'+str(number),'model_step_id':None,'tool':'echo','schema_version':'1','task_binding':{k:c['binding'][k] for k in ('task_id','task_revision','task_state_version')},'arguments':{},'budget_phase':'research','stage':'child'}
        permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(call),'call':call},'observe_'+str(number))
        row,_=store.accept_call(claims,'tool',{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'gateway')
        delta=store.context_delta(before,context)
        delta['_mybot_research_findings_state']={'malicious':'not parent findings'}
        delta['_research_models']=[{'spec':{'model_id':'model_'+str(number),'version':1}}]
        receipt={'action_id':call['action_id'],'tool_call_id':call['tool_call_id'],'status':'succeeded','executed':True,'receipt_ref':blob['object_id'],'result':{'ok':True},'approval_id':None,'error_code':None}
        store.update_call(row['call_key'],'succeeded',receipt,delta)
        selected.append(blob['object_id'])
    assert not store.call_context(c['claims'])
    assert len(store.call_context(claims)['_mybot_research_evidence_state']['records'])==2
    with transaction_scope() as conn:c['manager'].terminal(conn,claims['execution_id'],'closed',candidate={'outcome':'candidate'})
    c['manager'].accept_result(c['ctrl'],claims['execution_id'],{'outcome':'succeeded','acceptance':'accepted','answer_ref':None,'evidence_refs':selected[:1],'validation_codes':['VERIFIED']})
    parent=store.call_context(c['claims'])
    assert [r['id'] for r in parent['_mybot_research_evidence_state']['records']]==selected[:1]
    assert [m['spec']['model_id'] for m in parent['_research_models']]==['model_0']
    assert '_mybot_research_findings_state' not in parent
    # A stale parent cannot blend the previously accepted result into a new
    # goal version. It can only read/regrant the historical result explicitly.
    assert not store.call_context({**c['claims'],'goal_revision':2})


def child_descriptor(c,tools=()):
    from invstbot_api.agent_gateway.contract import canonical,control_tool_schemas
    claims=c['child_claims'];body={'session_id':claims['session_id'],'session_revision':0,'checkpoint_id':None,'model_binding_ref':'model_1','evidence_refs':[],
        'request':{'messages':[{'role':'user','content':'Gather facts'}],'max_tokens':100,'stream':True}}
    projection=copy.deepcopy(body)
    if tools:body['request']['tools']=[{'type':'function','function':{'name':name,'description':'Platform control','parameters':control_tool_schemas()[name]}} for name in tools]
    def put(value):
        raw=canonical(value)
        return c['store'].put_blob(claims,'model_payload',raw,hashlib.sha256(raw).hexdigest(),uuid.uuid4().hex)
    return {'model_step_id':'step','model_call_id':'call','model_binding_ref':'model_1','budget_phase':'research','stage':'child','task_binding':{k:c['binding'][k] for k in ('task_id','task_revision','task_state_version')},'payload_ref':put(body),'final_projection_ref':put(projection),'protocol':'openai_chat','stream':True}


@pytest.mark.parametrize('name',['ask_user','complete_task','revise_plan','dispatch_child','join_children','read_child_result'])
def test_child_model_cannot_mount_parent_control_schema(children,name):
    c=children;proxy=ModelProxy(c['store'],c['provider'])
    with pytest.raises(GatewayError,match='CAPABILITY_DENIED'):proxy.preflight(c['child_claims'],child_descriptor(c,[name]))
    assert c['provider'].count==0


def test_child_preflight_local_controls_use_root_limits_without_hold_growth(children):
    c=children;proxy=ModelProxy(c['store'],c['provider'])
    with get_conn() as conn:hold=dict(conn.execute('SELECT * FROM invstbot_model_root_hold').fetchone())
    result=proxy.preflight(c['child_claims'],child_descriptor(c,['read_attachment','read_observation','discover_tools','load_tools']))
    assert result[2]['input_tokens']>c['limits']['input_tokens']
    assert proxy.binding(c['child_claims'],{k:c['binding'][k] for k in ('task_id','task_revision','task_state_version')})['fencing_token']==c['ctrl'].fencing_token
    with get_conn() as conn:assert dict(conn.execute('SELECT * FROM invstbot_model_root_hold').fetchone())==hold
    with pytest.raises(GatewayError):proxy.binding(c['child_claims'],{'task_id':'respond','task_revision':1,'task_state_version':1})


@pytest.mark.asyncio
async def test_child_tool_approval_is_denied_before_handler_and_never_parks_parent(children,monkeypatch):
    from unittest.mock import AsyncMock
    from app.invstbot_approvals import ApprovalPolicy
    import app.agent_runtime as runtime
    import app.invstbot_approvals as approvals
    c=children;claims=c['child_claims'];adapter=PlatformToolAdapter()
    handler=AsyncMock();monkeypatch.setattr(runtime,'_run_handler',handler)
    monkeypatch.setattr(approvals,'load_policy',lambda *_:ApprovalPolicy(block=('echo',)))
    call={'action_id':'blocked','tool_call_id':'blocked','model_step_id':None,'tool':'echo','schema_version':'1','task_binding':{k:c['binding'][k] for k in ('task_id','task_revision','task_state_version')},'arguments':{},'budget_phase':'research','stage':'child'}
    caps=c['store'].get_snapshot(claims,claims['capabilities_ref'])['body'];inputs=c['store'].input_snapshot(claims)['body']
    try:
        with pytest.raises(GatewayError,match='CHILD_APPROVAL_DENIED'):
            await adapter.execute(claims,call,caps,inputs,{})
        handler.assert_not_called()
        assert c['ctrl'].snapshot()['phase']=='running'
    finally:await adapter.close()


def test_nested_instrumented_io_rechecks_child_after_cancellation(children):
    from app.mybot_turn_budget import TurnBudget,bind_external_io,record_external_io,reset_external_io
    c=children;ctrl=controller(c['child_claims'])
    budget=TurnBudget(ctrl)
    action=scoped_action_id(c['child_claims'],'nested_io')
    budget.record_tool(action,name='echo',status='started')
    token=bind_external_io(budget,action)
    try:
        record_external_io(source='first')
        c['manager'].cancel(c['row']['execution_id'])
        with pytest.raises(EngineConflict):record_external_io(source='second')
    finally:reset_external_io(token)
    with get_conn() as conn:
        state=json.loads(conn.execute('SELECT budget_json FROM mybot_turn_state').fetchone()[0])
        assert state['external_io_attempts']==1
        assert state['tools'][action]['external_io_attempts']==1


def test_final_proxy_and_durable_ledger_cap_frozen_output_even_with_larger_model(gateway):
    from invstbot_api.agent_gateway.contract import canonical
    from invstbot_api.agent_gateway.ledger import _pricing
    g=gateway;store=g['store'];claims=g['claims'];binding=g['ctrl'].start_task('respond')
    with get_conn() as conn:price=_pricing(conn,'synthetic',1)
    model=store.get_snapshot(claims,'model_1')['body'];model['parameters']['max_output_tokens']=65536
    ref=store.publish_snapshot(1,10,100,'model_binding',model)['ref'];store.register_model_pricing(ref,price);store.grant_ref(claims['execution_id'],ref)
    payload={'session_id':claims['session_id'],'session_revision':0,'checkpoint_id':None,'model_binding_ref':ref,'evidence_refs':[],
             'request':{'messages':[{'role':'user','content':'Give the final answer'}],'max_tokens':65536,'stream':True}}
    raw=canonical(payload);blob=store.put_blob(claims,'model_payload',raw,hashlib.sha256(raw).hexdigest(),'final_payload')
    wire={'model_step_id':'final_step','model_call_id':'final_call','model_binding_ref':ref,'budget_phase':'final','stage':'final',
          'task_binding':{k:binding[k] for k in ('task_id','task_revision','task_state_version')},'payload_ref':blob,'final_projection_ref':blob,'protocol':'openai_chat','stream':True}
    proxy=ModelProxy(store,g['provider']);preflight=proxy.preflight(claims,wire)
    assert preflight[6]==fixture_body('limits')['final_output_tokens']==12000
    # A trusted internal caller cannot bypass the same cap by invoking the
    # ledger directly with a larger binding/request.
    limits=TurnBudgetLimits(**{k:v for k,v in fixture_body('limits').items() if k in TurnBudgetLimits.__dataclass_fields__})
    ledger=ModelAttemptLedger();ledger.observe_final_projection(g['ctrl'],execution_id=claims['execution_id'],model_key='synthetic',final_input_tokens=100,limits=limits)
    g['ctrl'].set_phase('finalizing')
    ticket=ledger.reserve(g['ctrl'],http_attempt_id='final_attempt',model_step_id='final_step',model_call_id='final_call',execution_id=claims['execution_id'],request_sha256=digest(wire),model_key='synthetic',input_tokens=100,max_output_tokens=65536,final_input_tokens=100,budget_phase='final',stage='final',limits=limits)
    assert ticket['reserved_output']==12000


def test_child_local_api_and_tool_allowances_do_not_replace_root_limits(children):
    c=children;ledger=ModelAttemptLedger()
    for index in range(4):request(c,'attempt_'+str(index),input_tokens=100)
    with pytest.raises(TurnBudgetExceeded):request(c,'attempt_over',input_tokens=100)
    store=c['store'];claims=c['child_claims']
    for index in range(3):
        wire={'action_id':'tool_'+str(index),'tool_call_id':'tool_'+str(index),'model_step_id':None,'tool':'echo','schema_version':'1','task_binding':{k:c['binding'][k] for k in ('task_id','task_revision','task_state_version')},'arguments':{},'budget_phase':'research','stage':'child'}
        permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(wire),'call':wire},'tool_permit_'+str(index))
        call={**wire,'permit_id':permit['permit_id'],'nonce':permit['nonce']}
        if index==2:
            with pytest.raises(GatewayError,match='CHILD_BUDGET_EXHAUSTED'):store.accept_call(claims,'tool',call,'worker')
        else:
            row,_=store.accept_call(claims,'tool',call,'worker')
            receipt={'action_id':wire['action_id'],'tool_call_id':wire['tool_call_id'],'status':'succeeded','executed':True,'receipt_ref':None,'result':{'ok':True},'approval_id':None,'error_code':None}
            store.update_call(row['call_key'],'succeeded',receipt,{})
    with get_conn() as conn:
        state=json.loads(conn.execute('SELECT budget_json FROM mybot_turn_state').fetchone()[0])
        assert state['limits']['api_attempts']==96 and state['limits']['tool_calls']==192


def test_two_children_share_run_cumulative_rounding_and_unique_postings(children):
    c=children;ledger=ModelAttemptLedger()
    first=request(c,'first_child',input_tokens=900)
    other=c['manager'].claim_for_control(c['admit']('second')['execution_id'],'other_monitor')
    second={**c,'row':other,'child_claims':other['identity']}
    request(second,'second_child',input_tokens=900)
    for child,attempt in [(c,'first_child'),(second,'second_child')]:
        ledger.begin_send(controller(child['child_claims']),attempt)
        ledger.settle(attempt,input_tokens=900,output_tokens=0,cached_input_tokens=0,receipt_sha256=digest(attempt),provider_request_id=attempt)
    with get_conn() as conn:
        posts=[r['points'] for r in conn.execute('SELECT points FROM user_point_transaction ORDER BY id').fetchall()]
        # Preserve the frozen platform unit and cumulative rounding; each
        # child still has a separate auditable posting, including zero deltas.
        from invstbot_api.agent_gateway.ledger import _priced
        price=json.loads(conn.execute('SELECT pricing_json FROM invstbot_model_attempt LIMIT 1').fetchone()[0])
        assert sum(posts)==_priced(price,1800,0,0)
        assert sum(posts)!=2*_priced(price,900,0,0)
        assert conn.execute('SELECT COUNT(*) FROM invstbot_model_settlement').fetchone()[0]==2
