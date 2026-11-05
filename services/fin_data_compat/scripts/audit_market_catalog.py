#!/usr/bin/env python3
"""Regenerate market-domain native bindings and concrete remaining source queue."""
import argparse,json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from compat.registry import OPERATIONS,catalog,MAPPING_VERSION
from compat import market_products

SCOPE=set(range(3,33))|set(range(85,160))|set(range(171,186))|{300}
REASONS={
 8:'需要证券状态变更公告的生效日/撤销日和事件类别；当前master/list_status及namechange不能证明完整上市状态事件。',
 31:'需要实时逐笔/分组资金流及明确更新时间；收盘moneyflow不能冒充盘中实时资金。',
 91:'原文解套算法/获利盘成本/规则参数未给出，不能从买卖信号改名。需定义可验收平台方法或接授权算法。',
 92:'解套统计依赖91的已确认信号及持有期/成本规则，不能用普通涨幅凑数。',
 93:'需要指定评级机构/评级日期/等级/版本与分发授权，普通财务得分不是ESG。',
 95:'需结构化处罚公告、当事方、违法事实和罚款数，不把负面新闻或情绪识别当法定处罚。',
 96:'需重大合同事件的签订日期/金额/履约对象，不把经营收入或新闻提及当合同。',
 98:'需诉讼仲裁案号/当事方/涉案金额/进展，普通公告索引不足以还原事实。',
 103:'margin_secs只有当日名单，没有担保证券折算率和发布/生效日期；需交易所折算率原始表适配。',
 104:'margin_target采集和映射代码已建，但官方实测返回40101，尚未取得可核验的B/S类别及in/out真实记录；margin_secs不能替代纳入/退出事件。',
 105:'stk_holdertrade可用于高管增减持，但需明确计划/实施阶段及股数单位与实际变动日期；不把预案当已执行、公告日当成交日。',
 108:'需关联交易对象/关联关系/交易金额/审批事件源，不由股东重合推断。',
 109:'需配股公告的每股比例、配股价、登记/上市日；dividend送转不是配股。',
 112:'需配股认购实际股份/承销余额/募集金额，不把公开增发配售当配股结果。',
 114:'daily_basic总股本是日度观察，不能证明法律意义的股本变更生效日与A/B股拆分。',
 117:'股权质押和冻结是不同法律事件，需要冻结/解冻/司法主体事实源。',
 118:'需完整机构持股总体及机构类别映射，十大股东子集不能冒充全体机构流通A股比例。',
 120:'需吸收合并公告方案、主体、换股/对价及实施节点；增发目的文本不等于合并事实。',
 121:'需要要约收购公告的期限/价格/对手方/收购比例，不把普通股东增持当要约。',
 124:'现有THS概念日线不是原文jy/cls概念实时口径；需完整RT概念报价及角色桥。',
 125:'需要行业预测方法及独立未来输入，不把行业实际走势当预测。',
 127:'同124，批量概念RT还需原文概念体系编码、实时完整范围。',
 129:'需全有效行业成分RT同一时点完整快照和排序/领涨统计；行业指数RT并非成员完整快照。',
 130:'需原文jy/cls概念成员与全部成员RT完整性，不按名字把THS集合替代。',
 141:'原文市场温度/高低价风格相关×动量公式未定义，需版本透明且验收的时间窗/归一化/缺样规则。',
 142:'需ETF完整持仓分母与报告期、NAV/资产口径、基金角色和行业有效关系；只有前十大不够总体行业暴露。',
 143:'需原文CLS概念成员与ETF完整持仓报告；THS名字不能替代CLS代码。',
 144:'可建设“完整概念成员∩行业有效成员”市值加权，但需原文概念体系桥及同日完整市值分母，当前最新关系不证明历史。',
 145:'需要完整行业季度TTM与滞后季度全体分母；年报均值不能生成环比/短期景气标签。',
 146:'依赖分析师一致预测跨月版本及证券身份，当前实际财报不是未来T+1/T+2一致预测。',
 158:'指数行业权重需要真实生效的完整指数权重及当日行业关系；月度观察点不是合同startDate/endDate有效期。',
 159:'需要完整同日/同报告期指数成员和财务分母，再复用财务TTM内核；部分成员指标不能当整指数财务。',
 174:'hk_basic只有当前简称，不能生成中英文曾用名及变更公告/生效日期。',
 175:'需港股转板公告前后证券角色、上市日期及GEM最后交易日，不从当前主板标识猜事件。',
 184:'Tushare当前公开HK目录没有逐次每股分红/除净/派息日接口；HK cashflow总派息金额不是每股分红事件。需香港交易所/公司公告或许可事件源适配。',
 185:'需港股股本变更事件与普通股/H股/特殊股等明确拆分；hk_daily_adj日度total_share观察不是全部股本事件。'
}


def document():
    operations={(o.method,o.path):o for o in OPERATIONS}
    rows=[]
    for item in catalog()['operations']:
        if item['number'] not in SCOPE:continue
        op=operations.get((item['method'],item['path'].removeprefix('/api/compat/v1')))
        native=op is not None and op.coverage in {'full','partial'}
        row={k:item[k] for k in ('id','number','operationId','name','categoryPath','method','path','status','coverage')}
        row['native_source_implemented']=native
        row['actual_fields']=list(op.row.model_fields) if native and op.row else []
        row['actual_parameters']=list(op.request.model_fields) if native else []
        row['implementation_note']=op.description if native else REASONS.get(item['number'],'原始字段与来源口径尚需逐项核验，不提供伪造数据。')
        row['evidence']=[{'path':'services/fin_data_compat/compat/market_products.py','anchor':f" {item['number']}:("},{'path':'services/fin_data/core/open_market_products.py','anchor':'def query('}] if native and item['number'] in market_products.SPECS else ([{'path':'services/fin_data_compat/compat/registry.py','anchor':'OPERATIONS'}] if native else [])
        rows.append(row)
    return {'mapping_version':MAPPING_VERSION,'scope':'A股市场/技术/公司行为/行业/指数/港股及300','native_source_count':sum(r['native_source_implemented'] for r in rows),'source_pending_count':sum(not r['native_source_implemented'] for r in rows),'operations':rows}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--write',action='store_true');args=parser.parse_args()
    body=document()
    if args.write:
        (ROOT/'contracts/market_domain_readiness.json').write_text(json.dumps(body,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'mapping_version':body['mapping_version'],'native_source_count':body['native_source_count'],'pending':[r['number'] for r in body['operations'] if not r['native_source_implemented']]},ensure_ascii=False))
if __name__=='__main__':main()
