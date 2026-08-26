import { useState } from 'react';

/**
 * 聊天式诊断面板：消息气泡 + 输入框 + 右侧标的上下文 chips
 * props: { contextChips: string[], messages: [{role, content}], onSend(text), disabled, diagnosing }
 */
export default function ChatPanel({ contextChips = [], messages = [], onSend, disabled = false, diagnosing = false }) {
  const [text, setText] = useState('');

  const submit = () => {
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText('');
  };

  return (
    <div className="chat-layout">
      <div className="chat-main">
        <div className="chat-messages">
          {messages.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">开始一次诊断</div>
              <div>输入股票或基金代码，myfund 会给出结构化解读。</div>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`msg msg-${m.role === 'user' ? 'user' : 'assistant'}`}>
              {m.content}
            </div>
          ))}

          {diagnosing && (
            <div className="msg msg-assistant">诊断中…（后台任务运行中，约每 5 秒刷新状态）</div>
          )}
        </div>

        <div className="chat-input-row">
          <input
            className="input"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && submit()}
            placeholder="输入想诊断的股票或基金，例如 600519…"
            disabled={disabled}
          />
          <button className="btn-primary" onClick={submit} disabled={disabled || !text.trim()}>
            发送
          </button>
        </div>
      </div>

      {contextChips.length > 0 && (
        <aside className="chat-context">
          <div className="chat-context-title">标的上下文</div>
          <div className="chat-context-chips">
            {contextChips.map((c) => (
              <span key={c} className="chip">
                {c}
              </span>
            ))}
          </div>
        </aside>
      )}
    </div>
  );
}
