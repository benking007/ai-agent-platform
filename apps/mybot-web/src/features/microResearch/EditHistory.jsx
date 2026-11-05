import { useEffect, useRef, useState } from 'react';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { microAppsApi } from '../../lib/microAppsApi.js';
import { formatUserTime } from '../../lib/shareTime.js';
import ErrorNotice from '../../components/ErrorNotice.jsx';

const PAGE_SIZE = 5;

function HistoryEntry({ entry, copy, language, publishedVersion, onPreview, onRestore, busy }) {
  const savedAt = formatUserTime(entry.saved_at, { language });
  return <li className="micro-history-entry">
    <header>
      <strong>{copy.version} {entry.version}</strong>
      <span>{copy.historyKind[entry.kind] || copy.historyKind.continue}</span>
      {(publishedVersion == null ? entry.is_published : publishedVersion === entry.version) && <span className="micro-evidence-status is-passed">{copy.published}</span>}
      {savedAt ? <time dateTime={entry.saved_at}>{savedAt}</time> : null}
    </header>
    {entry.summary ? <p className="micro-history-summary">{entry.summary}</p> : null}
    {entry.changed_files?.length ? <p className="micro-history-files">
      <span>{copy.historyFiles}</span> {entry.changed_files.map((file) => <code key={file}>{file}</code>)}
    </p> : null}
    {entry.instruction ? <details className="micro-history-instruction">
      <summary>{copy.historyPrompt}</summary>
      <p>{entry.instruction}</p>
    </details> : null}
    {(onPreview || onRestore) && <div className="micro-history-actions">
      {onPreview && <button type="button" className="micro-text-button" disabled={busy} onClick={() => onPreview(entry.version)}>{copy.previewVersion}</button>}
      {onRestore && publishedVersion !== entry.version && <button type="button" className="micro-text-button" disabled={busy} onClick={() => onRestore(entry.version)}>{copy.restoreVersion}</button>}
    </div>}
  </li>;
}

export default function EditHistory({ id, copy, publishedVersion, onPreview, onRestore }) {
  const { language } = useTranslation();
  const [page, setPage] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [restoreVersion, setRestoreVersion] = useState(null);
  const [restoring, setRestoring] = useState(false);
  const [restoreError, setRestoreError] = useState(null);
  const restoreLock = useRef(false);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);

  async function load() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError(false);
    try {
      const result = await microAppsApi.history(id, {
        beforeVersion: page?.nextBeforeVersion, limit: PAGE_SIZE, signal: controller.signal,
      });
      if (!controller.signal.aborted) setPage({
        entries: [...(page?.entries || []), ...result.items],
        nextBeforeVersion: result.next_before_version,
      });
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  async function restore() {
    if (restoreLock.current || restoreVersion == null) return;
    restoreLock.current = true; setRestoring(true); setRestoreError(null);
    try { await onRestore(restoreVersion); setRestoreVersion(null); }
    catch (failure) { setRestoreError(failure); }
    finally { restoreLock.current = false; setRestoring(false); }
  }

  return <details className="micro-history" onToggle={(event) => {
    if (event.currentTarget.open && !page && !error) void load();
  }}>
    <summary>{copy.history}</summary>
    {page?.entries.length ? <ol className="micro-history-entries">
      {page.entries.map((entry) => <HistoryEntry key={entry.version} entry={entry} copy={copy} language={language} publishedVersion={publishedVersion} onPreview={onPreview} onRestore={onRestore ? (version) => { setRestoreVersion(version); setRestoreError(null); } : undefined} busy={restoring} />)}
    </ol> : null}
    {page && !page.entries.length ? <p className="micro-help">{copy.historyEmpty}</p> : null}
    {loading ? <p className="micro-help" role="status">{copy.historyLoading}</p> : null}
    {error ? <p className="micro-help" role="alert">{copy.historyError}</p> : null}
    {error || page?.nextBeforeVersion != null ? <button type="button" className="micro-text-button" onClick={load} disabled={loading}>
      {error ? copy.retry : copy.historyMore}
    </button> : null}
    {restoreVersion != null && <div className="micro-inline-confirm" role="alert"><p>{copy.restoreConfirm.replace('{version}', String(restoreVersion))}</p><p className="micro-help">{copy.restoreHint}</p><div className="micro-button-row"><button type="button" className="micro-button" disabled={restoring} onClick={() => setRestoreVersion(null)}>{copy.cancel}</button><button type="button" className="micro-button primary" disabled={restoring} onClick={restore}>{restoring ? copy.publishing : copy.confirmRestore}</button></div></div>}
    {restoreError && <ErrorNotice error={restoreError} onDismiss={() => setRestoreError(null)} />}
  </details>;
}
