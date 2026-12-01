import { useEffect, useState } from 'react';
import { MICRO_LIMIT_KEYS, adminText, microResearchPutBody } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, JsonView, Status, useBusy } from './ui.jsx';

export default function MicroPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [limits, setLimits] = useState({});
  const [bounds, setBounds] = useState({});
  const [vision, setVision] = useState('advisory');
  const [health, setHealth] = useState(null);
  const [probe, setProbe] = useState(null);
  const [hours, setHours] = useState(24);
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function load() {
    const [budget, quality] = await Promise.all([adminApi.micro(), adminApi.microQuality()]);
    setLimits(budget?.config || {});
    setBounds(budget?.bounds || {});
    setVision(quality?.vision_mode || quality?.config?.vision_mode || 'advisory');
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Block title={text('微投研预算', 'Micro research budget')} hint={text('只作用于之后新建的微投研。进行中的任务不变。', 'Applies to micro research created after the save. Running jobs keep their snapshot.')}>
        <div className="admin-form">
          {MICRO_LIMIT_KEYS.map((key) => (
            <label key={key}>
              {key}
              <input
                type="number"
                value={limits[key] ?? ''}
                min={bounds[key]?.min}
                max={bounds[key]?.max}
                onChange={(event) => setLimits((current) => ({ ...current, [key]: event.target.value === '' ? '' : Number(event.target.value) }))}
              />
            </label>
          ))}
        </div>
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveMicro(microResearchPutBody(limits)); await load(); }, text('预算已保存', 'Budget saved'))}>{text('保存预算', 'Save budget')}</button>
      </Block>
      <Block title={text('画面质量', 'Vision quality')} hint={text('off 不看图，advisory 只提示，required 不通过就不能交付。', 'off skips vision, advisory warns, required blocks delivery until the check passes.')}>
        <select aria-label="vision_mode" value={vision} onChange={(event) => setVision(event.target.value)}>
          <option value="off">off</option>
          <option value="advisory">advisory</option>
          <option value="required">required</option>
        </select>
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveMicroQuality(vision); await load(); }, text('画面质量已保存', 'Vision quality saved'))}>{text('保存画面质量', 'Save vision quality')}</button>
      </Block>
      <Block title={text('健康与浏览器探测', 'Health and browser probe')}>
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(async () => setHealth(await adminApi.microHealth(Number(hours) || 24))); }}>
          <label>{text('小时', 'Hours')}<input type="number" min="1" max="336" value={hours} onChange={(event) => setHours(event.target.value)} /></label>
          <button type="submit" disabled={busy}>{text('查看健康', 'Load health')}</button>
          <button type="button" disabled={busy} onClick={() => run(async () => setProbe(await adminApi.microProbe()))}>{text('探测浏览器', 'Probe browser')}</button>
        </form>
        {health ? <JsonView value={health} /> : null}
        {probe ? <JsonView value={probe} /> : null}
      </Block>
    </div>
  );
}
