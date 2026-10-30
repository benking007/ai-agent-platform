import {
  isConflictError,
  normalizeRunsPayload,
  runEffectiveStatus,
  runStatusTone,
} from './automationUtils.js';
import { deserializeGraph, serializeGraph } from './workflowGraph.js';

export const CANVAS_RUN_POLL_MS = 2500;

export function pickLatestRun(payload) {
  const { runs } = normalizeRunsPayload(payload);
  return runs[0] || null;
}

export function runRecordId(run) {
  if (!run || typeof run !== 'object') return '';
  return run.run_id ?? run.id ?? '';
}

export function createdTaskId(row) {
  if (row == null || typeof row !== 'object') return '';
  const id = row.id ?? row.task_id;
  return id == null || id === '' ? '' : String(id);
}

export function isCanvasRunActive(run) {
  return runStatusTone(runEffectiveStatus(run)) === 'running';
}

export function runHasArtifact(run) {
  if (!run || typeof run !== 'object') return false;
  if (runStatusTone(runEffectiveStatus(run)) !== 'success') return false;
  if (run.output_path || run.output_name || run.report_path) return true;
  return Array.isArray(run.artifacts) && run.artifacts.length > 0;
}

export function detailHasArtifact(detail) {
  if (!detail || typeof detail !== 'object') return false;
  if (detail.report?.exists || detail.report?.path || detail.report?.excerpt) return true;
  if (detail.run?.output_path) return true;
  return Array.isArray(detail.artifacts) && detail.artifacts.some((item) => item && item.path);
}

export function editorDirtySnapshot(state = {}) {
  return JSON.stringify({
    editorMode: state.editorMode || '',
    name: String(state.name || ''),
    description: String(state.description || ''),
    symbols: String(state.symbols || ''),
    planType: state.planType || '',
    freq: state.freq || '',
    time: state.time || '',
    weekdays: Array.isArray(state.weekdays) ? [...state.weekdays] : [],
    cronExpr: state.cronExpr || '',
    enabled: state.enabled !== false,
    notifyChannel: state.notifyChannel || '',
    prompt: String(state.prompt || ''),
    graph: serializeGraph(deserializeGraph(state.graph)),
    logic: state.logic || '',
    action: state.action || '',
    conds: state.conds && typeof state.conds === 'object' ? state.conds : {},
    customCondition: String(state.customCondition || ''),
  });
}

export function isEditorDirty(snapshot, state, { isNew = false } = {}) {
  if (isNew) return true;
  return editorDirtySnapshot(state) !== String(snapshot || '');
}

export function cancelErrorKey(err) {
  if (isConflictError(err)) return 'workflowRun.cancelIdle';
  if (err && typeof err === 'object' && (err.status == null || err.status === 0)) {
    return 'workflowRun.cancelNetwork';
  }
  if (!err) return 'workflowRun.cancelNetwork';
  return 'workflowRun.cancelFailed';
}

export function previewRunRef(run) {
  const id = runRecordId(run);
  if (!id) return null;
  return {
    run_id: id,
    task_name: run.task_name || run.name || '',
    task_id: run.task_id,
  };
}
