import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const body = readFileSync(new URL('../components/MarkdownBody.jsx', import.meta.url), 'utf8');
const chart = readFileSync(new URL('../components/MarkdownChart.jsx', import.meta.url), 'utf8');
const engine = readFileSync(new URL('./markdownChartEngine.js', import.meta.url), 'utf8');
const preview = readFileSync(new URL('../components/WorkflowArtifactPreview.jsx', import.meta.url), 'utf8');
const artifacts = readFileSync(new URL('../pages/Artifacts.jsx', import.meta.url), 'utf8');
const prose = readFileSync(new URL('../styles/prose.css', import.meta.url), 'utf8');

describe('shared markdown chart render', () => {
  it('converges artifact preview surfaces onto MarkdownBody', () => {
    assert.match(preview, /import MarkdownBody from '\.\/MarkdownBody\.jsx'/);
    assert.match(preview, /<MarkdownBody>/);
    assert.doesNotMatch(preview, /ReactMarkdown/);
    assert.doesNotMatch(preview, /remarkGfm/);
    assert.match(artifacts, /import MarkdownBody from '\.\.\/components\/MarkdownBody\.jsx'/);
    assert.match(artifacts, /<MarkdownBody>/);
    assert.doesNotMatch(artifacts, /ReactMarkdown/);
    assert.doesNotMatch(artifacts, /remarkGfm/);
  });

  it('replaces language=chart fences in place and degrades to a code block', () => {
    assert.match(body, /ReactMarkdown remarkPlugins=\{\[remarkGfm\]\}/);
    assert.match(body, /language === 'chart'/);
    assert.match(body, /parseChartSpec/);
    assert.match(body, /<MarkdownChart spec=\{parsed\.spec\} \/>/);
    assert.match(body, /<pre \{\.\.\.props\}>\{children\}<\/pre>/);
    assert.match(body, /inferTableChartFromChildren/);
    assert.match(body, /useState\('table'\)/);
    assert.match(body, /common\.chartView/);
    assert.match(body, /common\.tableView/);
  });

  it('tree-shakes echarts charts and loads them in an independent chunk', () => {
    assert.match(engine, /from 'echarts\/core'/);
    assert.match(engine, /LineChart/);
    assert.match(engine, /BarChart/);
    assert.match(engine, /PieChart/);
    assert.match(engine, /CandlestickChart/);
    assert.match(engine, /GridComponent/);
    assert.match(engine, /TooltipComponent/);
    assert.match(engine, /LegendComponent/);
    assert.match(engine, /TitleComponent/);
    assert.match(engine, /DataZoomComponent/);
    assert.match(engine, /CanvasRenderer/);
    assert.doesNotMatch(engine, /from 'echarts'/);
    assert.match(chart, /import\('\.\.\/lib\/markdownChartEngine\.js'\)/);
    assert.match(chart, /ResizeObserver/);
    assert.match(chart, /myfund-theme-change/);
    assert.match(chart, /common\.chartSource/);
    assert.match(prose, /\.md-chart-canvas/);
    assert.match(prose, /\.md-table-chart-btn/);
  });
});
