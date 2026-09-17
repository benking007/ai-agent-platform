import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_AUTO_TIME,
  DEFAULT_AUTO_TIMEZONE,
  autoMetaFromSchedule,
  buildAutoMeta,
  getAutoScheduleDefaults,
  hasAutoSchedule,
  isAutoMessage,
  summarizeAutoMessage,
} from './autoConfirm.js';

describe('@auto metadata helpers', () => {
  it('detects a trimmed @auto command case-insensitively only at the start', () => {
    assert.equal(isAutoMessage('  @AUTO 每天检查 600519'), true);
    assert.equal(isAutoMessage('@auto'), true);
    assert.equal(isAutoMessage('请帮我 @auto 创建任务'), false);
    assert.equal(isAutoMessage('自动化任务'), false);
  });

  it('uses daily 09:30 and Asia/Shanghai without a template', () => {
    assert.deepEqual(getAutoScheduleDefaults(), {
      frequency: 'daily',
      time: DEFAULT_AUTO_TIME,
      weekday: '1',
      intervalMinutes: '30',
      cron: '30 9 * * 1',
    });
  });

  it('maps template schedules and localized schedule hints to form defaults', () => {
    assert.deepEqual(getAutoScheduleDefaults({ freq: '30m', time: '08:30' }), {
      frequency: 'interval',
      time: '08:30',
      weekday: '1',
      intervalMinutes: '30',
      cron: '30 8 * * 1',
    });
    assert.deepEqual(getAutoScheduleDefaults({ scheduleHint: 'W2 daily 09:30' }), {
      frequency: 'daily',
      time: '09:30',
      weekday: '1',
      intervalMinutes: '30',
      cron: '30 9 * * 1',
    });
    assert.equal(getAutoScheduleDefaults({ scheduleHint: '每 45 分钟' }).intervalMinutes, '45');
    assert.deepEqual(getAutoScheduleDefaults({ freq: 'weekly', time: '18:00' }).frequency, 'weekly');
  });

  it('only treats actual schedule fields as template schedule context', () => {
    assert.equal(hasAutoSchedule({ task_type: 'W1_WATCH_TIME' }), false);
    assert.equal(hasAutoSchedule({ task_type: 'W1_WATCH_TIME', freq: 'daily' }), true);
    assert.equal(hasAutoSchedule({ schedule: { schedule_value: '30m' } }), true);
  });

  it('treats explicit manual schedules as absent, ignoring stale automatic fields', () => {
    for (const marker of [
      { plan_type: 'manual' }, { planType: 'manual' },
      { schedule_type: 'none' }, { scheduleType: 'none' },
      { schedule_type: 'manual' }, { scheduleType: ' MANUAL ' },
    ]) {
      const raw = { freq: 'custom', time: '18:00', cronExpr: '0 18 * * *', ...marker };
      for (const schedule of [raw, { schedule: raw }]) {
        assert.equal(hasAutoSchedule(schedule), false);
        assert.deepEqual(getAutoScheduleDefaults(schedule), getAutoScheduleDefaults());
      }
    }
  });

  it('maps form choices to the proposal schedule schema', () => {
    assert.deepEqual(buildAutoMeta({
      taskType: 'W4_PORTFOLIO_REVIEW',
      frequency: 'weekly',
      time: '18:00',
      weekday: '5',
      timezone: 'Asia/Tokyo',
    }), {
      task_type: 'W4_PORTFOLIO_REVIEW',
      schedule_type: 'cron',
      schedule_value: '0 18 * * 5',
      timezone: 'Asia/Tokyo',
      source: 'auto',
      plan_type: 'repeat',
    });
    assert.deepEqual(buildAutoMeta({
      frequency: 'interval',
      intervalMinutes: '45',
      timezone: DEFAULT_AUTO_TIMEZONE,
    }), {
      task_type: '',
      schedule_type: 'interval',
      schedule_value: '45m',
      timezone: DEFAULT_AUTO_TIMEZONE,
      source: 'auto',
      plan_type: 'repeat',
    });
    assert.deepEqual(buildAutoMeta({
      frequency: 'custom',
      cron: '15 7 * * 1-5',
    }).schedule_value, '15 7 * * 1-5');
  });

  it('builds proposal metadata from a template schedule', () => {
    assert.deepEqual(autoMetaFromSchedule({
      task_type: 'W3_CONDITION',
      planType: 'repeat',
      freq: '30m',
      time: '08:30',
    }, { timezone: 'UTC' }), {
      task_type: 'W3_CONDITION',
      schedule_type: 'interval',
      schedule_value: '30m',
      timezone: 'UTC',
      source: 'auto',
      plan_type: 'repeat',
    });
  });

  it('carries template TaskDraft semantics into the @auto proposal metadata', () => {
    assert.deepEqual(autoMetaFromSchedule({
      key: 'W3-alt',
      task_type: 'W3_CONDITION',
      schedule: { planType: 'once', freq: 'daily', time: '10:15' },
      var_defaults: { 阈值: 10 },
      card_config: {
        required_dimensions: ['price', 'signal'],
        optional_dimensions: ['news'],
        metrics: [{ key: 'rsi', period: 14 }],
        output_contract: { format: 'brief' },
        universe: { mode: 'screening', asset_type: 'stock', filters: { market: 'A' } },
      },
    }), {
      task_type: 'W3_CONDITION',
      schedule_type: 'daily',
      schedule_value: '10:15',
      timezone: DEFAULT_AUTO_TIMEZONE,
      source: 'auto',
      plan_type: 'once',
      template_id: 'W3-alt',
      params: { 阈值: 10 },
      universe: { mode: 'screening', asset_type: 'stock', filters: { market: 'A' } },
      required_dimensions: ['price', 'signal'],
      optional_dimensions: ['news'],
      metrics: [{ key: 'rsi', period: 14 }],
      output_contract: { format: 'brief' },
    });
  });

  it('strips the command marker and truncates the read-only summary', () => {
    assert.equal(summarizeAutoMessage('  @auto   每天检查 600519  ', 20), '每天检查 600519');
    assert.equal(summarizeAutoMessage('@auto abcdefghijklmnopqrstuvwxyz', 10), 'abcdefghij…');
  });
});
