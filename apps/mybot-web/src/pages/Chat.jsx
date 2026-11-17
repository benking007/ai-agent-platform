import { useCallback, useEffect, useLayoutEffect, useReducer, useRef, useState } from 'react';
import { Link, useNavigate, useOutlet, useParams, useSearchParams } from 'react-router-dom';
import { automationsApi, mybotsApi, setToken } from '../api.js';
import { useBotActivity } from '../components/BotActivityProvider.jsx';
import { useTranslation } from '../components/PreferencesProvider.jsx';
import InvestmentSidebar from '../features/investment/InvestmentSidebar.jsx';
import { useInstrumentDetails } from '../features/investment/InstrumentDetailsProvider.jsx';
import { choiceLabel, localizeChrome } from '../lib/i18n.js';
import { BotMarkdown, PlainTextWithEmails } from '../lib/markdown.jsx';
import {
  headingIdByTitle,
  scrollReaderToHeadingId,
  stripInBodyTocSection,
} from '../lib/markdownHeadings.js';
import {
  applyLiveOverlay,
  emptyLive,
  emptyStoppedRuns,
  ensureTurnFaultRow,
  faultStillOpen,
  focusedRunView,
  historyHoldsLiveAnswer,
  inFlightRunIds,
  isHandoffExecution,
  isPeerHandoff,
  isRecoverableNetworkFailure,
  isRecoverableStreamError,
  isStoppedRun,
  isUserStop,
  keepLiveOnSend,
  liveForFocus,
  liveRunSettled,
  NETWORK_UNSTABLE,
  planStreamReconnect,
  presentRunsForFault,
  presentRunsForStop,
  pruneStoppedRuns,
  reduceStreamEvent,
  rememberStoppedRuns,
  SEND_TIMEOUT_MS,
  shouldFailOpenTurn,
  shouldOpenRunStream,
  STREAM_IDLE_MS,
  streamFailureMessage,
  suppressLiveForFault,
  suppressLiveForStop,
  THINKING_ROTATE_MS,
  thinkingLineAt,
  thinkingRotateSignature,
  thinkingStepLines,
  truncateThinkingLine,
  networkStallError,
} from '../lib/liveStream.js';
import AgentMark from '../components/AgentMark.jsx';
import AttachmentRow from '../components/AttachmentRow.jsx';
import BotFace from '../components/BotFace.jsx';
import ImageGallery from '../components/ImageGallery.jsx';
import BotRail from '../components/BotRail.jsx';
import usePanelSizes from '../components/usePanelSizes.js';
import { readInvestmentVisibility, writeInvestmentVisibility } from '../lib/panelSizing.js';
import PeerThread from '../components/PeerThread.jsx';
import BotPageShareDialog from '../components/BotPageShareDialog.jsx';
import ExecutionDrawer from '../components/ExecutionDrawer.jsx';
import ExecutionLauncher from '../components/ExecutionLauncher.jsx';
import { currentExecutionTurn } from '../lib/executionView.js';
import { confirmedLegacyCancellation, isLegacyCancelUnknown, legacyCancelTarget } from '../lib/legacyCancel.js';
import { activeTurnPlan, confirmedTurnControlPlan, emptyTurnPlans, isTurnPlanTerminal, planForRun, reduceTurnPlans, turnControlOutcomeUnknown, turnControlRequest } from '../lib/turnPlan.js';
import { readerShareKind } from '../lib/botPageShares.js';
import { currentBotIdentity, focusedBotReply, inkOnColor, resolveIcon } from '../lib/botIcon.js';
import { botLinkColor } from '../lib/botTheme.js';
import ErrorNotice from '../components/ErrorNotice.jsx';
import InsufficientPointsCard from '../components/InsufficientPointsCard.jsx';
import LazyDialog from '../components/LazyDialog.jsx';
import MicroAppCard from '../features/microResearch/MicroAppCard.jsx';
import ToolApprovalCard from '../components/ToolApprovalCard.jsx';
import { normalizeToolApproval } from '../lib/approvals.js';
import { RechargeDialog, useAccountRechargeText } from '../components/RechargeDialog.jsx';
import { accountApi, readAccountProfile } from '../lib/accountApi.js';
import { openBlobPreviewUrl } from '../lib/attachmentPreview.js';
import {
  applyComposerEnter,
  composerCanSend,
  composerOutgoingText,
  composerPlaceholder,
  composerSendText,
  composerShowsStop,
} from '../lib/composer.js';
import { insertMention, mentionSession } from '../lib/mentions.js';
import MentionPicker from '../components/MentionPicker.jsx';
import { isImageFile, MAX_MESSAGE_ATTACHMENTS } from '../lib/messageAttachments.js';
import { createMessageAttempt, sendMessageAttempt } from '../lib/outgoingMessage.js';
import { peerForFocus } from '../lib/chatPeer.js';
import {
  isStreamNearBottom,
  relayWheelToScrollTarget,
  shouldPinThreadEnd,
  shouldShowScrollToBottom,
} from '../lib/threadLayout.js';
import {
  beginTailFetch,
  createRunPageCoordinator,
  forgetRunTail,
  isCurrentTailFetch,
  readRunTail,
  reduceRunHistory,
  scrollAnchorAfterPrepend,
  shouldRequestOlderPage,
  TAIL_LIMIT,
  writeRunTail,
} from '../lib/runHistory.js';
import {
  optimisticRunFromStarted,
  planDeferredFollow,
  planRunStartedFollow,
  shouldApplySendLive,
} from '../lib/botActivity.js';
import {
  activeFollowUp,
  applyPendingChoice,
  buildingProposalIds,
  deliveryVerb,
  formatScheduleLabel,
  openConfirmTarget,
  proposalCreatePayload,
  proposalReply,
  proposalStatusHint,
  runsEchoPending,
  taskApprovalChoice,
  taskApprovalHint,
  taskApprovalOpen,
  threadItems,
  withTaskApprovalState,
} from '../lib/thread.js';

const LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
const loadMicroResearch = () => import('../features/microResearch/MicroResearch.jsx');

function proposalKey(item) {
  const proposal = item?.proposal || {};
  return `${proposal.id || ''}::${proposal.name || ''}::${proposal.schedule_value || ''}`;
}

function withProposalState(items, state) {
  if (!state || !Object.keys(state).length) return items;
  return items.map((item) => {
    if (item.role !== 'bot' || !item.proposal) return item;
    const saved = state[proposalKey(item)];
    if (!saved) return item;
    return {
      ...item,
      proposal: {
        ...item.proposal,
        id: saved.id ?? item.proposal.id,
        status: saved.status || item.proposal.status,
        rejected_reason: saved.rejected_reason || item.proposal.rejected_reason || '',
      },
      proposalAnswered: true,
      proposalChoice: saved.choice,
    };
  });
}

function initial(name) {
  const text = String(name || '').trim();
  return text ? text.slice(0, 1) : '?';
}

function FaceOrLetter({ bot, size = 'sm', busy = false, animated = false }) {
  if (!bot) {
    return <span className="chip-avatar">{initial('')}</span>;
  }
  return <BotFace bot={bot} size={size} busy={busy} animated={animated || busy} />;
}

function ChoiceButtons({ choices, disabled, answered, selected, onChoose }) {
  const { language } = useTranslation();
  return (
    <div className="ask-choices">
      {choices.map((choice, index) => {
        const picked = answered && selected === choice;
        return (
          <button
            key={choice}
            type="button"
            className={`ask-choice${picked ? ' picked' : ''}`}
            disabled={disabled || answered}
            onClick={() => onChoose(choice)}
          >
            <span className="ask-letter">{LETTERS[index] || String(index + 1)}</span>
            <span>{choiceLabel(choice, language)}</span>
          </button>
        );
      })}
    </div>
  );
}

function AskCard({ ask, disabled, onChoose, onDismiss, answered, selected }) {
  const { t } = useTranslation();
  return (
    <div className={`ask-block${answered ? ' answered' : ''}`}>
      <div className="ask-card">
        <div className="ask-head">
          <p className="ask-question">{ask.question}</p>
          {answered ? null : (
            <button type="button" className="ask-x" aria-label={t('common.close')} onClick={onDismiss}>
              ×
            </button>
          )}
        </div>
        <ChoiceButtons
          choices={ask.choices}
          disabled={disabled}
          answered={answered}
          selected={selected}
          onChoose={onChoose}
        />
      </div>
      {answered ? null : <p className="ask-hint">{t('chat.replyBelow')}</p>}
    </div>
  );
}

function DocIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
      <rect x="3.5" y="2.5" width="17" height="19" rx="3" fill="var(--doc-paper)" stroke="var(--doc-stroke)" />
      <path d="M14 2.8v5.2h5" fill="none" stroke="var(--doc-stroke)" strokeWidth="1.2" />
      <rect x="7.2" y="13.2" width="2.1" height="5" rx="0.6" fill="#f5a524" />
      <rect x="10.6" y="11" width="2.1" height="7.2" rx="0.6" fill="#3b82f6" />
      <rect x="14" y="14.4" width="2.1" height="3.8" rx="0.6" fill="#22a06b" />
    </svg>
  );
}

function ReaderSkeleton({ title }) {
  const { t } = useTranslation();
  return (
    <div className="reader-skeleton" aria-hidden="true">
      <div className="reader-skeleton-bars">
        <span className="reader-skeleton-bar w-long" />
        <span className="reader-skeleton-bar w-mid" />
        <span className="reader-skeleton-bar w-long is-break" />
        <span className="reader-skeleton-bar w-long" />
        <span className="reader-skeleton-bar w-short" />
        <span className="reader-skeleton-bar w-mid is-faint" />
      </div>
      <div className="reader-skeleton-foot">
        <span className="page-card-doc">
          <DocIcon />
        </span>
        <span className="page-card-foot-copy">
          <span className="page-card-foot-title">{title}</span>
          <span className="page-card-foot-sub">{t('chat.page')}</span>
        </span>
      </div>
    </div>
  );
}

function PageCard({ reader, onOpen }) {
  const { t, language } = useTranslation();
  const toc = Array.isArray(reader.toc) ? reader.toc : [];
  const title = localizeChrome(reader.title, language) || t('chat.page');
  return (
    <button type="button" className="page-card" onClick={onOpen} aria-label={t('chat.openPage', { title })}>
      <h3 className="page-card-title">{title}</h3>
      {reader.excerpt ? <p className="page-card-excerpt">{reader.excerpt}</p> : null}
      {toc.length ? (
        <div className="page-card-toc">
          <p className="page-card-toc-kicker">{t('chat.onThisPage')}</p>
          <ul>
            {toc.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="page-card-foot">
        <span className="page-card-doc">
          <DocIcon />
        </span>
        <span className="page-card-foot-copy">
          <span className="page-card-foot-title">{title}</span>
          <span className="page-card-foot-sub">{t('chat.page')}</span>
        </span>
      </div>
    </button>
  );
}

function IconShareIos() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <path d="M12 16V4M12 4l4 4M12 4 8 8" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M6 14v4a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-4" strokeLinecap="round" />
    </svg>
  );
}

export function Reader({ reader, botId = null, onClose, bots = null, onOpenBot = null }) {
  const { t, language } = useTranslation();
  const [shareOpen, setShareOpen] = useState(false);
  const readerBodyRef = useRef(null);
  const embedded = String(reader.markdown || '').trim();
  const libraryItemId = Number(reader.libraryItemId || reader.library_item_id) || 0;
  const [markdown, setMarkdown] = useState(embedded);
  const [phase, setPhase] = useState(libraryItemId ? 'loading' : 'ready');
  const [readerError, setReaderError] = useState(null);
  const [readerAttempt, setReaderAttempt] = useState(0);
  const title = localizeChrome(reader.title, language) || t('chat.page');
  const toc = Array.isArray(reader.toc) ? reader.toc : [];
  const shareKind = readerShareKind({ botId, libraryItemId });

  useEffect(() => {
    if (!libraryItemId) {
      setMarkdown(embedded);
      setPhase('ready');
      return undefined;
    }
    if (!botId) {
      setMarkdown('');
      setPhase('error');
      return undefined;
    }
    let cancelled = false;
    setPhase('loading');
    setReaderError(null);
    setMarkdown('');
    mybotsApi.libraryFile(botId, libraryItemId)
      .then((blob) => blob.text())
      .then((text) => {
        if (cancelled) return;
        const next = String(text || '');
        setMarkdown(next);
        setPhase(next.trim() ? 'ready' : 'error');
      })
      .catch((err) => {
        if (!cancelled) { setReaderError(err); setPhase('error'); }
      });
    return () => {
      cancelled = true;
    };
  }, [botId, embedded, libraryItemId, readerAttempt]);

  const readerMarkdown = stripInBodyTocSection(markdown || '');

  const jumpToTocItem = (item) => {
    const id = headingIdByTitle(readerMarkdown, item);
    scrollReaderToHeadingId(readerBodyRef.current, id);
  };

  return (
    <>
      <div className="reader-shade" role="dialog" aria-modal="true" aria-busy={phase === 'loading'} aria-label={title}>
        <div className="reader-sheet">
          <div className="reader-toolbar">
            <button type="button" className="reader-chip-btn" aria-label={t('chat.closeReader')} onClick={onClose}>
              ×
            </button>
            {shareKind ? <button
              type="button"
              className="reader-chip-btn"
              aria-label={t('chat.share')}
              disabled={phase !== 'ready'}
              onClick={() => setShareOpen(true)}
            >
              <IconShareIos />
            </button> : null}
          </div>
          <div className="reader-body" ref={readerBodyRef}>
            <div className="reader-content">
              <h1 className="reader-doc-title"><PlainTextWithEmails text={title} /></h1>
              {phase === 'loading' ? (
                <>
                  <p className="reader-sr" role="status">{t('chat.opening')}</p>
                  <ReaderSkeleton title={title} />
                </>
              ) : null}
              {phase !== 'loading' && toc.length ? (
                <nav className="page-card-toc reader-toc" aria-label={t('chat.toc')}>
                  <p className="page-card-toc-kicker">{t('chat.onThisPage')}</p>
                  <ul>
                    {toc.map((item) => (
                      <li key={item}>
                        <button
                          type="button"
                          className="reader-toc-link"
                          onClick={() => jumpToTocItem(item)}
                        >
                          {item}
                        </button>
                      </li>
                    ))}
                  </ul>
                </nav>
              ) : null}
              {phase === 'error' ? <ErrorNotice error={readerError || t('chat.openFailed')} onRetry={libraryItemId && botId ? () => setReaderAttempt((value) => value + 1) : undefined} variant="empty" /> : null}
              {phase === 'ready' ? (
                <BotMarkdown text={readerMarkdown} withHeadingIds bots={bots} onOpenBot={onOpenBot} />
              ) : null}
            </div>
          </div>
        </div>
      </div>
      {shareKind === 'page' ? <BotPageShareDialog
        open={shareOpen}
        botId={botId}
        libraryItemId={libraryItemId}
        title={title}
        onClose={() => setShareOpen(false)}
      /> : null}
    </>
  );
}

function ProposalCard({ proposal, disabled, onChoose, onDismiss, answered, selected }) {
  const { t, language } = useTranslation();
  const schedule = formatScheduleLabel(proposal);
  const symbols = Array.isArray(proposal.symbols) ? proposal.symbols : [];
  return (
    <div className={`ask-block proposal-block${answered ? ' answered' : ''}`}>
      <div className="ask-card">
        <div className="ask-head">
          <div className="ask-title-col">
            <p className="ask-kicker">{t('chat.proposalKicker')}</p>
            <p className="ask-question">{proposal.name}</p>
          </div>
          {answered ? null : (
            <button type="button" className="ask-x" aria-label={t('common.close')} onClick={onDismiss}>
              ×
            </button>
          )}
        </div>
        {schedule ? <p className="ask-meta">{schedule}</p> : null}
        {symbols.length ? (
          <p className="ask-meta ask-symbols">{symbols.join(' · ')}</p>
        ) : null}
        {proposal.description ? <p className="ask-desc">{proposal.description}</p> : null}
        <ChoiceButtons
          choices={['确认', '取消']}
          disabled={disabled}
          answered={answered}
          selected={selected}
          onChoose={onChoose}
        />
      </div>
      {answered ? (
        <p className="ask-hint">
          {localizeChrome(proposalStatusHint({
            status: proposal.status,
            selected,
            rejectedReason: proposal.rejected_reason,
          }), language)}
        </p>
      ) : (
        <p className="ask-hint">{t('chat.proposalHint')}</p>
      )}
    </div>
  );
}

function TaskApprovalCard({ card, disabled, onChoose, onDismiss, answered, selected }) {
  const { t, language } = useTranslation();
  const open = taskApprovalOpen(card);
  return (
    <div className={`ask-block proposal-block task-approval-block${answered ? ' answered' : ''}`}>
      <div className="ask-card" aria-label={t('chat.taskConfirm')}>
        <div className="ask-head">
          <div className="ask-title-col">
            <p className="ask-kicker">{localizeChrome(card.title, language) || t('chat.taskConfirm')}</p>
            <p className="ask-question">{card.summary || t('chat.taskSummaryFallback')}</p>
          </div>
          {open ? (
            <button type="button" className="ask-x" aria-label={t('chat.cancel')} disabled={disabled} onClick={onDismiss}>
              ×
            </button>
          ) : null}
        </div>
        {open ? (
          <ChoiceButtons
            choices={['确认', '取消']}
            disabled={disabled || !open}
            answered={answered}
            selected={selected}
            onChoose={onChoose}
          />
        ) : (
          <p className="ask-hint">{localizeChrome(taskApprovalHint(card) || '这条确认已处理', language)}</p>
        )}
      </div>
      {open ? <p className="ask-hint">{t('chat.taskHint')}</p> : null}
    </div>
  );
}

function DeliveryMark({ agent, name, bots }) {
  if (agent?.bot) {
    return (
      <span className="delivery-face">
        <BotFace bot={currentBotIdentity(agent.bot, bots)} name={name} size="sm" animated={false} />
      </span>
    );
  }
  return <AgentMark icon={agent?.icon} name={name} />;
}

function DeliveryPill({ delivery, onOpen, bots }) {
  const { t, language } = useTranslation();
  const agent = delivery?.agent || {};
  const name = agent.name || t('chat.assistant');
  const selected = Boolean(delivery?.selected);
  const failed = delivery?.status === 'failed';
  const classes = ['delivery-pill'];
  if (selected) classes.push('selected');
  if (failed) classes.push('failed');
  const verb = localizeChrome(deliveryVerb(delivery?.direction, delivery?.status), language);
  return (
    <button
      type="button"
      className={classes.join(' ')}
      onClick={() => onOpen?.(delivery)}
      aria-pressed={selected}
      aria-label={`${verb} ${name}`}
    >
      <span className="delivery-verb">{verb}</span>
      <DeliveryMark agent={agent} name={name} bots={bots} />
      <span className="delivery-name">{name}</span>
    </button>
  );
}

function IconMenu() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
      <path d="M4 7h16M4 12h16M4 17h16" />
    </svg>
  );
}

function IconSend() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M3.4 11.2 20.1 3.7c.7-.3 1.4.4 1.1 1.1l-7.5 16.7c-.3.7-1.3.6-1.5-.2l-1.8-6.6-6.6-1.8c-.8-.2-.9-1.2-.2-1.5z" />
    </svg>
  );
}

function IconStop() {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="currentColor" aria-hidden="true">
      <rect x="3" y="3" width="12" height="12" rx="2" />
    </svg>
  );
}

function IconScrollDown() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M8 3.25v9" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
      <path d="M4.25 8.25 8 12.25l3.75-4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function resizeComposer(node) {
  if (!node) return;
  node.style.height = 'auto';
  node.style.height = `${Math.min(node.scrollHeight, 160)}px`;
}

function ThinkingLine({ lines, fallback = '正在思考' }) {
  const { language } = useTranslation();
  const quiet = localizeChrome(fallback || '正在思考', language);
  const items = thinkingStepLines(lines);
  const count = items.length;
  const signature = thinkingRotateSignature(lines);
  const [tick, setTick] = useState(() => (count > 0 ? count - 1 : 0));
  const [seen, setSeen] = useState(signature);
  if (signature !== seen) {
    setSeen(signature);
    setTick(count > 0 ? count - 1 : 0);
  }

  useEffect(() => {
    if (count < 2) return undefined;
    const media = typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null;
    if (media?.matches) return undefined;
    const timer = window.setInterval(() => {
      setTick((value) => value + 1);
    }, THINKING_ROTATE_MS);
    return () => window.clearInterval(timer);
  }, [count, signature]);

  const rawFull = count ? thinkingLineAt(lines, tick, Number.POSITIVE_INFINITY) : '';
  const full = count ? localizeChrome(rawFull, language) : quiet;
  const text = count ? truncateThinkingLine(full) : quiet;
  const prevTextRef = useRef(text);
  const [enter, setEnter] = useState(false);
  useEffect(() => {
    if (prevTextRef.current === text) return undefined;
    prevTextRef.current = text;
    setEnter(true);
    const timer = window.setTimeout(() => setEnter(false), 140);
    return () => window.clearTimeout(timer);
  }, [text]);

  if (!count) {
    return <span className="status-line">{quiet}</span>;
  }
  return (
    <span
      className={`status-line${enter ? ' status-line-enter' : ''}`}
      title={text === full ? undefined : full}
    >
      {text}
    </span>
  );
}

function useUploadImageUrls(botId, images) {
  const list = Array.isArray(images) ? images : [];
  const key = list.map((image) => `${image.id || ''}:${image.src || ''}`).join('|');
  const [urls, setUrls] = useState({});
  useEffect(() => {
    let cancelled = false;
    const created = [];
    const ready = {};
    const missing = [];
    for (const image of list) {
      if (image.src) ready[image.id || image.key] = image.src;
      else if (image.id) missing.push(image);
    }
    setUrls(ready);
    if (!missing.length || !botId) {
      return () => {
        cancelled = true;
      };
    }
    (async () => {
      const next = { ...ready };
      for (const image of missing) {
        try {
          const blob = await mybotsApi.fileBlob(botId, image.id);
          const src = openBlobPreviewUrl(blob);
          created.push(src);
          next[image.id] = src;
        } catch {
          next[image.id] = '';
        }
        if (cancelled) return;
      }
      if (!cancelled) setUrls(next);
    })();
    return () => {
      cancelled = true;
      created.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [botId, key]);
  return urls;
}

function UserBubble({ botId, item, onOpenGallery, bots, onOpenBot }) {
  const images = item.images || [];
  const urls = useUploadImageUrls(botId, images);
  const ready = images.map((image) => ({
    ...image,
    src: image.src || urls[image.id] || '',
  }));
  return (
    <div className="bubble user">
      <AttachmentRow
        images={ready}
        files={item.files || []}
        onOpen={(index) => onOpenGallery(ready, index)}
      />
      {item.text ? (
        <div className="bubble-text">
          <PlainTextWithEmails text={item.text} bots={bots} onOpenBot={onOpenBot} />
        </div>
      ) : null}
    </div>
  );
}

function revokeHeldUrls(bucket) {
  bucket.current.forEach((url) => URL.revokeObjectURL(url));
  bucket.current = [];
}

export default function Chat({ creating = false }) {
  const { t, language } = useTranslation();
  const [rechargeOpen, setRechargeOpen] = useState(false);
  const [rechargeProfile, setRechargeProfile] = useState(() => readAccountProfile());
  const rechargeText = useAccountRechargeText(language);
  const openRecharge = useCallback(async () => {
    let profile = readAccountProfile();
    if (!profile?.username) {
      try {
        profile = await accountApi.profile();
      } catch {
        profile = readAccountProfile();
      }
    }
    setRechargeProfile(profile);
    setRechargeOpen(true);
  }, []);
  // Read before first paint; desktop and mobile remember their own last choice.
  const [investmentVisibility, setInvestmentVisibility] = useState(readInvestmentVisibility);
  const { id } = useParams();
  const focusIdRef = useRef(id);
  focusIdRef.current = id;
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const streamRef = useRef(null);
  const streamEndRef = useRef(null);
  const composerRef = useRef(null);
  const mentionPickerRef = useRef(null);
  const mentionPointerInsideRef = useRef(false);
  const fileRef = useRef(null);
  const pendingUrlsRef = useRef([]);
  const stickRef = useRef(true);
  const pinningToEndRef = useRef(false);
  const instantPinRef = useRef(true);
  const loadingOlderRef = useRef(false);
  const olderLoadedRef = useRef(false);
  const lastScrollTopRef = useRef(0);
  const pendingAnchorRef = useRef(null);
  const historyGenRef = useRef(0);
  const tailLoadsRef = useRef(null);
  if (!tailLoadsRef.current) tailLoadsRef.current = createRunPageCoordinator();
  const runsRef = useRef([]);
  const liveRef = useRef(null);
  const deferredRunRef = useRef(null);
  const sendGenRef = useRef(0);
  const sendLockRef = useRef(false);
  const approvalBusyRef = useRef(new Set());
  const sendBotRef = useRef(null);
  const pendingBotRef = useRef(null);
  const pendingEchoRef = useRef(null);
  const turnFaultRef = useRef(null);
  const failTurnRef = useRef(() => {});
  const retryingRef = useRef(false);
  const peerHandoffRef = useRef(false);
  const stopEpochRef = useRef(0);
  const turnAbortRef = useRef(new Set());
  const sendAcceptedRef = useRef(false);
  const [stoppedRuns, setStoppedRuns] = useState(emptyStoppedRuns);
  const stoppedRunsRef = useRef(stoppedRuns);
  stoppedRunsRef.current = stoppedRuns;
  const [holdPendingQuiet, setHoldPendingQuiet] = useState(false);
  const handledNotifyRun = useRef('');
  const fromEmptyRef = useRef('');
  const [fromEmpty, setFromEmpty] = useState(false);
  const [openedOnHistory, setOpenedOnHistory] = useState(false);
  const [overflowPin, setOverflowPin] = useState(false);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const [historySettled, setHistorySettled] = useState(false);
  const [bots, setBots] = useState([]);
  const [botsLoaded, setBotsLoaded] = useState(false);
  const [directoryError, setDirectoryError] = useState('');
  const deletedBotsRef = useRef(new Set());
  const createdBotsRef = useRef(new Map());
  const botsRequestRef = useRef(null);
  const botsFetchedAtRef = useRef(0);
  const [history, dispatchHistory] = useReducer(reduceRunHistory, {
    runs: [],
    hasMore: false,
    botId: null,
  });
  const runs = history.runs;
  const hasMore = history.hasMore;
  const [draft, setDraft] = useState('');
  const instrumentDetails = useInstrumentDetails();
  const registerInstrumentAsk = instrumentDetails?.registerAsk;
  const instrumentPrefillRequested = useRef(false);

  const [mentionCursor, setMentionCursor] = useState(0);
  const [mentionIndex, setMentionIndex] = useState(0);
  const [mentionDismissed, setMentionDismissed] = useState(false);
  const [attachments, setAttachments] = useState([]);
  const [localUrls, setLocalUrls] = useState({});
  const [gallery, setGallery] = useState(null);
  const [attachHint, setAttachHint] = useState('');
  const [error, setError] = useState('');
  const [loadError, setLoadError] = useState(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [turnFault, setTurnFault] = useState(null);
  const [pendingText, setPendingText] = useState('');
  const [pendingBundle, setPendingBundle] = useState(null);
  const [hiddenAsks, setHiddenAsks] = useState({});
  const [proposalState, setProposalState] = useState({});
  const [taskApprovalState, setTaskApprovalState] = useState({});
  const [toolApprovalState, setToolApprovalState] = useState({});
  const [toolApprovalBusy, setToolApprovalBusy] = useState({});
  const [readerView, setReaderView] = useState(null);
  const [microFocus, setMicroFocus] = useState(null);
  const [peerSelection, setPeerSelection] = useState(null);
  const peer = peerForFocus(peerSelection, id);
  const setPeer = useCallback((delivery) => {
    setPeerSelection(delivery ? { botId: focusIdRef.current, delivery } : null);
  }, []);
  const openBot = useCallback((botId) => {
    const next = String(botId || '').trim();
    if (!next) return;
    setPeer(null);
    if (String(id) === next) return;
    navigate(`/${next}`);
  }, [id, navigate]);
  const [live, setLive] = useState(null);
  liveRef.current = live;
  const [turnPlans, dispatchTurnPlans] = useReducer(reduceTurnPlans, id, emptyTurnPlans);
  const turnPlansRef = useRef(turnPlans);
  turnPlansRef.current = turnPlans;
  const turnControlLocks = useRef(new Set());
  const turnControlAttempts = useRef(new Map());
  const [executionOpen, setExecutionOpen] = useState(false);
  const executionAnchorRef = useRef(null);
  const [legacyStopping, setLegacyStopping] = useState(false);
  const legacyStopLocks = useRef(new Set());
  const [turnControlBusy, setTurnControlBusy] = useState(false);
  const [planConnectionHint, setPlanConnectionHint] = useState('');
  const [streamReconnect, setStreamReconnect] = useState(0);
  const reconnectTimer = useRef(null);
  const reconnectAttempts = useRef({ runId: 0, count: 0 });
  const { markFocused, subscribe } = useBotActivity();

  const loadBots = useCallback(() => {
    if (!botsRequestRef.current) {
      botsRequestRef.current = mybotsApi.list().then((data) => {
        const next = (data.bots || []).filter((item) => !deletedBotsRef.current.has(String(item.id)));
        // A directory request started before creation must not remove the new bot.
        for (const [key, created] of createdBotsRef.current) {
          if (next.some((item) => String(item.id) === key)) createdBotsRef.current.delete(key);
          else next.push(created);
        }
        setBots(next);
        setBotsLoaded(true);
        setDirectoryError('');
        botsFetchedAtRef.current = Date.now();
        return next;
      }).catch((err) => {
        setDirectoryError(err);
        throw err;
      }).finally(() => {
        botsRequestRef.current = null;
      });
    }
    return botsRequestRef.current;
  }, []);

  const addBot = useCallback((created) => {
    createdBotsRef.current.set(String(created.id), created);
    setBots((current) => [...current.filter((item) => String(item.id) !== String(created.id)), created]);
    setDraft('');
  }, []);
  const updateBot = useCallback((saved) => {
    const pending = createdBotsRef.current.get(String(saved.id));
    if (pending) createdBotsRef.current.set(String(saved.id), { ...pending, ...saved });
    setBots((current) => current.map((item) => (
      String(item.id) === String(saved.id) ? { ...item, ...saved } : item
    )));
  }, []);
  const removeBot = useCallback((botId) => {
    const key = String(botId);
    deletedBotsRef.current.add(key);
    createdBotsRef.current.delete(key);
    setBots((current) => current.filter((item) => String(item.id) !== key));
    forgetRunTail(key);
  }, []);
  const management = useOutlet({ bots, updateBot, removeBot, directoryError, retryDirectory: loadBots });


  const loadRuns = useCallback(async (botId, { signal } = {}) => {
    const viewGen = historyGenRef.current;
    return tailLoadsRef.current.run(`${botId}:${viewGen}`, async (loadSignal) => {
      const fetchGen = beginTailFetch(botId);
      const data = await mybotsApi.runs(botId, { limit: TAIL_LIMIT, signal: loadSignal });
      if (loadSignal.aborted) throw loadSignal.reason;
      const next = Array.isArray(data?.runs) ? data.runs : [];
      const more = Boolean(data?.has_more);
      const page = next.slice();
      if (!isCurrentTailFetch(botId, fetchGen)) {
        page.applied = false;
        return page;
      }
      writeRunTail(botId, { runs: next, hasMore: more });
      if (viewGen !== historyGenRef.current) {
        page.applied = false;
        return page;
      }
      dispatchHistory({
        type: 'latest',
        botId,
        runs: next,
        hasMore: more,
        preserveOlder: olderLoadedRef.current || loadingOlderRef.current,
      });
      page.applied = true;
      setLoadError((current) => current?.older ? current : null);
      return page;
    }, { signal });
  }, []);

  useEffect(() => {
    let cancelled = false;
    loadBots()
      .catch((err) => {
        if (!cancelled) {
          setDirectoryError(err);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [loadBots]);

  useEffect(() => {
    const revalidate = () => {
      if (document.visibilityState === 'hidden' || Date.now() - botsFetchedAtRef.current < 60000) return;
      // Revalidate on return without clearing the visible directory.
      loadBots().catch(() => {});
    };
    window.addEventListener('focus', revalidate);
    document.addEventListener('visibilitychange', revalidate);
    return () => {
      window.removeEventListener('focus', revalidate);
      document.removeEventListener('visibilitychange', revalidate);
    };
  }, [loadBots]);

  useEffect(() => {
    if (id || !botsLoaded || creating || !bots[0]) return;
    navigate(`/${bots[0].id}`, { replace: true });
  }, [id, botsLoaded, bots, creating, navigate]);

  useLayoutEffect(() => {
    if (!id) return undefined;
    // 先铺这个 bot 的尾页缓存，网络回来后再换成最新一页。
    historyGenRef.current += 1;
    // 进行中的发送、延迟挂流都属于上一只 bot。先作废，避免回来后写到这一只上。
    sendGenRef.current += 1;
    sendBotRef.current = null;
    pendingBotRef.current = null;
    deferredRunRef.current = null;
    fromEmptyRef.current = '';
    stickRef.current = true;
    pinningToEndRef.current = false;
    instantPinRef.current = true;
    setShowScrollToBottom(false);
    loadingOlderRef.current = false;
    olderLoadedRef.current = false;
    lastScrollTopRef.current = 0;
    pendingAnchorRef.current = null;
    const cached = readRunTail(id);
    dispatchHistory({
      type: 'reset',
      botId: id,
      runs: cached?.runs || [],
      hasMore: Boolean(cached?.hasMore),
    });
    setFromEmpty(false);
    setOverflowPin(false);
    setOpenedOnHistory(Boolean(cached?.runs?.length));
    setHistorySettled(Boolean(cached));
    setSending(false);
    setRetrying(false);
    retryingRef.current = false;
    sendLockRef.current = false;
    sendAcceptedRef.current = false;
    setHoldPendingQuiet(false);
    setTurnFault(null);
    setError('');
    setLoadError(null);
    setLive(null);
    dispatchTurnPlans({ type: 'reset', botId: id });
    setExecutionOpen(false);
    setLegacyStopping([...legacyStopLocks.current].some((key) => key.startsWith(String(id) + ':')));
    setTurnControlBusy(false);
    setPlanConnectionHint('');
    clearTimeout(reconnectTimer.current);
    setHiddenAsks({});
    setProposalState({});
    setPendingText('');
    setPendingBundle(null);
    revokeHeldUrls(pendingUrlsRef);
    setAttachments([]);
    setGallery(null);
    setAttachHint('');
    setDrawerOpen(false);
    setReaderView(null);
    setMicroFocus(null);
    setPeer(null);
    return undefined;
  }, [id]);

  useEffect(() => {
    if (!id) return undefined;
    let cancelled = false;
    const gen = historyGenRef.current;
    loadRuns(id).then((next) => {
      if (cancelled || gen !== historyGenRef.current) return;
      if (!Array.isArray(next) || !next.length) return;
      const sent = String(fromEmptyRef.current || '');
      const preexisting = next.some((run) => String(run.user_message || '') !== sent);
      if (!sent || preexisting) setOpenedOnHistory(true);
    }).catch((err) => {
      if (!cancelled && gen === historyGenRef.current) setLoadError({ error: err, older: false });
    }).finally(() => {
      if (!cancelled && gen === historyGenRef.current) setHistorySettled(true);
    });
    return () => {
      cancelled = true;
    };
  }, [id, loadRuns]);

  const bot = bots.find((item) => String(item.id) === String(id));
  useEffect(() => {
    if (!id || !bot?.enabled || management || !registerInstrumentAsk) return undefined;
    return registerInstrumentAsk((question) => {
      instrumentPrefillRequested.current = true;
      setDraft((current) => current.trim() ? `${current}\n\n${question}` : question);
      setInvestmentOpen(false);
    });
  }, [id, bot?.enabled, management, registerInstrumentAsk]);
  useEffect(() => {
    if (!instrumentPrefillRequested.current) return undefined;
    const frame = window.requestAnimationFrame(() => {
      instrumentPrefillRequested.current = false;
      resizeComposer(composerRef.current);
      composerRef.current?.focus({ preventScroll: true });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [draft]);
  // One source for bubbles, composer states, and readable link variants.
  const faceColor = bot ? resolveIcon(bot).color : '';
  const panels = usePanelSizes(investmentVisibility.desktop);
  const investmentMode = panels.compact ? 'mobile' : 'desktop';
  const investmentOpen = investmentVisibility[investmentMode];
  const setInvestmentOpen = useCallback((open) => {
    setInvestmentVisibility((current) => ({ ...current, [investmentMode]: open }));
    writeInvestmentVisibility(investmentMode, open);
  }, [investmentMode]);
  const shellStyle = {
    '--rail-w': `${panels.left}px`,
    '--investment-panel-w': `${panels.right}px`,
    ...(faceColor ? {
      '--user': faceColor,
      '--user-ink': inkOnColor(faceColor),
      '--bot-link-light': botLinkColor(faceColor),
      '--bot-link-dark': botLinkColor(faceColor, true),
    } : {}),
  };

  const faultForBot = turnFault && String(turnFault.botId || '') === String(id || '')
    ? turnFault
    : null;
  const faultOpen = faultStillOpen(faultForBot, runs);
  turnFaultRef.current = faultForBot;
  // 路由已经是 B 时，A 的历史 / live / 发送中都不能算 B 在忙，也不能拿去画「正在思考」。
  // 已经收口的 run 不再算在飞，发送可以恢复，也不会被轮询把思考行画回来。
  const view = focusedRunView({
    focusBotId: id,
    sending,
    sendingBotId: sendBotRef.current,
    historyBotId: history.botId,
    runs,
    live,
    stalledRunIds: [
      ...(faultOpen ? faultForBot.runIds : []),
      ...(stoppedRuns.ids || []),
    ],
  });
  const visibleRuns = view.runs;
  const durableLivePlan = view.live?.turnPlan ? planForRun({ id: view.live.runId, turn_plan: view.live.turnPlan }, turnPlans, id) : null;
  const scopedLive = view.live;
  const planRuns = scopedLive?.runId && !visibleRuns.some((run) => Number(run.id) === Number(scopedLive.runId))
    ? [...visibleRuns, { id: scopedLive.runId, status: scopedLive.status || (scopedLive.done ? 'succeeded' : 'running'), turn_plan: scopedLive.turnPlan }]
    : visibleRuns;
  const executionTurns = planRuns.map((run) => ({ run, plan: planForRun(run, turnPlans, id) }));
  // A queued V2 plan must never hide an older executing V1 run during rollout.
  const foregroundExecution = currentExecutionTurn(executionTurns);
  const currentTurnPlan = foregroundExecution?.plan && !isTurnPlanTerminal(foregroundExecution.plan)
    ? foregroundExecution.plan : null;
  const overlayLive = suppressLiveForStop(
    suppressLiveForFault(scopedLive, faultForBot, visibleRuns),
    stoppedRuns,
  );
  const streamOpen = Boolean(overlayLive);
  const focusReply = focusedBotReply({
    runs: visibleRuns,
    liveAnswer: overlayLive?.answer,
    liveDone: Boolean(overlayLive?.done),
  });
  const railBots = focusReply
    ? bots.map((item) => (
      String(item.id) === String(id) ? { ...item, latest_reply: focusReply } : item
    ))
    : bots;
  const running = view.running;
  const working = view.working;
  runsRef.current = visibleRuns;
  const pendingHere = pendingBotRef.current != null
    && String(pendingBotRef.current) === String(id || '');
  const presentedRuns = presentRunsForFault(
    presentRunsForStop(visibleRuns, stoppedRuns),
    faultOpen ? faultForBot : null,
  );
  const items = withTaskApprovalState(
    withProposalState(applyPendingChoice(threadItems(presentedRuns.map((run) => ({ ...run, progress_notes: [] })), { withRunId: true }), pendingText), proposalState),
    taskApprovalState,
  );
  const pendingImages = pendingBundle?.images || [];
  const pendingFiles = pendingBundle?.files || [];
  const pendingActive = Boolean(pendingText) || pendingImages.length > 0 || pendingFiles.length > 0;
  pendingEchoRef.current = pendingActive ? {
    text: pendingBundle?.text ?? pendingText,
    images: pendingImages,
    files: pendingFiles,
  } : null;
  const pendingEchoed = runsEchoPending(visibleRuns, {
    text: pendingBundle?.text || pendingText,
    images: pendingImages,
    files: pendingFiles,
  });
  const showPending = pendingHere && pendingActive && !pendingEchoed && !faultOpen;
  const showPendingStatus = showPending && !holdPendingQuiet;
  const baseItems = showPending
    ? [...items, {
      role: 'user',
      text: pendingBundle?.text ?? pendingText,
      images: pendingImages,
      files: pendingFiles,
    }, ...(showPendingStatus ? [{ role: 'status', text: '正在思考' }] : [])]
    : items;
  const rawDisplayItems = ensureTurnFaultRow(
    withTaskApprovalState(
      applyLiveOverlay(baseItems, overlayLive, presentedRuns),
      taskApprovalState,
    ),
    faultOpen ? faultForBot : null,
    visibleRuns,
  );
  // Execution is a separate projection, never appended to conversational text.
  const displayItems = rawDisplayItems.filter((item) => item.role !== 'status' && item.role !== 'turn_plan');
  const turnInFlight = composerShowsStop({
    running,
    liveBusy: view.liveBusy,
    pending: showPendingStatus,
    retrying,
  });
  const showStop = turnInFlight && !currentTurnPlan && !isTurnPlanTerminal(durableLivePlan);
  const pinThreadEnd = shouldPinThreadEnd({
    itemCount: displayItems.length,
    fromEmpty,
    hadHistory: openedOnHistory,
    overflows: overflowPin,
  });
  const suggestion = activeFollowUp(displayItems);
  const placeholder = composerPlaceholder({ botName: bot?.name, suggestion });
  const canSend = composerCanSend({
    draft,
    suggestion,
    hasBot: Boolean(bot),
    sending: sending || retrying,
    inFlight: currentTurnPlan ? false : turnInFlight,
    enabled: Boolean(bot?.enabled),
    attachments,
  });

  failTurnRef.current = (message, { reconnectExhausted = false } = {}) => {
    const knownPlan = liveRef.current?.turnPlan || turnPlansRef.current?.byRun?.[liveRef.current?.runId]
      || activeTurnPlan(runsRef.current, turnPlansRef.current, focusIdRef.current);
    if (knownPlan && !isTurnPlanTerminal(knownPlan) && !reconnectExhausted) {
      setPlanConnectionHint(language === 'en' ? 'Connection interrupted. The task is still running on the server.' : '连接已中断，后台任务未停止，正在恢复连接。');
      return;
    }
    const raw = String(message || '').trim();
    const text = !raw || isRecoverableStreamError(raw) ? NETWORK_UNSTABLE : raw;
    const ids = inFlightRunIds(runsRef.current);
    const liveId = Number(liveRef.current?.runId || 0);
    if (liveId && !ids.includes(liveId)) ids.push(liveId);
    setTurnFault({
      botId: String(focusIdRef.current || ''),
      runIds: ids,
      message: text,
      echo: pendingEchoRef.current,
    });
    setError('');
    setPendingText('');
    setPendingBundle(null);
    pendingBotRef.current = null;
    setLive((prev) => {
      if (!prev) return prev;
      if (!ids.length || ids.includes(Number(prev.runId))) return null;
      return prev;
    });
  };

  useEffect(() => {
    for (const run of visibleRuns) {
      if (run.turn_plan) dispatchTurnPlans({ type: 'snapshot', botId: id, runId: run.id, plan: run.turn_plan });
    }
  }, [visibleRuns, id]);

  useEffect(() => {
    if (!id || !currentTurnPlan || !['planning', 'running', 'finalizing'].includes(currentTurnPlan.phase)) return;
    if (scopedLive) {
      if (scopedLive.done && Number(scopedLive.runId) === Number(currentTurnPlan.run_id) && ['paused', 'waiting_user'].includes(scopedLive.status)) {
        setLive((prev) => prev && Number(prev.runId) === Number(currentTurnPlan.run_id)
          ? reduceStreamEvent(prev, { kind: 'turn_plan', plan: currentTurnPlan }) : prev);
      }
      return;
    }
    setLive(reduceStreamEvent(emptyLive(currentTurnPlan.run_id, id), { kind: 'turn_plan', plan: currentTurnPlan }));
  }, [id, currentTurnPlan?.run_id, currentTurnPlan?.phase, scopedLive?.runId, scopedLive?.done]);

  useEffect(() => {
    if (!currentTurnPlan) setPlanConnectionHint('');
  }, [currentTurnPlan?.run_id]);

  useEffect(() => {
    const reconnect = () => { clearTimeout(reconnectTimer.current); setStreamReconnect((value) => value + 1); };
    window.addEventListener('online', reconnect);
    return () => { window.removeEventListener('online', reconnect); clearTimeout(reconnectTimer.current); };
  }, []);

  useEffect(() => {
    if (!faultForBot || faultStillOpen(faultForBot, visibleRuns)) return;
    setTurnFault(null);
  }, [faultForBot, visibleRuns]);

  useEffect(() => {
    if (!pendingHere || !pendingActive || !pendingEchoed) return;
    revokeHeldUrls(pendingUrlsRef);
    setPendingText('');
    setPendingBundle(null);
    pendingBotRef.current = null;
    setHoldPendingQuiet(false);
  }, [pendingHere, pendingActive, pendingEchoed]);

  useEffect(() => {
    const created = [];
    const next = {};
    for (const item of attachments) {
      if (!isImageFile(item.file)) continue;
      try {
        const src = openBlobPreviewUrl(item.file);
        created.push(src);
        next[item.key] = src;
      } catch {
        next[item.key] = '';
      }
    }
    setLocalUrls(next);
    return () => {
      created.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [attachments]);

  useEffect(() => {
    setStoppedRuns((prev) => {
      const next = pruneStoppedRuns(prev, runs);
      if (next !== prev) stoppedRunsRef.current = next;
      return next;
    });
  }, [runs]);

  useEffect(() => {
    if (!id || !running) return undefined;
    const timer = setInterval(() => {
      loadRuns(id).catch(() => {});
    }, 1000);
    return () => clearInterval(timer);
  }, [id, running, loadRuns]);

  // 本地流自己有空闲超时（心跳也算）。这里只守没有流的在飞回合：历史请求 45s 没回来就收口。
  useEffect(() => {
    if (!id || faultOpen || !turnInFlight || view.liveBusy) return undefined;
    const timer = setTimeout(() => {
      failTurnRef.current(NETWORK_UNSTABLE);
    }, STREAM_IDLE_MS);
    return () => clearTimeout(timer);
  }, [id, faultOpen, turnInFlight, view.liveBusy, runs, pendingText]);

  const buildingIds = buildingProposalIds(proposalState);
  useEffect(() => {
    if (!buildingIds.length) return undefined;
    let cancelled = false;
    const refresh = () => {
      automationsApi.list()
        .then((list) => {
          if (cancelled || !Array.isArray(list)) return;
          setProposalState((prev) => {
            let changed = false;
            const next = { ...prev };
            Object.entries(prev).forEach(([key, saved]) => {
              if (String(saved?.status || '').toLowerCase() !== 'building') return;
              const row = list.find((item) => Number(item.id) === Number(saved.id));
              if (!row || String(row.status || '').toLowerCase() === 'building') return;
              next[key] = {
                ...saved,
                status: row.status,
                rejected_reason: row.rejected_reason || '',
              };
              changed = true;
            });
            return changed ? next : prev;
          });
        })
        .catch(() => {});
    };
    refresh();
    const timer = setInterval(refresh, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [buildingIds.join(',')]);

  const liveRunId = scopedLive?.runId || 0;
  const liveBotId = scopedLive?.botId ?? null;
  const liveDone = Boolean(scopedLive?.done);
  const liveRun = visibleRuns.find((run) => Number(run?.id) === Number(liveRunId)) || null;
  const peerHandoff = isPeerHandoff(scopedLive, liveRun);
  peerHandoffRef.current = peerHandoff;

  useEffect(() => {
    if (!peerHandoff) return;
    setError((prev) => (isRecoverableStreamError(prev) ? '' : prev));
  }, [peerHandoff]);

  useEffect(() => {
    if (!liveRunId || !liveRun || !peerHandoff) return;
    const status = String(liveRun.status || '');
    if (status !== 'running' && status !== 'queued') {
      setLive((prev) => (
        prev && Number(prev.runId) === Number(liveRunId) && String(prev.botId || '') === String(id || '')
          ? null
          : prev
      ));
      return;
    }
    if (isHandoffExecution(scopedLive?.execution)) return;
    setLive((prev) => {
      if (!prev || Number(prev.runId) !== Number(liveRunId)) return prev;
      if (String(prev.botId || '') !== String(id || '')) return prev;
      if (isHandoffExecution(prev.execution)) return prev;
      // peer 投递优先；历史专家卡仍可能是 expert。
      return { ...prev, execution: liveRun.delivery ? 'peer' : 'expert' };
    });
  }, [peerHandoff, scopedLive, liveRun, liveRunId, id]);

  useLayoutEffect(() => {
    deferredRunRef.current = null;
    markFocused(id || null);
  }, [id, markFocused]);

  // 迟到的 setLive 如果还带着上一只 bot，在画和开流之前丢掉。token 增量不改 botId，不进这里。
  useLayoutEffect(() => {
    if (live && !liveForFocus(live, id)) setLive(null);
  }, [id, live?.botId]);

  useEffect(() => subscribe((event) => {
    const focusId = focusIdRef.current;
    if (!focusId) return;
    if (event?.kind === 'run_finished') {
      if (String(event.bot_id) === String(focusId)) loadRuns(focusId).catch(() => {});
      return;
    }
    const plan = planRunStartedFollow({
      focusBotId: focusId,
      event,
      live: liveForFocus(liveRef.current, focusId),
      knownRunIds: runsRef.current.map((run) => run.id),
    });
    if (!plan.runId || String(event?.bot_id) !== String(focusId)) return;
    if (isStoppedRun(stoppedRunsRef.current, plan.runId)) return;
    if (plan.insert) {
      dispatchHistory({
        type: 'upsert',
        botId: focusId,
        run: optimisticRunFromStarted(event),
      });
    }
    if (plan.defer) deferredRunRef.current = { botId: String(focusId), runId: plan.runId };
    if (plan.follow) {
      deferredRunRef.current = null;
      setLive(emptyLive(plan.runId, focusId));
    }
    loadRuns(focusId).catch(() => {});
  }), [loadRuns, subscribe]);

  const notifyRunId = searchParams.get('run');
  useEffect(() => {
    const runId = String(notifyRunId || '');
    if (!/^[1-9]\d*$/.test(runId)) return;
    const token = `${id || ''}:${runId}`;
    if (handledNotifyRun.current === token) return;
    if (!runs.some((run) => String(run.id) === runId)) return;
    handledNotifyRun.current = token;
    streamEndRef.current?.scrollIntoView({ block: 'end' });
    const next = new URLSearchParams(searchParams);
    next.delete('run');
    setSearchParams(next, { replace: true });
  }, [notifyRunId, runs, id, searchParams, setSearchParams]);

  useEffect(() => {
    const plan = planDeferredFollow({
      deferred: deferredRunRef.current,
      focusBotId: id,
      live: liveForFocus(live, id),
    });
    if (!plan.drop && !plan.attach) return;
    if (isStoppedRun(stoppedRunsRef.current, plan.runId)) {
      deferredRunRef.current = null;
      return;
    }
    deferredRunRef.current = null;
    if (plan.attach) setLive(emptyLive(plan.runId, plan.botId));
  }, [live, id]);

  useEffect(() => {
    if (!streamOpen || !shouldOpenRunStream({
      botId: id,
      runId: liveRunId,
      runBotId: liveBotId,
      done: liveDone,
      expert: peerHandoff,
    })) {
      return undefined;
    }
    const openedBot = String(id);
    const controller = new AbortController();
    const releaseAbort = bindTurnAbort(controller);
    let expertMeta = false;
    let sawDone = false;
    let cancelled = false;
    if (reconnectAttempts.current.runId !== Number(liveRunId)) reconnectAttempts.current = { runId: Number(liveRunId), count: 0 };
    const finishSettled = (status) => {
      setPlanConnectionHint('');
      reconnectAttempts.current = { runId: Number(liveRunId), count: 0 };
      setLive((prev) => (prev && Number(prev.runId) === Number(liveRunId) && String(prev.botId) === openedBot && !prev.done
        ? reduceStreamEvent(prev, { kind: 'done', status: String(status || '') })
        : prev));
      loadRuns(openedBot).catch(() => {});
    };
    const settledStatus = (plan, run) => String(run?.status || plan?.outcome || plan?.phase || '');
    const reconnect = () => {
      if (cancelled || String(focusIdRef.current) !== openedBot) return true;
      const known = turnPlansRef.current?.byRun?.[liveRunId] || liveRef.current?.turnPlan;
      const run = runsRef.current.find((item) => Number(item?.id) === Number(liveRunId));
      const next = planStreamReconnect({ plan: known, run, attempts: reconnectAttempts.current.count });
      if (next === 'fail') return false;
      if (next === 'finish') {
        finishSettled(settledStatus(known, run));
        return true;
      }
      if (next === 'give_up') {
        setPlanConnectionHint('');
        reconnectAttempts.current = { runId: Number(liveRunId), count: 0 };
        failTurnRef.current(NETWORK_UNSTABLE, { reconnectExhausted: true });
        return true;
      }
      reconnectAttempts.current = { runId: Number(liveRunId), count: reconnectAttempts.current.count + 1 };
      setPlanConnectionHint(language === 'en' ? 'Connection interrupted. Reconnecting; the server task was not stopped.' : '连接已中断，后台任务未停止，正在恢复连接。');
      clearTimeout(reconnectTimer.current);
      reconnectTimer.current = setTimeout(() => setStreamReconnect((value) => value + 1), 3000);
      return true;
    };
    const open = async () => {
      // Restore the durable plan before resubscribing. This GET cursor never
      // advances the answer SSE cursor or drops partially received text.
      try {
        const restored = await mybotsApi.runPlan(openedBot, liveRunId, { signal: controller.signal });
        if (!cancelled && String(focusIdRef.current) === openedBot && restored?.plan) {
          dispatchTurnPlans({ type: 'snapshot', botId: openedBot, runId: liveRunId, plan: restored.plan });
          setLive((prev) => prev && Number(prev.runId) === Number(liveRunId) && String(prev.botId) === openedBot
            ? reduceStreamEvent(prev, { kind: 'turn_plan', plan: restored.plan }) : prev);
          if (restored.run) dispatchHistory({ type: 'upsert', botId: openedBot, run: restored.run });
          if (planStreamReconnect({ plan: restored.plan, run: restored.run }) === 'finish') {
            finishSettled(settledStatus(restored.plan, restored.run));
            return 'settled';
          }
        }
      } catch (err) {
        if (controller.signal.aborted || cancelled) return;
        if (err.status !== 404 && err.status !== 405 && !isRecoverableNetworkFailure(err)) throw err;
      }
      if (controller.signal.aborted || cancelled) return;
      return mybotsApi.stream(openedBot, liveRunId, {
      signal: controller.signal,
      idleMs: STREAM_IDLE_MS,
      after: Number(liveRef.current?.runId) === Number(liveRunId) ? liveRef.current?.lastSeq || 0 : 0,
      onEvent: (event) => {
        if (cancelled || String(focusIdRef.current) !== openedBot) return;
        if (isStoppedRun(stoppedRunsRef.current, liveRunId)) return;
        if (event?.kind === 'done') sawDone = true;
        // Every connection replays the plan snapshot; only answer-cursor progress proves recovery.
        if (event?.kind !== 'turn_plan') reconnectAttempts.current = { runId: Number(liveRunId), count: 0 };
        setPlanConnectionHint('');
        if (event?.kind === 'turn_plan') dispatchTurnPlans({ type: 'snapshot', botId: openedBot, runId: liveRunId, plan: event.plan });
        const handoffEvent = event?.kind === 'meta'
          && isHandoffExecution(event.execution);
        if (handoffEvent) expertMeta = true;
        setLive((prev) => reduceStreamEvent(
          prev && Number(prev.runId) === Number(liveRunId) && String(prev.botId) === openedBot
            ? prev
            : emptyLive(liveRunId, openedBot),
          event,
        ));
        // peer/历史专家卡只发 meta + 终态 done，阶段气泡走轮询。主动断开不能当成弱网失败。
        if (handoffEvent) controller.abort();
      },
      });
    };
    open().then((outcome) => {
      if (cancelled || String(focusIdRef.current) !== openedBot || outcome === 'settled') return;
      if (shouldFailOpenTurn({
        sawDone,
        aborted: controller.signal.aborted,
        expert: expertMeta || peerHandoffRef.current,
        closed: true,
      })) {
        if (!reconnect()) failTurnRef.current(NETWORK_UNSTABLE);
      }
    }).catch((err) => {
      if (cancelled || String(focusIdRef.current) !== openedBot) return;
      if ([401, 403, 404].includes(err?.status)) { setError(err); return; }
      const stalled = isRecoverableNetworkFailure(err);
      const message = streamFailureMessage(err, {
        aborted: controller.signal.aborted && !stalled,
        expert: expertMeta || peerHandoffRef.current,
      });
      // V2只恢复传输，不取消后台工作；legacy仍展示显式重试入口。
      if (message && !reconnect()) failTurnRef.current(message);
    });
    return () => {
      cancelled = true;
      releaseAbort();
      controller.abort();
      clearTimeout(reconnectTimer.current);
    };
  }, [id, liveRunId, liveBotId, liveDone, peerHandoff, streamOpen, streamReconnect]);
  useEffect(() => {
    if (!id || !liveDone || !liveRunId) return undefined;
    loadRuns(id).catch(() => {});
    return undefined;
  }, [id, liveDone, liveRunId, loadRuns]);

  // The SSE may never deliver `done` (dropped or stale stream). A terminal
  // history row or plan is authoritative and must release the composer.
  const liveSettled = Boolean(scopedLive && !liveDone
    && liveRunSettled({ live: scopedLive, runs: visibleRuns, plan: durableLivePlan }));
  useEffect(() => {
    if (!liveSettled || !liveRunId) return;
    const run = visibleRuns.find((item) => Number(item?.id) === Number(liveRunId));
    const status = String(run?.status || durableLivePlan?.outcome || durableLivePlan?.phase || '');
    const openedBot = String(id || '');
    setPlanConnectionHint('');
    setLive((prev) => (prev && Number(prev.runId) === Number(liveRunId) && String(prev.botId) === openedBot && !prev.done
      ? reduceStreamEvent(prev, { kind: 'done', status })
      : prev));
  }, [id, liveSettled, liveRunId]);

  // 流结束只说明 SSE 收齐了。历史行还是 running、或这次 tail 被更新的请求作废时，
  // 不能撤直播气泡，否则会闪回「正在思考」和更早的回复。
  useEffect(() => {
    if (!liveDone || !liveRunId) return;
    const run = visibleRuns.find((item) => Number(item?.id) === Number(liveRunId));
    if (!historyHoldsLiveAnswer(run)) return;
    const openedBot = String(id || '');
    setLive((prev) => (
      prev && Number(prev.runId) === Number(liveRunId) && String(prev.botId) === openedBot
        ? null
        : prev
    ));
  }, [id, liveDone, liveRunId, visibleRuns]);

  useLayoutEffect(() => {
    if (!fromEmpty || overflowPin) return;
    const node = streamRef.current;
    if (!node) return;
    if (node.scrollHeight - node.clientHeight > 1) setOverflowPin(true);
  }, [fromEmpty, overflowPin, displayItems.length, scopedLive?.answer, pendingText, id]);

  useLayoutEffect(() => {
    const anchor = pendingAnchorRef.current;
    const node = streamRef.current;
    if (!anchor || !node || anchor.gen !== historyGenRef.current) return;
    pendingAnchorRef.current = null;
    const top = scrollAnchorAfterPrepend({
      scrollHeight: node.scrollHeight,
      previousHeight: anchor.height,
      previousTop: anchor.top,
    });
    node.scrollTop = top;
    lastScrollTopRef.current = top;
  }, [runs]);

  useLayoutEffect(() => {
    if (String(history.botId || '') !== String(id || '')) return;
    if (!stickRef.current || !pinThreadEnd) return;
    const reduceMotion = typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const behavior = reduceMotion || instantPinRef.current || displayItems.length <= 2 ? 'auto' : 'smooth';
    instantPinRef.current = false;
    // 平滑贴底会在到达阈值前连续触发 scroll。这段保持 stick，避免流式输出把自己取消。
    pinningToEndRef.current = behavior === 'smooth';
    setShowScrollToBottom(false);
    streamEndRef.current?.scrollIntoView({ behavior });
  }, [
    displayItems.length,
    scopedLive?.answer,
    scopedLive?.steps?.length,
    pendingText,
    running,
    sending,
    pinThreadEnd,
    history.botId,
    id,
  ]);

  useEffect(() => {
    if (!readerView && !peer) return undefined;
    function onKey(event) {
      if (event.key !== 'Escape' || event.defaultPrevented || instrumentDetails?.detailOpen) return;
      if (readerView) setReaderView(null);
      else setPeer(null);
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [readerView, peer, instrumentDetails?.detailOpen]);

  async function loadOlder(node) {
    if (!id || loadingOlderRef.current || !hasMore) return;
    const oldest = runsRef.current[0]?.id;
    if (oldest == null) return;
    const gen = historyGenRef.current;
    const snapshot = {
      height: node.scrollHeight,
      top: node.scrollTop,
      gen,
    };
    loadingOlderRef.current = true;
    try {
      const data = await mybotsApi.runs(id, { limit: TAIL_LIMIT, beforeId: oldest });
      if (gen !== historyGenRef.current) return;
      const older = Array.isArray(data?.runs) ? data.runs : [];
      if (older.length) {
        olderLoadedRef.current = true;
        pendingAnchorRef.current = snapshot;
      }
      dispatchHistory({
        type: 'older',
        botId: id,
        runs: older,
        hasMore: Boolean(data?.has_more),
      });
      setLoadError((current) => current?.older ? null : current);
    } catch (err) {
      if (gen !== historyGenRef.current) return;
      pendingAnchorRef.current = null;
      setLoadError({ error: err, older: true });
    } finally {
      if (gen === historyGenRef.current) loadingOlderRef.current = false;
    }
  }

  function applyStreamStick(node, { forceStick = false } = {}) {
    const metrics = {
      scrollTop: node.scrollTop,
      clientHeight: node.clientHeight,
      scrollHeight: node.scrollHeight,
    };
    const near = isStreamNearBottom(metrics);
    stickRef.current = forceStick || near;
    const show = forceStick ? false : shouldShowScrollToBottom(metrics);
    setShowScrollToBottom((prev) => (prev === show ? prev : show));
    return near;
  }

  function onChatMainWheel(event) {
    if (peer || management) return;
    const stream = streamRef.current;
    if (!stream || stream.hidden) return;
    relayWheelToScrollTarget(event, stream, event.currentTarget);
  }

  function onStreamScroll(event) {
    const node = event.currentTarget;
    const top = node.scrollTop;
    const previous = lastScrollTopRef.current;
    lastScrollTopRef.current = top;
    // 向上滚是用户离开底部；平滑贴底自己只会把 scrollTop 往下推。
    if (pinningToEndRef.current && top < previous - 1) pinningToEndRef.current = false;
    const pinning = pinningToEndRef.current;
    const near = applyStreamStick(node, { forceStick: pinning });
    if (pinning && near) pinningToEndRef.current = false;
    if (shouldRequestOlderPage({
      scrollTop: top,
      previousTop: previous,
      hasMore,
      loading: loadingOlderRef.current,
    })) {
      loadOlder(node);
    }
  }

  function releaseStreamPin() {
    if (!pinningToEndRef.current) return;
    const node = streamRef.current;
    if (node) node.scrollTop = node.scrollTop;
    pinningToEndRef.current = false;
    if (!node) return;
    lastScrollTopRef.current = node.scrollTop;
    applyStreamStick(node);
  }

  function jumpToLatest() {
    const node = streamRef.current;
    pinningToEndRef.current = false;
    if (!node) return;
    node.scrollTop = node.scrollHeight;
    lastScrollTopRef.current = node.scrollTop;
    applyStreamStick(node);
  }

  useEffect(() => {
    const node = streamRef.current;
    if (!node || typeof ResizeObserver !== 'function') return undefined;
    let width = node.clientWidth;
    let height = node.clientHeight;
    // 窗口变高变矮不会走 scroll。贴底时继续钉在最新一条；已经往上翻了就只更新按钮。
    const observer = new ResizeObserver(() => {
      const nextWidth = node.clientWidth;
      const nextHeight = node.clientHeight;
      if (nextWidth === width && nextHeight === height) return;
      width = nextWidth;
      height = nextHeight;
      if (stickRef.current) {
        pinningToEndRef.current = false;
        node.scrollTop = node.scrollHeight;
        lastScrollTopRef.current = node.scrollTop;
        setShowScrollToBottom(false);
        return;
      }
      applyStreamStick(node);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [id]);

  async function decideTaskApproval(card, action) {
    const approvalId = Number(card?.approval_id);
    if (!Number.isInteger(approvalId) || approvalId <= 0 || !id || sending) return;
    if (approvalBusyRef.current.has(approvalId)) return;
    approvalBusyRef.current.add(approvalId);
    const label = action === 'cancel' ? '取消' : '确认';
    const gen = ++sendGenRef.current;
    sendBotRef.current = id == null ? null : String(id);
    setSending(true);
    setError('');
    stickRef.current = true;
    setTaskApprovalState((prev) => ({
      ...prev,
      [approvalId]: { choice: label, status: 'submitting' },
    }));
    try {
      if (action === 'cancel') await mybotsApi.cancelTaskApproval(id, approvalId);
      else await mybotsApi.confirmTaskApproval(id, approvalId);
      if (gen !== sendGenRef.current) return;
      setTaskApprovalState((prev) => ({
        ...prev,
        [approvalId]: {
          choice: label,
          status: action === 'cancel' ? 'rejected' : 'consumed',
        },
      }));
      await loadRuns(id);
    } catch (err) {
      if (gen !== sendGenRef.current) return;
      setError(err);
      setTaskApprovalState((prev) => {
        const next = { ...prev };
        delete next[approvalId];
        return next;
      });
    } finally {
      approvalBusyRef.current.delete(approvalId);
      if (gen !== sendGenRef.current) return;
      setSending(false);
      sendBotRef.current = null;
    }
  }

  // Per-card busy state: deciding one card never blocks the composer or other reads.
  async function decideToolApproval(card, action, remember) {
    const approvalId = Number(card?.approval_id);
    const botId = String(id || '');
    if (!Number.isInteger(approvalId) || approvalId <= 0 || !botId || toolApprovalBusy[approvalId]) return;
    setToolApprovalBusy((prev) => ({ ...prev, [approvalId]: true }));
    setError('');
    try {
      const decide = action === 'reject' ? mybotsApi.rejectToolApproval : mybotsApi.approveToolApproval;
      const response = await decide(botId, approvalId, { remember });
      if (String(focusIdRef.current) !== botId) return;
      const decided = normalizeToolApproval(response?.approval);
      if (decided) setToolApprovalState((prev) => ({ ...prev, [approvalId]: decided }));
      if (response?.plan && card.run_id) {
        dispatchTurnPlans({ type: 'snapshot', botId, runId: card.run_id, plan: response.plan });
      }
      if (response?.resumed) setStreamReconnect((value) => value + 1);
      loadRuns(botId).catch(() => {});
    } catch (err) {
      if (String(focusIdRef.current) !== botId) return;
      setError(err);
      if (err?.status === 409) loadRuns(botId).catch(() => {});
    } finally {
      setToolApprovalBusy((prev) => {
        const next = { ...prev };
        delete next[approvalId];
        return next;
      });
    }
  }

  async function decideProposal(item, action) {
    const label = action === 'cancel' ? '取消' : '确认';
    const key = proposalKey(item);
    if (!item?.proposal || sending) return;
    const gen = ++sendGenRef.current;
    sendBotRef.current = id == null ? null : String(id);
    setSending(true);
    setError('');
    stickRef.current = true;
    setProposalState((prev) => ({
      ...prev,
      [key]: { id: item.proposal.id, choice: label, status: 'pending' },
    }));
    try {
      let taskId = item.proposal.id;
      if (taskId == null) {
        const created = await automationsApi.create(proposalCreatePayload(item.proposal, id));
        taskId = created?.id;
      }
      if (taskId == null) throw new Error(t('chat.missingTaskId'));
      const row = action === 'cancel'
        ? await automationsApi.reject(taskId)
        : await automationsApi.approve(taskId);
      if (gen !== sendGenRef.current) return;
      setProposalState((prev) => ({
        ...prev,
        [key]: {
          id: taskId,
          choice: label,
          status: row?.status || (action === 'cancel' ? 'rejected' : 'building'),
          rejected_reason: row?.rejected_reason || '',
        },
      }));
    } catch (err) {
      if (gen !== sendGenRef.current) return;
      setError(err);
      setProposalState((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
    } finally {
      if (gen !== sendGenRef.current) return;
      setSending(false);
      sendBotRef.current = null;
    }
  }

  function bindTurnAbort(controller) {
    turnAbortRef.current.add(controller);
    return () => {
      turnAbortRef.current.delete(controller);
    };
  }

  function noteStopped(runIds, answerById) {
    const next = rememberStoppedRuns(stoppedRunsRef.current, runIds, answerById);
    stoppedRunsRef.current = next;
    setStoppedRuns(next);
  }

  async function controlTurn(plan, action, text = '') {
    const botId = String(plan?.bot_id || '');
    if (!plan?.run_id || botId !== String(focusIdRef.current)) throw new Error('当前回合已切换，请刷新后重试');
    const lock = `${botId}:${plan.run_id}`;
    if (turnControlLocks.current.has(lock)) throw new Error('正在确认上一项操作，请稍候');
    const attemptKey = JSON.stringify([lock, action, String(text || '').trim()]);
    let body = turnControlAttempts.current.get(attemptKey);
    if (!body) {
      body = turnControlRequest(action, plan, text, createMessageAttempt().clientRequestId);
      turnControlAttempts.current.set(attemptKey, body);
    }
    turnControlLocks.current.add(lock);
    setTurnControlBusy(true);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(networkStallError()), SEND_TIMEOUT_MS);
    try {
      const response = await mybotsApi.controlRun(botId, plan.run_id, body, { signal: controller.signal });
      confirmedTurnControlPlan(response, plan);
      turnControlAttempts.current.delete(attemptKey);
      if (String(focusIdRef.current) !== botId) return;
      if (response?.plan) {
        dispatchTurnPlans({ type: 'snapshot', botId, runId: plan.run_id, plan: response.plan });
        setLive((prev) => prev && Number(prev.runId) === Number(plan.run_id) && String(prev.botId) === botId
          ? reduceStreamEvent(prev, { kind: 'turn_plan', plan: response.plan }) : prev);
      }
      if (response?.run) dispatchHistory({ type: 'upsert', botId, run: response.run });
      setPlanConnectionHint('');
      if (action === 'resume') setStreamReconnect((value) => value + 1);
      loadRuns(botId).catch(() => {});
    } catch (err) {
      const unknown = turnControlOutcomeUnknown(err) || isRecoverableNetworkFailure(err);
      if (!unknown) turnControlAttempts.current.delete(attemptKey);
      if (String(focusIdRef.current) === botId && err?.status === 409) {
        const latest = err.detail?.plan || err.data?.plan;
        if (latest) dispatchTurnPlans({ type: 'snapshot', botId, runId: plan.run_id, plan: latest });
        throw new Error(language === 'en' ? 'The plan changed. Latest state loaded; review and retry.' : '计划已更新，已同步最新状态，请确认后重试。');
      }
      if (unknown) throw new Error(language === 'en' ? 'Action not confirmed. Do not assume the task stopped; retry to check.' : '操作结果尚未确认，不能视为已停止；请重试核对。');
      throw err;
    } finally {
      clearTimeout(timer);
      turnControlLocks.current.delete(lock);
      if (String(focusIdRef.current) === botId) setTurnControlBusy(turnControlLocks.current.size > 0);
    }
  }

  async function stopTurn(requestedRunId = null) {
    if (currentTurnPlan && (requestedRunId == null || Number(requestedRunId) === Number(currentTurnPlan.run_id))) {
      await controlTurn(currentTurnPlan, 'cancel');
      return;
    }
    if (!turnInFlight) return;
    const botId = String(focusIdRef.current || '');
    const live = liveForFocus(liveRef.current, botId);
    const candidates = requestedRunId == null ? runsRef.current : runsRef.current.filter((run) => Number(run.id) === Number(requestedRunId));
    const targetLive = requestedRunId == null || Number(live?.runId) === Number(requestedRunId) ? live : null;
    const target = legacyCancelTarget(candidates, targetLive);
    if (!target) throw new Error(language === 'en' ? 'The submitted task is not confirmed yet. Retry Stop shortly; it has not been cancelled.' : '任务提交尚未确认，请稍后重试停止；当前不能视为已取消。');
    const lock = botId + ':' + target.id;
    if (legacyStopLocks.current.has(lock)) return;
    const viewGen = historyGenRef.current;
    const sendGen = sendGenRef.current;
    const ownsView = () => String(focusIdRef.current) === botId && historyGenRef.current === viewGen && sendGenRef.current === sendGen;
    legacyStopLocks.current.add(lock);
    setLegacyStopping(true);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(networkStallError()), SEND_TIMEOUT_MS);
    try {
      const response = await mybotsApi.cancelRun(botId, target.id, { signal: controller.signal });
      const confirmed = confirmedLegacyCancellation(response, { botId, runId: target.id });
      if (!ownsView()) return;
      const run = confirmed.status === 'cancelled' && !confirmed.answer && target.answer
        ? { ...confirmed, answer: target.answer } : confirmed;
      // Only a durable acknowledgement may end this run's local reception.
      // Do not abort every controller: the next queued run may already be live.
      stopEpochRef.current += 1;
      sendGenRef.current += 1;
      if (run.status === 'cancelled') noteStopped([target.id], { [target.id]: target.answer });
      dispatchHistory({ type: 'upsert', botId, run });
      setLive((prev) => prev && String(prev.botId) === botId && Number(prev.runId) === Number(target.id) ? null : prev);
      setHoldPendingQuiet(true);
      setSending(false); setRetrying(false);
      retryingRef.current = false;
      sendBotRef.current = null; sendLockRef.current = false;
      setError('');
      loadRuns(botId).catch(() => {});
    } catch (err) {
      if (!ownsView()) return;
      if (isLegacyCancelUnknown(err) || isRecoverableNetworkFailure(err)) throw new Error(language === 'en' ? 'Stop is not confirmed. The task may still be running; retry to check.' : '停止结果尚未确认，后台任务可能仍在运行；请重试核对。');
      throw err;
    } finally {
      clearTimeout(timer);
      legacyStopLocks.current.delete(lock);
      if (String(focusIdRef.current) === botId) setLegacyStopping([...legacyStopLocks.current].some((key) => key.startsWith(botId + ':')));
    }
  }

  async function retryTurn() {
    const fault = turnFaultRef.current;
    if (!fault || retryingRef.current || !id || legacyStopping) return;
    if (String(fault.botId || '') !== String(id)) return;
    const epoch = stopEpochRef.current;
    const controller = new AbortController();
    const releaseAbort = bindTurnAbort(controller);
    retryingRef.current = true;
    setRetrying(true);
    setTurnFault(null);
    setError('');
    try {
      const runIds = (Array.isArray(fault.runIds) ? fault.runIds : [])
        .map((runId) => Number(runId))
        .filter((runId) => Number.isInteger(runId) && runId > 0);
      if (!runIds.length && fault.echo) {
        await deliverMessage(
          fault.echo.text,
          Array.isArray(fault.echo.resendFiles) ? fault.echo.resendFiles : [],
          fault.echo.text,
          fault.echo.attempt,
        );
        return;
      }
      const loaded = await loadRuns(id, { signal: controller.signal });
      if (stopEpochRef.current !== epoch) return;
      const open = (Array.isArray(loaded) ? loaded : []).filter((run) => {
        const status = String(run?.status || '');
        return runIds.includes(Number(run.id)) && (status === 'running' || status === 'queued');
      });
      if (!open.length) return;
      const latest = open[open.length - 1];
      if (
        !isStoppedRun(stoppedRunsRef.current, latest.id)
        && shouldApplySendLive({
          sentBotId: id,
          focusBotId: focusIdRef.current,
          runId: latest.id,
        })
      ) {
        setLive(emptyLive(latest.id, id));
      }
    } catch (err) {
      if (stopEpochRef.current !== epoch || isUserStop(err, controller.signal)) return;
      setTurnFault(fault);
      if (!isRecoverableNetworkFailure(err)) setError(err);
    } finally {
      releaseAbort();
      if (stopEpochRef.current === epoch) {
        retryingRef.current = false;
        setRetrying(false);
      }
    }
  }

  async function sendText(text, sourceRunId = null) {
    const value = String(text || '').trim();
    if (!value || !id || sendLockRef.current || sending || retrying || turnControlBusy || legacyStopping || (turnInFlight && !currentTurnPlan)) return;
    const action = proposalReply(value);
    const target = openConfirmTarget(displayItems);
    if (target && action) {
      setDraft('');
      if (composerRef.current) composerRef.current.style.height = 'auto';
      if (target.kind === 'task') await decideTaskApproval(target.card, action);
      else await decideProposal(target.item, action);
      return;
    }
    const sourcePlan = sourceRunId ? planForRun(visibleRuns.find((run) => Number(run.id) === Number(sourceRunId)) || { id: sourceRunId }, turnPlans, id) : null;
    if (sourcePlan?.phase === 'waiting_user' && !isTurnPlanTerminal(sourcePlan)) {
      try { await controlTurn(sourcePlan, 'steer', value); }
      catch (err) { setError(err); }
      return;
    }
    await deliverMessage(value, [], value);
  }

  function openGallery(images, index) {
    const list = images || [];
    const ready = list.filter((image) => image?.src);
    if (!ready.length) return;
    const chosen = list[index];
    const found = chosen?.src ? ready.indexOf(chosen) : 0;
    setGallery({ images: ready, index: found >= 0 ? found : 0 });
  }

  async function deliverMessage(value, files, restoreDraft, attempt = createMessageAttempt()) {
    if (sendLockRef.current || [...legacyStopLocks.current].some((key) => key.startsWith(String(id) + ':'))) return;
    sendLockRef.current = true;
    const epoch = stopEpochRef.current;
    const gen = ++sendGenRef.current;
    sendAcceptedRef.current = false;
    setHoldPendingQuiet(false);
    sendBotRef.current = id == null ? null : String(id);
    setSending(true);
    setTurnFault(null);
    setError('');
    setGallery(null);
    const pendingImages = [];
    const namedFiles = [];
    revokeHeldUrls(pendingUrlsRef);
    for (const item of files) {
      if (isImageFile(item.file)) {
        const src = openBlobPreviewUrl(item.file);
        pendingUrlsRef.current.push(src);
        pendingImages.push({ id: item.key, name: item.name, src });
      } else {
        namedFiles.push({ id: item.key, name: item.name });
      }
    }
    setDraft('');
    setAttachments([]);
    setAttachHint('');
    if (!openedOnHistory && items.length === 0) {
      fromEmptyRef.current = value;
      setFromEmpty(true);
    }
    pendingBotRef.current = id == null ? null : String(id);
    setPendingText(value);
    setPendingBundle({ text: value, images: pendingImages, files: namedFiles });
    stickRef.current = true;
    if (composerRef.current) {
      composerRef.current.style.height = 'auto';
    }
    const controller = new AbortController();
    const releaseSend = bindTurnAbort(controller);
    let timer = null;
    const armSendTimeout = () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        if (!controller.signal.aborted) controller.abort(networkStallError());
      }, SEND_TIMEOUT_MS);
    };
    armSendTimeout();
    let sent = null;
    try {
      sent = await sendMessageAttempt({
        attempt,
        text: value,
        files,
        upload: (file, options) => mybotsApi.upload(id, file, options),
        send: (text, uploaded, options) => mybotsApi.send(id, text, uploaded, options),
        signal: controller.signal,
        onUploaded: armSendTimeout,
        uploadEmptyMessage: t('chat.uploadEmpty'),
      });
      sendAcceptedRef.current = Number(sent?.run_id) > 0;
      if (timer) clearTimeout(timer);
      if (stopEpochRef.current !== epoch) {
        const runId = Number(sent?.run_id) || 0;
        if (runId) noteStopped([runId]);
        return;
      }
      if (gen !== sendGenRef.current) return;
      if (!currentTurnPlan && shouldApplySendLive({
        sentBotId: id,
        focusBotId: focusIdRef.current,
        runId: sent?.run_id,
      })) {
        setLive((prev) => keepLiveOnSend(prev, sent.run_id, id));
      }
      const historyController = new AbortController();
      const releaseHistory = bindTurnAbort(historyController);
      const historyTimer = setTimeout(() => {
        if (!historyController.signal.aborted) historyController.abort(networkStallError());
      }, SEND_TIMEOUT_MS);
      let loaded;
      try {
        loaded = await loadRuns(id, { signal: historyController.signal });
      } finally {
        clearTimeout(historyTimer);
        releaseHistory();
      }
      if (stopEpochRef.current !== epoch) {
        const runId = Number(sent?.run_id) || 0;
        if (runId) noteStopped([runId]);
        return;
      }
      if (
        gen === sendGenRef.current
        && loaded?.applied
        && runsEchoPending(loaded, { text: value, images: pendingImages, files: namedFiles })
      ) {
        revokeHeldUrls(pendingUrlsRef);
        setPendingText('');
        setPendingBundle(null);
        pendingBotRef.current = null;
      }
    } catch (err) {
      const stoppedByUser = stopEpochRef.current !== epoch || isUserStop(err, controller.signal);
      if (stoppedByUser) {
        const runId = Number(sent?.run_id) || 0;
        if (runId) noteStopped([runId]);
        else if (sendGenRef.current === gen + 1 || sendGenRef.current === gen) {
          setDraft((current) => (String(current || '').trim() ? current : (restoreDraft || '')));
          setAttachments((current) => (current.length ? current : files));
          revokeHeldUrls(pendingUrlsRef);
          setPendingText('');
          setPendingBundle(null);
          pendingBotRef.current = null;
          setHoldPendingQuiet(false);
        }
        setError('');
        return;
      }
      if (gen !== sendGenRef.current) return;
      if (isRecoverableNetworkFailure(err) && Number(sent?.run_id) > 0) {
        // 消息已经落成 run。思考交给流的空闲超时，避免这里把刚挂上的 live 拆掉。
        return;
      }
      if (isRecoverableNetworkFailure(err)) {
        setTurnFault({
          botId: String(id),
          runIds: [],
          message: NETWORK_UNSTABLE,
          echo: {
            text: value,
            images: pendingImages,
            files: namedFiles,
            resendFiles: files,
            attempt,
          },
        });
        setError('');
        setPendingText('');
        setPendingBundle(null);
        pendingBotRef.current = null;
        return;
      }
      setError(err);
      setDraft(restoreDraft || '');
      setAttachments(files);
      revokeHeldUrls(pendingUrlsRef);
      setPendingText('');
      setPendingBundle(null);
      pendingBotRef.current = null;
    } finally {
      if (timer) clearTimeout(timer);
      releaseSend();
      if (gen === sendGenRef.current) {
        setSending(false);
        sendBotRef.current = null;
      }
      if (sendLockRef.current && gen === sendGenRef.current) sendLockRef.current = false;
    }
  }

  async function submitComposer() {
    const files = attachments;
    const value = composerOutgoingText({ draft, suggestion, attachments: files });
    if ((!value && files.length === 0) || !id || sendLockRef.current || sending || retrying || turnControlBusy || legacyStopping || (turnInFlight && !currentTurnPlan)) return;
    const typed = composerSendText({ draft, suggestion });
    const action = proposalReply(typed);
    const target = openConfirmTarget(displayItems);
    if (target && action && files.length === 0) {
      setDraft('');
      if (composerRef.current) composerRef.current.style.height = 'auto';
      if (target.kind === 'task') decideTaskApproval(target.card, action);
      else decideProposal(target.item, action);
      return;
    }
    deliverMessage(value, files, composerSendText({ draft, suggestion }));
  }

  function onPickFiles(event) {
    const picked = Array.from(event.target.files || []);
    event.target.value = '';
    if (!picked.length) return;
    const room = Math.max(0, MAX_MESSAGE_ATTACHMENTS - attachments.length);
    const accepted = picked.slice(0, room);
    if (picked.length > room) setAttachHint(t('chat.attachLimit', { count: MAX_MESSAGE_ATTACHMENTS }));
    else setAttachHint('');
    if (!accepted.length) return;
    setAttachments((prev) => [
      ...prev,
      ...accepted.map((file) => ({
        key: `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2)}`,
        file,
        name: file.name,
      })),
    ].slice(0, MAX_MESSAGE_ATTACHMENTS));
  }

  function removeAttachment(key) {
    setAttachments((prev) => prev.filter((row) => row.key !== key));
    setAttachHint('');
    setGallery(null);
  }

  function send(event) {
    event.preventDefault();
    submitComposer();
  }

  const mention = mentionSession({
    draft,
    cursor: mentionCursor,
    bots,
    currentBotId: id,
  });
  const mentionItems = mention?.items || [];
  const mentionOpen = Boolean(mentionItems.length) && !mentionDismissed;
  const mentionKey = mentionItems.map((item) => `${item.kind}:${item.token}`).join('|');

  useEffect(() => {
    setMentionIndex(0);
  }, [mentionKey]);

  useEffect(() => {
    if (!mentionOpen) return undefined;
    function onPointerDown(event) {
      const root = mentionPickerRef.current;
      const target = event.target;
      const inside = Boolean(root && target instanceof Node && root.contains(target));
      mentionPointerInsideRef.current = inside;
      if (!inside) setMentionDismissed(true);
    }
    function onPointerDone() {
      mentionPointerInsideRef.current = false;
    }
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('pointerup', onPointerDone, true);
    document.addEventListener('pointercancel', onPointerDone, true);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('pointerup', onPointerDone, true);
      document.removeEventListener('pointercancel', onPointerDone, true);
      mentionPointerInsideRef.current = false;
    };
  }, [mentionOpen]);

  function rememberComposerCursor(node) {
    if (!node) return;
    setMentionCursor(node.selectionStart ?? 0);
  }

  function chooseMention(item) {
    const node = composerRef.current;
    const cursor = node ? node.selectionStart ?? mentionCursor : mentionCursor;
    const next = insertMention(draft, cursor, item.token);
    setDraft(next.text);
    setMentionDismissed(false);
    setMentionIndex(0);
    requestAnimationFrame(() => {
      const box = composerRef.current;
      if (!box) return;
      box.focus();
      box.setSelectionRange(next.cursor, next.cursor);
      setMentionCursor(next.cursor);
      resizeComposer(box);
    });
  }

  function onComposerKeyDown(event) {
    if (mentionOpen) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        setMentionIndex((index) => (index + 1) % mentionItems.length);
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        setMentionIndex((index) => (index - 1 + mentionItems.length) % mentionItems.length);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setMentionDismissed(true);
        return;
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault();
        const picked = mentionItems[mentionIndex] || mentionItems[0];
        if (picked) chooseMention(picked);
        return;
      }
    }
    applyComposerEnter(event, submitComposer);
  }

  useEffect(() => {
    if (!peer?.call_id) return undefined;
    const callId = String(peer.call_id);
    for (const run of visibleRuns) {
      const delivery = run?.delivery;
      if (!delivery || String(delivery.call_id || '') !== callId) continue;
      if (delivery.status !== peer.status || delivery.direction !== peer.direction) {
        setPeer(delivery);
      }
      break;
    }
    return undefined;
  }, [visibleRuns, peer]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  const composerImages = attachments.filter((item) => isImageFile(item.file)).map((item) => ({
    ...item,
    id: item.key,
    src: localUrls[item.key] || '',
  }));
  const composerFiles = attachments.filter((item) => !isImageFile(item.file));

  return (
    <div className={`app-shell chat-shell${management ? ' manage-shell' : ''}`} style={shellStyle}>
      <div className="chat-body">
        <BotRail
          bots={railBots}
          activeId={id}
          creating={creating}
          onBotCreated={addBot}
          localBusyId={working ? id : null}
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          onLogout={logout}
          width={panels.left}
          maxWidth={panels.leftMax}
          compact={panels.compact}
          onResize={(width, persist, phase) => panels.update('left', width, persist, phase)}
        />
        <div
          className={`chat-main${management ? ' chat-main-inactive' : ''}`}
          aria-hidden={management ? true : undefined}
          ref={executionAnchorRef}
          inert={management ? '' : undefined}
          onWheel={onChatMainWheel}
        >
          {peer ? (
            <PeerThread
              botId={id}
              bot={bot}
              bots={bots}
              delivery={peer}
              onClose={() => setPeer(null)}
              onOpenReader={setReaderView}
              onOpenBot={openBot}
            />
          ) : null}
          <div
            className="stream"
            data-anchor={pinThreadEnd ? 'end' : 'center'}
            ref={streamRef}
            onScroll={onStreamScroll}
            onPointerDown={releaseStreamPin}
            hidden={Boolean(peer)}
          >
            <div className="stream-spacer" aria-hidden="true" />
            {!id && botsLoaded && !bots.length && !directoryError ? (
              <div className="empty-chat">
                <h2>{t('bot.emptyTitle')}</h2>
                <p>{t('bot.emptyDescription')}</p>
                <Link className="btn-primary" to="/new">{t('bot.newTitle')}</Link>
              </div>
            ) : null}
            {bot && historySettled && !loadError && !directoryError && displayItems.length === 0 ? (
              <div className="empty-chat">
                <FaceOrLetter bot={bot} size="lg" animated={working} />
                <h2>{bot.name}</h2>
                <p>{t('chat.empty')}</p>
              </div>
            ) : null}
            {displayItems.map((item, index) => {
              if (item.role === 'delivery' && item.delivery) {
                return (
                  <DeliveryPill
                    key={`delivery-${item.delivery.call_id || 'tip'}-${item.delivery.direction}-${index}`}
                    delivery={item.delivery}
                    bots={bots}
                    onOpen={setPeer}
                  />
                );
              }
              if (item.role === 'retry') {
                return (
                  <ErrorNotice key={`retry-${index}`} error={faultForBot?.message || item.text || NETWORK_UNSTABLE} onRetry={retryTurn} pending={retrying} retryLabel={t('error.retryReply')} />
                );
              }
              if (item.role === 'user') {
                return (
                  <UserBubble
                    key={`user-${index}`}
                    botId={id}
                    item={item}
                    bots={bots}
                    onOpenBot={openBot}
                    onOpenGallery={openGallery}
                  />
                );
              }
              if (item.role === 'notice') {
                return (
                  <div key={`notice-${index}`} className="bot-turn">
                    <p className="turn-connection-hint turn-model-notice" role="status">{item.text}</p>
                  </div>
                );
              }
              if (item.role === 'insufficient_points') {
                return (
                  <div key={`insufficient-${index}`} className="bot-turn">
                    <InsufficientPointsCard onRecharge={openRecharge} disabled={sending} />
                  </div>
                );
              }
              const askKey = `${index}:${item.ask?.question || ''}`;
              const cardKey = `${index}:${proposalKey(item)}`;
              const showAsk = item.ask && (item.askAnswered || !hiddenAsks[askKey]);
              const showProposal = item.proposal && (item.proposalAnswered || !hiddenAsks[cardKey]);
              return (
                <div key={`bot-${index}`} className="bot-turn">
                  {item.status === 'failed' ? (
                    <p className="turn-connection-hint turn-failure-notice" role="status">{t('chat.incompleteWithContent')}</p>
                  ) : null}
                  {item.text ? (
                    <div className={`bubble bot${item.streaming ? ' is-streaming' : ''}`}>
                      <BotMarkdown text={item.text} bots={bots} onOpenBot={openBot} />
                      {item.streaming ? <span className="stream-caret" aria-hidden="true" /> : null}
                    </div>
                  ) : null}
                  {item.reader ? (
                    <PageCard
                      reader={item.reader}
                      onOpen={() => setReaderView({ reader: item.reader })}
                    />
                  ) : null}
                  {(item.microApps || []).map((card) => (
                    <MicroAppCard key={card.cardId} card={card} disabled={sending} onOpen={setMicroFocus} />
                  ))}
                  {showAsk ? (
                    <AskCard
                      ask={item.ask}
                      disabled={sending}
                      answered={Boolean(item.askAnswered)}
                      selected={item.askChoice || ''}
                      onDismiss={() => setHiddenAsks((prev) => ({ ...prev, [askKey]: true }))}
                      onChoose={(choice) => sendText(choice, item.runId)}
                    />
                  ) : null}
                  {showProposal ? (
                    <ProposalCard
                      proposal={item.proposal}
                      disabled={sending}
                      answered={Boolean(item.proposalAnswered)}
                      selected={item.proposalChoice || ''}
                      onDismiss={() => setHiddenAsks((prev) => ({ ...prev, [cardKey]: true }))}
                      onChoose={(choice) => decideProposal(item, proposalReply(choice) || 'confirm')}
                    />
                  ) : null}
                  {(item.toolApprovals || []).map((card) => (
                    <ToolApprovalCard
                      key={`tool-approval-${card.approval_id}`}
                      card={card.status === 'pending' ? (toolApprovalState[card.approval_id] || card) : card}
                      busy={Boolean(toolApprovalBusy[card.approval_id])}
                      onDecide={decideToolApproval}
                    />
                  ))}
                  {(item.taskApprovals || []).map((card) => (
                    <TaskApprovalCard
                      key={`approval-${card.approval_id}`}
                      card={card}
                      disabled={sending}
                      answered={!taskApprovalOpen(card)}
                      selected={taskApprovalChoice(card)}
                      onDismiss={() => decideTaskApproval(card, 'cancel')}
                      onChoose={(choice) => decideTaskApproval(card, proposalReply(choice) || 'confirm')}
                    />
                  ))}
                </div>
              );
            })}
            {directoryError ? <ErrorNotice error={directoryError} onRetry={loadBots} variant={!bot && !displayItems.length ? 'empty' : 'inline'} /> : null}
            {loadError && !directoryError ? <ErrorNotice error={loadError.error} onRetry={() => loadError.older ? loadOlder(streamRef.current) : loadRuns(id)} variant={displayItems.length ? 'inline' : 'empty'} /> : null}
            {error ? <ErrorNotice error={error} onDismiss={() => setError('')} /> : null}
            <div ref={streamEndRef} />
          </div>
          <button
            type="button"
            className="rail-toggle"
            aria-label={t('chat.sessionList')}
            onClick={() => setDrawerOpen(true)}
          >
            <IconMenu />
          </button>
          {bot && !peer ? (
            <button type="button" className="identity-chip" onClick={() => navigate(`/${id}/manage`)}>
              <FaceOrLetter bot={bot} size="sm" animated={working} />
              <span>{bot.name}</span>
            </button>
          ) : null}
          {peer ? null : (
          <div className="composer-float">
            {bot ? <ExecutionLauncher plan={currentTurnPlan} turns={executionTurns} pending={turnInFlight && !scopedLive?.runId} expanded={executionOpen} connectionHint={planConnectionHint} language={language} onClick={() => setExecutionOpen(true)}><FaceOrLetter bot={bot} size="sm" /></ExecutionLauncher> : null}
            {showScrollToBottom && !mentionOpen ? (
              <button
                type="button"
                className="scroll-to-bottom"
                aria-label={t('chat.jumpToBottom')}
                title={t('chat.jumpToBottom')}
                onClick={jumpToLatest}
              >
                <IconScrollDown />
              </button>
            ) : null}
            {!bot?.enabled && bot ? <p className="composer-hint">{t('chat.botDisabled')}</p> : null}
            {attachHint ? <p className="composer-hint">{attachHint}</p> : null}
            {attachments.length > 0 ? (
              <AttachmentRow
                images={composerImages}
                files={composerFiles}
                removable
                onOpen={(index) => openGallery(composerImages, index)}
                onRemove={removeAttachment}
              />
            ) : null}
            {mentionOpen ? (
              <MentionPicker
                items={mentionItems}
                activeIndex={Math.min(mentionIndex, mentionItems.length - 1)}
                onHover={setMentionIndex}
                onPick={chooseMention}
                panelRef={mentionPickerRef}
              />
            ) : null}
            <form className="composer" onSubmit={send}>
              <button
                type="button"
                className="composer-attach"
                aria-label={t('chat.attach')}
                title={t('chat.attachTitle')}
                disabled={!bot?.enabled || attachments.length >= MAX_MESSAGE_ATTACHMENTS}
                onClick={() => fileRef.current?.click()}
              >
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                  <path d="M21.4 11.6 12.7 20.3a5 5 0 0 1-7.1-7.1l8.8-8.8a3.5 3.5 0 0 1 5 5L10.6 18a2 2 0 0 1-2.8-2.8l7.8-7.8" />
                </svg>
              </button>
              <input
                ref={fileRef}
                type="file"
                hidden
                multiple
                accept="image/*,.pdf,.txt,.md,.csv,.tsv,.json,.doc,.docx,.xls,.xlsx"
                onChange={onPickFiles}
              />
              <textarea
                ref={composerRef}
                rows={1}
                value={draft}
                className={suggestion && !draft ? 'has-suggestion' : undefined}
                placeholder={placeholder}
                onChange={(event) => {
                  setDraft(event.target.value);
                  setMentionDismissed(false);
                  resizeComposer(event.target);
                  rememberComposerCursor(event.target);
                }}
                onClick={(event) => rememberComposerCursor(event.target)}
                onKeyUp={(event) => rememberComposerCursor(event.target)}
                onSelect={(event) => rememberComposerCursor(event.target)}
                onBlur={(event) => {
                  const next = event.relatedTarget;
                  const root = mentionPickerRef.current;
                  if (next instanceof Node && root?.contains(next)) return;
                  if (mentionPointerInsideRef.current) return;
                  setMentionDismissed(true);
                }}
                onKeyDown={onComposerKeyDown}
                disabled={!bot || !bot.enabled}
                enterKeyHint="send"
              />
              <button
                type={showStop ? 'button' : 'submit'}
                className={showStop ? 'send stop' : (canSend ? 'send on' : 'send')}
                disabled={legacyStopping || (showStop ? turnControlBusy : !canSend)}
                aria-busy={legacyStopping || undefined}
                aria-label={showStop ? t('composer.stop') : t('composer.send')}
                title={showStop ? t('composer.stop') : t('composer.send')}
                onClick={showStop ? (event) => {
                  event.preventDefault();
                  stopTurn().catch(setError);
                } : undefined}
              >
                {showStop ? <IconStop /> : <IconSend />}
              </button>
            </form>
          </div>
          )}
        </div>
        {management}
        {!management || !panels.compact ? <InvestmentSidebar open={investmentOpen} compact={panels.compact} onOpenChange={setInvestmentOpen} width={panels.right} minWidth={panels.rightMin} maxWidth={panels.rightMax} onResize={(width, persist, phase) => panels.update('right', width, persist, phase)} /> : null}
      </div>
      {readerView ? (
        <Reader
          reader={readerView.reader}
          botId={id}
          bots={bots}
          onOpenBot={openBot}
          onClose={() => setReaderView(null)}
        />
      ) : null}
      {gallery ? (
        <ImageGallery
          images={gallery.images}
          startIndex={gallery.index}
          onClose={() => setGallery(null)}
        />
      ) : null}
      <ExecutionDrawer open={executionOpen} onClose={() => setExecutionOpen(false)} legacyStopping={legacyStopping} anchorRef={executionAnchorRef} turns={executionTurns} currentRunId={foregroundExecution?.run.id} liveRunId={scopedLive?.runId} language={language} onControl={controlTurn} onLegacyStop={turnInFlight ? stopTurn : null} legacyStatus={<ThinkingLine lines={thinkingStepLines(scopedLive?.steps || [])} fallback={language === 'en' ? 'Working' : '正在处理'} />} legacySteps={thinkingStepLines(scopedLive?.steps || [])} connectionHint={planConnectionHint} onReconnect={() => setStreamReconnect((value) => value + 1)} />
      {microFocus ? (
        <LazyDialog
          load={loadMicroResearch}
          title={language === 'en' ? 'Micro research' : '微投研'}
          botId={id}
          focus={microFocus}
          onClose={() => {
            setMicroFocus(null);
            if (id) loadRuns(id).catch(() => {});
          }}
        />
      ) : null}
      {rechargeOpen ? (
        <RechargeDialog
          username={rechargeProfile?.username || ''}
          text={rechargeText}
          onClose={() => setRechargeOpen(false)}
          onRefresh={() => {}}
        />
      ) : null}
    </div>
  );
}
