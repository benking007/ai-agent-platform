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
  var api = FD.api;

  var MANUAL_PATH = '/api/v1/composite/macro-economy-flow/manual';

  function init() {
    var root = document.getElementById('economy-flow-manual-root');
    if (!root) return;
    root.innerHTML = '';
    root.appendChild(
      el('div', { className: 'efm-toolbar' },
        el('select', { id: 'efm-year', style: 'padding:4px 8px;border-radius:6px;border:1px solid #2a2a2e;background:#1c1c1e;color:#d7dce6' }),
        el('button', { id: 'efm-reload', style: 'margin-left:8px;padding:4px 12px;border-radius:6px;border:1px solid #3a6ea5;background:#1c2a3a;color:#9ec5ff;cursor:pointer' }, '刷新'),
        el('span', { style: 'margin-left:12px;color:#5c6575;font-size:12px' }, '修正/录入写入人工覆盖层（manual_overrides_<year>.json），不直接改切片；自动化字段只读'),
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
          if (!d || !d.year) return;
          yearSel.innerHTML = '';
          var opt = document.createElement('option');
          opt.value = d.year;
          opt.textContent = d.year + ' 年';
          yearSel.appendChild(opt);
          loadList();
        })
        .catch(function (err) {
          list.innerHTML = '';
          list.appendChild(showError(String((err && err.message) || err)));
        });
    }

    function loadList() {
      var year = yearSel.value;
      list.innerHTML = '';
      list.appendChild(el('div', { style: 'color:#5c6575;padding:12px' }, '加载中…'));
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
        el('div', { className: 'efm-summary', style: 'padding:10px 12px;background:#14161a;border:1px solid #2a2a2e;border-radius:8px;margin-bottom:12px;color:#9aa4b5;font-size:13px' },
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

    function buildNodeCard(n, overrides) {
      var card = el('div', {
        className: 'efm-node-card',
        style: 'border:1px solid #2a2a2e;border-radius:10px;margin-bottom:14px;background:#121418;overflow:hidden',
      });
      var head = el('div', {
        style: 'padding:10px 14px;background:#181a1f;border-bottom:1px solid #2a2a2e;font-weight:600;color:#d7dce6;display:flex;justify-content:space-between;align-items:center',
      });
      head.appendChild(el('span', {}, n.name + '（' + n.id + '）'));
      var tagline = n.tagline ? el('span', { style: 'font-weight:400;color:#7d8798;font-size:12px' }, n.tagline) : null;
      if (tagline) head.appendChild(tagline);
      card.appendChild(head);

      // tagline / role 修正
      var narr = el('div', { style: 'padding:10px 14px;border-bottom:1px solid #1e2026' });
      narr.appendChild(
        el('div', { style: 'font-size:12px;color:#7d8798;margin-bottom:6px' }, '叙事字段（D 类，人工）'),
      );
      [['tagline', '定位语'], ['role', '职能描述']].forEach(function (pair) {
        var key = pair[0], label = pair[1];
        var input = el('input', {
          value: n[key] || '',
          placeholder: label + '（可留空不改）',
          style: 'width:100%;margin-bottom:6px;padding:5px 8px;border-radius:6px;border:1px solid #2a2a2e;background:#1c1c1e;color:#d7dce6;font-size:12px',
        });
        input.dataset.kind = 'node';
        input.dataset.node = n.id;
        input.dataset.label = key;
        narr.appendChild(
          el('div', { style: 'display:flex;align-items:center;gap:8px' },
            el('span', { style: 'color:#9aa4b5;font-size:12px;width:56px;flex-shrink:0' }, label),
            input,
          ),
        );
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
        tr.style.borderTop = '1px solid #1e2026';

        // 指标名
        var tdName = td(s.label);
        if (s.auto) {
          tdName.style.color = '#5c6575';
          tdName.title = '自动化字段（key=' + (s.key || '') + '），只读';
        } else {
          tdName.style.color = '#e0b34e';
        }
        tr.appendChild(tdName);

        // 当前值
        var tdVal = td(s.value || '');
        tdVal.style.color = '#9aa4b5';
        tr.appendChild(tdVal);

        // 新值输入
        var input = el('input', {
          placeholder: s.auto ? '（自动化，只读）' : (s.value || '输入新值'),
          style: 'width:96%;padding:5px 8px;border-radius:6px;border:1px solid #2a2a2e;background:#1c1c1e;color:#d7dce6;font-size:12px',
        });
        input.disabled = !!s.auto;
        if (s.auto) input.style.opacity = '0.5';
        input.dataset.kind = 'stat';
        input.dataset.node = n.id;
        input.dataset.label = s.label;
        input.dataset.original = s.value || '';
        var tdIn = td('');
        tdIn.appendChild(input);
        tr.appendChild(tdIn);

        // 状态/保存
        var tdSave = td('');
        if (!s.auto) {
          var btn = el('button', {
            style: 'padding:3px 10px;border-radius:6px;border:1px solid #3a6ea5;background:#1c2a3a;color:#9ec5ff;cursor:pointer;font-size:12px',
          }, '保存');
          btn.addEventListener('click', function () {
            saveOne(btn, input);
          });
          tdSave.appendChild(btn);
        } else {
          tdSave.textContent = '自动';
          tdSave.style.color = '#5c6575';
        }
        tr.appendChild(tdSave);

        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      card.appendChild(tbl);

      // 录入新字段
      var addRow = el('div', { style: 'padding:8px 14px;border-top:1px solid #1e2026;display:flex;gap:8px;align-items:center;flex-wrap:wrap' });
      var addLabel = el('input', { placeholder: '新指标名（录入）', style: 'width:180px;padding:5px 8px;border-radius:6px;border:1px solid #2a2a2e;background:#1c1c1e;color:#d7dce6;font-size:12px' });
      var addValue = el('input', { placeholder: '新值', style: 'width:240px;padding:5px 8px;border-radius:6px;border:1px solid #2a2a2e;background:#1c1c1e;color:#d7dce6;font-size:12px' });
      var addBtn = el('button', { style: 'padding:5px 12px;border-radius:6px;border:1px solid #3a6ea5;background:#1c2a3a;color:#9ec5ff;cursor:pointer;font-size:12px' }, '录入新字段');
      addBtn.addEventListener('click', function () {
        var label = addLabel.value.trim();
        var value = addValue.value.trim();
        if (!label || !value) {
          toast('请填写指标名与新值', 'warn');
          return;
        }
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

    function th(t, w) {
      var c = document.createElement('th');
      c.textContent = t;
      c.style.cssText = 'text-align:left;padding:6px 10px;color:#7d8798;font-weight:600;width:' + w;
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
      box.style.background = kind === 'ok' ? '#1c3a2a' : '#3a1c1c';
      box.style.border = '1px solid ' + (kind === 'ok' ? '#2f6a45' : '#6a2f2f');
      box.style.color = kind === 'ok' ? '#7ddba0' : '#e08a8a';
      box.textContent = msg;
      box.style.opacity = '1';
      clearTimeout(box._t);
      box._t = setTimeout(function () { box.style.opacity = '0'; }, 2600);
    }

    function showError(msg) {
      return el('div', { style: 'padding:16px;color:#e08a8a;border:1px solid #3a2a2a;border-radius:8px;background:#1a1414' }, msg);
    }
  }

  window.FD.registerPage('economy-flow-manual', init);
})();
