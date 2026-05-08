/**
 * fin-data Dashboard 总览页
 */
(function () {
  const { $, el, api, formatNumber, formatPercent, formatPctValue, showLoading, showEmpty, showError, renderTable } = window.FD;

  function initDashboard() {
    loadIndices();
    loadSentiment();
    loadKlineTop();
    loadFlashNews();
    loadHotTopics();
    updateTime();
  }

  /* ---- 1. 三大指数行情 ---- */

  async function loadIndices() {
    const container = $('dashboard-indices');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('realtime/quotes?symbols=sh000001,sz399001,sz399006');
      const items = data.items || data || [];
      if (!items.length) {
        showEmpty(container, '暂无指数数据');
        return;
      }
      container.innerHTML = '';
      items.forEach(function (item) {
        const change = Number(item.change) || 0;
        const colorClass = change > 0 ? 'rise' : change < 0 ? 'fall' : '';
        const sign = change >= 0 ? '+' : '';
        // 腾讯行情的 change_percent 已经是百分比数值（例：2.5 表示 2.5%）
        const pct = formatPctValue(item.changePercent || item.change_percent);
        const changeText = sign + Number(change).toFixed(2) + ' (' + pct.text + ')';

        // realtime_quotes 返回的现价字段是 last（price 是兜底）
        const lastPrice = item.last != null ? item.last : item.price;

        container.append(
          el('div', { className: 'stat-card' },
            el('div', { className: 'stat-card-label' }, item.name || '--'),
            el('div', { className: 'stat-card-value ' + colorClass }, formatNumber(lastPrice, 2)),
            el('div', { className: 'stat-card-change ' + colorClass }, changeText),
          ),
        );
      });
    } catch (err) {
      console.error('[dashboard] indices error:', err);
      container.innerHTML = '';
      showEmpty(container, '实时行情暂不可用');
    }
  }

  /* ---- 2. 市场情绪 ---- */

  function scoreColor(score) {
    if (score == null) return '';
    if (score >= 70) return 'var(--success)';
    if (score >= 40) return 'var(--warning)';
    return 'var(--danger)';
  }

  function scoreBarColor(score) {
    if (score >= 70) return 'success';
    if (score >= 40) return '';
    return 'danger';
  }

  async function refreshSentiment(btn) {
    // 手动触发一次五因子分析（后端约 15-30 秒）
    var container = $('sentiment-content');
    if (!container) return;
    var origText = btn ? btn.textContent : '';
    if (btn) { btn.textContent = '分析中…(约 30s)'; btn.disabled = true; }
    try {
      await api('sentiment/refresh', { method: 'POST' });
      if (btn) { btn.textContent = '完成，加载中…'; }
      await loadSentiment();
    } catch (err) {
      console.error('[dashboard] sentiment refresh error:', err);
      showError(container, '刷新失败：' + err.message);
      if (btn) { btn.textContent = origText; btn.disabled = false; }
    }
  }

  function renderSentimentEmpty(container, reason) {
    container.innerHTML = '';
    var wrap = el('div', { className: 'state-empty', style: { flexDirection: 'column', gap: '12px', padding: '24px 12px' } });
    wrap.append(el('div', {}, reason || '暂无情绪数据'));
    var btn = el('button', { className: 'btn btn-primary btn-sm' }, '立即分析');
    btn.addEventListener('click', function () { refreshSentiment(btn); });
    wrap.append(btn);
    wrap.append(el('div', {
      className: 'text-muted',
      style: { fontSize: '11px', textAlign: 'center', maxWidth: '320px' },
    }, '或在 系统 → 定时任务 中添加 sentiment_analysis（建议 */15 9-15 * * 1-5）让它按时自动刷新'));
    container.append(wrap);
  }

  function renderCookieAlert() {
    // 雪球 cookie 失效 → 采集降级到 mock 数据，醒目提示去更新
    return el('div', {
      className: 'sentiment-alert',
      style: {
        background: 'rgba(196, 139, 39, 0.12)',
        border: '1px solid rgba(196, 139, 39, 0.35)',
        borderRadius: '6px',
        padding: '10px 12px',
        marginBottom: '12px',
        fontSize: '13px',
        color: 'var(--warning)',
        lineHeight: 1.5,
      },
    },
      el('div', { style: { fontWeight: '600', marginBottom: '4px' } },
        '⚠️ 雪球 Cookie 已失效 · 当前使用模拟社区数据'),
      el('div', { style: { fontSize: '12px', color: 'var(--text-soft)' } },
        '请更新环境变量 ',
        el('code', {
          style: {
            background: 'var(--bg-subtle)',
            padding: '1px 5px',
            borderRadius: '3px',
            fontSize: '11px',
          },
        }, 'XUEQIU_COOKIE'),
        ' 后重启服务（或覆盖 ',
        el('code', {
          style: {
            background: 'var(--bg-subtle)',
            padding: '1px 5px',
            borderRadius: '3px',
            fontSize: '11px',
          },
        }, 'data/xueqiu_cookie.txt'),
        ' 首行，无需重启）',
      ),
    );
  }

  function renderStaleAlert(warning) {
    return el('div', {
      style: {
        background: 'var(--bg-subtle)',
        border: '1px dashed var(--border)',
        borderRadius: '6px',
        padding: '7px 10px',
        marginBottom: '10px',
        fontSize: '12px',
        color: 'var(--text-muted)',
      },
    }, '⏱ ' + warning);
  }

  async function loadSentiment() {
    const container = $('sentiment-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('sentiment/analysis');
      container.innerHTML = '';

      // _meta.is_mock=true 表示采集降级；_meta.warning 表示缓存过期等
      var meta = data._meta || {};
      if (meta.is_mock) {
        container.append(renderCookieAlert());
      }
      if (meta.warning) {
        container.append(renderStaleAlert(meta.warning));
      }

      const score = data.composite_score;
      const level = data.level || '--';
      const advice = data.advice || {};
      // factors 后端返回的是 dict（按权重 key），转换为数组便于渲染
      const factorDict = data.factors || {};
      const FACTOR_LABELS = {
        text_sentiment: '社区情绪',
        fund_flow: '资金面',
        market_breadth: '市场面',
        technical: '技术面',
        emotion_strength: '情绪强度',
      };
      const factors = Object.keys(factorDict).map(function (k) {
        var f = factorDict[k] || {};
        return {
          key: k,
          name: FACTOR_LABELS[k] || k,
          score: typeof f.score === 'number' ? (f.score * 100) : f.score,
          weight: f.weight,
        };
      });

      // composite_score 是 0-1 的浮点（后端格式化为 :.0%），这里 ×100 显示为整数
      const score100 = score != null ? Math.round(Number(score) * 100) : null;
      const scoreEl = el('div', {
        className: 'sentiment-score',
        style: { fontSize: '36px', fontWeight: '700', color: scoreColor(score100), lineHeight: '1.2', marginBottom: '4px' },
      }, score100 != null ? String(score100) : '--');

      const levelEl = el('div', {
        style: { fontSize: '14px', color: 'var(--text-secondary)', marginBottom: '12px' },
      }, '情绪等级：' + level);

      const adviceNodes = [];

      // 完整 HTML 报告下载入口（调用 /sentiment/report/latest 拿最新文件名）
      var reportBtn = el('button', {
        className: 'btn btn-secondary btn-sm',
        style: { marginBottom: '12px' },
        title: '后端 sentiment/ 模块每次分析生成的 Jinja2 可视化报告',
      }, '📄 查看完整报告');
      reportBtn.addEventListener('click', async function () {
        reportBtn.disabled = true;
        var orig = reportBtn.textContent;
        reportBtn.textContent = '获取中…';
        try {
          var info = await api('sentiment/report/latest');
          // SECURITY: 协议白名单 — `download_url` 来自后端 JSON，若被
          // 污染成 `javascript:alert(1)` 会在 window.open 中执行。
          var url = info && info.download_url;
          if (url && /^(https?:|\/)/i.test(url)) {
            window.open(url, '_blank', 'noopener');
          } else if (url) {
            alert('报告链接被拒：协议非法');
          } else {
            alert('暂无报告文件');
          }
        } catch (err) {
          alert('无法获取报告：' + err.message);
        } finally {
          reportBtn.disabled = false;
          reportBtn.textContent = orig;
        }
      });
      adviceNodes.push(reportBtn);

      if (advice.action || advice.direction) {
        const actionColor = ({
          '加仓': 'var(--rise)', '买入': 'var(--rise)', '做多': 'var(--rise)',
          '减仓': 'var(--fall)', '卖出': 'var(--fall)', '做空': 'var(--fall)',
          '观望': 'var(--warning)', '持仓': 'var(--text-secondary)',
        })[advice.action] || 'var(--text-secondary)';

        adviceNodes.push(
          el('div', { style: { fontSize: '13px', marginBottom: '14px' } },
            el('span', { style: { color: 'var(--text-secondary)' } }, '操作建议：'),
            el('span', { style: { fontWeight: '600', color: actionColor } }, advice.action || ''),
            advice.direction ? el('span', { style: { marginLeft: '6px', color: 'var(--text-muted)' } }, advice.direction) : null,
          ),
        );
      }

      const factorList = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '8px' } });
      factors.forEach(function (f) {
        const s = Number(f.score) || 0;
        const barCls = scoreBarColor(s);
        factorList.append(
          el('div', {},
            el('div', { style: { display: 'flex', justifyContent: 'space-between', fontSize: '12px', marginBottom: '3px' } },
              el('span', { style: { color: 'var(--text-secondary)' } }, f.name || '--'),
              el('span', { style: { fontWeight: '600', color: 'var(--text-primary)' } }, String(Math.round(s))),
            ),
            el('div', { className: 'progress' },
              el('div', {
                className: 'progress-bar' + (barCls ? ' ' + barCls : ''),
                style: { width: Math.min(100, Math.max(0, s)) + '%' },
              }),
            ),
          ),
        );
      });

      container.append(scoreEl, levelEl, ...adviceNodes, factorList);
    } catch (err) {
      console.error('[dashboard] sentiment error:', err);
      // 后端 503 时 body.error 告诉我们原因（"缓存不存在..." / "缓存已过期..."）
      var reason = '暂无情绪数据';
      if (err && err.body) {
        try {
          var j = JSON.parse(err.body);
          if (j.error) reason = j.error;
        } catch (_) { /* body 不是 JSON */ }
      }
      renderSentimentEmpty(container, reason);
    }
  }

  /* ---- 3. 红K线 TOP ---- */

  async function loadKlineTop() {
    const container = $('kline-top-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('kline/top?by=consecutive&limit=8');
      const items = data.items || data || [];
      renderTable(container, [
        { key: 'code', label: '代码', width: '70px' },
        { key: 'name', label: '名称', width: '80px' },
        { key: 'consecutive_red_days', label: '连续红K', align: 'right', width: '70px' },
        { key: 'red_days_in_period', label: '30日红K', align: 'right', width: '70px' },
        {
          key: 'period_change_pct', label: '涨幅', align: 'right', width: '80px',
          render: function (v) {
            // period_change_pct 已经是百分比（如 17.34 表示 17.34%），不要再乘 100
            var p = formatPctValue(v);
            return el('span', { className: p.className }, p.text);
          },
        },
      ], items, { emptyText: '暂无红K线数据' });
    } catch (err) {
      console.error('[dashboard] kline top error:', err);
      container.innerHTML = '';
      showEmpty(container, '暂无红K线数据');
    }
  }

  /* ---- 4. 最新快讯 ---- */

  function formatFlashTime(ts) {
    if (!ts) return '';
    var d = new Date(typeof ts === 'number' ? ts * 1000 : ts);
    if (isNaN(d)) return '';
    var h = String(d.getHours()).padStart(2, '0');
    var m = String(d.getMinutes()).padStart(2, '0');
    return h + ':' + m;
  }

  async function loadFlashNews() {
    const container = $('flash-latest-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('sources/ths_flash/latest?limit=5');
      const items = data.items || data || [];
      if (!items.length) {
        showEmpty(container, '暂无快讯');
        return;
      }
      container.innerHTML = '';
      const list = el('div', { className: 'flash-list', style: { display: 'flex', flexDirection: 'column', gap: '0' } });
      items.forEach(function (item) {
        const time = formatFlashTime(item.create_time);
        const summary = item.summary || '';
        const row = el('div', {
          style: {
            padding: '10px 0', borderBottom: '1px solid var(--border)', cursor: summary ? 'pointer' : 'default',
          },
        },
          el('div', { style: { display: 'flex', gap: '10px', alignItems: 'flex-start' } },
            el('span', { style: { fontSize: '12px', color: 'var(--text-muted)', whiteSpace: 'nowrap', lineHeight: '1.6' } }, time),
            el('span', { style: { fontSize: '13px', color: 'var(--text-primary)', lineHeight: '1.6' } }, item.title || '--'),
          ),
        );

        if (summary) {
          const detail = el('div', {
            style: {
              display: 'none', fontSize: '12px', color: 'var(--text-secondary)',
              padding: '6px 0 2px 44px', lineHeight: '1.5',
            },
          }, summary);
          row.append(detail);
          row.addEventListener('click', function () {
            detail.style.display = detail.style.display === 'none' ? 'block' : 'none';
          });
        }

        list.append(row);
      });
      container.append(list);
    } catch (err) {
      console.error('[dashboard] flash news error:', err);
      showError(container, '快讯加载失败');
    }
  }

  /* ---- 5. 热门题材 ---- */

  function openTopicModal(topicId, plateName) {
    // 模态框：标题 + 驱动逻辑 + 成分股表
    var backdrop = el('div', { className: 'modal-backdrop show' });
    var loading = el('div', { className: 'state-loading' },
      el('span', { className: 'spinner' }),
      el('span', {}, '加载题材详情…'));
    var body = el('div', { id: 'topic-modal-body', style: { minHeight: '160px' } }, loading);

    var closeBtn = el('button', { className: 'btn btn-secondary' }, '关闭');
    closeBtn.addEventListener('click', function () {
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    });

    var modal = el('div', { className: 'modal', style: { maxWidth: '640px' } },
      el('div', { className: 'modal-header' },
        el('h3', { style: { fontFamily: 'var(--font-serif)', fontSize: '18px' } },
          '🎯 ' + (plateName || '题材详情')),
      ),
      body,
      el('div', { className: 'modal-footer' }, closeBtn),
    );
    backdrop.append(modal);
    backdrop.addEventListener('click', function (e) {
      if (e.target === backdrop) closeBtn.click();
    });
    document.body.append(backdrop);

    // 拉详情
    api('sources/yp_topic/item/' + encodeURIComponent(topicId))
      .then(function (data) {
        body.innerHTML = '';
        // 元信息行
        body.append(el('div', {
          style: {
            display: 'flex', gap: '8px', flexWrap: 'wrap',
            fontSize: '12px', color: 'var(--text-muted)', marginBottom: '10px',
          },
        },
          el('span', {}, '日期 ' + (data.date || '-')),
          el('span', {}, '· ' + (data.plate_code || '')),
          el('span', { className: 'badge badge-primary' },
            (data.cons_total != null ? data.cons_total + '只' : '')),
        ));
        // 驱动逻辑
        if (data.drive_logic) {
          body.append(el('div', {
            style: {
              background: 'var(--bg-subtle)',
              padding: '10px 12px',
              borderRadius: '6px',
              fontSize: '13px',
              color: 'var(--text-soft)',
              lineHeight: 1.6,
              marginBottom: '12px',
            },
          }, data.drive_logic));
        }
        // 成分股
        var stocks = data.stocks || [];
        body.append(el('div', {
          style: { fontSize: '13px', fontWeight: '600', marginBottom: '6px', color: 'var(--text)' },
        }, '成分股（' + stocks.length + '）'));

        if (!stocks.length) {
          body.append(el('div', { className: 'state-empty', style: { padding: '20px' } },
            '该题材暂无成分股'));
          return;
        }
        renderTable(body, [
          { key: 'rank',   label: '#', width: '40px',  align: 'right' },
          { key: 'code',   label: '代码', width: '90px' },
          { key: 'name',   label: '名称', width: '110px' },
          { key: 'reason', label: '入选理由',
            render: function (v) { return v || '-'; } },
        ], stocks);
      })
      .catch(function (err) {
        body.innerHTML = '';
        body.append(el('div', { className: 'state-error', style: { padding: '20px' } },
          '加载失败：' + (err.message || '未知错误')));
      });
  }

  async function loadHotTopics() {
    const container = $('topics-latest-content');
    if (!container) return;
    showLoading(container);
    try {
      const data = await api('sources/yp_topic/latest?limit=5');
      const items = data.items || data || [];
      if (!items.length) {
        showEmpty(container, '暂无热门题材');
        return;
      }
      container.innerHTML = '';
      const list = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '0' } });
      items.forEach(function (item) {
        var row = el('div', {
          style: {
            padding: '10px 0',
            borderBottom: '1px solid var(--border)',
            cursor: 'pointer',
            transition: 'background var(--t)',
          },
          title: '点击查看完整成分股',
        },
          el('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' } },
            el('span', { style: { fontSize: '14px', fontWeight: '600', color: 'var(--text-primary)' } }, item.plate_name || '--'),
            el('span', {
              className: 'badge badge-primary',
              style: { fontSize: '11px' },
            }, (item.cons_total != null ? item.cons_total + '只' : '')),
            el('span', {
              style: { marginLeft: 'auto', fontSize: '12px', color: 'var(--text-muted)' },
            }, '›'),
          ),
          item.drive_logic
            ? el('div', { style: { fontSize: '12px', color: 'var(--text-secondary)', lineHeight: '1.5' } },
                item.drive_logic.length > 80 ? item.drive_logic.slice(0, 80) + '…' : item.drive_logic)
            : null,
        );
        row.addEventListener('mouseenter', function () { row.style.background = 'var(--bg-subtle)'; });
        row.addEventListener('mouseleave', function () { row.style.background = ''; });
        row.addEventListener('click', function () { openTopicModal(item.id, item.plate_name); });
        list.append(row);
      });
      container.append(list);
    } catch (err) {
      console.error('[dashboard] hot topics error:', err);
      showError(container, '题材加载失败');
    }
  }

  /* ---- 6. 更新时间 ---- */

  function updateTime() {
    const el = $('dashboard-update-time');
    if (!el) return;
    var d = new Date();
    el.textContent = '更新于 ' + d.toLocaleString('zh-CN', {
      month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit',
      hour12: false,
    });
  }

  window.FD.registerPage('dashboard', initDashboard);
})();
