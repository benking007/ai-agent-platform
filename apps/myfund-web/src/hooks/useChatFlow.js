import { useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { chatApi, notifySessionsChanged, persistModel, readStoredModel } from '../api/client.js';
import { normalizeSessionId, resolveSendSessionId, shouldApplyUrlSession } from '../lib/chatSession.js';
import {
  buildPollErrorMessage,
  createPollRetryPolicy,
  resolvePollFailure,
  shouldFailPollTimeout,
} from '../lib/chatPoll.js';
import { eventsFromStatus, mergeLiveEvents } from '../lib/liveEvents.js';
import { mergeAskUser } from '../lib/askUser.js';
import { isAutoMessage } from '../lib/autoConfirm.js';
import { answerFromDeltaEvents, nextTypewriterText } from '../lib/chatAnswerStream.js';
import { fetchWithHistoryRetry, isHistoryRetryCancelled } from '../lib/historyRetry.js';
import { translate, useTranslation } from '../lib/i18n.js';
import { isInterruptedByRestart } from '../lib/chatInterrupt.js';

// chat 状态接口直接读取进程内 events；1 秒刷新让工具/子代理状态接近流式，同时保持轮询兼容。
const POLL_INTERVAL_MS = 1000;
const MAX_POLL_TICKS = 600;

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

export function friendlyChatError(err, translateLabel = translate) {
  if (err?.status === 400) {
    return err.message || translateLabel('chat.scopeError');
  }
  if (err?.status === 402) {
    return err.message || translateLabel('chat.insufficientPoints');
  }
  if (err?.status === 503) return translateLabel('chat.diagnosisUnavailable');
  if (err?.status === 501) return translateLabel('chat.diagnosisDisabled');
  if (err?.status === 422) return translateLabel('chat.requestInvalid');
  if (err?.status === 401) return translateLabel('chat.authExpired');
  return translateLabel('chat.diagnosisRequestFailed', { message: err?.message || translateLabel('chat.serviceUnavailable') });
}

function formatResult(status, translateLabel = translate) {
  if (isInterruptedByRestart(status?.error) || isInterruptedByRestart(status?.finish_reason)) {
    return translateLabel('chat.interruptedByRestart');
  }
  if (status?.status === 'done' || status?.status === 'ok') {
    const answer = extractAnswer(status);
    if (answer) return answer;
    if (status?.ask_user?.question || status?.clarification?.question) return '';
    const tail = tailSnippet(status.log_tail);
    return tail
      ? `${translateLabel('chat.completedNoAnswerFromLog')}\n\n${translateLabel('chat.logTail')}\n${tail}`
      : translateLabel('chat.completedNoAnswer');
  }
  const tail = tailSnippet(status?.log_tail);
  return tail
    ? `${translateLabel('chat.failedWithLog')}\n\n${translateLabel('chat.logTail')}\n${tail}`
    : translateLabel('chat.failed');
}

function artifactFromEvents(events) {
  for (const event of [...(events || [])].reverse()) {
    if (event?.kind === 'artifact' && event.md_rel && event.html_rel) {
      return {
        title: event.title || '分析报告',
        md_rel: event.md_rel,
        html_rel: event.html_rel,
      };
    }
  }
  return null;
}

function mapHistoryMessage(m, sid) {
  const evs = m.events || [];
  const proposalEv = [...evs].reverse().find((e) => e && e.proposal_id);
  const clarEv = [...evs].reverse().find((e) => e && (e.kind === 'clarification' || e.kind === 'ask_user' || e.question));
  const askUser = clarEv
    ? {
      question: clarEv.question || clarEv.text,
      choices: clarEv.choices || [],
      allow_custom: clarEv.allow_custom !== false,
      answered: !!clarEv.answered,
    }
    : undefined;
  return {
    id: m.id,
    role: m.role,
    content: m.content,
    events: evs,
    artifact: m.artifact || artifactFromEvents(evs),
    proposal_id: proposalEv?.proposal_id,
    proposal: proposalEv?.proposal,
    proposal_status: proposalEv?.status,
    ask_user: askUser,
    clarification: askUser,
    created_at: m.created_at || m.timestamp,
    timestamp: m.timestamp,
    session_id: m.session_id || sid || undefined,
  };
}

function assistantMessageFromJob(result, translateLabel = translate, sid) {
  const ev = eventsFromStatus(result);
  return {
    role: 'assistant',
    content: formatResult(result, translateLabel),
    events: result?.events || ev,
    proposal_id: result?.proposal_id,
    proposal: result?.proposal,
    proposal_status: result?.proposal_status,
    ask_user: mergeAskUser(result?.ask_user || result?.clarification, { events: result?.events || ev }),
    clarification: mergeAskUser(result?.ask_user || result?.clarification, { events: result?.events || ev }),
    artifact: result?.artifact || artifactFromEvents(result?.events || ev),
    session_id: result?.session_id || sid || undefined,
  };
}

const TERMINAL_JOB = new Set(['done', 'failed', 'stopped']);

export function shouldResumeJob({ status, jobId, hasAssistant, alreadyResumed }) {
  if (!jobId || alreadyResumed) return false;
  if (status === 'stopped') return false;
  if (status === 'running') return true;
  if ((status === 'failed' || status === 'done') && !hasAssistant) return true;
  return false;
}

function clearTimer(timerRef) {
  if (timerRef.current) {
    clearTimeout(timerRef.current);
    timerRef.current = null;
  }
}

export default function useChatFlow({ initialSessionId = null, restoreCachedSession = true } = {}) {
  const { pathname } = useLocation();
  const storageKey = `myfund_chat_session_${pathname}`;
  const { t } = useTranslation();
  const [messages, setMessages] = useState([]);
  const [sending, setSending] = useState(false);
  const [diagnosing, setDiagnosing] = useState(false);
  const [statusLines, setStatusLines] = useState([]);
  const [liveAnswerTarget, setLiveAnswerTarget] = useState('');
  const [liveAnswer, setLiveAnswer] = useState('');
  const [sessionId, setSessionId] = useState(() => {
    const urlSid = normalizeSessionId(initialSessionId);
    if (urlSid != null) return urlSid;
    if (!restoreCachedSession) return null;
    try {
      return normalizeSessionId(sessionStorage.getItem(storageKey));
    } catch {
      return null;
    }
  });
  const [model, setModelState] = useState(readStoredModel);
  const [historyError, setHistoryError] = useState('');
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyRetryNonce, setHistoryRetryNonce] = useState(0);
  const [interruptJobId, setInterruptJobId] = useState(null);
  const setModel = (id) => {
    setModelState(persistModel(id));
  };
  const timerRef = useRef(null);
  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const loadedSession = useRef(false);
  // 同一 sessionId 只 resume 一次，避免与 handleSend 在途轮询重复
  const runningResumed = useRef(false);
  const stoppingRef = useRef(false);
  const pollCtlRef = useRef(null);
  // 会话代际：切换会话时递增，作废旧会话的在途异步回填（历史加载/任务轮询）
  const genRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      clearTimer(timerRef);
    };
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const retryWhenOnline = () => pollCtlRef.current?.retry?.();
    window.addEventListener('online', retryWhenOnline);
    return () => window.removeEventListener('online', retryWhenOnline);
  }, []);

  useEffect(() => {
    if (liveAnswer === liveAnswerTarget) return undefined;
    if (!liveAnswerTarget) {
      setLiveAnswer('');
      return undefined;
    }
    const timer = setTimeout(() => {
      setLiveAnswer((current) => nextTypewriterText(current, liveAnswerTarget));
    }, 20);
    return () => clearTimeout(timer);
  }, [liveAnswer, liveAnswerTarget]);

  useEffect(() => {
    // 只响应 URL / 外部传入的 session 变化。handleSend 自己写入的 sessionId
    // 不能当切换：否则会清空刚插入的 user 消息，闪回 empty-state。
    const urlSession = normalizeSessionId(initialSessionId);
    if (!shouldApplyUrlSession(urlSession, sessionIdRef.current)) return;
    genRef.current += 1;
    clearTimer(timerRef);
    setSessionId(urlSession);
    sessionIdRef.current = urlSession;
    setMessages([]);
    setStatusLines([]);
    setLiveAnswerTarget('');
    setLiveAnswer('');
    setSending(false);
    setDiagnosing(false);
    setHistoryError('');
    setHistoryLoading(false);
    setInterruptJobId(null);
    loadedSession.current = false;
    runningResumed.current = false;
    stoppingRef.current = false;
    pollCtlRef.current = null;
  }, [initialSessionId]);

  useEffect(() => {
    if (!sessionId) return;
    try {
      sessionStorage.setItem(storageKey, String(sessionId));
    } catch {
      // 忽略
    }
  }, [sessionId, storageKey]);

  const pollJob = (jobId, pollGen) =>
    new Promise((resolve, reject) => {
      let ticks = 0;
      let liveEvents = [];
      const retryPolicy = createPollRetryPolicy();
      const finish = (status) => {
        if (pollCtlRef.current?.jobId === jobId) {
          clearTimer(timerRef);
          pollCtlRef.current = null;
        }
        resolve(status);
      };
      const fail = (err) => {
        if (pollCtlRef.current?.jobId === jobId) {
          clearTimer(timerRef);
          pollCtlRef.current = null;
        }
        reject(err);
      };
      pollCtlRef.current = {
        jobId,
        resolve: (status) => finish(status),
        reject: (err) => fail(err),
        retry: null,
      };
      const tick = async () => {
        if (!mountedRef.current) return;
        if (stoppingRef.current) {
          finish({ status: 'stopped', job_id: jobId, session_id: sessionIdRef.current });
          return;
        }
        if (genRef.current !== pollGen) {
          fail(new Error(t('chat.sessionSwitched')));
          return;
        }
        ticks += 1;
        try {
          const status = await chatApi.status(jobId);
          retryPolicy.succeeded();
          if (stoppingRef.current) {
            finish({ status: 'stopped', job_id: jobId, session_id: sessionIdRef.current });
            return;
          }
          if (genRef.current !== pollGen) {
            fail(new Error(t('chat.sessionSwitched')));
            return;
          }
          const live = eventsFromStatus(status);
          liveEvents = mergeLiveEvents(liveEvents, live);
          if (liveEvents.length) setStatusLines(liveEvents);
          setLiveAnswerTarget(answerFromDeltaEvents(liveEvents, status?.answer_so_far));
          if (status?.proposal_id || status?.clarification || status?.ask_user || status?.artifact) {
            setMessages((prev) => {
              const last = prev[prev.length - 1];
              if (last?.role !== 'assistant') return prev;
              const askUser = mergeAskUser(status.ask_user || status.clarification, last);
              return prev.map((m, i) => (
                i === prev.length - 1
                  ? {
                    ...m,
                    proposal_id: status.proposal_id || m.proposal_id,
                    proposal: status.proposal || m.proposal,
                    proposal_status: status.proposal_status || m.proposal_status,
                    ask_user: askUser || m.ask_user,
                    clarification: askUser || m.clarification,
                    artifact: status.artifact || m.artifact || artifactFromEvents(status.events),
                  }
                  : m
              ));
            });
          }
          notifySessionsChanged();
          if (TERMINAL_JOB.has(status?.status)) {
            const terminalOnly = (Array.isArray(status.events) ? status.events : []).filter((ev) => (
              ['proposal', 'clarification', 'ask_user', 'denied'].includes(ev?.kind || ev?.type)
            ));
            finish({
              ...status,
              events: [...liveEvents, ...terminalOnly],
            });
            return;
          }
          if (shouldFailPollTimeout(ticks, MAX_POLL_TICKS, status?.status)) {
            fail(new Error(t('chat.diagnosisTimeout')));
            return;
          }
          timerRef.current = setTimeout(tick, POLL_INTERVAL_MS);
        } catch (err) {
          const failure = resolvePollFailure(retryPolicy, err, liveEvents);
          if (failure.retryDelay !== null) {
            const retry = () => {
              if (pollCtlRef.current?.jobId !== jobId || pollCtlRef.current?.retry !== retry) return;
              clearTimer(timerRef);
              pollCtlRef.current.retry = null;
              tick();
            };
            pollCtlRef.current.retry = retry;
            timerRef.current = setTimeout(retry, failure.retryDelay);
            return;
          }
          fail(failure.error);
        }
      };
      tick();
    });

  const applyJobResult = (result, pollGen, sid) => {
    if (genRef.current !== pollGen || !mountedRef.current) return false;
    setMessages((prev) => [...prev, assistantMessageFromJob(result, t, sid)]);
    setStatusLines([]);
    setLiveAnswerTarget('');
    setLiveAnswer('');
    if (isInterruptedByRestart(result?.error) || isInterruptedByRestart(result?.finish_reason)) {
      setInterruptJobId(result.job_id || null);
    }
    if (TERMINAL_JOB.has(result?.status)) {
      notifySessionsChanged();
    }
    return true;
  };

  const pollExistingJob = async (jobId, pollGen) => {
    stoppingRef.current = false;
    setSending(true);
    setDiagnosing(true);
    setStatusLines([t('chat.analyzing')]);
    setLiveAnswerTarget('');
    setLiveAnswer('');
    try {
      const result = await pollJob(jobId, pollGen);
      if (result?.status === 'stopped' || stoppingRef.current) {
        if (mountedRef.current && genRef.current === pollGen) {
          setStatusLines([]);
          notifySessionsChanged();
        }
        return;
      }
      if (!applyJobResult(result, pollGen, sessionIdRef.current)) return;
    } catch (err) {
      if (!mountedRef.current || genRef.current !== pollGen || stoppingRef.current) return;
      setMessages((prev) => [...prev, buildPollErrorMessage(
        err,
        friendlyChatError(err, t),
        sessionIdRef.current,
      )]);
      setStatusLines([]);
      setLiveAnswerTarget('');
      setLiveAnswer('');
      notifySessionsChanged();
    } finally {
      if (mountedRef.current && genRef.current === pollGen) {
        setSending(false);
        setDiagnosing(false);
      }
    }
  };

  const resumeJob = async (jobId, pollGen) => {
    if (runningResumed.current) return;
    runningResumed.current = true;
    await pollExistingJob(jobId, pollGen);
  };

  const continueInterrupted = async (jobId) => {
    const target = jobId || interruptJobId;
    if (!target) return;
    const myGen = genRef.current;
    setSending(true);
    setDiagnosing(true);
    setStatusLines([t('chat.analyzing')]);
    setLiveAnswerTarget('');
    setLiveAnswer('');
    try {
      const started = await chatApi.resume(target);
      if (!mountedRef.current || genRef.current !== myGen) return;
      setInterruptJobId(null);
      runningResumed.current = true;
      await pollExistingJob(started.job_id, myGen);
    } catch (err) {
      if (!mountedRef.current || genRef.current !== myGen) return;
      setMessages((prev) => [...prev, buildPollErrorMessage(
        err,
        friendlyChatError(err, t),
        sessionIdRef.current,
      )]);
      setStatusLines([]);
      setSending(false);
      setDiagnosing(false);
    }
  };

  useEffect(() => {
    if (loadedSession.current || !sessionId) return;
    loadedSession.current = true;
    const myGen = genRef.current;
    const sid = sessionId;
    setHistoryLoading(true);
    setHistoryError('');
    fetchWithHistoryRetry(
      () => chatApi.session(sid),
      { isCancelled: () => !mountedRef.current || genRef.current !== myGen },
    )
      .then((data) => {
        if (!mountedRef.current || genRef.current !== myGen) return;
        const mapped = (data?.messages || []).map((m) => mapHistoryMessage(m, sid));
        if (mapped.length) {
          setMessages((prev) => (prev.length ? prev : mapped));
        }
        setHistoryError('');
        const hasAssistant = mapped.some((m) => m.role === 'assistant');
        setInterruptJobId(isInterruptedByRestart(data?.job_error) ? (data.job_id || null) : null);
        if (shouldResumeJob({
          status: data?.status,
          jobId: data?.job_id,
          hasAssistant,
          alreadyResumed: runningResumed.current,
        })) {
          resumeJob(data.job_id, myGen);
        }
      })
      .catch((err) => {
        if (!mountedRef.current || genRef.current !== myGen) return;
        if (isHistoryRetryCancelled(err)) return;
        if (err?.status === 404) {
          setHistoryError('');
          return;
        }
        setHistoryError(err?.message || t('common.networkError'));
      })
      .finally(() => {
        if (!mountedRef.current || genRef.current !== myGen) return;
        setHistoryLoading(false);
      });
    // resumeJob / pollJob 与 gen 绑定；historyRetryNonce 仅用于失败后手动重试
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, historyRetryNonce]);

  const retryHistory = () => {
    if (!sessionIdRef.current) return;
    loadedSession.current = false;
    setHistoryError('');
    setHistoryRetryNonce((n) => n + 1);
  };

  const handleSend = async (text, attachments = [], extras = {}) => {
    const sendGen = genRef.current;
    runningResumed.current = true;
    stoppingRef.current = false;
    const atts = (attachments || []).filter((a) => a && a.id);
    const askAnswer = extras?.ask_user_answer;
    const boundSid = resolveSendSessionId(sessionIdRef.current, extras?.forceSessionId);
    const userMsg = { role: 'user', content: text, attachments: atts, session_id: boundSid };
    setMessages((prev) => [...prev, userMsg]);
    setSending(true);
    setDiagnosing(true);
    setStatusLines([t('chat.analyzing')]);
    setLiveAnswerTarget('');
    setLiveAnswer('');

    try {
      const payload = {
        message: text,
        model,
        session_id: boundSid,
        attachments: atts.map((a) => ({ id: a.id, kind: a.kind || 'file', name: a.name })),
      };
      if (Array.isArray(extras?.symbols)) {
        payload.symbols = extras.symbols.map((symbol) => String(symbol).trim()).filter(Boolean);
      }
      if (askAnswer) payload.ask_user_answer = askAnswer;
      if (isAutoMessage(text) && extras?.auto_meta && typeof extras.auto_meta === 'object') {
        payload.auto_meta = extras.auto_meta;
      }
      const data = await chatApi.send(payload);
      if (genRef.current !== sendGen) return;
      if (data?.session_id) {
        const sid = normalizeSessionId(data.session_id);
        if (sid) {
          loadedSession.current = true;
          sessionIdRef.current = sid;
          setSessionId(sid);
          notifySessionsChanged();
        }
      }
      const jobId = data?.job_id;
      if (!jobId) throw new Error(t('chat.jobIdMissing'));
      const result = await pollJob(jobId, sendGen);
      if (result?.status === 'stopped' || stoppingRef.current) {
        if (mountedRef.current && genRef.current === sendGen) {
          setStatusLines([]);
          notifySessionsChanged();
        }
        return;
      }
      if (!applyJobResult(result, sendGen, data?.session_id || boundSid)) return;
    } catch (err) {
      if (!mountedRef.current || genRef.current !== sendGen || stoppingRef.current) return;
      setMessages((prev) => [...prev, buildPollErrorMessage(
        err,
        friendlyChatError(err, t),
        sessionIdRef.current || boundSid,
      )]);
      setStatusLines([]);
      setLiveAnswerTarget('');
      setLiveAnswer('');
      notifySessionsChanged();
    } finally {
      if (mountedRef.current && genRef.current === sendGen) {
        setSending(false);
        setDiagnosing(false);
      }
    }
  };

  const handleStop = async () => {
    stoppingRef.current = true;
    clearTimer(timerRef);
    const ctl = pollCtlRef.current;
    if (ctl) {
      ctl.resolve({ status: 'stopped', job_id: ctl.jobId, session_id: sessionIdRef.current });
    }
    try {
      const sid = sessionIdRef.current;
      if (sid) await chatApi.stop(sid);
    } catch {
      // 后端 stop 无条件置终态；失败也本地结束轮询，避免按钮卡死
    }
    if (mountedRef.current) {
      setMessages((prev) => {
        const last = prev[prev.length - 1];
        if (last?.role === 'assistant' && last?.content) return prev;
        return [...prev, { role: 'assistant', content: t('chat.stopped'), status: 'stopped' }];
      });
      setSending(false);
      setDiagnosing(false);
      setStatusLines([]);
      setLiveAnswerTarget('');
      setLiveAnswer('');
      notifySessionsChanged();
    }
  };

  return {
    messages,
    sending,
    running: sending,
    diagnosing,
    statusLines,
    liveAnswer,
    sessionId,
    model,
    setModel,
    handleSend,
    handleStop,
    interruptJobId,
    continueInterrupted,
    historyError,
    historyLoading,
    retryHistory,
  };
}
