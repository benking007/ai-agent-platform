import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { available, callData, operationKey, operationPath, requestExample } from './api.js';
import { Code, Copy, ErrorNotice, Icon, docLink, pretty } from './components.jsx';

export default function TryIt({
  operations,
  spec,
  memoryKey,
  setMemoryKey,
  loading,
  error,
  retry,
}) {
  const [params, setParams] = useSearchParams();
  const ready = operations.filter(available);
  const selected =
    ready.find((operation) => operationKey(operation) === params.get('operation')) || ready[0];
  const [body, setBody] = useState('{}');
  const [result, setResult] = useState(null);
  const [failure, setFailure] = useState(null);
  const [busy, setBusy] = useState(false);
  const controller = useRef(null);
  useEffect(() => {
    setBody(pretty(selected ? requestExample(selected, spec) : {}));
    setResult(null);
    setFailure(null);
  }, [selected, spec]);
  useEffect(() => () => controller.current?.abort(), []);
  async function send(event) {
    event.preventDefault();
    setFailure(null);
    setResult(null);
    let parameters;
    try {
      parameters = JSON.parse(body);
    } catch {
      setFailure(new Error('请求参数不是有效的 JSON，请检查后重试。'));
      return;
    }
    setBusy(true);
    const current = new AbortController();
    controller.current = current;
    const timer = setTimeout(() => current.abort(), 30000);
    try {
      setResult(await callData(selected, parameters, memoryKey, current.signal));
    } catch (problem) {
      setFailure(
        problem.name === 'AbortError'
          ? new Error('请求已取消或等待超时，请核对调用状态后重试。')
          : problem,
      );
    } finally {
      clearTimeout(timer);
      setBusy(false);
    }
  }
  return (
    <main className="try-page">
      <div className="page-heading">
        <p className="eyebrow">API Playground</p>
        <h1>在线试调</h1>
        <p>使用真实接口验证参数和响应。调用计入你的账号用量。</p>
      </div>
      <ErrorNotice error={error} retry={retry} />
      {loading ? (
        <p className="empty" role="status">
          正在读取接口…
        </p>
      ) : !selected ? (
        <p className="empty">当前没有可试调的接口。</p>
      ) : (
        <div className="try-grid">
          <form className="card try-form" onSubmit={send}>
            <label htmlFor="try-operation">选择接口</label>
            <select
              id="try-operation"
              value={operationKey(selected)}
              disabled={busy}
              onChange={(event) => setParams({ operation: event.target.value })}
            >
              {ready.map((operation) => (
                <option key={operationKey(operation)} value={operationKey(operation)}>
                  {operation.name} · {operation.method}
                </option>
              ))}
            </select>
            <code className="endpoint">
              {selected.method} {operationPath(selected)}
            </code>
            <div className="field-heading">
              <label htmlFor="try-key">API Key</label>
              {memoryKey ? (
                <button className="text-button" type="button" onClick={() => setMemoryKey('')}>
                  清除
                </button>
              ) : (
                <Link to="/console/keys" className="text-link">
                  创建密钥
                </Link>
              )}
            </div>
            <div className="key-with-copy">
              <input
                id="try-key"
                type="password"
                autoComplete="off"
                spellCheck="false"
                placeholder="粘贴你的 API Key"
                value={memoryKey}
                onChange={(event) => setMemoryKey(event.target.value)}
                required
              />
              {memoryKey ? <Copy value={memoryKey} label="复制密钥" /> : null}
            </div>
            <p className="help">密钥仅保留在当前页面内存中。</p>
            <label htmlFor="try-body">
              {selected.method === 'GET' ? '查询参数 · JSON' : '请求体 · JSON'}
            </label>
            <textarea
              id="try-body"
              value={body}
              onChange={(event) => setBody(event.target.value)}
              spellCheck="false"
              rows={12}
              disabled={busy}
            />
            <ErrorNotice error={failure} />
            <div className="try-actions">
              <button className="button primary" disabled={busy || !memoryKey.trim()}>
                {busy ? '请求中…' : '发送请求'}
                <Icon />
              </button>
              {busy ? (
                <button
                  className="button"
                  type="button"
                  onClick={() => controller.current?.abort()}
                >
                  取消
                </button>
              ) : null}
            </div>
            <Link className="text-link" to={docLink(selected)}>
              查看完整接口说明
            </Link>
          </form>
          <div className="try-result">
            <div className="result-heading">
              <h2>响应</h2>
              {result ? (
                <span className={`badge ${result.status < 400 ? 'success' : 'failed'}`}>
                  HTTP {result.status} · {result.duration} ms
                </span>
              ) : null}
            </div>
            {result ? (
              <Code value={pretty(result.body)} title={`业务 code ${result.body?.code ?? '—'}`} />
            ) : (
              <div className="response-empty">
                <Icon />
                <p>发送请求后，在这里查看真实响应。</p>
              </div>
            )}
          </div>
        </div>
      )}
    </main>
  );
}
