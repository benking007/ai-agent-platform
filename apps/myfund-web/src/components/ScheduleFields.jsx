import { FREQ_OPTIONS, PLAN_OPTIONS, WEEKDAYS } from '../lib/automationUtils.js';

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
  const showFreq = planType === 'repeat';
  const showTime = planType === 'once' || freq === 'daily' || freq === 'weekly';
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
        <label className="field-label" htmlFor={`${idPrefix}-plan`}>计划类型</label>
        <div className="select-wrap">
          <select
            id={`${idPrefix}-plan`}
            className="input select-input"
            value={planType}
            onChange={(e) => setPlanType(e.target.value)}
          >
            {PLAN_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </select>
        </div>
      </div>
      {showFreq && (
        <div className="field-block">
          <label className="field-label" htmlFor={`${idPrefix}-freq`}>执行频率</label>
          <div className="select-wrap">
            <select
              id={`${idPrefix}-freq`}
              className="input select-input"
              value={freq}
              onChange={(e) => setFreq(e.target.value)}
            >
              {FREQ_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          </div>
        </div>
      )}
      {showWeekly && (
        <div className="field-block">
          <span className="field-label">星期几</span>
          <div className="chip-row">
            {WEEKDAYS.map((d) => (
              <button
                key={d.value}
                type="button"
                className={`chip${(weekdays || []).includes(d.value) ? ' on' : ''}`}
                onClick={() => toggleDay(d.value)}
              >
                {d.label}
              </button>
            ))}
          </div>
        </div>
      )}
      {showTime && (
        <div className="field-block">
          <label className="field-label" htmlFor={`${idPrefix}-time`}>时间</label>
          <div className="time-wrap">
            <input
              id={`${idPrefix}-time`}
              className="input"
              type="time"
              value={time}
              onChange={(e) => setTime(e.target.value)}
            />
          </div>
          <p className="modal-help">时区固定 Asia/Shanghai。</p>
        </div>
      )}
      {showInterval30 && (
        <p className="modal-help">每 30 分钟执行一次。调度按 interval=30m，时区 Asia/Shanghai。</p>
      )}
      {showHourly && (
        <p className="modal-help">每小时第 0 分执行（interval=1h）。时区 Asia/Shanghai。</p>
      )}
      {showCustom && (
        <div className="field-block">
          <label className="field-label" htmlFor={`${idPrefix}-cron`}>cron 表达式</label>
          <input
            id={`${idPrefix}-cron`}
            className="input"
            value={cronExpr}
            onChange={(e) => setCronExpr(e.target.value)}
            placeholder="0 8 * * *"
          />
          <p className="modal-help">五段 cron（分 时 日 月 周），时区固定 Asia/Shanghai。</p>
        </div>
      )}
    </>
  );
}
