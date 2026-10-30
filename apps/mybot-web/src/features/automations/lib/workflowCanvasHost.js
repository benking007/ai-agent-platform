const defaults = () => ({
  running: false,
  pending: false,
  hasArtifact: false,
  onRun: undefined,
  onCancel: undefined,
  onPreviewArtifact: undefined,
  scriptFields: {},
  applyGateField: undefined,
});

let host = defaults();

/** Editor writes this each render; the canvas reads it without extra React Flow props. */
export function bindWorkflowCanvasHost(next = {}) {
  host = { ...defaults(), ...next };
  return host;
}

export function readWorkflowCanvasHost() {
  return host;
}

export function resetWorkflowCanvasHost() {
  host = defaults();
  return host;
}
