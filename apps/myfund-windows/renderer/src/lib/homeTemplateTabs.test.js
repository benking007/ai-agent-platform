import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { HOME_TABS, groupTemplatesByHomeTab } from '../data/templates.js';

describe('home template tabs', () => {
  it('keeps only categories that contain available templates', () => {
    const groups = groupTemplatesByHomeTab([
      { id: 'watch-1', category: 'watch' },
      { id: 'fundamental-disabled', category: 'fundamental', enabled: false },
      { id: 'tech-1', category: 'tech' },
      { id: 'tech-2', category: 'tech' },
    ]);

    assert.deepEqual(groups.map((group) => group.key), ['watch', 'tech']);
    assert.deepEqual(groups[1].templates.map((template) => template.id), ['tech-1', 'tech-2']);
  });

  it('puts legacy uncategorized fallback templates in the default tab', () => {
    const groups = groupTemplatesByHomeTab([
      { id: 'W1' },
      { id: 'W2', category: '' },
    ]);

    assert.equal(groups.length, 1);
    assert.equal(groups[0].key, HOME_TABS[0].key);
    assert.deepEqual(groups[0].templates.map((template) => template.id), ['W1', 'W2']);
  });

  it('returns no tabs when there are no templates', () => {
    assert.deepEqual(groupTemplatesByHomeTab([]), []);
  });
});
