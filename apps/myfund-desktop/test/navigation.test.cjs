'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  APP_URL,
  API_BASE_URL,
  API_HEALTH_URL,
  classifyNavigation,
} = require('../src/navigation.cjs');

test('uses the official MyFund origin and API paths', () => {
  assert.equal(APP_URL, 'https://myfund.work/');
  assert.equal(API_BASE_URL, 'https://myfund.work/api');
  assert.equal(API_HEALTH_URL, 'https://myfund.work/api/health');
});

test('keeps MyFund pages and API routes in the application', () => {
  assert.equal(classifyNavigation('https://myfund.work/'), 'in-app');
  assert.equal(classifyNavigation('https://myfund.work/automations?tab=active'), 'in-app');
  assert.equal(classifyNavigation('https://myfund.work/api/auth/oauth/google'), 'in-app');
});

test('keeps only the required Google OAuth hosts in the application', () => {
  assert.equal(classifyNavigation('https://accounts.google.com/o/oauth2/v2/auth'), 'in-app');
  assert.equal(classifyNavigation('https://oauth2.googleapis.com/token'), 'in-app');
  assert.equal(classifyNavigation('https://google.com.attacker.invalid/'), 'external');
});

test('routes unrelated HTTPS destinations to the system browser', () => {
  assert.equal(classifyNavigation('https://example.com/research'), 'external');
  assert.equal(classifyNavigation('mailto:support@example.com'), 'external');
});

test('blocks unsafe, insecure, malformed, and lookalike URLs', () => {
  assert.equal(classifyNavigation('http://myfund.work/'), 'deny');
  assert.equal(classifyNavigation('https://myfund.work.attacker.invalid/'), 'external');
  assert.equal(classifyNavigation('https://myfund.work@attacker.invalid/'), 'deny');
  assert.equal(classifyNavigation('javascript:alert(1)'), 'deny');
  assert.equal(classifyNavigation('file:///etc/passwd'), 'deny');
  assert.equal(classifyNavigation('not a URL'), 'deny');
});
