
// ---------------- paper trade ----------------
let paperPositionsAutoRefreshTimer = null;

function paperValueToneClass(value) {
  if (value == null || value === '') return 'paper-tone-neutral';
  const num = Number(value);
  if (Number.isNaN(num) || num === 0) return 'paper-tone-neutral';
  return num > 0 ? 'paper-tone-up' : 'paper-tone-down';
}

function formatPaperPercent(value) {
  if (value == null || value === '') return '-';
  const num = Number(value);
  if (Number.isNaN(num)) return '-';
  const sign = num > 0 ? '+' : '';
  return sign + (num * 100).toFixed(2) + '%';
}

function formatPaperPrice(value) {
  if (value == null || value === '') return '-';
  return Number(value).toFixed(2);
}

function formatPaperAmount(value) {
  if (value == null || value === '') return '-';
  return Number(value).toFixed(2);
}

function renderPaperOverviewCard(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">策略：' + escapeHtml(item.strategy_name || '') + ' · 版本：' + escapeHtml(item.strategy_version || '') + '</div>' +
    '<h3 class="card-title">当前持仓 ' + (item.current_positions_count || 0) + ' · 已平仓 ' + (item.closed_positions_count || 0) + '</h3>' +
    '<div class="card-summary">总胜率：' + Number(item.total_win_rate || 0).toFixed(4) + ' · 平均收益：' + Number(item.avg_return_rate || 0).toFixed(4) + '</div>' +
    (item.latest_run_time ? '<div class="card-summary">最近运行：' + escapeHtml(item.latest_run_time) + '</div>' : '') +
    '</li>'
  );
}

function renderPaperPositionRow(item) {
  const qty = Number(item.quantity || 0);
  const buyPrice = item.buy_price != null ? Number(item.buy_price) : null;
  const latestPrice = item.latest_price != null ? Number(item.latest_price) : null;
  const marketValue = (qty && latestPrice != null) ? latestPrice * qty : null;
  const costAmount = (qty && buyPrice != null) ? buyPrice * qty : null;
  const unrealizedPnl = (marketValue != null && costAmount != null) ? (marketValue - costAmount) : null;
  const detailBtn = item.id != null
    ? '<button type="button" class="btn btn-secondary paper-detail-btn" data-position-id="' + item.id + '">查看轨迹</button>'
    : '';
  return (
    '<li class="card">' +
    '<div class="card-time">' + escapeHtml(item.symbol || '') + ' · ' + escapeHtml(item.pool_type || '') + ' · ' + escapeHtml(item.status || '') + '</div>' +
    '<h3 class="card-title">' + escapeHtml(item.stock_name || '') + '</h3>' +
    '<div class="card-summary">买入价：' + formatPaperPrice(item.buy_price) +
    ' · 当前价：' + formatPaperPrice(item.latest_price) +
    ' · 浮动收益：<span class="' + paperValueToneClass(item.latest_return_rate) + '">' + formatPaperPercent(item.latest_return_rate) + '</span></div>' +
    '<div class="card-summary">持仓股数：' + qty +
    ' · 当前市值：' + formatPaperAmount(marketValue) +
    ' · 浮动盈亏：<span class="' + paperValueToneClass(unrealizedPnl) + '">' + formatPaperAmount(unrealizedPnl) + '</span></div>' +
    '<div class="card-summary">持仓天数：' + (item.holding_days != null ? item.holding_days : '-') +
    ' · 最大浮盈：<span class="' + paperValueToneClass(item.max_return_rate) + '">' + formatPaperPercent(item.max_return_rate) + '</span>' +
    ' · 最大浮亏：<span class="' + paperValueToneClass(item.min_return_rate) + '">' + formatPaperPercent(item.min_return_rate) + '</span></div>' +
    '<div class="card-summary">买入时间：' + escapeHtml(item.buy_time || '') +
    ' · 计划卖出：' + escapeHtml(item.planned_sell_date || '') +
    ' · 更新时间：' + escapeHtml(item.updated_at || '') + '</div>' +
    '<div class="card-summary">' + detailBtn + '</div>' +
    '</li>'
  );
}

function renderPaperSnapshotRow(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">快照时间：' + escapeHtml(item.snapshot_time || '') + '</div>' +
    '<div class="card-summary">价格：' + formatPaperPrice(item.price) +
    ' · 收益率：<span class="' + paperValueToneClass(item.return_rate) + '">' + formatPaperPercent(item.return_rate) + '</span>' +
    ' · 持仓天数：' + (item.holding_days != null ? item.holding_days : '-') + '</div>' +
    '</li>'
  );
}

async function fetchPaperPositionDetail(positionId) {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  stopPaperPositionsAutoRefresh();
  meta.textContent = '加载持仓轨迹中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/positions/' + positionId);
  const data = await res.json();
  if (!data || !data.position) {
    meta.textContent = '未找到持仓详情';
    return;
  }
  const positionCard = renderPaperPositionRow(data.position);
  const snapshots = (data.snapshots || []).slice(0, 20);
  const snapshotsHtml = snapshots.length
    ? snapshots.map(renderPaperSnapshotRow).join('')
    : '<li class="card"><div class="card-summary">暂无收益轨迹快照，可先手动刷新或等待自动刷新积累数据。</div></li>';
  list.innerHTML =
    '<div class="paper-grid">' +
    positionCard +
    '<li class="card"><h3 class="card-title">最近收益轨迹</h3><div class="card-summary">展示最近 ' + snapshots.length + ' 条快照</div></li>' +
    snapshotsHtml +
    '</div>';
  meta.textContent = '持仓轨迹：' + escapeHtml(data.position.symbol || '') + ' · 快照 ' + snapshots.length + ' 条';
}

function renderPaperRunRow(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">批次 #' + item.id + ' · ' + escapeHtml(item.trade_date || '') + '</div>' +
    '<h3 class="card-title">核心 ' + (item.core_count || 0) + ' · 观察 ' + (item.watch_count || 0) + ' · 跳过 ' + (item.skipped_count || 0) + '</h3>' +
    (item.report_path ? '<div class="card-summary">报告：' + escapeHtml(item.report_path) + '</div>' : '') +
    '</li>'
  );
}

function renderPaperTradeRow(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">' + escapeHtml(item.side || '') + ' · ' + escapeHtml(item.symbol || '') + '</div>' +
    '<h3 class="card-title">' + escapeHtml(item.stock_name || '') + '</h3>' +
    '<div class="card-summary">价格：' + (item.price != null ? Number(item.price).toFixed(2) : '-') +
    ' · 数量：' + (item.quantity || 0) + ' · 金额：' + (item.amount != null ? Number(item.amount).toFixed(2) : '-') + '</div>' +
    '<div class="card-summary">时间：' + escapeHtml(item.trade_time || '') + '</div>' +
    '</li>'
  );
}

async function fetchPaperOverview() {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  meta.textContent = '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/overview');
  const data = await res.json();
  list.innerHTML = renderPaperOverviewCard(data);
  meta.textContent = '已加载总览';
}

async function fetchPaperPositions(options) {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  const opts = options || {};
  const shouldRefresh = opts.refresh !== false;
  meta.textContent = shouldRefresh ? '加载并刷新实时价格中...' : '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/positions?status=open&refresh=' + (shouldRefresh ? 'true' : 'false'));
  const data = await res.json();
  list.innerHTML = (data.items || []).map(renderPaperPositionRow).join('');
  if (!data.count) {
    meta.textContent = '当前持仓：0 条';
    return;
  }
  meta.textContent = '当前持仓：' + (data.count || 0) + ' 条 · 最近刷新：' + new Date().toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' });
}

async function fetchPaperRuns() {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  meta.textContent = '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/runs');
  const data = await res.json();
  list.innerHTML = (data.items || []).map(renderPaperRunRow).join('');
  meta.textContent = '策略批次：' + (data.count || 0) + ' 条';
}

async function fetchPaperTrades() {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  meta.textContent = '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/trades');
  const data = await res.json();
  list.innerHTML = (data.items || []).map(renderPaperTradeRow).join('');
  meta.textContent = '交易流水：' + (data.count || 0) + ' 条';
}

function stopPaperPositionsAutoRefresh() {
  if (paperPositionsAutoRefreshTimer) {
    clearInterval(paperPositionsAutoRefreshTimer);
    paperPositionsAutoRefreshTimer = null;
  }
}

function startPaperPositionsAutoRefresh() {
  stopPaperPositionsAutoRefresh();
  paperPositionsAutoRefreshTimer = setInterval(function () {
    fetchPaperPositions({ refresh: true });
  }, 60000);
}

async function refreshPaperPositions() {
  const meta = document.getElementById('paper-meta');
  meta.textContent = '刷新中...';
  const res = await fetch('/api/v1/paper-trade/positions/refresh', { method: 'POST' });
  const data = await res.json();
  meta.textContent = '刷新完成：已刷新 ' + (data.refreshed_count || 0) + ' 条，失败 ' + (data.failed_count || 0) + ' 条';
  fetchPaperPositions({ refresh: false });
}
