import { BotMarkdown } from '../../lib/markdown.jsx';
import { safeHttpUrl } from '../../lib/libraryPresentation.js';
import LibraryGlyph from './LibraryGlyph.jsx';

function saveBlob(blob, filename) {
  if (!blob) return;
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename || 'download';
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function CloseButton({ onClose, label = '关闭' }) {
  return (
    <button type="button" className="reader-chip-btn" aria-label={label} onClick={onClose}>
      ×
    </button>
  );
}

function Shell({ title, onClose, extra, children, className = '' }) {
  return (
    <div className={`reader-shade ${className}`.trim()} role="dialog" aria-modal="true" aria-label={title}>
      <div className="reader-sheet">
        <div className="reader-toolbar">
          <CloseButton onClose={onClose} />
          <strong className="library-viewer-title">{title}</strong>
          <div className="library-viewer-actions">{extra}</div>
        </div>
        {children}
      </div>
    </div>
  );
}

export default function LibraryViewer({ viewer, onClose }) {
  if (!viewer) return null;
  const { mode, item, blobUrl, blob, text, error, loading } = viewer;
  const title = viewer.title || item?.title || '资料';

  if (mode === 'image') {
    return (
      <div className="library-lightbox" role="dialog" aria-modal="true" aria-label={title}>
        <div className="library-lightbox-bar">
          <button type="button" className="library-lightbox-btn" onClick={onClose}>
            关闭
          </button>
          <button
            type="button"
            className="library-lightbox-btn"
            onClick={() => saveBlob(blob, title)}
            disabled={!blob}
          >
            下载
          </button>
        </div>
        {error ? <p className="library-lightbox-error">{error}</p> : null}
        {!blobUrl && !error ? <p className="library-lightbox-error">加载预览…</p> : null}
        {blobUrl ? <img src={blobUrl} alt={title} /> : null}
      </div>
    );
  }

  if (mode === 'web') {
    const src = safeHttpUrl(item?.url);
    return (
      <Shell
        title={title}
        onClose={onClose}
        extra={src ? (
          <a className="library-viewer-link" href={src} target="_blank" rel="noopener noreferrer">
            在新标签打开
          </a>
        ) : null}
      >
        {src ? (
          <iframe
            className="library-web-frame"
            title={title}
            src={src}
            sandbox="allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox"
            referrerPolicy="no-referrer"
          />
        ) : (
          <p className="library-viewer-note">无法打开该链接</p>
        )}
      </Shell>
    );
  }

  if (mode === 'pdf') {
    return (
      <Shell
        title={title}
        onClose={onClose}
        extra={(
          <button type="button" className="library-viewer-link" onClick={() => saveBlob(blob, title)} disabled={!blob}>
            下载
          </button>
        )}
      >
        {error ? <p className="library-viewer-note">{error}</p> : null}
        {blobUrl ? <iframe className="library-pdf-frame" title={title} src={blobUrl} /> : null}
        {!blobUrl && !error ? <p className="library-viewer-note">加载预览…</p> : null}
      </Shell>
    );
  }

  if (mode === 'office' || mode === 'file') {
    return (
      <Shell
        title={title}
        onClose={onClose}
        extra={(
          <button type="button" className="library-viewer-link" onClick={() => saveBlob(blob, title)} disabled={!blob}>
            下载
          </button>
        )}
      >
        <div className="library-office">
          <LibraryGlyph type={viewer.rowType || 'file'} title={title} />
          <h2>{title}</h2>
          <p>
            {mode === 'office'
              ? '浏览器打不开 Word 和 Excel 的版式。下载后用本地软件查看。'
              : '这个文件不能在页面里预览。可以下载后打开。'}
          </p>
          {error ? <p className="error">{error}</p> : null}
          {loading ? <p className="manage-muted">准备下载…</p> : null}
        </div>
      </Shell>
    );
  }

  return (
    <Shell title={title} onClose={onClose}>
      <div className="reader-body library-preview">
        {loading ? <p className="manage-muted">加载预览…</p> : null}
        {error ? <p className="error">{error}</p> : null}
        {!loading && !error && mode === 'markdown' ? <BotMarkdown text={text || ''} /> : null}
        {!loading && !error && mode !== 'markdown' ? (
          <pre className="library-plain">{text || '无法加载预览'}</pre>
        ) : null}
        {!loading && !error && mode === 'markdown' && !text ? (
          <p className="manage-muted">无法加载预览</p>
        ) : null}
      </div>
    </Shell>
  );
}
