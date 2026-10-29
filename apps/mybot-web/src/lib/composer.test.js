import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyComposerEnter,
  composerCanSend,
  composerOutgoingText,
  composerPlaceholder,
  composerSendText,
  composerShowsStop,
  isComposerImeComposing,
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

test('composer shows stop only while a turn is in flight', () => {
  assert.equal(composerShowsStop({}), false);
  assert.equal(composerShowsStop({ sending: true }), false);
  assert.equal(composerShowsStop({ running: true }), true);
  assert.equal(composerShowsStop({ liveBusy: true }), true);
  assert.equal(composerShowsStop({ pending: true }), true);
  assert.equal(composerShowsStop({ retrying: true }), true);
  assert.equal(composerShowsStop({
    running: false,
    liveBusy: false,
    pending: false,
    retrying: false,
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

function enterEvent(extra = {}) {
  const prevented = [];
  const event = {
    key: 'Enter',
    keyCode: 13,
    which: 13,
    shiftKey: false,
    isComposing: false,
    preventDefault() { prevented.push(true); },
    ...extra,
  };
  return { event, prevented };
}

test('ime composing enter does not send or preventDefault', () => {
  assert.equal(isComposerImeComposing({ isComposing: true, key: 'Enter' }), true);
  assert.equal(isComposerImeComposing({ nativeEvent: { isComposing: true } }), true);
  assert.equal(isComposerImeComposing({ key: 'Enter', keyCode: 229 }), true);
  assert.equal(isComposerImeComposing({ key: 'Enter', nativeEvent: { keyCode: 229 } }), true);
  assert.equal(isComposerImeComposing({ key: 'Enter', which: 229 }), true);
  assert.equal(isComposerImeComposing({ key: 'Enter', nativeEvent: { which: 229 } }), true);
  assert.equal(isComposerImeComposing({ key: 'Enter', keyCode: 13, isComposing: false }), false);
  assert.equal(isComposerImeComposing(null), false);

  let sent = 0;
  const composing = enterEvent({ isComposing: true, keyCode: 229, which: 229 });
  assert.equal(applyComposerEnter(composing.event, () => { sent += 1; }), false);
  assert.equal(sent, 0);
  assert.equal(composing.prevented.length, 0);

  const nativeOnly = enterEvent({
    isComposing: false,
    keyCode: 13,
    nativeEvent: { isComposing: true, keyCode: 229 },
  });
  assert.equal(applyComposerEnter(nativeOnly.event, () => { sent += 1; }), false);
  assert.equal(sent, 0);
  assert.equal(nativeOnly.prevented.length, 0);

  const keyCodeOnly = enterEvent({ isComposing: false, keyCode: 229, which: 13 });
  assert.equal(applyComposerEnter(keyCodeOnly.event, () => { sent += 1; }), false);
  assert.equal(sent, 0);
  assert.equal(keyCodeOnly.prevented.length, 0);
});

test('plain enter still sends after composition; shift+enter stays a newline', () => {
  let sent = 0;
  const composing = enterEvent({ isComposing: true, keyCode: 229 });
  applyComposerEnter(composing.event, () => { sent += 1; });

  const plain = enterEvent();
  assert.equal(applyComposerEnter(plain.event, () => { sent += 1; }), true);
  assert.equal(sent, 1);
  assert.equal(plain.prevented.length, 1);

  const shifted = enterEvent({ shiftKey: true });
  assert.equal(applyComposerEnter(shifted.event, () => { sent += 1; }), false);
  assert.equal(sent, 1);
  assert.equal(shifted.prevented.length, 0);

  // 仍是 Enter 发送，不改成必须 Ctrl/Cmd+Enter。
  const withCtrl = enterEvent({ ctrlKey: true, metaKey: true });
  assert.equal(applyComposerEnter(withCtrl.event, () => { sent += 1; }), true);
  assert.equal(sent, 2);
  assert.equal(withCtrl.prevented.length, 1);
});
