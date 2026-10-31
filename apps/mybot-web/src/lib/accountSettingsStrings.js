const copy = {
  zh: {
    settings: '设置', general: '通用', account: '账户', appearance: '外观', manage: '管理', close: '关闭', profile: '个人资料', points: '点数与账单',
    theme: '主题', light: '浅色', dark: '深色', system: '跟随系统', language: '语言', timezone: '时区', timezoneAuto: '使用当前设备时区', timezoneCustom: '自定义时区',
    timezoneHint: '用于提醒、日程与时间展示。', timezoneInvalid: '请输入有效时区，例如 Asia/Shanghai。', save: '保存', saving: '正在保存…', saved: '已保存', retry: '重试', loading: '正在加载…',
    loadFailed: '暂时无法加载，请重试。', saveFailed: '未能保存，请重试。', name: '姓名', email: '登录邮箱', avatar: '头像', avatarText: '文字', avatarImage: '图片', avatarColor: '头像颜色',
    upload: '上传图片', uploadHint: '支持 PNG、JPEG、WebP，最大 5 MB。', avatarInvalid: '请选择 PNG、JPEG 或 WebP 图片，最大 5 MB。', profileRequired: '请填写姓名和头像文字。',
    emailChange: '更换邮箱', emailNew: '新邮箱', emailCode: '邮箱验证码', emailSend: '发送验证码', emailVerify: '验证并更换', emailResend: '重新发送', emailSent: '验证码已发送到新邮箱。', emailInvalid: '请填写有效的新邮箱。', emailCodeInvalid: '请输入 6 至 8 位邮箱验证码。', emailFailed: '暂时未能更换邮箱，请检查验证码后重试。',
    password: '修改密码', passwordSet: '设置密码', oldPassword: '当前密码', newPassword: '新密码', confirmPassword: '确认新密码', passwordPolicy: '密码须为 8 至 128 位，且包含字母与数字。', passwordRequired: '请填写完整的密码信息。', passwordMismatch: '两次输入的新密码不一致。', passwordFailed: '未能修改，请检查当前密码后重试。', passwordSaved: '密码已更新。', passwordRelogin: '密码已更新，请重新登录。', signInAgain: '重新登录',
    linkedAccounts: '关联账户', googleLinked: '已关联', googleUnlinked: '未关联', googleHint: '使用 Google 登录后可关联此账户。', logout: '退出登录',
    balance: '可用点数', granted: '累计获得', consumed: '累计消耗', recharged: '累计充值', recharge: '充值', rechargeTitle: '点数充值', rechargeHint: '选择充值金额', rechargePoints: '点数', rechargeFailed: '充值页面未能打开，请重试。', checkoutLoading: '正在打开充值页面…', checkoutFallback: '在新窗口打开', checkoutHint: '如页面未显示，可在新窗口继续。', refresh: '刷新余额',
    transactions: '交易记录', allTypes: '全部类型', consume: '消耗', grant: '获得', admin_adjust: '账户调整', transactionUnknown: '其他', dateFrom: '开始日期', dateTo: '结束日期', minPoints: '最小点数', maxPoints: '最大点数', filter: '筛选', date: '时间', type: '类型', model: '模型', input: '输入 token', output: '输出 token', amount: '点数', note: '备注', emptyTransactions: '暂无交易记录', previous: '上一页', next: '下一页', transactionLoadFailed: '暂时无法加载账单，请重试。', filtersInvalid: '请检查日期和点数范围。',
  },
  en: {
    settings: 'Settings', general: 'General', account: 'Account', appearance: 'Appearance', manage: 'Manage', close: 'Close', profile: 'Profile', points: 'Points & billing',
    theme: 'Theme', light: 'Light', dark: 'Dark', system: 'System', language: 'Language', timezone: 'Time zone', timezoneAuto: 'Use this device’s time zone', timezoneCustom: 'Custom time zone',
    timezoneHint: 'Used for reminders, schedules and displayed times.', timezoneInvalid: 'Enter a valid time zone, for example Asia/Shanghai.', save: 'Save', saving: 'Saving…', saved: 'Saved', retry: 'Retry', loading: 'Loading…',
    loadFailed: 'Could not load. Please retry.', saveFailed: 'Could not save. Please retry.', name: 'Name', email: 'Sign-in email', avatar: 'Avatar', avatarText: 'Text', avatarImage: 'Image', avatarColor: 'Avatar color',
    upload: 'Upload image', uploadHint: 'PNG, JPEG or WebP, up to 5 MB.', avatarInvalid: 'Choose a PNG, JPEG or WebP image, up to 5 MB.', profileRequired: 'Enter a name and avatar text.',
    emailChange: 'Change email', emailNew: 'New email', emailCode: 'Email code', emailSend: 'Send code', emailVerify: 'Verify & change', emailResend: 'Send again', emailSent: 'A code was sent to your new email.', emailInvalid: 'Enter a valid new email address.', emailCodeInvalid: 'Enter the 6–8 digit email code.', emailFailed: 'Could not change email. Check the code and retry.',
    password: 'Change password', passwordSet: 'Set password', oldPassword: 'Current password', newPassword: 'New password', confirmPassword: 'Confirm new password', passwordPolicy: 'Use 8–128 characters with letters and numbers.', passwordRequired: 'Complete all password fields.', passwordMismatch: 'The new passwords do not match.', passwordFailed: 'Could not update. Check the current password and retry.', passwordSaved: 'Password updated.', passwordRelogin: 'Password updated. Please sign in again.', signInAgain: 'Sign in again',
    linkedAccounts: 'Linked accounts', googleLinked: 'Linked', googleUnlinked: 'Not linked', googleHint: 'Sign in with Google to link this account.', logout: 'Sign out',
    balance: 'Available points', granted: 'Total granted', consumed: 'Total used', recharged: 'Total recharged', recharge: 'Recharge', rechargeTitle: 'Recharge points', rechargeHint: 'Choose an amount', rechargePoints: 'points', rechargeFailed: 'Could not open checkout. Please retry.', checkoutLoading: 'Opening checkout…', checkoutFallback: 'Open in a new window', checkoutHint: 'If the page does not appear, continue in a new window.', refresh: 'Refresh balance',
    transactions: 'Transactions', allTypes: 'All types', consume: 'Usage', grant: 'Credit', admin_adjust: 'Adjustment', transactionUnknown: 'Other', dateFrom: 'From', dateTo: 'To', minPoints: 'Minimum points', maxPoints: 'Maximum points', filter: 'Filter', date: 'Time', type: 'Type', model: 'Model', input: 'Input tokens', output: 'Output tokens', amount: 'Points', note: 'Note', emptyTransactions: 'No transactions yet', previous: 'Previous', next: 'Next', transactionLoadFailed: 'Could not load billing. Please retry.', filtersInvalid: 'Check the date and points range.',
  },
};

export function accountSettingsText(language, key) { return copy[language === 'en' ? 'en' : 'zh'][key] || key; }
