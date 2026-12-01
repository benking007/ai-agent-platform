import { useEffect, useState } from 'react';
import { adminText } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, Editor, Status, useBusy } from './ui.jsx';

export default function CopyPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [agents, setAgents] = useState([]);
  const [role, setRole] = useState('');
  const [agentText, setAgentText] = useState('');
  const [templates, setTemplates] = useState([]);
  const [templateKey, setTemplateKey] = useState('');
  const [templateBody, setTemplateBody] = useState('');
  const [templateEnabled, setTemplateEnabled] = useState(true);
  const [rules, setRules] = useState('');
  const [indexText, setIndexText] = useState('');
  const [guides, setGuides] = useState([]);
  const [guideName, setGuideName] = useState('');
  const [guideText, setGuideText] = useState('');
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  function chooseAgent(items, nextRole = items[0]?.role) {
    const item = items.find((entry) => entry.role === nextRole) || items[0];
    setRole(item?.role || '');
    setAgentText(item?.content || '');
  }

  function chooseTemplate(items, key = items[0]?.key) {
    const item = items.find((entry) => entry.key === key) || items[0];
    setTemplateKey(item?.key || '');
    setTemplateBody(item?.template_body || '');
    setTemplateEnabled(item?.enabled !== false);
  }

  async function load() {
    const [agentDoc, templateDoc, ruleDoc, indexDoc, guideDoc] = await Promise.all([
      adminApi.agents(),
      adminApi.templates(),
      adminApi.hardRules(),
      adminApi.indexFile(),
      adminApi.guides(),
    ]);
    const agentItems = agentDoc?.items || [];
    const templateItems = templateDoc?.items || [];
    setAgents(agentItems);
    chooseAgent(agentItems, role);
    setTemplates(templateItems);
    chooseTemplate(templateItems, templateKey);
    setRules(ruleDoc?.content || '');
    setIndexText(indexDoc?.content || '');
    setGuides(guideDoc?.items || []);
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  async function openGuide(name) {
    const doc = await adminApi.guide(name);
    setGuideName(name);
    setGuideText(doc?.content || '');
  }

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Block title={text('Agent 角色文案', 'Agent role files')} hint={text('invest、creator、executor、automation、summarize。', 'invest, creator, executor, automation, and summarize.')}>
        <select aria-label={text('角色', 'Role')} value={role} onChange={(event) => chooseAgent(agents, event.target.value)}>
          {agents.map((item) => <option key={item.role} value={item.role}>{item.role} · {item.file}</option>)}
        </select>
        <Editor value={agentText} onChange={setAgentText} />
        <button type="button" disabled={busy || !role} onClick={() => run(async () => { await adminApi.saveAgent(role, agentText); await load(); }, text('角色文案已保存', 'Role file saved'))}>{text('保存角色文案', 'Save role file')}</button>
      </Block>
      <Block title={text('提示词模板', 'Prompt templates')} hint={text('含对话系统模板。下一轮会话生效。', 'Includes the chat system template. Applies on the next conversation.')}>
        <select aria-label={text('模板', 'Template')} value={templateKey} onChange={(event) => chooseTemplate(templates, event.target.value)}>
          {templates.map((item) => <option key={item.key} value={item.key}>{item.name || item.key}</option>)}
        </select>
        <Editor value={templateBody} onChange={setTemplateBody} />
        <label className="admin-check"><input type="checkbox" checked={templateEnabled} onChange={(event) => setTemplateEnabled(event.target.checked)} />{text('启用', 'Enabled')}</label>
        <button type="button" disabled={busy || !templateKey} onClick={() => run(async () => { await adminApi.saveTemplate(templateKey, { template_body: templateBody, enabled: templateEnabled }); await load(); }, text('模板已保存', 'Template saved'))}>{text('保存模板', 'Save template')}</button>
      </Block>
      <Block title="HARD_RULES.md" hint={text('全局硬约束，会话和回复整理都会读。', 'Global hard rules read by conversations and the answer pass.')}>
        <Editor value={rules} onChange={setRules} />
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveHardRules(rules); await load(); }, text('硬约束已保存', 'Hard rules saved'))}>{text('保存硬约束', 'Save hard rules')}</button>
      </Block>
      <Block title="FIN_DATA_INDEX.md" hint={text('注入会话的数据索引。', 'Data index injected into conversations.')}>
        <Editor value={indexText} onChange={setIndexText} />
        <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.saveIndexFile(indexText); await load(); }, text('数据索引已保存', 'Data index saved'))}>{text('保存数据索引', 'Save data index')}</button>
      </Block>
      <Block title={text('分析框架', 'Analysis guides')}>
        <div className="admin-actions">
          {guides.map((item) => <button type="button" key={item.name} onClick={() => run(() => openGuide(item.name))}>{item.name}</button>)}
        </div>
        {guideName ? <p className="admin-muted">{guideName}</p> : null}
        <Editor value={guideText} onChange={setGuideText} />
        <button type="button" disabled={busy || !guideName} onClick={() => run(async () => { await adminApi.saveGuide(guideName, guideText); }, text('分析框架已保存', 'Guide saved'))}>{text('保存分析框架', 'Save guide')}</button>
      </Block>
    </div>
  );
}
