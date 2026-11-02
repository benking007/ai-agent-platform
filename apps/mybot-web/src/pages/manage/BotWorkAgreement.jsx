import { useEffect, useRef, useState } from 'react';
import { useNavigate, useOutletContext, useParams, useSearchParams } from 'react-router-dom';
import { mybotsApi } from '../../api.js';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import LazyDialog from '../../components/LazyDialog.jsx';
import { botSkillsLoadingShell } from '../../components/lazyDialogShells.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import WorkAgreementFields from '../../components/WorkAgreementFields.jsx';
import { automationTheme } from '../../lib/automationTheme.js';
import { normalizeWorkAgreement, workAgreementText } from '../../lib/workAgreement.js';
import ManageScaffold from './ManageScaffold.jsx';

const loadSkillsDialog = () => import('../../features/skills/SkillsDialog.jsx');

export default function BotWorkAgreement() {
  const { t, language } = useTranslation();
  const text = (key) => workAgreementText(language, key);
  const { id: botId } = useParams();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { bots, updateBot } = useOutletContext();
  const cachedBot = bots.find((item) => String(item.id) === String(botId));
  const [bot, setBot] = useState(cachedBot);
  const [agreement, setAgreement] = useState(() => normalizeWorkAgreement(cachedBot?.work_agreement));
  const [persona, setPersona] = useState(cachedBot?.persona || '');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState(null);
  const [error, setError] = useState(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [frameworkRevision, setFrameworkRevision] = useState(0);
  const dirty = useRef(false);
  const skillsOpen = searchParams.get('skills') === 'manage';
  const skillParams = new URLSearchParams(searchParams);
  skillParams.set('skills', 'manage');
  const createSkillTo = { pathname: `/${botId}/manage/work-agreement`, search: `?${skillParams}` };

  useEffect(() => { dirty.current = false; }, [botId]);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    mybotsApi.get(botId).then((data) => {
      if (cancelled) return;
      setBot(data);
      setLoadError(null);
      if (dirty.current) return;
      setAgreement(normalizeWorkAgreement(data.work_agreement));
      setPersona(data.persona || '');
    }).catch((err) => { if (!cancelled) setLoadError(err); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [botId, loadAttempt]);

  function closeSkills() {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      next.delete('skills');
      return next;
    }, { replace: true });
    setFrameworkRevision((current) => current + 1);
  }

  async function submit(event) {
    event.preventDefault();
    if (busy || loading || loadError) return;
    setBusy(true);
    setError(null);
    try {
      // Patch only working defaults; basic Bot settings belong to BotEdit.
      const saved = await mybotsApi.update(botId, {
        work_agreement: normalizeWorkAgreement(agreement),
        persona: persona.trim(),
      });
      updateBot(saved);
      navigate(`/${botId}/manage`, { replace: true });
    } catch (err) {
      const message = err.message || '';
      setError(/framework.*48 KB/.test(message) ? text('largeFramework') : /framework.*not available/.test(message) ? text('invalidFramework') : err);
      setBusy(false);
    }
  }

  return <ManageScaffold title={text('title')} backTo={`/${botId}/manage`}>
    <form className="manage-edit-form work-agreement-form" onSubmit={submit} onChangeCapture={() => { dirty.current = true; }}>
      <fieldset className="manage-edit-fields" disabled={busy || loading || Boolean(loadError)}>
        <WorkAgreementFields botId={botId} value={agreement} language={language} disabled={busy || loading || Boolean(loadError)} revision={frameworkRevision} createSkillTo={createSkillTo} onChange={(next) => { dirty.current = true; setAgreement(next); }} />
        <details className="work-agreement-additional" open={persona ? true : undefined}>
          <summary>{text('additional')}</summary>
          <textarea aria-label={text('additional')} value={persona} onChange={(event) => setPersona(event.target.value)} placeholder={text('additionalPlaceholder')} maxLength={4000} rows={4} />
        </details>
      </fieldset>
      {loadError ? <ErrorNotice error={loadError} pending={loading} onRetry={() => setLoadAttempt((value) => value + 1)} /> : null}
      {error ? <ErrorNotice error={error} /> : null}
      <div className="editor-actions">
        <button type="button" onClick={() => navigate(`/${botId}/manage`)} disabled={busy}>{t('bot.cancel')}</button>
        <button type="submit" className="primary" disabled={busy || loading || Boolean(loadError)}>{t('bot.save')}</button>
      </div>
    </form>
    {bot && skillsOpen ? <LazyDialog load={loadSkillsDialog} Fallback={botSkillsLoadingShell} title={t('skills.title')} botId={botId} themeStyle={automationTheme(bot)} onClose={closeSkills} /> : null}
  </ManageScaffold>;
}
