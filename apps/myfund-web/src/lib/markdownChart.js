export const CHART_TYPES = Object.freeze(['line', 'bar', 'pie', 'candlestick']);
export const CHART_TITLE_MAX = 60;
export const CHART_NAME_MAX = 30;
export const CHART_NOTE_MAX = 200;

export const TABLE_CHART_THRESHOLDS = Object.freeze({
  minRows: 3,
  minNumericColumns: 1,
  maxCategories: 120,
  maxSeries: 6,
  timeMatchRatio: 0.6,
  labelMatchRatio: 0.5,
  yearMin: 1900,
  yearMax: 2100,
});

const OHLC_HEADER = new Map([
  ['open', 'open'],
  ['high', 'high'],
  ['low', 'low'],
  ['close', 'close'],
  ['开', 'open'],
  ['开盘', 'open'],
  ['开盘价', 'open'],
  ['高', 'high'],
  ['最高', 'high'],
  ['最高价', 'high'],
  ['低', 'low'],
  ['最低', 'low'],
  ['最低价', 'low'],
  ['收', 'close'],
  ['收盘', 'close'],
  ['收盘价', 'close'],
]);

const CHART_TOKEN_NAMES = {
  textMain: '--text-main',
  textSub: '--text-sub',
  textMuted: '--text-muted',
  border: '--border',
  cardBg: '--card-bg',
  contentBg: '--content-bg',
  up: '--up',
  down: '--down',
  gold: '--gold',
  success: '--success',
  primary: '--primary',
  primaryLighter: '--primary-lighter',
};

function fail(reason) {
  return { ok: false, reason };
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function asFiniteNumber(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string') {
    const parsed = parseNumericCell(value);
    return parsed;
  }
  return null;
}

function clipString(value, max) {
  const text = String(value ?? '');
  return text.length <= max ? text : null;
}

function tokenValue(style, name) {
  return String(style?.getPropertyValue?.(name) || '').trim();
}

export function chartLanguageOf(className) {
  const match = /language-([^\s]+)/.exec(String(className || ''));
  return match ? match[1].toLowerCase() : '';
}

export function parseNumericCell(value) {
  if (value == null) return null;
  let text = String(value).trim();
  if (!text) return null;
  text = text.replace(/[,，\s]/g, '');
  text = text.replace(/^[¥￥$€£]/, '');
  text = text.replace(/%$/, '');
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(text)) return null;
  const number = Number(text);
  return Number.isFinite(number) ? number : null;
}

export function looksLikeTimeLabel(value) {
  const text = String(value ?? '').trim();
  if (!text) return false;
  if (/^\d{4}$/.test(text)) {
    const year = Number(text);
    return year >= TABLE_CHART_THRESHOLDS.yearMin && year <= TABLE_CHART_THRESHOLDS.yearMax;
  }
  return /^(?:\d{4}[-/.年]\d{1,2}(?:月(?:\d{1,2}日?)?|[-/.]\d{1,2}日?)?|\d{4}[-/]?[qQ][1-4]|\d{1,2}[-/]\d{1,2}(?:[-/]\d{2,4})?)$/.test(text);
}

export function isCategoryLikeColumn(cells) {
  const filled = (Array.isArray(cells) ? cells : []).map((cell) => String(cell ?? '').trim()).filter(Boolean);
  if (filled.length < TABLE_CHART_THRESHOLDS.minRows) return false;
  const timeHits = filled.filter(looksLikeTimeLabel).length;
  if (timeHits / filled.length >= TABLE_CHART_THRESHOLDS.timeMatchRatio) return true;
  const numericHits = filled.filter((cell) => parseNumericCell(cell) != null).length;
  return ((filled.length - numericHits) / filled.length) >= TABLE_CHART_THRESHOLDS.labelMatchRatio;
}

export function normalizeOhlcHeader(header) {
  const compact = String(header || '')
    .trim()
    .toLowerCase()
    .replace(/\s+/g, '')
    .replace(/[（(][^）)]*[）)]/g, '');
  return OHLC_HEADER.get(compact) || '';
}

export function extractTextFromNode(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractTextFromNode).join('');
  if (typeof node === 'object' && node.props) return extractTextFromNode(node.props.children);
  return '';
}

export function extractTableMatrix(children) {
  const rows = [];
  const walk = (node) => {
    if (node == null || typeof node === 'boolean') return;
    if (Array.isArray(node)) {
      node.forEach(walk);
      return;
    }
    if (typeof node !== 'object') return;
    const type = node.type;
    if (type === 'tr') {
      const cells = [];
      const collect = (child) => {
        if (child == null || typeof child === 'boolean') return;
        if (Array.isArray(child)) {
          child.forEach(collect);
          return;
        }
        if (typeof child !== 'object') return;
        if (child.type === 'th' || child.type === 'td') {
          cells.push(extractTextFromNode(child));
          return;
        }
        if (child.props) collect(child.props.children);
      };
      collect(node.props?.children);
      if (cells.length) rows.push(cells);
      return;
    }
    if (node.props) walk(node.props.children);
  };
  walk(children);
  return rows;
}

function normalizeSeriesItem(item, index) {
  if (!isPlainObject(item)) return null;
  const nameRaw = item.name == null ? String(index + 1) : item.name;
  const name = clipString(nameRaw, CHART_NAME_MAX);
  if (name == null) return null;
  if (!Array.isArray(item.data)) return null;
  return { name, data: item.data };
}

function normalizeCandlestickPoints(data, length) {
  if (!Array.isArray(data) || data.length !== length) return null;
  const points = [];
  for (const item of data) {
    if (!Array.isArray(item) || item.length < 4) return null;
    const open = asFiniteNumber(item[0]);
    const close = asFiniteNumber(item[1]);
    const low = asFiniteNumber(item[2]);
    const high = asFiniteNumber(item[3]);
    if (open == null || close == null || low == null || high == null) return null;
    points.push([open, close, low, high]);
  }
  return points;
}

function normalizeNumericSeries(data, length) {
  if (!Array.isArray(data) || data.length !== length) return null;
  const values = [];
  for (const item of data) {
    const number = asFiniteNumber(item);
    if (number == null) return null;
    values.push(number);
  }
  return values;
}

export function validateChartSpec(input) {
  try {
    if (!isPlainObject(input)) return fail('not_object');
    const type = String(input.type || '').trim().toLowerCase();
    if (!CHART_TYPES.includes(type)) return fail('invalid_type');

    const title = input.title == null || input.title === ''
      ? ''
      : clipString(input.title, CHART_TITLE_MAX);
    if (title == null) return fail('title_too_long');

    const unit = input.unit == null ? '' : String(input.unit);
    const source = input.source == null ? '' : String(input.source);
    const note = input.note == null || input.note === ''
      ? ''
      : clipString(input.note, CHART_NOTE_MAX);
    if (note == null) return fail('note_too_long');

    if (!Array.isArray(input.series) || input.series.length < 1 || input.series.length > TABLE_CHART_THRESHOLDS.maxSeries) {
      return fail('invalid_series');
    }
    const rawSeries = [];
    for (let i = 0; i < input.series.length; i += 1) {
      const item = normalizeSeriesItem(input.series[i], i);
      if (!item) return fail('invalid_series_item');
      rawSeries.push(item);
    }

    if (type === 'pie') {
      const first = rawSeries[0];
      const values = [];
      for (const item of first.data) {
        const number = asFiniteNumber(item);
        if (number == null) return fail('invalid_pie_data');
        values.push(number);
      }
      if (values.length < 1 || values.length > TABLE_CHART_THRESHOLDS.maxCategories) {
        return fail('invalid_pie_length');
      }
      let categories;
      if (input.categories == null) {
        categories = values.map((_, index) => String(index + 1));
      } else if (!Array.isArray(input.categories) || input.categories.length !== values.length) {
        return fail('category_mismatch');
      } else {
        categories = input.categories.map((item) => String(item));
      }
      return {
        ok: true,
        spec: {
          type,
          title,
          unit,
          source,
          note,
          categories,
          series: [{ name: first.name, data: values }],
        },
      };
    }

    if (!Array.isArray(input.categories)) return fail('missing_categories');
    if (input.categories.length < 1 || input.categories.length > TABLE_CHART_THRESHOLDS.maxCategories) {
      return fail('invalid_categories');
    }
    const categories = input.categories.map((item) => String(item));

    if (type === 'candlestick') {
      const points = normalizeCandlestickPoints(rawSeries[0].data, categories.length);
      if (!points) return fail('candlestick_mismatch');
      return {
        ok: true,
        spec: {
          type,
          title,
          unit,
          source,
          note,
          categories,
          series: [{ name: rawSeries[0].name, data: points }],
        },
      };
    }

    const series = [];
    for (const item of rawSeries) {
      const values = normalizeNumericSeries(item.data, categories.length);
      if (!values) return fail('series_length_mismatch');
      series.push({ name: item.name, data: values });
    }
    return {
      ok: true,
      spec: {
        type,
        title,
        unit,
        source,
        note,
        categories,
        series,
      },
    };
  } catch {
    return fail('invalid');
  }
}

export function parseChartSpec(raw) {
  try {
    const text = typeof raw === 'string' ? raw.trim() : '';
    if (!text) return fail('empty');
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch {
      return fail('invalid_json');
    }
    return validateChartSpec(parsed);
  } catch {
    return fail('invalid');
  }
}

function columnValues(rows, index) {
  return rows.map((row) => (Array.isArray(row) ? row[index] : ''));
}

function isPureNumericColumn(cells) {
  if (!cells.length) return false;
  return cells.every((cell) => parseNumericCell(cell) != null);
}

function findOhlcColumns(headers) {
  const found = { open: -1, high: -1, low: -1, close: -1 };
  headers.forEach((header, index) => {
    if (index === 0) return;
    const key = normalizeOhlcHeader(header);
    if (key && found[key] < 0) found[key] = index;
  });
  if (found.open < 0 || found.high < 0 || found.low < 0 || found.close < 0) return null;
  return found;
}

export function inferTableChart(input) {
  try {
    let headers;
    let rows;
    if (Array.isArray(input) && input.length && !input.headers) {
      headers = (input[0] || []).map((cell) => String(cell ?? '').trim());
      rows = input.slice(1);
    } else {
      headers = (input?.headers || []).map((cell) => String(cell ?? '').trim());
      rows = Array.isArray(input?.rows) ? input.rows : [];
    }
    if (headers.length < 2) return fail('no_value_column');

    const usable = rows
      .map((row) => (Array.isArray(row) ? row.map((cell) => (cell == null ? '' : String(cell).trim())) : []))
      .filter((row) => String(row[0] || '').trim());
    if (usable.length < TABLE_CHART_THRESHOLDS.minRows) return fail('too_few_rows');

    const categoriesAll = usable.map((row) => row[0]);
    if (!isCategoryLikeColumn(categoriesAll)) return fail('first_column_not_category');

    const limited = usable.slice(0, TABLE_CHART_THRESHOLDS.maxCategories);
    const categories = limited.map((row) => row[0]);
    const ohlc = findOhlcColumns(headers);
    if (ohlc) {
      const openCol = columnValues(limited, ohlc.open);
      const highCol = columnValues(limited, ohlc.high);
      const lowCol = columnValues(limited, ohlc.low);
      const closeCol = columnValues(limited, ohlc.close);
      if (
        isPureNumericColumn(openCol)
        && isPureNumericColumn(highCol)
        && isPureNumericColumn(lowCol)
        && isPureNumericColumn(closeCol)
      ) {
        return {
          ok: true,
          spec: {
            type: 'candlestick',
            title: '',
            unit: '',
            source: '',
            note: '',
            categories,
            series: [{
              name: headers[ohlc.close] || 'OHLC',
              data: limited.map((row) => [
                parseNumericCell(row[ohlc.open]),
                parseNumericCell(row[ohlc.close]),
                parseNumericCell(row[ohlc.low]),
                parseNumericCell(row[ohlc.high]),
              ]),
            }],
          },
        };
      }
    }

    const numericIndexes = [];
    for (let index = 1; index < headers.length; index += 1) {
      if (isPureNumericColumn(columnValues(limited, index))) numericIndexes.push(index);
    }
    if (numericIndexes.length < TABLE_CHART_THRESHOLDS.minNumericColumns) {
      return fail('no_numeric_column');
    }

    const seriesIndexes = numericIndexes.slice(0, TABLE_CHART_THRESHOLDS.maxSeries);
    const timeLike = categories.filter(looksLikeTimeLabel).length / categories.length
      >= TABLE_CHART_THRESHOLDS.timeMatchRatio;
    return {
      ok: true,
      spec: {
        type: timeLike ? 'line' : 'bar',
        title: '',
        unit: '',
        source: '',
        note: '',
        categories,
        series: seriesIndexes.map((index) => ({
          name: clipString(headers[index] || String(index), CHART_NAME_MAX) || String(index),
          data: columnValues(limited, index).map((cell) => parseNumericCell(cell)),
        })),
      },
    };
  } catch {
    return fail('invalid');
  }
}

export function inferTableChartFromChildren(children) {
  try {
    const matrix = extractTableMatrix(children);
    return inferTableChart(matrix);
  } catch {
    return fail('invalid');
  }
}

export function readMarkdownChartPalette(style) {
  const tokens = Object.fromEntries(
    Object.entries(CHART_TOKEN_NAMES).map(([key, name]) => [key, tokenValue(style, name)]),
  );
  return {
    ...tokens,
    series: [
      tokens.up,
      tokens.primaryLighter,
      tokens.gold,
      tokens.success,
      tokens.down,
      tokens.primary,
    ],
  };
}

export function buildChartOption(spec, palette = {}) {
  const colors = Array.isArray(palette.series) ? palette.series : [];
  const textColor = palette.textMain || '#141414';
  const subColor = palette.textSub || '#707070';
  const muted = palette.textMuted || '#9C9C9C';
  const border = palette.border || '#E7E7E8';
  const up = palette.up || '#E0352B';
  const down = palette.down || '#118A3C';
  const title = spec?.title || '';
  const unit = spec?.unit || '';
  const categories = Array.isArray(spec?.categories) ? spec.categories : [];
  const series = Array.isArray(spec?.series) ? spec.series : [];
  const type = spec?.type;

  const base = {
    color: colors.filter(Boolean),
    textStyle: { color: textColor },
    title: title || unit ? {
      text: title,
      subtext: unit && type === 'pie' ? unit : '',
      left: 0,
      top: 0,
      textStyle: { color: textColor, fontSize: 14, fontWeight: 600 },
      subtextStyle: { color: subColor, fontSize: 12 },
    } : undefined,
    tooltip: {
      trigger: type === 'pie' ? 'item' : 'axis',
      confine: true,
    },
    legend: {
      type: 'scroll',
      top: title ? 28 : 4,
      textStyle: { color: subColor },
    },
  };

  if (type === 'pie') {
    return {
      ...base,
      series: [{
        type: 'pie',
        name: series[0]?.name || '',
        radius: ['0%', '68%'],
        data: categories.map((name, index) => ({
          name,
          value: series[0]?.data?.[index],
        })),
      }],
    };
  }

  const axisCommon = {
    axisLine: { lineStyle: { color: border } },
    axisLabel: { color: muted },
    splitLine: { lineStyle: { color: border, opacity: 0.6 } },
  };

  if (type === 'candlestick') {
    return {
      ...base,
      grid: { left: 48, right: 16, top: title ? 56 : 28, bottom: 56 },
      xAxis: { type: 'category', data: categories, ...axisCommon },
      yAxis: { type: 'value', scale: true, name: unit, nameTextStyle: { color: subColor }, ...axisCommon },
      dataZoom: [
        { type: 'inside', xAxisIndex: 0 },
        { type: 'slider', xAxisIndex: 0, height: 18, bottom: 8 },
      ],
      series: [{
        type: 'candlestick',
        name: series[0]?.name || '',
        data: series[0]?.data || [],
        itemStyle: {
          color: up,
          color0: down,
          borderColor: up,
          borderColor0: down,
        },
      }],
    };
  }

  return {
    ...base,
    grid: { left: 48, right: 16, top: title ? 56 : 28, bottom: 32 },
    xAxis: { type: 'category', data: categories, ...axisCommon },
    yAxis: { type: 'value', name: unit, nameTextStyle: { color: subColor }, ...axisCommon },
    series: series.map((item) => ({
      type: type === 'bar' ? 'bar' : 'line',
      name: item.name,
      data: item.data,
      smooth: type === 'line',
      showSymbol: categories.length <= 24,
    })),
  };
}
