import { useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import ChatStream from '../components/ChatStream.jsx';
import useChatFlow from '../hooks/useChatFlow.js';
import { normalizeSessionId } from '../lib/chatSession.js';

export default function Chat() {
  const [searchParams, setSearchParams] = useSearchParams();
  const preset = searchParams.get('q') || '';
  const initialSessionId = searchParams.get('session');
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
  } = useChatFlow({ preset, initialSessionId });

  useEffect(() => {
    // 仅在 URL 尚无 session 参数时补充（新会话创建后首次同步）；
    // URL 已有 session 参数（用户/侧栏导航）时绝不覆盖，避免用旧 sessionId 回写 URL。
    if (!sessionId) return;
    const urlSid = normalizeSessionId(searchParams.get('session'));
    if (urlSid === sessionId) return;
    if (urlSid) return;
    const next = new URLSearchParams(searchParams);
    next.set('session', String(sessionId));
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
        model={model}
        onModelChange={setModel}
        sessionId={sessionId || normalizeSessionId(initialSessionId)}
        running={running}
        onStop={handleStop}
        historyError={historyError}
        historyLoading={historyLoading}
        onRetryHistory={retryHistory}
      />
    </AppShell>
  );
}
