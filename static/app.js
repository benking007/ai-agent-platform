(function () {
  var API_BASE = "api/v1/sources";
  var CRON_BASE = "api/v1/cron";
  var REALTIME_BASE = "api/v1/realtime";
  var currentSourceId = "ths_flash";
  var paperPositionsAutoRefreshTimer = null;

  function formatTime(ts) {
    if (ts == null) return "";
    const d = new Date(ts * 1000);
    return d.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" });
  }

  function renderTags(tags) {
    if (!tags || !tags.length) return "";
    return tags
      .map(function (t) {
        return '<span class="tag">' + (t.name || t) + "</span>";
      })
      .join("");
  }

  var POOL_LABELS = {
    limit_up: "涨停",
    limit_up_broken: "炸板",
    yesterday_limit_up: "昨涨停",
    super_stock: "强势股",
    limit_down: "跌停",
    new_stock: "新股",
    nearly_new: "次新"
  };

  function updateSearchPlaceholder() {
    var input = document.getElementById("keyword");
    var tabSearch = document.getElementById("tab-search");
    var tabPremarket = document.getElementById("tab-premarket");
    var topicDateRow = document.getElementById("topic-date-row");
    var poolDateRow = document.getElementById("pool-date-row");
    var orgDateRow = document.getElementById("org-date-row");
    var emoDateRow = document.getElementById("emo-date-row");
    var popularDateRow = document.getElementById("popular-date-row");
    if (!input) return;
    if (currentSourceId === "yp_topic") {
      input.placeholder = "输入题材名 / 驱动逻辑 / 个股名";
      if (tabSearch) tabSearch.textContent = "题材检索";
      if (tabPremarket) { tabPremarket.classList.add("disabled"); tabPremarket.setAttribute("aria-disabled", "true"); }
      if (topicDateRow) topicDateRow.style.display = "block";
      if (poolDateRow) poolDateRow.style.display = "none";
      if (orgDateRow) orgDateRow.style.display = "none";
      if (emoDateRow) emoDateRow.style.display = "none";
      if (popularDateRow) popularDateRow.style.display = "none";
    } else if (currentSourceId === "xuangubao_pool") {
      input.placeholder = "输入股票名/代码/上榜理由";
      if (tabSearch) tabSearch.textContent = "池子检索";
      if (tabPremarket) { tabPremarket.classList.add("disabled"); tabPremarket.setAttribute("aria-disabled", "true"); }
      if (topicDateRow) topicDateRow.style.display = "none";
      if (poolDateRow) poolDateRow.style.display = "block";
      if (orgDateRow) orgDateRow.style.display = "none";
      if (emoDateRow) emoDateRow.style.display = "none";
      if (popularDateRow) popularDateRow.style.display = "none";
    } else if (currentSourceId === "eastmoney_org_trade") {
      input.placeholder = "输入股票名/代码/上榜原因";
      if (tabSearch) tabSearch.textContent = "机构买卖检索";
      if (tabPremarket) { tabPremarket.classList.add("disabled"); tabPremarket.setAttribute("aria-disabled", "true"); }
      if (topicDateRow) topicDateRow.style.display = "none";
      if (poolDateRow) poolDateRow.style.display = "none";
      if (orgDateRow) orgDateRow.style.display = "block";
      if (emoDateRow) emoDateRow.style.display = "none";
      if (popularDateRow) popularDateRow.style.display = "none";
    } else if (currentSourceId === "emo_mover_interpret") {
      input.placeholder = "输入股票名/代码/异动关键词";
      if (tabSearch) tabSearch.textContent = "异动解读检索";
      if (tabPremarket) { tabPremarket.classList.add("disabled"); tabPremarket.setAttribute("aria-disabled", "true"); }
      if (topicDateRow) topicDateRow.style.display = "none";
      if (poolDateRow) poolDateRow.style.display = "none";
      if (orgDateRow) orgDateRow.style.display = "none";
      if (emoDateRow) emoDateRow.style.display = "block";
      if (popularDateRow) popularDateRow.style.display = "none";
    } else if (currentSourceId === "sentiment_popular") {
      input.placeholder = "输入股票名/代码，检索人气排名记录";
      if (tabSearch) tabSearch.textContent = "人气股检索";
      if (tabPremarket) { tabPremarket.classList.add("disabled"); tabPremarket.setAttribute("aria-disabled", "true"); }
      if (topicDateRow) topicDateRow.style.display = "none";
      if (poolDateRow) poolDateRow.style.display = "none";
      if (orgDateRow) orgDateRow.style.display = "none";
      if (emoDateRow) emoDateRow.style.display = "none";
      if (popularDateRow) popularDateRow.style.display = "block";
    } else if (currentSourceId === "jin10") {
      input.placeholder = "金十数据：日期/关键词/行情代码";
      if (tabSearch) tabSearch.textContent = "金十检索";
      if (tabPremarket) { tabPremarket.classList.add("disabled"); tabPremarket.setAttribute("aria-disabled", "true"); }
      if (topicDateRow) topicDateRow.style.display = "none";
      if (poolDateRow) poolDateRow.style.display = "none";
      if (orgDateRow) orgDateRow.style.display = "none";
      if (emoDateRow) emoDateRow.style.display = "none";
      if (popularDateRow) popularDateRow.style.display = "none";
    } else {
      input.placeholder = "输入标题/摘要关键词";
      if (tabSearch) tabSearch.textContent = "快讯检索";
      if (tabPremarket) { tabPremarket.classList.remove("disabled"); tabPremarket.removeAttribute("aria-disabled"); }
      if (topicDateRow) topicDateRow.style.display = "none";
      if (poolDateRow) poolDateRow.style.display = "none";
      if (orgDateRow) orgDateRow.style.display = "none";
      if (emoDateRow) emoDateRow.style.display = "none";
      if (popularDateRow) popularDateRow.style.display = "none";
    }
  }

  function renderTopicCard(item) {
    // 优品题材卡片：题材名称 + 驱动逻辑 + 前几只个股
    var date = item.date || "";
    var timeStr = date || "";
    var title = item.plate_name || "";
    var summary = item.drive_logic || "";
    var id = item.plate_code || "";
    var stocks = item.stocks || [];
    var stocksHtml = "";
    if (stocks && stocks.length) {
      stocksHtml =
        '<ul class="topic-stocks">' +
        stocks
          .slice(0, 5)
          .map(function (s) {
            var reason = s.reason ? " - " + escapeHtml(s.reason) : "";
            return (
              "<li>" +
              escapeHtml(s.name || "") +
              " (" +
              escapeHtml(s.code || "") +
              ")" +
              reason +
              "</li>"
            );
          })
          .join("") +
        "</ul>";
    }
    return (
      '<li class="card">' +
      '<div class="card-time">' +
      escapeHtml(timeStr) +
      (id ? " · " + escapeHtml(id) : "") +
      "</div>" +
      '<h3 class="card-title">' +
      escapeHtml(title) +
      "</h3>" +
      (summary ? '<div class="card-summary">' + escapeHtml(summary) + "</div>" : "") +
      stocksHtml +
      "</li>"
    );
  }

  function renderPoolRow(item) {
    var date = item.date || "";
    var poolName = item.pool_name ? (POOL_LABELS[item.pool_name] || item.pool_name) : "";
    var symbol = item.symbol || "";
    var name = item.stock_chi_name || "";
    var price = item.price != null ? Number(item.price).toFixed(2) : "";
    var pct = item.change_percent != null ? (Number(item.change_percent) * 100).toFixed(2) + "%" : "";
    var days = item.limit_up_days != null ? item.limit_up_days : "";
    var reason = item.surge_reason ? escapeHtml(String(item.surge_reason).slice(0, 120)) : "";
    return (
      "<li class='card pool-row'>" +
      "<div class='card-time'>" + escapeHtml(date) + (poolName ? " · " + escapeHtml(poolName) : "") + "</div>" +
      "<div class='pool-stock'>" +
      "<span class='pool-symbol'>" + escapeHtml(symbol) + "</span> " +
      "<span class='pool-name'>" + escapeHtml(name) + "</span> " +
      (price ? "<span>价 " + price + "</span> " : "") +
      (pct ? "<span>涨跌 " + pct + "</span> " : "") +
      (days !== "" ? "<span>连板 " + days + "</span>" : "") +
      "</div>" +
      (reason ? "<div class='card-summary'>" + reason + "</div>" : "") +
      "</li>"
    );
  }

  function renderOrgTradeRow(item) {
    var date = item.date || "";
    var symbol = item.symbol || item.secucode || "";
    var name = item.name || item.security_name_abbr || "";
    var net = item.net_buy_amt != null ? Number(item.net_buy_amt).toFixed(0) : "";
    var buyAmt = item.buy_amt != null ? Number(item.buy_amt).toFixed(0) : "";
    var sellAmt = item.sell_amt != null ? Number(item.sell_amt).toFixed(0) : "";
    var pct = item.change_rate != null ? Number(item.change_rate).toFixed(2) + "%" : "";
    var reason = item.explanation ? escapeHtml(String(item.explanation).slice(0, 160)) : "";
    var market = item.market || "";
    var rank = item.rank != null ? item.rank + 1 : "";
    var titleParts = [];
    if (symbol) titleParts.push(escapeHtml(symbol));
    if (name) titleParts.push(escapeHtml(name));
    var title = titleParts.join(" ");
    var subtitle = [];
    if (pct) subtitle.push("涨跌 " + pct);
    if (net) subtitle.push("净买入 " + net);
    if (buyAmt && sellAmt) subtitle.push("买入 " + buyAmt + " / 卖出 " + sellAmt);
    return (
      "<li class='card org-row'>" +
      "<div class='card-time'>" +
      escapeHtml(date) +
      (market ? " · " + escapeHtml(market) : "") +
      (rank ? " · 排名 " + rank : "") +
      "</div>" +
      "<div class='org-main'>" +
      "<div class='org-title'>" + title + "</div>" +
      (subtitle.length ? "<div class='org-sub'>" + subtitle.join(" · ") + "</div>" : "") +
      "</div>" +
      (reason ? "<div class='card-summary'>" + reason + "</div>" : "") +
      "</li>"
    );
  }

  function renderEmoMoverRow(item) {
    var ts = item.ts || 0;
    var d = ts ? new Date(ts * 1000) : null;
    var timeStr = d ? d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai" }) : "";
    var date = item.date || "";
    var symbol = item.symbol || "";
    var name = item.name || "";
    var moverType = item.mover_type || "";
    var title = item.title || "";
    var content = item.content || "";
    var tags = item.tags || [];
    var header = [];
    if (date) header.push(escapeHtml(date));
    if (timeStr) header.push(timeStr);
    var headStr = header.join(" ");
    var titleParts = [];
    if (symbol) titleParts.push(escapeHtml(symbol));
    if (name) titleParts.push(escapeHtml(name));
    var mainTitle = titleParts.join(" ");
    var subTitle = moverType ? moverType + (title ? " · " + title : "") : title;
    var tagsHtml = "";
    if (tags && tags.length) {
      tagsHtml =
        '<div class="card-tags">' +
        tags
          .slice(0, 5)
          .map(function (t) {
            return '<span class="tag">' + escapeHtml(String(t)) + "</span>";
          })
          .join("") +
        "</div>";
    }
    return (
      "<li class='card emo-row'>" +
      "<div class='card-time'>" + headStr + "</div>" +
      "<h3 class='card-title'>" + (mainTitle ? mainTitle : escapeHtml(subTitle || "")) + "</h3>" +
      (subTitle && mainTitle ? "<div class='emo-sub'>" + escapeHtml(subTitle) + "</div>" : "") +
      (content ? "<div class='card-summary'>" + escapeHtml(String(content).slice(0, 260)) + "</div>" : "") +
      tagsHtml +
      "</li>"
    );
  }

  function renderPopularRow(item) {
    var date = item.date || "";
    var code = item.symbol_code || "";
    var name = item.symbol_name || "";
    var rank = item.rank != null ? item.rank : "";
    var rankDiff = item.rank_diff != null ? item.rank_diff : "";
    var last = item.last_price != null ? Number(item.last_price).toFixed(2) : "";
    var pct = item.last_pct != null ? Number(item.last_pct).toFixed(2) + "%" : "";
    var cv = item.circulation_value != null ? Number(item.circulation_value).toFixed(2) : "";
    var ut = item.update_time || "";
    var header = [];
    if (date) header.push(escapeHtml(date));
    if (rank !== "") header.push("人气第 " + rank + " 名");
    var headStr = header.join(" · ");
    var subtitleParts = [];
    if (last) subtitleParts.push("现价 " + last);
    if (pct) subtitleParts.push("涨幅 " + pct);
    if (cv) subtitleParts.push("流通市值 " + cv);
    if (rankDiff !== "" && rankDiff !== 0) {
      subtitleParts.push("排名变化 " + (rankDiff > 0 ? "+" + rankDiff : rankDiff));
    }
    if (ut) subtitleParts.push("更新时间 " + ut);
    var subtitle = subtitleParts.join(" · ");
    return (
      "<li class='card popular-row'>" +
      "<div class='card-time'>" + headStr + "</div>" +
      "<h3 class='card-title'>" + escapeHtml(code + (name ? " " + name : "")) + "</h3>" +
      (subtitle ? "<div class='card-summary'>" + escapeHtml(subtitle) + "</div>" : "") +
      "</li>"
    );
  }

  function renderCard(item) {
    if (currentSourceId === "xuangubao_pool") {
      return renderPoolRow(item);
    }
    if (currentSourceId === "yp_topic") {
      return renderTopicCard(item);
    }
    if (currentSourceId === "eastmoney_org_trade") {
      return renderOrgTradeRow(item);
    }
    if (currentSourceId === "emo_mover_interpret") {
      return renderEmoMoverRow(item);
    }
    if (currentSourceId === "sentiment_popular") {
      return renderPopularRow(item);
    }
    const ts = item.createTime != null ? item.createTime : item.create_time;
    const timeStr = formatTime(ts);
    const title = item.title || "";
    const summary = item.summary || "";
    const tagsHtml = renderTags(item.tags);
    const url = item.url || item.appUrl || "#";
    const id = item.id != null ? item.id : "";
    return (
      '<li class="card">' +
      '<div class="card-time">' + timeStr + (id ? " · ID " + id : "") + "</div>" +
      '<h3 class="card-title">' + escapeHtml(title) + "</h3>" +
      (summary ? '<div class="card-summary">' + escapeHtml(summary) + "</div>" : "") +
      (tagsHtml ? '<div class="card-tags">' + tagsHtml + "</div>" : "") +
      '<div class="card-link"><a href="' + escapeAttr(url) + '" target="_blank" rel="noopener">查看原文</a></div>' +
      "</li>"
    );
  }

  function escapeHtml(s) {
    const div = document.createElement("div");
    div.textContent = s;
    return div.innerHTML;
  }

  function escapeAttr(s) {
    const div = document.createElement("div");
    div.textContent = s;
    return div.innerHTML.replace(/"/g, "&quot;");
  }

  function setLoading(metaEl, listEl) {
    if (metaEl) metaEl.textContent = "";
    if (listEl) listEl.innerHTML = '<li class="loading">加载中…</li>';
  }

  function setError(metaEl, listEl, msg) {
    if (metaEl) metaEl.innerHTML = '<span class="error">' + escapeHtml(msg) + "</span>";
    if (listEl) listEl.innerHTML = "";
  }

  function setResults(metaEl, listEl, metaText, items) {
    if (metaEl) metaEl.textContent = metaText;
    if (listEl) {
      if (!items || items.length === 0) {
        listEl.innerHTML = '<li class="loading">暂无数据</li>';
      } else {
        listEl.innerHTML = items.map(renderCard).join("");
      }
    }
  }

  function renderRealtimeRow(item) {
    var symbol = item.symbol || "";
    var code = item.code || "";
    var name = item.name || "";
    var last = item.last != null ? Number(item.last).toFixed(2) : "";
    var prev = item.prev_close != null ? Number(item.prev_close).toFixed(2) : "";
    var open = item.open != null ? Number(item.open).toFixed(2) : "";
    var high = item.high != null ? Number(item.high).toFixed(2) : "";
    var low = item.low != null ? Number(item.low).toFixed(2) : "";
    var chg = item.change != null ? Number(item.change).toFixed(2) : "";
    var pct = item.change_percent != null ? Number(item.change_percent).toFixed(2) + "%" : "";
    var vol = item.volume != null ? String(item.volume) : "";
    var timeStr = item.time || "";
    var typeLabel = item.raw_type === "index" ? "指数" : "个股";
    var titleParts = [];
    if (symbol) titleParts.push(escapeHtml(symbol));
    if (code && code !== symbol) titleParts.push(escapeHtml(code));
    if (name) titleParts.push(escapeHtml(name));
    var title = titleParts.join(" ");
    var subtitle = [];
    if (last) subtitle.push("现价 " + last);
    if (chg) subtitle.push("涨跌 " + chg);
    if (pct) subtitle.push("涨幅 " + pct);
    var extra = [];
    if (open) extra.push("今开 " + open);
    if (prev) extra.push("昨收 " + prev);
    if (high || low) extra.push("最高 " + (high || "-") + " / 最低 " + (low || "-"));
    if (vol) extra.push("成交量 " + vol + " 手");
    return (
      "<li class='card realtime-row'>" +
      "<div class='card-time'>" + escapeHtml(timeStr) + (typeLabel ? " · " + typeLabel : "") + "</div>" +
      "<h3 class='card-title'>" + title + "</h3>" +
      (subtitle.length ? "<div class='realtime-sub'>" + subtitle.join(" · ") + "</div>" : "") +
      (extra.length ? "<div class='card-summary'>" + extra.join(" · ") + "</div>" : "") +
      "</li>"
    );
  }

  function renderConditionRow(item) {
    var symbol = item.symbol || "";
    var code = item.code || "";
    var name = item.name || "";
    var last = item.last != null ? Number(item.last).toFixed(2) : "";
    var pct = item.change_percent != null ? Number(item.change_percent).toFixed(2) + "%" : "";
    var titleParts = [];
    if (symbol) titleParts.push(escapeHtml(symbol));
    if (code && code !== symbol) titleParts.push(escapeHtml(code));
    if (name) titleParts.push(escapeHtml(name));
    var title = titleParts.join(" ");
    var subtitle = [];
    if (last) subtitle.push("最新价 " + last);
    if (pct) subtitle.push("涨跌幅 " + pct);
    return (
      "<li class='card condition-row'>" +
      "<h3 class='card-title'>" + title + "</h3>" +
      (subtitle.length ? "<div class='condition-sub'>" + subtitle.join(" · ") + "</div>" : "") +
      "</li>"
    );
  }

  function renderPreciousRow(item) {
    var name = item.name || "";
    var typeLabel = item.type || "";
    var unit = item.unit || "";
    var current = item.current_price != null ? Number(item.current_price).toFixed(4) : "";
    var chg = item.change != null ? Number(item.change).toFixed(4) : "";
    var pct = item.change_percent != null ? Number(item.change_percent).toFixed(2) + "%" : "";
    var openPrice = item.open_price != null ? Number(item.open_price).toFixed(4) : "";
    var high = item.high_price != null ? Number(item.high_price).toFixed(4) : "";
    var low = item.low_price != null ? Number(item.low_price).toFixed(4) : "";
    var updateTime = item.update_time || "";
    var dateStr = item.date || "";
    var titleParts = [];
    if (name) titleParts.push(escapeHtml(name));
    if (typeLabel) titleParts.push(escapeHtml(typeLabel));
    var title = titleParts.join(" · ");
    var subtitle = [];
    if (current) subtitle.push("现价 " + current + " " + unit);
    if (chg) subtitle.push("涨跌 " + chg);
    if (pct) subtitle.push("涨幅 " + pct);
    var extra = [];
    if (openPrice) extra.push("今开 " + openPrice);
    if (high || low) extra.push("最高 " + (high || "-") + " / 最低 " + (low || "-"));
    if (updateTime || dateStr) extra.push("更新时间 " + (updateTime || dateStr || "-"));
    return (
      "<li class='card precious-row'>" +
      "<h3 class='card-title'>" + title + "</h3>" +
      (subtitle.length ? "<div class='realtime-sub'>" + subtitle.join(" · ") + "</div>" : "") +
      (extra.length ? "<div class='card-summary'>" + extra.join(" · ") + "</div>" : "") +
      "</li>"
    );
  }

  function fetchSources() {
    return fetch(API_BASE)
      .then(function (r) {
        if (!r.ok) throw new Error("获取数据源列表失败");
        return r.json();
      })
      .then(function (data) {
        var sources = data.sources || [];
        if (sources.length > 0) currentSourceId = sources[0].id;
        sources.forEach(function (s) { sourceNames[s.id] = s.name; });
        var container = document.getElementById("category-tabs");
        if (!container) return sources;
        container.innerHTML = "";
        sources.forEach(function (s, i) {
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "tab category-tab" + (i === 0 ? " active" : "");
          btn.setAttribute("role", "tab");
          btn.setAttribute("data-source-id", s.id);
          btn.setAttribute("aria-selected", i === 0 ? "true" : "false");
          btn.textContent = s.name;
          btn.addEventListener("click", function () {
            currentSourceId = s.id;
            container.querySelectorAll(".category-tab").forEach(function (t) {
              t.classList.toggle("active", t === btn);
              t.setAttribute("aria-selected", t === btn ? "true" : "false");
            });
            updateSearchPlaceholder();
          });
          container.appendChild(btn);
        });
        updateSearchPlaceholder();
        return sources;
      });
  }

  function initTabs() {
    const tabs = document.querySelectorAll(".tab");
    const panels = document.querySelectorAll(".panel");
    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        if (tab.classList.contains("disabled")) {
          return;
        }
        const target = tab.getAttribute("data-tab");
        tabs.forEach(function (t) {
          t.classList.toggle("active", t === tab);
          t.setAttribute("aria-selected", t === tab ? "true" : "false");
        });
        panels.forEach(function (p) {
          const isSearch = p.id === "panel-search";
          const isPremarket = p.id === "panel-premarket";
          const isRealtime = p.id === "panel-realtime";
          const isPrecious = p.id === "panel-precious";
          const isConditions = p.id === "panel-conditions";
          const isPopular = p.id === "panel-popular";
          const isPaper = p.id === "panel-paper";
          const isCron = p.id === "panel-cron";
          const isJin10 = p.id === "panel-jin10";
          const active =
            (target === "search" && isSearch) ||
            (target === "premarket" && isPremarket) ||
            (target === "realtime" && isRealtime) ||
            (target === "precious" && isPrecious) ||
            (target === "conditions" && isConditions) ||
            (target === "popular" && isPopular) ||
            (target === "paper" && isPaper) ||
            (target === "cron" && isCron) ||
            (target === "jin10" && isJin10);
          p.classList.toggle("active", active);
          p.hidden = !active;
          if (!active && isPaper && typeof stopPaperPositionsAutoRefresh === 'function') stopPaperPositionsAutoRefresh();
          if (target === "cron" && isCron) loadCronTasks();
          if (target === "precious" && isPrecious) loadPrecious();
          if (target === "paper" && isPaper) {
            if (typeof stopPaperPositionsAutoRefresh === 'function') stopPaperPositionsAutoRefresh();
            fetchPaperOverview();
          }
        });
      });
    });
  }

  function initPopular() {
    var form = document.getElementById("form-popular");
    var metaEl = document.getElementById("popular-meta");
    var listEl = document.getElementById("result-popular");
    if (!form) return;
    var dateInput = document.getElementById("popular-date");
    var limitInput = document.getElementById("popular-limit");
    (function setToday() {
      var t = new Date();
      var y = t.getFullYear(), m = t.getMonth() + 1, d = t.getDate();
      var s = y + "-" + (m < 10 ? "0" : "") + m + "-" + (d < 10 ? "0" : "") + d;
      if (dateInput && !dateInput.value) dateInput.value = s;
    })();
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      if (!dateInput || !dateInput.value) {
        setError(metaEl, listEl, "请先选择日期");
        return;
      }
      var date = dateInput.value;
      var limit = (limitInput && limitInput.value) ? parseInt(limitInput.value, 10) : 50;
      if (!limit || limit < 1) limit = 50;
      setLoading(metaEl, listEl);
      var url = API_BASE + "/sentiment_popular/list?date=" + encodeURIComponent(date);
      fetch(url)
        .then(function (r) {
          if (!r.ok) throw new Error("查询失败 " + r.status);
          return r.json();
        })
        .then(function (data) {
          var items = data.items || data || [];
          if (items.length > limit) items = items.slice(0, limit);
          var count = data.count != null ? data.count : items.length;
          var meta = date + " 人气股共 " + count + " 只（当前显示前 " + items.length + " 只）";
          if (metaEl) metaEl.textContent = meta;
          if (listEl) {
            if (!items.length) {
              listEl.innerHTML = '<li class="loading">暂无数据</li>';
            } else {
              listEl.innerHTML = items.map(renderPopularRow).join("");
            }
          }
        })
        .catch(function (err) {
          setError(metaEl, listEl, err.message || "查询失败");
        });
    });
  }

  function initSearch() {
    var form = document.getElementById("form-search");
    var metaEl = document.getElementById("search-meta");
    var listEl = document.getElementById("result-search");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var keyword = document.getElementById("keyword").value.trim();
      var limit = document.getElementById("limit").value || 50;
      if (!keyword) return;
      setLoading(metaEl, listEl);
      var url = API_BASE + "/" + encodeURIComponent(currentSourceId) + "/search?q=" + encodeURIComponent(keyword) + "&limit=" + encodeURIComponent(limit);
      fetch(url)
        .then(function (r) {
          if (!r.ok) throw new Error("搜索请求失败 " + r.status);
          return r.json();
        })
        .then(function (data) {
          const items = data.items || [];
          setResults(metaEl, listEl, "共 " + items.length + " 条", items);
        })
        .catch(function (err) {
          setError(metaEl, listEl, err.message || "搜索失败");
        });
    });

    var todayStr = (function () {
      var t = new Date();
      var y = t.getFullYear(), m = t.getMonth() + 1, d = t.getDate();
      return y + "-" + (m < 10 ? "0" : "") + m + "-" + (d < 10 ? "0" : "") + d;
    })();
    var topicDateBtn = document.getElementById("topic-date-btn");
    var topicDateInput = document.getElementById("topic-date");
    if (topicDateBtn && topicDateInput) {
      topicDateInput.value = todayStr;
      topicDateBtn.addEventListener("click", function () {
        if (currentSourceId !== "yp_topic") return;
        var date = topicDateInput.value;
        if (!date) return;
        setLoading(metaEl, listEl);
        var url = API_BASE + "/" + encodeURIComponent(currentSourceId) + "/list?date=" + encodeURIComponent(date);
        fetch(url)
          .then(function (r) {
            if (!r.ok) throw new Error("查询失败 " + r.status);
            return r.json();
          })
          .then(function (data) {
            var items = data.items || data || [];
            setResults(metaEl, listEl, date + " 题材共 " + (data.count != null ? data.count : items.length) + " 个", items);
          })
          .catch(function (err) {
            setError(metaEl, listEl, err.message || "按日期查询失败");
          });
      });
    }
    var poolDateBtn = document.getElementById("pool-date-btn");
    var poolDateInput = document.getElementById("pool-date");
    var poolNameSelect = document.getElementById("pool-name");
    if (poolDateBtn && poolDateInput && poolNameSelect) {
      poolDateInput.value = todayStr;
      poolDateBtn.addEventListener("click", function () {
        if (currentSourceId !== "xuangubao_pool") return;
        var date = poolDateInput.value;
        var poolName = poolNameSelect.value;
        if (!date) return;
        setLoading(metaEl, listEl);
        var url = API_BASE + "/" + encodeURIComponent(currentSourceId) + "/list?date=" + encodeURIComponent(date) + "&pool_name=" + encodeURIComponent(poolName);
        fetch(url)
          .then(function (r) {
            if (!r.ok) throw new Error("查询失败 " + r.status);
            return r.json();
          })
          .then(function (data) {
            var raw = data.items;
            var items = [];
            if (Array.isArray(raw)) {
              raw.forEach(function (it) {
                items.push(Object.assign({}, it, { date: date, pool_name: poolName }));
              });
            } else if (raw && raw.pools) {
              var d = raw.date || date;
              Object.keys(raw.pools).forEach(function (pn) {
                (raw.pools[pn] || []).forEach(function (it) {
                  items.push(Object.assign({}, it, { date: d, pool_name: pn }));
                });
              });
            }
            var label = POOL_LABELS[poolName] || poolName;
            setResults(metaEl, listEl, date + " " + label + " 共 " + items.length + " 只", items);
          })
          .catch(function (err) {
            setError(metaEl, listEl, err.message || "按日查询失败");
          });
      });
    }

    // 情绪异动解读：按日期查询
    var emoDateBtn = document.getElementById("emo-date-btn");
    var emoDateInput = document.getElementById("emo-date");
    if (emoDateBtn && emoDateInput) {
      emoDateInput.value = todayStr;
      emoDateBtn.addEventListener("click", function () {
        if (currentSourceId !== "emo_mover_interpret") return;
        var date = emoDateInput.value;
        if (!date) return;
        setLoading(metaEl, listEl);
        var url = API_BASE + "/" + encodeURIComponent(currentSourceId) + "/list?date=" + encodeURIComponent(date);
        fetch(url)
          .then(function (r) {
            if (!r.ok) throw new Error("查询失败 " + r.status);
            return r.json();
          })
          .then(function (data) {
            var items = data.items || data || [];
            var count = data.count != null ? data.count : items.length;
            setResults(metaEl, listEl, date + " 异动解读共 " + count + " 条", items);
          })
          .catch(function (err) {
            setError(metaEl, listEl, err.message || "按日查询失败");
          });
      });
    }

    // 人气股：按日期查询
    var popularDateBtn = document.getElementById("popular-date-btn");
    var popularDateInput = document.getElementById("popular-date-search");
    if (popularDateBtn && popularDateInput) {
      popularDateInput.value = todayStr;
      popularDateBtn.addEventListener("click", function () {
        if (currentSourceId !== "sentiment_popular") return;
        var date = popularDateInput.value;
        if (!date) return;
        setLoading(metaEl, listEl);
        var url = API_BASE + "/sentiment_popular/list?date=" + encodeURIComponent(date);
        fetch(url)
          .then(function (r) {
            if (!r.ok) throw new Error("查询失败 " + r.status);
            return r.json();
          })
          .then(function (data) {
            var items = data.items || data || [];
            var count = data.count != null ? data.count : items.length;
            // 复用人气股专属渲染，保持 UI 一致
            if (items && items.length) {
              listEl.innerHTML = items.map(renderPopularRow).join("");
            } else {
              listEl.innerHTML = '<li class="loading">暂无数据</li>';
            }
            if (metaEl) {
              metaEl.textContent = date + " 人气股共 " + count + " 只";
            }
          })
          .catch(function (err) {
            setError(metaEl, listEl, err.message || "按日查询失败");
          });
      });
    }
    // 机构买卖（东财）：按交易日期查询
    var orgDateBtn = document.getElementById("org-date-btn");
    var orgDateInput = document.getElementById("org-date");
    if (orgDateBtn && orgDateInput) {
      orgDateInput.value = todayStr;
      orgDateBtn.addEventListener("click", function () {
        if (currentSourceId !== "eastmoney_org_trade") return;
        var date = orgDateInput.value;
        if (!date) return;
        setLoading(metaEl, listEl);
        var url = API_BASE + "/" + encodeURIComponent(currentSourceId) + "/list?date=" + encodeURIComponent(date);
        fetch(url)
          .then(function (r) {
            if (!r.ok) throw new Error("查询失败 " + r.status);
            return r.json();
          })
          .then(function (data) {
            var items = data.items || data || [];
            var count = data.count != null ? data.count : items.length;
            setResults(metaEl, listEl, date + " 机构买卖共 " + count + " 条", items);
          })
          .catch(function (err) {
            setError(metaEl, listEl, err.message || "按日查询失败");
          });
      });
    }
  }

  function initPremarket() {
    var form = document.getElementById("form-premarket");
    var metaEl = document.getElementById("premarket-meta");
    var listEl = document.getElementById("result-premarket");
    var dateInput = document.getElementById("premarket-date");
    if (!form || !dateInput) return;
    var today = new Date();
    var y = today.getFullYear(), m = today.getMonth() + 1, d = today.getDate();
    dateInput.value = y + "-" + (m < 10 ? "0" : "") + m + "-" + (d < 10 ? "0" : "") + d;

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var date = dateInput.value;
      if (!date) return;
      setLoading(metaEl, listEl);
      var url = API_BASE + "/" + encodeURIComponent(currentSourceId) + "/premarket?date=" + encodeURIComponent(date);
      fetch(url)
        .then(function (r) {
          if (!r.ok) throw new Error("请求失败 " + r.status);
          return r.json();
        })
        .then(function (data) {
          const items = data.items || [];
          const count = data.premarket_count != null ? data.premarket_count : items.length;
          setResults(metaEl, listEl, date + " 盘前快讯（9:30 前）共 " + count + " 条", items);
        })
        .catch(function (err) {
          setError(metaEl, listEl, err.message || "查询失败");
        });
    });
  }

  function initRealtime() {
    var form = document.getElementById("form-realtime");
    var metaEl = document.getElementById("realtime-meta");
    var listEl = document.getElementById("result-realtime");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var symbolsInput = document.getElementById("realtime-symbols");
      var symbols = symbolsInput ? symbolsInput.value.trim() : "";
      setLoading(metaEl, listEl);
      var url = REALTIME_BASE + "/quotes";
      if (symbols) {
        url += "?symbols=" + encodeURIComponent(symbols);
      }
      fetch(url)
        .then(function (r) {
          if (!r.ok) throw new Error("查询失败 " + r.status);
          return r.json();
        })
        .then(function (data) {
          var items = data.items || [];
          var count = data.count != null ? data.count : items.length;
          var meta = "共 " + count + " 条（来源 " + (data.source || "qt.gtimg.cn") + "）";
          if (symbols) {
            meta = "代码：" + symbols + " · " + meta;
          } else {
            meta = "默认大盘指数 · " + meta;
          }
          if (metaEl) metaEl.textContent = meta;
          if (listEl) {
            if (!items.length) {
              listEl.innerHTML = '<li class="loading">暂无数据</li>';
            } else {
              listEl.innerHTML = items.map(renderRealtimeRow).join("");
            }
          }
        })
        .catch(function (err) {
          setError(metaEl, listEl, err.message || "查询失败");
        });
    });

    // 页面加载时自动请求一次默认大盘指数，方便点开即可看到数据
    form.dispatchEvent(new Event("submit"));
  }

  function loadPrecious() {
    var metaEl = document.getElementById("precious-meta");
    var listEl = document.getElementById("result-precious");
    if (!listEl) return;
    setLoading(metaEl, listEl);
    fetch(REALTIME_BASE + "/precious-metals")
      .then(function (r) {
        if (!r.ok) throw new Error("查询失败 " + r.status);
        return r.json();
      })
      .then(function (data) {
        if (data.success === false) {
          setError(metaEl, listEl, data.detail || data.error || "贵金属数据暂时不可用");
          return;
        }
        var items = data.items || [];
        var source = data.source || "黄金价格网";
        var total = data.total_products != null ? data.total_products : items.length;
        if (metaEl) metaEl.textContent = "共 " + total + " 种 · 来源 " + source;
        if (listEl) {
          if (!items.length) {
            listEl.innerHTML = '<li class="loading">暂无数据</li>';
          } else {
            listEl.innerHTML = items.map(renderPreciousRow).join("");
          }
        }
      })
      .catch(function (err) {
        setError(metaEl, listEl, err.message || "查询失败");
      });
  }

  function initPrecious() {
    var btn = document.getElementById("precious-query-btn");
    if (btn) btn.addEventListener("click", loadPrecious);
  }

  function initConditions() {
    var form = document.getElementById("form-conditions");
    var metaEl = document.getElementById("conditions-meta");
    var listEl = document.getElementById("result-conditions");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var strategySelect = document.getElementById("cond-strategy");
      var queryInput = document.getElementById("cond-query");
      var limitInput = document.getElementById("cond-limit");
      var strategy = strategySelect ? strategySelect.value : "";
      var q = queryInput ? queryInput.value.trim() : "";
      var limit = limitInput && limitInput.value ? limitInput.value : "50";
      if (!strategy && !q) {
        setError(metaEl, listEl, "请至少选择一个预设策略或填写自定义条件");
        return;
      }
      setLoading(metaEl, listEl);
      var params = [];
      // 若用户输入了自定义条件，则仅按自定义条件 q 查询，不再带上预设 strategy
      if (q) {
        params.push("q=" + encodeURIComponent(q));
      } else if (strategy) {
        params.push("strategy=" + encodeURIComponent(strategy));
      }
      if (limit) params.push("limit=" + encodeURIComponent(limit));
      var url = REALTIME_BASE + "/conditions";
      if (params.length) {
        url += "?" + params.join("&");
      }
      fetch(url)
        .then(function (r) {
          if (!r.ok) throw new Error("查询失败 " + r.status);
          return r.json();
        })
        .then(function (data) {
          var items = data.items || [];
          var count = items.length;
          var strategyLabel = strategySelect && strategySelect.selectedOptions.length
            ? strategySelect.selectedOptions[0].textContent
            : (strategy || "");
          var meta = "";
          if (q) {
            meta = "自定义条件：" + q;
          } else if (strategyLabel) {
            meta = "预设策略：" + strategyLabel;
          }
          meta += (meta ? " · " : "") + "命中 " + count + " 只股票";
          if (metaEl) metaEl.textContent = meta;
          if (listEl) {
            if (!items.length) {
              listEl.innerHTML = '<li class="loading">暂无结果</li>';
            } else {
              listEl.innerHTML = items.map(renderConditionRow).join("");
            }
          }
        })
        .catch(function (err) {
          setError(metaEl, listEl, err.message || "查询失败");
        });
    });
  }

  var sourceNames = {};
  var cronTasks = [];

  function loadCronTasks() {
    var tbody = document.getElementById("cron-tasks-tbody");
    var msg = document.getElementById("cron-message");
    if (!tbody) return;
    tbody.innerHTML = "<tr><td colspan='5'>加载中…</td></tr>";
    fetch(CRON_BASE + "/tasks")
      .then(function (r) {
        if (!r.ok) return Promise.reject(new Error(r.status + " " + r.statusText));
        return r.json();
      })
      .then(function (data) {
        var tasks = data.tasks || [];
        if (data._unavailable && data.error) {
          tbody.innerHTML = "<tr><td colspan='5' class='error'>定时任务服务未就绪，请检查依赖（pip install apscheduler）及服务重启。错误：" + escapeHtml(data.error) + "</td></tr>";
          msg.textContent = "";
          return;
        }
        cronTasks = tasks;
        renderCronTasks();
        msg.textContent = tasks.length ? "共 " + tasks.length + " 个任务" : "暂无任务，可点击「新增任务」";
      })
      .catch(function (err) {
        tbody.innerHTML = "<tr><td colspan='4' class='error'>加载失败（" + escapeHtml(err.message) + "）。请确认服务已启动且未使用子路径部署。</td></tr>";
        msg.textContent = "";
      });
  }

  function renderCronTasks() {
    var tbody = document.getElementById("cron-tasks-tbody");
    if (!tbody) return;
    var tasks = cronTasks || [];
    var filterSel = document.getElementById("cron-filter-source");
    var filterId = filterSel ? filterSel.value : "";
    if (filterId) {
      tasks = tasks.filter(function (t) { return t.source_id === filterId; });
    }
    if (!tasks.length) {
      tbody.innerHTML = "<tr><td colspan='5'>暂无任务</td></tr>";
      return;
    }
    tbody.innerHTML = tasks.map(function (t) {
      var name = sourceNames[t.source_id] || t.source_id;
      var enabled = !!t.enabled;
      var enabledText = enabled ? "启用" : "停用";
      var enabledClass = enabled ? "log-success" : "log-error";
      var lastStatus = t.last_status || "-";
      var lastAt = t.last_finished_at || t.last_started_at || "";
      var lastText = lastStatus;
      if (lastAt) {
        lastText += " · " + lastAt;
      }
      var lastClass = "log-status";
      if (lastStatus === "success" || lastStatus === "ok" || lastStatus === "running") {
        lastClass += " log-success";
      } else if (lastStatus === "failed" || lastStatus === "error") {
        lastClass += " log-error";
      }
      return (
        "<tr data-task-id='" + t.id + "' data-source-id='" + t.source_id + "'>" +
        "<td>" + escapeHtml(name) + "</td>" +
        "<td><code>" + escapeHtml(t.cron_expr) + "</code></td>" +
        "<td><span class='task-status " + enabledClass + "'>" + enabledText + "</span></td>" +
        "<td><span class='" + lastClass + "'>" + escapeHtml(lastText) + "</span></td>" +
        "<td class='cron-actions-cell'>" +
        "<button type='button' class='btn btn-small btn-edit' data-id='" + t.id + "'>编辑</button> " +
        "<button type='button' class='btn btn-small btn-run' data-id='" + t.id + "'>执行</button> " +
        "<button type='button' class='btn btn-small btn-logs' data-id='" + t.id + "'>日志</button> " +
        "<button type='button' class='btn btn-small btn-toggle' data-id='" + t.id + "' data-enabled='" + (enabled ? "1" : "0") + "'>" + (enabled ? "停用" : "启用") + "</button> " +
        "<button type='button' class='btn btn-small btn-delete' data-id='" + t.id + "'>删除</button>" +
        "</td></tr>"
      );
    }).join("");
    tbody.querySelectorAll(".btn-edit").forEach(function (btn) {
      btn.addEventListener("click", function () { openCronEdit(parseInt(btn.getAttribute("data-id"), 10)); });
    });
    tbody.querySelectorAll(".btn-run").forEach(function (btn) {
      btn.addEventListener("click", function () { runCronTask(parseInt(btn.getAttribute("data-id"), 10)); });
    });
    tbody.querySelectorAll(".btn-logs").forEach(function (btn) {
      btn.addEventListener("click", function () { openCronLogs(parseInt(btn.getAttribute("data-id"), 10)); });
    });
    tbody.querySelectorAll(".btn-toggle").forEach(function (btn) {
      btn.addEventListener("click", function () { toggleCronTask(parseInt(btn.getAttribute("data-id"), 10), btn.getAttribute("data-enabled") !== "1"); });
    });
    tbody.querySelectorAll(".btn-delete").forEach(function (btn) {
      btn.addEventListener("click", function () { deleteCronTask(parseInt(btn.getAttribute("data-id"), 10)); });
    });
  }

  function openCronAdd() {
    document.getElementById("cron-dialog-title").textContent = "新增任务";
    document.getElementById("cron-edit-id").value = "";
    document.getElementById("cron-expr").value = "0 8 * * *";
    document.getElementById("cron-enabled").checked = true;
    var sel = document.getElementById("cron-source-id");
    sel.innerHTML = "";
    Object.keys(sourceNames).forEach(function (id) {
      var opt = document.createElement("option");
      opt.value = id;
      opt.textContent = sourceNames[id];
      sel.appendChild(opt);
    });
    sel.disabled = false;
    document.getElementById("cron-task-dialog").showModal();
  }

  function openCronEdit(taskId) {
    fetch(CRON_BASE + "/tasks/" + taskId)
      .then(function (r) { return r.json(); })
      .then(function (t) {
        document.getElementById("cron-dialog-title").textContent = "编辑任务";
        document.getElementById("cron-edit-id").value = t.id;
        document.getElementById("cron-source-id").innerHTML = "<option value='" + t.source_id + "'>" + escapeHtml(sourceNames[t.source_id] || t.source_id) + "</option>";
        document.getElementById("cron-source-id").disabled = true;
        document.getElementById("cron-expr").value = t.cron_expr;
        document.getElementById("cron-enabled").checked = !!t.enabled;
        document.getElementById("cron-task-dialog").showModal();
      });
  }

  function saveCronTask(e) {
    e.preventDefault();
    var id = document.getElementById("cron-edit-id").value;
    var sourceId = document.getElementById("cron-source-id").value;
    var cronExpr = document.getElementById("cron-expr").value.trim();
    var enabled = document.getElementById("cron-enabled").checked;
    var url = CRON_BASE + "/tasks";
    var method = "POST";
    var body = { source_id: sourceId, cron_expr: cronExpr, enabled: enabled };
    if (id) {
      url = CRON_BASE + "/tasks/" + id;
      method = "PATCH";
      body = { cron_expr: cronExpr, enabled: enabled };
    }
    fetch(url, {
      method: method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    })
      .then(function (r) {
        if (!r.ok) return r.json().then(function (j) { throw new Error(j.error || r.status); });
        return r.json();
      })
      .then(function () {
        document.getElementById("cron-task-dialog").close();
        loadCronTasks();
        document.getElementById("cron-message").textContent = "已保存";
      })
      .catch(function (err) {
        document.getElementById("cron-message").textContent = "保存失败：" + err.message;
      });
  }

  function runCronTask(taskId) {
    var msg = document.getElementById("cron-message");
    msg.textContent = "提交执行中…";
    fetch(CRON_BASE + "/tasks/" + taskId + "/run", { method: "POST" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        msg.textContent = "已提交执行，日志 ID " + (data.log_id || "");
      })
      .catch(function (err) {
        msg.textContent = "执行失败：" + err.message;
      });
  }

  function toggleCronTask(taskId, enable) {
    fetch(CRON_BASE + "/tasks/" + taskId, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: enable }),
    })
      .then(function (r) {
        if (!r.ok) throw new Error(r.status);
        return r.json();
      })
      .then(function () { loadCronTasks(); })
      .catch(function (err) {
        document.getElementById("cron-message").textContent = "操作失败：" + err.message;
      });
  }

  function bulkToggleCronTasks(enable) {
    var filterSel = document.getElementById("cron-filter-source");
    var filterId = filterSel ? filterSel.value : "";
    var targets = (cronTasks || []).filter(function (t) {
      if (filterId && t.source_id !== filterId) return false;
      return !!t.enabled !== enable;
    });
    if (!targets.length) {
      document.getElementById("cron-message").textContent = "当前分类下无需要切换状态的任务";
      return;
    }
    var msg = document.getElementById("cron-message");
    msg.textContent = "批量更新中…";
    Promise.all(
      targets.map(function (t) {
        return fetch(CRON_BASE + "/tasks/" + t.id, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: enable }),
        });
      })
    )
      .then(function () { loadCronTasks(); msg.textContent = "批量更新完成"; })
      .catch(function (err) { msg.textContent = "批量更新失败：" + err.message; });
  }

  function deleteCronTask(taskId) {
    if (!confirm("确定删除该任务？")) return;
    fetch(CRON_BASE + "/tasks/" + taskId, { method: "DELETE" })
      .then(function (r) {
        if (!r.ok) throw new Error(r.status);
        loadCronTasks();
        document.getElementById("cron-message").textContent = "已删除";
      })
      .catch(function (err) {
        document.getElementById("cron-message").textContent = "删除失败：" + err.message;
      });
  }

  function openCronLogs(taskId) {
    var taskName = document.querySelector("#cron-tasks-tbody tr[data-task-id='" + taskId + "'] td:first-child");
    document.getElementById("cron-logs-task-name").textContent = taskName ? " · " + taskName.textContent : "";
    document.getElementById("cron-log-detail").style.display = "none";
    document.getElementById("cron-logs-list").innerHTML = "加载中…";
    document.getElementById("cron-logs-dialog").showModal();
    fetch(CRON_BASE + "/tasks/" + taskId + "/logs?limit=50")
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var logs = data.logs || [];
        if (!logs.length) {
          document.getElementById("cron-logs-list").innerHTML = "<p>暂无日志</p>";
          return;
        }
        document.getElementById("cron-logs-list").innerHTML =
          "<table class='cron-logs-table'><thead><tr><th>开始时间</th><th>状态</th><th>操作</th></tr></thead><tbody>" +
          logs.map(function (log) {
            return (
              "<tr><td>" + escapeHtml(log.started_at || "") + "</td><td><span class='log-status log-" + escapeHtml(log.status) + "'>" + escapeHtml(log.status) + "</span></td>" +
              "<td><button type='button' class='btn btn-small btn-log-detail' data-log-id='" + log.id + "'>详情</button></td></tr>"
            );
          }).join("") +
          "</tbody></table>";
        document.getElementById("cron-logs-list").querySelectorAll(".btn-log-detail").forEach(function (btn) {
          btn.addEventListener("click", function () {
            showCronLogDetail(parseInt(btn.getAttribute("data-log-id"), 10));
          });
        });
      })
      .catch(function () {
        document.getElementById("cron-logs-list").innerHTML = "<p class='error'>加载日志失败</p>";
      });
  }

  function showCronLogDetail(logId) {
    fetch(CRON_BASE + "/logs/" + logId)
      .then(function (r) { return r.json(); })
      .then(function (log) {
        document.getElementById("cron-log-output").textContent = log.output || "(无输出)";
        document.getElementById("cron-log-error").textContent = log.error_msg || "";
        document.getElementById("cron-log-error").style.display = log.error_msg ? "block" : "none";
        document.getElementById("cron-log-detail").style.display = "block";
      });
  }

  function initJin10() {
    var form = document.getElementById("form-jin10");
    var metaEl = document.getElementById("jin10-meta");
    var listEl = document.getElementById("result-jin10");
    if (!form) return;
    // 设置默认日期为今天
    (function setToday() {
      var dateInput = document.getElementById("jin10-date");
      if (dateInput && !dateInput.value) {
        var t = new Date();
        var y = t.getFullYear(), m = t.getMonth() + 1, d = t.getDate();
        dateInput.value = y + "-" + (m < 10 ? "0" : "") + m + "-" + (d < 10 ? "0" : "") + d;
      }
    })();
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var date = document.getElementById("jin10-date").value;
      var keyword = document.getElementById("jin10-keyword").value.trim();
      var symbol = document.getElementById("jin10-symbol").value.trim();
      var limit = parseInt(document.getElementById("jin10-limit").value, 10) || 20;
      setLoading(metaEl, listEl);
      // 根据填写的内容决定操作类型
      if (symbol) {
        // 查询行情
        fetchJin10Quote(symbol, metaEl, listEl);
      } else if (keyword) {
        // 搜索快讯或文章（先按快讯搜索）
        fetchJin10Search(keyword, limit, metaEl, listEl);
      } else if (date) {
        // 按日期查询快讯
        fetchJin10List(date, limit, metaEl, listEl);
      } else {
        setError(metaEl, listEl, "请至少填写日期、关键词或行情代码之一");
      }
    });
    document.getElementById("jin10-latest-btn").addEventListener("click", function () {
      var metaEl = document.getElementById("jin10-meta");
      var listEl = document.getElementById("result-jin10");
      setLoading(metaEl, listEl);
      fetchJin10Latest(20, metaEl, listEl);
    });
    document.getElementById("jin10-list-btn").addEventListener("click", function () {
      var dateInput = document.getElementById("jin10-date");
      var limitInput = document.getElementById("jin10-limit");
      var date = dateInput ? dateInput.value : "";
      var limit = limitInput ? parseInt(limitInput.value, 10) : 20;
      if (!date) {
        alert("请先选择日期");
        return;
      }
      var metaEl = document.getElementById("jin10-meta");
      var listEl = document.getElementById("result-jin10");
      setLoading(metaEl, listEl);
      fetchJin10List(date, limit, metaEl, listEl);
    });
    document.getElementById("jin10-search-btn").addEventListener("click", function () {
      var keywordInput = document.getElementById("jin10-keyword");
      var limitInput = document.getElementById("jin10-limit");
      var keyword = keywordInput ? keywordInput.value.trim() : "";
      var limit = limitInput ? parseInt(limitInput.value, 10) : 20;
      if (!keyword) {
        alert("请先输入关键词");
        return;
      }
      var metaEl = document.getElementById("jin10-meta");
      var listEl = document.getElementById("result-jin10");
      setLoading(metaEl, listEl);
      fetchJin10Search(keyword, limit, metaEl, listEl);
    });
    document.getElementById("jin10-quote-btn").addEventListener("click", function () {
      var symbolInput = document.getElementById("jin10-symbol");
      var symbol = symbolInput ? symbolInput.value.trim() : "";
      if (!symbol) {
        alert("请先输入行情代码");
        return;
      }
      var metaEl = document.getElementById("jin10-meta");
      var listEl = document.getElementById("result-jin10");
      setLoading(metaEl, listEl);
      fetchJin10Quote(symbol, metaEl, listEl);
    });
  }

  function fetchJin10Latest(limit, metaEl, listEl) {
    fetch(API_BASE + "/jin10/latest?limit=" + encodeURIComponent(limit))
      .then(function (r) {
        if (!r.ok) throw new Error("查询失败 " + r.status);
        return r.json();
      })
      .then(function (data) {
        var items = data.items || [];
        setResults(metaEl, listEl, "金十最新快讯 " + items.length + " 条", items, renderJin10Item);
      })
      .catch(function (err) {
        setError(metaEl, listEl, err.message || "查询失败");
      });
  }

  function fetchJin10List(date, limit, metaEl, listEl) {
    fetch(API_BASE + "/jin10/list?date=" + encodeURIComponent(date) + "&limit=" + encodeURIComponent(limit))
      .then(function (r) {
        if (!r.ok) throw new Error("查询失败 " + r.status);
        return r.json();
      })
      .then(function (data) {
        var items = data.items || [];
        setResults(metaEl, listEl, "金十快讯 " + date + " 共 " + items.length + " 条", items, renderJin10Item);
      })
      .catch(function (err) {
        setError(metaEl, listEl, err.message || "查询失败");
      });
  }

  function fetchJin10Search(keyword, limit, metaEl, listEl) {
    fetch(API_BASE + "/jin10/search?q=" + encodeURIComponent(keyword) + "&limit=" + encodeURIComponent(limit))
      .then(function (r) {
        if (!r.ok) throw new Error("查询失败 " + r.status);
        return r.json();
      })
      .then(function (data) {
        var items = data.items || [];
        setResults(metaEl, listEl, "搜索「" + escapeHtml(keyword) + "」共 " + items.length + " 条", items, renderJin10Item);
      })
      .catch(function (err) {
        setError(metaEl, listEl, err.message || "查询失败");
      });
  }

  function fetchJin10Quote(symbols, metaEl, listEl) {
    // 行情查询需要调用特殊 handlers，这里简化处理：提示使用 CLI 或显示说明
    setError(metaEl, listEl, "行情查询请使用 CLI: python3 query_jin10.py quote " + escapeHtml(symbols) + "\\n或配置 MCP 后通过 handlers 调用。");
  }

  function renderJin10Item(item) {
    var timeStr = item.time ? formatTime(new Date(item.time).getTime() / 1000) : "";
    var title = item.title || "";
    var content = item.content || "";
    var url = item.url || "";
    var html = '<li class="card">' +
      '<div class="card-time">' + escapeHtml(timeStr) + (item.source ? " · " + escapeHtml(item.source) : "") + '</div>';
    if (title) {
      html += '<h3 class="card-title">' + escapeHtml(title) + '</h3>';
    }
    if (content) {
      html += '<div class="card-summary">' + escapeHtml(content) + '</div>';
    }
    if (url) {
      html += '<div class="card-summary"><a href="' + escapeHtml(url) + '" target="_blank">查看原文</a></div>';
    }
    html += '</li>';
    return html;
  }

  function initCron() {
    var addBtn = document.getElementById("cron-add-btn");
    var refreshBtn = document.getElementById("cron-refresh-btn");
    var filterSel = document.getElementById("cron-filter-source");
    var enableSourceBtn = document.getElementById("cron-enable-source-btn");
    var disableSourceBtn = document.getElementById("cron-disable-source-btn");
    var form = document.getElementById("cron-task-form");
    var cancelBtn = document.getElementById("cron-dialog-cancel");
    var logsClose = document.getElementById("cron-logs-close");
    if (addBtn) addBtn.addEventListener("click", openCronAdd);
    if (refreshBtn) refreshBtn.addEventListener("click", loadCronTasks);
    if (filterSel) {
      // 填充分组选项
      filterSel.innerHTML = "<option value=''>全部</option>";
      Object.keys(sourceNames).forEach(function (id) {
        var opt = document.createElement("option");
        opt.value = id;
        opt.textContent = sourceNames[id];
        filterSel.appendChild(opt);
      });
      filterSel.addEventListener("change", function () {
        renderCronTasks();
      });
    }
    if (enableSourceBtn) {
      enableSourceBtn.addEventListener("click", function () { bulkToggleCronTasks(true); });
    }
    if (disableSourceBtn) {
      disableSourceBtn.addEventListener("click", function () { bulkToggleCronTasks(false); });
    }
    if (form) form.addEventListener("submit", saveCronTask);
    if (cancelBtn) cancelBtn.addEventListener("click", function () { document.getElementById("cron-task-dialog").close(); });
    if (logsClose) logsClose.addEventListener("click", function () { document.getElementById("cron-logs-dialog").close(); });
    document.querySelectorAll(".cron-presets .btn-preset").forEach(function (btn) {
      btn.addEventListener("click", function () {
        document.getElementById("cron-expr").value = btn.getAttribute("data-expr") || "";
      });
    });
  }

  function init() {
    function bindForms() {
      initTabs();
      initSearch();
      initPremarket();
    initRealtime();
    initPrecious();
    initConditions();
    initPopular();
      initCron();
      initJin10();
      // 确保在 DOM 加载完成后才绑定 paper 事件
      bindPaperEvents();
    }
    fetchSources()
      .then(bindForms)
      .catch(function (err) {
        console.error(err);
        var meta = document.getElementById("search-meta");
        if (meta) meta.innerHTML = '<span class="error">无法加载分类列表，请确认服务已启动。检索与盘前仍可使用当前分类（同花快讯）。</span>';
        bindForms();
      });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

// ---------------- paper trade ----------------
function paperValueToneClass(value) {
  if (value == null || value === '') return 'paper-tone-neutral';
  const num = Number(value);
  if (Number.isNaN(num) || num === 0) return 'paper-tone-neutral';
  return num > 0 ? 'paper-tone-up' : 'paper-tone-down';
}

function formatPaperPercent(value) {
  if (value == null || value === '') return '-';
  const num = Number(value);
  if (Number.isNaN(num)) return '-';
  const sign = num > 0 ? '+' : '';
  return sign + (num * 100).toFixed(2) + '%';
}

function formatPaperPrice(value) {
  if (value == null || value === '') return '-';
  return Number(value).toFixed(2);
}

function formatPaperAmount(value) {
  if (value == null || value === '') return '-';
  return Number(value).toFixed(2);
}

function renderPaperOverviewCard(item) {
  var hasFundMetrics = item && (
    item.virtual_principal != null ||
    item.virtual_balance != null ||
    item.market_value != null ||
    item.total_assets != null ||
    item.total_profit != null ||
    item.total_profit_rate != null
  );
  return (
    '<li class="card">' +
    '<div class="card-time">策略：' + escapeHtml(item.strategy_name || '') + ' · 版本：' + escapeHtml(item.strategy_version || '') + '</div>' +
    '<h3 class="card-title">当前持仓 ' + (item.current_positions_count || 0) + ' · 已平仓 ' + (item.closed_positions_count || 0) + '</h3>' +
    '<div class="card-summary">总胜率：<span class="paper-value-tone ' + paperValueToneClass(item.total_win_rate) + '">' + formatPaperPercent(item.total_win_rate) + '</span> · 平均收益：<span class="paper-value-tone ' + paperValueToneClass(item.avg_return_rate) + '">' + formatPaperPercent(item.avg_return_rate) + '</span></div>' +
    (item.latest_run_time ? '<div class="card-summary">最近运行：' + escapeHtml(item.latest_run_time) + '</div>' : '') +
    (hasFundMetrics
      ? '<div class="paper-kpi-grid">' +
          '<div class="paper-kpi-item"><div class="paper-kpi-label">虚拟本金</div><div class="paper-kpi-value">' + formatPaperAmount(item.virtual_principal) + '</div></div>' +
          '<div class="paper-kpi-item"><div class="paper-kpi-label">虚拟余额</div><div class="paper-kpi-value">' + formatPaperAmount(item.virtual_balance) + '</div></div>' +
          '<div class="paper-kpi-item"><div class="paper-kpi-label">持仓市值</div><div class="paper-kpi-value">' + formatPaperAmount(item.market_value) + '</div></div>' +
          '<div class="paper-kpi-item"><div class="paper-kpi-label">总资产</div><div class="paper-kpi-value">' + formatPaperAmount(item.total_assets) + '</div></div>' +
          '<div class="paper-kpi-item"><div class="paper-kpi-label">总收益</div><div class="paper-kpi-value paper-value-tone ' + paperValueToneClass(item.total_profit) + '">' + formatPaperAmount(item.total_profit) + '</div></div>' +
          '<div class="paper-kpi-item"><div class="paper-kpi-label">总收益率</div><div class="paper-kpi-value paper-value-tone ' + paperValueToneClass(item.total_profit_rate) + '">' + formatPaperPercent(item.total_profit_rate) + '</div></div>' +
        '</div>'
      : '') +
    '</li>'
  );
}

function renderPaperPositionRow(item) {
  const qty = Number(item.quantity || 0);
  const buyPrice = item.buy_price != null ? Number(item.buy_price) : null;
  const latestPrice = item.latest_price != null ? Number(item.latest_price) : null;
  const marketValue = (qty && latestPrice != null) ? latestPrice * qty : null;
  const costAmount = (qty && buyPrice != null) ? buyPrice * qty : null;
  const unrealizedPnl = (marketValue != null && costAmount != null) ? (marketValue - costAmount) : null;
  const detailBtn = item.id != null
    ? '<button type="button" class="btn btn-secondary paper-detail-btn" data-position-id="' + item.id + '">查看轨迹</button>'
    : '';
  return (
    '<li class="card">' +
    '<div class="card-time">' + escapeHtml(item.symbol || '') + ' · ' + '<span class=\"paper-badge paper-badge-pool\">' + escapeHtml(item.pool_type || '') + '</span>' + ' · ' + '<span class=\"paper-badge paper-badge-status\">' + escapeHtml(item.status || '') + '</span>' + '</div>' +
    '<h3 class="card-title">' + escapeHtml(item.stock_name || '') + '</h3>' +
    '<div class="card-summary">买入价：' + formatPaperPrice(item.buy_price) +
    ' · 当前价：' + formatPaperPrice(item.latest_price) +
    ' · 浮动收益：<span class="paper-value-tone ' + paperValueToneClass(item.latest_return_rate) + '">' + formatPaperPercent(item.latest_return_rate) + '</span></div>' +
    '<div class="card-summary">持仓股数：' + qty +
    ' · 当前市值：' + formatPaperAmount(marketValue) +
    ' · 浮动盈亏：<span class="paper-value-tone ' + paperValueToneClass(unrealizedPnl) + '">' + formatPaperAmount(unrealizedPnl) + '</span></div>' +
    '<div class="card-summary">持仓天数：' + (item.holding_days != null ? item.holding_days : '-') +
    ' · 最大浮盈：<span class="paper-value-tone ' + paperValueToneClass(item.max_return_rate) + '">' + formatPaperPercent(item.max_return_rate) + '</span>' +
    ' · 最大浮亏：<span class="paper-value-tone ' + paperValueToneClass(item.min_return_rate) + '">' + formatPaperPercent(item.min_return_rate) + '</span></div>' +
    '<div class="card-summary">买入时间：' + escapeHtml(item.buy_time || '') + ' · 计划卖出：' + escapeHtml(item.planned_sell_date || '') + ' · 更新时间：' + escapeHtml(item.updated_at || '') + '</div>' +
    '<div class="card-summary">' + detailBtn + '</div>' +
    '</li>'
  );
}

function renderPaperSnapshotRow(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">快照时间：' + escapeHtml(item.snapshot_time || '') + '</div>' +
    '<div class="card-summary">价格：' + formatPaperPrice(item.price) +
    ' · 收益率：<span class="paper-value-tone ' + paperValueToneClass(item.return_rate) + '">' + formatPaperPercent(item.return_rate) + '</span>' +
    ' · 持仓天数：' + (item.holding_days != null ? item.holding_days : '-') + '</div>' +
    '</li>'
  );
}

async function fetchPaperPositionDetail(positionId) {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  stopPaperPositionsAutoRefresh();
  if (!meta || !list) return;
  meta.textContent = '加载持仓轨迹中...';
  list.innerHTML = '';
  try {
    const res = await fetch('/api/v1/paper-trade/positions/' + positionId);
    const data = await res.json();
    if (!res.ok || !data || !data.position) {
      meta.textContent = '未找到持仓详情';
      list.innerHTML = '<li class="card"><div class="card-summary">未找到该持仓的轨迹详情。</div></li>';
      return;
    }
    const positionCard = renderPaperPositionRow(data.position);
    const snapshots = (data.snapshots || []).slice(0, 20);
    const snapshotsHtml = snapshots.length
      ? snapshots.map(renderPaperSnapshotRow).join('')
      : '<li class="card"><div class="card-summary">暂无收益轨迹快照，可先手动刷新或等待自动刷新积累数据。</div></li>';
    list.innerHTML = '<div class="paper-grid">' +
      '<li class="card"><div class="card-summary"><button type="button" class="btn btn-secondary" id="paper-back-to-positions-btn">返回持仓列表</button></div></li>' +
      positionCard +
      '<li class="card"><h3 class="card-title">最近收益轨迹</h3><div class="card-summary">展示最近 ' + snapshots.length + ' 条快照</div></li>' +
      snapshotsHtml +
      '</div>';
    meta.textContent = '持仓轨迹：' + escapeHtml(data.position.symbol || '') + ' · 快照 ' + snapshots.length + ' 条';
  } catch (err) {
    meta.textContent = '加载持仓轨迹失败';
    list.innerHTML = '<li class="card"><div class="card-summary">轨迹详情加载失败，请稍后重试。</div></li>';
  }
}

function renderPaperRunRow(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">批次 #' + item.id + ' · ' + escapeHtml(item.trade_date || '') + '</div>' +
    '<h3 class="card-title">核心 ' + (item.core_count || 0) + ' · 观察 ' + (item.watch_count || 0) + ' · 跳过 ' + (item.skipped_count || 0) + '</h3>' +
    (item.report_path ? '<div class="card-summary">报告：' + escapeHtml(item.report_path) + '</div>' : '') +
    '</li>'
  );
}

function renderPaperTradeRow(item) {
  return (
    '<li class="card">' +
    '<div class="card-time">' + escapeHtml(item.side || '') + ' · ' + escapeHtml(item.symbol || '') + '</div>' +
    '<h3 class="card-title">' + escapeHtml(item.stock_name || '') + '</h3>' +
    '<div class="card-summary">价格：' + (item.price != null ? Number(item.price).toFixed(2) : '-') +
    ' · 数量：' + (item.quantity || 0) + ' · 金额：' + (item.amount != null ? Number(item.amount).toFixed(2) : '-') + '</div>' +
    '<div class="card-summary">时间：' + escapeHtml(item.trade_time || '') + '</div>' +
    '</li>'
  );
}

async function fetchPaperOverview() {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  meta.textContent = '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/overview');
  const data = await res.json();
  list.innerHTML = '<div class="paper-grid">' + renderPaperOverviewCard(data) + '</div>'; 
  meta.textContent = '已加载总览';
}

async function fetchPaperPositions(options) {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  const opts = options || {};
  const shouldRefresh = opts.refresh !== false;
  meta.textContent = shouldRefresh ? '加载并刷新实时价格中...' : '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/positions?status=open&refresh=' + (shouldRefresh ? 'true' : 'false'));
  const data = await res.json();
  list.innerHTML = '<div class="paper-grid">' + (data.items || []).map(renderPaperPositionRow).join('') + '</div>'; 
  if (!data.count) {
    meta.textContent = '当前持仓：0 条';
    return;
  }
  meta.textContent = '当前持仓：' + (data.count || 0) + ' 条 · 最近刷新：' + new Date().toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' });
}

async function fetchPaperRuns() {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  meta.textContent = '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/runs');
  const data = await res.json();
  list.innerHTML = '<div class="paper-grid">' + (data.items || []).map(renderPaperRunRow).join('') + '</div>'; 
  meta.textContent = '策略批次：' + (data.count || 0) + ' 条';
}

async function fetchPaperTrades() {
  const meta = document.getElementById('paper-meta');
  const list = document.getElementById('result-paper');
  meta.textContent = '加载中...';
  list.innerHTML = '';
  const res = await fetch('/api/v1/paper-trade/trades');
  const data = await res.json();
  list.innerHTML = '<div class="paper-grid">' + (data.items || []).map(renderPaperTradeRow).join('') + '</div>'; 
  meta.textContent = '交易流水：' + (data.count || 0) + ' 条';
}

function stopPaperPositionsAutoRefresh() {
  if (paperPositionsAutoRefreshTimer) {
    clearInterval(paperPositionsAutoRefreshTimer);
    paperPositionsAutoRefreshTimer = null;
  }
}

function startPaperPositionsAutoRefresh() {
  stopPaperPositionsAutoRefresh();
  paperPositionsAutoRefreshTimer = setInterval(function () {
    fetchPaperPositions({ refresh: true });
  }, 60000);
}

async function refreshPaperPositions() {
  const meta = document.getElementById('paper-meta');
  meta.textContent = '刷新中...';
  const res = await fetch('/api/v1/paper-trade/positions/refresh', { method: 'POST' });
  const data = await res.json();
  meta.textContent = '刷新完成：已刷新 ' + (data.refreshed_count || 0) + ' 条，失败 ' + (data.failed_count || 0) + ' 条';
  fetchPaperPositions({ refresh: false });
}


  function bindPaperEvents() {
    const overviewBtn = document.getElementById('paper-overview-btn');
    const positionsBtn = document.getElementById('paper-positions-btn');
    const runsBtn = document.getElementById('paper-runs-btn');
    const tradesBtn = document.getElementById('paper-trades-btn');
    const refreshBtn = document.getElementById('paper-refresh-positions-btn');

    if (overviewBtn && !overviewBtn.dataset.paperBound) {
      overviewBtn.dataset.paperBound = '1';
      overviewBtn.addEventListener('click', function () {
        stopPaperPositionsAutoRefresh();
        fetchPaperOverview();
      });
    }
    if (positionsBtn && !positionsBtn.dataset.paperBound) {
      positionsBtn.dataset.paperBound = '1';
      positionsBtn.addEventListener('click', function () {
        fetchPaperPositions({ refresh: true });
        startPaperPositionsAutoRefresh();
      });
    }
    if (runsBtn && !runsBtn.dataset.paperBound) {
      runsBtn.dataset.paperBound = '1';
      runsBtn.addEventListener('click', function () {
        stopPaperPositionsAutoRefresh();
        fetchPaperRuns();
      });
    }
    if (tradesBtn && !tradesBtn.dataset.paperBound) {
      tradesBtn.dataset.paperBound = '1';
      tradesBtn.addEventListener('click', function () {
        stopPaperPositionsAutoRefresh();
        fetchPaperTrades();
      });
    }
    if (refreshBtn && !refreshBtn.dataset.paperBound) {
      refreshBtn.dataset.paperBound = '1';
      refreshBtn.addEventListener('click', refreshPaperPositions);
    }
  }

  document.addEventListener('click', function (event) {
    const backBtn = event.target && event.target.closest ? event.target.closest('#paper-back-to-positions-btn') : null;
    if (backBtn) {
      fetchPaperPositions({ refresh: false });
      startPaperPositionsAutoRefresh();
      return;
    }
    const btn = event.target && event.target.closest ? event.target.closest('.paper-detail-btn') : null;
    if (!btn) return;
    const positionId = btn.getAttribute('data-position-id');
    if (!positionId) return;
    fetchPaperPositionDetail(positionId);
  });
})();
