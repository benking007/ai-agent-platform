/**
 * 资金流全景图 · 人工维护清单页
 * 后端：GET/POST /api/v1/composite/macro-economy-flow/manual
 * 功能：列出全部人工字段（C 类估算 + D 类叙事），可修正 value、可录入新字段；
 *       自动化字段（auto=true）只读展示。保存写覆盖层，不直接改切片。
 * 模式：IIFE + FD.registerPage('economy-flow-manual', init)，原生 ES5/ES6
 */
(function () {
  var FD = window.FD;
  if (!FD) return;
  var el = FD.el;
  var apiRaw = FD.api;

  var MANUAL_PATH = '/api/v1/composite/macro-economy-flow/manual';

  function formatApiDetail(detail) {
    if (detail == null || detail === '') return '';
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail.map(function (item) {
        if (typeof item === 'string') return item;
        if (!item || typeof item !== 'object') return '';
        var loc = Array.isArray(item.loc) ? item.loc.join('.') : '';
        var msg = item.msg || item.message || '';
        if (String(loc).toLowerCase().indexOf('year') !== -1) {
          return '年份无效：' + (msg || '超出范围');
        }
        return msg || loc;
      }).filter(Boolean).join('；');
    }
    if (typeof detail === 'object') {
      return detail.msg || detail.message || detail.error || '';
    }
    return String(detail);
  }

  function api(path, options) {
    return apiRaw(path, options).catch(function (err) {
      var mapped = '';
      if (err && err.status === 422) {
        try {
          var j = JSON.parse(err.body || '');
          mapped = formatApiDetail(j && j.detail);
        } catch (_) { /* ignore */ }
      }
      if (mapped) {
        var wrapped = new Error(mapped);
        wrapped.status = err.status;
        wrapped.body = err.body;
        throw wrapped;
      }
      throw err;
    });
  }

  function init() {
    var root = document.getElementById('economy-flow-manual-root');
    if (!root) return;
    root.innerHTML = '';
    root.appendChild(
      el('div', { className: 'efm-toolbar' },
        el('select', { id: 'efm-year', style: 'padding:4px 8px;border-radius:6px;border:1px solid var(--border-soft);background:var(--bg-subtle);color:var(--text)' }),
        el('button', { id: 'efm-reload', style: 'margin-left:8px;padding:4px 12px;border-radius:6px;border:1px solid var(--accent);background:var(--accent-soft);color:var(--accent-hover);cursor:pointer' }, '刷新'),
        el('span', { style: 'margin-left:12px;color:var(--text-muted);font-size:12px' }, '修正/录入写入人工覆盖层（manual_overrides_<year>.json），不直接改切片；自动化字段只读'),
      ),
    );
    var list = el('div', { id: 'efm-list', style: 'margin-top:12px' });
    root.appendChild(list);

    var yearSel = document.getElementById('efm-year');
    document.getElementById('efm-reload').addEventListener('click', loadList);

    yearSel.addEventListener('change', loadList);

    // 初始加载：拉一次拿可用年份
    loadYears();

    function loadYears() {
      api('/composite/macro-economy-flow/manual')
        .then(function (d) {
          yearSel.innerHTML = '';
          if (!d || d.success === false) {
            list.innerHTML = '';
            list.appendChild(showError((d && d.error) || '暂无年度切片'));
            return;
          }
          var years = (d.availableYears && d.availableYears.length)
            ? d.availableYears
            : (d.year ? [d.year] : []);
          if (!years.length) {
            list.innerHTML = '';
            list.appendChild(showError('暂无年度切片'));
            return;
          }
          years.forEach(function (y) {
            var opt = document.createElement('option');
            opt.value = y;
            opt.textContent = y + ' 年';
            if (Number(y) === Number(d.year)) opt.selected = true;
            yearSel.appendChild(opt);
          });
          loadList();
        })
        .catch(function (err) {
          list.innerHTML = '';
          list.appendChild(showError(String((err && err.message) || err || '暂无年度切片')));
        });
    }

    function loadList() {
      var year = yearSel.value;
      if (!year) {
        list.innerHTML = '';
        list.appendChild(showError('暂无年度切片'));
        return;
      }
      list.innerHTML = '';
      list.appendChild(el('div', { style: 'color:var(--text-muted);padding:12px' }, '加载中…'));
      api(MANUAL_PATH + '?year=' + year)
        .then(function (d) {
          renderList(d);
        })
        .catch(function (err) {
          list.innerHTML = '';
          list.appendChild(showError(String((err && err.message) || err)));
        });
    }

    function renderList(d) {
      if (!d || d.success === false) {
        list.innerHTML = '';
        list.appendChild(showError((d && d.error) || '加载失败'));
        return;
      }
      list.innerHTML = '';
      var nodes = d.nodes || [];

      // 汇总条
      var manualCount = 0;
      nodes.forEach(function (n) {
        (n.stats || []).forEach(function (s) {
          if (!s.auto) manualCount++;
        });
      });
      list.appendChild(
        el('div', { className: 'efm-summary', style: 'padding:10px 12px;background:var(--bg-card);border:1px solid var(--border-soft);border-radius:8px;margin-bottom:12px;color:var(--text-soft);font-size:13px' },
          '共 ' + nodes.length + ' 个主体 · 人工字段 ' + manualCount + ' 条（可修正/录入）· 自动化字段 ' + countAuto(nodes) + ' 条（只读）',
        ),
      );

      nodes.forEach(function (n) {
        list.appendChild(buildNodeCard(n, d.manualOverrides || {}));
      });
    }

    function countAuto(nodes) {
      var c = 0;
      nodes.forEach(function (n) {
        (n.stats || []).forEach(function (s) {
          if (s.auto) c++;
        });
      });
      return c;
    }

    function isOverridden(overrides, nodeId, label) {
      var nodeOv = overrides[nodeId];
      return !!(nodeOv && typeof nodeOv === 'object' && nodeOv[label] && nodeOv[label].value !== undefined);
    }

    function buildNodeCard(n, overrides) {
      var card = el('div', {
        className: 'efm-node-card',
        style: 'border:1px solid var(--border-soft);border-radius:10px;margin-bottom:14px;background:var(--bg-card);overflow:hidden',
      });
      var head = el('div', {
        style: 'padding:10px 14px;background:var(--bg-subtle);border-bottom:1px solid var(--border-soft);font-weight:600;color:var(--text);display:flex;justify-content:space-between;align-items:center',
      });
      head.appendChild(el('span', {}, n.name + '（' + n.id + '）'));
      if (n.tagline) {
        head.appendChild(el('span', { style: 'font-weight:400;color:var(--text-muted);font-size:12px' }, n.tagline));
      }
      card.appendChild(head);

      var narrOver = n.overridden || {};
      var narr = el('div', { style: 'padding:10px 14px;border-bottom:1px solid var(--border-soft)' });
      narr.appendChild(
        el('div', { style: 'font-size:12px;color:var(--text-muted);margin-bottom:6px' }, '叙事字段（D 类，人工）'),
      );
      [['tagline', '定位语'], ['role', '职能描述']].forEach(function (pair) {
        var key = pair[0];
        var label = pair[1];
        var input = el('input', {
          value: n[key] || '',
          placeholder: label + '（可留空不改）',
          style: 'width:100%;margin-bottom:0;padding:5px 8px;border-radius:6px;border:1px solid var(--border-soft);background:var(--bg-subtle);color:var(--text);font-size:12px',
        });
        input.dataset.kind = 'node';
        input.dataset.node = n.id;
        input.dataset.label = key;
        input.dataset.original = n[key] || '';
        var saveBtn = el('button', {
          style: 'padding:3px 10px;border-radius:6px;border:1px solid var(--accent);background:var(--accent-soft);color:var(--accent-hover);cursor:pointer;font-size:12px;flex-shrink:0',
        }, '保存');
        saveBtn.addEventListener('click', function () {
          saveNarrative(saveBtn, input, key);
        });
        var narrRow = el('div', { style: 'display:flex;align-items:center;gap:8px;margin-bottom:6px' },
          el('span', { style: 'color:var(--text-soft);font-size:12px;width:56px;flex-shrink:0' }, label),
          input,
          saveBtn,
        );
        if (narrOver[key] || isOverridden(overrides, n.id, key)) {
          var revNarr = el('button', {
            style: 'padding:3px 10px;border-radius:6px;border:1px solid var(--warning);background:var(--bg-subtle);color:var(--warning);cursor:pointer;font-size:12px;flex-shrink:0',
          }, '恢复原值');
          revNarr.addEventListener('click', function () {
            revertOne(revNarr, n.id, key);
          });
          narrRow.appendChild(revNarr);
        }
        narr.appendChild(narrRow);
      });
      card.appendChild(narr);

      // stats 表格
      var stats = n.stats || [];
      if (stats.length === 0) return card;
      var tbl = el('table', { style: 'width:100%;border-collapse:collapse;font-size:12px' });
      var thead = el('thead', {},
        el('tr', {},
          th('指标', '12%'), th('当前值', '34%'), th('新值（修正/录入）', '40%'), th('状态', '14%'),
        ),
      );
      tbl.appendChild(thead);
      var tbody = el('tbody');
      stats.forEach(function (s) {
        var tr = document.createElement('tr');
        tr.style.borderTop = '1px solid var(--border-soft)';

        // 指标名
        var tdName = td(s.label);
        if (s.auto) {
          tdName.style.color = 'var(--text-muted)';
          tdName.title = '自动化字段（key=' + (s.key || '') + '），只读';
        } else {
          tdName.style.color = 'var(--warning)';
        }
        tr.appendChild(tdName);

        // 当前值
        var tdVal = td(s.value || '');
        tdVal.style.color = 'var(--text-soft)';
        tr.appendChild(tdVal);

        // 新值输入
        var input = el('input', {
          placeholder: s.auto ? '（自动化，只读）' : (s.value || '输入新值'),
          style: 'width:96%;padding:5px 8px;border-radius:6px;border:1px solid var(--border-soft);background:var(--bg-subtle);color:var(--text);font-size:12px',
        });
        input.disabled = !!s.auto;
        if (s.auto) input.style.opacity = '0.5';
        input.dataset.kind = 'stat';
        input.dataset.node = n.id;
        input.dataset.label = s.label;
        input.dataset.original = s.value || '';
        input.dataset.auto = s.auto ? '1' : '';
        var tdIn = td('');
        tdIn.appendChild(input);
        tr.appendChild(tdIn);

        // 状态/保存
        var tdSave = td('');
        var actions = el('div', { style: 'display:flex;gap:6px;flex-wrap:wrap;align-items:center' });
        if (!s.auto) {
          var btn = el('button', {
            style: 'padding:3px 10px;border-radius:6px;border:1px solid var(--accent);background:var(--accent-soft);color:var(--accent-hover);cursor:pointer;font-size:12px',
          }, '保存');
          btn.addEventListener('click', function () {
            saveOne(btn, input);
          });
          actions.appendChild(btn);
        } else {
          actions.appendChild(el('span', { style: 'color:var(--text-muted)' }, '自动'));
        }
        if (isOverridden(overrides, n.id, s.label)) {
          var rev = el('button', {
            style: 'padding:3px 10px;border-radius:6px;border:1px solid var(--warning);background:var(--bg-subtle);color:var(--warning);cursor:pointer;font-size:12px',
          }, '恢复原值');
          rev.addEventListener('click', function () {
            revertOne(rev, n.id, s.label);
          });
          actions.appendChild(rev);
        }
        tdSave.appendChild(actions);
        tr.appendChild(tdSave);

        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      card.appendChild(tbl);

      // 录入新字段
      var addRow = el('div', { style: 'padding:8px 14px;border-top:1px solid var(--border-soft);display:flex;gap:8px;align-items:center;flex-wrap:wrap' });
      var addLabel = el('input', { placeholder: '新指标名（录入）', style: 'width:180px;padding:5px 8px;border-radius:6px;border:1px solid var(--border-soft);background:var(--bg-subtle);color:var(--text);font-size:12px' });
      var addValue = el('input', { placeholder: '新值', style: 'width:240px;padding:5px 8px;border-radius:6px;border:1px solid var(--border-soft);background:var(--bg-subtle);color:var(--text);font-size:12px' });
      var addBtn = el('button', { style: 'padding:5px 12px;border-radius:6px;border:1px solid var(--accent);background:var(--accent-soft);color:var(--accent-hover);cursor:pointer;font-size:12px' }, '录入新字段');
      addBtn.addEventListener('click', function () {
        var label = addLabel.value.trim();
        var value = addValue.value.trim();
        if (!label || !value) {
          toast('请填写指标名与新值', 'warn');
          return;
        }
        var exists = (n.stats || []).some(function (s) { return s.label === label; });
        var autoHit = (n.stats || []).some(function (s) { return s.label === label && s.auto; });
        if (autoHit) {
          toast('自动化字段不可人工覆盖', 'warn');
          return;
        }
        if (exists && !window.confirm('将覆盖已有指标')) return;
        addBtn.disabled = true;
        addBtn.textContent = '保存中…';
        api(MANUAL_PATH, {
          method: 'POST',
          body: JSON.stringify({ year: Number(yearSel.value), updates: [{ node: n.id, label: label, value: value }] }),
        }).then(function (r) {
          addBtn.disabled = false;
          addBtn.textContent = '录入新字段';
          if (r && r.success) {
            toast('已录入：' + n.id + ' · ' + label, 'ok');
            addLabel.value = '';
            addValue.value = '';
            loadList();
          } else {
            toast((r && r.error) || '录入失败', 'warn');
          }
        }).catch(function (err) {
          addBtn.disabled = false;
          addBtn.textContent = '录入新字段';
          toast(String((err && err.message) || err), 'warn');
        });
      });
      addRow.appendChild(addLabel);
      addRow.appendChild(addValue);
      addRow.appendChild(addBtn);
      card.appendChild(addRow);

      return card;
    }

    function saveNarrative(btn, input, field) {
      var node = input.dataset.node;
      var value = input.value.trim();
      if (!value) {
        toast('叙事内容不能为空', 'warn');
        return;
      }
      if (value === (input.dataset.original || '')) {
        toast('值未变化', 'warn');
        return;
      }
      btn.disabled = true;
      btn.textContent = '保存中…';
      api(MANUAL_PATH, {
        method: 'POST',
        body: JSON.stringify({
          year: Number(yearSel.value),
          updates: [{ node: node, field: field, value: value }],
        }),
      }).then(function (r) {
        btn.disabled = false;
        btn.textContent = '保存';
        if (r && r.success) {
          toast('已保存：' + node + ' · ' + field, 'ok');
          input.dataset.original = value;
          loadList();
        } else {
          toast((r && r.error) || '保存失败', 'warn');
        }
      }).catch(function (err) {
        btn.disabled = false;
        btn.textContent = '保存';
        toast(String((err && err.message) || err), 'warn');
      });
    }

    function saveOne(btn, input) {
      var node = input.dataset.node;
      var label = input.dataset.label;
      var value = input.value.trim();
      if (!value) {
        toast('新值不能为空', 'warn');
        return;
      }
      if (value === input.dataset.original) {
        toast('值未变化', 'warn');
        return;
      }
      if (input.disabled || input.dataset.auto === '1') {
        if (!window.confirm('该字段为自动化字段，确认仍要覆盖？')) return;
      }
      btn.disabled = true;
      btn.textContent = '保存中…';
      api(MANUAL_PATH, {
        method: 'POST',
        body: JSON.stringify({ year: Number(yearSel.value), updates: [{ node: node, label: label, value: value }] }),
      }).then(function (r) {
        btn.disabled = false;
        btn.textContent = '保存';
        if (r && r.success) {
          toast('已保存：' + node + ' · ' + label, 'ok');
          input.dataset.original = value;
          loadList();
        } else {
          toast((r && r.error) || '保存失败', 'warn');
        }
      }).catch(function (err) {
        btn.disabled = false;
        btn.textContent = '保存';
        toast(String((err && err.message) || err), 'warn');
      });
    }

    function revertOne(btn, node, label) {
      btn.disabled = true;
      btn.textContent = '回滚中…';
      api(MANUAL_PATH, {
        method: 'POST',
        body: JSON.stringify({ year: Number(yearSel.value), op: 'revert', node: node, label: label }),
      }).then(function (r) {
        btn.disabled = false;
        btn.textContent = '恢复原值';
        if (r && r.success) {
          toast('已恢复：' + node + ' · ' + label, 'ok');
          loadList();
        } else {
          toast((r && r.error) || '回滚失败', 'warn');
        }
      }).catch(function (err) {
        btn.disabled = false;
        btn.textContent = '恢复原值';
        toast(String((err && err.message) || err), 'warn');
      });
    }

    function th(t, w) {
      var c = document.createElement('th');
      c.textContent = t;
      c.style.cssText = 'text-align:left;padding:6px 10px;color:var(--text-muted);font-weight:600;width:' + w;
      return c;
    }

    function td(t) {
      var c = document.createElement('td');
      c.style.cssText = 'padding:6px 10px;vertical-align:middle';
      if (t) c.textContent = t;
      return c;
    }

    function toast(msg, kind) {
      var box = document.getElementById('efm-toast');
      if (!box) {
        box = el('div', { id: 'efm-toast', style: 'position:fixed;top:70px;right:24px;z-index:9999;padding:10px 16px;border-radius:8px;font-size:13px;transition:opacity .3s' });
        document.body.appendChild(box);
      }
      box.style.background = kind === 'ok' ? 'var(--bg-subtle)' : 'var(--bg-subtle)';
      box.style.border = '1px solid ' + (kind === 'ok' ? 'var(--success)' : 'var(--danger)');
      box.style.color = kind === 'ok' ? 'var(--success)' : 'var(--danger)';
      box.textContent = msg;
      box.style.opacity = '1';
      clearTimeout(box._t);
      box._t = setTimeout(function () { box.style.opacity = '0'; }, 2600);
    }

    function showError(msg) {
      return el('div', { style: 'padding:16px;color:var(--danger);border:1px solid var(--border);border-radius:8px;background:var(--bg-card)' }, msg);
    }

    return function cleanupEconomyFlowManual() {
      var box = document.getElementById('efm-toast');
      if (box && box.parentNode) box.parentNode.removeChild(box);
    };
  }

  window.FD.registerPage('economy-flow-manual', init);
})();
