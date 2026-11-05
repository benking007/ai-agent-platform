import { useEffect, useState } from 'react';
import { microResearchAdminApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import { MICRO_VISION_MODES, normalizeMicroResearchQualityDocument } from '../lib/microResearchConfig.js';

export default function MicroResearchQualityConfig({ refreshKey, onBusyChange }) {
  const { t } = useTranslation();
  const [document, setDocument] = useState(null);
  const [mode, setMode] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(''); setNotice('');
    microResearchAdminApi.getQuality({ signal: controller.signal }).then((payload) => {
      if (controller.signal.aborted) return;
      const next = normalizeMicroResearchQualityDocument(payload);
      setDocument(next); setMode(next.config.vision_mode);
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(failure instanceof TypeError ? t('admin.microResearchQualityInvalid') : failure.message || t('admin.microResearchQualityLoadFailed'));
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [refreshKey, retry, t]);
  useEffect(() => {
    onBusyChange?.(loading || saving);
    return () => onBusyChange?.(false);
  }, [loading, saving, onBusyChange]);
  async function save(restore = false) {
    if (!document) return;
    const nextMode = restore ? document.defaults.vision_mode : mode;
    if (!restore && nextMode === document.config.vision_mode) { setError(''); setNotice(t('admin.chatGateNoChanges')); return; }
    setSaving(true); setError(''); setNotice('');
    try {
      const next = normalizeMicroResearchQualityDocument(await microResearchAdminApi.updateQuality({ vision_mode: nextMode }));
      setDocument(next); setMode(next.config.vision_mode); setNotice(t('admin.microResearchQualitySaved'));
    } catch (failure) { setError(failure instanceof TypeError ? t('admin.microResearchQualityInvalid') : failure.message || t('admin.microResearchQualitySaveFailed')); }
    finally { setSaving(false); }
  }
  const busy = loading || saving;
  return <section className="micro-research-quality" aria-labelledby="micro-research-quality-title">
    <div className="micro-research-quality-head"><div><h3 id="micro-research-quality-title">{t('admin.microResearchQualityTitle')}</h3><p className="ntf-hint">{t('admin.microResearchQualityHint')}</p></div><button type="button" className="btn-secondary" disabled={busy} onClick={() => setRetry((value) => value + 1)}>{t('common.refresh')}</button></div>
    {error && <div className="chat-gate-banner is-error" role="alert">{error}</div>}
    {notice && <div className="chat-gate-banner is-success" role="status">{notice}</div>}
    {loading && <p className="ntf-hint" role="status">{t('admin.microResearchQualityLoading')}</p>}
    {document && <>
      <div className="micro-research-meta"><span className={`chat-gate-source is-${document.source === 'db' ? 'db' : 'default'}`}>{t(`admin.chatGateSource.${document.source === 'db' ? 'db' : 'default'}`)}</span>{document.updated_at && <span>{t('admin.chatGateUpdatedAt', { time: document.updated_at })}</span>}</div>
      <label className="chat-gate-field"><span className="field-label">{t('admin.microResearchVisionMode')}</span><select className="input" name="vision_mode" value={mode} disabled={busy} aria-describedby="micro-vision-mode-hint" onChange={(event) => { setMode(event.target.value); setNotice(''); setError(''); }}>{MICRO_VISION_MODES.map((value) => <option key={value} value={value}>{t(`admin.microResearchVisionMode.${value}`)}</option>)}</select><small className="ntf-hint" id="micro-vision-mode-hint">{t(`admin.microResearchVisionModeHint.${mode}`)}</small><small className="ntf-hint">{t('admin.microResearchDefaultValue', { value: t(`admin.microResearchVisionMode.${document.defaults.vision_mode}`) })}</small></label>
      <div className="chat-gate-effect-note"><strong>{t('admin.chatGateEffectTitle')}</strong><span>{t('admin.microResearchQualityEffect')}</span></div>
      <div className="chat-gate-actions micro-research-actions"><span className="ntf-hint">{t('admin.microResearchQualityBudget')}</span><div className="micro-research-buttons"><button type="button" className="btn-secondary" disabled={busy} onClick={() => save(true)}>{t('admin.microResearchRestoreDefaults')}</button><button type="button" className="btn-primary" disabled={busy} onClick={() => save()}>{saving ? t('common.saving') : t('admin.microResearchQualitySave')}</button></div></div>
    </>}
  </section>;
}
