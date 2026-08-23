/**
 * Skills Page — 技能清单 + 弹窗预览
 *
 * 数据链路（单源）：loadSkills() 独占 /api/skills/list。
 * React 已挂载 → renderSkillsReact(cache)；否则 skillsRenderNative。
 * 详情弹窗仍走 openSkillPreview（原生 modal）。
 */

let skillsCategory = '';
let skillsAll = [];
let skillsMeta = { total: 0, categories: {} };
let skillsReactEnabled = false;
let _skillsReactSetState = null;
const _skillsReactCache = { data: null, error: null, loading: false };

function setSkillsViewMode(mode) {
  const native = document.getElementById('skills-native-root');
  const host = document.querySelector('#page-skills > .page-container');
  if (mode === 'react') {
    if (native) native.style.display = 'none';
    if (host) {
      host.style.display = '';
      host.style.padding = '0';
      host.style.flex = 'none';
    }
  } else {
    if (native) native.style.display = '';
    if (host) host.style.display = 'none';
  }
}

function renderSkillsReact() {
  if (typeof _skillsReactSetState === 'function') {
    _skillsReactSetState({
      data: _skillsReactCache.data,
      error: _skillsReactCache.error,
      loading: _skillsReactCache.loading,
      category: skillsCategory,
    });
    return true;
  }
  return false;
}

function getSkillsAntdRuntime() {
  try {
    const rt = (window.FD && window.FD.antd) || window.__FD_ANTD || {};
    const React = rt.React || window.React;
    const antd = rt.antd || window.antd;
    if (React && antd && typeof React.createElement === 'function' && React.Component) {
      return { React: React, antd: antd };
    }
  } catch (err) { /* vendor 未就绪 */ }
  return null;
}

function createSkillsPageClass(React, antd) {
  const h = React.createElement;
  const Statistic = antd.Statistic;
  const Card = antd.Card;
  const Badge = antd.Badge;
  const Tag = antd.Tag;
  const Spin = antd.Spin;
  const Empty = antd.Empty;
  const Alert = antd.Alert;
  const Button = antd.Button;
  const Space = antd.Space;
  const Row = antd.Row;
  const Col = antd.Col;

  function SkillsPage(props) {
    React.Component.call(this, props);
    this.state = {
      data: _skillsReactCache.data,
      error: _skillsReactCache.error,
      loading: _skillsReactCache.loading || (!_skillsReactCache.data && !_skillsReactCache.error),
      category: skillsCategory,
    };
  }
  SkillsPage.prototype = Object.create(React.Component.prototype);
  SkillsPage.prototype.constructor = SkillsPage;

  SkillsPage.prototype.componentDidMount = function () {
    const self = this;
    _skillsReactSetState = function (next) { self.setState(next); };
    if (window.FD) window.FD.renderSkillsReact = renderSkillsReact;
    setSkillsViewMode('react');
    if (_skillsReactCache.data || _skillsReactCache.error) {
      this.setState({
        data: _skillsReactCache.data,
        error: _skillsReactCache.error,
        loading: false,
        category: skillsCategory,
      });
    }
  };

  SkillsPage.prototype.componentWillUnmount = function () {
    if (_skillsReactSetState) _skillsReactSetState = null;
    setSkillsViewMode('native');
  };

  SkillsPage.prototype.render = function () {
    const error = this.state.error;
    const loading = this.state.loading;
    const data = this.state.data || {};
    const list = Array.isArray(data.skills) ? data.skills : skillsAll;
    const categories = data.categories || {};
    const cat = this.state.category || '';
    const filtered = cat ? list.filter(function (s) { return s.category === cat; }) : list;

    if (loading && !this.state.data && !error) {
      return h('div', { style: { minHeight: 200, display: 'flex', alignItems: 'center', justifyContent: 'center' } },
        h(Spin, { tip: '加载技能…' }, h('div', { style: { minHeight: 80 } }))
      );
    }

    if (error && !this.state.data) {
      return h(Alert, {
        type: 'error',
        showIcon: true,
        message: '技能加载失败',
        description: String((error && error.message) || error || '未知错误'),
      });
    }

    const catEntries = Object.keys(categories).map(function (key) {
      const info = categories[key] || {};
      return [key, info.count != null ? info.count : 0];
    });

    return h('div', { className: 'fd-skills-react' },
      h('div', { className: 'page-header' }, h('h3', null, '🧩 技能清单')),
      error ? h(Alert, {
        type: 'warning',
        showIcon: true,
        message: '最近一次刷新失败，展示缓存数据',
        description: String((error && error.message) || error),
        style: { marginBottom: 16 },
      }) : null,
      h(Row, { gutter: [16, 16] },
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' }, h(Statistic, { title: '技能总数', value: data.total != null ? data.total : list.length }))
        ),
        h(Col, { xs: 12, sm: 8 },
          h(Card, { size: 'small' }, h(Statistic, { title: '分类数', value: Object.keys(categories).length }))
        )
      ),
      h(Space, { wrap: true, style: { marginTop: 16, marginBottom: 12 } },
        h(Button, {
          size: 'small',
          type: !cat ? 'primary' : 'default',
          onClick: function () { filterSkills(''); },
        }, '全部 (' + (data.total != null ? data.total : list.length) + ')'),
        catEntries.map(function (pair) {
          return h(Button, {
            key: pair[0],
            size: 'small',
            type: cat === pair[0] ? 'primary' : 'default',
            onClick: function () { filterSkills(pair[0]); },
          }, pair[0] + ' (' + pair[1] + ')');
        })
      ),
      filtered.length
        ? h('div', {
          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))', gap: 10 },
        }, filtered.map(function (s) {
          return h(Card, {
            key: s.id,
            size: 'small',
            hoverable: true,
            onClick: function () { openSkillPreview(s.id); },
            style: { cursor: 'pointer' },
          },
            h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 } },
              h('span', { style: { fontWeight: 600, fontSize: 14 } }, '📄 ' + (s.name || s.id)),
              h('span', { style: { fontSize: 10, color: 'rgba(0,0,0,0.45)', fontFamily: 'var(--font-mono)' } }, s.id)
            ),
            s.description ? h('p', { style: { fontSize: 12, color: 'rgba(0,0,0,0.65)', marginBottom: 8 } }, s.description) : null,
            h(Space, { size: 6, wrap: true },
              h(Tag, { color: 'success' }, s.category || '—'),
              h(Tag, null, (s.files != null ? s.files : 0) + ' 个文件'),
              s.hasSkillMd ? h(Tag, { color: 'processing' }, '有文档') : null,
              h(Badge, { status: 'default', text: '点击预览' })
            )
          );
        }))
        : h(Empty, { description: '该分类下无技能', image: Empty.PRESENTED_IMAGE_SIMPLE })
    );
  };

  return SkillsPage;
}

function tryRegisterSkillsReactPage() {
  const reg = window.FD && window.FD.registerReactPage;
  if (typeof reg !== 'function') return false;
  if (skillsReactEnabled) return true;
  const rt = getSkillsAntdRuntime();
  if (!rt) return false;
  try {
    const SkillsPage = createSkillsPageClass(rt.React, rt.antd);
    reg('skills', SkillsPage);
    if (window.FD) window.FD.renderSkillsReact = renderSkillsReact;
    skillsReactEnabled = true;
    return true;
  } catch (err) {
    skillsReactEnabled = false;
    if (window.console) console.warn('[skills] registerReactPage 失败，回退原生', err);
    return false;
  }
}

(function bootSkillsReact() {
  if (tryRegisterSkillsReactPage()) return;
  let tries = 20;
  const timer = setInterval(function () {
    tries -= 1;
    if (tryRegisterSkillsReactPage() || tries <= 0) clearInterval(timer);
  }, 300);
})();

function skillsRenderNative(d) {
  const el = document.getElementById('skills-page-inner');
  if (!el) return;
  let html = `
      <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr))">
        <div class="stat-card"><div class="stat-label">技能总数</div><div class="stat-value">${d.total}</div></div>
        <div class="stat-card"><div class="stat-label">分类数</div><div class="stat-value">${Object.keys(d.categories || {}).length}</div></div>
      </div>`;

  html += `<div class="tabs" style="flex-wrap:wrap">
      <button class="tab ${!skillsCategory ? 'active' : ''}" onclick="filterSkills('')">全部 (${d.total})</button>`;
  Object.entries(d.categories || {}).forEach(([cat, info]) => {
    html += `<button class="tab ${skillsCategory === cat ? 'active' : ''}" onclick="filterSkills('${cat}')">${cat} (${info.count})</button>`;
  });
  html += '</div><div id="skills-list"></div>';
  el.innerHTML = html;
  renderSkills();
}

async function loadSkills() {
  const el = document.getElementById('skills-page-inner');
  if (el && !(skillsReactEnabled && _skillsReactSetState)) {
    el.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  } else {
    _skillsReactCache.loading = true;
    renderSkillsReact();
  }

  try {
    const resp = await fetch('/api/skills/list');
    const d = await resp.json();
    skillsAll = d.skills || [];
    skillsMeta = { total: d.total, categories: d.categories || {} };
    _skillsReactCache.data = d;
    _skillsReactCache.error = null;
    _skillsReactCache.loading = false;
    if (skillsReactEnabled && renderSkillsReact()) {
      setSkillsViewMode('react');
      return;
    }
    setSkillsViewMode('native');
    skillsRenderNative(d);
  } catch (e) {
    _skillsReactCache.error = e;
    _skillsReactCache.loading = false;
    if (skillsReactEnabled && renderSkillsReact()) {
      setSkillsViewMode('react');
      return;
    }
    setSkillsViewMode('native');
    if (el) el.innerHTML = `<p style="color:var(--danger);padding:20px">⚠ 加载失败: ${e.message}</p>`;
  }
}

function filterSkills(cat) {
  skillsCategory = cat;
  if (skillsReactEnabled && renderSkillsReact()) {
    setSkillsViewMode('react');
    return;
  }
  document.querySelectorAll('#skills-page-inner .tabs .tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('#skills-page-inner .tabs .tab').forEach((t, i) => {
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
  if (!overlay || !modal || !title || !body) return;

  title.textContent = `📄 ${skillId}`;
  body.innerHTML = '<div class="loading"><span class="spinner"></span></div>';
  overlay.style.display = 'block';
  modal.style.display = 'flex';

  fetch(`/api/skills/${skillId}`).then(r => r.json()).then(d => {
    if (d.error) {
      body.innerHTML = `<p style="color:var(--text-muted);padding:20px;text-align:center">${_esc(d.error)}</p>`;
      return;
    }

    let content = d.skillMd || '（无 README/SKILL 文档）';
    const mdHtml = typeof renderMarkdown === 'function' ? renderMarkdown(content) : _esc(content);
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
  const overlay = document.getElementById('skill-modal-overlay');
  const modal = document.getElementById('skill-modal');
  if (overlay) overlay.style.display = 'none';
  if (modal) modal.style.display = 'none';
}
