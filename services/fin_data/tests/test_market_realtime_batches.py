"""Batch publication is all-or-nothing and industry views reuse exact stocks."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
import importlib.util
from pathlib import Path
import pytest
from core.db_connection import get_connection
from core import open_market_products as store
from core import open_market_realtime as rt

_spec=importlib.util.spec_from_file_location('rt_market_fixture',Path(__file__).with_name('test_open_market_products.py'))
_fixture=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_fixture)
@pytest.fixture
def source(tmp_path,monkeypatch):
    fixture=_fixture.source.__wrapped__(tmp_path,monkeypatch)
    client,path=next(fixture)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("ALTER TABLE core_instruments ADD COLUMN list_status TEXT DEFAULT 'L'");conn.commit()
    yield client,path
    try:next(fixture)
    except StopIteration:pass


def clock():
    now=datetime.now(timezone(timedelta(hours=8)))
    return now,now.date().isoformat(),True


def quote(symbol='000001.SZ',seconds=0):
    now=clock()[0]-timedelta(seconds=seconds)
    return dict(ts_code=symbol,trade_time=now.isoformat(),pre_close=10,close=11,open=10,high=12,low=9,vol=200,amount=2000)


class InterceptConnection:
    def __init__(self,inner,hook):self.inner=inner;self.hook=hook
    def cursor(self):
        inner=self.inner.cursor();hook=self.hook
        class Cursor:
            def execute(self,sql,params=None):
                hook(sql,params,False)
                return inner.execute(sql,params)
            def executemany(self,sql,params):
                params=list(params);hook(sql,params,True)
                return inner.executemany(sql,params)
            def __getattr__(self,name):return getattr(inner,name)
        return Cursor()
    def __getattr__(self,name):return getattr(self.inner,name)


def intercept_writes(monkeypatch,hook):
    original=store.get_connection
    monkeypatch.setattr(store,'get_connection',lambda:InterceptConnection(original(),hook))


def test_exact_batch_clock_and_industry_reuse_local_payload(source):
    _,path=source
    calls=[]
    def call(api,**kwargs):calls.append((api,kwargs));return [quote()]
    result=rt.collect('a','000001.SZ',call=call,clock=clock())['quality']
    assert result['row_count']==1 and result['observed_at']>0
    assert calls[0][0]=='rt_k' and 'trade_time' in calls[0][1]['fields']
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==11
    # No upstream reader fallback; changing a checksum never revives old rows.
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("UPDATE open_market_record SET payload='{}'");conn.commit()
    with pytest.raises(store.ProductUnavailable,match='integrity'):rt.latest_quotes('rt_stock',['000001.SZ'])


@pytest.mark.parametrize('rows',[[],[quote(),quote()],[quote('900001.SH')]])
def test_failed_batch_never_publishes_any_scope(source,rows):
    _,path=source
    with pytest.raises((ValueError,store.ProductUnavailable)):
        rt.collect('a','000001.SZ',call=lambda *a,**k:rows,clock=clock())
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n']==0


def test_old_intraday_tick_is_stored_with_its_own_time(source):
    result=rt.collect('a','000001.SZ',call=lambda *a,**k:[quote(seconds=181)],clock=clock())['quality']
    assert result['row_count']==1
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==11


def test_sql_failure_on_second_member_rolls_back_first(source,monkeypatch):
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(20,'600519.SH','600519','茅台','SH','equity','active',0,'CNY','L')");conn.commit()
    monkeypatch.setattr(store,'RECORD_INSERT_BATCH',1);count=0
    def fail(sql,params,many):
        nonlocal count
        if sql.startswith('INSERT INTO open_market_record'):
            count+=1
            if count==2:raise RuntimeError('simulated SQL write failure')
    intercept_writes(monkeypatch,fail)
    with pytest.raises(RuntimeError):rt.collect('a','000001.SZ,600519.SH',call=lambda *a,**k:[quote(),quote('600519.SH')],clock=clock())
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n']==0
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n']==0


def test_real_universe_batched_once_and_latest_quote_never_expires(source):
    _,path=source
    result=rt.universe('a')
    assert result['complete'] and result['members'][0]['symbols']=='000001.SZ'
    with pytest.raises(ValueError):rt.collect('a','000001.SZ,000001.SZ',call=lambda *a,**k:[],clock=clock())
    rt.collect('a','000001.SZ',call=lambda *a,**k:[quote()],clock=clock())
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_snapshot SET captured_at=%s',((datetime.now(timezone.utc)-timedelta(seconds=181)).isoformat(),));conn.commit()
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==11


def test_manifest_uses_batch_rt_and_no_cross_domain_deadlock():
    import json
    root=Path(__file__).resolve().parents[1]/'config'
    jobs=json.loads((root/'open-market-runtime.json').read_text())['jobs'];jobs={j['id']:j for j in jobs}
    assert 'market-rt_industry_stocks' not in jobs
    for name in ('market-rt_stock','market-rt_index','market-rt_industry'):
        assert jobs[name]['command'][2]=='rt-feed' and jobs[name]['interval_seconds']==60
        assert jobs[name]['universe']=='global'
    assert 'financial-indicator' not in jobs['market-industry_members']['depends_on']
    assert 'financial-indicator' not in jobs['market-industry_tree']['depends_on']
    assert all('market-announcement-catalog' not in j['depends_on'] for j in jobs.values())
    assert 'market-a_daily' not in jobs['market-daily-screen']['depends_on']
    for name,number in [('market-a_daily',12),('market-a_factor',13),('market-a_daily_basic',16)]:assert number in jobs[name]['products']


def test_industry_members_reuse_same_batch_without_provider_refetch(source,monkeypatch):
    rt.collect('a','000001.SZ',call=lambda *a,**k:[quote()],clock=clock())
    today=clock()[1]
    monkeypatch.setattr(store,'current_exchange_clock',clock)
    monkeypatch.setattr(store,'industry_master',lambda *a:{'symbol':'801780.SI','code':'480000','name':'银行'})
    monkeypatch.setattr(store,'member_rows',lambda *a:[{'ts_code':'000001.SZ','in_date':'2000-01-01','out_date':None}])
    monkeypatch.setattr(store,'governed_market',lambda:rt.governed('a'))
    monkeypatch.setattr(store,'realtime_product',lambda *a:[{'industryCode':'480000','industryName':'银行','price':11}])
    result=store.industry_member_quotes('480000',today,1,10,{})
    assert result['total']==1 and result['items'][0]['stockCode']=='000001'
    assert result['industry']['stockUpAmount']==1


def test_full_feed_keeps_other_roles_fresh_when_one_missing_and_rejects_old_role(source):
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(20,'600519.SH','600519','茅台','SH','equity','active',0,'CNY','L')");conn.commit()
    rt.collect('a','600519.SH',call=lambda *a,**k:[quote('600519.SH')],clock=clock())
    calls=[]
    def provider(api,**kwargs):calls.append((api,kwargs));return [quote()]
    result=rt.collect_feed('a',call=provider,clock=clock())['quality']
    assert result['status']=='partial' and result['complete'] is False
    assert result['covered_scopes']==1 and result['missing_scopes']==1
    assert calls[0][1]['ts_code']=='0*.SZ,3*.SZ,6*.SH,9*.BJ' and len(calls)==1
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==11
    with pytest.raises(store.ProductUnavailable,match='absent'):rt.latest_quotes('rt_stock',['600519.SH'])


def test_full_feed_all_governed_roles_ready_and_true_expiry(source):
    result=rt.collect_feed('a',call=lambda *a,**k:[quote(seconds=60)],clock=clock())['quality']
    assert result['status']=='ready' and result['complete']
    assert result['observed_at']>0
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==11


def test_feed_ledger_write_failure_rolls_back_every_fresh_role(source,monkeypatch):
    import json
    def fail(sql,params,many):
        if sql.startswith('INSERT INTO open_market_snapshot_meta') and any(json.loads(row[3])['scope']=='*' for row in params):
            raise RuntimeError('ledger SQL failure')
    intercept_writes(monkeypatch,fail)
    with pytest.raises(RuntimeError):rt.collect_feed('a',call=lambda *a,**k:[quote()],clock=clock())
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n']==0
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n']==0


def test_aged_member_tick_is_served_alongside_fresh_member(source,monkeypatch):
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(20,'600519.SH','600519','茅台','SH','equity','active',0,'CNY','L')");conn.commit()
    result=rt.collect_feed('a',call=lambda *a,**k:[quote(),quote('600519.SH',seconds=178)],clock=clock())['quality']
    assert result['covered_scopes']==2
    original=rt.time.time
    monkeypatch.setattr(rt.time,'time',lambda:original()+4)
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==11
    advanced=clock()[0]+timedelta(seconds=4)
    monkeypatch.setattr(store,'current_exchange_clock',lambda:(advanced,advanced.date().isoformat(),True))
    client,_=source
    endpoint='/api/open-data/v1/market-products/stock_realtime'
    assert client.get(endpoint,params={'codes':'000001.SZ'}).status_code==200
    assert client.get(endpoint,params={'codes':'600519.SH'}).status_code==200


def test_same_session_replaces_quotes_and_ledger_instead_of_adding_generations(source):
    _,path=source
    rt.collect_feed('a',call=lambda *a,**k:[quote()],clock=clock())
    store.save_snapshot('stock_names','000001.SZ','2000-01-01','2026-11-06',[])
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_snapshot SET captured_at=%s',((datetime.now(timezone.utc)-timedelta(seconds=400)).isoformat(),));conn.commit()
    rt.collect_feed('a',call=lambda *a,**k:[quote()],clock=clock())
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM open_market_snapshot WHERE dataset IN ('rt_stock','rt_feed_stock')").fetchone()['n']==2
        assert conn.execute("SELECT COUNT(*) AS n FROM open_market_snapshot WHERE dataset='stock_names'").fetchone()['n']==1
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n']==2


def test_validation_uses_clock_after_network_response(source,monkeypatch):
    order=[]
    def provider(*a,**k):order.append('network');return [quote()]
    def after():order.append('clock');return clock()
    monkeypatch.setattr(store,'current_exchange_clock',after)
    rt.collect_feed('a',call=provider)
    assert order==['network','clock']


def test_reader_checks_sql_payload_budget_before_materializing_rows(source,monkeypatch):
    rt.collect('a','000001.SZ',call=lambda *a,**k:[quote()],clock=clock())
    monkeypatch.setattr(rt,'MAX_READ_BYTES',40)
    with pytest.raises(store.ProductUnavailable,match='bounded'):
        rt.latest_quotes('rt_stock',['000001.SZ'])


def test_realtime_changes_replace_one_daily_slot_and_keep_other_sessions(source,monkeypatch):
    _,path=source
    current,session,_=clock()
    base=quote()
    first=rt.collect_feed('a',call=lambda *a,**k:[base],clock=(current,session,True))['quality']
    changed={**base,'close':12}
    second=rt.collect_feed('a',call=lambda *a,**k:[changed],clock=(current,session,True))['quality']
    assert first['snapshot_id']==second['snapshot_id']
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==12
    following=current+timedelta(days=1)
    rt.collect_feed('a',call=lambda *a,**k:[{**changed,'trade_time':following.isoformat()}],clock=(following,following.date().isoformat(),True))
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n']==4
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n']==4
        assert store.snapshot('rt_stock','000001.SZ',session,session,connection=conn)[0]['close']==12


def test_unchanged_closed_session_does_not_rewrite_or_renew_observation(source,monkeypatch):
    current,session,_=clock();closed=(current,session,False);raw=quote()
    first=rt.collect_feed('a',call=lambda *a,**k:[raw],clock=closed)['quality']
    def unexpected(*a,**k):raise AssertionError('unchanged closed feed must not write')
    monkeypatch.setattr(store,'save_snapshots',unexpected)
    original=rt.time.time
    monkeypatch.setattr(rt.time,'time',lambda:original()+60)
    second=rt.collect_feed('a',call=lambda *a,**k:[raw],clock=closed)['quality']
    assert second['snapshot_id']==first['snapshot_id']
    assert second['observed_at']==first['observed_at']
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']==raw


def test_closed_session_correction_updates_the_same_slot(source,monkeypatch):
    current,session,_=clock();closed=(current,session,False);raw=quote()
    first=rt.collect_feed('a',call=lambda *a,**k:[raw],clock=closed)['quality']
    original=rt.time.time
    monkeypatch.setattr(rt.time,'time',lambda:original()+1)
    second=rt.collect_feed('a',call=lambda *a,**k:[{**raw,'close':12}],clock=closed)['quality']
    assert second['snapshot_id']==first['snapshot_id']
    assert second['observed_at']>first['observed_at']
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']['close']==12


def test_closed_session_unchanged_fingerprint_repairs_a_corrupt_member(source):
    _,path=source;current,session,_=clock();closed=(current,session,False);raw=quote()
    rt.collect_feed('a',call=lambda *a,**k:[raw],clock=closed)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("UPDATE open_market_record SET payload='{}' WHERE snapshot_id IN (SELECT snapshot_id FROM open_market_snapshot WHERE dataset='rt_stock')");conn.commit()
    rt.collect_feed('a',call=lambda *a,**k:[raw],clock=closed)
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']==raw


def test_rejected_feed_update_preserves_the_previously_committed_generation(source,monkeypatch):
    raw=quote()
    rt.collect_feed('a',call=lambda *a,**k:[raw],clock=clock())
    def fail(sql,params,many):
        if sql.startswith('INSERT INTO open_market_snapshot_meta'):raise RuntimeError('simulated manifest failure')
    intercept_writes(monkeypatch,fail)
    with pytest.raises(RuntimeError):rt.collect_feed('a',call=lambda *a,**k:[{**raw,'close':12}],clock=clock())
    assert rt.latest_quotes('rt_stock',['000001.SZ'])['000001.SZ']==raw


def test_whole_feed_uses_bounded_batch_writes_for_five_thousand_symbols(source,monkeypatch):
    roles={f'{number:06d}.SZ':dict(symbol=f'{number:06d}.SZ',code=f'{number:06d}',name='测试',market='SZ') for number in range(5000)}
    monkeypatch.setattr(rt,'governed',lambda kind:roles)
    raw=quote();rows=[{**raw,'ts_code':symbol} for symbol in roles]
    counts={'execute':0,'executemany':0}
    def count(sql,params,many):counts['executemany' if many else 'execute']+=1
    intercept_writes(monkeypatch,count)
    quality=rt.collect_feed('a',call=lambda *a,**k:rows,clock=clock())['quality']
    assert quality['covered_scopes']==5000 and quality['complete']
    # Header locks and each table's writes are chunked, not 5,000 per-symbol SQL calls.
    assert counts['execute']<100 and counts['executemany']<100
