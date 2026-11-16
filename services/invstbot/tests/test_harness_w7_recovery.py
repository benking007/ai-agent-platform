"""A complete checkpoint cannot prove a model/tool request was not sent."""
import json
import pytest
from app.db import get_conn
from app.mybot_turn_store import control_turn
from invstbot_api.harness.io_state import has_unresolved_io
from test_harness_engine import engine, worker, closed


@pytest.mark.parametrize('outcome', ['interrupted', 'failed', 'suspended'])
@pytest.mark.parametrize('io_status', ['sending', 'unknown', 'accepted', 'running', 'recovering', 'uncertain'])
def test_unknown_io_never_automatically_replays_a_complete_checkpoint(engine, outcome, io_status):
    e = engine; wire = e['prepared']['body']
    with get_conn() as conn:
        conn.execute('UPDATE invstbot_engine_session SET checkpoint_json=?,session_revision=1 WHERE session_id=?',
            (json.dumps({'checkpoint_id': 'before-send', 'session_revision': 1, 'sha256': 'a'*64}), wire['session_id']))
        if io_status in {'sending', 'unknown'}:
            row = dict(http_attempt_id='uncertain_attempt', user_id=e['uid'], bot_id=e['bid'], run_id=e['rid'], execution_id=wire['execution_id'], fencing_token=wire['fencing_token'],
                model_step_id='uncertain_step', model_call_id='uncertain_call', request_sha256='a'*64, model_key='synthetic', budget_phase='research', stage='main',
                requested_input=100, requested_output=100, final_projection_input=0, budget_attempt_id='budget_uncertain', reserved_input=100, reserved_output=100,
                held_points=7, pricing_json='{}', price_version='synthetic', status=io_status, created_at='now', updated_at='now')
            conn.execute('INSERT INTO invstbot_model_attempt('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')', tuple(row.values()))
        else:
            row = dict(call_key='tool_uncertain', kind='tool', action_id='uncertain_action', user_id=e['uid'], bot_id=e['bid'], run_id=e['rid'], execution_id=wire['execution_id'],
                fencing_token=wire['fencing_token'], request_hash='a'*64, descriptor_json='{}', status=io_status, receipt_json=None, context_json='{}', worker_owner='old', lease_epoch=0, created_at='now', updated_at='now')
            conn.execute('INSERT INTO invstbot_gateway_call('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')', tuple(row.values()))
        conn.execute('UPDATE user_point_account SET reserved=7 WHERE user_id=?', (e['uid'],))
        assert has_unresolved_io(conn, e['rid'])
    event = closed(e)
    event['data'].update(outcome=outcome, engine_outcome='error' if outcome == 'failed' else 'aborted', candidate=None, stop_reason='runtime_restart')
    worker(e)._apply_event(event)
    with get_conn() as conn:
        state = conn.execute('SELECT phase FROM mybot_turn_state WHERE run_id=?', (e['rid'],)).fetchone()
        assert state['phase'] == 'paused'
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=?', (e['uid'],)).fetchone()[0] == 7
        assert conn.execute('SELECT COUNT(*) FROM invstbot_harness_binding WHERE run_id=?', (e['rid'],)).fetchone()[0] == 1
    assert not e['store'].agim_candidates()
    control_turn(e['uid'], e['bid'], e['rid'], action='resume', expected_plan_version=1, client_request_id='explicit-owner-resume')
    assert [row['run_id'] for row in e['store'].agim_candidates()] == [e['rid']]
    with get_conn() as conn:
        assert conn.execute('SELECT reserved FROM user_point_account WHERE user_id=?', (e['uid'],)).fetchone()[0] == 7


@pytest.mark.asyncio
async def test_restarted_pool_is_rechecked_before_a_new_create(engine):
    import httpx
    from invstbot_api.harness.client import HarnessTransportError
    from dataclasses import replace
    e=engine; w=worker(e); name=w.settings.primary_pool; client=w.clients[name]; calls=[]
    client.endpoint=replace(client.endpoint,build_sha='a'*40)
    packet={'protocol_versions':[1], 'runtime_version':e['endpoint'].runtime_version, 'build_sha':'a'*40,
        'features':['replay','ack','snapshot','proxy-model','fenced-tools','session-cas'], 'model_protocols':['openai_chat']}
    def remote(request):
        calls.append(request.url.path)
        return httpx.Response(200,json={**packet,'build_sha':packet['build_sha'] if len(calls)==1 else '0'*40})
    await client.http.aclose()
    client.http=httpx.AsyncClient(transport=httpx.MockTransport(remote),base_url=e['endpoint'].base_url)
    try:
        await w._check_pool(name,client)
        await w.deliver_once()
        assert calls==['/internal/harness/v1/capabilities']*2
        assert w.pool_failures[name]=='PROTOCOL_UNSUPPORTED'
        assert e['store'].execution_context(e['prepared']['body']['execution_id'])['binding']['status']=='quarantined'
    finally: await w.aclose()


@pytest.mark.asyncio
async def test_slow_retirement_never_blocks_live_dispatch(engine):
    import asyncio
    from dataclasses import replace
    from unittest.mock import AsyncMock
    e=engine; w=worker(e)
    w.settings=replace(w.settings,poll_seconds=.1)
    w.retention.policy=replace(w.retention.policy,enabled=True,interval_seconds=10)
    started=asyncio.Event(); dispatched=asyncio.Event(); block=asyncio.Event(); count=0
    async def retire(): started.set(); await block.wait()
    async def dispatch():
        nonlocal count
        count+=1
        if count>=3: dispatched.set()
    w.retention_once=retire; w.reconcile_once=AsyncMock(); w.deliver_once=dispatch
    task=asyncio.create_task(w.run_forever())
    try:
        await asyncio.wait_for(started.wait(),2)
        await asyncio.wait_for(dispatched.wait(),2)
        assert not block.is_set() and count>=3
    finally:
        task.cancel(); await asyncio.gather(task,return_exceptions=True); await w.aclose()
