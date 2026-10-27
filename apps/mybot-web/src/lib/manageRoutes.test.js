import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const home = readFileSync(new URL('../pages/manage/BotManageHome.jsx', import.meta.url), 'utf8');
const edit = readFileSync(new URL('../pages/manage/BotEdit.jsx', import.meta.url), 'utf8');
const expert = readFileSync(new URL('../pages/manage/ExpertAnalysis.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');
const schedules = readFileSync(new URL('../pages/manage/ScheduleList.jsx', import.meta.url), 'utf8');
const automationsUrl = readFileSync(new URL('./myfundAutomations.js', import.meta.url), 'utf8');

test('manage routes and chat entry point', () => {
  assert.match(app, /path="\/:botId\/manage"/);
  assert.match(app, /path="\/:botId\/manage\/edit"/);
  assert.match(app, /path="\/:botId\/manage\/expert"/);
  assert.match(chat, /navigate\(`\/\$\{id\}\/manage`\)/);
  assert.equal(chat.includes('className="manager"'), false);
  assert.equal(chat.includes('className="history"'), false);
  assert.equal(home.includes('分享'), false);
  assert.match(home, /专家分析/);
  assert.match(home, /定时任务/);
  assert.match(home, /资料库/);
  assert.equal(home.includes('0 已开启'), false);
  assert.match(home, /mybotsApi\.schedules/);
  assert.match(home, /enabled_count/);
  assert.match(home, /已开启/);
  assert.match(app, /ScheduleList/);
  assert.equal(app.includes('ManagePlaceholder title="定时任务"'), false);
  assert.match(expert, /import \{ Reader \} from '\.\.\/Chat\.jsx'/);
  assert.match(expert, /<PeerThread/);
  assert.match(css, /\.manage-card/);
  assert.match(css, /\.expert-layout\.has-thread/);
  assert.match(css, /grid-template-columns:\s*minmax\(0,\s*320px\)/);
  assert.match(schedules, /formatScheduleLabel/);
  assert.match(schedules, /myfundAutomationsUrl/);
  assert.match(schedules, /target="_blank"/);
  assert.match(schedules, /role="switch"/);
  assert.match(schedules, /notify_channels/);
  assert.match(automationsUrl, /https:\/\/myfund\.work/);
  assert.match(automationsUrl, /\/automations/);
  assert.match(css, /@media \(min-width: 880px\)/);
});

test('bot edit toggles stay inline and omit peer delivery', () => {
  assert.match(edit, /className="manage-toggle"/);
  assert.match(edit, /<span>启用<\/span>/);
  assert.match(edit, /<span>挂载专家（myfund_expert）<\/span>/);
  assert.match(edit, /expert_mounted: expertMounted/);
  assert.equal(edit.includes('delivery_peer_bot_id'), false);
  assert.equal(edit.includes('peerBotId'), false);
  assert.equal(edit.includes('投递到 peer bot'), false);
  assert.equal(edit.includes('<select'), false);
  assert.match(css, /\.manage-toggle\b/);
  assert.match(css, /\.manage-toggle input\[type="checkbox"\]/);
  assert.match(css, /\.manage-edit-form input:not\(\[type="checkbox"\]\)/);
});
