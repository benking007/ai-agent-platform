# Invstbot 金融数据 API 门户

独立 React/Vite 应用，提供接口目录、参考字段、实际调用契约、API Key 管理、在线试调和近七日用量。目录和层级从开放服务的注册表读取，接口明细按需加载。已发布接口的请求示例来自当前运行合同。

## 本地运行

使用 Node.js 24 LTS，在仓库根目录执行。

```sh
npm --prefix apps/fin-data-api-web ci
npm --prefix apps/fin-data-api-web run dev
```

开发服务器默认监听 `127.0.0.1:5176`，将 `/api`、`/console-api`、`/catalog` 和 `/openapi.json` 代理到 `127.0.0.1:8020`。可以通过 `API_PLATFORM_PROXY` 指定本机开放服务地址。身份回调和 CSRF 校验使用浏览器实际访问的门户源地址，开发时将后端 `COMPAT_PUBLIC_ORIGIN` 配成 `http://127.0.0.1:5176`。

```sh
API_PLATFORM_PROXY=http://127.0.0.1:8020 npm --prefix apps/fin-data-api-web run dev
```

## 构建与部署

```sh
npm --prefix apps/fin-data-api-web run build
```

产物在 `apps/fin-data-api-web/dist`。生产采用 HTTPS，同源转发数据和控制台 API，并给网页路由配置 SPA 回退。独立开放服务可通过 `COMPAT_WEB_DIST` 直接提供这个构建目录。该变量应为绝对路径。

页面通过 `/console-api/login` 进入主站授权，回调由服务端消费授权码并建立 HttpOnly session。Key 创建、轮换、吊销及退出登录携带 session 和 `X-CSRF-Token`。在线数据调用只携带 `apiKey`，使用 `credentials: omit`。Key 仅保存在当前页面内存，刷新页面后清除。

## 验证

```sh
npm --prefix apps/fin-data-api-web test
npm --prefix apps/fin-data-api-web run build
```

浏览器夹具需要 Python Playwright 与 Chromium。使用已有运行环境，并根据需要指定本机 Chrome 可执行文件。

```sh
BASE_URL=http://127.0.0.1:5176 python3 apps/fin-data-api-web/scripts/check-portal-ui.py
```

`check-portal-ui.py` 的后台全部使用明确的模拟响应，验证目录、不可调用条目、Key 生命周期、试调 Cookie 隔离、用量、登录和窄屏布局。

```sh
python3 apps/fin-data-api-web/scripts/check-fullstack.py
```

`check-fullstack.py` 启动真实 compat 服务及临时数据库，用真实门户完成授权码回调、Key 创建、股票和基金净值调用、轮换、吊销及配额核对。外部身份签发与金融数据源使用受控 HTTP 夹具。运行前安装 `services/fin_data_compat/requirements.txt`，构建门户，并安装 Playwright。这个检查与生产上游数据验收分别记录。

两套脚本通过 `OUT_DIR` 指定截图目录。可选变量 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定 Chromium 或 Chrome 路径。
