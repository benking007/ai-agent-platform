import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  DEFAULT_NOTIFICATION_CONFIG,
  NOTIFICATION_CONFIG_FIELDS,
  VALIDATION_CONTRACT_FIELDS,
  normalizeSettingsConfig,
  setValueAtPath,
  settingsConfigPayload,
  validateSettingsConfig,
} from './settingsAdminConfig.js';

const t = (key, params = {}) => `${key}:${params.min ?? ''}:${params.max ?? ''}`;

describe('Admin settings configuration helpers', () => {
  it('fills both nested defaults while preserving the full automation payload', () => {
    const normalized = normalizeSettingsConfig({
      max_rounds: 23,
      tool_groups: { research_news: false },
      validation_contract: {
        child_result_limits: { facts: 7 },
        numeric_tolerances: {
          by_metric_unit: {
            'price|元': { evidence: { absolute: 0.01, relative: 0 } },
          },
        },
      },
    });

    assert.equal(normalized.max_rounds, 23);
    assert.equal(normalized.tool_groups.research_news, false);
    assert.equal(normalized.validation_contract.child_result_limits.facts, 7);
    assert.equal(normalized.validation_contract.child_result_limits.calculations, 64);
    assert.equal(
      normalized.validation_contract.numeric_tolerances.by_metric_unit['price|元']
        .evidence.absolute,
      0.01,
    );
    assert.deepEqual(normalized.notify, DEFAULT_NOTIFICATION_CONFIG);
  });

  it('validates integer and decimal ranges for both tabs', () => {
    let form = normalizeSettingsConfig({});
    form = {
      ...form,
      validation_contract: setValueAtPath(
        form.validation_contract,
        'child_result_limits.facts',
        '1.5',
      ),
      notify: setValueAtPath(form.notify, 'retry_poll_interval_sec', '4.9'),
    };
    const errors = validateSettingsConfig(form, t);
    assert.match(errors['validation_contract.child_result_limits.facts'], /IntegerRangeError/);
    assert.match(errors['notify.retry_poll_interval_sec'], /NumberRangeError/);

    const valid = normalizeSettingsConfig({
      validation_contract: {
        numeric_tolerances: { evidence: { absolute: '0.0025' } },
      },
      notify: { backoff_seconds: '2.5' },
    });
    assert.deepEqual(validateSettingsConfig(valid, t), {});
  });

  it('coerces every editable field and keeps by_metric_unit read-only data', () => {
    let form = normalizeSettingsConfig({
      max_rounds: 17,
      validation_contract: {
        numeric_tolerances: {
          by_metric_unit: {
            nav: { conflict: { absolute: 0.1, relative: 0.01 } },
          },
        },
      },
    });
    VALIDATION_CONTRACT_FIELDS.forEach(({ path }) => {
      const current = path.split('.').reduce((value, key) => value[key], form.validation_contract);
      form = {
        ...form,
        validation_contract: setValueAtPath(form.validation_contract, path, String(current)),
      };
    });
    NOTIFICATION_CONFIG_FIELDS.forEach(({ path }) => {
      form = {
        ...form,
        notify: setValueAtPath(form.notify, path, String(form.notify[path])),
      };
    });

    const payload = settingsConfigPayload(form);
    assert.equal(payload.max_rounds, 17);
    assert.equal(typeof payload.validation_contract.child_result_limits.facts, 'number');
    assert.equal(typeof payload.notify.backoff_seconds, 'number');
    assert.equal(
      payload.validation_contract.numeric_tolerances.by_metric_unit.nav.conflict.absolute,
      0.1,
    );
  });
});

describe('Admin settings page wiring', () => {
  const page = readFileSync(new URL('../pages/SettingsAdmin.jsx', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');

  it('adds the admin route/menu and three requested tabs', () => {
    assert.match(app, /path="\/admin\/settings"/);
    assert.match(sidebar, /to: '\/admin\/settings', labelKey: 'nav\.adminSettings'/);
    assert.match(page, /admin\.settingsValidationTab/);
    assert.match(page, /admin\.settingsNotifyTab/);
    assert.match(page, /admin\.settingsFundTab/);
  });

  it('keeps admin settings as the final item in the admin section', () => {
    const adminPaths = [...sidebar.matchAll(
      /\{ to: '([^']+)'[^\n]+section: 'admin' \}/g,
    )].map((match) => match[1]);
    assert.equal(adminPaths.at(-1), '/admin/settings');
    assert.ok(adminPaths.indexOf('/admin/settings') > adminPaths.indexOf('/admin/users'));
  });

  it('loads and saves only through automation config without Harness fields', () => {
    assert.match(page, /automationAdminApi\.getConfig/);
    assert.match(page, /automationAdminApi\.saveConfig/);
    assert.doesNotMatch(page, /AutomationEngineConfigFields|CHAT_GATE_FIELDS/);
  });
});
