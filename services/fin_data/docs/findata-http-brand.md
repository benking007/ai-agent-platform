# findata HTTP 品牌前缀

日期：2026-10-24（Asia/Shanghai）

Tushare 是独立第三方品牌，不能当数据中心对外出口名。公共 HTTP 前缀是 **`/api/v1/findata`**。本轮只改挂载，不改 handler / 读源 / sole-writer。

## 双挂

| 前缀 | 角色 |
| --- | --- |
| `/api/v1/findata/*` | 对外公共品牌。新文档、新产品接入写这条。 |
| `/api/v1/tushare/*` | 兼容别名。现有调用方本轮不改；过渡期保留，不删除。 |

`register_routers` 用 `include_tushare_router` 把同一组 tushare 路由挂两次。两条 URL 命中同一个 endpoint。

## 产品面 vs 透传面（与品牌正交）

改的是出口名，不是权威语义：

- **产品面**（例如 A 股日频三件套）读 `market_*`，缺口 503，带 `_read_source`。公共路径写成 `/api/v1/findata/stock/quote/daily` 等；旧 `/api/v1/tushare/...` 仍可用。
- **透传面**（绝大多数领域路由与 `/raw/{api}`）仍走 mirror / 上游额度缓存，**不是**产品权威。品牌改为 findata 后，实现仍可打 Tushare。

更细的路径分列（权威等级 / 失败语义 / sole-writer）见已合入的 [api-contract-product-vs-tushare-passthrough.md](./api-contract-product-vs-tushare-passthrough.md)。L5 允许当主依赖的路径见 [l5-main-dependency-whitelist.md](./l5-main-dependency-whitelist.md)。

## L5

文档白名单已写：新产品 / Skill 主链路只绑 product 级，URL 写 `/api/v1/findata`。**myfund catalog、`FIN_DATA_INDEX`、运行时默认前缀已切到 findata**（优先级第 5 项已落地）。旧前缀双挂窗口内可用，兼容期后再弃用。

## 明确不做

- 不改 `FIN_DATA_*_READ` 默认值，不设 `FIN_DATA_READ_SOURCE=canonical`
- 不打开 `a_eod_bundle` / `FIN_DATA_A_SHARE_API_CANONICAL_SINK`
- 不退役 mirror，不批量把透传改读 market
- 不在本 PR 批量改 L5 / dashboard 客户端
