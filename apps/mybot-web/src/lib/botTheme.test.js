import assert from 'node:assert/strict';
import test from 'node:test';
import { ICON_COLORS } from './botIcon.js';
import { botLinkColor } from './botTheme.js';

function channels(hex) {
  return hex.slice(1).match(/../g).map((value) => Number.parseInt(value, 16));
}

function luminance(hex) {
  const [r, g, b] = channels(hex).map((value) => {
    const scaled = value / 255;
    return scaled <= 0.04045 ? scaled / 12.92 : ((scaled + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

test('every palette/custom link color clears normal-text contrast on chat and reader surfaces', () => {
  for (const source of [...ICON_COLORS, '#FFFFFF', '#000000', '#FFFF00', '#00FFFF', '#fefefe']) {
    for (const dark of [false, true]) {
      const link = botLinkColor(source, dark);
      assert.match(link, /^#[0-9A-F]{6}$/);
      for (const surface of dark ? ['#22262D', '#1C1F26', '#14161A'] : ['#F1F1F1', '#FFFFFF', '#FCFCFC']) {
        const luminances = [luminance(link), luminance(surface)].sort((a, b) => a - b);
        const ratio = (luminances[1] + 0.05) / (luminances[0] + 0.05);
        assert.ok(ratio >= 4.5, `${source} -> ${link} on ${surface}: ${ratio}`);
      }
      // A red, green, or blue bot must retain its dominant channel after adjustment.
      const before = channels(source);
      const after = channels(link);
      assert.equal(before.indexOf(Math.max(...before)), after.indexOf(Math.max(...after)));
    }
  }
});

test('already readable bot colors stay exact and malformed input has a readable fallback', () => {
  assert.equal(botLinkColor('#111418'), '#111418');
  assert.equal(botLinkColor('#ffffff', true), '#FFFFFF');
  for (const invalid of ['', undefined, 'red', 'var(--accent)']) {
    assert.equal(botLinkColor(invalid), botLinkColor('#3B82F6'));
    assert.equal(botLinkColor(invalid, true), botLinkColor('#3B82F6', true));
  }
});
