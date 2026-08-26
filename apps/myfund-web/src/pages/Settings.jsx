import { useState } from 'react';
import Topbar from '../components/Topbar.jsx';
import Sidebar from '../components/Sidebar.jsx';

const CHANNELS = [
  { key: 'wechat', name: '微信', desc: '通过微信服务号 / 企业微信接收诊断与提醒' },
  { key: 'email', name: '邮件', desc: '发送到绑定邮箱，适合日报 / 周报类任务' },
  { key: 'telegram', name: 'Telegram', desc: '通过 Telegram Bot 推送实时消息' },
];

export default function Settings() {
  // 第一期：仅前端 UI + 本地 state，不持久化
  const [enabled, setEnabled] = useState({ wechat: true, email: false, telegram: false });

  const toggle = (key) => {
    setEnabled((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  return (
    <div className="app-shell">
      <Topbar />
      <div className="app-body">
        <Sidebar />
        <main className="app-main">
          <h1 className="page-title">消息渠道</h1>
          <p className="page-sub" style={{ marginBottom: 20 }}>
            配置 myfund 推送消息的渠道（第一期仅界面配置，暂不保存到服务端）
          </p>

          <div className="list-card" style={{ padding: '4px 24px' }}>
            {CHANNELS.map((c) => (
              <div className="setting-row" key={c.key}>
                <div className="setting-info">
                  <div className="setting-name">{c.name}</div>
                  <div className="setting-desc">{c.desc}</div>
                </div>
                <label className="switch">
                  <input
                    type="checkbox"
                    checked={!!enabled[c.key]}
                    onChange={() => toggle(c.key)}
                  />
                  <span className="switch-slider" />
                </label>
              </div>
            ))}
          </div>

          <p className="page-sub" style={{ marginTop: 16 }}>
            渠道绑定与验证流程将在后续版本接入后端。
          </p>
        </main>
      </div>
    </div>
  );
}
