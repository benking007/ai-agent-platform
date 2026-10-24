import { setToken } from '../api.js';

const ASK = [
  '先确认提醒方向。',
  '',
  '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破","涨到 20 元"],"allow_custom":true}}',
].join('\n');

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

export function installDemoSession() {
  if (!import.meta.env.DEV) return;
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams(window.location.search);
  if (!params.has('demo')) return;

  setToken('demo-token');

  const bots = [
    { id: '1', name: '盘前助手', enabled: true, persona: '盘前看公告和量能' },
    { id: '2', name: '持仓提醒', enabled: true, persona: '盯价格和提醒' },
  ];
  const runs = {
    1: [
      {
        id: 11,
        status: 'succeeded',
        created_at: '09:12',
        user_message: '今天有公告吗',
        answer: '**结论**：盘前没有新公告。\n\n- 标的：600570\n- 关注开盘量能，不要追第一波',
      },
      {
        id: 12,
        status: 'succeeded',
        created_at: '09:14',
        user_message: '到了 20 块提醒我',
        answer: ASK,
      },
    ],
    2: [],
  };

  const original = window.fetch.bind(window);
  window.fetch = async (url, options = {}) => {
    const path = String(url);
    const method = String(options.method || 'GET').toUpperCase();
    if (path === '/api/mybots' && method === 'GET') {
      return jsonResponse({ bots });
    }
    if (path === '/api/mybots' && method === 'POST') {
      const body = JSON.parse(options.body || '{}');
      const bot = {
        id: String(Date.now()),
        name: body.name || '未命名',
        enabled: body.enabled !== false,
        persona: body.persona || '',
      };
      bots.push(bot);
      runs[bot.id] = [];
      return jsonResponse(bot);
    }
    const runsMatch = path.match(/^\/api\/mybots\/([^/]+)\/runs$/);
    if (runsMatch && method === 'GET') {
      return jsonResponse({ runs: runs[runsMatch[1]] || [] });
    }
    const sendMatch = path.match(/^\/api\/mybots\/([^/]+)\/messages$/);
    if (sendMatch && method === 'POST') {
      const body = JSON.parse(options.body || '{}');
      const list = runs[sendMatch[1]] || (runs[sendMatch[1]] = []);
      list.push({
        id: Date.now(),
        status: 'running',
        created_at: '刚刚',
        user_message: body.text || '',
        answer: '',
      });
      return jsonResponse({ ok: true });
    }
    return original(url, options);
  };
}
