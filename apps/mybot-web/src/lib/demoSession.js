import { setToken } from '../api.js';

const ASK = [
  '先确认提醒方向。',
  '',
  '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破","涨到 20 元"],"allow_custom":true}}',
].join('\n');

const REPORT = [
  '# 贵州茅台深度分析',
  '',
  '估值与资金面共振，短线观望为主，等待回调后再看多头接力。',
  '',
  '## 结论',
  '',
  '当前价位已经计入大部分乐观预期。量能没有同步放大，不宜追第一波。',
  '',
  '## 估值',
  '',
  'PE 仍在近三年中枢上沿。若盈利兑现不及预期，估值收缩会先于价格反映。',
  '',
  '## 资金',
  '',
  '北向与主力净流入转为震荡，短线更像是存量博弈，而不是新趋势启动。',
  '',
  '## 风险',
  '',
  '关注消费数据、批价回落和政策扰动。跌破关键支撑再评估仓位。',
].join('\n');

const PROPOSAL = [
  '可以按这个盯盘规则跑：收盘价跌破 1300 时提醒你。',
  '',
  '请回复确认后开始运行。',
  '',
  '```json',
  '{"proposal":{"name":"贵州茅台跌破1300提醒","task_type":"W3_CONDITION","schedule_type":"daily","schedule_value":"15:10","description":"收盘价跌破 1300 时提醒","symbols":["600519"],"timezone":"Asia/Shanghai"}}',
  '```',
].join('\n');

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function demoThinkingFrames(question) {
  const ask = String(question || '').trim() || '这个问题';
  const answer = '先核对成本和价格区间，再决定要不要调整。以上只是信息整理，不构成买卖建议。';
  const think = `用户问"${ask}"——先对一下持仓成本、当前价格和关键阈值，消息面没有新的硬变化。`;
  return [
    { delay: 0, event: { seq: 1, kind: 'meta', execution: 'local' } },
    {
      delay: 280,
      event: {
        seq: 2,
        kind: 'step',
        step: 'plan',
        items: ['确认标的与持仓成本', '核对当前价格与关键阈值', '评估基本面与消息面变化', '给出持有或调整建议'],
        text: '确认标的与持仓成本、核对当前价格与关键阈值、评估基本面与消息面变化、给出持有或调整建议',
      },
    },
    { delay: 420, event: { seq: 3, kind: 'step', step: 'think', text: think } },
    {
      delay: 420,
      event: { seq: 4, kind: 'step', step: 'tool', text: 'quote_a_realtime：000426', status: 'completed' },
    },
    { delay: 3200, event: { seq: 5, kind: 'answer_delta', text: answer.slice(0, 12) } },
    { delay: 90, event: { seq: 6, kind: 'answer_delta', text: answer.slice(12) } },
    { delay: 240, event: { seq: 7, kind: 'done', status: 'succeeded', answer } },
  ];
}

function demoEventStream(frames, { signal, onEvent } = {}) {
  const encoder = new TextEncoder();
  let timer = 0;
  let closed = false;
  const body = new ReadableStream({
    start(controller) {
      let index = 0;
      const finish = () => {
        if (closed) return;
        closed = true;
        clearTimeout(timer);
        try {
          controller.close();
        } catch {
          /* already closed */
        }
      };
      const pump = () => {
        if (closed || signal?.aborted) {
          finish();
          return;
        }
        if (index >= frames.length) {
          finish();
          return;
        }
        const frame = frames[index];
        index += 1;
        timer = setTimeout(() => {
          if (closed || signal?.aborted) {
            finish();
            return;
          }
          onEvent?.(frame.event);
          controller.enqueue(encoder.encode(
            `id: ${frame.event.seq}\nevent: ${frame.event.kind}\ndata: ${JSON.stringify(frame.event)}\n\n`,
          ));
          pump();
        }, frame.delay || 0);
      };
      pump();
      signal?.addEventListener('abort', finish, { once: true });
    },
    cancel() {
      closed = true;
      clearTimeout(timer);
    },
  });
  return new Response(body, {
    headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
  });
}

export function installDemoSession() {
  if (!import.meta.env.DEV) return;
  if (typeof window === 'undefined') return;
  const params = new URLSearchParams(window.location.search);
  if (!params.has('demo')) return;

  // Auth UI preview only: no login, email delivery, or real captcha service.
  if (params.get('demo') === 'login') {
    setToken('');
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (url, options = {}) => {
      const path = String(url);
      if (path === '/api/auth/captcha') {
        const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="48"><rect width="120" height="48" fill="#f7f8fa"/><text x="60" y="30" text-anchor="middle" fill="#667085" font-size="17">DEMO</text></svg>';
        return jsonResponse({ captcha_id: 'demo-only', captcha_image: `data:image/svg+xml,${encodeURIComponent(svg)}` });
      }
      if (path === '/api/auth/login/code') return jsonResponse({ ok: true });
      if (path === '/api/auth/register') {
        const body = JSON.parse(options.body || '{}');
        return jsonResponse({ sent: true, email: String(body.email || '').trim().toLowerCase(), register_token: 'demo-registration-only' });
      }
      if (path.startsWith('/api/auth/')) return jsonResponse({ detail: 'Demo preview only' }, 400);
      return originalFetch(url, options);
    };
    return;
  }

  setToken('demo-token');

  // Optional local navigation diagnostics; excluded from production by main.jsx.
  const checkNavigation = params.has('navigation-check');
  const errorCheck = params.get('error-check');
  const automationDemo = params.has('automation-demo');
  const investmentDemo = params.has('investment-demo');
  // Explicit, development-only account fixtures. Ordinary API traffic is untouched.
  const settingsDemo = params.has('settings-qa') || params.has('layout-qa');
  const settingsProfile = { id: 9001, username: 'settings-demo-only', display_name: '体验测试用户', email: 'qa.user@example.invalid', avatar_type: 'text', avatar_text: 'QA', avatar_color: '#111111', avatar_url: null, has_password: !params.has('settings-google-only'), google_sub: params.has('settings-google-only') ? 'synthetic-google-id' : null, preferences: { timezone: 'Asia/Shanghai', language: 'zh', theme: 'light' } };
  const settingsRequests = [];
  const settingsTransactions = Array.from({ length: 24 }, (_, i) => ({ id: i + 1, type: i % 5 === 0 ? 'grant' : 'consume', delta: i % 5 === 0 ? 5000 : -(i + 3), tokens_input: 900 + i, tokens_output: 250 + i, model_key: 'DeepSeek', note: i % 5 === 0 ? '合成充值记录（未付款）' : '合成分析记录', created_at: `2026-10-${String(31 - Math.floor(i / 2)).padStart(2, '0')} 08:30:00` }));
  if (settingsDemo) window.__mybotSettingsQa = { profile: settingsProfile, requests: settingsRequests };
  const investmentProfile = { investment_goal: '', risk_preference: '', focus_areas: '', analysis_habits: '' };
  const investmentGroups = [{ id: 61, name: '默认', is_default: true }, { id: 62, name: '长期关注', is_default: false }];
  const investmentItems = [
    { id: 610, symbol: 'AAPL', name: 'Apple Inc.', type: 'us', market: 'US', group_id: 61 },
    { id: 611, symbol: '09988', name: 'Alibaba Group Holding', type: 'hk', market: 'HK', group_id: 61 },
    { id: 612, symbol: '00700', name: 'Tencent Holdings', type: 'hk', market: 'HK', group_id: 61 },
    { id: 613, symbol: '000858', name: '五粮液', type: 'stock', market: 'CN', exchange: 'SZ', group_id: 61 },
    { id: 614, symbol: '000001', name: '华夏成长混合', type: 'fund', market: 'CN', group_id: 61 },
    { id: 615, symbol: '110022', name: '易方达消费行业股票', type: 'fund', market: 'CN', group_id: 62 },
  ];
  const investmentSearch = [
    { code: '600519', name: '贵州茅台', type: 'stock', market: 'CN', exchange: 'SH' },
    { code: 'MSFT', name: 'Microsoft Corporation', type: 'us', market: 'US' },
    { code: '510300', name: '沪深300 ETF', type: 'fund', market: 'CN', exchange: 'SH' },
    { code: '161725', name: '招商中证白酒指数', type: 'fund', market: 'CN' },
  ];
  let errorRequests = 0;
  const markNavigation = (key) => {
    if (!checkNavigation) return;
    const data = document.documentElement.dataset;
    data[key] = String(Number(data[key] || 0) + 1);
  };
  if (checkNavigation) {
    document.documentElement.dataset.demoDocument = String(Date.now());
    let rail = null;
    let stream = null;
    new MutationObserver(() => {
      const nextRail = document.querySelector('.bot-rail');
      const nextStream = document.querySelector('.stream');
      if (nextRail && nextRail !== rail) markNavigation('demoRailMounts');
      if (nextStream && nextStream !== stream) markNavigation('demoStreamMounts');
      rail = nextRail;
      stream = nextStream;
    }).observe(document.getElementById('root'), { childList: true, subtree: true });
  }

  const bots = [
    {
      id: '1',
      name: '盘前助手',
      enabled: true,
      persona: '盘前看公告和量能',
      icon: { shape: 'square', color: '#EF4444' },
    },
    {
      id: '2',
      name: '持仓提醒',
      enabled: true,
      persona: '盯价格和提醒',
      icon: { shape: 'diamond', color: '#3B82F6' },
    },
    {
      id: '3',
      name: '答疑客服',
      enabled: true,
      persona: '你好！有白猪业务问题、或要把知识库发过来，直接说就行。',
      icon: { shape: 'hexagon', color: '#F97316' },
    },
    {
      id: '4',
      name: '圆形笔记',
      enabled: true,
      persona: '把想法收成一段话',
      icon: { shape: 'circle', color: '#0EA5E9' },
    },
    {
      id: '5',
      name: '胶囊助手',
      enabled: true,
      persona: '顺着一条线把事情说完',
      icon: { shape: 'capsule', color: '#A855F7' },
    },
  ];
  if (params.has('empty-bots')) bots.length = 0;
  const DEMO_SHARE_SESSION_ID = 'c1a2b3c4-d5e6-4f78-9abc-def012345678';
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
      {
        id: 13,
        status: 'succeeded',
        created_at: '09:18',
        user_message: '帮我写一份茅台深度研报',
        answer: REPORT,
        execution: 'expert',
        delivery: {
          direction: 'from',
          call_id: 'exp_demo',
          status: 'succeeded',
          agent: {
            name: '麦复AI专家',
            kind: 'myfund_expert',
            icon: 'https://myfund.work/favicon.svg',
            open_url: `https://myfund.work/?expert_call_id=exp_demo&session_id=${DEMO_SHARE_SESSION_ID}`,
          },
        },
        progress_notes: [
          { phase: 'dispatch', text: '分析已经交给麦复AI专家。' },
          {
            phase: 'complete',
            kind: 'readout',
            text: '我的看法是估值已经计入乐观预期，PE 在三年中枢上沿。风险是批价回落。下一步可以问跌破支撑后怎么看。',
          },
        ],
      },
      {
        id: 14,
        status: 'succeeded',
        created_at: '09:22',
        user_message: '三季报能证明重新增长吗',
        answer: [
          '更关键的是，就算单季双正，前三季度累计净利大概率还是负的。三季报证明的是止跌，证明不了重新增长。',
          '',
          '数据截至2026-10-26收盘，仅为公开数据研究分析，不构成买卖建议，据此操作风险自负。',
          '',
          '你可以追问一句：这五条里，合同负债和中期分红方案哪个更可能先掉链子？',
        ].join('\n'),
      },
    ],
    2: [
      {
        id: 21,
        status: 'succeeded',
        created_at: '09:20',
        user_message: '帮我盯着贵州茅台，跌破1300提醒我',
        answer: PROPOSAL,
      },
    ],
  };

  const original = window.fetch.bind(window);
  let demoTask = null;
  const demoConnections = new Map();
  // Optional conversation fixtures for checking bot colors without real messages.
  if (params.has('theme-check')) {
    for (const bot of bots) {
      runs[bot.id] = [...(runs[bot.id] || []), {
        id: 10000 + Number(bot.id),
        status: 'succeeded',
        created_at: '刚刚',
        user_message: '请查看文档，并联系 hello@example.com',
        answer: '可以查看 [示例文档](https://example.com/guide)，或联系 hello@example.com。链接与邮箱跟随当前机器人的主色。',
      }];
    }
  }
  const demoCatalog = [
    {
      slug: 'tushare',
      name: 'Tushare',
      summary: '官方 HTTP MCP。A股行情、日线和基金净值仍走内置数据，这里只补缺口。',
      category: '投研数据',
      transport: 'http',
      auth: 'token',
      availability: 'available',
      docs_url: 'https://tushare.pro/document/1?doc_id=463',
      auth_url: '',
      credential_hint: '打开 tushare.pro，进入个人中心 → MCP Server，复制 MCP key。',
    },
    {
      slug: 'tavily',
      name: 'Tavily',
      summary: '官方 HTTP MCP。检索公开网页并保留来源链接。',
      category: '信息检索',
      transport: 'http',
      auth: 'api_key',
      availability: 'available',
      docs_url: 'https://docs.tavily.com/documentation/mcp',
      auth_url: '',
      credential_hint: '到 tavily.com 的账户页面复制 API key。',
    },
    {
      slug: 'dingtalk',
      name: '钉钉办公',
      summary: '登录授权连接你的钉钉日历，或粘贴个人 MCP 地址。',
      category: '办公协作',
      transport: 'http',
      auth: 'oauth',
      availability: 'available',
      docs_url: 'https://mcp.dingtalk.com',
      auth_url: '',
      credential_hint: '点「登录授权」，或粘贴带 ?key= 的个人 MCP 地址。',
      paste_url: true,
    },
    {
      slug: 'google',
      name: 'Google Drive',
      summary: '官方 Drive MCP。查找文件并读正文。',
      category: '办公协作',
      transport: 'http',
      auth: 'oauth',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '点「登录授权」，用你自己的 Google 账号连接。',
      install_group: 'google',
    },
    {
      slug: 'gsheets',
      name: 'Google Sheets',
      summary: '官方 Sheets MCP。读取表格。',
      category: '办公协作',
      transport: 'http',
      auth: 'oauth',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '点「登录授权」，用你自己的 Google 账号连接。',
      install_group: 'google',
    },
    {
      slug: 'docling',
      name: 'Docling',
      summary: '平台托管的 Docling Serve。解析 PDF、Word、Excel、PPT。',
      category: '文档解析',
      transport: 'facade',
      auth: 'platform',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '不用粘贴密钥。平台需设置 DOCLING_SERVE_URL。',
    },
    {
      slug: 'files',
      name: '用户文件',
      summary: '读取当前账号上传的文本，并写到输出区。',
      category: '文件',
      transport: 'facade',
      auth: 'platform',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '使用当前登录会话，不用粘贴密钥。',
    },
    {
      slug: 'ledger',
      name: '持仓台账',
      summary: '读取 CSV 或 Excel，核对资产分布和合计。',
      category: '投研数据',
      transport: 'facade',
      auth: 'platform',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '使用当前登录会话。',
    },
    {
      slug: 'fmp',
      name: 'FMP',
      summary: '全球公司画像和财务报表，不提供行情。',
      category: '投研数据',
      transport: 'facade',
      auth: 'api_key',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '到 financialmodelingprep.com 的 Dashboard 复制 API key。',
    },
    {
      slug: 'yingmi',
      name: '盈米基金',
      summary: '盈米/且慢公募基金数据 MCP。用 API Key 连接。基金净值和基金详情仍走内置数据。',
      category: '投研数据',
      transport: 'http',
      auth: 'api_key',
      availability: 'available',
      docs_url: 'https://github.com/yingmi-dev/Qieman-MCP',
      auth_url: '',
      credential_hint: '打开盈米 AI 开放平台（ai.yingmi.com）个人中心，复制 MCP API Key。',
    },
    {
      slug: 'pandadata',
      name: 'PandaData',
      summary: 'PandaData 远程 MCP。登录授权后对话取数。A股行情、日线和基金净值仍走内置数据。',
      category: '投研数据',
      transport: 'http',
      auth: 'oauth',
      availability: 'available',
      docs_url: 'https://www.pandaaiquant.com/docs/data',
      auth_url: '',
      credential_hint: '点「登录授权」，用你的 PandaAI 账号连接。不需要在这里粘贴密钥。',
    },
    {
      slug: 'qqmail',
      name: 'QQ 邮箱',
      summary: '用 QQ 或 Foxmail 地址和授权码连接。只读和保存草稿，不会发信。',
      category: '办公协作',
      transport: 'facade',
      auth: 'authcode',
      availability: 'available',
      credential_form: 'email_authcode',
      email_placeholder: 'name@qq.com',
      credential_hint: '填写 QQ 邮箱或 foxmail.com 地址，以及授权码。',
    },
    {
      slug: 'netease',
      name: '网易邮箱（163 / 126 / yeah）',
      summary: '用 163、126 或 yeah.net 地址和授权码连接。按 POP3 收信，不会发信。',
      category: '办公协作',
      transport: 'facade',
      auth: 'authcode',
      availability: 'available',
      credential_form: 'email_authcode',
      email_placeholder: 'name@163.com',
      credential_hint: '填写 163、126 或 yeah.net 地址，以及授权码。',
    },
    {
      slug: 'gmailbox',
      name: 'Gmail',
      summary: '用 Gmail 地址和应用专用密码连接。只读和保存草稿，不会发信。',
      category: '办公协作',
      transport: 'facade',
      auth: 'authcode',
      availability: 'available',
      credential_form: 'email_authcode',
      email_placeholder: 'name@gmail.com',
      credential_hint: '填写 Gmail 地址和应用专用密码。',
      help_links: [
        { label: 'Gmail 应用专用密码', url: 'https://support.google.com/accounts/answer/185833' },
      ],
    },
    {
      slug: 'outlook',
      name: 'Outlook / Hotmail',
      summary: '用 Outlook、Hotmail、Live 或 MSN 地址和应用专用密码连接。不会发信。',
      category: '办公协作',
      transport: 'facade',
      auth: 'authcode',
      availability: 'available',
      credential_form: 'email_authcode',
      email_placeholder: 'name@outlook.com',
      credential_hint: '填写 Outlook 或 Hotmail 地址，以及应用专用密码。',
    },
    {
      slug: 'sinamail',
      name: '新浪邮箱',
      summary: '用 sina.com 或 sina.cn 地址和授权码连接。不会发信。',
      category: '办公协作',
      transport: 'facade',
      auth: 'authcode',
      availability: 'available',
      credential_form: 'email_authcode',
      email_placeholder: 'name@sina.com',
      credential_hint: '填写新浪邮箱地址和授权码。',
    },
    {
      slug: 'sohumail',
      name: '搜狐邮箱',
      summary: '用 sohu.com 地址和授权码连接。不会发信。',
      category: '办公协作',
      transport: 'facade',
      auth: 'authcode',
      availability: 'available',
      credential_form: 'email_authcode',
      email_placeholder: 'name@sohu.com',
      credential_hint: '填写搜狐邮箱地址和授权码。',
    },
    {
      slug: 'gmail',
      name: 'Gmail',
      summary: '官方登录授权暂不可用。请改用「Gmail」卡片和应用专用密码。',
      category: '办公协作',
      transport: 'http',
      auth: 'oauth',
      availability: 'stub',
      docs_url: 'https://support.google.com/accounts/answer/185833',
      auth_url: '',
      credential_hint: '登录授权目前不可用。请打开「Gmail」卡片，填写邮箱地址和应用专用密码。',
      install_group: 'google',
    },
    {
      slug: 'notion',
      name: 'Notion',
      summary: '官方远程 MCP。只搜索和读取页面。',
      category: '办公协作',
      transport: 'http',
      auth: 'oauth',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '使用 Notion 账号授权。',
    },
    {
      slug: 'github',
      name: 'GitHub',
      summary: '官方远程只读 MCP。',
      category: '研发协作',
      transport: 'http',
      auth: 'token',
      availability: 'available',
      docs_url: '',
      auth_url: '',
      credential_hint: '粘贴 GitHub 个人访问令牌。',
    },
  ];

  function demoCatalogItems() {
    return demoCatalog.map((item) => {
      const connected = demoConnections.has(item.slug);
      return {
        ...item,
        connected,
        status: connected ? 'connected' : null,
        enabled: connected,
        tool_count: connected ? 3 : 0,
      };
    });
  }
  const taskDemoGraph = {
    version: 1, mode: 'workflow',
    nodes: [
      { id: 'prompt-demo', type: 'prompt', position: { x: 70, y: 120 }, data: { text: '整理今日公开信息，写一份简明摘要。' } },
      { id: 'output-demo', type: 'output', position: { x: 390, y: 120 }, data: { format: 'markdown' } },
    ], edges: [{ id: 'demo-edge', source: 'prompt-demo', target: 'output-demo' }],
  };
  const automationTasks = [
    { id: 201, bot_id: 1, name: '每日收盘简报', description: '汇总关注标的的收盘表现', task_type: 'W6_SCHEDULED_REPORT', prompt: '每天收盘后，整理关注标的的行情与公开消息，输出简明摘要。', params: { legacy: { keep: true } }, symbols: ['600519'], schedule_type: 'daily', schedule_value: '15:30', plan_type: 'repeat', timezone: 'Asia/Shanghai', enabled: true, status: 'active', notify_channel: 'wechat' },
    { id: 202, bot_id: 1, name: '每周市场观察', description: '工作流生成周度信息摘要', task_type: 'workflow', source: 'workflow', prompt: '整理今日公开信息，写一份简明摘要。', params: { workflow: taskDemoGraph }, symbols: [], schedule_type: 'cron', schedule_value: '0 17 * * 5', plan_type: 'repeat', timezone: 'Asia/Shanghai', enabled: true, status: 'active', notify_channel: 'mybot' },
  ];
  const automationRuns = new Map();
  let taskSaveFailures = params.get('automation-error') === 'save' ? 1 : 0;
  const channelDemoRows = [
    { id: 31, platform: 'wechat', enabled: false, is_default: false, bindings: [], config_meta: {} },
    { id: 32, platform: 'feishu', enabled: true, is_default: true, bindings: [], config_meta: { mode: 'webhook', has_webhook: true } },
    { id: 33, platform: 'email', enabled: true, is_default: false, bindings: [], config_meta: { smtp_host: 'smtp.example.com', smtp_port: 465, use_ssl: true, sender: 'demo@example.com', recipients: ['reader@example.com'], has_password: true } },
  ];
  const bindPolls = new Map();
  const liveScripts = new Map();
  const demoUploads = new Map();

  function demoFileId() {
    const bytes = new Uint8Array(16);
    if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
    else {
      for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
    }
    return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  }
  window.fetch = async (url, options = {}) => {
    const path = String(url);
    const method = String(options.method || 'GET').toUpperCase();
    if (settingsDemo && (/^\/api\/user\/(?:me|avatar|password|email\/(?:request|verify)|points(?:\/transactions)?)(?:\?|$)/.test(path) || path === '/api/auth/captcha')) {
      const address = new URL(path, window.location.origin);
      const route = address.pathname;
      settingsRequests.push({ route, method });
      const delay = Math.max(0, Math.min(20000, Number(params.get('settings-delay')) || 0));
      if (delay) await new Promise((resolve, reject) => {
        if (options.signal?.aborted) { reject(new DOMException('Aborted', 'AbortError')); return; }
        const done = () => { options.signal?.removeEventListener('abort', abort); resolve(); };
        const timer = setTimeout(done, delay);
        const abort = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')); };
        options.signal?.addEventListener('abort', abort, { once: true });
      });
      const failure = params.get('settings-error');
      if ((failure === 'load' && route === '/api/user/me' && method === 'GET') || (failure === 'save' && method === 'PATCH') || (failure === 'transactions' && route.endsWith('/transactions')) || (failure === 'password' && route.endsWith('/password'))) return jsonResponse({ detail: 'Synthetic QA failure' }, 503);
      const body = options.body && !(options.body instanceof FormData) ? JSON.parse(options.body) : {};
      if (route === '/api/user/me') {
        if (method === 'PATCH') { for (const key of ['display_name', 'avatar_type', 'avatar_text', 'avatar_color']) if (key in body) settingsProfile[key] = body[key]; if (body.preferences) settingsProfile.preferences = { ...settingsProfile.preferences, ...body.preferences }; }
        return jsonResponse({ ...settingsProfile });
      }
      if (route === '/api/user/password') { settingsProfile.has_password = true; return jsonResponse({ ok: true }); }
      if (route === '/api/user/email/request') return jsonResponse({ sent: true });
      if (route === '/api/user/email/verify') { settingsProfile.email = body.email; return jsonResponse({ ok: true, email: body.email }); }
      if (route === '/api/user/avatar') return jsonResponse({ ok: true, avatar_url: '/api/user/avatar' });
      if (route === '/api/user/points') return jsonResponse({ balance: 18542, total_granted: 30000, total_consumed: 11458, recharge_total: 5000 });
      if (route === '/api/user/points/transactions') {
        const query = address.searchParams;
        const page = Math.max(1, Number(query.get('page')) || 1), size = Math.max(1, Number(query.get('page_size')) || 10);
        const rows = settingsTransactions.filter((item) => (!query.get('type') || item.type === query.get('type')) && (!query.get('date_from') || item.created_at.slice(0, 10) >= query.get('date_from')) && (!query.get('date_to') || item.created_at.slice(0, 10) <= query.get('date_to')) && (!query.get('min_points') || Math.abs(item.delta) >= Number(query.get('min_points'))) && (!query.get('max_points') || Math.abs(item.delta) <= Number(query.get('max_points'))));
        return jsonResponse({ items: rows.slice((page - 1) * size, page * size), total: rows.length, page, page_size: size });
      }
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="48"><rect width="120" height="48" fill="#f7f8fa"/><text x="60" y="30" text-anchor="middle" fill="#667085" font-size="17">DEMO</text></svg>';
      return jsonResponse({ captcha_id: 'settings-demo-only', captcha_image: `data:image/svg+xml,${encodeURIComponent(svg)}` });
    }
    // Explicit local QA uses an isolated backend, never fixtures in production.
    if (params.has('role-live') && /^\/api\/mybots\/[^/]+(?:\/frameworks)?$/.test(path)) return original(url, options);
    if (params.has('skills-live') && /^\/api\/mybots\/[^/]+\/skills(?:\/|$)/.test(path)) return original(url, options);
    if (investmentDemo && /^\/api\/(?:user\/investment-|watchlist|search\/local)/.test(path)) {
      const address = new URL(path, window.location.origin);
      const route = address.pathname;
      const body = options.body ? JSON.parse(options.body) : {};
      if (route === '/api/user/investment-context') {
        if (params.get('investment-error') === 'context') return jsonResponse({ detail: 'Service unavailable' }, 503);
        return jsonResponse({ preferences: investmentProfile, watchlist: investmentItems.map((row) => ({ ...row, group_name: investmentGroups.find((group) => group.id === row.group_id)?.name })), total: investmentItems.length, has_more: false });
      }
      if (route === '/api/user/investment-profile') {
        if (method === 'PATCH') {
          if (params.get('investment-error') === 'save') return jsonResponse({ detail: 'Service unavailable' }, 503);
          Object.assign(investmentProfile, body);
        }
        return jsonResponse({ ...investmentProfile });
      }
      if (route === '/api/watchlist/groups') {
        if (method === 'POST') { const row = { id: Date.now(), name: body.name, is_default: false }; investmentGroups.push(row); return jsonResponse(row, 201); }
        return jsonResponse({ groups: investmentGroups });
      }
      if (route === '/api/search/local') {
        const text = (address.searchParams.get('q') || '').toLowerCase();
        return jsonResponse({ items: investmentSearch.filter((row) => `${row.code} ${row.name}`.toLowerCase().includes(text) && (address.searchParams.get('type') !== 'fund' || row.type === 'fund')) });
      }
      const group = Number(address.searchParams.get('group_id') || 61);
      if (route === '/api/watchlist' && method === 'GET') return jsonResponse({ items: investmentItems.filter((row) => row.group_id === group) });
      if (route === '/api/watchlist' && method === 'POST') {
        if (investmentItems.some((row) => row.symbol === body.symbol)) return jsonResponse({ detail: '该标的已在自选列表中' }, 409);
        const row = { ...body, id: Date.now() }; investmentItems.push(row); return jsonResponse(row, 201);
      }
      if (/^\/api\/watchlist\/\d+$/.test(route) && method === 'DELETE') {
        const index = investmentItems.findIndex((row) => row.id === Number(route.split('/').pop()));
        if (index >= 0) investmentItems.splice(index, 1);
        return new Response(null, { status: 204 });
      }
      if (route === '/api/watchlist/quotes' || route === '/api/watchlist/funds') {
        const funds = route.endsWith('/funds');
        return jsonResponse({ items: investmentItems.filter((row) => row.group_id === group && (row.type === 'fund' && !row.exchange) === funds).map((row, index) => ({ ...row, price: [271.2, 144.3, 560.5, 133.8][index % 4], nav_current: 1.2345, change_pct: [1.48, 0.83, 1.64, 3.36][index % 4], updated_at: '2026-10-30 10:30:00', nav_date: funds ? '2026-10-29' : undefined })) });
      }
      return jsonResponse({ detail: 'Unsupported investment demo request' }, 400);
    }
    if (checkNavigation && path === '/api/mybots' && method === 'GET') {
      markNavigation('demoBotListRequests');
    }
    if (path === '/api/mybots' && method === 'GET') {
      if (['server', 'network', 'session'].includes(errorCheck) && errorRequests++ < 2) {
        if (errorCheck === 'network') throw new TypeError('Failed to fetch');
        return new Response('<html><h1>Upstream unavailable</h1></html>', { status: errorCheck === 'session' ? 401 : 502 });
      }
      // Cold-load layout check, available only in the local demo session.
      if (params.has('manage-loading-check')) {
        await new Promise((resolve) => setTimeout(resolve, 20000));
      }
      return jsonResponse({ bots });
    }
    if (path === '/api/mybots' && method === 'POST') {
      if (errorCheck === 'create') return jsonResponse({ detail: '<html>Internal Server Error</html>' }, 500);
      const body = JSON.parse(options.body || '{}');
      const bot = {
        id: String(Date.now()),
        name: body.name || '未命名',
        enabled: body.enabled !== false,
        persona: body.persona || '',
        icon: body.icon || null,
      };
      bots.push(bot);
      runs[bot.id] = [];
      return jsonResponse(bot);
    }
    const patchMatch = path.match(/^\/api\/mybots\/([^/]+)$/);
    if (patchMatch && method === 'DELETE') {
      markNavigation('demoDeleteRequests');
      const id = decodeURIComponent(patchMatch[1]);
      const index = bots.findIndex((item) => String(item.id) === id);
      if (index < 0) return jsonResponse({ detail: 'bot 不存在' }, 404);
      if ((runs[id] || []).some((run) => run.status === 'running')) {
        return jsonResponse({ detail: '机器人仍有任务正在执行，请稍后再删除。' }, 409);
      }
      bots.splice(index, 1);
      delete runs[id];
      return new Response(null, { status: 204 });
    }
    if (patchMatch && method === 'GET') {
      const bot = bots.find((item) => String(item.id) === String(patchMatch[1]));
      return jsonResponse(bot || { detail: 'bot 不存在' }, bot ? 200 : 404);
    }
    if (patchMatch && method === 'PATCH') {
      const body = JSON.parse(options.body || '{}');
      const index = bots.findIndex((item) => String(item.id) === String(patchMatch[1]));
      if (index < 0) return jsonResponse({ detail: 'bot 不存在' }, 404);
      bots[index] = { ...bots[index], ...body };
      return jsonResponse(bots[index]);
    }
    if (/^\/api\/mybots\/[^/]+\/expert-calls\/stats$/.test(path) && method === 'GET') {
      return jsonResponse({ in_progress: 0, completed: 1 });
    }
    if (/^\/api\/mybots\/[^/]+\/expert-calls(?:\?|$)/.test(path) && method === 'GET') {
      return jsonResponse({ items: [] });
    }
    if (/^\/api\/mybots\/[^/]+\/schedules$/.test(path) && method === 'GET') {
      const list = automationDemo ? automationTasks.filter((row) => String(row.bot_id) === path.split('/')[3]) : [];
      return jsonResponse({ items: list, enabled_count: list.filter((row) => row.enabled).length, notify_channels: [] });
    }
    if (/^\/api\/mybots\/[^/]+\/library$/.test(path) && method === 'GET') {
      return jsonResponse({ items: [] });
    }
    if (/^\/api\/mybots\/[^/]+\/memos(?:\?|$)/.test(path) && method === 'GET') {
      return jsonResponse({ items: [], preview: null });
    }
    const sessionMatch = path.match(/^\/api\/chat\/sessions\/([^/]+)$/);
    if (sessionMatch && method === 'GET') {
      const sid = decodeURIComponent(sessionMatch[1]);
      if (sid === DEMO_SHARE_SESSION_ID) {
        return jsonResponse({
          id: sid,
          messages: [
            {
              id: 101,
              role: 'user',
              content: '帮我写一份茅台深度研报',
              created_at: '2026-10-27T00:38:00+08:00',
            },
            {
              id: 102,
              role: 'assistant',
              content: REPORT,
              created_at: '2026-10-27T00:39:00+08:00',
            },
          ],
        });
      }
      return jsonResponse({ detail: 'session_not_found' }, 404);
    }
    if (path === '/api/shares' && method === 'POST') {
      return jsonResponse({ token: 'cuz5_demo_share', url_path: '/share/cuz5_demo_share' });
    }
    const threadMatch = path.match(/^\/api\/mybots\/([^/]+)\/deliveries\/([^/]+)\/thread$/);
    if (threadMatch && method === 'GET') {
      return jsonResponse({
        call_id: decodeURIComponent(threadMatch[2]),
        status: 'succeeded',
        continuable: true,
        agent: {
          name: '麦复AI专家',
          kind: 'myfund_expert',
          icon: 'https://myfund.work/favicon.svg',
        },
        messages: [
          { id: 'brief', role: 'bot', kind: 'brief', text: '## 需求背景\n写一份茅台深度研报' },
          { id: 'progress:dispatch', role: 'bot', kind: 'progress', phase: 'dispatch', text: '分析已经交给麦复AI专家。' },
          {
            id: 'reply',
            role: 'agent',
            kind: 'reply',
            summary: '估值与资金面共振',
            reader: {
              type: 'reader',
              title: '贵州茅台深度分析',
              excerpt: '估值与资金面共振，短线观望为主。',
              toc: ['结论', '估值', '资金', '风险'],
              markdown: REPORT,
            },
          },
          {
            id: 'readout',
            role: 'bot',
            kind: 'readout',
            text: '我的看法是估值已经计入乐观预期。风险是批价回落。下一步可以问跌破支撑后怎么看。',
          },
        ],
      });
    }
    const runsMatch = path.match(/^\/api\/mybots\/([^/]+)\/runs(?:\?|$)/);
    if (runsMatch && method === 'GET') {
      if (errorCheck === 'history' && errorRequests++ < 2) return jsonResponse({ detail: 'Request failed (502)' }, 502);
      return jsonResponse({ runs: runs[runsMatch[1]] || [] });
    }
    const uploadMatch = path.match(/^\/api\/mybots\/([^/]+)\/upload$/);
    if (uploadMatch && method === 'POST') {
      const file = options.body?.get?.('file');
      const name = file?.name || 'file';
      const id = demoFileId();
      demoUploads.set(id, file || new Blob());
      const ext = String(name.split('.').pop() || '').toLowerCase();
      const kind = ['png', 'jpg', 'jpeg', 'webp', 'gif'].includes(ext) ? 'image' : 'file';
      return jsonResponse({ id: Date.now(), file_id: id, kind, title: name });
    }
    const uploadFileMatch = path.match(/^\/api\/mybots\/([^/]+)\/uploads\/([^/?]+)/);
    if (uploadFileMatch && method === 'GET') {
      const file = demoUploads.get(decodeURIComponent(uploadFileMatch[2]));
      if (!file) return jsonResponse({ detail: '文件不存在' }, 404);
      return new Response(file, {
        status: 200,
        headers: {
          'Content-Type': file.type || 'application/octet-stream',
          'Cache-Control': 'private, no-store',
        },
      });
    }
    const sendMatch = path.match(/^\/api\/mybots\/([^/]+)\/messages$/);
    if (sendMatch && method === 'POST') {
      const body = JSON.parse(options.body || '{}');
      const list = runs[sendMatch[1]] || (runs[sendMatch[1]] = []);
      const runId = Date.now();
      const markerLines = (Array.isArray(body.attachments) ? body.attachments : []).map((item) => {
        const name = String(item?.name || '附件');
        const ext = String(name.split('.').pop() || 'bin').toLowerCase();
        const id = String(item?.id || '');
        if (item?.kind === 'image' || ['png', 'jpg', 'jpeg', 'webp', 'gif'].includes(ext)) {
          return `[图片附件：/uploads/${id}.${ext}]`;
        }
        return `[文件附件：/uploads/${id}.${ext} 名称:${name}]`;
      });
      const visible = String(body.text || '').trim();
      const run = {
        id: runId,
        status: 'running',
        created_at: '刚刚',
        user_message: [visible, ...markerLines].filter(Boolean).join('\n'),
        answer: '',
        execution: 'local',
      };
      list.push(run);
      liveScripts.set(String(runId), { run, frames: demoThinkingFrames(body.text) });
      return jsonResponse({ ok: true, run_id: runId });
    }
    const streamMatch = path.match(/^\/api\/mybots\/([^/]+)\/runs\/([^/?]+)\/stream(?:\?|$)/);
    if (streamMatch && method === 'GET') {
      const script = liveScripts.get(decodeURIComponent(streamMatch[2]));
      if (!script) return jsonResponse({ detail: '没有这场实时输出' }, 404);
      return demoEventStream(script.frames, {
        signal: options.signal,
        onEvent: (event) => {
          if (event.kind !== 'done') return;
          script.run.status = event.status || 'succeeded';
          script.run.answer = event.answer || script.run.answer;
        },
      });
    }
    if (path === '/api/connectors/catalog' && method === 'GET') {
      if (errorCheck === 'connectors' && errorRequests++ < 2) return jsonResponse({ detail: 'Request failed (502)' }, 502);
      return jsonResponse({ items: demoCatalogItems() });
    }
    if (path === '/api/connectors/connections' && method === 'GET') {
      const items = demoCatalogItems().filter((item) => item.connected);
      return jsonResponse({ connected_count: items.length, items });
    }
    if (path === '/api/connectors/oauth/start' && method === 'POST') {
      return jsonResponse({ detail: '演示模式不能完成外部授权。' }, 400);
    }
    if (path === '/api/connectors/connections' && method === 'POST') {
      const body = JSON.parse(options.body || '{}');
      const token = String(body.token || '');
      const requested = demoCatalog.find((item) => item.slug === body.slug);
      if (requested?.auth === 'platform') {
        demoConnections.set(requested.slug, true);
        const saved = demoCatalogItems().find((item) => item.slug === requested.slug) || requested;
        return jsonResponse({ ...saved, connected_count: demoConnections.size });
      }
      if (!token.trim()) return jsonResponse({ detail: '请先粘贴 MCP key。' }, 400);
      if (token.toLowerCase().includes('missing') || token.toLowerCase().includes('bad')) {
        return jsonResponse({ detail: '{"error": "missing_token"}' }, 502);
      }
      demoConnections.set(String(body.slug || 'tushare'), true);
      const saved = demoCatalogItems().find((item) => item.slug === body.slug) || demoCatalogItems()[0];
      return jsonResponse({ ...saved, connected_count: demoConnections.size });
    }
    const disconnectMatch = path.match(/^\/api\/connectors\/connections\/([^/]+)$/);
    if (disconnectMatch && method === 'DELETE') {
      const slug = decodeURIComponent(disconnectMatch[1]);
      demoConnections.delete(slug);
      return jsonResponse({ ok: true, slug, connected_count: demoConnections.size });
    }
    if (automationDemo) {
      const editor = path.match(/^\/api\/mybots\/(\d+)\/schedules\/(\d+)\/editor(\/run)?$/);
      if (editor) {
        const task = automationTasks.find((row) => row.id === Number(editor[2]) && row.bot_id === Number(editor[1]));
        if (!task) return jsonResponse({ detail: '定时任务不存在' }, 404);
        if (editor[3] && method === 'POST') {
          automationRuns.set(task.id, { id: Date.now(), task_id: task.id, status: 'running', polls: 0, pendingPolls: params.has('automation-run-delay') ? 2 : 0 });
          return jsonResponse({ ok: true });
        }
        if (method === 'PATCH') {
          if (taskSaveFailures-- > 0) return jsonResponse({ detail: 'Request failed (502)' }, 502);
          const body = JSON.parse(options.body || '{}');
          document.documentElement.dataset.demoTaskPatch = JSON.stringify(body);
          Object.assign(task, body);
        }
        return jsonResponse(task);
      }
      const schedulePatch = path.match(/^\/api\/mybots\/\d+\/schedules\/(\d+)$/);
      if (schedulePatch && method === 'PATCH') {
        const task = automationTasks.find((row) => row.id === Number(schedulePatch[1]));
        if (!task) return jsonResponse({ detail: '定时任务不存在' }, 404);
        Object.assign(task, JSON.parse(options.body || '{}'));
        return jsonResponse(task);
      }
      if (path.startsWith('/api/automations/runs?')) {
        const taskId = Number(new URL(path, window.location.origin).searchParams.get('task_id'));
        const run = automationRuns.get(taskId);
        if (run && run.pendingPolls-- > 0) return jsonResponse({ runs: [] });
        if (run && ++run.polls > 2) run.status = 'success';
        return jsonResponse({ runs: run ? [run] : [] });
      }
      if (/^\/api\/automations\/\d+\/cancel$/.test(path)) {
        const id = Number(path.split('/')[3]);
        const run = automationRuns.get(id); if (run) run.status = 'cancelled';
        return jsonResponse({ ok: true });
      }
      if (path === '/api/automations/script-library') return jsonResponse({ scripts: [] });
      if (/^\/api\/automations\/\d+\/signals/.test(path)) return jsonResponse({ signals: [] });
      if (path.endsWith('/watch-test')) return jsonResponse({ hit: false, scriptFields: {}, reason: '演示试跑没有触发条件' });
      if (path.startsWith('/api/search?')) return jsonResponse({ items: [{ code: '600519', name: '贵州茅台', market: 'CN' }] });
    }
    // Demo channel operations never fall through to a real IM account.
    if (path === '/api/channels') {
      if (method === 'GET') return jsonResponse(channelDemoRows);
      if (method === 'POST') {
        const body = JSON.parse(options.body || '{}');
        const row = { id: Date.now(), platform: body.platform, enabled: true, is_default: false, bindings: [], config_meta: {} };
        channelDemoRows.push(row);
        return jsonResponse(row, 201);
      }
    }
    const channelPath = path.match(/^\/api\/channels\/(\d+)(.*)$/);
    if (channelPath) {
      const row = channelDemoRows.find((item) => item.id === Number(channelPath[1]));
      if (!row) return jsonResponse({ detail: '渠道不存在' }, 404);
      const suffix = channelPath[2].split('?')[0];
      if (method === 'PATCH') {
        const body = JSON.parse(options.body || '{}');
        if (body.is_default) channelDemoRows.forEach((item) => { item.is_default = false; });
        if (body.enabled !== undefined) row.enabled = body.enabled;
        if (body.is_default !== undefined) row.is_default = body.is_default;
        if (body.config) row.config_meta = { ...row.config_meta, has_webhook: true, has_password: true };
        return jsonResponse(row);
      }
      if (suffix === '/unbind') { const body = JSON.parse(options.body || '{}'); row.bindings = row.bindings.filter((binding) => binding.id !== body.binding_id); return jsonResponse({ ok: true }); }
      if (suffix === '/test') return jsonResponse({ ok: true, detail: '演示通知测试成功' });
      if (suffix.endsWith('/start') || suffix === '/bind-start') {
        bindPolls.set(row.id, 0);
        const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200"><rect width="200" height="200" fill="white"/><rect x="18" y="18" width="164" height="164" fill="#eef1f4"/><text x="100" y="105" text-anchor="middle" font-size="18">DEMO QR</text></svg>';
        return jsonResponse({ status: 'wait', qr_data_url: `data:image/svg+xml,${encodeURIComponent(svg)}`, qr_url: '', session: 'demo' });
      }
      if (suffix.endsWith('/status') || suffix === '/bind-status') {
        const count = (bindPolls.get(row.id) || 0) + 1; bindPolls.set(row.id, count);
        if (count >= 2) { row.bindings = [{ id: 3101, display_name: '演示接收人', platform_user_id: 'demo-receiver' }]; row.enabled = true; }
        return jsonResponse({ status: count >= 2 ? 'confirmed' : 'wait', display_name: count >= 2 ? '演示接收人' : '' });
      }
      return jsonResponse({ detail: '演示模式暂不支持此操作' }, 400);
    }
    if (path === '/api/automations' && method === 'GET') {
      return jsonResponse(demoTask ? [demoTask] : []);
    }
    if (path === '/api/automations' && method === 'POST') {
      demoTask = { id: 44, status: 'pending_approval', rejected_reason: '' };
      return jsonResponse(demoTask, 201);
    }
    if (path === '/api/automations/44/approve' && method === 'POST') {
      demoTask = { id: 44, status: 'building', rejected_reason: '' };
      return jsonResponse(demoTask);
    }
    if (path === '/api/automations/44/reject' && method === 'POST') {
      demoTask = { id: 44, status: 'rejected', rejected_reason: '' };
      return jsonResponse(demoTask);
    }
    return original(url, options);
  };
}
