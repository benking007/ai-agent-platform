import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import DesktopDownload from '../components/DesktopDownload.jsx';
import CommandBar, { PromptPreview } from '../components/CommandBar.jsx';
import ComposerMenus from '../components/ComposerMenus.jsx';
import ChatStream from '../components/ChatStream.jsx';
import useChatFlow from '../hooks/useChatFlow.js';
import useChatComposerMenus from '../hooks/useChatComposerMenus.js';
import { templatesApi } from '../api/client.js';
import {
  TASK_TEMPLATES,
  emptySegments,
  groupTemplatesByHomeTab,
  labelForVar,
  normalizeTemplate,
  splitPromptParts,
  templateVarDefaults,
  templateToSegments,
} from '../data/templates.js';
import { localizeTemplate } from '../lib/templateCopy.js';
import { pickHeroBenefitKey } from '../lib/heroBenefits.js';
import { autoMetaFromSchedule, hasAutoSchedule, isAutoMessage } from '../lib/autoConfirm.js';
import { normalizeSessionId, shouldShowConversation, shouldSyncNewTaskSession } from '../lib/chatSession.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/templates.css';

function TabIcon({ id }) {
  const common = { width: 14, height: 14, viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', strokeWidth: 1.5 };
  if (id === 'star') {
    return (
      <svg {...common}>
        <path d="M8 2.2l1.6 3.3 3.6.5-2.6 2.5.6 3.6L8 10.5 4.8 12.1l.6-3.6L2.8 6l3.6-.5L8 2.2z" />
      </svg>
    );
  }
  if (id === 'trend') {
    return (
      <svg {...common}>
        <path d="M2.5 11.5l3.5-3.5 2.2 2.2 5.3-5.7" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  if (id === 'doc') {
    return (
      <svg {...common}>
        <rect x="4" y="2.5" width="8" height="11" rx="1.2" />
        <path d="M6 6h4M6 8.5h4M6 11h2.5" strokeLinecap="round" />
      </svg>
    );
  }
  if (id === 'wave') {
    return (
      <svg {...common}>
        <path d="M2 8c1.4-3 2.6-3 4 0s2.6 3 4 0 2.6-3 4 0" strokeLinecap="round" />
      </svg>
    );
  }
  if (id === 'shield') {
    return (
      <svg {...common}>
        <path d="M8 2.5l5 2v4.2c0 3-2.1 4.8-5 5.8-2.9-1-5-2.8-5-5.8V4.5l5-2z" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <circle cx="7" cy="7" r="4.2" />
      <path d="M10.2 10.2L13 13" strokeLinecap="round" />
    </svg>
  );
}

function CardIcon({ id }) {
  const common = { width: 22, height: 22, viewBox: '0 0 22 22', fill: 'none', stroke: 'currentColor', strokeWidth: 1.5 };
  if (id === 'W1') {
    return (
      <svg {...common}>
        <circle cx="11" cy="11" r="7.5" />
        <path d="M11 7v4.2L14 13" strokeLinecap="round" />
      </svg>
    );
  }
  if (id === 'W2') {
    return (
      <svg {...common}>
        <path d="M5 16.5l1-4L14.8 3.7a1.6 1.6 0 012.3 2.2L8.3 14.7 5 16.5z" strokeLinejoin="round" />
      </svg>
    );
  }
  if (id === 'W3') {
    return (
      <svg {...common}>
        <path d="M5 16V6M5 16l4-5 3 3 5-7" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    );
  }
  if (id === 'W4') {
    return (
      <svg {...common}>
        <rect x="4" y="5" width="14" height="12" rx="1.5" />
        <path d="M4 9h14M8 5v-1.5M14 5V3.5" strokeLinecap="round" />
      </svg>
    );
  }
  if (id === 'W5') {
    return (
      <svg {...common}>
        <path d="M4 16l5-5 3 2 6-7" strokeLinecap="round" strokeLinejoin="round" />
        <circle cx="4" cy="16" r="1.2" fill="currentColor" />
        <circle cx="18" cy="6" r="1.2" fill="currentColor" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <path d="M6 4h10v14H6z" />
      <path d="M8.5 8h5M8.5 11h5M8.5 14h3" strokeLinecap="round" />
    </svg>
  );
}

function cardPreviewParts(tpl) {
  const defaults = templateVarDefaults(tpl);
  return splitPromptParts(tpl.prompt || tpl.desc).map((p) => (
    p.type === 'var' ? { ...p, label: labelForVar(p.key, defaults) } : p
  ));
}

function syncHomeVisualViewport() {
  const root = document.documentElement;
  const vv = window.visualViewport;
  if (!vv) {
    root.style.removeProperty('--app-vvh');
    return;
  }
  // 软键盘会压缩 visual viewport；用它约束锁滚壳高度，避免 overflow:hidden +
  // 100dvh 把输入卡顶在键盘后且页面无法上滚。
  if (vv.height < window.innerHeight - 40) {
    root.style.setProperty('--app-vvh', `${Math.round(vv.height)}px`);
    return;
  }
  root.style.removeProperty('--app-vvh');
}

function localTemplateTitle(tpl, t) {
  const key = {
    W1: 'home.templateW1Title',
    W2: 'home.templateW2Title',
    W3: 'home.templateW3Title',
    W4: 'home.templateW4Title',
    W5: 'home.templateW5Title',
    W6: 'home.templateW6Title',
  }[tpl.id];
  return key ? t(key) : tpl.title;
}

function TemplateSkeleton() {
  return (
    <div className="template-skeleton" aria-hidden="true">
      <span className="template-skeleton-line short" />
      <span className="template-skeleton-line title" />
      <span className="template-skeleton-line" />
      <span className="template-skeleton-line" />
    </div>
  );
}

export default function NewTask() {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const initialSessionId = searchParams.get('session');
  const previousUrlSession = useRef(initialSessionId);
  const [heroKey] = useState(() => pickHeroBenefitKey());
  const [tab, setTab] = useState('watch');
  const [templates, setTemplates] = useState(TASK_TEMPLATES);
  const [templatesLoading, setTemplatesLoading] = useState(true);
  const [draft, setDraft] = useState('');
  const [segments, setSegments] = useState(() => (
    searchParams.get('auto') === '1'
      ? [{ id: `auto-${Date.now()}`, type: 'text', value: '@auto ' }]
      : emptySegments()
  ));
  const [pendingTplSchedule, setPendingTplSchedule] = useState(null);
  const [focusNonce, setFocusNonce] = useState(0);
  const [focusTarget, setFocusTarget] = useState('first');
  const requestHeroFocus = useCallback((target = 'first') => {
    setFocusTarget(target);
    setFocusNonce((current) => current + 1);
  }, []);
  const {
    messages,
    sending,
    running,
    diagnosing,
    statusLines,
    liveAnswer,
    handleSend: sendMessage,
    handleStop,
    sessionId,
    model,
    setModel,
    historyError,
    historyLoading,
    retryHistory,
  } = useChatFlow({ initialSessionId, restoreCachedSession: false });
  const heroComposerMenus = useChatComposerMenus({
    segments,
    onSegmentsChange: setSegments,
    disabled: sending,
    onFocusRequest: requestHeroFocus,
  });

  useEffect(() => {
    // 仅在 URL 尚无 session 参数时补充（新会话创建后首次同步）；
    // URL 已有 session 参数（用户/侧栏导航）时绝不覆盖，避免用旧 sessionId 回写 URL。
    const urlSid = normalizeSessionId(searchParams.get('session'));
    const shouldSync = shouldSyncNewTaskSession({ sessionId, urlSessionId: urlSid, previousUrlSessionId: previousUrlSession.current });
    previousUrlSession.current = urlSid;
    if (!shouldSync) return;
    const next = new URLSearchParams(searchParams);
    next.set('session', String(sessionId));
    // 保留 mybot 专家 pill 深链：?expert_call_id=&session_id=（见 expertDeliveryLink.js）
    setSearchParams(next, { replace: true });
  }, [sessionId, searchParams, setSearchParams]);

  useEffect(() => {
    let cancelled = false;
    templatesApi.list()
      .then((data) => {
        const items = Array.isArray(data) ? data : data?.items;
        if (!Array.isArray(items)) throw new Error(t('home.templateResponseInvalid'));
        if (!cancelled) {
          setTemplates(items.map(normalizeTemplate).filter((tpl) => tpl.enabled !== false));
        }
      })
      .catch(() => {
        if (!cancelled) setTemplates(TASK_TEMPLATES);
      })
      .finally(() => {
        if (!cancelled) setTemplatesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const inConversation = shouldShowConversation({ urlSessionId: initialSessionId, isNewTask: searchParams.get('new') === '1', messageCount: messages.length, diagnosing });

  // Sidebar reserves a UUID without creating a server session. Keep that fresh
  // task on the home, then discard its marker as soon as conversation begins.
  useEffect(() => {
    if (searchParams.get('new') !== '1' || (!messages.length && !diagnosing)) return;
    const next = new URLSearchParams(searchParams);
    next.delete('new');
    setSearchParams(next, { replace: true });
  }, [searchParams, messages.length, diagnosing, setSearchParams]);

  useEffect(() => {
    if (inConversation) return undefined;
    syncHomeVisualViewport();
    const vv = window.visualViewport;
    vv?.addEventListener('resize', syncHomeVisualViewport);
    vv?.addEventListener('scroll', syncHomeVisualViewport);
    window.addEventListener('orientationchange', syncHomeVisualViewport);
    return () => {
      vv?.removeEventListener('resize', syncHomeVisualViewport);
      vv?.removeEventListener('scroll', syncHomeVisualViewport);
      window.removeEventListener('orientationchange', syncHomeVisualViewport);
      document.documentElement.style.removeProperty('--app-vvh');
    };
  }, [inConversation]);

  const templateGroups = useMemo(() => groupTemplatesByHomeTab(templates), [templates]);
  const activeTemplateGroup = templateGroups.find((group) => group.key === tab) || templateGroups[0];
  const visibleTemplates = activeTemplateGroup?.templates || [];

  const fillTemplate = (tpl) => {
    const displayTpl = localizeTemplate(tpl, t);
    setSegments(templateToSegments(displayTpl.prompt || displayTpl.desc, templateVarDefaults(displayTpl)));
    const schedule = {
      ...displayTpl,
      ...(displayTpl.schedule || {}),
      template_id: displayTpl.key || displayTpl.id || '',
      task_type: displayTpl.task_type || displayTpl.taskType || '',
      planType: displayTpl.planType || displayTpl.schedule?.planType || '',
      freq: displayTpl.freq || displayTpl.schedule?.freq || '',
      time: displayTpl.time || displayTpl.schedule?.time || '',
      scheduleHint: displayTpl.scheduleHint || displayTpl.schedule?.scheduleHint || '',
    };
    setPendingTplSchedule(hasAutoSchedule(schedule) ? schedule : null);
    requestHeroFocus('first');
  };

  const handleHeroSubmit = (text, attachments = [], extras = {}) => {
    setSegments(emptySegments());
    const nextExtras = extras && typeof extras === 'object' ? { ...extras } : {};
    if (isAutoMessage(text) && pendingTplSchedule) {
      nextExtras.auto_meta = autoMetaFromSchedule(pendingTplSchedule);
    }
    sendMessage(text, attachments, nextExtras);
  };

  return (
    <AppShell mainClassName={inConversation ? 'app-main-chat' : ''}>
      {!inConversation && <DesktopDownload />}
      {!inConversation && (
        <div className="home-hero" data-testid="home-hero">
          <h1 className="hero-title" data-testid="home-hero-title">{t(heroKey)}</h1>
        </div>
      )}

      {!inConversation && (
        <div className="home-command">
          <div className="composer-menu-host" ref={heroComposerMenus.rootRef}>
            <ComposerMenus menus={heroComposerMenus} />
            <CommandBar
              variant="hero"
              segments={segments}
              onSegmentsChange={setSegments}
              focusNonce={focusNonce}
              focusTarget={focusTarget}
              onSubmit={handleHeroSubmit}
              disabled={sending}
              model={model}
              onModelChange={setModel}
              inputRef={heroComposerMenus.inputRef}
              inputAriaControls={heroComposerMenus.activeMenuId}
              inputAriaExpanded={heroComposerMenus.factorMenuOpen || heroComposerMenus.commandMenuOpen}
              inputAriaActiveDescendant={heroComposerMenus.activeMenuOptionId}
              onInputFocus={heroComposerMenus.handleInputFocus}
              onInputBlur={heroComposerMenus.dismissMenus}
              onInputKeyDown={heroComposerMenus.handleInputKeyDown}
            />
          </div>
          {templateGroups.length > 0 && (
            <div className="home-pills">
              {templateGroups.map((tabItem) => (
                <button
                  key={tabItem.key}
                  type="button"
                  className={`home-pill${activeTemplateGroup?.key === tabItem.key ? ' active' : ''}`}
                  onClick={() => setTab(tabItem.key)}
                >
                  <TabIcon id={tabItem.icon} />
                  {t(`home.tab${tabItem.key[0].toUpperCase()}${tabItem.key.slice(1)}`)}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {inConversation ? (
        <ChatStream
          messages={messages}
          onSend={sendMessage}
          disabled={sending}
          diagnosing={diagnosing}
          statusLines={statusLines}
          liveAnswer={liveAnswer}
          draft={draft}
          onDraftChange={setDraft}
          model={model}
          onModelChange={setModel}
          sessionId={normalizeSessionId(initialSessionId) || sessionId}
          running={running}
          onStop={handleStop}
          historyError={historyError}
          historyLoading={historyLoading}
          onRetryHistory={retryHistory}
        />
      ) : (
        <div className="template-grid">
          {templatesLoading ? (
              <div className="template-loading" role="status" aria-label={t('home.templatesLoading')}>
              {Array.from({ length: 3 }, (_, index) => <TemplateSkeleton key={index} />)}
            </div>
          ) : visibleTemplates.length > 0 ? (
            visibleTemplates.map((tpl) => {
              const displayTpl = localizeTemplate(tpl, t);
              return (
              <button
                key={tpl.id}
                type="button"
                className="template-card"
                onClick={() => fillTemplate(tpl)}
              >
                <div className="template-card-top">
                  <span className="template-icon">
                    <CardIcon id={displayTpl.id} />
                  </span>
                  <span className="template-arrow" aria-hidden="true">→</span>
                </div>
                <h3 className="template-title">{displayTpl.title || localTemplateTitle(displayTpl, t)}</h3>
                <PromptPreview parts={splitPromptParts(displayTpl.prompt || displayTpl.desc).map((part) => (
                  part.type === 'var'
                    ? { ...part, label: labelForVar(part.key, templateVarDefaults(displayTpl)) }
                    : part
                ))} />
              </button>
              );
            })
          ) : (
            <div className="template-empty">{t('home.templatesEmpty')}</div>
          )}
        </div>
      )}
    </AppShell>
  );
}
