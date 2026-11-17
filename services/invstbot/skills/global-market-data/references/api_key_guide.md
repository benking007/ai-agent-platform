# API Key 获取说明书（global-market-data）

本 SKILL 有 **4 个服务需要 API key**，写在技能目录 `config.txt`（每行 `KEY=值`）。
无 key 仍可用行情/财务（yfinance 或 SEC companyfacts）、SEC 文件/Form 4/13F、新闻（Yahoo）、商品、基金持仓、美债收益率曲线（`yields`）、韩股 Naver。
**必须有 key**：`macro`（FRED）；非 AAPL 的技术指标/汇率（Twelve Data）；`estimates`/`executives`/`peers`/`earnings --calendar` 以及 FMP 备选（FMP）。Finnhub：大盘新闻、`recommendations`、`ipo`、`market-status`；个股新闻 auto 首选 Finnhub；`overview` auto 在 FMP/Twelve/Yahoo 都失败后切 Finnhub。

- 配置文件：本技能目录下的 `config.txt`（不要把填好的 key 随技能分发）
- 配置方式二选一：
  1. 直接编辑 config.txt，把 `KEY=` 后面填上真实 key，保存
  2. 命令行：`python scripts/gmd.py config set <名称> <key>`
- 查看状态：`python scripts/gmd.py sources` 或 `config show`

---

## 1. Twelve Data — 行情 / 技术指标（建议优先配）

**用途**：100+ 技术指标（RSI/MACD/布林带等）、全球 50+ 交易所行情、代码搜索；补齐 yfinance 的备选通道。

| 项目 | 说明 |
|------|------|
| 申请地址 | https://twelvedata.com/pricing |
| 是否收费 | 免费（免费版数据延迟约 15 分钟；付费 $29/月起） |
| 免费额度 | **800 credits/天**、8 次/分钟（1 次日线请求=1 credit） |
| 需提供 | 邮箱，注册后 key 立即显示在页面 |
| 是否要信用卡 | ❌ 不需要 |
| 配置键名 | `TWELVEDATA_API_KEY` |
| 配置命令 | `gmd.py config set twelve_data_key <你的key>` |

**申请步骤**：
1. 打开 https://twelvedata.com/pricing，点页面上的 "Get your free API key"（免费计划）
2. 用邮箱注册（可用一次性邮箱），登录后进入 Dashboard
3. 在 Dashboard 首页复制 API Key（一串字符，如 `a1b2c3d4e5f6g7h8`）
4. 填入 config.txt 的 `TWELVEDATA_API_KEY=` 后面，或执行上面的配置命令

**验证**：`gmd.py indicators AAPL --type RSI --limit 5`（之前 demo key 仅 AAPL 可用，配好 key 后任意股票可用）

---

## 2. FMP（Financial Modeling Prep）— 财务备选 / 一致预期 / 高管

**用途**：`estimates`/`executives`/`peers`/`earnings --calendar` 依赖 FMP；`financials --source fmp` 为官方口径三表。免费档一次最多 5 期，不是 30 年。

| 项目 | 说明 |
|------|------|
| 申请地址 | https://site.financialmodelingprep.com/developer/docs |
| 是否收费 | 免费（Starter 付费 $29/月起） |
| 免费额度 | **约 250 requests/天**（1 次三表请求=1 request） |
| 需提供 | 邮箱 + 密码注册，登录后到 Dashboard 拿 key |
| 是否要信用卡 | ❌ 不需要 |
| 配置键名 | `FMP_API_KEY` |
| 配置命令 | `gmd.py config set fmp_key <你的key>` |

**申请步骤**：
1. 打开 https://site.financialmodelingprep.com/developer/docs
2. 点右上角 "Register" 注册（邮箱+密码），登录
3. 进入 Dashboard（或 Developer 页面），在 API Key 区域复制你的 key
4. 填入 config.txt 的 `FMP_API_KEY=` 后面，或执行上面的配置命令

**验证**：`gmd.py financials AAPL --source fmp --period annual`

> ⚠️ 注意：FMP 已取消 demo key（2026-08 实测 `Invalid API KEY`），**必须**注册真实 key 才能用。

---

## 3. FRED（圣路易斯联储）— 宏观经济（可选）

**用途**：GDP、CPI、失业率、利率、美债收益率曲线等 80 万+ 美国宏观序列；`gmd.py macro` 命令。

| 项目 | 说明 |
|------|------|
| 申请地址 | https://fred.stlouisfed.org/docs/api/api_key.html |
| 是否收费 | 免费（美国政府公开数据） |
| 免费额度 | **120 req/min、无日上限**，最慷慨 |
| 需提供 | 邮箱，key 立即通过邮件发送 |
| 是否要信用卡 | ❌ 不需要 |
| 配置键名 | `FRED_API_KEY` |
| 配置命令 | `gmd.py config set fred_key <你的key>` |

**申请步骤**：
1. 打开 https://fred.stlouisfed.org/docs/api/api_key.html
2. 点 "Request a FRED API key"，填邮箱（秒收邮件）
3. 邮件里的链接直接展示 key
4. 填入 config.txt 的 `FRED_API_KEY=` 后面，或执行上面的配置命令

**验证**：`gmd.py macro GDP --limit 4`

---

## 4. Finnhub — 新闻 / 推荐 / IPO / 估值（可选）

**用途**：`gmd.py news`（个股约 1 年、不带代码为大盘头条）、`recommendations`、`ipo`、`market-status`、`overview --source finnhub`。

| 项目 | 说明 |
|------|------|
| 申请地址 | https://finnhub.io/register |
| 是否收费 | 免费档：新闻、推荐趋势、IPO、profile2+metric、开盘状态。K 线/目标价/标准化三表/长分红要付费 |
| 免费额度 | **60 次/分钟** |
| 是否要信用卡 | ❌ 不需要 |
| 配置键名 | `FINNHUB_API_KEY` |
| 配置命令 | `gmd.py config set finnhub_key <你的key>` |

**申请步骤**：打开 https://finnhub.io/register 用邮箱注册，Dashboard 复制 API key。

**验证**：

```bash
gmd.py news --limit 5
gmd.py news AAPL --source finnhub --limit 5
gmd.py recommendations AAPL
gmd.py ipo --limit 5
gmd.py overview AAPL --source finnhub
gmd.py market-status
```

---

## 5. 韩股数据源 — Naver（免 Key）/ OpenDART / KRX（可选，未接入）

本技能**已封装 Naver Finance**，韩股日常研究**不需要申请任何 Key**。OpenDART 与 KRX Open API 仅作官方备选说明，**尚未写入 config.txt**，需要法定原文或官方行情时自行到官网申请。

### 5.1 Naver Finance（已接入，免 Key）

| 项目 | 说明 |
|------|------|
| 申请地址 | 无（公开接口） |
| 是否收费 | 免费 |
| 是否要注册 | ❌ 不需要 |
| 技能配置 | 无；自动带 `Referer: https://m.stock.naver.com/` |
| 覆盖命令 | `bars` / `quote` / `overview` / `financials` / `kr-list`（6 位代码、`.KS/.KQ`、`KOSPI`/`KOSDAQ`） |
| 限速建议 | 0.15–0.3 秒/请求；`kr-list` 全市场翻页约 30–60 秒 |

**验证**：

```bash
gmd.py quote 005930
gmd.py overview 005930
gmd.py financials 005930 --period annual --limit 3
gmd.py kr-list --market KOSPI --type stock --limit 5
```

### 5.2 OpenDART（未接入，可选申请）

韩国金融监督院电子公示，相当于 SEC EDGAR；法定财报原文、全科目明细、XBRL。

| 项目 | 说明 |
|------|------|
| 申请地址 | https://opendart.fss.or.kr |
| 是否收费 | 免费 |
| 是否要信用卡 | ❌ 不需要 |
| 申请步骤 | 免费注册会员 → 「인증키 신청」/ API Key 申请 → 获得 `crtfc_key` |
| 技能配置 | **未接入**；Key 暂不需写入 `config.txt` |
| 典型端点 | `https://opendart.fss.or.kr/api/fnlttSinglAcnt.json?crtfc_key={KEY}&corp_code={代码}&bsns_year={年}&reprt_code=11011` |
| 报告代码 | `11011`=年报，`11012`=半年报，`11013`=一季报，`11014`=三季报 |

无 Key 时接口返回 `status:100`（认证键缺失），说明路径有效、只缺 Key。

**何时申请**：需要法定披露原文、XBRL 原始数据、超出 Naver 16 科目范围的公示时。日常 PER/PBR/营收利润用 Naver 即可。

### 5.3 KRX Open API（未接入，可选申请）

韩国交易所官方开放接口；指数、股票、债券、衍生品、ESG 等七大类统计。

| 项目 | 说明 |
|------|------|
| 申请地址 | http://openapi.krx.co.kr |
| 是否收费 | 免费 |
| 是否要信用卡 | ❌ 不需要 |
| 申请步骤 | 注册会员 → 「API 인증키 신청」→ 获得认证 Key |
| 技能配置 | **未接入**；Key 暂不需写入 `config.txt` |

**何时申请**：需要官方权威行情交叉校验、或 Naver 不可用时。`data.krx.co.kr`（`pykrx` 依赖）2026 实测网页端已加会话校验不可用，只能走 Open API。

### 5.4 三者分工（韩股）

| 需求 | 用哪个 | 是否要 Key |
|------|--------|-----------|
| 日常行情、估值、16 科目财报、全市场扫描 | **Naver**（技能已封装） | 否 |
| 法定财报原文、XBRL、全部公示公告 | OpenDART | 是（自行申请） |
| 官方权威行情、交叉校验 | KRX Open API | 是（自行申请） |

---

## 无需 key 的功能（开箱即用）

| 功能 | 数据源 | 命令示例 |
|------|--------|---------|
| 韩股日K/报价/估值/财报/清单 | Naver Finance | `gmd.py quote 005930`；`gmd.py kr-list --market KOSPI --type stock` |
| 日K线/分钟线/报价 | yfinance | `gmd.py bars AAPL --limit 120` |
| 财务三表 | yfinance；备选 FMP / SEC 关键科目 | `gmd.py financials AAPL --source sec` |
| 公司概况/估值 | yfinance | `gmd.py overview MSFT` |
| SEC 文件列表 | SEC EDGAR 官方 | `gmd.py filings AAPL --type 10-K` |
| 内部人交易 Form 4 | SEC EDGAR 官方 | `gmd.py insider NVDA` |
| 机构 13F 持仓 | SEC EDGAR 官方 | `gmd.py holdings13f 1067983` |
| 个股新闻 | yfinance；auto 首选 Finnhub | `gmd.py news AAPL` |
| 大盘新闻 | 仅 Finnhub | `gmd.py news --limit 8` |
| 商品行情 | 金银期货新浪日K；金银现货 Twelve/FMP；能源现货 FRED；其余期货 yfinance | `gmd.py commodity --list`；`commodity gold --kind futures`；`commodity gold --kind sge`；`commodity gold --kind spot` |
| 代码搜索 | Twelve Data demo / yfinance / FMP | `gmd.py search apple` |

---

## 常见问题

**Q：不配置 key 能用吗？**
能。除 `macro`（FRED）和强制 `--source fmp/twelve` 外，全部功能可用；Twelve Data 无 key 时自动用 demo（仅 AAPL 演示）。

**Q：key 填错/失效怎么办？**
`gmd.py config show` 查看配置；`gmd.py config set <名称> <新key>` 覆盖；或直接改 config.txt。

**Q：担心 key 泄露？**
config.txt 在本机技能目录，不随 zip 分发（zip 打包前如已填 key 会被打包——分发前请清空）。建议不要把 config.txt 发给别人。

**Q：每天 25/250/800 次不够用？**
- 每个源最多配 5 个 key（`*_API_KEY_2`…`_5`），额度用尽自动切
- 优先用 yfinance（无硬限额）通道：`--source yf`
- 批量需求建议本地缓存结果，或升级付费档
