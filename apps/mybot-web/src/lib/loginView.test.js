import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { dictionaries } from './i18n.js';

const login = readFileSync(new URL('../pages/Login.jsx', import.meta.url), 'utf8');
const indexHtml = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
const captcha = readFileSync(new URL('../components/CaptchaField.jsx', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');

function pngSize(buf) {
  assert.equal(buf.subarray(12, 16).toString('ascii'), 'IHDR');
  return [buf.readUInt32BE(16), buf.readUInt32BE(20)];
}

test('document head points at the square site icons', () => {
  assert.match(indexHtml, /<link rel="icon" href="\/favicon\.ico" sizes="16x16 32x32 48x48" \/>/);
  assert.match(indexHtml, /<link rel="icon" type="image\/png" sizes="32x32" href="\/favicon\.png" \/>/);
  assert.match(indexHtml, /<link rel="icon" type="image\/png" sizes="48x48" href="\/favicon-48x48\.png" \/>/);
  assert.match(indexHtml, /<link rel="apple-touch-icon" sizes="180x180" href="\/apple-touch-icon\.png" \/>/);
  const publicDir = new URL('../../public/', import.meta.url);
  assert.deepEqual(pngSize(readFileSync(new URL('favicon.png', publicDir))), [32, 32]);
  assert.deepEqual(pngSize(readFileSync(new URL('favicon-48x48.png', publicDir))), [48, 48]);
  assert.deepEqual(pngSize(readFileSync(new URL('apple-touch-icon.png', publicDir))), [180, 180]);
  const ico = readFileSync(new URL('favicon.ico', publicDir));
  assert.equal(ico.readUInt16LE(0), 0);
  assert.equal(ico.readUInt16LE(2), 1);
  assert.equal(ico.readUInt16LE(4), 3);
  assert.deepEqual([ico[6], ico[22], ico[38]], [16, 32, 48]);
});

test('login brand copy is InvstBot', () => {
  assert.match(login, /className="login-kicker">InvstBot</);
  assert.match(login, /login\.headline/);
  assert.match(login, /login\.lead/);
  assert.equal(dictionaries.zh['login.headline'], '和你的助手聊投资');
  assert.equal(dictionaries.zh['login.lead'], '像聊天一样，查行情、做分析、设计划');
  assert.equal(login.includes('>mybot<'), false);
  assert.equal(login.includes('和你的助手直接聊'), false);
  assert.equal(login.includes('像手机聊天一样'), false);
});

test('document title and meta describe InvstBot', () => {
  assert.match(indexHtml, /<title>InvstBot · AI 理财机器人<\/title>/);
  assert.match(indexHtml, /name="description" content="InvstBot 是一款 AI 理财助手，用 AI 帮你看懂产品、理清资产、发现机会，帮你盯住投资"/);
  assert.match(indexHtml, /name="keywords" content="InvstBot,迈富,myfund,Maifu,MaiFu,股票分析,基金诊断,AI选基,AI选股,自选股,自选基金,持仓管理,持仓分析,黄金分析,积存金,自动化策略,量化,滚雪球"/);
  assert.equal(indexHtml.includes('<title>mybot</title>'), false);
});

test('email-code login tells new addresses they are signed up after the code', () => {
  assert.match(login, /login\.codeHint/);
  assert.equal(dictionaries.zh['login.codeHint'], '未注册邮箱验证通过后会自动创建账号并登录');
  assert.equal(login.includes('请先注册'), false);
  assert.equal(login.includes('账号不存在'), false);
  assert.equal(login.includes('用户不存在'), false);
  assert.match(login, /finishLogin\(data\)/);
  assert.match(css, /\.login-note/);
});

test('login has password and email-code tabs on the same page', () => {
  assert.match(login, /login\.passwordTab/);
  assert.match(login, /login\.codeTab/);
  assert.equal(dictionaries.zh['login.passwordTab'], '密码登录');
  assert.equal(dictionaries.zh['login.codeTab'], '邮箱验证码');
  assert.match(login, /authApi\.loginCode/);
  assert.match(login, /authApi\.loginCodeVerify/);
  assert.match(login, /captcha_id/);
  assert.match(login, /captcha_text/);
  assert.equal(login.includes('window.location'), false);
  assert.equal(login.includes('Google'), false);
});

test('resend stays on the login page and remounts the graphic captcha', () => {
  assert.match(login, /function resend/);
  assert.match(login, /setCodeSent\(false\)/);
  assert.match(login, /setCaptchaKey/);
  assert.match(login, /type="button" className="link" onClick=\{resend\}/);
});

test('CaptchaField loads on mount and refreshes on image click', () => {
  assert.match(captcha, /authApi\.captcha/);
  assert.match(captcha, /useEffect\(\(\) => \{\s*refresh\(\);/s);
  assert.match(captcha, /onClick=\{\(\) => \{\s*if \(!loading\) refresh\(\);/s);
  assert.match(css, /\.login-tabs/);
  assert.match(css, /\.captcha-row/);
});

test('login is a full-bleed app shell and stacks captcha on a phone width', () => {
  assert.match(login, /app-shell login/);
  assert.match(login, /login-split/);
  assert.match(login, /login\.passwordTab/);
  assert.match(login, /login\.codeTab/);
  assert.match(css, /@media \(max-width:\s*439px\)/);
  assert.match(css, /flex-direction:\s*column/);
});

test('login primary is solid and docks in the thumb zone on a phone', () => {
  assert.match(login, /login-actions/);
  assert.match(css, /\.primary\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(css, /\.primary\s*\{[^}]*color:\s*var\(--on-accent\)/s);
  assert.match(css, /@media \(max-width:\s*480px\)/);
  assert.match(css, /\.login-actions\s*\{[^}]*margin-top:\s*auto/s);
});
