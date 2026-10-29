import assert from 'node:assert/strict';
import test from 'node:test';

import {
  composerCanSend,
  composerOutgoingText,
  composerPlaceholder,
  composerSendText,
} from './composer.js';

const QUESTION = '这五条里，合同负债和中期分红方案哪个更可能先掉链子？';

test('send-enabled-with-placeholder', () => {
  assert.equal(composerCanSend({
    draft: '',
    suggestion: QUESTION,
    hasBot: true,
    sending: false,
  }), true);
  assert.equal(composerCanSend({
    draft: '   ',
    suggestion: QUESTION,
    hasBot: true,
    sending: false,
  }), true);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: '',
    hasBot: true,
    sending: false,
  }), false);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: '   ',
    hasBot: true,
    sending: false,
  }), false);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: QUESTION,
    hasBot: false,
    sending: false,
  }), false);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: QUESTION,
    hasBot: true,
    sending: true,
  }), false);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: QUESTION,
    hasBot: true,
    sending: false,
    enabled: false,
  }), false);
  assert.equal(composerCanSend({
    draft: '我自己的问题',
    suggestion: QUESTION,
    hasBot: true,
    sending: false,
  }), true);
  assert.equal(composerCanSend({
    draft: '我自己的问题',
    suggestion: '',
    hasBot: true,
    sending: false,
    enabled: false,
  }), true);
  assert.equal(composerCanSend({
    draft: '哪只亏的多？',
    suggestion: '',
    hasBot: true,
    sending: false,
    inFlight: true,
  }), false);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: QUESTION,
    hasBot: true,
    sending: false,
    inFlight: true,
  }), false);
});

test('send-payload-uses-placeholder', () => {
  assert.equal(composerSendText({ draft: '', suggestion: QUESTION }), QUESTION);
  assert.equal(composerSendText({ draft: '   ', suggestion: QUESTION }), QUESTION);
  assert.equal(composerSendText({ draft: '', suggestion: `  ${QUESTION}  ` }), QUESTION);
  assert.equal(composerSendText({ draft: '我改问分红', suggestion: QUESTION }), '我改问分红');
  assert.equal(composerSendText({ draft: '  我改问分红  ', suggestion: QUESTION }), '我改问分红');
  assert.equal(composerSendText({ draft: '', suggestion: '' }), '');
  assert.equal(composerSendText({ draft: QUESTION, suggestion: QUESTION }).includes('你可以追问一句'), false);
  assert.equal(composerPlaceholder({ botName: '牛马', suggestion: QUESTION }), QUESTION);
  assert.equal(composerPlaceholder({ botName: '牛马', suggestion: '' }), '给牛马发消息');
  assert.equal(composerPlaceholder({ suggestion: '' }), '发一条消息');
});

test('attachments can send and stay out of the raw message path', () => {
  const file = { name: '笔记.md' };
  assert.equal(composerCanSend({
    draft: '',
    suggestion: '',
    hasBot: true,
    sending: false,
    attachments: [file],
  }), true);
  assert.equal(composerCanSend({
    draft: '',
    suggestion: '',
    hasBot: true,
    sending: false,
    enabled: false,
    attachments: [file],
  }), false);
  assert.equal(
    composerOutgoingText({ draft: '看看这个', attachments: [file, { name: '图.png' }] }),
    '看看这个',
  );
  assert.equal(
    composerOutgoingText({ draft: '', attachments: [file] }),
    '',
  );
  assert.equal(composerOutgoingText({ draft: '只有字' }), '只有字');
});
