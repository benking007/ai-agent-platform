/**
 * 用户级订阅在浏览器里的 busy / unread。
 * started 记入该 bot 的进行中 run；finished 去掉这一条，没有别的进行中才离开 busy。
 * 终态时焦点不在这个 bot 上才记未读。同一 run 的 started / finished 各算一次。
 */

export function emptyBotActivity() {
  return { runs: {}, unread: {}, seen: {} };
}

function asState(state) {
  if (state && state.runs && state.unread && state.seen) return state;
  return emptyBotActivity();
}

export function reduceBotActivity(state, event, { focusBotId = null } = {}) {
  const current = asState(state);
  const kind = String(event?.kind || '');
  if (kind !== 'run_started' && kind !== 'run_finished') return current;
  const botId = String(event?.bot_id ?? '');
  const runId = String(event?.run_id ?? '');
  if (!botId || botId === '0' || !runId || runId === '0') return current;
  const seenKey = `${kind}:${runId}`;
  if (kind === 'run_finished' && current.seen[seenKey]) return current;

  const botRuns = { ...(current.runs[botId] || {}) };
  if (kind === 'run_started') {
    if (botRuns[runId] && current.seen[seenKey]) return current;
    botRuns[runId] = true;
    return {
      runs: { ...current.runs, [botId]: botRuns },
      unread: current.unread,
      seen: current.seen[seenKey] ? current.seen : { ...current.seen, [seenKey]: true },
    };
  }

  delete botRuns[runId];
  const runs = { ...current.runs };
  if (Object.keys(botRuns).length) runs[botId] = botRuns;
  else delete runs[botId];
  const focused = focusBotId != null && String(focusBotId) !== '' && String(focusBotId) === botId;
  const unread = focused || current.unread[botId]
    ? current.unread
    : { ...current.unread, [botId]: true };
  return {
    runs,
    unread,
    seen: { ...current.seen, [seenKey]: true },
  };
}

export function clearUnread(state, botId) {
  const current = asState(state);
  if (botId == null || botId === '') return current;
  const key = String(botId);
  if (!current.unread[key]) return current;
  const unread = { ...current.unread };
  delete unread[key];
  return { ...current, unread };
}

export function clearBusy(state) {
  const current = asState(state);
  if (!Object.keys(current.runs).length) return current;
  return { ...current, runs: {} };
}

/**
 * 服务端高水位。本进程重启后 cursor 会小于本地 after，这时必须把游标收回去，
 * 否则新事件的 seq 永远追不上。普通续传仍只往前走。
 */
export function noteEventCursor(after, { gap = false, cursor = 0 } = {}) {
  const current = Number(after) || 0;
  const high = Number(cursor) || 0;
  if (current > high) return { after: high, resetBusy: true };
  return { after: current, resetBusy: Boolean(gap) };
}

export function isBotBusy(state, botId) {
  const runs = asState(state).runs[String(botId)];
  return Boolean(runs && Object.keys(runs).length);
}

export function isBotUnread(state, botId) {
  return Boolean(asState(state).unread[String(botId)]);
}

export function isRailBusy(state, botId, localBusyId = null) {
  if (localBusyId != null && String(localBusyId) !== '' && String(localBusyId) === String(botId)) {
    return true;
  }
  return isBotBusy(state, botId);
}

/**
 * 当前 bot 的 run_started：空闲就挂已有的 per-run stream；已经在跟这一条则忽略。
 * 正在跟另一条时不抢走（用户发消息的流保持原样），记下来等它结束再挂。
 * 用户消息不在这里插空气泡，列表仍由发送路径刷新。
 */
export function planRunStartedFollow({
  focusBotId = null,
  event = null,
  live = null,
  knownRunIds = [],
} = {}) {
  const ignore = { follow: false, insert: false, defer: false, runId: 0 };
  if (String(event?.kind || '') !== 'run_started') return ignore;
  const runId = Number(event?.run_id);
  if (!Number.isFinite(runId) || runId <= 0) return ignore;
  if (focusBotId == null || String(focusBotId) === '' || String(focusBotId) !== String(event?.bot_id ?? '')) {
    return { ...ignore, runId };
  }
  const source = String(event?.source || 'message');
  const known = (knownRunIds || []).some((id) => Number(id) === runId);
  const insert = !known && source !== 'message';
  const openId = live && !live.done ? Number(live.runId) || 0 : 0;
  if (openId && openId === runId) {
    return { follow: false, insert, defer: false, runId, source };
  }
  if (openId && openId !== runId) {
    return { follow: false, insert, defer: true, runId, source };
  }
  return { follow: true, insert, defer: false, runId, source };
}

/**
 * 发送接口晚于切 bot 回来时，只有还停在发出去的那只上才挂 live。
 */
export function shouldApplySendLive({ sentBotId = null, focusBotId = null, runId = null } = {}) {
  const id = Number(runId);
  if (!Number.isFinite(id) || id <= 0) return false;
  if (sentBotId == null || sentBotId === '' || focusBotId == null || focusBotId === '') return false;
  return String(sentBotId) === String(focusBotId);
}

/**
 * 当前流还没结束时先记下一条，结束再挂。
 * 焦点已经换成别的 bot，或记下的 bot 对不上，就丢掉，不能挂到新页面上。
 */
export function planDeferredFollow({ deferred = null, focusBotId = null, live = null } = {}) {
  const runId = Number(deferred?.runId) || 0;
  const botId = deferred?.botId == null || deferred?.botId === '' ? '' : String(deferred.botId);
  if (!runId || !botId) return { attach: false, drop: false, runId: 0, botId: '' };
  if (focusBotId == null || String(focusBotId) === '' || botId !== String(focusBotId)) {
    return { attach: false, drop: true, runId, botId };
  }
  const owned = live && !live.done && String(live.botId ?? '') === botId;
  if (owned) return { attach: false, drop: false, runId, botId };
  return { attach: true, drop: true, runId, botId };
}

export function optimisticRunFromStarted(event) {
  return {
    id: Number(event?.run_id),
    status: 'running',
    origin: String(event?.source || ''),
    user_message: '',
    answer: '',
    created_at: event?.created_at || '',
  };
}

/**
 * 是否值得发系统通知。只认非当前 bot 的 run_finished。
 * 标签页可见、权限不是 granted、或焦点就在这只 bot 上，都返回 false。
 * run_started（含定时/唤醒）不发，避免和终态各弹一次。
 * 设置开关不在这里：未开启时调用方不应构造 Notification。
 */
export function shouldSignalBrowserNotification(event, {
  focusBotId = null,
  hidden = false,
  permission = 'default',
} = {}) {
  if (permission !== 'granted' || !hidden) return false;
  if (String(event?.kind || '') !== 'run_finished') return false;
  const botId = String(event?.bot_id ?? '');
  if (!botId || botId === '0') return false;
  if (focusBotId != null && String(focusBotId) !== '' && String(focusBotId) === botId) return false;
  return true;
}
