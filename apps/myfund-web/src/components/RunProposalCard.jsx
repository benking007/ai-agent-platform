import { useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  buildProposalPayload,
  normalizeRunProposal,
  proposalSuccessToast,
  scheduleText,
  templateBadge,
  truncateProposalDesc,
} from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';

export default function RunProposalCard({ run, proposal: proposalProp, onResolved }) {
  const { t } = useTranslation();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const proposal = proposalProp || normalizeRunProposal(run);
  if (!run || !proposal) return null;

  const badge = templateBadge(proposal.task_type);
  const freq = scheduleText({
    schedule_type: proposal.schedule_type,
    schedule_value: proposal.schedule_value,
    timezone: proposal.timezone,
  });
  const desc = truncateProposalDesc(proposal.description);

  const submit = async (action) => {
    setSaving(true);
    setError('');
    try {
      const resp = await automationsApi.decideProposal(run.id, buildProposalPayload(action));
      const toast = proposalSuccessToast(action, resp?.applied, t);
      onResolved?.({ toast, action, resp, proposalStatus: action === 'ignore' ? 'ignored' : 'applied' });
    } catch (err) {
      setError(err.message || t('common.operationFailed'));
      setSaving(false);
    }
  };

  return (
    <div className="art-confirm-card art-proposal-card">
      <div className="art-confirm-card-main">
        <h3 className="art-confirm-card-title">{t('automationProposal.title')}</h3>
        <p className="art-confirm-card-desc">{t('automationProposal.hint')}</p>
        <div className="art-proposal-fields">
          <div className="art-proposal-row">
            <span className="art-proposal-k">{t('automations.name')}</span>
            <span className="art-proposal-v">{proposal.name || '—'}</span>
          </div>
          <div className="art-proposal-row">
            <span className="art-proposal-k">{t('automations.type')}</span>
            <span className="art-proposal-v">
              {badge && <span className="auto-tpl-badge sm">{badge}</span>}
              <span>{proposal.task_type || '—'}</span>
            </span>
          </div>
          <div className="art-proposal-row">
            <span className="art-proposal-k">{t('automations.frequency')}</span>
            <span className="art-proposal-v">{freq}</span>
          </div>
          {proposal.symbols.length > 0 && (
            <div className="art-proposal-row">
                <span className="art-proposal-k">{t('dashboard.symbolLabel')}</span>
              <span className="art-proposal-v art-proposal-chips">
                {proposal.symbols.map((sym) => (
                  <span key={sym} className="art-proposal-chip">{sym}</span>
                ))}
              </span>
            </div>
          )}
          {desc && (
            <div className="art-proposal-row art-proposal-row-desc">
              <span className="art-proposal-k">{t('automations.description')}</span>
              <span className="art-proposal-v art-proposal-desc">{desc}</span>
            </div>
          )}
        </div>
      </div>
      <div className="art-confirm-card-dock">
        {error && <div className="art-confirm-card-error">{error}</div>}
        <div className="art-confirm-card-actions">
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit('apply')}
            disabled={saving}
          >
            {saving ? t('common.submitting') : t('automationProposal.apply')}
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => submit('ignore')}
            disabled={saving}
          >
            {saving ? t('common.submitting') : t('automationProposal.ignore')}
          </button>
        </div>
      </div>
    </div>
  );
}
