/* Local report renderer. Only contract fields enter ECharts options. */
(() => {
  "use strict";
  if (!window.echarts) return;
  const charts = [];
  const finite = (n) => typeof n === "number" && Number.isFinite(n);

  function readChart(element) {
    const raw = element.getAttribute("data-chart") || "";
    if (raw.length > 65536) throw new Error("chart too large");
    const data = JSON.parse(raw);
    if (!data || !["line", "bar", "pie", "candlestick"].includes(data.type)) {
      throw new Error("invalid chart type");
    }
    if (!Array.isArray(data.series) || !data.series.length || data.series.length > 6) {
      throw new Error("invalid series");
    }
    const categories = data.categories === undefined && data.type === "pie"
      ? data.series[0].data.map((_, i) => String(i + 1)) : data.categories;
    if (!Array.isArray(categories) || !categories.length || categories.length > 120
        || !categories.every((name) => typeof name === "string")) {
      throw new Error("invalid categories");
    }
    data.series.forEach((series, i) => {
      if (typeof series.name !== "string" || Array.from(series.name).length > 30
          || !Array.isArray(series.data) || series.data.length !== categories.length) {
        throw new Error("invalid series length");
      }
      const candle = data.type === "candlestick" && i === 0;
      if (!series.data.every((point) => candle
        ? Array.isArray(point) && point.length === 4 && point.every(finite)
          && point[2] <= Math.min(point[0], point[1])
          && Math.max(point[0], point[1]) <= point[3]
        : finite(point) && (data.type !== "pie" || point >= 0))) {
        throw new Error("invalid numbers");
      }
      if (data.type === "pie" && !series.data.some((n) => n > 0)) {
        throw new Error("empty pie");
      }
    });
    for (const [key, limit] of [["title", 60], ["unit", 65536], ["source", 65536], ["note", 200]]) {
      if (data[key] === undefined) data[key] = "";
      if (typeof data[key] !== "string" || Array.from(data[key]).length > limit) {
        throw new Error("invalid label");
      }
    }
    return { ...data, categories };
  }

  function options(data, element) {
    const style = getComputedStyle(element);
    const ink = style.color;
    const line = style.getPropertyValue("--mf-line").trim() || "#a8a29e";
    const result = {
      animation: false,
      backgroundColor: "transparent",
      textStyle: { color: ink },
      title: { text: data.title, subtext: data.unit, textStyle: { color: ink, fontSize: 15 },
        subtextStyle: { color: ink } },
      legend: { type: "scroll", top: 48, textStyle: { color: ink } },
      // Rich-text tooltips render on canvas, never interpolate labels as HTML.
      tooltip: { trigger: data.type === "pie" ? "item" : "axis", renderMode: "richText" },
    };
    if (data.type === "pie") {
      result.series = [{ name: data.series[0].name, type: "pie", radius: "60%",
        center: ["50%", "60%"], label: { color: ink },
        data: data.series[0].data.map((value, i) => ({ name: data.categories[i], value })) }];
    } else {
      result.grid = { left: 14, right: 18, top: 96, bottom: 20, containLabel: true };
      result.xAxis = { type: "category", data: data.categories,
        axisLabel: { color: ink, hideOverlap: true }, axisLine: { lineStyle: { color: line } } };
      result.yAxis = { type: "value", scale: data.type === "candlestick",
        axisLabel: { color: ink }, splitLine: { lineStyle: { color: line } } };
      result.series = data.series.map((series, i) => ({
        name: series.name,
        type: data.type === "candlestick" && i > 0 ? "line" : data.type,
        data: series.data,
      }));
    }
    return result;
  }

  document.querySelectorAll(".mf-chart").forEach((element) => {
    let instance;
    let canvas;
    try {
      if (element.querySelector(".mf-chart-canvas")) return;
      const data = readChart(element);
      canvas = document.createElement("div");
      canvas.className = "mf-chart-canvas";
      canvas.setAttribute("role", "img");
      canvas.setAttribute("aria-label", data.title || "数据图表");
      element.prepend(canvas);
      instance = window.echarts.init(canvas, null, { renderer: "canvas" });
      instance.setOption(options(data, element));
      const fallback = element.querySelector(".mf-chart-fallback");
      if (fallback) fallback.hidden = true;
      charts.push({ instance, element, data });
      if (window.ResizeObserver) {
        const observer = new ResizeObserver(() => instance.resize());
        observer.observe(element);
      }
    } catch (_) {
      if (instance) instance.dispose();
      if (canvas) canvas.remove();
      // A malformed chart never prevents subsequent charts or prose from rendering.
    }
  });

  const refresh = () => charts.forEach(({ instance, element, data }) => {
    try { instance.setOption(options(data, element)); instance.resize(); } catch (_) { /* keep prose */ }
  });
  window.addEventListener("resize", refresh);
  if (window.matchMedia) {
    const theme = window.matchMedia("(prefers-color-scheme: dark)");
    if (theme.addEventListener) theme.addEventListener("change", refresh);
  }
  if (window.MutationObserver) {
    const observer = new MutationObserver(refresh);
    for (const element of [document.documentElement, document.body]) {
      observer.observe(element, { attributes: true, attributeFilter: ["class", "style", "data-theme"] });
    }
  }
})();
