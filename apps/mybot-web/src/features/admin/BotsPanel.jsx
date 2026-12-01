import { useEffect, useState } from 'react';
import { adminText, parseJsonObject } from '../../lib/adminPayload.js';
import { adminApi, uploadSharedSkill } from './adminApi.js';
import { Block, Editor, Status, useBusy } from './ui.jsx';

export default function BotsPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [memo, setMemo] = useState(null);
  const [globalForm, setGlobalForm] = useState({ inject_limit: 50, char_cap: 4000 });
  const [botForm, setBotForm] = useState({ bot_id: '', inject_limit: 50, char_cap: 4000 });
  const [skills, setSkills] = useState([]);
  const [skillName, setSkillName] = useState('');
  const [fileName, setFileName] = useState('');
  const [fileText, setFileText] = useState('');
  const [registry, setRegistry] = useState([]);
  const [filesJson, setFilesJson] = useState('{\n  "SKILL.md": "---\\nname: example\\ndescription: example shared skill\\n---\\n# example\\n"\n}');
  const [tools, setTools] = useState('');
  const [tickets, setTickets] = useState([]);
  const [bundled, setBundled] = useState([]);
  const [versionId, setVersionId] = useState('');
  const [assign, setAssign] = useState({ id: '', mode: 'all', bot_ids: '' });
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function load() {
    const [memoDoc, skillDoc, registryDoc, ticketDoc, bundledDoc] = await Promise.all([
      adminApi.memo(),
      adminApi.skills(),
      adminApi.registry(),
      adminApi.tickets(),
      adminApi.bundled(),
    ]);
    setMemo(memoDoc);
    setGlobalForm({
      inject_limit: memoDoc?.global?.inject_limit ?? memoDoc?.defaults?.inject_limit ?? 50,
      char_cap: memoDoc?.global?.char_cap ?? memoDoc?.defaults?.char_cap ?? 4000,
    });
    setSkills(skillDoc?.items || []);
    setRegistry(registryDoc?.items || []);
    setTickets(Array.isArray(ticketDoc?.items) ? ticketDoc.items : []);
    setBundled(Array.isArray(bundledDoc?.items) ? bundledDoc.items : []);
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  const selected = skills.find((item) => item.name === skillName);

  return (
    <div className="admin-stack">
      {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
      <Status error={error} ok={ok} />
      <Block title={text('便签注入上限', 'Memo inject limits')} hint={text('全局上限，以及单个 Bot 的覆盖。', 'A global cap, plus a per-bot override.')}>
        <form className="admin-form" onSubmit={(event) => { event.preventDefault(); run(async () => { await adminApi.saveMemo({ scope: 'global', bot_id: null, inject_limit: Number(globalForm.inject_limit), char_cap: Number(globalForm.char_cap) }); await load(); }, text('全局上限已保存', 'Global limit saved')); }}>
          <label>inject_limit<input type="number" value={globalForm.inject_limit} onChange={(event) => setGlobalForm({ ...globalForm, inject_limit: event.target.value })} /></label>
          <label>char_cap<input type="number" value={globalForm.char_cap} onChange={(event) => setGlobalForm({ ...globalForm, char_cap: event.target.value })} /></label>
          <button type="submit" disabled={busy}>{text('保存全局', 'Save global')}</button>
        </form>
        <form className="admin-form" onSubmit={(event) => { event.preventDefault(); run(async () => { await adminApi.saveMemo({ scope: 'bot', bot_id: Number(botForm.bot_id), inject_limit: Number(botForm.inject_limit), char_cap: Number(botForm.char_cap) }); await load(); }, text('Bot 上限已保存', 'Bot limit saved')); }}>
          <label>bot_id<input required value={botForm.bot_id} onChange={(event) => setBotForm({ ...botForm, bot_id: event.target.value })} /></label>
          <label>inject_limit<input type="number" value={botForm.inject_limit} onChange={(event) => setBotForm({ ...botForm, inject_limit: event.target.value })} /></label>
          <label>char_cap<input type="number" value={botForm.char_cap} onChange={(event) => setBotForm({ ...botForm, char_cap: event.target.value })} /></label>
          <button type="submit" disabled={busy}>{text('保存 Bot 覆盖', 'Save bot override')}</button>
        </form>
        <ul className="admin-list">
          {(memo?.bots || []).map((item) => (
            <li key={item.bot_id}>
              <strong>Bot {item.bot_id}</strong>
              <span className="admin-muted">inject {item.inject_limit} · chars {item.char_cap}</span>
              <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.deleteMemo(item.bot_id); await load(); }, text('已恢复全局', 'Reverted to global'))}>{text('恢复全局', 'Use global')}</button>
            </li>
          ))}
        </ul>
      </Block>
      <Block title={text('已安装技能源码', 'Installed skill source')} hint={text('只改已有文件，不在这里新建或删除技能。', 'Edit existing files. Create and delete stay out of this list.')}>
        <select aria-label={text('技能', 'Skill')} value={skillName} onChange={(event) => { setSkillName(event.target.value); setFileName(''); setFileText(''); }}>
          <option value="">{text('选择技能', 'Choose a skill')}</option>
          {skills.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}
        </select>
        {selected ? (
          <div className="admin-actions">
            {(selected.files || []).map((file) => (
              <button type="button" key={file.file} onClick={() => run(async () => { const doc = await adminApi.skillFile(skillName, file.file); setFileName(file.file); setFileText(doc?.content || ''); })}>{file.file}</button>
            ))}
          </div>
        ) : null}
        {fileName ? <p className="admin-muted">{skillName}/{fileName}</p> : null}
        <Editor value={fileText} onChange={setFileText} />
        <button type="button" disabled={busy || !fileName} onClick={() => run(() => adminApi.saveSkillFile(skillName, fileName, fileText), text('技能文件已保存', 'Skill file saved'))}>{text('保存文件', 'Save file')}</button>
      </Block>
      <Block title={text('共享技能库', 'Shared skill registry')} hint={text('审核、启用、分配、停用和导入内置技能。单个 Bot 的技能开关仍在对话里。', 'Review, activate, assign, disable, and import bundled skills. Per-bot toggles stay in chat.')}>
        <ul className="admin-list">
          {registry.map((item) => (
            <li key={item.id}>
              <strong>{item.name || item.id}</strong>
              <span className="admin-muted">{item.latest?.status || item.status || ''} · {item.active_version || text('无生效版本', 'No active version')}</span>
              <span className="admin-actions">
                <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.disableRegistry(item.id); await load(); }, text('已停用', 'Disabled'))}>{text('停用', 'Disable')}</button>
                <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.deleteRegistry(item.id); await load(); }, text('已删除', 'Deleted'))}>{text('删除', 'Delete')}</button>
              </span>
            </li>
          ))}
        </ul>
        <form className="admin-form" onSubmit={(event) => { event.preventDefault(); run(async () => { await adminApi.createRegistry({ files: parseJsonObject(filesJson, 'skill_files'), required_tools: tools.split(',').map((item) => item.trim()).filter(Boolean) }); await load(); }, text('草稿已创建', 'Draft created')); }}>
          <h3>{text('用文件新建共享技能', 'Create a shared skill from files')}</h3>
          <Editor value={filesJson} onChange={setFilesJson} rows={8} />
          <label>{text('所需工具，逗号分隔', 'Required tools, comma separated')}<input value={tools} onChange={(event) => setTools(event.target.value)} /></label>
          <button type="submit" disabled={busy}>{text('创建草稿', 'Create draft')}</button>
        </form>
        <label className="admin-row">{text('上传 zip', 'Upload zip')}<input type="file" accept=".zip,application/zip" onChange={(event) => { const file = event.target.files?.[0]; if (file) run(async () => { await uploadSharedSkill(file); await load(); }, text('已上传', 'Uploaded')); }} /></label>
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); const id = event.currentTarget.elements.skillId.value.trim(); run(async () => { await adminApi.reviewRegistry(id, { version_id: versionId.trim() }); await load(); }, text('已提交审核', 'Review submitted')); }}>
          <input name="skillId" placeholder="skill id" aria-label="skill id" required />
          <input value={versionId} onChange={(event) => setVersionId(event.target.value)} placeholder="version id" aria-label="version id" required />
          <button type="submit" disabled={busy}>{text('审核', 'Review')}</button>
          <button type="button" disabled={busy} onClick={(event) => { const form = event.currentTarget.form; const id = form.elements.skillId.value.trim(); run(async () => { await adminApi.activateRegistry(id, { version_id: versionId.trim() }); await load(); }, text('已启用版本', 'Version activated')); }}>{text('启用版本', 'Activate')}</button>
        </form>
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(async () => { await adminApi.assignRegistry(assign.id.trim(), { mode: assign.mode, bot_ids: assign.bot_ids.split(',').map((item) => Number(item.trim())).filter((item) => Number.isInteger(item)) }); await load(); }, text('分配已保存', 'Assignment saved')); }}>
          <input value={assign.id} onChange={(event) => setAssign({ ...assign, id: event.target.value })} placeholder="skill id" aria-label={text('分配技能', 'Assignment skill')} required />
          <select aria-label={text('分配方式', 'Assignment mode')} value={assign.mode} onChange={(event) => setAssign({ ...assign, mode: event.target.value })}>
            <option value="all">all</option>
            <option value="include">include</option>
            <option value="exclude">exclude</option>
          </select>
          <input value={assign.bot_ids} onChange={(event) => setAssign({ ...assign, bot_ids: event.target.value })} placeholder="bot ids" aria-label="bot ids" />
          <button type="submit" disabled={busy}>{text('保存分配', 'Save assignment')}</button>
        </form>
        <h3>{text('待人工审核', 'Manual review')}</h3>
        <ul className="admin-list">{(Array.isArray(tickets) ? tickets : []).map((item) => <li key={item.id}><strong>{item.name || item.skill_id}</strong><span className="admin-muted">{item.id}</span></li>)}</ul>
        <h3>{text('内置技能', 'Bundled skills')}</h3>
        <ul className="admin-list">
          {(Array.isArray(bundled) ? bundled : []).map((item) => (
            <li key={item.id || item.name}>
              <strong>{item.name || item.id}</strong>
              <button type="button" disabled={busy || item.bot_blocked} onClick={() => run(async () => { await adminApi.importBundled(item.name || item.id); await load(); }, text('已导入', 'Imported'))}>{text('导入', 'Import')}</button>
            </li>
          ))}
        </ul>
      </Block>
    </div>
  );
}
