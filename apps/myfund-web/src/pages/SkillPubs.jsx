import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import { automationsApi } from '../api/client.js';
import { formatRunTime, isPaused, taskStatusLabel } from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';
import {
  channelEmptyState, channelIntervalText, channelNotifyCount, channelRows,
  SKILLPUBS_CLAIM_URL, SKILLPUBS_STORE_URL,
} from '../lib/skillpubs.js';
import '../styles/automations.css';
import '../styles/skillpubs.css';

function StepIcon({ step }) {
  const paths = [
    'M4 10v10h16V10M3 10l2-6h14l2 6M8 20v-6h5v6M3 10c0 3 4 3 4 0 0 3 5 3 5 0 0 3 5 3 5 0 0 3 4 3 4 0',
    'M4 4h16v12H9l-5 4V4M8 8h8M8 12h5',
    'M9 4H4v16h16v-5M12 12l8-8M14 4h6v6M8 16h5',
  ];
  return <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[step - 1]} /></svg>;
}

export function StoreLink({ desktopStore } = {}) {
  const { t } = useTranslation();
  const bridge = typeof window !== 'undefined' ? window.myfundDesktop : undefined;
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState(false);
  const pending = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const open = async () => {
    if (pending.current) return;
    pending.current = true; setOpening(true); setError(false);
    try {
      const result = await (desktopStore || bridge.openSkillStore)();
      if (!result?.opened) throw new Error('Store did not open');
    } catch { if (mounted.current) setError(true); }
    finally { pending.current = false; if (mounted.current) setOpening(false); }
  };
  if (!bridge && !desktopStore) return <a className="btn-primary" href={SKILLPUBS_STORE_URL} target="_blank" rel="noopener noreferrer">{t('skillpubs.intro.storeCta')} <span aria-hidden="true">↗</span></a>;
  return <div className="skillpubs-store-launch">
    <button type="button" className="btn-primary" disabled={opening} onClick={open}>{t('skillpubs.intro.storeCta')} <span aria-hidden="true">↗</span></button>
    {opening && <p role="status">{t('skillpubs.intro.storeOpening')}</p>}
    {error && <p role="alert">{t('skillpubs.intro.storeFailed')}</p>}
  </div>;
}

function SkillPubsIntro() {
  const { t } = useTranslation();
  return (
    <div className="skillpubs-intro">
      <ol className="skillpubs-steps">
        {[1, 2, 3].map((step) => (
          <li key={step} className="skillpubs-step">
            <div className="skillpubs-step-art"><span className="skillpubs-step-number">{step}</span><StepIcon step={step} /></div>
            <h2>{t(`skillpubs.intro.step${step}Title`)}</h2>
            <p>{t(`skillpubs.intro.step${step}Desc`)}</p>
          </li>
        ))}
      </ol>
      <div className="skillpubs-intro-actions">
        <StoreLink />
        <p><Link to={SKILLPUBS_CLAIM_URL}>{t('skillpubs.intro.bindHint')}</Link></p>
      </div>
    </div>
  );
}

function ChannelBadges({ row }) {
  const { t } = useTranslation();
  return <div className="skillpubs-badges">
    <span className="auto-status-badge skillpubs-status">{taskStatusLabel(row, t)}</span>
    <span className="auto-tpl-badge skillpubs-source" aria-label={t('automations.channelSourceLabel')}>{t('automations.channelBadge')}</span>
  </div>;
}

function ChannelFields({ row, detail = false }) {
  const { t } = useTranslation();
  const channel = row.channel || {};
  const install = channel.install || {};
  const notifyType = channel.notify_type || row.notify_channel;
  const notify = ['dingtalk', 'feishu', 'qq'].includes(notifyType)
    ? t(`automations.channelNotify.${notifyType}`) : '—';
  const fields = [
    ['automations.channelSymbol', `${(row.symbols || []).join(', ') || '—'} · ${channel.market || '—'}`],
    ['automations.channelCondition', channel.condition_text || '—'],
    ['automations.channelInterval', channelIntervalText(channel.interval_sec, t)],
    ['automations.channelNotifyLabel', notify],
    ['automations.channelInstallLabel', [install.display_name, install.install_masked].filter(Boolean).join(' · ') || '—'],
    ['automations.channelLastChecked', formatRunTime(channel.last_checked_at)],
    ['automations.channelLastHit', formatRunTime(channel.last_hit_at)],
  ];
  if (detail) fields.push(
    ['automations.channelWatchId', channel.watch_id || '—'],
    ['automations.channelHitCount', channel.hit_count ?? 0],
    ['automations.channelCreatedAt', formatRunTime(channel.created_at)],
  );
  return <>
    <dl className="skillpubs-fields">{fields.map(([key, value]) => <div key={key}><dt>{t(key)}</dt><dd>{value}</dd></div>)}</dl>
    <p className="skillpubs-note">{t('automations.channelNotifyQuota', { count: channelNotifyCount(channel) })}</p>
    <p className="skillpubs-note">{t('automations.channelQuotaNote', { used: channel.quota?.used ?? '—', limit: channel.quota?.limit ?? '—' })}</p>
  </>;
}

function ReadonlyNote() {
  const { t } = useTranslation();
  return <div className="skillpubs-readonly" role="note">
    <strong>{t('automations.channelReadonlyTitle')}</strong>
    <p>{t('automations.channelReadonlyHint')}</p>
    <p>{t('automations.channelActionHint')}</p>
    <code>list --json</code>
  </div>;
}

function ChannelDetail({ watchId, onClose }) {
  const { t } = useTranslation();
  const dialogRef = useRef(null);
  const [row, setRow] = useState(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const dialog = dialogRef.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setRow(null);
    setError(false);
    automationsApi.channelDetail(watchId, { signal: controller.signal }).then((data) => {
      if (!data?.channel || data.channel.watch_id !== watchId) throw new Error('Invalid channel detail');
      if (!controller.signal.aborted) setRow(data);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [watchId, attempt]);
  return <dialog ref={dialogRef} className="modal-card auto-detail-modal skillpubs-dialog" aria-labelledby="skillpubs-detail-title" onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')} autoFocus>×</button>
    <h2 id="skillpubs-detail-title" className="modal-title">{row?.name || t('common.details')}</h2>
    {error ? <div role="alert"><p>{t('skillpubs.tasks.detailFailed')}</p><button type="button" className="btn-secondary" onClick={() => setAttempt((value) => value + 1)}>{t('common.retry')}</button></div>
      : !row ? <p role="status">{t('common.loading')}</p>
        : <><ChannelBadges row={row} />{row.description && <p>{row.description}</p>}<ChannelFields row={row} detail /><ReadonlyNote /></>}
  </dialog>;
}

function ChannelTasks() {
  const { t } = useTranslation();
  const [data, setData] = useState(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [watchId, setWatchId] = useState(null);
  const [hintId, setHintId] = useState(null);
  const [install, setInstall] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    setError(false);
    automationsApi.listChannel({ signal: controller.signal }).then((payload) => {
      const items = channelRows(payload);
      if (!controller.signal.aborted) setData({ items, meta: payload.meta || {} });
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [attempt]);
  if (error) return <div className="auto-empty" role="alert"><p>{t('skillpubs.tasks.loadFailed')}</p><button type="button" className="btn-secondary" onClick={() => setAttempt((value) => value + 1)}>{t('common.retry')}</button></div>;
  if (!data) return <p role="status">{t('common.loading')}</p>;
  const empty = channelEmptyState(data.items, data.meta);
  if (empty === 'first-use') return <section className="auto-empty skillpubs-empty"><h2>{t('skillpubs.tasks.empty')}</h2><SkillPubsIntro /></section>;
  if (empty === 'unclaimed') return <section className="auto-empty"><h2>{t('skillpubs.tasks.emptyUnclaimed')}</h2><p>{t('automations.channelUnclaimedHint')}</p><Link className="btn-secondary" to={SKILLPUBS_CLAIM_URL}>{t('skillpubs.intro.bindHint')}</Link></section>;
  if (empty === 'no-task') return <section className="auto-empty"><h2>{t('skillpubs.tasks.emptyNoTask')}</h2><p>{t('automations.channelEmptyHint')}</p><code className="skillpubs-command">create …</code></section>;
  const installs = [...new Map(data.items.filter((row) => row.channel?.install?.install_masked).map((row) => [row.channel.install.install_masked, row.channel.install])).values()];
  const rows = data.items.filter((row) => !install || row.channel?.install?.install_masked === install);
  return <>
    {installs.length > 1 && <label className="skillpubs-filter">{t('automations.channelInstallLabel')}<select className="input" value={install} onChange={(event) => setInstall(event.target.value)}><option value="">{t('skillpubs.tasks.allDevices')}</option>{installs.map((item) => <option key={item.install_masked} value={item.install_masked}>{item.display_name} · {item.install_masked}</option>)}</select></label>}
    {[false, true].map((paused) => {
      const group = rows.filter((row) => isPaused(row) === paused);
      if (!group.length) return null;
      return <section className="auto-group" key={String(paused)}>
        <h2 className="auto-group-title">{t(paused ? 'automations.paused' : 'automations.checking')} <em>{group.length}</em></h2>
        <div className="auto-grid">{group.map((row) => <article key={row.id} className="auto-tofu skillpubs-task">
          <div className="auto-tofu-top"><h3 className="auto-tofu-title">{row.name}</h3><ChannelBadges row={row} /></div>
          <p className="auto-tofu-desc">{row.description || t('automations.channelDescription')}</p>
          <ChannelFields row={row} />
          <div className="auto-tofu-ops">
            <button type="button" className="btn-ghost" onClick={() => setWatchId(row.channel.watch_id)}>{t('common.details')}</button>
            {/* readonly is the contract flag; never infer it from an ID prefix.
                This page has no mutation handlers, even for malformed rows. */}
            {row.readonly === true && <button type="button" className="btn-ghost" aria-describedby={hintId === row.id ? `readonly-${row.id}` : undefined} title={t('automations.channelReadonlyHint')} onClick={() => setHintId(row.id)}>{t('skillpubs.tasks.actionHelp')}</button>}
          </div>
          {hintId === row.id && <div id={`readonly-${row.id}`} role="status"><ReadonlyNote /></div>}
        </article>)}</div>
      </section>;
    })}
    {watchId && <ChannelDetail watchId={watchId} onClose={() => setWatchId(null)} />}
  </>;
}

export default function SkillPubs() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') === 'tasks' ? 'tasks' : 'home';
  const tabsRef = useRef({});
  const selectTab = (value) => {
    const next = new URLSearchParams(params);
    if (value === 'home') next.delete('tab');
    else next.set('tab', value);
    setParams(next);
  };
  return <AppShell><div className="page-wrap auto-page skillpubs-page">
    <div className="dashboard-header">
      <h1 className="page-title">{t('skillpubs.title')}</h1>
      {tab === 'home' && <p className="skillpubs-subtitle">{t('skillpubs.subtitle')}</p>}
    </div>
    <div className="auto-tabs-bar"><div className="auto-tabs" role="tablist" aria-label={t('skillpubs.title')}>
      {['home', 'tasks'].map((value) => <button key={value} ref={(node) => { tabsRef.current[value] = node; }} type="button" role="tab" id={`skillpubs-tab-${value}`} aria-selected={tab === value} aria-controls={`skillpubs-panel-${value}`} tabIndex={tab === value ? 0 : -1} className={`auto-tab${tab === value ? ' is-on' : ''}`} onClick={() => selectTab(value)} onKeyDown={(event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === 'Home' ? 'home' : event.key === 'End' ? 'tasks' : value === 'home' ? 'tasks' : 'home';
        selectTab(next);
        tabsRef.current[next]?.focus();
      }}>{t(`skillpubs.tab.${value}`)}</button>)}
    </div></div>
    <section id="skillpubs-panel-home" role="tabpanel" aria-labelledby="skillpubs-tab-home" hidden={tab !== 'home'} tabIndex={0}>{tab === 'home' && <SkillPubsIntro />}</section>
    <section id="skillpubs-panel-tasks" role="tabpanel" aria-labelledby="skillpubs-tab-tasks" hidden={tab !== 'tasks'} tabIndex={0}>{tab === 'tasks' && <ChannelTasks />}</section>
  </div></AppShell>;
}
