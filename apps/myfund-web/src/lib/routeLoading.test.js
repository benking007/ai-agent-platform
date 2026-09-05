import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

describe('route-level code splitting', () => {
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const css = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

  it('loads route pages dynamically instead of adding them to the entry chunk', () => {
    assert.match(app, /lazy\(\(\) => import\('\.\/pages\/Login\.jsx'\)\)/);
    assert.match(app, /lazy\(\(\) => import\('\.\/pages\/AutomationAdmin\.jsx'\)\)/);
    assert.doesNotMatch(app, /import Login from '\.\/pages\/Login\.jsx'/);
    assert.match(app, /<Suspense fallback=\{<PageLoadingFallback \/>\}>/);
  });

  it('shows an accessible loading state and disables animation when requested', () => {
    assert.match(app, /role="status" aria-live="polite"/);
    assert.match(css, /\.route-loading-spinner/);
    assert.match(css, /prefers-reduced-motion: reduce/);
  });
});
