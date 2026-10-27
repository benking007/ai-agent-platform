import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { getToken, streamUserEvents } from '../api.js';
import {
  clearBusy,
  clearUnread,
  emptyBotActivity,
  isBotBusy,
  isBotUnread,
  noteEventCursor,
  reduceBotActivity,
} from '../lib/botActivity.js';
import {
  notificationPermission,
  pageIsHidden,
  presentBrowserNotification,
  readNotifyPref,
} from '../lib/browserNotify.js';
import { isPushOpenPath } from '../lib/webPush.js';
import { isStreamAbort } from '../lib/liveStream.js';

const BotActivityContext = createContext(null);

function sleep(ms, signal) {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    const abort = () => {
      clearTimeout(timer);
      resolve();
    };
    if (signal?.aborted) {
      abort();
      return;
    }
    signal?.addEventListener('abort', abort, { once: true });
  });
}

export default function BotActivityProvider({ children }) {
  const navigate = useNavigate();
  const navigateRef = useRef(navigate);
  navigateRef.current = navigate;
  const [activity, setActivity] = useState(emptyBotActivity);
  const focusRef = useRef(null);
  const listenersRef = useRef(new Set());
  const namesRef = useRef(new Map());
  const notifiedRef = useRef(new Set());

  const markFocused = useCallback((botId) => {
    focusRef.current = botId == null || botId === '' ? null : String(botId);
    setActivity((prev) => clearUnread(prev, focusRef.current));
  }, []);

  const subscribe = useCallback((listener) => {
    listenersRef.current.add(listener);
    return () => listenersRef.current.delete(listener);
  }, []);

  const rememberBots = useCallback((bots) => {
    for (const bot of bots || []) {
      if (bot?.id == null) continue;
      const name = String(bot.name || '').trim();
      if (name) namesRef.current.set(String(bot.id), name);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let stopped = false;
    let after = 0;
    let attempt = 0;

    (async () => {
      while (!stopped && !controller.signal.aborted) {
        if (!getToken()) return;
        let clean = false;
        try {
          await streamUserEvents({
            after,
            signal: controller.signal,
            onOpen: ({ gap, cursor }) => {
              const next = noteEventCursor(after, { gap, cursor });
              after = next.after;
              if (next.resetBusy) setActivity((prev) => clearBusy(prev));
            },
            onEvent: (event) => {
              const seq = Number(event?.seq || 0);
              if (seq) after = Math.max(after, seq);
              if (event?.kind === 'ping') return;
              setActivity((prev) => reduceBotActivity(prev, event, {
                focusBotId: focusRef.current,
              }));
              if (event?.kind === 'run_finished') {
                const botId = String(event.bot_id ?? '');
                try {
                  presentBrowserNotification(event, {
                    focusBotId: focusRef.current,
                    hidden: pageIsHidden(),
                    permission: notificationPermission(),
                    enabled: readNotifyPref(),
                    botName: namesRef.current.get(botId) || '',
                    seen: notifiedRef.current,
                    openPath: (path) => navigateRef.current(path),
                  });
                } catch {
                  /* 系统通知失败不影响轨和会话 */
                }
              }
              listenersRef.current.forEach((listener) => {
                try {
                  listener(event);
                } catch {
                  /* 单个页面的处理失败不影响轨 */
                }
              });
            },
          });
          clean = true;
          attempt = 0;
        } catch (err) {
          if (stopped || controller.signal.aborted || isStreamAbort(err, controller.signal)) return;
          if (err?.status === 401 || err?.status === 403) return;
          attempt += 1;
        }
        if (stopped || controller.signal.aborted) return;
        const delay = clean ? 500 : Math.min(15000, 500 * (2 ** Math.min(attempt, 5)));
        await sleep(delay, controller.signal);
      }
    })();

    return () => {
      stopped = true;
      controller.abort();
    };
  }, []);

  useEffect(() => {
    const container = globalThis.navigator?.serviceWorker;
    if (!container?.addEventListener) return undefined;
    const onMessage = (event) => {
      const data = event?.data;
      if (!data || data.type !== 'mybot-push-open') return;
      const path = String(data.path || '');
      if (!isPushOpenPath(path)) return;
      navigateRef.current(path);
    };
    container.addEventListener('message', onMessage);
    return () => container.removeEventListener('message', onMessage);
  }, []);

  const value = useMemo(() => ({
    activity,
    isBusy: (botId) => isBotBusy(activity, botId),
    isUnread: (botId) => isBotUnread(activity, botId),
    markFocused,
    subscribe,
    rememberBots,
  }), [activity, markFocused, subscribe, rememberBots]);

  return (
    <BotActivityContext.Provider value={value}>
      {children}
    </BotActivityContext.Provider>
  );
}

const fallback = {
  activity: emptyBotActivity(),
  isBusy: () => false,
  isUnread: () => false,
  markFocused: () => {},
  subscribe: () => () => {},
  rememberBots: () => {},
};

export function useBotActivity() {
  return useContext(BotActivityContext) || fallback;
}
