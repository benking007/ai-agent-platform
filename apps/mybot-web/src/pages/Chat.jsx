import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../api.js';
import { threadItems } from '../lib/thread.js';

function initial(name) {
  const text = String(name || '').trim();
  return text ? text.slice(0, 1) : '?';
}

export default function Chat() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [runs, setRuns] = useState([]);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [manager, setManager] = useState(false);
  const [sending, setSending] = useState(false);

  const loadBots = useCallback(async () => {
    const data = await mybotsApi.list();
    const next = data.bots || [];
    setBots(next);
    return next;
  }, []);

  const loadRuns = useCallback(async (botId) => {
    const data = await mybotsApi.runs(botId);
    setRuns(data.runs || []);
  }, []);

  useEffect(() => {
    let cancelled = false;
    loadBots()
      .then((next) => {
        if (cancelled) return;
        if (!id && next[0]) navigate(`/${next[0].id}`, { replace: true });
        if (!id && !next.length) navigate('/new', { replace: true });
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || '加载失败');
      });
    return () => {
      cancelled = true;
    };
  }, [id, loadBots, navigate]);

  useEffect(() => {
    if (!id) return undefined;
    let cancelled = false;
    loadRuns(id).catch((err) => {
      if (!cancelled) setError(err.message || '加载失败');
    });
    return () => {
      cancelled = true;
    };
  }, [id, loadRuns]);

  const bot = bots.find((item) => String(item.id) === String(id));
  const running = runs.some((run) => run.status === 'running' || run.status === 'queued');

  useEffect(() => {
    if (!id || !running) return undefined;
    const timer = setInterval(() => {
      loadRuns(id).catch(() => {});
    }, 1000);
    return () => clearInterval(timer);
  }, [id, running, loadRuns]);

  async function send(event) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || !id || sending) return;
    setSending(true);
    setError('');
    setDraft('');
    try {
      await mybotsApi.send(id, text);
      await loadRuns(id);
    } catch (err) {
      setError(err.message || '发送失败');
      setDraft(text);
    } finally {
      setSending(false);
    }
  }

  const items = threadItems(runs);

  return (
    <div className="shell">
      <nav className="top">
        <span className="mark">mybot</span>
        <button type="button" className="text" onClick={() => { setToken(''); navigate('/login', { replace: true }); }}>
          退出
        </button>
      </nav>
      <div className="body">
        <aside className="rail">
          {bots.map((item) => (
            <Link
              key={item.id}
              to={`/${item.id}`}
              className={String(item.id) === String(id) ? 'avatar on' : 'avatar'}
              title={item.name}
            >
              {initial(item.name)}
            </Link>
          ))}
          <Link to="/new" className="avatar add">+</Link>
        </aside>
        <section className="thread">
          {bot ? (
            <button type="button" className="chip" onClick={() => setManager(true)}>
              <span className="chip-avatar">{initial(bot.name)}</span>
              <span>{bot.name}</span>
            </button>
          ) : null}
          <div className="stream">
            {items.map((item, index) => (
              item.role === 'status' ? (
                <div key={`status-${index}`} className="status-row">
                  <span className="chip-avatar">{initial(bot?.name)}</span>
                  <span>{item.text}</span>
                </div>
              ) : (
                <div key={`${item.role}-${index}`} className={item.role === 'user' ? 'bubble user' : 'bubble bot'}>
                  {item.text}
                </div>
              )
            ))}
            {error ? <p className="error">{error}</p> : null}
          </div>
          <form className="composer" onSubmit={send}>
            <input
              value={draft}
              placeholder="跟这个 bot 说一句"
              onChange={(event) => setDraft(event.target.value)}
              disabled={!bot || !bot.enabled}
            />
            <button type="submit" className={draft.trim() ? 'send on' : 'send'} disabled={!draft.trim() || !bot}>
              ↑
            </button>
          </form>
        </section>
      </div>
      {manager && bot ? (
        <div className="shade" onClick={() => setManager(false)}>
          <div className="manager" onClick={(event) => event.stopPropagation()}>
            <div className="manager-head">
              <strong>详情</strong>
              <button type="button" className="text" onClick={() => setManager(false)}>关闭</button>
            </div>
            <ul className="history">
              {[...runs].reverse().map((run) => (
                <li key={run.id}>
                  <span>{run.created_at}</span>
                  <span>{run.status}</span>
                  <p>{run.user_message}</p>
                  {run.answer ? <p>{run.answer}</p> : null}
                </li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </div>
  );
}
