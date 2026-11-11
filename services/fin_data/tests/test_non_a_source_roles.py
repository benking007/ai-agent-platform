"""Official share-class facts exclude B shares without prefix-based guessing."""
from pathlib import Path
from copy import deepcopy
import json
import pytest
from core import non_a_source_roles as source,open_platform_bootstrap as base,open_announcement_catalog as catalog
from core.db_connection import get_connection
RAW=json.loads((Path(__file__).parent/'fixtures/exchange_non_a/sse_b_20261106.json').read_text())


def test_real_sse_b_share_fields_and_complete_count():
 rows=source.parse_sse(RAW)
 assert len(rows)==41 and next(r for r in rows if r['symbol']=='900939.SH')['share_class']=='B'
 bad=deepcopy(RAW);bad['result'][0]['STOCK_TYPE']='1'
 with pytest.raises(ValueError):source.parse_sse(bad)
 bad=deepcopy(RAW);bad['pageHelp']['total']+=1
 with pytest.raises(ValueError):source.parse_sse(bad)


def test_missing_b_share_inventory_is_not_ready_and_stays_offline(tmp_path,monkeypatch):
 c=get_connection(db_path=str(tmp_path/'empty.db'));base.migrate(c,mysql=False)
 def fetch(*_args, **_kwargs):
  raise AssertionError('read path called the exchange')
 monkeypatch.setattr(source,'fetch',fetch)
 with pytest.raises(LookupError,match='not collected'):
  source.proven_non_a(c,'900939.SH')
 c.close()


def test_non_a_source_proof_excludes_only_exact_names_never_all_900_prefixes(tmp_path,monkeypatch):
 c=get_connection(db_path=str(tmp_path/'roles.db'));base.migrate(c,mysql=False);catalog.migrate(c)
 base.save_audit(c,'official_b_share','SH',source.parse_sse(RAW))
 assert source.proven_non_a(c,'900939.SH')
 assert not source.proven_non_a(c,'900001.SH')
 # The source D feed can include a noncanonical T identity; never strip it.
 def call(api,**query):
  if api=='stock_basic':return [{'ts_code':'T600018.SH','list_status':'D'}]
  return [{'ts_code':'900939.SH','ann_date':'20261105','title':'真实B股公告','url':'https://static.cninfo.com.cn/finalpage/2026-11-05/1234567890.PDF'}]
 c.execute("INSERT INTO core_instruments(symbol,code,name,market,instrument_type,governance_flag,currency,is_index) VALUES('600519.SH','600519','贵州茅台','SH','equity','active','CNY',0)");c.commit()
 result=catalog.collect(c,'2026-11-05',call=call)
 assert result['rows']==0 and result['excluded_non_target_rows']==1
 def unknown(api,**query):
  if api=='stock_basic':return [{'ts_code':'T600018.SH','list_status':'D'}]
  return [{'ts_code':'600018.SH','ann_date':'20261105','title':'无权威角色','url':'https://static.cninfo.com.cn/finalpage/2026-11-05/1234567891.PDF'}]
 with pytest.raises(ValueError,match='master refresh'):catalog.collect(c,'2026-11-05',call=unknown)
 c.close()
