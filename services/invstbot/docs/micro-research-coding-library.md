# 微应用内置组件与 Coding Skills

`app.micro_research_coding_library` 提供只读工具 `invstbot_coding_library`。这是微应用内部参考库，不是 Codex 技能。读取资源不会执行代码、联网或扩大生成器及产物权限。

库版本为 `micro-coding-20261105.1`；资源独立版本为 `1.0.0`。资源标识固定，工具不接受文件路径。

| 标识 | 用途 | 数据权限 |
| --- | --- | --- |
| `component.quote_card` | 行情卡、标的切换、刷新与异常状态 | quote |
| `component.compare_table` | 固定标的比较、文字筛选、价格排序 | quote |
| `component.readable_chart` | 同一公开估值指标的 CSS 条形比较 | basic_analysis |
| `component.state_feedback` | 加载、空态、错误及重试控制器 | 基础无需；bridge 示例需 quote |
| `component.responsive_layout` | 品牌字体、双列/单列研究布局 | 无 |
| `skill.research_panel` | 数据、精度、局部编辑及验收开发约定 | 无 |

先查看目录或搜索，只在需要时读取一个资源：

```json
{"action":"list"}
{"action":"search","query":"排序","kind":"component","limit":3}
{"action":"read","id":"component.quote_card","sections":["html","css","javascript"]}
{"action":"read","id":"component.quote_card","sections":["acceptance","notes"],"version_id":"micro-coding-20261105.1"}
```

Python 接口：

```python
from app.micro_research_coding_library import (
    MICRO_CODING_LIBRARY_TOOL,
    query_coding_library,
)

result = query_coding_library({"action": "read", "id": "component.quote_card"})
```

`list/search` 仅返回目录元数据。`read` 返回选中资源及选中 sections；未指定 sections 时返回该资源全部内容。可选 sections 为 overview、html、css、javascript、bridge、acceptance、notes。查询最多 120 字，单资源和工具响应各最多 20,000 UTF-8 字节，单文本节最多 6000 字。响应为独立副本，修改返回值不会影响库。

每个组件的 HTML/CSS/JavaScript 可以组装到同一个 `index.html`；`manifest.json` 继续使用原平台契约。组件均无 CDN、依赖、fetch、存储、表单、导航或 SVG。组合组件时保留唯一 main/h1，避免重复 ID，并按实际功能声明权限。

行情卡、比较表及图表已经包含公开 bridge 调用。状态反馈组件本身不取数，采用其 bridge 接线示例时才需要追加示例代码与 quote 权限。比较表是固定标的查询，不提供全市场选股。图表只比较已返回的同一估值指标，不凭空构造历史行情。

acceptance 节提供 P1 闭合 DSL 模板。使用时将对应 function_id 加入 functions，将数据需求加入 data_needs，并同步检查目标、选择器和参数。模板不能直接充当测试通过证明；服务器仍需对实际产物执行 test、visual_qa 和 business_acceptance。旧版本或同任务已接受用例不能静默删除。

`microFormat` 显示价格两位、明确指定单位净值时四位；原始数值用于计算和排序。真正的零显示 `0.00`，缺失、空串、布尔和非有限值显示 `—`。净值格式化函数不代表微应用新增基金接口；基金、黄金专用数据、私有持仓、视频 OCR、定时任务仍受原能力限制。

模拟浏览器验收验证已声明用例与数据绑定。外部来源还需生成器真实只读 probe，并与 URL 或管理员 MCP 工具/参数绑定；来源访问成功不等价于全部自然语言需求或线上数据准确性已验证。

验证命令（离线固定数据，不调用真实模型）：

```sh
DB_ENGINE=sqlite MYFUND_DISABLE_DOTENV=1 python -m pytest -q tests/test_micro_research_coding_library.py
DB_ENGINE=sqlite MYFUND_DISABLE_DOTENV=1 MICRO_BROWSER_INTEGRATION=1 python -m pytest -q tests/test_micro_research_coding_library.py
```
