export const KNOWLEDGE_GRAPH_CATEGORIES = [
  'stock',
  'hk',
  'us',
  'fund',
  'industry',
  'concept',
  'date',
  'keyword',
  'doc',
];

export const KNOWLEDGE_GRAPH_SERIES_ID = 'knowledge-graph';

const DEFAULT_LINK_OPACITY = 0.7;
const MUTED_NODE_OPACITY = 0.18;
const MUTED_LINK_OPACITY = 0.08;

const CATEGORY_INDEX = new Map(
  KNOWLEDGE_GRAPH_CATEGORIES.map((type, index) => [type, index]),
);

const TOKEN_NAMES = {
  primary: '--primary',
  primaryLighter: '--primary-lighter',
  cardBg: '--card-bg',
  contentBg: '--content-bg',
  border: '--border',
  textMain: '--text-main',
  textSub: '--text-sub',
  textMuted: '--text-muted',
  up: '--up',
  gold: '--gold',
  success: '--success',
};

function tokenValue(style, name) {
  return String(style?.getPropertyValue?.(name) || '').trim();
}

/** Resolve every canvas color from tokens.css; canvas renderers cannot consume CSS var(). */
export function readKnowledgeGraphPalette(style) {
  const tokens = Object.fromEntries(
    Object.entries(TOKEN_NAMES).map(([key, name]) => [key, tokenValue(style, name)]),
  );
  return {
    ...tokens,
    categories: {
      stock: tokens.up,
      hk: tokens.primaryLighter,
      us: tokens.primaryLighter,
      fund: tokens.gold,
      industry: tokens.success,
      concept: tokens.success,
      date: tokens.textSub,
      keyword: tokens.textMuted,
      doc: tokens.primary,
    },
  };
}

export function knowledgeNodeType(node) {
  const nodeKind = String(node?.node_kind || node?.nodeKind || '').toLowerCase();
  if (node?.is_document || nodeKind === 'doc' || nodeKind === 'document') return 'doc';
  const raw = String(
    node?.entity_type
      || node?.entityType
      || node?.type
      || node?.kind
      || '',
  ).toLowerCase();
  if (raw === 'document' || raw === 'knowledge_doc') return 'doc';
  return CATEGORY_INDEX.has(raw) ? raw : 'keyword';
}

export function knowledgeNodeId(node, index = 0) {
  const id = node?.id ?? node?.entity_id ?? node?.doc_id;
  return id == null ? `node-${index}` : String(id);
}

/** Resolve the user-artifacts-relative path accepted by /api/artifacts/read. */
export function knowledgeDocumentReadPath(document) {
  const item = document?.doc || document?.document || document || {};
  const readPath = String(item?.read_path || item?.readPath || '').trim();
  if (readPath) return readPath;

  const fallback = String(
    item?.rel_path || item?.path || item?.output_path || '',
  ).trim();
  return fallback.replace(/^\d+\/artifacts\//, '');
}

function finiteCount(...values) {
  for (const value of values) {
    if (value == null || value === '') continue;
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return 0;
}

export function normalizeKnowledgeGraph(payload) {
  const root = payload?.data ?? payload ?? {};
  const graph = root?.graph ?? root;
  return {
    nodes: Array.isArray(graph?.nodes) ? graph.nodes : [],
    links: Array.isArray(graph?.links)
      ? graph.links
      : (Array.isArray(graph?.edges) ? graph.edges : []),
  };
}

export function filterKnowledgeGraphTypes(graph, types) {
  const allowed = new Set(asArray(types).map((type) => String(type).toLowerCase()));
  if (allowed.size === 0) return graph;
  const nodes = asArray(graph?.nodes).filter((node) => allowed.has(knowledgeNodeType(node)));
  const ids = new Set(nodes.map((node, index) => knowledgeNodeId(node, index)));
  const links = asArray(graph?.links).filter((link) => (
    ids.has(linkEndpoint(link, 'source')) && ids.has(linkEndpoint(link, 'target'))
  ));
  return { nodes, links };
}

/** Filter graph nodes by product name/code without mutating the source graph. */
export function filterGraphByQuery(graph, query) {
  const needle = String(query ?? '').trim().toLocaleLowerCase();
  if (!needle) return graph ?? { nodes: [], links: [] };

  const matched = asArray(graph?.nodes)
    .map((node, index) => ({ node, id: knowledgeNodeId(node, index) }))
    .filter(({ node }) => (
      String(node?.name ?? '').toLocaleLowerCase().includes(needle)
      || String(node?.code ?? '').toLocaleLowerCase().includes(needle)
    ));
  const ids = new Set(matched.map(({ id }) => id));
  const links = asArray(graph?.links).filter((link) => (
    ids.has(linkEndpoint(link, 'source')) && ids.has(linkEndpoint(link, 'target'))
  ));
  return { nodes: matched.map(({ node }) => node), links };
}

export function normalizeKnowledgeStats(payload) {
  const root = payload?.data ?? payload ?? {};
  const stats = root?.stats ?? root;
  return {
    documents: finiteCount(stats.doc_count, stats.document_count, stats.documents, stats.docs),
    entities: finiteCount(stats.entity_count, stats.entities, stats.nodes),
    relations: finiteCount(stats.edge_count, stats.relation_count, stats.relations, stats.edges),
    lastIndexedAt: stats.last_indexed_at || stats.last_extracted_at || stats.updated_at || '',
  };
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function nodeSize(node) {
  const supplied = Number(node?.symbolSize ?? node?.size);
  if (Number.isFinite(supplied) && supplied > 0) return clamp(supplied, 18, 64);
  const documents = finiteCount(node?.doc_count, node?.document_count);
  return clamp(20 + Math.sqrt(documents) * 5, 20, 56);
}

function linkEndpoint(link, side) {
  const value = link?.[side] ?? link?.[`${side}_id`];
  return value == null ? '' : String(value);
}

function escapeHtml(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function translated(t, key, values, fallback) {
  const value = t(key, values);
  return value === key ? fallback : value;
}

export function formatKnowledgeGraphTooltip(params, t = (key) => key) {
  const raw = params?.data?.__raw || {};
  if (params?.dataType === 'node') {
    const type = knowledgeNodeType(raw);
    const typeKey = `knowledgeGraph.type.${type}`;
    const typeLabel = translated(t, typeKey, undefined, type);
    const name = raw.name || raw.title || raw.code || params?.name || '';
    const documents = finiteCount(raw.doc_count, raw.document_count, raw.documents);
    const mentions = finiteCount(raw.mention_total, raw.mentions, raw.mention_count);
    return [
      `<strong>${escapeHtml(name)}</strong>`,
      escapeHtml(typeLabel),
      escapeHtml(t('knowledgeGraph.appearsInDocuments', { count: documents })),
      escapeHtml(t('knowledgeGraph.mentionedTimes', { count: mentions })),
    ].join('<br/>');
  }

  const relation = String(raw.rel_type || raw.relation || raw.type || '');
  const relationKey = `knowledgeGraph.relation.${relation}`;
  const relationLabel = translated(t, relationKey, undefined, relation);
  const weight = Math.max(1, finiteCount(raw.weight, raw.value, raw.doc_count));
  const lines = [
    escapeHtml(relationLabel),
    escapeHtml(t('knowledgeGraph.edgeSupportedBy', { count: weight })),
  ];
  const relationChecked = raw.relation_checked === true
    || Number(raw.relation_checked) === 1;
  const relationType = String(raw.relation_type || '').trim();
  const relationNote = String(raw.relation_note || '').trim();
  if (relationChecked && relationType && relationNote) {
    const typeKey = `knowledgeGraph.relationType.${relationType}`;
    const typeLabel = translated(t, typeKey, undefined, relationType);
    lines.unshift(
      `<strong>${escapeHtml(t('knowledgeGraph.relationTypeLabel', { type: typeLabel }))}</strong>`,
      escapeHtml(relationNote),
    );
  }
  return lines.join('<br/>');
}

function buildTooltipOption(palette, t) {
  return {
    trigger: 'item',
    confine: true,
    backgroundColor: palette.cardBg,
    borderColor: palette.border,
    textStyle: { color: palette.textMain, fontSize: 12 },
    formatter: (params) => formatKnowledgeGraphTooltip(params, t),
  };
}

function buildCategories(palette, t) {
  return KNOWLEDGE_GRAPH_CATEGORIES.map((type) => ({
    name: translated(t, `knowledgeGraph.type.${type}`, undefined, type),
    itemStyle: { color: palette.categories[type] },
  }));
}

function buildGraphNodes(nodes, palette, fixed) {
  return nodes.map((node, index) => {
    const id = knowledgeNodeId(node, index);
    const type = knowledgeNodeType(node);
    const watchlisted = Boolean(node?.watchlisted ?? node?.meta?.watchlisted);
    return {
      id,
      name: String(node?.name || node?.title || node?.code || id),
      value: finiteCount(node?.mention_total, node?.mentions, node?.doc_count),
      category: CATEGORY_INDEX.get(type),
      symbolSize: nodeSize(node),
      fixed,
      __raw: node,
      itemStyle: {
        color: palette.categories[type],
        borderColor: watchlisted ? palette.primary : palette.cardBg,
        borderWidth: watchlisted ? 3 : 1,
        opacity: 1,
      },
      label: {
        show: true,
        color: palette.textMain,
        fontSize: 11,
        fontWeight: 500,
        position: 'right',
        distance: 5,
      },
    };
  });
}

function buildGraphLinks(links) {
  return links
    .map((link) => {
      const source = linkEndpoint(link, 'source');
      const target = linkEndpoint(link, 'target');
      if (!source || !target) return null;
      const weight = Math.max(1, finiteCount(link?.weight, link?.value, link?.doc_count));
      return {
        source,
        target,
        value: weight,
        rel_type: link?.rel_type || link?.relation || link?.type || '',
        __raw: link,
        lineStyle: {
          width: clamp(0.8 + Math.sqrt(weight) * 0.45, 1, 5),
          curveness: 0.08,
        },
      };
    })
    .filter(Boolean);
}

function buildSeriesVisual(palette) {
  return {
    lineStyle: { color: palette.border, opacity: DEFAULT_LINK_OPACITY },
    emphasis: {
      focus: 'adjacency',
      blurScope: 'series',
      itemStyle: { borderColor: palette.primary, borderWidth: 4, opacity: 1 },
      label: { color: palette.textMain, fontWeight: 700, opacity: 1 },
      lineStyle: { color: palette.primary, opacity: 1, width: 2.5 },
    },
    blur: {
      itemStyle: { opacity: 0.28 },
      label: { opacity: 0.28 },
      lineStyle: { opacity: 0.1 },
    },
  };
}

/**
 * Build a merge-only visual patch. ECharts runs graphForceLayout after every
 * setOption, even a style-only merge, so existing nodes are fixed and friction
 * is zeroed to turn that unavoidable pass into a zero-displacement update.
 */
export function buildKnowledgeGraphVisualOption({
  nodes = [],
  palette,
  t = (key) => key,
}) {
  return {
    backgroundColor: palette.cardBg,
    tooltip: buildTooltipOption(palette, t),
    series: [{
      id: KNOWLEDGE_GRAPH_SERIES_ID,
      data: buildGraphNodes(nodes, palette, true),
      categories: buildCategories(palette, t),
      force: { friction: 0, layoutAnimation: false },
      animation: false,
      animationDurationUpdate: 0,
      ...buildSeriesVisual(palette),
    }],
  };
}

function buildEndpointNodeResolver(graphNodes) {
  const nodeIds = new Set(graphNodes.map(({ id }) => id));
  const nodeIdByName = new Map();
  graphNodes.forEach(({ id, name }) => {
    if (!nodeIdByName.has(name)) {
      nodeIdByName.set(name, id);
    } else if (nodeIdByName.get(name) !== id) {
      nodeIdByName.set(name, null);
    }
  });

  return (endpoint) => {
    const key = String(endpoint ?? '');
    if (nodeIds.has(key)) return key;
    return nodeIdByName.get(key) ?? null;
  };
}

/**
 * Build a deterministic selection visual patch without relying on ECharts'
 * hover-only adjacency state. Data and links retain the rendered topology's
 * exact order so the merge cannot remap graph elements.
 */
export function buildKnowledgeGraphSelectionPatch({
  nodes = [],
  links = [],
  selectedId = null,
  palette,
}) {
  const graphNodes = buildGraphNodes(asArray(nodes), palette, true);
  const graphLinks = buildGraphLinks(asArray(links));
  const selectedKey = selectedId == null ? null : String(selectedId);
  const hasSelection = selectedKey != null
    && graphNodes.some(({ id }) => id === selectedKey);
  const highlightedNodeIds = new Set(hasSelection ? [selectedKey] : []);
  const resolveEndpointNodeId = buildEndpointNodeResolver(graphNodes);
  const highlightedLinks = graphLinks.map((link) => {
    const sourceId = resolveEndpointNodeId(link.source);
    const targetId = resolveEndpointNodeId(link.target);
    const highlighted = hasSelection
      && sourceId != null
      && targetId != null
      && (sourceId === selectedKey || targetId === selectedKey);
    if (highlighted) {
      highlightedNodeIds.add(sourceId);
      highlightedNodeIds.add(targetId);
    }
    return highlighted;
  });

  return {
    series: [{
      id: KNOWLEDGE_GRAPH_SERIES_ID,
      data: graphNodes.map((node) => {
        const highlighted = !hasSelection || highlightedNodeIds.has(node.id);
        const selected = hasSelection && node.id === selectedKey;
        return {
          ...node,
          itemStyle: {
            ...node.itemStyle,
            borderColor: selected ? palette.primary : node.itemStyle.borderColor,
            borderWidth: selected ? 4 : node.itemStyle.borderWidth,
            opacity: highlighted ? 1 : MUTED_NODE_OPACITY,
          },
          label: {
            ...node.label,
            show: true,
            opacity: highlighted ? 1 : MUTED_NODE_OPACITY,
          },
        };
      }),
      links: graphLinks.map((link, index) => ({
        ...link,
        lineStyle: {
          ...link.lineStyle,
          color: hasSelection && highlightedLinks[index]
            ? palette.primary
            : palette.border,
          opacity: !hasSelection
            ? DEFAULT_LINK_OPACITY
            : (highlightedLinks[index] ? 1 : MUTED_LINK_OPACITY),
        },
      })),
      force: { friction: 0, layoutAnimation: false },
      animation: false,
      animationDuration: 0,
      animationDurationUpdate: 0,
    }],
  };
}

/** Pure ECharts option builder, kept DOM-free so node --test can exercise it. */
export function buildKnowledgeGraphOption({
  nodes = [],
  links = [],
  palette,
  t = (key) => key,
}) {
  return {
    animation: false,
    backgroundColor: palette.cardBg,
    tooltip: buildTooltipOption(palette, t),
    series: [{
      id: KNOWLEDGE_GRAPH_SERIES_ID,
      type: 'graph',
      layout: 'force',
      roam: true,
      draggable: true,
      scaleLimit: { min: 0.25, max: 4 },
      force: {
        initLayout: 'circular',
        repulsion: 150,
        gravity: 0.08,
        edgeLength: [70, 150],
        friction: 0.55,
        layoutAnimation: false,
      },
      categories: buildCategories(palette, t),
      data: buildGraphNodes(nodes, palette, false),
      links: buildGraphLinks(links),
      animation: false,
      animationDuration: 0,
      animationDurationUpdate: 0,
      ...buildSeriesVisual(palette),
    }],
  };
}
