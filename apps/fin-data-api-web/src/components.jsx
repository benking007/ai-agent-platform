import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  DATA_PREFIX,
  available,
  categoryPath,
  dereference,
  operationKey,
  schemaType,
  schemaFields,
} from './api.js';

export const statusLabel = (operation) => (available(operation) ? '已开放' : '待开放');
export const pretty = (value) => JSON.stringify(value, null, 2);
export const date = (value) =>
  value
    ? new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai',
        dateStyle: 'medium',
        timeStyle: 'short',
      }).format(new Date(value))
    : '—';
export const docLink = (operation) =>
  `/docs/${encodeURIComponent(categoryPath(operation)[0] || 'data')}/${encodeURIComponent(operationKey(operation))}`;

export function Icon({ type = 'arrow', ...props }) {
  const paths = {
    arrow: 'M7 17 17 7M7 7h10v10',
    copy: 'M9 9h11v11H9zM15 9V4H4v11h5',
    close: 'm6 6 12 12M6 18 18 6',
    search: 'm16 16 5 5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0',
    key: 'M14 8a6 6 0 1 1-6 6l-6 6H0v-4l6-6a6 6 0 0 1 8-2ZM16 6h.01',
    menu: 'M4 6h16M4 12h16M4 18h16',
  };
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d={paths[type] || paths.arrow} />
    </svg>
  );
}

export function ErrorNotice({ error, retry }) {
  if (!error) return null;
  return (
    <div className="notice error" role="alert">
      <p>{error.message || String(error)}</p>
      {retry ? (
        <button className="text-button" onClick={retry}>
          重新加载
        </button>
      ) : null}
    </div>
  );
}

export function Copy({ value, label = '复制' }) {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    setCopied(false);
    setError('');
  }, [value]);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setError('');
    } catch {
      setError('复制未完成，请手动选择文本复制。');
    }
  }
  return (
    <span className="copy-control">
      <button className="button small" type="button" onClick={copy}>
        <Icon type="copy" />
        {copied ? '已复制' : label}
      </button>
      {error ? <span role="status">{error}</span> : null}
    </span>
  );
}

export function Modal({ title, children, onClose }) {
  const dialog = useRef(null);
  useEffect(() => {
    const element = dialog.current;
    const previous = document.activeElement;
    element.showModal();
    return () => {
      element.close();
      previous?.focus();
    };
  }, []);
  return (
    <dialog
      className="modal"
      ref={dialog}
      aria-labelledby="modal-title"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="modal-header">
        <h2 id="modal-title">{title}</h2>
        <button className="icon-button" aria-label="关闭" onClick={onClose}>
          <Icon type="close" />
        </button>
      </div>
      {children}
    </dialog>
  );
}

export function Code({ value, title, copy = true }) {
  return (
    <div className="code-block">
      {title || copy ? (
        <div className="code-heading">
          <span>{title || '示例'}</span>
          {copy ? <Copy value={value} /> : null}
        </div>
      ) : null}
      <pre>
        <code>{value}</code>
      </pre>
    </div>
  );
}

export function FieldTable({ schema, spec }) {
  const object = dereference(schema, spec);
  const fields = schemaFields(schema, spec);
  if (!fields.length)
    return <p className="muted">{object.description || '字段结构以接口的 OpenAPI 契约为准。'}</p>;
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th>字段</th>
            <th>类型</th>
            <th>必填</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {fields.map(({ name, schema: field, required }) => {
            return (
              <tr key={name}>
                <td>
                  <code>{name}</code>
                </td>
                <td>
                  <code>{schemaType(field, spec)}</code>
                </td>
                <td>{required ? '是' : '否'}</td>
                <td>
                  {field.description || '—'}
                  {field.enum ? (
                    <span className="field-extra">可选值 {field.enum.join('、')}</span>
                  ) : null}
                  {field.default !== undefined ? (
                    <span className="field-extra">默认 {JSON.stringify(field.default)}</span>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function OperationCard({ operation }) {
  return (
    <Link to={docLink(operation)} className="operation-card">
      <div className="operation-top">
        <span className={`method ${operation.method?.toLowerCase()}`}>{operation.method}</span>
        <span className={`badge ${available(operation) ? 'success' : ''}`}>
          {statusLabel(operation)}
        </span>
      </div>
      <h3>{operation.name}</h3>
      <code className="path">{operation.path.replace(DATA_PREFIX, '')}</code>
      <p>{operation.description || operation.category}</p>
      <span className="card-footer">
        {operation.source || operation.category}
        <Icon />
      </span>
    </Link>
  );
}
