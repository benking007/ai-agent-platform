import { useEffect, useState } from 'react';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { investmentApi } from './api.js';
import { emptyProfile, PROFILE_FIELDS, profileChanged } from './utils.js';
import './styles.css';

export default function PreferencesDialog({ onClose, onSaved }) {
  const { t } = useTranslation();
  const [initial, setInitial] = useState(null);
  const [draft, setDraft] = useState(emptyProfile);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [discard, setDiscard] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    investmentApi.profile(controller.signal).then((data) => { if (!controller.signal.aborted) { const value = emptyProfile(data); setInitial(value); setDraft(value); setError(null); } }).catch((err) => { if (!controller.signal.aborted) setError(err); });
    return () => controller.abort();
  }, [attempt]);
  function close() { if (busy) return; if (initial && profileChanged(draft, initial)) setDiscard(true); else onClose(); }
  async function save(event) {
    event.preventDefault();
    if (busy || !initial) return;
    setBusy(true); setError(null);
    try { const next = await investmentApi.saveProfile(emptyProfile(draft)); onSaved(next); onClose(); }
    catch (err) { setError(err); setBusy(false); }
  }
  return <>
    <FeatureDialog title={t('invest.preferences')} onClose={close} busy={busy} className="investment-profile-dialog" actions={<><button type="button" className="btn-secondary" onClick={close} disabled={busy}>{t('invest.cancel')}</button><button type="submit" form="investment-profile-form" className="btn-primary" disabled={busy || !initial}>{t(busy ? 'invest.saving' : 'invest.save')}</button></>}>
      <p className="investment-intro">{t('invest.profileIntro')}</p>
      {error ? <ErrorNotice error={error} onRetry={!initial ? () => setAttempt((value) => value + 1) : undefined} /> : null}
      {!initial && !error ? <div className="feature-skeleton" role="status" aria-label={t('manage.loading')} /> : null}
      {initial ? <form id="investment-profile-form" className="investment-profile-form" onSubmit={save}>{PROFILE_FIELDS.map((key) => <label key={key} htmlFor={`investment-${key}`}>
        <span>{t(`invest.${key}`)}<small>{t('invest.optional')}</small></span>
        <textarea id={`investment-${key}`} value={draft[key]} onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))} rows={3} maxLength={500} placeholder={t(`invest.${key}Placeholder`)} disabled={busy} />
        <small className="investment-counter">{draft[key].length} / 500</small>
      </label>)}</form> : null}
    </FeatureDialog>
    {discard ? <FeatureDialog title={t('invest.unsaved')} onClose={() => setDiscard(false)} actions={<><button type="button" className="btn-secondary" onClick={() => setDiscard(false)}>{t('invest.keepEditing')}</button><button type="button" className="btn-primary" onClick={onClose}>{t('invest.discard')}</button></>}><p className="investment-intro">{t('invest.profileIntro')}</p></FeatureDialog> : null}
  </>;
}
