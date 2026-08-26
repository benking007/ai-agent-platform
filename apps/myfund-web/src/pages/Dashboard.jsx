import { useCallback, useEffect, useState } from 'react';
import Topbar from '../components/Topbar.jsx';
import Sidebar from '../components/Sidebar.jsx';
import QuoteRow from '../components/QuoteRow.jsx';
import AddSymbolModal from '../components/AddSymbolModal.jsx';
import { marketApi, watchlistApi } from '../api/client.js';

// 默认自选（后端不可用时的占位数据，加载失败时回退并标注「示例数据」）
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
    }))
    .filter((x) => x.code);
}

// 后端 watchlist 条目 → 列表行（symbol 即 code；id 供删除用）
function toRow(it) {
  return {
    id: it.id,
    name: it.name || it.symbol,
    code: it.symbol,
    price: null,
    changePct: 0,
  };
}

export default function Dashboard() {
  const [tab, setTab] = useState('stocks');
  const [modalOpen, setModalOpen] = useState(false);
  const [rows, setRows] = useState(DEFAULT_WATCHLIST.stocks);
  const [isSample, setIsSample] = useState(true);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');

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
      .catch(() => {
        // 行情接口失败不阻塞：仅展示自选代码，价格显示 —
      });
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
        enrichQuotes(items);
      } catch (err) {
        // 自选接口失败：回退到示例数据并标注
        setRows(DEFAULT_WATCHLIST[type] || []);
        setIsSample(true);
        setLoadError(`自选列表加载失败：${err.message || '网络错误'}。当前显示示例数据。`);
      } finally {
        setLoading(false);
      }
    },
    [enrichQuotes]
  );

  useEffect(() => {
    loadList(tab);
  }, [tab, loadList]);

  const handleAdd = async ({ symbol, name }) => {
    // 提交到后端（字段与后端 WatchlistIn 一致：type/symbol/name）
    await watchlistApi.add({ type: tab, symbol, name: name || '' });
    await loadList(tab);
  };

  const handleDelete = async (id) => {
    setActionError('');
    try {
      await watchlistApi.remove(id);
      setRows((prev) => prev.filter((r) => r.id !== id));
    } catch (err) {
      setActionError(`删除失败：${err.message || '网络错误'}`);
    }
  };

  return (
    <div className="app-shell">
      <Topbar />
      <div className="app-body">
        <Sidebar />
        <main className="app-main">
          <div className="dashboard-header">
            <div>
              <h1 className="page-title">自选看板</h1>
              <p className="page-sub">盯住你的自选股与自选基金</p>
            </div>
            <button className="btn-primary" onClick={() => setModalOpen(true)}>
              + 添加
            </button>
          </div>

          <div className="tabs">
            <button
              className={`tab${tab === 'stocks' ? ' active' : ''}`}
              onClick={() => setTab('stocks')}
            >
              自选股
            </button>
            <button
              className={`tab${tab === 'funds' ? ' active' : ''}`}
              onClick={() => setTab('funds')}
            >
              自选基金
            </button>
          </div>

          {actionError && (
            <div className="sample-note" style={{ margin: '0 0 8px' }}>
              {actionError}
            </div>
          )}

          <div className="list-card">
            {isSample && (
              <div className="sample-note" style={{ padding: '10px 20px', borderBottom: '1px solid var(--border)' }}>
                {loadError || '行情接口暂不可用，以下为示例数据'}
              </div>
            )}
            {!isSample && loadError && (
              <div className="sample-note" style={{ padding: '10px 20px', borderBottom: '1px solid var(--border)' }}>
                {loadError}
              </div>
            )}
            {loading && rows.length === 0 && (
              <div className="empty-state">加载自选列表中…</div>
            )}
            {rows.map((item) => (
              <QuoteRow
                key={item.id != null ? item.id : `${tab}-${item.code}`}
                item={item}
                onDelete={item.id != null ? () => handleDelete(item.id) : undefined}
              />
            ))}
            {!loading && rows.length === 0 && (
              <div className="empty-state">
                <div className="empty-title">列表为空</div>
                <div>点击右上角「+ 添加」加入第一只标的。</div>
              </div>
            )}
          </div>
        </main>
      </div>

      <AddSymbolModal
        open={modalOpen}
        typeLabel={tab === 'stocks' ? '股票' : '基金'}
        onClose={() => setModalOpen(false)}
        onAdd={handleAdd}
      />
    </div>
  );
}
