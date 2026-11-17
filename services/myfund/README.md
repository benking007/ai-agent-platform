# myfund 专属后端

myfund 下线前仍需的路由与商品技能。它不是独立后端：`myfund_legacy.main:app`
用 InvstBot 后端（`services/invstbot`）的 `build_app(extra_routes=...)` 挂上本目录的路由，
并通过 `app.service_role.register_control_component` 注册盯盘宝引擎。依赖只能是
myfund → InvstBot；InvstBot 不 import 本目录（`services/invstbot/tests/test_invstbot_app.py` 守护）。

## 内容

| 路径 | 说明 |
|---|---|
| `myfund_legacy/main.py` | ASGI 入口：InvstBot 路由 + 下表路由 + 盯盘宝引擎 |
| `myfund_legacy/ext_*.py` | ext CLI：`/ext/v1` 分析、选股、SkillPay 计费与支付宝支付、盯盘宝 |
| `myfund_legacy/fund_strategy_admin.py`、`factors_files.py`、`index_files.py`、`knowledge_routes.py` | myfund-web 工作台的管理与知识库路由 |
| `scripts/mf_*.py` | myfund 线上验收脚本 |
| `docs/` | myfund 产品档案、PRD、验收记录与 SkillPay 接入说明 |

以下由 InvstBot 提供、本入口复用：首页 chat、持仓、策略平台与模板路由的实现
（`app.chat`、`app.holdings`、`app.strategy_platform`、`app.templates`）；SkillPay 商品包
（`services/invstbot/skills/myfund-*`，也是官方 Bot 技能）与注册表 `app.skillpay_registry`。

## 运行

与 `invstbot-api` 连同一个库、同一个端口，二者只能运行其一；切换用
`services/invstbot/deploy.sh cutover|rollback`。配置与运行时数据沿用 `services/invstbot`
（`.env`、`data/`）；本目录 `.env` 只放覆盖项。

```bash
cd services/myfund
bash deploy.sh install          # 建 venv，装 InvstBot 依赖 + 支付宝 SDK，建表
bash deploy.sh start            # 0.0.0.0:80（MYFUND_PORT 覆盖）
bash deploy.sh systemd-install  # myfund.service
```

## 测试

```bash
cd services/myfund
./run_tests.sh                       # 复用 services/invstbot/run_tests.sh
./run_tests.sh tests/test_ext_pay.py
```
