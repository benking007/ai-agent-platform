"""Audited market product adapters; source handlers own local reads/calculations."""
from datetime import date,datetime,timedelta,timezone
from typing import Literal
import json

from pydantic import BaseModel,Field,PrivateAttr,create_model,model_validator

from .catalog_source import reference_catalog
from .contracts import RequestModel,Row,PageResponse,ListResponse
from .errors import APIError

REFERENCE=reference_catalog()['operations']

# Stable reference identity -> implemented source recipe. No unmatched placeholders.
SPECS={
 118:('stock_holding_statistics','stockCode stockName date infoSource top10HoldingShares top10HoldingRatio top10UnrestrictedHoldingShares top10UnrestrictedHoldingRatioToUnrestrictedCapital top10UnrestrictedHoldingRatioToTotalCapital'),
 184:('hk_dividends','stockCode stockName announceDate cashDividendPerShareOrig currencyCode reportType exDate payDate transferStartDate transferEndDate'),
 158:('index_industry_exposure','startDate endDate indexCode indexName industryCode industryName industrySystemInt industryLevel industryWeight'),
 8:('stock_special_notices','stockCode stockName publishDate changeDate listStatus stStatus changeReason'),
 91:('stock_unwind_details','stockCode stockName publishDate generationDate buyDate sellDate buyPrice sellPrice returnSignal buyPriceReference takeProfitPrice stopLossPrice stockPosition stopReason'),
 92:('stock_unwind_statistics','stockCode stockName isSignalPeriod signalCount3m signalCount6m signalCount1y winRate3m winRate6m winRate1y returnAvg3m returnAvg6m returnAvg1y holdingDaysAvg3m holdingDaysAvg6m holdingDaysAvg1y'),
 105:('stock_executive_changes','stockCode stockName managerName holderName changeDate sharesChange avgPrice'),
 141:('industry_rotation','industryCode industryName date marketSentiment hlStyleCorrXMomentum'),
 129:('industry_members_realtime','industryCode industryName price changeRatio volume dataTime industryAmount stockUpAmount stockDownAmount stockBxAmount stockAmount leadUpStockCode leadUpStockName stockRealQuotes'),
 111:('stock_public_placements','stockCode stockName announceDate originalHolderShares onlineIssueShares onlineSubscribeShares onlineSubscribeCount onlineSuccessRate onlineOversubscription backShares'),
 14:('stock_adjustment_events','stockCode stockName exDate cashDividendPerShare stockDividendRatio stockTransferRatio'),
 138:('industry_financial_overview','industryCode industryName latestQuarterAnnual latestQuarterlyRep latest4QuartersGrossMarginPct latest4QuarterSalesNetProfitRate latest4QuarterRoePct latestAssetLiabilityRatio indSystem'),
 139:('industry_financial_ttm','industryCode industryName reportPeriodEnd grossMarginPct netProfitMargin returnOnEquityPct debtRatio'),
 140:('industry_solvency','industryCode industryName publishDate reportPeriodEnd debtRatio'),
 86:('screen_trend','stockCode stockName tradeDate cycleType trendScore matchedSignalCodes'),
 87:('screen_pattern','stockCode stockName tradeDate cycleType patternCode necklinePrice upperBoundary lowerBoundary statusCode'),
 88:('screen_volume','stockCode stockName tradeDate cycleType volume amount volumeMa5 volumeMa10 volumeMa20 volumeMa60 priceFeedback volumePriceScore matchedSignalCodes'),
 89:('flow_screen','stockCode stockName date mainNetAmt largeNetAmt superNetAmt midSmallNetAmt totalNetAmt'),
 85:('stock_factor_metrics','stockCode stockName date closePriceReturn closePosition volumeOpenPriceCorr'),
 90:('stock_signals','stockCode stockName date dif dea macd rsi5 rsi14 kdjK kdjD kdjJ bollUp bollMid bollLow atr bias bias6 bias24 maArrange ma5CrossMa20 macdCross kdjCross'),
 104:('stock_margin_target','stockCode stockName targetType entryDate exitDate'),
 113:('stock_offerings','stockCode stockName announceDate publishDate shareholderMeetingDate seoPriceUpper seoPriceLower planValidStartDate planValidEndDate changeType seoType issueStockType recordDate exRightsDate seoListDate issuePrice issueShares issueAmount issueCost issueAmountNet listShares allotmentRatio sasacApproveDate csrcApproveDate priceBaseDate issueSharesUpper issueSharesLower pricingMode seoPurpose issueTarget'),
 171:('hk_cashflow','stockCode stockName reportDate currencyCode operatingCashFlowAmount cashFlowFromOperations cashFlowFromInvesting interestReceived interestPaid dividendPaid newLoans loanRepayment saleFixedAssets cashEquivalentsBegin cashEquivalentsEnd changeInCashEquivalents fxEffect'),
 172:('hk_balance','stockName reportDate currencyCode totalAssets currentAssets tradeReceivables inventory fixedAssets intangibleAssets goodwill investmentProperty totalNoncurrentAssets totalLiabilities currentLiabilities accountsPayable totalNoncurrentLiab totalEquity shareholdersEquity minorityInterest shareCapital'),
 173:('hk_income','stockCode stockName reportDate currencyCode totalOperatingRevenue turnover grossProfit financeCosts interestIncome operatingProfitLoss profitBeforeTax profitAfterTax minorityProfitLoss profitAttributableToShareholders eps'),
 6:('market_distribution','dataTime upAmount downAmount upTopAmount upOver8Amount upBx68Amount upBx26Amount upBx02Amount bxAmount downBx02Amount downBx26Amount downBx68Amount downOver8Amount downTopAmount'),
 26:('market_limit_list','date stockCode stockName limitFlag prevClosePriceAdj'),
 30:('stock_realtime_merged','stockRealQuote industryRealQuote'),
 135:('stock_concepts','stockCode stockName conceptCode conceptName'),
 157:('index_members','indexCode indexName stockCode stockName addDate delDate'),
 300:('stock_valuation_factors','stockCode stockName publishDate peMry peTtm psMry psTtm pb'),
 17:('stock_performance','date stockCode stockName changeStatus consecutiveChangeDays'),
 18:('stock_limit_status','date stockCode stockName keepLimitUpDays keepLimitDownDays limitFlag prevClosePriceAdj'),
 25:('stock_industry_returns','stockCode stockName return1dPct return1wPct return1mPct return3mPct return6mPct return1yPct returnYtdPct industryL1Code industryL1Name industryL1Return1dPct industryL1Return1wPct industryL1Return1mPct industryL1Return3mPct industryL1Return6mPct industryL1Return1yPct industryL1ReturnYtdPct'),
 28:('stock_brokers','date stockCode stockName tradeSide salesDepartmentName buyAmount sellAmount totalAmount abnormalType'),
 107:('stock_core_managers','stockCode stockName personName positionCode positionName positionStatus currentTermStart currentTermEnd'),
 179:('hk_turnover','stockCode stockName date turnover1m turnover3m turnover6m turnover1w turnover'),
 180:('hk_valuation','stockCode stockName sharesTotal sharesFloat marketCap marketCapFloat'),
 3:('entities','code name level type source reason correlation entities'),
 29:('stock_realtime','stockCode stockName marketType openPrice closePriceYDay currentPrice changeRatio highPrice lowPrice dataTime dealStockAmount dealMoney'),
 32:('stock_realtime_ext','stockCode stockName marketType openPrice closePriceYDay currentPrice changeRatio highPrice lowPrice dataTime dealStockAmount dealMoney'),
 123:('industry_realtime','industryCode industryName price changeRatio volume dataTime'),
 126:('industry_realtime','industryCode industryName price changeRatio volume dataTime'),
 147:('index_realtime','indexCode industryName openPrice closePriceYDay currentPrice changeRatio highPrice lowPrice dealMoney dataTime'),
 9:('stock_names','changeDate changeReason stockCode stockName'),
 11:('stock_company','stockCode stockName companyCode companyName establishDate mainBusiness otherBusiness officeAddress email website businessSummary'),
 15:('stock_trend','date stockCode stockName ma5d ma10d ma20d ma60d ma120d ma250d macdDiff macdDea macdBar dmiPdi dmiMdi dmiAdx dmiAdxr dmaDma dmaAma mtmMtm trixTrix trixTrma'),
 19:('stock_moneyflow','date stockCode stockName inflowSmall inflowMedium inflowLarge inflowXlarge outflowSmall outflowMedium outflowLarge outflowXlarge'),
 20:('stock_trend','date stockCode stockName ma5d ma10d ma20d ma60d ma120d ma250d macdDiff macdDea macd dmiPdi dmiMdi dmiAdx dmiAdxr dmaDma dmaAma mtmMtm trixTrix trixTrma'),
 21:('stock_oscillator','date stockCode stockName rateOfChange atr adtm kdjK kdjD kdjJ rsi5d rsi14d bias bias6d bias24d'),
 22:('stock_pressure','date stockCode stockName bollMid bollUpper bollLower bbibollBbi bbibollUpper bbibollLower envUpper envLower mfi obv pvt wvad ar br psy'),
 23:('stock_volume','date stockCode stockName volumeRatio'),
 24:('stock_turnover','stockCode stockName date turnover turnoverAvg10d turnoverAvg1w turnoverAvg2w turnoverAvg4w turnoverAvg13w turnoverAvg26w turnoverAvg52w'),
 27:('stock_top','date stockCode stockName abnormalType amount'),
 94:('stock_disclosure','stockCode stockName reportDate actualPublishDate'),
 97:('stock_holders','stockCode stockName publishDate endDate holderCount'),
 99:('stock_industry','stockCode stockName industryCodeSwL1 industryNameSwL1 industryCodeSwL2 industryNameSwL2 industryCodeSwL3 industryNameSwL3'),
 100:('stock_block','date stockCode stockName currencyCode tradePrice marginShortBalance tradeVolume buyerBroker sellerBroker'),
 101:('stock_margin','date stockCode stockName marginBalance marginBuyAmount marginRepayAmount shortBalanceVolume shortSellVolume shortBalanceAmount marginShortBalance'),
 102:('market_margin','date exchangeCode marginBalance shortSellingBalance marginShortBalance marginBuyAmount'),
 106:('stock_managers','stockCode stockName managerName positionTitle startDate endDate'),
 110:('stock_dividend','latestAnnounceDate stockCode stockName fiscalYearEnd cashDividendPerShare cashDividendPerShareAfterTax stockDividendRatio stockTransferRatio recordDate exDate cashPayDate bonusShareListDate baseShares'),
 115:('stock_float_holders','announceDate endDate stockCode stockName shareholderName shareholderRank holdingShares holdingRatio'),
 116:('stock_pledges','announceDate stockCode stockName shareholderName pledgeShares holdingShares holdingRatio cumPledgeShares pledgeStartDate pledgeEndDate unpledgeDate'),
 119:('stock_repurchase','stockCode stockName planAnnounceDate buybackProgress buybackPriceUpper buybackPriceLower buybackEndDate'),
 122:('stock_research','stockCode stockName publishDate researchStartDate companyReceptionPerson researchLocation researchInstitutionName irActivityContent'),
 128:('industry_daily','date industryCode industryName previousClosePrice openPrice highPrice lowPrice closePrice'),
 131:('industry_turnover','industryCode industryName date turnover turnoverAvg10d'),
 132:('industry_stats','industryCode industryName return1d return1w return1m return3m return6m return1y return3y'),
 133:('industry_valuation','date industryCode industryName peAvg pbAvg psAvg'),
 134:('industry_excess','publishDate industryCode industryName excessHs3001d excessHs3002d excessHs3003d excessHs3004d excessHs3001w excessHs3002w excessHs3003w excessHs3001m excessHs3002m excessHs3003m excessHs3006m excessHs3001y excessHs3003y excessHs3005y return1d return2d return3d return4d return1w return2w return3w return1m return2m return3m return6m return1y return3y return5y'),
 136:('industries','industryCode industryName industryType industryLevel indexCode'),
 137:('concepts','conceptCode conceptName'),
 148:('index_daily','date indexCode indexName previousClosePrice openPrice highPrice lowPrice closePrice volume tradingAmountCny'),
 149:('index_summary','date indexCode indexName high52Week low52Week weeklyReturn oneMRETURNPct threeMonthReturn halfYearReturn oneYearReturn oneDayReturn return3Y ytdReturn sharpeRatio3Y last3YAnnualVolatility last3YAnnualizedYield sharpeRatio1Y annualVolatility1Y latest1YAnnualYield sharpeRatio6M last6MAnnualVolatility latest6MAnnualizedYield sharpeRatio3M last3MAnnualVolatility latest3MAnnualYield sharpeRatio1M latest1MAnnualVolatility recent1MAnnualizedYield'),
 150:('index_valuation','indexCode indexName date indexMarketValue pe pb turnoverRate'),
 151:('index_valuation','indexCode indexName date indexMarketValue pe pb turnoverRate'),
 152:('index_returns','indexCode indexName return1dPct return1wPct return1mPct return3mPct return6mPct return1yPct returnYtdPct'),
 153:('index_pressure','date idnexCode idnexName bollMid bollUpper bollLower bbibollBbi bbibollUpper bbibollLower envUpper envLower mfi obv pvt wvad ar br psy'),
 154:('index_oscillator','date idnexCode idnexName rateOfChange atr adtm kdjK kdjD kdjJ rsi5d rsi14d bias bias6d bias24d'),
 156:('index_master','indexCode indexName indexNameFull exchangeCode publisherName baseDate basePoint launchDate weightingMethod indexDescription currencyCode'),
 155:('index_trend','date indexCode indexName ma5d ma10d ma20d ma60d ma120d ma250d macdDiff macdDea macd dmiPdi dmiMdi dmiAdx dmiAdxr dmaDma dmaAma mtmMtm trixTrix trixTrma'),
 177:('hk_adjusted','stockCode stockName date prevClosePrice openPrice highPrice lowPrice closePrice volume'),
 178:('hk_returns','stockCode stockName changePct1w changePct1m changePct3m changePct6m changePct1y'),
 181:('hk_trend','date stockCode stockName ma5d ma10d ma20d ma30d ma60d ma120d ma250d expma12 macdDiff macdDea macd bbi dma dmaAma mtm priceOscillator trix'),
 182:('hk_oscillator','date stockCode stockName atrTr atr adtm adtmMa dkx'),
 183:('hk_pressure','date stockCode stockName bollMid bollUpper bollLower bbi bbiBollUpper bbiBollLower envUpper envLower mfi obv pvt wvad ar br psy wad'),
}


class ProductRequest(RequestModel):
    _as_of:date=PrivateAttr(default_factory=lambda:datetime.now(timezone(timedelta(hours=8))).date())

    @model_validator(mode='after')
    def checked(self):
        fields=type(self).model_fields
        for prefix in ('stock','index','industry'):
            a,b=getattr(self,prefix+'Code',None),getattr(self,prefix+'Codes',None)
            if (prefix+'Code' in fields or prefix+'Codes' in fields) and not (prefix=='industry' and 'industryName' in fields):
                if (a is None)==(b is None):raise ValueError('Provide one single or batch selector')
                if b:
                    from .contracts import distinct_market_qualified_codes
                    if not distinct_market_qualified_codes(b):raise ValueError('Duplicate codes')
        begin=getattr(self,'beginDate',None) or date(2020,1,1)
        end=getattr(self,'endDate',None) or self._as_of
        if begin>end or (end-begin).days>3660 or end>self._as_of:raise ValueError('Invalid or future date window')
        if 'beginDate' in fields and '最小值:2020-01-01' in (fields['beginDate'].description or '') and begin<date(2020,1,1):raise ValueError('Date precedes supported history')
        values=self.model_dump(exclude_none=True)
        if values.get('queryDate') and values['queryDate']>self._as_of:raise ValueError('Future relationship date')
        if values.get('date') and values['date']>self._as_of:raise ValueError('Future screening date')
        if 'minTrendScore' in values and not 0<=float(values['minTrendScore'])<=100:raise ValueError('Invalid trend score')
        if 'minVolumePriceScore' in values and not 0<=values['minVolumePriceScore']<=100:raise ValueError('Invalid volume score')
        if values.get('minAmount',0)>values.get('maxAmount',float('inf')):raise ValueError('Amount bounds')
        return self


def request_model(seed,number):
    fields={}
    supported={'stockCode','stockCodes','indexCode','indexCodes','beginDate','endDate','pageNum','pageSize','positionStatus','industryCode','industryCodes','industryName','industryType','conceptName','input','order','sortColumn','industryLevel','limitFlag','date','signalCodes','signalMatchMode','cycleType','matchMode','minTrendScore','patternCodes','statusCodes','minVolumePriceScore','priceFeedbacks','minAmount','maxAmount','page'}
    definitions={f['path']:f for f in seed['requestFields'] if '.' not in f['path'] and '[' not in f['path'] and f['path']!='$'}
    definitions.update({p['name']:{'type':p['type'],'description':p['description'],'required':p['required']} for p in seed['parameters']})
    for name,spec in definitions.items():
        if number==158 and name in {'queryDate','minIndustryWeight'}:
            fields[name]=(date,Field(...)) if name=='queryDate' else (float,Field(default=0,ge=0,le=100));continue
        if name not in supported or (number==135 and name in {'beginDate','endDate'}) or (number==158 and name=='industryCodes'):continue
        description=spec.get('description','')
        if name=='cycleType':fields[name]=(Literal[1,2,3],Field(default=1))
        elif name in {'minTrendScore','minVolumePriceScore'}:fields[name]=(str if name=='minTrendScore' else float,Field(default='0' if name=='minTrendScore' else 0))
        elif name in {'minAmount','maxAmount'}:fields[name]=(float|None,Field(default=None,ge=0))
        elif name=='matchMode':fields[name]=(Literal['1','2'] if number==86 else Literal[1,2],Field(default='1' if number==86 else 1))
        elif name in {'patternCodes','statusCodes','priceFeedbacks'}:
            allowed={'patternCodes':('5','6'),'statusCodes':('2',),'priceFeedbacks':('strong_positive','positive','flat','negative','strong_negative')}[name]
            fields[name]=(list[Literal[allowed]]|None,Field(default=None,max_length=10))
        elif name=='signalCodes' and number in {86,88,89}:
            allowed=('1','2','3','4','5','6') if number==86 else ('1','2','3','4') if number==88 else ('101','102','201','202','203','204','205','206','301','302','303','304')
            fields[name]=(list[Literal[allowed]]|None,Field(default=None,max_length=16))
        elif number==90 and name=='signalCodes':fields[name]=(list[str],Field(default_factory=list,max_length=0,description='原文代码-信号对照缺失；本期仅支持空数组原始指标查询'))
        elif name=='signalMatchMode':fields[name]=(Literal[1,2],Field(default=1))
        elif name=='date':fields[name]=(date|None,Field(default=None,description=description))
        elif name=='limitFlag':fields[name]=(Literal[-1,0,1],Field(...,description=description))
        elif name=='input':fields[name]=(str,Field(min_length=1,max_length=2000))
        elif name=='order':fields[name]=(Literal['asc','desc'],Field(default='asc'))
        elif name=='sortColumn':fields[name]=(Literal['stockCode','changeRatio','currentPrice'],Field(default='changeRatio')) if number==129 else (Literal['industryCode','changeRatio','price'],Field(default='industryCode'))
        elif name=='industryLevel':fields[name]=(Literal[1],Field(default=1)) if number==158 else (int|None,Field(default=None,ge=1,le=3))
        elif name in {'pageNum','pageSize','page'}:
            fields[name]=(int,Field(default=1 if name in {'pageNum','page'} else 100,ge=1,le=100000 if name in {'pageNum','page'} else 500))
        elif name in {'beginDate','endDate'}:
            fields[name]=(date if number in {131,133,141} else date|None,Field(default=... if number in {131,133,141} else None,description=description))
        elif name=='positionStatus':fields[name]=(Literal['0','1']|None,Field(default=None,description='本期支持在任/历任；不推断候选人'))
        elif name=='industryType':fields[name]=(Literal['INDUS4_CL-申万行业体系']|None,None)
        elif name.endswith('Codes'):
            fields[name]=(list[str]|None,Field(default=None,min_length=1,max_length=20,description=description))
        else:fields[name]=(str|None,Field(default=None,min_length=1,max_length=80,description=description))
    return create_model('MarketProductRequest'+str(number),__base__=ProductRequest,**fields)


class ProductRow(Row):
    @model_validator(mode='before')
    @classmethod
    def reject_boolean_numbers(cls,values):
        if isinstance(values,dict) and any(isinstance(value,bool) for value in values.values()):raise ValueError('Boolean market facts are invalid')
        return values


class EntityRow(ProductRow):
    code:str
    name:str
    type:Literal['stock']='stock'
    source:Literal['value']='value'
    reason:str
    correlation:str
    level:int=0


def row_model(seed,number,names):
    fields={};prefix='data[].' if seed['responseSchema']['properties']['data'].get('type')=='array' else 'data.'
    source={f['path'].removeprefix(prefix):f for f in seed['responseFields'] if f['path'].startswith(prefix) and '.' not in f['path'].removeprefix(prefix) and '[]' not in f['path'].removeprefix(prefix)}
    for name in names.split():
        if name not in source:raise ValueError(('Unreferenced field',number,name))
        spec=source[name];kind=spec['type']
        typ=int if kind.startswith(('integer','enum<integer')) else float if kind.startswith(('number','enum<number')) else str
        if name=='entities':typ=list[EntityRow]
        if number==129 and name=='stockRealQuotes':
            from .reference_models import compile_model
            nested=seed['responseSchema']['properties']['data']['items']['properties'][name]['items']
            allowed={'stockCode','stockName','marketType','openPrice','closePriceYDay','currentPrice','changeRatio','highPrice','lowPrice','dataTime'}
            typ=list[compile_model('IndustryConstituentQuote',{'type':'object','properties':{k:v for k,v in nested['properties'].items() if k in allowed}},response=True)]
        if number==30:
            nested=seed['responseSchema']['properties']['data']['properties'][name]
            properties={key:val for key,val in nested['properties'].items() if key in ({'stockCode','stockName','marketType','openPrice','closePriceYDay','currentPrice','changeRatio','highPrice','lowPrice','dataTime','dealStockAmount','dealMoney'} if name=='stockRealQuote' else {'industryCode','industryName','price','changeRatio','volume','dataTime'})}
            from .reference_models import compile_model
            typ=compile_model('MergedQuote'+name,{'type':'object','properties':properties},response=True)
        # Row identities are required. Metadata can remain absent when not in the fact source.
        required=name in ({'industryCode'} if number==136 else {'stockCode','indexCode','idnexCode','industryCode','conceptCode'})
        fields[name]=(typ if required else typ|None,Field(default=... if required else None,description=spec['description']))
    return create_model('MarketProductRow'+str(number),__base__=ProductRow,**fields)


def note(number,product):
    if product in {'stock_trend','stock_oscillator','stock_pressure','stock_volume','index_trend','index_oscillator','index_pressure','hk_trend','hk_oscillator','hk_pressure'}:
        return '固定本地OHLC计算，daily-technical-v1。A/HK按查询末日因子前复权；指数不复权。MA/EMA/MACD/ATR等周期见方法文档，800自然日热身，不使用未来观察值；热身不足的字段不返回，不声称复刻原提供方未公开算法。成交量依各市场源单位；仅开放实际schema字段，支持单只/至多20只及精确分页。'
    overrides={
      118:'真实披露前十大普通/流通股东表逐报告期加总，股数保持股，比例保持百分数；每份实际披露至多10名、报告期/公告日/名称唯一性核验，按最新公告修订。仅支持原文中十大股东/十大无限售统计字段，不把这部分持股冒充“全部机构”或按股东名字猜基金/QFII/保险身份，缺少流通分母比例时省略。',
      184:'同花顺公开F10已实施现金派息表的固定离线采集，逐页证券身份和表头校验。只公开简单“每股金额+原币”方案及真实公告/除净/派息/过户日期；不把公告年份猜成财年，不自行换汇，也不把供股/实物分配或多币种复杂方案归类普通现金股息。现金金额为原币/股；尚不覆盖全部分派类型。',
      158:'实际index_weight完整成份百分比权重按该日有效治理SW1分类求和，所有成份唯一分类且权重和100%±0.05才发布；不按只找到的子样本归一化。queryDate必须是来源真实权重观察日，起止均只证明当日，月度权重不会向未来静默沿用。当前实际请求仅indexCodes正向查询、SW1，不开放缺少全指数全集覆盖证明的industryCodes反查；不承诺历史PIT分类。',
      8:'仅提供Tushare namechange明确ST/*ST新增及撤销事实，真实生效日/公告日分别保留。简称前缀确认特别处理状态，撤销原因仅固定官方字面值；不把L/D/P现态误当发行/恢复/终止上市事件，不编造撤销公告日。',
      91:'独立实验策略platform-recovery-breakout20-v1，不复现供应商解套模型：收盘突破前20日最高价且MA5>MA20，下一实际交易日开盘成交，8%止损/20%止盈、持有21交易日后第22日开盘退出；买入当日不卖出。日线同时触及两边先止损，跳空按实际开盘，无费用/滑点。价格为统一末日锚前复权，收益和仓位为小数比率。未闭环不编造退出和收益，非未来回报承诺。',
      92:'独立platform-recovery-breakout20-v1策略的91/183/366自然日信号数及已闭环交易统计，胜率/收益小数、持有期交易日。取消入场不计入已成交胜率；没有闭环时不以0伪造收益。不是供应商原厂回测或未来收益预测。',
      105:'Tushare stk_holdertrade明确holder_type=G、cur_stage=实施且begin_date=close_date的单日真实变动子集；sharesChange为股，IN正/DE负，avgPrice人民币元。日期只按真实changeDate筛选，不以公告日或区间结束日代替。区间交易、计划、职务/亲属关系及变动前股数不推断；当前已披露事实，不声称公告时点PIT。',
      141:'platform-industry-rotation-v1独立透明版本：市场温度=完整当日A股上涨家数/实际交易家数×100；高低价风格相关×动量=行业近20日Pearson(H,L)×20交易日收益小数。不是供应商未公开公式。须显式日期、区间最多31天和完整市场/行业窗口。',
      129:'基于SW2021明确in/out有效期成员，批量RT必须全体覆盖且逐项核验时效后汇总。只按成分股分页，行业涨/跌/平/领涨来自同一完整集合；不输出缺法定限价或全市场分母的涨停/排名，非部分成员冒充全行业。',
      111:'原生stk_seasoned明确fo_type=公开的公开增发配售事实：股数/户数、网上中签率百分数、倍数原单位。专业机构配售不直接冒充全网下；不输出未经证明申购代码/承销余额。按来源ann_date筛选，意向书日期仅来源明确时输出。',
      14:'真实dividend除权日事件，按exDate筛选，税前每股现金元及送股/转增比例直接保留。仅发布该已证字段子集；不将每日累计adj_factor当单次因子，不猜配股价/比例或单次复权因子。',
      138:'基于既有严格SW有效成员与已公告canonical财务指标，全体有效成员同年年报(累计=TTM)等权平均；任何指标少一位成员就不发布该指标。最新年报概览，不称最新季度或预测；关系有效期不是历史已知PIT。',
      139:'只发布年末TTM与累计一致的毛利率/净利率/ROE和年末资产负债率，全体有效SW成员同报告期等权算术均值，缺成员不缩小分母。按报告期过滤，不用中报累计冒充TTM。',
      140:'全体有效SW成员年末资产负债率等权均值，百分数；publishDate为全体样本最晚公告日。缺完整分母未ready；未核验现金流/有息债务列暂不发布。',
      86:'platform-daily-screen-v1离线全交易股票集合；短/中/长MA5/10/20、10/20/60、20/60/120。趋势信号和评分=命中6种透明条件数量/6×100，非原厂专有分；完整流程/热身资格见方法文档。',
      87:'platform-daily-screen-v1；仅5/6箱体突破、状态2确认：收盘突破之前20/60/120日最高/最低，不使用本日或未来定义之前箱体。双底/头肩/形成中算法未发布，不接受其筛选。',
      88:'platform-daily-screen-v1；公开放量2倍/缩量0.7倍/破位1.5倍等阈值和反馈分类，量股额元；评分50+25×(正向命中数-负向命中数)限0..100，并非原厂分。只支持信号1..4，无换手异常5。',
      89:'Tushare完整全市场moneyflow快照；大/超大=原始买卖差，主力=大+超大，中小=中+小，总净额保留provider net_mf_amount不以分组和冒充。金额万元，min/max以主力绝对额筛选；不支持缺价格的401..404。',
      85:'platform-factor-v1透明算法：closePriceReturn=同锚复权close/prev_close-1小数，closePosition=(2C-H-L)/(H-L)，volumeOpenPriceCorr=近20交易日成交量与复权开盘Pearson相关。无方差/热身不足省略，不冒充原厂未公开横截面/中性化因子。',
      90:'daily-technical-v1固定周期指标、MA5/20/60多空排列及MA5-MA20/MACD DIF-DEA/KDJ K-D交叉。原文signalCodes含$36缺失映射，本期仅允许空数组，不将数字猜成策略。必须stockCodes显式至多20只；不支持无筛选全市场即时重算。',
      104:'原生margin_target采集适配已建，但本次授权实测被上游拒绝，尚未核验真实B融资/S融券类别及in/out日期，按source_pending保留；不能拿margin_secs当日出现就假定纳入日期。',
      113:'原生stk_seasoned全流程字段直接映射：金额人民币元、发行数量股、价格元。原文枚举和来源文本不等价者只保留文本，不硬编审批进度码。日期按来源最新ann_date过滤，不以首次公告代替最新披露。',
      171:'原生hk_cashflow长表明确中文科目逐项映射；官方doc391明定金额人民币元，非港币交易币种。按报告期过滤，不推断公告日/会计区间/PIT；重复科目版本须先核验，不混财务摘要。',
      172:'原生hk_balancesheet长表明确中文科目逐项映射；官方doc390明定金额人民币元。按报告期过滤，不猜公告日期/累计期间/会计版本；原文无stockCode响应列，按原合同保留名称。',
      173:'原生hk_income长表明确中文科目逐项映射；官方doc389明定人民币元及每股元。不把营运收入和营业额混成一项；不推断公告日和同比/TTM/PIT。',
      6:'全市场已完成日线与每日法定涨跌停限价快照，治理CNY A股，排除B股；当前实现仅收盘后最近实际交易日分布，盘中未ready，不伪装实时。边界严格按原文分桶；停牌无成交个股不计入交易分布。',
      26:'全市场已完成日线与法定限价逐只核对，支持limitFlag=-1/0/1和最多31自然日精确分页；不凭涨跌幅猜ST/IPO规则，不输出未经热身证明的连续天数。',
      30:'合并真实A股RT与其当前SW一级指数RT快照，统一原始观测时间并逐来源检查时效；概念RT/历史极值/市值未证明不返回，不把昨日行业冒充实时。',
      135:'同花顺当前概念成员，使用con_code反查和明确概念字典关联；原生源没有入选日期/历史版本，实际schema不接受历史日期、不输出selectionDate，不伪造PIT。',
      157:'仅SW2021行业指数真实成员in_date/out_date；开始结束按加入日期筛选。普通宽基index_weight仅有月度观察权重，不能证明真实加入/剔除日期，所以本接口不冒充支持普通宽基样本史。',
      300:'治理A股market_daily_basic批量单次SQL；peMry/psMry为已存最新年报静态PE/PS，peTtm/psTtm为最近12月，pb原比率。只支持明确stockCodes至多20只，不开放无筛选全市场扫描；publishDate是交易观察日，不是财报披露PIT。股息率原文示例百分数与实数分数存在歧义暂不发布；不造EV/PEG/预测估值。',
      17:'实际未复权日线收盘与昨收比较，500自然日热身；平盘不虚构上涨/下跌，连续天数只有观察到该链起点才输出。历史高低点等原文未定义算法字段本期不发布。',
      18:'实际stk_limit每日涨跌停价格与同日未复权收盘逐分核对，不用固定10%猜ST/科创/IPO规则；连续计数必须观察到链起点，缺任一日限价不发布。prevClosePriceAdj按原文描述为未复权昨收；另一名称歧义字段暂不发布。',
      25:'A股同锚前复权收盘的区间收益百分数；SW一级为当前已存成员关系，行业收益仅在明确分类-指数桥及日线覆盖时返回，不以当前分类伪造历史PIT。',
      28:'Tushare top_inst原始机构/营业部席位记录；side0为买额前5、1为卖额前5，分别显示买入/卖出；买卖金额和合计人民币元，不将净买当总额。',
      107:'只提取stk_managers原文职位严格等于董事长/总经理/总裁的任职事实，不通过文本相似度猜代理/副职。不推断候选、变更原因或任职类别。',
      179:'hk_daily_adj总股本口径换手率百分数；近5/21/63/126实际交易日累计换手，不是复合收益或均值；不完整窗口不输出该期间。',
      180:'hk_daily_adj最新已存事实的总股本/流通港股股数与港币市值元；不将财务EPS静态比率冒充PE_TTM，不发布预测比率。',
      3:'只做治理A股代码/完整简称的参数字面匹配，不假装语义预测。多实体全部返回entities，只有唯一匹配才给顶层code/name；1.0表示精确文字匹配，不是模型概率。',
      29:'独立定时RT快照，沪深京治理A股；涨跌幅为小数比率，成交量股/金额元。实际交易日和180秒盘中陈旧检查，缺失/陈旧不以0填充。',
      32:'批量RT快照，涨跌幅小数比率；按参照扩展合同A股dealStockAmount使用手（股/100），金额元。全批完整后返回。',
      123:'SW2021实际指数RT报价，涨跌幅小数比率、成交量股。不是成员均涨幅；缺失或陈旧不回退昨天行情冒充实时。',
      126:'指定至多20个SW行业的RT实际指数报价，支持已实现字段排序和层级筛选；小数涨幅、股数。不是全市场排名或成分均价。',
      147:'治理指数的独立RT快照，涨跌幅小数比率、金额元。RT指数成交量与参照股数口径尚无可靠单位证明，本期不开放该列。',
      19:'资金流金额严格保留参照合同万元单位；仅原始买入/卖出金额，不以简单相减冒充L2净流入定义。',
      100:'大宗交易：tradeVolume万股、marginShortBalance为成交金额万元（按原字段名保留，非两融余额）；价格元，不乘错10000。',
      115:'按原路径提供十大流通股东事实；原标题与路径口径存在歧义，明示流通股东源，不混入普通十大股东。持股股数/比例保留源定义。',
      116:'质押和累计质押按参照合同万股；holdingShares保留源万股，比例为百分数。缺少的质押人角色/比例不推断。',
      150:'指数估值只覆盖已采集index_dailybasic支持的指数，PE_TTM/PB及换手率，指数total_mv原生人民币元（不同于股票daily_basic万元），不乘10000；非全指数估值，不输出未经核验5年分位。',
      151:'指数估值只覆盖已采集index_dailybasic支持的指数，PE_TTM/PB及换手率，指数total_mv原生人民币元（不同于股票daily_basic万元），不乘10000；非全指数估值，不输出未经核验5年分位。',
      24:'单日及10/5/10/20/65/130/260交易日换手率算术均值；百分数不除100。热身不足省略对应均值，保留同一流通分母口径。',
      99:'当前已存SW2021成员事实；不根据最新分类回填历史，未提供历史PIT字段。',
      128:'SW2021行业历史OHLC；不把指数总成交量与行业全成员成交量混用，量额单位尚未核验的列不开放。',
      131:'基于有效期成员的流通股本加权换手率（百分数），10交易日算术均值；查询区间必填且最多94自然日，必须全部成员指标覆盖。',
      133:'基于有效期成员的正值PE_TTM/PB/PS_TTM算术均值，不拿整体市值/利润比替代均值；区间最多94自然日。成员有效期不是当时可得PIT版本。',
      134:'SW指数与沪深300实际共同交易日的区间涨幅相减，周期按1/2/3/4/5/10/15/21/42/63/126/252/756/1260交易日。不是回归alpha；不输出未经定义的alpha字段。',
      149:'指数实际日线的窗口收益、52周高低及21/63/126/252/756交易日风险；样本标准差×sqrt252，收益几何年化，Sharpe假定无风险利率0。不是原厂天气/热度/预测评分，未公开算法字段不返回。',
      136:'仅SW2021的三级分类字典，原行业编码/index_code保持，不把其他分类按名称混合。',
      137:'仅已采集同花顺概念字典，使用来源概念代码；不捏造CLS代码。',
      177:'本地HK未复权日线×逐日因子/末日锚；昨收取前一实际交易日的同锚收盘，成交量股不复权；仅发布有完整因子覆盖的窗口。',
      178:'基于同锚复权收盘，1周/1、3、6、12自然月回溯到最近已存交易日计算；基准不足省略对应字段。',
      156:'优先治理master；普通宽基仅接受现有a_share_market明确列出的8个指数角色白名单，绝不将股票代码猜成指数；全称/基期等只读已采集index_basic事实。',
      152:'指数1日/1周/1、3、6、12自然月/YTD收益；按自然日期回溯最近实际交易日，不将周末当交易日。',
    }
    return overrides.get(number,'读取独立已完成的真实来源采集快照；按实际日期字段过滤、稳定排序和精确总数分页。不在用户请求中采集或回退网络；仅开放已核验schema列，不推断缺失分类、状态或事件。')


OPERATIONS=[];OVERRIDES={};BY_MAPPER={}
for number,(product,names) in SPECS.items():
    seed=REFERENCE[number-1];row=row_model(seed,number,names);request=request_model(seed,number)
    paginated='pageNum' in seed['responseSchema'].get('properties',{})
    object_data=seed['responseSchema']['properties']['data'].get('type')=='object'
    response=(create_model('MarketProductObject'+str(number),code=(int,0),message=(str,'ok'),data=(row,...)) if object_data else PageResponse[row] if paginated else ListResponse[row])
    if number==129:response=create_model('IndustryConstituentResponse',__base__=ListResponse[row],totalCount=(int,...),pages=(int,...),page=(int,...),pageSize=(int,...),hasNextPage=(bool,...),nextPage=(int,...),lastPage=(bool,...))
    if number==32:response=create_model('RealtimeExtendedResponse',__base__=ListResponse[row],hasNextPage=(bool,...),lastPage=(int,...),nextPage=(int,...),page=(int,...),pageSize=(int,...),pages=(int,...),totalCount=(int,...))
    specification=dict(id=seed['operationId'],name=seed['title'],path=seed['path'],method=seed['method'],
                       upstream='findata',source_path='/market-products/'+product,mapper='market_product_'+str(number),
                       request=request,row=row,paginated=paginated,response_model=response,
                       coverage='source_pending' if number==104 else 'partial',description=note(number,product))
    BY_MAPPER[specification['mapper']]=(number,product,names.split())
    if number in {24,156}:OVERRIDES[seed['operationId']]={key:val for key,val in specification.items() if key not in {'id','name','path','method'}}
    else:OPERATIONS.append(specification)


def source_params(op,request):
    info=BY_MAPPER.get(op.mapper)
    if info is None:return None
    values=request.model_dump(mode='json',exclude_none=True);codes=[]
    for prefix in ('stock','index','industry'):
        if values.get(prefix+'Code') and not (prefix=='industry' and info[1]=='industries'):codes=[values[prefix+'Code']]
        elif values.get(prefix+'Codes'):codes=values[prefix+'Codes']
    filters={name:values[name] for name in ('cycleType','matchMode','minTrendScore','patternCodes','statusCodes','minVolumePriceScore','priceFeedbacks','minAmount','maxAmount','date','signalCodes','signalMatchMode','limitFlag','positionStatus','industryCode','industryName','conceptName','input','order','sortColumn','industryLevel','queryDate','minIndustryWeight') if name in values}
    if info[1]!='industries':filters.pop('industryCode',None)
    if info[0]==158:
        return dict(codes=','.join(codes),start_date=values['queryDate'],end_date=values['queryDate'],
                    page=values.get('pageNum',1),page_size=values.get('pageSize',100),filters=json.dumps(filters,ensure_ascii=False))
    return dict(codes=','.join(codes),start_date=values.get('beginDate','1900-01-01' if info[1] in {'stock_names','stock_managers'} else '2020-01-01'),
                end_date=values.get('endDate',request._as_of.isoformat()),page=values.get('pageNum',values.get('page',1)),
                page_size=values.get('pageSize',500 if not op.paginated else 100),filters=json.dumps(filters,ensure_ascii=False))


def map_response(op,request,body):
    info=BY_MAPPER.get(op.mapper)
    if info is None:return None
    number,product,_=info;params=source_params(op,request)
    if (not isinstance(body,dict) or body.get('source')!='open_market_products' or body.get('product')!=product
            or not isinstance(body.get('items'),list) or type(body.get('total')) is not int or body['total']<len(body['items'])
            or type(body.get('page')) is not int or body['page']!=params['page']
            or type(body.get('page_size')) is not int or body['page_size']!=params['page_size']
            or len(body['items'])>params['page_size']):raise APIError(503,50302,'市场产品来源或分页不符合合同')
    expected=min(params['page_size'],max(0,body['total']-(params['page']-1)*params['page_size']))
    if len(body['items'])!=expected:raise APIError(503,50302,'市场产品返回的分页不完整')
    if not op.paginated and number!=129 and 'pageNum' not in type(request).model_fields and body['total']!=len(body['items']):raise APIError(503,50302,'本次查询超出完整返回范围')
    if number==129:return map_industry_members(op,request,body,params)
    raw_codes=[code for code in params['codes'].split(',') if code]
    selected={code.split('.')[0] for code in raw_codes}
    suffixed_markets={code.split('.')[0]:{c.split('.')[1].lower() for c in raw_codes if '.' in c and c.split('.')[0]==code.split('.')[0]} for code in raw_codes if '.' in code}
    out=[]
    try:
        for raw in body['items']:
            if not isinstance(raw,dict):raise ValueError('Expected source objects')
            if number in {153,154}:
                raw={**raw,'idnexCode':raw.get('indexCode'),'idnexName':raw.get('indexName')}
            if number==30:
                quote=raw.get('stockRealQuote')
                if not isinstance(quote,dict) or quote.get('stockCode') not in selected:raise ValueError('Merged quote security mismatch')
                if quote.get('stockCode') in suffixed_markets and quote.get('marketType') and str(quote.get('marketType')).lower() not in suffixed_markets[quote['stockCode']]:
                    raise ValueError('Merged quote market mismatch')
            for key in ('stockCode','indexCode','idnexCode'):
                if raw.get(key) and selected and raw[key] not in selected:raise ValueError('Different product returned')
                if raw.get(key) in suffixed_markets:
                    mt=raw.get('marketType') or raw.get('exchangeCode')
                    if mt and str(mt).lower() not in suffixed_markets[raw[key]]:raise ValueError('Different market returned')
            date_value=raw.get('date') or (raw.get('publishDate') if number==300 else raw.get('changeDate') if number==105 else None)
            if number==105 and (not raw.get('changeDate') or not raw.get('managerName') or not raw.get('holderName') or not raw.get('sharesChange')):raise ValueError('Incomplete single-day executive trade')
            if number in {86,87,88}:
                observed=date.fromisoformat(raw['tradeDate'])
                if observed>request._as_of or (getattr(request,'date',None) and observed!=request.date):raise ValueError('Different screening date')
            if date_value:
                observed=date.fromisoformat(date_value[:10])
                if not params['start_date']<=observed.isoformat()<=params['end_date']:raise ValueError('Observation outside requested window')
            identity={'stockCode','stockName','indexCode','indexName','idnexCode','idnexName','industryCode','industryName','date','publishDate','announceDate','endDate'}
            if number not in {3,9,136,137,156} and not any(key in op.row.model_fields and key not in identity and value not in (None,'') for key,value in raw.items()):
                raise ValueError('Identity-only market product is not a fact')
            row=op.row.model_validate(raw)
            out.append(row.model_dump(mode='json',exclude_none=True))
    except (ValueError,TypeError) as exc:raise APIError(503,50302,'市场产品字段不符合合同') from exc
    object_data=REFERENCE[number-1]['responseSchema']['properties']['data'].get('type')=='object'
    if object_data and len(out)!=1:raise APIError(503,50301,'当前单对象产品未就绪')
    result=dict(code=0,message='ok',data=out[0] if object_data else out)
    if number==32:result.update(hasNextPage=False,lastPage=1,nextPage=1,page=1,pageSize=len(out),pages=1,totalCount=len(out))
    if op.paginated:result.update(pageNum=params['page'],pageSize=params['page_size'],totalCount=body['total'])
    return result


def example_for(op):
    info=BY_MAPPER.get(op.mapper)
    if info is None:return None
    _,product,_=info;fields=op.request.model_fields;example={}
    for prefix,code in [('stock','00700.HK' if product.startswith('hk_') else '000001.SZ'),('index','801780.SI' if product=='index_members' else '000300.SH'),('industry','480000')]:
        if prefix+'Code' in fields:example[prefix+'Code']=code
        elif prefix+'Codes' in fields:example[prefix+'Codes']=[code]
    if product=='industries':example.pop('industryCode',None)
    if 'date' in fields:example['date']='2026-01-09'
    if 'queryDate' in fields:example['queryDate']='2026-01-09'
    if 'signalCodes' in fields:example['signalCodes']=[]
    if 'patternCodes' in fields:example['patternCodes']=['5']
    if 'limitFlag' in fields:example['limitFlag']=1
    if 'input' in fields:example['input']='分析600570恒生电子'
    financial=product in {'industry_financial_ttm','industry_solvency','hk_cashflow','hk_balance','hk_income'}
    if 'beginDate' in fields:example['beginDate']='2025-01-01' if financial else '2026-01-05'
    if 'endDate' in fields:example['endDate']='2025-12-31' if financial else '2026-01-09'
    if 'page' in fields:example['page']=1
    if 'pageNum' in fields:example['pageNum']=1
    if 'pageSize' in fields:example['pageSize']=20
    return example


def map_industry_members(op,request,body,params):
    from math import ceil
    try:
        industry=body['industry']
        code=params['codes'].split('.')[0]
        if not isinstance(industry,dict) or industry.get('industryCode')!=code:raise ValueError('Different industry')
        if industry.get('stockAmount')!=body['total'] or industry.get('industryAmount')!=body['total']:raise ValueError('Incomplete constituent summary')
        allowed={'stockCode','stockName','marketType','openPrice','closePriceYDay','currentPrice','changeRatio','highPrice','lowPrice','dataTime'}
        quotes=[];seen=set()
        for raw in body['items']:
            if not isinstance(raw,dict) or not raw.get('stockCode') or raw['stockCode'] in seen:raise ValueError('Invalid constituent')
            seen.add(raw['stockCode'])
            quotes.append({k:v for k,v in raw.items() if k in allowed})
        counts=[industry.get(key) for key in ('stockUpAmount','stockDownAmount','stockBxAmount')]
        if any(type(v) is not int or v<0 for v in counts) or sum(counts)!=body['total']:raise ValueError('Constituent counts are inconsistent')
        row=op.row.model_validate({**industry,'stockRealQuotes':quotes}).model_dump(mode='json',exclude_none=True)
        pages=ceil(body['total']/params['page_size']);page=params['page'];has_next=page<pages
        return dict(code=0,message='ok',data=[row],totalCount=body['total'],pages=pages,page=page,pageSize=params['page_size'],hasNextPage=has_next,nextPage=page+1 if has_next else page,lastPage=not has_next)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:raise APIError(503,50302,'行业成分实时产品不符合合同') from exc
