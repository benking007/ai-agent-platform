"""Operational acceptance: restart, leases, retries, dependencies and real child cancellation."""
import json
from pathlib import Path
import sys
import threading
import time

import pytest

from runtime.controller import Controller, read_manifest, run_json


def job(name="one", **kwargs):
    return {"id": name, "service": "findata", "products": [7], "interval_seconds": 10, "ttl_seconds": 30,
            "timeout_seconds": 2, "command": [sys.executable, "-c", "pass"], "depends_on": [], "universe": "global", **kwargs}


def report(**kwargs):
    return {"status": "ready", "complete": True, "row_count": 2, "coverage_start": "2026-01-01",
            "coverage_end": "2026-01-31", "source": "official", "method_version": "v1", **kwargs}


def test_restart_expiry_and_stale_fencing(tmp_path):
    clock = [1000.0]
    one = job()
    c = Controller(tmp_path / "ledger.db", [one], {"findata": tmp_path}, clock=lambda: clock[0],
                   runner=lambda *_: report())
    c.sync(one)
    claim = c.claim()
    assert c.claim() is None
    assert c.snapshot()["products"]["api-007"]["status"] == "not_ready"
    clock[0] += 33  # expired lease can be resumed by a new process
    restarted = Controller(c.database, [one], c.roots, clock=lambda: clock[0], runner=c.runner)
    replacement = restarted.claim()
    assert replacement and replacement["lease"] != claim["lease"]
    c.execute(claim)  # late old result must not win the lease
    assert restarted.snapshot()["status"] == "not_ready"
    restarted.execute(replacement)
    assert restarted.snapshot()["status"] == "ready"
    clock[0] += 31
    assert restarted.snapshot()["status"] == "not_ready"


def test_failed_refresh_does_not_bless_old_data_or_bill_as_success(tmp_path):
    clock = [1000.0]
    outputs = [report(), report(complete=False), report(row_count=0), report(row_count=0, verified_empty=True)]
    one = job()
    c = Controller(tmp_path / "state.db", [one], {"findata": tmp_path}, clock=lambda: clock[0], runner=lambda *_: outputs.pop(0))
    c.sync(one)
    for expected in ("ready", "not_ready", "not_ready", "ready"):
        c.tick()
        assert c.snapshot()["status"] == expected
        clock[0] += 20


def test_large_blocked_universe_does_not_starve_dependencies(tmp_path):
    first = job("z-source", products=[])
    dependent = job("a-derived", depends_on=["z-source"], universe="stocks", universe_command=[sys.executable, "universe"])
    def runner(argv, *_):
        if argv[-1] == "universe":
            return {"complete": True, "members": [{"scope_id": str(i)} for i in range(1500)]}
        return report()
    c = Controller(tmp_path / "state.db", [dependent, first], {"findata": tmp_path}, runner=runner)
    c.sync(dependent)
    c.sync(first)
    item = c.claim()
    assert item["job"] == "z-source"
    c.execute(item)
    assert c.claim()["job"] == "a-derived"


def test_manifest_config_change_invalidates_running_lease(tmp_path):
    one = job()
    c = Controller(tmp_path / "state.db", [one], {"findata": tmp_path}, runner=lambda *_: report())
    c.sync(one)
    running = c.claim()
    c.sync({**one, "method_version": "v2"})
    c.execute(running)
    assert c.snapshot()["status"] == "not_ready"


def test_child_timeout_shutdown_and_output_bound(tmp_path):
    stop = threading.Event()
    before = time.monotonic()
    with pytest.raises(RuntimeError, match="timeout"):
        run_json([sys.executable, "-c", "import time;time.sleep(60)"], tmp_path, {}, 1, stop)
    assert time.monotonic() - before < 5
    stop.set()
    with pytest.raises(RuntimeError, match="shutdown"):
        run_json([sys.executable, "-c", "import time;time.sleep(60)"], tmp_path, {}, 1, stop)
    stop.clear()
    with pytest.raises(RuntimeError, match="output_budget"):
        run_json([sys.executable, "-c", "print('x'*300000)"], tmp_path, {}, 1, stop)
    assert run_json([sys.executable, "-c", "print('{\"ok\":true}')"], tmp_path, {}, 1, stop) == {"ok": True}


def test_manifest_no_implicit_universe_and_cyclic_dependencies(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"service": "findata", "jobs": [job(universe="stocks")]}))
    with pytest.raises(ValueError, match="universe_command"):
        read_manifest(path)
    with pytest.raises(ValueError, match="cyclic"):
        Controller(tmp_path / "cycle.db", [job("a", depends_on=["b"]), job("b", depends_on=["a"])], {"findata": tmp_path})


def test_snapshot_atomic_and_no_raw_errors_or_credentials(tmp_path):
    one = job()
    def bad(*_):
        raise RuntimeError("upstream failure secret=not-for-users")
    c = Controller(tmp_path / "db", [one], {"findata": tmp_path}, runner=bad)
    c.sync(one)
    c.tick()
    path = tmp_path / "snapshot.json"
    c.export(path)
    assert "secret" not in path.read_text()
    with c.connect() as conn:
        assert conn.execute("SELECT error FROM audit").fetchone()[0] == "RuntimeError"
    assert json.loads(path.read_text())["products"]["api-007"]["status"] == "not_ready"


def test_per_scope_dependency_isolates_unrelated_failures(tmp_path):
    source = job('source', universe='stocks', universe_command=[sys.executable, 'universe'])
    target = job('derived', universe='stocks', universe_command=[sys.executable, 'universe'], depends_on=['source'])
    def runner(argv, *_):
        return {'complete': True, 'members': [{'scope_id': 'A'}, {'scope_id': 'B'}]} if argv[-1] == 'universe' else report()
    c = Controller(tmp_path / 'db', [source, target], {'findata': tmp_path}, runner=runner)
    c.sync(source); c.sync(target)
    with c.connect() as conn:
        conn.execute("UPDATE scope_work SET valid_until=?,error=NULL,next_at=? WHERE job='source' AND scope='B'", (time.time()+100, time.time()+100))
        conn.execute("UPDATE scope_work SET error='upstream',next_at=? WHERE job='source' AND scope='A'", (time.time()+100,))
    item = c.claim()
    assert (item['job'], item['scope']) == ('derived', 'B')


def test_universe_role_change_invalidates_running_scope(tmp_path):
    one = job(universe='stocks', universe_command=[sys.executable, 'universe'])
    role = ['old']
    c = Controller(tmp_path / 'db', [one], {'findata': tmp_path}, runner=lambda *_: {
        'complete': True, 'members': [{'scope_id': 'A', 'benchmark_role': role[0]}]})
    c.sync(one); old = c.claim(); role[0] = 'new'; c.sync(one)
    c.runner = lambda *_: report()
    c.execute(old)
    assert c.snapshot()['status'] == 'not_ready'
    assert c.claim()['lease'] != old['lease']


def test_not_disclosed_keeps_normal_cadence_without_fabricating_facts(tmp_path):
    clock = [1000.0]; one = job(interval_seconds=200, ttl_seconds=300)
    c = Controller(tmp_path / 'db', [one], {'findata': tmp_path}, clock=lambda: clock[0], runner=lambda *_: {
        'quality': {'status': 'not_disclosed', 'complete': True, 'evidence': 'publisher report absent in verified catalog'}})
    c.sync(one); c.tick()
    item = c.snapshot()['products']['api-007']
    assert item['status'] == 'not_disclosed' and item['row_count'] == 0 and 'last_success' not in item
    assert item['scope_states']['not_disclosed'] == 1
    with c.connect() as conn:
        row = conn.execute('SELECT next_at,valid_until FROM scope_work').fetchone()
        assert row['next_at'] == 1200 and row['valid_until'] == 1300
    clock[0] += 20
    assert c.claim() is None


def test_source_expiry_is_not_extended_by_job_completion(tmp_path):
    clock = [1000.0]; one = job(require_source_expiry=True)
    c = Controller(tmp_path / 'db', [one], {'findata': tmp_path}, clock=lambda: clock[0],
        runner=lambda *_: report(observed_at=995.0, valid_until=1010.0))
    c.sync(one); c.tick()
    snapshot = c.snapshot()['products']['api-007']
    assert snapshot['status'] == 'ready' and snapshot['valid_until'] == 1010.0 and snapshot['last_success'] == 995.0
    clock[0] = 1011
    assert c.snapshot()['status'] == 'not_ready'
    c.runner = lambda *_: report(observed_at=800.0, valid_until=1100.0)
    c.tick()
    assert c.snapshot()['status'] == 'not_ready'


def test_supervisor_heartbeat_continues_during_slow_discovery_and_stops_children(tmp_path):
    import os
    import signal
    import subprocess
    collector=tmp_path/'collector.py'
    collector.write_text("import json,time,sys\nif sys.argv[-1]=='universe':\n time.sleep(20)\n print(json.dumps({'complete':True,'members':[{'scope_id':'A'}]}))\nelse:\n now=time.time()\n print(json.dumps({'quality':{'status':'ready','complete':True,'row_count':1,'coverage_start':'2026-01-01','coverage_end':'2026-01-02','source':'test','method_version':'v1','observed_at':now,'valid_until':now+30}}))\n")
    first=job(command=[sys.executable,str(collector),'collect'])
    second=job('slow',command=[sys.executable,str(collector),'collect'],universe='stocks',
        universe_command=[sys.executable,str(collector),'universe'])
    manifest=tmp_path/'manifest.json';manifest.write_text(json.dumps({'service':'findata','jobs':[first,second]}))
    snapshot=tmp_path/'status.json'
    argv=[sys.executable,'-m','runtime','run','--manifest',str(manifest),'--root','findata='+str(tmp_path),
        '--database',str(tmp_path/'ledger.db'),'--snapshot',str(snapshot),'--workers','2']
    root=Path(__file__).resolve().parents[1]
    process=subprocess.Popen(argv,env={**os.environ,'PYTHONPATH':str(root)},stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline=time.monotonic()+5
        while not snapshot.exists() and time.monotonic()<deadline:time.sleep(.05)
        assert snapshot.exists()
        first_stamp=json.loads(snapshot.read_text())['generated_at']
        time.sleep(2.2)
        state=json.loads(snapshot.read_text())
        assert state['generated_at']>first_stamp+1
        assert state['jobs']['one']['expected_scope_count']==1
        assert process.poll() is None
    finally:
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=5)
    assert process.returncode==0


def test_jobs_are_fair_across_large_universe_and_realtime_lane(tmp_path):
    clock=[1000.0]
    big=job('big',universe='stocks',universe_command=[sys.executable,'universe'],max_parallel=8,interval_seconds=1000,ttl_seconds=2000)
    small=job('small',interval_seconds=1000,ttl_seconds=2000)
    fast=job('fast',interval_seconds=60,ttl_seconds=120)
    def runner(argv,*_):return {'complete':True,'members':[{'scope_id':str(i)} for i in range(3000)]} if argv[-1]=='universe' else report()
    c=Controller(tmp_path/'db',[big,small,fast],{'findata':tmp_path},runner=runner,clock=lambda:clock[0])
    c.sync(big);clock[0]+=.1;c.sync(small);clock[0]+=.1;c.sync(fast)
    assert c.claim()['job']=='big'
    assert c.claim()['job']=='small'  # not thousands of earlier scopes from big
    assert c.claim(lane='realtime')['job']=='fast'


def test_injected_environment_has_priority_and_dotenv_is_literal(tmp_path,monkeypatch):
    from runtime.controller import environment
    (tmp_path/'.env').write_text('DB_USER=old-local-user\nLITERAL_VALUE=$(not-executed)\n')
    monkeypatch.setenv('DB_USER','injected-production-role')
    values=environment(tmp_path)
def test_pythonpath_keeps_injected_roots_after_service_root(tmp_path,monkeypatch):
    # systemd units inject sibling import roots (ifund keeps app/ under backend/);
    # the service root must win but never erase them.
    from runtime.controller import environment
    import os
    monkeypatch.setenv('PYTHONPATH','/srv/a:/srv/b')
    values=environment(tmp_path)
    assert values['PYTHONPATH']==str(tmp_path)+os.pathsep+'/srv/a:/srv/b'


def test_pythonpath_without_injected_value_has_no_leading_separator(tmp_path,monkeypatch):
    from runtime.controller import environment
    monkeypatch.delenv('PYTHONPATH',raising=False)
    assert environment(tmp_path)['PYTHONPATH']==str(tmp_path)


def test_service_root_precedes_but_does_not_shadow_sibling_package(tmp_path,monkeypatch):
    # root has no app/ package; the injected backend root must still resolve it.
    from runtime.controller import environment
    import os,subprocess
    backend=tmp_path/'backend';package=backend/'app'
    package.mkdir(parents=True)
    (package/'__init__.py').write_text('MARKER = "backend"\n')
    service=tmp_path/'service';service.mkdir()
    monkeypatch.setenv('PYTHONPATH',str(backend))
    env=environment(service)
    probe=subprocess.run([sys.executable,'-c','import app;print(app.MARKER)'],
                         cwd=str(service),env=env,capture_output=True,text=True)
    assert probe.returncode==0,probe.stderr
    assert probe.stdout.strip()=='backend'
    assert env['PYTHONPATH'].split(os.pathsep)[0]==str(service)


def test_failed_child_keeps_bounded_stderr_on_disk(tmp_path):
    import os,re
    from runtime.controller import clear_stderr_context,run_json,set_stderr_context
    set_stderr_context(tmp_path/'stderr','base-indexes-*')
    try:
        with pytest.raises(RuntimeError) as caught:
            run_json([sys.executable,'-c','import sys;sys.stderr.write("boom"*10);sys.exit(3)'],
                     tmp_path,dict(os.environ),10,threading.Event())
    finally:
        clear_stderr_context()
    code=str(caught.value)
    assert code.startswith('collector_exit_3_s'),code
    assert re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}',code),code  # still a storable error code
    logs=list((tmp_path/'stderr').glob('*.log'))
    assert len(logs)==1
    assert 'boom' in logs[0].read_text()
    assert oct(logs[0].stat().st_mode)[-3:]=='600'
    assert logs[0].stat().st_size<=(64*1024)


def test_failed_child_with_stdout_only_keeps_stdout_tail(tmp_path):
    """open_base_runtime.py 这类脚本失败时只往 stdout 打 JSON，stderr 为空。"""
    import os,re
    from runtime.controller import clear_stderr_context,run_json,set_stderr_context
    set_stderr_context(tmp_path/'stderr','base-indexes-*')
    payload='{"quality":{"status":"failed","complete":false},"error_type":"IntegrityError"}'
    try:
        with pytest.raises(RuntimeError) as caught:
            run_json([sys.executable,'-c',
                      f'import sys;sys.stdout.write({payload!r});sys.exit(1)'],
                     tmp_path,dict(os.environ),10,threading.Event())
    finally:
        clear_stderr_context()
    code=str(caught.value)
    assert code.startswith('collector_exit_1_s'),code
    assert re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}',code),code
    logs=list((tmp_path/'stderr').glob('*.log'))
    assert len(logs)==1,logs
    assert '-stdout-' in logs[0].name,logs[0].name
    assert 'IntegrityError' in logs[0].read_text()
    assert oct(logs[0].stat().st_mode)[-3:]=='600'


def test_failed_child_without_context_keeps_plain_code_and_writes_nothing(tmp_path):
    import os
    from runtime.controller import run_json
    with pytest.raises(RuntimeError) as caught:
        run_json([sys.executable,'-c','import sys;sys.exit(4)'],tmp_path,dict(os.environ),10,threading.Event())
    assert str(caught.value)=='collector_exit_4'
    assert not (tmp_path/'stderr').exists()


def test_stderr_retention_is_pruned(tmp_path):
    from runtime.controller import _prune_stderr
    directory=tmp_path/'stderr';directory.mkdir()
    for index in range(5):
        (directory/f"{index}.log").write_text('x')
    _prune_stderr(directory,keep=2)
    assert len(list(directory.glob('*.log')))==2


def test_verified_absence_refreshes_before_short_source_lease_expires(tmp_path):
    clock=[1000.0];one=job(interval_seconds=200,ttl_seconds=300,require_source_expiry=True)
    c=Controller(tmp_path/'db',[one],{'findata':tmp_path},clock=lambda:clock[0],runner=lambda *_:{
        'quality':{'status':'not_disclosed','complete':True,'evidence':'verified publisher catalog',
                   'observed_at':995.0,'valid_until':1100.0}})
    c.sync(one);c.tick()
    with c.connect() as conn:
        assert conn.execute('SELECT next_at FROM scope_work').fetchone()[0]==1040.0
