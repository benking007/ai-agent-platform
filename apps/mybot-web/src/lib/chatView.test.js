import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const thread = readFileSync(new URL('./thread.js', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');

test('expert delivery pills render from API delivery, not cloud-agent titles', () => {
  assert.match(chat, /function DeliveryPill/);
  assert.match(chat, /deliveryVerb/);
  assert.match(chat, /deliveryOpenUrl/);
  assert.match(chat, /item\.role === 'delivery'/);
  assert.match(chat, /window\.open\(url, '_blank'/);
  assert.match(chat, /classes\.push\('selected'\)/);
  assert.match(chat, /classes\.push\('failed'\)/);
  assert.match(chat, /aria-pressed=\{selected\}/);
  assert.match(chat, /agent\.name/);
  assert.equal(chat.includes('麦复AI专家'), false);
  assert.match(thread, /已发消息给/);
  assert.match(thread, /消息来自/);
  assert.match(thread, /投递未完成/);
  assert.match(thread, /normalizeDelivery/);
  assert.match(thread, /expert_call_id/);
  assert.match(thread, /peer_bot/);
  assert.match(css, /\.delivery-pill\s*\{/);
  assert.match(css, /\.delivery-pill\.selected/);
  assert.match(css, /\.delivery-pill\.failed/);
  assert.equal(chat.includes('Bot决策路由'), false);
});

test('the chat thread renders status text, not tool or step detail', () => {
  assert.match(chat, /threadItems/);
  assert.match(thread, /正在思考/);
  assert.equal(chat.includes('tool_calls'), false);
  assert.equal(chat.includes('events'), false);
  assert.equal(chat.includes('步骤'), false);
  assert.match(chat, /item\.role === 'status'/);
});

test('bot bubbles use the markdown renderer and the ask card sits in the thread', () => {
  assert.match(chat, /ReactMarkdown/);
  assert.match(chat, /remarkGfm/);
  const streamAt = chat.indexOf('className="stream"');
  const cardAt = chat.indexOf('<AskCard');
  const proposalAt = chat.indexOf('<ProposalCard');
  const pageAt = chat.indexOf('<PageCard');
  const composerAt = chat.indexOf('className="composer"');
  assert.ok(streamAt >= 0 && cardAt > streamAt && composerAt > cardAt);
  assert.ok(proposalAt > streamAt && proposalAt < composerAt);
  assert.ok(pageAt > streamAt && pageAt < composerAt);
  assert.match(chat, /也可以在下面直接回复/);
  assert.match(chat, /确认后才会创建并启动任务/);
  assert.equal(chat.includes('createPortal'), false);
  assert.match(css, /\.ask-card/);
  assert.doesNotMatch(css, /\.ask-card\s*\{[^}]*position\s*:\s*(fixed|sticky)/);
  assert.match(css, /\.ask-letter/);
  assert.match(css, /\.ask-kicker/);
});

test('long expert reports render as a page card that opens the in-app reader', () => {
  assert.match(chat, /function PageCard/);
  assert.match(chat, /function Reader/);
  assert.match(chat, /setReader\(item\.reader\)/);
  assert.match(chat, /On this page/);
  assert.match(chat, /研报/);
  assert.match(chat, /role="dialog"/);
  assert.match(chat, /aria-label="关闭阅读"/);
  assert.match(thread, /allowsPageCard/);
  assert.match(thread, /execution/);
  assert.match(css, /\.page-card\s*\{/s);
  assert.match(css, /\.page-card-toc/);
  assert.match(css, /\.reader-shade/);
  assert.match(css, /\.reader-sheet/);
  assert.doesNotMatch(css, /\.page-card\s*\{[^}]*position\s*:\s*(fixed|sticky)/);
});

test('proposal confirm calls automations approve, not a chat message', () => {
  assert.match(chat, /automationsApi\.create/);
  assert.match(chat, /automationsApi\.approve/);
  assert.match(chat, /automationsApi\.reject/);
  assert.match(chat, /automationsApi\.list/);
  assert.match(chat, /decideProposal/);
  assert.match(chat, /proposalCreatePayload/);
  assert.match(chat, /proposalStatusHint/);
  assert.match(chat, /buildingProposalIds/);
  assert.match(thread, /pending_approval/);
  assert.match(thread, /创建失败/);
  assert.match(thread, /已确认，任务开始创建/);
});

test('chat uses an icon rail, floating glass chip/composer and enter-to-send', () => {
  assert.match(chat, /app-shell chat-shell/);
  assert.match(chat, /<BotRail/);
  assert.match(chat, /identity-chip/);
  assert.match(chat, /composer-float/);
  assert.equal(chat.includes('className="app-top"'), false);
  assert.equal(chat.includes('composer-dock'), false);
  assert.match(chat, /<textarea/);
  assert.match(chat, /onComposerKeyDown/);
  assert.match(chat, /event\.key === 'Enter' && !event\.shiftKey/);
  assert.match(chat, /scrollIntoView/);
  assert.match(chat, /stream-spacer/);
  assert.match(css, /100dvh/);
  assert.match(css, /safe-area-inset/);
  assert.match(css, /overflow-x:\s*hidden/);
  assert.match(css, /\.identity-chip[\s\S]*backdrop-filter/);
  assert.match(css, /\.composer[\s\S]*backdrop-filter/);
  assert.match(css, /\.bot-rail\s*\{/);
  assert.match(css, /\.bot-intro\s*\{/);
  assert.match(css, /@keyframes face-idle/);
  assert.match(css, /@keyframes face-eye/);
  assert.match(css, /rotate\(var\(--face-lean\)\)/);
  assert.match(css, /translate3d\(-6%, -20%, 0\)/);
  assert.match(css, /--eye-tilt/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.anim[\s\S]*animation:\s*none/);
  assert.match(css, /\.identity-chip\s*\{[^}]*left:\s*50%/);
  assert.match(css, /\.identity-chip\s*\{[^}]*translateX\(-50%\)/);
  assert.doesNotMatch(css, /50%\s*\+\s*16px/);
});

test('rail hover intro and create/edit icon picker stay in the product', () => {
  const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
  const face = readFileSync(new URL('../components/BotFace.jsx', import.meta.url), 'utf8');
  const created = readFileSync(new URL('../pages/NewBot.jsx', import.meta.url), 'utf8');
  assert.match(rail, /bot-intro/);
  assert.match(rail, /botBlurb/);
  assert.match(rail, /onMouseEnter/);
  assert.match(rail, /onFocus/);
  assert.match(rail, /aria-label="新 bot"/);
  assert.match(rail, /aria-label="应用"/);
  assert.match(face, /bot-face/);
  assert.match(face, /className="eye left"/);
  assert.equal(face.includes('<i'), false);
  assert.match(created, /<IconPicker/);
  assert.match(created, /icon: compactIcon\(icon\)/);
  assert.match(chat, /<IconPicker/);
  assert.match(chat, /mybotsApi\.update/);
});

test('send has an accessible label and ask stays visible after it is answered', () => {
  assert.match(chat, /aria-label="发送"/);
  assert.match(chat, /applyPendingChoice/);
  assert.match(chat, /answered=\{Boolean\(item\.askAnswered\)\}/);
  assert.match(chat, /ask-choice\$\{picked/);
  assert.match(css, /\.ask-choice\s*\{[^}]*min-height:\s*44px/s);
  assert.match(css, /\.ask-letter\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(css, /\.primary\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(css, /\.send\.on\s*\{[^}]*background:\s*var\(--accent\)/s);
});
