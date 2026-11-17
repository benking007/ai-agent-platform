# myfund 后端全量回归报告（更名 + CR 后，真实 chat）

> 执行时间：2026-08-26 09:53–10:05（UTC+8）
> 环境：services/myfund（FastAPI :8010，bgjob 守护），JWT_SECRET=随机，MYFUND_AGIM_ENABLED=1，FIN_DATA_BASE_URL=http://127.0.0.1:8000（fin-data 在跑）
> 方式：真实服务 + curl 全量用例（R01–R11），R09 为真实 agim 诊断链路（bgjob → agim_ask.mjs → 生产 AgentHarness）
> 关联：`myfund-project.md`（v1.1 更名与优化小节已追加回归结论）

## 结果表

| 编号 | 用例 | 结果 | 证据 |
|---|---|---|---|
| R01 | /api/health 200 且 service=myfund | PASS | 200；`{"status":"ok","service":"myfund","fin_data_base_url":"http://127.0.0.1:8000","agim_enabled":true}` |
| R02 | 注册 201 → 登录 200 token → /api/user/me 200 | PASS | register=201（token len 184）；login=200；me=200 `{"id":10,"username":"reg_u1_1787709598","email":null,...}` |
| R03 | watchlist：加 stock 600519 + fund 005827.OF 201；列表按 type 过滤；重复 409；DELETE 204 | PASS | add stock=201(id 8)、fund=201(id 9)；`list?type=stock`=200 恰 1 条；重复 stock=409「该标的已在自选列表中」；DELETE=204 |
| R04 | quote/batch?symbols=sh600519,hk00700 → 200 双标的数据 | PASS | 200 count=2：sh600519 贵州茅台 last=1311.22、hk00700 腾讯控股 last=447.4；source=qt.gtimg.cn |
| R05 | dossier/stock/600519 → 200（composite 或 fallback，有 source/warnings） | PASS | 200 source=composite warnings=[]（主路径直通） |
| R06 | dossier/fund/005827.OF → 200（nav+basic 并发组装） | PASS | 200 nav_count=500 basic_count=1 |
| R07 | automations 创建 W3_CONDITION 201 → 列表 → PATCH → DELETE | PASS | create=201(id 1, W3_CONDITION, daily 09:30, symbols[600519], enabled=true)；list=200（数组含该任务）；patch=200（name→茅台条件单-改、enabled=false）；delete=204 |
| R08 | channels PUT email enabled → GET 验证 | PASS | PUT=200 `{channel_type:email,enabled:true,config:{to:a@b.com}}`；GET=200 三条（wechat/telegram 默认 false，email enabled=true） |
| R09 | 真实 chat：POST /api/chat → 202 job_id → 轮询至 done → 日志含 ok:true 且有事实数据 | PASS | POST=202 job_id=`20260826-100010-myfund-dx-b68897e2…`；轮询至 done（tookMs=73669，约 74s）；日志含 `{"ok":true,"answer":"# 600519 贵州茅台 · 简要诊断…"}`，answer 含现价 1311.21、+0.55%、PE-TTM 20.13、PB 6.52、半年报营收 907.0 亿/净利 -1.95% 等事实数据 |
| R10 | 越权隔离：u2 注册 → u2 watchlist 空；u2 GET u1 chat job 404；u2 PATCH u1 automation 404 | PASS | u2 watchlist=200 items=[]；u2 GET u1 chat job=404「诊断任务不存在」；u2 PATCH u1 automation=404「自动化任务不存在」 |
| R11 | 输入边界：空密码 422、非法 task_type 422、篡改 token 401 | PASS | 空密码=422 string_too_short；task_type=BAD_TYPE=422 literal_error（枚举提示）；篡改末位 token=401「Token 无效」 |

## chat answer 字段处理（顺手项）

- **补丁前**：`GET /api/chat/jobs/{job_id}` 返回 `job_id/status/log_path/log_tail/raw_output`，未解析 answer；而日志尾部已含 `{"ok":true,"answer":...}`。
- **补丁**（仅改 `services/invstbot/app/chat.py`，未动前端/fin_data/agim，未跑 npm）：
  1. 新增 `_extract_answer_from_log(log_text)`：扫描整份日志，取最后一次 `{"ok":true,"answer":<str>}` 的 answer；找不到返回 None。
  2. `chat_job_status` 响应增加 `answer` 字段（永远存在；running/failed/无 JSON 时 null）。
- **验证**：`python -m py_compile app/chat.py` 通过；bgjob 重启服务后重跑 R09 → 202 → 轮询 done → `answer_present=True`、`type=str`、`len=653`、内容含「现价 1309.21 元（+0.40%）、PE(TTM) 约 20 倍、总市值 1.64 万亿、52 周 1151–1540 元」等事实；`status=done`。

## 遗留与观察

| # | 项 | 说明 |
|---|---|---|
| 1 | 回归测试用户与数据留在 `services/invstbot/data/myfund.db` | 注册了 reg_u1_*/reg_u2_*/r09b_* 等测试账号；如需干净库可删除该文件后重启（lifespan 自动建表，幂等） |
| 2 | 服务以 bgjob 守护方式跑（slug myfund-reg-svc2），非 deploy.sh | 回归后已 kill 释放 8010；本次未改动部署链路 |
| 3 | R07 list 断言 | 返回 200 且数组含刚创建任务（id=1），未单独校验 count 字段（接口返回裸数组） |
