"""Real disclosed relations and official LME per-day closing stocks."""
from pathlib import Path
import pytest
from core.db_connection import get_connection
from open_products import chain_native as c,lme_native as l,announcement_archive as a,supplementary_cache as cache
R=Path(__file__).parent/'fixtures/remaining_public'

@pytest.fixture
def local(tmp_path):
 conn=get_connection(db_path=str(tmp_path/'chain.sqlite'));c.migrate(conn);cache.initialize(conn)
 yield conn
 conn.close()


def body():
 text=a.extract((R/'annual_pdf').read_bytes())
 return dict(content=text,stockCode='600519',stockName='贵州茅台',date='2026-08-15',reportPeriodEnd='2026-06-30',announcementId=2225,sourceUrl='https://static.cninfo.com.cn/finalpage/2026-08-15/1225475868.PDF')


def test_issuer_explicit_product_material_and_channel_not_industry_guesses(local):
 source=body();nodes,relations,evidence=c.extract(source)
 assert len(nodes)==5 and len(relations)==5
 grain=next(row for row in relations if row['relatedType']=='M')
 assert grain['productName']=='茅台酒' and grain['relatedName']=='高粱' and grain['relationship']==-1
 assert all('小麦'!=row['relatedName'] for row in relations) # no explicit product reference for the second material
 assert all('importance' not in row for row in relations)
 compact=''.join(source['content'].split())
 assert all(compact[item['compactStart']:].startswith(item['quote']) for item in evidence)
 c.publish(local,source)
 assert c.read(local,278,{'productName':'茅台酒'})['total']==1
 assert c.read(local,279,{'productName':'茅台酒'})['total']==3
 rows=c.read(local,280,{'stockCodes':['600519']})
 assert rows['total']==5 and rows['items'][0]['publishDate']=='2026-08-15' and rows['items'][0]['reportDateEnd']=='2026-06-30'
 with pytest.raises(ValueError):c.extract({**source,'content':'茅台酒属于白酒行业。高粱是原料。'})


def test_lme_actual_daily_closing_stock_is_not_monthly_or_warehouse(local):
 rows=l.parse((R/'lme_stocks_2026').read_bytes())
 assert len(rows)==198 and len({row['data']['tradeDate'] for row in rows})==22
 final=next(row['data'] for row in rows if row['data']['futureCode']=='CA' and row['data']['tradeDate']=='2026-09-30')
 assert final['inventoryClose']==248075 and 'warehouseLocation' not in final and 'inboundQuantity' not in final
 cache.publish(local,289,[row for row in rows if row['data']['futureCode']=='CA'],scope_kind='future',scope_key='CA',start='2026-09-01',end='2026-09-30',source='LME',method='official-close',evidence={},units={'inventoryClose':'metric tonnes'})
 assert cache.read(local,289,{'futureCodes':['CA'],'beginDate':'2026-09-01','endDate':'2026-09-30'})['total']==22


def test_latest_chain_served_past_ttl_and_hash_fail_closed(local,monkeypatch):
 source=body();clock=[1800000000];monkeypatch.setattr(c.time,'time',lambda:clock[0])
 c.publish(local,source,ttl=1000);clock[0]+=1;c.publish(local,source,ttl=1);clock[0]+=2
 c.read(local,280,{'stockCodes':['600519']})
 local.execute("UPDATE open_chain_snapshot SET body_hash='0' WHERE recorded_at=(SELECT MAX(recorded_at) FROM open_chain_snapshot)");local.commit()
 with pytest.raises(LookupError):c.read(local,280,{'stockCodes':['600519']})


def test_official_lme_warehouse_export_accounting_and_license_gate(local):
    from openpyxl import Workbook
    from io import BytesIO
    from open_products import lme_licensed
    workbook=Workbook();sheet=workbook.active;sheet.append(list(lme_licensed.HEADERS))
    # Values from the official LME historical-format guide, not a production feed.
    sheet.append(['2018-01-02','AH','Aluminium High Grade','INGO','Belgium','Antwerp',1350,0,0,1350,1050,300])
    output=BytesIO();workbook.save(output);raw=output.getvalue()
    row=lme_licensed.parse(raw)[0]['data']
    assert row['inventoryClose']==1350 and row['validWarehouseReceipt']==1050 and row['cancelledWarehouseReceipt']==300
    assert row['countryRegion']=='Belgium' and row['warehouseLocation']=='Antwerp'
    with pytest.raises(ValueError):lme_licensed.ingest(local,raw,{})
