"""Additional financial products with explicit computation and version semantics."""
from datetime import date
from decimal import Decimal, DecimalException
import json
from typing import Literal
import re

from pydantic import BaseModel, Field, create_model, model_validator
from .catalog_source import reference_catalog
from .contracts import Row, PageRequest, distinct_market_qualified_codes, matches_requested_symbol
from .financial_expansion import FinancialRequest
from .errors import APIError

VERSION='financial-facts-v1'
_REFERENCE=reference_catalog()['operations']
SUPPORTED=[61,67,75,79,81,82,83,84,40,78,70,72,74,77,80,36,37,38,39,41,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,60,62,64,65,66,68,69,71,73]
# Actual supported fact subsets, never every optional reference field by default.
FIELDS={
36:['totalOperatingRevenue','revenue','interestIncome','interestExpense','costOfRevenue','costOfGoodsSold','sellingExpense','adminExpense','financeExpense','taxAndSurcharge','assetImpairmentLoss','fairValueChangeIncome','investmentIncome','operatingProfit','nonOperatingIncome','nonOperatingExpense','profitBeforeTax','incomeTax','netProfit','netProfitParent','netProfitMinority','otherComprehensiveIncomeAt','totalComprehensiveIncome'],
37:['cfo','cashInflowOperating','cashRecvSales','cashRecvTaxRefund','cashPaidGoodsServices','cashPaidEmployees','cashPaidTax','cashOutflowOperating','cfi','cashInflowInvesting','cashOutflowInvesting','cashPaidFixedAssets','cff','cashInflowFinancing','cashOutflowFinancing','cashRecvBorrowing','cashPaidDebt','fxEffectOnCash','netCashIncrease'],
38:['totalAssets','totalCurrentAssets','cashAndEquiv','notesReceivable','accountsReceivable','prepayments','otherReceivables','inventory','totalNonCurrentAssets','longTermEquityInvest','investmentProperty','fixedAssets','constructionInProgress','intangibleAssets','goodwill','deferredTaxAssets','totalLiabilities','totalCurrentLiab','shortTermBorrowing','notesPayable','accountsPayable','advanceReceipts','employeePayable','taxPayable','otherPayables','totalNonCurrentLiab','longTermBorrowing','bondsPayable','deferredTaxLiab','totalEquity','equityParent','capitalReserve','surplusReserve','retainedEarnings','minorityInterest','totalLiabilitiesEquity'],
39:['roe','netMarginParent','assetTurnover','equityMultiplier','netMargin','netProfitParentRatio','revenue','totalAssetsAvg','equityParentAvg','taxBurden','interestBurden','ebitMargin','netProfitParent','netProfit','totalAssetsEndPeriod','totalAssetsBeginPeriod','equityParentEndPeriod','equityParentBeginPeriod','profitBeforeTax','ebit'],
42:['epsBasic','tRevPS','cfps','fcfToEquityPs'],
43:['revenueYoy','revGrowth1y','npGrowth1y','epsGrowth1y','taGrowth1y','npRecurringGrowth1y','opProfitGrowth1y','cfoGrowth1y','equityGrowth1y','netProfitYoy'],
44:['grossMargin','netMargin','roeDiluted','roa','roic','roaEbit'],
45:['totalFixedAssetTurnover','currentAssetTurnover','receivableTurnover','inventoryDays','payableDays'],
46:['cfoToCurrentLiab','interestCoverageEbit','cfoToTotalLiabilities','cfoToInterestBearingDebt','cfoToNonCurrentLiab','operatingProfitToCurrentLiab','operatingProfitToTotalLiabilities','ebitdaToTotalLiabilities','ebitdaToInterestBearingDebt','debtRatio'],
47:['advanceReceiptsToRevenuePct','cashReceivedSalesToRevenuePct','cfoToOperatingRevenuePct','operatingCashToAssets','operatingCashToParentProfit','operatingCashToOperatingProfit'],
48:['revenue','operatingProfit','profitBeforeTax','totalAssets','equityParent','bps','revenueYoy','operatingProfitYoyPct','profitBeforeTaxYoyPct','revenueLyr','operatingProfitLyr','profitBeforeTaxLyr','bpsBegin'],
56:['totalAssets','totalLiability','totalShareholderEquity','inventories','cash','isConsolidated','isAdjusted','sourceName'],
57:['totalOperatingRevenue','operatingRevenue','netProfit','npParentCompanyOwners','operatingProfit','totalProfit','isConsolidated','isAdjusted','sourceName'],
58:['netOperateCashFlow','netInvestCashFlow','netFinanceCashFlow','cashEquivalentIncrease','isConsolidated','isAdjusted','sourceName'],
62:['domesticAuditOpinion','auditFirmDomestic','domesticCpa','totalAuditFee10k','auditReportDate'],
68:['year','latestReportPeriod','valueQ1','valueQ2','valueQ3','valueQ4','valueYoyQ1','valueYoyQ2','valueYoyQ3','valueYoyQ4','yoyQ1Pct','yoyQ2Pct','yoyQ3Pct','yoyQ4Pct'],
69:['f2030','f2040','f2050','f2060','f2070'],71:['f2130','f2140'],73:['f2190','f2200','f2210']}
FIELDS[41]=['grossMargin','operatingProfitMarginPct','netMargin','roeDiluted','roa','roic','epsGrowth1y','revGrowth1y','debtAssetRatioPct','currentRatio','quickRatio','epsDiluted','epsDeducted','revenuePs','cfoPs','netOperatingCashFlow','ocfToNetProfitRatio','receivableTurnover','inventoryTurnover','assetTurnover','npGrowth1y','netProfitParentDeducted','ebitda','ebit','interestBearingDebt','cfoToCurrentLiab','cashReceivedSalesToRevenue','cfoToRevenue','taGrowth1y','npRecurringGrowth1y','opProfitGrowth1y','cfoGrowth1y','equityGrowth1y','receivablesToAssetsPct','advanceReceiptsToRevenue','sellingExpenseToRevenue','adminExpenseToRevenue','financeExpenseToRevenue','fcff','fcfe']
for n,b in {49:43,50:41,51:42,52:44,53:45,54:46,55:47,59:36,60:37,64:46,65:44,66:41}.items(): FIELDS[n]=['revenueYoy'] if n==49 else FIELDS[b]

from .financial_expansion import STATEMENT_CONTRACT
for _n,_kind in [(36,'income'),(37,'cf'),(38,'bs'),(59,'income'),(60,'cf'),(61,'bs')]:FIELDS[_n]=list(STATEMENT_CONTRACT['raw'][_kind])
for _n,_kind in [(56,'bs'),(57,'income'),(58,'cf')]:FIELDS[_n]=list(STATEMENT_CONTRACT['pit'][_kind])+['isConsolidated','isAdjusted','sourceName']

class CurrentRequest(BaseModel):
    model_config={'extra':'forbid','str_strip_whitespace':True}
    stockCode:str=Field(pattern=r'^[0-9]{6}(?:\.(?:SH|SZ|BJ))?$')

class RankRequest(PageRequest):
    stockCode:str|None=Field(default=None,pattern=r'^[0-9]{6}(?:\.(?:SH|SZ|BJ))?$')
    stockCodes:list[str]|None=Field(default=None,min_length=1,max_length=20)
    industryCode:str|None=Field(default=None,pattern=r'^[0-9]{6}$')
    beginDate:date=Field(default=date(2020,1,1),ge=date(2020,1,1))
    endDate:date|None=None

    @model_validator(mode='after')
    def selector(self):
        if sum(x is not None for x in (self.stockCode,self.stockCodes,self.industryCode))!=1:raise ValueError('Specify exactly one stockCode, stockCodes or industryCode')
        if self.stockCodes and (any(not re.fullmatch(r'[0-9]{6}(?:\.(?:SH|SZ|BJ))?',x) for x in self.stockCodes) or not distinct_market_qualified_codes(self.stockCodes)):raise ValueError('Invalid batch roles')
        if self.endDate and (self.beginDate>self.endDate or (self.endDate-self.beginDate).days>3660):raise ValueError('Invalid rank window')
        return self

class CompareRequest(CurrentRequest):
    type:Literal['indu1','indu2','indu3']
    key:Literal['f2030','f2040','f2050','f2060','f2070','f2080','f2210']

class HistoryRequest(CurrentRequest):
    type:Literal['1','2']

class AnnualRevenueRequest(PageRequest):
    stockCode:str|None=Field(default=None,pattern=r'^[0-9]{6}(?:\.(?:SH|SZ|BJ))?$')
    stockCodes:list[str]|None=Field(default=None,min_length=1,max_length=20)

    @model_validator(mode='after')
    def batch(self):
        if (self.stockCode is None)==(self.stockCodes is None):raise ValueError('Provide one selector')
        if self.stockCodes and (any(not re.fullmatch(r'[0-9]{6}(?:\.(?:SH|SZ|BJ))?',x) for x in self.stockCodes) or not distinct_market_qualified_codes(self.stockCodes)):raise ValueError('Invalid batch roles')
        return self

FIELDS[40]=['industryLevel','industryCode','industryName','industryConstituentCount','roeRank','roaRank','grossMarginRank','netMarginRank','netProfitParentYoyRank','netProfitAdjRank','revenueRank','netProfitParentRank','rdExpenseRank','rdExpenseYoyRank','rdExpenseRatioRank']
FIELDS[78]=['industryCode','industryName','year','type','value']
FIELDS[70]=['f2030','f2040','f2050','f2060','f2070','year','type']
FIELDS[72]=['f2140Ext','f2180Ext','year','type']
FIELDS[74]=['f2190','f2200','f2210','year','type']
FIELDS[77]=['f2250','f2280','f2290','pubDt']
FIELDS[80]=['scenarioType','forecastYears','sumFcfPv','terminalGrowthRate','terminalValue','terminalValuePv','enterpriseValueEv','wacc']
FIELDS[67]=['financeScore','financeScoreAvg','idu4Lv1Id','idu4Lv1Name','idu4Lv2Id','idu4Lv2Name','idu4Lv3Id','idu4Lv3Name']
FIELDS[75]=['f2220','year','type']
FIELDS[79]=['industryCode','industryName','profitabilityScore','industryProfitabilityScore']
FIELDS[81]=['operationRisk','investmentRiskConclusion']
FIELDS[82]=['fundConclusion','financialHealth']
FIELDS[83]=['growthSpace','devProspectConclusion']
FIELDS[84]=['operatingData','mainBusinessConclusion']
OBJECT_PRODUCTS={67,69,71,73}
MODELS={}; OPERATIONS=[]; OVERRIDES={}
for number in SUPPORTED:
    entry=next(row for row in _REFERENCE if row['number']==number)
    schema=entry['responseSchema']['properties']['data']; item=schema.get('items',schema); props=item.get('properties',{})
    allowed=set(FIELDS[number])|{'stockCode','stockName','publishDate','reportPeriodEnd','reportDate','reportType','fiscalPeriod','endDate'}
    fields={}
    for name,field in props.items():
        if name not in allowed: continue
        kind=field.get('type'); typ={'number':float,'integer':int,'string':str}.get(kind,str)
        if field.get('enum'): typ=Literal[tuple(field['enum'])]
        if number==80 and name=='scenarioType':typ=Literal[1,2,3]
        description=field.get('description')
        if number==75 and name=='f2220':description='平台financial-quality9-v1-not-piotroski独立九项0/1得分，范围0–9；非Piotroski F/Z/M模型'
        if number in {67,79} and name in {'financeScore','financeScoreAvg','profitabilityScore','industryProfitabilityScore'}:description='独立complete-sw-profitability-midrank-v1；完整SW3年度四项盈利指标中位秩等权百分位，0–100，行业分为真实成份得分平均'
        if number==83 and name in {'growthSpace','devProspectConclusion'}:description='disclosed-financial-facts-text-v1依据已披露数据生成历史增长表现说明，不是未来预测'
        fields[name]=(typ|None,Field(default=None,description=description))
    FIELDS[number]=[key for key in FIELDS[number] if key in props]
    row=create_model('FinancialProduct'+str(number)+'Row',__base__=Row,**fields); MODELS[number]=row
    response_model=None
    if schema.get('type')=='object': response_model=create_model('FinancialProduct'+str(number)+'Response',code=(int,0),message=(str,'ok'),data=(row,...))
    note=('计算版本financial-facts-v1；仅返回已核验本地原始财务与公式派生字段，金额元，名称含Pct或毛/净利率为百分数，倍数保持比值。'+
                            '单季度金额按本年累计差分（不对EPS、现金期初/期末余额差分）；TTM按本期累计+上年全年−上年同期。资产负债表季度保留期末存量。'+
                            '最新指本地已存、已披露且可计算的最新报告期，不保证实时。未知估值/评分公式不补值。原始指标使用其披露期，三表为最新已存修订；PIT接口只返回本次版本归档实际保存的记录，不承诺回填前完整历史。')
    spec=dict(id=entry['operationId'],name=entry['title'],path=entry['path'],upstream='findata',source_path='/stock/fundamental-products',
                                            mapper='fundamental_'+str(number),request=RankRequest if number==40 else CompareRequest if number==78 else HistoryRequest if number in {70,72,74,77} else CurrentRequest if entry['method']=='GET' else AnnualRevenueRequest if number in {68,81,82,83,84} else FinancialRequest,row=row,
                                            method=entry['method'],paginated=entry['method']=='POST',description=note)
    if number in {40,67,78,79}:spec['source_path']='/stock/financial-industry'
    if number in {67,79}:spec['description']='独立方法complete-sw-profitability-midrank-v1，不复现供应商评分。已存SW3完整治理成员同一年度的毛利率/净利率/披露ROE/资产净利率四项分别按高优方向计算中位秩百分位100×(严格低于数+同值数/2)/完整成员数，再等权平均；行业分为全部成员得分算术均值。须四项全成份有值，不用子样本或默认50补值。067只发布财务分，不把它冒充综合/情绪/技术分；079只发布盈利分。'
    if number==75:spec['description']='独立方法financial-quality9-v1-not-piotroski，不是Piotroski F/Z/M模型。最近10个已存报告期，采用TTM与去年同期TTM，9条等权0/1：净利正、CFO正、CFO≥净利、毛利率改善、净利率改善、摊薄ROE改善、营收同比正、净利同比正、资产负债率不恶化；全部九条输入齐备才发布f2220（0–9）。不发布未实现Z/M分。'
    if number in {81,82,83}:spec['description']='独立方法disclosed-financial-facts-text-v1；依据最近已披露原始合并三表生成确定性数字说明，附证券/报告期/披露日/原始字段定位。不是券商研报、新闻或预测，不伪造reportIds/newsIds/announcementIds，不输出未知竞争壁垒/政策/未来价格。'
    if number==84:spec['description']='独立方法disclosed-main-business-v1；只读离线Tushare fina_mainbz产品分部原值缓存，CNY元，列出真实分部收入/成本/利润及观察时间和内容版本；源无公告日不编造发布日期/研报ID，不从所属行业猜主营或投资主题。修订分部同一观察窗冲突拒绝。'
    if number==40:spec['description']='完整分母方法complete-sw-financial-v1；各单季度指标独立按完整SW有效期成员降序竞争排名（并列1,1,3）。季度收入/归母利润/研发费用由合并累计利润表差分，研发同比用上年同季度绝对值作分母，研发费用占比用当季收入；研发费用不混用研发投入。毛净利率、ROA、ROE、扣非及归母同比使用原始官方单季指标。每一列仅在全部治理成员都有该指标时发布，不用子样本冒充完整分母。历史分类不承诺完整PIT。'
    if number==78:spec['description']='complete-sw-financial-v1；当前已存SW1/2/3完整成员与最近年度指标对比，年度累计=TTM。支持毛/营业/净利率、报告ROE、总资产净利率、投入资本回报率、EBIT利息保障倍数；比率保留官方口径，倍数不换成百分数。任一成员缺值时该期不发布，不冒充实时或行业历史PIT。'
    if number in {70,74}:spec['description']+=' 实测type=1为年度、type=2为单季度，返回最近10份已存有指标报告。'
    if number==72:spec['description']+=' 实测type=1为年度、type=2为累计报告；f2140Ext为对应累计营业总收入，f2180Ext为每股净资产原值，参照描述中的TTM/3年增长率未获实际值支持，不按错误描述计算。'
    if number==77:spec['description']+=' 实测type=1按月（最近121个采样）、type=2按周（最近130个采样），每组取最后已存交易日，包含当前未完结组；仅PE_TTM/PS_TTM/PB，非年度/季度财报采样。'
    if number==61:spec['description']='balance-period-end-v1：为TTM分析提供滚动期末资产负债存量；每个季度保持真实期末余额，不对四季存量求和、求差或虚构流量。原文TTM名称保留，明确此独立定义；与同期TTM利润/现金流联用。'
    if number==80:spec['description']='独立方法financial-dcf-scenarios-v1，不声称复现第三方DCF。仅正年度FCFF。预测5年，乐观增长8%/WACC8%/永续3%，中立5%/10%/2%，悲观0%/12%/1%；利率用小数，金额元；EV=预测期FCFF现值+终值现值，非股权价值或目标价。'
    if response_model: spec['response_model']=response_model
    OPERATIONS.append(spec)


def source_params(op,request):
    if not op.mapper.startswith('fundamental_'): return None
    number=int(op.mapper.split('_')[1]); values=request.model_dump(mode='json',exclude_none=True)
    if number in {40,67,78,79}:
        params=dict(product=number,report_start=values.get('beginDate','2020-01-01'),page=values.get('pageNum',1),page_size=500 if number in {67,78,79} else values.get('pageSize',100))
        if values.get('stockCode'):params['stock_code']=values['stockCode']
        if values.get('stockCodes'):params['stock_codes']=','.join(values['stockCodes'])
        if values.get('industryCode'):params['industry_code']=values['industryCode']
        if 'endDate' in values:params['report_end']=values['endDate']
        if number==78:params.update(level=int(request.type[-1]),metric=request.key)
        return params
    return dict(product=number,**({'stock_code':request.stockCode} if request.stockCode else {'stock_codes':','.join(request.stockCodes)}),report_start=values.get('beginDate',str(date.today().year-10)+'-01-01' if number in {70,72,74,77} else '2020-01-01'),
                **({'filter_type':request.type} if hasattr(request,'type') else {}),
                                                    **({'report_end':values['endDate']} if 'endDate' in values else {}),page=values.get('pageNum',1),page_size=500 if number in {70,72,74,75,77} else values.get('pageSize',100))


def map_response(op,request,body):
    if not op.mapper.startswith('fundamental_'): return None
    number=int(op.mapper.split('_')[1]); page=getattr(request,'pageNum',1); size=500 if number in {67,70,72,74,75,77,78,79} else getattr(request,'pageSize',100)
    if (not isinstance(body,dict) or not isinstance(body.get('items'),list) or type(body.get('total')) is not int
                    or body['total']<len(body['items']) or type(body.get('page')) is not int or body['page']!=page
                    or type(body.get('page_size')) is not int or body['page_size']!=size or len(body['items'])>size
                    or (getattr(request,'stockCode',None) is not None and (not isinstance(body.get('symbol'),str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',body['symbol']) or body['symbol'].split('.')[0]!=request.stockCode.split('.')[0] or ('.' in request.stockCode and body['symbol']!=request.stockCode)))
                    or body.get('source')!='fundamental_products' or body.get('product')!=number or body.get('method_version')!=VERSION
                    or body.get('units')!={'amount':'CNY','ratios':'percent_where_named_pct','per_share':'CNY_per_share'}):
        raise APIError(503,50302,'财务产品来源、方法或单位不符合合同')
    if number in {40,67,78,79}:
        coverage=body.get('coverage')
        if (body.get('industry_method_version')!='complete-sw-financial-v1' or not isinstance(coverage,list) or not coverage
            or any(not isinstance(row,dict) or row.get('constituents')!=row.get('valid_metric_count') or type(row.get('constituents')) is not int or row['constituents']<1 for row in coverage)):
            raise APIError(503,50302,'行业样本分母不符合合同')
    if body['total']==0: raise APIError(503,50301,'当前财务产品尚未覆盖所需事实')
    if body['items'] and (page-1)*size+len(body['items'])>body['total']: raise APIError(503,50302,'财务产品分页不符合合同')
    if not op.paginated and body['total']!=len(body['items']):raise APIError(503,50302,'财务产品返回范围不符合合同')
    if number in OBJECT_PRODUCTS and (body['total']!=1 or len(body['items'])!=1): raise APIError(503,50301,'当前财务产品尚未覆盖该标的')
    rows=[]
    try:
        if getattr(request,'stockCodes',None):
            symbols=body.get('symbols');selected=request.stockCodes
            if not isinstance(symbols,list) or len(symbols)!=len(selected) or len(set(symbols))!=len(symbols) or any(not isinstance(symbol,str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol) or not matches_requested_symbol(symbol,selected) for symbol in symbols):raise ValueError('Unverified batch identities')
        allowed_symbols=set(body.get('symbols') or ([body['symbol']] if isinstance(body.get('symbol'),str) else []))
        allowed_codes={s.split('.')[0] for s in allowed_symbols}|({code.split('.')[0] for code in (getattr(request,'stockCodes',None) or ([request.stockCode] if getattr(request,'stockCode',None) else []))})
        for raw in body['items']:
            if number in {40,67,78,79}:
                members=body.get('members')
                if not isinstance(members,list) or any(not isinstance(symbol,str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol) for symbol in members):raise ValueError('Invalid peer population')
                if raw.get('stockCode') not in {symbol.split('.')[0] for symbol in members}:raise ValueError('Unknown peer security')
                if number in {40,67,79} and request.stockCode is not None and (raw.get('stockCode')!=request.stockCode.split('.')[0] or ('.' in request.stockCode and body.get('symbol')!=request.stockCode)):raise ValueError('Wrong ranked security')
                if number==40 and request.stockCodes and raw.get('stockCode') not in {s.split('.')[0] for s in body.get('symbols',[])}:raise ValueError('Wrong ranked batch security')
                if number==40 and request.industryCode is not None and (raw.get('idu4Lv3Id') if number==67 else raw.get('industryCode'))!=request.industryCode:raise ValueError('Wrong ranked industry')
                coverage=[row for row in body['coverage'] if row.get('industryCode')==(raw.get('idu4Lv3Id') if number==67 else raw.get('industryCode')) and (number in {67,78,79} or row.get('period')==raw.get('reportPeriodEnd'))]
                if len(coverage)!=1:raise ValueError('Unverified industry denominator')
                if number==40:
                    if raw.get('industryConstituentCount')!=coverage[0]['constituents']:raise ValueError('Invalid industry denominator')
                    ranks={key:value for key,value in raw.items() if key in FIELDS[40] and key.endswith('Rank')}
                    if not ranks or any(type(value) is not int or not 1<=value<=coverage[0]['constituents'] for value in ranks.values()):raise ValueError('Invalid industry rank')
                if number in {67,78,79} and len(set(members))!=coverage[0]['constituents']:raise ValueError('Wrong complete industry population size')
                if number==78 and (len(body['items'])!=coverage[0]['constituents'] or not Decimal(str(raw.get('value'))).is_finite()):raise ValueError('Incomplete industry comparison')
            elif raw.get('stockCode') not in allowed_codes: raise ValueError('Wrong security')
            metric_fields={40:[field for field in FIELDS[40] if field.endswith('Rank')],67:['financeScore'],79:['profitabilityScore'],78:['value'],80:['enterpriseValueEv','sumFcfPv']}.get(number,FIELDS[number])
            if not any(raw.get(field) is not None for field in metric_fields if field not in {'year','type','pubDt','latestReportPeriod','isConsolidated','isAdjusted','sourceName','auditReportDate'}):
                raise APIError(503,50301,'当前财务产品尚未覆盖所需事实')
            period=raw.get('reportPeriodEnd') or raw.get('reportDate') or raw.get('endDate')
            if period is not None:
                parsed=date.fromisoformat(str(period)[:10])
                if hasattr(request,'beginDate') and parsed<request.beginDate: raise ValueError('Product date before request')
                if getattr(request,'endDate',None) and parsed>request.endDate: raise ValueError('Product date after request')
                if raw.get('publishDate') is not None and date.fromisoformat(str(raw['publishDate'])[:10])<parsed: raise ValueError('Product publication before period')
            for field in FIELDS[number]:
                value=raw.get(field)
                if isinstance(value,bool): raise ValueError('Boolean financial metric')
                if value is not None and field.startswith('f') and field[1:].isdigit() and not Decimal(str(value)).is_finite(): raise ValueError('Nonfinite financial string')
            for name in ['financeScore','financeScoreAvg']:
                if raw.get(name) is not None and not Decimal(str(raw[name])).is_finite():raise ValueError('Nonfinite score')
            item=op.row.model_validate(raw)
            rows.append(item.model_dump(mode='json',exclude_none=True))
    except (ValueError,TypeError,KeyError,AttributeError,DecimalException) as exc: raise APIError(503,50302,'财务产品字段不符合合同') from exc
    result=dict(code=0,message='ok',data=rows[0] if number in OBJECT_PRODUCTS else rows)
    if number in {67,79} and body.get('score_method_version')!='complete-sw-profitability-midrank-v1':raise APIError(503,50302,'评分方法版本不符合合同')
    if number==75 and body.get('quality_method_version')!='financial-quality9-v1-not-piotroski':raise APIError(503,50302,'财务质量方法版本不符合合同')
    if number in {81,82,83} and (body.get('narrative_method_version')!='disclosed-financial-facts-text-v1' or not isinstance(body.get('evidence'),dict) or body['evidence'].get('source')!='verified_original_consolidated_statements'):raise APIError(503,50302,'分析事实定位不符合合同')
    if number==84 and (body.get('narrative_method_version')!='disclosed-main-business-v1' or not isinstance(body.get('evidence'),dict) or body['evidence'].get('source')!='tushare_fina_mainbz' or not body['evidence'].get('version_hashes')):raise APIError(503,50302,'主营披露事实定位不符合合同')
    if number==80 and body.get('dcf_method_version')!='financial-dcf-scenarios-v1':raise APIError(503,50302,'DCF方法版本不符合合同')
    if op.paginated: result.update(pageNum=page,pageSize=size,totalCount=body['total'])
    return result


def example_for(op):
    if not op.mapper.startswith('fundamental_'):return None
    number=int(op.mapper.split('_')[1]);example={'stockCode':'600519.SH'}
    if number==78:example.update(type='indu3',key='f2030')
    elif number in {70,72,74,77}:example['type']='1'
    elif number==40:example.update(beginDate='2025-01-01',endDate='2025-12-31',pageNum=1,pageSize=100)
    elif op.paginated:
        example.update(pageNum=1,pageSize=100)
        if 'beginDate' in op.request.model_fields:example.update(beginDate='2025-01-01',endDate='2025-12-31')
    return example
