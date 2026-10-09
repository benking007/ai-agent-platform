export function artifactMetaFromEvents(events) {
  for (const event of [...(events || [])].reverse()) {
    if (event?.kind === 'artifact' && event.md_rel && event.html_rel) {
      return {
        title: event.title || '分析报告',
        md_rel: event.md_rel,
        html_rel: event.html_rel,
      };
    }
  }
  return null;
}

export function extractArtifactMeta(message) {
  if (message?.artifact?.md_rel && message?.artifact?.html_rel) {
    return message.artifact;
  }
  return artifactMetaFromEvents(message?.events);
}

export function messageHasArtifact(message) {
  return extractArtifactMeta(message) != null;
}

// 实时新生成的消息可能没有 id；用 id 优先、数组位置兜底，
// 保证同一会话内第一条带产物的消息能被稳定识别。
export function artifactMessageKey(message, index) {
  return message?.id != null ? String(message.id) : `index:${index}`;
}

// 返回会话中第一张产物所在消息的稳定标识；没有产物返回 null。
export function firstArtifactMessageKey(messages = []) {
  for (let index = 0; index < messages.length; index += 1) {
    if (messageHasArtifact(messages[index])) {
      return artifactMessageKey(messages[index], index);
    }
  }
  return null;
}
