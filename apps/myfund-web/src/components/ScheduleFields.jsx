import { FREQ_OPTIONS, PLAN_OPTIONS, WEEKDAYS } from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';

export default function ScheduleFields({
  planType,
  setPlanType,
  freq,
  setFreq,
  time,
  setTime,
  weekdays,
  setWeekdays,
  cronExpr,
  setCronExpr,
  idPrefix = 'auto',
}) {
  const { t } = useTranslation();
  const showFreq = planType === 'repeat';
  const showTime = planType === 'once' || (showFreq && (freq === 'daily' || freq === 'weekly'));
  const showWeekly = showFreq && freq === 'weekly';
  const showInterval30 = showFreq && freq === '30m';
  const showHourly = showFreq && freq === 'hourly';
  const showCustom = showFreq && freq === 'custom';

  const toggleDay = (value) => {
    setWeekdays((prev) => {
      const cur = Array.isArray(prev) ? prev : [];
      if (cur.includes(value)) {
        const next = cur.filter((d) => d !== value);
        return next.length ? next : cur;
      }
      return [...cur, value];
    });
  };

  return (
    <>
      <div className="field-block">
        <label className="field-label" htmlFor={`${idPrefix}-plan`}>{t('automations.scheduleType')}</label>
        <div className="select-wrap">
          <select
            id={`${idPrefix}-plan`}
            className="input select-input"
            value={planType}
            onChange={(e) => setPlanType(e.target.value)}
          >
            {PLAN_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{t(o.labelKey)}</option>
            ))}
          </select>
        </div>
      </div>
      {planType === 'manual' && (
        <p className="modal-help">{t('automations.manualHint')}</p>
      )}
      {showFreq && (
        <div className="field-block">
          <label className="field-label" htmlFor={`${idPrefix}-freq`}>{t('automations.frequency')}</label>
          <div className="select-wrap">
            <select
              id={`${idPrefix}-freq`}
              className="input select-input"
              value={freq}
              onChange={(e) => setFreq(e.target.value)}
            >
              {FREQ_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{t(o.labelKey)}</option>
              ))}
            </select>
          </div>
        </div>
      )}
      {showWeekly && (
        <div className="field-block">
          <span className="field-label">{t('automations.weekdays')}</span>
          <div className="chip-row">
            {WEEKDAYS.map((d) => (
              <button
                key={d.value}
                type="button"
                className={`chip${(weekdays || []).includes(d.value) ? ' on' : ''}`}
                onClick={() => toggleDay(d.value)}
              >
                {t(d.labelKey)}
              </button>
            ))}
          </div>
        </div>
      )}
      {showTime && (
        <div className="field-block">
          <label className="field-label" htmlFor={`${idPrefix}-time`}>{t('automations.time')}</label>
          <div className="time-wrap">
            <input
              id={`${idPrefix}-time`}
              className="input"
              type="time"
              value={time}
              onChange={(e) => setTime(e.target.value)}
            />
          </div>
          <p className="modal-help">{t('automations.timezoneHint')}</p>
        </div>
      )}
      {showInterval30 && (
        <p className="modal-help">{t('automations.interval30mHint')}</p>
      )}
      {showHourly && (
        <p className="modal-help">{t('automations.hourlyHint')}</p>
      )}
      {showCustom && (
        <div className="field-block">
          <label className="field-label" htmlFor={`${idPrefix}-cron`}>{t('automations.cron')}</label>
          <input
            id={`${idPrefix}-cron`}
            className="input"
            value={cronExpr}
            onChange={(e) => setCronExpr(e.target.value)}
            placeholder="0 8 * * *"
          />
          <p className="modal-help">{t('automations.cronHint')}</p>
        </div>
      )}
    </>
  );
}
