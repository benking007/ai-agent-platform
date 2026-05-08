/**
 * System Page — 系统状态 + 审计日志
 */

async function loadSystem() {
  const el = document.getElementById('system-page-inner');
  el.innerHTML = `
    <div class="tabs">
      <button class="tab sys-tab active" data-tab="status" onclick="switchSysTab('status')">⚙️ 系统状态</button>
      <button class="tab sys-tab" data-tab="audit" onclick="switchSysTab('audit')">📝 审计日志</button>
    </div>
    <div id="sys-status" class="sys-section" style="display:block"><div class="loading"><span class="spinner"></span>加载中...</div></div>
    <div id="sys-audit" class="sys-section" style="display:none"><div class="loading"><span class="spinner"></span>加载中...</div></div>
  `;
  loadSysStatus();
}

function switchSysTab(tab) {
  document.querySelectorAll('.sys-tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.sys-section').forEach(s => s.style.display = 'none');
  document.getElementById(`sys-${tab}`).style.display = 'block';
  document.querySelector(`.sys-tab[data-tab="${tab}"]`).classList.add('active');
  if (tab === 'status') loadSysStatus();
  if (tab === 'audit') loadAuditLog();
}

async function loadSysStatus() {
  const el = document.getElementById('sys-status');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const [pluginsResp, servicesResp, resourcesResp] = await Promise.all([
      fetch('/api/system/plugins'),
      fetch('/api/system/services'),
      fetch('/api/system/resources'),
    ]);
    const plugins = await pluginsResp.json();
    const services = await servicesResp.json();
    const resources = await resourcesResp.json();

    let html = '';

    // ── 服务状态卡片 ──
    const svc = services.services || {};
    if (Object.keys(svc).length) {
      html += '<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin-bottom:12px">';
      for (const [name, s] of Object.entries(svc)) {
        const icon = s.active ? '🟢' : '🔴';
        const memStr = s.memMb > 0 ? `${s.memMb} MB` : '';
        html += `<div class="stat-card">
          <div class="stat-label">${icon} ${name}</div>
          <div class="stat-value" style="font-size:16px">${s.active ? '运行中' : '已停止'}</div>
          <div class="stat-sub">PID ${s.pid || '—'} · ${memStr || '—'}${s.port ? ' · 端口 :'+s.port : ''}</div>
        </div>`;
      }
      html += '</div>';
    }

    // ── 系统资源 ──
    html += '<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(160px,1fr))">';
    if (resources.loadAvg) {
      html += `<div class="stat-card"><div class="stat-label">系统负载</div><div class="stat-value" style="font-size:18px">${resources.loadAvg[0]}</div><div class="stat-sub">1min</div></div>`;
    }
    if (resources.memory) {
      const memPct = resources.memory.usedPercent;
      html += `<div class="stat-card"><div class="stat-label">内存</div><div class="stat-value" style="font-size:18px;color:${memPct > 80 ? 'var(--danger)' : memPct > 60 ? 'var(--warning)' : 'var(--text)'}">${memPct}%</div><div class="stat-sub">${(resources.memory.used/1024).toFixed(1)} / ${(resources.memory.total/1024).toFixed(1)} GB</div></div>`;
    }
    if (resources.disk) {
      const diskPct = resources.disk.usedPercent;
      html += `<div class="stat-card"><div class="stat-label">磁盘</div><div class="stat-value" style="font-size:18px;color:${diskPct > 80 ? 'var(--danger)' : diskPct > 60 ? 'var(--warning)' : 'var(--text)'}">${diskPct}%</div><div class="stat-sub">${resources.disk.freeGb} GB 可用</div></div>`;
    }
    if (resources.uptime) {
      html += `<div class="stat-card"><div class="stat-label">运行时间</div><div class="stat-value" style="font-size:18px">${resources.uptime}</div><div class="stat-sub">${resources.processCount || '-'} 进程</div></div>`;
    }
    html += '</div>';

    // ── 端口 ──
    if (resources.listeningPorts?.length) {
      html += `<div class="card" style="margin-top:8px"><h4 class="card-title">🔌 监听端口</h4><div style="display:flex;gap:8px;flex-wrap:wrap">`;
      const portLabels = { 8000: 'fin-data', 8001: '面板', 22: 'SSH', 80: 'HTTP', 443: 'HTTPS' };
      resources.listeningPorts.forEach(p => {
        html += `<span style="background:var(--bg-subtle);padding:4px 10px;border-radius:var(--radius-sm);font-size:13px;font-family:var(--font-mono)">:${p}${portLabels[p] ? ` <span style="color:var(--text-muted);font-size:11px">(${portLabels[p]})</span>` : ''}</span>`;
      });
      html += '</div></div>';
    }

    // ── 插件列表 ──
    html += `<div class="card" style="margin-top:8px"><h4 class="card-title">🧩 插件 (${plugins.total || 0})</h4><div class="table-wrap"><table><thead><tr><th>名称</th><th>版本</th><th>类型</th><th>文件</th><th>端口</th><th>服务状态</th></tr></thead><tbody>`;
    (plugins.plugins || []).forEach(p => {
      let svcBadge = '';
      if (p.service) {
        svcBadge = p.service.active
          ? `<span class="badge badge-ok">🟢 运行</span>`
          : `<span class="badge badge-err">🔴 停止</span>`;
        if (p.service.memMb > 0) svcBadge += ` <span style="font-size:10px;color:var(--text-muted)">${p.service.memMb}MB</span>`;
      } else {
        svcBadge = '<span style="color:var(--text-muted);font-size:11px">—</span>';
      }
      html += `<tr>
        <td><span style="font-weight:500">${p.name}</span><br><span style="color:var(--text-muted);font-size:11px">${p.description || p.id}</span></td>
        <td style="font-size:12px;color:var(--text-soft)">${p.version}</td>
        <td>${p.language === 'Python' ? '🐍 Python' : '📦 ' + p.language}</td>
        <td style="font-size:12px;color:var(--text-muted)">${p.fileCount}</td>
        <td style="font-family:var(--font-mono);font-size:12px">${p.port ? ':' + p.port : '—'}</td>
        <td>${svcBadge}</td>
      </tr>`;
    });
    html += '</tbody></table></div></div>';

    el.innerHTML = html;
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger);padding:20px">⚠ 加载失败: ${e.message}</p>`;
  }
}

async function loadAuditLog() {
  const el = document.getElementById('sys-audit');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const resp = await fetch('/api/audit/log?limit=50');
    const d = await resp.json();
    if (!d.logs?.length) {
      el.innerHTML = '<div class="card"><p style="color:var(--text-muted);text-align:center;padding:20px">暂无审计日志</p></div>';
      return;
    }

    // SECURITY: audit `detail` is operator-controlled via request URLs, so a
    // P0 stored XSS used to be: send `GET /api/anything?x=<img onerror=...>`,
    // wait for the dashboard operator to open this tab, payload runs in
    // their browser. Build the table with DOM nodes (textContent) instead of
    // innerHTML concatenation.
    const card = dash.el('div', { class: 'card' });
    card.appendChild(dash.el('h4', { class: 'card-title', text: `📝 审计日志 (最近 ${d.logs.length} 条)` }));
    const wrap = dash.el('div', { class: 'table-wrap' });
    const table = dash.el('table');
    const thead = dash.el('thead');
    const headerRow = dash.el('tr');
    ['时间', '操作', '客户端', '详情'].forEach(h => headerRow.appendChild(dash.el('th', { text: h })));
    thead.appendChild(headerRow);
    table.appendChild(thead);
    const tbody = dash.el('tbody');
    d.logs.forEach(l => {
      const tr = dash.el('tr');
      tr.appendChild(dash.el('td', {
        style: { fontSize: '11px', color: 'var(--text-muted)', whiteSpace: 'nowrap' },
        text: l.ts ? new Date(l.ts).toLocaleString('zh-CN') : '-',
      }));
      tr.appendChild(dash.el('td', { style: { fontWeight: '500' }, text: l.action || '-' }));
      tr.appendChild(dash.el('td', {
        style: { fontSize: '11px', color: 'var(--text-muted)', whiteSpace: 'nowrap' },
        text: l.addr || '-',
      }));
      tr.appendChild(dash.el('td', {
        style: { fontSize: '12px', color: 'var(--text-soft)', maxWidth: '300px', overflow: 'hidden', textOverflow: 'ellipsis' },
        text: l.detail || l.source || '-',
      }));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    card.appendChild(wrap);
    el.replaceChildren(card);
  } catch (e) {
    el.replaceChildren(dash.el('p', { style: { color: 'var(--danger)', padding: '20px' }, text: `⚠ 加载失败: ${e.message}` }));
  }
}
