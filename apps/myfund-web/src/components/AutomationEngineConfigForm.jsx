import { useCallback, useEffect, useState } from 'react';
import { automationAdminApi, modelsApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const NUMBER_FIELDS = [
  ['max_rounds', 'settings.automationMaxRounds', 1, 1000],
  ['wall_timeout_sec', 'settings.automationWallTimeout', 1, 86400],
  ['llm_timeout_fallback_sec', 'settings.automationLlmTimeout', 1, 3600],
  ['cache_discount_percent', 'settings.automationCacheDiscount', 0, 100],
  ['context_input_budget_chars', 'settings.automationInputBudget', 1, 20000000],
  ['context_output_reserve_chars', 'settings.automationOutputReserve', 0, 20000000],
  ['context_hard_limit_chars', 'settings.automationHardLimit', 1, 20000000],
  ['compress_threshold_chars', 'settings.automationCompressThreshold', 1, 20000000],
  ['tool_result_file_threshold_chars', 'settings.automationToolResultThreshold', 1, 20000000],
  ['retry_attempts', 'settings.automationRetryAttempts', 1, 10],
];

function modelItems(payload) {
  const rows = Array.isArray(payload) ? payload : payload?.items;
  return Array.isArray(rows) ? rows.filter((item) => item?.enabled !== false) : [];
}

export default function AutomationEngineConfigForm({
  showToast,
  titleKey = 'settings.automationEngineTitle',
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState(null);
  const [models, setModels] = useState([]);
  const [groups, setGroups] = useState([]);
  const [meta, setMeta] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [document, modelPayload] = await Promise.all([
        automationAdminApi.getConfig(),
        modelsApi.list(),
      ]);
      setForm(document?.config || null);
      setGroups(Array.isArray(document?.available_tool_groups) ? document.available_tool_groups : []);
      setMeta(document || null);
      setModels(modelItems(modelPayload));
    } catch (err) {
      setError(err.message || t('settings.automationConfigLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  const setField = (key, value) => setForm((current) => ({ ...current, [key]: value }));

  const save = async () => {
    if (!form) return;
    setSaving(true);
    setError('');
    try {
      const payload = { ...form };
      NUMBER_FIELDS.forEach(([key]) => {
        payload[key] = Number(form[key]);
      });
      payload.default_model_alias = form.default_model_alias || null;
      const document = await automationAdminApi.saveConfig(payload);
      setForm(document.config);
      setMeta(document);
      showToast?.(t('settings.automationConfigSaved'));
    } catch (err) {
      setError(err.message || t('settings.automationConfigSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  if (loading && !form) {
    return <div className="empty-state">{t('settings.automationConfigLoading')}</div>;
  }

  return (
    <section className="ntf-card automation-engine-card">
      <div className="ntf-card-top">
        <div>
          <h2 className="ntf-card-title">{t(titleKey)}</h2>
          <p className="ntf-hint">{t('settings.automationEngineHint')}</p>
        </div>
        <button type="button" className="btn-secondary" onClick={load} disabled={loading || saving}>
          {t('common.refresh')}
        </button>
      </div>

      {!meta?.storage_available && (
        <div className="sample-note ntf-load-error">{t('settings.automationStorageFallback')}</div>
      )}
      {error && <div className="ntf-field-error automation-engine-error">{error}</div>}

      {form && (
        <div className="automation-engine-form">
          <div className="automation-engine-grid">
            {NUMBER_FIELDS.map(([key, labelKey, min, max]) => (
              <label key={key} className="automation-engine-field">
                <span className="field-label">{t(labelKey)}</span>
                <input
                  className="input"
                  type="number"
                  min={min}
                  max={max}
                  step={key.includes('timeout') ? '1' : '1'}
                  value={form[key]}
                  disabled={saving}
                  onChange={(event) => setField(key, event.target.value)}
                />
              </label>
            ))}
            <label className="automation-engine-field">
              <span className="field-label">{t('settings.automationDefaultModel')}</span>
              <select
                className="input"
                value={form.default_model_alias || ''}
                disabled={saving}
                onChange={(event) => setField('default_model_alias', event.target.value)}
              >
                <option value="">{t('settings.automationFollowDefaultModel')}</option>
                {models.map((model) => (
                  <option key={model.key} value={model.key}>
                    {model.name || model.key} ({model.key})
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="automation-tool-groups">
            <div>
              <h3>{t('settings.automationToolGroups')}</h3>
              <p className="ntf-hint">{t('settings.automationToolGroupsHint')}</p>
            </div>
            <div className="automation-tool-grid">
              {groups.map((group) => (
                <label key={group.key} className="automation-tool-row">
                  <span>
                    <strong>{t(`settings.toolGroup.${group.key}`)}</strong>
                    <small>{group.tools.join(', ')}</small>
                  </span>
                  <span className="switch ntf-toggle">
                    <input
                      type="checkbox"
                      checked={form.tool_groups?.[group.key] !== false}
                      disabled={saving}
                      aria-label={t(`settings.toolGroup.${group.key}`)}
                      onChange={(event) => setField('tool_groups', {
                        ...(form.tool_groups || {}),
                        [group.key]: event.target.checked,
                      })}
                    />
                    <span className="switch-slider" />
                  </span>
                </label>
              ))}
            </div>
          </div>

          <div className="ntf-actions automation-engine-actions">
            <span className="ntf-hint">
              {meta?.updated_at
                ? t('settings.automationUpdatedAt', { time: meta.updated_at })
                : t('settings.automationUsingDefaults')}
            </span>
            <button type="button" className="btn-primary" disabled={saving} onClick={save}>
              {saving ? t('common.saving') : t('settings.automationSaveConfig')}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
