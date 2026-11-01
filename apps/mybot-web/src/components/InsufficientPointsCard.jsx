import { translate } from '../lib/i18n.js';

export default function InsufficientPointsCard({ onRecharge, disabled = false }) {
  return (
    <div className="ask-card insufficient-points-card" role="group" aria-labelledby="insufficient-points-title">
      <p id="insufficient-points-title" className="ask-question">{translate('chat.insufficientPointsTitle')}</p>
      <p className="insufficient-points-hint">{translate('chat.insufficientPointsHint')}</p>
      <div className="insufficient-points-actions">
        <button type="button" className="primary insufficient-points-recharge" disabled={disabled} onClick={onRecharge}>
          {translate('chat.insufficientPointsAction')}
        </button>
      </div>
    </div>
  );
}
