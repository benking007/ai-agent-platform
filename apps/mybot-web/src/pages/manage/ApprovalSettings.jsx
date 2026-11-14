import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { mybotsApi } from '../../api.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import {
  APPROVAL_MODES,
  approvalText,
  normalizePolicy,
  normalizeToolApproval,
  policyPayload,
  setToolRule,
  toolRule,
} from '../../lib/approvals.js';
import ManageScaffold from './ManageScaffold.jsx';
import '../../styles/approvals.css';

export default function ApprovalSettings() {
  const { id: botId } = useParams();
  const { language } = useTranslation();
  const text = (key) => approvalText(language, key);
  const [view, setView] = useState({ botId, phase: 'loading', policy: normalizePolicy(null), tools: [], pending: [] });
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState('');
  const generation = useRef(0);
  const current = view.botId === botId ? view : { phase: 'loading', policy: normalizePolicy(null), tools: [], pending: [] };

  useEffect(() => {
    const gen = ++generation.current;
    const controller = new AbortController();
    setNotice('');
    setView({ botId, phase: 'loading', policy: normalizePolicy(null), tools: [], pending: [] });
    Promise.all([
      mybotsApi.approvalPolicy(botId, { signal: controller.signal }),
      mybotsApi.toolApprovals(botId, { signal: controller.signal }).catch(() => ({ items: [] })),
    ]).then(([policyData, pendingData]) => {
      if (controller.signal.aborted || generation.current !== gen) return;
      setView({
        botId,
        phase: 'ready',
        policy: normalizePolicy(policyData?.policy),
        tools: Array.isArray(policyData?.tools) ? policyData.tools : [],
        pending: (Array.isArray(pendingData?.items) ? pendingData.items : []).map(normalizeToolApproval).filter(Boolean),
      });
    }).catch(() => {
      if (!controller.signal.aborted && generation.current === gen) {
        setView({ botId, phase: 'error', policy: normalizePolicy(null), tools: [], pending: [] });
      }
    });
    return () => { controller.abort(); generation.current += 1; };
  }, [botId, attempt]);

  function update(policy) {
    setNotice('');
    setView((previous) => previous.botId !== botId ? previous : { ...previous, policy });
  }

  async function save() {
    if (saving || current.phase !== 'ready') return;
    const gen = generation.current;
    setSaving(true);
    setNotice('');
    try {
      const data = await mybotsApi.saveApprovalPolicy(botId, policyPayload(current.policy));
      if (generation.current !== gen) return;
      setView((previous) => previous.botId !== botId ? previous : { ...previous, policy: normalizePolicy(data?.policy) });
      setNotice('saved');
    } catch {
      if (generation.current === gen) setNotice('saveFailed');
    } finally {
      if (generation.current === gen) setSaving(false);
    }
  }

  const { policy } = current;
  return <ManageScaffold title={text('title')} backTo={`/${botId}/manage`}>
    <section className="approval-settings" aria-label={text('title')} aria-busy={current.phase === 'loading'}>
      <p className="manage-muted">{text('intro')}</p>
      {current.phase === 'loading' ? <p className="manage-muted" role="status">{text('loading')}</p> : null}
      {current.phase === 'error' ? <div role="alert"><p className="approval-settings-error">{text('loadFailed')}</p><button type="button" onClick={() => setAttempt((value) => value + 1)}>{text('retry')}</button></div> : null}
      {current.phase === 'ready' ? <>
        {current.pending.length ? <div>
          <h2>{text('pendingLabel')}</h2>
          <ul className="approval-pending-list">
            {current.pending.map((card) => <li key={card.approval_id} className="approval-pending-row">
              <span>{card.title}<small>{[card.origin_label, card.category_label].filter(Boolean).join(' · ')}</small></span>
              <Link to={`/${botId}`}>{text('openChat')}</Link>
            </li>)}
          </ul>
        </div> : null}
        <fieldset className="approval-mode-fieldset">
          <legend><h2>{text('modeLabel')}</h2></legend>
          <ul className="approval-mode-list">
            {APPROVAL_MODES.map((mode) => <li key={mode}>
              <label className={`approval-mode${policy.mode === mode ? ' is-selected' : ''}`}>
                <input type="radio" name="approval-mode" value={mode} checked={policy.mode === mode} disabled={saving} onChange={() => update({ ...policy, mode })} />
                <strong>{text(`mode.${mode}`)}</strong>
                <span>{text(`mode.${mode}Hint`)}</span>
              </label>
            </li>)}
          </ul>
        </fieldset>
        <label className="approval-strict">
          <input type="checkbox" checked={policy.external_strict} disabled={saving} onChange={(event) => update({ ...policy, external_strict: event.target.checked })} />
          <span><strong>{text('strictLabel')}</strong><p>{text('strictHint')}</p></span>
        </label>
        <div>
          <h2>{text('toolsLabel')}</h2>
          <p className="manage-muted">{text('toolsHint')}</p>
          {current.tools.length === 0 ? <p className="manage-muted">{text('toolsEmpty')}</p> : null}
          <ul className="approval-tool-list">
            {current.tools.map((tool) => <li key={tool.name} className="approval-tool-row">
              <span>{tool.label || tool.name}<small>{tool.category_label}</small></span>
              <select aria-label={`${tool.label || tool.name} · ${text('toolsLabel')}`} value={toolRule(policy, tool.name)} disabled={saving} onChange={(event) => update(setToolRule(policy, tool.name, event.target.value))}>
                {['default', 'allow', 'block'].map((rule) => <option key={rule} value={rule}>{text(`rule.${rule}`)}</option>)}
              </select>
            </li>)}
          </ul>
        </div>
        <div className="approval-settings-actions">
          <button type="button" className="tool-approval-btn is-primary" disabled={saving} onClick={() => void save()}>{text(saving ? 'saving' : 'save')}</button>
          {notice ? <span role={notice === 'saveFailed' ? 'alert' : 'status'} className={notice === 'saveFailed' ? 'approval-settings-error' : 'manage-muted'}>{text(notice)}</span> : null}
        </div>
      </> : null}
    </section>
  </ManageScaffold>;
}
