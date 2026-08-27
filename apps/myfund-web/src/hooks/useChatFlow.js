import { useEffect, useRef, useState } from 'react';
import { chatApi, notifySessionsChanged, persistModel, readStoredModel } from '../api/client.js';
import { isPlaceholderReason, reasonTextsRelated } from '../traceEvents.js';

const POLL_INTERVAL_MS = 5000;
const MAX_POLL_TICKS = 60;
const SESSION_KEY = 'myfund_chat_session';

export function getContextChips() {
  const codes = ['600519 贵州茅台', '00700', 'AAPL', '510300'];
  try {
    const raw = localStorage.getItem('myfund_watchlist');
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) {
        return parsed.slice(0, 4).map((item) => {
          if (typeof item === 'string') return item;
          const code = item.symbol || item.code || '';
          const name = item.name || '';
          return name ? `${code} ${name}`.trim() : code;
        }).filter(Boolean);
      }
    }
  } catch {
    // 忽略
  }
  return codes;
}

export function extractAnswer(status) {
  if (status?.answer && typeof status.answer === 'string') return status.answer;
  const logTail = status?.log_tail;
  if (!logTail) return null;
  const lines = String(logTail).split('\n');
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i].trim();
    if (!line.startsWith('{')) continue;
    try {
      const obj = JSON.parse(line);
      if (obj && obj.ok === true && typeof obj.answer === 'string' && obj.answer) {
        return obj.answer;
      }
    } catch {
      // 非 JSON 行
    }
  }
  return null;
}

function tailSnippet(logTail, maxLines = 6, maxChars = 600) {
  if (!logTail) return '';
  const lines = String(logTail).split('\n').filter(Boolean).slice(-maxLines);
  let out = lines.join('\n');
  if (out.length > maxChars) out = out.slice(-maxChars);
  return out;
}

export function friendlyChatError(err) {
  if (err?.status === 400) {
    return err.message || '该请求不在投资问询范围内，已拦截';
  }
  if (err?.status === 503) return '诊断服务暂不可用（服务繁忙或熔断中），请稍后再试。';
  if (err?.status === 501) return '诊断通道未启用，请联系管理员开启。';
  if (err?.status === 422) return '请求无法处理：消息不能为空且不超过 8000 字。';
  if (err?.status === 401) return '登录已过期，请重新登录后再试。';
  return `诊断请求失败：${err?.message || '服务暂不可用'}`;
}

function formatResult(status) {
  if (status?.status === 'done' || status?.status === 'ok') {
    const answer = extractAnswer(status);
    if (answer) return answer;
    if (status?.clarification?.question) return '';
    const tail = tailSnippet(status.log_tail);
    return tail
      ? `诊断已完成，但未能从日志提取答案文本。\n\n日志尾部：\n${tail}`
      : '诊断已完成，但未返回答案文本。';
  }
  const tail = tailSnippet(status?.log_tail);
  return tail
    ? `诊断失败：任务未成功完成。\n\n日志尾部：\n${tail}`
    : '诊断失败：任务未成功完成。';
}

function pickEventFields(obj) {
  if (!obj || typeof obj !== 'object') return { text: '' };
  const kind = obj.kind === 'op' || obj.kind === 'reason' ? obj.kind : obj.kind;
  return {
    kind,
    text: obj.text || obj.label || obj.message || obj.name || '',
    icon: obj.icon,
    label: obj.label,
    status: obj.status,
    detail: obj.detail,
    durationMs: obj.durationMs,
    ts: obj.ts,
  };
}

function parseLiveEvent(raw) {
  const s = String(raw || '').trim();
  if (!s) return null;
  if (s.startsWith('{')) {
    try {
      const obj = JSON.parse(s);
      if (obj && typeof obj === 'object' && (obj.text || obj.kind)) {
        return pickEventFields(obj);
      }
    } catch {
      // 旧版纯文本
    }
  }
  return { text: s };
}

function compactLiveEvents(list) {
  const out = [];
  for (const ev of list || []) {
    if (!ev || !ev.text) continue;
    const kind = ev.kind || ev.type;
    if (kind === 'proposal' || kind === 'clarification' || kind === 'denied') continue;
    const isReason = kind === 'reason' || kind === 'reflect' || kind === 'status' || !kind;
    if (isReason && isPlaceholderReason(ev.text)) continue;
    const last = out[out.length - 1];
    if (
      last
      && isReason
      && (last.kind === 'reason' || last.kind === 'reflect' || last.kind === 'status' || !last.kind)
      && reasonTextsRelated(last.text, ev.text)
    ) {
      if (String(ev.text).length >= String(last.text || '').length) out[out.length - 1] = ev;
      continue;
    }
    out.push(ev);
  }
  return out;
}

function eventsFromStatus(status) {
  if (Array.isArray(status?.events) && status.events.length) {
    return compactLiveEvents(status.events
      .filter((e) => {
        const kind = e?.kind || e?.type;
        return kind !== 'proposal' && kind !== 'clarification' && kind !== 'denied';
      })
      .map((e) => {
        if (typeof e === 'string') return parseLiveEvent(e);
        const nested = typeof e.text === 'string' ? parseLiveEvent(e.text) : null;
        if (nested && nested.kind && nested.text !== e.text) {
          return pickEventFields({ ...e, ...nested });
        }
        return pickEventFields(e);
      }).filter((e) => e && e.text));
  }
  const tail = String(status?.log_tail || '');
  const lines = [];
  for (const line of tail.split('\n')) {
    if (line.includes('[agim_ask] event ')) {
      const rec = parseLiveEvent(line.replace(/^.*\[agim_ask\] event\s+/, '').trim());
      if (rec) lines.push(rec);
    }
  }
  return compactLiveEvents(lines);
}

export default function useChatFlow({ preset = '', initialSessionId = null } = {}) {
  const [messages, setMessages] = useState([]);
  const [sending, setSending] = useState(false);
  const [diagnosing, setDiagnosing] = useState(false);
  const [statusLines, setStatusLines] = useState([]);
  const [sessionId, setSessionId] = useState(() => (
    initialSessionId ? Number(initialSessionId) : null
  ));
  const [chips] = useState(getContextChips);
  const [model, setModelState] = useState(readStoredModel);
  const setModel = (id) => {
    setModelState(persistModel(id));
  };
  const timerRef = useRef(null);
  const mountedRef = useRef(true);
  const sentPreset = useRef(false);
  const loadedSession = useRef(false);
  // 会话代际：切换会话时递增，作废旧会话的在途异步回填（历史加载/任务轮询）
  const genRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  useEffect(() => {
    const next = initialSessionId ? Number(initialSessionId) : null;
    if (!next || Number.isNaN(next) || next === sessionId) return;
    genRef.current += 1;
    setSessionId(next);
    setMessages([]);
    setStatusLines([]);
    setSending(false);
    setDiagnosing(false);
    loadedSession.current = false;
  }, [initialSessionId, sessionId]);

  useEffect(() => {
    if (!sessionId) return;
    try {
      sessionStorage.setItem(SESSION_KEY, String(sessionId));
    } catch {
      // 忽略
    }
  }, [sessionId]);

  useEffect(() => {
    if (loadedSession.current || !sessionId || messages.length > 0) return;
    loadedSession.current = true;
    const myGen = genRef.current;
    chatApi
      .session(sessionId)
      .then((data) => {
        if (!mountedRef.current || genRef.current !== myGen || !data?.messages?.length) return;
        setMessages(
          data.messages.map((m) => {
            const evs = m.events || [];
            const proposalEv = [...evs].reverse().find((e) => e && e.proposal_id);
            const clarEv = [...evs].reverse().find((e) => e && (e.kind === 'clarification' || e.question));
            return {
              role: m.role,
              content: m.content,
              events: evs,
              proposal_id: proposalEv?.proposal_id,
              proposal: proposalEv?.proposal,
              proposal_status: proposalEv?.status,
              clarification: clarEv
                ? {
                  question: clarEv.question || clarEv.text,
                  choices: clarEv.choices || [],
                  allow_custom: clarEv.allow_custom !== false,
                }
                : undefined,
            };
          }),
        );
      })
      .catch(() => {
        // 历史加载失败不打断新对话
      });
  }, [sessionId, messages.length]);

  const pollJob = (jobId, pollGen) =>
    new Promise((resolve, reject) => {
      let ticks = 0;
      const tick = async () => {
        if (!mountedRef.current) return;
        if (genRef.current !== pollGen) {
          reject(new Error('会话已切换，任务结果已丢弃'));
          return;
        }
        ticks += 1;
        try {
          const status = await chatApi.status(jobId);
          if (genRef.current !== pollGen) {
            reject(new Error('会话已切换，任务结果已丢弃'));
            return;
          }
          const live = eventsFromStatus(status);
          if (live.length) setStatusLines(live);
          if (status?.proposal_id || status?.clarification) {
            setMessages((prev) => {
              const last = prev[prev.length - 1];
              if (last?.role !== 'assistant') return prev;
              return prev.map((m, i) => (
                i === prev.length - 1
                  ? {
                    ...m,
                    proposal_id: status.proposal_id || m.proposal_id,
                    proposal: status.proposal || m.proposal,
                    proposal_status: status.proposal_status || m.proposal_status,
                    clarification: status.clarification || m.clarification,
                  }
                  : m
              ));
            });
          }
          if (status?.status === 'done' || status?.status === 'failed') {
            resolve(status);
            return;
          }
          if (ticks >= MAX_POLL_TICKS) {
            reject(new Error('诊断超时（约 5 分钟），请稍后重试或查看任务日志。'));
            return;
          }
          timerRef.current = setTimeout(tick, POLL_INTERVAL_MS);
        } catch (err) {
          reject(err);
        }
      };
      tick();
    });

  const handleSend = async (text, attachments = []) => {
    const sendGen = genRef.current;
    const atts = (attachments || []).filter((a) => a && a.id);
    const userMsg = { role: 'user', content: text, attachments: atts };
    setMessages((prev) => [...prev, userMsg]);
    setSending(true);
    setDiagnosing(true);
    setStatusLines(['推理 · 分析中…']);

    try {
      const data = await chatApi.send({
        message: text,
        model,
        symbols: chips.map((c) => String(c).split(/\s+/)[0]).filter(Boolean),
        session_id: sessionId || undefined,
        attachments: atts.map((a) => ({ id: a.id, kind: a.kind || 'file', name: a.name })),
      });
      if (genRef.current !== sendGen) return;
      if (data?.session_id) {
        setSessionId(data.session_id);
        notifySessionsChanged();
      }
      const jobId = data?.job_id;
      if (!jobId) throw new Error('后端未返回 job_id');
      const result = await pollJob(jobId, sendGen);
      if (genRef.current !== sendGen || !mountedRef.current) return;
      const ev = eventsFromStatus(result);
      setMessages((prev) => [
        ...prev,
        {
          role: 'assistant',
          content: formatResult(result),
          events: result?.events || ev,
          proposal_id: result?.proposal_id,
          proposal: result?.proposal,
          proposal_status: result?.proposal_status,
          clarification: result?.clarification,
        },
      ]);
      setStatusLines([]);
    } catch (err) {
      if (!mountedRef.current || genRef.current !== sendGen) return;
      setMessages((prev) => [...prev, { role: 'assistant', content: friendlyChatError(err) }]);
      setStatusLines([]);
    } finally {
      if (mountedRef.current && genRef.current === sendGen) {
        setSending(false);
        setDiagnosing(false);
      }
    }
  };

  useEffect(() => {
    if (preset && !sentPreset.current) {
      sentPreset.current = true;
      handleSend(preset);
    }
    // 仅在进入页且带 q= 时自动发一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preset]);

  return {
    messages,
    sending,
    diagnosing,
    statusLines,
    sessionId,
    chips,
    model,
    setModel,
    handleSend,
  };
}
