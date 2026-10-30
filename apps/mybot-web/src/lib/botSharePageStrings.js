const messages = {
  zh: {
    title: '我的分享', intro: '管理这个 Bot 的公开 Page 分享。停止分享后，原链接将无法访问。',
    loading: '正在加载分享…', empty: '还没有分享', emptyHint: '在 Page 阅读器中点击分享，即可生成公开链接。',
    active: '分享中', revoked: '已停止', created: '创建于', unknownDate: '时间未知',
    copy: '复制链接', copied: '链接已复制', copyFailed: '复制失败，请重试或手动复制下方链接。',
    open: '打开分享', stop: '停止分享', remove: '删除记录', cancel: '取消',
    stopTitle: '停止这次分享？', stopHint: '停止后，所有拿到此链接的人都将无法继续访问。原 Page 不受影响。',
    deleteTitle: '删除这条分享记录？', deleteHint: '公开链接会立即失效。这里只删除分享记录，不会删除原 Page 或资料库文件。',
    confirmStop: '确认停止', confirmDelete: '确认删除', stopped: '分享已停止', deleted: '分享记录已删除',
    working: '正在处理…', retry: '重试', refresh: '刷新', loadFailed: '无法加载分享列表，请重试。',
    actionFailed: '操作未完成，请重试。', publicLabel: '公开分享的 Page',
    publicLoading: '正在打开分享…', unavailable: '此分享暂不可用',
    unavailableHint: '链接可能已失效，或分享者已停止分享。',
    publicError: '暂时无法打开分享', publicErrorHint: '请检查网络连接后重试。',
    untitled: '未命名 Page', sourceNote: '这是分享时保存的内容快照。',
    hiddenImage: '此图片未公开', home: 'InvstBot 首页',
  },
  en: {
    title: 'My shares', intro: 'Manage this Bot’s public Page shares. Stopping a share makes its link unavailable.',
    loading: 'Loading shares…', empty: 'No shares yet', emptyHint: 'Share a Page from its reader to create a public link.',
    active: 'Active', revoked: 'Stopped', created: 'Created', unknownDate: 'Unknown date',
    copy: 'Copy link', copied: 'Link copied', copyFailed: 'Could not copy. Retry or copy the link below manually.',
    open: 'Open share', stop: 'Stop sharing', remove: 'Delete record', cancel: 'Cancel',
    stopTitle: 'Stop this share?', stopHint: 'Anyone with this link will lose access. The original Page is not affected.',
    deleteTitle: 'Delete this share record?', deleteHint: 'The public link will stop working. Only the share record is deleted, not the original Page or library file.',
    confirmStop: 'Stop sharing', confirmDelete: 'Delete record', stopped: 'Sharing stopped', deleted: 'Share record deleted',
    working: 'Working…', retry: 'Retry', refresh: 'Refresh', loadFailed: 'Could not load shares. Please retry.',
    actionFailed: 'The action did not finish. Please retry.', publicLabel: 'Publicly shared Page',
    publicLoading: 'Opening share…', unavailable: 'This share is unavailable',
    unavailableHint: 'The link may have expired or its owner may have stopped sharing.',
    publicError: 'Could not open this share', publicErrorHint: 'Check your connection and try again.',
    untitled: 'Untitled Page', sourceNote: 'A snapshot of the content when it was shared.',
    hiddenImage: 'This image is not public', home: 'InvstBot home',
  },
};

export function botSharePageText(language, key) {
  return messages[language === 'en' ? 'en' : 'zh'][key] || messages.zh[key] || key;
}

export function formatBotShareDate(value, language) {
  let text = String(value || '').trim();
  if (!text) return '';
  if (/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d/.test(text) && !/(?:Z|[+-]\d\d:\d\d)$/i.test(text)) {
    text = text.replace(' ', 'T') + 'Z';
  }
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat(language === 'en' ? 'en' : 'zh-CN', {
    dateStyle: 'medium', timeStyle: 'short',
  }).format(date);
}
