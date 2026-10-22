import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  DEFAULT_TZ,
  RUNS_PAGE_SIZE,
  emptyPromptSections,
  formatRunTime,
  fromSchedule,
  isConflictError,
  isFinishedRunStatus,
  hasNewFinishedRun,
  MANUAL_RUN_POLL,
  shouldStopManualRunPoll,
  withExecutingFlag,
  isPaused,
  joinPromptSections,
  normalizeAutomationList,
  normalizeRunsPayload,
  runTaskDisplayName,
  runEffectiveStatus,
  parsePromptSections,
  displayPromptText,
  promptBlocks,
  runStatusLabel,
  runStatusTone,
  runsPageOffset,
  isWaitingUser,
  isWaitingProposal,
  normalizeRunPending,
  normalizeRunProposal,
  buildProposalPayload,
  proposalSuccessToast,
  buildConfirmPayload,
  buildSupplementPayload,
  confirmSuccessToast,
  stripAskUserBlock,
  artifactOutputName,
  supplementSuccessToast,
  SUPPLEMENT_MAX_LEN,
  scheduleText,
  splitTime,
  insufficientPointsCardCopy,
  isInsufficientPointsTask,
  taskStatusLabel,
  taskStatusTone,
  templateBadge,
  taskTypeLabel,
  toSchedule,
  BUILDING_POLL_INTERVAL_MS,
  isBuilding,
  isBuildFailed,
  canOpenAutomationDetail,
  canMutateAutomation,
  canRunAutomation,
  canRebuildAutomation,
  hasBuildingTasks,
  hasExecutingTasks,
  hasNotifyChannel,
  creatorInferredSymbols,
  humanizeRejectedReason,
} from './automationUtils.js';

describe('toSchedule / fromSchedule', () => {
  it('round-trips manual schedules and ignores stale scheduling fields', () => {
    const expected = { schedule_type: 'none', schedule_value: '', plan_type: 'manual' };
    for (const freq of ['daily', 'weekly', '30m', 'hourly', 'custom']) {
      assert.deepEqual(toSchedule('manual', freq, '09:30', ['2', '4'], '15 8 * * *'), expected);
    }
    const draft = fromSchedule('none', '');
    assert.deepEqual(draft, {
      planType: 'manual', freq: 'daily', time: '18:00', weekdays: ['1'], cronExpr: '0 8 * * *',
    });
    assert.deepEqual(toSchedule(draft.planType, draft.freq, draft.time, draft.weekdays, draft.cronExpr), expected);
  });
  it('maps daily / interval / weekly / custom / once', () => {
    assert.deepEqual(toSchedule('repeat', 'daily', '18:00'), {
      schedule_type: 'daily',
      schedule_value: '18:00',
    });
    assert.deepEqual(toSchedule('repeat', '30m', '08:30'), {
      schedule_type: 'interval',
      schedule_value: '30m',
    });
    assert.deepEqual(toSchedule('repeat', 'hourly', '08:30'), {
      schedule_type: 'interval',
      schedule_value: '1h',
    });
    assert.deepEqual(toSchedule('repeat', 'weekly', '09:30', ['1', '3']), {
      schedule_type: 'cron',
      schedule_value: '30 9 * * 1,3',
    });
    assert.deepEqual(toSchedule('repeat', 'custom', '08:30', ['1'], '15 7 * * *'), {
      schedule_type: 'cron',
      schedule_value: '15 7 * * *',
    });
    assert.deepEqual(toSchedule('once', 'daily', '07:05'), {
      schedule_type: 'daily',
      schedule_value: '07:05',
      plan_type: 'once',
    });
  });

  it('round-trips daily / 30m / weekly cron', () => {
    const daily = toSchedule('repeat', 'daily', '18:00');
    assert.equal(fromSchedule(daily.schedule_type, daily.schedule_value).freq, 'daily');
    assert.equal(fromSchedule(daily.schedule_type, daily.schedule_value).time, '18:00');

    const interval = toSchedule('repeat', '30m');
    assert.equal(fromSchedule(interval.schedule_type, interval.schedule_value).freq, '30m');

    const weekly = toSchedule('repeat', 'weekly', '18:00', ['1', '5']);
    const back = fromSchedule(weekly.schedule_type, weekly.schedule_value);
    assert.equal(back.freq, 'weekly');
    assert.equal(back.time, '18:00');
    assert.deepEqual(back.weekdays, ['1', '5']);
  });

  it('clamps time parts', () => {
    assert.deepEqual(splitTime('25:99'), { hh: '23', mm: '59' });
    assert.deepEqual(splitTime(''), { hh: '08', mm: '30' });
  });
});

describe('creator inferred symbols', () => {
  it('normalizes pending and confirmed metadata', () => {
    assert.deepEqual(
      creatorInferredSymbols({
        creator_inferred_symbols: {
          symbols: ['518880', ' XAU '],
          pending_symbols: ['XAU'],
          confidence: 0.9,
        },
      }),
      {
        symbols: ['518880', 'XAU'],
        pendingSymbols: ['XAU'],
        confidence: 0.9,
        status: 'pending_confirmation',
      },
    );
    assert.equal(creatorInferredSymbols({}), null);
  });
});

describe('notification channel state', () => {
  it('prefers the API flag and falls back to the stored channel', () => {
    assert.equal(hasNotifyChannel({ notify_configured: true, notify_channel: null }), true);
    assert.equal(hasNotifyChannel({ notify_configured: false, notify_channel: 'email' }), false);
    assert.equal(hasNotifyChannel({ notify_channel: ' email ' }), true);
    assert.equal(hasNotifyChannel({ notify_channel: '' }), false);
  });
});

describe('scheduleText', () => {
  it('renders manual schedules without timezone, with or without a translator', () => {
    const row = { schedule_type: 'none', schedule_value: '', timezone: 'UTC' };
    assert.equal(scheduleText(row), '不自动执行');
    assert.equal(scheduleText(row, (...args) => {
      assert.deepEqual(args, ['automations.manualSchedule']);
      return 'Manual only';
    }), 'Manual only');
  });
  it('formats daily / interval with timezone', () => {
    assert.equal(
      scheduleText({ schedule_type: 'daily', schedule_value: '18:00' }),
      `每天 18:00 · ${DEFAULT_TZ}`,
    );
    assert.equal(
      scheduleText({ schedule_type: 'interval', schedule_value: '30m' }),
      `每 30 分钟 · ${DEFAULT_TZ}`,
    );
  });
});

describe('prompt sections', () => {
  it('parses four-block headings', () => {
    const parsed = parsePromptSections(
      '【目标】盯盘\n【任务内容】复盘自选\n【自检方式】核对来源\n【输出约束】不做买卖建议',
    );
    assert.equal(parsed.hasSections, true);
    assert.equal(parsed.goal, '盯盘');
    assert.equal(parsed.content, '复盘自选');
    assert.equal(parsed.check, '核对来源');
    assert.equal(parsed.output, '不做买卖建议');
  });

  it('keeps prompt as one display string (no section split)', () => {
    const md = '## 目标\n盯盘\n\n## 任务内容\n复盘';
    assert.equal(displayPromptText(md, 'desc'), md);
    const blocks = promptBlocks(md, 'desc');
    assert.equal(blocks.length, 1);
    assert.equal(blocks[0].key, 'prompt');
    assert.equal(blocks[0].text, md);
  });

  it('uses description when prompt empty, else empty', () => {
    assert.equal(displayPromptText('', '简要说明'), '简要说明');
    assert.equal(displayPromptText(null, ''), '');
    assert.deepEqual(promptBlocks('', '简要说明'), [
      { key: 'prompt', title: '任务提示词', text: '简要说明' },
    ]);
    assert.deepEqual(promptBlocks('', ''), []);
  });

  it('joins sections in canonical markers', () => {
    const text = joinPromptSections({
      goal: 'A',
      content: 'B',
      check: 'C',
      output: 'D',
    });
    const parsed = parsePromptSections(text);
    assert.equal(parsed.goal, 'A');
    assert.equal(parsed.content, 'B');
    assert.equal(parsed.check, 'C');
    assert.equal(parsed.output, 'D');
    assert.deepEqual(emptyPromptSections(), { goal: '', content: '', check: '', output: '' });
  });
});

describe('status + runs helpers', () => {
  it('labels paused / running / pending', () => {
    assert.equal(isPaused({ enabled: false }), true);
    assert.equal(isPaused({ enabled: true, status: 'active' }), false);
    assert.equal(taskStatusLabel({ enabled: true, status: 'active' }), '检测中');
    assert.equal(taskStatusLabel({ enabled: false }), '已暂停');
    assert.equal(taskStatusLabel({ enabled: true, status: 'running' }), '检测中');
    assert.equal(taskStatusLabel({ executing: true, enabled: true, status: 'active' }), '执行中');
    assert.equal(taskStatusTone({ executing: true }), 'running');
    assert.equal(runStatusLabel('running'), '运行中');
    assert.equal(taskStatusTone({ status: 'pending_approval' }), 'pending');
    assert.equal(taskStatusTone({ enabled: true }), 'running');
  });

  it('maps building / failed status and action gates', () => {
    assert.equal(BUILDING_POLL_INTERVAL_MS, 5000);
    assert.equal(isBuilding({ status: 'building' }), true);
    assert.equal(isBuilding({ status: 'BUILDING' }), true);
    assert.equal(isBuilding({ status: 'active' }), false);
    assert.equal(isBuildFailed({ status: 'failed' }), true);
    assert.equal(isBuildFailed({ status: 'FAILED' }), true);
    assert.equal(isBuildFailed({ status: 'active' }), false);

    assert.equal(taskStatusLabel({ status: 'building', enabled: true }), '创建中');
    assert.equal(taskStatusLabel({ status: 'building', enabled: false }), '创建中');
    assert.equal(taskStatusLabel({ status: 'building', executing: true }), '创建中');
    assert.equal(taskStatusTone({ status: 'building' }), 'building');
    assert.equal(taskStatusLabel({ status: 'failed', enabled: true }), '构建失败');
    assert.equal(taskStatusLabel({ status: 'failed', enabled: false }), '构建失败');
    assert.equal(taskStatusTone({ status: 'failed' }), 'failed');

    const points = {
      enabled: true,
      status: 'active',
      latest_run_status: 'insufficient_points',
      latest_run_error: '预估消耗 690 点，当前余额 100 点，请充值后再试',
    };
    assert.equal(isInsufficientPointsTask(points), true);
    assert.equal(isInsufficientPointsTask({ ...points, latest_run_status: 'INSUFFICIENT_POINTS' }), true);
    assert.equal(taskStatusLabel(points), '积分不足');
    assert.equal(taskStatusTone(points), 'warning');
    assert.equal(insufficientPointsCardCopy(points), points.latest_run_error);
    assert.equal(
      taskStatusLabel(points, (key) => (key === 'automations.insufficientPoints' ? '积分不足' : key)),
      '积分不足',
    );
    assert.equal(taskStatusLabel({ ...points, status: 'building' }), '创建中');
    assert.equal(taskStatusLabel({ ...points, executing: true }), '执行中');
    assert.equal(taskStatusLabel({ ...points, enabled: false }), '已暂停');
    assert.equal(taskStatusTone({ ...points, enabled: false }), 'paused');
    assert.match(insufficientPointsCardCopy({ ...points, enabled: false }), /^积分不足：/);
    assert.equal(
      insufficientPointsCardCopy({
        enabled: true,
        status: 'active',
        latest_run_status: 'insufficient_points',
      }),
      '本次没有执行，也没有扣费。请充值后再试。',
    );
    assert.equal(taskStatusLabel({ ...points, latest_run_status: 'success' }), '检测中');
    assert.equal(taskStatusTone({ ...points, latest_run_status: 'success' }), 'running');
    assert.equal(isInsufficientPointsTask({ ...points, latest_run_status: 'success' }), false);

    assert.equal(canOpenAutomationDetail({ status: 'building' }), false);
    assert.equal(canOpenAutomationDetail({ status: 'failed' }), true);
    assert.equal(canOpenAutomationDetail({ status: 'active' }), true);
    assert.equal(canMutateAutomation({ status: 'building' }), false);
    assert.equal(canMutateAutomation({ status: 'failed' }), true);
    assert.equal(canRunAutomation({ status: 'building' }), false);
    assert.equal(canRunAutomation({ status: 'failed' }), false);
    assert.equal(canRunAutomation({ status: 'active', executing: true }), false);
    assert.equal(canRunAutomation({ status: 'active', executing: false }), true);
    assert.equal(canRebuildAutomation({ status: 'failed' }), true);
    assert.equal(canRebuildAutomation({ status: 'building' }), false);
    assert.equal(canRebuildAutomation({ status: 'active' }), false);
    assert.equal(canRunAutomation({ status: 'active', enabled: true }), true);

    assert.equal(hasBuildingTasks([{ status: 'active' }, { status: 'building' }]), true);
    assert.equal(hasBuildingTasks([{ status: 'active' }, { status: 'failed' }]), false);
    assert.equal(hasBuildingTasks([]), false);
    assert.equal(hasExecutingTasks([{ executing: false }, { executing: true }]), true);
    assert.equal(hasExecutingTasks([{ executing: false }]), false);
    assert.equal(hasExecutingTasks(null), false);
  });

  it('manual-run poll: 202 helpers + executing flag', () => {
    assert.equal(MANUAL_RUN_POLL.initialDelayMs, 3000);
    assert.equal(MANUAL_RUN_POLL.intervalMs, 5000);
    assert.equal(MANUAL_RUN_POLL.maxTimes, 60);
    assert.equal(isFinishedRunStatus('success'), true);
    assert.equal(isFinishedRunStatus('failed'), true);
    assert.equal(isFinishedRunStatus('waiting_user'), true);
    assert.equal(isFinishedRunStatus('running'), false);
    const known = new Set([1]);
    assert.equal(
      hasNewFinishedRun(
        [{ id: 1, task_id: 9, status: 'success' }, { id: 2, task_id: 9, status: 'success' }],
        9,
        known,
      ),
      true,
    );
    assert.equal(hasNewFinishedRun([{ id: 1, task_id: 9, status: 'success' }], 9, known), false);
    assert.equal(shouldStopManualRunPoll({ runs: [], taskId: 9, knownIds: known, count: 60 }), true);
    assert.equal(shouldStopManualRunPoll({ runs: [], taskId: 9, knownIds: known, count: 1 }), false);
    assert.equal(withExecutingFlag({ id: 3, status: 'active' }, new Set([3])).executing, true);
    assert.equal(withExecutingFlag({ id: 3, status: 'active' }, new Set([4])).executing, undefined);
    assert.equal(
      withExecutingFlag({ id: 3, executing: true, status: 'active' }, new Set([4])).executing,
      true,
    );
  });

  it('run status tones and labels', () => {
    assert.equal(runStatusTone('success'), 'success');
    assert.equal(runStatusTone('failed'), 'failed');
    assert.equal(runStatusLabel('success'), '成功');
    assert.equal(runStatusLabel('failed'), '失败');
    assert.equal(runStatusTone('partial'), 'success');
    assert.equal(runStatusTone('emergency'), 'failed');
    assert.equal(runStatusLabel('partial'), '完成');
    assert.equal(runStatusLabel('emergency'), '紧急成稿');
    assert.equal(
      runEffectiveStatus({ status: 'success', outcome_status: 'emergency' }),
      'emergency',
    );
    assert.equal(runEffectiveStatus({ status: 'success' }), 'success');
    assert.equal(runStatusTone('waiting_user'), 'waiting');
    assert.equal(runStatusTone('waiting_proposal'), 'waiting');
    assert.equal(runStatusTone('confirmed'), 'confirmed');
    assert.equal(runStatusLabel('waiting_user'), '待确认');
    assert.equal(runStatusLabel('waiting_proposal'), '待批准');
    assert.equal(runStatusLabel('confirmed'), '已确认');
    assert.equal(runStatusLabel('WAITING_USER'), '待确认');
    assert.equal(runStatusLabel('WAITING_PROPOSAL'), '待批准');
    assert.equal(runStatusTone('silent'), 'silent');
    assert.equal(runStatusLabel('silent'), '未命中');
    assert.equal(runStatusTone('no_hit'), 'silent');
    assert.equal(runStatusLabel('no_hit'), '未命中');
    assert.equal(isFinishedRunStatus('silent'), true);
    assert.equal(isFinishedRunStatus('no_hit'), true);
    assert.equal(runStatusLabel('no_hit', (key) => key === 'automations.noHit' ? '未命中' : key), '未命中');
    assert.equal(runStatusTone('insufficient_points'), 'warning');
    assert.equal(runStatusLabel('insufficient_points'), '积分不足');
    assert.equal(runStatusTone('failed'), 'failed');
    assert.notEqual(runStatusLabel('insufficient_points'), runStatusLabel('failed'));
    assert.equal(isFinishedRunStatus('insufficient_points'), true);
    assert.equal(
      runStatusLabel('insufficient_points', (key) => key === 'automations.insufficientPoints' ? '积分不足' : key),
      '积分不足',
    );
  });

  it('detects waiting_user and normalizes pending / confirm payload', () => {
    assert.equal(isWaitingUser({ status: 'waiting_user' }), true);
    assert.equal(isWaitingUser({ status: 'success' }), false);
    assert.equal(isWaitingUser('waiting_user'), true);
    assert.equal(isWaitingProposal({ status: 'waiting_proposal' }), true);
    assert.equal(isWaitingProposal({ status: 'waiting_user' }), false);
    assert.equal(isWaitingProposal('waiting_proposal'), true);
    assert.deepEqual(
      normalizeRunProposal({
        proposal: {
          name: '盯住AAPL',
          task_type: 'W1_WATCH_TIME',
          schedule_type: 'daily',
          schedule_value: '04:30',
          description: 'desc',
          symbols: ['AAPL'],
          timezone: 'Asia/Shanghai',
        },
      }),
      {
        name: '盯住AAPL',
        task_type: 'W1_WATCH_TIME',
        schedule_type: 'daily',
        schedule_value: '04:30',
        description: 'desc',
        symbols: ['AAPL'],
        timezone: 'Asia/Shanghai',
      },
    );
    assert.equal(normalizeRunProposal({ proposal: null }), null);
    assert.deepEqual(buildProposalPayload('apply'), { action: 'apply' });
    assert.deepEqual(buildProposalPayload('ignore'), { action: 'ignore' });
    assert.equal(proposalSuccessToast('apply', 'updated'), '已采纳，任务已按提案更新');
    assert.equal(proposalSuccessToast('apply', 'created'), '已采纳，任务已按提案创建');
    assert.equal(proposalSuccessToast('ignore'), '已忽略');
    assert.equal(normalizeRunPending({ pending: null }), null);
    assert.deepEqual(
      normalizeRunPending({
        pending: { question: '选哪条？', choices: ['A', 'B'], allow_custom: true },
      }),
      { question: '选哪条？', choices: ['A', 'B'], allow_custom: true },
    );
    assert.deepEqual(buildConfirmPayload(' 同意 ', true), { answer: '同意', rerun: true });
    assert.equal(confirmSuccessToast(false), '已确认');
    assert.equal(confirmSuccessToast(true), '已确认，任务重新运行中。新执行结果将出现在列表');
    assert.deepEqual(buildSupplementPayload('  标的 600519  ', true), {
      content: '标的 600519',
      rerun: true,
    });
    assert.equal(buildSupplementPayload('x'.repeat(SUPPLEMENT_MAX_LEN + 8), false).content.length, SUPPLEMENT_MAX_LEN);
    assert.equal(supplementSuccessToast(false), '已补充');
    assert.equal(supplementSuccessToast(true), '已补充，任务重新运行中。新执行结果将出现在列表');
    assert.equal(supplementSuccessToast(true, 'busy'), '任务运行中，稍后可查看');
  });

  it('template badge from task_type', () => {
    assert.equal(templateBadge('W5_INDUSTRY_CHAIN'), 'W5');
    assert.equal(templateBadge('custom'), '');
  });

  it('localizes the custom task type without changing other type values', () => {
    const t = (key) => ({ 'automations.taskTypeCustom': 'Custom' })[key] || key;
    assert.equal(taskTypeLabel('CUSTOM'), '自定义');
    assert.equal(taskTypeLabel('custom', t), 'Custom');
    assert.equal(taskTypeLabel('W6_SCHEDULED_REPORT', t), 'W6_SCHEDULED_REPORT');
    assert.equal(taskTypeLabel('', t), '—');
  });

  it('paginates runs 20/page', () => {
    assert.deepEqual(runsPageOffset(0), { limit: RUNS_PAGE_SIZE, offset: 0 });
    assert.deepEqual(runsPageOffset(2), { limit: 20, offset: 40 });
  });

  it('normalizes list / runs payloads and 409', () => {
    assert.deepEqual(normalizeAutomationList({ items: [{ id: 1 }] }), [{ id: 1 }]);
    assert.deepEqual(normalizeAutomationList([{ id: 2 }]), [{ id: 2 }]);
    assert.deepEqual(normalizeRunsPayload({ runs: [{ id: 'r' }], total: 9 }), {
      runs: [{ id: 'r' }],
      total: 9,
    });
    assert.equal(isConflictError({ status: 409 }), true);
    assert.equal(isConflictError({ status: 500 }), false);
  });

  it('prefers task_name snapshot, falls back to name, else 已删除任务', () => {
    assert.equal(runTaskDisplayName({ task_name: '快照名', name: '旧名' }), '快照名');
    assert.equal(runTaskDisplayName({ name: '兼容名' }), '兼容名');
    assert.equal(runTaskDisplayName({ task_name: null, name: null }), '已删除任务');
    assert.equal(runTaskDisplayName({ task_name: '', name: '  ' }), '已删除任务');
    assert.equal(runTaskDisplayName({}), '已删除任务');
  });

  it('formats local MM-DD HH:mm', () => {
    assert.equal(formatRunTime(''), '—');
    const out = formatRunTime('2026-08-27T10:05:00+08:00');
    assert.match(out, /^\d{2}-\d{2} \d{2}:\d{2}$/);
  });

  it('humanizes technical build failures, keeps plain text', () => {
    assert.equal(
      humanizeRejectedReason('LLMError 503: 模型 flash 未配置 api_key'),
      '模型尚未配置，暂时无法生成任务。请稍后重试。',
    );
    assert.equal(
      humanizeRejectedReason('LLMError 503: model unavailable'),
      '模型服务暂时不可用，请稍后重试。',
    );
    assert.equal(humanizeRejectedReason('构建超时'), '构建超时，请稍后重试。');
    assert.equal(
      humanizeRejectedReason('数据源不可用（fetch_quote.py）'),
      '行情数据暂时不可用，请稍后重试。',
    );
    assert.equal(
      humanizeRejectedReason('任务包规划失败：unknown'),
      '任务方案未能生成，可点「重建」再试。',
    );
    assert.equal(humanizeRejectedReason('ValueError: boom'), '任务构建失败，请稍后重试。');
    assert.equal(humanizeRejectedReason('跌破阈值提醒'), '跌破阈值提醒');
    assert.equal(humanizeRejectedReason(''), '');
    assert.equal(
      humanizeRejectedReason('LLMError 503: 模型 flash 未配置 api_key', (k) => k),
      'automations.buildErrorModelNotConfigured',
    );
  });
});

describe('stripAskUserBlock', () => {
  const bare = '{"ask_user":{"question":"选哪条？","choices":["A","B"],"allow_custom":true}}';
  const fenced = '```json\n' + bare + '\n```';

  it('strips a bare ask_user block', () => {
    const src = `# 报告\n正文\n\n${bare}\n`;
    const out = stripAskUserBlock(src);
    assert.equal(out.includes('ask_user'), false);
    assert.match(out, /正文/);
  });

  it('strips a fenced ask_user block', () => {
    const src = `结论如下\n\n${fenced}\n`;
    const out = stripAskUserBlock(src);
    assert.equal(out.includes('ask_user'), false);
    assert.equal(out.includes('```'), false);
    assert.match(out, /结论如下/);
  });

  it('leaves content without a matching block', () => {
    const src = '# 报告\n{"foo":1}\n```json\n{"ok":true}\n```';
    assert.equal(stripAskUserBlock(src), src);
    assert.equal(stripAskUserBlock(''), '');
    assert.equal(stripAskUserBlock(null), '');
  });

  it('strips only matching blocks when several JSON chunks exist', () => {
    const src = [
      '前言',
      '{"keep":true}',
      '```json',
      '{"ok":1}',
      '```',
      bare,
      '```json',
      '{"ask_user":{"question":"再确认？","choices":["是"],"allow_custom":false}}',
      '```',
      '尾声',
    ].join('\n');
    const out = stripAskUserBlock(src);
    assert.equal(out.includes('ask_user'), false);
    assert.match(out, /前言/);
    assert.match(out, /\{\"keep\":true\}/);
    assert.match(out, /\{\"ok\":1\}/);
    assert.match(out, /尾声/);
  });

  it('reads basename for lookup output_name', () => {
    assert.equal(artifactOutputName('reports/2026/w6.md'), 'w6.md');
    assert.equal(artifactOutputName('w6.md'), 'w6.md');
    assert.equal(artifactOutputName(''), '');
  });
});
