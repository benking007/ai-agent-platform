# 指标词典

## 怎么用

这是 myfund 里**技术指标定义与判读口径的真源**。解释 RSI、MACD、布林、金叉、背离、换手、主力净流入等名词时，先查本词典，不要凭印象改口径。

检索：用中文术语、英文全称或缩写三种写法都能定位到同一条。正文按 15 章排；跨章再次出现的同一术语（如金叉、背离、复权）保留在各章，覆盖口径相同。文末「缩写索引」把缩写指回中文条。源文件中英两版是镜像，英文版不重复收录。

覆盖状态只有三档，且**只表示有没有成品因子**，不代表已经进入消费面精选、也不代表对话里默认会取到：

- **已覆盖**：因子库清单实测 363 条里有对应成品因子。引用时必须用本表登记的 factor key，不得自造名称。消费面目录里的同名 key 会排在前面。
- **有原料**：成品因子清单没有，但接口清单里有可取数的数据入口（日线行情、涨跌停与连板名单、资金流向、市场交易统计等），可以算、尚未封成因子。
- **未覆盖**：既无成品因子，也没有已核对的取数入口。

消费面精选目录本次实测 131 条（中文名、别名、分类齐全）。其中 124 条的 factor key 能在因子清单对上；金银 7 条不在该清单里，本词典不收录金银专用因子。本轮新入库的 25 条已全部对上，**不再存在「目录已登记、因子清单没有」的情形**：10 条组合派生（均线多头排列、均线空头排列、均线粘合度、布林带宽、MACD 金叉强度、距 252 日高点、距 252 日低点、波动收缩、价动量背离、量价背离）已下沉因子库并支持全市场横截面分位；另 15 条聚合与市场级（涨跌停家数、连板高度与家数、炸板率、封板率、涨跌平家数、腾落线、大中小单净额）是市场级因子，不支持横截面分位。

正文三档覆盖分布（本轮自查实测，含跨章重复条目）：已覆盖 98 条、有原料 73 条、未覆盖 297 条，合计 468 条；文末「缩写索引」另 47 条（已覆盖 22、有原料 10、未覆盖 15）不重复计入正文。

核对时点：2026-09-14。因子库清单实测 363 条（按类别拆：市场级 13 条、窗口类 6 条、其余 344 条），消费面目录 131 条，接口清单可取数的接口 243 个、可检索取数入口 507 处。

## 行情基础

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 开盘价 | Open / O | 某周期第一笔成交价或集合竞价成交价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| 最高价 | High / H | 某周期内最高成交价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| 最低价 | Low / L | 某周期内最低成交价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| 收盘价 | Close / C | 某周期最后一笔成交价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| 成交量 | Volume / V | 某周期内成交数量 | 有原料 | （原料）日线行情 |
| 成交额 | Turnover | 成交金额总和 | 有原料 | （原料）日线行情 |
| 持仓量 | Open Interest / OI | 期货期权未平仓合约数 | 有原料 | （原料）期货日线、（原料）期权日线 |
| 典型价 | Typical Price / TP | `(H + L + C) / 3` | 有原料 | （原料）日线行情 |
| 中位价 | Median Price | `(H + L) / 2` | 有原料 | （原料）日线行情 |
| 真实波幅 | True Range / TR | `max(H-L, abs(H-C_prev), abs(L-C_prev))` | 有原料 | （原料）日线行情 |
| 涨跌幅 | Change % | `(C - C_prev) / C_prev × 100%` | 有原料 | （原料）日线行情 |
| 振幅 | Amplitude | `(H - L) / C_prev × 100%` | 已覆盖 | high_low_21d、high_low_126d、high_low_252d、high_low_42d、high_low_63d |
| 换手率 | Turnover Rate | 成交量 / 流通股本 | 已覆盖 | avg_turnover_21d、avg_turnover_10d、avg_turnover_126d、avg_turnover_20d、avg_turnover_252d、avg_turnover_42d |
| 量比 | Volume Ratio | 当前成交量 / 过去平均成交量 | 有原料 | （原料）日线行情 |
| 委比 | Order Ratio | `(买量 - 卖量) / (买量 + 卖量)` | 未覆盖 | — |
| 内盘 | Inner Volume | 主动卖出成交量 | 未覆盖 | — |
| 外盘 | Outer Volume | 主动买入成交量 | 未覆盖 | — |
| 复权 | Adjusted Price | 对除权除息后的价格修正 | 有原料 | （原料）复权因子、（原料）行情因子 |
| 前复权 | Forward Adjusted | 以当前价格为基准向前调整 | 有原料 | （原料）复权因子、（原料）行情因子 |
| 后复权 | Backward Adjusted | 以上市价为基准向后调整 | 有原料 | （原料）复权因子、（原料）行情因子 |
| 除权 | Ex-Rights | 因送股、转增等调整股价 | 有原料 | （原料）复权因子 |
| 除息 | Ex-Dividend | 因分红调整股价 | 有原料 | （原料）复权因子、（原料）分红送股 |
| 跳空 | Gap | 开盘价高于前高或低于前低 | 有原料 | （原料）日线行情 |
| 涨停 | Limit Up | 达到涨幅限制 | 有原料 | （原料）涨跌停价、（原料）涨跌停名单 |
| 跌停 | Limit Down | 达到跌幅限制 | 有原料 | （原料）涨跌停价、（原料）涨跌停名单 |
| 停牌 | Suspension | 暂停交易 | 有原料 | （原料）停复牌名单 |
| T+1 | Trade + 1 | 当日买入次日可卖 | 未覆盖 | — |
| T+0 | Trade + 0 | 当日买入当日可卖 | 未覆盖 | — |
| 集合竞价 | Call Auction | 集中撮合开盘或收盘价 | 已覆盖 | heat_auction_amt、heat_auction_prem |
| 连续竞价 | Continuous Auction | 连续撮合成交 | 有原料 | （原料）日线行情、（原料）实时行情 |

## K线与价格行为

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| K线 | Candlestick | 记录开盘、最高、最低、收盘的图形 | 有原料 | （原料）日线行情 |
| 实体 | Body | 开盘价与收盘价之间的矩形 | 有原料 | （原料）日线行情 |
| 上影线 | Upper Shadow | 最高价到实体上沿 | 有原料 | （原料）日线行情 |
| 下影线 | Lower Shadow | 最低价到实体下沿 | 有原料 | （原料）日线行情 |
| 阳线 | Bullish Candle | 收盘高于开盘 | 有原料 | （原料）日线行情 |
| 阴线 | Bearish Candle | 收盘低于开盘 | 有原料 | （原料）日线行情 |
| 十字星 | Doji | 开盘约等于收盘 | 未覆盖 | — |
| 锤子线 | Hammer | 下影长、实体小，出现在下跌后 | 未覆盖 | — |
| 上吊线 | Hanging Man | 形似锤子但出现在上涨后 | 未覆盖 | — |
| 倒锤线 | Inverted Hammer | 上影长、实体小，下跌后 | 未覆盖 | — |
| 射击之星 | Shooting Star | 上影长、实体小，上涨后 | 未覆盖 | — |
| 看涨吞没 | Bullish Engulfing | 阳线实体包住前阴线 | 未覆盖 | — |
| 看跌吞没 | Bearish Engulfing | 阴线实体包住前阳线 | 未覆盖 | — |
| 孕线 | Harami | 小实体包含在前大实体内 | 未覆盖 | — |
| 早晨之星 | Morning Star | 阴线 + 小星 + 阳线 | 未覆盖 | — |
| 黄昏之星 | Evening Star | 阳线 + 小星 + 阴线 | 未覆盖 | — |
| 红三兵 | Three White Soldiers | 连续三根阳线 | 未覆盖 | — |
| 三只乌鸦 | Three Black Crows | 连续三根阴线 | 未覆盖 | — |
| 乌云盖顶 | Dark Cloud Cover | 阳线后阴线深入实体 | 未覆盖 | — |
| 刺透形态 | Piercing Pattern | 阴线后阳线深入实体 | 未覆盖 | — |

## 趋势与市场结构

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 趋势 | Trend | 价格总体方向 | 未覆盖 | — |
| 上升趋势 | Uptrend | 高点抬高、低点抬高 | 未覆盖 | — |
| 下降趋势 | Downtrend | 高点降低、低点降低 | 未覆盖 | — |
| 横盘 | Sideways / Range | 价格区间震荡 | 未覆盖 | — |
| 主要趋势 | Primary Trend | 长期趋势 | 未覆盖 | — |
| 次要趋势 | Secondary Trend | 中期调整 | 未覆盖 | — |
| 短期趋势 | Minor Trend | 短期波动 | 未覆盖 | — |
| 更高高点 | Higher High / HH | 当前高点高于前高 | 未覆盖 | — |
| 更高低点 | Higher Low / HL | 当前低点高于前低 | 未覆盖 | — |
| 更低高点 | Lower High / LH | 当前高点低于前高 | 未覆盖 | — |
| 更低低点 | Lower Low / LL | 当前低点低于前低 | 未覆盖 | — |
| 趋势线 | Trendline | 连接高点或低点的直线 | 未覆盖 | — |
| 通道 | Channel | 两条平行趋势线 | 未覆盖 | — |
| 支撑 | Support | 价格下跌时可能止跌的区域 | 未覆盖 | — |
| 阻力 | Resistance | 价格上涨时可能受阻的区域 | 未覆盖 | — |
| 支撑阻力互换 | Polarity | 支撑跌破变阻力，阻力突破变支撑 | 未覆盖 | — |
| 突破 | Breakout | 价格越过关键位 | 未覆盖 | — |
| 假突破 | False Breakout | 突破后迅速回落 | 未覆盖 | — |
| 回踩 | Retest | 突破后回到关键位确认 | 未覆盖 | — |
| 反转 | Reversal | 趋势方向改变 | 未覆盖 | — |
| 中继 | Continuation | 趋势中途整理 | 未覆盖 | — |
| 盘整 | Consolidation | 价格横向波动 | 未覆盖 | — |
| 区间 | Range | 上下边界明确 | 未覆盖 | — |
| 箱体 | Box | 水平支撑阻力区间 | 未覆盖 | — |
| 枢轴点 | Pivot Point | 由前高、前低、前收计算的转折位 | 未覆盖 | — |
| 斐波那契回撤 | Fibonacci Retracement | 38.2%、50%、61.8% 等回撤位 | 未覆盖 | — |
| 斐波那契扩展 | Fibonacci Extension | 161.8%、261.8% 等目标位 | 未覆盖 | — |
| 黄金分割 | Golden Ratio | 0.618、1.618 等 | 未覆盖 | — |
| 波浪 | Wave | 价格结构推进与调整 | 未覆盖 | — |
| 推动浪 | Impulse Wave | 5浪结构 | 未覆盖 | — |
| 调整浪 | Corrective Wave | 3浪结构 | 未覆盖 | — |
| 缠论 | Chanlun | 笔、段、中枢、买卖点体系 | 未覆盖 | — |
| 笔 | Bi | 缠论最小结构单位 | 未覆盖 | — |
| 段 | Duan | 笔的组合 | 未覆盖 | — |
| 中枢 | Zhongshu | 价格重叠区间 | 未覆盖 | — |
| 分型 | Fractal | 顶分型、底分型 | 未覆盖 | — |

## 支撑阻力与形态

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 价格行为 | Price Action | 直接研究价格图表 | 未覆盖 | — |
| 形态学 | Pattern Analysis | 研究图表形态 | 未覆盖 | — |
| 头肩顶 | Head and Shoulders Top | 左肩、头、右肩 | 未覆盖 | — |
| 头肩底 | Inverse Head and Shoulders | 倒头肩 | 未覆盖 | — |
| 双顶 | Double Top | 两个相近高点 | 未覆盖 | — |
| 双底 | Double Bottom | 两个相近低点 | 未覆盖 | — |
| 三重顶 | Triple Top | 三个相近高点 | 未覆盖 | — |
| 三重底 | Triple Bottom | 三个相近低点 | 未覆盖 | — |
| 上升三角形 | Ascending Triangle | 水平阻力 + 上升支撑 | 未覆盖 | — |
| 下降三角形 | Descending Triangle | 水平支撑 + 下降阻力 | 未覆盖 | — |
| 对称三角形 | Symmetrical Triangle | 高点降低、低点抬高 | 未覆盖 | — |
| 旗形 | Flag | 快速趋势后的小整理 | 未覆盖 | — |
| 三角旗 | Pennant | 小三角形整理 | 未覆盖 | — |
| 楔形 | Wedge | 收敛倾斜通道 | 未覆盖 | — |
| 矩形 | Rectangle | 水平区间 | 未覆盖 | — |
| 杯柄形态 | Cup and Handle | 杯状底 + 柄部整理 | 未覆盖 | — |
| 圆弧底 | Rounding Bottom | 缓慢弧形底 | 未覆盖 | — |
| 圆弧顶 | Rounding Top | 缓慢弧形顶 | 未覆盖 | — |
| 缺口 | Gap | 价格跳空 | 有原料 | （原料）日线行情 |
| 突破缺口 | Breakaway Gap | 突破重要位时跳空 | 未覆盖 | — |
| 中继缺口 | Runaway Gap | 趋势中途跳空 | 未覆盖 | — |
| 衰竭缺口 | Exhaustion Gap | 趋势末端跳空 | 未覆盖 | — |
| 岛形 | Island | 缺口夹住密集区 | 未覆盖 | — |

## 均线与趋势指标

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 简单移动平均 | SMA | n周期收盘价算术平均 | 已覆盖 | pro_ma_5、pro_ma_10、pro_ma_20、pro_ma_30、pro_ma_60、pro_ma_250、ma_20d、pro_ma_90 等 9 个 |
| 指数移动平均 | EMA | 加权近期价格 | 已覆盖 | pro_ema_5、pro_ema_10、pro_ema_20、pro_ema_30、pro_ema_60、pro_ema_90、pro_ema_250、pro_expma_12 等 9 个 |
| 加权移动平均 | WMA | 线性加权平均 | 未覆盖 | — |
| 双指数移动平均 | DEMA | 双重EMA | 未覆盖 | — |
| 三重指数移动平均 | TEMA | 三重EMA | 未覆盖 | — |
| 赫尔移动平均 | HMA | 减少滞后且平滑 | 未覆盖 | — |
| 成交量加权均线 | VWMA | 按成交量加权的均线 | 未覆盖 | — |
| 均线多头排列 | Bullish MA Alignment | 短期 > 中期 > 长期，多头排列成立 | 已覆盖 | ma_bull_align |
| 均线空头排列 | Bearish MA Alignment | 短期 < 中期 < 长期，空头排列成立 | 已覆盖 | ma_bear_align |
| 金叉 | Golden Cross | 短期均线上穿长期均线 | 有原料 | （原料）专业行情因子 |
| 死叉 | Death Cross | 短期均线下穿长期均线 | 有原料 | （原料）专业行情因子 |
| 均线粘合 / 均线粘合度 | MA Convergence / MA Tightness | 多条均线靠拢，取值越小越粘合 | 已覆盖 | ma_tightness |
| 均线发散 | MA Divergence | 多条均线分离 | 有原料 | （原料）专业行情因子 |
| 格兰维尔八法 | Granville Rules | 均线买卖八法则 | 未覆盖 | — |
| MACD | Moving Average Convergence Divergence | DIF、DEA、柱状图 | 已覆盖 | MACD、pro_macd、pro_macd_dif、pro_macd_dea、dif、dea |
| DIF | Difference | `EMA12 - EMA26` | 已覆盖 | pro_macd_dif、dif |
| DEA | Signal Line | `EMA(DIF,9)` | 已覆盖 | pro_macd_dea、dea |
| MACD柱 | Histogram | `2 × (DIF - DEA)` | 已覆盖 | MACD、pro_macd |
| 零轴 | Zero Line | MACD多空分界 | 未覆盖 | — |
| DMI | Directional Movement Index | +DI、-DI、ADX | 已覆盖 | pro_dmi_adx、pro_dmi_adxr、pro_dmi_mdi、pro_dmi_pdi |
| +DI | Plus Directional Indicator | 上升方向指标 | 已覆盖 | pro_dmi_pdi |
| -DI | Minus Directional Indicator | 下降方向指标 | 已覆盖 | pro_dmi_mdi |
| ADX | Average Directional Index | 趋势强度 | 已覆盖 | pro_dmi_adx |
| ADXR | ADX Rating | ADX的平滑 | 已覆盖 | pro_dmi_adxr |
| SAR | Parabolic SAR | 抛物线转向 | 未覆盖 | — |
| Ichimoku | Ichimoku Kinko Hyo | 一目均衡表 | 未覆盖 | — |
| 转换线 | Tenkan-sen | `(HH9+LL9)/2` | 未覆盖 | — |
| 基准线 | Kijun-sen | `(HH26+LL26)/2` | 未覆盖 | — |
| 先行A | Senkou Span A | `(转换+基准)/2` 前移 | 未覆盖 | — |
| 先行B | Senkou Span B | `(HH52+LL52)/2` 前移 | 未覆盖 | — |
| 迟行线 | Chikou Span | 收盘后移 | 未覆盖 | — |
| 云带 | Kumo | 先行A与B之间 | 未覆盖 | — |
| 唐奇安通道 | Donchian Channel | HH(n)与LL(n) | 已覆盖 | pro_taq_up、pro_taq_mid、pro_taq_down |
| 线性回归通道 | Linear Regression Channel | 回归中轨 + 标准差 | 未覆盖 | — |

## 动量与震荡

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 动量 | Momentum | 价格变化速度 | 已覆盖 | pro_mtm、return_21d、return_252d、return_42d、return_5d、return_63d、pro_mtmma、return_126d |
| 相对强弱指标 | RSI | `100 - 100/(1+RS)` | 已覆盖 | rsi、pro_rsi_6、pro_rsi_12、pro_rsi_24 |
| 随机指标 | KDJ | RSV、K、D、J | 已覆盖 | pro_kdj_k、pro_kdj_d、pro_kdj |
| 随机震荡指标 | Stochastic | %K、%D | 已覆盖 | pro_kdj_k、pro_kdj_d、pro_kdj |
| %K | K Line | 随机值 | 已覆盖 | pro_kdj_k |
| %D | D Line | %K的平滑 | 已覆盖 | pro_kdj_d |
| J值 | J Line | `3K - 2D` | 已覆盖 | pro_kdj |
| 顺势指标 | CCI | 典型价偏离 | 已覆盖 | pro_cci |
| 威廉指标 | Williams %R | 超买超卖 | 已覆盖 | pro_wr、pro_wr1 |
| 变动率 | ROC | 价格变动百分比 | 已覆盖 | pro_roc、pro_maroc |
| 乖离率 | BIAS | 价格偏离均线 | 已覆盖 | pro_bias1、pro_bias2、pro_bias3 |
| 心理线 | PSY | 上涨天数比例 | 已覆盖 | pro_psy、pro_psyma |
| 三重指数平滑 | TRIX | 三重EMA变动率 | 已覆盖 | pro_trix、pro_trma |
| MATRIX | TRIX均线 | TRIX的均线 | 已覆盖 | pro_trma |
| 百分比价格振荡 | PPO | MACD百分比版 | 未覆盖 | — |
| 随机RSI | StochRSI | RSI的随机指标 | 未覆盖 | — |
| 超买 | Overbought | 指标进入高位 | 有原料 | （原料）专业行情因子 |
| 超卖 | Oversold | 指标进入低位 | 有原料 | （原料）专业行情因子 |
| 钝化 | Indicator Freezing | 强趋势中指标长期极端 | 未覆盖 | — |
| 背离 | Divergence | 价格与指标方向相反 | 已覆盖 | price_mom_div、price_vol_div |
| 价动量背离 | Price-Momentum Divergence | 价格与动量或振荡指标方向不一致的程度 | 已覆盖 | price_mom_div |
| 顶背离 | Bearish Divergence | 价格新高，指标未新高 | 已覆盖 | price_mom_div |
| 底背离 | Bullish Divergence | 价格新低，指标未新低 | 已覆盖 | price_mom_div |
| 隐藏背离 | Hidden Divergence | 趋势中继背离 | 未覆盖 | — |
| 失败摆动 | Failure Swing | RSI等未确认新极值 | 未覆盖 | — |
| 中轴 | Midline | 50或零轴 | 未覆盖 | — |
| MACD金叉强度 | MACD Golden Cross Strength | 金叉形成后已持续的交易日数量，越长代表多头动能越稳固 | 已覆盖 | macd_golden_cross_days |
| MACD死叉强度 | MACD Death Cross Strength | 死叉形成后已持续的交易日数量 | 有原料 | （原料）专业行情因子 |
| 距 252 日高点 / 距年高 | Distance to 252-Day High | 现价相对过去 252 个交易日最高价的距离，用于判断价格位置 | 已覆盖 | dist_to_252d_high |
| 距 252 日低点 / 距年低 | Distance to 252-Day Low | 现价相对过去 252 个交易日最低价的距离，用于判断价格位置 | 已覆盖 | dist_to_252d_low |

## 波动率与通道

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 波动率 | Volatility | 价格波动程度 | 已覆盖 | return_std_21d、return_std_126d、return_std_252d、return_std_42d、return_std_63d |
| 历史波动率 | Historical Volatility | 过去收益率标准差 | 已覆盖 | return_std_21d、return_std_126d、return_std_252d、return_std_42d |
| 隐含波动率 | Implied Volatility / IV | 期权价格反推的波动预期 | 未覆盖 | — |
| 实际波动率 | Realized Volatility | 实际发生的波动 | 已覆盖 | return_std_21d、return_std_126d、return_std_252d、return_std_42d |
| 标准差 | Standard Deviation / σ | 价格偏离均值程度 | 已覆盖 | return_std_21d、return_std_126d、return_std_252d、return_std_42d |
| 方差 | Variance | 标准差平方 | 有原料 | （原料）日线行情 |
| 平均真实波幅 | ATR | TR的Wilder平滑 | 已覆盖 | pro_atr |
| 布林带 | Bollinger Bands / BOLL | 中轨 ± 2σ | 已覆盖 | pro_boll_upper、pro_boll_mid、pro_boll_lower |
| 中轨 | Middle Band | `MA(C,20)` | 已覆盖 | pro_boll_mid |
| 上轨 | Upper Band | `中轨 + 2σ` | 已覆盖 | pro_boll_upper |
| 下轨 | Lower Band | `中轨 - 2σ` | 已覆盖 | pro_boll_lower |
| 带宽 / 布林带宽 | Bandwidth / Bollinger Band Width | `(上轨-下轨)/中轨`，衡量通道张合程度 | 已覆盖 | bb_width |
| 开口 | Bollinger Expansion | 带宽扩大 | 有原料 | （原料）专业行情因子 |
| 收口 | Bollinger Squeeze | 带宽缩小 | 有原料 | （原料）专业行情因子 |
| 挤压 | Squeeze | 低波动整理 | 有原料 | （原料）专业行情因子 |
| 波动收缩 | Volatility Contraction | 近 21 日波动率与近 252 日波动率之比偏低，属低波动整理 | 已覆盖 | vol_compress_21_252 |
| 波动扩张 | Volatility Expansion | 近 21 日波动率高于近 252 日波动率，波动放大 | 已覆盖 | vol_compress_21_252 |
| 肯特纳通道 | Keltner Channel | EMA ± ATR | 已覆盖 | pro_ktn_upper、pro_ktn_mid、pro_ktn_down |
| 唐奇安通道 | Donchian Channel | HH/LL通道 | 已覆盖 | pro_taq_up、pro_taq_mid、pro_taq_down |
| 标准差通道 | Standard Deviation Channel | 回归线 ± σ | 未覆盖 | — |
| VIX | CBOE Volatility Index | 标普500隐含波动率 | 未覆盖 | — |
| VXN | Nasdaq Volatility Index | 纳指波动率 | 未覆盖 | — |
| VVIX | VIX of VIX | VIX的波动率 | 未覆盖 | — |
| 波动率锥 | Volatility Cone | 不同周期波动分布 | 未覆盖 | — |
| 波动率微笑 | Volatility Smile | 不同行权价IV曲线 | 未覆盖 | — |
| 波动率偏斜 | Volatility Skew | 看跌看涨IV差 | 未覆盖 | — |
| 期限结构 | Term Structure | 不同到期IV关系 | 未覆盖 | — |

## 成交量与量价

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 量价配合 | Price-Volume Confirmation | 价格变动有量能支持 | 未覆盖 | — |
| 量价背离 | Price-Volume Divergence | 价格与量能方向相反 | 已覆盖 | price_vol_div |
| 能量潮 | OBV | 涨日加量、跌日减量 | 已覆盖 | pro_obv |
| 成交量加权均价 | VWAP | `Σ(TP×V)/ΣV` | 未覆盖 | — |
| 资金流量指标 | MFI | 带量的RSI | 已覆盖 | pro_mfi |
| 蔡金资金流 | CMF | 收盘位置×成交量累积 | 未覆盖 | — |
| 累积/派发线 | A/D Line | 收盘位置×成交量累积 | 未覆盖 | — |
| 量价趋势 | VPT | 价格变动×成交量累积 | 未覆盖 | — |
| 成交量比率 | VR | 涨日量/跌日量 | 已覆盖 | pro_vr |
| 负量指标 | NVI | 下跌日成交量变化 | 未覆盖 | — |
| 正量指标 | PVI | 上涨日成交量变化 | 未覆盖 | — |
| 量比 | Volume Ratio | 当前量/平均量 | 有原料 | （原料）日线行情 |
| 换手率 | Turnover Rate | 成交量/流通股本 | 已覆盖 | avg_turnover_21d、avg_turnover_10d、avg_turnover_126d、avg_turnover_20d、avg_turnover_252d、avg_turnover_42d |
| 大单 | Large Order | 大额成交 | 有原料 | （原料）个股资金流向 |
| 中单 | Medium Order | 中等成交 | 有原料 | （原料）个股资金流向 |
| 小单 | Small Order | 小额成交 | 有原料 | （原料）个股资金流向 |
| 大单净额 | Large-Order Net | 全市场大单净买入金额（市场级） | 已覆盖 | mkt_mf_lg_net |
| 中单净额 | Mid-Order Net | 全市场中单净买入金额（市场级） | 已覆盖 | mkt_mf_md_net |
| 小单净额 | Small-Order Net | 全市场小单净买入金额（市场级） | 已覆盖 | mkt_mf_sm_net |
| 主力资金 | Main Funds | 大单净流向 | 已覆盖 | moneyflow_net、flow_mf_dc_net、flow_mf_dc_net_rate、flow_mf_ths_net、flow_mf_ths_d5 |
| 净流入 | Net Inflow | 买入金额 - 卖出金额 | 已覆盖 | moneyflow_net、flow_mf_dc_net、flow_mf_dc_net_rate、flow_mf_ths_net、flow_mf_ths_d5 |
| 净流出 | Net Outflow | 卖出金额 - 买入金额 | 已覆盖 | moneyflow_net、flow_mf_dc_net、flow_mf_dc_net_rate、flow_mf_ths_net、flow_mf_ths_d5 |
| 筹码分布 | Chip Distribution | 不同价格持仓成本 | 有原料 | （原料）筹码分布 |
| 获利盘 | Profit Chips | 盈利持仓比例 | 已覆盖 | chip_winner_rate |
| 套牢盘 | Trapped Chips | 亏损持仓比例 | 有原料 | （原料）筹码盈亏 |
| 筹码集中度 | Chip Concentration | 筹码集中程度 | 已覆盖 | flow_chip_conc |
| 成交量控制点 | POC | 成交量最大价位 | 未覆盖 | — |
| 价值区 | Value Area | 约70%成交量区间 | 未覆盖 | — |
| VAH | Value Area High | 价值区上沿 | 未覆盖 | — |
| VAL | Value Area Low | 价值区下沿 | 未覆盖 | — |

## 市场广度与情绪

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 市场广度 | Market Breadth | 市场内部涨跌强弱 | 已覆盖 | mkt_adl、mkt_adv_cnt、mkt_dec_cnt |
| 腾落线 | ADL | 上涨家数 - 下跌家数累积 | 已覆盖 | mkt_adl |
| 涨跌比率 | ADR | 上涨家数/下跌家数均线 | 有原料 | （原料）市场交易统计 |
| 麦克莱伦振荡 | McClellan Oscillator | RANA的EMA差 | 未覆盖 | — |
| 阿姆氏指标 | TRIN | `(涨家/跌家)/(涨量/跌量)` | 未覆盖 | — |
| 新高新低 | High-Low | 新高家数与新低家数 | 有原料 | （原料）日线行情 |
| 新高新低指数 | High-Low Index | 新高占比 | 有原料 | （原料）市场交易统计 |
| 上涨家数 | Advancers | 上涨股票数量 | 已覆盖 | mkt_adv_cnt |
| 下跌家数 | Decliners | 下跌股票数量 | 已覆盖 | mkt_dec_cnt |
| 平盘家数 | Unchanged | 平盘股票数量 | 已覆盖 | mkt_flat_cnt |
| 涨停家数 | Limit-Up Count | 涨停数量 | 已覆盖 | mkt_limit_up_cnt |
| 跌停家数 | Limit-Down Count | 跌停数量 | 已覆盖 | mkt_limit_down_cnt |
| 连板 | Consecutive Limit-Up | 连续涨停 | 已覆盖 | mkt_limit_height、mkt_limit_board_cnt |
| 连板高度 | Limit-Up Streak Height | 当日最高连板天数 | 已覆盖 | mkt_limit_height |
| 连板家数 | Multi-Board Count | 连板（二板及以上）股票数量 | 已覆盖 | mkt_limit_board_cnt |
| 炸板率 | Failed Limit-Up Rate | 涨停打开比例，越高板质量越差 | 已覆盖 | mkt_limit_break_rate |
| 封板率 | Sealed Limit-Up Rate | 涨停封住比例 | 已覆盖 | mkt_limit_seal_rate |
| 赚钱效应 | Money-Making Effect | 上涨股票与涨停表现 | 未覆盖 | — |
| 亏钱效应 | Money-Losing Effect | 下跌与炸板表现 | 未覆盖 | — |
| 广度背离 | Breadth Divergence | 指数与广度不同步 | 未覆盖 | — |
| 等权指数 | Equal-Weight Index | 每只股票等权重 | 有原料 | （原料）指数日线 |
| 市值加权指数 | Cap-Weighted Index | 按市值加权 | 有原料 | （原料）指数日线 |
| VIX | 恐慌指数 | 隐含波动率 | 未覆盖 | — |
| Put/Call | 看跌看涨比 | Put成交量/Call成交量 | 未覆盖 | — |
| 恐惧贪婪指数 | Fear & Greed Index | 多因子情绪 | 未覆盖 | — |
| AAII | 美国个人投资者协会 | 散户情绪调查 | 未覆盖 | — |
| 融资余额 | Margin Balance | 融资买入余额 | 已覆盖 | margin_balance |
| 融券余额 | Short Balance | 融券卖出余额 | 有原料 | （原料）两融明细 |
| 两融 | Margin Trading | 融资融券 | 有原料 | （原料）两融汇总、（原料）两融明细 |
| 北向资金 | Northbound Funds | 外资通过互联互通买入 | 已覆盖 | flow_hk_ratio、flow_hk_ratio_chg_q |
| 南向资金 | Southbound Funds | 内地资金买港股 | 有原料 | （原料）沪深港通成交 |
| 龙虎榜 | Dragon-Tiger List | 异动股票席位数据 | 已覆盖 | flow_top_net |
| 游资 | Hot Money | 短线活跃资金 | 有原料 | （原料）游资明细、（原料）龙虎榜机构席位 |
| 机构专用 | Institutional Seat | 机构席位 | 有原料 | （原料）龙虎榜机构席位 |
| 情绪周期 | Sentiment Cycle | 冰点、启动、高潮、退潮 | 未覆盖 | — |
| 冰点 | Freezing Point | 情绪极低 | 未覆盖 | — |
| 高潮 | Climax | 情绪极高 | 未覆盖 | — |
| 退潮 | Ebb | 情绪下降 | 未覆盖 | — |
| 分歧 | Divergence | 多空分歧 | 未覆盖 | — |
| 一致 | Consensus | 多空一致 | 未覆盖 | — |

## 订单流与微观结构

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 订单流 | Order Flow | 逐笔委托与成交分析 | 未覆盖 | — |
| 逐笔成交 | Tick Data | 每一笔成交记录 | 未覆盖 | — |
| 主动买 | Aggressive Buy | 买方主动成交 | 未覆盖 | — |
| 主动卖 | Aggressive Sell | 卖方主动成交 | 未覆盖 | — |
| Delta | Delta | 主动买量 - 主动卖量 | 未覆盖 | — |
| CVD | Cumulative Volume Delta | Delta累积 | 未覆盖 | — |
| 足迹图 | Footprint Chart | 每价位买卖量 | 未覆盖 | — |
| 买卖不平衡 | Imbalance | 买卖量差异 | 未覆盖 | — |
| 吸收 | Absorption | 大单吸收抛压/买盘 | 未覆盖 | — |
| 冰山单 | Iceberg Order | 隐藏大单 | 未覆盖 | — |
| 扫单 | Sweep | 快速吃掉多档 | 未覆盖 | — |
| 挂单 | Limit Order | 限价委托 | 未覆盖 | — |
| 撤单 | Cancel Order | 撤销委托 | 未覆盖 | — |
| 订单簿 | Order Book | 买卖挂单集合 | 未覆盖 | — |
| 买一 | Best Bid | 最高买价 | 未覆盖 | — |
| 卖一 | Best Ask | 最低卖价 | 未覆盖 | — |
| 买卖价差 | Bid-Ask Spread | 卖一 - 买一 | 未覆盖 | — |
| 市场深度 | Market Depth | 各价位挂单量 | 未覆盖 | — |
| 流动性 | Liquidity | 快速成交能力 | 未覆盖 | — |
| 滑点 | Slippage | 预期价与实际价差 | 未覆盖 | — |
| 冲击成本 | Market Impact | 大单影响价格 | 未覆盖 | — |
| VWAP | 成交量加权均价 | 机构基准 | 未覆盖 | — |
| TWAP | 时间加权均价 | 按时间切片 | 未覆盖 | — |
| POC | 成交量控制点 | 最大成交量价位 | 未覆盖 | — |
| 价值区 | Value Area | 70%成交量区间 | 未覆盖 | — |
| 初始平衡 | Initial Balance | 开盘初期区间 | 未覆盖 | — |
| 价格接受 | Price Acceptance | 价格被接受 | 未覆盖 | — |
| 价格拒绝 | Price Rejection | 价格被拒绝 | 未覆盖 | — |
| 单边市 | One-Sided Market | 买卖一边倒 | 未覆盖 | — |
| 平衡市 | Balanced Market | 买卖均衡 | 未覆盖 | — |

## 量化与统计

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 收益率 | Return | 价格变化比例 | 已覆盖 | return_21d、return_252d、return_42d、return_5d、return_63d、return_126d |
| 简单收益率 | Simple Return | `(P_t - P_{t-1})/P_{t-1}` | 已覆盖 | return_21d、return_252d、return_42d、return_126d |
| 对数收益率 | Log Return | `ln(P_t/P_{t-1})` | 有原料 | （原料）日线行情 |
| 波动率 | Volatility | 收益率标准差 | 已覆盖 | return_std_21d、return_std_126d、return_std_252d、return_std_42d、return_std_63d |
| 协方差 | Covariance | 两变量共同变化 | 未覆盖 | — |
| 相关系数 | Correlation | 标准化协方差 | 未覆盖 | — |
| 回归 | Regression | 变量关系拟合 | 未覆盖 | — |
| 线性回归 | Linear Regression | 直线拟合 | 未覆盖 | — |
| 残差 | Residual | 实际值 - 预测值 | 未覆盖 | — |
| 平稳性 | Stationarity | 统计特性不随时间变 | 未覆盖 | — |
| 单位根 | Unit Root | 非平稳检验 | 未覆盖 | — |
| 协整 | Cointegration | 非平稳序列长期均衡 | 未覆盖 | — |
| 均值回归 | Mean Reversion | 价格回归均值 | 未覆盖 | — |
| 动量因子 | Momentum Factor | 过去强势继续强势 | 已覆盖 | return_21d、return_252d、return_42d、return_5d、return_63d、return_126d |
| 反转因子 | Reversal Factor | 过去弱势反弹 | 已覆盖 | small_cap_reversal_21d |
| 阿尔法 | Alpha | 超额收益 | 已覆盖 | alpha_250d_000300、alpha_1000d_000300、alpha_125d_000300、alpha_1320d_000001、alpha_500d_000300、alpha_528d_000001 |
| 贝塔 | Beta | 市场敏感度 | 已覆盖 | beta_250d_000300、beta_1000d_000300、beta_125d_000300、beta_1320d_000001、beta_500d_000300、beta_60d_000300 |
| 夏普比率 | Sharpe Ratio | 超额收益/波动率 | 已覆盖 | sharpe_60d、adjusted_sharpe_750d、sharpe_750d |
| 索提诺比率 | Sortino Ratio | 超额收益/下行波动 | 未覆盖 | — |
| 卡玛比率 | Calmar Ratio | 年化收益/最大回撤 | 未覆盖 | — |
| 最大回撤 | Max Drawdown | 峰值到谷底最大亏损 | 未覆盖 | — |
| 信息比率 | Information Ratio | 超额收益/跟踪误差 | 未覆盖 | — |
| 胜率 | Win Rate | 盈利交易比例 | 未覆盖 | — |
| 盈亏比 | Profit/Loss Ratio | 平均盈利/平均亏损 | 未覆盖 | — |
| 期望收益 | Expectancy | 胜率×盈利 - 败率×亏损 | 未覆盖 | — |
| 凯利公式 | Kelly Formula | 最优下注比例 | 未覆盖 | — |
| 蒙特卡洛 | Monte Carlo | 随机模拟 | 未覆盖 | — |
| 回测 | Backtest | 历史数据验证策略 | 未覆盖 | — |
| 过拟合 | Overfitting | 拟合历史噪音 | 未覆盖 | — |
| 前视偏差 | Look-Ahead Bias | 使用未来数据 | 未覆盖 | — |
| 幸存者偏差 | Survivorship Bias | 只统计存活标的 | 未覆盖 | — |
| 交易成本 | Transaction Cost | 佣金、税、滑点 | 未覆盖 | — |
| 容量 | Capacity | 策略可容纳资金 | 未覆盖 | — |
| 因子暴露 | Factor Exposure | 对因子的敏感度 | 未覆盖 | — |
| 中性化 | Neutralization | 去除因子影响 | 未覆盖 | — |
| Z-score | 标准分 | `(X-MA)/σ` | 未覆盖 | — |
| 分位数 | Quantile | 分布位置 | 未覆盖 | — |
| 机器学习 | Machine Learning | 数据驱动模型 | 未覆盖 | — |
| 特征工程 | Feature Engineering | 构造输入变量 | 未覆盖 | — |
| 交叉验证 | Cross Validation | 模型验证 | 未覆盖 | — |
| 滚动窗口 | Rolling Window | 移动时间窗口 | 未覆盖 | — |

## 交易仓位与风控

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 头寸 | Position | 持有的仓位 | 未覆盖 | — |
| 仓位 | Position Size | 资金投入比例 | 未覆盖 | — |
| 开仓 | Open Position | 建立头寸 | 未覆盖 | — |
| 平仓 | Close Position | 了结头寸 | 未覆盖 | — |
| 加仓 | Add Position | 增加头寸 | 未覆盖 | — |
| 减仓 | Reduce Position | 减少头寸 | 未覆盖 | — |
| 止损 | Stop Loss | 限制亏损 | 未覆盖 | — |
| 止盈 | Take Profit | 锁定利润 | 未覆盖 | — |
| 移动止损 | Trailing Stop | 随价格移动止损 | 未覆盖 | — |
| 保本止损 | Breakeven Stop | 移至成本价 | 未覆盖 | — |
| 时间止损 | Time Stop | 超时未达预期离场 | 未覆盖 | — |
| 风险 | Risk | 潜在亏损 | 未覆盖 | — |
| 风险敞口 | Exposure | 暴露于市场风险 | 未覆盖 | — |
| 杠杆 | Leverage | 放大资金 | 未覆盖 | — |
| 保证金 | Margin | 交易担保金 | 未覆盖 | — |
| 爆仓 | Margin Call / Blow-up | 保证金不足强平 | 未覆盖 | — |
| 强平 | Forced Liquidation | 强制平仓 | 未覆盖 | — |
| 回撤 | Drawdown | 净值从峰值下降 | 未覆盖 | — |
| 最大回撤 | Max Drawdown | 最大回撤幅度 | 未覆盖 | — |
| 资金曲线 | Equity Curve | 净值变化曲线 | 未覆盖 | — |
| 净值 | Net Asset Value | 资产净值 | 未覆盖 | — |
| 风险平价 | Risk Parity | 按风险分配仓位 | 未覆盖 | — |
| 波动率目标 | Volatility Targeting | 目标波动率控制仓位 | 未覆盖 | — |
| ATR仓位 | ATR Position Sizing | 按ATR计算仓位 | 有原料 | （原料）专业行情因子 |
| 固定分数 | Fixed Fractional | 固定比例风险 | 未覆盖 | — |
| 固定比例 | Fixed Ratio | 按盈利加仓 | 未覆盖 | — |
| 马丁格尔 | Martingale | 亏损加倍 | 未覆盖 | — |
| 反马丁格尔 | Anti-Martingale | 盈利加仓 | 未覆盖 | — |
| 网格 | Grid Trading | 分价位挂单 | 未覆盖 | — |
| 对冲 | Hedging | 对冲风险 | 未覆盖 | — |
| 套利 | Arbitrage | 价差交易 | 未覆盖 | — |
| 套保 | Hedging | 对冲现货风险 | 未覆盖 | — |
| 分散 | Diversification | 分散投资 | 未覆盖 | — |
| 相关性 | Correlation | 资产联动 | 未覆盖 | — |
| 滑点 | Slippage | 成交价差 | 未覆盖 | — |
| 手续费 | Commission | 交易费用 | 未覆盖 | — |
| 印花税 | Stamp Duty | 交易税 | 未覆盖 | — |
| 冲击成本 | Market Impact | 大单影响 | 未覆盖 | — |

## 理论流派

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 技术分析 | Technical Analysis | 研究价格、成交量、图表 | 未覆盖 | — |
| 基本面分析 | Fundamental Analysis | 研究财务、行业、宏观 | 未覆盖 | — |
| 量化分析 | Quantitative Analysis | 数据与模型驱动 | 未覆盖 | — |
| 道氏理论 | Dow Theory | 趋势、高低点、量能确认 | 未覆盖 | — |
| 艾略特波浪 | Elliott Wave | 5浪推动 + 3浪调整 | 未覆盖 | — |
| 江恩理论 | Gann Theory | 时间、价格、角度线 | 未覆盖 | — |
| 缠论 | Chanlun | 笔、段、中枢、买卖点 | 未覆盖 | — |
| 威科夫 | Wyckoff | 吸筹、拉升、派发、下跌 | 未覆盖 | — |
| 量价理论 | Volume-Price Theory | 量价关系 | 未覆盖 | — |
| 市场轮廓 | Market Profile | 价值区、POC | 未覆盖 | — |
| 价格行为 | Price Action | 纯价格图表 | 未覆盖 | — |
| 形态学 | Pattern Analysis | 图表形态 | 未覆盖 | — |
| 蜡烛图 | Candlestick | 日本K线 | 未覆盖 | — |
| 酒田战法 | Sakata Strategy | 日本K线战法 | 未覆盖 | — |
| 海龟交易法则 | Turtle Trading | 唐奇安突破 + ATR仓位 | 未覆盖 | — |
| 格兰维尔 | Granville | 均线八法 | 未覆盖 | — |
| 欧奈尔 | O'Neil | CANSLIM | 未覆盖 | — |
| 利弗莫尔 | Livermore | 趋势与关键点 | 未覆盖 | — |
| 索罗斯反身性 | Reflexivity | 认知与现实互动 | 未覆盖 | — |
| 随机漫步 | Random Walk | 价格不可预测 | 未覆盖 | — |
| 有效市场 | Efficient Market | 价格反映信息 | 未覆盖 | — |
| 行为金融 | Behavioral Finance | 心理与市场 | 未覆盖 | — |

## 数据机制与陷阱

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 未来函数 | Future Function | 使用未来数据计算 | 未覆盖 | — |
| 重绘 | Repaint | 指标信号随后变化 | 未覆盖 | — |
| 滞后 | Lagging | 指标基于历史 | 未覆盖 | — |
| 领先 | Leading | 指标试图预测 | 未覆盖 | — |
| 假信号 | False Signal | 信号失败 | 未覆盖 | — |
| 参数优化 | Parameter Optimization | 调整参数 | 未覆盖 | — |
| 过拟合 | Overfitting | 拟合历史噪音 | 未覆盖 | — |
| 前视偏差 | Look-Ahead Bias | 使用未来信息 | 未覆盖 | — |
| 幸存者偏差 | Survivorship Bias | 只统计存活 | 未覆盖 | — |
| 数据挖掘偏差 | Data Mining Bias | 反复挖掘 | 未覆盖 | — |
| 滑点 | Slippage | 成交价差 | 未覆盖 | — |
| 流动性风险 | Liquidity Risk | 无法成交 | 未覆盖 | — |
| 停牌 | Suspension | 停止交易 | 有原料 | （原料）停复牌名单 |
| 涨跌停 | Limit Up/Down | 价格限制 | 有原料 | （原料）涨跌停价、（原料）涨跌停名单 |
| 复权 | Adjusted Price | 修正除权除息 | 有原料 | （原料）复权因子、（原料）行情因子 |
| 前复权 | Forward Adjusted | 当前基准 | 有原料 | （原料）复权因子、（原料）行情因子 |
| 后复权 | Backward Adjusted | 上市基准 | 有原料 | （原料）复权因子、（原料）行情因子 |
| 除权 | Ex-Rights | 送股转增 | 有原料 | （原料）复权因子 |
| 除息 | Ex-Dividend | 分红 | 有原料 | （原料）复权因子、（原料）分红送股 |
| 交易时段 | Trading Session | 开盘时间 | 未覆盖 | — |
| 集合竞价 | Call Auction | 集中撮合 | 已覆盖 | heat_auction_amt、heat_auction_prem |
| 连续竞价 | Continuous Auction | 连续撮合 | 有原料 | （原料）日线行情、（原料）实时行情 |
| 盘前 | Pre-Market | 开盘前交易 | 未覆盖 | — |
| 盘后 | After-Hours | 收盘后交易 | 未覆盖 | — |
| 夜盘 | Night Session | 夜间交易 | 有原料 | （原料）期货日线 |
| 交割 | Delivery | 期货到期交割 | 有原料 | （原料）期货结算 |
| 展期 | Rollover | 移仓换月 | 有原料 | （原料）期货合约对应 |
| 合约乘数 | Contract Multiplier | 每点价值 | 有原料 | （原料）期货合约信息、（原料）期权合约信息 |
| 保证金 | Margin | 担保金 | 未覆盖 | — |
| 杠杆 | Leverage | 放大 | 未覆盖 | — |
| 做多 | Long | 买入看涨 | 未覆盖 | — |
| 做空 | Short | 卖出看跌 | 未覆盖 | — |
| 平多 | Close Long | 卖出平多 | 未覆盖 | — |
| 平空 | Close Short | 买入平空 | 未覆盖 | — |

## 信号与状态

| 术语（中文） | 英文/缩写 | 定义 | myfund 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| 金叉 | Golden Cross | 快线上穿慢线 | 有原料 | （原料）专业行情因子 |
| MACD金叉强度 | MACD Golden Cross Strength | 金叉后持续的交易日数量 | 已覆盖 | macd_golden_cross_days |
| 死叉 | Death Cross | 快线下穿慢线 | 有原料 | （原料）专业行情因子 |
| 超买 | Overbought | 指标高位 | 有原料 | （原料）专业行情因子 |
| 超卖 | Oversold | 指标低位 | 有原料 | （原料）专业行情因子 |
| 背离 | Divergence | 价格与指标相反 | 已覆盖 | price_mom_div、price_vol_div |
| 价动量背离 | Price-Momentum Divergence | 价格与动量指标方向不一致 | 已覆盖 | price_mom_div |
| 顶背离 | Bearish Divergence | 价格新高指标未新高 | 已覆盖 | price_mom_div |
| 底背离 | Bullish Divergence | 价格新低指标未新低 | 已覆盖 | price_mom_div |
| 量价背离 | Price-Volume Divergence | 价格与量能方向相反 | 已覆盖 | price_vol_div |
| 钝化 | Freezing | 指标长期极端 | 未覆盖 | — |
| 共振 | Resonance | 多指标/多周期同向 | 未覆盖 | — |
| 多周期共振 | Multi-Timeframe Resonance | 不同周期同向 | 未覆盖 | — |
| 确认 | Confirmation | 信号得到验证 | 未覆盖 | — |
| 过滤 | Filter | 剔除弱信号 | 未覆盖 | — |
| 阈值 | Threshold | 指标边界 | 未覆盖 | — |
| 参数 | Parameter | 指标输入 | 未覆盖 | — |
| 优化 | Optimization | 调整参数 | 未覆盖 | — |
| 回测 | Backtest | 历史验证 | 未覆盖 | — |
| 模拟盘 | Paper Trading | 模拟交易 | 未覆盖 | — |
| 实盘 | Live Trading | 真实交易 | 未覆盖 | — |
| 信号失效 | Signal Failure | 信号不再有效 | 未覆盖 | — |
| 止损触发 | Stop Triggered | 触发止损 | 未覆盖 | — |
| 止盈触发 | Take Profit Triggered | 触发止盈 | 未覆盖 | — |
| 突破确认 | Breakout Confirmation | 突破后确认 | 未覆盖 | — |
| 假突破 | False Breakout | 突破失败 | 未覆盖 | — |
| 回踩确认 | Retest Confirmation | 回踩关键位 | 未覆盖 | — |
| 趋势确认 | Trend Confirmation | 趋势成立 | 未覆盖 | — |
| 反转确认 | Reversal Confirmation | 反转成立 | 未覆盖 | — |
| 量价确认 | Volume Confirmation | 量能支持 | 未覆盖 | — |
| 波动收缩 | Volatility Contraction | 波动下降 | 已覆盖 | vol_compress_21_252 |
| 波动扩张 | Volatility Expansion | 波动上升 | 已覆盖 | vol_compress_21_252 |
| 流动性缺口 | Liquidity Gap | 缺乏成交 | 未覆盖 | — |

## 缩写索引

按缩写检索；中文列指向正文同一条。没有单独缩写的术语请直接搜中文或英文全称。

| 缩写 | 英文全称 | 中文术语 | 覆盖状态 | 对应因子 key |
|---|---|---|---|---|
| ADL | Advance/Decline Line | 腾落线 | 已覆盖 | mkt_adl |
| ADR | Advance/Decline Ratio | 涨跌比率 | 有原料 | （原料）市场交易统计 |
| ADX | Average Directional Index | 平均趋向指数 | 已覆盖 | pro_dmi_adx |
| ATR | Average True Range | 平均真实波幅 | 已覆盖 | pro_atr |
| BBW | Bollinger Band Width | 布林带宽 | 已覆盖 | bb_width |
| BIAS | Bias | 乖离率 | 已覆盖 | pro_bias1、pro_bias2、pro_bias3 |
| Blow-up | Margin Call / Blow-up | 爆仓 | 未覆盖 | — |
| BOLL | Bollinger Bands | 布林带 | 已覆盖 | pro_boll_upper、pro_boll_mid、pro_boll_lower |
| C | Close / C | 收盘价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| CCI | Commodity Channel Index | 顺势指标 | 已覆盖 | pro_cci |
| CMF | Chaikin Money Flow | 蔡金资金流 | 未覆盖 | — |
| CVD | Cumulative Volume Delta | 累计成交量差 | 未覆盖 | — |
| DEA | Signal Line | MACD慢线 | 已覆盖 | pro_macd_dea、dea |
| DIF | Difference | MACD快线 | 已覆盖 | pro_macd_dif、dif |
| DMI | Directional Movement Index | 趋向指标 | 已覆盖 | pro_dmi_adx、pro_dmi_adxr、pro_dmi_mdi、pro_dmi_pdi |
| Down | Limit Up/Down | 涨跌停 | 有原料 | （原料）涨跌停价、（原料）涨跌停名单 |
| EMA | Exponential Moving Average | 指数移动平均 | 已覆盖 | pro_ema_5、pro_ema_10、pro_ema_20、pro_ema_30、pro_ema_60、pro_ema_90、pro_ema_250、pro_expma_12 等 9 个 |
| H | High / H | 最高价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| HH | Higher High | 更高高点 | 未覆盖 | — |
| HL | Higher Low | 更高低点 | 未覆盖 | — |
| IV | Implied Volatility / IV | 隐含波动率 | 未覆盖 | — |
| KDJ | Stochastic KDJ | 随机指标 | 已覆盖 | pro_kdj_k、pro_kdj_d、pro_kdj |
| L | Low / L | 最低价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| LH | Lower High | 更低高点 | 未覆盖 | — |
| LL | Lower Low | 更低低点 | 未覆盖 | — |
| MA | Moving Average | 移动平均 | 已覆盖 | pro_ma_5、pro_ma_10、pro_ma_20、pro_ma_30、pro_ma_60、pro_ma_250、ma_20d、pro_ma_90 等 9 个 |
| MACD | Moving Average Convergence Divergence | 指数平滑异同移动平均 | 已覆盖 | MACD、pro_macd、pro_macd_dif、pro_macd_dea、dif、dea |
| MFI | Money Flow Index | 资金流量指标 | 已覆盖 | pro_mfi |
| O | Open / O | 开盘价 | 有原料 | （原料）日线行情、（原料）行情因子 |
| OBV | On-Balance Volume | 能量潮 | 已覆盖 | pro_obv |
| OI | Open Interest | 持仓量 | 有原料 | （原料）期货日线、（原料）期权日线 |
| POC | Point of Control | 成交量控制点 | 未覆盖 | — |
| PSY | Psychological Line | 心理线 | 已覆盖 | pro_psy、pro_psyma |
| Range | Sideways / Range | 横盘 | 未覆盖 | — |
| ROC | Rate of Change | 变动率 | 已覆盖 | pro_roc、pro_maroc |
| RSI | Relative Strength Index | 相对强弱指标 | 已覆盖 | rsi、pro_rsi_6、pro_rsi_12、pro_rsi_24 |
| SAR | Parabolic SAR | 抛物线转向 | 未覆盖 | — |
| SMA | Simple Moving Average | 简单移动平均 | 已覆盖 | pro_ma_5、pro_ma_10、pro_ma_20、pro_ma_30、pro_ma_60、pro_ma_250、ma_20d、pro_ma_90 等 9 个 |
| TP | Typical Price | 典型价 | 有原料 | （原料）日线行情 |
| TR | True Range | 真实波幅 | 有原料 | （原料）日线行情 |
| TRIN | Arms Index | 阿姆氏指标 | 未覆盖 | — |
| TRIX | Triple Exponential Average | 三重指数平滑 | 已覆盖 | pro_trix、pro_trma |
| V | Volume / V | 成交量 | 有原料 | （原料）日线行情 |
| VIX | CBOE Volatility Index | 恐慌指数 | 未覆盖 | — |
| VWAP | Volume Weighted Average Price | 成交量加权均价 | 未覆盖 | — |
| WMA | Weighted Moving Average | 加权移动平均 | 未覆盖 | — |
| WR | Williams %R | 威廉指标 | 已覆盖 | pro_wr、pro_wr1 |

## 未覆盖缺口与优先级

### 已完成（本轮补齐，均为因子库成品因子）

- 均线排列与粘合：均线多头排列 ma_bull_align、均线空头排列 ma_bear_align、均线粘合度 ma_tightness，支持全市场横截面分位。
- 布林带宽：bb_width（带宽口径 `(上轨-下轨)/中轨`），支持横截面分位。
- 距 N 日高低点：距 252 日高点 dist_to_252d_high、距 252 日低点 dist_to_252d_low，支持横截面分位。
- MACD 金叉强度：macd_golden_cross_days，支持横截面分位。
- 波动收缩：vol_compress_21_252（21 日与 252 日波动率之比），支持横截面分位。
- 背离：价动量背离 price_mom_div、量价背离 price_vol_div，支持横截面分位。
- 涨跌平家数与腾落线：mkt_adv_cnt、mkt_dec_cnt、mkt_flat_cnt、mkt_adl（市场级）。
- 涨停跌停与连板：mkt_limit_up_cnt、mkt_limit_down_cnt、mkt_limit_height、mkt_limit_board_cnt（市场级）。
- 炸板率与封板率：mkt_limit_break_rate、mkt_limit_seal_rate（市场级）。
- 大中小单净额：mkt_mf_lg_net、mkt_mf_md_net、mkt_mf_sm_net（市场级）。

市场级因子只给全市场读数，不带横截面分位，也不随个股代码变化。

### P1 可补

- 均线发散：已有基础均线因子与专业行情因子，缺成品方向因子（粘合度的反向）。
- 涨跌比率、麦克莱伦振荡：涨跌家数原料与市场级家数因子齐，缺比率与平滑成品因子。
- 新高新低家数及占比：原料在日线行情与市场交易统计，无成品因子。
- 量比：原料在日线行情，无成品因子。
- 套牢盘：原料在筹码盈亏，无成品因子。
- 短周期背离确认（多周期同时背离）：现有背离因子为窗口内口径，无多周期共振成品因子。
- MACD 死叉强度：金叉强度已有成品因子，死叉方向尚未单独登记。

### P2 需新数据源

- 订单流、逐笔、Delta/CVD、足迹图、订单簿：接口清单无逐笔成交与盘口深度入口。
- VIX / VXN / VVIX：接口清单无对应指数。
- 隐含波动率：期权日线实测字段为开高低收、结算与持仓，**不含隐含波动率**（与期权技能说明一致）。
- Put/Call：期权合约信息有看跌看涨合约属性，没有看跌看涨成交量比因子。

### P3 不建议

- 形态识别库（头肩、三角形、K 线组合等）。
- 交易执行（下单、止损止盈触发、滑点实盘）。
- 理论流派（道氏、波浪、江恩、缠论、威科夫等）作为可计算因子。
