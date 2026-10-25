import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import ChatStream from '../components/ChatStream.jsx';
import useChatFlow from '../hooks/useChatFlow.js';
import { normalizeSessionId } from '../lib/chatSession.js';

export default function Chat() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSessionId = searchParams.get('session');
  // /chat?q=… 只预填输入框，不自动发送：GET 打开即以用户身份发消息（扣点、
  // 可带 @auto / 附件标记 / web_fetch）是典型的 CSRF 面，发送必须由用户点击。
  const [draft, setDraft] = useState(() => searchParams.get('q') || '');
  const {
    messages,
    sending,
    running,
    diagnosing,
    statusLines,
    liveAnswer,
    sessionId,
    handleSend,
    handleStop,
    model,
    setModel,
    historyError,
    historyLoading,
    retryHistory,
    interruptJobId,
    continueInterrupted,
  } = useChatFlow({ initialSessionId });

  useEffect(() => {
    // 预填内容已进入输入框后，把 q 从 URL 去掉，刷新/分享链接不会再次预填。
    if (!searchParams.has('q')) return;
    const next = new URLSearchParams(searchParams);
    next.delete('q');
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  useEffect(() => {
    // 仅在 URL 尚无 session 参数时补充（新会话创建后首次同步）；
    // URL 已有 session 参数（用户/侧栏导航）时绝不覆盖，避免用旧 sessionId 回写 URL。
    if (!sessionId) return;
    const urlSid = normalizeSessionId(searchParams.get('session'));
    if (urlSid === sessionId) return;
    if (urlSid) return;
    const next = new URLSearchParams(searchParams);
    next.set('session', String(sessionId));
    // 保留 mybot 专家 pill 深链：?expert_call_id=&session_id=（见 expertDeliveryLink.js）
    setSearchParams(next, { replace: true });
  }, [sessionId, searchParams, setSearchParams]);

  return (
    <AppShell mainClassName="app-main-chat">
      <ChatStream
        messages={messages}
        onSend={handleSend}
        disabled={sending}
        diagnosing={diagnosing}
        statusLines={statusLines}
        liveAnswer={liveAnswer}
        draft={draft}
        onDraftChange={setDraft}
        model={model}
        onModelChange={setModel}
        sessionId={sessionId || normalizeSessionId(initialSessionId)}
        running={running}
        onStop={handleStop}
        historyError={historyError}
        historyLoading={historyLoading}
        onRetryHistory={retryHistory}
        interruptJobId={interruptJobId}
        onContinueInterrupted={continueInterrupted}
      />
    </AppShell>
  );
}
