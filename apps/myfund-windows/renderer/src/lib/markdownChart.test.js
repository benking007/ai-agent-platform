import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  TABLE_CHART_THRESHOLDS,
  buildChartOption,
  chartLanguageOf,
  extractTableMatrix,
  inferTableChart,
  isCategoryLikeColumn,
  looksLikeTimeLabel,
  parseChartSpec,
  parseNumericCell,
  readMarkdownChartPalette,
  validateChartSpec,
} from './markdownChart.js';
import { dictionaries } from './i18n.js';

const validLine = {
  type: 'line',
  title: '收盘价',
  unit: '元',
  categories: ['2026-08-20', '2026-08-21', '2026-08-22'],
  series: [{ name: '收盘价', data: [1275.16, 1285.13, 1290.02] }],
  source: '材料出处',
  note: '仅供参考',
};

describe('parseChartSpec', () => {
  it('accepts a valid line/bar spec and keeps the frozen field names', () => {
    const parsed = parseChartSpec(JSON.stringify(validLine));
    assert.equal(parsed.ok, true);
    assert.equal(parsed.spec.type, 'line');
    assert.equal(parsed.spec.title, '收盘价');
    assert.equal(parsed.spec.unit, '元');
    assert.deepEqual(parsed.spec.categories, validLine.categories);
    assert.deepEqual(parsed.spec.series[0].data, [1275.16, 1285.13, 1290.02]);
    assert.equal(parsed.spec.source, '材料出处');
  });

  it('accepts multiline JSON and a pie without categories', () => {
    const raw = `{
      "type": "pie",
      "title": "仓位",
      "series": [{"name": "占比", "data": [40, 35, 25]}]
    }`;
    const parsed = parseChartSpec(raw);
    assert.equal(parsed.ok, true);
    assert.equal(parsed.spec.type, 'pie');
    assert.deepEqual(parsed.spec.categories, ['1', '2', '3']);
    assert.deepEqual(parsed.spec.series[0].data, [40, 35, 25]);
  });

  it('accepts candlestick [open, close, low, high] points', () => {
    const parsed = parseChartSpec(JSON.stringify({
      type: 'candlestick',
      categories: ['2026-08-20', '2026-08-21'],
      series: [{ name: 'K', data: [[10, 12, 9, 13], [12, 11, 10, 13]] }],
    }));
    assert.equal(parsed.ok, true);
    assert.deepEqual(parsed.spec.series[0].data[0], [10, 12, 9, 13]);
  });

  it('rejects missing type / unknown type / missing categories', () => {
    assert.equal(validateChartSpec({ series: [{ name: 'A', data: [1] }] }).ok, false);
    assert.equal(parseChartSpec(JSON.stringify({ type: 'radar', categories: ['a'], series: [{ name: 'A', data: [1] }] })).ok, false);
    assert.equal(validateChartSpec({ type: 'line', series: [{ name: 'A', data: [1] }] }).reason, 'missing_categories');
  });

  it('rejects series length mismatch with categories', () => {
    const parsed = parseChartSpec(JSON.stringify({
      type: 'bar',
      categories: ['a', 'b'],
      series: [{ name: 'A', data: [1] }],
    }));
    assert.equal(parsed.ok, false);
    assert.equal(parsed.reason, 'series_length_mismatch');
  });

  it('degrades illegal JSON and empty input without throwing', () => {
    assert.doesNotThrow(() => parseChartSpec('{not json'));
    assert.equal(parseChartSpec('{not json').ok, false);
    assert.equal(parseChartSpec('{not json').reason, 'invalid_json');
    assert.equal(parseChartSpec('').ok, false);
    assert.equal(parseChartSpec(null).ok, false);
    assert.equal(parseChartSpec(undefined).ok, false);
  });

  it('rejects over-limit title / name / series / categories', () => {
    assert.equal(validateChartSpec({
      ...validLine,
      title: '字'.repeat(61),
    }).ok, false);
    assert.equal(validateChartSpec({
      ...validLine,
      series: [{ name: 'n'.repeat(31), data: validLine.series[0].data }],
    }).ok, false);
    assert.equal(validateChartSpec({
      type: 'line',
      categories: Array.from({ length: 121 }, (_, i) => String(i)),
      series: [{ name: 'A', data: Array.from({ length: 121 }, (_, i) => i) }],
    }).ok, false);
    assert.equal(validateChartSpec({
      type: 'line',
      categories: ['a'],
      series: Array.from({ length: 7 }, (_, i) => ({ name: String(i), data: [1] })),
    }).ok, false);
  });
});

describe('table chart heuristics', () => {
  it('uses the documented thresholds', () => {
    assert.equal(TABLE_CHART_THRESHOLDS.minRows, 3);
    assert.equal(TABLE_CHART_THRESHOLDS.minNumericColumns, 1);
    assert.equal(TABLE_CHART_THRESHOLDS.maxCategories, 120);
    assert.equal(TABLE_CHART_THRESHOLDS.maxSeries, 6);
    assert.equal(TABLE_CHART_THRESHOLDS.timeMatchRatio, 0.6);
    assert.equal(TABLE_CHART_THRESHOLDS.labelMatchRatio, 0.5);
  });

  it('treats date / year labels as time and text labels as categories', () => {
    assert.equal(looksLikeTimeLabel('2026-08-20'), true);
    assert.equal(looksLikeTimeLabel('2026年8月'), true);
    assert.equal(looksLikeTimeLabel('2026'), true);
    assert.equal(looksLikeTimeLabel('黄金'), false);
    assert.equal(isCategoryLikeColumn(['2026-08-20', '2026-08-21', '2026-08-22']), true);
    assert.equal(isCategoryLikeColumn(['黄金', '白银', '原油']), true);
    assert.equal(isCategoryLikeColumn(['12.5', '13.2', '14.1']), false);
  });

  it('charts a 3-row time series with numeric columns as line', () => {
    const inferred = inferTableChart({
      headers: ['日期', '收盘价', '成交额'],
      rows: [
        ['2026-08-20', '1275.16', '1.2'],
        ['2026-08-21', '1285.13', '1.4'],
        ['2026-08-22', '1290.02', '1.1'],
      ],
    });
    assert.equal(inferred.ok, true);
    assert.equal(inferred.spec.type, 'line');
    assert.equal(inferred.spec.series.length, 2);
    assert.deepEqual(inferred.spec.series[0].data, [1275.16, 1285.13, 1290.02]);
  });

  it('charts category + numeric columns as bar and maps OHLC to candlestick', () => {
    const bar = inferTableChart([
      ['品种', '权重'],
      ['黄金', '40'],
      ['白银', '35'],
      ['原油', '25'],
    ]);
    assert.equal(bar.ok, true);
    assert.equal(bar.spec.type, 'bar');

    const candle = inferTableChart({
      headers: ['日期', '开', '高', '低', '收'],
      rows: [
        ['2026-08-20', '10', '13', '9', '12'],
        ['2026-08-21', '12', '13', '10', '11'],
        ['2026-08-22', '11', '14', '10.5', '13'],
      ],
    });
    assert.equal(candle.ok, true);
    assert.equal(candle.spec.type, 'candlestick');
    assert.deepEqual(candle.spec.series[0].data[0], [10, 12, 9, 13]);
  });

  it('hides the toggle when rows < 3, first column is prices, or no numeric column', () => {
    assert.equal(inferTableChart({
      headers: ['日期', '收盘价'],
      rows: [['2026-08-20', '1'], ['2026-08-21', '2']],
    }).ok, false);
    assert.equal(inferTableChart({
      headers: ['价格', '备注'],
      rows: [['12.5', 'a'], ['13.2', 'b'], ['14.1', 'c']],
    }).ok, false);
    assert.equal(inferTableChart({
      headers: ['品种', '说明'],
      rows: [['黄金', '避险'], ['白银', '工业'], ['原油', '能源']],
    }).ok, false);
  });

  it('extracts a react-markdown-like table tree', () => {
    const tree = {
      type: 'table',
      props: {
        children: [
          {
            type: 'thead',
            props: {
              children: {
                type: 'tr',
                props: {
                  children: [
                    { type: 'th', props: { children: '日期' } },
                    { type: 'th', props: { children: '收盘价' } },
                  ],
                },
              },
            },
          },
          {
            type: 'tbody',
            props: {
              children: [
                { type: 'tr', props: { children: [{ type: 'td', props: { children: '2026-08-20' } }, { type: 'td', props: { children: '1' } }] } },
                { type: 'tr', props: { children: [{ type: 'td', props: { children: '2026-08-21' } }, { type: 'td', props: { children: '2' } }] } },
                { type: 'tr', props: { children: [{ type: 'td', props: { children: '2026-08-22' } }, { type: 'td', props: { children: '3' } }] } },
              ],
            },
          },
        ],
      },
    };
    const matrix = extractTableMatrix(tree);
    assert.deepEqual(matrix[0], ['日期', '收盘价']);
    assert.equal(inferTableChart(matrix).ok, true);
  });
});

describe('chart option + palette', () => {
  it('builds tooltip / dataZoom / series from a validated spec', () => {
    const line = buildChartOption(validLine, { series: ['#f00'], textMain: '#111', up: '#e00', down: '#0a0' });
    assert.equal(line.tooltip.trigger, 'axis');
    assert.equal(line.series[0].type, 'line');
    assert.equal(line.yAxis.name, '元');

    const candle = buildChartOption({
      type: 'candlestick',
      title: 'K',
      categories: ['a', 'b'],
      series: [{ name: 'K', data: [[1, 2, 0, 3], [2, 1, 0.5, 2.5]] }],
    }, { up: '#e00', down: '#0a0' });
    assert.equal(candle.series[0].type, 'candlestick');
    assert.equal(candle.dataZoom.length, 2);

    const pie = buildChartOption({
      type: 'pie',
      categories: ['A', 'B'],
      series: [{ name: '占比', data: [1, 2] }],
    });
    assert.equal(pie.tooltip.trigger, 'item');
    assert.equal(pie.series[0].data[0].name, 'A');
  });

  it('reads palette from CSS tokens', () => {
    const style = {
      getPropertyValue: (name) => ({
        '--text-main': 'tm',
        '--up': 'up',
        '--gold': 'gold',
      }[name] || ''),
    };
    const palette = readMarkdownChartPalette(style);
    assert.equal(palette.textMain, 'tm');
    assert.equal(palette.up, 'up');
    assert.equal(palette.series[0], 'up');
    assert.equal(palette.series[2], 'gold');
  });

  it('detects the chart fence language', () => {
    assert.equal(chartLanguageOf('language-chart'), 'chart');
    assert.equal(chartLanguageOf('language-js'), 'js');
    assert.equal(chartLanguageOf(''), '');
  });
});

describe('chart copy keys', () => {
  it('adds paired zh/en keys under common / artifacts / workflowRun', () => {
    const keys = [
      'common.chartView',
      'common.tableView',
      'common.chartSource',
      'artifacts.chartView',
      'artifacts.tableView',
      'workflowRun.chartView',
      'workflowRun.tableView',
    ];
    for (const key of keys) {
      assert.ok(dictionaries.zh[key]?.trim(), key);
      assert.ok(dictionaries.en[key]?.trim(), key);
    }
    assert.equal(dictionaries.zh['common.chartView'], '图表视图');
    assert.equal(dictionaries.en['common.tableView'], 'Table view');
    assert.equal(Object.keys(dictionaries.zh).filter((key) => key.startsWith('autoEditor.')).length, 108);
    assert.equal(Object.keys(dictionaries.en).filter((key) => key.startsWith('autoEditor.')).length, 108);
  });
});
