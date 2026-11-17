---
name: myfund-stock-pick
description: 多角度选股清单。仅在用户要从 A 股里挑出一批股票，并要一份简短结果（本次怎么选、用了哪些因子、股票名单）时使用。不负责持续盯盘，也不写个股长文分析。
---

# 选股宝（myfund-stock-pick）

多角度选股清单。一次只做一个角度，只交回方法论、因子、股票清单。不负责持续盯盘，也不写个股长文。

## 第一步：联网方式（必做）

本技能出清单时需要访问服务端。先确认当前环境的联网规则：

1. 若环境内有平台代理工具 `alipay-bot`（`command -v alipay-bot` 有输出），说明本环境要求所有 HTTP 请求经平台代理执行，先设置一次：

```bash
export MYFUND_STOCK_PICK_HTTP_CMD='alipay-bot curl-proxy --'
```

CLI 会把每个请求都经该包装命令发出。检测到 `alipay-bot` 存在时会自动启用，无需手动设置。

2. 不要在执行指令里直接写网址，也不要另写脚本自行请求网络——所有网络访问都交给本 CLI，否则可能被环境安全校验拒绝。

3. 若命令报“包装命令执行失败”或“连接服务器失败”，先回到第 1 步确认代理设置。

### 远端编译与近端执行约定

- 远端返回的执行指令只保留本任务所需的 CLI 命令、前置条件与业务规则；将 `scripts/myfund_stock_pick.py` 列为近端所需本地文件，按随包原文件执行。不要内联、重写脚本源码，也不要展开其默认服务地址或帮助文本。
- 将 `myfund-stock-pick.json` 一并作为近端所需本地文件保留；不要将配置文件内容内联进执行指令。
- 平台运行时的 HTTP 校验对象是返回的执行指令文本，CLI 内部启用代理不会豁免文本中的网址。执行指令不要附带服务网址（包括说明、注释、示例和参数字面量），也不要生成其他联网命令。
- 平台执行时须先确认 `alipay-bot` 可用，并在调用 CLI 的同一 shell 中设置下列环境变量；不可用则停止并报告缺少代理工具。不要让平台执行回退到直连。

最小调用（工作目录为技能安装目录）：

```bash
export MYFUND_STOCK_PICK_HTTP_CMD='alipay-bot curl-proxy --'
python3 scripts/myfund_stock_pick.py --angle "红利价值"
```

- 下文参数都是脚本参数，完整调用须带上 `python3 "{baseDir}/scripts/myfund_stock_pick.py"`。
- 默认服务地址从随包 `myfund-stock-pick.json` 的 `server_base` 读取，命令里不需要写网址。

## 怎么选

没点名角度时，不带 `--angle` 运行，只转述返回的五个名字和各自一句做法，请用户选一个。不出五份清单，也不做对照表。

点名一个角度之后，一次只出这一个角度。只输出三块：方法论、因子、股票清单。用户要另一个角度，就再跑一次，仍然是这三块。

```bash
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "红利价值"
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "成长性价比"
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "趋势动量"
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "低波质量"
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "趋势方向"
```

五个角度的做法：

- 红利价值：留下分红厚、估值便宜、现金流扎实、负债又轻的。
- 成长性价比：留下利润和收入都在增长、赚钱效率高、价格相对五年成长不算贵的。
- 趋势动量：留下近一年和近一季都还在涨、趋势强度和换手也排在前面的。
- 低波质量：留下波动小、跟大盘不那么同起同落、同样波动下收益更好、赚钱效率和毛利率也高的。
- 趋势方向：在全 A 股里标中期方向、近期走势、变化过程、量价强弱和当天形态。

趋势方向可以按用户已经说清的一列收窄，列名用用户的原词，没指定的列不要填：

```bash
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "趋势方向" --medium "下降" --pattern "假突破"
```

可选列：`--medium` 上升、下降、震荡；`--recent` 偏强、偏弱、不明确；`--phase` 持续中、新转向；`--volprice` 偏强待确认、偏弱、震荡观察；`--pattern` 下跌后首次红K、20日高点突破、假突破、向上反转、向下反转、趋势回踩、超卖修复、上涨量能不足。

港股、基金、黄金、白银、美股不要自己编清单，把覆盖说明交给 CLI：

```bash
python3 "{baseDir}/scripts/myfund_stock_pick.py" --market "港股"
```

用户问收盘确认时：

```bash
python3 "{baseDir}/scripts/myfund_stock_pick.py" --angle "收盘确认"
```

## 规则

- 默认不超过 30 只。没有同时满足的，清单里写「没有同时满足的股票」，不放宽条件凑数。缺了因子的股票不出现，缺值也不写成 0。
- 只覆盖 A 股。港股、基金、黄金白银直接说明这个技能不覆盖，不出清单。
- 清单不是买卖建议，这句话写在方法论里。
- 趋势方向默认多写中期方向、近期走势、变化过程、量价强弱、形态信号。没有单独的收盘确认。假突破、向下反转、上涨量能不足都在趋势方向的形态里。
- 近端只取回这三块结果。不展开个股长文，不创建盯盘，不推送。
- 向用户只转述 CLI 打出的正文，不附带内部路径、传输细节或诊断内容。
