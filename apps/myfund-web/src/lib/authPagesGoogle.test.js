import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import test from 'node:test';
import { transformSync } from 'esbuild';
import * as React from 'react';

const require = createRequire(import.meta.url);
const GoogleLogin = function GoogleLogin() { return null; };
function render(page, persisted = 'test-token') {
  let cursor = 0; const slots = [], nav = [];
  const hooks = { ...React,
    useState(initial) { const i = cursor++; if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
      return [slots[i], value => { slots[i] = typeof value === 'function' ? value(slots[i]) : value; }]; },
    useRef(initial) { const i = cursor++; return slots[i] ||= { current: initial }; },
    useEffect() { cursor++; },
  };
  const imports = {
    react: hooks,
    'react-router-dom': { useNavigate: () => (url, options) => nav.push({ url, options }), useLocation: () => ({ state: null, search: '' }),
      useSearchParams: () => [new URLSearchParams()], Link: 'a' },
    '../lib/i18n.js': { useTranslation: () => ({ language: 'zh', t: key => key }) },
    '../components/AuthCard.jsx': { __esModule: true, default: 'auth-card' },
    '../components/CaptchaField.jsx': { __esModule: true, default: 'captcha-field' },
    '../components/GoogleLogin.jsx': { __esModule: true, default: GoogleLogin },
    '../api/client.js': { authApi: {}, persistAuthSession: () => persisted },
  };
  const module = { exports: {} };
  const code = transformSync(readFileSync(new URL(`../pages/${page}.jsx`, import.meta.url), 'utf8'), { loader: 'jsx', format: 'cjs', jsx: 'automatic' }).code;
  runInNewContext(code, { module, exports: module.exports, window: {}, URLSearchParams, require: id => imports[id] || require(id) });
  cursor = 0;
  return { tree: module.exports.default(), nav };
}
function nodes(node) { return Array.isArray(node) ? node.flatMap(nodes) : React.isValidElement(node) ? [node, ...nodes(node.props.children)] : []; }

for (const page of ['Login', 'Register']) {
  test(`${page} always offers Google sign-in (Web redirect or desktop bridge)`, () => {
    const { tree, nav } = render(page);
    const google = nodes(tree).filter(node => node.type === GoogleLogin);
    assert.equal(google.length, 1, `${page} must render exactly one GoogleLogin entry`);
    assert.equal(google[0].props.desktopAuth, undefined, 'pages must not pin a bridge; GoogleLogin picks Web vs desktop itself');
    assert.equal(typeof google[0].props.onSuccess, 'function');
    google[0].props.onSuccess({ token: 'desktop-session', username: 'sample' });
    assert.equal(nav[0].url, '/');
  });
}

test('client exposes the backend Google OAuth entry used by the Web button', () => {
  const source = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
  assert.match(source, /oauthGoogleUrl:\s*\(\)\s*=>\s*`\$\{API_BASE\}\/auth\/oauth\/google`/);
});
