# myfund for macOS

> 原生回退版本保留。Mac / Windows 的统一客户端位于 `../myfund-desktop`，业务 UI 直接复用 `../myfund-web/src`；共享版通过真实账号与平台对照验收之前，不删除、不强制替换现有安装。新的共用业务界面优先在共享前端开发。

原生 macOS 客户端，最低支持 macOS 14。项目使用 Swift 6、SwiftUI 和少量 AppKit，直接复用 `https://myfund.work/api/*`。

## 已实现范围

- 原生账户闭环：图形验证码、密码/邮箱验证码登录、注册、找回密码、Keychain JWT、会话恢复、文字/图片头像、邮箱验证变更、Google 关联状态、语言/时区、密码、点数筛选分页与充值入口。
- macOS 应用框架：`NavigationSplitView` 品牌侧栏、全局搜索、菜单与快捷键、系统/浅色/深色外观、原生账户弹层及品牌 App Icon。
- 研究对话闭环：附件、`@` 子代理、`#` 因子、执行计划、研究事件、子任务结果、澄清/确认、自动化提案、停止、历史会话、分享与内联产物预览。
- 自选与持仓：股票/基金/持仓三类视图，分组新建、改名、默认与删除，搜索添加、移除和持仓增删改，实时行情、涨跌、市值及日内/52 周位置。
- 自动化：任务分组、启停、立即执行、请求停止、删除、状态轮询、运行统计、执行记录筛选分页、执行详情/数据/产物、版本历史、监控测试与信号历史、任务包文件浏览、等待确认、提案采纳/忽略、长期补充、重跑、预警修复、运行删除与报告反馈。
- 双模式自动化编辑器：可拖动工作流画布、类型化端口、节点检查器、缩放、撤销/重做；读取后端脚本库与能力目录，按 JSON Schema 生成脚本参数，支持数据接口、数据因子、监听条件和筛选阈值的原生配置，Harness 可根据实际连接的上游节点由 AI 生成可编辑指令；提示词创建支持任务字段、计划、时区和通知渠道，并使用后端版本契约保存。
- 产物中心：分析/自动化目录、Markdown/HTML/图片预览、表格与图表、下载导出、从对话或运行深链打开，以及原生知识图谱。
- 设置与集成：微信、飞书、钉钉、邮件、QQ、Telegram 的查看、配置、测试、默认渠道、消息开关及扫码连接；Agent 人设、分享管理、配对码和外观设置。
- SkillHubs：渠道任务与安装来源列表、过滤、详情及状态展示。
- Debug 预览数据与契约测试覆盖主要读取、写入、错误恢复和状态机流程。

## 本地运行

```bash
./scripts/test.sh
MYFUND_TEST_CONFIGURATION=release MYFUND_TEST_SCRATCH_DIR=/tmp/myfund-macos-tests-release ./scripts/test.sh
./scripts/package-release-app.sh
open .artifacts/MyFund.app
```

脚本会显式使用 `/Applications/Xcode.app` 的工具链，避免系统 Command Line Tools 与 Xcode SDK 小版本不一致。也可以在 Xcode 中选择 `File > Open`，打开本目录中的 `Package.swift`。

`package-release-app.sh` 会以 Release 配置生成品牌图标、组装可由 Finder 启动的 App Bundle，并执行 ad-hoc 本地签名。该包不包含样例预览入口，登录后的对话必须通过 `/api/chat` 交给线上 Harness。Developer ID、Hardened Runtime、公证与自动更新将使用独立发布流程。

无需真实账号检查登录后页面时，可单独构建仅用于 UI 验收的 Debug 样例包：

```bash
./scripts/package-debug-app.sh
open .artifacts/MyFund-Preview.app --args --preview-authenticated
```

样例包会显示“样例数据 · 未连接线上”标识，且不允许生成本地聊天回复，避免将演示内容误认为大模型结果。

## 安全约束

- JWT 只写入 macOS Keychain，不写入 `UserDefaults`。
- API 根地址默认固定为 `https://myfund.work/api/`。
- 日志不得输出 JWT、密码、验证码、Webhook 或附件正文。
- 核心业务页面全部使用 SwiftUI；只有 HTML 产物在禁用脚本、导航和外部资源的隔离 `WKWebView` 中预览。
