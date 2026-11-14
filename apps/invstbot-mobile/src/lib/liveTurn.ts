/**
 * Live state of one streaming run. Same block semantics as mybot-web
 * (step / answer_delta / answer_reset / task_approval / done), no DOM.
 */

export type Approval = { approval_id: number; title: string; summary: string; status: string };

export type LiveTurn = {
  runId: number;
  lastSeq: number;
  status: 'streaming' | 'done';
  outcome: string;
  activity: string;
  answer: string;
  approvals: Approval[];
};

export const ACTIVITY_LIMIT = 60;

export function startTurn(runId: number): LiveTurn {
  return { runId, lastSeq: 0, status: 'streaming', outcome: '', activity: '正在思考…', answer: '', approvals: [] };
}

function clip(text: string, limit: number): string {
  const flat = text.replace(/\s+/g, ' ').trim();
  return flat.length <= limit ? flat : `${flat.slice(0, limit - 1)}…`;
}

export function normalizeApproval(raw: unknown): Approval | null {
  if (!raw || typeof raw !== 'object') return null;
  const card = raw as Record<string, unknown>;
  const id = Number(card.approval_id ?? card.id);
  if (!Number.isInteger(id) || id <= 0) return null;
  return {
    approval_id: id,
    title: String(card.title || '任务确认'),
    summary: String(card.summary || card.message || '').trim(),
    status: String(card.status || 'pending').toLowerCase(),
  };
}

function mergeApproval(list: Approval[], next: Approval): Approval[] {
  const others = list.filter((item) => item.approval_id !== next.approval_id);
  return [...others, next];
}

function stepActivity(data: Record<string, unknown>, current: string): string {
  const step = String(data.step || '');
  const text = String(data.text || '');
  if (step === 'think') {
    if (data.partial) return clip(`${current === '正在思考…' ? '' : current}${text}`, ACTIVITY_LIMIT) || current;
    return clip(text, ACTIVITY_LIMIT) || current;
  }
  if (step === 'tool') return clip(`正在调用：${String(data.label || text || '工具')}`, ACTIVITY_LIMIT);
  if (step === 'plan') return clip(`计划：${text}`, ACTIVITY_LIMIT);
  if (step === 'todo') return clip(`进行中：${text}`, ACTIVITY_LIMIT);
  if (step === 'error') return clip(text || '出错了', ACTIVITY_LIMIT);
  return current;
}

/** Applies one SSE event. Events at or below lastSeq are replays and are ignored. */
export function applyEvent(turn: LiveTurn, kind: string, data: Record<string, unknown>): LiveTurn {
  const seq = Number(data.seq) || 0;
  if (seq && seq <= turn.lastSeq) return turn;
  const next: LiveTurn = { ...turn, lastSeq: seq || turn.lastSeq };
  switch (String(data.kind || kind)) {
    case 'step':
      next.activity = stepActivity(data, turn.activity);
      return next;
    case 'answer_delta':
      next.answer = turn.answer + String(data.text || '');
      return next;
    case 'answer_reset':
      next.answer = '';
      return next;
    case 'task_approval': {
      const card = normalizeApproval(data.card);
      if (card) next.approvals = mergeApproval(turn.approvals, card);
      return next;
    }
    case 'done':
      next.status = 'done';
      next.outcome = String(data.status || 'succeeded');
      if (typeof data.answer === 'string' && data.answer) next.answer = data.answer;
      next.activity = '';
      return next;
    default:
      return next;
  }
}

export function isActiveStatus(status: string): boolean {
  return status === 'running' || status === 'queued';
}
