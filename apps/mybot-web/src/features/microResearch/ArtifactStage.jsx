import { useCallback, useEffect, useState } from 'react';
import { microAppsApi } from '../../lib/microAppsApi.js';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import MicroIcon from './MicroIcon.jsx';
import MicroSandbox from './MicroSandbox.jsx';

const FILE_ORDER = ['manifest.json', 'index.html'];

function manifestText(manifest) {
  if (typeof manifest === 'string') return manifest;
  if (manifest && typeof manifest === 'object') return JSON.stringify(manifest, null, 2);
  return '';
}

function artifactFiles(runtime) {
  if (!runtime) return [];
  const files = [];
  const manifest = manifestText(runtime.manifest);
  if (manifest) files.push({ name: 'manifest.json', body: manifest });
  if (typeof runtime.html === 'string' && runtime.html) files.push({ name: 'index.html', body: runtime.html });
  return files.sort((a, b) => FILE_ORDER.indexOf(a.name) - FILE_ORDER.indexOf(b.name));
}

export default function ArtifactStage({ appId, runId, generating = false, unavailable = false, copy, draft = null, emptyMessage = '' }) {
  const [runtime, setRuntime] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState('index.html');
  const active = Boolean(appId && runId) && !draft;
  useEffect(() => {
    if (!active) { setRuntime(null); setError(null); return undefined; }
    const controller = new AbortController();
    setRuntime(null); setError(null);
    microAppsApi.candidateRuntime(appId, runId, { signal: controller.signal })
      .then((next) => { if (!controller.signal.aborted) setRuntime(next); })
      .catch((failure) => { if (!controller.signal.aborted) setError(failure); });
    return () => controller.abort();
  }, [active, appId, runId, attempt]);
  const preview = draft || runtime;
  const files = artifactFiles(preview);
  const current = files.find((file) => file.name === selected) || files[0] || null;
  const listed = files.length ? files : FILE_ORDER.map((name) => ({ name, pending: true }));
  const loadData = useCallback((body, options) => microAppsApi.candidateData(appId, runId, body, options), [appId, runId]);
  const fileNote = files.length
    ? (draft ? copy.draftPreviewNote : generating ? copy.artifactsGenerating : copy.artifactsReady)
    : error ? copy.artifactsFailed
      : generating ? copy.artifactsGenerating
        : unavailable ? (emptyMessage || copy.artifactsUnavailable)
          : copy.artifactsEmpty;
  return <section className="micro-artifact-stage" id="micro-artifacts" aria-label={copy.artifacts}>
    <div className="micro-file-pane">
      <header><h3>{copy.artifacts}</h3><p className="micro-help">{fileNote}</p></header>
      <ul className="micro-file-tree">
        {listed.map((file) => <li key={file.name}>
          <button type="button" className={!file.pending && current?.name === file.name ? 'is-selected' : ''} aria-pressed={!file.pending && current?.name === file.name} disabled={Boolean(file.pending)} onClick={() => setSelected(file.name)}>
            <span className="micro-file-name">{file.name}</span>
            {file.pending ? <span className="micro-file-state">{generating ? copy.generating : copy.artifactsPending}</span> : null}
          </button>
        </li>)}
      </ul>
      {current ? <pre className="micro-file-source" tabIndex={0}><code>{current.body}</code></pre> : null}
    </div>
    <section className="micro-candidate-preview" aria-label={copy.candidatePreview}>
      <header>
        <div><h3>{copy.candidatePreview}</h3>{active ? <p className="micro-help">{copy.candidatePrivate}</p> : null}</div>
        <button type="button" className="micro-button" disabled={!active || (!runtime && !error)} onClick={() => setAttempt((value) => value + 1)}>{copy.refresh}</button>
      </header>
      {error && !draft ? <ErrorNotice error={error} onRetry={() => setAttempt((value) => value + 1)} /> : null}
      {!active && !draft && !error ? <div className="micro-preview-placeholder" role="status">
        {generating ? <span className="micro-spinner" /> : <span className="micro-empty-mark"><MicroIcon size={26} /></span>}
        <p>{generating ? copy.previewGenerating : unavailable ? (emptyMessage || copy.previewUnavailableRun) : copy.previewEmpty}</p>
      </div> : null}
      {active && !runtime && !error ? <div className="micro-runtime-loading" role="status"><span className="micro-spinner" />{copy.running}</div> : null}
      {preview ? <MicroSandbox runtime={{ ...preview, title: draft ? copy.draftPreview : preview.title }} loadData={draft ? () => Promise.reject(new Error('draft')) : loadData} copy={copy} /> : null}
    </section>
  </section>;
}
