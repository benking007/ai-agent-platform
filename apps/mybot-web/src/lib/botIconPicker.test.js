import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { transformSync } from 'rolldown/utils';

const hook = registerHooks({
  load(url, context, next) {
    if (url.endsWith('.jsx')) {
      const filename = fileURLToPath(url);
      return { format: 'module', source: transformSync(filename, readFileSync(filename, 'utf8'), { jsx: { runtime: 'automatic' } }).code, shortCircuit: true };
    }
    return next(url, context);
  },
});
const { default: IconPicker } = await import('../components/IconPicker.jsx');
hook.deregister();

test('the actual avatar picker renders exactly seven shape options and preserves a retired preview', () => {
  const html = renderToStaticMarkup(createElement(IconPicker, {
    name: 'Existing Bot', value: { shape: 'heart', color: '#A855F7' }, onChange() {},
  }));
  const shapes = html.split('class="icon-picker-row"')[1].split('class="icon-picker-row colors"')[0];
  assert.deepEqual([...shapes.matchAll(/data-shape="([^"]+)"/g)].map((match) => match[1]), [
    'square', 'diamond', 'hexagon', 'circle', 'capsule', 'triangle', 'pentagon',
  ]);
  assert.equal([...shapes.matchAll(/role="radio"/g)].length, 7);
  for (const shape of ['blob', 'star', 'clover', 'heart', 'flower', 'drop', 'splat']) {
    assert.equal(shapes.includes(`data-shape="${shape}"`), false, shape);
  }
  assert.match(html.split('class="icon-picker-row"')[0], /data-shape="heart"/);
});
