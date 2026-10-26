import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import {
  modelsApi,
  readCachedUser,
  userApi,
} from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

const THINKING_LEVELS = ['low', 'medium', 'high', 'off'];

function emptyModel() {
  return {
    id: null,
    key: '',
    name: '',
    backend: '',
    provider: '',
    base_url: '',
    api_key: '',
    api_key_masked: '',
    timeout_sec: 60,
    max_tokens: '',
    temperature: '',
    top_p: '',
    seed: '',
    extra_config: '{}',
    price_per_1k_input: 0,
    price_per_1k_output: 0,
    thinking_level: 'off',
    step_reflect: false,
    enabled: true,
    sort_order: 0,
    is_default: false,
  };
}

function numberValue(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function optionalFormNumber(value) {
  if (value === '' || value == null) return '';
  const number = Number(value);
  return Number.isFinite(number) ? number : '';
}

function optionalPayloadNumber(value) {
  if (value === '' || value == null) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function normalizeModel(item = {}) {
  return {
    ...item,
    id: item.id ?? item.key,
    key: String(item.key ?? ''),
    name: String(item.name ?? item.key ?? ''),
    backend: String(item.backend ?? ''),
    provider: String(item.provider ?? ''),
    base_url: String(item.base_url ?? ''),
    api_key_masked: String(item.api_key_masked ?? ''),
    api_key: '',
    timeout_sec: numberValue(item.timeout_sec, 60),
    max_tokens: optionalFormNumber(item.max_tokens),
    temperature: optionalFormNumber(item.temperature),
    top_p: optionalFormNumber(item.top_p),
    seed: optionalFormNumber(item.seed),
    extra_config: String(item.extra_config ?? '{}'),
    price_per_1k_input: numberValue(item.price_per_1k_input),
    price_per_1k_output: numberValue(item.price_per_1k_output),
    thinking_level: THINKING_LEVELS.includes(item.thinking_level) ? item.thinking_level : 'off',
    step_reflect: Boolean(item.step_reflect),
    enabled: item.enabled !== false && item.enabled !== 0 && item.enabled !== '0',
    sort_order: numberValue(item.sort_order),
    is_default: Boolean(item.is_default),
  };
}

function modelsFromResponse(payload, translateLabel) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) throw new Error(translateLabel ? translateLabel('admin.modelResponseInvalid') : '模型响应格式无效');
  return items.map(normalizeModel);
}

function sortModels(items) {
  return [...items].sort((left, right) => (
    numberValue(left.sort_order) - numberValue(right.sort_order)
    || String(left.key || left.id).localeCompare(String(right.key || right.id))
  ));
}

function buildModelPayload(form) {
  const payload = {
    key: form.key.trim(),
    name: form.name.trim(),
    backend: form.backend.trim(),
    provider: form.provider.trim(),
    base_url: form.base_url.trim(),
    timeout_sec: numberValue(form.timeout_sec, 60),
    max_tokens: optionalPayloadNumber(form.max_tokens),
    temperature: optionalPayloadNumber(form.temperature),
    top_p: optionalPayloadNumber(form.top_p),
    seed: optionalPayloadNumber(form.seed),
    extra_config: form.extra_config.trim() || '{}',
    price_per_1k_input: numberValue(form.price_per_1k_input),
    price_per_1k_output: numberValue(form.price_per_1k_output),
    thinking_level: THINKING_LEVELS.includes(form.thinking_level) ? form.thinking_level : 'off',
    step_reflect: Boolean(form.step_reflect),
    enabled: Boolean(form.enabled),
    sort_order: numberValue(form.sort_order),
    is_default: Boolean(form.is_default),
  };
  const apiKey = String(form.api_key ?? '').trim();
  if (apiKey) payload.api_key = apiKey;
  return payload;
}

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function formatPrice(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return number.toFixed(6).replace(/0+$/, '').replace(/\.$/, '') || '0';
}

function formatNumber(value) {
  if (value === '' || value == null) return '—';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  return String(number);
}

function StatusBadge({ enabled }) {
  const { t } = useTranslation();
  return (
    <span className={`admin-badge ${enabled ? 'is-success' : 'is-muted'}`}>
      {enabled ? t('settings.enabled') : t('settings.disabled')}
    </span>
  );
}

function AdminSwitch({ checked, onChange, disabled, label }) {
  return (
    <label className={`admin-switch${disabled ? ' is-disabled' : ''}`}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        aria-label={label}
        onChange={onChange}
      />
      <span className="admin-switch-track" aria-hidden="true" />
    </label>
  );
}

function ModelRow({ model, busy, onEdit, onToggle, onDelete }) {
  const { t } = useTranslation();
  return (
    <tr>
      <td><code className="admin-code">{model.key || '—'}</code></td>
      <td>
        <div className="admin-primary-cell">{model.name || t('admin.noModelName')}</div>
        <div className="admin-secondary-cell">{model.provider || t('admin.providerUnset')}</div>
      </td>
      <td>
        <div>{model.backend || '—'}</div>
        <div className="admin-secondary-cell">{model.provider || '—'}</div>
      </td>
      <td>
        <code className="admin-code" title={model.base_url || ''}>{model.base_url || '—'}</code>
      </td>
      <td>
        <div className="admin-number-cell">{formatNumber(model.timeout_sec)}s</div>
        <div className="admin-badge-row admin-row-note">
          <span className={`admin-badge ${model.api_key_masked ? 'is-success' : 'is-muted'}`}>
            {model.api_key_masked ? t('admin.configured') : t('admin.notConfigured')}
          </span>
        </div>
        {model.api_key_masked && <div className="admin-secondary-cell">{model.api_key_masked}</div>}
      </td>
      <td>
        <div className="admin-number-cell">max {formatNumber(model.max_tokens)}</div>
        <div className="admin-secondary-cell">temp {formatNumber(model.temperature)}</div>
        <div className="admin-secondary-cell">top_p {formatNumber(model.top_p)}</div>
        <div className="admin-secondary-cell">seed {formatNumber(model.seed)}</div>
      </td>
      <td><span className="admin-code">{model.thinking_level}</span></td>
      <td className="admin-number-cell">{formatPrice(model.price_per_1k_input)}</td>
      <td className="admin-number-cell">{formatPrice(model.price_per_1k_output)}</td>
      <td>
        <div className="admin-badge-row">
          <StatusBadge enabled={model.enabled} />
          {model.is_default && <span className="admin-badge is-default">{t('admin.defaultBadge')}</span>}
        </div>
        {model.step_reflect && <div className="admin-secondary-cell admin-row-note">step reflect</div>}
      </td>
      <td className="admin-number-cell">{model.sort_order}</td>
      <td>
        <div className="admin-row-actions">
          <button type="button" className="btn-secondary admin-small-btn" disabled={busy} onClick={() => onEdit(model)}>
            {t('common.edit')}
          </button>
          <button type="button" className="btn-ghost admin-small-btn" disabled={busy} onClick={() => onToggle(model)}>
            {model.enabled ? t('common.disable') : t('common.enable')}
          </button>
          <button type="button" className="btn-danger admin-small-btn" disabled={busy} onClick={() => onDelete(model)}>
            {t('common.delete')}
          </button>
        </div>
      </td>
    </tr>
  );
}

function ModelForm({ form, setForm, saving, error, onSubmit, onCancel }) {
  const { t } = useTranslation();
  const setField = (field, value) => {
    setForm((current) => ({ ...current, [field]: value }));
  };

  return (
    <form className="admin-form" onSubmit={onSubmit}>
      <div className="admin-form-head">
        <div>
          <p className="admin-kicker">{form.id == null ? t('admin.newModelKicker') : t('admin.editModelKicker')}</p>
          <h2>{form.id == null ? t('admin.newModel') : t('admin.editModel')}</h2>
        </div>
        <button type="button" className="btn-ghost" onClick={onCancel}>{t('common.close')}</button>
      </div>

      {error && <div className="auth-error admin-form-error">{error}</div>}

      <div className="admin-form-grid">
        <label className="field-block">
          <span className="field-label">key</span>
          <input
            className="input"
            value={form.key}
            required
            placeholder={t('admin.modelKeyPlaceholder')}
            onChange={(event) => setField('key', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">name</span>
          <input
            className="input"
            value={form.name}
            required
            placeholder={t('admin.modelNamePlaceholder')}
            onChange={(event) => setField('name', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">backend</span>
          <input
            className="input"
            value={form.backend}
            required
            placeholder={t('admin.backendPlaceholder')}
            onChange={(event) => setField('backend', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">provider</span>
          <input
            className="input"
            value={form.provider}
            required
            placeholder={t('admin.providerPlaceholder')}
            onChange={(event) => setField('provider', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">base_url</span>
          <input
            className="input"
            type="text"
            maxLength={512}
            value={form.base_url}
            placeholder="https://api.deepseek.com/v1"
            onChange={(event) => setField('base_url', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">api_key</span>
          <input
            className="input"
            type="password"
            maxLength={512}
            autoComplete="new-password"
            value={form.api_key}
            placeholder={form.id == null ? t('admin.apiKeyOptional') : t('admin.keepUnchanged')}
            onChange={(event) => setField('api_key', event.target.value)}
          />
          {form.id != null && (
            <small className="admin-secondary-cell">
              {form.api_key_masked
                ? t('admin.configuredKeepHint', { value: form.api_key_masked })
                : t('admin.notConfiguredFillHint')}
            </small>
          )}
        </label>
        <label className="field-block">
          <span className="field-label">timeout_sec</span>
          <input
            className="input"
            type="number"
            min="1"
            max="600"
            step="1"
            value={form.timeout_sec}
            onChange={(event) => setField('timeout_sec', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">max_tokens</span>
          <input
            className="input"
            type="number"
            min="1"
            max="1000000"
            step="1"
            value={form.max_tokens}
            placeholder={t('common.optional')}
            onChange={(event) => setField('max_tokens', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">temperature</span>
          <input
            className="input"
            type="number"
            min="0"
            max="2"
            step="0.1"
            value={form.temperature}
            placeholder={t('common.optional')}
            onChange={(event) => setField('temperature', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">top_p</span>
          <input
            className="input"
            type="number"
            min="0"
            max="1"
            step="0.05"
            value={form.top_p}
            placeholder={t('common.optional')}
            onChange={(event) => setField('top_p', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">seed</span>
          <input
            className="input"
            type="number"
            min="-1"
            max="4294967295"
            step="1"
            value={form.seed}
            placeholder={t('common.optional')}
            onChange={(event) => setField('seed', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">extra_config</span>
          <textarea
            className="input input-area"
            rows="4"
            maxLength={4096}
            value={form.extra_config}
            placeholder="{}"
            onChange={(event) => setField('extra_config', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">price_per_1k_input</span>
          <input
            className="input"
            type="number"
            min="0"
            step="0.000001"
            value={form.price_per_1k_input}
            onChange={(event) => setField('price_per_1k_input', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">price_per_1k_output</span>
          <input
            className="input"
            type="number"
            min="0"
            step="0.000001"
            value={form.price_per_1k_output}
            onChange={(event) => setField('price_per_1k_output', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">thinking_level</span>
          <select
            className="input"
            value={form.thinking_level}
            onChange={(event) => setField('thinking_level', event.target.value)}
          >
            {THINKING_LEVELS.map((level) => <option key={level} value={level}>{level}</option>)}
          </select>
        </label>
        <label className="field-block">
          <span className="field-label">sort_order</span>
          <input
            className="input"
            type="number"
            step="1"
            value={form.sort_order}
            onChange={(event) => setField('sort_order', event.target.value)}
          />
        </label>
      </div>

      <div className="admin-toggle-grid">
        <div className="admin-toggle-field">
          <div>
            <strong>step_reflect</strong>
            <small>{t('admin.stepReflectHint')}</small>
          </div>
          <AdminSwitch
            checked={form.step_reflect}
            label="step_reflect"
            onChange={(event) => setField('step_reflect', event.target.checked)}
          />
        </div>
        <div className="admin-toggle-field">
          <div>
            <strong>enabled</strong>
            <small>{t('admin.enabledModelHint')}</small>
          </div>
          <AdminSwitch
            checked={form.enabled}
            label="enabled"
            onChange={(event) => setField('enabled', event.target.checked)}
          />
        </div>
        <div className="admin-toggle-field">
          <div>
            <strong>is_default</strong>
            <small>{t('admin.defaultModelHint')}</small>
          </div>
          <AdminSwitch
            checked={form.is_default}
            label="is_default"
            onChange={(event) => setField('is_default', event.target.checked)}
          />
        </div>
      </div>

      <div className="admin-form-actions">
        <button type="button" className="btn-secondary" onClick={onCancel}>{t('common.cancel')}</button>
        <button type="submit" className="btn-primary" disabled={saving}>
          {saving ? t('common.saving') : t('admin.saveModel')}
        </button>
      </div>
    </form>
  );
}

export default function ModelsAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [models, setModels] = useState([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [form, setForm] = useState(null);
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [notice, setNotice] = useState('');

  const loadModels = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const data = await modelsApi.list();
      setModels(sortModels(modelsFromResponse(data, t)));
    } catch (error) {
      setListError(error.message || t('admin.modelsLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user');
        setRole(nextRole);
        setRoleError('');
      })
      .catch((error) => {
        if (cancelled) return;
        setRole(storedRole || 'user');
        setRoleError(error.message || t('admin.roleRefreshFailed'));
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadModels();
  }, [loadModels, role, roleLoading]);

  const startNew = () => {
    setFormError('');
    setNotice('');
    setForm(emptyModel());
  };

  const startEdit = (model) => {
    setFormError('');
    setNotice('');
    setForm(normalizeModel(model));
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!form) return;
    const payload = buildModelPayload(form);
    if (!payload.key || !payload.name || !payload.backend || !payload.provider) {
      setFormError(t('admin.modelRequired'));
      return;
    }

    setSaving(true);
    setFormError('');
    setNotice('');
    try {
      if (form.id == null) {
        await modelsApi.create(payload);
        setNotice(t('admin.modelCreated'));
      } else {
        await modelsApi.update(form.id, payload);
        setNotice(t('admin.modelSaved'));
      }
      await loadModels();
      setForm(null);
    } catch (error) {
      setFormError(error.message || t('admin.modelSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (model) => {
    setBusyId(`toggle-${model.id}`);
    setListError('');
    try {
      await modelsApi.update(model.id, {
        ...buildModelPayload(model),
        enabled: !model.enabled,
      });
      await loadModels();
      setNotice(model.enabled ? t('admin.modelDisabled') : t('admin.modelEnabled'));
    } catch (error) {
      setListError(error.message || t('admin.modelToggleFailed'));
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (model) => {
    if (!window.confirm(t('admin.deleteModelConfirm', { name: model.name || model.key }))) return;
    setBusyId(`delete-${model.id}`);
    setListError('');
    try {
      await modelsApi.remove(model.id);
      if (form?.id === model.id) setForm(null);
      setNotice(t('admin.modelDeleted'));
      await loadModels();
    } catch (error) {
      setListError(error.message || t('admin.modelDeleteFailed'));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.modelAccessDenied')}</h1>
            <p>{t('admin.modelAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">MODEL CATALOG</p>
                <h1 className="page-title">{t('admin.models')}</h1>
                <p className="page-sub">{t('admin.modelsSubtitle')}</p>
                <p className="page-sub"><Link to="/admin/mybot-models">{t('admin.mybotModelsLink')}</Link></p>
              </div>
              <button type="button" className="btn-primary" onClick={startNew}>{t('admin.newModel')}</button>
            </header>

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <div className="admin-layout">
              <section className="admin-panel admin-list-panel" aria-label={t('admin.modelList')}>
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.modelList')}</h2>
                    <p>{t('admin.modelListHint')}</p>
                  </div>
                  <span className="admin-count">{t('admin.modelCount', { count: models.length })}</span>
                </div>
                {loading ? (
                  <div className="admin-state">{t('admin.modelsLoading')}</div>
                ) : models.length === 0 ? (
                  <div className="admin-empty">{t('admin.noModels')}</div>
                ) : (
                  <div className="admin-table-wrap">
                    <table className="admin-table model-admin-table">
                      <thead>
                        <tr>
                          <th>key</th>
                          <th>{t('admin.nameProvider')}</th>
                          <th>backend</th>
                          <th>base_url</th>
                          <th>{t('admin.connectionKey')}</th>
                          <th>{t('admin.generationParams')}</th>
                          <th>thinking</th>
                          <th>{t('admin.inputPrice')}</th>
                          <th>{t('admin.outputPrice')}</th>
                          <th>{t('admin.status')}</th>
                          <th>sort</th>
                          <th>{t('common.actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {models.map((model) => (
                          <ModelRow
                            key={model.id}
                            model={model}
                            busy={busyId != null}
                            onEdit={startEdit}
                            onToggle={handleToggle}
                            onDelete={handleDelete}
                          />
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <aside className="admin-panel admin-editor-panel">
                {form ? (
                  <ModelForm
                    form={form}
                    setForm={setForm}
                    saving={saving}
                    error={formError}
                    onSubmit={handleSubmit}
                    onCancel={() => setForm(null)}
                  />
                ) : (
                  <div className="admin-editor-empty">
                    <h2>{t('admin.editModel')}</h2>
                    <p>{t('admin.modelEditorEmptyHint')}</p>
                    <button type="button" className="btn-secondary" onClick={startNew}>{t('admin.newModel')}</button>
                  </div>
                )}
              </aside>
            </div>
          </>
        )}
      </div>
    </AppShell>
  );
}
