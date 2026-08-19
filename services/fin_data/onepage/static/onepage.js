/* OnePage renderer. Online pages fetch aggregate data then interpretation; downloads use the embedded snapshot. */
(function () {
  "use strict";

  var UP = "#d43c3c";
  var DOWN = "#0aa06e";
  var PREFIX = window.ONEPAGE_PREFIX || "";
  var code = document.body.dataset.code || new URLSearchParams(window.location.search).get("code") || "600519";
  var $ = function (selector) { return document.querySelector(selector); };
  var esc = function (value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  };
  var number = function (value, digits) {
    if (value === null || value === undefined || value === "" || !Number.isFinite(Number(value))) return "暂无数据";
    return Number(value).toLocaleString("zh-CN", { maximumFractionDigits: digits == null ? 2 : digits });
  };
  var dateText = function (value) { return value ? String(value).slice(0, 10) : "—"; };
  var setText = function (selector, value) { var node = $(selector); if (node) node.textContent = value; };
  var items = function (payload) {
    if (Array.isArray(payload)) return payload;
    if (!payload || typeof payload !== "object") return [];
    return Array.isArray(payload.items) ? payload.items : (Array.isArray(payload.records) ? payload.records : []);
  };
  var value = function (row, keys) {
    for (var i = 0; i < keys.length; i += 1) if (row && row[keys[i]] !== null && row[keys[i]] !== undefined && row[keys[i]] !== "") return row[keys[i]];
    return null;
  };
  var metric = function (label, val, cls) {
    return '<div class="metric"><span class="metric-label">' + esc(label) + '</span><span class="metric-value ' + (cls || "") + '">' + esc(val) + '</span></div>';
  };
  var classify = function (val) { return Number(val) >= 0 ? "up" : "down"; };
  var contains503 = function (value) {
    if (!value || typeof value !== "object") return false;
    if (Number(value.status_code) === 503) return true;
    return Object.keys(value).some(function (key) { return contains503(value[key]); });
  };
  var scoreErrorKeys = ["flow", "kline_factor", "kline_daily", "benchmark", "fundamental", "cashflow", "snapshot_daily_basic", "research", "forecast", "events", "risk", "income", "mainbz", "industry", "announcements", "fund_portfolio"];
  var CARD_KEYS = ["business", "company", "finance", "price", "catalyst"];
  var CARD_LABELS = { business: "好生意", company: "好公司", finance: "好财务", price: "好价格", catalyst: "催化剂" };
  var promptModal = $("#ai-prompt-modal");
  var promptButton = $("#ai-prompt-btn");
  var promptCloseButton = $("#ai-prompt-close");
  var promptCancelButton = $("#ai-prompt-cancel");
  var promptSaveButton = $("#ai-prompt-save");
  var promptResetButton = $("#ai-prompt-reset");
  var promptTextarea = $("#ai-prompt-textarea");
  var promptStatus = $("#ai-prompt-status");
  var settingsModal = $("#ai-settings-modal");
  var settingsButton = $("#ai-settings-btn");
  var settingsCloseButton = $("#ai-settings-close");
  var settingsCancelButton = $("#ai-settings-cancel");
  var settingsSaveButton = $("#ai-settings-save");
  var settingsResetButton = $("#ai-settings-reset");
  var settingsClearKeyButton = $("#ai-settings-clear-key");
  var settingsBaseUrl = $("#ai-settings-baseurl");
  var settingsApiKey = $("#ai-settings-apikey");
  var settingsModel = $("#ai-settings-model");
  var settingsStatus = $("#ai-settings-status");
  var reassessButton = $("#ai-reassess-btn");
  var ratingRulesModal = $("#rating-rules-modal");
  var ratingChip = $("#rating");
  var latestData = null;
  var loadingReassess = false;
  var loadSeq = 0;
  var lastPostedHeight = 0;
  var heightNotifyTimer = 0;

  function measurePageHeight() {
    var shell = document.querySelector(".page-shell");
    var extra = 12;
    if (shell) {
      var rect = shell.getBoundingClientRect();
      return Math.ceil(rect.height + rect.top + (window.scrollY || 0) + extra);
    }
    var root = document.documentElement;
    var body = document.body;
    return Math.ceil(Math.max(
      root ? root.scrollHeight : 0,
      root ? root.offsetHeight : 0,
      body ? body.scrollHeight : 0,
      body ? body.offsetHeight : 0
    ) + extra);
  }

  function notifyParentHeight() {
    if (window.parent === window) return;
    var height = measurePageHeight();
    if (!height || height === lastPostedHeight) return;
    lastPostedHeight = height;
    try {
      window.parent.postMessage({ source: "onepage", type: "resize", height: height }, "*");
    } catch (error) { /* 跨域或父页未监听时忽略 */ }
  }

  function notifyParentQueried() {
    if (window.parent === window) return;
    try {
      window.parent.postMessage({ source: "onepage", type: "queried", code: code }, "*");
    } catch (error) { /* 跨域或父页未监听时忽略 */ }
  }

  function scheduleParentHeight() {
    if (window.parent === window) return;
    if (heightNotifyTimer) window.clearTimeout(heightNotifyTimer);
    heightNotifyTimer = window.setTimeout(notifyParentHeight, 40);
  }

  function revealModal(modal) {
    if (!modal) return;
    modal.hidden = false;
    modal.setAttribute("aria-hidden", "false");
    var card = modal.querySelector(".prompt-modal-card") || modal;
    if (card && card.scrollIntoView) {
      try { card.scrollIntoView({ block: "start", inline: "nearest" }); } catch (error) { /* ignore */ }
    }
    scheduleParentHeight();
  }

  function hideErrorPage() {
    var shell = document.querySelector(".page-shell");
    if (shell) shell.hidden = false;
    var node = $("#onepage-error-page");
    if (node) node.hidden = true;
    document.body.classList.remove("has-onepage-error");
  }

  function showErrorPage(status, payload, fallbackMessage) {
    var shell = document.querySelector(".page-shell");
    if (shell) shell.hidden = true;
    document.body.classList.add("has-onepage-error");
    var node = $("#onepage-error-page");
    if (!node) {
      node = document.createElement("div");
      node.id = "onepage-error-page";
      node.className = "onepage-error-page";
      node.setAttribute("role", "alert");
      document.body.appendChild(node);
    }
    var errorCode = payload && payload.error ? String(payload.error) : ("http_" + status);
    var detail = (payload && payload.detail) || fallbackMessage || "页面无法展示该报告";
    var friendly = errorCode === "unknown_code"
      ? "未找到该股票，请检查 6 位 A 股代码是否正确"
      : "报告加载失败，请确认代码后重试";
    node.hidden = false;
    node.innerHTML =
      '<div class="onepage-error-card">' +
        '<p class="eyebrow">FIN-DATA / ONEPAGE</p>' +
        '<h1>无法展示该报告</h1>' +
        '<p class="onepage-error-code">代码 ' + esc(code) + ' · ' + esc(errorCode) + '</p>' +
        '<p class="onepage-error-detail">' + esc(friendly) + '</p>' +
        '<p class="muted">' + esc(detail) + '</p>' +
        '<a class="primary-button onepage-error-home" href="' + esc(PREFIX + "/onepage") + '">回首页</a>' +
      '</div>';
    scheduleParentHeight();
  }

  function hideModal(modal) {
    if (!modal) return;
    modal.hidden = true;
    modal.setAttribute("aria-hidden", "true");
    scheduleParentHeight();
  }

  function setPromptStatus(isCustom, message, isError) {
    if (!promptStatus) return;
    promptStatus.classList.toggle("is-error", Boolean(isError));
    promptStatus.classList.toggle("is-success", !isError && Boolean(message));
    if (isCustom === null || isCustom === undefined) {
      promptStatus.textContent = message || "加载中…";
      return;
    }
    promptStatus.textContent = (isCustom ? "当前为自定义。" : "当前为内置默认。") + " 修改将影响全局 AI 解读。" + (message ? "\n" + message : "");
  }

  function promptRequest(path, options) {
    return fetch(PREFIX + path, options || {}).then(function (response) {
      return response.text().then(function (text) {
        var payload = {};
        try { payload = text ? JSON.parse(text) : {}; } catch (error) { payload = {}; }
        if (!response.ok) throw new Error(payload.detail || "HTTP " + response.status);
        return payload;
      });
    });
  }

  function setPromptActionState(disabled) {
    [promptSaveButton, promptResetButton].forEach(function (button) {
      if (button) button.disabled = disabled;
    });
  }

  function loadPromptState(message) {
    setPromptActionState(true);
    if (promptTextarea) promptTextarea.disabled = true;
    setPromptStatus(null, "提示词加载中…", false);
    return promptRequest("/api/v1/composite/onepage/prompt")
      .then(function (payload) {
        if (promptTextarea) promptTextarea.value = payload.system_prompt || "";
        if (promptTextarea) promptTextarea.disabled = false;
        setPromptActionState(false);
        setPromptStatus(Boolean(payload.is_custom), message || "", false);
        return payload;
      })
      .catch(function (error) {
        if (promptTextarea) promptTextarea.disabled = true;
        setPromptStatus(null, "提示词加载失败：" + error.message, true);
        throw error;
      });
  }

  function openPromptModal() {
    if (!promptModal) return;
    revealModal(promptModal);
    loadPromptState().catch(function () { /* 状态行已展示错误 */ });
  }

  function closePromptModal() {
    hideModal(promptModal);
  }

  function savePrompt() {
    if (!promptTextarea || !promptSaveButton) return;
    setPromptActionState(true);
    promptTextarea.disabled = true;
    setPromptStatus(null, "提示词保存中…", false);
    promptRequest("/api/v1/composite/onepage/prompt", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ system_prompt: promptTextarea.value })
    })
      .then(function (payload) {
        promptTextarea.disabled = false;
        setPromptActionState(false);
        setPromptStatus(Boolean(payload.is_custom), "已保存，下次解读生效。刷新页面或重新生成报告以应用。", false);
      })
      .catch(function (error) {
        promptTextarea.disabled = false;
        setPromptActionState(false);
        setPromptStatus(null, "保存失败：" + error.message, true);
      });
  }

  function resetPrompt() {
    if (!window.confirm("确认恢复内置默认提示词？")) return;
    setPromptActionState(true);
    if (promptTextarea) promptTextarea.disabled = true;
    setPromptStatus(null, "正在恢复内置默认…", false);
    promptRequest("/api/v1/composite/onepage/prompt", { method: "DELETE" })
      .then(function () { return loadPromptState("已恢复内置默认。下次解读将使用内置提示词。"); })
      .catch(function (error) {
        if (promptTextarea) promptTextarea.disabled = false;
        setPromptActionState(false);
        setPromptStatus(null, "恢复失败：" + error.message, true);
      });
  }

  if (promptButton && promptModal) {
    promptButton.addEventListener("click", openPromptModal);
    if (promptCloseButton) promptCloseButton.addEventListener("click", closePromptModal);
    if (promptCancelButton) promptCancelButton.addEventListener("click", closePromptModal);
    if (promptSaveButton) promptSaveButton.addEventListener("click", savePrompt);
    if (promptResetButton) promptResetButton.addEventListener("click", resetPrompt);
    promptModal.addEventListener("click", function (event) {
      if (event.target === promptModal) closePromptModal();
    });
  }

  function setSettingsStatus(message, isError) {
    if (!settingsStatus) return;
    settingsStatus.classList.toggle("is-error", Boolean(isError));
    settingsStatus.classList.toggle("is-success", !isError && Boolean(message) && message.indexOf("已") === 0);
    settingsStatus.textContent = message || "";
  }

  function setSettingsActionState(disabled) {
    [settingsSaveButton, settingsResetButton, settingsClearKeyButton].forEach(function (button) {
      if (button) button.disabled = disabled;
    });
  }

  function loadSettingsState(message) {
    setSettingsActionState(true);
    setSettingsStatus("设置加载中…", false);
    return promptRequest("/api/v1/composite/onepage/llm-settings")
      .then(function (payload) {
        if (settingsBaseUrl) settingsBaseUrl.value = payload.base_url || "";
        if (settingsModel) settingsModel.value = payload.model || "";
        if (settingsApiKey) {
          settingsApiKey.value = "";
          settingsApiKey.placeholder = payload.api_key_masked
            ? ("已配置：" + payload.api_key_masked)
            : "未配置，可填写新密钥";
        }
        setSettingsActionState(false);
        var sourceLabel = payload.source === "file" ? "OnePage 本地设置" : "服务端环境变量";
        setSettingsStatus(
          (message || ("当前来源：" + sourceLabel + (payload.api_key_configured ? "，密钥已配置" : "，密钥未配置"))) ,
          false
        );
        return payload;
      })
      .catch(function (error) {
        setSettingsActionState(false);
        setSettingsStatus("设置加载失败：" + error.message, true);
        throw error;
      });
  }

  function openSettingsModal() {
    if (!settingsModal) return;
    revealModal(settingsModal);
    loadSettingsState().catch(function () { /* 状态行已展示错误 */ });
  }

  function closeSettingsModal() {
    hideModal(settingsModal);
  }

  function saveSettings(extra) {
    setSettingsActionState(true);
    setSettingsStatus("设置保存中…", false);
    var body = {
      base_url: settingsBaseUrl ? settingsBaseUrl.value : "",
      model: settingsModel ? settingsModel.value : "",
      api_key: settingsApiKey ? settingsApiKey.value : ""
    };
    if (extra && extra.clear_api_key) body.clear_api_key = true;
    promptRequest("/api/v1/composite/onepage/llm-settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
      .then(function () {
        return loadSettingsState("已保存。仅影响 OnePage AI 解读；可点「重新评估」立即验证。");
      })
      .catch(function (error) {
        setSettingsActionState(false);
        setSettingsStatus("保存失败：" + error.message, true);
      });
  }

  function resetSettings() {
    if (!window.confirm("确认清除 OnePage LLM 设置并回退到服务端 DEEPSEEK_* 环境变量？")) return;
    setSettingsActionState(true);
    setSettingsStatus("正在恢复默认…", false);
    promptRequest("/api/v1/composite/onepage/llm-settings", { method: "DELETE" })
      .then(function () { return loadSettingsState("已恢复默认（使用服务端环境变量）。"); })
      .catch(function (error) {
        setSettingsActionState(false);
        setSettingsStatus("恢复失败：" + error.message, true);
      });
  }

  if (settingsButton && settingsModal) {
    settingsButton.addEventListener("click", openSettingsModal);
    if (settingsCloseButton) settingsCloseButton.addEventListener("click", closeSettingsModal);
    if (settingsCancelButton) settingsCancelButton.addEventListener("click", closeSettingsModal);
    if (settingsSaveButton) settingsSaveButton.addEventListener("click", function () { saveSettings(); });
    if (settingsResetButton) settingsResetButton.addEventListener("click", resetSettings);
    if (settingsClearKeyButton) {
      settingsClearKeyButton.addEventListener("click", function () {
        if (!window.confirm("确认清除已保存的 API Key？")) return;
        if (settingsApiKey) settingsApiKey.value = "";
        saveSettings({ clear_api_key: true });
      });
    }
    settingsModal.addEventListener("click", function (event) {
      if (event.target === settingsModal) closeSettingsModal();
    });
  }

  function openRatingRules() {
    if (!ratingRulesModal) return;
    revealModal(ratingRulesModal);
  }
  function closeRatingRules() {
    hideModal(ratingRulesModal);
  }
  if (ratingChip && ratingRulesModal) {
    ratingChip.addEventListener("click", openRatingRules);
    var ratingClose = $("#rating-rules-close");
    if (ratingClose) ratingClose.addEventListener("click", closeRatingRules);
    ratingRulesModal.addEventListener("click", function (event) {
      if (event.target === ratingRulesModal) closeRatingRules();
    });
  }

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    if (promptModal && !promptModal.hidden) closePromptModal();
    if (settingsModal && !settingsModal.hidden) closeSettingsModal();
    if (ratingRulesModal && !ratingRulesModal.hidden) closeRatingRules();
  });

  function renderDataDegradation(data) {
    var node = $("#data-degradation-notice");
    if (!node) return;
    var errors = data && data.errors ? data.errors : {};
    var degraded = Object.keys(errors).some(function (key) { return scoreErrorKeys.indexOf(key) >= 0; });
    node.hidden = !degraded;
    if (degraded) node.textContent = "部分数据源不可用（资金/技术因子等），缺失维度按中性 50 分计权，仅供参考";
  }

  function formatUsageLine(result) {
    var fallback = Boolean(result && result.is_fallback);
    var fromCache = Boolean(result && result.from_cache);
    var sourceLabel = fallback ? "规则降级" : (fromCache ? "本次为缓存数据" : "实时计算");
    var tokens = result && result.tokens && typeof result.tokens === "object" ? result.tokens : null;
    var total = tokens && Number.isFinite(Number(tokens.total)) ? Number(tokens.total) : null;
    var cost = result && result.cost_cny;
    var parts = [];
    if (fallback && (total == null || total === 0) && (cost == null || Number(cost) === 0)) {
      parts.push("tokens —");
      parts.push("费用 —");
    } else {
      parts.push("tokens " + (total == null ? "—" : String(total)));
      if (fromCache) {
        parts.push("费用 ¥0.0000（缓存免计算）");
      } else if (cost == null || cost === "") {
        parts.push("费用 " + (result && result.price_note ? result.price_note : "价格未配置"));
      } else {
        parts.push("费用 ¥" + Number(cost).toFixed(4));
      }
    }
    parts.push(sourceLabel);
    if (result && result.price_note && !fromCache && !fallback && cost != null && cost !== "") {
      parts.push(result.price_note);
    }
    return parts.join(" · ");
  }

  function conclusionTone(text) {
    var raw = String(text || "").trim();
    if (!raw || raw.indexOf("解读已失效") === 0) return "";
    var head = raw.slice(0, 16);
    if (head.indexOf("中性") === 0 || head.slice(0, 8).indexOf("中性") >= 0) return "中性";
    if (head.indexOf("好") === 0 || /看好|偏多/.test(head)) return "好";
    if (head.indexOf("差") === 0 || /偏差|偏空|看空/.test(head)) return "差";
    return "";
  }

  function ratingTone(rating) {
    if (rating === "优秀" || rating === "良好" || rating === "买入" || rating === "增持") return "好";
    if (rating === "中性") return "中性";
    if (rating === "警惕" || rating === "回避") return "差";
    return "";
  }

  function updateDisagreeBadge(data, interpretation) {
    var result = interpretation || {};
    var rating = data && data.score ? data.score.rating : "";
    var disagree = Boolean(result.view_disagree);
    if (!disagree && rating && result.conclusion && !result.is_fallback && !result.is_stale) {
      var expected = ratingTone(rating);
      var actual = conclusionTone(result.conclusion);
      disagree = Boolean(expected && actual && expected !== actual);
    }
    ["#view-disagree-badge", "#header-view-disagree", "#ai-view-disagree"].forEach(function (selector) {
      var node = $(selector);
      if (node) node.hidden = !disagree;
    });
  }

  function renderInterpret(interpretation, data) {
    var result = interpretation || {};
    var fallback = Boolean(result.is_fallback);
    var fromCache = Boolean(result.from_cache);
    var stale = Boolean(result.is_stale);
    var conclusion = result.conclusion || "数据不足或 AI 服务暂不可用";
    var notice = stale
      ? "解读已失效，点击重新评估"
      : (fallback
        ? (result.message || result.error_detail || result.reason || "AI 服务暂不可用，当前仅显示规则化评分。")
        : (fromCache ? "本次为缓存数据；AI 生成，数字由系统核验。" : "实时计算；AI 生成，数字由系统核验。"));
    renderConclusionText("#ai-header-conclusion", conclusion);
    renderConclusionText("#ai-conclusion", conclusion);
    setText("#ai-source", stale ? "解读已失效" : (fallback ? "规则降级" : (fromCache ? "本次为缓存数据" : "实时计算")));
    setText("#ai-notice", notice);
    setText("#ai-usage", stale ? "tokens — · 费用 —" : formatUsageLine(result));
    setText("#ai-dispute", "分歧点：" + (result.dispute || "暂无数据"));
    ["bull", "bear", "catalysts", "risks"].forEach(function (key) {
      var node = $("#ai-" + key);
      if (!node) return;
      var values = Array.isArray(result[key]) ? result[key] : [];
      node.innerHTML = values.length ? values.map(function (item) { return "<li>" + esc(item) + "</li>"; }).join("") : '<li class="empty-state">暂无数据</li>';
    });
    var section = $("#ai-section");
    if (section) {
      section.classList.toggle("ai-fallback", fallback && !stale);
      section.classList.toggle("ai-stale", stale);
    }
    updateDisagreeBadge(data, result);
    if (data && data.static_snapshot) setText("#footer-mode", data.snapshot_label || "静态快照");
    scheduleParentHeight();
  }

  function renderStaleInterpret(data) {
    renderInterpret({
      conclusion: "解读已失效，点击重新评估",
      bull: [], bear: [], catalysts: [], risks: [],
      dispute: "聚合数据已刷新，旧解读已清除",
      is_fallback: true,
      is_stale: true,
      source: "stale",
      message: "解读已失效，点击重新评估"
    }, data);
  }

  function renderConclusionText(selector, text) {
    var node = $(selector);
    if (!node) return;
    var parts = String(text || "").split(/\n\n+/).map(function (part) { return part.trim(); }).filter(Boolean);
    if (parts.length <= 1) {
      node.textContent = parts[0] || text || "";
      return;
    }
    node.innerHTML = parts.map(function (part) {
      return '<span class="conclusion-split">' + esc(part) + "</span>";
    }).join("");
  }

  function renderProfileTags(data) {
    var profile = data && data.profile;
    var hasProfile = Boolean(profile && (profile.industry_class || profile.style || profile.cycle));
    var cycle = profile && profile.cycle;
    var cycleLabel = !cycle || cycle === "unknown" ? (hasProfile ? "未知" : "") : cycle;
    [
      ["#hero-profile-class", hasProfile ? (profile.industry_class || "") : ""],
      ["#hero-profile-cycle", cycleLabel],
      ["#hero-profile-style", hasProfile ? (profile.style || "") : ""]
    ].forEach(function (pair) {
      var node = $(pair[0]);
      if (!node) return;
      if (pair[1]) {
        node.hidden = false;
        node.textContent = pair[1];
      } else {
        node.hidden = true;
        node.textContent = "";
      }
    });
  }

  function renderProfileCoreMetrics(data) {
    var node = $("#profile-core-metrics");
    if (!node) return;
    var profile = data && data.profile;
    var metrics = profile && profile.core_metrics;
    if (Array.isArray(metrics)) metrics = metrics.filter(Boolean).join("、");
    if (!metrics) {
      node.hidden = true;
      node.textContent = "";
      return;
    }
    node.hidden = false;
    node.textContent = "风格核心指标：" + metrics;
  }

  function ruleFallback(data, reason) {
    var score = data && data.score ? data.score : {};
    var rating = score.rating || "暂无评级";
    var total = score.total == null ? "暂无分数" : number(score.total, 2);
    var message = reason || ("AI 服务暂不可用；当前仅显示规则化评分（" + rating + "，总分 " + total + "）。");
    return {
      conclusion: (data && data.rule_conclusion ? data.rule_conclusion : message),
      bull: [], bear: [], catalysts: [], risks: [], dispute: message,
      is_fallback: true, source: "rule-fallback", message: message, reason: "client_fallback"
    };
  }

  function renderSnapshot(data) {
    var s = data.snapshot || {};
    var industry = data.industry || {};
    var change = Number(s.change_percent);
    setText("#stock-title", (data.name || "个股") + "（" + data.code + "）");
    setText("#stock-subtitle", "数据截至 " + dateText(data.as_of) + (data.score && data.score.recomputed_note ? " · " + data.score.recomputed_note : ""));
    setText("#hero-price", "现价 " + number(s.price, 2));
    setText("#hero-change", Number.isFinite(change) ? ("涨跌幅 " + number(change, 2) + "%") : "涨跌幅 —");
    var changeNode = $("#hero-change");
    if (changeNode) changeNode.className = Number.isFinite(change) ? classify(change) : "muted";
    setText("#hero-industry", "行业 " + (industry.label || "数据缺失"));
    renderProfileTags(data);
    renderProfileCoreMetrics(data);
    setText("#hero-period", data.report_period_note || (data.report_period ? (data.report_period + " 报告期，非 TTM") : "报告期 —"));
    setText("#snapshot-date", dateText(s.trade_date || data.as_of));
    setText("#rating", ((data.score || {}).rating || "—"));
    setText("#score-total", number((data.score || {}).total, 2));
    $("#snapshot-grid").innerHTML = [
      metric("现价", number(s.price, 2)),
      metric("涨跌幅", Number.isFinite(change) ? number(change, 2) + "%" : "暂无数据", Number.isFinite(change) ? classify(change) : ""),
      metric("总市值（万元）", number(s.total_mv, 0)),
      metric("PE(TTM)", number(s.pe_ttm, 2)),
      metric("PB", number(s.pb, 2)),
      metric("换手率", s.turnover_rate == null ? "暂无数据" : number(s.turnover_rate, 2) + "%"),
      metric("股息率", s.dividend_yield == null ? "暂无数据" : number(s.dividend_yield, 2) + "%")
    ].join("");
  }

  function renderCharts(data) {
    var k = data.kline || {};
    var v = data.volume || {};
    var dates = k.dates || [];
    var raw = k.ohlc_qfq || k.ohlc || [];
    var candles = raw.map(function (row) {
      return [Number(row.open), Number(row.close), Number(row.low), Number(row.high)];
    });
    var status = $("#kline-status");
    if (!window.echarts) {
      status.textContent = "ECharts CDN 未加载；请配置本地 ECharts vendor 后重试。";
      return;
    }
    status.textContent = "完整计算样本 " + number(k.full_count, 0) + " 日，展示 " + number(k.display_count, 0) + " 日";
    var maColors = { ma5: "#f8fafc", ma10: "#f59e0b", ma20: "#8b5cf6", ma60: "#16a34a", ma120: "#2563eb", ma250: "#ea580c" };
    var series = [{
      name: "K线", type: "candlestick", data: candles,
      itemStyle: { color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN }
    }];
    Object.keys(maColors).forEach(function (key) {
      series.push({ name: key.toUpperCase(), type: "line", data: (k.ma || {})[key] || [], showSymbol: false, smooth: false, lineStyle: { width: key === "ma250" ? 2 : 1, color: maColors[key] } });
    });
    var highs = candles.map(function (row) { return row[3]; }).filter(Number.isFinite);
    var lows = candles.map(function (row) { return row[2]; }).filter(Number.isFinite);
    var markData = [];
    if (highs.length) markData.push({ name: "52周高", yAxis: Math.max.apply(Math, highs), lineStyle: { color: UP, type: "dashed" } });
    if (lows.length) markData.push({ name: "52周低", yAxis: Math.min.apply(Math, lows), lineStyle: { color: DOWN, type: "dashed" } });
    series[0].markLine = { symbol: "none", label: { formatter: "{b}" }, data: markData };
    var chart = echarts.init($("#kline-chart"));
    chart.setOption({ animation: false, legend: { top: 0, textStyle: { color: "#6b7280" } }, grid: { left: 48, right: 18, top: 34, bottom: 34 }, tooltip: { trigger: "axis" }, xAxis: { type: "category", data: dates, boundaryGap: true }, yAxis: { scale: true, splitLine: { lineStyle: { color: "#eef0f4" } } }, dataZoom: [{ type: "inside" }, { type: "slider", height: 18 }], series: series });
    var volumeChart = echarts.init($("#volume-chart"));
    var closeValues = candles.map(function (row) { return row[1]; });
    var volumeBars = (v.vol || []).map(function (vol, index) { return { value: Number(vol), itemStyle: { color: index === 0 || closeValues[index] >= closeValues[index - 1] ? UP : DOWN } }; });
    volumeChart.setOption({ animation: false, legend: { top: 0, data: ["成交量", "VOL_MA5", "VOL_MA10"] }, grid: { left: 48, right: 18, top: 30, bottom: 26 }, tooltip: { trigger: "axis" }, xAxis: { type: "category", data: v.dates || dates }, yAxis: { splitLine: { lineStyle: { color: "#eef0f4" } } }, series: [{ name: "成交量", type: "bar", data: volumeBars }, { name: "VOL_MA5", type: "line", showSymbol: false, data: v.vol_ma5 || [], lineStyle: { color: "#8b5cf6" } }, { name: "VOL_MA10", type: "line", showSymbol: false, data: v.vol_ma10 || [], lineStyle: { color: "#2563eb" } }] });
    var details = $(".macd-details");
    details.addEventListener("toggle", function () {
      if (details.open && window.echarts) {
        var history = items((data.factors || {}).history).slice(-dates.length);
        var macdChart = echarts.init($("#macd-chart"));
        macdChart.setOption({ animation: false, legend: { top: 0, data: ["DIF", "DEA", "MACD"] }, grid: { left: 48, right: 18, top: 30, bottom: 26 }, xAxis: { type: "category", data: history.map(function (row) { return dateText(value(row, ["trade_date", "date"])); }) }, yAxis: {}, series: [{ name: "DIF", type: "line", showSymbol: false, data: history.map(function (row) { return value(row, ["macd_dif"]); }), lineStyle: { color: "#8b5cf6" } }, { name: "DEA", type: "line", showSymbol: false, data: history.map(function (row) { return value(row, ["macd_dea"]); }), lineStyle: { color: "#2563eb" } }, { name: "MACD", type: "bar", data: history.map(function (row) { var x = Number(value(row, ["macd"])); return { value: x, itemStyle: { color: x >= 0 ? UP : DOWN } }; }) }] });
      }
      scheduleParentHeight();
    });
    scheduleParentHeight();
  }

  function renderMA(data) {
    var k = data.kline || {}, ma = k.ma || {}, last = function (key) { var arr = ma[key] || []; return arr.length ? Number(arr[arr.length - 1]) : NaN; };
    var vals = { ma5: last("ma5"), ma10: last("ma10"), ma20: last("ma20"), ma60: last("ma60"), ma120: last("ma120"), ma250: last("ma250") };
    var close = Number(value((k.ohlc_qfq || [])[((k.ohlc_qfq || []).length || 1) - 1], ["close"]));
    var valid = Object.keys(vals).every(function (key) { return Number.isFinite(vals[key]); });
    var bullish = valid && vals.ma5 >= vals.ma10 && vals.ma10 >= vals.ma20 && vals.ma20 >= vals.ma60 && vals.ma60 >= vals.ma120 && vals.ma120 >= vals.ma250;
    var prev5 = (ma.ma5 || []).slice(-2), prev20 = (ma.ma20 || []).slice(-2);
    var cross = "暂无交叉数据";
    if (prev5.length === 2 && prev20.length === 2) {
      if (prev5[0] < prev20[0] && prev5[1] >= prev20[1]) cross = "MA5 上穿 MA20（金叉）";
      else if (prev5[0] > prev20[0] && prev5[1] <= prev20[1]) cross = "MA5 下穿 MA20（死叉）";
      else cross = "MA5×MA20 最近一期无新交叉";
    }
    setText("#ma-window", "全量 " + number(k.full_count, 0) + " 日计算");
    $("#ma-status-grid").innerHTML = [
      '<div class="status-item"><span class="status-label">排列</span><strong class="' + (bullish ? "up" : "") + '">' + (valid ? (bullish ? "多头排列" : "非多头排列") : "数据不足") + '</strong></div>',
      '<div class="status-item"><span class="status-label">最近交叉</span><strong>' + esc(cross) + '</strong></div>',
      '<div class="status-item"><span class="status-label">现价 / MA20</span><strong>' + (Number.isFinite(close) && Number.isFinite(vals.ma20) ? number((close / vals.ma20 - 1) * 100, 2) + "%" : "暂无数据") + '</strong></div>',
      '<div class="status-item"><span class="status-label">MA250 有效率</span><strong>' + ((ma.ma250 || []).filter(function (x) { return x !== null && x !== undefined; }).length) + "/" + ((ma.ma250 || []).length || 0) + '</strong></div>'
    ].join("");
  }

  function renderFundamental(data) {
    var f = data.fundamental || {}, latest = f.latest || {};
    $("#fundamental-grid").innerHTML = [metric("ROE", latest.roe == null ? "暂无数据" : number(latest.roe, 2) + "%"), metric("毛利率", latest.grossprofit_margin == null ? "暂无数据" : number(latest.grossprofit_margin, 2) + "%"), metric("营收增速", latest.tr_yoy == null ? "暂无数据" : number(latest.tr_yoy, 2) + "%", classify(latest.tr_yoy)), metric("净利增速", latest.netprofit_yoy == null ? "暂无数据" : number(latest.netprofit_yoy, 2) + "%", classify(latest.netprofit_yoy)), metric("资产负债率", latest.debt_to_assets == null ? "暂无数据" : number(latest.debt_to_assets, 2) + "%")].join("");
    var history = f.history || [];
    $("#fundamental-history").innerHTML = history.length ? "<table><thead><tr><th>报告期</th><th>ROE</th><th>营收增速</th><th>净利增速</th></tr></thead><tbody>" + history.slice(-8).reverse().map(function (row) { return "<tr><td>" + esc(dateText(row.end_date || row.ann_date)) + "</td><td>" + esc(number(row.roe, 2)) + "</td><td>" + esc(number(row.tr_yoy, 2)) + "</td><td>" + esc(number(row.netprofit_yoy, 2)) + "</td></tr>"; }).join("") + "</tbody></table>" : '<div class="empty-state">暂无财务历史数据</div>';
  }

  function forwardPeAppendixMetrics(data) {
    var cards = data.cards || {};
    var price = cards.price || {};
    var metrics = Array.isArray(price.metrics) ? price.metrics : [];
    return metrics.filter(function (item) {
      return item && (
        item.key === "forward_pe"
        || item.key === "forward_pe_y1"
        || item.key === "forward_pe_y2"
        || item.key === "forward_pe_next"
      );
    }).map(function (item) {
      var year = item.year;
      var label = year != null && year !== "" ? (year + " 前瞻 PE") : (item.label || "前瞻 PE");
      return metric(label, item.display || (item.value == null ? "暂无数据" : number(item.value, 2) + "倍"));
    });
  }

  function renderValuation(data) {
    var v = data.valuation || {}, status = v.percentile_status || {};
    $("#valuation-grid").innerHTML = [
      metric("PE(TTM)", number(v.pe_ttm, 2)),
      metric("PE历史分位", status.pe && status.pe.available ? number(v.pe_percentile, 1) + "%" : "暂无数据"),
      metric("PB", number(v.pb, 2)),
      metric("PB历史分位", status.pb && status.pb.available ? number(v.pb_percentile, 1) + "%" : "暂无数据")
    ].concat(forwardPeAppendixMetrics(data)).join("");
    var pe = status.pe || {}, pb = status.pb || {};
    setText("#valuation-status", "估值历史样本：PE " + number(pe.sample_count, 0) + " 条，PB " + number(pb.sample_count, 0) + " 条；缺失维度会在评分中降权。");
  }

  function renderFlow(data) {
    var flow = data.flow || {}, rows = items(flow), last20 = rows.slice(-20), sum = last20.reduce(function (acc, row) { return acc + (Number(row.main_net) || 0); }, 0);
    var north = items(data.northbound || {});
    $("#flow-grid").innerHTML = [metric("主力净流（20日）", rows.length ? number(sum / 10000, 1) + " 万元" : "暂无数据", classify(sum)), metric("主力记录数", number(rows.length, 0)), metric("北向记录数", number(north.length, 0)), metric("北向最新持股比例", north.length ? number(north[0].ratio, 2) + "%" : "暂无数据")].join("");
    $("#flow-history").innerHTML = last20.length ? "<table><thead><tr><th>日期</th><th>主力净流（元）</th><th>超大单（元）</th></tr></thead><tbody>" + last20.slice().reverse().map(function (row) { return "<tr><td>" + esc(dateText(row.time || row.trade_date)) + "</td><td>" + esc(number(row.main_net, 0)) + "</td><td>" + esc(number(row.super_net, 0)) + "</td></tr>"; }).join("") + "</tbody></table>" : '<div class="empty-state">暂无资金流数据（上游不可用时保留此提示）</div>';
  }

  function renderTechnical(data) {
    var f = (data.factors || {}).latest || {}, macd = Number(f.macd), rsi = Number(f.rsi_6), kdj = Number(f.kdj_k);
    $("#technical-grid").innerHTML = [
      '<div class="factor-item"><h3>MACD</h3><p>DIF：' + esc(number(f.macd_dif, 3)) + '</p><p>DEA：' + esc(number(f.macd_dea, 3)) + '</p><p>柱：<span class="' + (macd >= 0 ? "up" : "down") + '">' + esc(number(f.macd, 3)) + '</span></p></div>',
      '<div class="factor-item"><h3>KDJ</h3><p>K：' + esc(number(f.kdj_k, 2)) + '</p><p>D：' + esc(number(f.kdj_d, 2)) + '</p><p>J：' + esc(number(f.kdj_j, 2)) + '</p></div>',
      '<div class="factor-item"><h3>RSI</h3><p>RSI6：<span class="' + (rsi >= 70 ? "down" : rsi <= 30 ? "up" : "") + '">' + esc(number(f.rsi_6, 2)) + '</span></p><p>RSI12：' + esc(number(f.rsi_12, 2)) + '</p><p>RSI24：' + esc(number(f.rsi_24, 2)) + '</p></div>',
      '<div class="factor-item"><h3>BOLL</h3><p>上轨：' + esc(number(f.boll_upper, 2)) + '</p><p>中轨：' + esc(number(f.boll_mid, 2)) + '</p><p>下轨：' + esc(number(f.boll_lower, 2)) + '</p></div>'
    ].join("");
  }

  function renderEvents(data) {
    var events = data.events || {}, rows = [];
    [["分红", events.dividend], ["解禁", events.share_float], ["回购", events.repurchase]].forEach(function (pair) {
      items(pair[1]).slice(0, 8).forEach(function (row) {
        rows.push('<div class="event-row"><span><strong>' + esc(pair[0]) + '</strong> · ' + esc(row.proc || row.div_proc || row.share_type || "事件") + '</span><span>' + esc(dateText(row.float_date || row.ex_date || row.ann_date || row.end_date)) + '</span></div>');
      });
    });
    $("#events-content").innerHTML = rows.length ? rows.join("") : '<div class="empty-state">暂无事件数据</div>';
  }

  function renderRadar(data) {
    var node = $("#radar-chart");
    if (!node || !window.echarts) return;
    var cards = data.cards || {};
    var values = CARD_KEYS.map(function (key) {
      var score = cards[key] && cards[key].score;
      return Number.isFinite(Number(score)) ? Number(score) : 50;
    });
    var chart = echarts.init(node);
    chart.setOption({
      animation: false,
      radar: {
        indicator: CARD_KEYS.map(function (key) { return { name: CARD_LABELS[key], max: 100 }; }),
        splitArea: { areaStyle: { color: ["#fff", "#f7f8fc"] } }
      },
      series: [{
        type: "radar",
        data: [{ value: values, name: "五维得分", areaStyle: { color: "rgba(56,87,214,.18)" }, lineStyle: { color: "#3857d6" } }]
      }]
    });
  }

  function renderDimensionCards(data) {
    var cards = data.cards || {};
    CARD_KEYS.forEach(function (key) {
      var node = $("#card-" + key);
      if (!node) return;
      var card = cards[key] || {};
      var metrics = Array.isArray(card.metrics) ? card.metrics : [];
      var risks = Array.isArray(card.risks) ? card.risks : [];
      var metricHtml = metrics.map(function (item) {
        var tip = item.tooltip || item.period_note || "";
        var pendingReasons = { peers_unavailable: 1, peers_not_loaded: 1, sample_empty: 1 };
        var cls = item.missing ? "missing" : ((item.undisclosed || item.not_applicable) ? "undisclosed" : (item.reason && pendingReasons[item.reason] ? "pending" : ""));
        if (item.in_score) cls += (cls ? " " : "") + "in-score";
        return '<div class="metric' + (item.in_score ? " metric-in-score" : "") + '" title="' + esc(tip) + '">' +
          '<span class="metric-label">' + esc(item.label || item.key) +
          (item.in_score ? '<small class="metric-inscore">进分</small>' : "") +
          (item.period_note ? '<small class="metric-hint"> ' + esc(item.period_note) + "</small>" : "") +
          "</span>" +
          '<span class="metric-value ' + cls + '">' + esc(item.display || "数据缺失") + "</span>" +
          "</div>";
      }).join("");
      node.innerHTML =
        '<div class="section-heading"><h2>' + esc(card.name || CARD_LABELS[key]) +
        '</h2><span class="data-tag">得分 ' + esc(number(card.score, 1)) + "</span></div>" +
        '<p class="card-conclusion">' + esc(card.conclusion || "数据缺失") + "</p>" +
        (risks.length ? '<p class="card-risk">风险：' + esc(risks.join("；")) + "</p>" : "") +
        '<details class="card-details"><summary>展开指标与口径</summary>' +
        '<div class="metric-grid">' + (metricHtml || '<div class="empty-state">数据缺失</div>') + "</div></details>";
    });
  }

  function renderComparable(data) {
    var comparable = data.comparable || {};
    var rows = items(comparable.items);
    var content = $("#comparable-content");
    if (!content) return;
    setText("#comparable-status", comparable.available ? "已加载 " + rows.length + " 家" : "行业估值");
    if (!comparable.available || !rows.length) {
      content.innerHTML = '<div class="empty-state">暂无可比数据</div>';
      return;
    }
    content.innerHTML = "<table><thead><tr><th>公司</th><th>PE(TTM)</th><th>PB</th><th>ROE</th></tr></thead><tbody>" + rows.slice(0, 5).map(function (row) {
      var name = row.name || row.ts_code || "—";
      var pe = value(row, ["pe_ttm", "pe"]);
      var pb = value(row, ["pb"]);
      var roe = value(row, ["roe"]);
      return "<tr><td>" + esc(name) + "<small class=\"muted\"> " + esc(row.ts_code || "") + "</small></td><td>" + esc(number(pe, 2)) + "</td><td>" + esc(number(pb, 2)) + "</td><td>" + esc(roe == null ? "暂无数据" : number(roe, 2) + "%") + "</td></tr>";
    }).join("") + "</tbody></table>";
  }

  function render(data) {
    latestData = data;
    renderSnapshot(data); renderRadar(data); renderDimensionCards(data); renderDataDegradation(data); renderCharts(data); renderMA(data); renderFundamental(data); renderValuation(data); renderFlow(data); renderTechnical(data); renderComparable(data); renderEvents(data);
    var errors = data.errors || {}, errorCount = Object.keys(errors).length;
    var cache = data.cache || {};
    setText("#footer-as-of", "数据截至 " + dateText(data.as_of) + (cache.stale ? " · 缓存已过期" : (cache.hit ? " · 缓存" : " · 实时")));
    setText("#footer-errors", errorCount ? (Object.keys(errors).some(function (key) { return contains503(errors[key]); }) ? "数据源暂不可用；部分数据源降级：" + errorCount + " 项" : "部分数据源降级：" + errorCount + " 项") : "数据源状态：正常");
    if (data.static_snapshot) setText("#footer-mode", data.snapshot_label || "静态快照");
    if (data.interpret) renderInterpret(data.interpret, data);
    else if (data.interpret_stale) renderStaleInterpret(data);
    try { document.dispatchEvent(new CustomEvent("onepage:rendered", { detail: data })); } catch (error) { /* ignore */ }
    scheduleParentHeight();
  }

  function requestInterpret(data, refresh) {
    var seq = loadSeq;
    setText("#ai-notice", refresh ? "正在重新评估 AI 解读…" : "正在生成 AI 解读…");
    return fetch(PREFIX + "/api/v1/composite/onepage/interpret", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: code, refresh: Boolean(refresh) })
    })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (interpretation) {
        if (seq !== loadSeq) return interpretation;
        renderInterpret(interpretation, data);
        if (latestData) latestData.interpret = interpretation;
        return interpretation;
      })
      .catch(function (error) {
        if (seq !== loadSeq) return;
        var fallback = ruleFallback(data, "AI 解读请求失败：" + error.message);
        renderInterpret(fallback, data);
        return fallback;
      });
  }

  function historyDate(value) {
    return dateText(value);
  }

  function renderQueryHistory(items, status) {
    var section = $("#query-history");
    var list = $("#query-history-list");
    if (!section || !list) return;
    if (document.documentElement.classList.contains("onepage-embedded")) {
      section.hidden = true;
      return;
    }
    var rows = Array.isArray(items) ? items : [];
    if (!rows.length) {
      list.innerHTML = '<span class="query-history-empty">' +
        esc(status === "error" ? "查询历史加载失败" : "暂无查询历史") +
        "</span>";
      section.hidden = false;
      scheduleParentHeight();
      return;
    }
    list.innerHTML = rows.map(function (item) {
      var itemCode = String(item && item.code || "");
      var name = String(item && item.name || "").trim();
      var label = name ? (name + " " + itemCode) : itemCode;
      var current = itemCode === code ? " is-current" : "";
      return '<button type="button" class="query-history-item' + current + '" data-code="' + esc(itemCode) + '">' +
        '<span>' + esc(label) + '</span>' +
        '<span class="query-history-date">' + esc(historyDate(item && item.last_query_at)) + '</span>' +
        "</button>";
    }).join("");
    section.hidden = false;
    scheduleParentHeight();
  }

  function loadQueryHistory() {
    if (document.documentElement.classList.contains("onepage-embedded")) return Promise.resolve([]);
    return promptRequest("/api/v1/composite/onepage/history")
      .then(function (payload) {
        var items = payload && Array.isArray(payload.items) ? payload.items : [];
        renderQueryHistory(items);
        return items;
      })
      .catch(function () {
        renderQueryHistory([], "error");
        return [];
      });
  }

  function applyHistoryCode(nextCode) {
    if (!/^[0-9]{6}$/.test(nextCode)) return;
    if (nextCode === code) {
      loadPage(false).then(function () { loadQueryHistory(); });
      return;
    }
    code = nextCode;
    document.body.dataset.code = nextCode;
    try {
      var url = new URL(window.location.href);
      url.searchParams.set("code", nextCode);
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    } catch (error) { /* ignore */ }
    loadPage(false).then(function () { loadQueryHistory(); });
  }

  function loadPage(refresh) {
    var seq = (loadSeq += 1);
    var query = PREFIX + "/api/v1/composite/onepage?code=" + encodeURIComponent(code);
    if (refresh) query += "&refresh=true";
    if (reassessButton) reassessButton.disabled = true;
    hideErrorPage();
    setText("#stock-subtitle", refresh ? "正在重新评估…" : "加载中 · 代码 " + code);
    return fetch(query)
      .then(function (response) {
        return response.text().then(function (text) {
          var payload = {};
          try { payload = text ? JSON.parse(text) : {}; } catch (error) { payload = {}; }
          if (!response.ok) {
            var error = new Error(payload.detail || payload.error || ("HTTP " + response.status));
            error.status = response.status;
            error.payload = payload;
            throw error;
          }
          return payload;
        });
      })
      .then(function (data) {
        if (seq !== loadSeq) return data;
        hideErrorPage();
        render(data);
        notifyParentQueried();
        if (data.interpret && !refresh) return data.interpret;
        if (refresh || data.interpret_stale) renderStaleInterpret(data);
        return requestInterpret(data, refresh);
      })
      .catch(function (error) {
        if (seq !== loadSeq) return;
        if (error && error.status >= 400 && error.status < 500) {
          showErrorPage(error.status, error.payload || {}, error.message);
          return;
        }
        setText("#stock-subtitle", "聚合数据加载失败：" + error.message);
        setText("#kline-status", "暂无数据");
        setText("#footer-errors", "请检查 fin-data 服务状态");
        renderInterpret(ruleFallback({ score: {} }, "聚合数据加载失败：" + error.message), {});
      })
      .finally(function () {
        if (seq !== loadSeq) return;
        if (reassessButton) reassessButton.disabled = false;
        loadingReassess = false;
        scheduleParentHeight();
      });
  }

  if (reassessButton) {
    reassessButton.addEventListener("click", function () {
      if (loadingReassess) return;
      loadingReassess = true;
      loadPage(true).then(function () { loadQueryHistory(); });
    });
  }

  var historyList = $("#query-history-list");
  if (historyList) {
    historyList.addEventListener("click", function (event) {
      var button = event.target.closest ? event.target.closest("[data-code]") : null;
      if (!button) return;
      applyHistoryCode(button.getAttribute("data-code") || "");
    });
  }

  var embeddedNode = document.getElementById("onepage-data");
  if (embeddedNode) {
    try {
      var embeddedData = JSON.parse(embeddedNode.textContent || "{}");
      render(embeddedData);
    } catch (error) {
      setText("#stock-subtitle", "静态快照解析失败");
      setText("#kline-status", "暂无数据");
      setText("#footer-errors", "下载文件数据损坏");
    }
  } else {
    loadPage(false).then(function () { loadQueryHistory(); });
  }

  if (window.parent !== window) {
    if (window.ResizeObserver) {
      var heightObserver = new ResizeObserver(function () { scheduleParentHeight(); });
      var shell = document.querySelector(".page-shell");
      if (shell) heightObserver.observe(shell);
      else if (document.body) heightObserver.observe(document.body);
    }
    window.addEventListener("load", scheduleParentHeight);
    window.addEventListener("resize", scheduleParentHeight);
    scheduleParentHeight();
  }
}());
