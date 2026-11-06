"""Deterministic financial facts. No network, writes, or invented provider scores."""
from __future__ import annotations
from datetime import date, timedelta
from decimal import Decimal
import json
import math

VERSION = 'financial-facts-v1'
# Native statements retain the distinct source facts; never normalized fallbacks.
STATEMENTS = {
    'income': {'totalOperatingRevenue':'total_revenue','revenue':'revenue','interestIncome':'int_income',
        'interestExpense':'int_exp','costOfRevenue':'total_cogs','costOfGoodsSold':'oper_cost',
        'sellingExpense':'sell_exp','adminExpense':'admin_exp','financeExpense':'fin_exp',
        'taxAndSurcharge':'biz_tax_surchg','assetImpairmentLoss':'assets_impair_loss','fairValueChangeIncome':'fv_value_chg_gain',
        'investmentIncome':'invest_income','operatingProfit':'operate_profit','nonOperatingIncome':'non_oper_income',
        'nonOperatingExpense':'non_oper_exp','profitBeforeTax':'total_profit','incomeTax':'income_tax',
        'netProfit':'n_income','netProfitParent':'n_income_attr_p','netProfitMinority':'minority_gain',
        'epsBasic':'basic_eps','epsDiluted':'diluted_eps','otherComprehensiveIncomeAt':'oth_compr_income','totalComprehensiveIncome':'t_compr_income'},
    'bs': {'totalAssets':'total_assets','totalCurrentAssets':'total_cur_assets','cashAndEquiv':'money_cap',
        'notesReceivable':'notes_receiv','accountsReceivable':'accounts_receiv','prepayments':'prepayment',
        'otherReceivables':'oth_receiv','inventory':'inventories','totalNonCurrentAssets':'total_nca',
        'longTermEquityInvest':'lt_eqt_invest','investmentProperty':'invest_real_estate','fixedAssets':'fix_assets',
        'constructionInProgress':'cip','intangibleAssets':'intan_assets','goodwill':'goodwill','deferredTaxAssets':'defer_tax_assets',
        'totalLiabilities':'total_liab','totalCurrentLiab':'total_cur_liab','shortTermBorrowing':'st_borr',
        'notesPayable':'notes_payable','accountsPayable':'acct_payable','advanceReceipts':'adv_receipts',
        'employeePayable':'payroll_payable','taxPayable':'taxes_payable','otherPayables':'oth_payable',
        'totalNonCurrentLiab':'total_ncl','longTermBorrowing':'lt_borr','bondsPayable':'bond_payable',
        'deferredTaxLiab':'defer_tax_liab','totalEquity':'total_hldr_eqy_inc_min_int','equityParent':'total_hldr_eqy_exc_min_int',
        'capitalReserve':'cap_rese','surplusReserve':'surplus_rese','retainedEarnings':'undistr_porfit',
        'minorityInterest':'minority_int','totalLiabilitiesEquity':'total_liab_hldr_eqy'},
    'cf': {'cfo':'n_cashflow_act','cashInflowOperating':'c_inf_fr_operate_a','cashRecvSales':'c_fr_sale_sg',
        'cashRecvTaxRefund':'recp_tax_rends','cashPaidGoodsServices':'c_paid_goods_s','cashPaidEmployees':'c_paid_to_for_empl',
        'cashPaidTax':'c_paid_for_taxes','cashOutflowOperating':'st_cash_out_act','cfi':'n_cashflow_inv_act',
        'cashInflowInvesting':'st_cash_in_inv_act','cashOutflowInvesting':'st_cash_out_inv_act',
        'cashPaidFixedAssets':'c_pay_acq_const_fiolta','cff':'n_cash_flows_fnc_act','cashInflowFinancing':'st_cash_in_fnc_act',
        'cashOutflowFinancing':'st_cash_out_fnc_act','cashRecvBorrowing':'c_recp_borrow','cashPaidDebt':'c_prepay_amt_borr',
        'fxEffectOnCash':'eff_fx_flu_cash','netCashIncrease':'n_incr_cash_cash_equ','cashBeginPeriod':'c_cash_equ_beg_period',
        'cashEndPeriod':'c_cash_equ_end_period'},
}
from pathlib import Path
STATEMENT_CONTRACT=json.loads(Path(__file__).with_name('statement_fields.json').read_text())
STATEMENTS={kind:dict(fields) for kind,fields in STATEMENT_CONTRACT['raw'].items()}

# Proven raw fina_indicator fields; source ratios are percent, not fractions.
INDICATORS = {'grossMargin':'grossprofit_margin','netMargin':'netprofit_margin',
    'roic':'roic','revenueYoy':'or_yoy','netProfitYoy':'netprofit_yoy', 'opProfitGrowth1y':'op_yoy',
    'equityGrowth1y':'eqt_yoy','taGrowth1y':'assets_yoy','npRecurringGrowth1y':'dt_netprofit_yoy',
    'receivableTurnover':'ar_turn','inventoryDays':'invturn_days','payableDays':'apturnover_days',
    'currentAssetTurnover':'ca_turn','totalFixedAssetTurnover':'total_fa_trun','inventoryTurnover':'inv_turn',
    'currentRatio':'current_ratio','quickRatio':'quick_ratio','debtAssetRatioPct':'debt_to_assets',
    'debtRatio':'debt_to_assets','epsDiluted':'diluted2_eps',
    'revenuePs':'revenue_ps','cfoPs':'ocfps','netProfitParentDeducted':'profit_dedt',
    'ebit':'ebit','ebitda':'ebitda','fcff':'fcff','fcfe':'fcfe','roaEbit':'roa',
    'interestBearingDebt':'interestdebt','interestCoverageEbit':'ebit_to_interest',
    'ebitInterestCoverage':'ebit_to_interest','cfoToCurrentLiab':'ocf_to_shortdebt',
    'cfoToInterestBearingDebt':'ocf_to_interestdebt','cfoToTotalLiabilities':'ocf_to_debt',
    'operatingCashToOperatingProfit':'ocf_to_profit','cashReceivedSalesToRevenue':'salescash_to_or',
    'assetTurnover':'assets_turn'}
# Field allowlists prevent one computed family from leaking into another API.
GROUPS = {
    39: ['roe','netMarginParent','assetTurnover','equityMultiplier','netMargin','netProfitParentRatio','revenue',
                        'totalAssetsAvg','equityParentAvg','taxBurden','interestBurden','ebitMargin','netProfitParent','netProfit',
                        'totalAssetsEndPeriod','totalAssetsBeginPeriod','equityParentEndPeriod','equityParentBeginPeriod','profitBeforeTax','ebit'],
    42: ['epsBasic','tRevPS','cfps','fcfToEquityPs'],
    43: ['revenueYoy','revGrowth1y','npGrowth1y','epsGrowth1y','taGrowth1y','npRecurringGrowth1y','opProfitGrowth1y','cfoGrowth1y','equityGrowth1y','netProfitYoy'],
    44: ['grossMargin','netMargin','roeDiluted','roeDeductedDiluted','roa','roic','roaEbit'],
    45: ['totalFixedAssetTurnover','currentAssetTurnover','receivableTurnover','inventoryDays','payableDays'],
    46: ['cfoToCurrentLiab','interestCoverageEbit','cfoToTotalLiabilities','cfoToInterestBearingDebt','cfoToNonCurrentLiab',
                        'operatingProfitToCurrentLiab','operatingProfitToTotalLiabilities','ebitdaToTotalLiabilities','ebitdaToInterestBearingDebt','debtRatio'],
    47: ['advanceReceiptsToRevenuePct','cashReceivedSalesToRevenuePct','cfoToOperatingRevenuePct','operatingCashToAssets','operatingCashToParentProfit','operatingCashToOperatingProfit'],
}
DERIVED_FIELDS = ['grossMargin','operatingProfitMarginPct','netMargin','roeDiluted','roa','roic','epsGrowth1y',
    'revGrowth1y','debtAssetRatioPct','currentRatio','quickRatio','epsDiluted','epsDeducted','revenuePs','cfoPs',
    'netOperatingCashFlow','ocfToNetProfitRatio','receivableTurnover','inventoryTurnover','assetTurnover','npGrowth1y',
    'netProfitParentDeducted','ebitda','ebit','interestBearingDebt','cfoToCurrentLiab','cashReceivedSalesToRevenue','cfoToRevenue',
    'taGrowth1y','npRecurringGrowth1y','opProfitGrowth1y','cfoGrowth1y','equityGrowth1y','receivablesToAssetsPct',
    'advanceReceiptsToRevenue','sellingExpenseToRevenue','adminExpenseToRevenue','financeExpenseToRevenue','fcff','fcfe']
GROUPS[41] = DERIVED_FIELDS
for num, base in {49:43,50:41,51:42,52:44,53:45,54:46,55:47,64:46,65:44,66:41}.items():
    GROUPS[num] = ['revenueYoy'] if num==49 else GROUPS[base]
LATEST = {69: {'f2030':'grossMargin','f2040':'operatingProfitMarginPct','f2050':'netMargin','f2060':'roeDiluted','f2070':'roa'},
    71:{'f2130':'epsGrowth1y','f2140':'revGrowth1y'},
    73:{'f2190':'cashDebtRatioPct','f2200':'equityRatioPct','f2210':'ebitInterestCoverage'}}
HISTORY = {70:69,74:73}
FLOW_PRODUCTS = {36:('income','quarter'),37:('cf','quarter'),38:('bs','point'),59:('income','ttm'),60:('cf','ttm')}
PIT_FIELDS = {56: {'totalAssets':'total_assets','totalLiability':'total_liab','totalShareholderEquity':'total_hldr_eqy_inc_min_int','inventories':'inventories','cash':'money_cap'},
    57:{'totalOperatingRevenue':'total_revenue','operatingRevenue':'revenue','netProfit':'n_income','npParentCompanyOwners':'n_income_attr_p','operatingProfit':'operate_profit','totalProfit':'total_profit'},
    58:{'netOperateCashFlow':'n_cashflow_act','netInvestCashFlow':'n_cashflow_inv_act','netFinanceCashFlow':'n_cash_flows_fnc_act','cashEquivalentIncrease':'n_incr_cash_cash_equ'}}

PIT_FIELDS={number:dict(STATEMENT_CONTRACT['pit'][kind]) for number,kind in [(56,'bs'),(57,'income'),(58,'cf')]}
FLOW_PRODUCTS[61]=('bs','point')

def number(value):
    if value is None: return None
    if isinstance(value,bool): raise ValueError('Boolean financial number')
    n=Decimal(str(value))
    if not n.is_finite() or not math.isfinite(float(n)): raise ValueError('Nonfinite financial number')
    return float(n)

def iso(value):
    raw=str(value)
    if len(raw)==8 and raw.isascii() and raw.isdigit(): raw=raw[:4]+'-'+raw[4:6]+'-'+raw[6:]
    return date.fromisoformat(raw[:10]).isoformat()

def ratio(a,b,scale=1):
    if a is None or b is None or b==0: return None
    value=a/b*scale
    return value if math.isfinite(value) else None

def prior_year(period):
    return str(int(period[:4])-1)+period[4:]

def previous_quarter(period):
    year=int(period[:4]); suffix=period[5:]
    return {'03-31':f'{year-1}-12-31','06-30':f'{year}-03-31','09-30':f'{year}-06-30','12-31':f'{year}-09-30'}[suffix]

def flow(rows, period, mode, *, asof=None):
    """Each component must already be published at asof; no future information."""
    current=rows.get(period)
    if not current or (asof and current['publish_date']>asof): return None
    if mode in {'point','cumulative'} or (mode=='quarter' and period.endswith('03-31')) or (mode=='ttm' and period.endswith('12-31')): return current
    if mode=='quarter':
        dependencies=[current,rows.get(previous_quarter(period))]; weights=[1,-1]
    else:
        dependencies=[current,rows.get(str(int(period[:4])-1)+'-12-31'),rows.get(prior_year(period))]; weights=[1,1,-1]
    if any(row is None or (asof and row['publish_date']>asof) for row in dependencies): return None
    # EPS, cash-opening and cash-closing balances are not additive flow amounts.
    excluded={'basic_eps','diluted_eps','c_cash_equ_beg_period','c_cash_equ_end_period'}
    keys=set.intersection(*(set(row) for row in dependencies))
    keys &= set(STATEMENTS['income'].values())|set(STATEMENTS['cf'].values())|{'ebit','ebitda','fcff','fcfe','profit_dedt','fin_exp_int_exp'}
    result={'end_date':period,'publish_date':max(row['publish_date'] for row in dependencies)}
    if current.get('report_type') is not None: result['report_type']=current['report_type']
    for key in keys:
        if key in excluded or key in {'end_date','publish_date','report_type','ts_code','stock_name'}: continue
        values=[number(row.get(key)) for row in dependencies]
        if all(v is not None for v in values): result[key]=sum(v*w for v,w in zip(values,weights))
    return result

def metrics(period, statements, indicators, mode='cumulative', asof=None):
    inc=flow(statements.get('income',{}),period,mode,asof=asof) or {}
    cash=flow(statements.get('cf',{}),period,mode,asof=asof) or {}
    bs=statements.get('bs',{}).get(period,{})
    if asof and bs and bs['publish_date']>asof: bs={}
    prior_period=previous_quarter(period) if mode=='quarter' else prior_year(period) if mode=='ttm' else str(int(period[:4])-1)+'-12-31'
    prior=statements.get('bs',{}).get(prior_period,{})
    if asof and prior and prior['publish_date']>asof: prior={}
    get=lambda row,key:number(row.get(key))
    revenue=get(inc,'revenue'); total_revenue=get(inc,'total_revenue'); cost=get(inc,'oper_cost')
    profit=get(inc,'n_income'); parent=get(inc,'n_income_attr_p'); op=get(inc,'operate_profit'); cfo=get(cash,'n_cashflow_act')
    assets=get(bs,'total_assets'); liabilities=get(bs,'total_liab'); equity=get(bs,'total_hldr_eqy_exc_min_int')
    c_liab=get(bs,'total_cur_liab'); nc_liab=get(bs,'total_ncl')
    a0=get(prior,'total_assets'); e0=get(prior,'total_hldr_eqy_exc_min_int')
    avg_a=(assets+a0)/2 if assets is not None and a0 is not None else None
    avg_e=(equity+e0)/2 if equity is not None and e0 is not None else None
    values={}
    if mode=='cumulative':
        ind=indicators.get(period,{})
        if not asof or ind.get('publish_date','9999')<=asof:
            values={public:number(ind.get(private)) for public,private in INDICATORS.items() if ind.get(private) is not None}
    values.update({
        'grossMargin':ratio(revenue-cost if revenue is not None and cost is not None else None,revenue,100),
        'operatingProfitMarginPct':ratio(op,revenue,100),'netMargin':ratio(profit,revenue,100),
        'roe':ratio(parent,avg_e,100),'roeDiluted':ratio(parent,equity,100),'roa':ratio(profit,avg_a,100),
        'debtAssetRatioPct':ratio(liabilities,assets,100),'debtRatio':ratio(liabilities,assets,100),
        'currentRatio':ratio(get(bs,'total_cur_assets'),c_liab),
        'quickRatio':ratio((get(bs,'total_cur_assets')-get(bs,'inventories')) if get(bs,'total_cur_assets') is not None and get(bs,'inventories') is not None else None,c_liab),
        'cfoToCurrentLiab':ratio(cfo,c_liab),'cfoToTotalLiabilities':ratio(cfo,liabilities),
        'cfoToNonCurrentLiab':ratio(cfo,nc_liab),'operatingProfitToCurrentLiab':ratio(op,c_liab),
        'operatingProfitToTotalLiabilities':ratio(op,liabilities),'netOperatingCashFlow':cfo,
        'ocfToNetProfitRatio':ratio(cfo,profit),'cashReceivedSalesToRevenue':ratio(get(cash,'c_fr_sale_sg'),revenue),
        'cfoToRevenue':ratio(cfo,revenue),'cashDebtRatioPct':ratio(get(cash,'n_incr_cash_cash_equ'),liabilities,100),
        'equityRatioPct':ratio(equity,assets,100),'receivablesToAssetsPct':ratio(get(bs,'accounts_receiv'),assets,100),
        'advanceReceiptsToRevenue':ratio(get(bs,'adv_receipts'),revenue),
        'sellingExpenseToRevenue':ratio(get(inc,'sell_exp'),revenue),
        'adminExpenseToRevenue':ratio(get(inc,'admin_exp'),revenue),'financeExpenseToRevenue':ratio(get(inc,'fin_exp'),revenue),
        'advanceReceiptsToRevenuePct':ratio(get(bs,'adv_receipts'),revenue,100),
        'cashReceivedSalesToRevenuePct':ratio(get(cash,'c_fr_sale_sg'),revenue,100),
        'cfoToOperatingRevenuePct':ratio(cfo,revenue,100),'operatingCashToAssets':ratio(cfo,assets),
        'operatingCashToParentProfit':ratio(cfo,parent),'operatingCashToOperatingProfit':ratio(cfo,op),
        'revenue':revenue,'netProfitParent':parent,'netProfit':profit,'profitBeforeTax':get(inc,'total_profit'),
        'totalAssetsAvg':avg_a,'equityParentAvg':avg_e,'totalAssetsEndPeriod':assets,'totalAssetsBeginPeriod':a0,
        'equityParentEndPeriod':equity,'equityParentBeginPeriod':e0,'equityMultiplier':ratio(avg_a,avg_e),
        'assetTurnover':ratio(revenue,avg_a),'netMarginParent':ratio(parent,revenue,100),
        'netProfitParentRatio':ratio(parent,profit), 'taxBurden':ratio(profit,get(inc,'total_profit')),
    })
    # Keep verified indicator facts when statements cannot derive that metric.
    values={k:v for k,v in values.items() if v is not None}
    for key in ('ebit','ebitda'):
        if inc.get(key) is not None:values[key]=get(inc,key)
    if mode=='cumulative':
        ind=indicators.get(period,{})
        if not asof or ind.get('publish_date','9999')<=asof:
            for public,private in INDICATORS.items():
                if public not in values and ind.get(private) is not None: values[public]=number(ind[private])
        # Per-share field cfps means operating cash flow/share, not total cash flow/share.
        if not asof or ind.get('publish_date','9999')<=asof:
            if ind.get('ocfps') is not None: values['cfps']=number(ind['ocfps'])
            if ind.get('total_revenue_ps') is not None: values['tRevPS']=number(ind['total_revenue_ps'])
            if inc.get('basic_eps') is not None: values['epsBasic']=number(inc['basic_eps'])
    for public,key,kind in [('revGrowth1y','revenue','income'),('revenueYoy','revenue','income'),('npGrowth1y','n_income','income'),
                ('netProfitYoy','n_income','income'),('opProfitGrowth1y','operate_profit','income'),('cfoGrowth1y','n_cashflow_act','cf')]:
        curr=flow(statements.get(kind,{}),period,mode,asof=asof) or {}; old=flow(statements.get(kind,{}),prior_year(period),mode,asof=asof) or {}
        a=get(curr,key); b=get(old,key)
        if a is not None and b is not None and b>0: values[public]=(a/b-1)*100
    shares=get(bs,'total_share')
    if shares is not None and shares>0:
        for public,value in [('epsDiluted',parent),('epsDeducted',values.get('netProfitParentDeducted')),('tRevPS',total_revenue),('revenuePs',revenue),('cfps',cfo),('fcfToEquityPs',values.get('fcfe'))]:
            if value is not None: values[public]=value/shares
    if mode=='quarter':
        ind=indicators.get(period,{})
        if ind.get('q_eps') is not None and (not asof or ind.get('publish_date','9999')<=asof): values['epsBasic']=number(ind['q_eps'])
    if prior:
        for public,num_key in [('receivableTurnover','accounts_receiv'),('currentAssetTurnover','total_cur_assets')]:
            end_value=get(bs,num_key); begin_value=get(prior,num_key)
            mean=(end_value+begin_value)/2 if end_value is not None and begin_value is not None else None
            value=ratio(revenue,mean)
            if value is not None: values[public]=value
    if mode!='cumulative':
        indflow=flow(indicators,period,mode,asof=asof) or {}
        for public,private in [('ebit','ebit'),('ebitda','ebitda'),('fcff','fcff'),('fcfe','fcfe')]:
            if indflow.get(private) is not None: values[public]=number(indflow[private])
    # Quarter/TTM FCFE only exists after additive indicator transformation.
    # FCFF is an enterprise flow and must never substitute for equity FCFE.
    if shares is not None and shares>0 and values.get('fcfe') is not None:
        values['fcfToEquityPs']=values['fcfe']/shares
    for public,value in [('ebitdaToTotalLiabilities',ratio(values.get('ebitda'),liabilities)),
                                                                                        ('ebitdaToInterestBearingDebt',ratio(values.get('ebitda'),values.get('interestBearingDebt'))),
                                                                                        ('ebitInterestCoverage',ratio(values.get('ebit'),get(inc,'fin_exp_int_exp'))),
                                                                                        ('interestCoverageEbit',ratio(values.get('ebit'),get(inc,'fin_exp_int_exp'))),
                                                                                        ('ebitMargin',ratio(values.get('ebit'),revenue,100)),
                                                                                        ('interestBurden',ratio(get(inc,'total_profit'),values.get('ebit')))]:
        if value is not None: values[public]=value
    publish=max([row.get('publish_date','0001-01-01') for row in (inc,cash,bs,indicators.get(period,{})) if row and (not asof or row.get('publish_date','9999')<=asof)] or ['0001-01-01'])
    return values,publish

def statement_rows(conn, master, start, end):
    from routes.open_financial_routes import _verified_statement, _merge_verified_statements, UnverifiedStatementIdentity
    candidates=sorted({int(master['id']),int(master['code'])}); placeholders=','.join(['%s']*len(candidates))
    cursor=conn.cursor(); cursor.execute('SELECT statement_type,end_date,ann_date,report_type,items_json FROM fundamental_financial_statement WHERE instrument_id IN ('+placeholders+") AND end_date>=%s AND end_date<=%s AND report_type IN ('1','4') ORDER BY end_date,report_type LIMIT 2001",(*candidates,start,end))
    fetched=cursor.fetchall()
    if len(fetched)>2000: raise ValueError('Statement window exceeds safe bound')
    verified={}; unidentified=[]
    for raw in fetched:
        kind=raw['statement_type']
        if kind not in STATEMENTS: continue
        try:
            match=_verified_statement(raw,master['symbol'],master['name'],kind)
        except UnverifiedStatementIdentity:
            unidentified.append((kind,iso(raw['end_date']),str(raw['report_type'])))
            continue
        if match is None: continue
        key,item,signature=match; identity=(kind,*key)
        verified[identity]=_merge_verified_statements(verified[identity],(item,signature)) if identity in verified else (item,signature)
    if any(key not in verified for key in unidentified):raise UnverifiedStatementIdentity('Unverified statement has no independent counterpart')
    result={kind:{} for kind in STATEMENTS}
    for (kind,period,report),(item,_) in sorted(verified.items()):
        if period not in result[kind] or report=='4': result[kind][period]=item
    return result

def archive_rows(conn, symbol, start, end):
    cursor=conn.cursor(); cursor.execute('SELECT kind,period_end,publish_date,observed_at,source,payload_hash,payload_json FROM open_financial_versions WHERE symbol=%s AND period_end>=%s AND period_end<=%s ORDER BY publish_date,observed_at,payload_hash LIMIT 4001',(symbol,start,end))
    rows=cursor.fetchall()
    if len(rows)>4000: raise ValueError('Archive window exceeds safe bound')
    return [dict(row,payload=json.loads(row['payload_json'])) for row in rows]
