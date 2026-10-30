export const botPageShareZh = {
  title: '分享当前 Page',
  page: '当前 Page',
  untitled: '未命名 Page',
  exposure: '将生成当前 Page 文字内容的公开快照。任何获得链接的人都能查看，无需登录。',
  scope: '仅分享这篇 Page 的文字，图片和附件不公开，也不包含其他对话或资料。后续内容修改不会同步到已生成的快照。',
  manage: '你可以在该机器人的分享管理中撤销链接或删除分享记录。',
  confirm: '创建公开链接',
  creating: '正在创建…',
  cancel: '取消',
  close: '关闭',
  created: '公开链接已创建',
  ready: '此链接仅公开上面确认的 Page 快照。',
  link: '分享链接',
  copy: '复制链接',
  copying: '正在复制…',
  copied: '链接已复制',
  manualCopy: '链接已创建，但无法自动复制。请选中下方链接，按 ⌘C 或 Ctrl+C 复制。',
  open: '打开分享页',
  invalidLink: '分享已创建，但链接暂不可用。请关闭窗口，在该机器人的分享管理中查看。',
};

export const botPageShareEn = {
  title: 'Share this Page',
  page: 'Current Page',
  untitled: 'Untitled Page',
  exposure: 'Create a public snapshot of this Page’s text. Anyone with the link can view it without signing in.',
  scope: 'Only this Page’s text is shared, not images, attachments, other conversations or files. Later edits will not change this snapshot.',
  manage: 'You can revoke the link or delete the share record in this bot’s share management.',
  confirm: 'Create public link',
  creating: 'Creating…',
  cancel: 'Cancel',
  close: 'Close',
  created: 'Public link created',
  ready: 'This link only exposes the Page snapshot you confirmed above.',
  link: 'Share link',
  copy: 'Copy link',
  copying: 'Copying…',
  copied: 'Link copied',
  manualCopy: 'The link was created, but automatic copying failed. Select the link below and press ⌘C or Ctrl+C.',
  open: 'Open shared Page',
  invalidLink: 'The share was created, but its link is unavailable. Close this dialog and check this bot’s share management.',
};

export function botPageShareText(language, key) {
  return (language === 'en' ? botPageShareEn : botPageShareZh)[key] || key;
}
