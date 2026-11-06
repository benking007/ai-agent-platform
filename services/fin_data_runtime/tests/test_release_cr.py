"""Independent production CR: original scope denominator, partition union and isolation."""
import sys
from runtime.controller import Controller


def spec(name,products,**extra):
    value=dict(id=name,service='findata',products=products,interval_seconds=300,ttl_seconds=1000,
                timeout_seconds=2,command=[sys.executable,'collect'],depends_on=[],universe='global',
                require_source_expiry=True)
    value.update(extra)
    return value


def quality(day='2026-01-01',**extra):
    return dict({**dict(status='ready',complete=True,row_count=1,coverage_start=day,coverage_end=day,
                observed_at=1000.0,valid_until=2000.0,source='verified',method_version='v1'),**extra})


def test_deleting_scope_work_cannot_shrink_original_complete_denominator(tmp_path):
    job=spec('two',[7],universe='stocks',universe_command=[sys.executable,'universe'])
    def runner(argv,*_):
        return {'complete':True,'members':[{'scope_id':'A'},{'scope_id':'B'}]} if argv[-1]=='universe' else quality()
    controller=Controller(tmp_path/'state.db',[job],{'findata':tmp_path},clock=lambda:1000.0,runner=runner)
    controller.sync(job);controller.tick();controller.tick()
    assert controller.snapshot()['products']['api-007']['status']=='ready'
    with controller.connect() as conn:conn.execute("DELETE FROM scope_work WHERE scope='B'")
    state=controller.snapshot()['jobs']['two']
    assert state['status']=='not_ready' and state['expected_scope_count']==2


def test_calendar_day_partition_is_contiguous_union_not_empty_intersection(tmp_path):
    job=spec('calendar',[169],universe='catalog_days',universe_command=[sys.executable,'universe'])
    job['command']=[sys.executable,'collect','{day}']
    def runner(argv,*_):
        if argv[-1]=='universe':return {'complete':True,'members':[{'scope_id':day,'day':day} for day in ['2026-01-01','2026-01-02']]}
        return quality(argv[-1])
    controller=Controller(tmp_path/'state.db',[job],{'findata':tmp_path},clock=lambda:1000.0,runner=runner)
    controller.sync(job);controller.tick();controller.tick()
    state=controller.snapshot()['products']['api-169']
    assert state['status']=='ready' and state['coverage_start']=='2026-01-01' and state['coverage_end']=='2026-01-02'


def test_unrelated_product_does_not_inherit_another_products_failed_dependency(tmp_path):
    failed=spec('failed',[1]);shared=spec('shared',[1,2])
    def runner(argv,*_):return quality(complete=False) if argv[-1]=='bad' else quality()
    failed['command']=[sys.executable,'bad'];shared['command']=[sys.executable,'good']
    controller=Controller(tmp_path/'state.db',[failed,shared],{'findata':tmp_path},clock=lambda:1000.0,runner=runner)
    controller.sync(failed);controller.sync(shared);controller.tick()
    result=controller.snapshot()
    assert result['products']['api-001']['status']=='not_ready'
    assert result['jobs']['shared']['status']=='ready' and result['products']['api-002']['status']=='ready'


def test_verified_absence_refreshes_before_original_short_source_expiry(tmp_path):
    job=spec('absence',[263]);job['interval_seconds']=200;job['ttl_seconds']=300
    def runner(*_):return {'quality':dict(status='not_disclosed',complete=True,evidence='verified official catalog',observed_at=1000.,valid_until=1040.)}
    controller=Controller(tmp_path/'state.db',[job],{'findata':tmp_path},clock=lambda:1000.0,runner=runner)
    controller.sync(job);controller.tick()
    with controller.connect() as conn:row=conn.execute('SELECT next_at,valid_until,result_state FROM scope_work').fetchone()
    assert row['result_state']=='not_disclosed' and row['valid_until']==1040. and row['next_at']<1040.


def test_deleted_global_dependency_scope_cannot_unlock_derived_materializer(tmp_path):
    source=spec('source',[7],universe='stocks',universe_command=[sys.executable,'universe'])
    derived=spec('derived',[8]);derived['depends_on']=['source']
    def runner(argv,*_):
        return {'complete':True,'members':[{'scope_id':'A'},{'scope_id':'B'}]} if argv[-1]=='universe' else quality()
    controller=Controller(tmp_path/'state.db',[source,derived],{'findata':tmp_path},clock=lambda:1000.0,runner=runner)
    controller.sync(source);controller.sync(derived);controller.tick();controller.tick()
    with controller.connect() as conn:
        conn.execute("DELETE FROM scope_work WHERE job='source' AND scope='B'")
    assert controller.claim() is None


def test_realtime_batch_context_preserves_exchange_with_strict_fifty_symbol_bound(tmp_path):
    import pytest
    job=spec('rt',[29],universe='batches',universe_command=[sys.executable,'universe'])
    symbols=','.join(f'{i:06d}.SH' for i in range(50))
    raw={'complete':True,'members':[{'scope_id':'batch1','symbols':symbols}]}
    c=Controller(tmp_path/'state.db',[job],{'findata':tmp_path},runner=lambda *_:raw)
    c.sync(job)
    for bad in (symbols+',999999.SH','000001.SH;echo unsafe','000001.US'):
        raw['members'][0]['symbols']=bad
        with pytest.raises(ValueError,match='invalid_universe_member'):c.sync(job)


def test_partial_realtime_publishes_proof_without_claiming_full_ready_or_backoff(tmp_path):
    job=spec('rt',[29]);job.update(interval_seconds=20,ttl_seconds=30)
    clock=[1000.0]
    c=Controller(tmp_path/'state.db',[job],{'findata':tmp_path},clock=lambda:clock[0],runner=lambda *_:
        quality(complete=False,status='partial',row_count=49,valid_until=1030.0))
    c.sync(job);c.tick();state=c.snapshot()
    assert state['products']['api-029']['status']=='partial'
    assert state['products']['api-029']['row_count']==49
    assert state['products']['api-029']['valid_until']==1030.
    assert state['status']=='not_ready'
    with c.connect() as conn:
        row=conn.execute('SELECT next_at,result_state FROM scope_work').fetchone()
        assert row['next_at']==1020. and row['result_state']=='partial'
    c.runner=lambda *_:quality(valid_until=1050.)
    clock[0]=1020.;c.tick()
    assert c.snapshot()['products']['api-029']['status']=='ready'


def test_partial_product_state_survives_merging_with_fresh_dependencies(tmp_path):
    first=spec('first',[29]);second=spec('second',[29,30]);first['command']=[sys.executable,'partial']
    c=Controller(tmp_path/'state.db',[first,second],{'findata':tmp_path},clock=lambda:1000.0,
        runner=lambda argv,*_:quality(status='partial',complete=False) if argv[-1]=='partial' else quality())
    c.sync(first);c.sync(second);c.tick()
    assert c.snapshot()['products']['api-029']['status']=='partial'
    assert c.snapshot()['products']['api-030']['status']=='ready'


def test_partial_global_feed_does_not_hammer_provider_for_one_near_expired_tick(tmp_path):
    job=spec('rt',[29]);job.update(interval_seconds=60,ttl_seconds=180)
    c=Controller(tmp_path/'state.db',[job],{'findata':tmp_path},clock=lambda:1000.0,
        runner=lambda *_:quality(status='partial',complete=False,valid_until=1002.0))
    c.sync(job);c.tick()
    with c.connect() as conn:assert conn.execute('SELECT next_at FROM scope_work').fetchone()[0]==1060.0
