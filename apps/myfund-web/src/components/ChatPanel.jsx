import ChatStream from './ChatStream.jsx';

/** 兼容旧入口：聊天页与命令条共用同一对话流。 */
export default function ChatPanel(props) {
  return <ChatStream {...props} />;
}
