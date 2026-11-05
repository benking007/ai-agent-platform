# 内网金融图表渲染

Node24 + ECharts6 SSR + sharp，将有限 JSON 配置渲染为1200×700 PNG Base64。不加载网页、不执行用户 JavaScript、不访问远程图片。

## 启动

```sh
npm ci
# 从服务器秘密配置注入 CHART_SERVICE_TOKEN，再运行：
HOST=127.0.0.1 PORT=8021 npm start
```

渲染服务读取 **`CHART_SERVICE_TOKEN`**；网关读取 **`COMPAT_CHART_TOKEN`**。两者配置为同一个独立秘密值，网关通过内部 `X-Fin-Data-Token` 发送；不要与市场源 token 复用。未配置时拒绝渲染，`GET /health` 仅用于内网进程探活。

生产可构建此目录的 Dockerfile。镜像安装中文字体、以非root账号运行。只在内网提供8021端口，并通过容器/进程管理器限制总内存和CPU；worker的128MB V8老生代限制不包含sharp等原生内存。

## 行为与边界

- 固定私有路径 `/api/open-data/v1/chart/standard` 和 `/api/open-data/v1/chart/component`，只接受POST。
- 网关端 options 限180KB UTF-8；服务请求体限400KB，覆盖JSON转义开销。
- 配置有深度、节点数和字符串上限，拒绝外部URL、data/file资源及危险属性。
- 同时最多2个worker，无等待队列，忙时503；单图5秒超时，worker结束后释放占用。
- 输出为PNG，组件只允许已实现的 `nex-line/bar/line-bar/pie/scatter/candlestick`，不冒充第三方组件实现。

`npm test` 实际渲染PNG并检验私有HTTP鉴权和worker边界；需要允许测试进程监听本机临时端口。
