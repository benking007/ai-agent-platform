/**
 * Skills Page — 技能清单 + 弹窗预览
 */

let skillsCategory = '';
let skillsAll = [];

async function loadSkills() {
  const el = document.getElementById('skills-page-inner');
  el.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';

  try {
    const resp = await fetch('/api/skills/list');
    const d = await resp.json();

    skillsAll = d.skills || [];

    let html = `
      <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">
        <div class="stat-card"><div class="stat-label">技能总数</div><div class="stat-value">${d.total}</div></div>
        <div class="stat-card"><div class="stat-label">分类数</div><div class="stat-value">${Object.keys(d.categories).length}</div></div>
      </div>`;

    html += `<div class="tabs" style="flex-wrap:wrap">
      <button class="tab ${!skillsCategory ? 'active' : ''}" onclick="filterSkills('')">全部 (${d.total})</button>`;
    Object.entries(d.categories).forEach(([cat, info]) => {
      html += `<button class="tab ${skillsCategory === cat ? 'active' : ''}" onclick="filterSkills('${cat}')">${cat} (${info.count})</button>`;
    });
    html += '</div><div id="skills-list"></div>';
    el.innerHTML = html;
    renderSkills();
  } catch (e) {
    el.innerHTML = `<p style="color:var(--danger);padding:20px">⚠ 加载失败: ${e.message}</p>`;
  }
}

function filterSkills(cat) {
  skillsCategory = cat;
  document.querySelectorAll('.tabs .tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.tabs .tab').forEach((t, i) => {
    const text = t.textContent;
    if (cat === '' && i === 0) t.classList.add('active');
    else if (text.startsWith(cat)) t.classList.add('active');
  });
  renderSkills();
}

function renderSkills() {
  const listEl = document.getElementById('skills-list');
  if (!listEl) return;

  const filtered = skillsCategory
    ? skillsAll.filter(s => s.category === skillsCategory)
    : skillsAll;

  if (!filtered.length) {
    listEl.innerHTML = '<p style="color:var(--text-muted);padding:20px">该分类下无技能</p>';
    return;
  }

  let html = `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:10px">`;
  filtered.forEach(s => {
    html += `
      <div style="background:var(--bg-card);border:1px solid var(--border);border-radius:var(--radius);padding:14px 16px;box-shadow:var(--shadow-sm);cursor:pointer" onclick="openSkillPreview('${s.id}')">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
          <span style="font-weight:600;font-size:14px">📄 ${s.name}</span>
          <span style="font-size:10px;color:var(--text-muted);font-family:var(--font-mono)">${s.id}</span>
        </div>
        ${s.description ? `<p style="font-size:12px;color:var(--text-soft);margin-bottom:6px">${s.description}</p>` : ''}
        <div style="display:flex;gap:6px;align-items:center">
          <span class="badge badge-ok">${s.category}</span>
          <span class="badge" style="background:var(--bg-subtle);color:var(--text-soft)">${s.files} 个文件</span>
          ${s.hasSkillMd ? '<span class="badge" style="background:var(--accent-soft);color:var(--accent)">📕 有文档</span>' : ''}
          <span style="margin-left:auto;font-size:11px;color:var(--text-muted)">点击预览 →</span>
        </div>
      </div>`;
  });
  html += '</div>';
  listEl.innerHTML = html;
}

// ─── Modal Preview ──────────────────────────────────
function openSkillPreview(skillId) {
  const overlay = document.getElementById('skill-modal-overlay');
  const modal = document.getElementById('skill-modal');
  const title = document.getElementById('skill-modal-title');
  const body = document.getElementById('skill-modal-body');

  title.textContent = `📄 ${skillId}`;
  body.innerHTML = '<div class="loading"><span class="spinner"></span>加载中...</div>';
  overlay.style.display = 'block';
  modal.style.display = 'flex';

  fetch(`/api/skills/${skillId}`).then(r => r.json()).then(d => {
    if (d.error) {
      body.innerHTML = `<p style="color:var(--text-muted);padding:20px;text-align:center">${_esc(d.error)}</p>`;
      return;
    }

    let content = d.skillMd || '（无 README/SKILL 文档）';
    const mdHtml = renderMarkdown(content);
    body.innerHTML = `
      <div style="font-size:12px;color:var(--text-muted);margin-bottom:12px;display:flex;gap:12px">
        <span>📁 ${_esc(d.fileCount)} 个文件</span>
        <span>${_esc(d.skillMdFile || '无文档')}</span>
        <span>🏷️ ${_esc(d.category)}</span>
      </div>
      <div class="md-preview">${mdHtml}</div>
    `;
  }).catch(e => {
    body.innerHTML = `<p style="color:var(--danger);padding:20px;text-align:center">⚠ ${e.message}</p>`;
  });
}

function closeSkillModal() {
  document.getElementById('skill-modal-overlay').style.display = 'none';
  document.getElementById('skill-modal').style.display = 'none';
}
