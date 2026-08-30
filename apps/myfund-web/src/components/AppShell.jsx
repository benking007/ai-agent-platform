import { useCallback, useEffect, useRef, useState } from 'react';
import Sidebar from './Sidebar.jsx';
import { useTranslation } from '../lib/i18n.js';
import {
  SIDEBAR_MAX,
  SIDEBAR_MIN,
  SIDEBAR_MOBILE_MQ,
  initialSidebarCollapsed,
  readSidebarWidthPref,
  shouldPersistSidebarCollapsed,
  shouldShowSidebarFab,
  shouldShowSidebarMask,
  shouldShowSidebarResizeHandle,
  sidebarCollapsedAfterViewportChange,
  sidebarShellClassNames,
  sidebarWidthFromDrag,
  sidebarWidthPx,
  writeSidebarCollapsedPref,
  writeSidebarWidthPref,
} from '../lib/sidebarLayout.js';

function IconMenu() {
  return (
    <svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
      <path d="M4 6h12M4 10h12M4 14h12" strokeLinecap="round" />
    </svg>
  );
}

const FAB_IDLE_MS = 3000;
const FAB_WAKE_DELTA_PX = 20;

function scrollOffsetY(target) {
  if (
    !target
    || target === window
    || target === document
    || target === document.documentElement
    || target === document.body
  ) {
    return window.scrollY || 0;
  }
  return typeof target.scrollTop === 'number' ? target.scrollTop : (window.scrollY || 0);
}

/** 绝对值累加位移；达阈值则 wake 并清零 pending（兼容 iOS 回弹）。 */
function accumulateFabWakeDelta(pending, lastY, nextY, threshold = FAB_WAKE_DELTA_PX) {
  const nextPending = pending + Math.abs(nextY - lastY);
  if (nextPending >= threshold) {
    return { pending: 0, lastY: nextY, wake: true };
  }
  return { pending: nextPending, lastY: nextY, wake: false };
}

function useMobileSidebar() {
  const [mobile, setMobile] = useState(() => (
    typeof window !== 'undefined' && window.matchMedia(SIDEBAR_MOBILE_MQ).matches
  ));
  useEffect(() => {
    const mql = window.matchMedia(SIDEBAR_MOBILE_MQ);
    const onChange = () => setMobile(mql.matches);
    mql.addEventListener('change', onChange);
    return () => mql.removeEventListener('change', onChange);
  }, []);
  return mobile;
}

/** 手机态 FAB：加载后全显，静止 3s 滑出隐藏；累计 |Δy|≥20px 呼出。抽屉打开时不挂监听。 */
function useSidebarFabScrollIdle(enabled) {
  const [hidden, setHidden] = useState(false);
  const timerRef = useRef(null);
  const lastYRef = useRef(0);
  const pendingRef = useRef(0);
  const lastTargetRef = useRef(null);

  useEffect(() => {
    if (!enabled) {
      setHidden(false);
      pendingRef.current = 0;
      lastTargetRef.current = null;
      if (timerRef.current != null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      return undefined;
    }

    const arm = () => {
      if (timerRef.current != null) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => {
        setHidden(true);
        timerRef.current = null;
      }, FAB_IDLE_MS);
    };

    const wake = () => {
      setHidden(false);
      pendingRef.current = 0;
      arm();
    };

    setHidden(false);
    pendingRef.current = 0;
    lastTargetRef.current = null;
    lastYRef.current = window.scrollY || 0;
    arm();

    const onScroll = (e) => {
      const target = e?.target ?? window;
      const y = scrollOffsetY(target);
      if (lastTargetRef.current !== target) {
        lastTargetRef.current = target;
        lastYRef.current = y;
        return;
      }
      const next = accumulateFabWakeDelta(pendingRef.current, lastYRef.current, y);
      pendingRef.current = next.pending;
      lastYRef.current = next.lastY;
      if (next.wake) wake();
    };

    document.addEventListener('scroll', onScroll, { passive: true, capture: true });
    return () => {
      document.removeEventListener('scroll', onScroll, { capture: true });
      if (timerRef.current != null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [enabled]);

  const wake = useCallback(() => {
    setHidden(false);
    pendingRef.current = 0;
  }, []);

  return { hidden, wake };
}

export default function AppShell({ children, mainClassName = '' }) {
  const { t } = useTranslation();
  const mobile = useMobileSidebar();
  const [collapsed, setCollapsed] = useState(() => initialSidebarCollapsed({
    isMobile: typeof window !== 'undefined' && window.matchMedia(SIDEBAR_MOBILE_MQ).matches,
    storage: typeof window !== 'undefined' ? window.localStorage : undefined,
  }));
  const [sidebarWidth, setSidebarWidth] = useState(() => (
    readSidebarWidthPref(typeof window !== 'undefined' ? window.localStorage : undefined)
  ));
  const draggingRef = useRef(false);
  const dragStartRef = useRef({ x: 0, w: sidebarWidth });
  const widthRef = useRef(sidebarWidth);
  widthRef.current = sidebarWidth;

  useEffect(() => {
    setCollapsed(sidebarCollapsedAfterViewportChange({
      isMobile: mobile,
      storage: window.localStorage,
    }));
  }, [mobile]);

  useEffect(() => () => {
    document.body.classList.remove('sb-is-resizing');
  }, []);

  const setCollapsedAndMaybePersist = useCallback((next) => {
    setCollapsed(next);
    if (shouldPersistSidebarCollapsed({ isMobile: mobile })) {
      writeSidebarCollapsedPref(window.localStorage, next);
    }
  }, [mobile]);

  useEffect(() => {
    const lock = mobile && !collapsed;
    document.body.classList.toggle('sidebar-drawer-open', lock);
    return () => document.body.classList.remove('sidebar-drawer-open');
  }, [mobile, collapsed]);

  const showFab = shouldShowSidebarFab({ isMobile: mobile, collapsed });
  const showMask = shouldShowSidebarMask({ isMobile: mobile, collapsed });
  const showHandle = shouldShowSidebarResizeHandle({ collapsed, isMobile: mobile });
  const asideWidth = sidebarWidthPx({ collapsed, isMobile: mobile, width: sidebarWidth });
  const { hidden: fabHidden, wake: wakeFab } = useSidebarFabScrollIdle(showFab);

  const stopResize = useCallback((el, pointerId) => {
    draggingRef.current = false;
    document.body.classList.remove('sb-is-resizing');
    if (el && pointerId != null && el.hasPointerCapture?.(pointerId)) {
      el.releasePointerCapture(pointerId);
    }
  }, []);

  const persistWidth = useCallback((next) => {
    widthRef.current = next;
    setSidebarWidth(next);
    writeSidebarWidthPref(window.localStorage, next);
  }, []);

  const onResizePointerDown = (e) => {
    if (!shouldShowSidebarResizeHandle({ collapsed, isMobile: mobile })) return;
    if (e.pointerType === 'touch') return;
    e.preventDefault();
    draggingRef.current = true;
    dragStartRef.current = { x: e.clientX, w: widthRef.current };
    e.currentTarget.setPointerCapture(e.pointerId);
    document.body.classList.add('sb-is-resizing');
  };

  const onResizePointerMove = (e) => {
    if (!draggingRef.current) return;
    const next = sidebarWidthFromDrag({
      startWidth: dragStartRef.current.w,
      startX: dragStartRef.current.x,
      clientX: e.clientX,
    });
    widthRef.current = next;
    setSidebarWidth(next);
  };

  const onResizePointerUp = (e) => {
    if (draggingRef.current) {
      persistWidth(widthRef.current);
    }
    stopResize(e.currentTarget, e.pointerId);
  };

  return (
    <div
      className={sidebarShellClassNames({ isMobile: mobile, collapsed })}
      style={{ '--sidebar-w': `${sidebarWidth}px` }}
    >
      {showFab && (
        <button
          type="button"
          className={`sidebar-fab${fabHidden ? ' is-hidden' : ''}`}
          aria-label={t('nav.expandSidebar')}
          aria-expanded="false"
          onClick={() => {
            wakeFab();
            setCollapsedAndMaybePersist(false);
          }}
        >
          <IconMenu />
        </button>
      )}
      {showMask && (
        <button
          type="button"
          className="sidebar-mask"
          aria-label={t('common.close')}
          onClick={() => setCollapsedAndMaybePersist(true)}
        />
      )}
      <Sidebar
        collapsed={collapsed}
        isMobile={mobile}
        width={asideWidth}
        onToggleCollapsed={() => setCollapsedAndMaybePersist(!collapsed)}
        onRequestClose={() => {
          if (mobile) setCollapsedAndMaybePersist(true);
        }}
      />
      {showHandle && (
        <div
          className="sidebar-resize"
          role="separator"
          aria-orientation="vertical"
          aria-label={t('common.adjustWidth')}
          aria-valuemin={SIDEBAR_MIN}
          aria-valuemax={SIDEBAR_MAX}
          aria-valuenow={sidebarWidth}
          onPointerDown={onResizePointerDown}
          onPointerMove={onResizePointerMove}
          onPointerUp={onResizePointerUp}
          onPointerCancel={onResizePointerUp}
          onLostPointerCapture={onResizePointerUp}
        />
      )}
      <main className={`app-main${mainClassName ? ` ${mainClassName}` : ''}`}>{children}</main>
    </div>
  );
}
