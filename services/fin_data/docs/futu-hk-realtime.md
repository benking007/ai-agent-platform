# Futu OpenD 港股实时行情：私有只读部署

本接入只支持**配置化 HK watchlist**的只读行情快照。它不使用 Futu 交易接口，不把盘中行情写入 EOD 日线表，也不授权公开展示或再分发。

## 前置条件

1. 已完成 Futu API 问卷/协议，并确认账户具有 HK 市场 LV1 或更高 Quote Right。
2. 已通过 Futu 的使用条款确认：云端运行、缓存、内部展示符合账户的行情权限。
3. 若报价将面向网站访客、客户或第三方，停止本流程并取得 HKEX 授权信息商的书面再分发许可。

官方参考：

- [OpenD 概览](https://openapi.futunn.com/futu-api-doc/en/opend/opend-intro.html)
- [Linux 命令行 OpenD](https://openapi.futunn.com/futu-api-doc/en/opend/opend-cmd.html)
- [港股报价订阅权限与限制](https://openapi.futunn.com/futu-api-doc/en/quote/sub.html)

## OpenD 安全配置

从 Futu 官方 Ubuntu 下载链接获取并解压 OpenD；保留同目录中的 `FutuOpenD.xml` 和 `Appdata.dat`。配置文件必须只允许回环访问：

```xml
<ip>127.0.0.1</ip>
<api_port>11111</api_port>
```

默认 Ubuntu 命令行包不启用 WebSocket，也不一定包含 Telnet/WebSocket 节点。若后续显式启用这些可选监听器，必须同样绑定 `127.0.0.1`。不要将 OpenD 的 API、Telnet 或 WebSocket 端口暴露到公网。首次在受控终端交互登录；不要把账户密码、验证码或 cookie 写入仓库、`.env`、systemd unit、命令历史或聊天消息。仅在 OpenD 自身的受保护配置中选择其官方的 remembered-login 方式。

## fin-data 配置

在生产密钥环境（例如 `/etc/fin-data-prod.env`，权限 `0600`）中设置：

```dotenv
FIN_DATA_FUTU_ENABLED=1
FIN_DATA_FUTU_HOST=127.0.0.1
FIN_DATA_FUTU_PORT=11111
FIN_DATA_FUTU_SYMBOLS=HK.00700,HK.00005,HK.00939
FIN_DATA_FUTU_MAX_SYMBOLS=100
FIN_DATA_FUTU_MAX_DELAY_SECONDS=60
FIN_DATA_FUTU_CONNECT_TIMEOUT_SECONDS=1
```

- `FIN_DATA_FUTU_SYMBOLS` 是固定 allowlist。HTTP 请求不能取得 allowlist 外的证券，避免意外消耗 quote quota。
- 初始最多 100 个证券；这与 Futu 文档的基础订阅额度相匹配。实际额度以 OpenD 中的 Quote Right 与 quota 为准。
- 未启动或未登录 OpenD 时，服务先在本机端口上以一秒超时快速失败；不会触发 SDK 的长时间自动重连。
- 所有 `/api/*` 端点仍由 fin-data 的 `X-Fin-Data-Token` 认证；不要通过前端匿名代理转发该端点。

## 运行验收

1. 启动已登录且只绑定 `127.0.0.1:11111` 的 OpenD。
2. 安装项目依赖：`pip install -r requirements.txt`。
3. 以带 token 的私网请求检查：`GET /api/v1/realtime/hk-futu/health`。
4. 再请求 `GET /api/v1/realtime/hk-futu/quotes`；只应返回配置 watchlist 的数据。
5. 验收响应中的 `source=futu.hk_lv1`、`observation_time`、`delay_seconds`、`stale=false`。若 OpenD 未登录、无 Quote Right、超过配额或行情陈旧，服务必须返回降级/错误，不能无声伪装为实时。

## 运行边界

- 当前实现使用订阅后的快照，不使用任何下单、解锁交易、账户资产或订单接口。
- Futu 的订阅在连接关闭后至少一分钟才可取消；不要把此端点当作任意代码的高频公共查询 API。
- 当需要持续推送、更多标的、bid/ask 或盘口时，先重新核验 Futu 的配额和授权，再添加独立 worker 与短 TTL 缓存。
- 日线仍由盘后 EOD 作业写入；Futu 盘中价格绝不覆盖 `mirror_hk_daily`。
