import assert from 'node:assert/strict';
import test from 'node:test';
import { splitTools, toolGroup, draftContent, filterOfficialSkills } from '../../../shared/skills/utils.js';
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
  assert.match(skillZh['skills.officialIntro'], /默认对所有 Bot 开放/);
  assert.match(skillZh['skills.officialIntro'], /bot_skill_denylist\.txt/);
  assert.match(skillZh['skills.officialIntro'], /MYFUND_BOT_SKILL_DENYLIST/);
  assert.match(skillZh['skills.officialIntro'], /scripts\//);
  assert.equal(skillZh['skills.officialBadge'], '官方');
  assert.equal(skillZh['skills.officialOpen'], '默认全开');
  assert.equal(skillZh['skills.officialBlocked'], '黑名单屏蔽');
  assert.equal(skillZh['skills.officialScripts'], '含脚本');
  assert.match(skillZh['skills.sharedIntro'], /注册表/);
  assert.match(skillZh['skills.assignmentScope'], /拒绝名单/);
  assert.doesNotMatch(skillZh['skills.packageHint'], /第一期/);
  assert.match(skillZh['skills.packageHint'], /不支持脚本/);
  assert.match(skillZh['skills.sharedPackageHint'], /scripts\//);
  assert.doesNotMatch(skillZh['skills.sharedIntro'], /仅管理员可管理。可开放给全部 Bot/);
  assert.match(skillEn['skills.officialIntro'], /MYFUND_BOT_SKILL_DENYLIST/);
  assert.match(skillEn['skills.sharedPackageHint'], /scripts\//);
});
test('official skill search keeps blocked and scripted packages visible', () => {
  const items = [
    { name: 'factor-reading', description: '读因子', bot_blocked: false, has_scripts: false },
    { name: 'myfund-watch', description: '盯盘', bot_blocked: true, has_scripts: true },
  ];
  assert.deepEqual(filterOfficialSkills(items, '').map((row) => row.name), ['factor-reading', 'myfund-watch']);
  assert.deepEqual(filterOfficialSkills(items, 'watch').map((row) => row.name), ['myfund-watch']);
  assert.deepEqual(filterOfficialSkills(items, '因子').map((row) => row.name), ['factor-reading']);
});
