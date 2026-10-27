import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const home = readFileSync(new URL('../pages/manage/BotManageHome.jsx', import.meta.url), 'utf8');
const expert = readFileSync(new URL('../pages/manage/ExpertAnalysis.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');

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
  assert.match(expert, /import \{ Reader \} from '\.\.\/Chat\.jsx'/);
  assert.match(expert, /<PeerThread/);
  assert.match(css, /\.manage-card/);
  assert.match(css, /\.expert-layout\.has-thread/);
  assert.match(css, /grid-template-columns:\s*minmax\(0,\s*320px\)/);
});
