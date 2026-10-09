import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { buildChatPayload } from './client.js';

describe('chat request payload', () => {
  it('does not add automation metadata to ordinary messages', () => {
    const payload = { message: '查看 600519', model: 'flash' };
    const result = buildChatPayload(payload);
    assert.deepEqual(result, payload);
    assert.equal(Object.hasOwn(result, 'symbols'), false);
    assert.notEqual(result, payload);
  });

  it('keeps symbols only when an explicit caller supplies them', () => {
    const payload = { message: '比较标的', symbols: ['600570', '000001'] };
    assert.deepEqual(buildChatPayload(payload), payload);
  });

  it('keeps a valid auto_meta object', () => {
    const autoMeta = {
      task_type: 'W3_CONDITION',
      schedule_type: 'interval',
      schedule_value: '30m',
      timezone: 'Asia/Shanghai',
    };
    assert.deepEqual(buildChatPayload({ message: '@auto 盯住 600519', auto_meta: autoMeta }), {
      message: '@auto 盯住 600519',
      auto_meta: autoMeta,
    });
    assert.deepEqual(buildChatPayload({ message: '普通消息', auto_meta: null }), { message: '普通消息' });
  });

  it('strips legacy research modes because routing belongs to the Harness', () => {
    assert.deepEqual(
      buildChatPayload({ message: '对比两只 ETF', research_mode: 'orchestrated' }),
      { message: '对比两只 ETF' },
    );
    assert.deepEqual(
      buildChatPayload({ message: '查行情', research_mode: 'unknown' }),
      { message: '查行情' },
    );
  });
});
