# 金融数据镜像缓存与发布

公开查询固定读取本地事实、镜像或已审阅的计算结果。采集在独立任务中运行；查询不会临时访问 Tushare、东方财富、交易所或其他供应商。旧数据不足时，只有通过覆盖和字段校验的镜像可以补位。

这份文档是部署操作说明。本轮实数检查对远端数据库只读；下面的迁移、缓存写入和周期调度均未在生产执行。

## 组件与运行顺序

1. 部署 fin-data、ifund 的严格查询路由及网关，锁定各仓库版本。
2. 用迁移账号显式安装新增表。运行查询的 fin-data/ifund 账号只授予所需表的 SELECT；离线采集账号独立持有写权限。接口读取和应用启动不执行这些 DDL。
3. 配置供应商凭证并运行有限窗口采集。Tushare token 使用服务器秘密配置，或采集器的 `--token-file`。Linux 使用纯文本秘密文件；本机 RTF 读取依赖 macOS `textutil`。凭证不进入门户、日志、审计 JSON 或仓库。
4. 对证券角色、日期、单位、完整分页、修订和数据水位验收，再开放对应 Key 权限。

以下 Python 命令除特别说明外，在 `services/fin_data` 执行。数据库连接沿用 fin-data 的配置；先核对目标库，再运行写入命令。

## 宏观月度

```sh
python scripts/cache_open_macro.py --migrate
python scripts/cache_open_macro.py --kind pmi --start-month 202601 --end-month 202610 \
  --token-file /run/secrets/tushare-token
```

`money/cpi/ppi/pmi` 分别对应固定官方 API `cn_m/cn_cpi/cn_ppi/cn_pmi`。一次窗口不超过120个月，原始字段、校验和、采集时间、映射版本和完整窗口标记一起保存。查询读取所选完整批次，不会把更早批次的遗留行拼入新的空快照。

月度统计期统一为真实月末；不生成没有来源的公布日期。M0/M1/M2 保持亿元，同比及环比保持百分数。全国 CPI 当月指数、同比、环比与 PPI 同比、环比、累计同比分别映射，不混用累计值。

旧 PMI 的制造业、生产、新订单曾错误关联非制造业字段。本轮只接受 `pmi-v2` 标记的新镜像，制造业三项分别为 `pmi010000/pmi010400/pmi010500`，不从 `pmi020...` 字段补值。旧共享宏观表的修复工具默认仅核查：

```sh
python scripts/repair_cn_pmi.py --help
# 查看目标库和计划后，运维另行选择 --apply 与可选 --migrate-cache。
```

建议月度任务每个工作日低频重取最近3个月，发布修订版本；首次历史回填按有限窗口分批完成。任务失败保留此前已核验版本，同时记录失败，不能把失败当成新的完整空批次。

## 可转债

```sh
python scripts/cache_open_cb.py --migrate
python scripts/cache_open_cb.py --kind basic --symbol 110059.SH \
  --token-file /run/secrets/tushare-token
python scripts/cache_open_cb.py --kind daily --symbol 110059.SH \
  --start-date 2025-01-02 --end-date 2025-01-03 --token-file /run/secrets/tushare-token
```

固定来源为 `cb_basic/cb_daily/cb_rate/cb_rating`。单券明确交易所，历史窗口最多366天，另支持 `coupons/ratings/valuation`。发行规模从元换为百万元，日成交额从万元换为元；未经核实的成交量口径及普通/分离式转债类型不推断。最终发行数据不冒充发行预案。

源批次原子写入，读前核对批次行数，页内核对校验和。数据行缺失不能变成成功空响应。基本资料、评级、票息可低频刷新；日行情收盘后刷新，历史窗口重取时保留不可变版本。

## 市场、行业、港股和财务

```sh
python crawl/crawl_open_market_products.py --help
python crawl/crawl_open_market_products.py --init
python crawl/crawl_open_market_products.py --config config/open-market/sample.json \
  --token-file /run/secrets/tushare-token --max-calls 200 --interval 0.25
python scripts/collect_open_financial.py --migrate
python scripts/collect_open_financial.py --kind income --stock-code 600519.SH \
  --start-date 2025-01-01 --end-date 2026-11-05
```

市场配置文件名以仓库 `config/open-market` 中实际文件为准；配置示例是有限标的验收批次，不代表全市场已经灌满。新增批次需固定数据集、证券或行业范围及日期。`--max-calls` 给离线调用设置上限。实时数据只提供有明确更新时间和完整成员覆盖的缓存；日终资金流不替代实时资金流。

财报使用治理后的证券角色及原始报表字段。相同日期的互补字段允许合并，证券身份或同版本非空值冲突则拒绝；财务累计流量的单季、TTM 按公开方法计算，资产负债表时点存量不求四季和。PIT 和排名要求对应披露时点的版本与完整分母。

采集器固定 Tushare 名称和字段白名单，沿用 fin-data 的服务端 token 配置。财务采集错误会将该窗口标记为 partial，已归档事实不删除。独立分部披露、原始页证据和新增财报列见 `services/fin_data/docs/open-fundamental-products.md`。

## 基金、其他宏观与现货

ifund 迁移及任务由独立仓库 `backend/app/open_data/product_worker.py` 执行：

```sh
python -m app.open_data.product_worker --help
python -m app.open_data.product_worker migrate
python -m app.open_data.product_worker collect --help
```

基金日期、币种、万份收益/净值、ETF 市场价格、PCF 申赎单位分别建模。前十大持仓不作为完整基金暴露分母。当前状态快照不虚构变更日期；基金经理独立等权方法明确说明其含义，不冒充个人完整历史实绩。源级说明与命令见独立仓库 `OPEN_DATA_PRODUCTS.md`。

其他固定官方数据的离线采集与索引缓存位于 `open_products/supplementary_collectors.py` 和 `supplementary_cache.py`。这些产品与精确查询的人工审阅发布仓库分开：普通日期范围查询使用索引事实及完整窗口，不要求逐个用户查询重新发布一个快照。

## 权限、额度与渲染

网关显式迁移还安装账号等级、Key 作用域、产品开关和整数额度单位。参考 L1–L5 的 x1/x2/x5/x10 作为调用单位，默认公测不凭空制定货币价格。保留原成功次数上限；同账号各 Key 共享额度，并发预占、失败释放。

```sh
# 在 services/fin_data_compat 执行；账号ID来自真实控制台。
python scripts/manage.py account PRINCIPAL_ID --max-level 3 --daily-units 10000
python scripts/manage.py --help
```

图表服务在 `services/fin_data_chart` 独立运行，服务端配置 `CHART_SERVICE_TOKEN`，网关配置同值 `COMPAT_CHART_TOKEN` 及 `COMPAT_CHART_URL`。令牌与行情服务分开，渲染器只开放内网。ECharts JSON 转 SVG 再输出 PNG，固定尺寸、超时、并发和 worker V8堆上限；容器另限进程总内存，拒绝远程图片与可执行配置。组件 ID 只开放已经实现的子集。

## 验收与诊断

`source_readiness.json` 按稳定 api-NNN 区分原生绑定和未发布项；每项列实际字段。300项参照导入和人工快照导入工具不增加“已实现”计数。各域的实数审计 JSON 说明采样证券、窗口、来源与结果，不能外推为全市场验收。

数据缺少完整窗口返回50301，身份、单位、校验和或协议损坏返回50302，未发布产品返回40401。错误不消耗成功额度。请求正文、上游响应、分页及离线窗口均有上限；通过 trace ID 查诊断，不向客户端暴露数据库或供应商凭证。

CI 运行合同、隔离 MySQL 迁移与并发、真实归档样本、图表 PNG、门户和浏览器验收。真实远端只读核验与生产部署水位单独记录；上线需要执行采集和环境验收，代码测试通过不能替代这一项。
