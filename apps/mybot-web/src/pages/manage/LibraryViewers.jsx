import ErrorNotice from '../../components/ErrorNotice.jsx';
import { useState } from 'react';
import BotPageShareDialog from '../../components/BotPageShareDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { canShareBotLibraryItem } from '../../lib/botPageShares.js';
import { BotMarkdown, PlainTextWithEmails } from '../../lib/markdown.jsx';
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

function CloseButton({ onClose, label }) {
  return (
    <button type="button" className="reader-chip-btn" aria-label={label} onClick={onClose}>
      ×
    </button>
  );
}

function Shell({ title, onClose, extra, children, className = '', closeLabel, document = false }) {
  return (
    <div className={`reader-shade ${className}`.trim()} role="dialog" aria-modal="true" aria-label={title}>
      <div className="reader-sheet">
        <div className="reader-toolbar">
          <CloseButton onClose={onClose} label={closeLabel} />
          {!document ? <strong className="library-viewer-title">{title}</strong> : null}
          <div className="library-viewer-actions">{extra}</div>
        </div>
        {children}
      </div>
    </div>
  );
}

export default function LibraryViewer({ viewer, botId, onClose, onRetry }) {
  const [shareOpen, setShareOpen] = useState(false);
  const { t } = useTranslation();
  if (!viewer) return null;
  const { mode, item, blobUrl, blob, text, error, loading } = viewer;
  const title = viewer.title || item?.title || t('library.item');
  const shareable = canShareBotLibraryItem(botId, item);

  if (mode === 'image') {
    return (
      <div className="library-lightbox" role="dialog" aria-modal="true" aria-label={title}>
        <div className="library-lightbox-bar">
          <button type="button" className="library-lightbox-btn" onClick={onClose}>
            {t('common.close')}
          </button>
          <button
            type="button"
            className="library-lightbox-btn"
            onClick={() => saveBlob(blob, title)}
            disabled={!blob}
          >
            {t('chat.download')}
          </button>
        </div>
        {error ? <ErrorNotice error={error} onRetry={onRetry} pending={loading} /> : null}
        {!blobUrl && !error ? <p className="library-lightbox-error">{t('library.previewLoading')}</p> : null}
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
        closeLabel={t('common.close')}
        extra={src ? (
          <a className="library-viewer-link" href={src} target="_blank" rel="noopener noreferrer">
            {t('library.openTab')}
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
          <p className="library-viewer-note">{t('library.badLink')}</p>
        )}
      </Shell>
    );
  }

  if (mode === 'pdf') {
    return (
      <Shell
        title={title}
        onClose={onClose}
        closeLabel={t('common.close')}
        extra={(
          <button type="button" className="library-viewer-link" onClick={() => saveBlob(blob, title)} disabled={!blob}>
            {t('chat.download')}
          </button>
        )}
      >
        {error ? <ErrorNotice error={error} onRetry={onRetry} pending={loading} /> : null}
        {blobUrl ? <iframe className="library-pdf-frame" title={title} src={blobUrl} /> : null}
        {!blobUrl && !error ? <p className="library-viewer-note">{t('library.previewLoading')}</p> : null}
      </Shell>
    );
  }

  if (mode === 'office' || mode === 'file') {
    return (
      <Shell
        title={title}
        onClose={onClose}
        closeLabel={t('common.close')}
        extra={(
          <button type="button" className="library-viewer-link" onClick={() => saveBlob(blob, title)} disabled={!blob}>
            {t('chat.download')}
          </button>
        )}
      >
        <div className="library-office">
          <LibraryGlyph type={viewer.rowType || 'file'} title={title} />
          <h2>{title}</h2>
          <p>
            {mode === 'office' ? t('library.officeNote') : t('library.fileNote')}
          </p>
          {error ? <ErrorNotice error={error} onRetry={onRetry} pending={loading} /> : null}
          {loading ? <p className="manage-muted">{t('library.preparing')}</p> : null}
        </div>
      </Shell>
    );
  }

  return (
    <>
    <Shell title={title} onClose={onClose} closeLabel={t('common.close')} document extra={shareable ? (
      <button type="button" className="reader-chip-btn library-page-share-button" aria-label={t('chat.share')} title={t('chat.share')} disabled={loading || Boolean(error)} onClick={() => setShareOpen(true)}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <path d="M12 16V4m0 0 4 4m-4-4-4 4M6 14v4a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-4" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
    ) : null}>
      <div className="reader-body library-preview">
        <div className="reader-content">
          <h1 className="reader-doc-title">{title}</h1>
          {loading ? <p className="manage-muted">{t('library.previewLoading')}</p> : null}
          {error ? <ErrorNotice error={error} onRetry={onRetry} pending={loading} /> : null}
          {!loading && !error && mode === 'markdown' ? <BotMarkdown text={text || ''} /> : null}
          {!loading && !error && mode !== 'markdown' ? (
            <pre className="library-plain"><PlainTextWithEmails text={text || t('library.previewFailed')} /></pre>
          ) : null}
          {!loading && !error && mode === 'markdown' && !text ? (
            <p className="manage-muted">{t('library.previewFailed')}</p>
          ) : null}
        </div>
      </div>
    </Shell>
    {shareable ? <BotPageShareDialog open={shareOpen} botId={botId} libraryItemId={item.id} title={title} onClose={() => setShareOpen(false)} /> : null}
    </>
  );
}
