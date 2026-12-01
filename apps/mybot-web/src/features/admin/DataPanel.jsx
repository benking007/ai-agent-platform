import { useEffect, useState } from 'react';
import { adminText, fundPolicyPutBody, parseJsonObject } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, Editor, Status, useBusy } from './ui.jsx';

export default function DataPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [policy, setPolicy] = useState('');
  const [filters, setFilters] = useState({ q: '', source: '', type: '', enabled: '' });
  const [factors, setFactors] = useState([]);
  const [factorCount, setFactorCount] = useState(0);
  const [reviewed, setReviewed] = useState('');
  const [verified, setVerified] = useState('');
  const [badcases, setBadcases] = useState([]);
  const [note, setNote] = useState('');
  const [owner, setOwner] = useState('');
  const [fixVersion, setFixVersion] = useState('');
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function loadFactors(next = filters) {
    const body = await adminApi.factors({
      q: next.q,
      source: next.source,
      type: next.type,
      enabled: next.enabled === '' ? undefined : next.enabled,
      page: 1,
      page_size: 50,
    });
    setFactors(body?.items || []);
    setFactorCount(Number(body?.total ?? body?.count ?? 0));
  }

  async function loadBadcases(nextReviewed = reviewed, nextVerified = verified) {
    const body = await adminApi.badcases({
      reviewed: nextReviewed === '' ? undefined : nextReviewed,
      verified: nextVerified === '' ? undefined : nextVerified,
      limit: 50,
    });
    setBadcases(body?.items || []);
  }

  useEffect(() => {
    let live = true;
    Promise.all([adminApi.fundPolicy(), loadFactors(), loadBadcases()]).then(([snapshot]) => {
      if (!live) return;
      setPolicy(JSON.stringify(snapshot?.policy || {}, null, 2));
    }).catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Block title={text('基金估算策略', 'Fund estimation policy')} hint={text('保存的是策略覆盖本身。估算、净值和穿透都会读它。', 'Save the policy override. Estimates, NAV, and look-through all read it.')}>
        <Editor value={policy} onChange={setPolicy} />
        <button type="button" disabled={busy} onClick={() => run(async () => { const saved = await adminApi.saveFundPolicy(fundPolicyPutBody(parseJsonObject(policy, 'fund_policy'))); setPolicy(JSON.stringify(saved?.policy || parseJsonObject(policy, 'fund_policy'), null, 2)); }, text('基金策略已保存', 'Fund policy saved'))}>{text('保存基金策略', 'Save fund policy')}</button>
      </Block>
      <Block title={text('因子目录', 'Factor catalog')} hint={text('只读。用来核对可调用因子。', 'Read only. Use it to inspect callable factors.')}>
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(() => loadFactors()); }}>
          <input value={filters.q} onChange={(event) => setFilters({ ...filters, q: event.target.value })} placeholder={text('搜索', 'Search')} aria-label={text('搜索因子', 'Search factors')} />
          <input value={filters.source} onChange={(event) => setFilters({ ...filters, source: event.target.value })} placeholder="source" aria-label="source" />
          <input value={filters.type} onChange={(event) => setFilters({ ...filters, type: event.target.value })} placeholder="type" aria-label="type" />
          <select aria-label={text('是否启用', 'Enabled')} value={filters.enabled} onChange={(event) => setFilters({ ...filters, enabled: event.target.value })}>
            <option value="">{text('全部', 'All')}</option>
            <option value="true">{text('启用', 'Enabled')}</option>
            <option value="false">{text('停用', 'Disabled')}</option>
          </select>
          <button type="submit" disabled={busy}>{text('查询', 'Query')}</button>
          <span className="admin-muted">{factorCount}</span>
        </form>
        <ul className="admin-list">
          {factors.map((item) => (
            <li key={item.factor_key || item.key || item.display_name}>
              <strong>{item.display_name || item.factor_key}</strong>
              <span className="admin-muted">{item.factor_key} · {item.source || ''} · {item.factor_type || item.type || ''}</span>
            </li>
          ))}
        </ul>
      </Block>
      <Block title={text('筛选坏例', 'Screen bad cases')} hint={text('标记已审，并填写核销。', 'Mark a case reviewed, then record verification.')}>
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(() => loadBadcases()); }}>
          <select aria-label={text('审核', 'Reviewed')} value={reviewed} onChange={(event) => setReviewed(event.target.value)}>
            <option value="">{text('审核不限', 'Any review')}</option>
            <option value="false">{text('未审', 'Unreviewed')}</option>
            <option value="true">{text('已审', 'Reviewed')}</option>
          </select>
          <select aria-label={text('核销', 'Verified')} value={verified} onChange={(event) => setVerified(event.target.value)}>
            <option value="">{text('核销不限', 'Any verification')}</option>
            <option value="false">{text('未核销', 'Unverified')}</option>
            <option value="true">{text('已核销', 'Verified')}</option>
          </select>
          <button type="submit" disabled={busy}>{text('刷新', 'Refresh')}</button>
        </form>
        <div className="admin-row">
          <input value={note} onChange={(event) => setNote(event.target.value)} placeholder={text('备注', 'Note')} aria-label={text('备注', 'Note')} />
          <input value={owner} onChange={(event) => setOwner(event.target.value)} placeholder={text('负责人', 'Owner')} aria-label={text('负责人', 'Owner')} />
          <input value={fixVersion} onChange={(event) => setFixVersion(event.target.value)} placeholder={text('修复版本', 'Fix version')} aria-label={text('修复版本', 'Fix version')} />
        </div>
        <ul className="admin-list">
          {badcases.map((item) => (
            <li key={item.id}>
              <strong>#{item.id} {item.fail_code || item.tool || ''}</strong>
              <span className="admin-muted">{item.fail_category || ''} · {item.reviewed ? text('已审', 'Reviewed') : text('未审', 'Unreviewed')} · {item.verified ? text('已核销', 'Verified') : text('未核销', 'Unverified')}</span>
              <span className="admin-actions">
                <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.reviewBadcase(item.id, { review_note: note || null }); await loadBadcases(); }, text('已标记审核', 'Marked reviewed'))}>{text('标记已审', 'Mark reviewed')}</button>
                <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.verifyBadcase(item.id, { verified: true, review_note: note || null, owner: owner || null, fix_version: fixVersion || null }); await loadBadcases(); }, text('已核销', 'Verified'))}>{text('核销', 'Verify')}</button>
              </span>
            </li>
          ))}
        </ul>
      </Block>
    </div>
  );
}
