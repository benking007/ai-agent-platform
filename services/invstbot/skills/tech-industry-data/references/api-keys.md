# API Key 配置说明书

本 SKILL 绝大多数命令走官网公开页 / 免费新闻稿，**不需要 Key**（SEC 财报类命令也不需要）。只有美国宏观、美国州级用电、第三方产能估算，以及 PDF→Markdown 才要凭证。

配置文件：技能根目录的 `config.txt`。  
查看状态：`python scripts/tech.py config show`

---

## 1. 要不要配？

| 要跑的命令 | 需要的 Key | 建议 |
|---|---|---|
| `nbs` / `miit` / `idc` / `counterpoint` / `panel` / `ipc` / `synergy` / `delloro` / `ai *` / `semi wsts` / `semi sia` / `semi korea motie` / `semi taiwan` 等 | **无** | 直接跑 |
| `ai power --source eia` | `EIA_API_KEY` | **建议配**：美国州级商业部门售电量实测，是 AI 用电压力里唯一的实测序列；其余 `--source iea\|lbnl` 不用 Key |
| `semi fred` | `FRED_API_KEY` | 可选：美国半导体工业生产/产能利用率 |
| `semi sa *` | `SA_API_KEY` | 可不配：无 Key 走匿名层（GET 20 次/天）。免费 Key 提到 100 次/天；本 skill 只走 GET |
| `pdf *` | `MINERU_TOKEN` | 用 PDF 命令时配，见第 5 节 |

缺 Key 的命令会直接报错退出，不影响其他命令。`catalog` 里没有 `key` 字段的命令都不用配。

---

## 2. 凭证放哪、谁优先

读取顺序（`scripts/providers/common.py` 的 `get_key`）：

```
进程环境变量（同名大写）  →  config.txt（KEY=值）  →  仍空则视为未配置
```

---

## 3. 怎么写入

在本 SKILL **根目录**执行：

```bash
python scripts/tech.py config set fred_key   <你的key>
python scripts/tech.py config set eia_key    <你的key>
python scripts/tech.py config set sa_key     <你的key>
python scripts/tech.py config show
```

| 命令别名 | `config.txt` 字段 / 环境变量名 |
|---|---|
| `fred_key` | `FRED_API_KEY` |
| `eia_key` | `EIA_API_KEY` |
| `sa_key` | `SA_API_KEY` |

也可以直接改 `config.txt`，值不要加引号。临时覆盖用环境变量（PowerShell：`$env:FRED_API_KEY = "你的key"`）。

---

## 4. 申请与验证

全部免费注册。申请后把字符串原样贴进去，不要加 `Bearer ` 前缀。

### 4.1 圣路易斯联储 `FRED_API_KEY`（可选）

- 申请：https://fredaccount.stlouisfed.org/login/secure/ → My Account → API Keys → Request API Key。  
- 用途：`semi fred`（半导体工业生产、产能、利用率、PPI）。

```bash
python scripts/tech.py semi fred --limit 3
```

### 4.2 美国能源信息署 `EIA_API_KEY`（建议）

- 申请：https://www.eia.gov/opendata/register.php，填邮箱，Key 发到邮箱。  
- 用途：`ai power --source eia`（州级商业部门零售售电量，默认弗吉尼亚、得克萨斯和全国）。商业部门含办公、零售和数据中心，不是数据中心专用电量。

```bash
python scripts/tech.py ai power --source eia --state VA,TX,US --limit 6
```

### 4.3 Silicon Analysts `SA_API_KEY`（可不配）

- 申请：https://siliconanalysts.com/developers  
- 用途：`semi sa fabs`、`semi sa hbm-pricing` 等。第三方估算，不是官方统计。本 skill 只调 **GET** 读接口，不走 POST Calculate。
- 鉴权：官网写请求头 `X-API-Key`。未配置时走匿名层。

官网用量（以 https://siliconanalysts.com/developers 当前表为准）：

| 档位 | GET | POST Calculate | 历史深度 | 鉴权 |
|------|-----|----------------|----------|------|
| Anonymous（无 Key） | **20 次/天** | 10 次/天 | 仅当前快照 | 不需要 |
| Free API key | **100 次/天** | 20 次/天 | 预览：最近约 3 个点 / 30 天 | `X-API-Key` |
| Pro API key | 10,000 次/小时 | 10,000 次/小时 | 完整序列 + 导出 | `X-API-Key` |

`semi sa *` 一次命令通常消耗 **1 次 GET**。匿名层只够当天扫几条；常用就配免费 Key。完整历史要 Pro，本 skill 不封装付费档。

---

## 5. MinerU Token（PDF 命令专用）

`pdf *` 调用本机 `mineru-pdf-extractor` skill。Token **只写在 mineru 的 `config.json`**，不写进本目录 `config.txt`。

1. 申请：https://mineru.net/ 注册后在控制台复制 Token。  
2. 打开（没有就新建）`~/.cursor/skills/mineru-pdf-extractor/config.json`：

```json
{
  "MINERU_TOKEN": "sk-你的真实Token",
  "MINERU_BASE_URL": "https://mineru.net/api/v4"
}
```

3. 检查：

```powershell
python $HOME\.cursor\skills\mineru-pdf-extractor\scripts\mineru_extractor.py check-config --config $HOME\.cursor\skills\mineru-pdf-extractor\config.json
```

---

## 6. 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| `[错误] 缺少 XXX_API_KEY。申请 … 后执行：…config set …` | 文件和环境变量都是空 | 按第 4 节申请后 `config set` |
| `config set` 成功但命令仍说缺少 | 没在技能根目录执行 | `cd` 到本 SKILL 根再设 |
| FRED / EIA 报 invalid key | 复制时多了空格、换行 | 重新 `config set` |
| `config show` 有值但命令走了另一套 | 环境变量残留旧 Key（优先级更高） | 清掉同名环境变量 |
| `pdf` 提示未找到 mineru-pdf-extractor | 本机没装该 skill | 先安装，再填 `config.json` |

---

## 7. 安全

- `config.txt` 和 mineru 的 `config.json` 是明文密钥，不要发到聊天、邮件、公开仓库，也不要写进报告或 `downloads/` 样例。  
- 怀疑泄漏：到官网作废/轮换，再 `config set` 覆盖。
