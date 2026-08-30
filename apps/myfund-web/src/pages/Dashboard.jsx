import { useCallback, useEffect, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import QuoteRow from '../components/QuoteRow.jsx';
import AddSymbolModal from '../components/AddSymbolModal.jsx';
import SparkChart from '../components/SparkChart.jsx';
import { marketApi, watchlistApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const DEFAULT_WATCHLIST = {
  stocks: [
    { name: '贵州茅台', code: '600519', price: 1485.0, changePct: 1.24 },
    { name: '宁德时代', code: '300750', price: 251.3, changePct: -0.86 },
    { name: '腾讯控股', code: '00700', price: 382.4, changePct: 0.65 },
    { name: 'Apple', code: 'AAPL', price: 229.9, changePct: -1.12 },
  ],
  funds: [
    { name: '沪深300ETF', code: '510300', price: 4.021, changePct: 0.42 },
    { name: '中证500ETF', code: '510500', price: 6.315, changePct: -0.23 },
    { name: '纳指ETF', code: '513100', price: 1.687, changePct: 0.91 },
  ],
};

function normalizeQuoteItems(raw) {
  if (!raw) return [];
  const arr = Array.isArray(raw) ? raw : raw.items || raw.data || raw.quotes || [];
  if (!Array.isArray(arr)) return [];
  return arr
    .map((q) => ({
      name: q.name || q.symbol || q.code || '—',
      code: q.code || q.symbol || '',
      price: q.price ?? q.close ?? q.last,
      changePct: q.changePct ?? q.change_percent ?? q.pct ?? q.change_pct ?? 0,
      change: q.change ?? q.chg ?? null,
    }))
    .filter((x) => x.code);
}

function toRow(it) {
  return {
    id: it.id,
    name: it.name || it.symbol,
    code: it.symbol,
    price: null,
    changePct: 0,
  };
}

function WatchBoard({ item }) {
  const { t } = useTranslation();
  const pct = Number(item.changePct ?? 0);
  const isUp = pct >= 0;
  const price = item.price != null ? Number(item.price).toFixed(2) : '—';

  return (
    <section className="watch-board">
      <div className="quote-head">
        <div>
          <div className="quote-head-name">{item.name}</div>
          <div className="quote-head-code">{item.code}</div>
        </div>
        <div className="quote-head-px">
          <div className={`quote-head-price ${isUp ? 'up' : 'down'}`}>{price}</div>
          <div className={isUp ? 'up' : 'down'}>
            {isUp ? '▲' : '▼'} {isUp ? '+' : ''}
            {pct.toFixed(2)}%
          </div>
        </div>
      </div>

      <div className="metric-grid">
        <div className="metric-card">
          <div className="field-label">{t('dashboard.currentPrice')}</div>
          <div className="metric-value">{price}</div>
        </div>
        <div className="metric-card">
          <div className="field-label">{t('dashboard.changePct')}</div>
          <div className={`metric-value ${isUp ? 'up' : 'down'}`}>
            {isUp ? '▲' : '▼'} {isUp ? '+' : ''}
            {pct.toFixed(2)}%
          </div>
        </div>
        <div className="metric-card">
          <div className="field-label">{t('dashboard.period')}</div>
          <div className="metric-value">{t('dashboard.fiveMinutes')}</div>
        </div>
        <div className="metric-card">
          <div className="field-label">{t('dashboard.movingAverage')}</div>
          <div className="metric-value">MA5</div>
        </div>
      </div>

      <div className="chart-card">
        <div className="chart-card-head">
          <span>{t('dashboard.priceKline')}</span>
          <span className="text-muted">{t('dashboard.chartLegend')}</span>
        </div>
        <SparkChart symbol={item.code} type="candle" height={240} period={5} />
      </div>
    </section>
  );
}

export default function Dashboard() {
  const { t } = useTranslation();
  const [tab, setTab] = useState('stocks');
  const [modalOpen, setModalOpen] = useState(false);
  const [rows, setRows] = useState(DEFAULT_WATCHLIST.stocks);
  const [isSample, setIsSample] = useState(true);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');
  const [selectedCode, setSelectedCode] = useState(null);

  const selected = rows.find((r) => r.code === selectedCode) || rows[0] || null;

  const enrichQuotes = useCallback((items) => {
    if (!items || items.length === 0) return;
    marketApi
      .quoteBatch(items.map((i) => i.code))
      .then((data) => {
        const quotes = normalizeQuoteItems(data);
        if (quotes.length === 0) return;
        const map = new Map(quotes.map((q) => [q.code, q]));
        setRows((prev) => prev.map((r) => ({ ...r, ...(map.get(r.code) || {}) })));
      })
      .catch(() => {});
  }, []);

  const loadList = useCallback(
    async (type) => {
      setLoading(true);
      setLoadError('');
      try {
        const data = await watchlistApi.list(type);
        const items = (data?.items || []).map(toRow);
        setRows(items);
        setIsSample(false);
        setSelectedCode(items[0]?.code || null);
        enrichQuotes(items);
      } catch (err) {
        const fallback = DEFAULT_WATCHLIST[type] || [];
        setRows(fallback);
        setIsSample(true);
        setSelectedCode(fallback[0]?.code || null);
        setLoadError(t('dashboard.loadFailed', { message: err.message || t('common.networkError') }));
      } finally {
        setLoading(false);
      }
    },
    [enrichQuotes, t],
  );

  useEffect(() => {
    loadList(tab);
  }, [tab, loadList]);

  const handleAdd = async ({ symbol, name }) => {
    await watchlistApi.add({ type: tab, symbol, name: name || '' });
    await loadList(tab);
  };

  const handleDelete = async (id) => {
    setActionError('');
    try {
      await watchlistApi.remove(id);
      setRows((prev) => prev.filter((r) => r.id !== id));
    } catch (err) {
      setActionError(t('dashboard.deleteFailed', { message: err.message || t('common.networkError') }));
    }
  };

  return (
    <AppShell>
      <div className="dashboard-header">
        <div>
          <h1 className="page-title">{t('dashboard.title')}</h1>
          <p className="page-sub">{t('dashboard.subtitle')}</p>
        </div>
        <button className="btn-primary" onClick={() => setModalOpen(true)}>
          + {t('dashboard.addSymbol')}
        </button>
      </div>

      <div className="content-tabs">
        <button type="button" className={`content-tab${tab === 'stocks' ? ' active' : ''}`} onClick={() => setTab('stocks')}>
          {t('dashboard.stocks')}
        </button>
        <button type="button" className={`content-tab${tab === 'funds' ? ' active' : ''}`} onClick={() => setTab('funds')}>
          {t('dashboard.funds')}
        </button>
      </div>

      {actionError && <div className="sample-note" style={{ margin: '0 0 8px' }}>{actionError}</div>}

      <div className="watch-layout">
        <div className="list-card">
          {isSample && (
            <div className="sample-note" style={{ padding: '10px 20px', borderBottom: '1px solid var(--border)' }}>
              {loadError || t('dashboard.quoteUnavailable')}
            </div>
          )}
          {loading && rows.length === 0 && <div className="empty-state">{t('dashboard.loadingList')}</div>}
          {rows.map((item) => (
            <QuoteRow
              key={item.id != null ? item.id : `${tab}-${item.code}`}
              item={item}
              active={selected?.code === item.code}
              onSelect={() => setSelectedCode(item.code)}
              onDelete={item.id != null ? () => handleDelete(item.id) : undefined}
            />
          ))}
          {!loading && rows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{t('dashboard.emptyTitle')}</div>
              <div>{t('dashboard.emptyHint')}</div>
            </div>
          )}
        </div>

        {selected && <WatchBoard item={selected} />}
      </div>

      <AddSymbolModal
        open={modalOpen}
        typeLabel={t('dashboard.symbolLabel')}
        onClose={() => setModalOpen(false)}
        onAdd={handleAdd}
      />
    </AppShell>
  );
}
