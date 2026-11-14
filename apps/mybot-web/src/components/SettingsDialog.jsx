import { useEffect, useRef, useState } from 'react';
import { accountApi, ACCOUNT_PROFILE_UPDATED, readAccountProfile } from '../lib/accountApi.js';
import { AUTO_TIMEZONE, browserTimezone, COMMON_TIMEZONES, CUSTOM_TIMEZONE, resolveTimezoneSelection, timezoneChoiceFor } from '../lib/accountSettings.js';
import { accountSettingsText } from '../lib/accountSettingsStrings.js';
import { usePreferences } from './PreferencesProvider.jsx';
import AccountAvatar from './AccountAvatar.jsx';
import AccountManagementDialog from './AccountManagementDialog.jsx';
import ModelSettingsPanel from './ModelSettingsPanel.jsx';
import { modelSettingsText } from '../lib/modelSettingsStrings.js';
import SettingsModalFrame from './SettingsModalFrame.jsx';
import '../settings.css';

function ModelsIcon() { return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2.5" /><path strokeLinecap="round" d="M9.5 3v3M14.5 3v3M9.5 18v3M14.5 18v3M3 9.5h3M3 14.5h3M18 9.5h3M18 14.5h3" /><rect x="9.5" y="9.5" width="5" height="5" rx="1" /></svg>; }
function GeneralIcon() { return <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><circle cx="12" cy="12" r="3.2" /><path strokeLinejoin="round" d="m9 3-.8 2.5-2.6.8L3 8l1.6 2.2v3.6L3 16l2.6 1.7 2.6.8L9 21h6l.8-2.5 2.6-.8L21 16l-1.6-2.2v-3.6L21 8l-2.6-1.7-2.6-.8L15 3Z" /></svg>; }

export default function SettingsDialog({ onClose, onLogout }) {
  const { language, themePreference, setLanguage, setThemePreference } = usePreferences();
  const text = (key) => accountSettingsText(language, key);
  const [profile, setProfile] = useState(readAccountProfile);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [accountOpen, setAccountOpen] = useState(false);
  const [tab, setTab] = useState('general');
  const [modelsBusy, setModelsBusy] = useState(false);
  const [choice, setChoice] = useState(() => timezoneChoiceFor(profile?.preferences?.timezone));
  const [custom, setCustom] = useState(() => profile?.preferences?.timezone || '');
  const [timezoneBusy, setTimezoneBusy] = useState(false);
  const [timezoneMessage, setTimezoneMessage] = useState('');
  const [timezoneError, setTimezoneError] = useState(false);
  const timezoneDirtyRef = useRef(false);
  const messageTimer = useRef(null);
  const timezoneSaveRef = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setLoadError(false);
    accountApi.profile({ signal: controller.signal }).then((next) => {
      if (controller.signal.aborted) return;
      setProfile(next);
      if (!timezoneDirtyRef.current) { setChoice(timezoneChoiceFor(next.preferences?.timezone)); setCustom(next.preferences?.timezone || ''); }
    }).catch(() => { if (!controller.signal.aborted) setLoadError(true); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [attempt]);

  useEffect(() => {
    const update = (event) => setProfile(event.detail);
    window.addEventListener(ACCOUNT_PROFILE_UPDATED, update);
    return () => { window.removeEventListener(ACCOUNT_PROFILE_UPDATED, update); window.clearTimeout(messageTimer.current); };
  }, []);

  async function saveTimezone() {
    if (timezoneBusy || !profile) return;
    setTimezoneMessage(''); setTimezoneError(false);
    let timezone;
    try { timezone = resolveTimezoneSelection(choice, custom); }
    catch { setTimezoneError(true); setTimezoneMessage('timezoneInvalid'); return; }
    setTimezoneBusy(true);
    try {
      const next = await accountApi.patch({ preferences: { timezone } });
      setProfile(next); timezoneDirtyRef.current = false;
      setTimezoneMessage('saved');
      window.clearTimeout(messageTimer.current);
      messageTimer.current = window.setTimeout(() => setTimezoneMessage(''), 3000);
    } catch { setTimezoneError(true); setTimezoneMessage('saveFailed'); }
    finally {
      setTimezoneBusy(false);
      window.requestAnimationFrame(() => { if (document.activeElement === document.body) timezoneSaveRef.current?.focus({ preventScroll: true }); });
    }
  }

  return <>
    <SettingsModalFrame title={tab === 'models' ? modelSettingsText(language, 'models') : text('general')} onClose={onClose} closeLabel={text('close')} busy={timezoneBusy || modelsBusy}
      sidebar={<><div className="settings-nav-title">{text('settings')}</div>
        <button type="button" className={`settings-nav-item${tab === 'general' ? ' active' : ''}`} aria-current={tab === 'general' ? 'page' : undefined} disabled={modelsBusy} onClick={() => setTab('general')}><GeneralIcon />{text('general')}</button>
        <button type="button" className={`settings-nav-item${tab === 'models' ? ' active' : ''}`} aria-current={tab === 'models' ? 'page' : undefined} disabled={timezoneBusy} onClick={() => setTab('models')}><ModelsIcon />{modelSettingsText(language, 'models')}</button></>}>
      {tab === 'models' ? <ModelSettingsPanel language={language} onBusyChange={setModelsBusy} /> : <>
      <section className="settings-section"><h3>{text('account')}</h3><div className="settings-card settings-account-summary">
        {profile ? <><AccountAvatar profile={profile} /><div className="settings-account-identity"><strong>{profile.display_name || profile.username || text('account')}</strong><span>{profile.email || '—'}</span></div><button type="button" className="settings-button" onClick={() => setAccountOpen(true)}>{text('manage')}</button></> : <p className="settings-notice" role={loadError ? 'alert' : 'status'}>{text(loadError ? 'loadFailed' : 'loading')}</p>}
      </div>{loadError ? <p className="settings-retry"><button type="button" onClick={() => setAttempt((value) => value + 1)}>{text('retry')}</button></p> : null}</section>
      <section className="settings-section"><h3>{text('appearance')}</h3><div className="settings-card settings-rows">
        <label className="settings-row"><span>{text('theme')}</span><select aria-label={text('theme')} value={themePreference} onChange={(event) => setThemePreference(event.target.value)}><option value="system">{text('system')}</option><option value="light">{text('light')}</option><option value="dark">{text('dark')}</option></select></label>
        <label className="settings-row"><span>{text('language')}</span><select aria-label={text('language')} value={language} onChange={(event) => setLanguage(event.target.value)}><option value="zh">中文</option><option value="en">English</option></select></label>
      </div></section>
      <section className="settings-section"><h3>{text('timezone')}</h3><div className="settings-card settings-rows">
        <label className="settings-row settings-timezone-row"><span>{text('timezone')}<small>{text('timezoneHint')}</small></span><select value={choice} aria-label={text('timezone')} disabled={loading || !profile || timezoneBusy} onChange={(event) => { timezoneDirtyRef.current = true; setChoice(event.target.value); setTimezoneMessage(''); }}><option value={AUTO_TIMEZONE}>{text('timezoneAuto')} ({browserTimezone()})</option>{COMMON_TIMEZONES.map((timezone) => <option key={timezone} value={timezone}>{timezone}</option>)}<option value={CUSTOM_TIMEZONE}>{text('timezoneCustom')}</option></select></label>
        {choice === CUSTOM_TIMEZONE ? <label className="settings-row"><span>{text('timezoneCustom')}</span><input value={custom} placeholder="Asia/Kolkata" maxLength={64} disabled={timezoneBusy} onChange={(event) => { timezoneDirtyRef.current = true; setCustom(event.target.value); setTimezoneMessage(''); }} /></label> : null}
        <div className="settings-inline-actions"><span className={`settings-feedback${timezoneError ? ' error' : ''}`} role={timezoneError ? 'alert' : 'status'}>{timezoneMessage ? text(timezoneMessage) : ''}</span><button ref={timezoneSaveRef} type="button" className="settings-button" onClick={saveTimezone} disabled={loading || !profile || timezoneBusy}>{text(timezoneBusy ? 'saving' : 'save')}</button></div>
      </div></section>
      </>}
    </SettingsModalFrame>
    {accountOpen ? <AccountManagementDialog profile={profile} onProfile={setProfile} onLogout={onLogout} onClose={() => setAccountOpen(false)} /> : null}
  </>;
}
