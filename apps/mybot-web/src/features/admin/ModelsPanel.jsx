import { useEffect, useState } from 'react';
import { adminText, modelWriteBody } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, Status, useBusy } from './ui.jsx';

const EMPTY = {
  key: '', name: '', backend: '', provider: '', base_url: '', api_key: '', timeout_sec: 60,
  enabled: true, thinking_level: 'high', step_reflect: true, max_tokens: '', temperature: '',
  top_p: '', seed: '', price_per_1k_input: 0.57, price_per_1k_output: 2.3, extra_config: '{}',
  sort_order: 0, is_default: false,
};

export default function ModelsPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [mybot, setMybot] = useState({ items: [], selected_key: '' });
  const [harness, setHarness] = useState([]);
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function load() {
    const [chat, automation] = await Promise.all([adminApi.mybotModels(), adminApi.harnessModels()]);
    setMybot({ items: chat?.items || [], selected_key: chat?.selected_key || '' });
    setHarness(Array.isArray(automation) ? automation : automation?.items || []);
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Catalog
        title={text('InvstBot 对话模型', 'InvstBot chat models')}
        hint={text('对话实际使用的模型。选中项立即作为新会话的模型。', 'Models used by chat. The selected model applies to new conversations.')}
        items={mybot.items}
        selectedKey={mybot.selected_key}
        catalog="mybot"
        busy={busy}
        text={text}
        onSelect={(key) => run(async () => { await adminApi.selectMybotModel(key); await load(); }, text('已切换对话模型', 'Chat model selected'))}
        onSave={(form, id) => run(async () => { await adminApi.saveMybotModel(modelWriteBody(form, { catalog: 'mybot', creating: !id }), id); await load(); }, text('对话模型已保存', 'Chat model saved'))}
        onDelete={(id) => run(async () => { await adminApi.deleteMybotModel(id); await load(); }, text('对话模型已删除', 'Chat model deleted'))}
      />
      <Catalog
        title={text('自动化默认模型', 'Automation default models')}
        hint={text('自动化和主代理在没有单独指定时使用这份目录里的默认模型。用户自己的密钥仍在设置里。', 'Automation and the main agent use the default in this catalog when no model is pinned. Personal keys stay in Settings.')}
        items={harness}
        catalog="harness"
        busy={busy}
        text={text}
        onSave={(form, id) => run(async () => { await adminApi.saveHarnessModel(modelWriteBody(form, { catalog: 'harness', creating: !id }), id); await load(); }, text('自动化模型已保存', 'Automation model saved'))}
        onDelete={(id) => run(async () => { await adminApi.deleteHarnessModel(id); await load(); }, text('自动化模型已删除', 'Automation model deleted'))}
      />
    </div>
  );
}

function Catalog({ title, hint, items, selectedKey, catalog, busy, text, onSelect, onSave, onDelete }) {
  const [draft, setDraft] = useState(EMPTY);
  const [editing, setEditing] = useState(null);
  return (
    <Block title={title} hint={hint}>
      <ul className="admin-list">
        {items.map((item) => (
          <li key={item.id || item.key}>
            <strong>{item.name || item.key}</strong>
            <span className="admin-muted">{item.key} · {item.provider} · {item.enabled ? text('启用', 'On') : text('停用', 'Off')}{item.is_default ? ` · ${text('默认', 'Default')}` : ''}{selectedKey === item.key ? ` · ${text('当前对话', 'Current chat')}` : ''}</span>
            <span className="admin-actions">
              {onSelect ? <button type="button" disabled={busy || !item.enabled} onClick={() => onSelect(item.key)}>{text('用作对话', 'Use for chat')}</button> : null}
              <button type="button" disabled={busy} onClick={() => { setEditing(item.id); setDraft({ ...EMPTY, ...item, api_key: '', max_tokens: item.max_tokens ?? '', temperature: item.temperature ?? '', top_p: item.top_p ?? '', seed: item.seed ?? '' }); }}>{text('编辑', 'Edit')}</button>
              <button type="button" disabled={busy} onClick={() => onDelete(item.id)}>{text('删除', 'Delete')}</button>
            </span>
          </li>
        ))}
      </ul>
      <ModelForm
        catalog={catalog}
        value={draft}
        editing={editing}
        busy={busy}
        text={text}
        onChange={setDraft}
        onSubmit={(event) => { event.preventDefault(); onSave(draft, editing); setEditing(null); setDraft(EMPTY); }}
        onCancel={() => { setEditing(null); setDraft(EMPTY); }}
      />
    </Block>
  );
}

function ModelForm({ catalog, value, editing, busy, text, onChange, onSubmit, onCancel }) {
  const set = (name, next) => onChange({ ...value, [name]: next });
  return (
    <form className="admin-form" onSubmit={onSubmit}>
      <h3>{editing ? text('编辑模型', 'Edit model') : text('新建模型', 'New model')}</h3>
      <label>{text('标识', 'Key')}<input required value={value.key} onChange={(event) => set('key', event.target.value)} /></label>
      <label>{text('名称', 'Name')}<input value={value.name} onChange={(event) => set('name', event.target.value)} /></label>
      <label>backend<input value={value.backend} onChange={(event) => set('backend', event.target.value)} /></label>
      <label>provider<input value={value.provider} onChange={(event) => set('provider', event.target.value)} /></label>
      <label>base_url<input value={value.base_url} onChange={(event) => set('base_url', event.target.value)} /></label>
      <label>api_key<input value={value.api_key} onChange={(event) => set('api_key', event.target.value)} placeholder={editing ? text('留空则不改', 'Leave blank to keep') : ''} autoComplete="off" /></label>
      <label>timeout_sec<input type="number" value={value.timeout_sec} onChange={(event) => set('timeout_sec', event.target.value)} /></label>
      <label>max_tokens<input value={value.max_tokens} onChange={(event) => set('max_tokens', event.target.value)} /></label>
      <label>thinking_level<input value={value.thinking_level} onChange={(event) => set('thinking_level', event.target.value)} /></label>
      <label>price_per_1k_input<input value={value.price_per_1k_input} onChange={(event) => set('price_per_1k_input', event.target.value)} /></label>
      <label>price_per_1k_output<input value={value.price_per_1k_output} onChange={(event) => set('price_per_1k_output', event.target.value)} /></label>
      <label className="admin-check"><input type="checkbox" checked={Boolean(value.enabled)} onChange={(event) => set('enabled', event.target.checked)} />{text('启用', 'Enabled')}</label>
      {catalog !== 'mybot' ? <label className="admin-check"><input type="checkbox" checked={Boolean(value.is_default)} onChange={(event) => set('is_default', event.target.checked)} />{text('自动化默认', 'Automation default')}</label> : null}
      <div className="admin-actions">
        <button type="submit" disabled={busy}>{text('保存', 'Save')}</button>
        {editing ? <button type="button" onClick={onCancel}>{text('取消', 'Cancel')}</button> : null}
      </div>
    </form>
  );
}
