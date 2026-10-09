import { useCallback, useEffect, useMemo, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import { PromptPreview } from '../components/CommandBar.jsx';
import { templatesApi, userApi } from '../api/client.js';
import {
  TEMPLATE_CATEGORIES,
  VAR_DEFAULTS,
  normalizeTemplate,
  splitPromptParts,
  templateVarDefaults,
} from '../data/templates.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/templates.css';

const DEFAULT_SCHEDULE = {
  planType: 'repeat',
  freq: 'daily',
  time: '09:30',
};

function emptyForm() {
  return {
    id: null,
    key: '',
    task_type: '',
    title: '',
    desc: '',
    prompt: '',
    category: TEMPLATE_CATEGORIES[0].key,
    schedule: { ...DEFAULT_SCHEDULE },
    enabled: true,
    sort_order: 0,
    var_defaults: {},
  };
}

function templateToForm(template) {
  const item = normalizeTemplate(template);
  const category = TEMPLATE_CATEGORIES.some(({ key }) => key === item.category)
    ? item.category
    : TEMPLATE_CATEGORIES[0].key;
  return {
    id: item.id ?? null,
    key: item.key || '',
    task_type: item.task_type || '',
    title: item.title || '',
    desc: item.desc || '',
    prompt: item.prompt || '',
    category,
    schedule: { ...DEFAULT_SCHEDULE, ...(item.schedule || {}) },
    enabled: item.enabled !== false,
    sort_order: item.sort_order || 0,
    var_defaults: item.var_defaults && typeof item.var_defaults === 'object'
      ? { ...item.var_defaults }
      : {},
  };
}

function variableKeys(prompt = '') {
  return [...new Set(
    splitPromptParts(prompt)
      .filter((part) => part.type === 'var')
      .map((part) => part.key),
  )];
}

function buildTemplatePayload(form) {
  const keys = variableKeys(form.prompt);
  const varDefaults = Object.fromEntries(keys.map((key) => [
    key,
    form.var_defaults?.[key] ?? VAR_DEFAULTS[key] ?? '',
  ]));
  const sortOrder = Number(form.sort_order);

  return {
    key: form.key.trim(),
    task_type: form.task_type.trim() || form.key.trim(),
    title: form.title.trim(),
    desc: form.desc.trim(),
    prompt: form.prompt,
    category: form.category,
    var_defaults: varDefaults,
    schedule: {
      planType: form.schedule?.planType || '',
      freq: form.schedule?.freq || '',
      time: form.schedule?.time || '',
    },
    enabled: Boolean(form.enabled),
    sort_order: Number.isFinite(sortOrder) ? sortOrder : 0,
  };
}

function readStoredRole() {
  try {
    const raw = localStorage.getItem('myfund_user');
    const user = raw ? JSON.parse(raw) : null;
    return user?.role === 'admin' || user?.role === 'user' ? user.role : null;
  } catch {
    return null;
  }
}

function persistUserRole(role, remoteUser) {
  try {
    const raw = localStorage.getItem('myfund_user');
    const stored = raw ? JSON.parse(raw) : {};
    localStorage.setItem('myfund_user', JSON.stringify({
      ...(stored && typeof stored === 'object' ? stored : {}),
      ...(remoteUser || {}),
      role,
    }));
  } catch {
    // 忽略本地存储错误
  }
}

const VAR_LABEL_KEYS = {
  标的: 'home.varSymbol',
  目标事件: 'home.varTarget',
  投资理由: 'home.varReason',
  触发条件: 'home.varCondition',
  频率: 'home.varFrequency',
  目标产业: 'home.varIndustry',
  执行时间: 'home.varExecutionTime',
  时区: 'home.varTimezone',
};

function previewParts(form, translateLabel) {
  const defaults = templateVarDefaults({ var_defaults: form.var_defaults });
  return splitPromptParts(form.prompt).map((part) => (
    part.type === 'var'
      ? { ...part, label: VAR_LABEL_KEYS[part.key] && translateLabel ? translateLabel(VAR_LABEL_KEYS[part.key]) : (defaults[part.key] ?? part.key) }
      : part
  ));
}

function TemplateRow({ item, busy, onEdit, onToggle, onDelete }) {
  const { t } = useTranslation();
  return (
    <article className="template-admin-row">
      <div className="template-admin-row-main">
        <div className="template-admin-row-title">
          <code className="template-key">{item.key || t('admin.keyUnset')}</code>
          <h3>{item.title || t('admin.noTemplateName')}</h3>
        </div>
        <p className="template-admin-row-desc">{item.desc || t('automations.noDescription')}</p>
        <div className="template-admin-row-meta">
          <span className={`template-status ${item.enabled !== false ? 'enabled' : 'disabled'}`}>
            {item.enabled !== false ? t('settings.enabled') : t('settings.disabled')}
          </span>
          <span>{t('admin.sortOrder')} {item.sort_order ?? 0}</span>
          {item.task_type && <span>{item.task_type}</span>}
        </div>
      </div>
      <div className="template-admin-row-actions">
        <label className="template-toggle" title={item.enabled !== false ? t('admin.disableTemplate') : t('admin.enableTemplate')}>
          <input
            type="checkbox"
            checked={item.enabled !== false}
            disabled={busy}
            onChange={() => onToggle(item)}
          />
          <span className="template-toggle-track" aria-hidden="true" />
        </label>
        <button type="button" className="btn-secondary template-action-btn" onClick={() => onEdit(item)}>
          {t('common.edit')}
        </button>
        <button
          type="button"
          className="btn-danger template-action-btn"
          disabled={busy}
          onClick={() => onDelete(item)}
        >
          {t('common.delete')}
        </button>
      </div>
    </article>
  );
}

function TemplateEditor({ form, setForm, saving, error, onSubmit, onCancel }) {
  const { t } = useTranslation();
  const keys = useMemo(() => variableKeys(form.prompt), [form.prompt]);
  const parts = useMemo(() => previewParts(form, t), [form, t]);

  const setField = (field, value) => {
    setForm((current) => ({ ...current, [field]: value }));
  };

  const setPrompt = (prompt) => {
    setForm((current) => {
      const nextDefaults = Object.fromEntries(variableKeys(prompt).map((key) => [
        key,
        current.var_defaults?.[key] ?? VAR_DEFAULTS[key] ?? '',
      ]));
      return { ...current, prompt, var_defaults: nextDefaults };
    });
  };

  const setSchedule = (field, value) => {
    setForm((current) => ({
      ...current,
      schedule: { ...current.schedule, [field]: value },
    }));
  };

  const setVarDefault = (key, value) => {
    setForm((current) => ({
      ...current,
      var_defaults: { ...current.var_defaults, [key]: value },
    }));
  };

  return (
    <form className="template-editor" onSubmit={onSubmit}>
      <div className="template-editor-head">
        <div>
          <p className="template-editor-kicker">{form.id == null ? t('admin.newTemplateKicker') : t('admin.editTemplateKicker')}</p>
          <h2>{form.id == null ? t('admin.newTemplate') : t('admin.editTemplate')}</h2>
        </div>
        <button type="button" className="btn-ghost" onClick={onCancel}>{t('common.close')}</button>
      </div>

      {error && <div className="auth-error template-form-error">{error}</div>}

      <div className="template-form-grid">
        <label className="field-block">
          <span className="field-label">key</span>
          <input
            className="input"
            value={form.key}
            required
            placeholder={t('admin.templateKeyPlaceholder')}
            onChange={(event) => setField('key', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">task_type</span>
          <input
            className="input"
            value={form.task_type}
            placeholder={t('admin.taskTypePlaceholder')}
            onChange={(event) => setField('task_type', event.target.value)}
          />
        </label>
        <label className="field-block template-form-span-2">
          <span className="field-label">{t('admin.title')}</span>
          <input
            className="input"
            value={form.title}
            required
            placeholder={t('admin.templateTitlePlaceholder')}
            onChange={(event) => setField('title', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">{t('admin.category')}</span>
          <select
            className="input"
            value={form.category}
            onChange={(event) => setField('category', event.target.value)}
          >
            {TEMPLATE_CATEGORIES.map(({ key }) => (
              <option key={key} value={key}>{t(`home.tab${key[0].toUpperCase()}${key.slice(1)}`)}</option>
            ))}
          </select>
        </label>
        <label className="field-block">
          <span className="field-label">{t('admin.sortOrder')}</span>
          <input
            className="input"
            type="number"
            value={form.sort_order}
            onChange={(event) => setField('sort_order', event.target.value)}
          />
        </label>
      </div>

      <label className="field-block">
        <span className="field-label">{t('admin.description')}</span>
        <textarea
          className="input template-description-input"
          value={form.desc}
          rows={3}
          placeholder={t('admin.templateDescriptionPlaceholder')}
          onChange={(event) => setField('desc', event.target.value)}
        />
      </label>

      <label className="field-block">
        <span className="field-label">Prompt</span>
        <textarea
          className="input template-prompt-input"
          value={form.prompt}
          required
          rows={8}
          placeholder={t('admin.promptPlaceholder')}
          onChange={(event) => setPrompt(event.target.value)}
        />
      </label>

      <section className="template-variable-section">
        <div className="template-section-head">
          <div>
            <h3>{t('admin.placeholderDefaults')}</h3>
            <p>{t('admin.placeholderDefaultsHint')}</p>
          </div>
          <span className="template-count">{t('admin.variableCount', { count: keys.length })}</span>
        </div>
        {keys.length > 0 ? (
          <div className="template-variable-list">
            {keys.map((key) => (
              <label className="field-block" key={key}>
                <span className="field-label">{`<${key}>`}</span>
                <input
                  className="input"
                  value={form.var_defaults?.[key] ?? VAR_DEFAULTS[key] ?? ''}
                  placeholder={VAR_DEFAULTS[key] || key}
                  onChange={(event) => setVarDefault(key, event.target.value)}
                />
              </label>
            ))}
          </div>
        ) : (
          <p className="template-muted">{t('admin.noVariablesHint')}</p>
        )}
      </section>

      <div className="template-form-grid schedule-fields">
        <label className="field-block">
          <span className="field-label">planType</span>
          <select
            className="input"
            value={form.schedule.planType}
            onChange={(event) => setSchedule('planType', event.target.value)}
          >
            <option value="repeat">repeat</option>
            <option value="once">once</option>
          </select>
        </label>
        <label className="field-block">
          <span className="field-label">freq</span>
          <input
            className="input"
            value={form.schedule.freq}
            placeholder="daily"
            onChange={(event) => setSchedule('freq', event.target.value)}
          />
        </label>
        <label className="field-block">
          <span className="field-label">time</span>
          <input
            className="input"
            type="time"
            value={form.schedule.time}
            onChange={(event) => setSchedule('time', event.target.value)}
          />
        </label>
      </div>
      <div className="template-schedule-json">
        schedule JSON <code>{JSON.stringify(form.schedule)}</code>
      </div>

      <div className="template-preview-card">
        <div className="template-preview-head">
          <span>{t('admin.livePreview')}</span>
          <span className="template-status enabled">PromptPreview</span>
        </div>
        <h3>{form.title || t('admin.noTemplateName')}</h3>
        {parts.length > 0 ? (
          <PromptPreview parts={parts} />
        ) : (
          <p className="template-muted">{t('admin.previewHint')}</p>
        )}
      </div>

      <label className="template-enabled-field">
        <span>
          <strong>{t('admin.enableTemplate')}</strong>
          <small>{t('admin.enableTemplateHint')}</small>
        </span>
        <span className="template-toggle">
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(event) => setField('enabled', event.target.checked)}
          />
          <span className="template-toggle-track" aria-hidden="true" />
        </span>
      </label>

      <div className="template-editor-actions">
        <button type="button" className="btn-secondary" onClick={onCancel}>{t('common.cancel')}</button>
        <button type="submit" className="btn-primary" disabled={saving}>
          {saving ? t('common.saving') : t('admin.saveTemplate')}
        </button>
      </div>
    </form>
  );
}

function sortTemplates(items) {
  return [...items].sort((left, right) => (
    Number(left.sort_order || 0) - Number(right.sort_order || 0)
    || String(left.key || left.id).localeCompare(String(right.key || right.id))
  ));
}

export default function TemplatesAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [templates, setTemplates] = useState([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [formError, setFormError] = useState('');
  const [notice, setNotice] = useState('');

  const loadTemplates = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const data = await templatesApi.list();
      const items = Array.isArray(data) ? data : data?.items;
      if (!Array.isArray(items)) throw new Error(t('admin.templateResponseInvalid'));
      setTemplates(items.map(normalizeTemplate));
    } catch (error) {
      setTemplates([]);
      setListError(error.message || t('admin.templatesLoadFailed'));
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
        persistUserRole(nextRole, remoteUser);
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
    if (!roleLoading && role === 'admin') loadTemplates();
  }, [loadTemplates, role, roleLoading]);

  const groups = useMemo(() => {
    const known = TEMPLATE_CATEGORIES.map((category) => ({
      ...category,
      label: t(`home.tab${category.key[0].toUpperCase()}${category.key.slice(1)}`),
      items: sortTemplates(templates.filter((item) => item.category === category.key)),
    }));
    const uncategorized = sortTemplates(templates.filter(
      (item) => !TEMPLATE_CATEGORIES.some((category) => category.key === item.category),
    ));
    if (uncategorized.length > 0) known.push({ key: 'uncategorized', label: t('admin.uncategorized'), items: uncategorized });
    return known;
  }, [templates, t]);

  const startNew = () => {
    setFormError('');
    setNotice('');
    setForm(emptyForm());
  };

  const startEdit = (item) => {
    setFormError('');
    setNotice('');
    setForm(templateToForm(item));
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (!form) return;
    const payload = buildTemplatePayload(form);
    if (!payload.key || !payload.title || !payload.prompt.trim()) {
      setFormError(t('admin.templateRequired'));
      return;
    }

    setSaving(true);
    setFormError('');
    setNotice('');
    try {
      if (form.id == null) {
        await templatesApi.create(payload);
        setNotice(t('admin.templateCreated'));
      } else {
        await templatesApi.update(form.id, payload);
        setNotice(t('admin.templateSaved'));
      }
      await loadTemplates();
      setForm(null);
    } catch (error) {
      setFormError(error.message || t('common.operationFailed'));
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (item) => {
    setBusyId(`toggle-${item.id}`);
    setListError('');
    try {
      await templatesApi.update(item.id, {
        ...buildTemplatePayload(templateToForm(item)),
        enabled: item.enabled === false,
      });
      await loadTemplates();
    } catch (error) {
      setListError(error.message || t('admin.templateToggleFailed'));
    } finally {
      setBusyId(null);
    }
  };

  const handleDelete = async (item) => {
    if (!window.confirm(t('admin.deleteTemplateConfirm', { name: item.title || item.key }))) return;
    setBusyId(`delete-${item.id}`);
    setListError('');
    try {
      await templatesApi.remove(item.id);
      if (form?.id === item.id) setForm(null);
      setNotice(t('admin.templateDeleted'));
      await loadTemplates();
    } catch (error) {
      setListError(error.message || t('admin.templateDeleteFailed'));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <AppShell>
      <div className="templates-page page-wrap">
        {roleLoading ? (
          <div className="templates-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="templates-access-denied">
            <p className="template-editor-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.templateAccessDenied')}</h1>
            <p>{t('admin.templateAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="templates-page-head">
              <div>
                <p className="template-editor-kicker">STRATEGY TEMPLATES</p>
                <h1 className="page-title">{t('admin.templates')}</h1>
                <p className="page-sub">{t('admin.templatesSubtitle')}</p>
              </div>
              <button type="button" className="btn-primary" onClick={startNew}>{t('admin.newTemplate')}</button>
            </header>

            {notice && <div className="template-notice">{notice}</div>}
            {listError && <div className="auth-error template-list-error">{listError}</div>}

            <div className="templates-admin-layout">
              <section className="templates-list-panel" aria-label={t('admin.templateList')}>
                <div className="templates-list-head">
                  <h2>{t('admin.allTemplates')}</h2>
                  <span>{t('admin.templateCount', { count: templates.length })}</span>
                </div>
                {loading ? (
                  <div className="templates-state">{t('admin.templatesLoading')}</div>
                ) : (
                  <div className="template-groups">
                    {groups.map((group) => (
                      <section className="template-group" key={group.key}>
                        <div className="template-group-head">
                          <h3>{group.label}</h3>
                          <span>{group.items.length}</span>
                        </div>
                        {group.items.length > 0 ? group.items.map((item) => (
                          <TemplateRow
                            key={item.id}
                            item={item}
                            busy={busyId != null}
                            onEdit={startEdit}
                            onToggle={handleToggle}
                            onDelete={handleDelete}
                          />
                        )) : (
                          <p className="template-group-empty">{t('admin.noTemplates')}</p>
                        )}
                      </section>
                    ))}
                  </div>
                )}
              </section>

              <aside className="templates-editor-panel">
                {form ? (
                  <TemplateEditor
                    form={form}
                    setForm={setForm}
                    saving={saving}
                    error={formError}
                    onSubmit={handleSubmit}
                    onCancel={() => setForm(null)}
                  />
                ) : (
                  <div className="templates-editor-empty">
                    <h2>{t('admin.editTemplate')}</h2>
                    <p>{t('admin.editorEmptyHint')}</p>
                    <button type="button" className="btn-secondary" onClick={startNew}>{t('admin.newTemplate')}</button>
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
