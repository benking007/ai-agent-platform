import { useEffect, useRef, useState } from 'react';
import Topbar from '../components/Topbar.jsx';
import Sidebar from '../components/Sidebar.jsx';
import ChatPanel from '../components/ChatPanel.jsx';
import { chatApi } from '../api/client.js';

const POLL_INTERVAL_MS = 5000;
const MAX_POLL_TICKS = 60; // 最长约 5 分钟

// 从本地自选里取几个标的作为上下文 chips（第一期占位）
function getContextChips() {
  const codes = ['600519', '00700', 'AAPL', '510300'];
  try {
    const raw = localStorage.getItem('myfund_watchlist');
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) return parsed.slice(0, 4);
    }
  } catch {
    // 忽略
  }
  return codes;
}

// 从 bgjob 日志尾部提取 {"ok":true,"answer":...} 的 answer（倒序找最后一个合法行）
function extractAnswer(logTail) {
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
      // 非 JSON 行，跳过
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

function friendlyChatError(err) {
  if (err?.status === 503) return '诊断服务暂不可用（服务繁忙或熔断中），请稍后再试。';
  if (err?.status === 501) return '诊断通道未启用，请联系管理员开启。';
  if (err?.status === 422) return '请求无法处理：消息不能为空且不超过 8000 字。';
  if (err?.status === 401) return '登录已过期，请重新登录后再试。';
  return `诊断请求失败：${err?.message || '服务暂不可用'}`;
}

function formatResult(status) {
  if (status?.status === 'done' || status?.status === 'ok') {
    const answer = extractAnswer(status.log_tail);
    if (answer) return answer;
    const tail = tailSnippet(status.log_tail);
    return tail
      ? `诊断已完成，但未能从日志提取答案文本。\n\n日志尾部：\n${tail}`
      : '诊断已完成，但未返回答案文本。';
  }
  // failed / 其他异常终态
  const tail = tailSnippet(status?.log_tail);
  return tail
    ? `诊断失败：任务未成功完成。\n\n日志尾部：\n${tail}`
    : '诊断失败：任务未成功完成。';
}

export default function Chat() {
  const [messages, setMessages] = useState([]);
  const [sending, setSending] = useState(false);
  const [diagnosing, setDiagnosing] = useState(false);
  const [chips] = useState(getContextChips);
  const timerRef = useRef(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  // 每 5s 轮询任务状态直到终态（done/failed），超时则放弃
  const pollJob = (jobId) =>
    new Promise((resolve, reject) => {
      let ticks = 0;
      const tick = async () => {
        if (!mountedRef.current) return;
        ticks += 1;
        try {
          const status = await chatApi.status(jobId);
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

  const handleSend = async (text) => {
    const userMsg = { role: 'user', content: text };
    setMessages((prev) => [...prev, userMsg]);
    setSending(true);
    setDiagnosing(true);

    try {
      // 1) 提交诊断任务，拿 job_id
      const data = await chatApi.send({ message: text, symbols: chips });
      const jobId = data?.job_id;
      if (!jobId) {
        throw new Error('后端未返回 job_id');
      }
      // 2) 轮询任务状态
      const result = await pollJob(jobId);
      // 3) 终态后展示结果（优先提取 answer）
      if (!mountedRef.current) return;
      setMessages((prev) => [...prev, { role: 'assistant', content: formatResult(result) }]);
    } catch (err) {
      if (!mountedRef.current) return;
      setMessages((prev) => [
        ...prev,
        { role: 'assistant', content: friendlyChatError(err) },
      ]);
    } finally {
      if (mountedRef.current) {
        setSending(false);
        setDiagnosing(false);
      }
    }
  };

  return (
    <div className="app-shell">
      <Topbar />
      <div className="app-body">
        <Sidebar />
        <main className="app-main">
          <div className="dashboard-header">
            <div>
              <h1 className="page-title">个股 / 基金诊断</h1>
              <p className="page-sub">问问股票、趋势或异动，myfund 给出结构化解读</p>
            </div>
          </div>

          <ChatPanel
            contextChips={chips}
            messages={messages}
            onSend={handleSend}
            disabled={sending}
            diagnosing={diagnosing}
          />
        </main>
      </div>
    </div>
  );
}
