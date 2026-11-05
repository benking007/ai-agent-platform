"""Deterministic explanations of disclosed facts, not forecasts or analyst reports."""
from . import engine as e

VERSION='disclosed-financial-facts-text-v1'
QUALITY_VERSION='financial-quality9-v1-not-piotroski'


def quality(master,statements,indicators,begin,end,asof):
    out=[]
    for period in sorted(statements['income'],reverse=True):
        if not begin<=period<=end:continue
        prior=e.prior_year(period)
        inc=e.flow(statements['income'],period,'ttm',asof=asof) or {}
        cash=e.flow(statements['cf'],period,'ttm',asof=asof) or {}
        current,_=e.metrics(period,statements,indicators,'ttm',asof)
        previous,_=e.metrics(prior,statements,indicators,'ttm',asof)
        required=['grossMargin','netMargin','roeDiluted','debtRatio']
        if any(current.get(f) is None or previous.get(f) is None for f in required):continue
        profit=e.number(inc.get('n_income'));cfo=e.number(cash.get('n_cashflow_act'))
        if profit is None or cfo is None or current.get('revGrowth1y') is None or current.get('netProfitYoy') is None:continue
        criteria=[profit>0,cfo>0,cfo>=profit,current['grossMargin']>previous['grossMargin'],current['netMargin']>previous['netMargin'],current['roeDiluted']>previous['roeDiluted'],current['revGrowth1y']>0,current['netProfitYoy']>0,current['debtRatio']<=previous['debtRatio']]
        out.append({'stockCode':master['code'],'stockName':master['name'],'year':period[:4],
                    'type':{'03-31':'0103','06-30':'0106','09-30':'0109','12-31':'0112'}[period[5:]],'f2220':str(sum(criteria))})
        if len(out)==10:break
    return out


def narratives(product,master,statements,indicators,asof):
    for period in sorted(statements['income'],reverse=True):
        inc=e.flow(statements['income'],period,'cumulative',asof=asof) or {}
        cf=e.flow(statements['cf'],period,'cumulative',asof=asof) or {}
        bs=statements['bs'].get(period,{})
        if not bs or bs['publish_date']>asof:continue
        required=[inc.get('revenue'),inc.get('n_income'),cf.get('n_cashflow_act'),bs.get('total_assets'),bs.get('total_liab')]
        if any(v is None for v in required):continue
        revenue,profit,cfo,assets,liabilities=[e.number(v) for v in required]
        current,publish=e.metrics(period,statements,indicators,'cumulative',asof)
        annual='年度' if period.endswith('12-31') else '截至'+period+'累计'
        citation=f'〔来源：Tushare原始合并报表；证券{master["symbol"]}，报告期{period}；利润表披露{inc["publish_date"]}、现金流量表披露{cf["publish_date"]}、资产负债表披露{bs["publish_date"]}；分别核验revenue/n_income、n_cashflow_act、total_assets/total_liab字段〕'
        money=lambda v:f'{v/100000000:.2f}亿元'
        base=f'{annual}营业收入{money(revenue)}，净利润{money(profit)}，经营活动现金流量净额{money(cfo)}。'
        debt=e.ratio(liabilities,assets,100);cash_profit=e.ratio(cfo,profit)
        balance=f'期末总资产{money(assets)}、总负债{money(liabilities)}'+(f'，资产负债率{debt:.2f}%。' if debt is not None else '。')
        cash=f'经营现金流/净利润为{cash_profit:.2f}倍。' if cash_profit is not None else f'经营现金流量净额为{money(cfo)}。'
        growth=[]
        for key,label in [('revGrowth1y','营业收入'),('netProfitYoy','净利润')]:
            if current.get(key) is not None:growth.append(f'{label}同比{current[key]:+.2f}%')
        row={'stockCode':master['code'],'stockName':master['name']}
        if product==81:
            row['operationRisk']=cash+citation
            row['investmentRiskConclusion']=base+balance+('经营现金流为负，报告期经营活动现金净流出。' if cfo<0 else '经营现金流为正，报告期经营活动现金净流入。')+citation
        elif product==82:
            row.update(fundConclusion=base+('，'.join(growth)+'。' if growth else '')+citation,financialHealth=balance+cash+citation)
        elif product==83 and growth:
            row.update(growthSpace='已披露报告中的增长表现：'+'，'.join(growth)+'。'+citation,
                       devProspectConclusion=base+'最近已披露同期比较：'+'，'.join(growth)+'。'+citation)
        else:continue
        return [row],{'method':VERSION,'period':period,'published':publish,'source':'verified_original_consolidated_statements','fields':['revenue','n_income','n_cashflow_act','total_assets','total_liab']}
    return [],None
