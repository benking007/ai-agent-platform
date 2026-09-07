import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { serializeSegments } from '../data/templates.js';
import {
  applySubagentCommandToSegments,
  buildSubagentCommandMenuItems,
} from '../hooks/useChatComposerMenus.js';
import {
  FALLBACK_FACTORS,
  insertFactorSegment,
  matchFactorHints,
  normalizeFactorCatalog,
  removeFactorSegment,
  textToComposerSegments,
} from './factorComposer.js';

const home = readFileSync(new URL('../pages/NewTask.jsx', import.meta.url), 'utf8');
const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
const commandBar = readFileSync(new URL('../components/CommandBar.jsx', import.meta.url), 'utf8');
const composerMenus = readFileSync(new URL('../components/ComposerMenus.jsx', import.meta.url), 'utf8');
const menuHook = readFileSync(new URL('../hooks/useChatComposerMenus.js', import.meta.url), 'utf8');

describe('home hero shared @/# composer menus', () => {
  const factorCatalog = normalizeFactorCatalog({ items: FALLBACK_FACTORS });
  const subagents = [
    { name: 'data_fetcher', display_name: 'Data Fetcher' },
    { name: 'news_sentinel', display_name: 'News Sentinel' },
    { name: 'auto', display_name: 'Backend auto duplicate' },
  ];

  it('opens @ suggestions, inserts the chosen subagent, and keeps @auto last', () => {
    const items = buildSubagentCommandMenuItems('@da', subagents, {
      displayName: 'Create automation',
      description: 'Schedule it',
    });
    assert.deepEqual(items.map((item) => item.name), ['data_fetcher', 'auto']);
    assert.equal(items.at(-1).kind, 'automation');

    const selected = applySubagentCommandToSegments(
      textToComposerSegments('请交给 @DA'),
      items[0].name,
    );
    assert.equal(serializeSegments(selected), '请交给 @data_fetcher');
  });

  it('shows ten common # factors, opens the full picker, and inserts/removes a factor chip', () => {
    const hints = matchFactorHints('#', factorCatalog);
    assert.equal(hints.length, 10);
    assert.match(composerMenus, /data-testid="chat-factor-command-more"/);
    assert.match(composerMenus, /<FactorPickerModal/);

    const inserted = insertFactorSegment(textToComposerSegments('分析 #'), hints[0]);
    const chip = inserted.find((segment) => segment.type === 'chip');
    assert.equal(chip.kind, 'factor');
    assert.equal(serializeSegments(inserted), `分析 ${chip.label}`);
    assert.equal(serializeSegments(removeFactorSegment(inserted, chip.id)), '分析');
  });

  it('serializes selected @ and # values into the exact submitted plain text', () => {
    let segments = applySubagentCommandToSegments(
      textToComposerSegments('@da'),
      'data_fetcher',
    );
    segments = segments.map((segment) => (
      segment.type === 'text' ? { ...segment, value: `${segment.value}#` } : segment
    ));
    segments = insertFactorSegment(
      segments,
      factorCatalog.find((factor) => factor.factor_key === 'earnings_to_price'),
    );
    assert.equal(serializeSegments(segments), '@data_fetcher #EP因子');
  });

  it('connects both hosts to one hook/component contract and preserves submit serialization', () => {
    assert.match(home, /useChatComposerMenus\(\{/);
    assert.match(home, /<ComposerMenus menus=\{heroComposerMenus\}/);
    assert.match(home, /className="composer-menu-host" ref=\{heroComposerMenus\.rootRef\}/);
    assert.match(home, /onInputKeyDown=\{heroComposerMenus\.handleInputKeyDown\}/);
    assert.match(home, /onInputBlur=\{heroComposerMenus\.dismissMenus\}/);
    assert.match(chatStream, /<ComposerMenus menus=\{composerMenus\}/);
    assert.match(menuHook, /chatApi\.subagents\(\)/);
    assert.match(menuHook, /factorsApi\.list\(\)/);
    assert.match(commandBar, /const plain = chipMode \? serializeSegments\(segments\)/);
    assert.match(home, /onSubmit=\{handleHeroSubmit\}/);
  });
});
