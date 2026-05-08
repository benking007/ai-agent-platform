/**
 * White Pig Page — 白猪系统管理面板
 */

let wpCardPage = 1;
let wpPointsPage = 1;
let wpSearchQuery = '';

async function loadWhitePig() {
  wpCardPage = 1;
  wpPointsPage = 1;
  await loadWPOverview();
  await loadWPCards();
  await loadPointsRecords();
}

// ─── Tabs ────────────────────────────────────────────
function switchWPTab(tab) {
  document.querySelectorAll('.wp-tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.wp-section').forEach(s => s.style.display = 'none');
  document.getElementById(`wp-${tab}`).style.display = 'block';
  document.querySelector(`.wp-tab[data-tab="${tab}"]`).classList.add('active');
}

// ─── Overview ─────────────────────────────────────────
async function loadWPOverview() {
  const el = document.getElementById('wp-overview-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const resp = await fetch('/api/white-pig/overview');
    const d = await resp.json();
    if (d.error) { el.innerHTML = `<p style="color:var(--danger)">⚠ ${d.error}</p>`; return; }

    // 卡片类型分布图
    const typeChart = d.cardTypes.map(t =>
      `<div style="display:flex;align-items:center;gap:8px;margin:4px 0;font-size:13px">
        <span style="min-width:80px;color:var(--text-soft)">${t.typeName}</span>
        <div style="flex:1;height:18px;background:var(--bg-subtle);border-radius:4px;overflow:hidden">
          <div style="height:100%;width:${Math.min(100, t.count / Math.max(...d.cardTypes.map(x => x.count)) * 100)}%;background:var(--accent);border-radius:4px;display:flex;align-items:center;padding-left:6px;font-size:10px;color:#fff;font-weight:600">${t.count}</div>
        </div>
      </div>`).join('');

    // 权限分布
    const permChart = d.permissions.map(p =>
      `<div style="display:flex;align-items:center;gap:8px;margin:4px 0;font-size:13px">
        <span style="min-width:80px;color:var(--text-soft)">${p.levelName}</span>
        <div style="flex:1;height:18px;background:var(--bg-subtle);border-radius:4px;overflow:hidden">
          <div style="height:100%;width:${Math.min(100, p.count / Math.max(...d.permissions.map(x => x.count)) * 100)}%;background:var(--success);border-radius:4px;display:flex;align-items:center;padding-left:6px;font-size:10px;color:#fff;font-weight:600">${p.count}</div>
        </div>
      </div>`).join('');

    el.innerHTML = `
      <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(160px,1fr))">
        <div class="stat-card"><div class="stat-label">总卡数</div><div class="stat-value">${d.totalCards}</div><div class="stat-sub">活跃 ${d.activeCards} · 过期 ${d.expired}</div></div>
        <div class="stat-card"><div class="stat-label">即将过期</div><div class="stat-value" style="color:${d.expiringSoon > 0 ? 'var(--warning)' : 'var(--success)'}">${d.expiringSoon}</div><div class="stat-sub">7天内到期</div></div>
        <div class="stat-card"><div class="stat-label">今日新增</div><div class="stat-value" style="color:${d.todayAdded > 0 ? 'var(--success)' : 'var(--text-muted)'}">${d.todayAdded}</div><div class="stat-sub">新卡</div></div>
        <div class="stat-card"><div class="stat-label">总账号</div><div class="stat-value">${d.totalAccounts}</div><div class="stat-sub">aothuser</div></div>
        <div class="stat-card"><div class="stat-label">积分总额</div><div class="stat-value">${d.totalPoints.toLocaleString()}</div><div class="stat-sub">今日变动 ${d.todayPointsChange > 0 ? '+' : ''}${d.todayPointsChange.toLocaleString()}</div></div>
      </div>
      <div class="dashboard-grid" style="margin-top:12px">
        <div class="card"><h4 class="card-title">📊 卡类型分布</h4>${typeChart}</div>
        <div class="card"><h4 class="card-title">🔑 权限等级分布</h4>${permChart}</div>
      </div>`;
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger)">⚠ 加载失败: ${e.message}</p>`;
  }
}

// ─── Cards ────────────────────────────────────────────
async function loadWPCards(page) {
  if (page) wpCardPage = page;
  const el = document.getElementById('wp-cards-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  const q = document.getElementById('wp-search-input')?.value || wpSearchQuery;
  wpSearchQuery = q;

  try {
    const resp = await fetch(`/api/white-pig/cards/search?page=${wpCardPage}&page_size=15&q=${encodeURIComponent(q)}`);
    const d = await resp.json();
    if (d.error) { el.innerHTML = `<p style="color:var(--danger)">⚠ ${d.error}</p>`; return; }

    let html = '<div class="table-wrap"><table><thead><tr><th>账号 (aothkey)</th><th>关联账号</th><th>绑定IP</th><th>类型</th><th>权限</th><th>状态</th><th>过期时间</th><th>备注</th></tr></thead><tbody>';
    d.cards.forEach(c => {
      const stateBadge = c.state === 0 ? '<span class="badge badge-ok">正常</span>'
        : c.state === 2 ? '<span class="badge badge-error">禁用</span>'
        : c.state === 4 ? '<span class="badge badge-error">已回收</span>'
        : c.state === -1 ? '<span class="badge badge-warn">未激活</span>'
        : c.state === 1 ? '<span class="badge" style="background:var(--accent-soft);color:var(--accent)">关联卡</span>'
        : '<span class="badge badge-warn">被关联卡</span>';
      html += `<tr>
        <td style="font-weight:500;font-family:var(--font-mono);font-size:12px">${c.account}</td>
        <td style="font-size:12px;color:var(--text-soft)">${c.bindacct || '-'}</td>
        <td style="font-size:12px;font-family:var(--font-mono)">${c.ip}</td>
        <td>${c.typeName}</td>
        <td>${c.levelName}</td>
        <td>${stateBadge}</td>
        <td style="font-size:12px;color:var(--text-soft)">${c.expiredate ? new Date(c.expiredate).toLocaleDateString('zh-CN') : '-'}</td>
        <td style="font-size:12px;color:var(--text-muted);max-width:100px;overflow:hidden;text-overflow:ellipsis">${c.memo || '-'}</td>
      </tr>`;
    });
    html += '</tbody></table></div>';

    // Pagination
    if (d.totalPages > 1) {
      html += `<div style="display:flex;align-items:center;gap:8px;margin-top:12px;justify-content:center">`;
      if (wpCardPage > 1) html += `<button class="btn btn-sm" onclick="loadWPCards(${wpCardPage - 1})">上一页</button>`;
      html += `<span style="font-size:12px;color:var(--text-muted)">第 ${d.page}/${d.totalPages} 页 (共 ${d.total} 条)</span>`;
      if (wpCardPage < d.totalPages) html += `<button class="btn btn-sm" onclick="loadWPCards(${wpCardPage + 1})">下一页</button>`;
      html += `</div>`;
    }

    el.innerHTML = html;
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger)">⚠ 加载失败: ${e.message}</p>`;
  }
}

function searchWPCards() {
  wpCardPage = 1;
  loadWPCards(1);
}

// ─── Points Records ───────────────────────────────────
async function loadPointsRecords(page) {
  if (page) wpPointsPage = page;
  const el = document.getElementById('wp-points-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const resp = await fetch(`/api/white-pig/points/records?page=${wpPointsPage}&page_size=20`);
    const d = await resp.json();
    if (d.error) { el.innerHTML = `<p style="color:var(--danger)">⚠ ${d.error}</p>`; return; }

    let html = '<div class="table-wrap"><table><thead><tr><th>ID</th><th>Aothkey</th><th>变动</th><th>备注</th><th>时间</th></tr></thead><tbody>';
    d.records.forEach(r => {
      const color = r.amount > 0 ? 'var(--success)' : r.amount < 0 ? 'var(--danger)' : 'var(--text-muted)';
      html += `<tr>
        <td style="font-size:12px;color:var(--text-muted)">${r.id}</td>
        <td style="font-family:var(--font-mono);font-size:11px">${r.aothkey.slice(0,20)}...</td>
        <td style="font-weight:600;color:${color}">${r.amount > 0 ? '+' : ''}${r.amount.toLocaleString()}</td>
        <td style="font-size:12px;color:var(--text-soft);max-width:150px;overflow:hidden;text-overflow:ellipsis">${r.memo || '-'}</td>
        <td style="font-size:11px;color:var(--text-muted)">${r.time ? new Date(r.time).toLocaleString('zh-CN') : '-'}</td>
      </tr>`;
    });
    html += '</tbody></table></div>';

    if (d.total > d.pageSize) {
      const totalPages = Math.ceil(d.total / d.pageSize);
      html += `<div style="display:flex;align-items:center;gap:8px;margin-top:12px;justify-content:center">`;
      if (wpPointsPage > 1) html += `<button class="btn btn-sm" onclick="loadPointsRecords(${wpPointsPage - 1})">上一页</button>`;
      html += `<span style="font-size:12px;color:var(--text-muted)">第 ${d.page}/${totalPages} 页 (共 ${d.total} 条)</span>`;
      if (wpPointsPage < totalPages) html += `<button class="btn btn-sm" onclick="loadPointsRecords(${wpPointsPage + 1})">下一页</button>`;
      html += `</div>`;
    }

    el.innerHTML = html;
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger)">⚠ 加载失败: ${e.message}</p>`;
  }
}
