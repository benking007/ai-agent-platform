import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import AppShell from '../components/AppShell.jsx';
import AddSymbolModal from '../components/AddSymbolModal.jsx';
import ConfirmDialog from '../components/ConfirmDialog.jsx';
import TaskWizard from '../components/TaskWizard.jsx';
import {
  watchlistApi,
  watchlistGroupApi,
  watchlistQuotesApi,
} from '../api/client.js';
import { TASK_TEMPLATES } from '../data/templates.js';
import '../styles/watchlist.css';

const AUTO_CARDS = [
  {
    key: 'premarket',
    title: '盘前自选股解读',
    desc: '开盘前汇总隔夜新闻、公告与盘前变动，聚焦最重要的标的，不做买卖建议。',
    footerRight: '每天 08:30，本地时区',
    icon: 'cal',
    templateId: 'W6',
    freq: 'daily',
    time: '08:30',
  },
  {
    key: 'mover',
    title: '重大异动提醒',
    desc: '每 30 分钟检查自选股是否出现重大价格或成交异动，触发时说明背景与观察点。',
    footerRight: '每 30 分钟',
    icon: 'bell',
    templateId: 'W3',
    freq: '30m',
    time: '08:30',
  },
  {
    key: 'chg',
    title: '自选股涨跌提醒',
    desc: '监控自选股涨跌幅是否超过阈值，触发时说明变动幅度与今日观察点。',
    footerRight: '每 30 分钟',
    icon: 'trend',
    templateId: 'W3',
    freq: '30m',
    time: '08:30',
  },
];

function useEsc(open, onClose) {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);
}

function fmtNum(n, max = 2) {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  const x = Number(n);
  return x.toLocaleString('zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: max });
}

function currencyPrefix(market, exchange) {
  const m = String(market || exchange || '').toLowerCase();
  if (m.includes('us') || m.includes('nasdaq') || m.includes('nyse')) return '$';
  if (m.includes('hk')) return 'HK$';
  return '¥';
}

function formatMarketCap(n) {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  const x = Number(n);
  const sign = x < 0 ? '-' : '';
  const abs = Math.abs(x);
  const trim = (value, digits) => value.toFixed(digits).replace(/\.?0+$/, '');
  if (abs >= 1e12) return `${sign}¥${trim(abs / 1e12, 2)}万亿`;
  if (abs >= 1e8) return `${sign}¥${trim(abs / 1e8, 2)}亿`;
  if (abs >= 1e4) return `${sign}¥${trim(abs / 1e4, 2)}万`;
  return `${sign}¥${trim(abs, 2)}`;
}

function ChevronIcon({ open = false }) {
  return (
    <svg
      className={`wl-chevron-svg${open ? ' is-open' : ''}`}
      width="10"
      height="10"
      viewBox="0 0 10 10"
      aria-hidden="true"
    >
      <path d="M2 3.5 L5 6.5 L8 3.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
}

function MoreDots() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="3.5" cy="8" r="1.25" fill="currentColor" />
      <circle cx="8" cy="8" r="1.25" fill="currentColor" />
      <circle cx="12.5" cy="8" r="1.25" fill="currentColor" />
    </svg>
  );
}

function PortalMenu({ anchorEl, align = 'left', children }) {
  const [pos, setPos] = useState({ top: 0, left: 0 });
  useLayoutEffect(() => {
    if (!anchorEl) return undefined;
    const place = () => {
      const rect = anchorEl.getBoundingClientRect();
      const width = Math.max(180, rect.width);
      let left = align === 'right' ? rect.right - width : rect.left;
      left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
      setPos({ top: rect.bottom + 6, left });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [anchorEl, align]);
  if (!anchorEl) return null;
  return createPortal(
    <div
      className={`wl-menu${align === 'right' ? ' right' : ''}`}
      style={{ position: 'fixed', top: pos.top, left: pos.left, zIndex: 80 }}
      onClick={(e) => e.stopPropagation()}
    >
      {children}
    </div>,
    document.body,
  );
}

function rangePos(low, high, price) {
  const a = Number(low);
  const b = Number(high);
  const p = Number(price);
  if (![a, b, p].every(Number.isFinite) || b <= a) return 50;
  return Math.min(100, Math.max(0, ((p - a) / (b - a)) * 100));
}

function IconCal() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="4" y="5" width="16" height="15" rx="2" stroke="currentColor" strokeWidth="1.6" />
      <path d="M4 10h16M8 3v4M16 3v4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function IconBell() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2H4.5L6 16Z" stroke="currentColor" strokeWidth="1.6" />
      <path d="M10 19a2 2 0 0 0 4 0" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function IconTrend() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 16l5-5 3.5 3.5L20 7" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M14 7h6v6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function RangeCell({ low, high, price, up }) {
  if (low == null && high == null) return <span>—</span>;
  return (
    <div className="wl-range">
      <div className="wl-range-nums">
        {fmtNum(low)} - {fmtNum(high)}
      </div>
      <div className="wl-range-bar">
        <span className={`wl-range-tick ${up ? 'wl-up' : 'wl-down'}`} style={{ left: `${rangePos(low, high, price)}%` }} />
      </div>
    </div>
  );
}

function TextPrompt({ open, title, label, initial = '', confirmText = '确定', onClose, onSubmit }) {
  const [value, setValue] = useState(initial);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setValue(initial);
    setError('');
    setSaving(false);
  }, [open, initial]);

  useEsc(open, onClose);
  if (!open) return null;

  const submit = async (e) => {
    e.preventDefault();
    if (!value.trim()) {
      setError('请输入名称');
      return;
    }
    setSaving(true);
    setError('');
    try {
      await onSubmit(value.trim());
      onClose();
    } catch (err) {
      setError(err.message || '操作失败');
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        {error && <div className="auth-error">{error}</div>}
        <form onSubmit={submit} className="form-stack">
          <div className="field-block">
            <label className="field-label">{label}</label>
            <input className="input" value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
          </div>
          <div className="modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose}>
              取消
            </button>
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving ? '提交中…' : confirmText}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export default function Watchlist() {
  const [groups, setGroups] = useState([]);
  const [activeGroupId, setActiveGroupId] = useState(null);
  const [items, setItems] = useState([]);
  const [quotes, setQuotes] = useState([]);
  const [quotesStale, setQuotesStale] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [addOpen, setAddOpen] = useState(false);
  const [menu, setMenu] = useState(null);
  const [prompt, setPrompt] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [toast, setToast] = useState('');
  const [wizardTpl, setWizardTpl] = useState(null);

  const activeGroup = useMemo(
    () => groups.find((g) => g.id === activeGroupId) || groups[0] || null,
    [groups, activeGroupId],
  );

  const rows = useMemo(() => {
    const qmap = new Map((quotes || []).map((q) => [q.id, q]));
    return (items || []).map((it) => ({ ...it, ...(qmap.get(it.id) || {}) }));
  }, [items, quotes]);

  const showToast = (msg) => {
    setToast(msg);
    window.setTimeout(() => setToast(''), 2400);
  };

  const applyQuotes = (data) => {
    setQuotes(data?.items || []);
    setQuotesStale(!!data?.stale);
  };

  const refreshGroups = useCallback(async () => {
    const data = await watchlistGroupApi.list();
    const next = data?.groups || [];
    setGroups(next);
    return next;
  }, []);

  const loadGroupData = useCallback(async (groupId) => {
    const [listRes, quoteRes] = await Promise.all([
      watchlistApi.listByGroup(groupId),
      watchlistQuotesApi.list(groupId),
    ]);
    setItems(listRes?.items || []);
    if (listRes?.group) {
      setGroups((prev) =>
        prev.map((g) => (g.id === listRes.group.id ? { ...g, ...listRes.group } : g)),
      );
    }
    applyQuotes(quoteRes);
  }, []);

  const bootstrap = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [gRes, listRes, quoteRes] = await Promise.all([
        watchlistGroupApi.list(),
        watchlistApi.listByGroup(),
        watchlistQuotesApi.list(),
      ]);
      const nextGroups = gRes?.groups || [];
      setGroups(nextGroups);
      const group = listRes?.group || nextGroups.find((g) => g.is_default) || nextGroups[0] || null;
      setActiveGroupId(group?.id ?? null);
      setItems(listRes?.items || []);
      applyQuotes(quoteRes);
    } catch (err) {
      setError(err.message || '自选股加载失败');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    bootstrap();
  }, [bootstrap]);

  useEffect(() => {
    if (!activeGroupId || !quotesStale) return undefined;
    const t = window.setInterval(async () => {
      try {
        const data = await watchlistQuotesApi.list(activeGroupId);
        applyQuotes(data);
      } catch {
        // 轮询失败不打断页面
      }
    }, 5000);
    return () => window.clearInterval(t);
  }, [activeGroupId, quotesStale]);

  useEffect(() => {
    if (!menu) return undefined;
    const onDoc = () => setMenu(null);
    const t = window.setTimeout(() => document.addEventListener('click', onDoc), 0);
    return () => {
      window.clearTimeout(t);
      document.removeEventListener('click', onDoc);
    };
  }, [menu]);

  const switchGroup = async (id) => {
    setMenu(null);
    setActiveGroupId(id);
    setLoading(true);
    setError('');
    try {
      await loadGroupData(id);
    } catch (err) {
      setError(err.message || '切换分组失败');
    } finally {
      setLoading(false);
    }
  };

  const handleAdd = async (payload) => {
    await watchlistApi.add({ ...payload, group_id: activeGroupId });
    await Promise.all([refreshGroups(), loadGroupData(activeGroupId)]);
    showToast(`已添加 ${payload.symbol} ${payload.name || ''}`.trim());
  };

  const createGroup = async (name) => {
    const row = await watchlistGroupApi.create(name);
    await refreshGroups();
    await switchGroup(row.id);
    showToast(`已创建分组「${row.name}」`);
  };

  const renameGroup = async (name) => {
    if (!activeGroup) return;
    await watchlistGroupApi.patch(activeGroup.id, { name });
    await refreshGroups();
    showToast('已重命名');
  };

  const setDefault = async () => {
    if (!activeGroup || activeGroup.is_default) return;
    await watchlistGroupApi.patch(activeGroup.id, { is_default: true });
    await refreshGroups();
    showToast('已设为默认分组');
  };

  const deleteGroup = async () => {
    if (!activeGroup) return;
    try {
      await watchlistGroupApi.remove(activeGroup.id);
    } catch (err) {
      if (err.status === 403) {
        throw new Error(err.message || '默认分组不可删除');
      }
      throw err;
    }
    const next = await refreshGroups();
    const fallback = next.find((g) => g.is_default) || next[0];
    if (fallback) await switchGroup(fallback.id);
    else {
      setActiveGroupId(null);
      setItems([]);
      setQuotes([]);
    }
    showToast('分组已删除');
  };

  const removeItem = async (row) => {
    await watchlistApi.remove(row.id);
    await Promise.all([refreshGroups(), loadGroupData(activeGroupId)]);
    showToast(`已移除 ${row.symbol}`);
  };

  const openWizard = (card) => {
    const base = TASK_TEMPLATES.find((t) => t.id === card.templateId) || TASK_TEMPLATES[0];
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai';
    setWizardTpl({
      ...base,
      defaultName: card.title,
      defaultDesc: card.key === 'premarket' ? base.defaultDesc : card.desc,
      freq: card.freq,
      time: card.time,
      planType: 'repeat',
      symbols: rows.map((r) => r.symbol).filter(Boolean),
      timezone: tz,
    });
  };

  const count = activeGroup?.item_count ?? rows.length;

  return (
    <AppShell>
      <div className="wl-page page-wrap">
        <div className="dashboard-header">
          <div>
            <h1 className="page-title">自选股</h1>
            <p className="page-sub">保存希望 myfund 持续关注的标的。</p>
          </div>
          <button className="btn-primary" type="button" onClick={() => setAddOpen(true)}>
            + 添加股票
          </button>
        </div>

        <div className="wl-toolbar">
          <div className="wl-pop">
            <button
              type="button"
              className="wl-select-btn"
              aria-expanded={menu?.id === 'group'}
              onClick={(e) => {
                e.stopPropagation();
                setMenu(menu?.id === 'group' ? null : { id: 'group', el: e.currentTarget, align: 'left' });
              }}
            >
              {activeGroup?.name || '默认'}
              <ChevronIcon open={menu?.id === 'group'} />
            </button>
            {menu?.id === 'group' && (
              <PortalMenu anchorEl={menu.el} align="left">
                {groups.map((g) => (
                  <button key={g.id} type="button" onClick={() => switchGroup(g.id)}>
                    {g.name}
                  </button>
                ))}
                <button
                  type="button"
                  className="wl-menu-add"
                  onClick={() => {
                    setMenu(null);
                    setPrompt({ mode: 'create' });
                  }}
                >
                  + 新增分组
                </button>
              </PortalMenu>
            )}
          </div>

          <div className="wl-group-side">
            {activeGroup?.is_default && <span className="wl-badge">✓ 默认</span>}
            <span className="wl-count">{count} 支股票</span>
            <div className="wl-pop">
              <button
                type="button"
                className="wl-more"
                aria-label="分组菜单"
                onClick={(e) => {
                  e.stopPropagation();
                  setMenu(menu?.id === 'more' ? null : { id: 'more', el: e.currentTarget, align: 'right' });
                }}
              >
                <MoreDots />
              </button>
              {menu?.id === 'more' && (
                <PortalMenu anchorEl={menu.el} align="right">
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      setPrompt({ mode: 'rename', initial: activeGroup?.name || '' });
                    }}
                  >
                    重命名
                  </button>
                  <button
                    type="button"
                    disabled={!!activeGroup?.is_default}
                    onClick={() => {
                      setMenu(null);
                      setDefault();
                    }}
                  >
                    设置为默认
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setMenu(null);
                      setConfirm({
                        title: '删除列表',
                        message: '删除后组内股票将一并移除',
                        onConfirm: deleteGroup,
                      });
                    }}
                  >
                    删除列表
                  </button>
                </PortalMenu>
              )}
            </div>
          </div>
        </div>

        <div className="wl-table-card">
          {error && (
            <div className="wl-error">
              {error}
              <div style={{ marginTop: 12 }}>
                <button type="button" className="btn-secondary" onClick={bootstrap}>
                  重试
                </button>
              </div>
            </div>
          )}

          {!error && loading && items.length === 0 && (
            <table className="wl-table">
              <thead>
                <tr>
                  {['股票代码', '价格', '涨跌', '市值', '日内区间', '52 周区间', '操作'].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[1, 2, 3, 4].map((i) => (
                  <tr key={i}>
                    {Array.from({ length: 7 }).map((_, j) => (
                      <td key={j}>
                        <div className="wl-skel" style={{ width: j === 0 ? 88 : 64 }} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {!error && !loading && rows.length === 0 && (
            <div className="wl-empty">
              <button type="button" className="btn-primary" onClick={() => setAddOpen(true)}>
                + 添加股票
              </button>
            </div>
          )}

          {!error && rows.length > 0 && (
            <table className="wl-table">
              <thead>
                <tr>
                  <th>股票代码</th>
                  <th>价格</th>
                  <th>涨跌</th>
                  <th>市值</th>
                  <th>日内区间</th>
                  <th>52 周区间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const up = Number(row.change_pct ?? row.change ?? 0) >= 0;
                  const cur = currencyPrefix(row.market, row.exchange);
                  const price = row.price == null ? '—' : `${cur}${fmtNum(row.price)}`;
                  const chgAmt = row.change == null ? '' : `${up ? '+' : '-'}${cur}${fmtNum(Math.abs(row.change))}`;
                  const pct = row.change_pct == null ? '' : `${up ? '+' : ''}${Number(row.change_pct).toFixed(2)}%`;
                  return (
                    <tr key={row.id}>
                      <td>
                        <div className="wl-code">{row.symbol}</div>
                        <div className="wl-name">{row.name || '—'}</div>
                      </td>
                      <td className="wl-px">{price}</td>
                      <td>
                        {row.change == null && row.change_pct == null ? (
                          '—'
                        ) : (
                          <span className={`wl-chg ${up ? 'wl-up' : 'wl-down'}`}>
                            {up ? '↑' : '↓'} {chgAmt}
                            {pct ? ` (${pct})` : ''}
                          </span>
                        )}
                      </td>
                      <td>{formatMarketCap(row.market_cap)}</td>
                      <td>
                        <RangeCell low={row.day_low} high={row.day_high} price={row.price} up={up} />
                      </td>
                      <td>
                        <RangeCell low={row.low_52w} high={row.high_52w} price={row.price} up={up} />
                      </td>
                      <td>
                        <div className="wl-pop">
                          <button
                            type="button"
                            className="wl-more"
                            aria-label={`操作 ${row.symbol}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              const id = `row-${row.id}`;
                              setMenu(menu?.id === id ? null : { id, el: e.currentTarget, align: 'right' });
                            }}
                          >
                            <MoreDots />
                          </button>
                          {menu?.id === `row-${row.id}` && (
                            <PortalMenu anchorEl={menu.el} align="right">
                              <button
                                type="button"
                                onClick={() => {
                                  setMenu(null);
                                  const code = String(row.symbol || '').split('.')[0];
                                  setConfirm({
                                    title: '移除股票',
                                    message: `确定移除 ${code} ${row.name || ''} 吗？移除后仍可随时重新添加。`,
                                    onConfirm: () => removeItem(row),
                                  });
                                }}
                              >
                                移除股票
                              </button>
                            </PortalMenu>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>

        <section className="wl-auto">
          <h2 className="wl-auto-title">为自选股开启自动化</h2>
          <div className="wl-auto-grid">
            {AUTO_CARDS.map((card) => (
              <button key={card.key} type="button" className="wl-auto-card" onClick={() => openWizard(card)}>
                <div className="wl-auto-top">
                  <span className="wl-auto-icon">
                    {card.icon === 'bell' ? <IconBell /> : card.icon === 'trend' ? <IconTrend /> : <IconCal />}
                  </span>
                  <span className="wl-auto-go" aria-hidden="true">
                    →
                  </span>
                </div>
                <h3>{card.title}</h3>
                <p>{card.desc}</p>
                <div className="wl-auto-foot">
                  <span>默认执行</span>
                  <span>{card.footerRight}</span>
                </div>
              </button>
            ))}
          </div>
        </section>
      </div>

      <AddSymbolModal open={addOpen} onClose={() => setAddOpen(false)} onAdd={handleAdd} />

      <TaskWizard
        open={!!wizardTpl}
        template={wizardTpl}
        onClose={() => setWizardTpl(null)}
        onCreated={() => showToast('自动化已创建')}
      />

      <TextPrompt
        open={prompt?.mode === 'create'}
        title="新增分组"
        label="分组名称"
        confirmText="创建"
        onClose={() => setPrompt(null)}
        onSubmit={createGroup}
      />
      <TextPrompt
        open={prompt?.mode === 'rename'}
        title="重命名"
        label="分组名称"
        initial={prompt?.initial || ''}
        confirmText="保存"
        onClose={() => setPrompt(null)}
        onSubmit={renameGroup}
      />
      <ConfirmDialog
        open={!!confirm}
        title={confirm?.title || '确认'}
        message={confirm?.message || ''}
        onClose={() => setConfirm(null)}
        onConfirm={confirm?.onConfirm || (async () => {})}
      />

      {toast && <div className="wl-toast">{toast}</div>}
    </AppShell>
  );
}
