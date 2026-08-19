/**
 * fin-data SPA — ASPD 直连数据源页
 *
 * 6 个查询入口（与 fin-data-aspd-* skill 一一对应）：
 *   research        — 研报列表
 *   announcements   — 巨潮公告
 *   eps             — 同花顺一致预期 EPS
 *   f10             — 通达信 F10 9 大类
 *   quote           — 五档实时盘口（批量）
 *   transaction     — 最近逐笔成交
 *   moneyflow       — 分钟级资金流
 *
 * 底部 sources 卡 一次拉 /aspd/sources，展示完整能力清单（agent 自我发现入口）。
 *
 * 设计：每个 tab 独立 renderXxxForm + handleXxxSubmit，共享一个结果区域。
 * 切 tab 自动清空结果，避免上一个 tab 的数据误导。
 */
(function () {
  var FD = window.FD;
  var $ = FD.$, el = FD.el, api = FD.api;
  var showLoading = FD.showLoading, showEmpty = FD.showEmpty, showError = FD.showError;
  var renderTable = FD.renderTable;

  var activeTab = 'research';
  var sourcesLoaded = false;
  var requestSeq = 0;

  function init() {
    bindTabs();
    renderForm();
    loadSources();
  }

  /* ===== Tab 切换 ===== */

  function bindTabs() {
    var tabs = FD_root().querySelectorAll('#aspd-tabs .tab-item');
    tabs.forEach(function (t) {
      if (t.dataset.bound) return;
      t.addEventListener('click', function () {
        tabs.forEach(function (x) { x.classList.remove('active'); });
        t.classList.add('active');
        activeTab = t.dataset.tab;
        requestSeq += 1;
        renderForm();
        clearResults();
      });
      t.dataset.bound = '1';
    });
  }

  function FD_root() {
    return document.querySelector('.fd-scope') || document;
  }

  function clearResults() {
    var card = $('aspd-results-card');
    if (card) card.style.display = 'none';
    var box = $('aspd-results');
    if (box) box.innerHTML = '';
    var title = $('aspd-results-title');
    if (title) title.textContent = '查询结果';
    var count = $('aspd-count');
    if (count) count.textContent = '';
  }

  function showResults(title, count, content) {
    var card = $('aspd-results-card');
    if (card) card.style.display = '';
    var t = $('aspd-results-title');
    if (t) t.textContent = title || '查询结果';
    var c = $('aspd-count');
    if (c) c.textContent = count != null ? String(count) : '';
    var box = $('aspd-results');
    if (!box) return box;
    box.innerHTML = '';
    if (content == null) return box;
    if (content instanceof Node) box.append(content);
    else if (typeof content === 'string') box.innerHTML = content;
    else if (typeof content === 'function') content(box);
    return box;
  }

  function renderTableInto(rows, cols) {
    // 闭包给 showResults 用：把 (rows, cols) 包成一个 (box)=>renderTable(box, cols, rows)
    return function (box) { renderTable(box, cols, rows); };
  }

  /* ===== 表单渲染（按 tab） ===== */

  function renderForm() {
    var area = $('aspd-form-area');
    if (!area) return;
    switch (activeTab) {
      case 'research':       return renderResearch(area);
      case 'announcements':  return renderAnnouncements(area);
      case 'eps':            return renderEps(area);
      case 'f10':            return renderF10(area);
      case 'quote':          return renderQuote(area);
      case 'transaction':    return renderTransaction(area);
      case 'moneyflow':      return renderMoneyflow(area);
    }
  }

  function codeInputRow(id, label, placeholder, value) {
    return (
      '<div class="form-row">' +
        '<div class="form-group" style="flex:1;min-width:200px">' +
          '<label>' + label + '</label>' +
          '<input type="text" id="' + id + '" class="form-input" ' +
            'placeholder="' + (placeholder || '6 位股票代码，如 688017') + '" ' +
            'value="' + (value || '') + '" />' +
        '</div>'
    );
  }

  /* ----- 研报列表 ----- */

  function renderResearch(area) {
    area.innerHTML =
      codeInputRow('aspd-research-code', 'A 股代码', null, '688017') +
        '<div class="form-group" style="width:120px">' +
          '<label>最多页</label>' +
          '<input type="number" id="aspd-research-pages" class="form-input" value="1" min="1" max="20" />' +
        '</div>' +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-research-btn">查询研报</button>' +
        '</div>' +
      '</div>';
    $('aspd-research-btn').addEventListener('click', handleResearch);
  }

  async function handleResearch() {
    var seq = ++requestSeq;
    var code = ($('aspd-research-code').value || '').trim();
    var pages = $('aspd-research-pages').value || '1';
    if (!/^\d{6}$/.test(code)) { alert('代码必须 6 位数字'); return; }
    var btn = $('aspd-research-btn');
    btn.disabled = true; btn.textContent = '查询中...';
    showResults('研报列表 · ' + code, '', '<div class="state-loading">加载中...</div>');
    try {
      var data = await api('aspd/research/reports?code=' + code + '&max_pages=' + pages);
      if (seq !== requestSeq) return;
      var rows = (data && data.records) || [];
      if (!rows.length) {
        showResults('研报列表 · ' + code, 0, '<div class="state-empty">无研报</div>');
        return;
      }
      var cols = [
        { key: 'publishDate', label: '日期',
          render: function (val) { return val ? String(val).slice(0, 10) : '-'; } },
        { key: 'orgSName',    label: '机构' },
        { key: 'title',       label: '标题' },
        { key: 'emRatingName', label: '评级' },
        { key: 'indvInduName', label: '行业' },
        { key: 'predictThisYearEps', label: '今年 EPS',
          render: function (val) { return fmtNum(val); } },
      ];
      showResults('研报列表 · ' + code, data.total || rows.length, renderTableInto(rows, cols));
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults('研报列表 · ' + code, '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '查询研报';
    }
  }

  /* ----- 巨潮公告 ----- */

  function renderAnnouncements(area) {
    area.innerHTML =
      codeInputRow('aspd-anns-code', 'A 股代码', null, '688017') +
        '<div class="form-group" style="width:120px">' +
          '<label>每页</label>' +
          '<input type="number" id="aspd-anns-ps" class="form-input" value="20" min="1" max="100" />' +
        '</div>' +
        '<div class="form-group" style="flex:1;min-width:160px">' +
          '<label>关键词（可选）</label>' +
          '<input type="text" id="aspd-anns-key" class="form-input" placeholder="例：业绩说明会" />' +
        '</div>' +
        '<div class="form-group" style="width:150px">' +
          '<label>开始日期</label>' +
          '<input type="date" id="aspd-anns-start" class="form-input" />' +
        '</div>' +
        '<div class="form-group" style="width:150px">' +
          '<label>结束日期</label>' +
          '<input type="date" id="aspd-anns-end" class="form-input" />' +
        '</div>' +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-anns-btn">查询公告</button>' +
        '</div>' +
      '</div>';
    $('aspd-anns-btn').addEventListener('click', handleAnns);
  }

  async function handleAnns() {
    var seq = ++requestSeq;
    var code = ($('aspd-anns-code').value || '').trim();
    var ps = $('aspd-anns-ps').value || '20';
    var key = ($('aspd-anns-key').value || '').trim();
    var startDate = ($('aspd-anns-start').value || '').trim();
    var endDate = ($('aspd-anns-end').value || '').trim();
    if (!/^\d{6}$/.test(code)) { alert('代码必须 6 位数字'); return; }
    var btn = $('aspd-anns-btn');
    btn.disabled = true; btn.textContent = '查询中...';
    showResults('公告 · ' + code, '', '<div class="state-loading">加载中...</div>');
    try {
      var url = 'aspd/announcements?code=' + code + '&page_size=' + ps;
      if (key) url += '&search_key=' + encodeURIComponent(key);
      if (startDate || endDate) {
        url += '&se_date=' + encodeURIComponent((startDate || endDate) + '~' + (endDate || startDate));
      }
      var data = await api(url);
      if (seq !== requestSeq) return;
      var rows = (data && data.records) || [];
      if (!rows.length) {
        showResults('公告 · ' + code, 0, '<div class="state-empty">无公告</div>');
        return;
      }
      var cols = [
        { key: 'date', label: '日期' },
        { key: 'title', label: '标题', render: function (val, row) {
          var title = val || '-';
          if (row && row.url && /^(https?:|\/)/i.test(String(row.url))) {
            return el('a', { href: String(row.url), target: '_blank', rel: 'noopener' }, title);
          }
          return title;
        } },
      ];
      showResults('公告 · ' + code, data.count, renderTableInto(rows, cols));
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults('公告 · ' + code, '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '查询公告';
    }
  }

  /* ----- 一致预期 EPS ----- */

  function renderEps(area) {
    area.innerHTML =
      codeInputRow('aspd-eps-code', 'A 股代码', null, '688017') +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-eps-btn">查询一致预期</button>' +
        '</div>' +
      '</div>';
    $('aspd-eps-btn').addEventListener('click', handleEps);
  }

  async function handleEps() {
    var seq = ++requestSeq;
    var code = ($('aspd-eps-code').value || '').trim();
    if (!/^\d{6}$/.test(code)) { alert('代码必须 6 位数字'); return; }
    var btn = $('aspd-eps-btn');
    btn.disabled = true; btn.textContent = '查询中...';
    showResults('一致预期 EPS · ' + code, '', '<div class="state-loading">加载中...</div>');
    try {
      var data = await api('aspd/eps-forecast?code=' + code);
      if (seq !== requestSeq) return;
      var rows = (data && data.records) || [];
      if (!rows.length) {
        showResults('一致预期 EPS · ' + code, 0, '<div class="state-empty">该股暂无机构覆盖</div>');
        return;
      }
      var cols = [
        { key: 'year', label: '年度' },
        { key: 'n_institutions', label: '机构数' },
        { key: 'eps_min',  label: '最小',
          render: function (val) { return fmtNum(val); } },
        { key: 'eps_avg',  label: '一致预期（均值）',
          render: function (val) { return el('strong', {}, fmtNum(val)); } },
        { key: 'eps_max',  label: '最大',
          render: function (val) { return fmtNum(val); } },
        { key: 'industry_avg', label: '行业平均',
          render: function (val) { return fmtNum(val); } },
      ];
      showResults('一致预期 EPS · ' + code, rows.length, renderTableInto(rows, cols));
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults('一致预期 EPS · ' + code, '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '查询一致预期';
    }
  }

  /* ----- F10 9 大类 ----- */

  var F10_CATEGORIES = [
    '最新提示', '公司概况', '财务分析', '股东研究', '股本结构',
    '资本运作', '业内点评', '行业分析', '公司大事',
  ];

  function renderF10(area) {
    var opts = F10_CATEGORIES.map(function (c) {
      return '<option value="' + c + '"' + (c === '公司概况' ? ' selected' : '') + '>' + c + '</option>';
    }).join('');
    area.innerHTML =
      codeInputRow('aspd-f10-code', 'A 股代码', null, '688017') +
        '<div class="form-group" style="min-width:160px">' +
          '<label>分类</label>' +
          '<select id="aspd-f10-cat" class="form-input">' + opts + '</select>' +
        '</div>' +
        '<div class="form-group" style="width:120px">' +
          '<label>截断字符数</label>' +
          '<input type="number" id="aspd-f10-trunc" class="form-input" value="4000" min="0" max="50000" />' +
        '</div>' +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-f10-btn">读取 F10</button>' +
        '</div>' +
      '</div>';
    $('aspd-f10-btn').addEventListener('click', handleF10);
  }

  async function handleF10() {
    var seq = ++requestSeq;
    var code = ($('aspd-f10-code').value || '').trim();
    var cat = $('aspd-f10-cat').value;
    var trunc = $('aspd-f10-trunc').value || '4000';
    if (!/^\d{6}$/.test(code)) { alert('代码必须 6 位数字'); return; }
    var btn = $('aspd-f10-btn');
    btn.disabled = true; btn.textContent = '加载中...';
    showResults('F10 · ' + code + ' / ' + cat, '', '<div class="state-loading">通达信 TCP 7709 读取中...</div>');
    try {
      var url = 'aspd/f10?code=' + code +
        '&categories=' + encodeURIComponent(cat) +
        '&truncate=' + trunc;
      var data = await api(url);
      if (seq !== requestSeq) return;
      var sections = (data && data.sections) || {};
      var text = sections[cat];
      if (!text) {
        showResults('F10 · ' + code + ' / ' + cat, 0, '<div class="state-empty">该分类暂无数据。<br><small style="color:var(--text-muted)">通达信 F10 目前仅提供「最新提示」分类，其他分类请使用东方财富或巨潮资讯渠道。</small></div>');
        return;
      }
      var note = data.truncated_keys && data.truncated_keys.indexOf(cat) >= 0
        ? '<div class="text-muted" style="font-size:12px;margin-bottom:8px">⚠️ 内容已被截断（truncate=' + trunc + '），传 truncate=0 取全文</div>'
        : '';
      var pre = '<pre style="white-space:pre-wrap;font-family:monospace;font-size:12px;max-height:600px;overflow:auto">' +
                escapeHtml(text) + '</pre>';
      showResults('F10 · ' + code + ' / ' + cat, text.length + ' 字符', note + pre);
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults('F10 · ' + code + ' / ' + cat, '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '读取 F10';
    }
  }

  /* ----- 五档实时盘口 ----- */

  function renderQuote(area) {
    area.innerHTML =
      '<div class="form-row">' +
        '<div class="form-group" style="flex:1;min-width:300px">' +
          '<label>A 股代码（逗号分隔，1-50 只）</label>' +
          '<input type="text" id="aspd-quote-codes" class="form-input" ' +
            'placeholder="例：600519,000001,688017" value="600519,000001,688017" />' +
        '</div>' +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-quote-btn">查询五档</button>' +
        '</div>' +
      '</div>';
    $('aspd-quote-btn').addEventListener('click', handleQuote);
  }

  async function handleQuote() {
    var seq = ++requestSeq;
    var codes = ($('aspd-quote-codes').value || '').trim();
    if (!codes) { alert('请输入代码'); return; }
    var btn = $('aspd-quote-btn');
    btn.disabled = true; btn.textContent = '查询中...';
    showResults('五档实时盘口', '', '<div class="state-loading">通达信 TCP 7709 查询中...</div>');
    try {
      var data = await api('aspd/quote/realtime?codes=' + encodeURIComponent(codes));
      if (seq !== requestSeq) return;
      var rows = (data && data.records) || [];
      if (!rows.length) {
        showResults('五档实时盘口', 0, '<div class="state-empty">无数据</div>');
        return;
      }
      var cols = [
        { key: 'code', label: '代码' },
        { key: 'price', label: '现价', render: function (val) { return fmtNum(val); } },
        { key: 'last_close', label: '昨收', render: function (val) { return fmtNum(val); } },
        { key: 'bid1', label: '买一', render: function (val, row) {
          return quoteLevel(val, row && row.bid_vol1, 'var(--success)');
        } },
        { key: 'ask1', label: '卖一', render: function (val, row) {
          return quoteLevel(val, row && row.ask_vol1, 'var(--danger)');
        } },
        { key: 'vol', label: '成交量(手)', render: function (val) { return fmtInt(val); } },
        { key: 'servertime', label: 'servertime' },
      ];
      showResults('五档实时盘口', rows.length, renderTableInto(rows, cols));
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults('五档实时盘口', '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '查询五档';
    }
  }

  /* ----- 逐笔成交 ----- */

  function renderTransaction(area) {
    area.innerHTML =
      codeInputRow('aspd-trans-code', 'A 股代码', null, '600519') +
        '<div class="form-group" style="width:120px">' +
          '<label>最近笔数</label>' +
          '<input type="number" id="aspd-trans-offset" class="form-input" value="30" min="1" max="2000" />' +
        '</div>' +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-trans-btn">查询逐笔</button>' +
        '</div>' +
      '</div>' +
      '<div class="text-muted" style="font-size:12px;margin-top:8px">' +
        '盘后逐笔成交返回空数组属于正常情况' +
      '</div>';
    $('aspd-trans-btn').addEventListener('click', handleTransaction);
  }

  async function handleTransaction() {
    var seq = ++requestSeq;
    var code = ($('aspd-trans-code').value || '').trim();
    var offset = $('aspd-trans-offset').value || '30';
    if (!/^\d{6}$/.test(code)) { alert('代码必须 6 位数字'); return; }
    var btn = $('aspd-trans-btn');
    btn.disabled = true; btn.textContent = '查询中...';
    showResults('逐笔成交 · ' + code, '', '<div class="state-loading">通达信 TCP 7709 查询中...</div>');
    try {
      var data = await api('aspd/transaction/recent?codes=' + encodeURIComponent(code) +
        '&offset=' + encodeURIComponent(offset));
      if (seq !== requestSeq) return;
      var rows = (data && data.records) || [];
      if (!rows.length) {
        showResults('逐笔成交 · ' + code, 0, '<div class="state-empty">暂无逐笔成交（盘后可能为空）</div>');
        return;
      }
      var cols = [
        { key: 'time', label: '时间' },
        { key: 'price', label: '成交价', render: function (val) { return fmtNum(val); } },
        { key: 'vol', label: '成交量', align: 'right', render: function (val) { return fmtInt(val); } },
        { key: 'num', label: '笔数', align: 'right', render: function (val) { return fmtInt(val); } },
        { key: 'buyorsell', label: '方向', render: function (val) { return tradeSide(val); } },
      ];
      showResults('逐笔成交 · ' + code, rows.length, renderTableInto(rows, cols));
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults('逐笔成交 · ' + code, '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '查询逐笔';
    }
  }

  /* ----- 分钟资金流 ----- */

  function renderMoneyflow(area) {
    area.innerHTML =
      codeInputRow('aspd-mf-code', 'A 股代码', null, '600519') +
        '<div class="form-group" style="min-width:140px">' +
          '<label>粒度</label>' +
          '<select id="aspd-mf-gran" class="form-input">' +
            '<option value="minute">分钟级（盘中）</option>' +
            '<option value="daily120">日级 120 日</option>' +
          '</select>' +
        '</div>' +
        '<div class="form-group" style="align-self:end">' +
          '<button class="btn btn-primary" id="aspd-mf-btn">查询资金流</button>' +
        '</div>' +
      '</div>' +
      '<div class="text-muted" style="font-size:12px;margin-top:8px">' +
        '⚠️ moneyflow 接口偶发 503 是上游 push2 在大陆住宅 IP 偶发风控，不是 bug' +
      '</div>';
    $('aspd-mf-btn').addEventListener('click', handleMoneyflow);
  }

  async function handleMoneyflow() {
    var seq = ++requestSeq;
    var code = ($('aspd-mf-code').value || '').trim();
    var gran = $('aspd-mf-gran').value || 'minute';
    if (!/^\d{6}$/.test(code)) { alert('代码必须 6 位数字'); return; }
    var btn = $('aspd-mf-btn');
    btn.disabled = true; btn.textContent = '查询中...';
    var title = '资金流 · ' + code + ' / ' + (gran === 'minute' ? '分钟' : '日级 120');
    showResults(title, '', '<div class="state-loading">加载中...</div>');
    try {
      var path = gran === 'minute' ? 'aspd/moneyflow/minute' : 'aspd/moneyflow/daily120';
      var data = await api(path + '?code=' + code);
      if (seq !== requestSeq) return;
      var rows = (data && data.records) || [];
      if (!rows.length) {
        showResults(title, 0, '<div class="state-empty">无数据（盘后 minute 可能空）</div>');
        return;
      }
      // 单位换算：fin-data 返回的是元，UI 显示万元更友好
      var cols = [
        { key: 'time', label: '时间' },
        { key: 'main_net', label: '主力净流入(万)',
          render: function (val) { return fmtFlow(val); } },
        { key: 'super_net', label: '超大单(万)',
          render: function (val) { return fmtFlow(val); } },
        { key: 'large_net', label: '大单(万)',
          render: function (val) { return fmtFlow(val); } },
        { key: 'mid_net', label: '中单(万)',
          render: function (val) { return fmtFlow(val); } },
        { key: 'small_net', label: '小单(万)',
          render: function (val) { return fmtFlow(val); } },
      ];
      // 倒序显示最新在前
      showResults(title, rows.length, renderTableInto(rows.slice().reverse(), cols));
    } catch (err) {
      if (seq !== requestSeq) return;
      showResults(title, '', '<div class="state-error">' + escapeHtml(err.message) + '</div>');
    } finally {
      btn.disabled = false; btn.textContent = '查询资金流';
    }
  }

  /* ===== /aspd/sources 能力清单 ===== */

  async function loadSources() {
    if (sourcesLoaded) return;
    var box = $('aspd-sources-content');
    if (!box) return;
    box.innerHTML = '<div class="state-loading">加载中...</div>';
    try {
      var data = await api('aspd/sources');
      var endpoints = (data && data.endpoints) || [];
      sourcesLoaded = true;
      var hint = $('aspd-sources-hint');
      if (hint) hint.textContent = '共 ' + endpoints.length + ' 个端点 / 一次拉，不主动探活';
      var cols = [
        { key: 'endpoint', label: 'Endpoint',
          render: function (val) { return el('code', { style: { fontSize: '11px' } }, val || ''); } },
        { key: 'source', label: '上游 Source' },
        { key: 'protocol', label: '协议',
          render: function (val) {
            return val === 'tcp7709'
              ? el('span', { style: { color: 'var(--warning)' } }, 'tcp7709')
              : (val || '');
          } },
        { key: 'skill', label: '对应 skill',
          render: function (val) { return val || el('span', { className: 'text-muted' }, '-'); } },
        { key: 'purpose', label: '说明' },
      ];
      box.innerHTML = '';
      renderTable(box, cols, endpoints);
    } catch (err) {
      box.innerHTML = '<div class="state-error">能力清单加载失败：' + escapeHtml(err.message) + '</div>';
    }
  }

  /* ===== 小工具 ===== */

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }
  function fmtNum(v) {
    if (v == null) return '-';
    var n = Number(v);
    return isFinite(n) ? n.toFixed(2) : '-';
  }
  function fmtInt(v) {
    if (v == null) return '-';
    var n = Number(v);
    return isFinite(n) ? Math.round(n).toLocaleString() : '-';
  }
  function quoteLevel(price, volume, color) {
    return el('span', {},
      el('span', { style: { color: color } }, fmtNum(price)),
      ' × ' + fmtInt(volume),
    );
  }
  function tradeSide(v) {
    var n = Number(v);
    if (n === 0) return el('span', { style: { color: 'var(--danger)' } }, '买盘');
    if (n === 1) return el('span', { style: { color: 'var(--success)' } }, '卖盘');
    return el('span', { className: 'text-muted' }, '中性');
  }
  function fmtFlow(v) {
    // 元 → 万，保留 1 位
    if (v == null) return '-';
    var n = Number(v);
    if (!isFinite(n)) return '-';
    var w = n / 10000;
    var color = w > 0 ? 'var(--success)' : w < 0 ? 'var(--danger)' : '';
    return color ? el('span', { style: { color: color } }, w.toFixed(1)) : w.toFixed(1);
  }

  /* ===== 注册到 SPA ===== */

  if (window.FD && typeof window.FD.registerPage === 'function') {
    window.FD.registerPage('aspd', init);
  } else {
    console.error('[aspd] FD.registerPage not found');
  }
})();
