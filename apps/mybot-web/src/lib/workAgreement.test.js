import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeWorkAgreement, frameworkChoices, agreementCount, workAgreementText } from './workAgreement.js';
test('legacy Bot data starts with optional empty defaults and no invented role', () => {
  assert.deepEqual(normalizeWorkAgreement(undefined), { role: '', research_scope: '', expression_style: '', default_skill_id: '' });
  assert.equal(agreementCount({ role:'   ', research_scope:'AI', default_skill_id:'id' }), 2);
  assert.equal(normalizeWorkAgreement({ role:32, admin:true }).role, '');
});
test('framework filtering preserves exact IDs for same-name owned and shared skills', () => {
  const rows=[{id:'one',name:'Analysis',description:'Cash flow'},{id:'two',name:'Analysis',description:'Earnings'},{id:'three',name:'科技',description:'AI产业'}];
  assert.deepEqual(frameworkChoices(rows,' analysis ').map((row)=>row.id), ['one','two']);
  assert.deepEqual(frameworkChoices(rows,'AI').map((row)=>row.id), ['three']);
});
test('role default field labels are available in Chinese and English', () => {
  for (const key of ['title','intro','role','scope','framework','style','additional','generic','unavailableHint','precedence','invalidFramework','largeFramework']) {
    assert.notEqual(workAgreementText('zh', key),key); assert.notEqual(workAgreementText('en',key),key);
  }
  assert.equal(workAgreementText('zh','count',{count:2}),'2/4 已设置');
});
