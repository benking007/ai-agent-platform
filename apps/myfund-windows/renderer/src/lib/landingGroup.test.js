import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';

const landing = readFileSync(new URL('../pages/Landing.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles/landing.css', import.meta.url), 'utf8');

describe('landing group entry is temporarily hidden', () => {
  it('keeps SHOW_LANDING_GROUP === false', () => {
    const match = landing.match(/const SHOW_LANDING_GROUP\s*=\s*(true|false)\s*;/);
    assert.ok(match, 'SHOW_LANDING_GROUP must be declared in Landing.jsx');
    assert.equal(match[1], 'false');
  });

  it('does not render landing.group copy or landing-group-btn while the flag is off', () => {
    assert.match(landing, /\{SHOW_LANDING_GROUP && <GroupPopover t=\{t\} \/>\}/);
    assert.equal(
      landing.includes('<GroupPopover t={t} />') && !landing.includes('{SHOW_LANDING_GROUP && <GroupPopover t={t} />}'),
      false,
    );
    const ungated = landing.match(/^\s*<GroupPopover t=\{t\} \/>\s*$/m);
    assert.equal(ungated, null);
  });

  it('keeps GroupPopover, i18n keys, and QR styles for a reversible restore', () => {
    assert.match(landing, /function GroupPopover\(\{ t \}\)/);
    assert.match(landing, /className="landing-group-btn"/);
    assert.match(landing, /src="\/wechat-group-qr\.png"/);
    assert.equal(dictionaries.zh['landing.group'], '交流群');
    assert.equal(dictionaries.zh['landing.groupHint'], '扫码加入微信交流群');
    assert.equal(dictionaries.zh['landing.groupPending'], '二维码待上传');
    assert.equal(dictionaries.en['landing.group'], 'Community');
    assert.match(css, /\.landing-group\s*\{/);
    assert.match(css, /\.landing-group-btn\s*\{/);
  });
});
