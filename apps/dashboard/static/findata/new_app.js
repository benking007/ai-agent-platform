/**
 * fin-data 财经数据后台 — SPA 入口
 *
 * 2026-05-08：从独立 SPA 改为 dashboard 内嵌模块。
 * - DOM 容器：dashboard 主页面里 `<div class="fd-scope">` 包裹 fin-data 全部
 *   layout，所有 query / event / id 都限定到该容器内。
 * - CSS：embedded.css 把 :root 变量及全部 selector 都加 `.fd-scope` 前缀，
 *   不污染 dashboard 主区域。
 * - 鉴权：fetch 都走 `/api/findata/*`，dashboard cookie 自动带（同 doc，
 *   同 origin），dashboard 反代再注入 X-Fin-Data-Token。
 * - 入口：删除自动 DOMContentLoaded init，导出 window.FD.init() 由
 *   dashboard 在切换到 fin-data page 时主动调用。
 */

/* ===== 工具函数 ===== */

// 所有 DOM 查询都限定到 .fd-scope 容器（fin-data DOM 的根）。这样 fin-data
// 内的 id 即使跟 dashboard 主区域重名（page-dashboard / sidebar-nav 等）
// 也不会互相影响。fallback 到 document 是为了 .fd-scope 还没 inject 时
// 不挂掉。
const FD_ROOT = () => document.querySelector('.fd-scope') || document;
const $ = (id) => {
  const root = FD_ROOT();
  return root.querySelector('#fd-' + id) || root.querySelector('#' + id);
};

function isEmbedded() {
  const root = FD_ROOT();
  return !!(root.classList && root.classList.contains('embedded'));
}

function mountOverlay(node) {
  const root = FD_ROOT();
  const target = root === document ? document.body : root;
  (target || document.body || document.documentElement).append(node);
  return node;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) {
      continue;
    } else if (k === 'className') {
      node.className = v;
    } else if (k === 'style' && typeof v === 'object') {
      Object.assign(node.style, v);
    } else if (k.startsWith('on') && typeof v === 'function') {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === 'dataset' && typeof v === 'object') {
      for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = dv;
    } else if (typeof v === 'boolean') {
      if (v) node.setAttribute(k, k);
    } else {
      node.setAttribute(k, v);
    }
  }
  for (const child of children) {
    if (child == null || child === false) continue;
    node.append(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

async function api(path, options = {}) {
  // 2026-05-08 起，本前端被 dashboard 反向代理（/api/findata/* → :8000）。
  // 所有相对 fin-data 后端的请求统一走这个 prefix；fin-data 自身已不再
  // serve /、/static，浏览器永远不直接打 :8000。
  const FD_PREFIX = '/api/findata';
  let url;
  if (path.startsWith('http')) {
    url = path;
  } else if (path.startsWith(FD_PREFIX + '/')) {
    url = path; // already prefixed
  } else if (path.startsWith('/api/')) {
    url = FD_PREFIX + path;
  } else if (path === '/health' || path.startsWith('/health?')) {
    url = FD_PREFIX + path;
  } else if (path.startsWith('/flash')) {
    url = FD_PREFIX + path;
  } else {
    url = `${FD_PREFIX}/api/v1/${path.replace(/^\//, '')}`;
  }
  // options.headers 不能被对象展开顺序覆盖掉 Content-Type
  // credentials: 'include' 显式声明 — same-origin iframe 在某些浏览器/扩展下
  // 默认值不够稳，显式 include 保证 dashboard cookie 一定带上。
  const timeoutMs = options.timeoutMs || 20000;
  const fetchOptions = Object.assign({}, options);
  delete fetchOptions.timeoutMs;
  const controller = new AbortController();
  const timer = setTimeout(function () { controller.abort(); }, timeoutMs);
  if (fetchOptions.signal) {
    if (fetchOptions.signal.aborted) controller.abort();
    else fetchOptions.signal.addEventListener('abort', function () { controller.abort(); }, { once: true });
  }
  const finalOptions = Object.assign({ credentials: 'include' }, fetchOptions, {
    signal: controller.signal,
    headers: Object.assign(
      { 'Content-Type': 'application/json' },
      fetchOptions.headers || {},
    ),
  });
  let resp;
  try {
    resp = await fetch(url, finalOptions);
  } catch (err) {
    if (err && err.name === 'AbortError') {
      throw new Error('API 请求超时，请检查网络或稍后重试');
    }
    throw new Error('网络请求失败：' + (err && err.message ? err.message : '请检查连接'));
  } finally {
    clearTimeout(timer);
  }
  if (!resp.ok && resp.status >= 500 && !finalOptions.__retried) {
    // 瞬时 5xx（反代重启窗口/upstream 抖动）自动重试一次
    finalOptions.__retried = true;
    try {
      await new Promise(function (r) { setTimeout(r, 1500); });
      resp = await fetch(url, finalOptions);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        throw new Error('API 请求超时，请检查网络或稍后重试');
      }
      throw new Error('网络请求失败：' + (err && err.message ? err.message : '请检查连接'));
    }
  }
  if (!resp.ok) {
    let body = '';
    let detail = '';
    try {
      const text = await resp.text();
      body = text;
      try {
        const j = JSON.parse(text);
        if (Array.isArray(j.detail)) {
          detail = j.detail.map(function (item) {
            if (typeof item === 'string') return item;
            if (!item || typeof item !== 'object') return '';
            var loc = Array.isArray(item.loc) ? item.loc.join('.') : '';
            var msg = item.msg || item.message || '';
            if (String(loc).toLowerCase().indexOf('year') !== -1) {
              return '年份无效：' + (msg || '超出范围');
            }
            return msg || loc;
          }).filter(Boolean).join('；') || j.error || '';
        } else if (j.detail && typeof j.detail === 'object') {
          detail = j.detail.msg || j.detail.message || j.error || '';
        } else {
          detail = j.detail || j.error || '';
        }
      } catch (_) { /* not JSON */ }
    } catch (_) { /* network */ }
    const err = new Error(`API ${resp.status}: ${detail || body || resp.statusText || '请求失败'}`);
    err.status = resp.status;
    err.body = body;
    throw err;
  }
  const ct = resp.headers.get('content-type') || '';
  return ct.includes('application/json') ? resp.json() : resp.text();
}

/* ===================================================================
 * 管理密码（定时任务等写操作）
 * 密码通过 X-Admin-Password 头发送；服务端对比环境变量 FIN_DATA_ADMIN_PASSWORD。
 * 本 tab 会话缓存在 sessionStorage（关闭标签页即失效）。
 * ================================================================= */

const ADMIN_PWD_KEY = 'fd_admin_pwd';

function promptAdminPassword(message) {
  return new Promise((resolve) => {
    const backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop show';

    const input = document.createElement('input');
    input.type = 'password';
    input.autocomplete = 'current-password';
    input.className = 'form-input';
    input.placeholder = '管理密码';

    const hint = document.createElement('div');
    hint.className = 'text-muted';
    hint.style.cssText = 'margin-top:8px; font-size:12px';
    hint.textContent = message || '定时任务操作受保护，请输入环境变量 FIN_DATA_ADMIN_PASSWORD 对应的密码';

    const okBtn = document.createElement('button');
    okBtn.className = 'btn btn-primary';
    okBtn.textContent = '确定';

    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'btn btn-secondary';
    cancelBtn.textContent = '取消';

    const footer = document.createElement('div');
    footer.className = 'modal-footer';
    footer.append(cancelBtn, okBtn);

    const header = document.createElement('div');
    header.className = 'modal-header';
    const title = document.createElement('h3');
    title.style.fontFamily = 'var(--font-serif)';
    title.style.fontSize = '18px';
    title.textContent = '🔒 管理密码';
    header.append(title);

    const modal = document.createElement('div');
    modal.className = 'modal';
    modal.style.maxWidth = '420px';
    modal.append(header, input, hint, footer);
    backdrop.append(modal);

    function close(result) {
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      resolve(result);
    }
    okBtn.addEventListener('click', () => close(input.value || null));
    cancelBtn.addEventListener('click', () => close(null));
    backdrop.addEventListener('click', (e) => { if (e.target === backdrop) close(null); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); close(input.value || null); }
      if (e.key === 'Escape') { e.preventDefault(); close(null); }
    });

    mountOverlay(backdrop);
    setTimeout(() => input.focus(), 50);
  });
}

async function ensureAdminPassword(message) {
  let pwd = sessionStorage.getItem(ADMIN_PWD_KEY) || '';
  if (pwd) return pwd;
  pwd = await promptAdminPassword(message);
  if (!pwd) return null;
  sessionStorage.setItem(ADMIN_PWD_KEY, pwd);
  return pwd;
}

function clearAdminPassword() {
  sessionStorage.removeItem(ADMIN_PWD_KEY);
}

async function apiAdmin(path, options = {}) {
  let pwd = await ensureAdminPassword();
  if (!pwd) { const e = new Error('已取消'); e.cancelled = true; throw e; }

  const call = (p) => api(path, Object.assign({}, options, {
    headers: Object.assign({}, options.headers || {}, { 'X-Admin-Password': p }),
  }));

  try {
    return await call(pwd);
  } catch (err) {
    if (err && err.status === 401) {
      clearAdminPassword();
      pwd = await promptAdminPassword('密码错误，请重新输入');
      if (!pwd) { const e = new Error('已取消'); e.cancelled = true; throw e; }
      sessionStorage.setItem(ADMIN_PWD_KEY, pwd);
      return await call(pwd);
    }
    if (err && err.status === 503) {
      // 服务端未配置环境变量时，清缓存并原样抛出
      clearAdminPassword();
    }
    throw err;
  }
}

function formatNumber(n, decimals = 2) {
  if (n == null || isNaN(n)) return '--';
  return Number(n).toLocaleString('zh-CN', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function formatPercent(n) {
  if (n == null || isNaN(n)) return { text: '--', className: '' };
  const v = Number(n);
  const text = (v >= 0 ? '+' : '') + (v * 100).toFixed(2) + '%';
  const className = v > 0 ? 'text-up' : v < 0 ? 'text-down' : 'text-flat';
  return { text, className };
}

// 值本身就是百分比数值（如 17.34 表示 17.34%）时使用
function formatPctValue(n) {
  if (n == null || isNaN(n)) return { text: '--', className: '' };
  const v = Number(n);
  const text = (v >= 0 ? '+' : '') + v.toFixed(2) + '%';
  const className = v > 0 ? 'text-up' : v < 0 ? 'text-down' : 'text-flat';
  return { text, className };
}

// 北京墙钟 Date（刷新窗口/交易日「按 UTC+8 判断」用；本地时钟平移到北京值）
function bjNow() {
  return new Date(Date.now() + (480 - new Date().getTimezoneOffset()) * 60000);
}

// 时间解析：后端已统一输出 +08:00 偏移（ISO 或 "YYYY-MM-DD HH:MM:SS+08:00"）。
// 兼容旧格式：naive 无偏移字符串按北京墙钟解释；Z 按 UTC 转北京；YYYYMMDD 用切片。
function parseTimeStr(s) {
  if (s == null || s === '') return null;
  if (typeof s === 'number') return new Date(s <= 1e12 ? s * 1000 : s);
  const str = String(s).trim();
  if (!str) return null;
  // 纯日期（YYYYMMDD / YYYY-MM-DD / YYYY/MM/DD）→ 直接切片，避免时区歧义
  if (/^\d{8}$/.test(str)) return { date: str.replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3') };
  if (/^\d{4}-\d{2}-\d{2}$/.test(str) || /^\d{4}\/\d{2}\/\d{2}$/.test(str)) {
    return { date: str.slice(0, 10) };
  }
  // 带偏移（+08:00 / +0800 / Z）→ 标准 Date
  if (/[T ]\d{2}:\d{2}/.test(str) && /[+-]\d{2}:?\d{2}$|Z$/.test(str)) {
    const d = new Date(str);
    return isNaN(d) ? null : d;
  }
  // naive 无偏移 → 按北京墙钟构造（旧 Safari 对 "YYYY-MM-DD HH:MM:SS" 解析为 Invalid/UTC）
  const m = str.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})/);
  if (m) {
    // 北京时间 = UTC+8
    const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4] - 8, +m[5], +m[6]));
    return isNaN(d) ? null : d;
  }
  return null;
}

function formatDate(dateStr) {
  if (dateStr == null || dateStr === '') return '--';
  const p = parseTimeStr(dateStr);
  if (!p) return String(dateStr);
  if (p.date) return p.date;
  const d = p;
  return d.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' });
}

function formatTime(dateStr) {
  if (dateStr == null || dateStr === '') return '--';
  const p = parseTimeStr(dateStr);
  if (!p) return String(dateStr);
  if (p.date) return p.date;
  const d = p;
  return d.toLocaleString('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
    hour12: false,
  });
}

function getAntdRuntime() {
  try {
    const rt = (window.FD && window.FD.antd) || window.__FD_ANTD;
    const R = (rt && rt.React) || window.React;
    const RD = (rt && rt.ReactDOM) || window.ReactDOM;
    const antdLib = (rt && rt.antd) || window.antd;
    if (R && RD && antdLib && typeof R.createElement === 'function' && typeof RD.createRoot === 'function') {
      return { React: R, ReactDOM: RD, antd: antdLib };
    }
  } catch (err) { /* vendor 未就绪则走原生回退 */ }
  return null;
}

function disposeAntdStateRoot(target) {
  if (!target) return;
  if (target.__fdAntdStateRoot) {
    try { target.__fdAntdStateRoot.unmount(); } catch (err) { /* ignore */ }
    target.__fdAntdStateRoot = null;
  }
  if (target.__fdTableRoot) {
    try { target.__fdTableRoot.unmount(); } catch (err) { /* ignore */ }
    target.__fdTableRoot = null;
  }
}

function antdThemeProps(antdLib) {
  const dark = document.documentElement.getAttribute('data-theme') === 'dark';
  const algorithm = antdLib.theme
    ? (dark ? antdLib.theme.darkAlgorithm : antdLib.theme.defaultAlgorithm)
    : undefined;
  return {
    locale: (antdLib.locales && antdLib.locales.zh_CN) || undefined,
    theme: algorithm ? { algorithm: algorithm } : undefined,
  };
}

function renderAntdState(target, className, vnode) {
  const rt = getAntdRuntime();
  if (!rt) return false;
  try {
    disposeAntdStateRoot(target);
    target.innerHTML = '';
    const wrap = document.createElement('div');
    wrap.className = className;
    const host = document.createElement('div');
    wrap.appendChild(host);
    target.appendChild(wrap);
    const root = rt.ReactDOM.createRoot(host);
    target.__fdAntdStateRoot = root;
    const h = rt.React.createElement;
    root.render(h(rt.antd.ConfigProvider, antdThemeProps(rt.antd), vnode));
    return true;
  } catch (err) {
    disposeAntdStateRoot(target);
    if (window.console) console.warn('[fin-data] antd state fallback:', err);
    return false;
  }
}

function showLoading(container, message) {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  const tip = message || '加载中…';
  try {
    const rt = getAntdRuntime();
    if (rt && rt.antd.Spin) {
      const h = rt.React.createElement;
      // 统一加载效果：仅 spinner，不显示下方 tip 文字
      const ok = renderAntdState(
        target,
        'state-loading',
        h(rt.antd.Spin, { size: 'large' },
          h('div', { style: { minHeight: 48, minWidth: 48 } }),
        ),
      );
      if (ok) {
        const wrap = target.querySelector('.state-loading');
        if (wrap && !wrap.querySelector('.spinner')) {
          const sp = document.createElement('span');
          sp.className = 'spinner';
          sp.setAttribute('aria-hidden', 'true');
          sp.style.display = 'none';
          wrap.insertBefore(sp, wrap.firstChild);
        }
        return;
      }
    }
  } catch (err) {
    if (window.console) console.warn('[fin-data] antd showLoading fallback:', err);
  }
  disposeAntdStateRoot(target);
  target.innerHTML = '';
  target.append(
    el('div', { className: 'state-loading' },
      el('span', { className: 'spinner' }),
    ),
  );
}

function showEmpty(container, message = '暂无数据') {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  try {
    const rt = getAntdRuntime();
    if (rt && rt.antd.Empty) {
      const h = rt.React.createElement;
      const ok = renderAntdState(
        target,
        'state-empty',
        h(rt.antd.Empty, { description: message }),
      );
      if (ok) return;
    }
  } catch (err) {
    if (window.console) console.warn('[fin-data] antd showEmpty fallback:', err);
  }
  disposeAntdStateRoot(target);
  target.innerHTML = '';
  target.append(el('div', { className: 'state-empty' }, message));
}

function showError(container, message = '加载失败') {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  try {
    const rt = getAntdRuntime();
    const Alert = rt && rt.antd.Alert;
    const Result = rt && rt.antd.Result;
    if (rt && (Alert || Result)) {
      const h = rt.React.createElement;
      const vnode = Alert
        ? h(Alert, { type: 'error', showIcon: true, message: message })
        : h(Result, { status: 'error', title: message });
      const ok = renderAntdState(target, 'state-error', vnode);
      if (ok) return;
    }
  } catch (err) {
    if (window.console) console.warn('[fin-data] antd showError fallback:', err);
  }
  disposeAntdStateRoot(target);
  target.innerHTML = '';
  target.append(el('div', { className: 'state-error' }, message));
}

function makeFdDomCell(React) {
  return function FdDomCell(props) {
    const hostRef = React.useRef(null);
    const effect = React.useLayoutEffect || React.useEffect;
    effect(function () {
      const host = hostRef.current;
      if (!host) return;
      while (host.firstChild) host.removeChild(host.firstChild);
      if (props.node) host.appendChild(props.node);
    }, [props.node]);
    return React.createElement('span', { ref: hostRef, className: 'fd-antd-cell-host' });
  };
}

function toAntdCellChild(h, React, FdDomCell, content) {
  if (content == null || content === false) return '';
  const t = typeof content;
  if (t === 'string' || t === 'number' || t === 'boolean') return content;
  if (content && typeof content === 'object' && content.$$typeof) return content;
  if (typeof Node !== 'undefined' && content instanceof Node) {
    return h(FdDomCell, { node: content });
  }
  return String(content);
}

function renderTableAntd(target, columns, data, options) {
  const rt = getAntdRuntime();
  const Table = rt && rt.antd && rt.antd.Table;
  if (!rt || !Table) return false;
  try {
    disposeAntdStateRoot(target);
    target.innerHTML = '';
    const host = document.createElement('div');
    host.className = options.className || '';
    target.appendChild(host);
    const root = rt.ReactDOM.createRoot(host);
    target.__fdTableRoot = root;
    const h = rt.React.createElement;
    const FdDomCell = makeFdDomCell(rt.React);
    const cols = Array.isArray(columns) ? columns : [];
    const rows = Array.isArray(data) ? data : [];
    const dataSource = rows.map(function (row, rowIdx) {
      return { __fdRaw: row, __fdRowIdx: rowIdx, key: 'fd-row-' + rowIdx };
    });
    const antdCols = cols.map(function (col, colIdx) {
      return {
        key: (col && col.key != null ? String(col.key) : 'col') + '-' + colIdx,
        dataIndex: col && col.key,
        title: col ? col.label : '',
        width: col && col.width ? col.width : undefined,
        align: (col && col.align) || 'left',
        render: function (_value, record) {
          const rowIdx = record && record.__fdRowIdx != null ? record.__fdRowIdx : 0;
          const rawRow = record && record.__fdRaw;
          const safeRow = rawRow && typeof rawRow === 'object' ? rawRow : {};
          const raw = safeRow[col && col.key];
          let content = raw ?? '';
          try {
            content = col && col.render ? col.render(raw, safeRow, rowIdx) : content;
          } catch (err) {
            console.error('[fin-data] table cell render error:', {
              column: col && col.key,
              row: safeRow,
              error: err,
            });
            content = '--';
          }
          return toAntdCellChild(h, rt.React, FdDomCell, content);
        },
      };
    });
    const tableProps = {
      size: 'small',
      pagination: false,
      columns: antdCols,
      dataSource: dataSource,
      className: options.className || undefined,
      rowClassName: function (_record, index) {
        return index % 2 === 1 ? 'row-stripe' : '';
      },
      locale: { emptyText: options.emptyText || '暂无数据' },
    };
    if (options.onRowClick) {
      tableProps.onRow = function (record) {
        return {
          onClick: function () {
            const rawRow = record && record.__fdRaw;
            const safeRow = rawRow && typeof rawRow === 'object' ? rawRow : {};
            const rowIdx = record && record.__fdRowIdx != null ? record.__fdRowIdx : 0;
            options.onRowClick(safeRow, rowIdx);
          },
          style: { cursor: 'pointer' },
        };
      };
    }
    root.render(h(rt.antd.ConfigProvider, antdThemeProps(rt.antd), h(Table, tableProps)));
    return true;
  } catch (err) {
    disposeAntdStateRoot(target);
    if (window.console) console.warn('[fin-data] antd table fallback:', err);
    return false;
  }
}

function renderTableNative(container, columns, data, options = {}) {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  disposeAntdStateRoot(target);
  target.innerHTML = '';

  const rows = Array.isArray(data) ? data : [];
  if (rows.length === 0) {
    showEmpty(target, options.emptyText || '暂无数据');
    return;
  }

  const table = el('table', { className: `data-table ${options.className || ''}` });

  const thead = el('thead', {},
    el('tr', {},
      ...columns.map((col) =>
        el('th', {
          style: {
            width: col.width || 'auto',
            textAlign: col.align || 'left',
          },
        }, col.label),
      ),
    ),
  );
  table.append(thead);

  const tbody = el('tbody', {});
  rows.forEach((row, rowIdx) => {
    const safeRow = row && typeof row === 'object' ? row : {};
    const tr = el('tr', { className: rowIdx % 2 === 1 ? 'row-stripe' : '' },
      ...columns.map((col) => {
        const raw = safeRow[col.key];
        let content = raw ?? '';
        try {
          content = col.render ? col.render(raw, safeRow, rowIdx) : content;
        } catch (err) {
          console.error('[fin-data] table cell render error:', {
            column: col && col.key,
            row: safeRow,
            error: err,
          });
          content = '--';
        }
        const td = el('td', { style: { textAlign: col.align || 'left' } });
        if (content instanceof Node) {
          td.append(content);
        } else {
          td.textContent = content == null ? '' : String(content);
        }
        return td;
      }),
    );
    if (options.onRowClick) {
      tr.style.cursor = 'pointer';
      tr.addEventListener('click', () => options.onRowClick(safeRow, rowIdx));
    }
    tbody.append(tr);
  });
  table.append(tbody);
  target.append(table);
}

function renderTable(container, columns, data, options = {}) {
  const target = typeof container === 'string' ? $(container) : container;
  if (!target) return;
  if (renderTableAntd(target, columns, data, options)) return;
  renderTableNative(target, columns, data, options);
}

/* ===== 导出全局工具 ===== */

// Today as YYYY-MM-DD in local time. Used by strategy/search/trade/conditions
// pages — was 4 separate definitions; now single source.
function todayStr() {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

window.FD = {
  $, el, root: FD_ROOT, mountOverlay,
  api, apiAdmin, promptAdminPassword, clearAdminPassword,
  formatNumber, formatPercent, formatPctValue, formatDate, formatTime,
  showLoading, showEmpty, showError, renderTable,
  todayStr,
};

/* ===== 基金名称 → ifund 详情弹窗（隐藏 host + CustomEvent 通道） ===== */
var IFUND_DETAIL_CHANNEL = 'ifund:open-detail:host';
var IFUND_PENDING_KEY = '__ifundPending_' + IFUND_DETAIL_CHANNEL;
var IFUND_EMBED_URL = '/ifund/assets/ifund-embed.js';
var IFUND_CSS_URL = '/ifund/assets/ifund.css';

function normalizeFundCode(code) {
  if (code == null) return '';
  var s = String(code).replace(/^\s+|\s+$/g, '');
  if (!s || s === '—' || s === '-') return '';
  var m = s.match(/^(\d{6})(?:\.[A-Za-z]+)?$/);
  return m ? m[1] : s;
}

function ensureIfundEmbedStyles() {
  if (document.querySelector('link[data-ifund-embed]')) return;
  var link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = IFUND_CSS_URL;
  link.dataset.ifundEmbed = 'true';
  document.head.appendChild(link);
}

function ensureIfundDetailHost() {
  var host = document.getElementById('ifund-detail-host');
  if (host) return host;
  host = document.createElement('div');
  host.id = 'ifund-detail-host';
  host.style.display = 'none';
  document.body.appendChild(host);
  return host;
}

function dispatchIfundDetail(code) {
  window[IFUND_PENDING_KEY] = code;
  window.dispatchEvent(new CustomEvent(IFUND_DETAIL_CHANNEL, { detail: { code: code } }));
}

function fundLink(code, name) {
  var text = (name == null || name === '') ? '—' : String(name);
  var normalized = normalizeFundCode(code);
  if (!normalized) return text;
  return el('span', {
    className: 'fund-link',
    title: '查看基金详情 ' + normalized,
    dataset: { fundCode: normalized },
  }, text);
}

function bindFundLinkDelegation(container) {
  if (!container || container._fundLinkBound) return;
  container._fundLinkBound = true;
  container.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || typeof t.closest !== 'function') return;
    var fundHit = t.closest('[data-fund-code]');
    if (fundHit && container.contains(fundHit)) {
      var fcode = fundHit.getAttribute('data-fund-code');
      if (fcode) {
        e.preventDefault();
        e.stopPropagation();
        window.FD.showFundDetail(fcode);
        return;
      }
    }
    var stockHit = t.closest('[data-stock-code]');
    if (stockHit && container.contains(stockHit)) {
      var scode = stockHit.getAttribute('data-stock-code');
      if (!scode) return;
      e.preventDefault();
      e.stopPropagation();
      var sname = stockHit.getAttribute('data-stock-name') || (stockHit.textContent || '').replace(/^\s+|\s+$/g, '');
      window.FD.showStockAnalysis(scode, sname);
    }
  });
}

window.FD.normalizeFundCode = normalizeFundCode;
window.FD.fundLink = fundLink;
window.FD.bindFundLinkDelegation = bindFundLinkDelegation;
window.FD.showFundDetail = function (code) {
  var normalized = normalizeFundCode(code);
  if (!normalized) return;
  var host = ensureIfundDetailHost();
  ensureIfundEmbedStyles();
  dispatchIfundDetail(normalized);
  if (host._ifundHandle) return;
  if (host._ifundLoading) {
    host._ifundLoading.then(function () { dispatchIfundDetail(normalized); });
    return;
  }
  host._ifundLoading = import(IFUND_EMBED_URL)
    .then(function (mod) {
      if (!host._ifundHandle) {
        host._ifundHandle = mod.mountIfundApp(host, {
          router: 'memory',
          basePath: '/ifund',
          initialPath: '/ifund',
          detailChannel: IFUND_DETAIL_CHANNEL,
        });
      }
      dispatchIfundDetail(normalized);
    })
    .catch(function (err) {
      console.error('[FD.showFundDetail] mount failed', err);
    })
    .finally(function () {
      host._ifundLoading = null;
    });
};

/* ===== 股票名称 → 个股报告（确认模态 + hash #onepage） ===== */

function normalizeStockCode(code) {
  if (code == null) return '';
  var s = String(code).replace(/^\s+|\s+$/g, '');
  if (!s || s === '—' || s === '-') return '';
  var m = s.match(/^(\d{6})(?:\.[A-Za-z]+)?$/);
  return m ? m[1] : '';
}

function stockLink(code, name) {
  var text = (name == null || name === '') ? '—' : String(name);
  var normalized = normalizeStockCode(code);
  if (!normalized) return text;
  return el('span', {
    className: 'stock-link',
    title: '个股分析 ' + normalized,
    dataset: { stockCode: normalized, stockName: text },
  }, text);
}

function showPageHint(message) {
  var existing = document.getElementById('fd-page-hint');
  if (existing && existing.parentNode) existing.parentNode.removeChild(existing);
  var box = document.createElement('div');
  box.id = 'fd-page-hint';
  box.className = 'fd-page-hint';
  box.textContent = message;
  mountOverlay(box);
  setTimeout(function () {
    if (box.parentNode) box.parentNode.removeChild(box);
  }, 4000);
}

function confirmBox(message, onOk, onCancel, title) {
  var backdrop = document.createElement('div');
  backdrop.className = 'modal-backdrop show';

  var header = document.createElement('div');
  header.className = 'modal-header';
  var h3 = document.createElement('h3');
  h3.textContent = title || '确认';
  header.appendChild(h3);

  var body = document.createElement('div');
  body.className = 'modal-body';
  body.style.cssText = 'font-size:14px;line-height:1.6;color:var(--text)';
  body.textContent = message || '';

  var okBtn = document.createElement('button');
  okBtn.className = 'btn btn-primary';
  okBtn.type = 'button';
  okBtn.textContent = '确认';

  var cancelBtn = document.createElement('button');
  cancelBtn.className = 'btn btn-secondary';
  cancelBtn.type = 'button';
  cancelBtn.textContent = '取消';

  var footer = document.createElement('div');
  footer.className = 'modal-footer';
  footer.appendChild(cancelBtn);
  footer.appendChild(okBtn);

  var modal = document.createElement('div');
  modal.className = 'modal';
  modal.style.maxWidth = '420px';
  modal.appendChild(header);
  modal.appendChild(body);
  modal.appendChild(footer);
  backdrop.appendChild(modal);

  var closed = false;
  function close(ok) {
    if (closed) return;
    closed = true;
    document.removeEventListener('keydown', onKey);
    if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    if (ok) {
      if (typeof onOk === 'function') onOk();
    } else if (typeof onCancel === 'function') {
      onCancel();
    }
  }
  function onKey(e) {
    if (e.key === 'Escape') {
      e.preventDefault();
      close(false);
    }
  }
  okBtn.addEventListener('click', function () { close(true); });
  cancelBtn.addEventListener('click', function () { close(false); });
  backdrop.addEventListener('click', function (e) { if (e.target === backdrop) close(false); });
  document.addEventListener('keydown', onKey);
  mountOverlay(backdrop);
  setTimeout(function () { okBtn.focus(); }, 50);
}

function waitOnepageThenLoad(code) {
  var tries = 0;
  function tick() {
    tries += 1;
    try {
      if (window.FD.onepageReady && window.FD.onepageReady()) {
        var ok = window.FD.onepageLoad(code);
        if (!ok) showPageHint('个股报告未能加载 ' + code);
        return;
      }
    } catch (err) {
      console.error('[FD.showStockAnalysis] load failed', err);
      showPageHint('个股报告加载失败：' + (err && err.message ? err.message : String(err)));
      return;
    }
    if (tries >= 40) {
      console.error('[FD.showStockAnalysis] timeout waiting for onepage');
      showPageHint('个股报告页未就绪（超时），请稍后重试');
      return;
    }
    setTimeout(tick, 200);
  }
  tick();
}

function goToStockOnepage(code) {
  try {
    var current = location.hash.replace(/^#/, '').split('?')[0];
    if (current !== 'onepage') {
      if (typeof window.switchPage === 'function') {
        var findataPage = document.getElementById('page-findata');
        if (findataPage && !findataPage.classList.contains('active')) {
          window.switchPage('findata');
        }
      }
      navigateTo('onepage');
    }
    waitOnepageThenLoad(code);
  } catch (err) {
    console.error('[FD.showStockAnalysis]', err);
    showPageHint('跳转个股报告失败：' + (err && err.message ? err.message : String(err)));
  }
}

window.FD.normalizeStockCode = normalizeStockCode;
window.FD.stockLink = stockLink;
window.FD.confirmBox = confirmBox;
window.FD.bindStockLinkDelegation = bindFundLinkDelegation;
window.FD.showStockAnalysis = function (code, name) {
  var normalized = normalizeStockCode(code);
  if (!normalized) return;
  var displayName = (name && String(name).replace(/^\s+|\s+$/g, '')) || normalized;
  confirmBox(
    '是否对 ' + displayName + '（' + normalized + '）进行个股分析？',
    function () { goToStockOnepage(normalized); },
    null,
    '个股分析'
  );
};

/* ===== 导航配置 ===== */

const NAV_ITEMS = [
  {
    key: 'a-share', label: 'A股', icon: '📈', shortLabel: 'A股',
    children: [
      { key: 'a-share-market', label: 'A股市场', icon: '📊', shortLabel: '市场' },
      { key: 'dashboard',  label: '总览',     icon: '📊', shortLabel: '总览' },
      { key: 'panorama',   label: '数据全景', icon: '🗂️', shortLabel: '全景' },
      { key: 'search',     label: '检索',     icon: '🔍', shortLabel: '检索' },
      { key: 'aspd',       label: 'ASPD 直连', icon: '🔌', shortLabel: 'ASPD' },
      { key: 'strategy',   label: '策略',     icon: '📈', shortLabel: '策略' },
      { key: 'conditions', label: '条件选股', icon: '🎯', shortLabel: '选股' },
      { key: 'leaders',    label: '龙头',     icon: '🏆', shortLabel: '龙头' },
      { key: 'onepage',    label: '个股报告', icon: '📄', shortLabel: '报告' },
      { key: 'trade',      label: '交易',     icon: '💰', shortLabel: '交易' },
    ],
  },
  {
    key: 'us', label: '美股', icon: '🇺🇸', shortLabel: '美股',
    children: [
      { key: 'us-board', label: '美股看板', icon: '📊', shortLabel: '看板' },
      { key: 'us-temp',  label: '美股温度', icon: '🌡️', shortLabel: '温度' },
      { key: 'us-query', label: '美股数据', icon: '🔎', shortLabel: '数据' },
    ],
  },
  {
    key: 'hk', label: '港股', icon: '🇭🇰', shortLabel: '港股',
    children: [
      { key: 'hk-board', label: '港股看板', icon: '📊', shortLabel: '看板' },
      { key: 'hk-query', label: '港股数据', icon: '🔎', shortLabel: '数据' },
    ],
  },
  {
    key: 'fund', label: '基金', icon: '🧺', shortLabel: '基金',
    children: [
      { key: 'fund-market', label: '基金市场', icon: '📊', shortLabel: '市场' },
      { key: 'ifund', label: 'iFund', icon: '🧺', shortLabel: 'iFund' },
    ],
  },
  {
    key: 'macro', label: '宏观', icon: '🌐', shortLabel: '宏观',
    children: [
      { key: 'macro-board', label: '宏观分析', icon: '🌐', shortLabel: '分析' },
      { key: 'economy-flow', label: '资金流动全景', icon: '🔄', shortLabel: '全景' },
      { key: 'economy-flow-manual', label: '全景·人工维护', icon: '✏️', shortLabel: '维护' },
      { key: 'resonance',   label: '国家队监控', icon: '🛡️', shortLabel: 'ETF' },
      { key: 'macro-query', label: '宏观数据',   icon: '🔎', shortLabel: '数据' },
    ],
  },
  {
    key: 'commodity', label: '商品', icon: '🥇', shortLabel: '商品',
    children: [
      { key: 'precious', label: '贵金属', icon: '🥇', shortLabel: '贵金属' },
    ],
  },
  {
    key: 'bond', label: '债券', icon: '💵', shortLabel: '债券',
    children: [
      { key: 'bond', label: '债券看板', icon: '💵', shortLabel: '看板' },
      { key: 'bond-query', label: '债券数据', icon: '🔎', shortLabel: '数据' },
    ],
  },
  {
    key: 'manage', label: '管理', icon: '⚙️', shortLabel: '管理',
    children: [
      { key: 'data-board', label: '数据大盘', icon: '📊', shortLabel: '大盘' },
      { key: 'jobs', label: '任务', icon: '📋', shortLabel: '任务' },
      { key: 'cron-monitor', label: '采集监控', icon: '🩺', shortLabel: '采集' },
      { key: 'api-probe', label: 'API 可用性', icon: '📡', shortLabel: 'API' },
      { key: 'system', label: '系统', icon: '⚙️', shortLabel: '系统' },
    ],
  },
];

const DEFAULT_PAGE = 'dashboard';

/* ===== 页面初始化钩子 ===== */

const PAGE_INIT = {
  'a-share-market': null,
  dashboard: null,
  onepage: null,
  panorama: null,
  search: null,
  aspd: null,
  strategy: null,
  conditions: null,
  leaders: null,
  trade: null,
  'us-board': null,
  'us-temp': null,
  'us-query': null,
  'hk-board': null,
  'hk-query': null,
  precious: null,
  bond: null,
  'fund-market': null,
  ifund: null,
  resonance: null,
  'macro-board': null,
  'economy-flow': null,
  'economy-flow-manual': null,
  'macro-query': null,
  'bond-query': null,
  'data-board': null,
  jobs: null,
  'cron-monitor': null,
  'api-probe': null,
  system: null,
};

const _pageInitialized = {};
const _pageCleanup = {};
let _activePage = null;
let _activeCategory = null;
let _healthTimer = null;
let _hashListenerAttached = false;

function cleanupPage(page) {
  const cleanup = _pageCleanup[page];
  delete _pageCleanup[page];
  _pageInitialized[page] = false;
  if (typeof cleanup !== 'function') return;
  try {
    cleanup();
  } catch (err) {
    console.error(`[fin-data] page cleanup error (${page}):`, err);
  }
}

function cleanupAllPages() {
  Object.keys(PAGE_INIT).forEach((page) => {
    if (_pageInitialized[page] || _pageCleanup[page]) {
      cleanupPage(page);
    }
  });
}

function initPage(page, source) {
  if (!PAGE_INIT[page] || _pageInitialized[page]) return;
  _pageInitialized[page] = true;
  try {
    const cleanup = PAGE_INIT[page]();
    if (typeof cleanup === 'function') {
      _pageCleanup[page] = cleanup;
    }
  } catch (err) {
    _pageInitialized[page] = false;
    if (source === 'preload') {
      console.warn('[preload] page init failed for', page, err);
    } else {
      console.error(`[fin-data] page init error (${page}):`, err);
    }
  }
}

async function preloadAllPages() {
  const pages = Object.keys(PAGE_INIT);
  const promises = pages
    .filter((page) => PAGE_INIT[page] && !_pageInitialized[page])
    .map((page) => Promise.resolve().then(() => initPage(page, 'preload')));

  await Promise.allSettled(promises);
}

/* ===== 主题切换 ===== */

const THEME_STORAGE_KEY = 'dashboard-theme';

function getStoredTheme() {
  const stored = localStorage.getItem(THEME_STORAGE_KEY);
  if (stored === 'light' || stored === 'dark') return stored;
  const legacy = localStorage.getItem('theme');
  if (legacy === 'light' || legacy === 'dark') {
    localStorage.setItem(THEME_STORAGE_KEY, legacy);
    return legacy;
  }
  return null;
}

function initFindataTheme() {
  const stored = getStoredTheme();
  const current = document.documentElement.getAttribute('data-theme');
  let theme;
  if (stored === 'light' || stored === 'dark') {
    theme = stored;
  } else if (current === 'light' || current === 'dark') {
    theme = current;
  } else {
    theme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  applyTheme(theme);
}

function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  const btn = $('theme-toggle');
  if (btn) btn.textContent = theme === 'dark' ? '☀️' : '🌙';
}

function toggleTheme() {
  const current = document.documentElement.getAttribute('data-theme');
  const next = current === 'dark' ? 'light' : 'dark';
  applyTheme(next);
  localStorage.setItem(THEME_STORAGE_KEY, next);
  if (window.DashboardTheme && typeof window.DashboardTheme.sync === 'function') {
    window.DashboardTheme.sync();
  }
}

/* ===== SPA 路由 ===== */

function findPageDef(pageKey) {
  for (const cat of NAV_ITEMS) {
    const child = cat.children.find((c) => c.key === pageKey);
    if (child) return child;
  }
  return null;
}

function findCategoryOf(pageKey) {
  return NAV_ITEMS.find((cat) => cat.children.some((c) => c.key === pageKey)) || null;
}

function getHashPage() {
  const hash = location.hash.replace('#', '').split('?')[0];
  if (hash === 'findata') return DEFAULT_PAGE;
  const cat = NAV_ITEMS.find((c) => c.key === hash);
  if (cat) return cat.children[0].key;
  return findPageDef(hash) ? hash : DEFAULT_PAGE;
}

function navigateTo(page) {
  if (location.hash !== `#${page}`) {
    location.hash = `#${page}`;
  } else {
    activatePage(page);
  }
}

function selectCategory(catKey) {
  const cat = NAV_ITEMS.find((c) => c.key === catKey);
  if (!cat || !cat.children.length) return;
  navigateTo(cat.children[0].key);
}

function activatePage(page) {
  _activePage = page;
  const cat = findCategoryOf(page);

  if (cat && cat.key !== _activeCategory) {
    _activeCategory = cat.key;
    renderSubNav(cat.key);
  }

  FD_ROOT().querySelectorAll('.page').forEach((sec) => {
    sec.classList.toggle('page-active', sec.id === `page-${page}` || sec.id === `fd-page-${page}`);
  });

  FD_ROOT().querySelectorAll('.nav-item[data-page]').forEach((item) => {
    item.classList.toggle('active', item.dataset.page === page);
  });

  updateTopbarTitle(page);
  closeMobileSidebar();

  initPage(page);
}

function onHashChange() {
  activatePage(getHashPage());
}

function attachHashListener() {
  if (_hashListenerAttached) return;
  window.addEventListener('hashchange', onHashChange);
  _hashListenerAttached = true;
}

function detachHashListener() {
  if (!_hashListenerAttached) return;
  window.removeEventListener('hashchange', onHashChange);
  _hashListenerAttached = false;
}

/* ===== 侧边导航 / 底部导航渲染 ===== */

function renderSidebar() {
  const sidebar = $('sidebar-nav');
  if (!sidebar) return;
  sidebar.innerHTML = '';

  const catsEl = el('div', { className: 'nav-cats' });
  NAV_ITEMS.forEach((cat) => {
    const btn = el('button', {
      className: 'nav-cat',
      dataset: { cat: cat.key },
      type: 'button',
    },
      el('span', { className: 'nav-icon' }, cat.icon),
      el('span', { className: 'nav-label' }, cat.label),
    );
    btn.addEventListener('click', () => selectCategory(cat.key));
    catsEl.append(btn);
  });
  sidebar.append(catsEl);

  const subsEl = el('div', { className: 'nav-subs' });
  sidebar.append(subsEl);

  renderSubNav(_activeCategory || NAV_ITEMS[0].key);
}

function renderSubNav(catKey) {
  const sidebar = $('sidebar-nav');
  if (!sidebar) return;
  const cat = NAV_ITEMS.find((c) => c.key === catKey);

  sidebar.querySelectorAll('.nav-cat').forEach((item) => {
    item.classList.toggle('active', item.dataset.cat === catKey);
  });

  const subsEl = sidebar.querySelector('.nav-subs');
  if (!subsEl) return;
  subsEl.innerHTML = '';
  (cat ? cat.children : []).forEach((child) => {
    const btn = el('button', {
      className: 'nav-item',
      dataset: { page: child.key },
      type: 'button',
    },
      el('span', { className: 'nav-icon' }, child.icon),
      el('span', { className: 'nav-label' }, child.label),
    );
    btn.addEventListener('click', () => navigateTo(child.key));
    subsEl.append(btn);
  });
}

function renderBottomNav() {
  const nav = $('bottom-nav');
  if (!nav) return;
  nav.innerHTML = '';

  NAV_ITEMS.forEach((cat) => {
    const btn = el('button', {
      className: 'nav-item',
      dataset: { cat: cat.key },
      type: 'button',
    },
      el('span', { className: 'nav-icon' }, cat.icon),
      el('span', { className: 'nav-short-label' }, cat.shortLabel),
    );
    btn.addEventListener('click', () => selectCategory(cat.key));
    nav.append(btn);
  });
}

/* ===== Topbar title + sidebar status ===== */

function updateTopbarTitle(page) {
  const t = $('topbar-title');
  if (!t) return;
  const item = findPageDef(page);
  if (item) t.textContent = item.label;
}

async function refreshHealthStatus() {
  const wrap = $('sidebar-status');
  if (!wrap) return;
  const dot = wrap.querySelector('.status-dot');
  const label = wrap.querySelector('span:last-child');
  try {
    const data = await api('/health');
    const ok = data && (data.status === 'ok' || data.status === 'healthy');
    if (dot) dot.className = 'status-dot ' + (ok ? 'ok' : 'warn');
    if (label) label.textContent = ok ? '运行正常' : '降级运行';
  } catch (e) {
    if (dot) dot.className = 'status-dot err';
    if (label) label.textContent = '离线';
  }
}

function startHealthTimer() {
  stopHealthTimer();
  refreshHealthStatus();
  _healthTimer = setInterval(refreshHealthStatus, 60 * 1000);
}

function stopHealthTimer() {
  if (_healthTimer) {
    clearInterval(_healthTimer);
    _healthTimer = null;
  }
}

/* ===== Mobile sidebar toggle ===== */

function toggleMobileSidebar() {
  const sb = FD_ROOT().querySelector('.sidebar');
  if (sb) sb.classList.toggle('open');
}

function closeMobileSidebar() {
  const sb = FD_ROOT().querySelector('.sidebar');
  if (sb) sb.classList.remove('open');
}

/* ===== 初始化 ===== */

function init() {
  initFindataTheme();

  // .fd-scope 容器在 dashboard index.html 里固定带 'embedded' class（horizontal
  // sub-nav 默认布局），不再走 query-param 检测。

  const themeBtn = $('theme-toggle');
  if (themeBtn) themeBtn.addEventListener('click', toggleTheme);

  const menuBtn = $('mobile-menu-btn');
  if (menuBtn) menuBtn.addEventListener('click', toggleMobileSidebar);

  const startPage = getHashPage();
  const startCat = findCategoryOf(startPage);
  _activeCategory = startCat ? startCat.key : NAV_ITEMS[0].key;

  renderSidebar();
  renderBottomNav();

  attachHashListener();

  updateTopbarTitle(startPage);
  if (location.hash !== '#findata' && location.hash !== `#${startPage}`) {
    location.hash = `#${startPage}`;
  } else {
    activatePage(startPage);
  }

  startHealthTimer();
  preloadAllPages();
}

/* 注册入口，供子页面脚本注册初始化函数 */
window.FD.registerPage = function (page, initFn) {
  if (PAGE_INIT.hasOwnProperty(page)) {
    PAGE_INIT[page] = initFn;
    if (window.FD._initialized && !_pageInitialized[page]) {
      initPage(page, 'preload');
    }
  }
};

/*
 * OnePage compatibility bridge.
 *
 * The dashboard shell predates the standalone fin-data shell in
 * new_index.html. Its production index therefore does not have the
 * OnePage script tag, but it still needs to honour the documented
 * /#onepage deep link. Load the page module lazily so both shells use the
 * same implementation.
 */
function isOnepageHash() {
  return location.hash.replace(/^#/, '').split('?')[0] === 'onepage';
}

function loadOnepageModule() {
  if (window.__FD_ONEPAGE_MODULE_PROMISE) {
    return window.__FD_ONEPAGE_MODULE_PROMISE;
  }
  if (window.__FD_ONEPAGE_REGISTERED) {
    return Promise.resolve();
  }

  const existing = Array.from(document.scripts).find((script) => {
    return (script.src || '').includes('/static/findata/page_onepage.js');
  });
  if (existing) {
    window.__FD_ONEPAGE_MODULE_PROMISE = new Promise((resolve) => {
      if (window.__FD_ONEPAGE_REGISTERED || document.readyState !== 'loading') {
        resolve();
        return;
      }
      existing.addEventListener('load', resolve, { once: true });
      document.addEventListener('DOMContentLoaded', resolve, { once: true });
    });
    return window.__FD_ONEPAGE_MODULE_PROMISE;
  }

  window.__FD_ONEPAGE_MODULE_PROMISE = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/static/findata/page_onepage.js?v=20260822231000';
    script.async = false;
    script.onload = resolve;
    script.onerror = () => reject(new Error('OnePage 页面脚本加载失败'));
    document.head.appendChild(script);
  });
  return window.__FD_ONEPAGE_MODULE_PROMISE;
}

function bootstrapOnepageDeepLink() {
  if (!isOnepageHash()) return;
  loadOnepageModule()
    .then(() => {
      // Keep #onepage intact; the fin-data router selects its child page
      // after the dashboard shell switches to the fin-data container.
      if (typeof window.switchPage === 'function') {
        window.switchPage('findata');
      } else if (window.FD && typeof window.FD.init === 'function') {
        window.FD.init();
      }
    })
    .catch((error) => {
      console.error('[fin-data] OnePage module bootstrap failed:', error);
    });
}

window.addEventListener('hashchange', bootstrapOnepageDeepLink);
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootstrapOnepageDeepLink, { once: true });
} else {
  bootstrapOnepageDeepLink();
}
// 生产 dashboard 的 index.html 可能没有 page_onepage.js 标签。
// 不能只在 #onepage 深链时才加载，否则从侧栏点「个股报告」时历史条不存在。
loadOnepageModule().catch((error) => {
  console.error('[fin-data] OnePage module load failed:', error);
});

function loadJobsModule() {
  if (window.__FD_JOBS_MODULE_PROMISE) return window.__FD_JOBS_MODULE_PROMISE;
  const existing = Array.from(document.scripts).find((script) => {
    return (script.src || '').includes('/static/findata/page_jobs.js');
  });
  if (existing) {
    window.__FD_JOBS_MODULE_PROMISE = Promise.resolve();
    return window.__FD_JOBS_MODULE_PROMISE;
  }
  window.__FD_JOBS_MODULE_PROMISE = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/static/findata/page_jobs.js?v=20260822jobs2';
    script.async = false;
    script.onload = resolve;
    script.onerror = () => reject(new Error('任务页脚本加载失败'));
    document.head.appendChild(script);
  });
  return window.__FD_JOBS_MODULE_PROMISE;
}
loadJobsModule().catch((error) => {
  console.error('[fin-data] jobs module load failed:', error);
});

function loadDataBoardModule() {
  if (window.__FD_DATABOARD_MODULE_PROMISE) return window.__FD_DATABOARD_MODULE_PROMISE;
  const existing = Array.from(document.scripts).find((script) => {
    return (script.src || '').includes('/static/findata/page_data_board.js');
  });
  if (existing) {
    window.__FD_DATABOARD_MODULE_PROMISE = Promise.resolve();
    return window.__FD_DATABOARD_MODULE_PROMISE;
  }
  window.__FD_DATABOARD_MODULE_PROMISE = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = '/static/findata/page_data_board.js?v=20260904p0';
    script.async = false;
    script.onload = resolve;
    script.onerror = () => reject(new Error('数据大盘脚本加载失败'));
    document.head.appendChild(script);
  });
  return window.__FD_DATABOARD_MODULE_PROMISE;
}
loadDataBoardModule().catch((error) => {
  console.error('[fin-data] data-board module load failed:', error);
});

function isDataBoardHash() {
  return location.hash.replace(/^#/, '').split('?')[0] === 'data-board';
}

function bootstrapDataBoardDeepLink() {
  if (!isDataBoardHash()) return;
  loadDataBoardModule()
    .then(() => {
      if (typeof window.switchPage === 'function') {
        var findataPage = document.getElementById('page-findata');
        if (findataPage && !findataPage.classList.contains('active')) {
          window.switchPage('findata');
          return;
        }
      }
      if (window.FD && typeof window.FD.init === 'function') {
        window.FD.init();
      }
    })
    .catch((error) => {
      console.error('[fin-data] data-board deep-link bootstrap failed:', error);
    });
}

window.addEventListener('hashchange', bootstrapDataBoardDeepLink);
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', bootstrapDataBoardDeepLink, { once: true });
} else {
  bootstrapDataBoardDeepLink();
}

// 不再自动 init —— dashboard 在切到 fin-data page 时调 window.FD.init()。
// 保留 idempotent 标志，多次调用只生效一次。
window.FD.init = function () {
  if (window.FD._initialized) {
    window.FD.resume();
    return;
  }
  window.FD._initialized = true;
  init();
};

window.FD.syncTheme = function (theme) {
  const current = document.documentElement.getAttribute('data-theme');
  const next = theme === 'light' || theme === 'dark'
    ? theme
    : getStoredTheme() || (current === 'dark' ? 'dark' : 'light');
  applyTheme(next);
};

window.FD.suspend = function () {
  if (!window.FD._initialized) return;
  detachHashListener();
  stopHealthTimer();
  cleanupAllPages();
  _activePage = null;
};

window.FD.resume = function () {
  if (!window.FD._initialized) {
    window.FD.init();
    return;
  }
  attachHashListener();
  startHealthTimer();
  activatePage(getHashPage());
  preloadAllPages();
};

window.FD.refreshCurrentPage = function () {
  const page = getHashPage();
  if (_pageInitialized[page]) {
    cleanupPage(page);
  }
  activatePage(page);
};

// phase-B: antd Menu 数据源（fd-antd.js 使用）——放在文件末尾，确保 const NAV_ITEMS 已初始化
window.FD.NAV_ITEMS = NAV_ITEMS;
