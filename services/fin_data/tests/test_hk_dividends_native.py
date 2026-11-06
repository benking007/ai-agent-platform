"""Exact document identity, original currency and complex-distribution boundary."""
from contextlib import closing
import importlib.util
from pathlib import Path
import pytest
from core import open_market_products as store
from crawl.open_hk_dividends import parse

spec=importlib.util.spec_from_file_location('hk_dividend_fixture',Path(__file__).with_name('test_open_market_products.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
source=fixture.source


def document(plan='每股5.3港元',progress='实施完成',code='00700'):
    return (f'<title>腾讯控股(HK0700) 分红派息</title><script>var stockcode = "{code}";</script>'
      '<table><tr><th>公告日期</th><th>方案</th><th>除净日</th><th>派息日</th><th>过户日期起止日</th><th>类型</th><th>进度</th></tr>'
      f'<tr><th>2026-03-18</th><td>{plan}</td><td>2026-05-15</td><td>2026-06-01</td><td>2026-05-19</td><td>2026-05-20</td><td>年报</td><td>{progress}</td><td>否</td></tr></table>').encode()


def test_actual_implemented_cash_dividend_preserves_original_currency_and_does_not_guess_fiscal_year(source):
    client,_=source;raw=document();rows=parse(raw,'00700.HK')
    assert rows[0]['cash_original']==5.3 and rows[0]['currency']=='HKD'
    store.save_snapshot('hk_dividends','00700.HK','1900-01-01','2026-11-05',rows,provider='ths')
    r=client.get('/api/open-data/v1/market-products/hk_dividends',params={'codes':'00700','end_date':'2026-11-05'})
    assert r.status_code==200,r.text
    row=r.json()['items'][0]
    assert row['stockCode']=='00700' and row['cashDividendPerShareOrig']==5.3 and row['currencyCode']=='HKD'
    assert row['exDate']=='2026-05-15' and 'fiscalYear' not in row and 'cashDividendPerShare' not in row
    with pytest.raises(ValueError):store.save_snapshot('hk_dividends','00700.HK','1900-01-01','2026-11-05',rows)


def test_wrong_issuer_or_schema_rejected_and_in_kind_rights_not_relabelled_cash():
    with pytest.raises(ValueError):parse(document(code='00005'),'00700.HK')
    assert parse(document(plan='每10股股份获发1股美团B类普通股'),'00700.HK')==[]
    assert parse(document(progress='预案'),'00700.HK')==[]
    with pytest.raises(ValueError):parse(document().replace('方案'.encode(),'其他'.encode()),'00700.HK')
