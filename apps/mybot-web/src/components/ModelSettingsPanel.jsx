import { useCallback, useEffect, useState } from 'react';
import { mybotsApi } from '../api.js';
import {
  llmSettingsApi, PROVIDER_KINDS, PROVIDER_PRESETS, providerPayload, selectableModels, validateModelForm, validateProviderForm,
} from '../lib/llmSettingsApi.js';
import { modelSettingsText } from '../lib/modelSettingsStrings.js';

const EMPTY_PROVIDER = { name: '', kind: 'openai_compatible', base_url: PROVIDER_PRESETS.openai_compatible, api_key: '' };
const EMPTY_MODEL = { label: '', model_name: '', context_tokens: 65536, max_tokens: 8192, supports_vision: false };

function Feedback({ message, error }) {
  return <span className={`settings-feedback${error ? ' error' : ''}`} role={error ? 'alert' : 'status'}>{message}</span>;
}

function ProviderForm({ text, initial, editing, busy, onCancel, onSubmit }) {
  const [form, setForm] = useState(initial);
  const [error, setError] = useState('');
  const set = (key) => (event) => { setError(''); setForm((prev) => ({ ...prev, [key]: event.target.value })); };
  const changeKind = (event) => {
    const kind = event.target.value;
    setError('');
    setForm((prev) => ({ ...prev, kind, base_url: Object.values(PROVIDER_PRESETS).includes(prev.base_url) || !prev.base_url ? PROVIDER_PRESETS[kind] : prev.base_url }));
  };
  async function submit(event) {
    event.preventDefault();
    const invalid = validateProviderForm(form, { requireKey: !editing });
    if (invalid) { setError(text(invalid)); return; }
    try { await onSubmit(providerPayload(form)); }
    catch (err) { setError(err?.message || text('saveFailed')); }
  }
  return <form className="settings-form settings-card" onSubmit={submit} autoComplete="off">
    <div className="settings-form-grid">
      <label>{text('providerName')}<input value={form.name} maxLength={64} onChange={set('name')} disabled={busy} /></label>
      <label>{text('providerKind')}<select value={form.kind} onChange={changeKind} disabled={busy}>{PROVIDER_KINDS.map((kind) => <option key={kind} value={kind}>{text(`kind_${kind}`)}</option>)}</select></label>
    </div>
    <label>{text('baseUrl')}<input value={form.base_url} maxLength={512} inputMode="url" spellCheck={false} onChange={set('base_url')} disabled={busy} /></label>
    <label>{text('apiKey')}<input type="password" value={form.api_key} maxLength={512} autoComplete="new-password" spellCheck={false} placeholder={editing ? text('apiKeyKeep') : 'sk-…'} onChange={set('api_key')} disabled={busy} /></label>
    <p className="settings-help">{text('securityNote')}</p>
    <div className="settings-inline-actions"><Feedback message={error} error={Boolean(error)} /><span className="settings-model-actions">
      <button type="button" className="settings-button" onClick={onCancel} disabled={busy}>{text('cancel')}</button>
      <button type="submit" className="settings-button" disabled={busy}>{text(busy ? 'saving' : 'create')}</button>
    </span></div>
  </form>;
}

function ModelForm({ text, suggestions, busy, onCancel, onSubmit }) {
  const [form, setForm] = useState(EMPTY_MODEL);
  const [error, setError] = useState('');
  const set = (key, numeric = false) => (event) => { setError(''); setForm((prev) => ({ ...prev, [key]: numeric ? Number(event.target.value) : event.target.value })); };
  const listId = `llm-models-${suggestions.length}`;
  async function submit(event) {
    event.preventDefault();
    const invalid = validateModelForm(form);
    if (invalid) { setError(text(invalid)); return; }
    try { await onSubmit({ ...form, label: form.label.trim(), model_name: form.model_name.trim() }); }
    catch (err) { setError(err?.message || text('saveFailed')); }
  }
  return <form className="settings-form settings-model-form" onSubmit={submit} autoComplete="off">
    <div className="settings-form-grid">
      <label>{text('modelLabel')}<input value={form.label} maxLength={64} onChange={set('label')} disabled={busy} /></label>
      <label>{text('modelName')}<input value={form.model_name} maxLength={128} list={suggestions.length ? listId : undefined} spellCheck={false} onChange={set('model_name')} disabled={busy} /></label>
      <label>{text('contextTokens')}<input type="number" min={4096} max={2000000} step={1024} value={form.context_tokens} onChange={set('context_tokens', true)} disabled={busy} /></label>
      <label>{text('maxTokens')}<input type="number" min={256} max={200000} step={256} value={form.max_tokens} onChange={set('max_tokens', true)} disabled={busy} /></label>
    </div>
    {suggestions.length ? <datalist id={listId}>{suggestions.map((id) => <option key={id} value={id} />)}</datalist> : null}
    <p className="settings-help">{text('modelNameHint')}</p>
    <label className="settings-check"><input type="checkbox" checked={form.supports_vision} disabled={busy}
      onChange={(event) => { setError(''); setForm((prev) => ({ ...prev, supports_vision: event.target.checked })); }} />{text('vision')}</label>
    <p className="settings-help">{text('visionHint')}</p>
    <div className="settings-inline-actions"><Feedback message={error} error={Boolean(error)} /><span className="settings-model-actions">
      <button type="button" className="settings-button" onClick={onCancel} disabled={busy}>{text('cancel')}</button>
      <button type="submit" className="settings-button" disabled={busy}>{text(busy ? 'saving' : 'create')}</button>
    </span></div>
  </form>;
}

function ProviderCard({ text, provider, busy, run, onEdit }) {
  const [status, setStatus] = useState({ message: '', error: false });
  const [suggestions, setSuggestions] = useState([]);
  const [adding, setAdding] = useState(false);
  const [pending, setPending] = useState('');

  async function probe() {
    setPending('probe'); setStatus({ message: text('probing'), error: false });
    try {
      const result = await llmSettingsApi.probeProvider(provider.id);
      if (result.ok) { setSuggestions(result.models || []); setStatus({ message: text('probeOk', { count: (result.models || []).length }), error: false }); }
      else setStatus({ message: text('probeFailed', { error: result.error }), error: true });
    } catch (err) { setStatus({ message: text('probeFailed', { error: err?.message || '' }), error: true }); }
    finally { setPending(''); }
  }

  async function testModel(model) {
    setPending(`test-${model.id}`); setStatus({ message: text('testing'), error: false });
    try {
      const result = await llmSettingsApi.testModel(model.id);
      setStatus(result.ok ? { message: text('testOk', { ms: result.latency_ms }), error: false } : { message: text('testFailed', { error: result.error }), error: true });
    } catch (err) { setStatus({ message: text('testFailed', { error: err?.message || '' }), error: true }); }
    finally { setPending(''); }
  }

  const locked = busy || Boolean(pending);
  return <div className="settings-card settings-provider-card">
    <div className="settings-provider-head">
      <div className="settings-account-identity"><strong>{provider.name}</strong><span>{text(`kind_${provider.kind}`)} · {provider.base_url}</span><span>{provider.has_api_key ? `${text('keySaved')} ${provider.api_key_hint}` : ''}</span></div>
      <span className="settings-model-actions">
        <button type="button" className="settings-button" onClick={probe} disabled={locked}>{text(pending === 'probe' ? 'probing' : 'probe')}</button>
        <button type="button" className="settings-button" onClick={onEdit} disabled={locked}>{text('editProvider')}</button>
        <button type="button" className="settings-text-button" disabled={locked} onClick={() => {
          if (window.confirm(text('confirmDeleteProvider', { name: provider.name }))) run(() => llmSettingsApi.deleteProvider(provider.id));
        }}>{text('remove')}</button>
      </span>
    </div>
    <ul className="settings-model-list">
      {provider.models.map((model) => <li key={model.id} className="settings-row">
        <span>{model.label}{model.supports_vision ? <em className="settings-model-tag"> · {text('vision')}</em> : null}{model.enabled ? null : <em className="settings-model-off"> · {text('disabled')}</em>}<small>{model.model_name} · {model.context_tokens.toLocaleString()} / {model.max_tokens.toLocaleString()}</small></span>
        <span className="settings-model-actions">
          <button type="button" className="settings-button" onClick={() => testModel(model)} disabled={locked || !model.enabled}>{text(pending === `test-${model.id}` ? 'testing' : 'test')}</button>
          <button type="button" className="settings-text-button" disabled={locked} onClick={() => run(() => llmSettingsApi.updateModel(model.id, { supports_vision: !model.supports_vision }))}>{text(model.supports_vision ? 'visionOff' : 'visionOn')}</button>
          <button type="button" className="settings-text-button" disabled={locked} onClick={() => run(() => llmSettingsApi.updateModel(model.id, { enabled: !model.enabled }))}>{text(model.enabled ? 'disable' : 'enable')}</button>
          <button type="button" className="settings-text-button" disabled={locked} onClick={() => {
            if (window.confirm(text('confirmDeleteModel', { name: model.label }))) run(() => llmSettingsApi.deleteModel(model.id));
          }}>{text('remove')}</button>
        </span>
      </li>)}
    </ul>
    {adding
      ? <ModelForm text={text} suggestions={suggestions} busy={busy} onCancel={() => setAdding(false)} onSubmit={async (body) => { await run(() => llmSettingsApi.createModel(provider.id, body), { rethrow: true }); setAdding(false); }} />
      : <div className="settings-inline-actions"><Feedback message={status.message} error={status.error} /><button type="button" className="settings-button" onClick={() => setAdding(true)} disabled={locked}>{text('addModel')}</button></div>}
  </div>;
}

export default function ModelSettingsPanel({ language, onBusyChange }) {
  const text = (key, params) => modelSettingsText(language, key, params);
  const [settings, setSettings] = useState(null);
  const [bots, setBots] = useState([]);
  const [loadError, setLoadError] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState({ message: '', error: false });
  const [editor, setEditor] = useState(null);

  const reload = useCallback(async () => {
    setLoadError(false);
    try {
      const [next, botList] = await Promise.all([llmSettingsApi.get(), mybotsApi.list().catch(() => ({ bots: [] }))]);
      setSettings(next); setBots(botList?.bots || []);
    } catch { setLoadError(true); }
  }, []);

  useEffect(() => { reload(); }, [reload]);
  useEffect(() => { onBusyChange?.(busy); }, [busy, onBusyChange]);

  const run = useCallback(async (action, { rethrow = false } = {}) => {
    setBusy(true); setNotice({ message: '', error: false });
    try { await action(); await reload(); setNotice({ message: text('saved'), error: false }); }
    catch (err) { setNotice({ message: err?.message || text('saveFailed'), error: true }); if (rethrow) throw err; }
    finally { setBusy(false); }
  }, [reload, language]);

  if (!settings) {
    return <section className="settings-section"><p className="settings-notice" role={loadError ? 'alert' : 'status'}>{text(loadError ? 'loadFailed' : 'loading')}</p>
      {loadError ? <p className="settings-retry"><button type="button" onClick={reload}>{text('retry')}</button></p> : null}</section>;
  }

  const options = selectableModels(settings.providers);
  const toId = (value) => (value ? Number(value) : null);
  return <>
    <p className="settings-help settings-model-intro">{text('intro')}</p>
    <section className="settings-section"><h3>{text('defaultModel')}</h3><div className="settings-card settings-rows">
      <label className="settings-row"><span>{text('defaultModel')}<small>{text('defaultModelHint')}</small></span>
        <select aria-label={text('defaultModel')} value={settings.defaultModelId ?? ''} disabled={busy} onChange={(event) => run(() => llmSettingsApi.setDefault(toId(event.target.value)))}>
          <option value="">{text('platformDefault')}</option>{options.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
        </select></label>
      <div className="settings-inline-actions"><Feedback message={notice.message} error={notice.error} /></div>
    </div></section>
    {options.length ? <section className="settings-section"><h3>{text('botModels')}</h3><div className="settings-card settings-rows">
      {bots.length ? bots.map((bot) => <label key={bot.id} className="settings-row"><span>{bot.name}</span>
        <select aria-label={`${text('botModels')} ${bot.name}`} value={settings.bots[bot.id] ?? ''} disabled={busy} onChange={(event) => run(() => llmSettingsApi.setBotModel(bot.id, toId(event.target.value)))}>
          <option value="">{text('followDefault')}</option>{options.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
        </select></label>) : <p className="settings-notice">{text('noBots')}</p>}
      <p className="settings-help">{text('botModelsHint')}</p>
    </div></section> : null}
    <section className="settings-section"><div className="settings-section-heading"><h3>{text('providers')}</h3>
      {editor ? null : <button type="button" className="settings-button" disabled={busy} onClick={() => setEditor({ initial: EMPTY_PROVIDER })}>{text('addProvider')}</button>}</div>
      {editor ? <ProviderForm key={editor.id || 'new'} text={text} initial={editor.initial} editing={Boolean(editor.id)} busy={busy} onCancel={() => setEditor(null)}
        onSubmit={async (body) => {
          await run(() => (editor.id ? llmSettingsApi.updateProvider(editor.id, body) : llmSettingsApi.createProvider(body)), { rethrow: true });
          setEditor(null);
        }} /> : null}
      {settings.providers.length ? settings.providers.map((provider) => <ProviderCard key={provider.id} text={text} provider={provider} busy={busy} run={run}
        onEdit={() => setEditor({ id: provider.id, initial: { name: provider.name, kind: provider.kind, base_url: provider.base_url, api_key: '' } })} />)
        : (editor ? null : <div className="settings-card"><p className="settings-notice">{text('noProviders')}</p></div>)}
    </section>
  </>;
}
