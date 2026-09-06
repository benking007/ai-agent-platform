import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

const wizard = readFileSync(new URL('../components/AutomationCreateWizard.jsx', import.meta.url), 'utf8');
const automations = readFileSync(new URL('../pages/Automations.jsx', import.meta.url), 'utf8');
const watchlist = readFileSync(new URL('../pages/Watchlist.jsx', import.meta.url), 'utf8');
const home = readFileSync(new URL('../pages/NewTask.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles/automations.css', import.meta.url), 'utf8');

describe('shared automation creation wizard', () => {
  it('shows the complete template prompt in an expanded, read-only, scroll-bounded panel', () => {
    assert.match(wizard, /function templatePromptOf\(template\)/);
    assert.match(wizard, /<details className="auto-template-prompt" open>/);
    assert.match(wizard, /className="auto-template-prompt-copy" role="textbox" aria-readonly="true"/);
    assert.match(wizard, /\{templatePrompt\}/);
    assert.match(css, /\.auto-template-prompt-copy\s*\{[^}]*max-height:\s*180px;[^}]*overflow:\s*auto;/s);
  });

  it('routes both automations-page create buttons through the baseline shared component', () => {
    assert.equal((automations.match(/setWizardOpen\(true\)/g) || []).length, 2);
    assert.match(automations, /import AutomationCreateWizard from/);
    assert.match(automations, /<AutomationCreateWizard/);
  });

  it('routes the watchlist strategy entry through the same component with its prefilled context', () => {
    assert.match(watchlist, /import AutomationCreateWizard from/);
    assert.doesNotMatch(watchlist, /TaskWizard/);
    assert.match(watchlist, /<AutomationCreateWizard[\s\S]*initialTemplate=\{wizardTpl\}/);
    assert.match(watchlist, /creationSource:\s*'watchlist'/);
    assert.match(watchlist, /mode:\s*'snapshot',[\s\S]*symbols:\s*snapshotSymbols/);
  });

  it('keeps the home template flow separate because it fills the chat composer instead of opening a modal', () => {
    assert.match(home, /onClick=\{\(\) => fillTemplate\(tpl\)\}/);
    assert.doesNotMatch(home, /AutomationCreateWizard|TaskWizard/);
  });
});
