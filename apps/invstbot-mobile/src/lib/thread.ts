import { normalizeApproval, type Approval } from './liveTurn.ts';

/** Server run rows (GET /api/v1/bots/{id}/runs) → chat bubbles. */

export type Run = {
  id: number;
  bot_id: number;
  status: string;
  origin?: string;
  user_message?: string;
  answer?: string;
  error?: string;
  created_at?: string;
  task_approvals?: unknown[];
  micro_apps?: unknown[];
};

export type MicroAppCard = { cardId: string; appId: string; title: string; sharePath: string; published: boolean };

export type Bubble =
  | { key: string; role: 'user'; runId: number; text: string }
  | {
      key: string;
      role: 'bot';
      runId: number;
      text: string;
      status: string;
      approvals: Approval[];
      microApps: MicroAppCard[];
    };

const SHARE_PATH = /^\/micro-share\/[A-Za-z0-9_-]{1,256}$/;
const APP_ID = /^[a-f0-9]{32}$/;

export function microAppCards(run: Run): MicroAppCard[] {
  const out: MicroAppCard[] = [];
  for (const raw of Array.isArray(run.micro_apps) ? run.micro_apps : []) {
    if (!raw || typeof raw !== 'object') continue;
    const card = raw as Record<string, unknown>;
    const app = (card.app && typeof card.app === 'object' ? card.app : null) as Record<string, unknown> | null;
    if (card.type !== 'micro_app' || !card.card_id || !app || !APP_ID.test(String(app.app_id || ''))) continue;
    const sharePath = String(app.share_path || '');
    out.push({
      cardId: String(card.card_id),
      appId: String(app.app_id),
      title: String(app.title || '微投研'),
      sharePath: SHARE_PATH.test(sharePath) ? sharePath : '',
      published: Number(app.published_version) > 0,
    });
  }
  return out;
}

export const STATUS_NOTE: Record<string, string> = {
  failed: '这次没有完成，可以换个说法再试。',
  cancelled: '已停止。',
  canceled: '已停止。',
};

export function bubblesFromRuns(runs: Run[]): Bubble[] {
  const out: Bubble[] = [];
  for (const run of runs) {
    const userText = String(run.user_message || '').trim();
    if (userText) out.push({ key: `u${run.id}`, role: 'user', runId: run.id, text: userText });
    const approvals = (run.task_approvals || []).map(normalizeApproval).filter((item): item is Approval => item !== null);
    const answer = String(run.answer || '').trim();
    const text = answer || STATUS_NOTE[run.status] || '';
    const microApps = microAppCards(run);
    if (text || approvals.length || microApps.length || run.status === 'running' || run.status === 'queued') {
      out.push({ key: `b${run.id}`, role: 'bot', runId: run.id, text, status: run.status, approvals, microApps });
    }
  }
  return out;
}

/** Merges a fetched page into the thread; the fetched copy of a run wins. */
export function mergeRuns(current: Run[], incoming: Run[]): Run[] {
  const byId = new Map<number, Run>();
  for (const run of [...current, ...incoming]) byId.set(run.id, { ...byId.get(run.id), ...run });
  return [...byId.values()].sort((a, b) => a.id - b.id);
}

export function newClientRequestId(): string {
  const random = Math.random().toString(36).slice(2, 10);
  return `m-${Date.now().toString(36)}-${random}`;
}
