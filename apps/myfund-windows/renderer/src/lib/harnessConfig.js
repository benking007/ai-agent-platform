const FALLBACK_GROUP_DESCRIPTIONS = Object.freeze({
  general_data_web: '结构化数据与公开 Web 双源取数（只读）。',
  research_news: '研报、公告与内部新闻；新闻结论需与公开 Web 双源核验（只读）。',
});

function fallbackToolGroups(automationDocument) {
  const enabled = automationDocument?.config?.tool_groups || {};
  const groups = Array.isArray(automationDocument?.available_tool_groups)
    ? automationDocument.available_tool_groups
    : [];
  return groups.map((group) => ({
    name: group.key,
    enabled: enabled[group.key] !== false,
    members: Array.isArray(group.tools) ? group.tools : [],
    description: FALLBACK_GROUP_DESCRIPTIONS[group.key] || '子代理只读工具组。',
  }));
}

export function normalizeHarnessDocuments(payload) {
  if (!payload?.chat_gate || !payload?.automation_engine) {
    throw new TypeError('invalid harness config payload');
  }
  return {
    chatGate: payload.chat_gate,
    automationEngine: payload.automation_engine,
    toolGroups: Array.isArray(payload.tool_groups)
      ? payload.tool_groups.map((group) => ({
          name: group.name,
          enabled: group.enabled !== false,
          members: Array.isArray(group.members) ? group.members : [],
          description: group.description || '',
        }))
      : fallbackToolGroups(payload.automation_engine),
    usedFallback: false,
  };
}

export async function loadHarnessDocuments({ getAggregate, getChatGate, getAutomation }) {
  try {
    return normalizeHarnessDocuments(await getAggregate());
  } catch (aggregateError) {
    const [chatGate, automationEngine] = await Promise.all([
      getChatGate(),
      getAutomation(),
    ]);
    return {
      chatGate,
      automationEngine,
      toolGroups: fallbackToolGroups(automationEngine),
      usedFallback: true,
      aggregateError,
    };
  }
}
