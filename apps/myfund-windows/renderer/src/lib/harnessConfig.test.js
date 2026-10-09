import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  AUTOMATION_ENGINE_NUMBER_FIELDS,
  automationConfigPayload,
  validateAutomationNumberFields,
} from './automationEngineConfig.js';
import { loadHarnessDocuments, normalizeHarnessDocuments } from './harnessConfig.js';

describe('Harness configuration helpers', () => {
  it('normalizes aggregate tool membership without making members editable', () => {
    const result = normalizeHarnessDocuments({
      chat_gate: { config: { max_rounds: 100 } },
      automation_engine: { config: { tool_groups: { research_news: false } } },
      tool_groups: [{
        name: 'research_news',
        enabled: false,
        members: ['research', 'news'],
        description: '双源，只读',
      }],
    });
    assert.equal(result.usedFallback, false);
    assert.deepEqual(result.toolGroups, [{
      name: 'research_news',
      enabled: false,
      members: ['research', 'news'],
      description: '双源，只读',
    }]);
  });

  it('falls back to both existing GET endpoints when aggregation fails', async () => {
    const calls = [];
    const result = await loadHarnessDocuments({
      getAggregate: async () => {
        calls.push('aggregate');
        throw new Error('not deployed');
      },
      getChatGate: async () => {
        calls.push('chat');
        return { config: { max_rounds: 100 } };
      },
      getAutomation: async () => {
        calls.push('automation');
        return {
          config: { tool_groups: { market_quotes: false } },
          available_tool_groups: [{ key: 'market_quotes', tools: ['quote_a_realtime'] }],
        };
      },
    });
    assert.deepEqual(calls, ['aggregate', 'chat', 'automation']);
    assert.equal(result.usedFallback, true);
    assert.deepEqual(result.toolGroups[0].members, ['quote_a_realtime']);
    assert.equal(result.toolGroups[0].enabled, false);
  });

  it('shares the complete child-Agent numeric field and save coercion contract', () => {
    const keys = AUTOMATION_ENGINE_NUMBER_FIELDS.map(({ key }) => key);
    assert.ok(keys.includes('child_max_rounds'));
    const form = Object.fromEntries(
      AUTOMATION_ENGINE_NUMBER_FIELDS.map(({ key, min }) => [key, String(min)]),
    );
    form.wave_profile = {
      focused: { initial_child_count: '1', max_waves: '1', max_followup_children: '0' },
      comprehensive: { initial_child_count: '1', max_waves: '1', max_followup_children: '0' },
    };
    form.quality_to_outcome = false;
    form.child_timeout_hard = '45';
    form.child_timeout_soft = '30';
    form.wall_timeout_sec = '300';
    form.final_reserve_sec = '60';
    form.default_model_alias = '';
    const t = (key) => key;
    assert.deepEqual(validateAutomationNumberFields(form, t), {});
    const payload = automationConfigPayload(form);
    assert.equal(payload.child_max_rounds, 4);
    assert.equal(payload.wave_profile.comprehensive.initial_child_count, 1);
    assert.equal(payload.quality_to_outcome, false);
    assert.equal(payload.default_model_alias, null);
  });
});

describe('Harness configuration page wiring', () => {
  const page = readFileSync(new URL('../pages/HarnessConfig.jsx', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');

  it('renders three sections and saves through the two existing APIs', () => {
    assert.match(page, /admin\.harnessMainSection/);
    assert.match(page, /admin\.harnessChildSection/);
    assert.match(page, /admin\.harnessToolsSection/);
    assert.match(page, /<AutomationEngineConfigFields/);
    assert.match(page, /chatGateAdminApi\.update/);
    assert.match(page, /automationAdminApi\.saveConfig/);
  });

  it('adds the Harness route/menu and removes legacy menu entries', () => {
    assert.match(app, /path="\/admin\/harness"/);
    assert.match(sidebar, /to: '\/admin\/harness', labelKey: 'nav\.harnessConfig'/);
    assert.doesNotMatch(sidebar, /to: '\/admin\/(?:chat-gates|automation-engine)'/);
  });
});
