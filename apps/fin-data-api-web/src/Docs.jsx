import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  DATA_PREFIX,
  available,
  categoryPath,
  directoryEntries,
  groupedOperations,
  curlExample,
  dereference,
  openapiOperation,
  operationKey,
  referenceRequestExample,
  sameExample,
  request,
  requestExample,
  requestSchema,
} from './api.js';
import {
  Code,
  ErrorNotice,
  FieldTable,
  Icon,
  docLink,
  pretty,
  statusLabel,
} from './components.jsx';

export default function Docs({ operations, spec, loading, error, retry }) {
  const params = useParams();
  const navigate = useNavigate();
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState('全部');
  const [onlyReady, setOnlyReady] = useState(false);
  const selected = operations.find((operation) => operationKey(operation) === params.op);
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState(null);
  const [detailAttempt, setDetailAttempt] = useState(0);
  useEffect(() => {
    setDetail(null);
    setDetailError(null);
    if (!selected) return undefined;
    if (!selected.has_detail) {
      setDetail(selected);
      return undefined;
    }
    const controller = new AbortController();
    request(`/catalog/${encodeURIComponent(selected.id)}`, { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setDetail(result);
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setDetailError(failure);
      });
    return () => controller.abort();
  }, [selected, detailAttempt]);
  const directory = directoryEntries(operations);
  const selectedPath = category === '全部' ? [] : category.split(' / ');
  const activeRoot = selectedPath[0] || (selected && categoryPath(selected)[0]);
  const categories = [
    { key: '全部', path: [], label: '全部', count: operations.length },
    ...directory.filter((entry) => entry.path.length === 1 || entry.path[0] === activeRoot),
  ];
  const list = operations.filter(
    (operation) =>
      (category === '全部' ||
        categoryPath(operation).join(' / ') === category ||
        categoryPath(operation)
          .join(' / ')
          .startsWith(category + ' / ')) &&
      (!onlyReady || available(operation)) &&
      `${operation.name} ${operation.path} ${operationKey(operation)}`
        .toLowerCase()
        .includes(search.toLowerCase()),
  );
  return (
    <div className="docs-layout">
      <aside className="docs-sidebar">
        <Link to="/docs" className="sidebar-title">
          API 参考文档
        </Link>
        <label className="search-box">
          <Icon type="search" />
          <input
            aria-label="搜索接口"
            placeholder="搜索名称或路径"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </label>
        <nav aria-label="数据分类">
          {categories.map((item) => (
            <button
              className={category === item.key ? 'active' : ''}
              style={{ '--category-depth': Math.max(0, item.path.length - 1) }}
              key={item.key}
              title={item.key}
              onClick={() => {
                setCategory(item.key);
                if (params.op) navigate('/docs');
              }}
            >
              {item.label}
              <span>{item.count}</span>
            </button>
          ))}
        </nav>
        <a className="download-spec" href="/openapi.json">
          下载 OpenAPI JSON
          <Icon />
        </a>
      </aside>
      <main className="docs-content">
        <ErrorNotice error={error} retry={retry} />
        {loading ? (
          <p role="status" className="empty">
            正在读取接口契约…
          </p>
        ) : selected && !search ? (
          <>
            <ErrorNotice error={detailError} retry={() => setDetailAttempt((value) => value + 1)} />
            {detail ? (
              <OperationDetail operation={detail} spec={spec} />
            ) : !detailError ? (
              <p role="status" className="empty">
                正在读取接口详情…
              </p>
            ) : null}
          </>
        ) : (
          <>
            <div className="page-heading">
              <p className="eyebrow">API Reference</p>
              <h1>{category === '全部' ? '接口文档' : category}</h1>
              <p>按业务场景查阅请求参数、数据字段和调用示例。</p>
            </div>
            <div className="list-toolbar">
              <span>{list.length} 个接口</span>
              <label>
                <input
                  type="checkbox"
                  checked={onlyReady}
                  onChange={(event) => setOnlyReady(event.target.checked)}
                />
                仅看已开放
              </label>
            </div>
            {groupedOperations(list).map((group) => (
              <section className="api-group" key={group.path}>
                <h2>{group.path}</h2>
                <div className="api-list">
                  {group.items.map((operation) => (
                    <Link
                      key={operationKey(operation)}
                      to={docLink(operation)}
                      onClick={() => setSearch('')}
                    >
                      <span className={`method ${operation.method?.toLowerCase()}`}>
                        {operation.method}
                      </span>
                      <span className="api-list-title">
                        <strong>{operation.name}</strong>
                        <code>{operation.path.replace(DATA_PREFIX, '')}</code>
                      </span>
                      <span className={`badge ${available(operation) ? 'success' : ''}`}>
                        {statusLabel(operation)}
                      </span>
                      <Icon />
                    </Link>
                  ))}
                </div>
              </section>
            ))}
            {!list.length && !error ? (
              <p className="empty">没有匹配的接口，请调整搜索条件。</p>
            ) : null}
          </>
        )}
      </main>
    </div>
  );
}

function OperationDetail({ operation, spec }) {
  const contract = openapiOperation(operation, spec);
  const responseSchema =
    operation.responseSchema || contract.responses?.['200']?.content?.['application/json']?.schema;
  const schema = requestSchema(operation, spec);
  const example = requestExample(operation, spec);
  const accepted = new Set(Object.keys(schema.properties || {}));
  const referenceSamples = (operation.requestExamples || [])
    .map((sample) => referenceRequestExample(sample, schema, example))
    .filter((sample) => sample && !sameExample(sample, example));
  return (
    <article className="api-detail">
      <Link className="back-link" to="/docs">
        ← 接口目录
      </Link>
      <div className="detail-tags">
        <span className={`method ${operation.method?.toLowerCase()}`}>{operation.method}</span>
        <span className={`badge ${available(operation) ? 'success' : ''}`}>
          {statusLabel(operation)}
        </span>
        <span>{categoryPath(operation).join(' / ')}</span>
      </div>
      <h1>{operation.name}</h1>
      <p className="lead">{operation.description || '使用本接口获取相应的金融数据。'}</p>
      {Array.isArray(operation.sourceWarnings) && operation.sourceWarnings.length > 0 ? (
        <aside className="help" role="note" aria-label="参考定义说明">
          <p>参考定义说明</p>
          <ul>
            {operation.sourceWarnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </aside>
      ) : null}
      <code className="endpoint">{operation.path}</code>
      <div className="detail-meta">
        <span>
          数据来源 <strong>{operation.source || '以接口契约为准'}</strong>
        </span>
        <span>
          映射版本 <strong>{operation.mappingVersion || operation.mapping_version || '—'}</strong>
        </span>
        <span>
          鉴权 <strong>apiKey</strong>
        </span>
      </div>
      {available(operation) && operation.implementationNote ? (
        <p className="notice">{operation.implementationNote}</p>
      ) : null}
      {available(operation) ? <DataWatermark value={operation.dataReadiness} /> : null}
      {!available(operation) ? (
        <p className="notice">此接口尚未开放调用。开放状态更新后可在本站查看并试调。</p>
      ) : (
        <Link
          className="button primary"
          to={`/try?operation=${encodeURIComponent(operationKey(operation))}`}
        >
          在线试调
          <Icon />
        </Link>
      )}
      <section>
        <h2>请求参数</h2>
        {available(operation) || !operation.requestFields ? (
          <FieldTable schema={schema} spec={spec} example={example} />
        ) : (
          <ReferenceFields fields={operation.requestFields} example={example} accepted={accepted} />
        )}
      </section>
      {available(operation) ? (
        <section>
          <h2>调用示例</h2>
          <Code value={curlExample(operation, example, window.location.origin)} title="cURL" />
        </section>
      ) : null}
      <section>
        <h2>响应字段</h2>
        {available(operation) || !operation.responseFields ? (
          <FieldTable schema={responseSchema} spec={spec} />
        ) : (
          <ReferenceFields fields={operation.responseFields} />
        )}
        {responseSchema ? (
          <details className="schema-details">
            <summary>完整响应 Schema</summary>
            <Code value={pretty(dereference(responseSchema, spec))} title="JSON Schema" />
          </details>
        ) : null}
      </section>
      {available(operation) && operation.referenceRequestSchema ? (
        <section>
          <h2>参考定义</h2>
          <p className="muted">
            以上为当前可调用的参数与返回字段。完整参考定义保留在下方，供核对接口覆盖范围。
          </p>
          <details className="schema-details">
            <summary>参考请求字段</summary>
            <ReferenceFields
              fields={operation.requestFields || []}
              example={example}
              accepted={accepted}
            />
          </details>
          <details className="schema-details">
            <summary>参考响应字段</summary>
            <ReferenceFields fields={operation.responseFields || []} />
          </details>
        </section>
      ) : null}
      {referenceSamples.length ? (
        <details className="schema-details">
          <summary>原文请求示例</summary>
          {referenceSamples.map((sample, index) => (
            <Code key={index} value={pretty(sample)} title="当前契约可接受的字段" />
          ))}
        </details>
      ) : null}
      {operation.responseExamples?.length ? (
        <details className="schema-details">
          <summary>原文响应示例</summary>
          {operation.responseExamples.map((example, index) => (
            <Code
              key={index}
              value={typeof example === 'string' ? example : pretty(example)}
              title="HTTP 200 参考示例"
            />
          ))}
        </details>
      ) : null}
      <section>
        <h2>错误处理</h2>
        <p className="muted">
          请同时检查 HTTP 状态与响应中的业务 code。响应中的 trace_id 可用于定位请求。
        </p>
        {!available(operation) ? (
          <p className="muted">此接口当前返回 HTTP 404，业务码 40401。</p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>HTTP</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(contract.responses || {})
                  .filter(([code]) => code !== '200')
                  .map(([code, data]) => (
                    <tr key={code}>
                      <td>
                        <code>{code}</code>
                      </td>
                      <td>{data.description}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </article>
  );
}

function DataWatermark({ value }) {
  if (!value) return null;
  const stamp = (epoch) => epoch ? new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
  }).format(new Date(epoch * 1000)) : '尚未采集';
  return (
    <section className="card data-watermark" aria-label="数据更新状态">
      <strong>{{ready: '数据已更新', partial: '可用数据已更新', stale: '等待刷新', not_disclosed: '所选范围尚未披露', not_applicable: '所选范围不适用'}[value.status] || '采集准备中'}</strong>
      <p className="help">最近成功更新：{stamp(value.last_success)}</p>
      {value.coverage_start && value.coverage_end ? <p className="help">覆盖区间：{value.coverage_start} 至 {value.coverage_end}</p> : null}
      {Number.isInteger(value.expected_scope_count) ? <p className="help">已核验范围：{value.scope_count || 0} / {value.expected_scope_count}</p> : null}
      {value.scope_states?.not_disclosed ? <p className="help">尚未披露：{value.scope_states.not_disclosed}</p> : null}
      {Number.isInteger(value.universe?.total) ? <p className="help">原始范围：{value.universe.total}；已排除：{value.universe.excluded || 0}；待确认：{value.universe.unknown || 0}</p> : null}
    </section>
  );
}

function ReferenceFields({ fields, example, accepted }) {
  if (!fields.length) return <p className="muted">参考文档未列出请求字段。</p>;
  const sampleFor = (field) => {
    const name = String(field.path || '');
    if (!name || name === '$' || name.includes('.') || name.includes('[')) return '—';
    if (accepted && !accepted.has(name)) return '—';
    if (example && Object.prototype.hasOwnProperty.call(example, name)) {
      const value = example[name];
      return typeof value === 'string' ? value : JSON.stringify(value);
    }
    return '—';
  };
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th>字段</th>
            <th>类型</th>
            <th>必填</th>
            <th>说明与约束</th>
            <th>示例</th>
          </tr>
        </thead>
        <tbody>
          {fields.map((field, index) => (
            <tr key={`${field.path}-${index}`}>
              <td>
                <code>{field.path}</code>
              </td>
              <td>
                <code>{field.type}</code>
              </td>
              <td>{field.required ?? '未标注'}</td>
              <td>
                {field.description}
                {field.constraints && field.constraints !== '—' ? (
                  <span className="field-extra">{field.constraints}</span>
                ) : null}
              </td>
              <td>
                <code>{example || accepted ? sampleFor(field) : (field.example ?? '—')}</code>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
