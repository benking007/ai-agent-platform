import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import { mybotModelsApi, readCachedUser, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function emptyModel() {
  return {
    id: null,
    key: '',
    name: '',
    backend: '',
    provider: 'deepseek',
    base_url: 'https://api.deepseek.com/v1',
    api_key: '',
    timeout_sec: 60,
    enabled: true,
    thinking_level: 'high',
  };
}

export default function MybotModelsAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [models, setModels] = useState([]);
  const [selectedKey, setSelectedKey] = useState('');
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
      const data = await mybotModelsApi.list();
      setModels(Array.isArray(data?.items) ? data.items : []);
      setSelectedKey(String(data?.selected_key || ''));
    } catch (error) {
      setListError(error.message || t('admin.modelsLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (readStoredRole() || 'user');
        setRole(nextRole);
      })
      .catch(() => {
        if (!cancelled) setRole(readStoredRole() || 'user');
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (role === 'admin') loadModels();
  }, [role, loadModels]);

  const setField = (field, value) => {
    setForm((current) => ({ ...(current || emptyModel()), [field]: value }));
  };

  async function onSubmit(event) {
    event.preventDefault();
    if (!form) return;
    setSaving(true);
    setFormError('');
    const payload = {
      key: form.key.trim(),
      name: form.name.trim(),
      backend: form.backend.trim(),
      provider: form.provider.trim() || 'deepseek',
      base_url: form.base_url.trim(),
      timeout_sec: Number(form.timeout_sec) || 60,
      enabled: Boolean(form.enabled),
      thinking_level: form.thinking_level || 'high',
    };
    if (form.api_key.trim()) payload.api_key = form.api_key.trim();
    try {
      if (form.id == null) {
        await mybotModelsApi.create({ ...payload, api_key: form.api_key.trim() });
      } else {
        await mybotModelsApi.update(form.id, payload);
      }
      setForm(null);
      setNotice(t('admin.saveModel'));
      await loadModels();
    } catch (error) {
      setFormError(error.message || t('admin.modelSaveFailed'));
    } finally {
      setSaving(false);
    }
  }

  async function choose(model) {
    setBusyId(model.id);
    setListError('');
    try {
      const data = await mybotModelsApi.select(model.key);
      setSelectedKey(String(data?.selected_key || model.key));
      setNotice(`${t('admin.mybotSelected')}：${data?.selected_key || model.key}`);
    } catch (error) {
      setListError(error.message || t('admin.modelSaveFailed'));
    } finally {
      setBusyId(null);
    }
  }

  async function remove(model) {
    if (!window.confirm(t('admin.deleteModelConfirm', { name: model.key }))) return;
    setBusyId(model.id);
    try {
      await mybotModelsApi.remove(model.id);
      if (form?.id === model.id) setForm(null);
      await loadModels();
    } catch (error) {
      setListError(error.message || t('admin.modelDeleteFailed'));
    } finally {
      setBusyId(null);
    }
  }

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
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">MYBOT MODEL CATALOG</p>
                <h1 className="page-title">{t('admin.mybotModels')}</h1>
                <p className="page-sub">{t('admin.mybotModelsSubtitle')}</p>
                <p className="page-sub">
                  <Link to="/admin/models">{t('nav.models')}</Link>
                </p>
              </div>
              <button type="button" className="btn-primary" onClick={() => { setForm(emptyModel()); setFormError(''); }}>
                {t('admin.newModel')}
              </button>
            </header>
            {notice ? <div className="admin-notice">{notice}</div> : null}
            {listError ? <div className="auth-error admin-list-error">{listError}</div> : null}
            <p className="page-sub">{t('admin.mybotSelected')}：<code>{selectedKey || '—'}</code></p>
            <div className="admin-layout">
              <section className="admin-panel admin-list-panel">
                {loading ? <div className="admin-state">{t('common.loading')}</div> : null}
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>key</th>
                      <th>name</th>
                      <th>backend</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {models.map((model) => (
                      <tr key={model.id}>
                        <td>
                          <code className="admin-code">{model.key}</code>
                          {model.key === selectedKey ? (
                            <span className="admin-badge is-default">{t('admin.mybotNow')}</span>
                          ) : null}
                        </td>
                        <td>{model.name}</td>
                        <td>{model.backend}</td>
                        <td>
                          <button type="button" className="btn-secondary admin-small-btn" disabled={busyId === model.id} onClick={() => choose(model)}>
                            {t('admin.mybotUseThis')}
                          </button>
                          <button type="button" className="btn-ghost admin-small-btn" disabled={busyId === model.id} onClick={() => { setForm({ ...emptyModel(), ...model, api_key: '' }); setFormError(''); }}>
                            {t('common.edit')}
                          </button>
                          <button type="button" className="btn-danger admin-small-btn" disabled={busyId === model.id} onClick={() => remove(model)}>
                            {t('common.delete')}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
              {form ? (
                <form className="admin-form" onSubmit={onSubmit}>
                  <div className="admin-form-head">
                    <h2>{form.id == null ? t('admin.newModel') : t('admin.editModel')}</h2>
                    <button type="button" className="btn-ghost" onClick={() => setForm(null)}>{t('common.close')}</button>
                  </div>
                  {formError ? <div className="auth-error admin-form-error">{formError}</div> : null}
                  <div className="admin-form-grid">
                    {['key', 'name', 'backend', 'provider', 'base_url'].map((field) => (
                      <label className="field-block" key={field}>
                        <span className="field-label">{field}</span>
                        <input className="input" required={field !== 'base_url'} value={form[field] || ''} onChange={(event) => setField(field, event.target.value)} />
                      </label>
                    ))}
                    <label className="field-block">
                      <span className="field-label">api_key</span>
                      <input className="input" type="password" autoComplete="new-password" value={form.api_key || ''} placeholder={form.api_key_masked || ''} onChange={(event) => setField('api_key', event.target.value)} />
                    </label>
                  </div>
                  <div className="admin-form-actions">
                    <button type="button" className="btn-secondary" onClick={() => setForm(null)}>{t('common.cancel')}</button>
                    <button type="submit" className="btn-primary" disabled={saving}>{saving ? t('common.saving') : t('admin.saveModel')}</button>
                  </div>
                </form>
              ) : null}
            </div>
          </>
        )}
      </div>
    </AppShell>
  );
}
