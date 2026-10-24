export function itemsForRun(run) {
  const user = { role: 'user', text: String(run?.user_message || '') };
  const status = String(run?.status || '');
  if (status === 'running' || status === 'queued') {
    return [user, { role: 'status', text: '正在处理' }];
  }
  const answer = String(run?.answer || '').trim();
  if (answer) return [user, { role: 'bot', text: answer }];
  if (status === 'failed') {
    return [user, { role: 'bot', text: String(run?.error || '这次没有完成。') }];
  }
  return [user];
}

export function threadItems(runs) {
  return (Array.isArray(runs) ? runs : []).flatMap(itemsForRun);
}
