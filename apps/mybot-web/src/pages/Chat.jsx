import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { mybotsApi, setToken } from '../api.js';
import { applyPendingChoice, splitAskUser, threadItems } from '../lib/thread.js';

const LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';

function initial(name) {
  const text = String(name || '').trim();
  return text ? text.slice(0, 1) : '?';
}

function BotMarkdown({ text }) {
  if (!text) return null;
  return (
    <div className="markdown-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}

function AskCard({ ask, disabled, onChoose, onDismiss, answered, selected }) {
  return (
    <div className={`ask-block${answered ? ' answered' : ''}`}>
      <div className="ask-card">
        <div className="ask-head">
          <p className="ask-question">{ask.question}</p>
          {answered ? null : (
            <button type="button" className="ask-x" aria-label="关闭" onClick={onDismiss}>
              ×
            </button>
          )}
        </div>
        <div className="ask-choices">
          {ask.choices.map((choice, index) => {
            const picked = answered && selected === choice;
            return (
              <button
                key={choice}
                type="button"
                className={`ask-choice${picked ? ' picked' : ''}`}
                disabled={disabled || answered}
                onClick={() => onChoose(choice)}
              >
                <span className="ask-letter">{LETTERS[index] || String(index + 1)}</span>
                <span>{choice}</span>
              </button>
            );
          })}
        </div>
      </div>
      {answered ? null : <p className="ask-hint">也可以在下面直接回复</p>}
    </div>
  );
}

function IconMenu() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M4 7h16M4 12h16M4 17h16" />
    </svg>
  );
}

function IconSend() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M3.4 11.2 20.1 3.7c.7-.3 1.4.4 1.1 1.1l-7.5 16.7c-.3.7-1.3.6-1.5-.2l-1.8-6.6-6.6-1.8c-.8-.2-.9-1.2-.2-1.5z" />
    </svg>
  );
}

function resizeComposer(node) {
  if (!node) return;
  node.style.height = 'auto';
  node.style.height = `${Math.min(node.scrollHeight, 160)}px`;
}

export default function Chat() {
  const { id } = useParams();
  const navigate = useNavigate();
  const streamRef = useRef(null);
  const streamEndRef = useRef(null);
  const composerRef = useRef(null);
  const stickRef = useRef(true);
  const [bots, setBots] = useState([]);
  const [runs, setRuns] = useState([]);
  const [draft, setDraft] = useState('');
  const [error, setError] = useState('');
  const [manager, setManager] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const [pendingText, setPendingText] = useState('');
  const [hiddenAsks, setHiddenAsks] = useState({});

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
    setRuns([]);
    setHiddenAsks({});
    setPendingText('');
    setDrawerOpen(false);
    loadRuns(id).catch((err) => {
      if (!cancelled) setError(err.message || '加载失败');
    });
    return () => {
      cancelled = true;
    };
  }, [id, loadRuns]);

  const bot = bots.find((item) => String(item.id) === String(id));
  const running = runs.some((run) => run.status === 'running' || run.status === 'queued');
  const items = applyPendingChoice(threadItems(runs), pendingText);
  const lastUser = [...items].reverse().find((item) => item.role === 'user');
  const showPending = Boolean(pendingText) && lastUser?.text !== pendingText;
  const displayItems = showPending
    ? [...items, { role: 'user', text: pendingText }, { role: 'status', text: '正在思考' }]
    : items;

  useEffect(() => {
    if (!id || !running) return undefined;
    const timer = setInterval(() => {
      loadRuns(id).catch(() => {});
    }, 1000);
    return () => clearInterval(timer);
  }, [id, running, loadRuns]);

  useEffect(() => {
    if (!stickRef.current) return;
    streamEndRef.current?.scrollIntoView({ behavior: displayItems.length > 2 ? 'smooth' : 'auto' });
  }, [displayItems.length, pendingText, running, sending]);

  function onStreamScroll(event) {
    const node = event.currentTarget;
    stickRef.current = node.scrollHeight - node.scrollTop - node.clientHeight < 96;
  }

  async function sendText(text) {
    const value = String(text || '').trim();
    if (!value || !id || sending) return;
    setSending(true);
    setError('');
    setDraft('');
    setPendingText(value);
    stickRef.current = true;
    if (composerRef.current) {
      composerRef.current.style.height = 'auto';
    }
    try {
      await mybotsApi.send(id, value);
      await loadRuns(id);
    } catch (err) {
      setError(err.message || '发送失败');
      setDraft(value);
    } finally {
      setPendingText('');
      setSending(false);
    }
  }

  function send(event) {
    event.preventDefault();
    sendText(draft);
  }

  function onComposerKeyDown(event) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      sendText(draft);
    }
  }

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  return (
    <div className="app-shell chat-shell">
      <div className="chat-body">
        <aside className={`drawer${drawerOpen ? ' open' : ''}`} aria-label="bot 列表">
          <div className="drawer-head">
            <span className="mark">mybot</span>
            <button type="button" className="icon-btn menu-close" aria-label="关闭" onClick={() => setDrawerOpen(false)}>
              ×
            </button>
          </div>
          <div className="drawer-list">
            {bots.map((item) => (
              <Link
                key={item.id}
                to={`/${item.id}`}
                className={String(item.id) === String(id) ? 'bot-link on' : 'bot-link'}
                title={item.name}
                onClick={() => setDrawerOpen(false)}
              >
                <span className={String(item.id) === String(id) ? 'avatar on' : 'avatar'}>
                  {initial(item.name)}
                </span>
                <span>{item.name}</span>
              </Link>
            ))}
            <Link to="/new" className="drawer-new" onClick={() => setDrawerOpen(false)}>
              <span className="avatar add">+</span>
              <span>新 bot</span>
            </Link>
          </div>
          <div className="drawer-foot">
            <button type="button" className="text logout" onClick={logout}>
              退出登录
            </button>
          </div>
        </aside>
        {drawerOpen ? (
          <div className="drawer-backdrop" onClick={() => setDrawerOpen(false)} />
        ) : null}
        <div className="chat-main">
          <header className="app-top">
            <button
              type="button"
              className="icon-btn menu"
              aria-label="会话列表"
              onClick={() => setDrawerOpen(true)}
            >
              <IconMenu />
            </button>
            {bot ? (
              <button type="button" className="chat-title" onClick={() => setManager(true)}>
                <span className="chip-avatar">{initial(bot.name)}</span>
                <span>{bot.name}</span>
              </button>
            ) : (
              <span className="mark">mybot</span>
            )}
            <span className="top-spacer" />
          </header>
          <section className="thread">
          <div className="stream" ref={streamRef} onScroll={onStreamScroll}>
            {bot && displayItems.length === 0 ? (
              <div className="empty-chat">
                <div className="avatar">{initial(bot.name)}</div>
                <h2>{bot.name}</h2>
                <p>发一条消息，开始对话</p>
              </div>
            ) : (
              <div className="stream-spacer" aria-hidden="true" />
            )}
            {displayItems.map((item, index) => {
              if (item.role === 'status') {
                return (
                  <div key={`status-${index}`} className="status-row">
                    <span className="chip-avatar">{initial(bot?.name)}</span>
                    <span>{item.text || '正在思考'}</span>
                    <span className="dots" aria-hidden="true"><i /><i /><i /></span>
                  </div>
                );
              }
              if (item.role === 'user') {
                return (
                  <div key={`user-${index}`} className="bubble user">{item.text}</div>
                );
              }
              const askKey = `${index}:${item.ask?.question || ''}`;
              const showAsk = item.ask && (item.askAnswered || !hiddenAsks[askKey]);
              return (
                <div key={`bot-${index}`} className="bot-turn">
                  {item.text ? (
                    <div className="bubble bot">
                      <BotMarkdown text={item.text} />
                    </div>
                  ) : null}
                  {showAsk ? (
                    <AskCard
                      ask={item.ask}
                      disabled={sending}
                      answered={Boolean(item.askAnswered)}
                      selected={item.askChoice || ''}
                      onDismiss={() => setHiddenAsks((prev) => ({ ...prev, [askKey]: true }))}
                      onChoose={sendText}
                    />
                  ) : null}
                </div>
              );
            })}
            {error ? <p className="error">{error}</p> : null}
            <div ref={streamEndRef} />
          </div>
          <div className="composer-dock">
            {!bot?.enabled && bot ? <p className="composer-hint">这个 bot 已停用</p> : null}
            <form className="composer" onSubmit={send}>
              <textarea
                ref={composerRef}
                rows={1}
                value={draft}
                placeholder="跟这个 bot 说一句"
                onChange={(event) => {
                  setDraft(event.target.value);
                  resizeComposer(event.target);
                }}
                onKeyDown={onComposerKeyDown}
                disabled={!bot || !bot.enabled}
                enterKeyHint="send"
              />
              <button
                type="submit"
                className={draft.trim() ? 'send on' : 'send'}
                disabled={!draft.trim() || !bot || sending}
                aria-label="发送"
                title="发送"
              >
                <IconSend />
              </button>
            </form>
          </div>
        </section>
        </div>
      </div>
      {manager && bot ? (
        <div className="shade" onClick={() => setManager(false)}>
          <div className="manager" onClick={(event) => event.stopPropagation()}>
            <div className="manager-head">
              <strong>详情</strong>
              <button type="button" className="text" onClick={() => setManager(false)}>关闭</button>
            </div>
            <ul className="history">
              {[...runs].reverse().map((run) => {
                const answer = splitAskUser(run.answer || '');
                return (
                  <li key={run.id}>
                    <span>{run.created_at}</span>
                    <span>{run.status}</span>
                    <p>{run.user_message}</p>
                    {answer.text ? <BotMarkdown text={answer.text} /> : null}
                  </li>
                );
              })}
            </ul>
          </div>
        </div>
      ) : null}
    </div>
  );
}
