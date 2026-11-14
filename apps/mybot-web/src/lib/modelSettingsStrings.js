const copy = {
  zh: {
    models: '模型', intro: '接入你自己的 OpenAI 兼容模型与 API Key。使用自带模型的对话，以及会话摘要、提示词草稿、通知摘要等辅助调用，都由你的模型服务商计费，不消耗平台点数。',
    defaultModel: '默认模型', defaultModelHint: '新对话默认使用的模型。', platformDefault: '平台默认（消耗点数）',
    botModels: '按 Bot 指定', botModelsHint: '为单个 Bot 覆盖默认模型。', followDefault: '跟随默认模型', noBots: '还没有 Bot。',
    providers: '模型提供商', addProvider: '添加提供商', editProvider: '编辑提供商', noProviders: '还没有配置自带模型。',
    providerName: '名称', providerKind: '类型', baseUrl: 'Base URL', apiKey: 'API Key', apiKeyKeep: '留空则保留当前 Key',
    kind_openai_compatible: 'OpenAI 兼容', kind_deepseek: 'DeepSeek', kind_glm: '智谱 GLM',
    keySaved: 'Key 已加密保存', probe: '检测连接', probing: '正在检测…', probeOk: '连接正常，可用模型 {count} 个。', probeFailed: '检测失败：{error}',
    models_: '模型', addModel: '添加模型', modelLabel: '显示名', modelName: '模型名', modelNameHint: '与服务商文档中的模型 ID 一致，例如 gpt-4.1。',
    contextTokens: '上下文 token', maxTokens: '最大输出 token', test: '测试', testing: '正在测试…', testOk: '调用成功，耗时 {ms} ms。', testFailed: '调用失败：{error}',
    enable: '启用', disable: '停用', disabled: '已停用', remove: '删除', cancel: '取消', create: '保存', save: '保存', saving: '正在保存…', saved: '已保存',
    confirmDeleteProvider: '删除提供商「{name}」及其全部模型？使用它的 Bot 会改回默认模型。', confirmDeleteModel: '删除模型「{name}」？',
    loading: '正在加载…', loadFailed: '暂时无法加载模型设置，请重试。', retry: '重试', saveFailed: '未能保存，请重试。',
    providerNameInvalid: '请填写不超过 64 个字符的名称。', providerKindInvalid: '请选择提供商类型。', baseUrlInvalid: 'Base URL 须为 https 地址，且不含账号、查询参数。',
    apiKeyInvalid: 'API Key 须为 8–512 个字符且不含空格。', modelLabelInvalid: '请填写不超过 64 个字符的显示名。', modelNameInvalid: '请填写模型名（不含空格）。',
    securityNote: 'API Key 仅在服务端加密存储，保存后不会再显示；地址只允许公网 https。',
    vision: '识图', visionHint: '模型能读取图片时勾选。未开启时，带图片的消息会改用平台模型回答（消耗点数）。', visionOn: '开启识图', visionOff: '关闭识图',
  },
  en: {
    models: 'Models', intro: 'Bring your own OpenAI-compatible model and API key. Chats on your own model, and helper calls such as conversation summaries, prompt drafts and notification summaries, are billed by your provider and do not use platform points.',
    defaultModel: 'Default model', defaultModelHint: 'Used for new conversations.', platformDefault: 'Platform default (uses points)',
    botModels: 'Per-bot model', botModelsHint: 'Override the default model for a single bot.', followDefault: 'Use default model', noBots: 'No bots yet.',
    providers: 'Providers', addProvider: 'Add provider', editProvider: 'Edit provider', noProviders: 'No models of your own yet.',
    providerName: 'Name', providerKind: 'Type', baseUrl: 'Base URL', apiKey: 'API key', apiKeyKeep: 'Leave empty to keep the current key',
    kind_openai_compatible: 'OpenAI compatible', kind_deepseek: 'DeepSeek', kind_glm: 'Zhipu GLM',
    keySaved: 'Key stored encrypted', probe: 'Check connection', probing: 'Checking…', probeOk: 'Connected, {count} models available.', probeFailed: 'Check failed: {error}',
    models_: 'Models', addModel: 'Add model', modelLabel: 'Display name', modelName: 'Model name', modelNameHint: 'The model ID from your provider’s docs, for example gpt-4.1.',
    contextTokens: 'Context tokens', maxTokens: 'Max output tokens', test: 'Test', testing: 'Testing…', testOk: 'Responded in {ms} ms.', testFailed: 'Call failed: {error}',
    enable: 'Enable', disable: 'Disable', disabled: 'Disabled', remove: 'Delete', cancel: 'Cancel', create: 'Save', save: 'Save', saving: 'Saving…', saved: 'Saved',
    confirmDeleteProvider: 'Delete provider “{name}” and all its models? Bots using it fall back to the default model.', confirmDeleteModel: 'Delete model “{name}”?',
    loading: 'Loading…', loadFailed: 'Could not load model settings. Please retry.', retry: 'Retry', saveFailed: 'Could not save. Please retry.',
    providerNameInvalid: 'Enter a name up to 64 characters.', providerKindInvalid: 'Choose a provider type.', baseUrlInvalid: 'Base URL must be https with no credentials or query.',
    apiKeyInvalid: 'API key must be 8–512 characters with no spaces.', modelLabelInvalid: 'Enter a display name up to 64 characters.', modelNameInvalid: 'Enter a model name without spaces.',
    securityNote: 'API keys are encrypted on the server and never shown again; only public https endpoints are allowed.',
    vision: 'Vision', visionHint: 'Tick if the model can read images. Otherwise messages with images are answered by the platform model (uses points).', visionOn: 'Enable vision', visionOff: 'Disable vision',
  },
};

export function modelSettingsText(language, key, params = {}) {
  const template = copy[language === 'en' ? 'en' : 'zh'][key] || key;
  return template.replace(/\{(\w+)\}/g, (match, name) => (name in params ? String(params[name]) : match));
}
