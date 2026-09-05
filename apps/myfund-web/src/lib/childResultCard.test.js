import { describe, it } from 'node:test';
import assert from 'assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { extractChildCompleteCards } from '../traceEvents.js';
import { translate } from './i18n.js';
import {
  CHILD_PARTIAL_HINT_KEY,
  CHILD_SPINNER_CLASS,
  CHILD_SUCCESS_TEAL,
  CHILD_SUCCESS_TEAL_STRONG,
  childResultCardClassName,
  childResultCardView,
  childResultDataStatusText,
  childResultModalRegion,
  childResultPreviewText,
  createChildResultModalState,
  isChildResultPartial,
  isChildResultRunning,
  isChildResultWarning,
  reduceChildResultModal,
  shouldRenderChildResultCards,
  shouldShowChildPreviewStatus,
} from './childResultCard.js';

const SUCCESS_CARD = {
  child_label: '510300资金流向与规模变化',
  objective_summary: '核验近一个月资金流向、份额与价格变化，并核对区间口径。',
  key_findings: [
    '## 510300 资金流向与规模变化 — 研究简报',
    '**结论**：区间净流入 12 亿元。',
    '统计截至 2026-09-03',
  ],
  confidence: 'high',
  status: 'success',
  duration_ms: 59000,
  tool_calls: ['moneyflow'],
  token_usage: { input_tokens: 20, output_tokens: 8 },
  evidence_note: '已使用 1 个工具；关键发现优先展示含数字材料。',
};

const PARTIAL_CARD = {
  ...SUCCESS_CARD,
  child_label: '规模变化',
  status: 'partial',
  confidence: 'medium',
  data_status: {
    state: 'partial',
    message: '缺少近一月完整份额序列',
    reason_codes: ['missing_nav_series'],
  },
};

describe('ChildResultCard collapsed preview', () => {
  it('defaults to a collapsed one-line preview without body fields', () => {
    const view = childResultCardView(SUCCESS_CARD);
    assert.equal(view.collapsed, true);
    assert.equal(view.showModal, false);
    assert.equal(view.showFindings, false);
    assert.equal(view.showEvidence, false);
    assert.equal(view.showTokenDetails, false);
    assert.match(view.className, /is-preview/);
    assert.ok(view.previewText);
    assert.ok(!view.previewText.includes('##'));
    assert.ok(view.previewText.length < SUCCESS_CARD.objective_summary.length
      || view.previewText === SUCCESS_CARD.objective_summary);
  });

  it('uses the first key finding when objective_summary is empty', () => {
    const preview = childResultPreviewText({
      key_findings: ['**净流入 12 亿元**', '次要说明'],
    });
    assert.equal(preview, '净流入 12 亿元');
  });
});

describe('ChildResultCard modal open / close', () => {
  it('opens the detail modal on preview click', () => {
    const opened = reduceChildResultModal(
      createChildResultModalState(),
      { type: 'preview-click' },
    );
    const view = childResultCardView(SUCCESS_CARD, opened);
    assert.equal(opened.open, true);
    assert.equal(view.showModal, true);
    assert.equal(view.collapsed, false);
    assert.deepEqual(view.findings, SUCCESS_CARD.key_findings);
  });

  it('closes the modal on escape, overlay, and the close button', () => {
    const opened = reduceChildResultModal(createChildResultModalState(), { type: 'open' });
    assert.equal(reduceChildResultModal(opened, { type: 'escape' }).open, false);
    assert.equal(reduceChildResultModal(opened, { type: 'overlay' }).open, false);
    assert.equal(reduceChildResultModal(opened, { type: 'close-button' }).open, false);
  });
});

describe('ChildResultCard modal placement', () => {
  it('covers the chat panel and anchors the sheet in the input upper half', () => {
    assert.deepEqual(childResultModalRegion({
      streamRect: { left: 288, top: 0, right: 1440, bottom: 900 },
      composerRect: { left: 424, top: 760, right: 1304, bottom: 880 },
      viewportRect: { left: 0, top: 0, width: 1440, height: 900 },
    }), {
      left: 288,
      top: 0,
      width: 1152,
      height: 900,
      sheetBottomOffset: 86,
      modalWidth: 880,
    });
  });

  it('clamps a narrow chat panel to the visible mobile viewport', () => {
    assert.deepEqual(childResultModalRegion({
      streamRect: { left: -12, top: -8, right: 402, bottom: 844 },
      composerRect: { left: 12, top: 650, right: 378, bottom: 750 },
      viewportRect: { left: 0, top: 0, width: 390, height: 780 },
    }), {
      left: 0,
      top: 0,
      width: 390,
      height: 780,
      sheetBottomOffset: 85,
      modalWidth: 366,
    });
  });
});

describe('ChildResultCard partial / timeout warning', () => {
  it('keeps partial preview in the success visual family without a warning capsule', () => {
    assert.equal(isChildResultWarning('partial'), false);
    assert.equal(isChildResultPartial('partial'), true);
    assert.equal(isChildResultWarning('timeout'), true);
    assert.equal(isChildResultWarning('success'), false);
    assert.equal(shouldShowChildPreviewStatus('partial'), false);
    assert.equal(shouldShowChildPreviewStatus('success'), true);
    assert.equal(shouldShowChildPreviewStatus('timeout'), true);
    assert.match(childResultCardClassName('partial'), /is-partial/);
    assert.match(childResultCardClassName('partial'), /is-success/);
    assert.ok(!childResultCardClassName('partial').includes('is-warning'));
    assert.match(childResultCardClassName('timeout'), /is-timeout/);
    assert.match(childResultCardClassName('timeout'), /is-warning/);
    const view = childResultCardView(PARTIAL_CARD);
    assert.equal(view.warning, false);
    assert.equal(view.showPartialHint, false);
    assert.equal(view.showPreviewStatus, false);
    assert.equal(view.dataStatusText, '缺少近一月完整份额序列');
    assert.equal(childResultDataStatusText({ status: 'success', data_status: PARTIAL_CARD.data_status }), '');
  });

  it('exposes the weak partial hint only after the detail modal opens', () => {
    const closed = childResultCardView(PARTIAL_CARD);
    assert.equal(closed.showModal, false);
    assert.equal(closed.showPartialHint, false);
    const opened = childResultCardView(PARTIAL_CARD, { open: true });
    assert.equal(opened.showModal, true);
    assert.equal(opened.showPartialHint, true);
    assert.equal(opened.partialHintKey, CHILD_PARTIAL_HINT_KEY);
    assert.equal(opened.dataStatusText, '缺少近一月完整份额序列');
    assert.ok(!opened.className.includes('is-warning'));
  });

  it('keeps timeout as a research-timeout warning', () => {
    const view = childResultCardView({ ...PARTIAL_CARD, status: 'timeout' });
    assert.equal(view.warning, true);
    assert.equal(view.showPartialHint, false);
    assert.equal(view.showPreviewStatus, true);
    assert.match(view.className, /is-timeout/);
    assert.match(view.className, /is-warning/);
    assert.ok(!view.className.includes('is-success'));
  });
});

describe('ChildResultCards render gate', () => {
  it('does not render when no child_complete cards exist', () => {
    const cards = extractChildCompleteCards([
      { kind: 'thinking', text: '正在核验数据口径' },
      { kind: 'tool', label: 'moneyflow', text: '查询完成' },
    ]);
    assert.equal(cards.length, 0);
    assert.equal(shouldRenderChildResultCards(cards), false);
    assert.equal(shouldRenderChildResultCards([]), false);
    assert.equal(shouldRenderChildResultCards(undefined), false);
  });
});

describe('child_started researching block', () => {
  const started = {
    kind: 'child_started',
    card_type: 'research_child_result',
    card_key: 'research:规模变化',
    child_label: '规模变化',
    objective_summary: '核验近一月份额与资金变化，并核对区间口径。',
    status: 'running',
    duration_ms: 0,
    tool_calls: [],
    token_usage: {},
  };
  const complete = {
    ...SUCCESS_CARD,
    card_key: 'research:规模变化',
    child_label: '规模变化',
    kind: 'child_complete',
    card_type: 'research_child_result',
  };

  it('inserts a researching block as soon as child_started arrives', () => {
    const cards = extractChildCompleteCards([started]);
    assert.equal(cards.length, 1);
    assert.equal(shouldRenderChildResultCards(cards), true);
    const view = childResultCardView(cards[0]);
    assert.equal(view.running, true);
    assert.equal(view.status, 'running');
    assert.equal(view.clickable, false);
    assert.equal(view.showModal, false);
    assert.equal(isChildResultRunning(view.status), true);
    assert.match(view.className, /is-running/);
    assert.match(view.className, /is-researching/);
    assert.equal(view.spinnerClassName, CHILD_SPINNER_CLASS);
    assert.ok(view.previewText);
  });

  it('updates the same block to a result preview after child_complete', () => {
    const cards = extractChildCompleteCards([started, complete]);
    assert.equal(cards.length, 1);
    const view = childResultCardView(cards[0]);
    assert.equal(view.running, false);
    assert.equal(view.status, 'success');
    assert.equal(view.clickable, true);
    assert.match(view.className, /is-preview/);
    assert.match(view.className, /is-success/);
    assert.ok(!view.className.includes('is-running'));
  });

  it('keeps complete-only behavior unchanged when child_started is absent', () => {
    const cards = extractChildCompleteCards([{
      kind: 'child_complete',
      card_type: 'research_child_result',
      ...SUCCESS_CARD,
    }]);
    assert.equal(cards.length, 1);
    assert.equal(cards[0].status, 'success');
    const view = childResultCardView(cards[0]);
    assert.equal(view.running, false);
    assert.match(childResultCardClassName('success'), /is-preview/);
    assert.ok(!childResultCardClassName('success').includes('is-running'));
  });

  it('keeps researching animation classes in CSS and respects reduced motion', () => {
    const cssPath = join(dirname(fileURLToPath(import.meta.url)), '../styles/components.css');
    const css = readFileSync(cssPath, 'utf8');
    assert.match(css, /\.child-result-card\.is-running/);
    assert.match(css, /\.child-result-spinner/);
    assert.match(css, /@keyframes child-result-spin/);
    assert.match(css, /@keyframes child-result-breathe/);
    assert.match(css, /prefers-reduced-motion[\s\S]*child-result-spinner/);
  });
});

describe('child result i18n', () => {
  it('provides zh/en copy for modal title, close, and preview placeholder', () => {
    assert.equal(translate('chat.childResultTitle', {}, 'zh'), '分项研究结果');
    assert.equal(translate('chat.childResultClose', {}, 'zh'), '关闭');
    assert.equal(translate('chat.childPreviewPlaceholder', {}, 'zh'), '点击查看完整内容');
    assert.equal(translate('chat.childStatusRunning', {}, 'zh'), '研究中');
    assert.equal(translate('chat.childSubAgent', {}, 'zh'), '子代理');
    assert.equal(translate('chat.childPartialHint', {}, 'zh'), '因数据源原因，部分数据未查询成功');
    assert.equal(translate('chat.childResultTitle', {}, 'en'), 'Research result');
    assert.equal(translate('chat.childResultClose', {}, 'en'), 'Close');
    assert.equal(translate('chat.childPreviewPlaceholder', {}, 'en'), 'Click to view full details');
    assert.equal(translate('chat.childStatusRunning', {}, 'en'), 'Researching');
    assert.equal(translate('chat.childSubAgent', {}, 'en'), 'Sub-agent');
    assert.equal(translate('chat.childPartialHint', {}, 'en'), 'Some data could not be fetched due to upstream reasons');
  });
});

describe('child result success teal', () => {
  it('uses teal-500/600 for success/complete and leaves timeout warning colors', () => {
    assert.equal(CHILD_SUCCESS_TEAL, '#14b8a6');
    assert.equal(CHILD_SUCCESS_TEAL_STRONG, '#0d9488');
    const cssPath = join(dirname(fileURLToPath(import.meta.url)), '../styles/components.css');
    const tokenPath = join(dirname(fileURLToPath(import.meta.url)), '../styles/tokens.css');
    const css = readFileSync(cssPath, 'utf8');
    const tokens = readFileSync(tokenPath, 'utf8');
    assert.match(tokens, /--success:\s*#14b8a6/);
    assert.match(tokens, /--success-strong:\s*#0d9488/);
    assert.match(css, /\.child-result-card \{[\s\S]*?border-left:\s*3px solid var\(--success\)/);
    assert.match(css, /\.todo-plan-idx\.is-done \{[\s\S]*?color:\s*var\(--success\)/);
    assert.match(css, /\.child-result-status \{[\s\S]*?color:\s*var\(--success-strong\)/);
    assert.match(css, /\.child-result-card\.is-timeout[\s\S]*?border-left-color:\s*#dc2626/);
    assert.match(css, /\.child-result-spinner \{[\s\S]*?border-top-color:\s*var\(--primary\)/);
    assert.ok(!/\.child-result-card\.is-partial[\s\S]{0,80}border-left-color:\s*#d97706/.test(css));
    assert.ok(!css.includes('#16a34a'));
    assert.ok(!css.includes('#15803d'));
  });
});
