import test from 'node:test';
import assert from 'node:assert/strict';
import {
  cancelErrorKey,
  createdTaskId,
  editorDirtySnapshot,
  isCanvasRunActive,
  isEditorDirty,
  pickLatestRun,
  previewRunRef,
  runHasArtifact,
  runRecordId,
} from './workflowCanvasRun.js';
import { createDefaultWorkflowGraph } from './workflowGraph.js';

test('pickLatestRun reads the first listRuns item', () => {
  assert.equal(pickLatestRun({ runs: [{ id: 9, status: 'running' }] }).id, 9);
  assert.equal(pickLatestRun([]), null);
});

test('createdTaskId accepts id or task_id', () => {
  assert.equal(createdTaskId({ id: 12 }), '12');
  assert.equal(createdTaskId({ task_id: 'wf-1' }), 'wf-1');
  assert.equal(createdTaskId({}), '');
});

test('run activity and artifact flags follow listRuns rows', () => {
  assert.equal(isCanvasRunActive({ status: 'running' }), true);
  assert.equal(isCanvasRunActive({ status: 'pending' }), true);
  assert.equal(isCanvasRunActive({ status: 'success' }), false);
  assert.equal(runHasArtifact({ status: 'success', output_path: 'final/report.md' }), true);
  assert.equal(runHasArtifact({ status: 'success' }), false);
  assert.equal(runHasArtifact({ status: 'running', output_path: 'x' }), false);
  assert.equal(runRecordId({ run_id: 3, id: 8 }), 3);
  assert.deepEqual(previewRunRef({ id: 8, task_name: 'A' }), { run_id: 8, task_name: 'A', task_id: undefined });
});

test('dirty snapshot treats new tasks as dirty and ignores identical edits', () => {
  const graph = createDefaultWorkflowGraph();
  const state = { name: 'A', graph, prompt: '', editorMode: 'workflow' };
  const snap = editorDirtySnapshot(state);
  assert.equal(isEditorDirty(snap, state), false);
  assert.equal(isEditorDirty(snap, state, { isNew: true }), true);
  assert.equal(isEditorDirty(snap, { ...state, name: 'B' }), true);
});

test('cancel errors map 409 and network to workflowRun keys', () => {
  assert.equal(cancelErrorKey({ status: 409 }), 'workflowRun.cancelIdle');
  assert.equal(cancelErrorKey({ status: 0 }), 'workflowRun.cancelNetwork');
  assert.equal(cancelErrorKey(undefined), 'workflowRun.cancelNetwork');
  assert.equal(cancelErrorKey({ status: 404 }), 'workflowRun.cancelFailed');
});
