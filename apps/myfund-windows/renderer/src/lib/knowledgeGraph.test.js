import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildKnowledgeGraphOption,
  buildKnowledgeGraphSelectionPatch,
  buildKnowledgeGraphVisualOption,
  filterGraphByQuery,
  filterKnowledgeGraphTypes,
  formatKnowledgeGraphTooltip,
  knowledgeDocumentReadPath,
  knowledgeNodeType,
  normalizeKnowledgeGraph,
  normalizeKnowledgeStats,
  readKnowledgeGraphPalette,
} from './knowledgeGraph.js';
import { dictionaries } from './i18n.js';

const TOKENS = {
  '--primary': 'primary-token',
  '--primary-lighter': 'primary-lighter-token',
  '--card-bg': 'card-token',
  '--content-bg': 'content-token',
  '--border': 'border-token',
  '--text-main': 'text-main-token',
  '--text-sub': 'text-sub-token',
  '--text-muted': 'text-muted-token',
  '--up': 'up-token',
  '--gold': 'gold-token',
  '--success': 'success-token',
};

function fakeStyle(tokens = TOKENS) {
  return { getPropertyValue: (name) => ` ${tokens[name] || ''} ` };
}

function translate(key, values = {}) {
  if (key === 'knowledgeGraph.appearsInDocuments') return `documents:${values.count}`;
  if (key === 'knowledgeGraph.mentionedTimes') return `mentions:${values.count}`;
  if (key === 'knowledgeGraph.edgeSupportedBy') return `supported:${values.count}`;
  if (key === 'knowledgeGraph.relationTypeLabel') return `relationship:${values.type}`;
  return key
    .replace('knowledgeGraph.type.', '')
    .replace('knowledgeGraph.relation.', '')
    .replace('knowledgeGraph.relationType.', '');
}

describe('knowledge graph palette', () => {
  it('maps every category and canvas color from tokens.css values', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    assert.equal(palette.categories.stock, TOKENS['--up']);
    assert.equal(palette.categories.fund, TOKENS['--gold']);
    assert.equal(palette.categories.industry, TOKENS['--success']);
    assert.equal(palette.categories.concept, TOKENS['--success']);
    assert.equal(palette.categories.hk, TOKENS['--primary-lighter']);
    assert.equal(palette.categories.us, TOKENS['--primary-lighter']);
    assert.equal(palette.categories.date, TOKENS['--text-sub']);
    assert.equal(palette.categories.keyword, TOKENS['--text-muted']);
    assert.equal(palette.textMain, TOKENS['--text-main']);
    assert.equal(palette.border, TOKENS['--border']);
  });
});

describe('knowledge graph translations', () => {
  it('keeps every Chinese page key paired with English copy', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => key.startsWith('knowledgeGraph.'));
    assert.ok(keys.length > 0);
    keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
    assert.equal(dictionaries.zh['nav.knowledgeGraph'], '知识图谱');
    assert.equal(dictionaries.en['nav.knowledgeGraph'], 'Knowledge graph');
    assert.equal(dictionaries.zh['knowledgeGraph.relationType.peer'], '同业可比');
    assert.equal(dictionaries.en['knowledgeGraph.relationType.peer'], 'Industry peers');
  });
});

describe('knowledge graph response normalization', () => {
  it('accepts wrapped graph payloads and edges aliases', () => {
    assert.deepEqual(normalizeKnowledgeGraph({ data: { graph: {
      nodes: [{ id: 1 }],
      edges: [{ source_id: 1, target_id: 2 }],
    } } }), {
      nodes: [{ id: 1 }],
      links: [{ source_id: 1, target_id: 2 }],
    });
  });

  it('preserves relation judgment metadata on normalized links', () => {
    const edge = {
      source_id: 1,
      target_id: 2,
      rel_type: 'co_occur',
      relation_type: 'peer',
      relation_note: '两家公司属于同业可比公司。',
      relation_checked: 1,
    };
    const normalized = normalizeKnowledgeGraph({ graph: { nodes: [], edges: [edge] } });

    assert.equal(normalized.links[0], edge);
    assert.equal(normalized.links[0].relation_type, 'peer');
    assert.equal(normalized.links[0].relation_note, '两家公司属于同业可比公司。');
    assert.equal(normalized.links[0].relation_checked, 1);
  });

  it('accepts common stats field aliases', () => {
    assert.deepEqual(normalizeKnowledgeStats({ stats: {
      document_count: 12,
      entities: 34,
      relation_count: 56,
      last_extracted_at: '2026-09-08',
    } }), {
      documents: 12,
      entities: 34,
      relations: 56,
      lastIndexedAt: '2026-09-08',
    });
  });

  it('keeps both industry/concept nodes and only links inside the combined filter', () => {
    assert.deepEqual(filterKnowledgeGraphTypes({
      nodes: [
        { id: 1, entity_type: 'industry' },
        { id: 2, entity_type: 'concept' },
        { id: 3, entity_type: 'stock' },
      ],
      links: [
        { source_id: 1, target_id: 2 },
        { source_id: 1, target_id: 3 },
      ],
    }, ['industry', 'concept']), {
      nodes: [
        { id: 1, entity_type: 'industry' },
        { id: 2, entity_type: 'concept' },
      ],
      links: [{ source_id: 1, target_id: 2 }],
    });
  });
});

describe('knowledge graph local product search', () => {
  const graph = {
    nodes: [
      { id: 1, name: '贵州茅台', code: '600519' },
      { id: 2, name: 'Moutai Supplier', code: 'SUP-01' },
      { id: 3, name: '宁德时代', code: '300750' },
    ],
    links: [
      { source_id: 1, target_id: 2 },
      { source_id: 1, target_id: 3 },
    ],
  };

  it('matches node names case-insensitively and keeps only internal edges', () => {
    assert.deepEqual(filterGraphByQuery(graph, 'MoUtAi'), {
      nodes: [graph.nodes[1]],
      links: [],
    });
    assert.deepEqual(filterGraphByQuery(graph, '茅'), {
      nodes: [graph.nodes[0]],
      links: [],
    });
  });

  it('matches product codes and retains edges whose endpoints both match', () => {
    const result = filterGraphByQuery(graph, '0');
    assert.deepEqual(result.nodes, graph.nodes);
    assert.deepEqual(result.links, graph.links);
    assert.deepEqual(filterGraphByQuery(graph, '300750').nodes, [graph.nodes[2]]);
  });

  it('returns the full graph when the query is cleared', () => {
    assert.equal(filterGraphByQuery(graph, '   '), graph);
  });
});

describe('knowledge graph document read paths', () => {
  it('prefers the backend-provided read_path', () => {
    assert.equal(knowledgeDocumentReadPath({
      read_path: 'analysis/report.md',
      rel_path: '42/artifacts/legacy.md',
    }), 'analysis/report.md');
  });

  it('strips the user artifacts prefix from legacy rel_path values', () => {
    assert.equal(
      knowledgeDocumentReadPath({ rel_path: '42/artifacts/analysis/report.md' }),
      'analysis/report.md',
    );
  });

  it('keeps an already-relative fallback path unchanged', () => {
    assert.equal(
      knowledgeDocumentReadPath({ document: { rel_path: 'analysis/report.md' } }),
      'analysis/report.md',
    );
  });
});

describe('knowledge graph option', () => {
  it('builds a force graph with normalized ids, token colors, and focus styles', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const option = buildKnowledgeGraphOption({
      palette,
      t: translate,
      nodes: [
        { id: 1, entity_type: 'stock', name: '<Stock>', watchlisted: true, size: 30, doc_count: 3, mention_total: 8 },
        { id: 2, entity_type: 'fund', name: 'Fund', size: 24 },
        { id: 3, entity_type: 'concept', name: 'Concept', size: 20 },
      ],
      links: [{ source_id: 1, target_id: 2, rel_type: 'co_occur', weight: 4 }],
    });
    const series = option.series[0];
    assert.equal(option.animation, false);
    assert.equal(series.id, 'knowledge-graph');
    assert.equal(series.type, 'graph');
    assert.equal(series.layout, 'force');
    assert.equal(series.force.initLayout, 'circular');
    assert.equal(series.force.layoutAnimation, false);
    assert.equal(series.animation, false);
    assert.equal(series.roam, true);
    assert.equal(series.data[0].id, '1');
    assert.equal(series.data[0].itemStyle.color, TOKENS['--up']);
    assert.equal(series.data[0].itemStyle.borderColor, TOKENS['--primary']);
    assert.equal(series.data[1].itemStyle.color, TOKENS['--gold']);
    assert.equal(series.blur.itemStyle.opacity, 0.28);
    assert.equal(series.blur.lineStyle.opacity, 0.1);
    assert.equal(series.links[0].source, '1');
    assert.equal(series.links[0].target, '2');
    assert.equal(series.lineStyle.color, TOKENS['--border']);
    assert.equal(option.backgroundColor, TOKENS['--card-bg']);
  });

  it('builds a zero-displacement visual merge without replacing links or node ids', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const nodes = [
      { id: 1, entity_type: 'stock', name: 'Stock' },
      { id: 2, entity_type: 'fund', name: 'Fund' },
    ];
    const full = buildKnowledgeGraphOption({
      palette,
      t: translate,
      nodes,
      links: [{ source_id: 1, target_id: 2 }],
    });
    const visual = buildKnowledgeGraphVisualOption({ nodes, palette, t: translate });
    const visualSeries = visual.series[0];

    assert.equal(Object.hasOwn(visualSeries, 'links'), false);
    assert.equal(Object.hasOwn(visualSeries, 'layout'), false);
    assert.deepEqual(
      visualSeries.data.map(({ id }) => id),
      full.series[0].data.map(({ id }) => id),
    );
    assert.equal(visualSeries.data.every(({ fixed }) => fixed === true), true);
    assert.equal(visualSeries.data.some((node) => 'x' in node || 'y' in node), false);
    assert.deepEqual(visualSeries.force, { friction: 0, layoutAnimation: false });
  });

  it('highlights the selected node, direct neighbors, and incident links', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const nodes = [
      { id: 'a', name: 'Alpha', entity_type: 'stock' },
      { id: 'b', name: 'Beta', entity_type: 'fund' },
      { id: 'c', name: 'Gamma', entity_type: 'concept' },
    ];
    const links = [
      { source_id: 'a', target_id: 'b', weight: 4 },
      { source_id: 'b', target_id: 'c', weight: 2 },
    ];
    const series = buildKnowledgeGraphSelectionPatch({
      nodes,
      links,
      selectedId: 'a',
      palette,
    }).series[0];

    assert.deepEqual(series.data.map(({ id }) => id), ['a', 'b', 'c']);
    assert.deepEqual(
      series.links.map(({ source, target }) => [source, target]),
      [['a', 'b'], ['b', 'c']],
    );
    assert.equal(series.data[0].itemStyle.opacity, 1);
    assert.equal(series.data[1].itemStyle.opacity, 1);
    assert.ok(series.data[2].itemStyle.opacity < 0.5);
    assert.equal(series.data[0].itemStyle.borderColor, TOKENS['--primary']);
    assert.equal(series.data[0].label.opacity, 1);
    assert.ok(series.data[2].label.opacity < 0.5);
    assert.equal(series.links[0].lineStyle.opacity, 1);
    assert.ok(series.links[1].lineStyle.opacity < 0.5);
    assert.equal(series.id, 'knowledge-graph');
    assert.deepEqual(series.force, { friction: 0, layoutAnimation: false });
    assert.equal(Object.hasOwn(series, 'layout'), false);
    assert.equal(series.data.every(({ fixed }) => fixed === true), true);
    assert.equal(series.data.some((node) => 'x' in node || 'y' in node), false);
  });

  it('restores every node, label, and link visual when selection is cleared', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const series = buildKnowledgeGraphSelectionPatch({
      nodes: [
        { id: 'a', name: 'Alpha', entity_type: 'stock' },
        { id: 'b', name: 'Beta', entity_type: 'fund', watchlisted: true },
      ],
      links: [{ source_id: 'a', target_id: 'b', weight: 4 }],
      selectedId: null,
      palette,
    }).series[0];

    assert.equal(series.data.every((node) => node.itemStyle.opacity === 1), true);
    assert.equal(series.data.every((node) => node.label.show && node.label.opacity === 1), true);
    assert.equal(series.data[0].itemStyle.borderColor, TOKENS['--card-bg']);
    assert.equal(series.data[1].itemStyle.borderColor, TOKENS['--primary']);
    assert.equal(series.links[0].lineStyle.color, TOKENS['--border']);
    assert.equal(series.links[0].lineStyle.opacity, 0.7);
  });

  it('falls back to the unselected visual when selectedId is absent', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const series = buildKnowledgeGraphSelectionPatch({
      nodes: [{ id: 'a', name: 'Alpha' }, { id: 'b', name: 'Beta' }],
      links: [{ source_id: 'a', target_id: 'b' }],
      selectedId: 'missing',
      palette,
    }).series[0];

    assert.equal(series.data.every((node) => node.itemStyle.opacity === 1), true);
    assert.equal(series.data.every((node) => node.label.opacity === 1), true);
    assert.equal(series.links[0].lineStyle.opacity, 0.7);
  });

  it('handles an empty topology without retaining a selection', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const series = buildKnowledgeGraphSelectionPatch({
      nodes: [],
      links: [],
      selectedId: 'missing',
      palette,
    }).series[0];

    assert.deepEqual(series.data, []);
    assert.deepEqual(series.links, []);
  });

  it('resolves unique name endpoints and ignores endpoints that cannot be matched', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const series = buildKnowledgeGraphSelectionPatch({
      nodes: [
        { id: 'a', name: 'Alpha' },
        { id: 'b', name: 'Beta' },
        { id: 'c', name: 'Gamma' },
      ],
      links: [
        { source: 'Alpha', target: 'Beta' },
        { source: 'missing', target: 'Gamma' },
      ],
      selectedId: 'a',
      palette,
    }).series[0];

    assert.equal(series.data[0].itemStyle.opacity, 1);
    assert.equal(series.data[1].itemStyle.opacity, 1);
    assert.ok(series.data[2].itemStyle.opacity < 0.5);
    assert.equal(series.links[0].lineStyle.opacity, 1);
    assert.ok(series.links[1].lineStyle.opacity < 0.5);
    assert.deepEqual(
      series.links.map(({ source, target }) => [source, target]),
      [['Alpha', 'Beta'], ['missing', 'Gamma']],
    );
  });

  it('escapes node names in HTML tooltips', () => {
    const palette = readKnowledgeGraphPalette(fakeStyle());
    const option = buildKnowledgeGraphOption({
      palette,
      t: translate,
      nodes: [{ id: 'unsafe', entity_type: 'stock', name: '<img onerror=x>' }],
    });
    const tooltip = option.tooltip.formatter({ dataType: 'node', data: option.series[0].data[0] });
    assert.equal(tooltip.includes('<img onerror=x>'), false);
    assert.equal(tooltip.includes('&lt;img onerror=x&gt;'), true);
  });

  it('formats checked relation metadata in edge tooltips', () => {
    const tooltip = formatKnowledgeGraphTooltip({
      dataType: 'edge',
      data: {
        __raw: {
          rel_type: 'co_occur',
          weight: 2,
          relation_type: 'peer',
          relation_note: '两家公司共同服务金融机构数字化转型。',
          relation_checked: 1,
        },
      },
    }, translate);

    assert.equal(tooltip.includes('<strong>relationship:peer</strong>'), true);
    assert.equal(tooltip.includes('两家公司共同服务金融机构数字化转型。'), true);
    assert.equal(tooltip.includes('supported:2'), true);
  });

  it('omits relation judgment rows for unchecked or incomplete legacy edges', () => {
    const unchecked = formatKnowledgeGraphTooltip({
      dataType: 'edge',
      data: {
        __raw: {
          rel_type: 'co_occur',
          weight: 2,
          relation_type: 'peer',
          relation_note: '不应展示的理由。',
          relation_checked: 0,
        },
      },
    }, translate);
    const missingNote = formatKnowledgeGraphTooltip({
      dataType: 'edge',
      data: {
        __raw: {
          rel_type: 'co_occur',
          weight: 2,
          relation_type: 'peer',
          relation_checked: 1,
        },
      },
    }, translate);

    assert.equal(unchecked.includes('relationship:'), false);
    assert.equal(unchecked.includes('不应展示的理由。'), false);
    assert.equal(missingNote.includes('relationship:'), false);
    assert.equal(unchecked, 'co_occur<br/>supported:2');
    assert.equal(missingNote, 'co_occur<br/>supported:2');
  });

  it('recognizes document node variants', () => {
    assert.equal(knowledgeNodeType({ type: 'document' }), 'doc');
    assert.equal(knowledgeNodeType({ node_kind: 'doc', kind: 'automation' }), 'doc');
  });
});
