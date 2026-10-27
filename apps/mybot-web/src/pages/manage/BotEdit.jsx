import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import IconPicker from '../../components/IconPicker.jsx';
import { compactIcon, resolveIcon } from '../../lib/botIcon.js';
import ManageScaffold from './ManageScaffold.jsx';

export default function BotEdit() {
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [name, setName] = useState('');
  const [persona, setPersona] = useState('');
  const [icon, setIcon] = useState(null);
  const [enabled, setEnabled] = useState(true);
  const [expertMounted, setExpertMounted] = useState(true);
  const [peerBotId, setPeerBotId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [drawerOpen, setDrawerOpen] = useState(false);

  const bot = bots.find((item) => String(item.id) === String(botId));
  const peerOptions = bots.filter((item) => String(item.id) !== String(botId));

  useEffect(() => {
    let cancelled = false;
    Promise.all([mybotsApi.list(), mybotsApi.get(botId)])
      .then(([listData, botData]) => {
        if (cancelled) return;
        setBots(listData.bots || []);
        setName(botData.name || '');
        setPersona(botData.persona || '');
        setIcon(resolveIcon(botData));
        setEnabled(Boolean(botData.enabled));
        setExpertMounted(botData.expert_mounted !== false);
        setPeerBotId(
          botData.delivery_peer_bot_id != null
            ? String(botData.delivery_peer_bot_id)
            : '',
        );
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || '加载失败');
      });
    return () => {
      cancelled = true;
    };
  }, [botId]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  async function submit(event) {
    event.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const body = {
        name: name.trim(),
        persona: persona.trim(),
        enabled,
        expert_mounted: expertMounted,
        icon: compactIcon(icon),
      };
      if (peerBotId) body.delivery_peer_bot_id = Number(peerBotId);
      else body.delivery_peer_bot_id = null;
      await mybotsApi.update(botId, body);
      navigate(`/${botId}/manage`, { replace: true });
    } catch (err) {
      setError(err.message || '保存失败');
      setBusy(false);
    }
  }

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title="编辑"
      backTo={`/${botId}/manage`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <form className="manage-edit-form" onSubmit={submit}>
        <IconPicker value={icon} name={name} onChange={setIcon} />
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder="名称"
          maxLength={64}
          required
        />
        <textarea
          value={persona}
          onChange={(event) => setPersona(event.target.value)}
          placeholder="人设 / 简介"
          rows={4}
        />
        <label className="check">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          启用
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={expertMounted}
            onChange={(event) => setExpertMounted(event.target.checked)}
          />
          挂载专家（myfund_expert）
        </label>
        <label className="manage-field">
          <span>投递到 peer bot（可选）</span>
          <select
            value={peerBotId}
            onChange={(event) => setPeerBotId(event.target.value)}
          >
            <option value="">不指定</option>
            {peerOptions.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
        {error ? <p className="error">{error}</p> : null}
        <div className="editor-actions">
          <button type="button" onClick={() => navigate(`/${botId}/manage`)}>取消</button>
          <button type="submit" className="primary" disabled={busy || !name.trim()}>
            保存
          </button>
        </div>
      </form>
    </ManageScaffold>
  );
}
