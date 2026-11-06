"""Transparent original-forecast consensus; no commercial identity/score guesses."""
from copy import deepcopy
from datetime import date
from typing import Literal
import json,re
from pydantic import Field,model_validator
from .contracts import PageRequest,StockCode
from .calendar_expansion import today
from .catalog_source import reference_catalog
from .reference_models import compile_model
from .errors import APIError


class ConsensusRequest(PageRequest):
    stockCodes:list[StockCode]=Field(min_length=1,max_length=20)
    beginDate:date=Field(default=date(2020,1,1),ge=date(2020,1,1))
    endDate:date|None=None
    @model_validator(mode='after')
    def check(self):
        end=self.endDate or today()
        if len({code.split('.')[0] for code in self.stockCodes})!=len(self.stockCodes) or self.beginDate>end or (end-self.beginDate).days>3660 or end>today():raise ValueError('Invalid consensus scope/date window')
        return self

class MomentumRequest(ConsensusRequest):
    reportScope:Literal[1]=1

class EstimateRequest(ConsensusRequest):
    reportType:Literal[2]=2
    subjectCode:Literal[51020,51030,51310]

class RatingRequest(ConsensusRequest):
    reportType:Literal[2]=2

FIELDS={
 282:set('publishDate stockCode stockName reportYear consensusEpsFy1 consensusEpsFy2 consensusEpsFy3 consensusNetProfitFy1 consensusNetProfitFy2 consensusNetProfitFy3 consensusRevenueFy1 consensusRevenueFy2 consensusRevenueFy3 consensusRoeFy1 consensusRoeFy2 consensusRoeFy3 consensusPeFy1 consensusPeFy2 consensusPeFy3 consensusRatingScore'.split()),
 283:set('publishDate stockCode stockName reportScope netProfitChgPct1w netProfitChgPct2w netProfitChgPct1m netProfitChgPct2m netProfitChgPct3m opRevenueChgPct1w opRevenueChgPct2w opRevenueChgPct1m opRevenueChgPct2m opRevenueChgPct3m ratingMomentum1m ratingMomentum2m ratingMomentum3m'.split()),
 284:set('publishDate stockCode stockName subjectCode forecastYear consensusEstMean consensusEstMeanRaw estInstNum estHigh estLow estStd estDispersion'.split()),
 285:set('publishDate stockCode stockName conGrdCoef strongBuyNum buyNum holdNum sellNum strongSellNum attAnaNum anaMoodIdx'.split())}
NOTES='独立platform-explicit-fy-institution-consensus-v1：Tushare report_rc原始研报，180自然日内每个原文机构名称的最近一份、等机构权重；同日冲突拒绝。逐财年逐指标仅统计该机构实际披露的非空值，不以零补缺；每指标人口可能不同。仅明确YYYYQ4年度预测，万元金额转元，EPS元/股、ROE源百分数，未证实年度和字段不填。FY的T锚定该日实际已披露最近年报；预测净利润按该来源研报归母口径，预测营业收入保留op_rt总收入源口径，不与三表其他净利润混合。按真实研报日期输出事件点，不伪造每日插值；当前重建含补录，不承诺历史录入时点PIT。'
OPERATIONS=[];OVERRIDES={}
for entry in reference_catalog()['operations']:
    n=entry['number']
    if n not in FIELDS:continue
    schema=deepcopy(entry['responseSchema']);item=schema['properties']['data']['items'];item['properties']={key:value for key,value in item['properties'].items() if key in FIELDS[n]}
    OPERATIONS.append(dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',source_path='/market-consensus/'+str(n),
        mapper='native_consensus_'+str(n),request={283:MomentumRequest,284:EstimateRequest,285:RatingRequest}.get(n,ConsensusRequest),
        row=compile_model('NativeConsensusRow'+str(n),item,response=True),response_model=compile_model('NativeConsensusResponse'+str(n),schema,response=True),paginated=True,coverage='partial',description=NOTES))
    if n==284:OPERATIONS[-1]['description']+=' 仅公司报告reportType=2；51020归母预测净利润、51030预测总收入、51310预测营业利润。每年度该指标的全部非空机构预测参与，estInstNum为真实该指标机构数；总体标准差、分歧度=标准差/绝对均值，均值0时省略分歧度；未另做摊薄调整。'
    if n==285:OPERATIONS[-1]['description']+=' 仅reportType=2；公开评级词典映射强烈买入1/买入及增持2/持有中性3/减持卖出4/强烈卖出5，综合评级为算术均值；情绪指数=(正向机构−负向机构)/全部已评级机构，非供应商原厂评级系数。仅明确可映射的中英文评级参与，未知/无评级/区间操作排除，attAnaNum只计入明确评级人口，不归零或当中性。'
    if n==283:OPERATIONS[-1]['description']+=' 仅reportScope=1；同一明确财年与同机构交集比较，金额修正率=(新均值−旧均值)/绝对旧均值，小数；评级动能=(旧评级均值−新评级均值)/4。月份按自然月回溯，不编造跨股票排名。'


def source_params(op,request):
    if not op.mapper.startswith('native_consensus_'):return None
    return {'query_json':json.dumps(request.model_dump(mode='json',exclude_none=True),ensure_ascii=False,separators=(',',':'))}


def map_response(op,request,body):
    if not op.mapper.startswith('native_consensus_'):return None
    n=int(op.mapper.rsplit('_',1)[1])
    try:
        if body.get('source')!='native_market_consensus' or type(body.get('product')) is not int or body['product']!=n or body.get('methodology')!='platform-explicit-fy-institution-consensus-v1':raise ValueError('Consensus source mismatch')
        page,size=request.pageNum,request.pageSize;total=body['total'];raw=body['items'];end=request.endDate or today()
        if type(total) is not int or total<0 or type(body.get('page')) is not int or body['page']!=page or type(body.get('page_size')) is not int or body['page_size']!=size or not isinstance(raw,list) or len(raw)!=min(size,max(0,total-(page-1)*size)):raise ValueError('Consensus page mismatch')
        symbols=body.get('symbols')
        if not isinstance(symbols,list) or len(symbols)!=len(request.stockCodes) or any(not isinstance(symbol,str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol) for symbol in symbols) or len(set(symbols))!=len(symbols) or any(not any(symbol==code if '.' in code else symbol.split('.')[0]==code for symbol in symbols) for code in request.stockCodes):raise ValueError('Unverified consensus roles')
        if body.get('coverage_start')!=request.beginDate.isoformat() or body.get('coverage_end')!=end.isoformat():raise ValueError('Consensus date coverage mismatch')
        selected={code.split('.')[0] for code in request.stockCodes};output=[]
        for row in raw:
            if row.get('stockCode') not in selected or not request.beginDate<=date.fromisoformat(row['publishDate'])<=end:raise ValueError('Consensus observation outside query')
            if not any(key in FIELDS[n]-{'stockCode','stockName','publishDate','reportYear','subjectCode','forecastYear','reportScope'} and value is not None for key,value in row.items()):raise ValueError('No actual consensus measure')
            if n==284 and (row.get('subjectCode')!=request.subjectCode or type(row.get('estInstNum')) is not int or row['estInstNum']<1):raise ValueError('Invalid estimate population/subject')
            output.append(op.row.model_validate(row).model_dump(mode='json',exclude_none=True))
        return dict(code=0,message='ok',data=output,pageNum=page,pageSize=size,totalCount=total)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:raise APIError(503,50302,'预测统计来源或字段未通过核验') from exc


def example_for(op):
    if not op.mapper.startswith('native_consensus_'):return None
    n=int(op.mapper.rsplit('_',1)[1]);value={'stockCodes':['600519.SH'],'beginDate':'2026-10-01','endDate':'2026-11-05','pageNum':1,'pageSize':100}
    if n==283:value['reportScope']=1
    if n==284:value.update(reportType=2,subjectCode=51030)
    if n==285:value['reportType']=2
    return value
