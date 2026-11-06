"""Actual warehouse/valuation observations plus strict issuer and query boundaries."""
import copy
import json
from pathlib import Path
import pytest
from core.db_connection import get_connection
from open_products import supplementary_cache as cache, tail_products as p

@pytest.fixture
def actual():
    return json.loads((Path(__file__).parent/'fixtures/tail_real_20261106.json').read_text())

def put(conn,n,rows,**kwargs):
    values=dict(scope_kind='global',scope_key='*',start='2026-09-01',end='2026-11-05',
                source='official',method='official-tail-v1',evidence={'actual':True},units={'value':'original'})
    values.update(kwargs)
    return cache.publish(conn,n,rows,**values)

def test_warehouse_does_not_double_count_subtotals(actual):
    rows=p.weekly_inventory(actual['weekly'])
    assert len(rows)==5
    assert sum(row['data']['inventoryCwk'] for row in rows)==54780
    assert sum(row['data']['warehouseReceiptCwk'] for row in rows)==20854
    with pytest.raises(ValueError,match='duplicate'):
        p.weekly_inventory(actual['weekly']+[actual['weekly'][3]])
    bad=copy.deepcopy(actual['weekly']);bad[3]['chg_total']=99
    with pytest.raises(ValueError,match='reconciliation'):p.weekly_inventory(bad)

def test_actual_bond_not_a_curve_or_another_security(actual):
    rows=p.valuations(actual['valuation'],'2026-11-05','020005')
    assert len(rows)==1
    assert rows[0]['data']['modifiedDuration']==5.09
    assert rows[0]['data']['dirtyPrice']==109.9389
    assert rows[0]['data']['yieldRate']==1.2828
    assert 'spreadDuration' not in rows[0]['data']
    with pytest.raises(LookupError):p.valuations(actual['valuation'],'2026-11-05','999999')
    with pytest.raises(ValueError):p.valuations(actual['valuation'],'2026-11-04','020005')

def test_real_credit_code_and_exchangeable_boundary(actual):
    rows=p.issuers(actual['convertibles'],actual['companies'],{'600000.SH':'L'})
    assert rows[0]['data']['creditCode']=='9131000013221158XC'
    bad=copy.deepcopy(actual['convertibles']);bad[0]['cb_type']='EB'
    with pytest.raises(ValueError):p.issuers(bad,actual['companies'],{'600000.SH':'L'})
    bad=copy.deepcopy(actual['companies']);bad[0]['com_id']='9131000013221158XD'
    with pytest.raises(ValueError,match='credit'):p.issuers(actual['convertibles'],bad,{'600000.SH':'L'})

def test_initial_proposal_and_actual_million_yuan_conversion(actual):
    source=actual['initial_proposal'];master={'symbol':'301132.SZ','code':'301132','name':'满坤科技'}
    text='满坤科技 募集资金总额不超过人民币76,000.00万元（含76,000.00万元）'
    row=p.proposal(source,text,master)['data']
    assert row['plannedSizeMax']==760 and row['proposalDate']=='2025-10-16'
    assert 'cbCode' not in row and 'isImplemented' not in row
    for title in ('向不特定对象发行可转换公司债券预案（修订稿）','关于可转债预案披露的提示性公告'):
        with pytest.raises(ValueError):p.proposal({**source,'title':title},text,master)
    with pytest.raises(ValueError,match='identity'):p.proposal(source,'别的公司',master)

def test_indexed_name_filter_pagination_and_integrity(tmp_path,actual):
    conn=get_connection(db_path=str(tmp_path/'tail.db'))
    try:
        cache.initialize(conn)
        put(conn,275,p.issuers(actual['convertibles'],actual['companies'],{'600000.SH':'L'}))
        assert p.read(conn,275,{'companyName':'浦东发展银行'})['total']==1
        with pytest.raises(LookupError):p.read(conn,275,{'companyName':'%'})
        put(conn,288,p.weekly_inventory(actual['weekly']),scope_kind='future',scope_key='CU')
        result=p.read(conn,288,{'futureCode':'CU','beginDate':'2026-09-01','endDate':'2026-09-30','pageSize':2})
        assert result['total']==5 and len(result['items'])==2
        key=cache._rows(conn,'SELECT record_key FROM open_supplementary_fact WHERE batch_id IN (SELECT batch_id FROM open_supplementary_batch WHERE product_id=288) LIMIT 1')[0]['record_key']
        conn.execute('DELETE FROM open_supplementary_fact WHERE record_key=%s',(key,));conn.commit()
        with pytest.raises(LookupError,match='manifest'):p.read(conn,288,{'futureCode':'CU'})
    finally:conn.close()


def test_official_directory_conflicts_are_quarantined_not_merged(monkeypatch, actual):
    from open_products import tail_worker as worker
    source=actual['valuation']['records']
    original=copy.deepcopy(source[0]); duplicate=copy.deepcopy(original);duplicate['vyield']='99.0'
    records=[original,duplicate,copy.deepcopy(source[1])]
    def public(url,**_):
        body={'data':{'total':3,'pageTotal':1}} if 'Count?' in url else {
            'data':{'pageSize':1000},'records':records}
        return json.dumps(body).encode()
    monkeypatch.setattr(worker,'public',public)
    result=worker.valuation_catalog('2026-11-05',client=object(),with_rows=True)
    assert result['provider_rows']==3 and result['total']==1 and result['quarantined_count']==1
    assert result['members']==[{'scope_id':'102000556','code':'102000556'}]
    assert result['issues'][0]['reason']=='duplicate_source_value_conflict'
    assert result['rows'][0]['bondcode']=='102000556'


def test_missing_source_expiry_is_not_inferred_from_command_success():
    from open_products import tail_worker as worker
    with pytest.raises(KeyError):
        worker.quality(1,'2026-11-05','2026-11-05','official',publication={})


def test_provider_page_checkpoint_is_bounded_and_checksum_protected(tmp_path,monkeypatch):
    from open_products import tail_issue_store as issues
    conn=get_connection(db_path=str(tmp_path/'checkpoint.db'));issues.migrate(conn)
    now=[1000.0];monkeypatch.setattr(issues.time,'time',lambda:now[0])
    assert issues.page(conn,'p') is None
    issues.page(conn,'p',{'records':[{'value':1}]})
    assert issues.page(conn,'p')[0]=={'records':[{'value':1}]}
    now[0]+=7201
    assert issues.page(conn,'p') is None
    now[0]=1000
    conn.execute('UPDATE open_tail_provider_page SET body_json=%s',('{"records":[]}',));conn.commit()
    with pytest.raises(ValueError,match='integrity'):issues.page(conn,'p')
    conn.close()


def test_publication_never_extends_cached_provider_evidence(tmp_path, actual):
    from open_products import tail_worker as worker
    import time
    conn=get_connection(db_path=str(tmp_path/'expiry.db'));cache.initialize(conn)
    rows=p.valuations(actual['valuation'],'2026-11-05','020005')
    expiry=time.time()+10
    result=worker.publish(conn,298,rows,'2026-11-05','2026-11-05','CFETS-public-valuation',
                          scope_kind='bond',scope_key='020005',source_expiry=expiry)
    assert result['valid_until']==expiry
    assert cache._rows(conn,'SELECT valid_until FROM open_supplementary_batch')[0]['valid_until']==expiry
    with pytest.raises(ValueError,match='expired source'):
        worker.publish(conn,298,rows,'2026-11-05','2026-11-05','CFETS-public-valuation',
                       scope_kind='bond',scope_key='020005',source_expiry=time.time()-1)
    conn.close()
