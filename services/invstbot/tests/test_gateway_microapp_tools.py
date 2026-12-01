"""Actual SQL workspace commits; no model, live finance API or production I/O."""
import copy
import json
from pathlib import Path

import pytest
from app.db import get_conn
from app.mybot_turn_store import TurnOwnershipError
from app.micro_research_config import MicroResearchLimits
from app.micro_research_tools import MicroWorkspace
from invstbot_api.agent_gateway.contract import decode,GatewayError,digest
from invstbot_api.agent_gateway.microapp_tools import MicroappTools,microapp_schema,microapp_capabilities
from test_gateway_app import gateway

MANIFEST={'schema_version':1,'title':'Local research','summary':'Testing local UI','entry':'index.html','layout':'adaptive','permissions':[]}
HTML='<!doctype html><html><head><title>Test</title><style>body{font:16px Georgia,serif}button{background:#F31549}</style></head><body><main><h1>Test</h1><p id="value">Ready</p></main></body></html>'
REQ={'schema_version':1,'goal':'Show local content','functions':[{'id':'display','description':'Show Ready'}],'data_needs':[],
     'acceptance':[{'id':'visible','function_id':'display','description':'Content visible','scenario':'normal','actions':[],'checks':[{'kind':'text','selector':'#value','text_contains':'Ready'}]}]}


@pytest.fixture
def micro(gateway,tmp_path,monkeypatch):
    g=gateway
    with get_conn() as conn:conn.executescript(microapp_schema())
    root=tmp_path/'domain-workspace';root.mkdir()
    domain={'user_id':1,'execution_bot_id':10,'app_id':'a'*32,'micro_run_id':'b'*32,'domain_epoch':1,'domain_workspace':str(root),'mode':'create','base_run_id':None,'base_version':None,'base_hash':None,
        'micro':{'prompt':'Show Ready','progress':json.dumps([{'stage':'prepare','limits':MicroResearchLimits().to_dict(),'quality':{'vision_mode':'off'}}])},'app':{'prompt':'Show Ready'},'session':{'files':'{}'},'live':True}
    def guard(conn,claims):
        if not domain['live']:raise GatewayError('MICRO_DOMAIN_REVOKED',403)
        if claims['user_id']!='1' or claims['bot_id']!='10':raise GatewayError('CAPABILITY_DENIED',403)
        return copy.deepcopy(domain)
    async def browser(html,**kwargs):return {'ok':True,'errors':[]}
    async def business(html,**kwargs):return {'ok':True,'errors':[],'results':[{'id':row['id'],'scenario':row['scenario'],'status':'passed','errors':[]} for row in kwargs['suite']['cases']],'observed_sources':[]}
    tool=MicroappTools(g['store'],domain_guard=guard,browser_provider=browser,business_provider=business)
    state={**g,'domain':domain,'tools':tool,'root':root,'guard':guard}
    count=0
    async def invoke(name,args=None,step=None,action=None):
        nonlocal count
        count+=1
        call={'tool':name,'arguments':args or {},'model_step_id':step or 'step_'+str(count),'action_id':action or 'action_'+str(count)}
        raw,_=await state['tools'].execute(g['claims'],call,{'profile':'microapp_build'},None,{})
        return decode(raw)
    state['invoke']=invoke
    return state


@pytest.mark.asyncio
async def test_two_file_create_is_durable_and_same_step_requirements_cannot_code(micro):
    m=micro;call=m['invoke']
    assert len(microapp_capabilities())==20 and all(t['name']!='invstbot_bash' for t in microapp_capabilities())
    denied=await call('invstbot_write_file',{'path':'index.html','content':HTML})
    assert not denied['ok']
    assert (await call('invstbot_plan_requirements',REQ,step='planning'))['ok']
    assert not (await call('invstbot_write_file',{'path':'index.html','content':HTML},step='planning'))['ok']
    assert (await call('invstbot_write_file',{'path':'index.html','content':HTML}))['ok']
    assert (await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)}))['ok']
    # The Domain filesystem is only a trusted first-time base. Future actions
    # restore committed SQL state, including across Gateway object restarts.
    assert list(m['root'].iterdir())==[]
    m['tools']=MicroappTools(m['store'],domain_guard=m['guard'])
    reply=await call('invstbot_read_file',{'path':'index.html'})
    assert reply['content']==HTML
    with get_conn() as conn:
        row=conn.execute('SELECT files_json,state_json FROM invstbot_micro_workspace').fetchone()
        assert decode(row['files_json'])['index.html']==HTML
        assert decode(row['state_json'])['requirements']['original_request']=='Show Ready'


@pytest.mark.asyncio
async def test_saved_edit_requires_history_inspection_then_prior_step_plan_and_patches(micro,monkeypatch):
    m=micro;m['domain'].update(mode='continue',base_version=1,base_hash='c'*64)
    m['domain']['domain_workspace']='/private/tmp/control-host-unavailable/foreign-private-directory'
    m['domain']['session']['files']=json.dumps({'index.html':HTML,'manifest.json':json.dumps(MANIFEST)})
    import app.micro_research_store as product
    monkeypatch.setattr(product,'list_version_history',lambda *_a,**_kw:{'items':[],'next_before_version':None})
    call=m['invoke'];await call('invstbot_plan_requirements',REQ)
    assert not (await call('invstbot_write_file',{'path':'index.html','content':HTML}))['ok']
    assert not (await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready','new_text':'Updated'}))['ok']
    await call('invstbot_read_file',{'path':'index.html'},step='inspect');await call('invstbot_read_file',{'path':'manifest.json'},step='inspect');await call('invstbot_edit_history',step='inspect')
    plan={'diagnosis':'Current source uses Ready','steps':['Change only the label']}
    assert not (await call('invstbot_plan_edit',plan,step='inspect'))['ok']
    assert (await call('invstbot_plan_edit',plan,step='plan'))['ok']
    assert not (await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready','new_text':'Updated'},step='plan'))['ok']
    assert (await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready','new_text':'Updated'},step='patch'))['ok']
    read=await call('invstbot_read_file',{'path':'index.html'})
    assert read['content']==HTML.replace('Ready','Updated')
    assert not (await call('invstbot_edit_file',{'path':'index.html','old_text':read['content'],'new_text':HTML}))['ok']


@pytest.mark.asyncio
async def test_green_reports_cannot_be_submitted_and_mutation_invalidates_actual_tests(micro):
    m=micro;call=m['invoke'];await call('invstbot_plan_requirements',REQ)
    await call('invstbot_write_file',{'path':'index.html','content':HTML});await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    assert not (await call('invstbot_micro_candidate'))['ok']
    with pytest.raises(GatewayError):await call('invstbot_micro_candidate',{'report':{'ok':True}})
    assert (await call('invstbot_test'))['ok'];assert (await call('invstbot_visual_qa'))['ok']
    assert (await call('invstbot_business_acceptance'))['ok']
    sealed=await call('invstbot_micro_candidate')
    assert 'candidate' in sealed,sealed
    assert sealed['candidate']['app_id']=='a'*32
    assert m['store'].get_blob(m['claims'],sealed['candidate_ref'])
    with get_conn() as conn:
        value=decode(conn.execute('SELECT candidate_json FROM invstbot_micro_workspace').fetchone()[0])
        assert value['package']['html']==HTML and value['self_test']['status']=='passed'
    await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready','new_text':'Changed'})
    assert not (await call('invstbot_micro_candidate'))['ok']
    with get_conn() as conn:assert conn.execute('SELECT candidate_json FROM invstbot_micro_workspace').fetchone()[0] is None


@pytest.mark.asyncio
async def test_revocation_and_takeover_keep_code_but_clear_green_and_epoch_replays(micro):
    m=micro;call=m['invoke'];await call('invstbot_plan_requirements',REQ)
    await call('invstbot_write_file',{'path':'index.html','content':HTML},action='write_once',step='write')
    assert (await call('invstbot_write_file',{'path':'index.html','content':HTML},action='write_once',step='write'))['ok']
    with pytest.raises(GatewayError):await call('invstbot_write_file',{'path':'index.html','content':'different'},action='write_once',step='write')
    m['domain']['live']=False
    with pytest.raises(GatewayError):await call('invstbot_read_file',{'path':'index.html'})
    m['domain']['live']=True;m['domain']['domain_epoch']=2
    with pytest.raises(GatewayError):await call('invstbot_write_file',{'path':'index.html','content':HTML},action='write_once',step='write')
    assert (await call('invstbot_read_file',{'path':'index.html'}))['content']==HTML


@pytest.mark.asyncio
async def test_unsafe_paths_tools_and_cross_owner_are_rejected(micro):
    call=micro['invoke']
    for path in ['../secrets','.env','/etc/passwd','nested/index.html']:
        with pytest.raises(GatewayError):await call('invstbot_read_file',{'path':path})
    with pytest.raises(GatewayError):await call('invstbot_bash',{'command':'curl example.com'})
    with pytest.raises((GatewayError,TurnOwnershipError)):await micro['tools'].execute({**micro['claims'],'user_id':'2'},{'tool':'invstbot_session_state','arguments':{'section':'files'},'model_step_id':'s','action_id':'a'},{'profile':'microapp_build'},None,{})


def test_chat_card_build_schema_is_only_for_native_enabled_execution(monkeypatch):
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter,validate_tool,validate_execution_path
    import invstbot_api.harness.microapp_store as domain
    adapter=PlatformToolAdapter();claims={'user_id':'1','bot_id':'10'}
    assert adapter.describe('micro_app_card')['parameters']['properties']['intent']['enum']==['show']
    monkeypatch.setattr(domain,'microapp_enabled_for',lambda uid:uid==1)
    spec=adapter.describe_for_execution(claims,'micro_app_card')
    assert set(spec['parameters']['properties']['intent']['enum'])=={'show','create','edit'}
    call={'tool':'micro_app_card','arguments':{'intent':'create','prompt':'Build a quote panel'},'schema_version':'1'}
    validate_tool(adapter,call,{'profile':'chat','tools':[spec]},claims=claims)
    for blocked in [{'user_id':'2','bot_id':'10'},{**claims,'child_id':'child'}]:
        with pytest.raises(GatewayError):validate_execution_path('micro_app_card',call['arguments'],blocked)
    # A frozen old show-only catalog continues working after the rollout flips.
    old=adapter.describe('micro_app_card')
    validate_tool(adapter,{'tool':'micro_app_card','arguments':{'intent':'show','app_id':'a'*32},'schema_version':'1'},{'profile':'chat','tools':[old]},claims=claims)


from test_harness_microapp_lifecycle import micro as native_micro
from test_harness_engine import engine


def native_claims(e):
    body=e['micro_prepared']['body']
    return {key:body[key] for key in ('user_id','bot_id','run_id','execution_id','session_id','execution_owner','fencing_token','goal_revision','plan_version','capabilities_ref','policy_ref','limits_ref')}


def native_policy(e,**overrides):
    from app.micro_research_store import run_limits
    with get_conn() as conn:
        row=conn.execute('SELECT progress FROM micro_research_run WHERE id=?',(e['micro_run']['id'],)).fetchone()
        progress=json.loads(row['progress']);limits=run_limits({'progress':progress}).to_dict();limits.update(overrides);MicroResearchLimits(**limits)
        progress[0]['limits']=limits
        conn.execute('UPDATE micro_research_run SET progress=? WHERE id=?',(json.dumps(progress),e['micro_run']['id']))
        conn.execute('INSERT OR IGNORE INTO user_point_account(user_id,balance,reserved,total_granted) VALUES(?,10000000,0,0)',(e['uid'],))
        conn.execute('UPDATE user_point_account SET balance=10000000 WHERE user_id=?',(e['uid'],))
    claims=native_claims(e);store=e['gateway'];model=store.get_snapshot(claims,e['micro_prepared']['body']['model_binding_ref'])['body']
    return claims,model


def native_reserve(e,claims,model,attempt,*,inp=6000,out=1000):
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
    from app.mybot_turn_budget import TurnBudgetLimits
    limits=e['gateway'].get_snapshot(claims,claims['limits_ref'])['body'];limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__})
    ledger=ModelAttemptLedger()
    return ledger.reserve(e['micro_ctrl'],http_attempt_id=attempt,model_step_id='step_'+attempt,model_call_id='call_'+attempt,execution_id=claims['execution_id'],request_sha256=digest(attempt),model_key=model['model'],input_tokens=inp,max_output_tokens=out,final_input_tokens=100,limits=limits)


def test_real_domain_combined_input_output_unknown_and_late_usage_budget(native_micro):
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
    from app.mybot_turn_budget import TurnBudgetExceeded
    e=native_micro;claims,model=native_policy(e,max_total_tokens=10000,max_output_tokens=4096,max_reply_tokens=2048)
    first=native_reserve(e,claims,model,'first')
    ledger=ModelAttemptLedger();assert ledger.begin_send(e['micro_ctrl'],'first');ledger.mark_unknown('first')
    with pytest.raises(TurnBudgetExceeded):native_reserve(e,claims,model,'over_combined',inp=3000,out=1000)
    ledger.settle('first',input_tokens=2000,output_tokens=500,cached_input_tokens=0,receipt_sha256='a'*64,provider_request_id='real-receipt')
    assert native_reserve(e,claims,model,'after_known',inp=3000,out=1000)['status']=='reserved'
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM invstbot_model_attempt WHERE run_id=?',(e['micro_binding']['root_run_id'],)).fetchone()[0]==2
        assert conn.execute('SELECT COUNT(*) FROM user_point_transaction').fetchone()[0]==1


def test_real_domain_max_calls_one_and_stop_before_send(native_micro):
    from app.mybot_turn_budget import TurnBudgetExceeded
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
    from invstbot_api.harness.store import EngineConflict
    e=native_micro;claims,model=native_policy(e,max_calls=1)
    native_reserve(e,claims,model,'only')
    with pytest.raises(TurnBudgetExceeded):native_reserve(e,claims,model,'extra',inp=100,out=100)
    with get_conn() as conn:conn.execute("UPDATE micro_research_run SET status='stopped' WHERE id=?",(e['micro_run']['id'],))
    with pytest.raises(EngineConflict):ModelAttemptLedger().begin_send(e['micro_ctrl'],'only')
    with get_conn() as conn:assert conn.execute("SELECT status FROM invstbot_model_attempt WHERE http_attempt_id='only'").fetchone()[0]=='reserved'


def test_real_domain_tool_batch_limit_is_per_model_response_not_entire_run(native_micro):
    from app.mybot_turn_budget import TurnBudgetExceeded
    e=native_micro;claims,_=native_policy(e,max_tool_calls=1)
    store=e['gateway'];plan=e['micro_ctrl'].snapshot();task=next(t for t in plan['tasks'] if t['task_id']=='micro_build')
    def accept(number,step):
        call={'action_id':'a'+str(number),'tool_call_id':'t'+str(number),'model_step_id':step,'tool':'invstbot_session_state','schema_version':'1','task_binding':{k:task[k] for k in ('task_id','task_revision','task_state_version')},'arguments':{'section':'files'},'budget_phase':'research','stage':'main'}
        permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(call),'call':call},'p'+str(number))
        return store.accept_call(claims,'tool',{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'gateway')[0]
    first=accept(1,'model_step')
    receipt={'action_id':'a1','tool_call_id':'t1','status':'succeeded','executed':True,'receipt_ref':None,'result':{'ok':True},'approval_id':None,'error_code':None}
    store.update_call(first['call_key'],'succeeded',receipt,{})
    with pytest.raises(TurnBudgetExceeded):accept(2,'model_step')
    assert accept(3,'next_model_step')['status']=='accepted'


@pytest.mark.asyncio
async def test_real_browser_green_is_required_not_only_a_report_boolean(micro):
    m=micro;old=m['tools'];m['tools']=MicroappTools(m['store'],domain_guard=m['guard'])
    # Invoke the real platform sandbox for one complete code-only acceptance.
    # The other tests inject deterministic providers to isolate policy cases.
    count=0
    async def call(name,args=None):
        nonlocal count
        count+=1
        raw,_=await m['tools'].execute(m['claims'],{'tool':name,'arguments':args or {},'model_step_id':'real_'+str(count),'action_id':'real_'+str(count)}, {'profile':'microapp_build'},None,{})
        return decode(raw)
    await call('invstbot_plan_requirements',REQ)
    await call('invstbot_write_file',{'path':'index.html','content':HTML});await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    for name in ['invstbot_test','invstbot_visual_qa','invstbot_business_acceptance']:
        result=await call(name)
        assert result.get('ok'),result
    assert 'candidate' in await call('invstbot_micro_candidate')


async def native_workspace(e,monkeypatch,*,vision_mode='advisory',images=False):
    import base64,struct,hashlib
    from invstbot_api.agent_gateway.contract import canonical
    from invstbot_api.agent_gateway.ledger import _pricing
    from app.micro_research_validation import SCREENSHOT_VIEWPORTS
    claims,model=native_policy(e)
    store=e['gateway'];create=e['micro_prepared']['body']
    model_ref=create['model_binding_ref']
    if images:
        model=copy.deepcopy(model);model['supports_images']=True
        model_ref=store.publish_snapshot(e['uid'],e['micro_binding']['execution_bot_id'],e['micro_binding']['root_run_id'],'model_binding',model)['ref']
        with get_conn() as conn:price=_pricing(conn,model['model'],e['uid'])
        store.register_model_pricing(model_ref,price);store.grant_ref(claims['execution_id'],model_ref)
        create=copy.deepcopy(create);create['model_binding_ref']=model_ref
        with get_conn() as conn:conn.execute("UPDATE invstbot_engine_delivery SET payload_json=? WHERE execution_id=? AND kind='create'",(canonical(create).decode(),claims['execution_id']))
    with get_conn() as conn:
        progress=json.loads(conn.execute('SELECT progress FROM micro_research_run WHERE id=?',(e['micro_run']['id'],)).fetchone()[0]);progress[0]['quality']={'vision_mode':vision_mode}
        conn.execute('UPDATE micro_research_run SET progress=? WHERE id=?',(json.dumps(progress),e['micro_run']['id']))
    async def browser(html,**kwargs):return {'ok':True,'errors':[]}
    async def business(html,**kwargs):return {'ok':True,'errors':[],'results':[{'id':row['id'],'scenario':row['scenario'],'status':'passed','errors':[]} for row in kwargs['suite']['cases']],'observed_sources':[]}
    async def capture(html,permissions):
        shots=[]
        for name,width,height in SCREENSHOT_VIEWPORTS:
            raw=b'\x89PNG\r\n\x1a\n'+b'\0\0\0\rIHDR'+struct.pack('>II',width,height)+b'\x08\x02\0\0\0'+b'\0'*4
            shots.append({'name':name,'viewport':{'width':width,'height':height},'mime_type':'image/png','data_base64':base64.b64encode(raw).decode(),'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)})
        return {'ok':True,'scope':'isolated_mock_screenshot','data_mode':'deterministic_public_fixture','html_hash':hashlib.sha256(html.encode()).hexdigest(),'screenshots':shots}
    tools=MicroappTools(store,browser_provider=browser,business_provider=business,capture_provider=capture)
    count=0
    async def invoke(name,args=None):
        nonlocal count
        count+=1
        raw,_=await tools.execute(claims,{'tool':name,'arguments':args or {},'model_step_id':'native_'+str(count),'action_id':'native_'+str(count)}, {'profile':'microapp_build'},None,{})
        return decode(raw)
    await invoke('invstbot_plan_requirements',REQ);await invoke('invstbot_write_file',{'path':'index.html','content':HTML});await invoke('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    for name in ('invstbot_test','invstbot_visual_qa','invstbot_business_acceptance'):assert (await invoke(name))['ok']
    return claims,tools,invoke


@pytest.mark.asyncio
async def test_visual_unavailable_required_fails_but_advisory_records_and_seals(native_micro,monkeypatch):
    e=native_micro;claims,tools,invoke=await native_workspace(e,monkeypatch,vision_mode='required')
    result=await invoke('invstbot_visual_review_prepare')
    assert result['status']=='unavailable' and result['request_ref'] is None
    assert not (await invoke('invstbot_micro_candidate'))['ok']
    with get_conn() as conn:
        row=conn.execute('SELECT reports_json FROM invstbot_micro_workspace').fetchone()
        assert decode(row['reports_json'])['visual_review']['status']=='unverified'
        # Simulate only the explicit admin policy snapshot in a new isolated
        # run variant; a native argument can never change this field.
        control=decode(conn.execute('SELECT control_json FROM invstbot_micro_workspace').fetchone()[0]);control['quality']['vision_mode']='advisory'
        conn.execute('UPDATE invstbot_micro_workspace SET control_json=?',(json.dumps(control),))
    sealed=await invoke('invstbot_micro_candidate')
    with get_conn() as conn:
        candidate=tools.candidate_for_control(conn,e['micro_binding']['root_run_id'])
        assert candidate['candidate_ref']==sealed['candidate_ref']
        assert candidate['self_test']['visual_review']['status']=='unverified'


class VisionProvider:
    def __init__(self,*,usage=True,bad=False,fail=False):self.count=0;self.usage=usage;self.bad=bad;self.fail=fail
    async def stream(self,claims,model,request,timeout):
        self.count+=1
        if self.fail:raise ConnectionError('isolated upstream unavailable')
        result='not JSON' if self.bad else json.dumps({'status':'passed','summary':'Visible fixed layout is readable','issues':[],'suggestions':[],'limitations':['No live data verification']})
        value={'id':'vision','object':'chat.completion.chunk','created':1,'model':'isolated','choices':[{'index':0,'delta':{'content':result},'finish_reason':None}]}
        yield json.dumps(value);value['choices'][0].update(delta={},finish_reason='stop');yield json.dumps(value)
        if self.usage:
            value['choices']=[];value['usage']={'prompt_tokens':150,'completion_tokens':50,'total_tokens':200};yield json.dumps(value)
        yield '[DONE]'


async def run_vision(e,claims,prepare,provider,*,tamper=False):
    from invstbot_api.agent_gateway.contract import canonical
    from invstbot_api.agent_gateway.model_proxy import ModelProxy
    import hashlib,asyncio
    store=e['gateway'];request=decode(store.get_blob(claims,prepare['request_ref']))
    if tamper:request['messages'][0]['content']='Different task, not the captured review'
    payload={'session_id':claims['session_id'],'session_revision':0,'checkpoint_id':None,'model_binding_ref':prepare['model_binding_ref'],'evidence_refs':[],'request':request}
    projection=copy.deepcopy(payload);projection['request']={'messages':[{'role':'user','content':'Complete coding projection preserved'}],'max_tokens':100,'stream':True}
    def put(value,key):
        raw=canonical(value)
        return store.put_blob(claims,'model_payload',raw,hashlib.sha256(raw).hexdigest(),key)
    task=next(t for t in e['micro_ctrl'].snapshot()['tasks'] if t['task_id']=='micro_build')
    call={'model_step_id':'vision_step','model_call_id':'vision_call','model_binding_ref':prepare['model_binding_ref'],'budget_phase':'research','stage':'vision','task_binding':{k:task[k] for k in ('task_id','task_revision','task_state_version')},'payload_ref':put(payload,'vision_payload'),'final_projection_ref':put(projection,'vision_projection'),'protocol':'openai_chat','stream':True}
    proxy=ModelProxy(store,provider)
    preflight=proxy.preflight(claims,call)
    assert 12800<=preflight[4]<20000
    permit=store.issue_permit(claims,{'kind':'model','request_sha256':digest(call),'call':call},'vision_permit')
    await proxy.start(claims,{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']})
    await asyncio.gather(*list(proxy.tasks.values()))
    return proxy


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['known','missing_usage','bad_json','upstream_failed'])
async def test_visual_review_requires_actual_proxy_receipt_and_never_fakes_green(native_micro,monkeypatch,mode):
    e=native_micro;claims,tools,invoke=await native_workspace(e,monkeypatch,vision_mode='advisory',images=True)
    prepare=await invoke('invstbot_visual_review_prepare');assert prepare['status']=='ready'
    with pytest.raises(GatewayError):await invoke('invstbot_visual_review',{'model_call_id':'invented'})
    provider=VisionProvider(usage=mode!='missing_usage',bad=mode=='bad_json',fail=mode=='upstream_failed')
    proxy=await run_vision(e,claims,prepare,provider)
    reviewed=await invoke('invstbot_visual_review',{'model_call_id':'vision_call'})
    assert reviewed['status']==('passed' if mode=='known' else 'unverified')
    assert reviewed['ok']==(mode=='known') and provider.count==1
    sealed=await invoke('invstbot_micro_candidate')
    assert sealed['candidate']['artifact_hash']==prepare['artifact_hash']
    with get_conn() as conn:
        candidate=tools.candidate_for_control(conn,e['micro_binding']['root_run_id'])
        assert candidate['self_test']['visual_review']['status']==reviewed['status']
        budget=decode(conn.execute('SELECT budget_json FROM mybot_turn_state WHERE run_id=?',(int(claims['run_id']),)).fetchone()[0])
        assert budget.get('final_input_reservation',0)==0
        status=conn.execute('SELECT status FROM invstbot_model_attempt WHERE execution_id=?',(claims['execution_id'],)).fetchone()[0]
        assert status==('unknown' if mode in {'missing_usage','upstream_failed'} else 'settled')
    await proxy.close()


@pytest.mark.asyncio
async def test_modified_capture_request_is_denied_before_any_model_send(native_micro,monkeypatch):
    e=native_micro;claims,tools,invoke=await native_workspace(e,monkeypatch,images=True)
    prepare=await invoke('invstbot_visual_review_prepare');provider=VisionProvider()
    with pytest.raises(GatewayError,match='VISUAL_REQUEST_INVALID'):await run_vision(e,claims,prepare,provider,tamper=True)
    assert provider.count==0


@pytest.mark.asyncio
async def test_service_micro_reports_use_top_level_status_not_negative_test_scenario_words(native_micro):
    """Exercise the actual admission/action/receipt path against Domain SQL."""
    import asyncio
    from invstbot_api.agent_gateway.service import GatewayService
    e=native_micro;claims,_=native_policy(e)
    class Reports:
        def describe(self,name):return MicroappTools.describe(name)
        async def execute(self,claims,call,*args):
            result=({'ok':True,'status':'passed','results':[{'scenario':'upstream_error','description':'上游失败时显示重试按钮','status':'passed'}]}
                    if call['tool']=='invstbot_business_acceptance' else
                    {'schema_version':1,'status':'unavailable','reason_code':'MODEL_IMAGE_UNSUPPORTED','request_ref':None})
            return json.dumps(result,ensure_ascii=False),{}
        async def close(self):pass
    service=GatewayService(e['gateway'],tool_adapter=Reports())
    task=next(t for t in e['micro_ctrl'].snapshot()['tasks'] if t['task_id']=='micro_build')
    try:
        for number,name in enumerate(('invstbot_business_acceptance','invstbot_visual_review_prepare')):
            call={'action_id':'report_'+str(number),'tool_call_id':'tool_'+str(number),'model_step_id':'step_'+str(number),'tool':name,'schema_version':'1',
                  'task_binding':{k:task[k] for k in ('task_id','task_revision','task_state_version')},'arguments':{},'budget_phase':'research','stage':'main'}
            permit=service.permit(claims,{'kind':'tool','request_sha256':digest(call),'call':call},'permit_'+str(number))
            await service.start_tool(claims,{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']})
            await asyncio.gather(*list(service.tasks.values()))
            receipt=service.tool_receipt(e['gateway'].call(call['action_id'],'tool',claims=claims))
            assert receipt['status']=='succeeded',receipt
            assert receipt['executed'] is True
    finally:await service.close()


def test_micro_attempt_funds_only_real_request_not_duplicate_final_hold(native_micro):
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger,_reserve_priced
    from invstbot_api.agent_gateway.model_proxy import ModelProxy
    from invstbot_api.agent_gateway.contract import canonical
    from app.mybot_turn_budget import TurnBudgetLimits
    import hashlib
    e=native_micro;claims,model=native_policy(e);store=e['gateway'];model_ref=e['micro_prepared']['body']['model_binding_ref']
    value={'session_id':claims['session_id'],'session_revision':0,'checkpoint_id':None,'model_binding_ref':model_ref,'evidence_refs':[],
           'request':{'messages':[{'role':'user','content':'Perform the requested local code edit'}],'max_tokens':100,'stream':True}}
    projection=copy.deepcopy(value);projection['request']['messages'][0]['content']='Complete coding context '*500
    def put(body,key):
        raw=canonical(body);return store.put_blob(claims,'model_payload',raw,hashlib.sha256(raw).hexdigest(),key)
    task=next(t for t in e['micro_ctrl'].snapshot()['tasks'] if t['task_id']=='micro_build')
    call={'model_step_id':'coding','model_call_id':'coding','model_binding_ref':model_ref,'budget_phase':'research','stage':'main',
          'task_binding':{k:task[k] for k in ('task_id','task_revision','task_state_version')},'payload_ref':put(value,'coding'),'final_projection_ref':put(projection,'projection'),'protocol':'openai_chat','stream':True}
    data=ModelProxy(store).preflight(claims,call)
    _,model,limits,_,inp,final,out,pricing=data
    held=_reserve_priced(pricing,inp,out)
    assert held>0
    # Even a valid execution capability cannot turn a Domain build into an
    # ordinary root planner/finalizer or mount parent-control model schemas.
    proxy=ModelProxy(store)
    for phase,stage in [('final','final'),('research','child'),('research','planner')]:
        with pytest.raises(GatewayError,match='CAPABILITY_DENIED'):proxy.preflight(claims,{**call,'budget_phase':phase,'stage':stage})
    from invstbot_api.agent_gateway.service import GatewayService
    service=GatewayService(store)
    with pytest.raises(GatewayError,match='CAPABILITY_DENIED'):
        service.plan_command(claims,{'command_id':'unauthorized_finish','operation':'start_task','expected_plan_version':claims['plan_version'],'payload':{'task_id':'micro_build','expected_task_state_version':task['task_state_version']}})
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM invstbot_model_root_hold WHERE run_id=?',(int(claims['run_id']),)).fetchone()[0]==0
        conn.execute('UPDATE user_point_account SET balance=?,reserved=0 WHERE user_id=?',(held,e['uid']))
    ledger=ModelAttemptLedger();ticket=ledger.reserve(e['micro_ctrl'],http_attempt_id='exact_balance',model_step_id='coding',model_call_id='coding',execution_id=claims['execution_id'],request_sha256=digest(call),
        model_key=model['model'],input_tokens=inp,max_output_tokens=out,final_input_tokens=final,limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__}),frozen_pricing=pricing)
    assert ticket['status']=='reserved'
    with get_conn() as conn:
        hold=conn.execute('SELECT * FROM invstbot_model_root_hold WHERE run_id=?',(int(claims['run_id']),)).fetchone()
        assert hold['held_points']==hold['required_points']==0
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone()[0]==held
        state=decode(conn.execute('SELECT budget_json FROM mybot_turn_state WHERE run_id=?',(int(claims['run_id']),)).fetchone()[0])
        assert state.get('final_input_reservation',0)==0


def test_new_execution_cannot_replay_prior_execution_call(gateway):
    g=gateway;store=g['store'];claims=g['claims']
    call={'action_id':'stable','tool_call_id':'stable_tool','model_step_id':'old_step','tool':'echo','schema_version':'1',
          'task_binding':{'task_id':'respond','task_revision':1,'task_state_version':1},'arguments':{},'budget_phase':'research','stage':'main'}
    permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(call),'call':call},'old_permit')
    original,created=store.accept_call(claims,'tool',{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'old_gateway')
    assert created
    assert store.accept_call(claims,'tool',{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'retry')[1] is False
    newer={**claims,'execution_id':'replacement_execution'}
    with get_conn() as conn:
        conn.execute('UPDATE invstbot_harness_binding SET execution_id=? WHERE execution_id=?',(newer['execution_id'],claims['execution_id']))
        conn.execute('INSERT INTO invstbot_gateway_grant(execution_id,object_id,created_at) SELECT ?,object_id,created_at FROM invstbot_gateway_grant WHERE execution_id=?',(newer['execution_id'],claims['execution_id']))
    newpermit=store.issue_permit(newer,{'kind':'tool','request_sha256':digest(call),'call':call},'new_permit')
    with pytest.raises(GatewayError,match='IDEMPOTENCY_CONFLICT'):
        store.accept_call(newer,'tool',{**call,'permit_id':newpermit['permit_id'],'nonce':newpermit['nonce']},'new_gateway')
    with get_conn() as conn:assert conn.execute('SELECT COUNT(*) FROM invstbot_gateway_call').fetchone()[0]==1


def _control():
    with get_conn() as conn:return decode(conn.execute('SELECT control_json FROM invstbot_micro_workspace').fetchone()[0])


async def _coded(m,**limits):
    if limits:m['domain']['micro']['progress']=json.dumps([{'stage':'prepare','limits':MicroResearchLimits(**limits).to_dict(),'quality':{'vision_mode':'off'}}])
    call=m['invoke'];await call('invstbot_plan_requirements',REQ)
    await call('invstbot_write_file',{'path':'index.html','content':HTML});await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    return call


@pytest.mark.asyncio
@pytest.mark.parametrize('tool,error,product',[
    ('invstbot_test','browser_unavailable','browser_unavailable'),
    ('invstbot_test','browser_pool_exhausted','browser_pool_exhausted'),
    ('invstbot_visual_qa','qa_unavailable:chromium_requires_nonroot_sandbox','browser_unavailable'),
    ('invstbot_test','browser_runner_timeout','browser_unavailable'),
    ('invstbot_visual_qa','browser_runner_unavailable:install_playwright_and_chromium','browser_unavailable'),
    ('invstbot_test','browser_check_failed:BrowserLaunchError','browser_unavailable'),
    ('invstbot_business_acceptance','business_browser_unavailable:BrowserLaunchError','browser_unavailable'),
])
async def test_browser_infrastructure_failure_stops_build_instead_of_asking_model_to_repair(micro,tool,error,product):
    m=micro
    async def broken(html,**kwargs):return {'ok':False,'errors':[error]}
    m['tools'].browser_provider=m['tools'].business_provider=broken
    call=await _coded(m)
    result=await call(tool)
    assert result['ok'] is False and result['infra'] is True and result['build_stopped'] is True
    assert result['reason_code']=='MICRO_BROWSER_INFRA' and result['detail']==error
    stop=_control()['stop']
    assert stop=={'code':'MICRO_BROWSER_INFRA','product_error':product,'detail':error,'tool':tool}
    assert 'repair' not in _control()
    after=await call('invstbot_read_file',{'path':'index.html'})
    assert after['ok'] is False and after['policy_reason']=='micro_build_stopped:MICRO_BROWSER_INFRA'


@pytest.mark.asyncio
async def test_visual_capture_infrastructure_failure_also_stops(micro):
    m=micro;call=await _coded(m)
    for name in ('invstbot_test','invstbot_visual_qa','invstbot_business_acceptance'):assert (await call(name))['ok']
    async def capture(html,permissions):return {'ok':False,'errors':['browser_unavailable']}
    m['tools'].capture_provider=capture
    m['tools'].store.get_snapshot=lambda *a,**kw:{'body':{'supports_images':True}}
    with get_conn() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS invstbot_engine_delivery(execution_id TEXT,kind TEXT,payload_json TEXT)")
        conn.execute("INSERT INTO invstbot_engine_delivery(execution_id,kind,payload_json) VALUES(?,?,?)",(m['claims']['execution_id'],'create',json.dumps({'model_binding_ref':'ref'})))
        control=_control();control['quality']['vision_mode']='advisory'
        conn.execute('UPDATE invstbot_micro_workspace SET control_json=?',(json.dumps(control),))
    result=await call('invstbot_visual_review_prepare')
    assert result['infra'] and _control()['stop']['code']=='MICRO_BROWSER_INFRA'


@pytest.mark.asyncio
async def test_page_failures_are_repairable_until_max_repairs_failed_rounds(micro):
    m=micro
    async def failing(html,**kwargs):return {'ok':False,'errors':['assertion_text:#value']}
    m['tools'].browser_provider=failing
    gated=await m['invoke']('invstbot_test')
    assert gated['policy_reason']=='submit_structured_requirements_before_coding' and 'repair_rounds' not in gated
    call=await _coded(m,max_repairs=2)
    first=await call('invstbot_test')
    assert first['ok'] is False and 'infra' not in first and first['repair_rounds']=={'policy':0,'acceptance':0,'max_repairs':2}
    assert 'build_stopped' not in first and 'stop' not in _control()
    # The same error code is one policy obligation, including after another tool reports it.
    assert (await call('invstbot_visual_qa'))['repair_rounds']=={'policy':1,'acceptance':0,'max_repairs':2}
    await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready','new_text':'Ready 2'})
    assert (await call('invstbot_test'))['repair_rounds']=={'policy':2,'acceptance':0,'max_repairs':2}
    await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready 2','new_text':'Ready 3'})
    stopped=await call('invstbot_test')
    assert stopped['build_stopped'] and stopped['reason_code']=='MICRO_REPAIR_LIMIT' and stopped['errors']==['assertion_text:#value']
    assert _control()['stop']=={'code':'MICRO_REPAIR_LIMIT','product_error':'self_test_failed','detail':'3>2','tool':'invstbot_test'}
    assert (await call('invstbot_session_state',{'section':'summary'}))['ok'] is False


@pytest.mark.asyncio
async def test_same_model_step_seal_skips_the_slot_just_counted(micro):
    from micro_p1_fixtures import requirements_plan
    plan=requirements_plan()
    for case in plan['acceptance']:
        if case['scenario']=='slow':
            case['checks']=[check for check in case['checks'] if check.get('phase')!='initial']
    m=micro
    call=m['invoke']
    assert (await call('invstbot_plan_requirements',plan,step='plan'))['ok']
    await call('invstbot_write_file',{'path':'index.html','content':HTML},step='round')
    await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)},step='round')
    checked=await call('invstbot_business_acceptance',step='round')
    assert checked['ok'] is False and checked['unverified'] and 'build_stopped' not in checked
    sealed=await call('invstbot_micro_candidate',step='round')
    assert sealed.get('build_stopped') is not True and 'stop' not in _control()
    assert _control()['obligation']['acceptance_repairs']==1
    stopped=await call('invstbot_micro_candidate',step='later')
    assert stopped['build_stopped'] is True and stopped['reason_code']=='MICRO_NO_PROGRESS'
    assert _control()['stop']['product_error']=='generation_no_progress'


@pytest.mark.asyncio
async def test_spent_seal_folds_into_self_test_failed(micro):
    from micro_p1_fixtures import requirements_plan
    m=micro
    m['domain']['micro']['progress']=json.dumps([{'stage':'prepare','limits':MicroResearchLimits(max_repairs=5).to_dict(),'quality':{'vision_mode':'off'}}])
    call=m['invoke']
    assert (await call('invstbot_plan_requirements',requirements_plan()))['ok']
    await call('invstbot_write_file',{'path':'index.html','content':HTML})
    await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    control=_control()
    control['obligation']={'version':1,'policy_repairs':6,'acceptance_repairs':6,'tool_repairs':0,'guards':{}}
    with get_conn() as conn:
        conn.execute('UPDATE invstbot_micro_workspace SET control_json=?',(json.dumps(control),))
    sealed=await call('invstbot_micro_candidate',step='seal')
    assert sealed['build_stopped'] is True and sealed['reason_code']=='MICRO_REPAIR_LIMIT'
    assert _control()['stop']['product_error']=='self_test_failed'


@pytest.mark.asyncio
async def test_same_unverified_obligation_stops_on_the_second_sighting_across_a_restart(micro):
    from micro_p1_fixtures import requirements_plan
    plan=requirements_plan()
    for case in plan['acceptance']:
        if case['scenario']=='slow':
            case['checks']=[check for check in case['checks'] if check.get('phase')!='initial']
    m=micro;call=m['invoke']
    assert (await call('invstbot_plan_requirements',plan))['ok']
    await call('invstbot_write_file',{'path':'index.html','content':HTML})
    await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    first=await call('invstbot_business_acceptance')
    assert first['ok'] is False and first['repair_rounds']['acceptance']==0
    assert any(row['id']=='price_slow' for row in first['unverified'])
    assert 'build_stopped' not in first
    edited=await call('invstbot_edit_file',{'path':'index.html','old_text':'Ready','new_text':'Ready.'})
    assert edited['ok'] is True
    missed=await call('invstbot_edit_file',{'path':'index.html','old_text':'not-present','new_text':'x'})
    assert missed['ok'] is False and 'build_stopped' not in missed
    m['tools']=MicroappTools(m['store'],domain_guard=m['guard'],browser_provider=m['tools'].browser_provider,business_provider=m['tools'].business_provider)
    stopped=await call('invstbot_business_acceptance')
    assert stopped['reason_code']=='MICRO_NO_PROGRESS' and stopped['report_fingerprint']!=first['report_fingerprint']
    assert _control()['stop']['product_error']=='generation_no_progress'
    saved=_control()['obligation']
    assert saved['acceptance_repairs']>=1 and saved['policy_repairs']==0
    assert saved['slots']['acceptance']['repeats']==2 and saved['slots']['tool']['repeats']==1


@pytest.mark.asyncio
async def test_revise_acceptance_fills_a_missing_case_without_counting_a_repair(micro):
    from micro_p1_fixtures import requirements_plan
    plan=requirements_plan()
    slow=next(case for case in plan['acceptance'] if case['scenario']=='slow')
    slow['checks']=[check for check in slow['checks'] if check.get('phase')!='initial']
    m=micro;call=m['invoke']
    assert (await call('invstbot_plan_requirements',plan))['ok']
    await call('invstbot_write_file',{'path':'index.html','content':HTML})
    await call('invstbot_write_file',{'path':'manifest.json','content':json.dumps(MANIFEST)})
    blocked=await call('invstbot_business_acceptance')
    assert any(row['reason']=='slow_loading_assertion_required' for row in blocked['unverified'])
    dropped={**slow,'checks':[{'kind':'text','selector':'#price','text_contains':'加载中','phase':'initial'}]}
    rejected=await call('invstbot_revise_acceptance',{'cases':[dropped]})
    assert rejected['ok'] is False
    added={**slow,'checks':[*slow['checks'],{'kind':'text','selector':'#price','text_contains':'加载中','phase':'initial'}]}
    revised=await call('invstbot_revise_acceptance',{'cases':[added]})
    assert revised['ok'] is True and revised['counts_as_repair'] is False
    assert not any(row['id']=='price_slow' for row in revised['capability_gaps'])
    obligation=_control().get('obligation') or {}
    assert obligation.get('acceptance_repairs',0)==0 and obligation.get('policy_repairs',0)==0
    # The provider is green once the contract gap is gone. The gap itself still blocked the first check.
    assert (await call('invstbot_business_acceptance'))['ok'] is True


@pytest.mark.asyncio
async def test_same_failing_check_on_unchanged_files_warns_then_stops(micro):
    m=micro;outcome={'ok':False,'errors':['horizontal_overflow:360']}
    async def browser(html,**kwargs):return dict(outcome,errors=list(outcome['errors']))
    m['tools'].browser_provider=browser
    call=await _coded(m)
    assert 'advice' not in await call('invstbot_visual_qa') and 'advice' not in await call('invstbot_visual_qa')
    # A passing check resets the repeat counter but not the failed rounds.
    outcome['ok']=True;outcome['errors']=[]
    assert (await call('invstbot_visual_qa'))['ok']
    outcome['ok']=False;outcome['errors']=['horizontal_overflow:360']
    results=[await call('invstbot_visual_qa') for _ in range(5)]
    assert ['advice' in r for r in results]==[False,False,True,True,False]
    assert results[-1]['reason_code']=='MICRO_NO_PROGRESS' and results[-1]['repair_rounds']['policy']==5
    assert results[-1]['repair_rounds']['acceptance']==0
    assert _control()['stop']['product_error']=='generation_no_progress'


@pytest.mark.asyncio
async def test_session_summary_reports_repair_rounds(micro):
    m=micro
    async def failing(html,**kwargs):return {'ok':False,'errors':['loading_did_not_finish']}
    m['tools'].browser_provider=failing
    call=await _coded(m,max_repairs=4)
    await call('invstbot_test')
    summary=json.loads((await call('invstbot_session_state',{'section':'summary'}))['text'])
    assert summary['repair_rounds']=={'policy':0,'acceptance':0,'max_repairs':4}


def _stop_native(e,code='MICRO_BROWSER_INFRA',product='browser_unavailable'):
    with get_conn() as conn:
        row=conn.execute('SELECT control_json FROM invstbot_micro_workspace WHERE root_run_id=?',(e['micro_binding']['root_run_id'],)).fetchone()
        control=decode(row[0]);control['stop']={'code':code,'product_error':product,'detail':'browser_unavailable','tool':'invstbot_test'}
        conn.execute('UPDATE invstbot_micro_workspace SET control_json=? WHERE root_run_id=?',(json.dumps(control),e['micro_binding']['root_run_id']))


@pytest.mark.asyncio
async def test_real_domain_infra_check_stops_gateway_model_and_tool_admission(native_micro,monkeypatch):
    from app.mybot_turn_budget import TurnBudgetExceeded
    e=native_micro;claims,tools,invoke=await native_workspace(e,monkeypatch)
    async def broken(html,**kwargs):return {'ok':False,'errors':['browser_runner_timeout']}
    tools.browser_provider=broken
    assert (await invoke('invstbot_test'))['reason_code']=='MICRO_BROWSER_INFRA'
    _,model=native_policy(e)
    with pytest.raises(TurnBudgetExceeded,match='build stopped'):native_reserve(e,claims,model,'after_stop')
    store=e['gateway'];task=next(t for t in e['micro_ctrl'].snapshot()['tasks'] if t['task_id']=='micro_build')
    call={'action_id':'post_stop','tool_call_id':'post_stop','model_step_id':'later','tool':'invstbot_session_state','schema_version':'1','task_binding':{k:task[k] for k in ('task_id','task_revision','task_state_version')},'arguments':{'section':'files'},'budget_phase':'research','stage':'main'}
    permit=store.issue_permit(claims,{'kind':'tool','request_sha256':digest(call),'call':call},'post_stop_permit')
    with pytest.raises(TurnBudgetExceeded,match='build stopped'):store.accept_call(claims,'tool',{**call,'permit_id':permit['permit_id'],'nonce':permit['nonce']},'gateway')


@pytest.mark.parametrize('outcome',['failed','interrupted'])
@pytest.mark.parametrize('code,product',[('MICRO_BROWSER_INFRA','browser_unavailable'),('MICRO_REPAIR_LIMIT','self_test_failed'),('MICRO_NO_PROGRESS','generation_no_progress')])
def test_control_fails_stopped_build_with_its_code_instead_of_incomplete_or_park(native_micro,outcome,code,product):
    from app import micro_research_store as product_store
    from app.micro_research_state import classify_failure
    from invstbot_api.harness.microapp_store import get_micro_binding
    from test_harness_microapp_lifecycle import close
    from test_harness_engine import worker as make_worker
    e=native_micro;claims,_=native_policy(e)
    asyncio_run=__import__('asyncio').run
    tools=MicroappTools(e['gateway'])
    asyncio_run(tools.execute(claims,{'tool':'invstbot_session_state','arguments':{'section':'summary'},'model_step_id':'seed','action_id':'seed'},{'profile':'microapp_build'},None,{}))
    _stop_native(e,code,product)
    terminal=close(e);terminal['data'].update(outcome=outcome,engine_outcome='error' if outcome=='failed' else 'aborted',stop_reason='budget_exhausted' if outcome=='failed' else 'runtime_restart',candidate=None)
    make_worker(e)._apply_event(terminal)
    with get_conn() as conn:
        binding=get_micro_binding(conn,e['micro_binding']['root_run_id'])
        assert binding['status']=='failed' and binding['error_code']==code
    run=product_store.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    assert run['status']=='failed' and run['error']==product and classify_failure(run['error']).code==product


def test_native_instruction_states_check_order_invalidation_and_repair_cap(native_micro):
    e=native_micro;claims=native_claims(e);store=e['gateway']
    policy=store.get_snapshot(claims,claims['policy_ref'])['body']
    text=store.get_blob(claims,policy['instruction_ref']).decode()
    order=[text.index(name) for name in ('invstbot_test, then invstbot_visual_qa, then invstbot_business_acceptance','invstbot_visual_review_prepare','seal the exact package with invstbot_micro_candidate')]
    assert order==sorted(order)
    assert 'Any file write or edit invalidates every earlier test' in text
    assert 'more than 8 failed rounds' in text and 'Browser infrastructure failures' in text
