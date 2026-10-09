# MyFund Desktop — 共享桌面客户端

Mac / Windows 共用一个 Electron 壳，直接编译 `../myfund-web/src` 中的业务页面、状态、API、国际化和样式，不再保存 Web 快照。业务依赖也从 Web 安装目录解析，避免两套 React / 路由 / 图表引擎。

- `apps/myfund-web/src`：唯一业务前端；浏览器入口仍为 Web 的 `src/main.jsx`。
- `apps/myfund-web/src/desktop`：桌面展示适配和仅开发模式存在的体验样本。
- `apps/myfund-desktop/renderer/main.jsx`：薄桌面入口，不复制页面。
- `electron`：固定来源 API 代理、系统加密登录存储、系统浏览器 Google 登录、隔离的公开页面窗口。
- `electron/platform.cjs`：Mac 标题栏 / 编辑菜单 / Dock 生命周期与 Windows 标题栏的少量差异。
- `apps/myfund-windows`：旧命令兼容入口；不再维护渲染器或 Electron 实现。
- `apps/myfund-macos`：SwiftUI 原生回退版本保留，暂不替换现有安装。

## 安装与验证

使用 Node 24 LTS。在本目录执行：

```sh
npm run setup              # 分别 npm ci Web 和桌面工具链
npm run test:ui            # 共享业务和界面回归
npm test                   # 壳、安全边界、平台与窗口生命周期
npm run build
npm start
npm run dev -- --port 5182 # /desktop-qa：无账号、无保存、无执行、无费用
```

依赖必须安装到真实目录，开发和打包不需要绝对路径或本机 node_modules 链接。桌面 API 固定为官方服务；浏览器开发代理仍按 Web 的配置指向本地后端。此次没有修改或部署后端。

## 打包

```sh
npm run package:mac:arm64  # Mac 上生成未签名 Apple Silicon .app
npm run package:mac:x64    # Mac 上生成未签名 Intel .app
npm run package:win:arm64  # 完整解压 ZIP 后运行 MyFund.exe
npm run package:win:x64
npm run package:win        # NSIS，两种 Windows 架构
```

输出在 `.artifacts/packages`；这是内部验证包，不是公开发行。Windows 原应用标识 `work.myfund.windows` 与发布版 `MyFund` 数据目录保持不变。Mac 使用 `work.myfund.desktop`，不覆盖原生版 `work.myfund.mac`，不自动读取或迁移 Swift Keychain 登录凭据，需自行登录。

Windows 打包可设置 `MYFUND_ELECTRON_CACHE` 指向已有官方 Electron ZIP 缓存；脚本逐个核对 Electron 官方校验值，错误则中止。不要关闭系统安全保护来测试安装包。

`package:mac:release` 要求 Developer ID 和 Apple 公证配置（CSC_LINK、CSC_NAME、APPLE_ID、APPLE_APP_SPECIFIC_PASSWORD、APPLE_TEAM_ID）；缺少配置就失败，不能把未签名包误当成公开发布包。此次未签名、未公证、未增加自动更新，也未部署 Google 登录所依赖的线上接口。

## 安全边界

本地 `app://myfund` 页面保持 sandbox、contextIsolation、无 Node 与 CSP；主进程仅访问固定官方 API。JWT 只进入系统安全存储，渲染器只有无授权能力的会话标记；Google 授权在系统浏览器完成。充值和商店使用不共享登录凭据、无 preload 的隔离窗口。网页权限默认拒绝，未知导航和 webview 注入被阻止。开发样本与测试文件不进入发行包。

## 原 Linux 入口保留

现有 `src/main.cjs`、导航规则、离线页、图标与导航测试未移除，仍是远端网站壳，与上述本地 UI 模式不同：

```sh
npm run start:linux:legacy
npm run dist:deb
```

Linux 旧配置在 `linux-legacy-builder.cjs`。本次不宣称完成 Linux 的构建或实际桌面验收。

## 替代原生 Mac 前的门槛

先做真实账号多轮 SSE、附件/下载、历史状态、自选持仓详情、自动化保存/执行/通知，以及线上 Google 回跳、充值页面的逐项对照。付费与外部通知不得用正式账号随意试跑。还需真实中文输入法组合态、触控板、高 DPI、Intel Mac、Windows 10 / 11、安装升级测试，以及签名、公证、更新策略。通过前保留 SwiftUI 回退，不强制迁移。

本轮结果和边界记录在 `MIGRATION-QA.md`。后续业务功能修改 Web 共享源码，OS 专属行为只改平台适配层。
