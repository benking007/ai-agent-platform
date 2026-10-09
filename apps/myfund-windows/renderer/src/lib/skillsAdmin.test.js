import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';
import {
  SKILLS_LIST_WIDTH_DEFAULT,
  SKILLS_LIST_WIDTH_KEY,
  SKILLS_LIST_WIDTH_MIN,
  clampSkillsListWidth,
  escapeHtml,
  filterSkills,
  highlightLanguage,
  highlightSource,
  normalizeSkills,
  readSkillsListWidthPref,
  skillFileKey,
  skillsListWidthFromDrag,
  utf8Bytes,
  writeSkillsListWidthPref,
} from './skillsAdmin.js';

const sample = normalizeSkills({
  items: [
    {
      name: 'gold',
      bytes_total: 1200,
      files: [
        { file: 'SKILL.md', bytes: 800 },
        { file: 'scripts/run.py', bytes: 400 },
      ],
    },
    {
      name: 'fin-data-macro',
      bytes_total: 90,
      files: [{ file: 'config.yml', bytes: 90 }],
    },
  ],
});

test('normalizeSkills maps list payload and drops empty names/files', () => {
  assert.equal(sample.length, 2);
  assert.equal(sample[0].name, 'gold');
  assert.equal(sample[0].files[1].file, 'scripts/run.py');
  assert.deepEqual(normalizeSkills({
    items: [{ name: '', files: [{ file: 'SKILL.md', bytes: 1 }] }, { name: 'ok', files: [{ file: '', bytes: 2 }] }],
  }), [{ name: 'ok', bytes_total: 0, files: [] }]);
  assert.throws(() => normalizeSkills({}), /技能列表响应格式无效/);
});

test('filterSkills matches skill name or nested file path', () => {
  assert.deepEqual(filterSkills(sample, '').map((item) => item.name), ['gold', 'fin-data-macro']);
  assert.deepEqual(filterSkills(sample, 'GOLD').map((item) => item.name), ['gold']);
  assert.deepEqual(filterSkills(sample, 'run.py').map((item) => item.name), ['gold']);
  assert.deepEqual(filterSkills(sample, 'yml').map((item) => item.name), ['fin-data-macro']);
  assert.deepEqual(filterSkills(sample, 'missing'), []);
});

test('highlightSource colors markdown/python/yaml and escapes HTML', () => {
  assert.equal(highlightLanguage('SKILL.md'), 'markdown');
  assert.equal(highlightLanguage('scripts/run.py'), 'python');
  assert.equal(highlightLanguage('config.yml'), 'yaml');
  const md = highlightSource('# Title\nUse `code` and [doc](https://x)\n', 'markdown');
  assert.match(md, /hl-heading/);
  assert.match(md, /hl-code/);
  assert.match(md, /hl-link/);
  const py = highlightSource('def hello():\n    # note\n    return "ok"\n', 'python');
  assert.match(py, /hl-keyword/);
  assert.match(py, /hl-comment/);
  assert.match(py, /hl-string/);
  const yml = highlightSource('name: demo\n# comment\nenabled: true\n', 'yaml');
  assert.match(yml, /hl-key/);
  assert.match(yml, /hl-comment/);
  assert.match(yml, /hl-keyword/);
  assert.equal(escapeHtml('<script>'), '&lt;script&gt;');
  assert.match(highlightSource('<script>alert(1)</script>', 'plaintext'), /&lt;script&gt;/);
  assert.doesNotMatch(highlightSource('<script>alert(1)</script>', 'markdown'), /<script>/);
});

test('skills list width clamps to 200px–50% and persists preference', () => {
  assert.equal(clampSkillsListWidth(120, 800), SKILLS_LIST_WIDTH_MIN);
  assert.equal(clampSkillsListWidth(600, 800), 400);
  assert.equal(clampSkillsListWidth('x', 800), SKILLS_LIST_WIDTH_DEFAULT);
  assert.equal(skillsListWidthFromDrag({
    startWidth: 280,
    startX: 100,
    clientX: 40,
    containerWidth: 800,
  }), 220);
  const store = new Map();
  const storage = {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => { store.set(key, String(value)); },
  };
  writeSkillsListWidthPref(storage, 333);
  assert.equal(store.get(SKILLS_LIST_WIDTH_KEY), '333');
  assert.equal(readSkillsListWidthPref(storage, 900), 333);
  assert.equal(readSkillsListWidthPref({ getItem: () => { throw new Error('blocked'); } }, 900), SKILLS_LIST_WIDTH_DEFAULT);
});

test('utf8Bytes and skillFileKey cover editor meta', () => {
  assert.equal(utf8Bytes('你好'), 6);
  assert.equal(skillFileKey('gold', 'SKILL.md'), 'gold::SKILL.md');
});

test('skills files API encodes skill and file segments', () => {
  const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
  assert.match(client, /get: \(skill, file\) => api\.get\(\s*`\/admin\/skills-files\/\$\{encodeURIComponent\(skill\)\}\/\$\{encodeURIComponent\(file\)\}`/);
  assert.match(client, /update: \(skill, file, content\) => api\.put\(\s*`\/admin\/skills-files\/\$\{encodeURIComponent\(skill\)\}\/\$\{encodeURIComponent\(file\)\}`/);
  assert.equal(
    `/admin/skills-files/${encodeURIComponent('fin data')}/${encodeURIComponent('scripts/run.py')}`,
    '/admin/skills-files/fin%20data/scripts%2Frun.py',
  );
});

test('skills admin page wires list/get/update, highlight editor, resize and no mutate UI', () => {
  const page = readFileSync(new URL('../pages/SkillsAdmin.jsx', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');
  const styles = readFileSync(new URL('../styles/admin.css', import.meta.url), 'utf8');

  assert.match(app, /lazy\(\(\) => import\('\.\/pages\/SkillsAdmin\.jsx'\)\)/);
  assert.match(app, /path="\/admin\/skills"/);
  assert.match(app, /<SkillsAdmin \/>/);
  assert.match(sidebar, /to: '\/admin\/skills', labelKey: 'nav\.skills'/);

  assert.match(page, /skillsFilesApi\.list\(\)/);
  assert.match(page, /skillsFilesApi\.get\(skill, file\)/);
  assert.match(page, /skillsFilesApi\.update\(selectedSkill, selectedFile, draft\)/);
  assert.match(page, /window\.confirm\(t\('admin\.skillsFilesUnsavedConfirm'\)\)/);
  assert.match(page, /ReactMarkdown remarkPlugins=\{\[remarkGfm\]\}/);
  assert.match(page, /data-testid="skills-highlight-editor"/);
  assert.match(page, /dangerouslySetInnerHTML/);
  assert.match(page, /onScroll=\{syncScroll\}/);
  assert.match(page, /data-testid="skills-resize-handle"/);
  assert.match(page, /onMouseDown=\{onResizeStart\}/);
  assert.match(page, /writeSkillsListWidthPref/);
  assert.match(page, /data-testid="skills-search"/);

  assert.doesNotMatch(page, /skillsFilesApi\.(create|remove|delete)/);
  assert.doesNotMatch(page, /t\('common\.delete'\)/);
  assert.doesNotMatch(page, /新增技能|删除技能|createSkill|deleteSkill/);

  assert.match(styles, /\.skills-files-layout/);
  assert.match(styles, /\.skills-resize-handle/);
  assert.match(styles, /\.skills-highlight-textarea/);
  assert.match(styles, /color: transparent/);
});

test('skills copy is paired in Chinese and English', () => {
  const keys = Object.keys(dictionaries.zh).filter((key) => (
    key === 'nav.skills' || key.startsWith('admin.skills')
  ));
  assert.ok(keys.length >= 18);
  keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
  assert.equal(dictionaries.zh['nav.skills'], '技能管理');
  assert.equal(dictionaries.zh['admin.skillsFiles'], '技能管理');
});
