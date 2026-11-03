"""Large Kaipanla results must stay valid JSON and keep warnings/continuation."""
import json
from pathlib import Path

from app.kaipanla_tool_output import compact_kaipanla_response


def test_real_institution_metrics_keep_semantic_limits_and_continuation():
    path=Path(__file__).resolve().parents[2]/'fin_data/tests/fixtures/kaipanla/filtered_tag_20.json'
    raw=json.loads(path.read_text())
    rows=[{'symbol':r[0],'name':r[1],'raw_row':r,'raw_tag_row':cells,
           'metrics':{'increase_ratio':float(cells[2]),'total_holding':float(cells[4]),'float_share_ratio':float(cells[5])}}
          for r,cells in zip(raw['list'],raw['TSZBlist'])]
    warnings=['extended_units_unverified','institution_period_conflict','report_period_unverified']
    payload={'available':True,'dataset':'institution_ranking','scope':'801159','items':rows,
             'row_count':1310,'upstream_total':1310,'is_complete':True,'offset':20,'total_matches':1310,
             'semantic_status':'partial','semantic_warnings':warnings,
             'institution_context':{'period_status':'conflicting_labels','report_period':None,'increase_amount':None},
             'field_schema':[{'key':str(i),'label':title.split(',')[1],'unit':None,'report_period':None,'raw_header':title}
                             for i,title in enumerate(raw['TSZBTitle'])]}
    text=compact_kaipanla_response('/api/v1/kaipanla/institution-ranking',payload,{},max_chars=2500)
    result=json.loads(text)
    assert len(text)<=2500 and result['semantic_warnings']==warnings
    assert result['institution_context']['report_period'] is None
    assert 0<result['displayed_count']<30
    assert result['next_offset']==20+result['displayed_count']
    assert result['is_complete'] is True and result['total_matches']==1310
    assert 'raw_row' not in result['items'][0]


def test_monitor_paging_never_hides_global_health_or_loses_alerts():
    datasets=[{'dataset':'tag_stocks','scope':f'801159:{i}','status':'failed','reason_code':'upstream_error',
               'row_count':None,'data_date':None,'semantic_status':None,'semantic_warnings':[]}
              for i in range(50)]
    alerts=[{'incident_key':f'{i:020d}','dataset':'tag_stocks','scope':row['scope'],'severity':'critical',
             'code':'upstream_error','action':'inspect_collector_and_evidence'} for i,row in enumerate(datasets)]
    offset,seen=0,set()
    while offset is not None:
        data={'ready':False,'status':'failed','state_token':'stable','coverage':{'required_scopes':50},
              'counts':{'failed':50},'datasets':datasets[offset:],'alerts':alerts[offset:],
              'offset':offset,'total_matches':50,'next_offset':None}
        text=compact_kaipanla_response('/api/v1/kaipanla/monitor',data,{},max_chars=2000)
        page=json.loads(text)
        assert len(text)<=2000 and page['counts']['failed']==50 and page['state_token']=='stable'
        assert page['ready'] is False and page['displayed_count']>0
        for alert in page['alerts']:
            key=alert[page['alert_columns'].index('incident_key')]
            assert key not in seen
            seen.add(key)
        offset=page['next_offset']
    assert len(seen)==50


def test_other_sources_unchanged_and_missing_cache_errors_remain_readable():
    assert compact_kaipanla_response('/api/v1/findata/stock/basic',{'items':[]},{}) is None
    data={'available':False,'status':'restricted','reason_code':'tag_restricted','items':[]}
    result=json.loads(compact_kaipanla_response('/api/v1/kaipanla/tag-stocks',data,{}))
    assert result['reason_code']=='tag_restricted' and result['displayed_count']==0


def test_deep_analysis_keeps_dimensions_warnings_and_continuation():
    source='/api/v1/kaipanla/stock-deep-analysis'
    sections=[{'key':str(i),'title':'机构持仓','status':'observed','coverage':{'full_market':False},
               'warnings':['institution_period_conflict'],
               'evidence':[{'ref':'tag_stocks/801159:20','data_date':'2026-11-02','warnings':['institution_period_conflict'],
                            'institution_context':{'report_period':None,'increase_amount':None},
                            'metrics':{'increase_ratio':12.48},
                            'field_schema':[{'key':'increase_ratio','label':'增仓比例','unit':None,'report_period':None}]}]}
              for i in range(10)]
    data={'analysis_name':'个股深度分析','available':True,'ready':True,'status':'ready','stock':{'symbol':'601138'},
          'coverage':{'full_market':False},'warnings':['institution_period_conflict'],
          'sections':sections,'offset':0,'total_matches':10}
    text=compact_kaipanla_response(source,data,{},max_chars=2200)
    result=json.loads(text)
    assert len(text)<=2200 and result['analysis_name']=='个股深度分析'
    assert result['warnings']==['institution_period_conflict']
    assert 0<result['displayed_count']<10 and result['next_offset']==result['displayed_count']
    assert result['sections'][0]['evidence'][0]['institution_context']['report_period'] is None


def test_incomplete_analysis_never_exposes_sample_metrics_as_report_data():
    missing=[{'section':'valuation','feature':str(i),'reason_codes':['universe_coverage_unverified'],
              'scope_diagnostics':[{'ref':'tag_stocks/801159:7','reason_codes':['universe_coverage_unverified']}]*100}
             for i in range(15)]
    data={'analysis_name':'个股深度分析','available':False,'ready':False,'has_evidence':True,
          'status':'not_ready','reason_code':'analysis_coverage_incomplete','stock':{'symbol':'600570'},
          'completeness':{'status':'incomplete','missing_sections':['valuation'],'missing_reasons':missing},
          'sections':[{'key':'auction','evidence':[{'auction':{'record_count':199}}]}]}
    text=compact_kaipanla_response('/api/v1/kaipanla/stock-deep-analysis',data,{},max_chars=2000)
    result=json.loads(text)
    assert len(text)<=2000
    assert result['available'] is False and result['ready'] is False and result['has_evidence'] is True
    assert result['completeness']['reason_codes']==['universe_coverage_unverified']
    assert len(result['completeness']['missing_features'])==15
    assert result['displayed_count']==0 and result['next_offset'] is None
    assert 'sections' not in result and '199' not in text


def test_legacy_partial_analysis_without_ready_also_fails_closed():
    data={'available':True,'status':'partial','sections':[{'key':'auction','evidence':[]} ]}
    result=json.loads(compact_kaipanla_response('/api/v1/kaipanla/stock-deep-analysis',data,{}))
    assert result['ready'] is False and result['available'] is False and result['status']=='not_ready'
    assert result['reason_code']=='analysis_coverage_incomplete'


def test_monitor_keeps_business_gate_and_global_coverage_alert_on_every_page():
    missing=[{'section':'growth','feature':str(i),'reason_codes':['universe_coverage_unverified'],
              'scope_diagnostics':[{'ref':'tag_stocks/801159:13'}]*100} for i in range(15)]
    data={'ready':False,'collection_ready':True,'ready_for':'stock_deep_analysis','status_scope':'collection',
          'health':{'collection':{'ready':True},'analysis':{'ready':False,'status':'not_ready',
                    'completeness':{'status':'incomplete','missing_sections':['growth'],'missing_reasons':missing}}},
          'datasets':[{'dataset':'tag_stocks','scope':'801159:13','status':'healthy'}],
          'alerts':[{'dataset':'stock_deep_analysis','scope':'required_research_contract',
                     'incident_key':'global-gate','code':'analysis_coverage_incomplete'}],
          'offset':1,'total_matches':2}
    text=compact_kaipanla_response('/api/v1/kaipanla/monitor',data,{},max_chars=2500)
    result=json.loads(text)
    assert len(text)<=2500 and result['ready'] is False and result['collection_ready'] is True
    assert result['health']['analysis']['completeness']['reason_codes']==['universe_coverage_unverified']
    assert result['alerts'][0][result['alert_columns'].index('incident_key')]=='global-gate'
