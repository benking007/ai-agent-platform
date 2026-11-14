import { useState } from 'react';
import { useTranslation } from './PreferencesProvider.jsx';
import { approvalText, toolApprovalOpen } from '../lib/approvals.js';
import '../styles/approvals.css';

export default function ToolApprovalCard({ card, busy, onDecide }) {
  const { language } = useTranslation();
  const text = (key) => approvalText(language, key);
  const [remember, setRemember] = useState(false);
  const open = toolApprovalOpen(card);
  const meta = [card.category_label, card.origin_label && `${text('origin')}：${card.origin_label}`].filter(Boolean);
  return (
    <div className={`ask-block tool-approval-block${open ? '' : ' answered'}`}>
      <div className="ask-card" role="group" aria-label={`${text('cardTitle')} · ${card.title}`}>
        <div className="ask-head">
          <div className="ask-title-col">
            <p className="ask-kicker">{open ? text('cardTitle') : text(`status.${card.status}`)}</p>
            <p className="ask-question">{card.title}</p>
            {meta.length ? <p className="tool-approval-meta">{meta.join(' · ')}</p> : null}
          </div>
        </div>
        {card.external_trigger && open ? <p className="tool-approval-warning" role="note">{text('externalTrigger')}</p> : null}
        {card.fields.length ? (
          <dl className="tool-approval-fields">
            {card.fields.map((field, index) => (
              <div key={`${field.label}-${index}`} className="tool-approval-field">
                <dt>{field.label}</dt>
                <dd>{field.value}</dd>
              </div>
            ))}
          </dl>
        ) : null}
        {open ? (
          <>
            <label className="tool-approval-remember">
              <input type="checkbox" checked={remember} disabled={busy} onChange={(event) => setRemember(event.target.checked)} />
              <span>{text('remember')}</span>
            </label>
            <div className="tool-approval-actions">
              <button type="button" className="tool-approval-btn" disabled={busy} onClick={() => onDecide(card, 'reject', remember)}>
                {text('reject')}
              </button>
              <button type="button" className="tool-approval-btn is-primary" disabled={busy} onClick={() => onDecide(card, 'approve', remember)}>
                {busy ? text('working') : text('approve')}
              </button>
            </div>
          </>
        ) : null}
        {!open && card.result_preview ? (
          <details className="tool-approval-result">
            <summary>{text('resultLabel')}</summary>
            <pre>{card.result_preview}</pre>
          </details>
        ) : null}
      </div>
    </div>
  );
}
