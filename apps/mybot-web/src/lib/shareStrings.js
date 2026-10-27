const ZH = {
  'common.close': '关闭',
  'common.submitting': '提交中…',
  'chat.copyFailed': '复制失败',
  'chat.share.selectTitle': '选择要分享的轮次',
  'chat.share.selectAll': '全选',
  'chat.share.clearSelection': '取消',
  'chat.share.createLink': '创建分享链接',
  'chat.share.selectedCount': '已选 {count} 轮',
  'chat.share.messageCount': '{count} 条消息',
  'chat.share.untitledTurn': '未命名轮次',
  'chat.share.confirmTitle': '创建分享链接',
  'chat.share.privacyHint':
    '任何获得链接的人都可以查看你分享的对话，请检查是否包含敏感或隐私内容。你可以随时在设置中管理被分享的链接。',
  'chat.share.createAndCopy': '创建并复制',
  'chat.share.copiedDone': '✓ 已复制',
  'chat.share.createFailed': '创建分享链接失败',
  'chat.share.emptyTurns': '当前会话还没有可分享的轮次',
  'chat.share.needSelection': '请至少选择一轮对话',
  'chat.share.missingIds': '对话仍在同步，请稍后重试',
  'chat.share.missingSession': '当前没有可分享的会话',
  'chat.share.linkLabel': '分享链接',
};

export function useShareTranslation() {
  const t = (key, params = {}) => {
    let text = ZH[key] || key;
    Object.entries(params).forEach(([name, value]) => {
      text = text.replace(new RegExp(`\\{${name}\\}`, 'g'), String(value));
    });
    return text;
  };
  return { t, language: 'zh' };
}
