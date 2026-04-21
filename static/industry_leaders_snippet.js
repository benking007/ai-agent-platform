/* industry_leaders 面板逻辑 — 独立模块，挂载到 #panel-industry */
(function () {
  "use strict";
  var BASE = "/api/v1/industry-leaders";

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function fmt(v, def) { return (v == null || v === "") ? (def || "") : v; }

  // ========= 行业树 =========
  var industriesCache = null;
  function loadIndustries() {
    if (industriesCache) return Promise.resolve(industriesCache);
    return fetch(BASE + "/categories")
      .then(function (r) { return r.json(); })
      .then(function (j) { industriesCache = j.industries || []; return industriesCache; });
  }

  function renderTree(inds) {
    var tree = $("il-tree");
    if (!tree) return;
    tree.innerHTML = "";
    var byParent = {};
    inds.forEach(function (i) {
      var p = i.parent_code || "_root";
      (byParent[p] = byParent[p] || []).push(i);
    });
    function build(parent, container) {
      var arr = (byParent[parent] || []).slice().sort(function (a, b) {
        return (a.code || "").localeCompare(b.code || "");
      });
      if (!arr.length) return;
      var ul = el("ul", "il-tree-ul");
      arr.forEach(function (item) {
        var li = el("li", "il-tree-li");
        var a = el("span", "il-tree-node");
        a.textContent = item.code + " · " + item.name;
        a.title = "点击查看龙头";
        a.dataset.code = item.code;
        a.addEventListener("click", function () {
          $("il-industry").value = item.code;
          $("il-recursive").checked = true;
          loadLeaders();
        });
        li.appendChild(a);
        build(item.code, li);
        ul.appendChild(li);
      });
      container.appendChild(ul);
    }
    build("_root", tree);
  }

  // ========= 龙头列表 =========
  function loadLeaders() {
    var industry = $("il-industry").value.trim();
    var listing = $("il-listing").value;
    var tier = $("il-tier").value;
    var recursive = $("il-recursive").checked && industry;
    var url, qs;
    if (recursive) {
      qs = new URLSearchParams({ recursive: 1 });
      if (listing) qs.set("listing", listing);
      url = BASE + "/categories/" + encodeURIComponent(industry) + "?" + qs.toString();
    } else {
      qs = new URLSearchParams({ active: 1, limit: 500 });
      if (industry) qs.set("industry", industry);
      if (listing) qs.set("listing", listing);
      if (tier) qs.set("tier", tier);
      url = BASE + "/leaders?" + qs.toString();
    }
    var msg = $("il-msg");
    msg.textContent = "加载中...";
    fetch(url).then(function (r) { return r.json(); }).then(function (j) {
      var items = j.leaders || j.items || [];
      if (tier && recursive) {
        items = items.filter(function (x) { return String(x.tier) === String(tier); });
      }
      renderLeaders(items);
      msg.textContent = "共 " + items.length + " 条";
    }).catch(function (e) { msg.textContent = "加载失败：" + e; });
  }

  function renderLeaders(items) {
    var tbody = $("il-leaders-tbody");
    tbody.innerHTML = "";
    items.forEach(function (it) {
      var tr = el("tr");
      tr.appendChild(el("td", null, it.industry_code));
      tr.appendChild(el("td", null, it.industry_name || ""));
      tr.appendChild(el("td", null, it.stock_code));
      tr.appendChild(el("td", null, it.stock_name));
      tr.appendChild(el("td", null, it.listing || "CN"));
      var tierTd = el("td", "il-tier-" + it.tier, String(it.tier));
      tr.appendChild(tierTd);
      tr.appendChild(el("td", null, fmt(it.score, "0")));
      tr.appendChild(el("td", null, it.source));
      var act = el("td");
      var b = el("button", "btn btn-link", "反查");
      b.addEventListener("click", function () { lookupByStock(it.stock_code, it.listing); });
      act.appendChild(b);
      tr.appendChild(act);
      tbody.appendChild(tr);
    });
  }

  // ========= 反查 by-stock =========
  function lookupByStock(code, listing) {
    var qs = new URLSearchParams();
    if (listing) qs.set("listing", listing);
    var url = BASE + "/by-stock/" + encodeURIComponent(code) + (qs.toString() ? "?" + qs : "");
    fetch(url).then(function (r) { return r.json(); }).then(function (j) {
      var items = j.items || [];
      var box = $("il-bystock");
      box.innerHTML = "";
      var h = el("div", "il-bystock-title", code + " 跨行业身份（" + items.length + " 条）：");
      box.appendChild(h);
      items.forEach(function (x) {
        var p = el("div", "il-bystock-row");
        p.textContent = "· " + x.industry_code + " " + (x.industry_name || "") +
          " — tier " + x.tier + "  score " + (x.score || 0);
        box.appendChild(p);
      });
    });
  }

  // ========= diff =========
  function loadDiff() {
    var f = $("il-diff-from").value;
    var t = $("il-diff-to").value;
    if (!f || !t) { alert("请填日期"); return; }
    var industry = $("il-industry").value.trim();
    var qs = new URLSearchParams({ from: f, to: t });
    if (industry) qs.set("industry", industry);
    var msg = $("il-diff-msg");
    msg.textContent = "对比中...";
    fetch(BASE + "/leaders/diff?" + qs.toString())
      .then(function (r) { return r.json(); })
      .then(function (j) {
        var s = j.summary || {};
        msg.innerHTML =
          '<span class="il-stat il-stat-add">新增 ' + (s.added || 0) + "</span>" +
          '<span class="il-stat il-stat-rem">退池 ' + (s.removed || 0) + "</span>" +
          '<span class="il-stat il-stat-pro">升级 ' + (s.promoted || 0) + "</span>" +
          '<span class="il-stat il-stat-dem">降级 ' + (s.demoted || 0) + "</span>" +
          '<span class="il-stat il-stat-sil">沉默 ' + (s.silent || 0) + "</span>";
        var box = $("il-diff-detail");
        box.innerHTML = "";
        ["added", "removed", "promoted", "demoted"].forEach(function (k) {
          var arr = j[k] || [];
          if (!arr.length) return;
          var h = el("h4", null, k + " (" + arr.length + ")");
          box.appendChild(h);
          var ul = el("ul", "il-diff-list");
          arr.slice(0, 30).forEach(function (it) {
            var li = el("li");
            li.textContent = (it.stock_code || "") + " " + (it.stock_name || "") +
              " · " + (it.industry_code || "");
            ul.appendChild(li);
          });
          box.appendChild(ul);
        });
      });
  }

  // ========= 自动池升格建议 =========
  function loadAutoPoolSuggest() {
    fetch(BASE + "/auto-pool/suggest?min_score=60&min_events=3")
      .then(function (r) { return r.json(); })
      .then(function (j) {
        var box = $("il-auto-pool");
        box.innerHTML = "";
        var head = el("div", "il-bystock-title",
          "IND_EXT_AUTO 池中：" + (j.total_in_auto_pool || 0) + " 条；建议归类：" + (j.suggested || 0) + " 条");
        box.appendChild(head);
        (j.items || []).forEach(function (it) {
          var p = el("div", "il-bystock-row");
          var hint = (it.industry_hints || []).map(function (h) { return h.name; }).join(", ");
          p.textContent = it.stock_code + " " + it.stock_name +
            " · score=" + it.score + " · sources=" + (it.sources || []).join("/") +
            (hint ? " · 题材线索：" + hint : "");
          box.appendChild(p);
        });
      });
  }

  // ========= 初始化 =========
  function init() {
    if (!$("il-tree")) return; // 面板未渲染
    loadIndustries().then(renderTree);
    $("il-load").addEventListener("click", loadLeaders);
    $("il-diff-load").addEventListener("click", loadDiff);
    $("il-auto-load").addEventListener("click", loadAutoPoolSuggest);
    $("il-bystock-btn").addEventListener("click", function () {
      var code = $("il-bystock-input").value.trim();
      if (code) lookupByStock(code, $("il-listing").value);
    });
    loadLeaders();
  }

  // 暴露给 tab 切换钩子
  window.industryPanelInit = init;
})();
