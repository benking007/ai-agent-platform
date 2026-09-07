import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { dictionaries } from './i18n.js';

const chatStream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
const commandBar = readFileSync(new URL('../components/CommandBar.jsx', import.meta.url), 'utf8');
const picker = readFileSync(new URL('../components/FactorPickerModal.jsx', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

describe('# factor composer UI wiring', () => {
  it('loads the cached catalog and renders ten common hints plus the fixed more entry', () => {
    assert.match(chatStream, /factorCatalogPromise = factorsApi\.list\(\)/);
    assert.match(chatStream, /matchFactorHints\(draft, factorCatalog\)/);
    assert.match(chatStream, /data-testid="chat-factor-command-menu"/);
    assert.match(chatStream, /factorHints\.map\(\(factor, index\)/);
    assert.match(chatStream, /data-testid="chat-factor-command-more"/);
    assert.match(styles, /\.chat-factor-more\s*\{[\s\S]*?position:\s*sticky;/);
  });

  it('keeps # and @ menus mutually exclusive with keyboard and outside-click controls', () => {
    assert.match(chatStream, /subagentHintFragment !== null[\s\S]*?factorHintFragment === null/);
    assert.match(chatStream, /factorHintFragment !== null[\s\S]*?subagentHintFragment === null/);
    assert.match(chatStream, /factorHints\.length \+ 1/);
    assert.match(chatStream, /resolvedActiveFactorIndex === factorHints\.length/);
    assert.match(chatStream, /setDismissedFactorDraft\(draft\)/);
    assert.match(chatStream, /document\.addEventListener\('pointerdown'/);
  });

  it('inserts factor chips, supports deletion, and submits serialized plain text', () => {
    assert.match(chatStream, /insertFactorSegment\(composerSegments, factor\)/);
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
    assert.match(picker, /factor\.description \|\| factorSummary/);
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
