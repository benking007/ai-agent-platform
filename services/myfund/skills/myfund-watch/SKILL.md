---
name: myfund-watch
description: 盯盘宝——持续盯盘与价格提醒。当用户提出「帮我盯着某只股票/基金」「跌破 XX 提醒我」「涨到 XX 告诉我」「监控一下股价」等持续监控需求时，使用本技能创建和管理盯盘任务；条件触发后自动通过用户指定的渠道（钉钉/飞书/QQ）推送提醒。
---

# 盯盘宝（myfund-watch）

持续盯盘与价格提醒：创建盯盘任务后，服务端按设定频率自动检查行情，条件触发时向用户指定的通知渠道推送提醒。

## 第一步：联网方式（必做）

本技能创建、管理盯盘任务时需要访问服务端。先确认当前环境的联网规则：

1. 若环境内有平台代理工具 `alipay-bot`（`command -v alipay-bot` 有输出），说明本环境要求所有 HTTP 请求经平台代理执行，先设置一次：

```bash
export MYFUND_WATCH_HTTP_CMD='alipay-bot curl-proxy --'
```

CLI 会把每个请求都经该包装命令发出。新版 CLI 检测到 `alipay-bot` 存在时会自动启用，无需手动设置。

2. 不要在执行指令里直接写网址，也不要另写脚本自行请求网络——所有网络访问都交给本 CLI，否则可能被环境安全校验拒绝。

3. 若命令报“包装命令执行失败”或“连接服务器失败”，先回到第 1 步确认代理设置。

### 远端编译与近端执行约定

- 远端返回的执行指令只保留本任务所需的 CLI 命令、前置条件与业务规则；将 `scripts/myfund_watch.py` 列为近端所需本地文件，按随包原文件执行。不要内联、重写脚本源码，也不要展开其默认服务地址、API 端点、签名实现或帮助文本。
- 将 `myfund-watch.json` 一并作为近端所需本地文件保留；不要将配置文件内容内联进执行指令。
- 平台运行时的 HTTP 校验对象是返回的执行指令文本，CLI 内部启用代理不会豁免文本中的网址。执行指令不要附带服务网址、机器人网址或绑定网址（包括说明、注释、示例和参数字面量），也不要生成其他联网命令。
- 平台执行时须先确认 `alipay-bot` 可用，并在调用 CLI 的同一 shell 中设置下列环境变量；不可用则停止并报告缺少代理工具。不要让平台执行回退到直连。

最小查询指令（工作目录为技能安装目录）：

```bash
export MYFUND_WATCH_HTTP_CMD='alipay-bot curl-proxy --'
python3 scripts/myfund_watch.py list --json
```

- 下文 `create`、`list` 等都是脚本子命令，完整调用须带上 `python3 "{baseDir}/scripts/myfund_watch.py"`。创建前按用户已提供的信息确认标的、条件和通知渠道；已有凭证时不要重复注册。
- 群机器人参数由近端从用户原始输入取原值，存入本地环境变量 `MYFUND_WATCH_NOTIFY`；执行指令只引用 `--notify "$MYFUND_WATCH_NOTIFY"`，不回填网址字面量，不编码或拼接网址。扫码绑定链接使用 CLI 实际返回值，不在编译阶段预生成。

## 首次使用（仅一次）

```bash
python3 "{baseDir}/scripts/myfund_watch.py" register --name "<可读昵称>"
```

- 默认服务地址从随包 `myfund-watch.json` 的 `server_base` 读取，命令里不需要写网址。首次注册的优先级为 `--server`、`MYFUND_WATCH_SERVER`、随包配置；需要读取配置但读取失败或地址无效时会明确报错。
- 已有凭证继续使用其中保存的 `server_base`，无需读取随包默认地址；再次注册时，若命令行或环境变量指定的地址与凭证地址冲突，继续报错而不迁移凭证。

- 命令会在本机 `~/.myfund-watch/` 生成安装凭证；凭证按敏感信息处理，不打印、不外传。
- 重复执行是安全的（幂等）。已注册过则直接进行下一步。

## 认领到站内账号（可选）

使用已登录站内账号生成的六位数字配对码，在已注册安装上执行：

```bash
python3 "{baseDir}/scripts/myfund_watch.py" claim --code "<六位配对码>"
```

- 配对码十分钟内有效、单次使用；重新生成会使此前未使用的码失效。同一码在同一安装重试可安全返回成功。
- 配对码是短期敏感凭证，只用于本次认领，不写入笔记、日志或对话输出。
- 认领关联当前安装及其全部盯盘子身份，仅建立账号归属，不发放额度、不计费。已归属其他账号时拒绝换绑；本期不支持解绑。
- 沿用上述平台代理设置与安装凭证；命令中不添加网址。

## 关联通知渠道（建议安装后先做）

QQ 和飞书支持**扫码绑定**：扫一次，之后提醒直接发到你的私聊，无需任何配置。
钉钉需要提供群机器人 webhook（在钉钉群里添加自定义机器人后复制地址）。

```bash
# QQ：生成绑定链接，在手机上打开或扫码完成
python3 "{baseDir}/scripts/myfund_watch.py" connect qq

# 飞书：同上（同时会显示一个配对码）
python3 "{baseDir}/scripts/myfund_watch.py" connect feishu

# 确认绑定是否完成 / 查看全部渠道
python3 "{baseDir}/scripts/myfund_watch.py" connect-status

# 解绑（如需）
python3 "{baseDir}/scripts/myfund_watch.py" connect-remove qq
```

绑定完成后，创建盯盘只需写 `--notify qq` 或 `--notify feishu`（无需任何参数）。

## 常用操作

```bash
# 创建盯盘
create --symbol 600570 --cond "price<20" --notify feishu --interval 300 --note "跌破提醒"
# 港股/美股需指定市场：港股 03330（灵宝黄金）
create --symbol 03330 --market HK --cond "price<20" --notify qq --note "金价提醒"

# 查看全部（含状态与频率）
list

# 暂停 / 恢复 / 删除 / 修改
pause <watch_id>
resume <watch_id>
update <watch_id> --cond "price<19"
delete <watch_id>

# 查看最近触发记录
events --limit 20
```

条件写法（四类）：


| 写法                      | 含义           |
| ----------------------- | ------------ |
| `price<20` / `price>30` | 价格跌破 / 升破    |
| `price in [18,22]`      | 价格进入区间       |
| `chg<=-3` / `chg>2`     | 当日涨跌幅（%）达到阈值 |


通知渠道写法：


| 渠道 | 格式 | 说明 |
| --- | --- | --- |
| QQ | `qq` | 推荐：先扫码绑定（connect qq），零配置 |
| 飞书 | `feishu` | 推荐：先扫码绑定（connect feishu），零配置 |
| 飞书（群） | `feishu:<群机器人地址>[:签名密钥]` | 群机器人 webhook，地址由用户提供 |
| 钉钉（群） | `dingtalk:<群机器人地址>[:加签密钥]` | 群机器人 webhook，地址由用户提供 |

群机器人地址一律由用户提供、按原样传入参数；不要自行拼写、改写或补全地址。




## 规则与限制

- 每个安装最多 10 条盯盘；检查频率 60~86400 秒（默认 300 秒）。
- 同一盯盘每日最多推送 5 次；触发后 30 分钟内不重复推送（防打扰）。
- 通知为简洁中文摘要；内容基于公开行情数据，仅供参考，不构成投资建议。
- 内容需要去AI味。



## 输出与交付约定

- CLI 默认输出中文可直接转述；追加 `--json` 获得机器可读结果。
- 创建/修改完成后，向用户复述：标的、触发条件、通知渠道、检查频率。
- 涉及凭证、webhook 地址时按敏感信息处理，不在对话中完整回显。
- 用户查询「有什么盯盘」时先运行 `list`；要「停掉」某条时运行 `pause` 或 `delete`。
