import { api } from './client.js';
export function editorApi(botId, taskId) {
  const path = `/mybots/${encodeURIComponent(botId)}/schedules/${encodeURIComponent(taskId)}/editor`;
  return {
    get: () => api.get(path),
    update: (body) => api.patch(path, body),
    run: () => api.post(`${path}/run`, {}),
    cancel: () => api.post(`/automations/${encodeURIComponent(taskId)}/cancel`, {}),
    listRuns: () => api.get(`/automations/runs?task_id=${encodeURIComponent(taskId)}&limit=1`),
    runDetail: (runId) => api.get(`/automations/runs/${encodeURIComponent(runId)}/detail`),
    runFile: (runId, file) => api.get(`/automations/runs/${encodeURIComponent(runId)}/file?path=${encodeURIComponent(file)}`),
    signals: () => api.get(`/automations/${encodeURIComponent(taskId)}/signals`),
    testWatch: () => api.post(`/mybots/${encodeURIComponent(botId)}/schedules/${encodeURIComponent(taskId)}/watch-test`, {}),
  };
}
