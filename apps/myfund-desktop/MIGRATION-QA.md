# 共享桌面客户端迁移验收

日期：2026-10-09。基于当日获取的远端 main `96154ea8e9b7efa297340f453374a2a11570999a`，实施分支 `codex/shared-myfund-desktop`。本轮未推送 main、未部署 Web 或后端。

## 已落地的维护方式

- Web、Mac、Windows 的业务界面统一为 `apps/myfund-web/src`，桌面入口直接 import，不复制页面，也不再保存 Windows 的旧 Web 快照。
- 业务依赖由 Web 的 package.json / lock 管理。桌面 Vite 从 Web 的真实 node_modules 解析，桌面包只维护 Electron 和构建工具依赖。
- Electron 实现统一在 `apps/myfund-desktop/electron`；Mac 的菜单、交通灯、Dock 重开窗口与 Windows 的标题栏集中于 `platform.cjs`。
- 原 Windows 目录保留命令转发入口与使用说明；旧安装包不覆盖。SwiftUI Mac 源码保留，仅增加迁移说明，原生凭据不迁入共享版。
- Web 的最新回复分阶段处理、余额不足提示、账户逾期提示及 Google 完成页保留；Windows 的画布测量缓存、连线编辑、桌面 Google 登录、充值与商店窗口能力合回共享源码。
- 新增 Mac / Windows CI 测试及构建矩阵。工作流尚未在远端执行。
- 开发服务排除安装包输出的文件监听，避免打包生成 HTML 许可证时触发页面重载、清空未保存的画布样本。

## 自动化与构建结果

| 范围 | 本轮结果 | 边界 |
| --- | --- | --- |
| 共享业务 / 界面回归 | 2,199 项通过，0 失败 | 包括指标契约、编辑器状态、组件回调与双语文案；不等同线上逐项执行 |
| 桌面壳 / 安全 / 平台回归 | 59 项通过，0 失败 | 包含原 Linux 导航测试；不等同 Linux 实机验收 |
| Web 与桌面生产构建 | 均通过 | 自动化等部分 chunk 超过 500 kB，仍有拆包优化空间 |
| Mac Apple Silicon | 0.2.0 `.app` 构建并实际启动 | 未签名、公证；Intel 未构建实测 |
| Windows ARM64 / x64 | 0.2.0 ZIP 构建 | 本轮未在 Windows 虚拟机安装与操作，不宣称 Windows 10 / 11 实机通过 |
| 安装包内容 | 本地 UI、安全主进程、薄入口 | 开发 QA 页面和测试 fixture 不进入生产包 |

可复现命令见 README；需 Node 24 LTS，分别在 Web 和桌面目录 npm ci。此次使用缓存的官方 Electron 44.5.1 Runtime；Windows ZIP 校验由打包脚本强制执行。

可见试用目录：`/Volumes/工作区/Work/ai-platform/apps/myfund-macos/共享客户端测试包/`。完整解压 Mac ZIP 后运行 MyFund.app，不覆盖 Applications 中既有原生 App。Windows ZIP 同样需要完整解压，不能在压缩包内直接运行 exe。

| 0.2.0 验证包 | SHA-256 |
| --- | --- |
| MyFund-0.2.0-macos-arm64.zip | `fbba5b513590cd12ceb9cd11b5ba7a11857ed7c22b307370191c1462874a22b9` |
| MyFund-0.2.0-arm64-win.zip | `588c3ae613ff73eb498768cb250f203263f73236fc56afa9118da8f4d7483f1f` |
| MyFund-0.2.0-win.zip | `5676bb5083c6f1a9905ef64f12dc67667a2a84bebdf93cec75be4411d80ad447` |

最终 Mac 包再次启动确认登录 UI 和 Google 按钮可见。Mac 与两种 Windows 产物使用完全相同的 app.asar，SHA-256 均为 `f6a64d733f1cf5d38ebb7dfb01a665bfd649a6172769d06e8fe478f2fe42e30a`。

## 真实 UI 验证

### 实际打包的 Mac App

- `app://myfund/login` 成功加载共享登录页面，Google 按钮可见；没有填写密码、解决验证码或提交登录。
- Mac 原生编辑菜单可见。测试邮箱输入支持 Cmd+A 全选替换、Cmd+Z 撤销，测试内容随后清空。
- 关闭窗口后可重新打开，应用仍存活；生命周期测试确认 IPC / 权限 / 下载监听不重复注册。

### Mac 原生开发验收窗口

加载同一共享前端的 `/desktop-qa`；明确标注无账号、无保存、无任务执行、无费用。不是线上业务结果。

- 中文多行粘贴成功，发送按钮随内容变为可用。中文键盘组合态仍需人工实测，不能以粘贴替代 IME 验收。
- 内容滚动能回到第一轮表格；玻璃输入条没有实色底部背景，模型旁的小箭头可见。
- 表格样本正文计算样式为 13px、字重 400、行高 23.4px、单元格 padding 14px 16px；实机截图确认阅读留白。
- 截图：可见测试包目录的 `共享表格-Mac实机验收.png`。
- 开发窗口日志有两次 `ResizeObserver loop completed with undelivered notifications` 警告；没有导致粘贴、滚动验证失败，尚未证明所有布局观察器在真实组合输入时无循环。保留为后续真实账号 / 输入法验收关注项，不据此宣称完全无界面异常。

### 本地浏览器中的共享画布

以下使用真实鼠标点击、拖动共享组件，不是直接修改 React 状态：

- 指标节点从 `(260, -220)` 拖到约 `(395.6, -95.9)`，四条 SVG 连线路径均保留。
- 画布向左、右、上、下平移，缩放及适应画布能更新视图。
- 点击连线后出现删除入口，删除后从 4 条变为 3 条；从产品输出拖到指标输入重建，恢复 4 条。
- 重新连线的契约与回调另有自动化回归覆盖；本轮未宣称原生 Windows 中的连线重接实操通过。

## 依赖与安全

合并时统一 ECharts、路由和构建依赖，并替换历史镜像下载地址为官方 npm registry。

- 当日 Web `npm audit`：0 已知漏洞。
- 桌面构建工具链：8 个 moderate，0 high / critical；来自 electron-builder 的传递构建依赖。生产 asar 不包含这些 node_modules，但公开发行前仍需解决。没有使用强制降级或 `audit fix --force`。
- JWT 只在主进程系统加密存储；渲染器仅会话标记。固定 API 来源、sandbox、contextIsolation、无 Node、网页权限拒绝、导航白名单保留。
- Google 在系统浏览器授权；公开充值 / 商店窗口与主页面隔离，不注入 preload 或账户凭据。本轮未进行实际付费、授权登录或外部通知。

## 尚不能宣称的结果

共享版可以开始试用，但还不是“完整替代原生 Mac、可公开发行”的验收结论。替换前需要：

1. 用户自行登录后的多轮流式回复、附件 / 下载、历史状态、自选与持仓详情等业务对照。
2. 自动化保存 / 恢复 / 执行 / 通知的授权测试环境；不得随意对正式账户跑收费任务或外发通知。
3. 线上 Google 接口可用性及系统浏览器回跳；充值页面仅做授权范围内验收，付款交给用户。
4. 中文输入法组合态、触控板、不同 DPI、Intel Mac、Windows 10 / 11、安装升级与回滚。
5. Developer ID 签名、公证、Windows 签名、自动更新策略以及工具链审计问题关闭。

原生 SwiftUI 与既有 Windows 发布包留作回退，以上通过前不强制替换。原工作目录存在大量既有暂存删除，因此本轮在独立工作树实施；原工作目录的 Git index 未被改变。
