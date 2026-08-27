import { useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import ChatStream from '../components/ChatStream.jsx';
import useChatFlow from '../hooks/useChatFlow.js';

export default function Chat() {
  const [searchParams, setSearchParams] = useSearchParams();
  const preset = searchParams.get('q') || '';
  const initialSessionId = searchParams.get('session');
  const {
    messages,
    sending,
    diagnosing,
    statusLines,
    sessionId,
    chips,
    handleSend,
    model,
    setModel,
  } = useChatFlow({ preset, initialSessionId });

  useEffect(() => {
    // 仅在 URL 尚无 session 参数时补充（新会话创建后首次同步）；
    // URL 已有 session 参数（用户/侧栏导航）时绝不覆盖，避免用旧 sessionId 回写 URL。
    if (!sessionId) return;
    if (searchParams.get('session')) return;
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
        contextChips={chips}
        model={model}
        onModelChange={setModel}
      />
    </AppShell>
  );
}
