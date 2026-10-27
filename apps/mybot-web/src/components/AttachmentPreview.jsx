import { useEffect, useState } from 'react';
import { BotMarkdown } from '../lib/markdown.jsx';
import {
  attachmentBasename,
  attachmentPreviewKind,
  attachmentTextRender,
  openBlobPreviewUrl,
  readAttachmentText,
} from '../lib/attachmentPreview.js';

export default function AttachmentPreview({ file, name, onClose }) {
  const label = attachmentBasename(name || file?.name);
  const kind = attachmentPreviewKind({ name: label, type: file?.type });
  const [url, setUrl] = useState('');
  const [text, setText] = useState('');
  const [truncated, setTruncated] = useState(false);
  const [error, setError] = useState('');
  const [ready, setReady] = useState(false);

  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  useEffect(() => {
    let cancelled = false;
    let objectUrl = '';
    setReady(false);
    setError('');
    setUrl('');
    setText('');
    setTruncated(false);

    if (kind === 'text') {
      readAttachmentText(file)
        .then((preview) => {
          if (cancelled) return;
          setText(preview.text);
          setTruncated(preview.truncated);
          setReady(true);
        })
        .catch(() => {
          if (!cancelled) setError('预览失败');
        });
      return () => {
        cancelled = true;
      };
    }

    try {
      objectUrl = openBlobPreviewUrl(file);
      setUrl(objectUrl);
      setReady(true);
    } catch {
      if (!cancelled) setError('预览失败');
    }
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file, kind]);

  if (kind === 'image') {
    return (
      <div
        className="composer-preview-lightbox"
        role="dialog"
        aria-modal="true"
        aria-label={`预览${label}`}
        onClick={() => onClose?.()}
      >
        <button
          type="button"
          className="composer-preview-close"
          aria-label="关闭预览"
          onClick={(event) => {
            event.stopPropagation();
            onClose?.();
          }}
        >
          ×
        </button>
        {error ? <p className="composer-preview-status">{error}</p> : null}
        {!error && !url ? <p className="composer-preview-status">正在打开…</p> : null}
        {url ? (
          <img src={url} alt={label} onClick={(event) => event.stopPropagation()} />
        ) : null}
      </div>
    );
  }

  const textRender = attachmentTextRender(label);
  return (
    <div
      className="reader-shade"
      role="dialog"
      aria-modal="true"
      aria-label={`预览${label}`}
      onClick={() => onClose?.()}
    >
      <div className="reader-sheet" onClick={(event) => event.stopPropagation()}>
        <div className="reader-toolbar">
          <button type="button" className="reader-chip-btn" aria-label="关闭预览" onClick={() => onClose?.()}>
            ×
          </button>
        </div>
        <div className="reader-body">
          <h1 className="reader-doc-title">{label}</h1>
          {error ? <p className="error">{error}</p> : null}
          {!ready && !error ? <p className="composer-preview-note">正在打开…</p> : null}
          {kind === 'text' && ready && text && textRender === 'markdown' ? <BotMarkdown text={text} /> : null}
          {kind === 'text' && ready && text && textRender !== 'markdown' ? (
            <pre className="composer-preview-pre">{text}</pre>
          ) : null}
          {kind === 'text' && ready && !text ? <p className="composer-preview-note">文件是空的</p> : null}
          {kind === 'pdf' && url ? (
            <iframe className="composer-preview-frame" src={url} title={label} />
          ) : null}
          {kind === 'binary' && url ? (
            <>
              <p className="composer-preview-note">这个文件不能在对话里直接打开。</p>
              <a className="composer-preview-download" href={url} download={label}>
                {`下载 ${label}`}
              </a>
            </>
          ) : null}
          {truncated ? <p className="composer-preview-note">只显示前 8000 字</p> : null}
        </div>
      </div>
    </div>
  );
}
