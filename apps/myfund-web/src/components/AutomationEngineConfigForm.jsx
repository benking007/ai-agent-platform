import { useCallback, useEffect, useState } from 'react';
import { automationAdminApi, modelsApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const DEFAULT_FORM_VALUES = {
  wall_timeout_sec: 800,
  token_budget_input: 180000,
  token_budget_output: 24000,
  orchestrator_rounds: 3,
  child_count: 2,
  child_timeout_soft: 75,
  child_timeout_hard: 90,
  final_reserve_sec: 90,
};

const NUMBER_FIELDS = [
  {
    key: 'wall_timeout_sec',
    labelKey: 'settings.automationWallTimeout',
    hintKey: 'settings.automationWallTimeoutHint',
    min: 300,
    max: 1800,
  },
  {
    key: 'token_budget_input',
    labelKey: 'settings.automationRunInputTokenBudget',
    min: 50000,
    max: 500000,
  },
  {
    key: 'token_budget_output',
    labelKey: 'settings.automationRunOutputTokenBudget',
    min: 8000,
    max: 100000,
  },
  {
    key: 'orchestrator_rounds',
    labelKey: 'settings.automationOrchestratorMaxRounds',
    min: 1,
    max: 3,
  },
  {
    key: 'child_count',
    labelKey: 'settings.automationRunChildConcurrency',
    min: 1,
    max: 4,
  },
  {
    key: 'child_timeout_soft',
    labelKey: 'settings.automationChildSoftTimeout',
    min: 30,
    max: 180,
  },
  {
    key: 'child_timeout_hard',
    labelKey: 'settings.automationChildHardTimeout',
    min: 45,
    max: 240,
  },
  {
    key: 'final_reserve_sec',
    labelKey: 'settings.automationFinalizationReserve',
    min: 60,
    max: 120,
  },
  { key: 'max_rounds', labelKey: 'settings.automationMaxRounds', min: 1, max: 1000 },
  {
    key: 'llm_timeout_fallback_sec',
    labelKey: 'settings.automationLlmTimeout',
    min: 1,
    max: 3600,
  },
  {
    key: 'cache_discount_percent',
    labelKey: 'settings.automationCacheDiscount',
    min: 0,
    max: 100,
  },
  {
    key: 'context_input_budget_chars',
    labelKey: 'settings.automationInputBudget',
    min: 1,
    max: 20000000,
  },
  {
    key: 'context_output_reserve_chars',
    labelKey: 'settings.automationOutputReserve',
    min: 0,
    max: 20000000,
  },
  {
    key: 'context_hard_limit_chars',
    labelKey: 'settings.automationHardLimit',
    min: 1,
    max: 20000000,
  },
  {
    key: 'compress_threshold_chars',
    labelKey: 'settings.automationCompressThreshold',
    min: 1,
    max: 20000000,
  },
  {
    key: 'tool_result_file_threshold_chars',
    labelKey: 'settings.automationToolResultThreshold',
    min: 1,
    max: 20000000,
  },
  {
    key: 'retry_attempts',
    labelKey: 'settings.automationRetryAttempts',
    min: 1,
    max: 10,
  },
];

function withConfigDefaults(config) {
  const merged = config && typeof config === 'object' ? { ...config } : {};
  Object.entries(DEFAULT_FORM_VALUES).forEach(([key, value]) => {
    if (merged[key] == null || merged[key] === '') merged[key] = value;
  });
  return merged;
}

function validateNumberFields(form, t) {
  const errors = {};
  const values = {};
  NUMBER_FIELDS.forEach(({ key, min, max }) => {
    const rawValue = form[key];
    const value = Number(rawValue);
    if (String(rawValue ?? '').trim() === '' || !Number.isInteger(value) || value < min || value > max) {
      errors[key] = t('settings.automationIntegerRangeError', { min, max });
      return;
    }
    values[key] = value;
  });

  if (
    values.child_timeout_soft != null
    && values.child_timeout_hard != null
    && values.child_timeout_soft + 5 > values.child_timeout_hard
  ) {
    errors.child_timeout_hard = t('settings.automationChildTimeoutOrderError');
  }

  const parentTimeout = Number.isInteger(Number(form.parent_call_timeout_sec))
    ? Number(form.parent_call_timeout_sec)
    : 60;
  if (
    values.wall_timeout_sec != null
    && values.child_timeout_hard != null
    && values.final_reserve_sec != null
    && values.child_timeout_hard + parentTimeout + values.final_reserve_sec
      > values.wall_timeout_sec
  ) {
    errors.wall_timeout_sec = t('settings.automationWallBudgetError', { parent: parentTimeout });
  }

  return errors;
}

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
  const [fieldErrors, setFieldErrors] = useState({});

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    setFieldErrors({});
    try {
      const [document, modelPayload] = await Promise.all([
        automationAdminApi.getConfig(),
        modelsApi.list(),
      ]);
      setForm(withConfigDefaults(document?.config));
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

  const setField = (key, value) => {
    setForm((current) => ({ ...current, [key]: value }));
    setFieldErrors({});
    setError('');
  };

  const save = async () => {
    if (!form) return;
    const validationErrors = validateNumberFields(form, t);
    if (Object.keys(validationErrors).length > 0) {
      setFieldErrors(validationErrors);
      setError(t('settings.automationValidationFailed'));
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = { ...form };
      NUMBER_FIELDS.forEach(({ key }) => {
        payload[key] = Number(form[key]);
      });
      payload.default_model_alias = form.default_model_alias || null;
      const document = await automationAdminApi.saveConfig(payload);
      setForm(withConfigDefaults(document.config));
      setMeta(document);
      setFieldErrors({});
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
            {NUMBER_FIELDS.map(({ key, labelKey, hintKey, min, max }) => (
              <label key={key} className="automation-engine-field">
                <span className="field-label">{t(labelKey)}</span>
                <input
                  className="input"
                  type="number"
                  min={min}
                  max={max}
                  step="1"
                  value={form[key] ?? ''}
                  disabled={saving}
                  aria-invalid={Boolean(fieldErrors[key])}
                  onChange={(event) => setField(key, event.target.value)}
                />
                {hintKey && <small className="ntf-hint">{t(hintKey)}</small>}
                <small className={fieldErrors[key] ? 'ntf-field-error' : 'ntf-hint'}>
                  {fieldErrors[key] || t('settings.automationIntegerRangeHint', { min, max })}
                </small>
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
