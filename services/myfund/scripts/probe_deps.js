// 依赖树探查：agim-agent factory → 全部相对 import 文件
const fs = require('fs');
const path = require('path');

const ROOT = '/root/workspace/agim';
const q = ['dist/plugins/agents/agim-agent/factory.js'];
const seen = new Set();
const missing = [];

while (q.length) {
  const f = q.pop();
  if (seen.has(f)) continue;
  const abs = f.startsWith(ROOT) ? f : path.join(ROOT, f);
  if (!fs.existsSync(abs)) { missing.push(f); continue; }
  seen.add(abs);
  const src = fs.readFileSync(abs, 'utf8');
  const re = /from\s+'(\.[^']+)'|import\s+'(\.[^']+)'/g;
  let m;
  while ((m = re.exec(src))) {
    const p = m[1] || m[2];
    const base = path.resolve(path.dirname(abs), p);
    let hit = null;
    if (fs.existsSync(base) && fs.statSync(base).isFile()) hit = base;
    else for (const c of [base + '.js', base + '/index.js', base + '.mjs']) {
      if (fs.existsSync(c)) { hit = c; break; }
    }
    if (hit) q.push(hit);
    else missing.push(base);
  }
}

const list = [...seen].sort();
console.log('依赖文件数:', list.length);
for (const f of list) console.log('  ' + f.replace(ROOT + '/', ''));
if (missing.length) {
  console.log('\n未解析（可能带 .js 已存在或非文件）:', missing.length);
  for (const f of missing.slice(0, 20)) console.log('  ?' + f);
}
