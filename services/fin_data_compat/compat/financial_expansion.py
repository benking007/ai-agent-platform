"""Audited raw consolidated-statement field maps, without normalized fallback."""
from datetime import date
import re
from typing import Literal

from pydantic import Field, PrivateAttr, create_model, model_validator

from .contracts import PageRequest, Row, StockCode
from .errors import APIError
from .calendar_expansion import today


class FinancialRequest(PageRequest):
    stockCode: StockCode|None=None
    stockCodes: list[StockCode]|None=Field(default=None,min_length=1,max_length=20)
    beginDate: date = Field(default=date(2020, 1, 1), ge=date(2020, 1, 1))
    endDate: date | None = None
    _as_of: date = PrivateAttr(default_factory=lambda: today())

    @model_validator(mode="after")
    def ordered_window(self):
        if (self.stockCode is None)==(self.stockCodes is None):raise ValueError('Provide exactly one stockCode or stockCodes')
        if self.stockCodes and len({value.split('.')[0] for value in self.stockCodes})!=len(self.stockCodes):raise ValueError('Duplicate security roles')
        if self.endDate and (self.beginDate > self.endDate or (self.endDate-self.beginDate).days > 3660):
            raise ValueError("Window must be ordered and at most 3660 days")
        return self


class FlowStatementRow(Row):
    stockCode: str
    stockName: str | None = None
    publishDate: str
    reportDate: str
    reportType: Literal['Q1', 'I', 'T', 'F']
    fiscalPeriod: Literal['3', '6', '9', '12']


class BalanceStatementRow(Row):
    stockCode: str
    stockName: str | None = None
    publishDate: str
    reportPeriodEnd: str
    reportType: Literal['Q1', 'I', 'T', 'F']
    fiscalPeriod: Literal[3, 6, 9, 12]


# Provider field definitions: Tushare income/doc33, balancesheet/doc36,
# cashflow/doc44. Keep semantically different facts separate. In particular,
# total_share is shares and is deliberately NOT mapped to shareCapital (CNY).
MAPS = {
    'income': {
        'totalOperatingRevenue':'total_revenue', 'revenue':'revenue', 'interestIncome':'int_income',
        'interestExpense':'int_exp', 'costOfRevenue':'total_cogs', 'costOfGoodsSold':'oper_cost',
        'sellingExpense':'sell_exp', 'adminExpense':'admin_exp', 'financeExpense':'fin_exp',
        'taxAndSurcharge':'biz_tax_surchg', 'assetImpairmentLoss':'assets_impair_loss',
        'fairValueChangeIncome':'fv_value_chg_gain', 'investmentIncome':'invest_income',
        'operatingProfit':'operate_profit', 'nonOperatingIncome':'non_oper_income',
        'nonOperatingExpense':'non_oper_exp', 'profitBeforeTax':'total_profit', 'incomeTax':'income_tax',
        'netProfit':'n_income', 'netProfitParent':'n_income_attr_p', 'netProfitMinority':'minority_gain',
        'epsBasic':'basic_eps', 'epsDiluted':'diluted_eps', 'otherComprehensiveIncomeAt':'oth_compr_income',
        'totalComprehensiveIncome':'t_compr_income',
    },
    'bs': {
        'totalAssets':'total_assets', 'totalCurrentAssets':'total_cur_assets', 'cashAndEquiv':'money_cap',
        'notesReceivable':'notes_receiv', 'accountsReceivable':'accounts_receiv', 'prepayments':'prepayment',
        'otherReceivables':'oth_receiv', 'inventory':'inventories', 'totalNonCurrentAssets':'total_nca',
        'longTermEquityInvest':'lt_eqt_invest', 'investmentProperty':'invest_real_estate',
        'fixedAssets':'fix_assets', 'constructionInProgress':'cip', 'intangibleAssets':'intan_assets',
        'goodwill':'goodwill', 'deferredTaxAssets':'defer_tax_assets', 'totalLiabilities':'total_liab',
        'totalCurrentLiab':'total_cur_liab', 'shortTermBorrowing':'st_borr', 'notesPayable':'notes_payable',
        'accountsPayable':'acct_payable', 'advanceReceipts':'adv_receipts', 'employeePayable':'payroll_payable',
        'taxPayable':'taxes_payable', 'otherPayables':'oth_payable', 'totalNonCurrentLiab':'total_ncl',
        'longTermBorrowing':'lt_borr', 'bondsPayable':'bond_payable', 'deferredTaxLiab':'defer_tax_liab',
        'totalEquity':'total_hldr_eqy_inc_min_int', 'equityParent':'total_hldr_eqy_exc_min_int',
        'capitalReserve':'cap_rese', 'surplusReserve':'surplus_rese', 'retainedEarnings':'undistr_porfit',
        'minorityInterest':'minority_int', 'totalLiabilitiesEquity':'total_liab_hldr_eqy',
    },
    'cf': {
        'cfo':'n_cashflow_act', 'cashInflowOperating':'c_inf_fr_operate_a', 'cashRecvSales':'c_fr_sale_sg',
        'cashRecvTaxRefund':'recp_tax_rends', 'cashPaidGoodsServices':'c_paid_goods_s',
        'cashPaidEmployees':'c_paid_to_for_empl', 'cashPaidTax':'c_paid_for_taxes',
        'cashOutflowOperating':'st_cash_out_act', 'cfi':'n_cashflow_inv_act',
        'cashInflowInvesting':'st_cash_in_inv_act', 'cashOutflowInvesting':'st_cash_out_inv_act',
        'cashPaidFixedAssets':'c_pay_acq_const_fiolta', 'cff':'n_cash_flows_fnc_act',
        'cashInflowFinancing':'st_cash_in_fnc_act', 'cashOutflowFinancing':'st_cash_out_fnc_act',
        'cashRecvBorrowing':'c_recp_borrow', 'cashPaidDebt':'c_prepay_amt_borr',
        'fxEffectOnCash':'eff_fx_flu_cash', 'netCashIncrease':'n_incr_cash_cash_equ',
        'cashBeginPeriod':'c_cash_equ_beg_period', 'cashEndPeriod':'c_cash_equ_end_period',
    },
}

from pathlib import Path
import json
STATEMENT_CONTRACT=json.loads((Path(__file__).resolve().parents[1]/'contracts/financial_statement_fields.json').read_text())
MAPS={kind:dict(fields) for kind,fields in STATEMENT_CONTRACT['raw'].items()}

ROWS = {kind: create_model(name, __base__=BalanceStatementRow if kind=='bs' else FlowStatementRow,
                          **{public:(float | None, Field(default=None,description='元/股' if public in {'epsBasic','epsDiluted'} else '元')) for public in fields})
        for kind,name,fields in [('income','IncomeStatementRow',MAPS['income']),
                                 ('bs','BalanceSheetRow',MAPS['bs']), ('cf','CashFlowRow',MAPS['cf'])]}

OPERATIONS = [dict(id=identifier,name=name,path=path,upstream='findata',source_path='/stock/financial-statements',
                   mapper='financial_'+kind,request=FinancialRequest,row=ROWS[kind],
                   description='单只治理A股、按报告期末筛选（默认2020年至上海当日）。原始合并累计报表，优先最新已存调整合并报表；金额元、每股收益元/股。仅发布已核验字段，不使用归一化列的回退值。不提供单季差分、历史公告时点或批量；修订覆盖历史，不能用于PIT回测。')
              for kind,identifier,name,path in (
                  ('cf','list_stock_cash_flows','现金流表','/stock/cash-flows'),
                  ('income','list_stock_income_statements','利润表','/stock/income-statements'),
                  ('bs','list_stock_balance_sheet','资产负债表','/stock/balance-sheets'),
              )]


def source_params(op, request):
    if not op.mapper.startswith('financial_'):
        return None
    end=request.endDate or request._as_of
    if request.beginDate>end or (end-request.beginDate).days>3660:
        raise APIError(400,40001,'报告期范围须有序且不超过3660天')
    return dict(**({'stock_code':request.stockCode} if request.stockCode else {'stock_codes':','.join(request.stockCodes)}),statement_type=op.mapper.removeprefix('financial_'),
                report_start=request.beginDate.isoformat(),report_end=end.isoformat(),
                page=request.pageNum,page_size=request.pageSize)


def map_response(op, request, body):
    if not op.mapper.startswith('financial_'):
        return None
    params=source_params(op,request); kind=params['statement_type']
    if (not isinstance(body,dict) or not isinstance(body.get('items'),list)
            or type(body.get('total')) is not int or body['total']<len(body['items'])
            or type(body.get('page')) is not int or body.get('page')!=request.pageNum
            or type(body.get('page_size')) is not int or body.get('page_size')!=request.pageSize
            or len(body['items'])>request.pageSize or body.get('source')!='financial_statements'
            or body.get('statement_type')!=kind or body.get('value_basis')!='raw_consolidated_latest_revision'
            or body.get('date_filter')!='report_period_end'
            or body.get('units')!={'amount':'CNY','eps':'CNY_per_share'}):
        raise APIError(503,50302,'财务数据来源或口径不符合合同')
    rows=[]; periods=set()
    try:
        from .mapping import date_text
        selected=request.stockCodes or [request.stockCode]
        if request.stockCodes:
            symbols=body.get('symbols')
            if not isinstance(symbols,list) or len(symbols)!=len(selected) or len(set(symbols))!=len(symbols) or any(not isinstance(symbol,str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol) or not any(symbol.split('.')[0]==code.split('.')[0] and ('.' not in code or symbol==code) for code in selected) for symbol in symbols):raise ValueError('Unverified batch identities')
        for raw in body['items']:
            symbol=raw['ts_code']
            if (not isinstance(symbol,str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)',symbol)
                    or not any(symbol.split('.')[0]==value.split('.')[0] and ('.' not in value or symbol==value) for value in selected)):
                raise ValueError('Different security')
            period=date_text(raw['end_date']); publish=date_text(raw['publish_date'])
            if ((symbol,period) in periods or not params['report_start']<=period<=params['report_end']
                    or raw.get('report_type') not in {'1','4'} or publish<period):
                raise ValueError('Invalid statement period')
            periods.add((symbol,period))
            quarter={'03-31':('Q1',3),'06-30':('I',6),'09-30':('T',9),'12-31':('F',12)}[period[5:]]
            values={public:raw.get(private) for public,private in MAPS[kind].items()}
            if not any(value is not None for value in values.values()):
                raise APIError(503,50301,'当前财务指标尚未覆盖该报告期')
            if any(isinstance(value,bool) for value in values.values()):
                raise ValueError('Boolean financial value')
            values.update(stockCode=symbol.split('.')[0],stockName=raw.get('stock_name'),publishDate=publish,
                          reportType=quarter[0],fiscalPeriod=quarter[1] if kind=='bs' else str(quarter[1]))
            values['reportPeriodEnd' if kind=='bs' else 'reportDate']=period
            rows.append(op.row.model_validate(values).model_dump(mode='json',exclude_none=True))
    except (ValueError,TypeError,KeyError) as exc:
        raise APIError(503,50302,'财务字段或报告期不符合合同') from exc
    return dict(code=0,message='ok',data=rows,pageNum=request.pageNum,pageSize=request.pageSize,totalCount=body['total'])
