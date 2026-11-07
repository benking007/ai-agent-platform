"""Offline complete populations, fixed periods, real sums and no renewal."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
import importlib.util
from pathlib import Path
import pytest
from core.db_connection import get_connection
from core import open_market_products as m,open_market_aggregates as a
from financial_products.archive import migrate,append,coverage
spec=importlib.util.spec_from_file_location('aggregate_fixture',Path(__file__).with_name('test_open_market_products.py'));fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
source=fixture.source


def prepare(source):
    _,path=source
    horizon=max('2026-11-06',a.current_day())
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(7,'000002.SZ','000002','万科A','SZ','equity','active',0,'CNY')")
        migrate(conn)
        for symbol,scale in [('000001.SZ',1),('000002.SZ',2)]:
            for year in range(2023,2027):
                for month,day,quarter in [('03','31',1),('06','30',2),('09','30',3),('12','31',4)]:
                    if year==2026 and month=='12':continue
                    period=f'{year}{month}{day}';publish=(datetime(year,int(month),int(day))+timedelta(days=20)).strftime('%Y%m%d')
                    append(conn,'income',dict(ts_code=symbol,end_date=period,ann_date=publish,report_type='1',total_revenue=(year-2022)*quarter*100*scale,n_income_attr_p=(year-2022)*quarter*10*scale,n_income=(year-2022)*quarter*11*scale,oper_cost=(year-2022)*quarter*50*scale))
                    append(conn,'bs',dict(ts_code=symbol,end_date=period,ann_date=publish,report_type='1',total_hldr_eqy_exc_min_int=scale*(1000+(year-2023)*100)))
            coverage(conn,'income',symbol,'2020-01-01',horizon,'complete',15)
            coverage(conn,'bs',symbol,'2020-01-01',horizon,'complete',15)
        conn.commit()
    m.save_snapshot('industry_tree','*','1900-01-01',horizon,[dict(index_code='801780.SI',industry_code='480000',industry_name='银行',level='L1')])
    m.save_snapshot('industry_members','801780.SI','1900-01-01',horizon,[dict(ts_code=symbol,l1_code='801780.SI',in_date='20200101',out_date=None) for symbol in ['000001.SZ','000002.SZ']])
    m.save_snapshot('index_weights','000300.SH','2026-10-01',horizon,[dict(index_code='000300.SH',con_code=symbol,trade_date='20261030',weight=weight) for symbol,weight in [('000001.SZ',90),('000002.SZ',10)]])
    return path


def test_index_financial_sums_actual_figures_not_index_weighted_means(source):
    path=prepare(source)
    with closing(get_connection(db_path=path)) as conn:
        result=a.collect(conn,159,'000300.SH','2025-12-31','2025-12-31')
        rows=a.query(conn,159,{'indexCode':'000300.SH','beginDate':'2025-12-31','endDate':'2025-12-31'})['items']
        assert result['constituents']==2 and rows[0]['operatingRevenue']==3600 and rows[0]['netProfit']==360
        assert rows[0]['reportPeriod']=='0112' and rows[0]['operatingRevenueYoyPct']==50
        assert rows[0]['roePct']==pytest.approx(360/3450*100)
        conn.execute("DELETE FROM open_financial_coverage WHERE symbol='000002.SZ'");conn.commit()
        with pytest.raises(m.ProductUnavailable):a.collect(conn,159,'000300.SH','2025-12-31','2025-12-31')


def test_sector_prosperity_requires_real_previous_quarter_and_no_opaque_tag(source):
    path=prepare(source)
    with closing(get_connection(db_path=path)) as conn:
        a.collect(conn,145,'480000','2025-01-01','2026-09-30')
        rows=a.query(conn,145,{'industryCode':'480000','beginDate':'2025-01-01','endDate':'2026-09-30'})['items']
        assert rows and all(row['totalTag']==sum(v for k,v in row.items() if k.endswith('Label')) for row in rows)
        assert not any('latestQtrAdjNetProfitYoyMom' in row for row in rows)
        conn.execute("UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id IN (SELECT snapshot_id FROM open_market_snapshot WHERE dataset='industry_members')");conn.commit()
        with pytest.raises(m.ProductUnavailable):a.collect(conn,145,'480000','2025-01-01','2026-09-30')


def test_sector_forecasts_same_explicit_year_and_current_complete_coverage(source):
    path=prepare(source)
    horizon=max('2026-11-06',a.current_day())
    for symbol,mult in [('000001.SZ',1),('000002.SZ',2)]:
        rows=[]
        for report,scale in [('20260901',1),('20261030',1.1)]:
            for year in [2026,2027,2028]:rows.append(dict(ts_code=symbol,report_date=report,report_title='明确年度',org_name='机构甲',quarter=str(year)+'Q4',np=mult*scale*10,op_rt=mult*scale*100,eps=scale,roe=scale*10))
        m.save_snapshot('stock_forecasts',symbol,'2020-01-01',horizon,rows)
    with closing(get_connection(db_path=path)) as conn:
        a.collect(conn,125,'480000','2026-11-06',horizon)
        row=a.query(conn,125,{'industryCode':'480000'})['items'][0]
        assert row['tYear']=='2025' and row['tPlus1YNetProfit']==pytest.approx(330000)
        a.collect(conn,146,'480000','2026-10-30','2026-10-30')
        row=a.query(conn,146,{'industryCode':'480000','beginDate':'2026-10-30','endDate':'2026-10-30'})['items'][0]
        assert row['netProfitT1Mom']==pytest.approx(.1) and row['netProfitT1MomTag']==1
        assert row['epsT2Mom']==pytest.approx(.1) and 'prosperity' not in row
