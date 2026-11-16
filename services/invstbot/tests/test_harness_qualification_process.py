"""Real localhost processes, generated TLS, synthetic provider; no paid models."""
import asyncio
import json
import os
import time
from pathlib import Path

import httpx
import pytest

from app.db import get_conn
from harness_qualification_lab import HarnessLab


pytestmark = pytest.mark.skipif(not os.environ.get('AGIM_RUNTIME_DIR'), reason='explicit native build required')


@pytest.mark.parametrize('component', ['api0', 'control', 'gateway', 'native'])
def test_killed_component_never_replays_sent_unknown_request(tmp_path, monkeypatch, component):
    lab = HarnessLab(tmp_path, monkeypatch)
    async def run():
        try:
            await lab.launch()
            async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
                response = await client.post(lab.urls[0]+f'/api/mybots/{lab.bots[0]}/messages', json={'text': '[lab-hold] 请核对当前时间', 'client_request_id': 'held-request'})
                assert response.status_code == 202, response.text
                rid = response.json()['run_id']
                await lab.wait(lambda: lab.sent(rid))
                before = lab.rows('SELECT execution_id FROM invstbot_harness_binding WHERE run_id=?', (rid,))[0]['execution_id']
                lab.stop(component, kill=True)
                if component == 'gateway':
                    # Deterministically advance only the killed worker's expired
                    # claim, never a live lease or execution authorization.
                    with get_conn() as conn: conn.execute("UPDATE invstbot_gateway_call SET lease_epoch=0 WHERE run_id=? AND status IN ('accepted','running')", (rid,))
                lab.start(component)
                await lab.ready()
                if component in {'native', 'gateway'}:
                    await lab.wait(lambda: lab.rows("SELECT run_id FROM mybot_turn_state WHERE run_id=? AND phase='paused'", (rid,)), seconds=35)
                    await lab.wait(lambda: lab.rows("SELECT http_attempt_id FROM invstbot_model_attempt WHERE run_id=? AND status='unknown'", (rid,)), seconds=35)
                else:
                    # API and Control restart must leave the independent Native
                    # execution intact, without a second provider attempt.
                    await asyncio.sleep(1.5)
                    assert lab.rows('SELECT execution_id FROM invstbot_harness_binding WHERE run_id=?', (rid,))[0]['execution_id'] == before
                    stopped = await client.post(lab.urls[1]+f'/api/mybots/{lab.bots[0]}/runs/{rid}/control', json={'action':'cancel','expected_plan_version':1,'client_request_id':'stop-after-restart'})
                    assert stopped.status_code == 200, stopped.text
                    await lab.wait(lambda: lab.rows("SELECT http_attempt_id FROM invstbot_model_attempt WHERE run_id=? AND status='unknown'", (rid,)))
                await asyncio.sleep(.4)
                assert len(lab.sent(rid)) == 1
                attempts = lab.rows('SELECT status,held_points FROM invstbot_model_attempt WHERE run_id=?', (rid,))
                assert len(attempts) == 1 and attempts[0]['status'] == 'unknown' and attempts[0]['held_points'] > 0
                account = lab.rows('SELECT balance,reserved FROM user_point_account WHERE user_id=?', (lab.uid,))[0]
                assert account['balance'] == 1000000 and account['reserved'] >= attempts[0]['held_points']
                health = await client.get(lab.urls[1]+'/api/health')
                assert health.status_code == 200
                lab.report('kill-'+component, provider_sends=1, unknown_attempts=1, charged_points=0,
                    reserved_points=account['reserved'], execution_count=len(lab.rows('SELECT execution_id FROM invstbot_harness_binding WHERE run_id=?', (rid,))))
        finally: await lab.close()
    asyncio.run(run())


def test_two_api_replicas_control_owner_sse_load_and_idempotent_submit(tmp_path, monkeypatch):
    lab = HarnessLab(tmp_path, monkeypatch)
    async def run():
        health_times, stream_results, run_ids = [], [], []
        peak_roots = 0; peak_rss_kib = 0; running = True; accepted_at = {}
        try:
            await lab.launch()
            async with httpx.AsyncClient(trust_env=False, timeout=20, limits=httpx.Limits(max_connections=64)) as client:
                async def health():
                    nonlocal peak_roots, peak_rss_kib
                    while running:
                        for url in lab.urls:
                            started = time.perf_counter(); response = await client.get(url+'/api/health')
                            assert response.status_code == 200 and response.headers['content-type'].startswith('application/json')
                            health_times.append((time.perf_counter()-started)*1000)
                        active = lab.rows("SELECT COUNT(*) AS n FROM invstbot_harness_binding WHERE status IN ('accepted','running')")[0]['n']
                        peak_roots = max(peak_roots, active)
                        peak_rss_kib = max(peak_rss_kib, await asyncio.to_thread(lab.resident_kib))
                        await asyncio.sleep(.05)
                async def submit(index):
                    body = {'text':'请核对当前时间','client_request_id':'load-'+str(index)}
                    path = f'/api/mybots/{lab.bots[index % len(lab.bots)]}/messages'
                    # A real duplicate request hits a different API process.
                    responses = await asyncio.gather(*(client.post(url+path, json=body) for url in lab.urls))
                    assert all(r.status_code == 202 for r in responses), [r.text for r in responses]
                    ids = {r.json()['run_id'] for r in responses}; assert len(ids) == 1
                    rid = ids.pop(); accepted_at[rid] = time.monotonic()
                    return index, rid
                async def stream(index, rid, replica):
                    path = f'/api/mybots/{lab.bots[index % len(lab.bots)]}/runs/{rid}/stream'
                    async with client.stream('GET', lab.urls[replica]+path) as response:
                        assert response.status_code == 200
                        payload = ''
                        async for line in response.aiter_lines():
                            payload += line + '\n'
                            if '"kind":"done"' in line.replace(' ', '') or '"type":"done"' in line.replace(' ', ''): break
                    stream_results.append(payload)
                    return time.monotonic()-accepted_at[rid]
                probe = asyncio.create_task(health())
                try:
                    runs = await asyncio.gather(*(submit(i) for i in range(8)))
                    run_ids[:] = [rid for _, rid in runs]
                    latencies = await asyncio.wait_for(asyncio.gather(*(stream(i, rid, replica) for i, rid in runs for replica in (0, 1))), 45)
                    await lab.wait(lambda: len(lab.rows("SELECT id FROM mybot_run WHERE status='succeeded'")) == 8)
                finally:
                    running = False; await probe
                assert len(set(run_ids)) == 8 and len(stream_results) == 16
                assert 1 <= peak_roots <= 2
                assert len(lab.rows('SELECT id FROM mybot_run')) == 8
                attempts = lab.rows('SELECT status,COUNT(*) AS n FROM invstbot_model_attempt GROUP BY status')
                assert attempts == [{'status':'settled','n':32}], attempts
                assert len(lab.rows("SELECT call_key FROM invstbot_gateway_call WHERE kind='tool'")) == 8
                account = lab.rows('SELECT balance,reserved FROM user_point_account WHERE user_id=?', (lab.uid,))[0]
                assert account['reserved'] == 0 and 0 < account['balance'] < 1000000
                for payload in stream_results:
                    assert '本轮任务已完成' in payload and 'reasoning_content' not in payload
                ordered = sorted(health_times); p95 = ordered[max(0, int(len(ordered)*.95)-1)]
                assert len(health_times) >= 10 and p95 < 500, {'samples':len(health_times),'p95_ms':p95}
                lab.report('replica-sse-load', user_requests=8, submitted_http_requests=16, api_replicas=2, sse_readers=16,
                    peak_roots=peak_roots, settled_attempts=32, tool_executions=8, health_samples=len(health_times),
                    health_p95_ms=round(p95,3), run_duration_p95_seconds=round(sorted(latencies)[int(len(latencies)*.95)-1],3),
                    charged_points=1000000-account['balance'], reserved_points=account['reserved'],
                    peak_service_rss_kib=peak_rss_kib,
                    thresholds={'health_p95_ms':500,'max_active_roots':2,'duplicate_provider_calls':0,'unsettled_points_at_success':0},
                    scope='local harness control with real product API; not the full scheduler/IM service profile')
        finally: await lab.close()
    asyncio.run(run())


def test_database_readiness_fails_fast_without_blocking_liveness(tmp_path, monkeypatch):
    lab = HarnessLab(tmp_path, monkeypatch)
    async def run():
        offline = lab.root/'lab.offline'; database = lab.root/'lab.db'
        try:
            await lab.launch()
            # Only idle public API replicas remain; no connection writes into
            # a displaced SQLite inode. The original database is restored below.
            for name in ('control', 'gateway', 'native'): lab.stop(name)
            database.rename(offline); database.mkdir()
            async with httpx.AsyncClient(trust_env=False, timeout=2) as client:
                async def down():
                    for _ in range(80):
                        response = await client.get(lab.urls[0]+'/api/health/ready')
                        if response.status_code == 503: return response
                        await asyncio.sleep(.05)
                    raise AssertionError('readiness stayed healthy after backing database failed')
                response = await down()
                assert response.json()['database'] == 'unavailable'
                times=[]
                for _ in range(20):
                    started=time.perf_counter(); failed=await client.get(lab.urls[0]+'/api/health/ready')
                    assert failed.status_code == 503
                    live=await client.get(lab.urls[0]+'/api/health'); assert live.status_code == 200
                    times.append((time.perf_counter()-started)*1000)
                database.rmdir(); offline.rename(database)
                for _ in range(80):
                    recovered = await client.get(lab.urls[0]+'/api/health/ready')
                    if recovered.status_code == 200: break
                    await asyncio.sleep(.05)
                assert recovered.status_code == 200
                p95=sorted(times)[int(len(times)*.95)-1]
                assert p95 < 500
                lab.report('database-readiness', outage_ready_status=503, outage_live_status=200, recovery_status=200,
                    cached_probe_requests=20, paired_probe_p95_ms=round(p95,3), source='actual read-only SQLite failure; no production DB')
        finally:
            if offline.exists():
                if database.is_dir(): database.rmdir()
                offline.rename(database)
            await lab.close()
    asyncio.run(run())


def test_native_retirement_sql_gc_and_new_user_generation(tmp_path, monkeypatch):
    from datetime import timedelta
    from app.time_semantics import utc_now, format_utc_storage
    lab = HarnessLab(tmp_path, monkeypatch)
    async def run():
        try:
            await lab.launch()
            async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                body={'text':'请核对当前时间','client_request_id':'before-retirement'}
                admitted=await client.post(lab.urls[0]+f'/api/mybots/{lab.bots[0]}/messages',json=body)
                assert admitted.status_code==202, admitted.text
                rid=admitted.json()['run_id']
                await lab.wait(lambda:lab.rows("SELECT id FROM mybot_run WHERE id=? AND status='succeeded'",(rid,)))
                binding=lab.rows('SELECT * FROM invstbot_harness_binding WHERE run_id=?',(rid,))[0]
                await lab.wait(lambda:lab.rows("SELECT message_id FROM invstbot_engine_delivery WHERE execution_id=? AND kind='ack' AND status='acked' AND json_extract(payload_json,'$.acked_seq')>=?",(binding['execution_id'],binding['event_seq'])))
                await lab.wait(lambda:not lab.rows("SELECT message_id FROM invstbot_engine_delivery WHERE execution_id=? AND status!='acked'",(binding['execution_id'],)))
                old_answer=lab.rows('SELECT answer FROM mybot_run WHERE id=?',(rid,))[0]['answer']
                before_account=lab.rows('SELECT balance,reserved FROM user_point_account WHERE user_id=?',(lab.uid,))[0]
                lab.stop('control')
                old=format_utc_storage(utc_now()-timedelta(days=45))
                with get_conn() as conn:
                    conn.execute('UPDATE mybot_turn_state SET updated_at=? WHERE run_id=?',(old,rid))
                    conn.execute('UPDATE mybot_run SET finished_at=? WHERE id=?',(old,rid))
                    conn.execute('UPDATE invstbot_harness_binding SET updated_at=? WHERE run_id=?',(old,rid))
                    conn.execute('UPDATE invstbot_engine_session SET updated_at=? WHERE session_id=?',(old,binding['session_id']))
                lab.env.update(INVSTBOT_RETENTION_ENABLED='1',INVSTBOT_RETENTION_DAYS='30',INVSTBOT_RETENTION_INTERVAL_SECONDS='10')
                lab.start('control')
                await lab.wait(lambda:lab.rows("SELECT session_id FROM invstbot_retention_session WHERE session_id=? AND status='retired'",(binding['session_id'],)),seconds=30)
                await lab.wait(lambda:lab.rows("SELECT target_id FROM invstbot_retention_tombstone WHERE run_id=? AND target_type='object'",(rid,)),seconds=20)
                from invstbot_api.harness.client import HarnessTransportError
                with pytest.raises(HarnessTransportError) as error: await lab.client.snapshot(binding['execution_id'])
                assert error.value.status==410 and error.value.code=='SESSION_RETIRED'
                assert lab.rows('SELECT answer FROM mybot_run WHERE id=?',(rid,))[0]['answer']==old_answer
                assert lab.rows('SELECT balance,reserved FROM user_point_account WHERE user_id=?',(lab.uid,))[0]==before_account
                assert len(lab.rows('SELECT http_attempt_id FROM invstbot_model_attempt WHERE run_id=?',(rid,)))==4
                second=await client.post(lab.urls[1]+f'/api/mybots/{lab.bots[0]}/messages',json={'text':'请核对当前时间','client_request_id':'after-retirement'})
                assert second.status_code==202,second.text
                rid2=second.json()['run_id']
                await lab.wait(lambda:lab.rows("SELECT id FROM mybot_run WHERE id=? AND status='succeeded'",(rid2,)))
                new=lab.rows('SELECT * FROM invstbot_harness_binding WHERE run_id=?',(rid2,))[0]
                assert new['session_id']!=binding['session_id']
                assert lab.rows('SELECT balance,reserved FROM user_point_account WHERE user_id=?',(lab.uid,))[0]['reserved']==0
                purged=lab.rows('SELECT target_type,COUNT(*) AS n,SUM(bytes_count) AS b FROM invstbot_retention_tombstone GROUP BY target_type')
                lab.report('retire-and-new-generation', original_attempts=4, original_bill_unchanged=True, original_answer_retained=True,
                    retired_read_status=410, new_generation=True, reclaimed=purged)
        finally: await lab.close()
    asyncio.run(run())
