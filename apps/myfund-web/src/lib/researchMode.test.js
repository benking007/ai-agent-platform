import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { dictionaries } from './i18n.js';
import {
  DEFAULT_RESEARCH_MODE_ENABLED,
  RESEARCH_MODE_ON_CLASS,
  RESEARCH_MODE_ORCHESTRATED,
  RESEARCH_MODE_TOGGLE_CLASS,
  researchModeHintVisible,
  researchModeSubmitExtras,
  researchModeToggleClassName,
  toggleResearchMode,
} from './researchMode.js';

describe('research mode composer toggle', () => {
  it('defaults to off and does not attach research_mode', () => {
    assert.equal(DEFAULT_RESEARCH_MODE_ENABLED, false);
    assert.deepEqual(researchModeSubmitExtras(DEFAULT_RESEARCH_MODE_ENABLED), {});
    assert.equal(researchModeHintVisible(DEFAULT_RESEARCH_MODE_ENABLED), false);
    assert.equal(researchModeToggleClassName(DEFAULT_RESEARCH_MODE_ENABLED), RESEARCH_MODE_TOGGLE_CLASS);
    assert.equal(researchModeToggleClassName(false).includes(RESEARCH_MODE_ON_CLASS), false);
  });

  it('click on then off only sends orchestrated while enabled', () => {
    let enabled = DEFAULT_RESEARCH_MODE_ENABLED;
    assert.deepEqual(researchModeSubmitExtras(enabled), {});

    enabled = toggleResearchMode(enabled);
    assert.equal(enabled, true);
    assert.deepEqual(researchModeSubmitExtras(enabled), {
      research_mode: RESEARCH_MODE_ORCHESTRATED,
    });
    assert.equal(researchModeHintVisible(enabled), true);
    assert.equal(
      researchModeToggleClassName(enabled),
      `${RESEARCH_MODE_TOGGLE_CLASS} ${RESEARCH_MODE_ON_CLASS}`,
    );
    assert.ok(researchModeToggleClassName(true).includes(RESEARCH_MODE_ON_CLASS));

    enabled = toggleResearchMode(enabled);
    assert.equal(enabled, false);
    assert.deepEqual(researchModeSubmitExtras(enabled), {});
    assert.equal('research_mode' in researchModeSubmitExtras(enabled), false);
    assert.equal(researchModeHintVisible(enabled), false);
    assert.equal(researchModeToggleClassName(enabled).includes(RESEARCH_MODE_ON_CLASS), false);
  });

  it('merges orchestrated without dropping other extras, and strips it when off', () => {
    const auto = { auto_meta: { task_type: 'W1' } };
    assert.deepEqual(researchModeSubmitExtras(true, auto), {
      auto_meta: { task_type: 'W1' },
      research_mode: 'orchestrated',
    });
    assert.deepEqual(researchModeSubmitExtras(false, {
      ...auto,
      research_mode: 'orchestrated',
    }), auto);
  });

  it('keeps zh/en copy for the toggle and on-state hint', () => {
    assert.equal(dictionaries.zh['chat.researchMode'], '研究模式');
    assert.equal(dictionaries.zh['chat.researchModeHint'], '将进行多代理并行研究');
    assert.equal(dictionaries.en['chat.researchMode'], 'Research mode');
    assert.equal(dictionaries.en['chat.researchModeHint'], 'Multi-agent parallel research will run');
  });
});
