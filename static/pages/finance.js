/**
 * Finance page — fin-data 状态与聚合
 */

async function loadFinance() {
  const healthEl = document.getElementById('finance-health');
  const sourcesEl = document.getElementById('finance-sources');

  healthEl.innerHTML = '<div class="loading"><span class="spinner"></span>检查中...</div>';

  try {
    const resp = await fetch('/api/finance/health');
    const data = await resp.json();

    const statusColor = data.status === 'ok' ? 'var(--success)' : 'var(--danger)';
    healthEl.innerHTML = `
      <div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap">
        <div class="stat-card" style="flex:1;min-width:120px">
          <div class="stat-label">状态</div>
          <div class="stat-value" style="font-size:20px;color:${statusColor}">${data.status === 'ok' ? '🟢 正常' : '🔴 异常'}</div>
        </div>
        <div class="stat-card" style="flex:1;min-width:120px">
          <div class="stat-label">端口</div>
          <div class="stat-value" style="font-size:20px">${data.port}</div>
        </div>
        <div class="stat-card" style="flex:1;min-width:120px">
          <div class="stat-label">延迟</div>
          <div class="stat-value" style="font-size:20px">${data.latencyMs ?? '-'}<span style="font-size:13px;color:var(--text-muted)"> ms</span></div>
        </div>
        <div class="stat-card" style="flex:1;min-width:120px">
          <div class="stat-label">地址</div>
          <div class="stat-value" style="font-size:14px"><code style="font-size:12px">${data.url}</code></div>
        </div>
      </div>
      ${data.error ? `<p style="color:var(--danger);margin-top:8px;font-size:13px">错误: ${data.error}</p>` : ''}
    `;

    // Sources list
    if (data.status === 'ok') {
      try {
        const srcResp = await fetch('/api/finance/indices');
        const srcData = await srcResp.json();
        if (srcData.sources) {
          sourcesEl.innerHTML = '<div class="table-wrap"><table><thead><tr><th>数据源ID</th><th>名称</th><th>描述</th></tr></thead><tbody>' +
            srcData.sources.map(s => `
              <tr>
                <td style="font-family:var(--font-mono);font-size:12px">${s.id || s.source_id || '-'}</td>
                <td style="font-weight:500">${s.name || s.label || '-'}</td>
                <td style="font-size:12px;color:var(--text-soft)">${s.description || s.desc || '-'}</td>
              </tr>
            `).join('') + '</tbody></table></div>';
        } else {
          sourcesEl.innerHTML = '<p style="color:var(--text-muted)">无数据源信息</p>';
        }
      } catch {
        sourcesEl.innerHTML = '<p style="color:var(--text-muted)">数据源接口不可用</p>';
      }
    } else {
      sourcesEl.innerHTML = '<p style="color:var(--text-muted)">fin-data 服务不可达，无法获取数据源列表</p>';
    }

  } catch (e) {
    healthEl.innerHTML = `<div class="loading" style="color:var(--danger)">⚠ 无法连接: ${e.message}</div>`;
  }
}
