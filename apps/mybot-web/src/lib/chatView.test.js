import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { dictionaries } from './i18n.js';

const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
const thread = readFileSync(new URL('./thread.js', import.meta.url), 'utf8');
const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8');

test('expert delivery pills open the in-app peer thread', () => {
  const peer = readFileSync(new URL('../components/PeerThread.jsx', import.meta.url), 'utf8');
  const peerLib = readFileSync(new URL('./peerThread.js', import.meta.url), 'utf8');
  assert.match(chat, /function DeliveryPill/);
  assert.match(chat, /deliveryVerb/);
  assert.equal(chat.includes('deliveryOpenUrl'), false);
  assert.equal(chat.includes('window.open'), false);
  assert.match(chat, /item\.role === 'delivery'/);
  assert.match(chat, /<PeerThread/);
  assert.match(chat, /setPeer\(/);
  assert.match(chat, /onOpen=\{setPeer\}/);
  assert.match(chat, /classes\.push\('selected'\)/);
  assert.match(chat, /classes\.push\('failed'\)/);
  assert.match(chat, /aria-pressed=\{selected\}/);
  assert.match(chat, /agent\.name/);
  assert.match(chat, /<AgentMark/);
  assert.equal(chat.includes('麦复AI专家'), false);
  const mark = readFileSync(new URL('../components/AgentMark.jsx', import.meta.url), 'utf8');
  assert.match(mark, /expert-face\.svg/);
  assert.match(mark, /EXPERT_AGENT_ICON/);
  assert.match(thread, /https:\/\/myfund\.work\/favicon\.svg/);
  assert.match(thread, /resolveAgentIcon/);
  assert.match(thread, /已发消息给/);
  assert.match(thread, /消息来自/);
  assert.match(thread, /投递未完成/);
  assert.match(thread, /normalizeDelivery/);
  assert.match(thread, /expert_call_id/);
  assert.match(thread, /peer_bot/);
  assert.match(thread, /deliveryOpenUrl/);
  assert.match(css, /\.delivery-pill\s*\{/);
  assert.match(css, /\.delivery-pill\.selected/);
  assert.match(css, /\.delivery-pill\.failed/);
  assert.match(css, /\.peer-pane\s*\{[^}]*position:\s*absolute/s);
  assert.match(css, /\.peer-pane\s*\{[^}]*inset:\s*0/s);
  assert.doesNotMatch(css, /\.peer-pane\s*\{[^}]*position:\s*fixed/);
  assert.equal(css.includes('.peer-shade'), false);
  assert.equal(css.includes('.peer-sheet'), false);
  assert.match(css, /\.peer-failed/);
  assert.match(css, /\.peer-close/);
  const mainAt = chat.indexOf('className={`chat-main');
  const peerAt = chat.indexOf('<PeerThread');
  const streamAt = chat.indexOf('className="stream"');
  const railAt = chat.indexOf('<BotRail');
  assert.ok(railAt >= 0 && railAt < mainAt && mainAt < peerAt && peerAt < streamAt);
  assert.match(peerLib, /peer\.brief/);
  assert.equal(dictionaries.zh['peer.brief'], '派发简报');
  assert.match(peerLib, /投递未完成/);
  assert.match(peerLib, /continuable: false/);
  assert.equal(peer.includes('peer-meta'), false);
  assert.match(peer, /peerThreadLabel/);
  assert.match(peer, /className="peer-pane"/);
  assert.match(peer, /className="peer-failed"/);
  assert.match(peer, /chat\.closeThread/);
  assert.equal(peer.includes('role="dialog"'), false);
  assert.equal(peer.includes('peer-shade'), false);
  assert.equal(peer.includes('peer-sheet'), false);
  assert.match(peer, /mybotsApi\.peerThread/);
  assert.match(peer, /className="page-card"/);
  assert.equal(peer.includes('reader.markdown'), false);
  assert.equal(peer.includes('window.open'), false);
  assert.equal(peer.includes('myfund.work'), false);
  assert.equal(peer.includes('<textarea'), false);
  assert.equal(chat.includes('Bot决策路由'), false);
});

test('opening a bot paints the cached tail, then pages older history upward', () => {
  assert.match(chat, /readRunTail\(id\)/);
  assert.match(chat, /writeRunTail\(botId/);
  assert.match(chat, /beginTailFetch\(botId\)/);
  assert.match(chat, /TAIL_LIMIT/);
  assert.match(chat, /beforeId: oldest/);
  assert.match(chat, /shouldRequestOlderPage/);
  assert.match(chat, /scrollAnchorAfterPrepend/);
  assert.match(chat, /preserveOlder: olderLoadedRef\.current \|\| loadingOlderRef\.current/);
  assert.match(chat, /historySettled && !loadError && !directoryError && displayItems\.length === 0/);
  assert.equal(chat.includes('setRuns([])'), false);
  assert.match(chat, /data-anchor=\{pinThreadEnd \? 'end' : 'center'\}/);
  const loadAt = chat.indexOf('const loadRuns = useCallback');
  const pollAt = chat.indexOf('loadRuns(id).catch(() => {})');
  assert.ok(loadAt >= 0 && pollAt > loadAt);
  assert.match(chat.slice(loadAt, chat.indexOf('useLayoutEffect', loadAt)), /limit: TAIL_LIMIT/);
});

test('first message in an empty chat stays in the hero slot', () => {
  const layout = readFileSync(new URL('./threadLayout.js', import.meta.url), 'utf8');
  assert.match(chat, /shouldPinThreadEnd/);
  assert.match(chat, /data-anchor=\{pinThreadEnd \? 'end' : 'center'\}/);
  assert.match(chat, /className="stream"/);
  assert.match(chat, /fromEmptyRef/);
  assert.match(chat, /setOverflowPin/);
  assert.match(layout, /fromEmpty/);
  assert.match(css, /\.stream\[data-anchor="center"\]\s*\{[^}]*justify-content:\s*center/);
  assert.match(css, /\.stream\[data-anchor="center"\] \.stream-spacer\s*\{[^}]*display:\s*none/);
  assert.match(chat, /className="stream-spacer"/);
  assert.match(chat, /function ThinkingLine/);
  assert.match(chat, /shouldOpenRunStream/);
  const sendAt = chat.indexOf('async function sendText');
  const sendFn = chat.slice(sendAt, chat.indexOf('function send(', sendAt));
  const liveAt = sendFn.indexOf('keepLiveOnSend');
  const loadAt = sendFn.indexOf('await loadRuns(id');
  const clearAt = sendFn.lastIndexOf("setPendingText('')");
  assert.ok(liveAt >= 0 && loadAt > liveAt && clearAt > loadAt);
  assert.equal(sendFn.slice(liveAt, loadAt).includes("setPendingText('')"), false);
  assert.match(sendFn, /loaded\?\.applied/);
  assert.match(sendFn, /runsEchoPending\(loaded/);
});

test('chat message lists scroll without a fixed scrollbar gutter', () => {
  const stream = css.match(/\.stream\s*\{[^}]*\}/s)[0];
  assert.match(stream, /overflow-y:\s*auto/);
  assert.match(stream, /scrollbar-width:\s*none/);
  assert.match(stream, /scrollbar-gutter:\s*auto/);
  assert.doesNotMatch(stream, /scrollbar-gutter:\s*stable/);
  assert.doesNotMatch(stream, /overflow-y:\s*scroll/);
  const webkit = css.match(/\.stream::-webkit-scrollbar\s*\{[^}]*\}/s)[0];
  assert.match(webkit, /display:\s*none/);
  assert.match(webkit, /width:\s*0/);
  const peer = css.match(/\.peer-stream\s*\{[^}]*\}/s)[0];
  assert.match(peer, /overflow:\s*auto/);
  assert.match(peer, /scrollbar-width:\s*none/);
  assert.match(peer, /scrollbar-gutter:\s*auto/);
  assert.doesNotMatch(peer, /scrollbar-gutter:\s*stable/);
});

test('stream completion keeps the reply until history holds that answer', () => {
  assert.match(chat, /historyHoldsLiveAnswer/);
  assert.match(chat, /runsEchoPending\(visibleRuns/);
  const doneAt = chat.indexOf('if (!id || !liveDone || !liveRunId)');
  const doneFn = chat.slice(doneAt, doneAt + 280);
  assert.equal(doneFn.includes('setLive'), false);
  assert.match(chat, /if \(!historyHoldsLiveAnswer\(run\)\) return/);
});

test('legacy weak network offers retry; work turns reconnect without cancelling server execution', () => {
  const live = readFileSync(new URL('./liveStream.js', import.meta.url), 'utf8');
  assert.match(chat, /turnInFlight/);
  assert.match(chat, /inFlight: currentTurnPlan \? false : turnInFlight/);
  assert.match(chat, /if \(!reconnect\(\)\) failTurnRef\.current/);
  assert.match(chat, /mybotsApi\.runPlan\(openedBot, liveRunId/);
  assert.match(chat, /after: Number\(liveRef\.current\?\.runId\) === Number\(liveRunId\) \? liveRef\.current\?\.lastSeq/);
  assert.match(chat, /idleMs: STREAM_IDLE_MS/);
  assert.match(chat, /shouldFailOpenTurn/);
  assert.match(chat, /failTurnRef\.current/);
  assert.match(chat, /item\.role === 'retry'/);
  assert.match(chat, /<ErrorNotice[^>]+onRetry=\{retryTurn\}/);
  assert.match(chat, /function retryTurn/);
  assert.match(chat, /SEND_TIMEOUT_MS/);
  assert.match(live, /网络不稳定，点重试/);
  assert.match(css, /\.error-notice\s*\{/);
});

test('expert handoff does not paint a raw stream failure under the thinking line', () => {
  assert.match(chat, /streamFailureMessage/);
  assert.match(chat, /isExpertHandoff/);
  assert.match(chat, /isRecoverableStreamError/);
  assert.match(chat, /shouldOpenRunStream/);
  assert.match(chat, /expertHandoffRef\.current/);
  assert.equal(
    chat.includes("setError(err.message || '实时输出中断，结果出来后会刷新')"),
    false,
  );
  assert.match(
    readFileSync(new URL('./liveStream.js', import.meta.url), 'utf8'),
    /execution !== 'expert'/,
  );
  assert.match(chat, /<ThinkingLine/);
});

test('execution status and plans stay in the drawer, outside conversational text', () => {
  assert.match(chat, /threadItems/);
  assert.match(thread, /正在思考/);
  assert.equal(chat.includes('tool_calls'), false);
  assert.equal(chat.includes('events'), false);
  assert.equal(chat.includes('步骤'), false);
  assert.match(chat, /rawDisplayItems\.filter\(\(item\) => item\.role !== 'status' && item\.role !== 'turn_plan'\)/);
  assert.match(chat, /<ExecutionDrawer/);
  assert.doesNotMatch(chat, /<TurnPlanCard/);
  assert.doesNotMatch(chat, /className="status-row"/);
  assert.doesNotMatch(chat, /turn-compose-actions|composeMode|排队发送|新消息将排队处理/);
  assert.match(chat, /const showStop = turnInFlight && !currentTurnPlan/);
  assert.equal(chat.includes('step-note'), false);
  assert.equal(chat.includes("role === 'step'"), false);
  assert.match(chat, /function ThinkingLine/);
  assert.match(chat, /className=\{`status-line/);
  assert.match(chat, /status-line-enter/);
  assert.match(chat, /THINKING_ROTATE_MS/);
  assert.match(css, /\.status-line\s*\{[^}]*white-space:\s*nowrap/);
  assert.match(css, /\.status-line\s*\{[^}]*overflow:\s*hidden/);
  assert.match(css, /\.status-line\s*\{[^}]*text-overflow:\s*ellipsis/);
  assert.equal(css.includes('.step-note'), false);
  assert.equal(css.includes('.step-kicker'), false);
});

test('bot bubbles use the markdown renderer and the ask card sits in the thread', () => {
  const markdown = readFileSync(new URL('./markdown.jsx', import.meta.url), 'utf8');
  assert.match(chat, /BotMarkdown/);
  assert.match(markdown, /ReactMarkdown/);
  assert.match(markdown, /remarkGfm/);
  const streamAt = chat.indexOf('className="stream"');
  const cardAt = chat.indexOf('<AskCard');
  const proposalAt = chat.indexOf('<ProposalCard');
  const pageAt = chat.indexOf('<PageCard');
  const composerAt = chat.indexOf('className="composer"');
  assert.ok(streamAt >= 0 && cardAt > streamAt && composerAt > cardAt);
  assert.ok(proposalAt > streamAt && proposalAt < composerAt);
  assert.ok(pageAt > streamAt && pageAt < composerAt);
  assert.match(chat, /chat\.replyBelow/);
  assert.match(chat, /chat\.proposalHint/);
  assert.equal(chat.includes('createPortal'), false);
  assert.match(css, /\.ask-card/);
  assert.doesNotMatch(css, /\.ask-card\s*\{[^}]*position\s*:\s*(fixed|sticky)/);
  assert.match(css, /\.ask-letter/);
  assert.match(css, /\.ask-kicker/);
});

test('long expert reports render as a page card that opens the in-app reader', () => {
  assert.match(chat, /function PageCard/);
  assert.match(chat, /function Reader/);
  assert.match(chat, /setReaderView/);
  assert.match(chat, /shareSessionId/);
  assert.match(chat, /chat\.onThisPage/);
  assert.match(chat, /chat\.page/);
  assert.match(chat, /libraryFile/);
  assert.match(chat, /role="dialog"/);
  assert.match(chat, /aria-label=\{t\('chat\.closeReader'\)\}/);
  assert.match(chat, /aria-label=\{t\('chat\.share'\)\}/);
  assert.match(chat, /<ShareDialog/);
  assert.match(chat, /reader-doc-title/);
  assert.match(thread, /allowsPageCard/);
  assert.match(thread, /execution/);
  assert.match(css, /\.page-card\s*\{/s);
  assert.match(css, /\.page-card-toc/);
  assert.match(css, /\.reader-shade/);
  assert.match(css, /\.reader-sheet/);
  assert.match(css, /\.reader-toolbar/);
  assert.match(css, /\.reader-chip-btn/);
  assert.match(
    css,
    /\.reader-body \.markdown-body h1,\s*\.reader-body \.markdown-body h2\s*\{[^}]*font-size:\s*20px/s,
  );
  assert.match(
    css,
    /\.reader-body \.markdown-body h1,\s*\.reader-body \.markdown-body h2\s*\{[^}]*font-weight:\s*600/s,
  );
  assert.match(css, /\.reader-body\s*\{[^}]*overflow-x:\s*hidden/s);
  assert.match(css, /\.reader-sheet\s*\{[^}]*overflow:\s*hidden/s);
  assert.match(chat, /function ReaderSkeleton/);
  assert.match(chat, /reader-skeleton/);
  assert.match(chat, /className="reader-sr"/);
  assert.match(chat, /chat\.opening/);
  assert.equal(chat.includes('className="reader-status">正在打开'), false);
  assert.match(css, /@keyframes reader-sheet-in/);
  assert.match(css, /@keyframes reader-backdrop-in/);
  assert.match(css, /translate3d\(0,\s*100%,\s*0\)/);
  assert.match(
    css,
    /@media \(prefers-reduced-motion:\s*reduce\)\s*\{[^}]*\.reader-shade::before[\s\S]*?\.reader-sheet\s*\{[^}]*animation:\s*none/,
  );
  assert.match(css, /\.reader-skeleton-bar/);
  assert.match(css, /\.reader-skeleton-foot/);
  assert.match(
    css,
    /@media \(max-width:\s*720px\)\s*\{[\s\S]*\.reader-sheet\s*\{[^}]*height:\s*min\(94dvh,\s*960px\)/,
  );
  assert.doesNotMatch(
    css,
    /@media \(max-width:\s*720px\)\s*\{[\s\S]*\.reader-sheet\s*\{[^}]*height:\s*auto/,
  );
  const shareCss = readFileSync(new URL('../styles/share-dialog.css', import.meta.url), 'utf8');
  assert.match(shareCss, /\.modal-overlay/);
  assert.match(shareCss, /\.share-dialog/);
  assert.match(shareCss, /\.share-turn input\[type="checkbox"\][\s\S]*flex:\s*0 0 16px/);
  assert.doesNotMatch(css, /\.page-card\s*\{[^}]*position\s*:\s*(fixed|sticky)/);
});

test('task approval card is in the thread and confirms through the approval api', () => {
  const api = readFileSync(new URL('../api.js', import.meta.url), 'utf8');
  const streamAt = chat.indexOf('className="stream"');
  const cardAt = chat.indexOf('<TaskApprovalCard');
  const composerAt = chat.indexOf('className="composer"');
  assert.ok(cardAt > streamAt && cardAt < composerAt);
  assert.match(chat, /confirmTaskApproval/);
  assert.match(chat, /cancelTaskApproval/);
  assert.match(chat, /decideTaskApproval/);
  assert.match(chat, /chat\.taskHint/);
  const card = chat.slice(chat.indexOf('function TaskApprovalCard'), chat.indexOf('function DeliveryMark'));
  assert.match(card, /\{open \? \([\s\S]*<ChoiceButtons[\s\S]*\) : \([\s\S]*taskApprovalHint\(card\)/);
  assert.match(thread, /task_approval/);
  assert.match(api, /task-approvals\/\$\{encodeURIComponent\(approvalId\)\}\/confirm/);
  assert.match(api, /task-approvals\/\$\{encodeURIComponent\(approvalId\)\}\/cancel/);
  assert.equal(chat.includes('events'), false);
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
  assert.match(thread, /chat\.proposalFailed/);
  assert.equal(dictionaries.zh['chat.proposalFailedReason'].startsWith('创建失败'), true);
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
  assert.match(chat, /applyComposerEnter\(event, submitComposer\)/);
  const composer = readFileSync(new URL('./composer.js', import.meta.url), 'utf8');
  assert.match(composer, /event\.key !== 'Enter' \|\| event\.shiftKey/);
  assert.match(composer, /isComposerImeComposing\(event\)/);
  assert.match(composer, /keyCode === 229/);
  assert.doesNotMatch(composer, /ctrlKey/);
  assert.doesNotMatch(composer, /metaKey/);
  assert.match(chat, /scrollIntoView/);
  assert.match(chat, /stream-spacer/);
  assert.match(css, /100dvh/);
  assert.match(css, /safe-area-inset/);
  assert.match(css, /overflow-x:\s*hidden/);
  assert.match(css, /\.identity-chip[\s\S]*backdrop-filter/);
  assert.match(css, /\.composer[\s\S]*backdrop-filter/);
  assert.match(css, /\.bot-rail\s*\{/);
  assert.match(css, /\.rail-icon,\s*\.rail-btn\s*\{[^}]*width:\s*48px/s);
  assert.match(css, /--rail-plate:\s*52px/);
  assert.match(css, /\.rail-list\s*\{[^}]*gap:\s*12px/s);
  assert.match(css, /--rail-plate-bg:\s*#E6E6E6/);
  assert.match(css, /\.rail-icon\s*\{[^}]*width:\s*var\(--rail-plate\)/s);
  assert.match(css, /\.rail-icon\s*\{[^}]*height:\s*var\(--rail-plate\)/s);
  assert.match(css, /\.rail-icon\s*\{[^}]*background-color:\s*transparent/s);
  assert.match(css, /\.rail-icon\.on\s*\{[^}]*background-color:\s*var\(--rail-plate-bg\)/s);
  assert.doesNotMatch(css, /\.rail-icon\s*\{[^}]*background-color:\s*var\(--rail-plate-bg\)/s);
  assert.match(css, /--avatar-sm:\s*23px/);
  assert.match(css, /--avatar-md:\s*28px/);
  assert.match(css, /--avatar-lg:\s*40px/);
  assert.match(css, /--avatar-xl:\s*80px/);
  assert.match(css, /--avatar-sm-capsule-w:\s*30px/);
  assert.match(css, /--avatar-sm-capsule-h:\s*17px/);
  assert.match(css, /--avatar-md-capsule-w:\s*35px/);
  assert.match(css, /--avatar-md-capsule-h:\s*21px/);
  assert.match(css, /--avatar-md-clip:\s*31px/);
  assert.match(css, /--avatar-lg-capsule-w:\s*50px/);
  assert.match(css, /--avatar-lg-capsule-h:\s*28px/);
  assert.match(css, /--avatar-lg-clip:\s*43px/);
  assert.match(css, /\.bot-face-md\s*\{[^}]*width:\s*var\(--avatar-md\)/s);
  assert.match(css, /\.bot-face-md\s*\{[^}]*height:\s*var\(--avatar-md\)/s);
  assert.match(css, /\.bot-face-md\[data-shape="capsule"\]\s*\{[^}]*width:\s*var\(--avatar-md-capsule-w\)/s);
  assert.match(css, /\.bot-face-md\[data-shape="capsule"\]\s*\{[^}]*height:\s*var\(--avatar-md-capsule-h\)/s);
  assert.match(css, /\.bot-face-md\[data-shape="diamond"\][\s\S]*?width:\s*var\(--avatar-md-clip\)/);
  assert.match(css, /\.bot-face-md\[data-shape="hexagon"\][\s\S]*?height:\s*var\(--avatar-md-clip\)/);
  assert.match(css, /\.bot-face-lg\s*\{[^}]*width:\s*var\(--avatar-lg\)/s);
  assert.match(css, /\.bot-face-sm\s*\{[^}]*width:\s*var\(--avatar-sm\)/s);
  assert.doesNotMatch(css, /\.bot-face-lg\s*\{[^}]*width:\s*64px/s);
  assert.doesNotMatch(css, /\.bot-face-lg\[data-shape="capsule"\]\s*\{[^}]*width:\s*90px/s);
  assert.match(css, /\.bot-intro\s*\{/);
  assert.match(css, /@keyframes face-idle/);
  assert.match(css, /@keyframes face-gaze/);
  assert.match(css, /@keyframes face-blink/);
  assert.match(css, /@keyframes face-busy/);
  assert.match(css, /@keyframes face-eye/);
  assert.equal(css.includes('--eye-tilt'), false);
  assert.match(css, /\.bot-face\.anim:not\(\.busy\)\s*\{[^}]*animation:\s*face-idle/);
  assert.match(css, /\.bot-face\.anim:not\(\.busy\) \.eyes\s*\{[^}]*animation:\s*face-gaze/);
  assert.match(css, /\.bot-face\.anim:not\(\.busy\) \.eye\s*\{[^}]*animation:\s*face-blink/);
  assert.match(css, /\.bot-face:not\(\.busy\)\s*\{[^}]*rotate\(calc\(var\(--face-lean\) \* -1\)\)/);
  assert.doesNotMatch(css, /\.bot-face \.eyes\s*\{[^}]*rotate/);
  assert.match(css, /\.bot-face \.eyes\s*\{[^}]*translate\(var\(--eye-shift-x\),\s*var\(--eye-shift-y\)\)/);
  assert.match(
    css,
    /\.bot-face\.busy \.eyes\s*\{[^}]*translate\(\s*calc\(var\(--busy-x\) \* var\(--busy-reach\) \* 9%\),\s*calc\(var\(--busy-y\) \* var\(--busy-reach\) \* 8%\)\s*\)/,
  );
  assert.match(
    css,
    /\.bot-face:not\(\.busy\) \.eye\.right\s*\{[^}]*width:\s*calc\(var\(--eye-w\) \* var\(--eye-rim-scale\)\)/,
  );
  assert.match(css, /data-shape="square"/);
  assert.match(css, /data-shape="diamond"/);
  assert.match(css, /data-shape="hexagon"/);
  assert.match(css, /data-shape="circle"/);
  assert.match(css, /data-shape="capsule"/);
  for (const shape of ['blob', 'star', 'clover', 'heart', 'flower', 'drop', 'triangle', 'pentagon', 'splat']) {
    assert.match(css, new RegExp(`data-shape="${shape}"`));
  }
  assert.match(css, /clip-path:\s*polygon/);
  assert.doesNotMatch(css, /polygon\(50% 0%, 100% 50%, 50% 100%, 0% 50%\)/);
  assert.doesNotMatch(css, /polygon\(25% 0%, 75% 0%, 100% 50%, 75% 100%, 25% 100%, 0% 50%\)/);
  assert.match(css, /data-shape="diamond"[\s\S]*?50\.00% 6\.63%/);
  assert.match(css, /data-shape="hexagon"[\s\S]*?98\.11% 50\.00%/);
  const busyStart = css.indexOf('@keyframes face-busy');
  const busyEnd = css.indexOf('@keyframes', busyStart + 12);
  const busyFrames = css.slice(busyStart, busyEnd);
  assert.match(busyFrames, /--busy-x:\s*0/);
  assert.match(busyFrames, /--busy-y:\s*0\.5/);
  assert.match(busyFrames, /--busy-x:\s*-0\.5/);
  assert.match(busyFrames, /--busy-x:\s*0\.5/);
  assert.match(busyFrames, /--busy-y:\s*-0\.5/);
  assert.equal(busyFrames.includes('90%'), false);
  assert.equal(busyFrames.includes('scaleX'), false);
  assert.equal(busyFrames.includes('scaleY'), false);
  assert.equal(busyFrames.includes('gap'), false);
  assert.match(
    css,
    /\.bot-face\.busy\s*\{[^}]*translate\(\s*calc\(var\(--busy-x\) \* var\(--busy-reach\) \* 4%\),\s*calc\(var\(--busy-y\) \* var\(--busy-reach\) \* 4%\)\s*\)/,
  );
  assert.match(
    css,
    /\.bot-face\.busy\s*\{[^}]*rotate\(calc\(var\(--face-lean\) \* -0\.25 \+ var\(--busy-x\) \* var\(--busy-reach\) \* 10deg\)\)/,
  );
  assert.match(css, /\.bot-face\.busy\s*\{[^}]*scale\(var\(--face-select\)\)/);
  const idleStart = css.indexOf('@keyframes face-idle');
  const idleEnd = css.indexOf('@keyframes', idleStart + 12);
  const idleFrames = css.slice(idleStart, idleEnd);
  assert.match(idleFrames, /rotate\(calc\(var\(--face-lean\) \* -0\.2\)\)/);
  assert.match(idleFrames, /rotate\(calc\(var\(--face-lean\) \* -1\.55\)\)/);
  assert.match(idleFrames, /rotate\(calc\(var\(--face-lean\) \* 0\.9\)\)/);
  assert.match(idleFrames, /rotate\(calc\(var\(--face-lean\) \* -0\.95\)\)/);
  assert.match(idleFrames, /scale\(var\(--face-select\)\)/);
  assert.equal(idleFrames.includes('scaleX'), false);
  assert.equal(idleFrames.includes('scaleY'), false);
  const gazeStart = css.indexOf('@keyframes face-gaze');
  const gazeEnd = css.indexOf('@keyframes', gazeStart + 12);
  const gazeFrames = css.slice(gazeStart, gazeEnd);
  assert.match(gazeFrames, /translate\(var\(--eye-shift-x\), calc\(var\(--eye-shift-y\) \+ 28%\)\)/);
  assert.match(gazeFrames, /translate\(var\(--eye-shift-x\), calc\(var\(--eye-shift-y\) \+ 22%\)\)/);
  assert.match(gazeFrames, /translate\(calc\(var\(--eye-shift-x\) \+ 2%\), calc\(var\(--eye-shift-y\) - 4%\)\)/);
  assert.equal(gazeFrames.includes('rotate'), false);
  assert.equal(gazeFrames.includes('scale'), false);
  const eyeStart = css.indexOf('@keyframes face-eye');
  const eyeEnd = css.indexOf('@media', eyeStart);
  const eyeFrames = css.slice(eyeStart, eyeEnd);
  assert.match(eyeFrames, /scaleY\(0\.14\)/);
  assert.match(eyeFrames, /scaleY\(1\)/);
  assert.equal(eyeFrames.includes('90%'), false);
  assert.equal(eyeFrames.includes('130%'), false);
  assert.equal(eyeFrames.includes('rotate'), false);
  assert.equal(eyeFrames.includes('scaleX'), false);
  assert.match(css, /\.bot-face\.busy \.eye\s*\{[^}]*animation:\s*face-eye 3\.2s/);
  assert.match(css, /\.bot-face\.busy\s*\{[^}]*animation:\s*face-busy 3\.2s/);
  const blinkStart = css.indexOf('@keyframes face-blink');
  const blinkEnd = css.indexOf('@keyframes', blinkStart + 12);
  const blinkFrames = css.slice(blinkStart, blinkEnd);
  assert.match(blinkFrames, /scaleY\(0\.14\)/);
  assert.match(blinkFrames, /scaleY\(0\.16\)/);
  assert.match(blinkFrames, /12\.5%/);
  assert.match(blinkFrames, /scaleY\(1\)/);
  assert.match(css, /--face-lean:\s*16deg/);
  assert.match(css, /--eye-shift-x:\s*14%/);
  assert.match(css, /--eye-shift-y:\s*-16%/);
  assert.match(css, /--eye-rim-scale:\s*0\.68/);
  assert.match(css, /\.bot-face\.busy \.eye\s*\{[^}]*animation:\s*face-eye/);
  assert.doesNotMatch(css, /\.bot-face\.anim \.eye\s*\{[^}]*animation:\s*face-eye/);
  assert.match(css, /\.bot-face\.busy\s*\{[^}]*animation:\s*face-busy/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.anim:not\(\.busy\) \.eye[\s\S]*animation:\s*none/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.anim:not\(\.busy\) \.eyes[\s\S]*animation:\s*none/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.busy \.eye[\s\S]*animation:\s*none/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.busy \.eyes[\s\S]*animation:\s*none/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.busy[\s\S]*animation:\s*none/);
  assert.match(css, /prefers-reduced-motion: reduce[\s\S]*transition:\s*none/);
  assert.match(css, /\.identity-chip\s*\{[^}]*left:\s*50%/);
  assert.match(css, /\.identity-chip\s*\{[^}]*translateX\(-50%\)/);
  assert.doesNotMatch(css, /50%\s*\+\s*16px/);
  const mobileStart = css.indexOf('@media (max-width: 720px)');
  const mobileEnd = css.indexOf('@media (min-width: 721px)');
  const mobile = css.slice(mobileStart, mobileEnd);
  assert.match(mobile, /\.bot-rail\.open\s*\{[^}]*z-index:\s*20/);
  assert.match(mobile, /\.bot-rail\.open\s*\{[^}]*translate3d\(0,\s*0,\s*0\)/);
  assert.match(mobile, /\.chat-body:has\(\.bot-rail\.open\)\s+\.rail-toggle\s*\{[^}]*visibility:\s*hidden/);
  assert.match(mobile, /\.chat-body:has\(\.bot-rail\.open\)\s+\.rail-toggle\s*\{[^}]*pointer-events:\s*none/);
  assert.match(mobile, /\.chat-body:has\(\.bot-rail\.open\)\s+\.identity-chip\s*\{[^}]*calc\(50%\s*\+\s*var\(--rail-w\)\s*\/\s*2\)/);
  assert.match(mobile, /\.chat-body:has\(\.bot-rail\.open\)\s+\.identity-chip\s*\{[^}]*backdrop-filter:\s*none/);
  assert.match(css, /--thread-floor:\s*#fcfcfc/);
  assert.match(css, /--thread-assistant:\s*#f1f1f1/);
  assert.doesNotMatch(css, /--thread-user:/);
  assert.match(css, /--thread-card:\s*#ffffff/);
  assert.match(css, /--thread-ink:\s*#1c1c1e/);
  assert.match(css, /--thread-secondary:\s*#8e8e93/);
  assert.match(css, /--thread-link:\s*#6558c0/);
  assert.match(css, /--thread-body:\s*15px/);
  assert.match(css, /--thread-leading:\s*1\.35/);
  assert.match(css, /--thread-chat-leading:\s*1\.5;/);
  assert.match(css, /\.bubble\s*\{[^}]*padding:\s*10px 16px/s);
  assert.match(css, /\.bubble\s*\{[^}]*line-height:\s*var\(--thread-chat-leading\)/s);
  assert.match(
    css,
    /\.bubble\.bot \.markdown-body\s*\{[^}]*line-height:\s*var\(--thread-chat-leading\)/s,
  );
  assert.match(css, /\.chat-main\s*\{[^}]*background:\s*var\(--thread-floor\)/s);
  assert.doesNotMatch(css, /\.chat-main\s*\{[^}]*--user:/s);
  assert.doesNotMatch(css, /\.chat-main\s*\{[^}]*--user-ink:/s);
  assert.match(css, /--rail-w:\s*88px/);
  assert.match(css, /\.bot-rail\s*\{[^}]*min-width:\s*var\(--rail-w\)/s);
  assert.match(css, /\.bot-rail\s*\{[^}]*background:\s*var\(--rail-bg\)/s);
  assert.match(css, /\.rail-btn\.on\s*\{[^}]*background:\s*var\(--rail-hover\)/s);
  assert.match(css, /\.rail-icon\.on\s*\{[^}]*background-color:\s*var\(--rail-plate-bg\)/s);
  assert.doesNotMatch(css, /^\.rail-icon:hover\s*\{[^}]*background/m);
  assert.match(css, /\.rail-expanded \.rail-icon:hover\s*\{[^}]*background/);
  assert.doesNotMatch(
    css,
    /\.rail-btn\.on\s*\{[^}]*box-shadow/s,
  );
  assert.doesNotMatch(css, /\.rail-icon\.on \.bot-face\s*\{[^}]*box-shadow/s);
  assert.match(
    css,
    /\.rail-icon\.on \.bot-face:not\(\.busy\)\s*\{[^}]*rotate\(calc\(var\(--face-lean\) \* -1\)\)[^}]*scale\(var\(--face-select\)\)/,
  );
  assert.match(css, /\.rail-icon\.on \.bot-face\s*\{[^}]*--face-select:\s*1\.06/s);
  assert.match(css, /color-mix\(in srgb, var\(--face\) 88%, #fff\)/);
  assert.match(css, /color-mix\(in srgb, var\(--face\) 86%, #000\)/);
  assert.match(css, /radial-gradient\(/);
  const gazeAt = css.indexOf('Hover gaze');
  const gaze = css.slice(gazeAt, css.indexOf('@media', gazeAt));
  assert.match(gaze, /\.bot-face\.gaze:not\(\.busy\)/);
  assert.match(gaze, /translate\(calc\(var\(--gaze-x\) \* 4%\), calc\(var\(--gaze-y\) \* 4%\)\)/);
  assert.match(gaze, /rotate\(calc\(var\(--face-lean\) \* -1 \+ var\(--gaze-x\) \* 10deg\)\)/);
  assert.match(gaze, /var\(--eye-shift-x\) \+ var\(--gaze-x\) \* 9%/);
  assert.match(gaze, /var\(--eye-shift-y\) \+ var\(--gaze-y\) \* 8%/);
  assert.match(
    css,
    /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.gaze:not\(\.busy\)[\s\S]*rotate\(calc\(var\(--face-lean\) \* -1\)\)/,
  );
  assert.match(
    css,
    /prefers-reduced-motion: reduce[\s\S]*\.bot-face\.gaze \.eyes[\s\S]*translate\(var\(--eye-shift-x\), var\(--eye-shift-y\)\)/,
  );
  assert.match(css, /\.bubble\.user\s*\{[^}]*background:\s*var\(--user\)/s);
  assert.match(css, /\.bubble\.user\s*\{[^}]*color:\s*var\(--user-ink,\s*#fff\)/s);
  assert.match(css, /\.bubble\.user\s*\{[^}]*border-radius:\s*9999px/s);
  assert.doesNotMatch(css, /\.bubble\.user\s*\{[^}]*border-radius:\s*var\(--thread-radius\)/s);
  assert.match(css, /\.bubble\.bot\s*\{[^}]*border-radius:\s*var\(--thread-radius\)/s);
  assert.match(css, /\.bubble\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.composer input,\s*\.composer textarea\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.empty-chat\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.stream \.error\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.status-row\s*\{[^}]*font-size:\s*13px/s);
  assert.match(css, /\.composer-hint\s*\{[^}]*font-size:\s*13px/s);
  assert.match(css, /\.bubble\.bot\s*\{[^}]*background:\s*var\(--surface\)/s);
  assert.match(css, /\.bubble\.bot\s*\{[^}]*border:\s*1px solid var\(--line\)/s);
  assert.match(css, /\.stream \.bubble\.bot,\s*\.peer-stream \.bubble\.bot\s*\{[^}]*background:\s*var\(--thread-assistant\)/s);
  assert.match(css, /\.bubble\.bot \.markdown-body\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.bubble\.bot \.markdown-body strong\s*\{[^}]*font-weight:\s*550/s);
  assert.match(css, /\.bubble\.bot \.markdown-body h1,\s*\.bubble\.bot \.markdown-body h2,\s*\.bubble\.bot \.markdown-body h3\s*\{[^}]*font-weight:\s*550/s);
  assert.match(css, /\.ask-question\s*\{[^}]*font-weight:\s*550/s);
  assert.match(css, /\.page-card-title\s*\{[^}]*font-weight:\s*550/s);
  assert.match(css, /\.page-card-foot-title\s*\{[^}]*font-weight:\s*550/s);
  assert.doesNotMatch(css, /\.bubble\.bot \.markdown-body strong\s*\{[^}]*font-size:/);
  assert.match(css, /\.ask-question\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.page-card-title\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.bubble\.bot \.markdown-body h1,\s*\.bubble\.bot \.markdown-body h2,\s*\.bubble\.bot \.markdown-body h3\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.page-card-foot-title\s*\{[^}]*font-size:\s*var\(--thread-body\)/s);
  assert.match(css, /\.delivery-pill\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.delivery-verb\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.delivery-verb\s*\{[^}]*font-weight:\s*400/s);
  assert.match(css, /\.delivery-name\s*\{[^}]*font-size:\s*14px/s);
  assert.match(css, /\.delivery-name\s*\{[^}]*font-weight:\s*500/s);
  assert.match(css, /\.delivery-icon\s*\{[^}]*width:\s*12px/s);
  assert.match(css, /\.delivery-icon\s*\{[^}]*height:\s*12px/s);
  assert.match(css, /\.delivery-icon\s*\{[^}]*border-radius:\s*50%/s);
  assert.doesNotMatch(css, /\.delivery-name\s*\{[^}]*font-size:\s*var\(--thread-body\)/);
  assert.match(css, /\.ask-kicker\s*\{[^}]*font-size:\s*13px/s);
  assert.match(css, /\.page-card\s*\{[^}]*background:\s*var\(--thread-card\)/s);
  assert.match(css, /\.ask-card\s*\{[^}]*background:\s*var\(--thread-card\)/s);
  assert.match(css, /\.page-card-toc\s*\{[^}]*background:\s*var\(--raised\)/s);
  assert.match(css, /\.page-card-foot\s*\{[^}]*background:\s*var\(--raised\)/s);
  assert.match(chat, /inkOnColor\(faceColor\)/);
  assert.match(chat, /'--user': faceColor/);
  assert.match(chat, /'--user-ink': inkOnColor\(faceColor\)/);
  assert.match(chat, /resolveIcon\(bot\)\.color/);
});

test('rail hover intro and create/edit icon picker stay in the product', () => {
  const rail = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');
  const face = readFileSync(new URL('../components/BotFace.jsx', import.meta.url), 'utf8');
  const created = readFileSync(new URL('../pages/NewBot.jsx', import.meta.url), 'utf8');
  assert.match(rail, /bot-intro-title/);
  assert.match(rail, /botBlurb/);
  assert.match(css, /\.bot-intro\s*\{[^}]*flex-direction:\s*column/s);
  assert.match(css, /\.bot-intro-copy\s*\{[^}]*-webkit-line-clamp:\s*2/s);
  assert.match(rail, /onMouseEnter/);
  assert.match(rail, /onFocus/);
  assert.match(rail, /onTouchStart/);
  assert.match(rail, /hoverFromTouch\(event, touchLock\.current\)/);
  assert.match(rail, /applyRailIntro\(current, \{ type: 'route' \}\)/);
  assert.match(rail, /applyRailIntro\(current, \{ type: 'drawer', open \}\)/);
  assert.match(rail, /applyRailIntro\(current, \{ type: 'select', id \}\)/);
  assert.match(rail, /\[activeId\]/);
  assert.match(css, /\.bot-rail:not\(\.open\)\s*~\s*\.bot-intro\s*\{[^}]*display:\s*none/);
  assert.match(rail, /data-rail="new"/);
  assert.match(rail, /rail\.newBot/);
  assert.match(rail, /data-rail="connectors"/);
  assert.match(rail, /rail\.connectors/);
  assert.match(face, /bot-face/);
  assert.match(face, /className="eyes"/);
  assert.match(face, /className="eye left"/);
  assert.match(face, /busy \? 'busy'/);
  assert.match(rail, /<BotFace bot=\{item\} size="md" animated=\{live\} \/>/);
  assert.match(rail, /const live = isRailBusy\(activity, item\.id, localBusyId\)/);
  assert.match(
    rail,
    /<BotFace[\s\S]*?animated=\{isRailBusy\(activity, introBot\.id, localBusyId\)\}/,
  );
  assert.match(chat, /<FaceOrLetter bot=\{bot\} size="lg"/);
  assert.match(chat, /<ExecutionLauncher/);
  assert.match(chat, /<FaceOrLetter bot=\{bot\} size="sm" \/>/);
  assert.match(chat, /<BotFace bot=\{bot\} size=\{size\} busy=\{busy\} animated=\{animated \|\| busy\} \/>/);
  assert.match(chat, /<FaceOrLetter bot=\{bot\} size="lg" animated=\{working\} \/>/);
  assert.equal(face.includes('<i'), false);
  assert.match(chat, /const working = view\.working/);
  assert.match(chat, /focusedRunView\(/);
  assert.match(chat, /localBusyId=\{working \? id : null\}/);
  assert.match(chat, /<ExecutionLauncher plan=\{currentTurnPlan\}/);
  assert.match(css, /\.execution-status-mark\.is-running/);
  assert.match(chat, /planRunStartedFollow/);
  assert.match(chat, /emptyLive\(plan\.runId, focusId\)/);
  assert.match(chat, /liveForFocus\(liveRef\.current, focusId\)/);
  assert.match(chat, /shouldApplySendLive/);
  assert.match(chat, /planDeferredFollow/);
  assert.match(chat, /focusIdRef\.current = id/);
  assert.match(chat, /sendGenRef\.current \+= 1/);
  assert.match(chat, /runBotId: liveBotId/);
  assert.match(chat, /pendingBotRef/);
  assert.match(rail, /localBusyId = null/);
  assert.match(rail, /isRailBusy\(activity, item\.id, localBusyId\)/);
  assert.match(rail, /rail-unread-dot/);
  assert.match(css, /\.rail-unread-dot\s*\{[^}]*background:\s*#2f7cf6/);
  const picker = readFileSync(new URL('../components/IconPicker.jsx', import.meta.url), 'utf8');
  const edit = readFileSync(new URL('../pages/manage/BotEdit.jsx', import.meta.url), 'utf8');
  assert.match(picker, /animated=\{false\}/);
  assert.match(picker, /icon-picker-preview[\s\S]*size="lg"/);
  assert.match(picker, /data-gaze-root/);
  assert.match(face, /data-gaze-root/);
  assert.match(face, /prefers-reduced-motion: reduce/);
  assert.match(face, /--gaze-x/);
  assert.match(face, /--gaze-y/);
  assert.match(face, /pointerleave/);
  assert.match(rail, /data-gaze-root/);
  assert.match(created, /<IconPicker/);
  assert.match(created, /icon: compactIcon\(icon\)/);
  assert.match(edit, /<IconPicker/);
  assert.match(edit, /mybotsApi\.update/);
  assert.match(chat, /navigate\(`\/\$\{id\}\/manage`\)/);
  assert.equal(chat.includes('<IconPicker'), false);
});

test('empty composer can send a follow-up placeholder without committing it', () => {
  assert.match(chat, /activeFollowUp\(displayItems\)/);
  assert.match(chat, /composerPlaceholder/);
  assert.match(chat, /composerCanSend/);
  assert.match(chat, /composerSendText\(\{ draft, suggestion \}\)/);
  assert.match(chat, /placeholder=\{placeholder\}/);
  assert.match(chat, /value=\{draft\}/);
  assert.match(chat, /disabled=\{legacyStopping \|\| \(showStop \? turnControlBusy : !canSend\)\}/);
  assert.match(chat, /has-suggestion/);
  assert.equal(chat.includes('setDraft(suggestion)'), false);
  assert.equal(chat.includes('setDraft(placeholder)'), false);
  assert.match(css, /\.composer textarea::placeholder/);
  assert.match(css, /\.composer textarea\.has-suggestion/);
  assert.match(css, /\.composer textarea:focus(?:-visible)?\s*\{[^}]*outline:\s*none/s);
  assert.match(css, /\.composer textarea:focus(?:-visible)?\s*\{[^}]*background:\s*transparent/s);
  assert.match(css, /\.composer textarea:focus(?:-visible)?\s*\{[^}]*box-shadow:\s*none/s);
});

test('mention picker stays readable and dismisses outside the panel', () => {
  const picker = readFileSync(new URL('../components/MentionPicker.jsx', import.meta.url), 'utf8');
  const panel = css.slice(css.indexOf('.mention-picker {'), css.indexOf('.mention-option {'));
  assert.match(panel, /background:\s*var\(--mention-bg\)/);
  assert.match(css, /--mention-bg:\s*rgba\(255,\s*255,\s*255,\s*0\.88\)/);
  assert.match(panel, /backdrop-filter:\s*blur\(22px\) saturate\(1\.35\)/);
  assert.doesNotMatch(panel, /0\.42/);
  assert.match(css, /@media \(max-width: 720px\) \{\s*\.mention-picker \{\s*max-height:\s*min\(46vh, 320px\);\s*\}/);
  assert.match(chat, /event\.key === 'Escape'/);
  assert.match(chat, /setMentionDismissed\(true\)/);
  assert.match(chat, /addEventListener\('pointerdown', onPointerDown, true\)/);
  assert.match(chat, /root\.contains\(target\)/);
  assert.match(chat, /mentionPointerInsideRef\.current\) return/);
  assert.match(chat, /panelRef=\{mentionPickerRef\}/);
  assert.match(picker, /panelRef/);
  assert.match(picker, /event\.preventDefault\(\)/);
  assert.match(picker, /onPick\?\.\(item\)/);
});

test('send has an accessible label and ask stays visible after it is answered', () => {
  assert.match(chat, /aria-label=\{showStop \? t\('composer\.stop'\) : t\('composer\.send'\)\}/);
  assert.match(chat, /composerShowsStop/);
  assert.match(chat, /function stopTurn/);
  const stop = chat.slice(chat.indexOf('async function stopTurn('), chat.indexOf('async function retryTurn()'));
  assert.match(stop, /await mybotsApi\.cancelRun\(botId, target\.id/);
  assert.match(stop, /confirmedLegacyCancellation\(response/);
  assert.ok(stop.indexOf('confirmedLegacyCancellation(response') < stop.indexOf('stopEpochRef.current += 1'));
  assert.match(stop, /noteStopped\(\[target\.id\]/);
  assert.doesNotMatch(stop, /for \(const controller|target\.ids|controller\.abort\(reason\)/);
  assert.match(stop, /停止结果尚未确认/);
  assert.match(stop, /const viewGen = historyGenRef\.current/);
  assert.match(stop, /const sendGen = sendGenRef\.current/);
  assert.match(stop, /historyGenRef\.current === viewGen && sendGenRef\.current === sendGen/);
  assert.ok(stop.indexOf('if (!ownsView()) return') < stop.indexOf('stopEpochRef.current += 1'));
  assert.match(stop, /catch \(err\) \{\s*if \(!ownsView\(\)\) return/);
  assert.match(chat, /<IconStop \/>/);
  assert.match(css, /\.send\.stop\s*\{[^}]*background:\s*var\(--accent\)/);
  assert.match(css, /\.send\.on\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(chat, /applyPendingChoice/);
  assert.match(chat, /answered=\{Boolean\(item\.askAnswered\)\}/);
  assert.match(chat, /ask-choice\$\{picked/);
  assert.match(css, /\.ask-choice\s*\{[^}]*min-height:\s*44px/s);
  assert.match(css, /\.ask-choice\s*\{[^}]*background:\s*var\(--raised\)/s);
  assert.match(css, /\.ask-letter\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(css, /\.primary\s*\{[^}]*background:\s*var\(--accent\)/s);
  assert.match(css, /\.send\.on\s*\{[^}]*background:\s*var\(--accent\)/s);
});

test('scrolled-up chat shows a centered jump-to-bottom button above the composer', () => {
  const layout = readFileSync(new URL('./threadLayout.js', import.meta.url), 'utf8');
  assert.match(layout, /STREAM_STICK_PX = 96/);
  assert.match(chat, /isStreamNearBottom/);
  assert.match(chat, /shouldShowScrollToBottom/);
  assert.match(chat, /function jumpToLatest/);
  assert.match(chat, /node\.scrollTop = node\.scrollHeight/);
  assert.match(chat, /pinningToEndRef/);
  assert.match(chat, /onPointerDown=\{releaseStreamPin\}/);
  assert.match(chat, /onWheel=\{onChatMainWheel\}/);
  assert.match(chat, /relayWheelToScrollTarget/);
  assert.match(chat, /new ResizeObserver/);
  assert.match(chat, /if \(!stickRef\.current \|\| !pinThreadEnd\) return/);
  assert.match(chat, /prefers-reduced-motion: reduce/);
  const floatAt = chat.indexOf('className="composer-float"');
  const buttonAt = chat.indexOf('className="scroll-to-bottom"');
  const formAt = chat.indexOf('className="composer"', floatAt);
  assert.ok(floatAt >= 0 && buttonAt > floatAt && formAt > buttonAt);
  assert.match(chat, /showScrollToBottom && !mentionOpen/);
  assert.match(chat, /aria-label=\{t\('chat\.jumpToBottom'\)\}/);
  assert.match(chat, /type="button"/);
  assert.match(chat, /<IconScrollDown \/>/);
  assert.match(chat, /aria-label=\{showStop \? t\('composer\.stop'\) : t\('composer\.send'\)\}/);
  const button = css.match(/\.scroll-to-bottom\s*\{[^}]*\}/s)[0];
  assert.match(button, /position:\s*absolute/);
  assert.match(button, /left:\s*50%/);
  assert.match(button, /transform:\s*translateX\(-50%\)/);
  assert.match(button, /bottom:\s*calc\(100% \+ 10px\)/);
  assert.match(button, /border-radius:\s*50%/);
  assert.match(button, /background:\s*var\(--raised\)/);
  assert.match(button, /box-shadow:/);
  assert.match(css, /\.scroll-to-bottom:focus-visible/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{\s*\.scroll-to-bottom:active \{\s*transform:\s*translateX\(-50%\);\s*\}/);
});

test('document shell locks page overscroll while chat stream keeps its scrollport', () => {
  assert.match(css, /html, body, #root\s*\{[^}]*overflow:\s*hidden/s);
  assert.match(css, /html, body, #root\s*\{[^}]*overscroll-behavior:\s*none/s);
  assert.match(css, /#root\s*\{[^}]*display:\s*flex/s);
  assert.match(css, /\.chat-shell\s*\{[^}]*overscroll-behavior:\s*none/s);
  assert.match(css, /\.stream\s*\{[^}]*overflow-y:\s*auto/s);
  assert.match(css, /\.stream\s*\{[^}]*overscroll-behavior:\s*contain/s);
});
