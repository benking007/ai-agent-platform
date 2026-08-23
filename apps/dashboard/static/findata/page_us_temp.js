/**
 * fin-data 美股温度页（前端骨架）
 *
 * 数据来自 /api/v1/composite/us-temperature/snapshot。
 */
(function () {
  var FD = window.FD;
  if (!FD) return;

  var $ = FD.$, el = FD.el, api = FD.api;
  var formatTime = FD.formatTime;

  var ACTIVE_INDEX = 'SPX';
  var LOAD_SEQ = 0;
  var LAST_SNAPSHOT = null;
  var LAST_SNAPSHOTS = [];

  var BAND_DEFS = [
    { min: 0, max: 20, text: '0-20', key: 'very-cold', label: '极冷', color: '#1d4ed8' },
    { min: 21, max: 40, text: '21-40', key: 'cold', label: '偏冷', color: '#38bdf8' },
    { min: 41, max: 60, text: '41-60', key: 'neutral', label: '中性', color: '#64748b' },
    { min: 61, max: 80, text: '61-80', key: 'warm', label: '偏热', color: '#f97316' },
    { min: 81, max: 100, text: '81-100', key: 'hot', label: '过热', color: '#dc2626' },
  ];
  var UNAVAILABLE_BAND = { key: 'unavailable', label: '不可用', color: '#94a3b8' };

  function init() {
    ensureStyles();
    bindControls();
    renderPage();
  }

  function bindControls() {
    var downloadBtn = ensureDownloadButton();
    if (downloadBtn && !downloadBtn.dataset.bound) {
      downloadBtn.addEventListener('click', downloadAsHTML);
      downloadBtn.dataset.bound = '1';
    }
    updateDownloadButton();

    var root = $('us-temp-root');
    if (root && !root.dataset.bound) {
      root.addEventListener('click', function (event) {
        var target = event.target;
        if (!target || typeof target.closest !== 'function') return;
        var btn = target.closest('[data-us-temp-index]');
        if (!btn) return;
        ACTIVE_INDEX = btn.dataset.usTempIndex || 'SPX';
        renderPage();
      });
      root.dataset.bound = '1';
    }

    var refreshBtn = $('us-temp-refresh-btn');
    if (refreshBtn && !refreshBtn.dataset.bound) {
      refreshBtn.addEventListener('click', renderPage);
      refreshBtn.dataset.bound = '1';
    }
  }

  function ensureDownloadButton() {
    var existing = $('us-temp-download-btn');
    if (existing) return existing;

    var refreshBtn = $('us-temp-refresh-btn');
    if (!refreshBtn || !refreshBtn.parentNode) return null;

    var button = document.createElement('button');
    button.id = 'us-temp-download-btn';
    button.type = 'button';
    button.className = 'btn btn-outline btn-sm';
    button.textContent = '📥 下载 HTML';
    button.disabled = true;
    refreshBtn.parentNode.insertBefore(button, refreshBtn);
    return button;
  }

  function hasExportSnapshots() {
    var seen = {};
    if (LAST_SNAPSHOT && LAST_SNAPSHOT.index) seen[LAST_SNAPSHOT.index] = true;
    (LAST_SNAPSHOTS || []).forEach(function (snapshot) {
      if (snapshot && snapshot.index) seen[snapshot.index] = true;
    });
    return !!(seen.SPX && seen.NDX);
  }

  function updateDownloadButton() {
    var button = $('us-temp-download-btn');
    if (!button) return;
    button.disabled = !hasExportSnapshots();
    button.title = hasExportSnapshots() ? '下载SPX/NDX美股温度离线快照' : 'SPX/NDX快照均加载完成后可下载';
  }

  async function loadSnapshot(index) {
    var data = await api('composite/us-temperature/snapshot?index=' + encodeURIComponent(index), {
      timeoutMs: 25000,
    });
    return normalizeSnapshot(data, index);
  }

  async function renderPage() {
    var root = $('us-temp-root');
    if (!root) return;

    var requestedIndex = ACTIVE_INDEX;
    var seq = ++LOAD_SEQ;
    renderLoading(root, requestedIndex);

    try {
      var results = await Promise.allSettled(['SPX', 'NDX'].map(loadSnapshot));
      if (seq !== LOAD_SEQ) return;
      var snapshots = results.filter(function (item) {
        return item.status === 'fulfilled';
      }).map(function (item) {
        return item.value;
      });
      if (!snapshots.length) {
        throw results[0] && results[0].reason ? results[0].reason : new Error('温度快照不可用');
      }
      var snapshot = snapshots.find(function (item) { return item.index === requestedIndex; }) || snapshots[0];
      ACTIVE_INDEX = snapshot.index;
      LAST_SNAPSHOT = snapshot;
      LAST_SNAPSHOTS = snapshots;
      renderSnapshot(root, snapshot, snapshots);
    } catch (err) {
      if (seq !== LOAD_SEQ) return;
      renderError(root, requestedIndex, err);
    }
  }

  function renderSnapshot(root, snapshot, snapshots) {
    var band = snapshot.zone || getTemperatureBand(snapshot.score);
    var change = Number.isFinite(snapshot.previousScore) ? roundScore(snapshot.score - snapshot.previousScore) : null;
    var changeText = change == null ? '准实时快照' : (change > 0 ? '+' : '') + change + ' 较前一交易日';
    var meta = $('us-temp-meta');
    if (meta) {
      meta.textContent = snapshot.asOfDate + ' · 质量' + snapshot.qualityGrade + ' · ' + snapshot.methodVersion;
    }

    root.innerHTML = '';
    root.append(
      renderOverview(snapshots || [snapshot], snapshot.index),
      renderHero(snapshot, band, change, changeText),
      renderMetricGrid(snapshot),
      renderFactorGrid(snapshot.factors),
      renderSentiment(snapshot),
      renderHistory(snapshot),
      renderMethodology(snapshot),
    );
    updateDownloadButton();
  }

  function renderLoading(root, index) {
    var meta = $('us-temp-meta');
    if (meta) meta.textContent = index + ' · 加载中';
    updateDownloadButton();
    root.innerHTML = '';
    root.append(el('div', { className: 'card us-temp-loading' },
      renderIndexSwitch(index),
      el('div', { className: 'text-muted' }, '正在加载真实温度快照...'),
    ));
  }

  function renderError(root, index, err) {
    var meta = $('us-temp-meta');
    if (meta) meta.textContent = index + ' · 加载失败';
    updateDownloadButton();
    root.innerHTML = '';
    root.append(el('div', { className: 'card us-temp-error' },
      renderIndexSwitch(index),
      el('div', { className: 'text-down us-temp-error-title' }, '温度快照加载失败'),
      el('div', { className: 'text-muted' }, (err && err.message) ? err.message : '请稍后重试'),
    ));
    if (LAST_SNAPSHOT && LAST_SNAPSHOT.index === index) {
      root.append(renderSource(Object.assign({}, LAST_SNAPSHOT, { retrievalMode: 'db_cache' })));
    }
  }

  async function downloadAsHTML() {
    if (!LAST_SNAPSHOT) {
      window.alert('温度快照尚未加载完成，请稍后再下载。');
      return;
    }

    var button = $('us-temp-download-btn');
    var originalText = button ? button.textContent : '';
    try {
      if (button) {
        button.disabled = true;
        button.textContent = '生成中...';
      }
      var snapshots = await getExportSnapshots();
      var snapshot = snapshots.find(function (item) { return item.index === ACTIVE_INDEX; })
        || snapshots.find(function (item) { return item.index === LAST_SNAPSHOT.index; })
        || snapshots[0];
      var html = buildOfflineHTML(cloneForExport(snapshot), snapshots.map(cloneForExport));
      var blob = new Blob([html], { type: 'text/html;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var link = document.createElement('a');
      link.href = url;
      link.download = getDownloadFileName(snapshot);
      link.rel = 'noopener';
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(function () {
        URL.revokeObjectURL(url);
      }, 1000);
    } catch (err) {
      window.alert('离线快照生成失败：' + ((err && err.message) ? err.message : '请稍后重试'));
    } finally {
      if (button) button.textContent = originalText || '📥 下载 HTML';
      updateDownloadButton();
    }
  }

  async function getExportSnapshots() {
    var byIndex = {};
    (LAST_SNAPSHOTS || []).forEach(function (snapshot) {
      if (snapshot && snapshot.index) byIndex[snapshot.index] = snapshot;
    });
    if (LAST_SNAPSHOT && LAST_SNAPSHOT.index) byIndex[LAST_SNAPSHOT.index] = LAST_SNAPSHOT;

    var missing = ['SPX', 'NDX'].filter(function (index) {
      return !byIndex[index];
    });
    if (missing.length) {
      var loaded = await Promise.all(missing.map(loadSnapshot));
      loaded.forEach(function (snapshot) {
        if (snapshot && snapshot.index) byIndex[snapshot.index] = snapshot;
      });
    }

    var snapshots = ['SPX', 'NDX'].map(function (index) {
      return byIndex[index];
    }).filter(Boolean);
    if (snapshots.length !== 2) throw new Error('SPX/NDX快照未全部加载');

    LAST_SNAPSHOTS = snapshots;
    LAST_SNAPSHOT = snapshots.find(function (item) { return item.index === ACTIVE_INDEX; }) || LAST_SNAPSHOT || snapshots[0];
    return snapshots;
  }

  function buildOfflineHTML(snapshot, snapshots) {
    var exportedAt = new Date().toISOString();
    var title = '美股温度 ' + snapshot.index + ' ' + getSnapshotDate(snapshot);
    var html = snapshots.map(function (item) {
      return buildOfflineSnapshotMarkup(item, snapshots, snapshot.index);
    }).join('\n');
    var snapshotData = serializeForInlineScript({
      snapshot: snapshot,
      snapshots: snapshots,
      exportedAt: exportedAt,
    });

    return [
      '<!DOCTYPE html>',
      '<html lang="zh-CN" data-theme="light">',
      '<head>',
      '<meta charset="UTF-8">',
      '<meta name="viewport" content="width=device-width, initial-scale=1">',
      '<title>' + escapeHtml(title) + '</title>',
      '<style>' + getOfflineStyles() + '</style>',
      '</head>',
      '<body class="fd-scope">',
      '<main class="us-temp-export-page">',
      '<header class="us-temp-export-header">',
      '<div class="us-temp-export-title">',
      '<h1 data-us-temp-title>' + escapeHtml(title) + '</h1>',
      '<p data-us-temp-subtitle>' + escapeHtml(snapshot.name) + ' · 数据日期 ' + escapeHtml(snapshot.asOfDate) + ' · 质量' + escapeHtml(snapshot.qualityGrade) + '</p>',
      '</div>',
      '<div class="us-temp-export-actions">',
      '<div class="us-temp-export-meta">',
      '<span class="badge" data-us-temp-method>' + escapeHtml(snapshot.methodVersion) + '</span>',
      '<span class="badge" data-us-temp-quality>' + escapeHtml('质量' + snapshot.qualityGrade + ' · ' + formatRetrievalMode(snapshot.retrievalMode)) + '</span>',
      '</div>',
      '<div class="us-temp-export-tabs" role="tablist" aria-label="指数切换">' +
        (snapshots && snapshots.length ? snapshots.map(function (s) {
          var active = s.index === snapshot.index ? ' us-temp-tab-active' : '';
          var selected = s.index === snapshot.index ? 'true' : 'false';
          return '<button type="button" class="us-temp-tab' + active + '" data-us-temp-tab="' + escapeHtml(s.index) + '" role="tab" aria-selected="' + selected + '">' + escapeHtml(s.index) + ' · ' + escapeHtml(s.name || s.index) + '</button>';
        }).join('') : '') +
      '</div>',
      '</div>',
      '</header>',
      html,
      '<footer class="us-temp-export-note">',
      '<div>离线快照生成于 ' + escapeHtml(formatExportTime(exportedAt)) + '，所有展示数据已内嵌在本文件中。</div>',
      '<div>数据仅用于市场展示和复盘，不构成投资建议。</div>',
      '</footer>',
      '<script type="application/json" id="us-temp-snapshot-data">' + snapshotData + '<' + '/script>',
      '<' + 'script>',
      '(function(){',
      '  var el=document.getElementById("us-temp-snapshot-data");',
      '  if(!el)return;',
      '  var data; try{data=JSON.parse(el.textContent)}catch(e){return}',
      '  var snapshots=Array.isArray(data.snapshots)?data.snapshots:[];',
      '  var byIndex={};',
      '  snapshots.forEach(function(snapshot){if(snapshot&&snapshot.index)byIndex[snapshot.index]=snapshot});',
      '  function switchIdx(index){',
      '    var next=byIndex[index];',
      '    if(!next)return;',
      '    data.snapshot=next;',
      '    document.title="美股温度 "+next.index+" "+getSnapshotDate(next);',
      '    setText("[data-us-temp-title]",document.title);',
      '    setText("[data-us-temp-subtitle]",(next.name||next.index)+" · 数据日期 "+(next.asOfDate||"--")+" · 质量"+(next.qualityGrade||"--"));',
      '    setText("[data-us-temp-method]",next.methodVersion||"--");',
      '    setText("[data-us-temp-quality]","质量"+(next.qualityGrade||"--")+" · "+formatRetrievalMode(next.retrievalMode));',
      '    document.querySelectorAll("[data-us-temp-tab]").forEach(function(btn){',
      '      var active=btn.getAttribute("data-us-temp-tab")===next.index;',
      '      btn.classList.toggle("us-temp-tab-active",active);',
      '      btn.setAttribute("aria-selected",active?"true":"false");',
      '    });',
      '    document.querySelectorAll("[data-us-temp-export-index]").forEach(function(section){',
      '      section.hidden=section.getAttribute("data-us-temp-export-index")!==next.index;',
      '    });',
      '  }',
      '  function setText(selector,value){var node=document.querySelector(selector);if(node)node.textContent=value}',
      '  function formatRetrievalMode(mode){return mode==="db_cache"?"数据库缓存":(mode==="stale_fallback"?"过期降级":"实时获取")}',
      '  function getSnapshotDate(snapshot){',
      '    var raw=snapshot&&snapshot.asOfDate?String(snapshot.asOfDate):"";',
      '    var match=raw.match(/\\d{4}-\\d{2}-\\d{2}/);',
      '    return match?match[0]:new Date().toISOString().slice(0,10);',
      '  }',
      '  window.switchIdx=switchIdx;',
      '  document.addEventListener("click",function(event){',
      '    var target=event.target&&event.target.closest?event.target.closest("[data-us-temp-tab],[data-us-temp-index]"):null;',
      '    if(!target)return;',
      '    event.preventDefault();',
      '    switchIdx(target.getAttribute("data-us-temp-tab")||target.getAttribute("data-us-temp-index"));',
      '  });',
      '  switchIdx((data.snapshot&&data.snapshot.index)||(snapshots[0]&&snapshots[0].index));',
      '})();',
      '<' + '/script>',
      '</main>',
      '</body>',
      '</html>',
    ].join('\n');
  }

  function buildOfflineSnapshotMarkup(snapshot, snapshots, activeIndex) {
    var band = snapshot.zone || getTemperatureBand(snapshot.score);
    var change = Number.isFinite(snapshot.previousScore) ? roundScore(snapshot.score - snapshot.previousScore) : null;
    var changeText = change == null ? '准实时快照' : (change > 0 ? '+' : '') + change + ' 较前一交易日';
    var container = document.createElement('section');
    container.className = 'us-temp-export-content';
    container.setAttribute('data-us-temp-export-index', snapshot.index);
    if (snapshot.index !== activeIndex) container.hidden = true;
    container.append(
      renderOverview(snapshots || [snapshot], snapshot.index),
      renderHero(snapshot, band, change, changeText),
      renderMetricGrid(snapshot),
      renderFactorGrid(snapshot.factors),
      renderSentiment(snapshot),
      renderHistory(snapshot),
      renderMethodology(snapshot),
    );
    return container.outerHTML;
  }

  function getOfflineStyles() {
    var componentStyle = document.getElementById('fd-us-temp-style');
    return [
      ':root{--bg-app:#F5F5F5;--bg-card:#FFFFFF;--bg-subtle:#FAFAFA;--bg-hover:#F5F5F5;--text:rgba(0,0,0,0.88);--text-soft:rgba(0,0,0,0.65);--text-muted:rgba(0,0,0,0.45);--accent:#1677FF;--accent-hover:#4096FF;--accent-soft:rgba(22,119,255,0.10);--success:#52C41A;--warning:#FAAD14;--danger:#FF4D4F;--rise:#F5222D;--fall:#389E0D;--border:#D9D9D9;--border-soft:#F0F0F0;--shadow-sm:0 1px 2px 0 rgba(0,0,0,0.03),0 1px 6px -1px rgba(0,0,0,0.02),0 2px 4px 0 rgba(0,0,0,0.02);--shadow:0 6px 16px 0 rgba(0,0,0,0.08),0 3px 6px -4px rgba(0,0,0,0.12),0 9px 28px 8px rgba(0,0,0,0.05);--radius-sm:6px;--radius:8px;--font-sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans",sans-serif;--font-serif:"Iowan Old Style","Apple Garamond","Baskerville","Times New Roman",Georgia,"Songti SC","Noto Serif SC",serif}',
      '*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}',
      'html{font-size:16px;-webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale}',
      'body.fd-scope{min-height:100vh;background:var(--bg-app);color:var(--text);font-family:var(--font-sans);font-size:14px;line-height:1.55}',
      'button{font:inherit;border:0;background:none;color:inherit}',
      '.fd-scope .us-temp-export-page{max-width:1180px;margin:0 auto;padding:24px 18px 38px}',
      '.fd-scope .us-temp-export-header{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;margin-bottom:16px;padding-bottom:14px;border-bottom:1px solid var(--border)}',
      '.fd-scope .us-temp-export-title{min-width:0}',
      '.fd-scope .us-temp-export-title h1{font-family:var(--font-serif);font-size:28px;font-weight:650;line-height:1.15;letter-spacing:0;color:var(--text)}',
      '.fd-scope .us-temp-export-title p{margin-top:6px;color:var(--text-muted);font-size:13px}',
      '.fd-scope .us-temp-export-actions{display:flex;flex-direction:column;gap:10px;align-items:flex-end;flex:0 0 auto}',
      '.fd-scope .us-temp-export-meta{display:flex;gap:8px;align-items:center;justify-content:flex-end;flex-wrap:wrap}',
      '.fd-scope .us-temp-export-tabs{display:inline-flex;align-items:center;gap:3px;padding:3px;border:1px solid var(--border);border-radius:999px;background:var(--bg-subtle)}',
      '.fd-scope .us-temp-tab{min-width:112px;padding:6px 12px;border-radius:999px;color:var(--text-soft);font-size:12px;font-weight:700;cursor:pointer;transition:background .15s,color .15s,box-shadow .15s}',
      '.fd-scope .us-temp-tab:hover{background:var(--bg-hover);color:var(--text)}',
      '.fd-scope .us-temp-tab-active,.fd-scope .us-temp-tab[aria-selected="true"]{background:var(--accent);color:#fff;box-shadow:var(--shadow-sm)}',
      '.fd-scope .us-temp-tab-active:hover{background:var(--accent-hover);color:#fff}',
      '.fd-scope [hidden]{display:none!important}',
      '.fd-scope .us-temp-export-content{display:flex;flex-direction:column;gap:0}',
      '.fd-scope .us-temp-export-note{display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-top:18px;padding-top:14px;border-top:1px solid var(--border);color:var(--text-muted);font-size:12px;line-height:1.7}',
      '.fd-scope .card{background:var(--bg-card);border:1px solid var(--border);border-radius:var(--radius);box-shadow:var(--shadow-sm);padding:20px;margin-bottom:16px}',
      '.fd-scope .card-header{display:flex;align-items:center;justify-content:space-between;margin-bottom:14px;gap:10px}',
      '.fd-scope .card-title{font-family:var(--font-serif);font-size:16px;font-weight:600;color:var(--text);letter-spacing:0}',
      '.fd-scope .stat-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin-bottom:18px}',
      '.fd-scope .stat-card{background:var(--bg-card);border:1px solid var(--border);border-radius:var(--radius);padding:16px 18px;box-shadow:var(--shadow-sm);display:flex;flex-direction:column;gap:4px}',
      '.fd-scope .stat-card-label{font-size:12px;color:var(--text-muted);letter-spacing:0}',
      '.fd-scope .stat-card-value{font-family:var(--font-serif);font-size:24px;font-weight:600;letter-spacing:0;color:var(--text);font-variant-numeric:tabular-nums}',
      '.fd-scope .stat-card-change{font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}',
      '.fd-scope .badge{display:inline-flex;align-items:center;padding:2px 9px;font-size:11px;font-weight:600;border-radius:999px;line-height:1.7;background:var(--bg-hover);color:var(--text-soft);white-space:nowrap}',
      '.fd-scope .badge-warning{background:rgba(250,173,20,0.15);color:var(--warning)}',
      '.fd-scope .text-up{color:var(--rise)!important}.fd-scope .text-down{color:var(--fall)!important}.fd-scope .text-muted{color:var(--text-muted)!important}',
      '.fd-scope .progress{height:6px;background:var(--bg-hover);border-radius:999px;overflow:hidden}',
      '.fd-scope .progress-bar{height:100%;background:var(--accent);border-radius:999px}',
      '.fd-scope .data-table{width:100%;border-collapse:collapse;font-size:13px}',
      '.fd-scope .data-table th{padding:9px 12px;text-align:left;font-size:11px;font-weight:600;letter-spacing:0;text-transform:uppercase;color:var(--text-muted);border-bottom:1px solid var(--border);background:var(--bg-subtle);white-space:nowrap}',
      '.fd-scope .data-table td{padding:9px 12px;border-bottom:1px solid var(--border-soft);color:var(--text);font-variant-numeric:tabular-nums;vertical-align:top}',
      '.fd-scope .btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:7px 14px;font-size:13px;font-weight:500;border-radius:var(--radius-sm);border:1px solid var(--border);background:var(--bg-card);color:var(--text);white-space:nowrap}',
      '.fd-scope .btn-sm{padding:4px 10px;font-size:12px}.fd-scope .btn-outline{background:transparent;color:var(--accent-hover);border-color:var(--accent)}',
      '@media (max-width:640px){.fd-scope .us-temp-export-page{padding:16px 12px 28px}.fd-scope .us-temp-export-header{display:block}.fd-scope .us-temp-export-actions{align-items:flex-start;margin-top:10px}.fd-scope .us-temp-export-tabs{width:100%}.fd-scope .us-temp-tab{flex:1;min-width:0}.fd-scope .us-temp-export-meta{justify-content:flex-start}}',
      componentStyle ? componentStyle.textContent : '',
    ].join('\n');
  }

  function getDownloadFileName(snapshot) {
    return 'US-Temperature-' + safeFilePart(snapshot.index, 'SPX') + '-' + getSnapshotDate(snapshot) + '.html';
  }

  function getSnapshotDate(snapshot) {
    var raw = snapshot && snapshot.asOfDate ? String(snapshot.asOfDate) : '';
    var match = raw.match(/\d{4}-\d{2}-\d{2}/);
    if (match) return match[0];
    return new Date().toISOString().slice(0, 10);
  }

  function safeFilePart(value, fallback) {
    var safe = String(value || '').trim().replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '');
    return safe || fallback;
  }

  function cloneForExport(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function serializeForInlineScript(value) {
    return JSON.stringify(value, null, 2)
      .replace(/&/g, '\\u0026')
      .replace(/</g, '\\u003c')
      .replace(/>/g, '\\u003e');
  }

  function formatExportTime(value) {
    if (typeof formatTime === 'function') return formatTime(value);
    return value;
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function normalizeSnapshot(data, fallbackIndex) {
    data = data || {};
    var score = roundScore(firstFinite(data.temperature, data.score));
    var zone = data.zone || getTemperatureBand(score);
    var sample = data.sample || {};
    var generatedAt = data.generated_at || data.generatedAt || new Date().toISOString();
    var sources = Array.isArray(data.data_sources) ? data.data_sources.join(' + ') : data.source;
    return {
      index: data.index || fallbackIndex || 'SPX',
      name: data.name || ((data.index || fallbackIndex) === 'NDX' ? 'Nasdaq 100' : 'S&P 500'),
      score: score,
      previousScore: firstFinite(data.previous_temperature, data.previousScore),
      zone: zone,
      asOfDate: data.date || data.asOfDate || '--',
      generatedAt: generatedAt,
      validatedAt: data.validated_at || data.validatedAt || null,
      validationStatus: data.validationStatus || (data.validation && data.validation.status) || 'NOT_VALIDATED',
      validationNote: (data.validation && data.validation.note) || '',
      retrievalMode: data.retrievalMode || 'realtime',
      cacheAsOf: data.cacheAsOf || null,
      snapshotId: data.snapshot_id || data.snapshotId || '--',
      methodVersion: data.method_version || data.methodVersion || 'TEMP-1.0.0',
      qualityGrade: data.quality_grade || data.qualityGrade || 'B',
      isStale: !!(data.is_stale || data.isStale),
      publishable: data.publishable !== false,
      temperatureLabel: data.temperature_label || data.temperatureLabel || zone.label,
      dateGate: data.dateGate || {},
      source: sources || 'yahoo_finance',
      level: firstFinite(data.level, data.price),
      dailyChange: firstFinite(data.daily_change, data.change_abs),
      dailyChangePct: firstFinite(data.daily_change_pct, data.change_pct),
      valuation: data.valuation || {},
      percentiles: data.percentiles || {},
      vix: normalizeVix(data.vix),
      sentiment: normalizeSentiment(data.sentiment),
      tenYearPercentile: roundScore(firstFinite(
        data.percentiles && data.percentiles['10y'],
        data.temperature_percentile,
        data.tenYearPercentile,
        factorScore(data.factors, 'valuation'),
      )),
      tenYearMedian: roundScore(firstFinite(data.ten_year_median, data.tenYearMedian)),
      sampleYears: firstFinite(sample.sample_years, data.sampleYears),
      historyText: data.history_text || buildHistoryText(score, zone, sample),
      factors: normalizeFactors(data.factors),
    };
  }

  function normalizeFactors(factors) {
    var order = ['valuation', 'trend', 'breadth', 'volatility', 'drawdown'];
    if (Array.isArray(factors)) return factors;
    factors = factors || {};
    return order.map(function (key) {
      var factor = factors[key] || {};
      return {
        key: key,
        label: factor.label || key,
        score: roundScore(firstFinite(factor.score)),
        weight: firstFinite(factor.weight, null),
        contribution: firstFinite(factor.contribution, null),
        valid: factor.valid !== false && firstFinite(factor.score) != null,
        raw: formatFactorRaw(key, factor.raw),
        note: factor.note || formatWeight(factor.weight),
      };
    });
  }

  function normalizeVix(vix) {
    vix = vix || {};
    return {
      value: firstFinite(vix.value, null),
      change: firstFinite(vix.change, null),
      changePct: firstFinite(vix.change_pct, vix.changePct),
      band: vix.band || {},
      date: vix.date || '--',
      description: vix.description || 'VIX反映S&P 500期权隐含的未来约30天波动预期，不等于涨跌方向预测。',
    };
  }

  function normalizeSentiment(sentiment) {
    sentiment = sentiment || {};
    var components = Array.isArray(sentiment.components) ? sentiment.components : [];
    return {
      score: roundScore(firstFinite(sentiment.score)),
      zone: sentiment.zone || getSentimentBand(sentiment.score),
      components: components.map(function (item) {
        return {
          key: item.key,
          label: item.label || item.key,
          score: roundScore(firstFinite(item.score)),
          weight: firstFinite(item.weight, null),
          raw: item.raw || '--',
          direction: item.direction || '',
          source: item.source || '',
        };
      }),
      method: sentiment.method || '',
      qualityGrade: sentiment.quality_grade || sentiment.qualityGrade || 'B',
    };
  }

  function formatFactorRaw(key, raw) {
    if (raw == null) return '--';
    if (typeof raw !== 'object') return String(raw);
    if (key === 'valuation') {
      return 'PE-TTM ' + fmtNumber(raw.pe_ttm) + ' · Forward PE ' + fmtNumber(raw.forward_pe) + ' · 10年分位 ' + fmtNumber(raw.pe_ttm_percentiles && raw.pe_ttm_percentiles['10y']);
    }
    if (key === 'breadth') {
      return '站上200日均线 ' + fmtNumber(raw.above_200dma_pct) + '%';
    }
    if (key === 'volatility') {
      return 'VIX ' + fmtNumber(raw.vix_current) + ' · 5年分位 ' + fmtNumber(raw.vix_percentile_5y);
    }
    if (key === 'drawdown') {
      return '当前回撤 ' + fmtPct(raw.drawdown_pct) + ' · 峰值日 ' + (raw.peak_date || '--');
    }
    if (key === 'trend') {
      return '125日收益 ' + fmtPct(raw.return_125d_pct) + ' · 样本 ' + fmtNumber(raw.sample_count);
    }
    return Object.keys(raw).map(function (k) { return k + ': ' + raw[k]; }).join(' · ');
  }

  function buildHistoryText(score, zone, sample) {
    var years = firstFinite(sample && sample.sample_years);
    var sampleText = years == null ? '样本跨度 --' : '样本跨度 ' + fmtNumber(years) + ' 年';
    return '当前温度 ' + fmtScore(score) + '，处于' + zone.label + '区间；' + sampleText + '，按估值、趋势、市场宽度、波动与回撤五因子加权合成。';
  }

  function firstFinite() {
    for (var i = 0; i < arguments.length; i += 1) {
      if (arguments[i] == null || arguments[i] === '') continue;
      var value = Number(arguments[i]);
      if (Number.isFinite(value)) return value;
    }
    return null;
  }

  function factorScore(factors, key) {
    if (!factors) return null;
    if (Array.isArray(factors)) {
      for (var i = 0; i < factors.length; i += 1) {
        if (factors[i] && factors[i].key === key) return firstFinite(factors[i].score);
      }
      return null;
    }
    return factors[key] ? firstFinite(factors[key].score) : null;
  }

  function roundScore(value) {
    if (value == null || value === '') return null;
    var n = Number(value);
    if (!Number.isFinite(n)) return null;
    return Math.round(n * 10) / 10;
  }

  function fmtScore(value) {
    if (value == null || value === '') return '--';
    var score = Number(value);
    return Number.isFinite(score) ? score.toFixed(1) : '--';
  }

  function fmtNumber(value) {
    if (value == null || value === '') return '--';
    var n = Number(value);
    if (!Number.isFinite(n)) return '--';
    return n.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  }

  function fmtPct(value) {
    if (value == null || value === '') return '--';
    var n = Number(value);
    if (!Number.isFinite(n)) return '--';
    return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
  }

  function fmtSigned(value) {
    if (value == null || value === '') return '--';
    var n = Number(value);
    if (!Number.isFinite(n)) return '--';
    return (n > 0 ? '+' : '') + n.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
  }

  function formatWeight(weight) {
    if (weight == null || weight === '') return '';
    var n = Number(weight);
    if (!Number.isFinite(n)) return '';
    return '权重 ' + Math.round(n * 100) + '%';
  }

  function formatValidationStatus(status) {
    if (status === 'PASSED') return '已通过';
    if (status === 'FAILED') return '未通过';
    return '未独立校验';
  }

  function formatRetrievalMode(mode) {
    if (mode === 'db_cache') return '数据库缓存';
    if (mode === 'stale_fallback') return '过期降级';
    return '实时获取';
  }

  function formatSampleYears(years) {
    return years == null ? '--' : fmtNumber(years) + ' 年分布';
  }

  function renderHero(snapshot, band, change, changeText) {
    var changeClass = change == null ? 'text-muted' : (change >= 0 ? 'text-up' : 'text-down');
    return el('div', { className: 'card us-temp-hero', style: heroCardStyle(band) },
      el('div', { className: 'us-temp-hero-left' },
        el('div', { className: 'us-temp-kicker' },
          el('span', { className: 'badge', style: { color: band.color } }, snapshot.index),
          el('span', { className: 'text-muted' }, snapshot.name),
        ),
        el('div', { className: 'us-temp-score-row' },
          el('span', { className: 'us-temp-score', style: { color: band.color } }, fmtScore(snapshot.score)),
          el('span', { className: 'us-temp-score-unit' }, '/ 100'),
        ),
        el('div', { className: 'us-temp-status-row' },
          el('span', { className: 'us-temp-band-pill', style: bandPillStyle(band) }, snapshot.temperatureLabel || band.label),
          el('span', { className: changeClass }, changeText),
          el('span', { className: snapshot.publishable ? 'badge' : 'badge badge-warning' }, snapshot.publishable ? '可发布' : '不可发布'),
        ),
        renderIndexSwitch(snapshot.index),
      ),
      el('div', { className: 'us-temp-gauge-wrap' },
        renderGauge(snapshot.score),
        renderBandLabels(),
      ),
    );
  }

  function renderOverview(snapshots, activeIndex) {
    return el('div', { className: 'stat-grid us-temp-overview-grid' },
      ...snapshots.map(function (item) {
        var band = item.zone || getTemperatureBand(item.score);
        var isActive = item.index === activeIndex;
        return el('button', {
          type: 'button',
          className: 'stat-card us-temp-overview-card' + (isActive ? ' active' : ''),
          dataset: { usTempIndex: item.index },
        },
          el('div', { className: 'us-temp-overview-head' },
            el('span', { className: 'badge', style: { color: band.color } }, item.index),
            el('span', { className: 'text-muted' }, item.asOfDate),
          ),
          el('div', { className: 'us-temp-overview-main' },
            el('strong', { style: { color: band.color } }, fmtScore(item.score)),
            el('span', {}, band.label),
          ),
          el('div', { className: 'stat-card-change' },
            item.name + ' · 点位 ' + fmtNumber(item.level) + ' · PE ' + fmtNumber(item.valuation.pe_ttm)
          ),
        );
      }),
    );
  }

  function renderMetricGrid(snapshot) {
    var changeClass = snapshot.dailyChangePct == null ? 'text-muted' : (snapshot.dailyChangePct >= 0 ? 'text-up' : 'text-down');
    var vixChangeClass = snapshot.vix.changePct == null ? 'text-muted' : (snapshot.vix.changePct >= 0 ? 'text-down' : 'text-up');
    var p = snapshot.percentiles || {};
    return el('div', { className: 'stat-grid us-temp-metric-grid' },
      renderMetricCard('指数点位', fmtNumber(snapshot.level), spanText(changeClass, fmtSigned(snapshot.dailyChange) + ' / ' + fmtPct(snapshot.dailyChangePct))),
      renderMetricCard('PE-TTM', fmtNumber(snapshot.valuation.pe_ttm), '10年分位 ' + fmtNumber(p['10y'])),
      renderMetricCard('Forward PE', fmtNumber(snapshot.valuation.forward_pe), '10年分位 ' + fmtNumber(p.forward_pe_10y)),
      renderMetricCard('历史分位', '1年 ' + fmtNumber(p['1y']), '5年 ' + fmtNumber(p['5y']) + ' · 10年 ' + fmtNumber(p['10y'])),
      renderMetricCard('VIX', fmtNumber(snapshot.vix.value), spanText(vixChangeClass, (snapshot.vix.band.label || '--') + ' · ' + fmtPct(snapshot.vix.changePct))),
      renderMetricCard('美股情绪温度', fmtScore(snapshot.sentiment.score), (snapshot.sentiment.zone && snapshot.sentiment.zone.label ? snapshot.sentiment.zone.label : '--') + ' · 质量' + snapshot.sentiment.qualityGrade),
    );
  }

  function renderMetricCard(label, value, change) {
    return el('div', { className: 'stat-card us-temp-metric-card' },
      el('div', { className: 'stat-card-label' }, label),
      el('div', { className: 'stat-card-value' }, value == null || value === '' ? '--' : value),
      typeof change === 'string' ? el('div', { className: 'stat-card-change' }, change) : change,
    );
  }

  function spanText(className, text) {
    return el('div', { className: 'stat-card-change ' + className }, text || '--');
  }

  function renderIndexSwitch(activeIndex) {
    return el('div', { className: 'us-temp-switch', role: 'tablist', 'aria-label': '指数' },
      ...['SPX', 'NDX'].map(function (index) {
        return el('button', {
          type: 'button',
          className: 'us-temp-switch-btn' + (index === activeIndex ? ' active' : ''),
          dataset: { usTempIndex: index },
          role: 'tab',
          'aria-selected': index === activeIndex ? 'true' : 'false',
        }, index);
      }),
    );
  }

  function renderGauge(score) {
    var angle = -90 + clampScore(score) * 1.8;
    return el('div', {
      className: 'us-temp-gauge',
      role: 'img',
      'aria-label': '温度半圆表盘，当前 ' + score + ' 分',
    },
      el('div', { className: 'us-temp-gauge-arc' }),
      el('div', { className: 'us-temp-gauge-mask' }),
      el('div', {
        className: 'us-temp-gauge-needle',
        style: { transform: 'translateX(-50%) rotate(' + angle + 'deg)' },
      }),
      el('div', { className: 'us-temp-gauge-hub' }),
    );
  }

  function renderBandLabels() {
    return el('div', { className: 'us-temp-band-labels' },
      ...BAND_DEFS.map(function (band) {
        return el('div', { className: 'us-temp-band-label' },
          el('span', { className: 'us-temp-band-dot', style: { background: band.color } }),
          el('span', {}, band.text),
          el('strong', {}, band.label),
        );
      }),
    );
  }

  function renderFactorGrid(factors) {
    return el('div', { className: 'stat-grid us-temp-factor-grid' },
      ...factors.map(function (factor) {
        var band = getTemperatureBand(factor.score);
        return el('div', { className: 'stat-card us-temp-factor-card', style: { borderTopColor: band.color } },
          el('div', { className: 'stat-card-label' }, factor.label),
          el('div', { className: 'us-temp-factor-value' },
            el('span', { className: 'stat-card-value', style: { color: band.color } }, fmtScore(factor.score)),
            el('span', { className: 'us-temp-factor-tag', style: bandPillStyle(band) }, band.label),
          ),
          el('div', { className: 'stat-card-change' }, formatWeight(factor.weight) + ' · 贡献 ' + fmtNumber(factor.contribution)),
          el('div', { className: 'stat-card-change' }, factor.raw),
          el('div', { className: 'text-muted us-temp-factor-note' }, factor.note),
        );
      }),
    );
  }

  function renderSentiment(snapshot) {
    var vix = snapshot.vix || {};
    var sentiment = snapshot.sentiment || {};
    return el('div', { className: 'us-temp-two-col' },
      el('div', { className: 'card us-temp-sent-card' },
        el('div', { className: 'card-header' },
          el('h4', { className: 'card-title' }, 'VIX分级'),
          el('span', { className: 'badge' }, vix.date || '--'),
        ),
        el('div', { className: 'us-temp-sent-score' },
          el('strong', {}, fmtNumber(vix.value)),
          el('span', {}, vix.band && vix.band.label ? vix.band.label : '--'),
        ),
        el('p', { className: 'text-muted' }, vix.description),
      ),
      el('div', { className: 'card us-temp-sent-card' },
        el('div', { className: 'card-header' },
          el('h4', { className: 'card-title' }, '美股情绪温度'),
          el('span', { className: 'badge' }, sentiment.zone && sentiment.zone.label ? sentiment.zone.label : '--'),
        ),
        el('div', { className: 'us-temp-sent-score' },
          el('strong', {}, fmtScore(sentiment.score)),
          el('span', {}, '/ 100'),
        ),
        el('div', { className: 'us-temp-components' },
          ...sentiment.components.map(function (item) {
            return el('div', { className: 'us-temp-component' },
              el('div', { className: 'us-temp-component-head' },
                el('span', {}, item.label),
                el('strong', {}, fmtScore(item.score) + ' · ' + formatWeight(item.weight)),
              ),
              el('div', { className: 'progress' },
                el('div', { className: 'progress-bar', style: { width: clampScore(item.score) + '%' } }),
              ),
              el('div', { className: 'text-muted' }, item.direction),
              el('div', { className: 'text-muted us-temp-component-raw' }, item.raw),
            );
          }),
        ),
      ),
    );
  }

  function renderHistory(snapshot) {
    return el('div', { className: 'card us-temp-reference' },
      el('div', { className: 'card-header' },
        el('h4', { className: 'card-title' }, '历史参考'),
        el('span', { className: 'badge' }, formatSampleYears(snapshot.sampleYears)),
      ),
      el('p', {}, snapshot.historyText),
      el('div', { className: 'us-temp-reference-bars' },
        renderMiniBar('当前温度', snapshot.score, getTemperatureBand(snapshot.score).color),
        renderMiniBar('PE-TTM 10年分位', snapshot.tenYearPercentile, '#0ea5e9'),
        renderMiniBar('情绪温度', snapshot.sentiment.score, '#f97316'),
      ),
    );
  }

  function renderMiniBar(label, value, color) {
    return el('div', { className: 'us-temp-mini-bar' },
      el('div', { className: 'us-temp-mini-bar-head' },
        el('span', {}, label),
        el('strong', {}, fmtScore(value)),
      ),
      el('div', { className: 'progress' },
        el('div', {
          className: 'progress-bar',
          style: { width: clampScore(value) + '%', background: color },
        }),
      ),
    );
  }

  // renderSource merged into renderMethodology (see above)
  function renderSource(snapshot) {
    return el('div', { className: 'card us-temp-source' },
      el('div', { className: 'us-temp-source-grid' },
        renderSourceItem('Snapshot', snapshot.snapshotId),
        renderSourceItem('数据日期', snapshot.asOfDate),
        renderSourceItem('生成时间', formatTime(snapshot.generatedAt)),
        renderSourceItem('校验时间', snapshot.validatedAt ? formatTime(snapshot.validatedAt) : '--'),
        renderSourceItem('校验状态', formatValidationStatus(snapshot.validationStatus)),
        renderSourceItem('获取方式', formatRetrievalMode(snapshot.retrievalMode)),
        renderSourceItem('口径版本', snapshot.methodVersion),
        renderSourceItem('数据源', snapshot.source),
      ),
      el('p', { className: 'text-muted' },
        '校验状态: ' + formatValidationStatus(snapshot.validationStatus) + '。质量等级 ' + snapshot.qualityGrade + '。仅用于市场数据展示，不构成投资建议。'
      ),
    );
  }

  function renderSourceItem(label, value) {
    return el('div', { className: 'us-temp-source-item' },
      el('span', { className: 'text-muted' }, label),
      el('strong', {}, value || '--'),
    );
  }

  function renderMethodology(snapshot) {
    return el('div', { className: 'card us-temp-method' },
      el('div', { className: 'card-header' },
        el('h4', { className: 'card-title' }, '口径说明'),
        el('span', { className: 'badge' }, 'v' + snapshot.methodVersion),
      ),
      el('p', { className: 'text-muted', style: { marginBottom: '12px' } },
        'Temperature = 0.60\u00D7估值 + 0.15\u00D7趋势 + 0.10\u00D7市场宽度 + 0.10\u00D7波动 + 0.05\u00D7回撤。档位只描述统计位置，不构成投资建议。'
      ),
      el('div', { className: 'us-temp-source-grid' },
        renderSourceMeta('数据日期', snapshot.asOfDate),
        renderSourceMeta('口径版本', snapshot.methodVersion),
        renderSourceMeta('数据质量', snapshot.qualityGrade),
        renderSourceMeta('获取方式', formatRetrievalMode(snapshot.retrievalMode)),
        renderSourceMeta('缓存时间', snapshot.cacheAsOf ? formatTime(snapshot.cacheAsOf) : '--'),
        renderSourceMeta('校验状态', formatValidationStatus(snapshot.validationStatus)),
        renderSourceMeta('主数据源', snapshot.source),
        renderSourceMeta('Snapshot', snapshot.snapshotId),
      ),
      el('p', { className: 'text-muted', style: { marginTop: '10px', fontSize: '11px' } },
        '校验状态: ' + formatValidationStatus(snapshot.validationStatus) + '。仅用于市场数据展示，不构成投资建议。'
      ),
    );
  }

  function renderSourceMeta(label, value) {
    return el('div', { className: 'us-temp-source-item' },
      el('span', { className: 'text-muted' }, label),
      el('strong', {}, value || '--'),
    );
  }

  function getTemperatureBand(score) {
    if (firstFinite(score) == null) return UNAVAILABLE_BAND;
    var value = clampScore(score);
    for (var i = 0; i < BAND_DEFS.length; i += 1) {
      if (value <= BAND_DEFS[i].max) return BAND_DEFS[i];
    }
    return BAND_DEFS[BAND_DEFS.length - 1];
  }

  function getSentimentBand(score) {
    if (firstFinite(score) == null) return { label: '不可用' };
    var value = clampScore(score);
    if (value <= 24) return { label: '极端恐惧' };
    if (value <= 44) return { label: '恐惧' };
    if (value <= 55) return { label: '中性' };
    if (value <= 75) return { label: '贪婪' };
    return { label: '极端贪婪' };
  }

  function clampScore(score) {
    if (score == null || score === '') return 0;
    var value = Number(score);
    if (!Number.isFinite(value)) return 0;
    return Math.max(0, Math.min(100, value));
  }

  function bandPillStyle(band) {
    return {
      color: band.color,
      borderColor: band.color,
      background: hexToRgba(band.color, 0.12),
    };
  }

  function heroCardStyle(band) {
    return {
      background: 'linear-gradient(135deg,' + hexToRgba(band.color, 0.14) + ',rgba(255,255,255,0.92) 44%,var(--bg-card) 100%)',
      borderColor: hexToRgba(band.color, 0.26),
    };
  }

  function hexToRgba(hex, alpha) {
    var clean = hex.replace('#', '');
    var intValue = parseInt(clean, 16);
    var r = (intValue >> 16) & 255;
    var g = (intValue >> 8) & 255;
    var b = intValue & 255;
    return 'rgba(' + r + ', ' + g + ', ' + b + ', ' + alpha + ')';
  }

  function ensureStyles() {
    if (document.getElementById('fd-us-temp-style')) return;
    var style = document.createElement('style');
    style.id = 'fd-us-temp-style';
    style.textContent = [
      '.fd-scope .us-temp-hero{display:grid;grid-template-columns:minmax(260px,0.85fr) minmax(320px,1.15fr);gap:24px;align-items:center;overflow:hidden}',
      '.fd-scope .us-temp-hero-left{display:flex;flex-direction:column;gap:12px;min-width:0}',
      '.fd-scope .us-temp-kicker{display:flex;gap:8px;align-items:center;flex-wrap:wrap}',
      '.fd-scope .us-temp-score-row{display:flex;align-items:flex-end;gap:8px;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-temp-score{font-family:var(--font-serif);font-size:64px;font-weight:700;line-height:0.95;letter-spacing:0}',
      '.fd-scope .us-temp-score-unit{font-size:18px;color:var(--text-muted);padding-bottom:8px}',
      '.fd-scope .us-temp-status-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:13px;font-weight:600}',
      '.fd-scope .us-temp-band-pill,.fd-scope .us-temp-factor-tag{display:inline-flex;align-items:center;border:1px solid;border-radius:999px;font-size:12px;font-weight:700;line-height:1.6;padding:2px 9px;white-space:nowrap}',
      '.fd-scope .us-temp-switch{display:inline-flex;align-items:center;gap:2px;width:max-content;max-width:100%;padding:3px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--bg-subtle)}',
      '.fd-scope .us-temp-switch-btn{min-width:54px;padding:6px 10px;border-radius:5px;font-size:12px;font-weight:700;color:var(--text-soft)}',
      '.fd-scope .us-temp-switch-btn.active{background:var(--bg-card);color:var(--accent-hover);box-shadow:var(--shadow-sm)}',
      '.fd-scope .us-temp-gauge-wrap{display:flex;flex-direction:column;gap:14px;min-width:0}',
      '.fd-scope .btn-outline{background:transparent;color:var(--accent-hover);border-color:var(--accent)}',
      '.fd-scope .btn-outline:hover{background:var(--accent-soft);border-color:var(--accent);color:var(--accent-hover)}',
      '.fd-scope .us-temp-gauge{position:relative;width:min(460px,100%);aspect-ratio:2/1;margin:0 auto;overflow:hidden}',
      '.fd-scope .us-temp-gauge-arc{position:absolute;inset:0;border-radius:999px 999px 0 0;background:conic-gradient(from 270deg at 50% 100%,#1d4ed8 0deg 36deg,#38bdf8 36deg 72deg,#64748b 72deg 108deg,#f97316 108deg 144deg,#dc2626 144deg 180deg,transparent 180deg 360deg)}',
      '.fd-scope .us-temp-gauge-mask{position:absolute;left:13%;right:13%;bottom:-1px;height:74%;border-radius:999px 999px 0 0;background:var(--bg-card);border:1px solid var(--border);border-bottom:0}',
      '.fd-scope .us-temp-gauge-needle{position:absolute;left:50%;bottom:0;width:3px;height:82%;background:var(--text);border-radius:999px;transform-origin:50% 100%;box-shadow:0 0 0 1px rgba(0,0,0,0.08)}',
      '.fd-scope .us-temp-gauge-hub{position:absolute;left:50%;bottom:0;width:18px;height:18px;border-radius:50%;background:var(--text);border:4px solid var(--bg-card);transform:translate(-50%,50%);box-shadow:var(--shadow-sm)}',
      '.fd-scope .us-temp-band-labels{display:grid;grid-template-columns:repeat(5,minmax(76px,1fr));gap:8px}',
      '.fd-scope .us-temp-band-label{display:flex;align-items:center;justify-content:center;gap:5px;min-height:32px;padding:5px 6px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--bg-subtle);font-size:11px;color:var(--text-muted);white-space:nowrap}',
      '.fd-scope .us-temp-band-label strong{color:var(--text);font-size:12px}',
      '.fd-scope .us-temp-band-dot{width:8px;height:8px;border-radius:50%;flex:0 0 auto}',
      '.fd-scope .us-temp-overview-grid{grid-template-columns:repeat(2,minmax(220px,1fr))}',
      '.fd-scope .us-temp-overview-card{appearance:none;text-align:left;cursor:pointer;border:1px solid var(--border);transition:border-color .15s,box-shadow .15s,transform .15s}',
      '.fd-scope .us-temp-overview-card:hover,.fd-scope .us-temp-overview-card.active{border-color:var(--accent);box-shadow:var(--shadow-sm);transform:translateY(-1px)}',
      '.fd-scope .us-temp-overview-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px}',
      '.fd-scope .us-temp-overview-main{display:flex;align-items:flex-end;gap:8px;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-temp-overview-main strong{font-size:30px;line-height:1}',
      '.fd-scope .us-temp-overview-main span{font-size:13px;font-weight:700;color:var(--text-soft);padding-bottom:3px}',
      '.fd-scope .us-temp-metric-grid{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}',
      '.fd-scope .us-temp-metric-card{min-height:116px}',
      '.fd-scope .us-temp-factor-grid{grid-template-columns:repeat(auto-fit,minmax(190px,1fr))}',
      '.fd-scope .us-temp-factor-card{min-height:158px;border-top:3px solid var(--border)}',
      '.fd-scope .us-temp-factor-value{display:flex;align-items:center;justify-content:space-between;gap:8px}',
      '.fd-scope .us-temp-factor-note{font-size:12px;line-height:1.5;min-height:18px}',
      '.fd-scope .us-temp-two-col{display:grid;grid-template-columns:minmax(220px,0.8fr) minmax(320px,1.2fr);gap:16px}',
      '.fd-scope .us-temp-sent-card{min-width:0}',
      '.fd-scope .us-temp-sent-score{display:flex;align-items:flex-end;gap:8px;margin:10px 0 12px;font-variant-numeric:tabular-nums}',
      '.fd-scope .us-temp-sent-score strong{font-size:36px;line-height:1;color:var(--text)}',
      '.fd-scope .us-temp-sent-score span{font-size:13px;color:var(--text-muted);padding-bottom:3px}',
      '.fd-scope .us-temp-components{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}',
      '.fd-scope .us-temp-component{display:flex;flex-direction:column;gap:6px;min-width:0;font-size:12px}',
      '.fd-scope .us-temp-component-head{display:flex;justify-content:space-between;gap:8px;color:var(--text-soft)}',
      '.fd-scope .us-temp-component-head strong{color:var(--text);font-variant-numeric:tabular-nums;white-space:nowrap}',
      '.fd-scope .us-temp-component-raw{line-height:1.45}',
      '.fd-scope .us-temp-loading,.fd-scope .us-temp-error{display:flex;flex-direction:column;gap:12px;min-height:140px;justify-content:center}',
      '.fd-scope .us-temp-error-title{font-size:16px;font-weight:700}',
      '.fd-scope .us-temp-reference p{margin:0 0 14px;color:var(--text-soft);line-height:1.75}',
      '.fd-scope .us-temp-reference-bars{display:grid;grid-template-columns:repeat(3,minmax(160px,1fr));gap:12px}',
      '.fd-scope .us-temp-mini-bar{display:flex;flex-direction:column;gap:6px}',
      '.fd-scope .us-temp-mini-bar-head{display:flex;justify-content:space-between;gap:10px;font-size:12px;color:var(--text-soft)}',
      '.fd-scope .us-temp-mini-bar-head strong{font-variant-numeric:tabular-nums;color:var(--text)}',
      '.fd-scope .us-temp-source,.fd-scope .us-temp-method{font-size:12px}',
      '.fd-scope .us-temp-source-grid{display:grid;grid-template-columns:repeat(6,minmax(126px,1fr));gap:12px;margin-bottom:10px}',
      '.fd-scope .us-temp-source-item{display:flex;flex-direction:column;gap:3px;min-width:0}',
      '.fd-scope .us-temp-source-item strong{font-size:13px;color:var(--text);line-height:1.45;word-break:break-word}',
      '.fd-scope .us-temp-source p,.fd-scope .us-temp-method p{margin:0;line-height:1.7}',
      'html[data-theme="dark"] .fd-scope .us-temp-gauge-mask{background:var(--bg-card)}',
      '@media (max-width:1100px){.fd-scope .us-temp-source-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}',
      '@media (max-width:900px){.fd-scope .us-temp-hero,.fd-scope .us-temp-two-col{grid-template-columns:1fr}.fd-scope .us-temp-reference-bars{grid-template-columns:1fr 1fr}}',
      '@media (max-width:640px){.fd-scope .us-temp-score{font-size:44px}.fd-scope .us-temp-overview-grid,.fd-scope .us-temp-band-labels,.fd-scope .us-temp-components{grid-template-columns:1fr}.fd-scope .us-temp-band-label{justify-content:flex-start}.fd-scope .us-temp-reference-bars,.fd-scope .us-temp-source-grid{grid-template-columns:1fr}}',
    ].join('\n');
    document.head.append(style);
  }

  FD.registerPage('us-temp', init);
})();
