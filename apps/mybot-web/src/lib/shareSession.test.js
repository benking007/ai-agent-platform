import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  isFormalInvestSessionId,
  sharePublicOrigin,
  shareSessionIdForRun,
  shareSessionIdFromOpenUrl,
} from './shareSession.js';

test('formal invest session ids are uuid only', () => {
  assert.equal(isFormalInvestSessionId('c1a2b3c4-d5e6-4f78-9abc-def012345678'), true);
  assert.equal(isFormalInvestSessionId('mybot:1:9'), false);
});

test('share session id is parsed from expert delivery open_url', () => {
  const sid = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
  assert.equal(
    shareSessionIdFromOpenUrl(`https://myfund.work/?expert_call_id=exp_1&session_id=${sid}`),
    sid,
  );
  assert.equal(shareSessionIdForRun({
    delivery: {
      agent: { open_url: `https://myfund.work/?session_id=${sid}` },
    },
  }), sid);
});

test('reader opens myfund ShareDialog with session context', () => {
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  const dialog = readFileSync(new URL('../components/ShareDialog.jsx', import.meta.url), 'utf8');
  assert.match(chat, /<ShareDialog/);
  assert.match(chat, /shareSessionId/);
  assert.match(dialog, /sharesApi\.create/);
  assert.match(dialog, /data-testid="share-dialog"/);
});

test('share links on invstbot hosts use myfund.work origin', () => {
  assert.equal(
    sharePublicOrigin({ location: { hostname: 'invstbot.com', origin: 'https://invstbot.com' } }),
    'https://myfund.work',
  );
  assert.equal(
    sharePublicOrigin({ location: { hostname: 'www.invstbot.com', origin: 'https://www.invstbot.com' } }),
    'https://myfund.work',
  );
});
