import { useEffect, useState } from 'react';
import { adminText, automationPutBody, chatGatePutBody, parseJsonObject, splitAutomationConfig } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, Editor, Status, useBusy } from './ui.jsx';

export default function RuntimePanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [gate, setGate] = useState('');
  const [engine, setEngine] = useState('');
  const [validation, setValidation] = useState('');
  const [notify, setNotify] = useState('');
  const [groups, setGroups] = useState([]);
  const [subagents, setSubagents] = useState([]);
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function load() {
    const [gateDoc, automation, agents] = await Promise.all([
      adminApi.chatGate(),
      adminApi.automation(),
      adminApi.subagents(),
    ]);
    setGate(JSON.stringify(gateDoc?.config || {}, null, 2));
    const parts = splitAutomationConfig(automation?.config || {});
    setEngine(JSON.stringify(parts.engine, null, 2));
    setValidation(JSON.stringify(parts.validation_contract, null, 2));
    setNotify(JSON.stringify(parts.notify, null, 2));
    setGroups(automation?.available_tool_groups || []);
    setSubagents(agents?.items || []);
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  function currentAutomation() {
    return automationPutBody({
      config: {
        ...parseJsonObject(engine, 'automation'),
        validation_contract: parseJsonObject(validation, 'validation'),
        notify: parseJsonObject(notify, 'notify'),
      },
    });
  }

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Block title={text('主代理门控', 'Main-agent gate')} hint={text('保存后下一轮对话生效。环境覆盖项需要重启才变。', 'Saved values apply on the next conversation. Environment overrides change after a restart.')}>
        <Editor value={gate} onChange={setGate} />
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveChatGate(chatGatePutBody(parseJsonObject(gate, 'chat_gate'))); await load(); }, text('门控已保存', 'Gate saved'))}>{text('保存门控', 'Save gate')}</button>
      </Block>
      <Block title={text('自动化引擎与工具组', 'Automation engine and tool groups')} hint={text('工具组是引擎 JSON 里的 tool_groups。下面列出可用组，保存时发送完整配置。', 'Tool groups live in tool_groups. The list below is the available set. Save sends the full config.')}>
        <p className="admin-muted">{groups.map((item) => item.key).join('、') || text('暂无工具组', 'No tool groups')}</p>
        <Editor value={engine} onChange={setEngine} rows={16} />
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveAutomation(currentAutomation()); await load(); }, text('引擎已保存', 'Engine saved'))}>{text('保存引擎', 'Save engine')}</button>
      </Block>
      <Block title={text('验收契约', 'Validation contract')} hint={text('和通知投递一起写进同一份自动化配置。', 'Stored in the same automation config as notification delivery.')}>
        <Editor value={validation} onChange={setValidation} rows={8} />
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveAutomation(currentAutomation()); await load(); }, text('验收契约已保存', 'Validation saved'))}>{text('保存验收契约', 'Save validation')}</button>
      </Block>
      <Block title={text('通知投递', 'Notification delivery')}>
        <Editor value={notify} onChange={setNotify} rows={8} />
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveAutomation(currentAutomation()); await load(); }, text('通知投递已保存', 'Notification delivery saved'))}>{text('保存通知投递', 'Save delivery')}</button>
      </Block>
      <Subagents items={subagents} busy={busy} text={text} run={run} reload={load} />
    </div>
  );
}

function Subagents({ items, busy, text, run, reload }) {
  const [form, setForm] = useState({ name: '', display_name: '', description: '', tools: '', readonly: true, max_react_steps: 8, timeout_seconds: 120, audit_level: 'strict' });
  const set = (name, value) => setForm((current) => ({ ...current, [name]: value }));
  return (
    <Block title={text('专职子代理', 'Specialist subagents')} hint={text('这是可开关的专职执行代理，不是已经去掉的专家链。', 'These are specialist executors. They are separate from the removed expert chain.')}>
      <ul className="admin-list">
        {items.map((item) => (
          <li key={item.id}>
            <strong>{item.display_name || item.name}</strong>
            <span className="admin-muted">{item.name} · v{item.version} · {item.enabled ? text('启用', 'On') : text('停用', 'Off')}</span>
            <span className="admin-actions">
              <button type="button" disabled={busy} onClick={() => run(async () => {
                const body = { enabled: !item.enabled, change_note: '切换启停状态' };
                if (Number(item.version) >= 1) body.expected_version = Number(item.version);
                await adminApi.enableSubagent(item.id, body);
                await reload();
              }, text('启停已更新', 'Enabled state updated'))}>{item.enabled ? text('停用', 'Disable') : text('启用', 'Enable')}</button>
              <button type="button" disabled={busy} onClick={() => run(async () => {
                await adminApi.deleteSubagent(item.id, { change_note: '软删除', expected_version: Number(item.version) >= 1 ? Number(item.version) : undefined });
                await reload();
              }, text('已停用并标记删除', 'Disabled and marked deleted'))}>{text('删除', 'Delete')}</button>
            </span>
          </li>
        ))}
      </ul>
      <form className="admin-form" onSubmit={(event) => {
        event.preventDefault();
        run(async () => {
          await adminApi.createSubagent({
            name: form.name.trim(),
            display_name: form.display_name.trim(),
            description: form.description.trim(),
            agent_type: 'executor',
            tool_whitelist: form.tools.split(',').map((item) => item.trim()).filter(Boolean),
            readonly: Boolean(form.readonly),
            max_react_steps: Number(form.max_react_steps),
            timeout_seconds: Number(form.timeout_seconds),
            audit_level: form.audit_level,
            change_note: '创建子代理',
          });
          await reload();
          setForm({ name: '', display_name: '', description: '', tools: '', readonly: true, max_react_steps: 8, timeout_seconds: 120, audit_level: 'strict' });
        }, text('子代理已创建', 'Subagent created'));
      }}>
        <h3>{text('新建专职子代理', 'New specialist')}</h3>
        <label>name<input required value={form.name} onChange={(event) => set('name', event.target.value)} placeholder="research_helper" /></label>
        <label>{text('显示名', 'Display name')}<input required value={form.display_name} onChange={(event) => set('display_name', event.target.value)} /></label>
        <label>{text('说明（至少 12 字）', 'Description (at least 12 characters)')}<input required minLength={12} value={form.description} onChange={(event) => set('description', event.target.value)} /></label>
        <label>{text('工具白名单，逗号分隔', 'Tool whitelist, comma separated')}<input value={form.tools} onChange={(event) => set('tools', event.target.value)} /></label>
        <label>max_react_steps<input type="number" value={form.max_react_steps} onChange={(event) => set('max_react_steps', event.target.value)} /></label>
        <label>timeout_seconds<input type="number" value={form.timeout_seconds} onChange={(event) => set('timeout_seconds', event.target.value)} /></label>
        <label>audit_level
          <select value={form.audit_level} onChange={(event) => set('audit_level', event.target.value)}>
            <option value="strict">strict</option>
            <option value="trace">trace</option>
            <option value="summary">summary</option>
          </select>
        </label>
        <label className="admin-check"><input type="checkbox" checked={form.readonly} onChange={(event) => set('readonly', event.target.checked)} />readonly</label>
        <button type="submit" disabled={busy}>{text('创建', 'Create')}</button>
      </form>
    </Block>
  );
}
