import assert from 'node:assert/strict';
import test from 'node:test';
import { splitTools, toolGroup, draftContent } from '../../../shared/skills/utils.js';
import { skillZh, skillEn } from '../../../shared/skills/messages.js';
test('required tool names preserve exact IDs while removing duplicate separators', () => {
  assert.deepEqual(splitTools('send_email,  web_search\nsend_email\tread_skill'), ['send_email','web_search','read_skill']);
  assert.deepEqual(splitTools(' , \n'), []);
});
test('permission groups separate outbound delivery and user knowledge from market data', () => {
  assert.equal(toolGroup('send_im_message'),'messaging');assert.equal(toolGroup('library_save'),'knowledge');
  assert.equal(toolGroup('create_bot_schedule'),'tasks');assert.equal(toolGroup('mcp_tavily_search'),'connections');
  assert.equal(toolGroup('quote_precious_metals'),'data');
});
test('skill copy is bilingual and descriptions cannot escape generated YAML scalars', () => {
  assert.deepEqual(Object.keys(skillZh).sort(),Object.keys(skillEn).sort());
  const result=draftContent('analysis','Cash flow\nname: fake\n---','steps');
  assert.equal(result.split('\n').filter((line)=>line==='---').length,2);
  assert.match(result,/description: "Cash flow\\nname: fake\\n---"/);
});
