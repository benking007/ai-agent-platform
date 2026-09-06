import { useCallback, useEffect, useState } from 'react';
import { automationAdminApi, modelsApi } from '../api/client.js';
import {
  AUTOMATION_ENGINE_NUMBER_FIELDS,
  AUTOMATION_WAVE_PROFILE_FIELDS,
  automationConfigPayload,
  enabledModelItems,
  validateAutomationNumberFields,
  withAutomationConfigDefaults,
} from '../lib/automationEngineConfig.js';
import { useTranslation } from '../lib/i18n.js';

export function AutomationEngineConfigFields({
  form,
  models = [],
  saving = false,
  fieldErrors = {},
  onFieldChange,
}) {
  const { t } = useTranslation();
  return (
    <div className="automation-engine-grid">
      {AUTOMATION_ENGINE_NUMBER_FIELDS.map(({
        key, labelKey, hintKey, min, max, integer = true, step = 1,
      }) => (
        <label key={key} className="automation-engine-field">
          <span className="field-label">{t(labelKey)}</span>
          <input
            className="input"
            type="number"
            min={min}
            max={max}
            step={step}
            value={form[key] ?? ''}
            disabled={saving}
            aria-invalid={Boolean(fieldErrors[key])}
            onChange={(event) => onFieldChange(key, event.target.value)}
          />
          {hintKey && <small className="ntf-hint">{t(hintKey)}</small>}
          <small className={fieldErrors[key] ? 'ntf-field-error' : 'ntf-hint'}>
            {fieldErrors[key] || t(
              integer
                ? 'settings.automationIntegerRangeHint'
                : 'settings.automationNumberRangeHint',
              { min, max },
            )}
          </small>
        </label>
      ))}
      {AUTOMATION_WAVE_PROFILE_FIELDS.map(({ depth, key, labelKey, min, max }) => {
        const errorKey = `wave_profile.${depth}.${key}`;
        return (
          <label key={errorKey} className="automation-engine-field">
            <span className="field-label">{t(labelKey)}</span>
            <input
              className="input"
              type="number"
              min={min}
              max={max}
              step="1"
              value={form.wave_profile?.[depth]?.[key] ?? ''}
              disabled={saving}
              aria-invalid={Boolean(fieldErrors[errorKey])}
              onChange={(event) => onFieldChange('wave_profile', {
                ...(form.wave_profile || {}),
                [depth]: {
                  ...(form.wave_profile?.[depth] || {}),
                  [key]: event.target.value,
                },
              })}
            />
            <small className={fieldErrors[errorKey] ? 'ntf-field-error' : 'ntf-hint'}>
              {fieldErrors[errorKey]
                || t('settings.automationIntegerRangeHint', { min, max })}
            </small>
          </label>
        );
      })}
      <label className="automation-engine-field">
        <span className="field-label">{t('settings.qualityToOutcome')}</span>
        <span className="switch ntf-toggle">
          <input
            type="checkbox"
            checked={form.quality_to_outcome !== false}
            disabled={saving}
            aria-label={t('settings.qualityToOutcome')}
            onChange={(event) => onFieldChange('quality_to_outcome', event.target.checked)}
          />
          <span className="switch-slider" />
        </span>
        <small className="ntf-hint">{t('settings.qualityToOutcomeHint')}</small>
      </label>
      <label className="automation-engine-field">
        <span className="field-label">{t('settings.automationDefaultModel')}</span>
        <select
          className="input"
          value={form.default_model_alias || ''}
          disabled={saving}
          onChange={(event) => onFieldChange('default_model_alias', event.target.value)}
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
  );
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
      setForm(withAutomationConfigDefaults(document?.config));
      setGroups(Array.isArray(document?.available_tool_groups) ? document.available_tool_groups : []);
      setMeta(document || null);
      setModels(enabledModelItems(modelPayload));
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
    const validationErrors = validateAutomationNumberFields(form, t);
    if (Object.keys(validationErrors).length > 0) {
      setFieldErrors(validationErrors);
      setError(t('settings.automationValidationFailed'));
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = automationConfigPayload(form);
      const document = await automationAdminApi.saveConfig(payload);
      setForm(withAutomationConfigDefaults(document.config));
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
          <AutomationEngineConfigFields
            form={form}
            models={models}
            saving={saving}
            fieldErrors={fieldErrors}
            onFieldChange={setField}
          />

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
