import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { dictionaries } from './i18n.js';

const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
const commandBar = readFileSync(new URL('../components/CommandBar.jsx', import.meta.url), 'utf8');
const composerMenus = readFileSync(new URL('../components/ComposerMenus.jsx', import.meta.url), 'utf8');
const picker = readFileSync(new URL('../components/FactorPickerModal.jsx', import.meta.url), 'utf8');
const menuHook = readFileSync(new URL('../hooks/useChatComposerMenus.js', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

describe('# factor composer UI wiring', () => {
  it('loads the cached catalog and renders ten common hints plus the fixed more entry', () => {
    assert.match(menuHook, /factorCatalogPromise = factorsApi\.list\(\)/);
    assert.match(menuHook, /matchFactorHints\(activeTextValue, factorCatalog\)/);
    assert.match(composerMenus, /data-testid="chat-factor-command-menu"/);
    assert.match(composerMenus, /factorHints\.map\(\(factor, index\)/);
    assert.match(composerMenus, /data-testid="chat-factor-command-more"/);
  });

  it('keeps the more-factors row pinned below an independently scrolling list', () => {
    assert.match(composerMenus, /className="chat-factor-command-list"/);
    assert.match(composerMenus, /data-testid="chat-factor-command-list"/);
    assert.match(
      composerMenus,
      /className="chat-factor-command-list"[\s\S]*?<\/div>\s*<button[\s\S]*?data-testid="chat-factor-command-more"/,
    );
    const moreRule = styles.match(/\.chat-factor-more\s*\{[\s\S]*?\}/)?.[0] || '';
    assert.doesNotMatch(moreRule, /position:\s*sticky/);
    assert.doesNotMatch(moreRule, /bottom:\s*-6px/);
    assert.match(styles, /\.chat-factor-command-list\s*\{[\s\S]*?overflow-y:\s*auto;/);
    assert.match(styles, /\.chat-factor-command-list\s*\{[\s\S]*?flex:\s*1;/);
    assert.match(styles, /\.chat-factor-command-list\s*\{[\s\S]*?min-height:\s*0;/);
    assert.match(styles, /\.chat-factor-command-menu\s*\{[\s\S]*?overflow:\s*hidden;/);
    assert.match(styles, /\.chat-at-command-menu\s*\{[\s\S]*?width:\s*min\(440px, calc\(100% - 32px\)\);/);
    assert.match(styles, /\.chat-at-command-icon\s*\{[\s\S]*?flex:\s*0 0 30px;/);
    assert.match(styles, /\.chat-at-command-icon\s*\{[\s\S]*?width:\s*30px;/);
    assert.match(styles, /\.chat-at-command-icon svg\s*\{[\s\S]*?width:\s*16px;/);
    assert.match(styles, /\.chat-at-command-title\s*\{[\s\S]*?font-size:\s*13px;/);
    assert.match(styles, /\.chat-at-command-description\s*\{[\s\S]*?font-size:\s*11\.5px;/);
    assert.match(styles, /\.chat-at-command-name\s*\{[\s\S]*?font-family:\s*var\(--font-family-code\);/);
  });

  it('keeps # and @ menus mutually exclusive with keyboard and outside-click controls', () => {
    assert.match(menuHook, /subagentHintFragment !== null[\s\S]*?factorHintFragment === null/);
    assert.match(menuHook, /factorHintFragment !== null[\s\S]*?subagentHintFragment === null/);
    assert.match(menuHook, /factorHints\.length \+ 1/);
    assert.match(menuHook, /resolvedActiveFactorIndex === factorHints\.length/);
    assert.match(menuHook, /setDismissedFactorDraft\(draft\)/);
    assert.match(menuHook, /document\.addEventListener\('pointerdown'/);
  });

  it('inserts factor chips, supports deletion, and submits serialized plain text', () => {
    assert.match(menuHook, /insertFactorSegment\(segments, factor\)/);
    assert.match(chatStream, /segments=\{composerSegments\}/);
    assert.match(commandBar, /seg\.kind === 'factor' \? ' factor-chip'/);
    assert.match(commandBar, /removeFactorSegment\(safeSegments, seg\.id\)/);
    assert.match(commandBar, /removeSegment\(safeSegments, seg\.id\)/);
    assert.match(commandBar, /const plain = chipMode \? serializeSegments\(segments\)/);
    assert.match(styles, /\.var-chip\.factor-chip\s*\{/);
  });

  it('provides a searchable, scrollable full picker with descriptions and usage guidance', () => {
    assert.match(picker, /data-testid="factor-picker-modal"/);
    assert.match(picker, /type="search"/);
    assert.match(picker, /filterFactorCatalog\(factors, query\)/);
    assert.match(picker, /factorBilingualLabels\(factor, language\)/);
    assert.match(picker, /labels\.primaryDescription \|\| factorSummary/);
    assert.match(picker, /factor-picker-option-name-alt/);
    assert.match(picker, /chat\.factorUsageLabel/);
    assert.match(styles, /\.factor-picker-list\s*\{[\s\S]*?overflow-y:\s*auto;/);
    assert.match(styles, /@media \(max-width: 767px\)[\s\S]*?\.factor-picker-modal/);
  });

  it('keeps every factor-composer translation paired in Chinese and English', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => (
      key.startsWith('chat.factor') || key === 'chat.moreFactors' || key === 'chat.moreFactorsDescription'
    ));
    assert.ok(keys.length >= 35);
    keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
  });
});
