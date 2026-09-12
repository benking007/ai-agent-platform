import { useEffect, useMemo, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import KnowledgeGraphCanvas from '../components/KnowledgeGraphCanvas.jsx';
import { artifactsApi, knowledgeApi } from '../api/client.js';
import {
  filterGraphByQuery,
  filterKnowledgeGraphTypes,
  knowledgeDocumentReadPath,
  knowledgeNodeId,
  knowledgeNodeType,
  normalizeKnowledgeGraph,
  normalizeKnowledgeStats,
} from '../lib/knowledgeGraph.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/knowledge-graph.css';

const EMPTY_GRAPH = { nodes: [], links: [] };
const EMPTY_STATS = { documents: 0, entities: 0, relations: 0, lastIndexedAt: '' };
const EMPTY_DOCUMENT_READ = { content: '', error: '', loading: false };

function payloadRoot(payload) {
  return payload?.data ?? payload ?? {};
}

function asList(value) {
  return Array.isArray(value) ? value : [];
}

function unwrapItem(item, keys) {
  if (!item || typeof item !== 'object') return {};
  for (const key of keys) {
    if (item[key] && typeof item[key] === 'object') return item[key];
  }
  return item;
}

function detailParts(payload, selectedNode) {
  const root = payloadRoot(payload);
  const documentSelected = knowledgeNodeType(selectedNode) === 'doc';
  const record = documentSelected
    ? (root.doc || root.document || root)
    : (root.entity || root);
  const documents = documentSelected
    ? [record].filter((item) => (
      item?.read_path || item?.rel_path || item?.path || item?.output_path
    ))
    : asList(root.documents || root.docs || root.sources);
  const relatedEntities = asList(
    root.related_entities
      || root.relatedEntities
      || root.neighbors
      || (documentSelected ? root.entities : []),
  );
  return { documentSelected, record, documents, relatedEntities };
}

function documentPath(document) {
  const item = unwrapItem(document, ['doc', 'document']);
  return knowledgeDocumentReadPath(item);
}

function documentTitle(document, fallback) {
  const item = unwrapItem(document, ['doc', 'document']);
  return item.title || item.name || item.output_name || documentPath(item).split('/').pop() || fallback;
}

function DocumentPreviewModal({ preview, readState, onClose, t }) {
  if (!preview) return null;
  const hasContent = Boolean(readState.content.trim());

  return (
    <div className="modal-overlay kg-document-overlay" role="presentation" onClick={onClose}>
      <section
        className="modal-card kg-document-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="kg-document-preview-title"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="kg-document-modal-head">
          <div>
            <div className="kg-detail-kicker">{t('knowledgeGraph.detail.relatedDocuments')}</div>
            <h2 id="kg-document-preview-title">{preview.title}</h2>
            {preview.date && <time>{preview.date}</time>}
          </div>
          <button
            type="button"
            className="kg-icon-button"
            aria-label={t('common.close')}
            onClick={onClose}
          >
            ×
          </button>
        </header>
        <div className="kg-document-preview-scroll">
          {readState.loading && (
            <div className="kg-document-preview-state" role="status">
              {t('knowledgeGraph.preview.loading')}
            </div>
          )}
          {!readState.loading && readState.error && (
            <div className="kg-document-preview-state is-error" role="alert">
              {t(readState.error)}
            </div>
          )}
          {!readState.loading && !readState.error && !hasContent && (
            <div className="kg-document-preview-state">
              {t('knowledgeGraph.preview.empty')}
            </div>
          )}
          {!readState.loading && !readState.error && hasContent && (
            <div className="kg-document-markdown markdown-body">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>{readState.content}</ReactMarkdown>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}

function DetailPanel({
  selectedNode,
  detail,
  loading,
  error,
  graphNodes,
  onClose,
  onSelectNode,
  onOpenDocument,
  t,
}) {
  const { documentSelected, record, documents, relatedEntities } = detailParts(
    detail,
    selectedNode,
  );
  const type = documentSelected ? 'doc' : knowledgeNodeType(record);
  const name = record.name || record.title || selectedNode.name || selectedNode.title || t('common.unknown');
  const code = record.code || selectedNode.code || '';
  const docCount = Number(record.doc_count ?? record.document_count ?? selectedNode.doc_count ?? 0);
  const mentionCount = Number(record.mention_total ?? record.mention_count ?? selectedNode.mention_total ?? 0);
  const watchlisted = Boolean(record.watchlisted ?? selectedNode.watchlisted ?? record.meta?.watchlisted);

  return (
    <aside className="kg-detail card">
      <div className="kg-detail-head">
        <div>
          <div className="kg-detail-kicker">{t('knowledgeGraph.detail.title')}</div>
          <h2>{name}</h2>
        </div>
        <button
          type="button"
          className="kg-icon-button"
          aria-label={t('common.close')}
          onClick={onClose}
        >
          ×
        </button>
      </div>

      <div className="kg-detail-meta">
        {code && (
          <span>
            {t('knowledgeGraph.detail.code')}: <strong>{code}</strong>
          </span>
        )}
        <span>
          {t('knowledgeGraph.detail.type')}: <strong>{t(`knowledgeGraph.type.${type}`)}</strong>
        </span>
        {record.doc_date && (
          <span>
            {t('knowledgeGraph.detail.date')}: <strong>{record.doc_date}</strong>
          </span>
        )}
      </div>

      {!documentSelected && (
        <div className="kg-detail-badges">
          <span>{t('knowledgeGraph.appearsInDocuments', { count: docCount })}</span>
          <span>{t('knowledgeGraph.mentionedTimes', { count: mentionCount })}</span>
          {watchlisted && <span className="is-watchlisted">{t('knowledgeGraph.detail.watchlisted')}</span>}
        </div>
      )}

      {loading && <div className="kg-detail-message">{t('common.loading')}</div>}
      {!loading && error && <div className="kg-detail-message is-error">{t(error)}</div>}

      {!loading && !error && (
        <>
          <section className="kg-detail-section">
            <h3>{t('knowledgeGraph.detail.relatedDocuments')}</h3>
            {documents.length === 0 ? (
              <div className="kg-detail-message">{t('knowledgeGraph.detail.noDocuments')}</div>
            ) : (
              <ul className="kg-document-list">
                {documents.map((document, index) => {
                  const item = unwrapItem(document, ['doc', 'document']);
                  const path = documentPath(item);
                  const title = documentTitle(item, t('common.unknown'));
                  return (
                    <li key={item.id || path || `${title}-${index}`}>
                      <button
                        type="button"
                        disabled={!path}
                        aria-label={t('knowledgeGraph.detail.openDocument', { title })}
                        onClick={() => onOpenDocument(item)}
                      >
                        <span>{title}</span>
                        {item.doc_date && <time>{item.doc_date}</time>}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>

          <section className="kg-detail-section">
            <h3>{t('knowledgeGraph.detail.relatedEntities')}</h3>
            {relatedEntities.length === 0 ? (
              <div className="kg-detail-message">{t('knowledgeGraph.detail.noEntities')}</div>
            ) : (
              <div className="kg-entity-chips">
                {relatedEntities.map((related, index) => {
                  const item = unwrapItem(related, ['entity', 'node']);
                  const id = knowledgeNodeId(item, index);
                  const inGraph = graphNodes.find((node, nodeIndex) => (
                    knowledgeNodeId(node, nodeIndex) === id
                  ));
                  const label = item.name || item.title || item.code || t('common.unknown');
                  return (
                    <button
                      type="button"
                      key={`${id}-${index}`}
                      onClick={() => onSelectNode(inGraph || item)}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            )}
          </section>
        </>
      )}
    </aside>
  );
}

export default function KnowledgeGraph({ embedded = false }) {
  const { t, language } = useTranslation();
  const [entityType, setEntityType] = useState('');
  const [productQuery, setProductQuery] = useState('');
  const [watchlistedOnly, setWatchlistedOnly] = useState(false);
  const [showDocuments, setShowDocuments] = useState(false);
  const [graph, setGraph] = useState(EMPTY_GRAPH);
  const [stats, setStats] = useState(EMPTY_STATS);
  const [graphLoading, setGraphLoading] = useState(true);
  const [statsLoading, setStatsLoading] = useState(true);
  const [graphError, setGraphError] = useState('');
  const [statsError, setStatsError] = useState('');
  const [reindexing, setReindexing] = useState(false);
  const [actionError, setActionError] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);
  const [selectedNode, setSelectedNode] = useState(null);
  const [detail, setDetail] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [previewDocument, setPreviewDocument] = useState(null);
  const [documentRead, setDocumentRead] = useState(EMPTY_DOCUMENT_READ);

  const typeOptions = useMemo(() => [
    ['', t('knowledgeGraph.filter.all')],
    ['stock', t('knowledgeGraph.filter.stock')],
    ['hk', t('knowledgeGraph.filter.hk')],
    ['us', t('knowledgeGraph.filter.us')],
    ['fund', t('knowledgeGraph.filter.fund')],
    ['industryConcept', t('knowledgeGraph.filter.industryConcept')],
  ], [t]);

  const formatter = useMemo(
    () => new Intl.NumberFormat(language === 'zh' ? 'zh-CN' : 'en-US'),
    [language],
  );

  const visibleGraph = useMemo(
    () => filterGraphByQuery(graph, productQuery),
    [graph, productQuery],
  );

  useEffect(() => {
    const controller = new AbortController();
    setGraphLoading(true);
    setGraphError('');
    const combinedIndustryFilter = entityType === 'industryConcept';
    knowledgeApi.graph({
      limit: combinedIndustryFilter ? 1000 : 300,
      entityType: combinedIndustryFilter ? '' : entityType,
      watchlisted: watchlistedOnly,
      includeDocs: showDocuments,
    }, { signal: controller.signal })
      .then((payload) => {
        const normalized = normalizeKnowledgeGraph(payload);
        setGraph(combinedIndustryFilter
          ? filterKnowledgeGraphTypes(normalized, ['industry', 'concept'])
          : normalized);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setGraph(EMPTY_GRAPH);
          setGraphError('knowledgeGraph.loadFailed');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setGraphLoading(false);
      });
    return () => controller.abort();
  }, [entityType, refreshKey, showDocuments, watchlistedOnly]);

  useEffect(() => {
    const controller = new AbortController();
    setStatsLoading(true);
    setStatsError('');
    knowledgeApi.stats({ signal: controller.signal })
      .then((payload) => setStats(normalizeKnowledgeStats(payload)))
      .catch(() => {
        if (!controller.signal.aborted) {
          setStats(EMPTY_STATS);
          setStatsError('knowledgeGraph.loadFailed');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setStatsLoading(false);
      });
    return () => controller.abort();
  }, [refreshKey]);

  useEffect(() => {
    if (!selectedNode) {
      setDetail(null);
      setDetailError('');
      setDetailLoading(false);
      return undefined;
    }
    const documentSelected = knowledgeNodeType(selectedNode) === 'doc';
    const id = documentSelected
      ? (selectedNode.doc_id ?? selectedNode.id)
      : (selectedNode.entity_id ?? selectedNode.id);
    if (id == null) return undefined;
    const controller = new AbortController();
    const request = documentSelected
      ? knowledgeApi.doc(id, { signal: controller.signal })
      : knowledgeApi.entity(id, { signal: controller.signal });
    setDetail(null);
    setDetailError('');
    setDetailLoading(true);
    request
      .then(setDetail)
      .catch(() => {
        if (!controller.signal.aborted) {
          setDetailError('knowledgeGraph.detail.loadFailed');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false);
      });
    return () => controller.abort();
  }, [selectedNode]);

  useEffect(() => {
    const path = previewDocument?.path;
    if (!path) {
      setDocumentRead(EMPTY_DOCUMENT_READ);
      return undefined;
    }

    let active = true;
    setDocumentRead({ content: '', error: '', loading: true });
    artifactsApi.read(path)
      .then((payload) => {
        if (!active) return;
        const root = payloadRoot(payload);
        setDocumentRead({
          content: String(root.content ?? ''),
          error: '',
          loading: false,
        });
      })
      .catch(() => {
        if (!active) return;
        setDocumentRead({
          content: '',
          error: 'knowledgeGraph.preview.loadFailed',
          loading: false,
        });
      });
    return () => {
      active = false;
    };
  }, [previewDocument?.path]);

  useEffect(() => {
    if (!previewDocument) return undefined;
    const closeOnEscape = (event) => {
      if (event.key === 'Escape') setPreviewDocument(null);
    };
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [previewDocument]);

  const clearSelection = () => setSelectedNode(null);

  const changeFilter = (setter) => (event) => {
    setter(event.target.type === 'checkbox' ? event.target.checked : event.target.value);
    clearSelection();
  };

  const changeProductQuery = (event) => {
    setProductQuery(event.target.value);
    clearSelection();
  };

  const reindex = async () => {
    if (reindexing) return;
    setReindexing(true);
    setActionError('');
    try {
      await knowledgeApi.reindex();
      setRefreshKey((current) => current + 1);
    } catch {
      setActionError('common.operationFailed');
    } finally {
      setReindexing(false);
    }
  };

  const openDocument = (document) => {
    const item = unwrapItem(document, ['doc', 'document']);
    const path = knowledgeDocumentReadPath(item);
    if (!path) return;
    setDocumentRead({ content: '', error: '', loading: true });
    setPreviewDocument({
      path,
      title: documentTitle(item, t('common.unknown')),
      date: item.doc_date || item.date || '',
    });
  };

  const selectedId = selectedNode
    ? knowledgeNodeId(selectedNode)
    : null;
  const hasSourceGraph = graph.nodes.length > 0;
  const hasGraph = visibleGraph.nodes.length > 0;
  const hasQuery = Boolean(productQuery.trim());
  const searchHasNoMatches = hasQuery && hasSourceGraph && !hasGraph;
  const visibleError = graphError || statsError || actionError;

  const Header = embedded ? 'div' : 'header';
  const content = (
      <div className={embedded ? 'kg-page kg-page-embedded' : 'kg-page page-wrap'}>
        <Header className={embedded ? 'kg-toolbar' : 'kg-header'}>
          {!embedded && <div className="kg-header-copy">
            <h1 className="page-title">{t('knowledgeGraph.title')}</h1>
            <p className="page-sub">{t('knowledgeGraph.subtitle')}</p>
          </div>}
          <div className="kg-stats" aria-label={t('knowledgeGraph.title')}>
            <div>
              <span>{t('knowledgeGraph.stats.documents')}</span>
              <strong>{statsLoading ? '—' : formatter.format(stats.documents)}</strong>
            </div>
            <div>
              <span>{t('knowledgeGraph.stats.entities')}</span>
              <strong>{statsLoading ? '—' : formatter.format(stats.entities)}</strong>
            </div>
            <div>
              <span>{t('knowledgeGraph.stats.relations')}</span>
              <strong>{statsLoading ? '—' : formatter.format(stats.relations)}</strong>
            </div>
          </div>
          <button
            type="button"
            className="btn-primary kg-reindex"
            disabled={reindexing}
            onClick={reindex}
          >
            {reindexing ? t('knowledgeGraph.reindexing') : t('knowledgeGraph.reindex')}
          </button>
        </Header>

        <div className="kg-controls card">
          <label className="kg-type-filter">
            <span>{t('knowledgeGraph.filter.type')}</span>
            <select value={entityType} onChange={changeFilter(setEntityType)}>
              {typeOptions.map(([value, label]) => (
                <option value={value} key={value || 'all'}>{label}</option>
              ))}
            </select>
          </label>
          <input
            type="search"
            className="kg-product-search"
            value={productQuery}
            placeholder={t('knowledgeGraph.filter.searchPlaceholder')}
            aria-label={t('knowledgeGraph.filter.searchPlaceholder')}
            onChange={changeProductQuery}
          />
          <label className="kg-check-filter">
            <input
              type="checkbox"
              checked={watchlistedOnly}
              onChange={changeFilter(setWatchlistedOnly)}
            />
            <span>{t('knowledgeGraph.filter.watchlisted')}</span>
          </label>
          <label className="kg-check-filter">
            <input
              type="checkbox"
              checked={showDocuments}
              onChange={changeFilter(setShowDocuments)}
            />
            <span>{t('knowledgeGraph.filter.showDocuments')}</span>
          </label>
        </div>

        {visibleError && (
          <div className="kg-error" role="alert">
            <span>{t(visibleError)}</span>
            {graphError && (
              <button type="button" onClick={() => setRefreshKey((current) => current + 1)}>
                {t('knowledgeGraph.retry')}
              </button>
            )}
          </div>
        )}

        <div className="kg-workspace">
          <section className="kg-graph card">
            {hasGraph && (
              <KnowledgeGraphCanvas
                nodes={visibleGraph.nodes}
                links={visibleGraph.links}
                selectedId={selectedId}
                onSelectNode={setSelectedNode}
              />
            )}
            {graphLoading && (
              <div className="kg-graph-state" role="status">{t('common.loading')}</div>
            )}
            {!graphLoading && !graphError && !hasGraph && (
              <div className="empty-state kg-empty">
                <div className="empty-title">
                  {t(searchHasNoMatches
                    ? 'knowledgeGraph.search.empty'
                    : 'knowledgeGraph.empty.title')}
                </div>
                <p>
                  {t(searchHasNoMatches
                    ? 'knowledgeGraph.search.emptyHint'
                    : 'knowledgeGraph.empty.hint')}
                </p>
                {!searchHasNoMatches && (
                  <button type="button" className="btn-primary" onClick={reindex} disabled={reindexing}>
                    {reindexing ? t('knowledgeGraph.reindexing') : t('knowledgeGraph.reindex')}
                  </button>
                )}
              </div>
            )}
            {!graphLoading && graphError && !hasGraph && (
              <div className="kg-graph-state is-error">{t(graphError)}</div>
            )}
          </section>

          {selectedNode && (
            <DetailPanel
              selectedNode={selectedNode}
              detail={detail}
              loading={detailLoading}
              error={detailError}
              graphNodes={visibleGraph.nodes}
              onClose={clearSelection}
              onSelectNode={setSelectedNode}
              onOpenDocument={openDocument}
              t={t}
            />
          )}
        </div>
        <DocumentPreviewModal
          preview={previewDocument}
          readState={documentRead}
          onClose={() => setPreviewDocument(null)}
          t={t}
        />
      </div>
  );
  return embedded ? content : (
    <AppShell mainClassName="app-main-knowledge">{content}</AppShell>
  );
}
