# 成稿输出契约：图表输出规范

工作流 writer 与后续编辑阶段使用相同规范，产物格式仍为 Markdown 或 HTML。
不得用代码围栏包裹整篇文档；正文内允许以下独立的 `chart` 围栏。HTML 成稿把围栏独立成行放在正文标签之间，由后端转换，模型不输出脚本或图表容器。

## 使用条件与红线

- 只在可靠材料读数有助于解释趋势、对比或构成时画图；数值必须来自材料，数据不足或不确定就不出图。
- 单篇建议 0–3 张；不得用图表替代结论文字。
- 类型仅限 `line`、`bar`、`pie`、`candlestick`；不得输出外部资源或脚本。
- `source` 写读者可理解的公开材料出处，不写内部文件名或接口路径。
- 下例只是格式示例，实际成稿必须使用材料中的读数，编辑阶段须保留读数、单位和出处。

```chart
{"type":"line","title":"收盘价变化","unit":"元","categories":["2026-08-20","2026-08-21"],"series":[{"name":"收盘价","data":[1275.16,1285.13]}],"source":"材料中的收盘价记录","note":"同一口径的两个交易日"}
```

## 冻结字段与后端校验

| 字段 | 行为 |
| --- | --- |
| type | 必填，只接受上述四种小写值 |
| title / unit / source / note | 字符串；title ≤60 字、note ≤200 字；note 可选。缺省展示元信息为空字符串，缺省 note 不输出；生成要求仍须注明单位和出处 |
| categories | line/bar/candlestick 必须有 1–120 项字符串；pie 可省略，按 `1`、`2`…补齐；显式提供时也须有 1–120 项并匹配 data |
| series | 1–6 条；每条 name 为 ≤30 字字符串，data 为 1–120 项；提供 categories 时所有 data 等长 |
| line / bar | data 只能是有限数值，不接受布尔、字符串数字、null、NaN、Infinity |
| pie | 校验所有提供的 series 后只保留第一条；非负有限数，至少一项为正 |
| candlestick | 第 1 条 data 为 `[open,close,low,high]` 四元组数组，有限数且 `low ≤ open/close ≤ high`；额外 series 为有限数数组，展示为叠加折线 |

每个 JSON 块最多 65,536 字符，防止异常数据占用过量资源；字数按 Unicode 码点计。未知字段不传入渲染器。
`app/artifact_charts.py:parse_chart` 返回规范化字典或 `None`。`validate_material_values` / `material_validator` 是未来材料逐值核对的 hook，当前只做基本数值合理性校验，不声称已核对出处。

JSON 解析、类型、超限、长度、数值或 hook 失败，以及围栏未闭合时，都输出原内容的 `<pre><code>` HTML 转义形式；不抛错、不阻断落盘。Markdown 原文件保留原 chart 块。支持反引号和波浪线围栏，普通代码块中的 chart 示例不会被执行；原有表格及正文 HTML 转义保留。

## 分享页与 HTML 产物

合法块转换为 `.mf-chart[data-chart]` 容器；JSON 属性、标题和出处均转义。没有图表的页面不注入资源。

本地资源来自前端已安装的 Apache ECharts 5.6.0，原样复制到 `static/vendor/echarts.min.js`，保留 LICENSE 和 NOTICE。公开静态路由 `/share/static/vendor/echarts.min.js` 与 `/share/static/artifact-charts.js` 由分享路由注册，不需要登录。

为了下载后也能离线查看，实际页面将这两个本地文件的内容内联在 `</body>` 前，只注入一次，不请求 CDN 或静态 URL：

```html
<div class="mf-chart" data-chart="{&quot;type&quot;:&quot;line&quot;,...}">...</div>
<style>/* 本地图表布局 */</style>
<script id="mf-echarts-runtime">/* static/vendor/echarts.min.js 原文 */</script>
<script id="mf-chart-renderer">/* static/artifact-charts.js 原文 */</script>
```

渲染器读取属性并再次约束类型/规模，只构造四种图表所需的选项。tooltip 用 canvas richText，标签不拼 HTML；宽度随容器变化，文字/分隔线颜色继承页面样式并响应亮暗主题。来源和注释始终为可读文本；JavaScript 禁用时显示 noscript 说明；本地资源缺失或图表失败时保留“请参阅正文”的说明。

分享 CSP 保留不含 `allow-same-origin` 的 sandbox，只在图表页添加 `allow-scripts`，`script-src` 仅允许两个固定本地脚本原文的 SHA-256 哈希；不允许任意内联脚本。静态资源部署更新后随服务正常发布加载，本任务不重启服务。

## 防泄露兼容

`WORKFLOW_INTERNAL_LEAK_RE` 不变：四类图表及冻结字段不命中规则。提示词仅把“不加代码围栏”收窄为“不用围栏包裹整篇”，并给 HTML 成稿增加 chart 块这一处例外；不屏蔽图表内容的泄露检查。内部路径等即使写进 source 仍会被拦截。

## 定向验证

在 `services/invstbot` 运行以下命令，强制只使用本地 `myfund_test_local`。浏览器探针使用主机 `python3` 中已安装的 Playwright/Chromium，通过内存路由加载真实分享响应（含 CSP），不访问外部网络、不启动服务。其他环境不设置 `MYFUND_CHART_BROWSER_SMOKE` 时仅跳过这一可选探针，常规单测仍运行。

```bash
DB_ENGINE=mysql MYFUND_TEST_REMOTE=0 MYFUND_DB_HOST=127.0.0.1 \
MYFUND_DB_PORT=3306 MYFUND_DB_NAME=myfund_test_local MYFUND_DB_USER=myfund_test \
MYFUND_CHART_BROWSER_SMOKE=1 ./run_tests.sh \
  app/tests/test_artifact_charts.py app/tests/test_artifact_share.py \
  tests/test_analysis_artifacts.py app/tests/test_html_report.py \
  app/tests/test_workflow_runner.py app/tests/test_artifacts.py \
  tests/report_regression/test_matrix.py
```
