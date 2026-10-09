# MyFund Windows — 兼容入口

实现已经迁入 `../myfund-desktop`。Windows 和 Mac 直接使用 `../myfund-web/src` 的同一套业务前端，不再复制 Web 快照。

首次安装：`npm --prefix ../myfund-desktop run setup`。

原有 `npm run dev`、`npm run build`、`npm start`、`npm test`、`npm run package:win:arm64`、`npm run package:win:x64` 等命令转发到统一项目。开发参数可正常透传，如 `npm run dev -- --port 5182`。

新安装包输出在 `../myfund-desktop/.artifacts/packages`。既有可见的 `Windows测试包/`、本地运行时缓存和历史 QA 资料不会被迁移或覆盖；旧版本的说明可通过 Git 历史查看。

发布 Windows 应用标识仍为 `work.myfund.windows`，发布版用户数据目录仍为 `MyFund`。系统安全存储与 Google 浏览器授权机制不变。完整架构、构建方式、验收边界见统一项目 README 和 MIGRATION-QA。
