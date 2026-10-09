import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

const commandBar = readFileSync(new URL('../components/CommandBar.jsx', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

describe('composer compact bar contract', () => {
  it('folds the dock bar only when empty and unfocused', () => {
    assert.match(commandBar, /const \[isFocused, setIsFocused\] = useState\(false\)/);
    assert.match(commandBar, /const hasComposerContent = Boolean\(plain\.trim\(\)\) \|\| attachments\.length > 0/);
    assert.match(
      commandBar,
      /const shouldCompact = variant === 'dock' && !isFocused && !hasComposerContent && !overlayOpen/,
    );
    assert.match(commandBar, /const compact = variant === 'dock' && delayedCompact/);
    assert.match(commandBar, /variant === 'dock'/);
    assert.match(commandBar, /!isFocused/);
    assert.match(commandBar, /!hasComposerContent/);
  });

  it('appends command-bar-compact only for the dock variant', () => {
    assert.match(
      commandBar,
      /className=\{`command-bar command-bar-\$\{variant\}(?:\$\{chipMode \? ' command-bar-chips' : ''\})?\$\{compact \? ' command-bar-compact' : ''\}`\}/,
    );
    assert.match(commandBar, /const compact = variant === 'dock'/);
    assert.doesNotMatch(styles, /\.command-bar-hero\.command-bar-compact/);
    assert.doesNotMatch(styles, /\.command-bar-chips\.command-bar-compact/);
  });

  it('lays out the compact dock bar as one row with a single-line input', () => {
    const compactRule = styles.match(/\.command-bar-dock\.command-bar-compact\s*\{[\s\S]*?\}/)?.[0] || '';
    assert.match(compactRule, /flex-direction:\s*row/);
    assert.match(styles, /\.command-bar-dock\.command-bar-compact \.command-bar-input-row\s*\{[\s\S]*?order:\s*2;/);
    assert.match(styles, /\.command-bar-dock\.command-bar-compact \.command-bar-actions-leading\s*\{[\s\S]*?order:\s*1;/);
    assert.match(styles, /\.command-bar-dock\.command-bar-compact \.command-bar-actions-trailing\s*\{[\s\S]*?order:\s*3;/);
    assert.match(
      styles,
      /\.command-bar-dock\.command-bar-compact \.command-bar-input,\s*\n\s*\.command-bar-dock\.command-bar-compact \.prompt-editor\s*\{[\s\S]*?max-height:\s*28px;/,
    );
  });

  it('delays collapse by 3000ms and expands immediately', () => {
    assert.match(commandBar, /3000/);
    assert.match(commandBar, /setTimeout/);
    assert.match(commandBar, /clearTimeout/);
    assert.match(
      commandBar,
      /if\s*\(\s*!shouldCompact\s*\)\s*\{\s*setDelayedCompact\(false\);[\s\S]*?return/,
    );
    assert.match(commandBar, /const \[delayedCompact, setDelayedCompact\] = useState\(true\)/);
  });

  it('hides the more button and animates compact dock height', () => {
    assert.match(
      styles,
      /\.command-bar-dock\.command-bar-compact \.command-bar-more-wrap\s*\{[\s\S]*?display:\s*none;/,
    );
    assert.match(styles, /transition:[^;]*260ms/);
    assert.match(styles, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?transition:\s*none/);
  });
});
