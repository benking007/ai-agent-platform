import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { dictionaries } from './i18n.js';
import {
  HERO_BENEFIT_KEYS,
  HERO_BENEFIT_ZH,
  RETIRED_HERO_COPY,
  pickHeroBenefitIndex,
  pickHeroBenefitKey,
} from './heroBenefits.js';

const CJK = /[\u4e00-\u9fff]/g;

describe('hero benefit copy pool', () => {
  it('has eight benefit keys aligned with Chinese copy', () => {
    assert.equal(HERO_BENEFIT_KEYS.length, 8);
    assert.equal(HERO_BENEFIT_ZH.length, 8);
    assert.deepEqual(
      [...HERO_BENEFIT_KEYS],
      [
        'home.heroBenefit1',
        'home.heroBenefit2',
        'home.heroBenefit3',
        'home.heroBenefit4',
        'home.heroBenefit5',
        'home.heroBenefit6',
        'home.heroBenefit7',
        'home.heroBenefit8',
      ],
    );
  });

  it('keeps each Chinese line between 8 and 12 CJK characters', () => {
    for (const line of HERO_BENEFIT_ZH) {
      const count = (line.match(CJK) || []).length;
      assert.ok(count >= 8 && count <= 12, `${line} has ${count} CJK chars`);
    }
  });

  it('replaces the retired hero sentence instead of keeping it', () => {
    assert.equal(HERO_BENEFIT_ZH.includes(RETIRED_HERO_COPY), false);
    assert.equal(HERO_BENEFIT_KEYS.includes('home.hero'), false);
    assert.equal(dictionaries.zh['home.hero'], undefined);
    assert.equal(dictionaries.en['home.hero'], undefined);
  });

  it('keeps zh/en i18n keys in sync with the pool', () => {
    HERO_BENEFIT_KEYS.forEach((key, index) => {
      assert.equal(dictionaries.zh[key], HERO_BENEFIT_ZH[index]);
      assert.ok(dictionaries.en[key], `missing English copy for ${key}`);
    });
  });
});

describe('pickHeroBenefitKey', () => {
  it('is deterministic when a random source is injected', () => {
    assert.equal(pickHeroBenefitIndex(() => 0), 0);
    assert.equal(pickHeroBenefitKey(() => 0), 'home.heroBenefit1');
    assert.equal(pickHeroBenefitIndex(() => 0.999), 7);
    assert.equal(pickHeroBenefitKey(() => 0.999), 'home.heroBenefit8');
  });

  it('always returns a key from the pool', () => {
    const seen = new Set();
    for (let i = 0; i < 8; i += 1) {
      const key = pickHeroBenefitKey(() => (i + 0.5) / 8);
      assert.equal(HERO_BENEFIT_KEYS.includes(key), true);
      seen.add(key);
    }
    assert.equal(seen.size, 8);
  });
});
