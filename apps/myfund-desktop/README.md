# MyFund Desktop

MyFund 官方在线服务的 Linux 桌面入口，基于 Electron；界面直接打开 `https://myfund.work/`，业务 API 使用同源 `https://myfund.work/api`。登录、账户、投资数据、自动化运行和报告均由 MyFund 服务管理，本应用不复制后端、不注入账号密码，也不假造离线行情。

## 探查到的 MyFund 功能

根据 MyFund 官网、公开 OpenAPI 描述和仓库中的 `apps/myfund-web` / `services/myfund`：

- **投资观察**：自选股票与基金；
- **AI 诊断/对话**：围绕投资标的进行问答与诊断；
- **自动化策略**：创建、编辑、调度与执行任务；官网举例包括黄金价格监控、资讯收集和市场复盘；
- **报告与产物**：查看任务运行结果、报告和相关产物；
- **账户能力**：登录、注册、验证码/邮箱登录，以及账户设置。实际可用能力以线上账户权限、当前服务状态及公开 API 为准。

公开 API 的 OpenAPI 信息将服务描述为“自选股 / 自选基金 + 诊断自动化后端服务”。桌面端直接加载官方站点，使其沿用同源会话、现有页面路由和官方 API，而不是维护另一套不匹配的界面。

## 安全与行为

- Electron 使用隔离上下文、关闭 Node 集成和 sandbox；应用不给远程网页暴露桌面文件/命令接口。
- MyFund 及 Google OAuth 的必要页面留在窗口内；其他 HTTPS 链接交给系统浏览器；非 HTTPS 或危险协议导航会被阻止。
- 桌面端拒绝网页申请摄像头、麦克风、地理位置等权限。
- 应用需要网络访问 MyFund。离线时显示重试页；不提供本地缓存数据或自动化执行。
- 登录态按 MyFund 现有站点行为保存在 Electron 用户配置目录中；请只在可信设备登录，并使用站点自身的退出登录功能。

## 云电脑构建

此仓库的当前构建目标是 **Linux x86_64 / Debian、Ubuntu `.deb`**：

```bash
cd apps/myfund-desktop
npm install
npm run check
npm run dist:deb
```

生成物位于 `release/`。在兼容的 Debian/Ubuntu 电脑上可用系统包管理器安装，例如：

```bash
sudo apt install ./release/MyFund-0.1.0-amd64.deb
```

开发预览（需有桌面会话）：`npm start`。
