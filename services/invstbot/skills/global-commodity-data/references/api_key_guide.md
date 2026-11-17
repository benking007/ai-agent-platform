# API Key 申请（global-commodity-data）

无 key 即可用：`catalog`、`jodi`、`faostat`、`bgs`、`cot`、`rigs`、`gold *`、`usda psd`（PSD Online 整库 CSV）、`prices --source pinksheet|imf`、`lme stocks`、`opec news`、`opec momr`。

必须有对应 key（均为免费、仅需邮箱，不要求海外身份）：`eia`、`prices --source eia`、`usda nass`、`gie`。

配置文件：本技能目录 `config.txt`。或 `python scripts/gcd.py config set <名称> <key>`。查看：`config show` / `sources`。

## 1. EIA — 能源库存 / STEO / 现货价

| 项目 | 说明 |
|------|------|
| 申请 | https://www.eia.gov/opendata/register.php |
| 收费 | 免费，邮箱即发 |
| 用法 | query 参数 `api_key`（必须在 URL 里，放 header 无效） |
| 额度 | 约 9000 次/小时，burst <5/s |
| 配置名 | `eia_key` → `EIA_API_KEY` |

## 2. USDA NASS QuickStats — 美国农业统计

| 项目 | 说明 |
|------|------|
| 申请 | https://quickstats.nass.usda.gov/api |
| 收费 | 免费，邮箱表单 |
| 用法 | query 参数 `key` |
| 额度 | 单次最多 50000 行 |
| 配置名 | `usda_nass_key` → `USDA_NASS_API_KEY` |

## 3. GIE AGSI / ALSI — 欧洲气库存与 LNG

| 项目 | 说明 |
|------|------|
| 申请 | https://agsi.gie.eu/#/api 或 https://alsi.gie.eu/#/api 注册（姓名、邮箱、密码、公司） |
| 收费 | 免费 |
| 用法 | 请求头 `x-key` |
| 配置名 | `gie_key` → `GIE_API_KEY` |

一把 key 同时用于 AGSI 与 ALSI。无 key 或 key 错时 HTTP 仍可能 200，body 为 `error: access denied`，命令必须报错退出。
