import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeWorkAgreement, frameworkChoices, agreementCount, workAgreementText } from './workAgreement.js';
test('legacy Bot data starts with optional empty defaults and no invented role', () => {
  assert.deepEqual(normalizeWorkAgreement(undefined), { role: '', research_scope: '', expression_style: '', default_skill_id: '' });
  assert.equal(agreementCount({ role:'   ', research_scope:'AI', default_skill_id:'id' }), 2);
  assert.equal(normalizeWorkAgreement({ role:32, admin:true }).role, '');
});
test('framework search preserves private Skill IDs and excludes shared and official Skills', () => {
  const rows=[{id:'one',scope:'private',name:'Analysis',description:'Cash flow'},{id:'two',scope:'private',name:'Analysis',description:'Earnings'},{id:'three',scope:'private',name:'科技',description:'AI产业'},{id:'shared',scope:'shared',name:'Analysis',description:'Public'},{id:'official',scope:'official',name:'Analysis',description:'Platform'}];
  assert.deepEqual(frameworkChoices(rows,' analysis ').map((row)=>row.id), ['one','two']);
  assert.deepEqual(frameworkChoices(rows,'AI').map((row)=>row.id), ['three']);
  assert.deepEqual(frameworkChoices(rows).map((row)=>row.id), ['one','two','three']);
});
test('role default field labels are available in Chinese and English', () => {
  for (const key of ['title','intro','role','scope','framework','style','additional','generic','unavailableHint','precedence','invalidFramework','largeFramework','createSkill']) {
    assert.notEqual(workAgreementText('zh', key),key); assert.notEqual(workAgreementText('en',key),key);
  }
  assert.equal(workAgreementText('zh','count',{count:2}),'2/4 已设置');
});
