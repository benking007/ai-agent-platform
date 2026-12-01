import { useEffect, useState } from 'react';
import { adminText } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, JsonView, Status, useBusy } from './ui.jsx';

export default function OpsPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [date, setDate] = useState('today');
  const [stats, setStats] = useState(null);
  const [failed, setFailed] = useState([]);
  const [success, setSuccess] = useState([]);
  const [detail, setDetail] = useState(null);
  const [filePath, setFilePath] = useState('');
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function load(nextDate = date) {
    const [statsBody, failedBody, successBody] = await Promise.all([
      adminApi.automationStats({ date: nextDate }),
      adminApi.failedRuns({ date: nextDate, limit: 30 }),
      adminApi.successRuns({ date: nextDate, limit: 30 }),
    ]);
    setStats(statsBody);
    setFailed(failedBody?.runs || []);
    setSuccess(successBody?.runs || []);
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  function open(kind, id) {
    return run(async () => {
      const body = kind === 'log' ? await adminApi.runLog(id) : await adminApi.runDetail(id);
      setDetail({ id, kind, body });
    });
  }

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Block title={text('全站自动化', 'Site-wide automations')} hint={text('看全站运行，不是某个 Bot 自己的日程。', 'Site-wide runs, separate from one bot’s own routines.')}>
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(() => load(date), text('已刷新', 'Refreshed')); }}>
          <input value={date} onChange={(event) => setDate(event.target.value)} aria-label={text('日期', 'Date')} placeholder="today" />
          <button type="submit" disabled={busy}>{text('刷新', 'Refresh')}</button>
        </form>
        {stats ? (
          <dl className="admin-stats">
            <div><dt>{text('任务', 'Tasks')}</dt><dd>{stats.task_total}</dd></div>
            <div><dt>{text('成功', 'Success')}</dt><dd>{stats.today_success}</dd></div>
            <div><dt>{text('部分', 'Partial')}</dt><dd>{stats.today_partial}</dd></div>
            <div><dt>{text('失败', 'Failed')}</dt><dd>{stats.today_failed}</dd></div>
            <div><dt>{text('进行中', 'Running')}</dt><dd>{stats.today_running}</dd></div>
          </dl>
        ) : null}
        <RunTable title={text('失败', 'Failed')} rows={failed} text={text} busy={busy} onOpen={open} />
        <RunTable title={text('成功', 'Success')} rows={success} text={text} busy={busy} onOpen={open} />
        {detail ? (
          <div>
            <h3>{detail.kind} · {detail.id}</h3>
            {typeof detail.body?.log === 'string' ? <pre className="admin-json">{detail.body.log}</pre> : <JsonView value={detail.body} />}
            <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(async () => setDetail({ id: detail.id, kind: 'file', body: await adminApi.runFile(detail.id, filePath) })); }}>
              <input value={filePath} onChange={(event) => setFilePath(event.target.value)} placeholder={text('运行目录中的相对路径', 'Relative path in the run directory')} aria-label={text('运行文件', 'Run file')} />
              <button type="submit" disabled={busy}>{text('打开文件', 'Open file')}</button>
            </form>
          </div>
        ) : null}
      </Block>
    </div>
  );
}

function RunTable({ title, rows, text, busy, onOpen }) {
  return (
    <div>
      <h3>{title}</h3>
      <div className="admin-table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>{text('任务', 'Task')}</th>
              <th>{text('类型', 'Type')}</th>
              <th>{text('结果', 'Result')}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.run_id}>
                <td>{row.run_id}</td>
                <td>{row.task_name || row.task_id}</td>
                <td>{row.type}</td>
                <td>{row.outcome_status || row.error || row.warning || '—'}</td>
                <td className="admin-actions">
                  <button type="button" disabled={busy} onClick={() => onOpen('log', row.run_id)}>{text('日志', 'Log')}</button>
                  <button type="button" disabled={busy} onClick={() => onOpen('detail', row.run_id)}>{text('详情', 'Detail')}</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
