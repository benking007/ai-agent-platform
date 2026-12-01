"""Real SQL micro-app admission, isolated actors and private native lifecycle."""
import json
import asyncio
import uuid
from unittest.mock import patch

import pytest

from app import micro_research_store as product
from app.db import get_conn,transaction_scope
from app.mybot_internal import internal_actor,public_bot_predicate
from app.mybot_turn_store import claim_turn
from app.mybot_turn_controller import TurnController
from invstbot_api.harness.microapp_store import MicroAppStore,microapp_schema,guard_micro_domain,get_micro_binding,install_microapp_admission
from invstbot_api.harness.microapp_builder import MicroAppBuilder
from invstbot_api.harness.authority import resolve_execution
from invstbot_api.harness.store import EngineConflict
from invstbot_api.harness.worker import HarnessWorker
from invstbot_api.harness.contracts import utc_millis
from app.time_semantics import utc_now
from test_harness_engine import engine,worker as make_worker
from invstbot_api.agent_gateway.microapp_tools import microapp_schema as workspace_schema


@pytest.fixture
def micro(engine,tmp_path,monkeypatch):
    e=engine
    monkeypatch.setattr(product,'_workspace_base',lambda:tmp_path/'micro')
    with get_conn() as conn:conn.executescript(microapp_schema()+workspace_schema())
    product._ensure()
    app=product.create_app(e['uid'],'Micro test','Build a safe quote panel',e['bid'])
    owner=MicroAppStore()
    with transaction_scope() as conn:
        owner.lock_actor(conn,e['uid'],app['id'])
        run=product.create_run(e['uid'],app['id'],queued_for_control=True)
        binding=owner.admit(conn,user_id=e['uid'],app_id=app['id'],micro_run_id=run['id'],endpoint=e['endpoint'],runtime_pin='1.6.54:test')
    lease=claim_turn(e['uid'],binding['execution_bot_id'],binding['root_run_id'],runtime_backend='agim')
    assert lease
    ctrl=TurnController.from_lease(e['uid'],binding['execution_bot_id'],binding['root_run_id'],lease)
    built=MicroAppBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    return dict(e,app=app,micro_run=run,micro_binding=binding,micro_ctrl=ctrl,micro_prepared=built,domain=owner)


def close(e):
    body=e['micro_prepared']['body']
    return {'v':1,'run_id':body['run_id'],'execution_id':body['execution_id'],'fencing_token':body['fencing_token'],'plan_version':body['plan_version'],
        'event_seq':1,'event_id':body['execution_id']+':1','ts':utc_millis(utc_now()),'type':'execution.closed',
        'data':{'outcome':'candidate','engine_outcome':'success','stop_reason':None,'checkpoint_id':None,'error_code':None,
            'candidate':{'proposed_outcome':'succeeded','answer_revision':1,'answer_text':'Model says green','answer_ref':None,'evidence_refs':[],'unresolved_task_ids':[]}}}


def test_native_prepare_uses_independent_actor_without_blocking_source_chat(micro):
    e=micro;binding=e['micro_binding'];wire=e['micro_prepared']['body']
    assert binding['execution_bot_id']!=e['bid'] and wire['bot_id']==str(binding['execution_bot_id'])
    assert e['ctrl'].assert_active()['phase'] in {'planning','running'}
    with get_conn() as conn:
        assert internal_actor(conn,binding['execution_bot_id'])
        visible=conn.execute('SELECT id FROM mybot WHERE user_id=? AND '+public_bot_predicate(conn),(e['uid'],)).fetchall()
        assert [row['id'] for row in visible]==[e['bid']]
        assert conn.execute('SELECT COUNT(*) FROM micro_research_app').fetchone()[0]==1
        domain=guard_micro_domain(conn,binding['root_run_id'])
        assert domain['active'] and domain['domain_epoch']==1
        assert resolve_execution(conn,wire['execution_id']).active
        snapshots={kind:e['gateway'].snapshot(conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?',(wire[kind+'_ref'],)).fetchone())['body'] for kind in ('input','capabilities','limits')}
        assert snapshots['input']['origin']=='microapp_build' and snapshots['input']['history_seed_ref'] is None
        assert snapshots['capabilities']['profile']=='microapp_build'
        assert snapshots['limits']['active_seconds']==3600 and snapshots['limits']['model_steps']==151
        assert snapshots['limits']['tool_calls']==150*12 and snapshots['limits']['max_children']==0
        assert conn.execute('SELECT COUNT(*) FROM invstbot_engine_public_event').fetchone()[0]==0


@pytest.mark.parametrize('cause',['stop','source_disabled','epoch','deleted','replaced'])
def test_live_domain_authority_rejects_mutated_product_before_new_io(micro,cause):
    e=micro
    with get_conn() as conn:
        if cause=='stop':conn.execute("UPDATE micro_research_run SET status='stopped' WHERE id=?",(e['micro_run']['id'],))
        elif cause=='source_disabled':conn.execute('UPDATE mybot SET enabled=0 WHERE id=?',(e['bid'],))
        elif cause=='epoch':conn.execute('UPDATE micro_research_session SET epoch=epoch+1 WHERE run_id=?',(e['micro_run']['id'],))
        elif cause=='deleted':conn.execute("UPDATE micro_research_app SET deleted_at='now' WHERE id=?",(e['app']['id'],))
        else:conn.execute("UPDATE micro_research_app SET latest_run_id='different' WHERE id=?",(e['app']['id'],))
    with get_conn() as conn:
        assert not resolve_execution(conn,e['micro_prepared']['body']['execution_id']).active
        with pytest.raises(EngineConflict,match='MICRO_DOMAIN_REVOKED'):guard_micro_domain(conn,e['micro_binding']['root_run_id'])


def test_model_stopped_without_tools_continues_instead_of_generation_failed(micro):
    from app.micro_research_harness_core import TURN_WITHOUT_TOOLS
    from test_harness_engine import worker as make_worker
    e=micro
    terminal=close(e)
    terminal['data'].update(outcome='failed',engine_outcome='error',stop_reason='model_stopped',candidate=None)
    make_worker(e)._apply_event(terminal)
    run=product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    assert run['status']=='running' and not run.get('error')
    with get_conn() as conn:
        binding=get_micro_binding(conn,e['micro_binding']['root_run_id'])
        assert binding['error_code'] is None and binding['status']=='running'
        state=json.loads(conn.execute('SELECT state FROM micro_research_session WHERE run_id=?',(e['micro_run']['id'],)).fetchone()[0])
        assert state['pending_silence']==TURN_WITHOUT_TOOLS and state['silence_continuations']==1
        assert conn.execute('SELECT phase FROM mybot_turn_state WHERE run_id=?',(e['micro_binding']['root_run_id'],)).fetchone()[0]=='queued'
        assert conn.execute('SELECT COUNT(*) FROM micro_research_candidate').fetchone()[0]==0
    lease=claim_turn(e['uid'],e['micro_binding']['execution_bot_id'],e['micro_binding']['root_run_id'],runtime_backend='agim')
    assert lease
    ctrl=TurnController.from_lease(e['uid'],e['micro_binding']['execution_bot_id'],e['micro_binding']['root_run_id'],lease)
    prepared=MicroAppBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    with get_conn() as conn:
        body=e['gateway'].snapshot(conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?',(prepared['body']['input_ref'],)).fetchone())['body']
        state=json.loads(conn.execute('SELECT state FROM micro_research_session WHERE run_id=?',(e['micro_run']['id'],)).fetchone()[0])
        checkpoint=conn.execute('SELECT checkpoint_json FROM invstbot_engine_session').fetchone()[0]
    assert TURN_WITHOUT_TOOLS in body['text'] and state['pending_silence'] is None and checkpoint is None
    assert prepared['body']['resume_checkpoint'] is None


def test_recorded_seal_stop_is_not_turned_into_a_silent_continuation(micro):
    from test_harness_engine import worker as make_worker
    e=micro
    with get_conn() as conn:
        conn.execute('INSERT INTO invstbot_micro_workspace(root_run_id,user_id,bot_id,app_id,micro_run_id,domain_epoch,revision,files_json,state_json,reports_json,control_json,candidate_json,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (e['micro_binding']['root_run_id'],e['uid'],e['micro_binding']['execution_bot_id'],e['app']['id'],e['micro_run']['id'],1,1,
             '{}','{}','{}',json.dumps({'stop':{'code':'MICRO_REPAIR_LIMIT','product_error':'self_test_failed','detail':'6>5','tool':'invstbot_micro_candidate'}}),None,'now'))
    terminal=close(e)
    terminal['data'].update(outcome='failed',engine_outcome='error',stop_reason='model_stopped',candidate=None)
    make_worker(e)._apply_event(terminal)
    run=product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    assert run['status']=='failed' and run['error']=='self_test_failed'
    with get_conn() as conn:
        assert conn.execute('SELECT phase FROM mybot_turn_state WHERE run_id=?',(e['micro_binding']['root_run_id'],)).fetchone()[0]=='failed'


def test_silent_steps_stop_at_the_call_allowance(micro):
    from test_harness_engine import worker as make_worker
    e=micro
    allowance=product.run_limits(product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])).max_calls
    with get_conn() as conn:
        row=conn.execute('SELECT state FROM micro_research_session WHERE run_id=?',(e['micro_run']['id'],)).fetchone()
        state=json.loads(row[0])
        state['silence_continuations']=allowance-1
        conn.execute('UPDATE micro_research_session SET state=? WHERE run_id=?',(json.dumps(state),e['micro_run']['id']))
    terminal=close(e)
    terminal['data'].update(outcome='failed',engine_outcome='error',stop_reason='model_stopped',candidate=None)
    make_worker(e)._apply_event(terminal)
    run=product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    assert run['status']=='failed' and run['error']=='generation_budget_exceeded'


def test_native_quality_failure_keeps_files_and_gaps_for_the_next_run(micro):
    from test_gateway_microapp_tools import HTML, MANIFEST
    from test_harness_engine import worker as make_worker
    e=micro
    gaps=[{'id':'price_slow','reason':'slow_loading_assertion_required'}]
    files={'index.html':HTML,'manifest.json':json.dumps(MANIFEST,ensure_ascii=False)}
    reports={'business_acceptance':{'ok':False,'status':'unverified','errors':[],'unverified':gaps}}
    state={'requirements':{'schema_version':1,'goal':'Show local content','functions':[],'data_needs':[],'acceptance':[]}}
    with get_conn() as conn:
        binding=e['micro_binding']
        conn.execute('INSERT INTO invstbot_micro_workspace(root_run_id,user_id,bot_id,app_id,micro_run_id,domain_epoch,revision,files_json,state_json,reports_json,control_json,candidate_json,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (binding['root_run_id'],e['uid'],binding['execution_bot_id'],e['app']['id'],e['micro_run']['id'],1,1,
             json.dumps(files),json.dumps(state),json.dumps(reports),json.dumps({'stop':{'code':'MICRO_REPAIR_LIMIT','product_error':'self_test_failed','detail':'1>0','tool':'invstbot_business_acceptance'}}),None,'now'))
    terminal=close(e)
    terminal['data'].update(outcome='failed',engine_outcome='error',stop_reason='budget_exhausted',candidate=None)
    make_worker(e)._apply_event(terminal)
    run=product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    assert run['status']=='failed' and run['error']=='self_test_failed'
    assert run['self_test']['continuation']['passed'] is False
    assert run['self_test']['continuation']['gaps']==gaps
    assert run['self_test']['continuation']['files']['index.html']==HTML
    with get_conn() as conn:
        binding=get_micro_binding(conn,e['micro_binding']['root_run_id'])
        assert binding['error_code']=='MICRO_REPAIR_LIMIT'
        assert conn.execute('SELECT COUNT(*) FROM micro_research_candidate').fetchone()[0]==0
    with pytest.raises(Exception):
        product.save_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    nxt=product.create_run(e['uid'],e['app']['id'],instruction='补上慢请求断言',base_run_id=e['micro_run']['id'])
    assert nxt['status']=='queued' and nxt['progress'][0]['failure_baseline'] is True
    assert nxt['progress'][0]['gaps']==gaps


def test_model_green_without_platform_sealed_candidate_fails_only_original_micro_run(micro):
    e=micro
    worker=make_worker(e)
    with patch('app.mybot._finish_run',side_effect=AssertionError('must not finalize chat')):
        worker._apply_event(close(e))
    with get_conn() as conn:
        domain=get_micro_binding(conn,e['micro_binding']['root_run_id'])
        assert domain['status']=='failed'
        assert product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])['status']=='failed'
        assert conn.execute('SELECT COUNT(*) FROM invstbot_engine_public_event').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM micro_research_candidate').fetchone()[0]==0
        assert e['ctrl'].assert_active()['phase'] in {'planning','running'}


def test_standalone_app_also_gets_native_actor_and_never_a_second_app(engine,tmp_path,monkeypatch):
    e=engine;monkeypatch.setattr(product,'_workspace_base',lambda:tmp_path/'micro')
    with get_conn() as conn:conn.executescript(microapp_schema())
    app=product.create_app(e['uid'],'Standalone','Build a calculator')
    with transaction_scope() as conn:
        run=product.create_run(e['uid'],app['id'],queued_for_control=True)
        binding=MicroAppStore().admit(conn,user_id=e['uid'],app_id=app['id'],micro_run_id=run['id'],endpoint=e['endpoint'],runtime_pin='1.6.54:test')
    assert binding['source_bot_id'] is None and binding['execution_bot_id']!=e['bid']


def test_api_admission_is_durable_and_never_spawns_a_legacy_generator(engine,tmp_path,monkeypatch):
    from app import service_role
    from app.micro_research import start_generation
    e=engine;monkeypatch.setattr(product,'_workspace_base',lambda:tmp_path/'micro')
    with get_conn() as conn:conn.executescript(microapp_schema())
    app=product.create_app(e['uid'],'API native','Build a calculator')
    monkeypatch.setattr(service_role,'_MICROAPP_ADMISSION_HOOK',None)
    install_microapp_admission(e['settings'],{'INVSTBOT_MICROAPP_HARNESS_ENABLED':'1','INVSTBOT_MICROAPP_USER_IDS':str(e['uid'])})
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','api')
    with patch('app.micro_research_generation.generate_app',side_effect=AssertionError('legacy called')),patch('app.background_tasks.spawn_background_task',side_effect=AssertionError('API spawned work')):
        run=asyncio.run(start_generation(e['uid'],app['id'],actor={'id':e['uid']}))
    assert run['status']=='queued'
    with get_conn() as conn:
        binding=conn.execute('SELECT * FROM invstbot_microapp_run WHERE micro_run_id=?',(run['id'],)).fetchone()
        assert binding['source_bot_id'] is None and binding['domain_epoch']==0
        assert conn.execute('SELECT COUNT(*) FROM invstbot_harness_binding WHERE run_id=?',(binding['root_run_id'],)).fetchone()[0]==0


@pytest.mark.parametrize('attempt_status',['sending','unknown'])
@pytest.mark.parametrize('outcome',['interrupted','failed','suspended'])
def test_interruption_with_unknown_io_parks_until_explicit_same_root_resume(micro,monkeypatch,attempt_status,outcome):
    from app import service_role
    e=micro;binding=e['micro_binding'];wire=e['micro_prepared']['body']
    attempt=dict(http_attempt_id='unknown_micro',user_id=e['uid'],bot_id=binding['execution_bot_id'],run_id=binding['root_run_id'],execution_id=wire['execution_id'],fencing_token=wire['fencing_token'],
        model_step_id='unknown_step',model_call_id='unknown_call',request_sha256='a'*64,model_key='synthetic',budget_phase='research',stage='main',
        requested_input=100,requested_output=100,final_projection_input=0,budget_attempt_id='budget_unknown',reserved_input=100,reserved_output=100,held_points=7,pricing_json='{}',price_version='synthetic',status=attempt_status,created_at='now',updated_at='now')
    with get_conn() as conn:
        conn.execute('INSERT INTO invstbot_model_attempt('+','.join(attempt)+') VALUES('+','.join('?' for _ in attempt)+')',tuple(attempt.values()))
        conn.execute('UPDATE user_point_account SET reserved=7 WHERE user_id=?',(e['uid'],))
    terminal=close(e);terminal['data'].update(outcome=outcome,engine_outcome='error' if outcome=='failed' else 'aborted',stop_reason='runtime_restart' if outcome=='interrupted' else 'tool_outcome_unknown',candidate=None)
    worker=make_worker(e);worker._apply_event(terminal)
    with get_conn() as conn:
        row=guard_micro_domain(conn,binding['root_run_id'],require_active=False)
        assert row['status']=='interrupted' and row['turn']['phase']=='paused'
        assert product.coding_session_resumable(e['uid'],e['app']['id'],e['micro_run']['id'])
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone()[0]==7
    worker.microapp.reconcile()
    assert not any(row['run_id']==binding['root_run_id'] for row in e['store'].agim_candidates())
    monkeypatch.setattr(service_role,'_MICROAPP_ADMISSION_HOOK',None)
    install_microapp_admission(e['settings'],{})  # Rollout off must not strand an admitted run.
    resumed=service_role.admit_microapp({'id':e['uid']},e['app']['id'],run_id=e['micro_run']['id'])
    assert resumed['id']==e['micro_run']['id']
    lease=claim_turn(e['uid'],binding['execution_bot_id'],binding['root_run_id'],runtime_backend='agim')
    ctrl=TurnController.from_lease(e['uid'],binding['execution_bot_id'],binding['root_run_id'],lease)
    prepared=MicroAppBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    assert prepared['body']['execution_id']!=wire['execution_id']
    with get_conn() as conn:
        assert guard_micro_domain(conn,binding['root_run_id'])['domain_epoch']==2
        assert conn.execute('SELECT COUNT(*) FROM micro_research_run').fetchone()[0]==1
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone()[0]==7
        assert conn.execute('SELECT status FROM invstbot_model_attempt').fetchone()[0]==attempt_status


def test_hidden_actor_is_not_a_public_crud_or_chat_resource(micro):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.auth import get_current_user
    from app.mybot import router
    from app.mybot_page_shares import router as shares_router
    e=micro;application=FastAPI();application.include_router(router)
    application.include_router(shares_router)
    application.dependency_overrides[get_current_user]=lambda:{'id':e['uid']}
    with TestClient(application) as client:
        visible=client.get('/api/mybots').json()['bots']
        assert [row['id'] for row in visible]==[e['bid']]
        actor=e['micro_binding']['execution_bot_id']
        assert client.get(f'/api/mybots/{actor}/runs').status_code==404
        assert client.delete(f'/api/mybots/{actor}').status_code==404
        assert client.get(f'/api/mybots/{actor}/page-shares').status_code==404


@pytest.mark.parametrize('source',['version','saved_candidate'])
def test_continue_freezes_existing_version_and_hash_then_rejects_base_replacement(micro,source):
    from app.micro_research_validation import validate_package
    from app.micro_research_tools import MicroWorkspace
    from app.mybot_turn_store import _state,_release
    from test_gateway_microapp_tools import HTML,MANIFEST
    from tests.micro_p1_fixtures import green_report
    e=micro;old=e['micro_binding'];wire=e['micro_prepared']['body']
    package=validate_package({'index.html':HTML,'manifest.json':json.dumps(MANIFEST)})
    with transaction_scope() as conn:
        state=_state(conn,e['uid'],old['execution_bot_id'],old['root_run_id'],locking=True)
        _release(conn,state,'completed','completed')
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(wire['execution_id'],))
        conn.execute('UPDATE invstbot_engine_session SET writer_execution_id=NULL WHERE session_id=?',(wire['session_id'],))
        conn.execute("UPDATE invstbot_microapp_run SET status='passed' WHERE root_run_id=?",(old['root_run_id'],))
        conn.execute('UPDATE micro_research_run SET status=?,artifact_hash=?,self_test=? WHERE id=?',
            ('saved' if source=='version' else 'passed',package['fingerprint'],json.dumps(green_report(package['fingerprint'])),e['micro_run']['id']))
        if source=='version':
            conn.execute('INSERT INTO micro_research_version(id,app_id,version,run_id,html,manifest,artifact_hash,created_at) VALUES(?,?,?,?,?,?,?,?)',
                (uuid.uuid4().hex,e['app']['id'],1,e['micro_run']['id'],HTML,json.dumps(MANIFEST),package['fingerprint'],'now'))
            conn.execute('UPDATE micro_research_app SET latest_version=1 WHERE id=?',(e['app']['id'],))
        else:conn.execute('INSERT INTO micro_research_candidate(run_id,app_id,user_id,html,manifest,artifact_hash,created_at) VALUES(?,?,?,?,?,?,?)',
                (e['micro_run']['id'],e['app']['id'],e['uid'],HTML,json.dumps(MANIFEST),package['fingerprint'],'now'))
        e['domain'].lock_actor(conn,e['uid'],e['app']['id'])
        run=product.create_run(e['uid'],e['app']['id'],instruction='Only change the title',queued_for_control=True,
            **({'base_version':1} if source=='version' else {'base_run_id':e['micro_run']['id']}))
        binding=e['domain'].admit(conn,user_id=e['uid'],app_id=e['app']['id'],micro_run_id=run['id'],endpoint=e['endpoint'],runtime_pin='1.6.54:test')
    lease=claim_turn(e['uid'],binding['execution_bot_id'],binding['root_run_id'],runtime_backend='agim')
    ctrl=TurnController.from_lease(e['uid'],binding['execution_bot_id'],binding['root_run_id'],lease)
    MicroAppBuilder(e['gateway'],e['store']).prepare(ctrl,e['endpoint'],'1.6.54:test')
    if source=='saved_candidate':product.save_run(e['uid'],e['app']['id'],e['micro_run']['id'])
    with get_conn() as conn:
        current=guard_micro_domain(conn,binding['root_run_id'])
        assert current['mode']=='continue' and current['base_version']==(1 if source=='version' else None) and current['base_hash']==package['fingerprint']
        assert current['app_id']==e['app']['id'] and current['execution_bot_id']==old['execution_bot_id']
        assert MicroWorkspace(current['domain_workspace'],run_id=run['id']).read_package()['html']==HTML
        conn.execute('UPDATE micro_research_version SET artifact_hash=? WHERE app_id=? AND version=1',('0'*64,e['app']['id']))
    with get_conn() as conn:
        with pytest.raises(EngineConflict,match='MICRO_DOMAIN_REVOKED'):guard_micro_domain(conn,binding['root_run_id'])


def test_stop_delete_and_late_native_result_never_refund_or_publish_an_app(micro):
    from fastapi import Response
    from app.micro_research import stop
    e=micro;worker=make_worker(e)
    with patch('app.micro_research_billing.refund_generation',side_effect=AssertionError('Native uses provider accounting')):
        stopped=stop(e['app']['id'],e['micro_run']['id'],{'id':e['uid']},Response())['run']
    assert stopped['status']=='stopped' and stopped['billing']['billing_owner']=='model_proxy_attempt_v1'
    worker.microapp.reconcile()
    product.delete_app(e['uid'],e['app']['id'])
    worker._apply_event(close(e))
    with get_conn() as conn:
        assert get_micro_binding(conn,e['micro_binding']['root_run_id'])['status']=='cancelled'
        assert conn.execute('SELECT COUNT(*) FROM micro_research_candidate').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM micro_research_version').fetchone()[0]==0
        assert conn.execute('SELECT COUNT(*) FROM invstbot_engine_public_event').fetchone()[0]==0
        with pytest.raises(EngineConflict,match='CAPABILITY_DENIED'):e['store'].public_stream(conn,e['micro_binding']['root_run_id'])


def test_parked_domain_deadline_still_releases_product_slot_without_refunding_unknowns(micro):
    e=micro;worker=make_worker(e);rid=e['micro_binding']['root_run_id']
    with transaction_scope() as conn:
        row=guard_micro_domain(conn,rid)
        e['domain'].park(conn,row)
        conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id=?",(rid,))
        conn.execute("UPDATE micro_research_session SET deadline='2020-01-01 00:00:00' WHERE run_id=?",(e['micro_run']['id'],))
        conn.execute('UPDATE user_point_account SET reserved=7 WHERE user_id=?',(e['uid'],))
    worker.microapp.reconcile()
    with get_conn() as conn:
        assert get_micro_binding(conn,rid)['status']=='failed'
        assert product.get_run(e['uid'],e['app']['id'],e['micro_run']['id'])['status']=='failed'
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=?',(e['uid'],)).fetchone()[0]==7


def test_pinned_resume_without_a_native_adapter_never_enqueues_legacy_work(micro,monkeypatch):
    from fastapi import HTTPException,Response
    from app import service_role
    from app.micro_research import resume
    e=micro
    with transaction_scope() as conn:e['domain'].park(conn,guard_micro_domain(conn,e['micro_binding']['root_run_id']))
    monkeypatch.setattr(service_role,'_MICROAPP_ADMISSION_HOOK',None)
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','api')
    with patch('app.service_commands.enqueue_micro',side_effect=AssertionError('pinned Native must not become legacy')):
        with pytest.raises(HTTPException) as result:asyncio.run(resume(e['app']['id'],e['micro_run']['id'],{'id':e['uid']},Response()))
    assert result.value.status_code==503


def test_domain_inventory_advances_past_old_parked_roots_and_wraps(micro):
    e=micro
    with transaction_scope() as conn:e['domain'].park(conn,guard_micro_domain(conn,e['micro_binding']['root_run_id']))
    app=product.create_app(e['uid'],'Second app','A second independent request')
    with transaction_scope() as conn:
        run=product.create_run(e['uid'],app['id'],queued_for_control=True)
        second=e['domain'].admit(conn,user_id=e['uid'],app_id=app['id'],micro_run_id=run['id'],endpoint=e['endpoint'],runtime_pin='1.6.54:test')
    first=e['domain'].active(limit=1)[0]
    assert first['root_run_id']==e['micro_binding']['root_run_id']
    assert e['domain'].active(limit=1,after_run_id=first['root_run_id'])[0]['root_run_id']==second['root_run_id']
    assert e['domain'].active(limit=1,after_run_id=second['root_run_id'])[0]['root_run_id']==first['root_run_id']


def test_other_bot_mention_never_matches_an_internal_micro_actor(micro):
    from app.mybot_mentions import list_owned_bots,analyze_mentions,compose_soft_hint
    e=micro;bots=list_owned_bots(e['uid'])
    assert [bot.id for bot in bots]==[e['bid']]
    analysis=analyze_mentions('@其他机器人 帮忙看看',bots,current_bot_id=e['bid'])
    assert analysis.bots and all(item.bot is None and not item.candidates for item in analysis.bots)
    assert 'microapp_' not in compose_soft_hint(analysis)


def test_real_chat_create_and_edit_use_native_admission_and_keep_one_app(engine,tmp_path,monkeypatch):
    from app import service_role
    from app.micro_research_chat import start_from_chat
    from app.mybot_turn_store import _state,_release
    from app.micro_research_validation import validate_package
    from test_gateway_microapp_tools import HTML,MANIFEST
    from tests.micro_p1_fixtures import green_report
    import invstbot_api.harness.microapp_store as domain_module
    e=engine;monkeypatch.setattr(product,'_workspace_base',lambda:tmp_path/'micro')
    with get_conn() as conn:conn.executescript(microapp_schema()+workspace_schema())
    product._ensure()
    monkeypatch.setattr(service_role,'_MICROAPP_ADMISSION_HOOK',None)
    monkeypatch.setattr(domain_module,'_ROLLOUT',(False,frozenset()))
    install_microapp_admission(e['settings'],{'INVSTBOT_MICROAPP_HARNESS_ENABLED':'1','INVSTBOT_MICROAPP_USER_IDS':str(e['uid'])})
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','gateway')
    package=validate_package({'index.html':HTML,'manifest.json':json.dumps(MANIFEST)})
    with patch('app.micro_research_chat._points_gate',return_value={'byok':False}),patch('app.micro_research_generation.generate_app',side_effect=AssertionError('legacy model loop called')),patch('app.background_tasks.spawn_background_task',side_effect=AssertionError('Gateway spawned consumer')):
        created=asyncio.run(start_from_chat(e['uid'],e['bid'],e['rid'],intent='create',app_id=None,prompt='Build a simple panel',title='Native card'))
        duplicate=asyncio.run(start_from_chat(e['uid'],e['bid'],e['rid'],intent='create',app_id=None,prompt='Build a simple panel',title='Native card'))
        assert duplicate['duplicate']
        with transaction_scope() as conn:
            source=conn.execute('SELECT * FROM invstbot_microapp_run WHERE micro_run_id=?',(created['run_id'],)).fetchone()
            _release(conn,_state(conn,e['uid'],source['execution_bot_id'],source['root_run_id'],locking=True),'completed','completed')
            conn.execute("UPDATE invstbot_microapp_run SET status='passed' WHERE micro_run_id=?",(created['run_id'],))
            conn.execute("UPDATE micro_research_run SET status='passed',artifact_hash=?,self_test=? WHERE id=?",(package['fingerprint'],json.dumps(green_report(package['fingerprint'])),created['run_id']))
            conn.execute('INSERT INTO micro_research_candidate(run_id,app_id,user_id,html,manifest,artifact_hash,created_at) VALUES(?,?,?,?,?,?,?)',
                (created['run_id'],created['app_id'],e['uid'],HTML,json.dumps(MANIFEST),package['fingerprint'],'now'))
        edited=asyncio.run(start_from_chat(e['uid'],e['bid'],e['rid'],intent='edit',app_id=created['app_id'],prompt='Only change the title'))
    assert created['billing_owner']==edited['billing_owner']=='model_proxy_attempt_v1'
    assert created['app_id']==edited['app_id'] and created['run_id']!=edited['run_id']
    with get_conn() as conn:
        assert conn.execute('SELECT COUNT(*) FROM micro_research_app').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM invstbot_microapp_actor').fetchone()[0]==1
        assert conn.execute('SELECT COUNT(*) FROM invstbot_microapp_run').fetchone()[0]==2
        cards=conn.execute('SELECT bot_id,chat_run_id,app_id,intent FROM micro_research_chat_card ORDER BY created_at').fetchall()
        assert len(cards)==2 and [row['intent'] for row in cards]==['create','edit']
        assert all(row['bot_id']==e['bid'] and row['chat_run_id']==e['rid'] and row['app_id']==created['app_id'] for row in cards)
        edit=conn.execute('SELECT * FROM invstbot_microapp_run WHERE micro_run_id=?',(edited['run_id'],)).fetchone()
        assert edit['mode']=='continue' and edit['base_run_id']==created['run_id'] and edit['base_hash']==package['fingerprint']


_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)
_JPEG = b"\xff\xd8\xff\xd9"
_WEBP = b"RIFF\x00\x00\x00\x00WEBP"
_GIF = b"GIF89a\x01\x00\x01\x00"
_REFERENCE_FILES = (
    ("参考.png", "image/png", _PNG),
    ("参考.jpg", "image/jpeg", _JPEG),
    ("参考.webp", "image/webp", _WEBP),
    ("参考.gif", "image/gif", _GIF),
)


def _flag_images(enabled):
    with get_conn() as conn:
        selected = conn.execute("SELECT selected_key FROM mybot_model_pref WHERE id=1").fetchone()
        key = selected["selected_key"]
        if key == "vision" and not enabled:
            raise AssertionError("vision catalog key cannot turn images off")
        conn.execute("UPDATE model SET extra_config=? WHERE `key`=?", (json.dumps({"supports_images": enabled, "context_tokens": 128000}), key))


def _prepare_reference_build(e, tmp_path, monkeypatch, *, supports_images):
    monkeypatch.setattr(product, "_workspace_base", lambda: tmp_path / "micro-images")
    with get_conn() as conn:
        conn.executescript(microapp_schema() + workspace_schema())
    product._ensure()
    _flag_images(supports_images)
    from app.mybot_library import store_upload
    attachments, raws = [], {}
    for name, mime, raw in _REFERENCE_FILES:
        item = store_upload(e["uid"], e["bid"], name, mime, raw)
        attachments.append({"id": item["file_id"], "kind": "image", "name": name})
        raws[name] = raw
    app = product.create_app(e["uid"], "Micro images", "Build from the pictures", e["bid"])
    owner = MicroAppStore()
    with transaction_scope() as conn:
        owner.lock_actor(conn, e["uid"], app["id"])
        run = product.create_run(e["uid"], app["id"], "按参考图做", queued_for_control=True, attachments=attachments)
        binding = owner.admit(conn, user_id=e["uid"], app_id=app["id"], micro_run_id=run["id"], endpoint=e["endpoint"], runtime_pin="1.6.54:test")
    lease = claim_turn(e["uid"], binding["execution_bot_id"], binding["root_run_id"], runtime_backend="agim")
    ctrl = TurnController.from_lease(e["uid"], binding["execution_bot_id"], binding["root_run_id"], lease)
    built = MicroAppBuilder(e["gateway"], e["store"]).prepare(ctrl, e["endpoint"], "1.6.54:test")
    return dict(e, app=app, micro_run=run, micro_binding=binding, micro_ctrl=ctrl, micro_prepared=built, raws=raws, attachments=attachments)


def _input_body(env):
    body = env["micro_prepared"]["body"]
    return env["gateway"].control_read_snapshot(env["uid"], env["micro_ctrl"].bot_id, env["micro_ctrl"].run_id, body["execution_id"], body["input_ref"])["body"]


def _provider_request(env, messages):
    import hashlib
    from invstbot_api.agent_gateway.contract import canonical
    from invstbot_api.agent_gateway.model_proxy import ModelProxy
    claims = {key: env["micro_prepared"]["body"][key] for key in (
        "user_id", "bot_id", "run_id", "execution_id", "session_id", "execution_owner", "fencing_token",
        "goal_revision", "plan_version", "capabilities_ref", "policy_ref", "limits_ref")}
    store = env["gateway"]
    model_ref = env["micro_prepared"]["body"]["model_binding_ref"]
    value = {"session_id": claims["session_id"], "session_revision": 0, "checkpoint_id": None, "model_binding_ref": model_ref,
             "evidence_refs": [], "request": {"messages": messages, "max_tokens": 100, "stream": True}}
    projection = json.loads(json.dumps(value))
    def put(packet, key):
        raw = canonical(packet)
        return store.put_blob(claims, "model_payload", raw, hashlib.sha256(raw).hexdigest(), key)
    task = next(item for item in env["micro_ctrl"].snapshot()["tasks"] if item["task_id"] == "micro_build")
    nonce = uuid.uuid4().hex
    call = {"model_step_id": "coding", "model_call_id": "coding_" + nonce, "model_binding_ref": model_ref,
            "budget_phase": "research", "stage": "main", "task_binding": {key: task[key] for key in ("task_id", "task_revision", "task_state_version")},
            "payload_ref": put(value, "coding_" + nonce), "final_projection_ref": put(projection, "projection_" + nonce),
            "protocol": "openai_chat", "stream": True}
    return ModelProxy(store).preflight(claims, call)[3], claims


def test_native_reference_png_jpeg_webp_are_in_the_model_request(engine, tmp_path, monkeypatch):
    import base64
    from invstbot_api.agent_gateway.contract import GatewayError
    env = _prepare_reference_build(engine, tmp_path, monkeypatch, supports_images=True)
    body = env["micro_prepared"]["body"]
    model = env["gateway"].control_read_snapshot(env["uid"], env["micro_ctrl"].bot_id, env["micro_ctrl"].run_id, body["execution_id"], body["model_binding_ref"])["body"]
    assert model["supports_images"] is True
    entered = _input_body(env)
    refs = entered["attachment_refs"]
    assert [item["mime"] for item in refs] == ["image/png", "image/jpeg", "image/webp"]
    assert all(item["kind"] == "image" and item["content_ref"] is None for item in refs)
    for item, name in zip(refs, ("参考.png", "参考.jpg", "参考.webp")):
        assert env["gateway"].read_owned_blob(env["uid"], env["micro_ctrl"].bot_id, env["micro_ctrl"].run_id, body["execution_id"], item["original_ref"]) == env["raws"][name]
    assert "参考.gif" not in json.dumps(refs, ensure_ascii=False)
    from app import config
    assert str(config.UPLOAD_DIR) not in entered["text"] and "data:image" not in entered["text"]
    gif_notice = "这些 GIF 参考图没有交给模型：参考.gif。"
    assert gif_notice in entered["text"]
    progress = product.get_run(env["uid"], env["app"]["id"], env["micro_run"]["id"])["progress"]
    assert progress[0]["stage"] == "prepare"
    assert [item["name"] for item in progress[0]["attachments"]] == ["参考.png", "参考.jpg", "参考.webp", "参考.gif"]
    assert progress[-1] == {"stage": "reference_images", "message": gif_notice}
    parts = [{"type": "text", "text": entered["text"]}]
    parts.extend({"type": "image_blob", "blob": item["original_ref"]} for item in refs)
    rendered, claims = _provider_request(env, [{"role": "user", "content": parts}])
    urls = [part["image_url"]["url"] for part in rendered["messages"][0]["content"] if part["type"] == "image_url"]
    assert urls == [
        "data:image/png;base64," + base64.b64encode(env["raws"]["参考.png"]).decode(),
        "data:image/jpeg;base64," + base64.b64encode(env["raws"]["参考.jpg"]).decode(),
        "data:image/webp;base64," + base64.b64encode(env["raws"]["参考.webp"]).decode(),
    ]
    assert base64.b64encode(env["raws"]["参考.gif"]).decode() not in json.dumps(rendered)
    assert gif_notice in rendered["messages"][0]["content"][0]["text"]
    stray = env["gateway"].publish_blob(int(claims["user_id"]), int(claims["bot_id"]), int(claims["run_id"]), "artifact", env["raws"]["参考.png"])
    env["gateway"].grant_ref(claims["execution_id"], stray["object_id"], "blob")
    foreign = [{"role": "user", "content": [{"type": "text", "text": "unrelated"}, {"type": "image_blob", "blob": stray}]}]
    with pytest.raises(GatewayError, match="CAPABILITY_DENIED"):
        _provider_request(env, foreign)


def test_native_reference_images_are_disclosed_when_the_model_cannot_view_them(engine, tmp_path, monkeypatch):
    env = _prepare_reference_build(engine, tmp_path, monkeypatch, supports_images=False)
    body = env["micro_prepared"]["body"]
    model = env["gateway"].control_read_snapshot(env["uid"], env["micro_ctrl"].bot_id, env["micro_ctrl"].run_id, body["execution_id"], body["model_binding_ref"])["body"]
    assert model["supports_images"] is False
    entered = _input_body(env)
    assert entered["attachment_refs"] == []
    notice = "当前模型看不到图片，这些参考图没有交给模型：参考.png、参考.jpg、参考.webp、参考.gif。"
    assert notice in entered["text"]
    assert "data:image" not in entered["text"]
    progress = product.get_run(env["uid"], env["app"]["id"], env["micro_run"]["id"])["progress"]
    assert [item["name"] for item in progress[0]["attachments"]] == ["参考.png", "参考.jpg", "参考.webp", "参考.gif"]
    assert progress[-1] == {"stage": "reference_images", "message": notice}
    rendered, _claims = _provider_request(env, [{"role": "user", "content": entered["text"]}])
    assert rendered["messages"] == [{"role": "user", "content": entered["text"]}]
    assert "image_url" not in json.dumps(rendered)
