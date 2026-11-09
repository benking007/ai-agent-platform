"""Observed-cohort financial/theme aggregates; explicit methodology and subsets."""
from copy import deepcopy
from datetime import date
from typing import Literal
import json
from pydantic import BaseModel,Field,model_validator
from .contracts import PageRequest,StockCode,distinct_market_qualified_codes
from .calendar_expansion import today
from .catalog_source import reference_catalog
from .reference_models import compile_model
from .errors import APIError


class IndustryRequest(BaseModel):
    model_config={'extra':'forbid'}
    industryCode:str=Field(pattern=r'^[0-9]{6}$')

class IndustryHistory(IndustryRequest,PageRequest):
    beginDate:date=Field(default=date(2020,1,1),ge=date(2020,1,1))
    endDate:date|None=None
    @model_validator(mode='after')
    def check(self):
        end=self.endDate or today()
        if self.beginDate>end or end>today() or (end-self.beginDate).days>3660:raise ValueError('Invalid aggregate window')
        return self

class IndexFinance(PageRequest):
    indexCode:StockCode|None=None
    indexCodes:list[StockCode]|None=Field(default=None,min_length=1,max_length=20)
    beginDate:date=Field(default=date(2020,1,1),ge=date(2020,1,1))
    endDate:date|None=None
    @model_validator(mode='after')
    def check(self):
        if (self.indexCode is None)==(self.indexCodes is None):raise ValueError('Choose one index selector')
        codes=self.indexCodes or [self.indexCode];end=self.endDate or today()
        if not distinct_market_qualified_codes(codes) or self.beginDate>end or end>today() or (end-self.beginDate).days>3660:raise ValueError('Invalid index/window')
        return self

class IndustryThemes(PageRequest):
    industryCodes:list[str]=Field(min_length=1,max_length=20)
    industryLevel:Literal[1,2,3]=1
    beginDate:date|None=None
    endDate:date|None=None
    minTotalCapWeight:float=Field(default=0,ge=0,le=1,allow_inf_nan=False)
    @model_validator(mode='after')
    def check(self):
        import re
        if any(not re.fullmatch(r'[0-9]{6}',code) for code in self.industryCodes) or len(set(self.industryCodes))!=len(self.industryCodes):raise ValueError('Invalid industry scope')
        if self.beginDate not in {None,today()} or self.endDate not in {None,today()}:raise ValueError('Current THS/SW observation is not historical PIT')
        return self

FIELDS={125:set('industryCode industryName indSystem tYear netProfitTY tPlus1YNetProfit tPlus2YNetProfit tPlus3YNetProfit pre1YNetIncome pre2YNetIncome pre3YNetIncome pre4YNetIncome tYearBusinessIncome tPlus1YBusinessIncome tPlus2YBusinessIncome tPlus3YBusinessIncome tMinus1YBusinessIncome t2YBusinessIncome t3YBusinessIncome t4YBusinessIncome'.split()),
144:set('date industryCode industryType industryName industryLevel conceptCode conceptName weightTotalCap weightFreeFloatCap'.split()),
145:set('industryCode industryName reportYear reportPeriod roeTtmQoqGrowth roeTtmQoqGrowthLabel grossMarginTTMMoMGrowth grossMarginTTMMoMGrowthLabel ttmNetProfitMarginQoq ttmNetProfitMarginQoqLabel latestQtrNetProfitYoyQoq latestQtrNetProfitYoyQoqLabel latestQtrOpIncomeYoyQoq latestQtrOpIncomeYoyQoqLabel totalTag'.split()),
146:set('industryCode industryName publishDate industrySystem netProfitT1Mom netProfitT1MomTag epsT1Mom epsT1MomTag roeT1Mom roeT1MomTag revenueT1Mom revenueT1MomTag netProfitT2Mom netProfitT2MomTag epsT2Mom epsT2MomTag roeT2Mom roeT2MomTag revenueT2Mom revenueT2MomTag'.split()),
159:set('indexCode reportYear reportPeriod reportDate operatingRevenue netProfit roePct roeTtmPct operatingRevenueYoyPct netProfitYoyPct'.split())}
FIELDS[125].update('t3yNetIncomeGrowthRate tMinus2YNetProfitGrowthRate t1YNetProfitGrowthRate tYearNetProfitGrowthRate tPlus1YNetProfitGrowthRate tPlus2YNetProfitGrowthRate tPlus3YNetProfitGrowthRate t3YBusinessIncomeGrowthRatePct t2YBusinessIncomeGrowthRatePct t1YBusinessIncomeGrowthRatePct tYearBizIncomeGrowthRatePct tPlus1YBusinessIncomeGrowthRatePct tPlus2YBusinessIncomeGrowthRatePct tPlus3YBusinessIncomeGrowthRatePct'.split())
COMMON='独立complete-observed-cohort-aggregate-v1，离线物化；当前已观察的完整成份人口，不冒充历史调仓PIT。收入统一营业总收入，利润明确归母口径（145净利率用合并净利润），CNY元；先逐成员核验完整源窗口及原始披露日期/证券，再聚合，不用未采集成份缩小分母。实际字段子集，非供应商闭源算法复刻。'
NOTES={125:'申万当前完整成份均需完整研报采集（真实无研报可明确空）；仅其中有研报覆盖的公司构成研究人口，T为该人口共同已披露最近年报年度。各FY指标要求所有该研究人口都有该财年非空预测，再求和；历史年报金额使用同公司人口，不编造全市场排名/滚动12月。',
144:'仅industryCodes正向、当前观察日，申万完整有效成份与THS当前N概念交叉；概念为THS原始代码（不是CLS C01）。分母为同一实际最近交易日完整行业总市值/流通市值，返回0..1比例，minTotalCapWeight同口径；不把最新分类回灌历史。',
145:'所有当前成份完整同报告期合计后算比率：TTM净利率=TTM合并净利润/TTM营业总收入，毛利率=(TTM营业总收入−TTM营业成本)/TTM营业总收入；ROE=TTM归母净利/期初末归母权益均值。同比/环比增长=(新−旧)/绝对旧值，零基省略；各环比≥1%标签1、≤−1%标签−1、其余0，总标签为已计算项标签和。扣非底层未证不填。',
146:'180日机构最新报告等权；月度修正按同一财年、同公司、同机构交集的预测比较，全部被研究公司须有可比原始数字。净利润/收入采用公司金额合计，EPS/ROE是明确独立的等公司算术均值修正（不把异股本EPS相加当金额）；≥1%上调1、≤−1%下调−1，否则0。不伪造未知prosperity综合分。',
159:'成份以最近真实完整指数权重日的全部证券身份为准，权重合100%才接受；重算该固定人口历史财报合计，不用单股指标算术平均冒充指数总体。ROE为归母利润合计/归母权益期初末均值合计，按累计或TTM分别计算；同比取上年同报告期且同人口，负利润分母取绝对值。'}
OPERATIONS=[];OVERRIDES={}
for entry in reference_catalog()['operations']:
    n=entry['number']
    if n not in FIELDS:continue
    schema=deepcopy(entry['responseSchema']);item=schema['properties']['data']['items'];item['properties']={key:value for key,value in item['properties'].items() if key in FIELDS[n]}
    if n in {145,159}:item['properties']['reportPeriod']['enum']=['0103','0106','0109','0112']
    if n==144:item['properties']['industryLevel']['enum']=[1,2,3]
    spec=dict(id=entry['operationId'],name=entry['title'],path=entry['path'],method=entry['method'],upstream='findata',source_path='/market-aggregates/'+str(n),mapper='native_aggregate_'+str(n),
        request={125:IndustryRequest,144:IndustryThemes,145:IndustryHistory,146:IndustryHistory,159:IndexFinance}[n],row=compile_model('NativeAggregateRow'+str(n),item,response=True),response_model=compile_model('NativeAggregateResponse'+str(n),schema,response=True),paginated=n!=125,coverage='partial',description=COMMON+NOTES[n])
    if n==146:spec['query_fields']=('industryCode','beginDate','endDate')
    OPERATIONS.append(spec)


def source_params(op,request):
    if not op.mapper.startswith('native_aggregate_'):return None
    return {'query_json':json.dumps(request.model_dump(mode='json',exclude_none=True),ensure_ascii=False,separators=(',',':'))}


def map_response(op,request,body):
    if not op.mapper.startswith('native_aggregate_'):return None
    n=int(op.mapper.rsplit('_',1)[1])
    try:
        if body.get('source')!='native_market_aggregate' or type(body.get('product')) is not int or body['product']!=n or body.get('methodology')!='complete-observed-cohort-aggregate-v1':raise ValueError('Aggregate identity mismatch')
        page,size=getattr(request,'pageNum',1),getattr(request,'pageSize',100);total=body['total'];rows=body['items']
        if type(total) is not int or total<0 or type(body.get('page')) is not int or body['page']!=page or type(body.get('page_size')) is not int or body['page_size']!=size or not isinstance(rows,list) or len(rows)!=min(size,max(0,total-(page-1)*size)):raise ValueError('Invalid aggregate pagination')
        codes=([request.indexCode] if request.indexCode else request.indexCodes) if n==159 else request.industryCodes if n==144 else [request.industryCode]
        selected={code.split('.')[0] for code in codes};output=[]
        expected_end=getattr(request,'endDate',None) or today();expected_start=getattr(request,'beginDate',None) or (expected_end if n in {125,144} else date(2020,1,1))
        if body.get('scopes')!=[code.split('.')[0] for code in codes] or body.get('coverage_start')!=expected_start.isoformat() or body.get('coverage_end')!=expected_end.isoformat():raise ValueError('Aggregate full requested coverage mismatch')
        for row in rows:
            if row.get('indexCode' if n==159 else 'industryCode') not in selected:raise ValueError('Aggregate requested role mismatch')
            if not any(key not in {'indexCode','industryCode','industryName','industryType','industryLevel','conceptCode','conceptName','date','publishDate','reportYear','reportPeriod','reportDate','tYear','indSystem','industrySystem'} and value is not None for key,value in row.items()):raise ValueError('No actual aggregate measure')
            output.append(op.row.model_validate(row).model_dump(mode='json',exclude_none=True))
        result=dict(code=0,message='ok',data=output)
        if n!=125:result.update(pageNum=page,pageSize=size,totalCount=total)
        return result
    except (ValueError,TypeError,KeyError,AttributeError) as exc:raise APIError(503,50302,'聚合产品来源或字段未通过核验') from exc


def example_for(op):
    if not op.mapper.startswith('native_aggregate_'):return None
    n=int(op.mapper.rsplit('_',1)[1])
    if n==125:return {'industryCode':'480000'}
    if n==144:return {'industryCodes':['480000'],'industryLevel':1,'minTotalCapWeight':0}
    if n==159:return {'indexCode':'000300.SH','beginDate':'2025-01-01','endDate':'2026-11-05','pageNum':1,'pageSize':100}
    return {'industryCode':'480000','beginDate':'2025-01-01','endDate':'2026-11-05','pageNum':1,'pageSize':100}
