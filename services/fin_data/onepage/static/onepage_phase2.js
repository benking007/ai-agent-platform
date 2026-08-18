/* OnePage 2.0 二期：评分历史、同业弹窗、导出图片/PDF、行业分位展示。
   不改 onepage.js 的错误页 / 展示主路径，只在 onepage:rendered 之后增强。 */
(function () {
  var PREFIX = window.ONEPAGE_PREFIX || "";
  var PEER_KEYS = {
    pe_ttm: "pe_ttm",
    pb: "pb",
    roe_dt: "roe",
    roe_3y: "roe",
    roe: "roe",
    grossprofit_margin: "grossprofit_margin",
    netprofit_margin: "grossprofit_margin",
    pe_industry_percentile: "pe_ttm",
    roe_industry_percentile: "roe",
    gross_industry_percentile: "grossprofit_margin"
  };

  function $(selector) { return document.querySelector(selector); }
  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
  var PEERS_HINT = "行业分位暂不可用，稍后自动回填";
  var PEERS_REASONS = { peers_unavailable: 1, peers_not_loaded: 1, sample_empty: 1 };
  function peersHint(reason) {
    return reason && PEERS_REASONS[reason] ? PEERS_HINT : null;
  }
  function fmt(value, digits) {
    var number = Number(value);
    return Number.isFinite(number) ? number.toFixed(digits == null ? 2 : digits) : "数据缺失";
  }
  function currentCode(data) {
    return String((data && data.code) || (document.body && document.body.dataset.code) || "").replace(/\D/g, "").slice(0, 6);
  }

  function bindExport(data) {
    var code = currentCode(data);
    var html = $("#export-html");
    if (html && code) html.setAttribute("href", PREFIX + "/onepage/download?code=" + encodeURIComponent(code));
    var pdf = $("#export-pdf");
    if (pdf && !pdf.dataset.bound) {
      pdf.dataset.bound = "1";
      pdf.addEventListener("click", function () { window.print(); });
    }
    var image = $("#export-image");
    if (image && !image.dataset.bound) {
      image.dataset.bound = "1";
      image.addEventListener("click", exportImage);
    }
  }

  function loadHtml2Canvas() {
    if (window.html2canvas) return Promise.resolve(window.html2canvas);
    return new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = "https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js";
      script.onload = function () {
        if (window.html2canvas) resolve(window.html2canvas);
        else reject(new Error("html2canvas unavailable"));
      };
      script.onerror = function () { reject(new Error("html2canvas load failed")); };
      document.head.appendChild(script);
    });
  }

  function exportImage() {
    var target = document.querySelector(".page-shell") || document.body;
    var button = $("#export-image");
    if (button) button.disabled = true;
    loadHtml2Canvas()
      .then(function (html2canvas) {
        return html2canvas(target, { backgroundColor: "#f5f7fb", scale: 2, useCORS: true });
      })
      .then(function (canvas) {
        var link = document.createElement("a");
        var code = currentCode();
        link.download = "onepage-" + (code || "report") + ".png";
        link.href = canvas.toDataURL("image/png");
        link.click();
      })
      .catch(function () {
        window.alert("导出图片失败，可改用「导出 PDF」走浏览器打印。");
      })
      .finally(function () {
        if (button) button.disabled = false;
      });
  }

  function renderScoreHistory(items) {
    var list = $("#score-history-list");
    var chartNode = $("#score-history-chart");
    var summary = $("#score-history-summary");
    var details = $("#score-history-details");
    var rows = Array.isArray(items) ? items : [];
    if (details) {
      details.open = false;
      details.hidden = !rows.length;
    }
    if (summary) {
      if (!rows.length) {
        summary.textContent = "暂无评分历史（旧数据不回溯）";
      } else {
        var latest = rows[rows.length - 1] || {};
        summary.innerHTML =
          '<span>最新评分 <strong id="score-history-latest-score">' + esc(fmt(latest.score, 2)) + "</strong></span>" +
          '<span>评级 <strong id="score-history-latest-rating">' + esc(latest.rating || "—") + "</strong></span>" +
          '<span>记录 <strong id="score-history-count">' + rows.length + "</strong> 条</span>";
      }
    }
    if (list) {
      if (!rows.length) {
        list.innerHTML = '<div class="empty-state">暂无评分历史（旧数据不回溯）</div>';
      } else {
        list.innerHTML = '<table id="score-history-table"><thead><tr><th>日期</th><th>评分</th><th>评级</th></tr></thead><tbody>' +
          rows.map(function (item) {
            return "<tr><td>" + esc((item.as_of || "").slice(0, 10)) + "</td><td>" +
              esc(fmt(item.score, 2)) + "</td><td>" + esc(item.rating || "—") + "</td></tr>";
          }).join("") + "</tbody></table>";
      }
    }
    if (!chartNode || !window.echarts) return;
    if (!rows.length) {
      chartNode.innerHTML = "";
      return;
    }
    var chart = echarts.init(chartNode);
    chart.setOption({
      animation: false,
      grid: { left: 36, right: 16, top: 16, bottom: 28 },
      xAxis: { type: "category", data: rows.map(function (item) { return (item.as_of || "").slice(0, 10); }) },
      yAxis: { type: "value", min: 0, max: 100 },
      series: [{
        type: "line",
        data: rows.map(function (item) { return Number(item.score); }),
        smooth: true,
        symbol: "circle",
        itemStyle: { color: "#3857d6" }
      }]
    });
  }

  function loadScoreHistory(data) {
    var code = currentCode(data);
    if (!code || data && data.static_snapshot) {
      renderScoreHistory((data && data.score_history) || []);
      return;
    }
    fetch(PREFIX + "/api/v1/composite/onepage/score-history?code=" + encodeURIComponent(code))
      .then(function (response) { return response.ok ? response.json() : { items: [] }; })
      .then(function (payload) { renderScoreHistory(payload && payload.items ? payload.items : []); })
      .catch(function () { renderScoreHistory([]); });
  }

  function enhanceMetrics(data) {
    var cards = (data && data.cards) || {};
    var percentiles = (data && data.industry_percentiles) || {};
    Object.keys(cards).forEach(function (key) {
      var node = document.getElementById("card-" + key);
      if (!node) return;
      var metrics = Array.isArray(cards[key].metrics) ? cards[key].metrics : [];
      var metricNodes = node.querySelectorAll(".metric");
      metrics.forEach(function (item, index) {
        var el = metricNodes[index];
        if (!el) return;
        el.setAttribute("data-metric-key", item.key || "");
        var peerKey = item.peer_metric || PEER_KEYS[item.key];
        if (peerKey) {
          el.classList.add("is-peer-metric");
          el.setAttribute("data-peer-metric", peerKey);
        }
        if (item.industry_percentile) {
          var valueNode = el.querySelector(".metric-value");
          var filled = percentiles[peerKey];
          if (valueNode && filled != null && Number.isFinite(Number(filled))) {
            valueNode.textContent = Number(filled).toFixed(2) + "%";
            valueNode.classList.remove("missing", "pending");
          } else if (valueNode) {
            var hint = peersHint(item.reason || percentiles.reason);
            if (hint) {
              valueNode.textContent = hint;
              valueNode.classList.remove("missing");
              valueNode.classList.add("pending");
            }
          }
        }
      });
    });
  }

  function closePeerModal() {
    var modal = $("#peer-modal");
    if (modal) modal.hidden = true;
  }

  function openPeerModal(metric, data) {
    var modal = $("#peer-modal");
    var body = $("#peer-modal-body");
    var meta = $("#peer-modal-meta");
    var title = $("#peer-modal-title");
    if (!modal || !body) return;
    modal.hidden = false;
    if (title) title.textContent = "同业对比 · " + (metric || "PE");
    if (meta) meta.textContent = "申万行业前 10 只，5s 超时 / 300s 缓存";
    body.innerHTML = '<div class="empty-state">加载中…</div>';
    var code = currentCode(data);
    fetch(PREFIX + "/api/v1/composite/onepage/peers?code=" + encodeURIComponent(code) + "&metric=" + encodeURIComponent(metric || "pe_ttm"))
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (payload && payload.error === "bad_code") throw new Error(payload.detail || "bad_code");
        var items = payload && Array.isArray(payload.items) ? payload.items : [];
        var industry = payload && payload.industry || {};
        if (meta) {
          meta.textContent = (industry.name || "同行业") + " · " + (payload.metric_label || metric) +
            " · 样本 " + (payload.sample_count || 0) +
            (payload.percentile == null
              ? (peersHint(payload.reason) ? " · " + PEERS_HINT : " · 行业分位：数据缺失")
              : " · 行业分位 " + Number(payload.percentile).toFixed(1) + "%");
        }
        if (!items.length) {
          body.innerHTML = '<div class="empty-state">' + esc(payload && payload.error ? payload.error : "暂无同业数据") + "</div>";
          return;
        }
        body.innerHTML = "<table><thead><tr><th>公司</th><th>指标</th><th>PE</th><th>ROE</th></tr></thead><tbody>" +
          items.map(function (row) {
            var cls = row.is_self ? " class=\"peer-self\"" : "";
            return "<tr" + cls + "><td>" + esc(row.name || row.ts_code) +
              "<small class=\"muted\"> " + esc(row.ts_code || "") + "</small></td><td>" +
              esc(row.value == null ? "数据缺失" : row.value) + "</td><td>" +
              esc(row.pe_ttm == null ? "数据缺失" : Number(row.pe_ttm).toFixed(2)) + "</td><td>" +
              esc(row.roe == null ? "数据缺失" : Number(row.roe).toFixed(2) + "%") + "</td></tr>";
          }).join("") + "</tbody></table>";
        enhanceMetrics(Object.assign({}, data || {}, { industry_percentiles: payload.percentiles || {} }));
      })
      .catch(function (error) {
        body.innerHTML = '<div class="empty-state">同业对比加载失败：' + esc(error.message) + "</div>";
      });
  }

  function bindPeers(data) {
    var grid = document.getElementById("dimension-cards");
    if (grid && !grid.dataset.peerBound) {
      grid.dataset.peerBound = "1";
      grid.addEventListener("click", function (event) {
        var metric = event.target.closest ? event.target.closest("[data-peer-metric]") : null;
        if (!metric) return;
        openPeerModal(metric.getAttribute("data-peer-metric"), data);
      });
    }
    var close = $("#peer-modal-close");
    var modal = $("#peer-modal");
    if (close && !close.dataset.bound) {
      close.dataset.bound = "1";
      close.addEventListener("click", closePeerModal);
    }
    if (modal && !modal.dataset.bound) {
      modal.dataset.bound = "1";
      modal.addEventListener("click", function (event) {
        if (event.target === modal) closePeerModal();
      });
    }
  }

  function afterRender(data) {
    bindExport(data);
    enhanceMetrics(data);
    bindPeers(data);
    loadScoreHistory(data);
  }

  document.addEventListener("onepage:rendered", function (event) {
    afterRender(event.detail || {});
  });
  if (document.readyState !== "loading") {
    bindExport({ code: currentCode() });
  } else {
    document.addEventListener("DOMContentLoaded", function () { bindExport({ code: currentCode() }); });
  }
}());
