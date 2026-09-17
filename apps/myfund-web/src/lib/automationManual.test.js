import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import { describe, it } from 'node:test';
import { transformSync } from 'esbuild';
import * as React from 'react';
import * as utils from './automationUtils.js';
import * as payloads from './automationCreatePayload.js';
import * as channels from './channelUtils.js';
import * as graph from './workflowGraph.js';
import { dictionaries, translate } from './i18n.js';

const require = createRequire(import.meta.url);

// Follow the existing component harness: execute real JSX and callbacks with
// persistent hook state, replacing network calls and unrelated child components.
function load(relativePath, overrides = {}, language = 'zh') {
  const states = [];
  let cursor = 0;
  const modules = {
    react: {
      ...React,
      useEffect: () => {},
      useState: (initial) => {
        const index = cursor++;
        if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial;
        return [states[index], (value) => {
          states[index] = typeof value === 'function' ? value(states[index]) : value;
        }];
      },
    },
    'react-router-dom': { useNavigate: () => () => {} },
    '../lib/automationUtils.js': utils,
    '../lib/automationCreatePayload.js': payloads,
    '../lib/channelUtils.js': channels,
    '../lib/workflowGraph.js': graph,
    '../lib/i18n.js': { useTranslation: () => ({ t: (key, values) => translate(key, values, language) }) },
    '../data/templates.js': { TASK_TEMPLATES: [] },
    ...overrides,
  };
  const source = readFileSync(new URL(relativePath, import.meta.url), 'utf8');
  const { code } = transformSync(source, { loader: 'jsx', format: 'cjs', jsx: 'automatic' });
  const module = { exports: {} };
  runInNewContext(code, {
    module, exports: module.exports,
    require: (id) => {
      if (modules[id]) return modules[id];
      if (id === 'react/jsx-runtime') return require(id);
      if (id.endsWith('.jsx')) return { __esModule: true, default: id.split('/').at(-1) };
      return {};
    },
  });
  return {
    exports: module.exports,
    render(props) { cursor = 0; return module.exports.default(props); },
  };
}

function elements(root) {
  if (!React.isValidElement(root)) return [];
  return [root, ...React.Children.toArray(root.props.children).flatMap(elements)];
}

function find(root, predicate) {
  const element = elements(root).find(predicate);
  assert.ok(element, 'expected element in rendered component');
  return element;
}

describe('manual automation UI and request contracts', () => {
  it('provides the exact paired translations', () => {
    for (const [key, zh, en] of [
      ['manual', '不自动执行', 'Manual only'],
      ['manualHint', '创建后不自动执行，仅手动运行或由监听器触发', 'No schedule — run manually or when a watcher fires'],
      ['manualSchedule', '不自动执行', 'Manual only'],
    ]) {
      assert.equal(dictionaries.zh[`automations.${key}`], zh);
      assert.equal(dictionaries.en[`automations.${key}`], en);
    }
  });

  it('hides every scheduling field and displays the hint for all previous frequencies', () => {
    for (const language of ['zh', 'en']) {
      const component = load('../components/ScheduleFields.jsx', {}, language);
      for (const { value: freq } of utils.FREQ_OPTIONS) {
        let planType = 'manual';
        const props = { planType, freq, time: '09:30', weekdays: ['1'], cronExpr: '', setPlanType: (next) => { planType = next; } };
        const tree = component.render(props);
        const fields = elements(tree).filter((node) => ['select', 'input', 'button'].includes(node.type));
        assert.deepEqual(fields.map((node) => node.props.id), ['auto-plan']);
        assert.equal(find(tree, (node) => node.type === 'option' && node.props.value === 'manual').props.children, dictionaries[language]['automations.manual']);
        assert.equal(find(tree, (node) => node.type === 'p').props.children, dictionaries[language]['automations.manualHint']);
        fields[0].props.onChange({ target: { value: 'repeat' } });
        assert.equal(planType, 'repeat');
        const repeat = component.render({ ...props, planType });
        find(repeat, (node) => node.props.id === 'auto-freq');
        assert.equal(elements(repeat).some((node) => node.props.id === 'auto-time'), ['daily', 'weekly'].includes(freq));
        find(component.render({ ...props, planType: 'once' }), (node) => node.props.id === 'auto-time');
      }
    }
  });

  it('submits manual from the wizard even after leaving an empty custom cron', async () => {
    let submitted;
    const component = load('../components/AutomationCreateWizard.jsx', {
      '../api/client.js': { automationsApi: { create: async (body) => { submitted = body; return body; } } },
    });
    const props = { open: true };
    let tree = component.render(props);
    const choices = elements(tree).filter((node) => node.type === 'button' && node.props.className === 'auto-create-pick-card');
    choices[1].props.onClick();
    tree = component.render(props);
    find(tree, (node) => node.props.id === 'acw-name').props.onChange({ target: { value: 'Manual task' } });
    const schedule = find(tree, (node) => node.type === 'ScheduleFields.jsx');
    schedule.props.setFreq('custom');
    schedule.props.setCronExpr('');
    schedule.props.setPlanType('manual');
    tree = component.render(props);
    await find(tree, (node) => node.type === 'button' && node.props.className === 'btn-primary').props.onClick();
    assert.equal(submitted?.plan_type, 'manual');
    assert.equal(submitted.schedule_type, 'none');
    assert.equal(submitted.schedule_value, '');
  });

  it('preserves manual when saving details and sends repeat when re-enabling a schedule', async () => {
    const calls = [];
    const component = load('../components/AutomationDetailModal.jsx', {
      '../api/client.js': { automationsApi: { update: async (id, body) => { calls.push({ id, body }); return body; } } },
    });
    const props = { open: true, row: { id: 42, name: 'Manual task', schedule_type: 'none', schedule_value: '', enabled: true } };
    for (const planType of ['manual', 'repeat']) {
      let tree = component.render(props);
      find(tree, (node) => node.type === 'button' && node.props.onClick?.name === 'startEdit').props.onClick();
      tree = component.render(props);
      const schedule = find(tree, (node) => node.type === 'ScheduleFields.jsx');
      assert.equal(schedule.props.planType, 'manual');
      schedule.props.setPlanType(planType);
      tree = component.render(props);
      await find(tree, (node) => node.type === 'button' && node.props.onClick?.name === 'save').props.onClick();
      const { id, body } = calls.at(-1);
      assert.equal(id, 42);
      assert.equal(body.plan_type, planType);
      assert.equal(body.schedule_type, planType === 'manual' ? 'none' : 'daily');
      assert.equal(body.schedule_value, planType === 'manual' ? '' : '18:00');
    }
  });

  it('round-trips manual through the actual full-page editor hydration and PATCH filter', () => {
    const { exports: editor } = load('../pages/AutomationEditor.jsx');
    for (const task_type of ['CUSTOM', 'workflow']) {
      const state = editor.hydrateAutomationEditorState({ name: 'Manual task', task_type, schedule_type: 'none', schedule_value: '' });
      assert.equal(state.planType, 'manual');
      const body = editor.buildAutomationUpdatePayload(state);
      assert.equal(body.plan_type, 'manual');
      assert.equal(body.schedule_type, 'none');
      assert.equal(body.schedule_value, '');
      assert.equal(Object.hasOwn(body, 'source'), false);
      const repeat = editor.buildAutomationUpdatePayload({ ...state, planType: 'repeat' });
      assert.equal(repeat.plan_type, 'repeat');
      assert.equal(repeat.schedule_type, 'daily');
    }
  });
});
