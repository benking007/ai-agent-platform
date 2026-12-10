import { useEffect, useId, useState } from 'react';
import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { DetailSkeleton } from './InstrumentDetailLoadingShell.jsx';
import { investmentApi } from './api.js';
import useQuotePolling from './useQuotePolling.js';
import { finiteNumber, formatChange, formatQuoteValue, preferredWatchlistGroup, watchlistKey } from './utils.js';
import { applyLiveCandle, chartBars, chartScale, chartSegments, defaultResearch, dedupeFinancialRows, detailQuestion, displayDate, formatFact, formatHoldingPeriod, formatMetricStamp, formatQuoteTime, fundTypeLabel, inferEffectiveMarket, metricValue, peersHeading, RESEARCH, researchBoundary, selectResearchMetrics, seriesStyle } from '../../lib/instrumentDetail.js';
import './instrument-detail.css';

const NAMES = {
  turnover_rate: ['换手率', 'Turnover rate'], pe_percentile: ['PE 历史分位', 'Historical PE percentile'], pb_percentile: ['PB 历史分位', 'Historical PB percentile'], volatility_250d: ['250 日年化波动率', '250D annualized volatility'], max_drawdown_250d: ['250 日最大回撤', '250D max drawdown'], southbound_top10_net: ['南向 Top 10 净额', 'Southbound top 10 net flow'], ev_sales: ['企业价值 / 营收', 'EV / sales'], pe: ['市盈率 · TTM', 'PE · TTM'], pb: ['市净率', 'Price / book'], forward_pe: ['前瞻 PE', 'Forward PE'], roe: ['净资产收益率', 'Return on equity'], roic: ['投入资本回报率', 'Return on invested capital'],
  revenue_growth: ['营收同比', 'Revenue growth YoY'], profit_growth: ['利润同比', 'Profit growth YoY'], gross_margin: ['毛利率', 'Gross margin'], net_margin: ['净利率', 'Net margin'], debt_ratio: ['资产负债率', 'Liabilities / assets'], dividend_yield: ['股息率', 'Dividend yield'], fcf_yield: ['自由现金流收益率', 'FCF yield'], market_cap: ['总市值', 'Market cap'], beta: ['贝塔系数', 'Beta'], nim: ['净息差', 'Net interest margin'], npl_ratio: ['不良贷款率', 'NPL ratio'], provision_coverage: ['拨备覆盖率', 'Provision coverage'], cet1: ['核心一级资本充足率', 'CET1'],
  revenue: ['营业收入', 'Revenue'], net_profit: ['净利润', 'Net income'], total_assets: ['总资产', 'Total assets'], total_liabilities: ['总负债', 'Total liabilities'], cash: ['现金', 'Cash'], operating_cashflow: ['经营现金流', 'Operating cash flow'], capex: ['资本开支', 'Capital expenditure'],
  return_1m: ['近一月', '1 month'], return_3m: ['近三月', '3 months'], return_6m: ['近六月', '6 months'], return_1y: ['近一年', '1 year'], return_3y: ['近三年', '3 years'], return_ytd: ['今年以来', 'Year to date'], max_drawdown_1y: ['一年最大回撤', '1Y max drawdown'], sharpe_1y: ['一年夏普比率', '1Y Sharpe ratio'], volatility_1y: ['一年波动率', '1Y volatility'],
  tips: ['10 年 TIPS 实际利率', '10Y TIPS real yield'], dxy: ['美元指数', 'US dollar index'], gold_silver: ['金银比', 'Gold / silver ratio'], cot: ['COMEX 非商业净多头', 'COMEX non-commercial net long'], gld_tons: ['GLD 黄金持仓', 'GLD gold holdings'], gld_change: ['GLD 持仓变化', 'GLD holdings change'],
  fund_company: ['基金公司', 'Fund company'], fund_manager: ['基金经理', 'Fund manager'], benchmark: ['业绩基准 / 跟踪指数', 'Benchmark / tracked index'], invest_strategy: ['投资策略', 'Investment strategy'], target: ['投资目标', 'Investment objective'], scale: ['披露规模', 'Reported size'], custodian_bank: ['托管机构', 'Custodian'], trade_date: ['资料更新日期', 'Disclosure date'], management_fee: ['管理费率', 'Management fee'], list_date: ['上市日期', 'Listing date'],
};

function useCopy() {
  const { language } = useTranslation();
  const en = language === 'en';
  return { language, en, L: (zh, english) => en ? english : zh, label: (key) => NAMES[key]?.[en ? 1 : 0] || key };
}
function Metric({ item }) {
  const { language, L, label } = useCopy();
  const multiple = item.available && item.unit === 'x' && finiteNumber(item.value) !== null;
  const note = item.missing_reason === 'loss_making' ? L('亏损期不适用', 'Not applicable: loss-making') : L('暂未披露 / 未覆盖', 'Not disclosed / unavailable');
  return <div className={`instrument-metric${item.available ? '' : ' unavailable'}`}><span>{item.period && item.key === 'forward_pe' ? `${item.period} PE` : label(item.key)}</span><strong>{metricValue(multiple ? { ...item, unit: '' } : item, language)}{multiple ? <small className="instrument-multiple-unit">{L('倍', ' times')}</small> : null}{item.available && item.unit === 'currency' ? <small> {item.currency}</small> : null}{item.available && ['contracts', 'tonnes'].includes(item.unit) ? <small> {item.unit === 'tonnes' ? L('吨', 't') : L('张', 'contracts')}</small> : null}</strong><small>{item.available ? <>{formatMetricStamp(item, language)}{item.low_coverage ? L(' · 预测覆盖较低', ' · Low forecast coverage') : ''}</> : note}</small></div>;
}
function Section({ title, eyebrow, children, action, className = '' }) {
  return <section className={`instrument-section ${className}`}><header>{eyebrow ? <span className="instrument-eyebrow">{eyebrow}</span> : null}<div><h3>{title}</h3>{action}</div></header>{children}</section>;
}
function Empty({ children }) { return <p className="instrument-empty">{children}</p>; }
function Chart({ history, pending, error, range, setRange, retry, nav, quote, market }) {
  const { language, L } = useCopy();
  const id = useId().replace(/:/g, '');
  const [hover, setHover] = useState(null);
  useEffect(() => setHover(null), [history, quote?.as_of, quote?.price]);
  const merged = applyLiveCandle(history?.points, quote, market);
  const bars = chartBars(merged);
  const candle = !nav && seriesStyle(history, bars) === 'candle';
  const value = (v) => formatQuoteValue(v, nav || history?.basis === 'unit_nav' ? 'nav' : 'price', language);
  const livePrice = quote?.available ? finiteNumber(quote.price) : null;
  const scale = chartScale(bars, livePrice != null && livePrice > 0 ? [livePrice] : []);
  const segments = chartSegments(bars);
  const plotRight = scale?.right ?? 728;
  const width = scale?.width ?? 752;
  const plotBottom = scale?.plotBottom ?? scale?.bottom ?? 214;
  const yMin = scale?.yMin ?? 0;
  const yMax = scale?.yMax ?? 1;
  const plotLeft = Math.max(scale?.left ?? 68, Math.max(value(yMin).length, value(yMax).length) * 9 + 16);
  const yOf = scale?.yOf ?? ((v) => v);
  const slot = candle ? (plotRight - plotLeft) / Math.max(bars.length, 1) : 0;
  const bodyWidth = Math.max(0.8, Math.min(8, slot * 0.62));
  const xOf = (index) => candle ? plotLeft + slot * index + slot / 2 : plotLeft + index / Math.max(1, bars.length - 1) * (plotRight - plotLeft);
  const activeIndex = Math.min(bars.length - 1, Math.max(0, hover ?? bars.length - 1));
  const active = bars[activeIndex];
  const failure = error || (history && !history.available && history.errors?.length ? { message: L('这只标的的日线暂时取不到。可以稍后重试，或切换周期。', 'Daily prices are temporarily unavailable for this listing. Retry shortly, or try another range.') } : null);
  const gapNote = segments.length > 1 ? L(' 中间有缺失，断开处不是下跌。', ' A break in the line is missing data, not a drop.') : '';
  const adjustedZh = history?.basis === 'qfq' ? '前复权' : history?.basis === 'adjusted' ? '复权' : '未复权';
  const adjustedEn = history?.basis === 'qfq' ? 'forward-adjusted' : history?.basis === 'adjusted' ? 'adjusted' : 'unadjusted';
  const caption = (history?.basis === 'unit_nav'
    ? L('日线 · 单位净值，非含分红再投资收益', 'Daily · unit NAV, not dividend-reinvested total return')
    : candle
      ? L(`日K · ${adjustedZh}。交易时段最后一根用实时行情的开高低收更新；分钟K线源已停用。`, `Daily candles, ${adjustedEn}. The session bar uses the live quote OHLC; minute candles are not available.`)
      : `${L('日线', 'Daily')} · ${history?.basis === 'qfq' ? L('前复权收盘价', 'Forward-adjusted close') : history?.basis === 'adjusted' ? L('复权收盘价', 'Adjusted close') : L('未复权价格', 'Unadjusted price')}`) + gapNote;
  function move(event) {
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - bounds.left) / bounds.width * width;
    const index = candle ? Math.floor((x - plotLeft) / slot) : Math.round((x - plotLeft) / (plotRight - plotLeft) * (bars.length - 1));
    setHover(Math.min(bars.length - 1, Math.max(0, index)));
  }
  const lineOf = (segment) => segment.map((bar, index) => `${index ? 'L' : 'M'}${xOf(bar.index).toFixed(2)},${yOf(bar.close).toFixed(2)}`).join(' ');
  return <Section className="instrument-chart-section" title={(history?.basis === 'unit_nav' || nav) ? L('单位净值走势', 'Unit NAV history') : candle ? L('日K线', 'Daily candles') : L('价格走势', 'Price history')} eyebrow={L('历史行情', 'MARKET HISTORY')} action={<div className="instrument-ranges" role="group" aria-label={L('走势周期', 'Chart range')}>{['1m', '3m', '6m', '1y', '3y'].map((key) => <button key={key} type="button" aria-pressed={range === key} onClick={() => setRange(key)}>{({ '1m': L('1月', '1M'), '3m': L('3月', '3M'), '6m': L('6月', '6M'), '1y': L('1年', '1Y'), '3y': L('3年', '3Y') })[key]}</button>)}</div>}>
    <div className="instrument-chart" aria-busy={pending}>
      {pending ? <div className="instrument-chart-skeleton" role="status" aria-label={L('正在加载走势', 'Loading chart')} /> : failure ? <ErrorNotice error={failure} onRetry={retry} /> : history?.available && bars.length > 1 ? <>
        <div className="instrument-chart-readout"><span className="instrument-chart-crosshair">{displayDate(active?.date)}{active?.live ? L(' · 盘中', ' · Live session') : ''}</span>{candle ? <strong>{L('开', 'O')} {value(active?.open)} {L('高', 'H')} {value(active?.high)} {L('低', 'L')} {value(active?.low)} {L('收', 'C')} {value(active?.close)}</strong> : <strong>{value(active?.close)}</strong>}</div>
        <div className="instrument-chart-plot">
          <svg viewBox={`0 0 ${width} ${scale?.height ?? 312}`} preserveAspectRatio="xMidYMid meet" role="img" aria-label={candle ? L(`日K，从 ${bars[0].date} 至 ${bars.at(-1).date}，最新收盘 ${value(bars.at(-1).close)}`, `Daily candles, ${bars[0].date} to ${bars.at(-1).date}, latest close ${value(bars.at(-1).close)}`) : L(`日线，从 ${bars[0].date} 至 ${bars.at(-1).date}，最新值 ${value(bars.at(-1).close)}`, `Daily history, ${bars[0].date} to ${bars.at(-1).date}, latest ${value(bars.at(-1).close)}`)} onPointerLeave={() => setHover(null)} onPointerMove={move}>
            {!candle ? <defs><linearGradient id={`chart-${id}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="currentColor" stopOpacity=".14" /><stop offset="100%" stopColor="currentColor" stopOpacity="0" /></linearGradient></defs> : null}
            {[0, 1, 2, 3].map((i) => { const y = (scale?.top ?? 24) + i * ((plotBottom - (scale?.top ?? 24)) / 3); const v = yMax - i / 3 * (yMax - yMin); return <g key={i}><line className="instrument-gridline" x1={plotLeft} y1={y} x2={width - 12} y2={y} /><text x={plotLeft - 8} y={y + 4} textAnchor="end">{value(v)}</text></g>; })}
            {candle ? bars.map((bar, index) => { const up = bar.close >= bar.open; const color = up ? 'var(--candle-up)' : 'var(--candle-down)'; const bodyTop = yOf(Math.max(bar.open, bar.close)); const bodyH = Math.max(1.2, Math.abs(yOf(bar.close) - yOf(bar.open))); return <g key={`${bar.date}-${index}`}><line x1={xOf(index)} x2={xOf(index)} y1={yOf(bar.high)} y2={yOf(bar.low)} stroke={color} strokeWidth="1.2" /><rect x={xOf(index) - bodyWidth / 2} y={bodyTop} width={bodyWidth} height={bodyH} fill={color} /></g>; }) : segments.map((segment) => {
              const line = lineOf(segment);
              const first = segment[0];
              const last = segment[segment.length - 1];
              return <g key={`${first.date}-${last.date}`}><path d={`${line} L${xOf(last.index)},${plotBottom} L${xOf(first.index)},${plotBottom} Z`} fill={`url(#chart-${id})`} /><path d={line} fill="none" stroke="currentColor" strokeWidth="2.5" vectorEffect="non-scaling-stroke" /></g>;
            })}
            {[0, Math.floor((bars.length - 1) / 2), bars.length - 1].map((i) => <text key={i} x={xOf(i)} y="236" textAnchor={i === 0 ? 'start' : i === bars.length - 1 ? 'end' : 'middle'}>{bars[i].date}</text>)}
            {hover != null ? <line x1={xOf(activeIndex)} x2={xOf(activeIndex)} y1={scale?.top ?? 24} y2={plotBottom} stroke="currentColor" strokeDasharray="3 4" opacity=".45" /> : null}
          </svg>
        </div>
        <details className="instrument-chart-data"><summary>{candle ? L('查看日K数据', 'View daily candles') : L('查看日线数据', 'View daily values')}</summary><div><table><thead><tr><th>{L('日期', 'Date')}</th>{candle ? <><th>{L('开', 'Open')}</th><th>{L('高', 'High')}</th><th>{L('低', 'Low')}</th><th>{L('收', 'Close')}</th></> : <th>{L('价格 / 净值', 'Price / NAV')}</th>}</tr></thead><tbody>{bars.slice().reverse().map((bar) => <tr key={bar.date}><td>{bar.date}{bar.live ? L(' · 盘中', ' · Live') : ''}</td>{candle ? <><td>{value(bar.open)}</td><td>{value(bar.high)}</td><td>{value(bar.low)}</td><td>{value(bar.close)}</td></> : <td>{value(bar.close)}</td>}</tr>)}</tbody></table></div></details>
      </> : <Empty>{L('该周期暂无日线数据，可切换其他周期查看。', 'No daily history is available for this range. Try another range.')}</Empty>}
    </div>
    <p className="instrument-source">{caption}</p>
  </Section>;
}
function Financials({ detail }) {
  const { L, language, label } = useCopy();
  return <Section title={L('经营与财务', 'Business & financials')} eyebrow={L('披露事实', 'REPORTED FACTS')}>
    {detail.instrument?.business_summary ? <p className="instrument-description">{detail.instrument.business_summary}</p> : null}
    {detail.financials?.length ? <div className="instrument-table-scroll"><table className="instrument-financial-table"><thead><tr><th>{L('指标', 'Metric')}</th><th>{L('报告期与数值', 'Reported periods & values')}</th></tr></thead><tbody>{dedupeFinancialRows(detail.financials).map((r) => <tr key={r.key}><th>{label(r.key)}</th><td><div className="instrument-periods">{r.values.map((v) => <div key={displayDate(v.period)}><small>{displayDate(v.period)}</small><strong>{metricValue({ value: v.value, unit: 'currency' }, language)} <small>{v.currency || L('币种未披露', 'Currency unspecified')}</small></strong></div>)}</div></td></tr>)}</tbody></table><p className="instrument-source">{L('报告期数据，不默认年化；币种按财务披露。', 'Reported-period values, not automatically annualized; currencies follow disclosures.')}</p></div> : <Empty>{L('暂无可用的财务报表披露。', 'Financial statement disclosures are unavailable.')}</Empty>}
    {detail.segments?.length ? <div className="instrument-segments"><h4>{L('主营业务构成', 'Business segments')}</h4>{detail.segments.map((s, i) => <div key={i}><span>{s.name}<small>{displayDate(s.period)}</small></span><strong>{metricValue({ value: s.value, unit: 'currency' }, language)} {s.currency}</strong></div>)}</div> : null}
  </Section>;
}
function StockResearch({ detail, view, setView }) {
  const { L, en } = useCopy();
  return <>
    <Section title={L('从合适的研究视角出发', 'Choose a research perspective')} eyebrow={L('研究框架', 'RESEARCH FRAMEWORK')} action={<label className="instrument-select"><span className="sr-only">{L('研究视角', 'Research perspective')}</span><select value={view} onChange={(e) => setView(e.target.value)}>{Object.entries(RESEARCH).map(([key, r]) => <option key={key} value={key}>{r.label[en ? 1 : 0]}</option>)}</select></label>}>
      <p className="instrument-description">{L('切换视角以查看关键指标与验证问题，行业事实和财务数据保持原有口径。', 'Switch perspectives to focus on relevant metrics and questions. Industry facts and financial definitions remain unchanged.')}</p>
      <div className="instrument-metric-grid">{selectResearchMetrics(detail.metrics, view).map((m) => <Metric key={`${m.key}:${m.period || ''}`} item={m} />)}</div>
      <div className="instrument-boundary"><span aria-hidden="true">◇</span><p>{researchBoundary(view, detail.metrics, en ? 'en' : 'zh')}</p></div>
    </Section>
    <Financials detail={detail} />
    {detail.peers?.length ? <Section title={peersHeading(en ? 'en' : 'zh').title} eyebrow={peersHeading(en ? 'en' : 'zh').eyebrow}><div className="instrument-table-scroll"><table className="instrument-financial-table"><thead><tr><th>{L('公司', 'Company')}</th><th>PE · TTM</th><th>PB</th><th>ROE</th></tr></thead><tbody>{detail.peers.map((p) => <tr key={p.symbol}><th>{p.name || p.symbol}<small className="instrument-data-label">{p.symbol}</small></th>{[['pe', 'x'], ['pb', 'x'], ['roe', '%']].map(([key, unit]) => <td key={key}>{metricValue({ value: p[key], unit }, en ? 'en' : 'zh')}</td>)}</tr>)}</tbody></table></div><p className="instrument-source">{detail.peers_industry ? L(`「${detail.peers_industry}」${detail.peers_level === 'L2' ? '二级' : '一级'}行业里估值偏高或偏低的样本，不是同主营的龙头名单。估值基准日`, `Valuation extremes in the ${detail.peers_level === 'L2' ? 'level-2' : 'level-1'} industry (${detail.peers_industry}), not a same-business peer set. Valuation date`) : L('行业里估值偏高或偏低的样本，不是同主营的龙头名单。估值基准日', 'Valuation extremes in the broad industry, not a same-business peer set. Valuation date')} {displayDate(detail.peers_as_of)}</p></Section> : null}
    <Section title={L('估值与经营指标', 'Valuation & operating metrics')} eyebrow={L('核对口径', 'METRIC DEFINITIONS')}>
      <div className="instrument-metric-grid secondary">{(detail.metrics || []).filter((m) => m.available).map((m, i) => <div key={i}><Metric item={m} />{m.sample_count != null || m.coverage != null || m.key === 'southbound_top10_net' ? <small className="instrument-source">{[m.sample_count != null ? L(`${m.sample_count} 个观测`, `${m.sample_count} observations`) : '', m.key === 'southbound_top10_net' ? L('上榜记录，非完整持股', 'Top 10 observations, not total ownership') : '', m.coverage != null ? L(`EPS 预测 ${m.coverage} 家`, `${m.coverage} EPS estimates`) : ''].filter(Boolean).join(' · ')}</small> : null}</div>)}</div>
      {!(detail.metrics || []).some((m) => m.available) ? <Empty>{L('暂无估值或经营指标。', 'Valuation and operating metrics are unavailable.')}</Empty> : null}
    </Section>
    <Section title={L('公告与重要事件', 'Announcements & events')} eyebrow={L('信息跟踪', 'DISCLOSURES')}>
      {detail.events?.length ? <ul className="instrument-events">{detail.events.map((event, i) => <li key={i}><time>{displayDate(event.date)}</time>{event.url ? <a href={event.url} target="_blank" rel="noreferrer">{event.title} ↗</a> : <span>{event.title}</span>}</li>)}</ul> : <Empty>{L('暂无该标的的可用公告与事件；未提供的财报日期不作推测。', 'No instrument-specific announcements or events are available. Earnings dates are not inferred.')}</Empty>}
    </Section>
  </>;
}
function FundResearch({ detail }) {
  const { L, label, language } = useCopy();
  return <>
    <Section title={L('收益与风险', 'Returns & risk')} eyebrow={L('基金研究', 'FUND RESEARCH')}><div className="instrument-metric-grid">{(detail.metrics || []).map((m) => <Metric key={m.key} item={m} />)}</div>{!detail.metrics?.length ? <Empty>{L('暂无基金收益与风险数据。', 'Fund return and risk data is unavailable.')}</Empty> : null}<p className="instrument-source">{L('区间收益采用源端披露口径；历史业绩不预示未来收益。', 'Period returns follow source disclosures. Past performance does not predict future results.')}</p></Section>
    <Section title={L('最近披露持仓', 'Latest disclosed holdings')} eyebrow={L('组合透视', 'PORTFOLIO')}>
      {detail.holdings?.length ? <div className="instrument-holdings">{detail.holdings.map((h, i) => <div key={i}><span className="instrument-rank">{String(i + 1).padStart(2, '0')}</span><div><strong>{h.name || h.symbol || '—'}</strong><small>{h.symbol} · {formatHoldingPeriod(h.period)}</small></div><strong>{h.weight == null ? '—' : `${h.weight.toFixed(2)}%`}</strong></div>)}</div> : <Empty>{L('暂无披露持仓，可能与基金类型或报告期有关。', 'No disclosed holdings are available for this fund or reporting period.')}</Empty>}
      <p className="instrument-source">{L('持仓属于披露报告期，并非实时组合。', 'Holdings reflect the disclosed reporting period, not a live portfolio.')}</p>
    </Section>
    <Section title={L('产品、经理与投资规则', 'Product, manager & investment rules')} eyebrow={L('产品档案', 'FUND PROFILE')}>
      <dl className="instrument-facts">{Object.entries(detail.facts || {}).filter(([, v]) => v != null && v !== '').map(([key, value]) => <div key={key}><dt>{label(key)}</dt><dd>{formatFact(key, value, language)}</dd></div>)}</dl>
      <p className="instrument-source">{L('申赎费率、限额与开放状态以基金销售机构最新公告为准；未披露字段不推断。', 'Use current distributor disclosures for fees, limits and trading status. Missing fields are not inferred.')}</p>
    </Section>
  </>;
}
function GoldResearch({ detail }) {
  const { L, language } = useCopy();
  const [fx, setFx] = useState('');
  const [dollars, setDollars] = useState('');
  const rate = finiteNumber(fx), price = finiteNumber(dollars);
  const converted = rate > 0 && price > 0 ? price * rate / 31.1034768 : null;
  return <>
    <Section title={L('利率、美元与资金持仓', 'Rates, dollar & positioning')} eyebrow={L('黄金驱动', 'GOLD DRIVERS')}><div className="instrument-metric-grid">{(detail.metrics || []).map((m) => <Metric key={m.key} item={m} />)}</div><p className="instrument-source">{L('宏观与持仓各有披露日期，不等同于实时金价；不直接生成看涨 / 看跌结论。', 'Macro and position series have their own reporting dates; they are not live prices or trading signals.')}</p></Section>
    <Section title={L('单位与汇率换算', 'Unit & currency conversion')} eyebrow={L('报价口径', 'QUOTE CONVENTIONS')}>
      <p className="instrument-description">{L('1 金衡盎司 = 31.1034768 克。国际现货、期货与上金所产品各自报价，不能直接混用。', '1 troy ounce = 31.1034768 grams. International spot, futures and SGE products have distinct quotes.')}</p>
      <div className="instrument-converter"><label>{L('参考金价 · USD / oz', 'Reference gold price · USD / oz')}<input type="number" min="0" step="any" inputMode="decimal" value={dollars} placeholder={L('输入参考价格', 'Enter reference price')} onChange={(e) => setDollars(e.target.value)} /></label><label>{L('参考汇率 · USD/CNY', 'Reference exchange rate · USD/CNY')}<input type="number" min="0" step="any" inputMode="decimal" value={fx} placeholder={L('输入参考汇率', 'Enter reference FX rate')} onChange={(e) => setFx(e.target.value)} /></label><output><small>{L('折合人民币 / 克', 'Equivalent CNY / gram')}</small><strong>{formatQuoteValue(converted, 'price', language)}</strong></output></div>
      <p className="instrument-source">{L('按手动输入的参考值计算，不含升贴水、点差、税费或手续费。', 'Calculated from manually entered references, excluding premiums, spreads, taxes and fees.')}</p>
    </Section>
  </>;
}

function watchlistGroupLabel(group, L) {
  return group.is_default && group.name === '默认' ? L('默认分组', 'Default group') : group.name;
}

export function WatchlistGroupDialog({ name, groups, ready, group, onGroup, adding, error, onRetry, onClose, onConfirm, L }) {
  const list = groups || [];
  return <FeatureDialog title={L('选择分组', 'Choose a group')} onClose={onClose} busy={adding} className="instrument-group-dialog" actions={<><button type="button" className="btn-secondary" onClick={onClose} disabled={adding}>{L('取消', 'Cancel')}</button><button type="button" className="btn-primary" onClick={onConfirm} disabled={adding || !ready || !group || !list.length}>{adding ? L('正在添加…', 'Adding…') : L('确认加入', 'Confirm')}</button></>}>
    <p className="instrument-group-lead">{L(`把「${name}」加入哪个自选分组？`, `Add “${name}” to which watchlist group?`)}</p>
    {error ? <ErrorNotice error={error} onRetry={onRetry} /> : null}
    {!ready && !error ? <p className="instrument-empty" role="status">{L('正在加载分组…', 'Loading groups…')}</p> : null}
    {ready && !list.length ? <p className="instrument-empty">{L('暂无可用分组。', 'No watchlist groups are available.')}</p> : null}
    {ready && list.length ? <div className="instrument-group-list" role="radiogroup" aria-label={L('自选分组', 'Watchlist group')}>{list.map((item) => <label key={item.id}><input type="radio" name="instrument-watchlist-group" value={String(item.id)} checked={String(group) === String(item.id)} onChange={() => onGroup(item.id)} disabled={adding} /><span>{watchlistGroupLabel(item, L)}</span></label>)}</div> : null}
  </FeatureDialog>;
}

export default function InstrumentDetailDialog({ target, onClose, canAsk, onAsk, onAdded, initialGroup, preview }) {
  const { L, en, language } = useCopy();
  const [detail, setDetail] = useState(null), [error, setError] = useState(null), [revision, setRevision] = useState(0);
  const [quote, setQuote] = useState(null), [quoteError, setQuoteError] = useState(false);
  const [history, setHistory] = useState(null), [historyError, setHistoryError] = useState(null), [historyPending, setHistoryPending] = useState(true), [historyAttempt, setHistoryAttempt] = useState(0);
  const [range, setRange] = useState('1y'), [view, setView] = useState('quality'), [viewChosen, setViewChosen] = useState(false);
  const [membershipError, setMembershipError] = useState(null);
  const [groups, setGroups] = useState([]), [groupsReady, setGroupsReady] = useState(false), [group, setGroup] = useState(initialGroup || ''), [picker, setPicker] = useState(false), [items, setItems] = useState(null), [groupError, setGroupError] = useState(null), [groupAttempt, setGroupAttempt] = useState(0), [adding, setAdding] = useState(false);
  const key = `${target.type}:${target.market}:${target.exchange}:${target.symbol}`;
  useEffect(() => {
    const controller = new AbortController();
    setError(null);
    investmentApi.instrument('detail', target, controller.signal).then((value) => { if (!controller.signal.aborted) setDetail(value); }).catch((err) => { if (!controller.signal.aborted) setError(err); });
    return () => controller.abort();
  }, [key, revision]);
  useEffect(() => { if (detail && !viewChosen) setView(defaultResearch(detail.instrument)); }, [detail, viewChosen]);
  useQuotePolling(true, key, async (signal) => {
    try {
      const value = await investmentApi.instrument('quote', target, signal);
      if (!signal.aborted) { if (value.quote?.available) setQuote(value.quote); setQuoteError(!value.quote?.available || Boolean(value.errors?.length)); }
    } catch { if (!signal.aborted) setQuoteError(true); }
  });
  useEffect(() => {
    const controller = new AbortController(); setHistoryPending(true); setHistoryError(null); setHistory(null);
    investmentApi.instrument('history', target, controller.signal, range).then((value) => { if (!controller.signal.aborted) { setHistory(value); setHistoryPending(false); } }).catch((err) => { if (!controller.signal.aborted) { setHistoryError(err); setHistoryPending(false); } });
    return () => controller.abort();
  }, [key, range, historyAttempt]);
  useEffect(() => {
    const controller = new AbortController();
    investmentApi.groups(controller.signal).then((value) => { if (!controller.signal.aborted) { const list = value.groups || []; setGroups(list); setGroupsReady(true); setGroup((prev) => preferredWatchlistGroup(list, prev)); setGroupError(null); } }).catch((err) => { if (!controller.signal.aborted) setGroupError(err); });
    return () => controller.abort();
  }, [groupAttempt]);
  useEffect(() => {
    const controller = new AbortController(); setItems(null);
    investmentApi.instrument('membership', target, controller.signal).then((value) => { if (!controller.signal.aborted) { setItems(value.item ? [{ ...target, ...value.item }] : []); setMembershipError(null); } }).catch((err) => { if (!controller.signal.aborted) setMembershipError(err); });
    return () => controller.abort();
  }, [key, groupAttempt]);
  const instrument = detail?.instrument || {};
  const effectiveMarket = inferEffectiveMarket(instrument, target);
  const category = instrument.category || (target.type === 'metal' ? 'gold' : ['fund', 'etf'].includes(target.type) ? 'fund' : 'stock');
  const name = instrument.name || quote?.name || target.name || target.symbol;
  const navFields = category === 'fund' && (instrument.listing_type === 'off_exchange' || (target.type === 'fund' && (!target.exchange || target.exchange === 'OF')));
  const quoteFields = navFields
    ? [[L('累计净值', 'Accumulated NAV'), formatQuoteValue(quote?.acc_nav, 'nav', language)], [L('前日净值', 'Previous NAV'), formatQuoteValue(quote?.prev_close, 'nav', language)], [L('基金类型', 'Fund type'), fundTypeLabel(instrument.fund_type, language)], [L('净值日期', 'NAV date'), displayDate(quote?.as_of)]]
    : [[L('今开', 'Open'), quote?.open], [L('最高', 'High'), quote?.high], [L('最低', 'Low'), quote?.low], [L('前收', 'Previous close'), quote?.prev_close]].map(([label, value]) => [label, formatQuoteValue(value, 'price', language)]);
  const added = items?.some((item) => watchlistKey(item) === watchlistKey(target));
  async function add() {
    if (adding || added || items == null || !group) return;
    setAdding(true); setGroupError(null);
    try { const value = await investmentApi.add({ ...target, market: target.market || undefined, exchange: target.exchange || undefined, name, type: target.type === 'etf' ? 'fund' : target.type, group_id: Number(group) }); setItems((prev) => [...(prev || []), { ...target, id: value.id }]); setPicker(false); onAdded?.(); }
    catch (err) { setGroupError(err); }
    finally { setAdding(false); }
  }
  const actions = <div className="instrument-action-content"><button type="button" className="btn-secondary" disabled={adding || added || items == null || instrument.exchange === 'SGE'} onClick={() => setPicker(true)}>{adding ? L('正在添加…', 'Adding…') : instrument.exchange === 'SGE' ? L('暂不支持自选', 'Watchlist unavailable') : added ? L('✓ 已在自选', '✓ In watchlist') : L('＋ 加入自选', '＋ Watchlist')}</button>{canAsk ? <button type="button" className="btn-primary" onClick={() => onAsk(detailQuestion({ ...target, name }, category === 'stock' ? view : null, language))}>{L('问 Bot', 'Ask Bot')} <span aria-hidden="true">↗</span></button> : null}</div>;
  const questions = category === 'stock' ? RESEARCH[view].questions : category === 'fund' ? [['收益来源与业绩基准是否匹配？', 'Do return drivers match the benchmark?'], ['回撤和波动是否适合持有期限？', 'Do drawdown and volatility fit your time horizon?'], ['持仓集中度、经理与费用是否变化？', 'Have concentration, management or fees changed?']] : [['实际利率与美元如何影响持有成本？', 'How do real yields and the dollar affect holding costs?'], ['ETF 资金和期货持仓是否拥挤？', 'Are ETF flows and futures positions crowded?'], ['所选产品的币种、单位与交易成本是什么？', 'What are this product’s currency, units and trading costs?']];
  const color = finiteNumber(quote?.change_pct) > 0 ? 'up' : finiteNumber(quote?.change_pct) < 0 ? 'down' : '';
  const quotePending = quote == null && !quoteError;
  return <>
    <FeatureDialog title={L('单品详情', 'Instrument details')} onClose={onClose} wide className="instrument-detail-dialog" actions={actions}>
    {preview ? <p className="instrument-preview-note">{L('开发预览 · 合成数据，不代表实际行情', 'Development preview · synthetic data, not live quotes')}</p> : null}
    <div className="instrument-topline"><div><p className="instrument-eyebrow">{category === 'gold' ? L('黄金研究', 'GOLD RESEARCH') : category === 'fund' ? L('基金研究', 'FUND RESEARCH') : L('股票研究', 'EQUITY RESEARCH')}</p><h2>{name}</h2><p className="instrument-identity">{target.symbol} <span>·</span> {instrument.market || target.market || target.type.toUpperCase()} {instrument.exchange ? `· ${instrument.exchange}` : ''} <span>·</span> {quotePending ? '' : (instrument.currency || quote?.currency || '—')} {instrument.industry ? <span className="instrument-tag">{instrument.industry}</span> : null}</p></div><div className={`instrument-price ${color}`}>{quotePending ? <span className="instrument-price-skeleton" role="status" aria-label={L('正在加载行情', 'Loading quote')} /> : <><strong>{quote?.available ? formatQuoteValue(quote.price, navFields || quote.unit === 'nav' ? 'nav' : 'price', language) : '—'}</strong><span>{formatChange(quote?.change_pct)}</span><small>{quote?.unit === 'nav' ? L('单位净值', 'Unit NAV') : quote?.unit || instrument.currency || quote?.currency} · {L('数据时间', 'Data time')} {formatQuoteTime(quote?.as_of, { market: effectiveMarket, language })}</small></>}</div></div>
    {quotePending ? <div className="instrument-quote-skeleton" role="status" aria-label={L('正在加载行情', 'Loading quote')}><span /><span /><span /><span /></div> : <div className="instrument-quote-grid">{quoteFields.map(([label, value], index) => <div key={label}><small>{label}</small><strong className={navFields && index >= 2 ? 'instrument-quote-text' : undefined}>{value}</strong></div>)}</div>}
    {(instrument.market || target.market) === 'HK' || target.type === 'hk' ? <p className="instrument-market-note">{L('港股行情延迟 15 分钟。', 'Hong Kong quotes are delayed by 15 minutes.')}</p> : null}
    {quoteError ? <p className="instrument-market-note" role="status">{L('行情暂未更新，保留上次成功数据；15 秒后自动重试。', 'Quote update unavailable. Last successful values are retained; retrying in 15 seconds.')}</p> : null}
    {(!picker && groupError) || membershipError ? <ErrorNotice error={(!picker && groupError) || membershipError} onRetry={() => setGroupAttempt((v) => v + 1)} /> : null}
    <div className="instrument-layout"><main className="instrument-main"><Chart nav={navFields} history={history} pending={historyPending} error={historyError} range={range} setRange={setRange} retry={() => setHistoryAttempt((v) => v + 1)} quote={quote} market={effectiveMarket} />
      {error ? <ErrorNotice error={error} onRetry={() => setRevision((v) => v + 1)} /> : null}
      {!detail && !error ? <DetailSkeleton /> : detail ? <>
        {detail.errors?.length || detail.stale ? <div className="instrument-partial" role="status"><span>{detail.stale ? L('部分资料来自较早缓存，请核对下方披露日期。', 'Some information is from an older cache. Check the reporting dates below.') : L('部分研究资料暂不可用，其余内容仍可查看。', 'Some research data is unavailable. Other sections remain accessible.')}</span><button type="button" className="instrument-link" onClick={() => setRevision((v) => v + 1)}>{L('重试资料', 'Retry research')}</button></div> : null}
        {category === 'stock' ? <StockResearch detail={detail} view={view} setView={(v) => { setView(v); setViewChosen(true); }} /> : category === 'fund' ? <FundResearch detail={detail} /> : <GoldResearch detail={detail} />}
      </> : null}
    </main><aside className="instrument-research-aside"><section><span className="instrument-eyebrow">{L('研究备忘', 'RESEARCH NOTES')}</span><h3>{L('先验证，再形成判断', 'Verify before drawing conclusions')}</h3><ol>{questions.map((q, i) => <li key={i}><span>{String(i + 1).padStart(2, '0')}</span><p>{q[en ? 1 : 0]}</p></li>)}</ol>{canAsk ? <button type="button" className="instrument-link" onClick={() => onAsk(detailQuestion({ ...target, name }, category === 'stock' ? view : null, language))}>{L('让 Bot 按此框架研究', 'Research with Bot')} ↗</button> : null}</section><section><h4>{L('数据与研究边界', 'Data & research limits')}</h4><p>{L('行情、预测和财务披露具有不同时间口径。空缺不是零值，预测不是已实现业绩。', 'Quotes, forecasts and financial disclosures use different dates. Missing is not zero; forecasts are not reported results.')}</p><p>{L('页面用于信息整理，不构成投资建议。', 'This page organizes information and does not provide investment advice.')}</p></section></aside></div>
    </FeatureDialog>
    {picker ? <WatchlistGroupDialog name={name} groups={groups} ready={groupsReady} group={group} onGroup={setGroup} adding={adding} error={groupError} onRetry={() => setGroupAttempt((v) => v + 1)} onClose={() => setPicker(false)} onConfirm={add} L={L} /> : null}
  </>;
}
