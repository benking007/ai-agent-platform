const MISSING_TOKEN = '没有收到 MCP key。请到 tushare.pro 个人中心 → MCP Server 复制 key，粘贴后再连接。';
const INVALID_TOKEN = 'MCP key 无效。请确认复制的是个人中心「MCP Server」里的完整 key。';
const UNAVAILABLE = '连接服务暂时不可用，请稍后再试。';

export function connectorErrorCopy(raw) {
  const text = String(raw || '').trim();
  const compact = text.replace(/\s+/g, '').toLowerCase();
  if (!text || /failed to fetch|networkerror|load failed/i.test(text)) return UNAVAILABLE;
  if (compact.includes('missing_token') || compact.includes('missingtoken')) return MISSING_TOKEN;
  if (
    text.includes('40101')
    || compact.includes('token不对')
    || compact.includes('invalid_token')
    || compact.includes('invalidtoken')
    || text.includes('token 无效')
  ) return INVALID_TOKEN;
  if (text.startsWith('{') || text.startsWith('[')) return UNAVAILABLE;
  return text;
}

export function connectorAction(item) {
  if (item?.connected) return 'manage';
  const auth = String(item?.auth || '');
  if (auth === 'oauth' || auth === 'url') return 'oauth';
  if ((auth === 'token' || auth === 'api_key') && item?.availability === 'available') {
    return 'credential';
  }
  return 'soon';
}

export function connectorActionLabel(item) {
  const action = connectorAction(item);
  if (action === 'manage') return '管理';
  if (action === 'soon') return '即将推出';
  return '连接';
}
