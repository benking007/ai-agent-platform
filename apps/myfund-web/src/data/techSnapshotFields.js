// GENERATED from tech_snapshot outputs by sync-workflow-contract.mjs
export const TECH_SNAPSHOT_FIELDS = [
  {
    "path": "last",
    "label": "最新价",
    "labelEn": "Last price",
    "type": "number",
    "unit": "报价币种（A股：元）",
    "example": 1272.75,
    "role": "threshold"
  },
  {
    "path": "prev_close",
    "label": "昨收价",
    "labelEn": "Previous close",
    "type": "number",
    "unit": "报价币种（A股：元）",
    "example": 1277.96,
    "role": "base"
  },
  {
    "path": "change_percent",
    "label": "涨跌幅",
    "labelEn": "Change percent",
    "type": "number",
    "unit": "%",
    "example": -0.41,
    "role": "threshold"
  },
  {
    "path": "price_source",
    "label": "价格来源",
    "labelEn": "Price source",
    "type": "string",
    "unit": "",
    "example": "realtime",
    "role": "meta"
  },
  {
    "path": "ma5",
    "label": "五日均线",
    "labelEn": "MA 5",
    "type": "number",
    "unit": "报价币种",
    "example": 1280.1,
    "role": "base"
  },
  {
    "path": "ma10",
    "label": "十日均线",
    "labelEn": "MA 10",
    "type": "number",
    "unit": "报价币种",
    "example": 1285.2,
    "role": "base"
  },
  {
    "path": "ma20",
    "label": "二十日均线",
    "labelEn": "MA 20",
    "type": "number",
    "unit": "报价币种",
    "example": 1290.3,
    "role": "base"
  },
  {
    "path": "ma60",
    "label": "六十日均线",
    "labelEn": "MA 60",
    "type": "number",
    "unit": "报价币种",
    "example": 1300.4,
    "role": "base"
  },
  {
    "path": "ma_align",
    "label": "均线排列",
    "labelEn": "MA alignment",
    "type": "string",
    "unit": "",
    "example": "bear",
    "role": "state",
    "options": [
      {
        "value": "golden",
        "label": "多头排列",
        "labelEn": "Bullish alignment"
      },
      {
        "value": "bear",
        "label": "空头排列",
        "labelEn": "Bearish alignment"
      },
      {
        "value": "mixed",
        "label": "均线交织",
        "labelEn": "Mixed alignment"
      }
    ]
  },
  {
    "path": "price_vs_ma20",
    "label": "价格相对二十日均线",
    "labelEn": "Price versus MA 20",
    "type": "string",
    "unit": "",
    "example": "below",
    "role": "state",
    "options": [
      {
        "value": "above",
        "label": "高于 MA20",
        "labelEn": "Above MA20"
      },
      {
        "value": "below",
        "label": "低于 MA20",
        "labelEn": "Below MA20"
      }
    ]
  },
  {
    "path": "ma5_cross_ma20",
    "label": "五日穿越二十日均线",
    "labelEn": "MA 5 crossing MA 20",
    "type": "string",
    "unit": "",
    "example": "none",
    "role": "state",
    "options": [
      {
        "value": "golden",
        "label": "MA5 上穿 MA20",
        "labelEn": "MA5 crosses above MA20"
      },
      {
        "value": "dead",
        "label": "MA5 下穿 MA20",
        "labelEn": "MA5 crosses below MA20"
      },
      {
        "value": "none",
        "label": "未发生",
        "labelEn": "No cross"
      }
    ]
  },
  {
    "path": "vol",
    "label": "最近日线成交量",
    "labelEn": "Latest daily volume",
    "type": "number",
    "unit": "手（统一100股；港股非交易所每手）",
    "example": 16571.46,
    "role": "threshold"
  },
  {
    "path": "vol_ma5",
    "label": "五日平均成交量",
    "labelEn": "Five day average volume",
    "type": "number",
    "unit": "手（统一100股；港股非交易所每手）",
    "example": 20000,
    "role": "base"
  },
  {
    "path": "vol_ratio_5d",
    "label": "五日相对成交量",
    "labelEn": "Five day volume ratio",
    "type": "number",
    "unit": "倍",
    "example": 0.828573,
    "role": "threshold"
  },
  {
    "path": "vol_state",
    "label": "量能状态",
    "labelEn": "Volume state",
    "type": "string",
    "unit": "",
    "example": "normal",
    "role": "state",
    "options": [
      {
        "value": "heavy",
        "label": "放量",
        "labelEn": "Heavy volume"
      },
      {
        "value": "light",
        "label": "缩量",
        "labelEn": "Light volume"
      },
      {
        "value": "normal",
        "label": "正常",
        "labelEn": "Normal volume"
      }
    ]
  },
  {
    "path": "macd_dif",
    "label": "MACD快线",
    "labelEn": "MACD DIF",
    "type": "number",
    "unit": "报价币种",
    "example": -4.1,
    "role": "threshold"
  },
  {
    "path": "macd_dea",
    "label": "MACD信号线",
    "labelEn": "MACD DEA",
    "type": "number",
    "unit": "报价币种",
    "example": -3.2,
    "role": "threshold"
  },
  {
    "path": "macd_hist",
    "label": "MACD柱",
    "labelEn": "MACD histogram",
    "type": "number",
    "unit": "报价币种",
    "example": -1.8,
    "role": "threshold"
  },
  {
    "path": "macd_cross",
    "label": "MACD交叉",
    "labelEn": "MACD crossing",
    "type": "string",
    "unit": "",
    "example": "none",
    "role": "state",
    "options": [
      {
        "value": "golden",
        "label": "金叉",
        "labelEn": "Golden cross"
      },
      {
        "value": "dead",
        "label": "死叉",
        "labelEn": "Death cross"
      },
      {
        "value": "none",
        "label": "未发生",
        "labelEn": "No cross"
      }
    ]
  },
  {
    "path": "kdj_k",
    "label": "KDJ的K值",
    "labelEn": "KDJ K",
    "type": "number",
    "unit": "",
    "example": 30.1,
    "role": "threshold"
  },
  {
    "path": "kdj_d",
    "label": "KDJ的D值",
    "labelEn": "KDJ D",
    "type": "number",
    "unit": "",
    "example": 35.2,
    "role": "threshold"
  },
  {
    "path": "kdj_j",
    "label": "KDJ的J值",
    "labelEn": "KDJ J",
    "type": "number",
    "unit": "",
    "example": 19.9,
    "role": "threshold"
  },
  {
    "path": "kdj_cross",
    "label": "KDJ交叉",
    "labelEn": "KDJ crossing",
    "type": "string",
    "unit": "",
    "example": "none",
    "role": "state",
    "options": [
      {
        "value": "golden",
        "label": "金叉",
        "labelEn": "Golden cross"
      },
      {
        "value": "dead",
        "label": "死叉",
        "labelEn": "Death cross"
      },
      {
        "value": "none",
        "label": "未发生",
        "labelEn": "No cross"
      }
    ]
  },
  {
    "path": "rsi6",
    "label": "六日相对强弱",
    "labelEn": "RSI 6",
    "type": "number",
    "unit": "",
    "example": 40.2,
    "role": "threshold"
  },
  {
    "path": "rsi14",
    "label": "十四日相对强弱",
    "labelEn": "RSI 14",
    "type": "number",
    "unit": "",
    "example": 45.3,
    "role": "threshold"
  },
  {
    "path": "boll_upper",
    "label": "布林上轨",
    "labelEn": "Bollinger upper band",
    "type": "number",
    "unit": "报价币种",
    "example": 1320.5,
    "role": "base"
  },
  {
    "path": "boll_mid",
    "label": "布林中轨",
    "labelEn": "Bollinger middle band",
    "type": "number",
    "unit": "报价币种",
    "example": 1290.3,
    "role": "base"
  },
  {
    "path": "boll_lower",
    "label": "布林下轨",
    "labelEn": "Bollinger lower band",
    "type": "number",
    "unit": "报价币种",
    "example": 1260.1,
    "role": "base"
  },
  {
    "path": "boll_pos",
    "label": "布林位置",
    "labelEn": "Bollinger position",
    "type": "string",
    "unit": "",
    "example": "inside",
    "role": "state",
    "options": [
      {
        "value": "upper",
        "label": "触及或超出上轨",
        "labelEn": "At or above upper band"
      },
      {
        "value": "mid",
        "label": "在中轨",
        "labelEn": "At middle band"
      },
      {
        "value": "lower",
        "label": "触及或超出下轨",
        "labelEn": "At or below lower band"
      },
      {
        "value": "inside",
        "label": "轨内",
        "labelEn": "Inside bands"
      }
    ]
  },
  {
    "path": "boll_break",
    "label": "布林突破",
    "labelEn": "Bollinger breakout",
    "type": "string",
    "unit": "",
    "example": "none",
    "role": "state",
    "options": [
      {
        "value": "up",
        "label": "向上突破上轨",
        "labelEn": "Break above upper band"
      },
      {
        "value": "down",
        "label": "向下突破下轨",
        "labelEn": "Break below lower band"
      },
      {
        "value": "none",
        "label": "未突破",
        "labelEn": "No breakout"
      }
    ]
  },
  {
    "path": "turnover_rate",
    "label": "换手率",
    "labelEn": "Turnover rate",
    "type": "number",
    "unit": "%",
    "example": 0.1326,
    "role": "threshold"
  },
  {
    "path": "volume_ratio",
    "label": "量比",
    "labelEn": "Volume ratio",
    "type": "number",
    "unit": "倍",
    "example": 0.64,
    "role": "threshold"
  },
  {
    "path": "pe_ttm",
    "label": "滚动市盈率",
    "labelEn": "Trailing PE",
    "type": "number",
    "unit": "倍",
    "example": 19.6178,
    "role": "threshold"
  },
  {
    "path": "pe",
    "label": "市盈率",
    "labelEn": "PE",
    "type": "number",
    "unit": "倍",
    "example": 19.4066,
    "role": "threshold"
  },
  {
    "path": "pb",
    "label": "市净率",
    "labelEn": "PB",
    "type": "number",
    "unit": "倍",
    "example": 6.3583,
    "role": "threshold"
  },
  {
    "path": "total_mv",
    "label": "总市值",
    "labelEn": "Total market value",
    "type": "number",
    "unit": "万元（A股）",
    "example": 159755428.1536,
    "role": "threshold"
  },
  {
    "path": "name",
    "label": "证券名称",
    "labelEn": "Security name",
    "type": "string",
    "unit": "",
    "example": "贵州茅台",
    "role": "meta"
  },
  {
    "path": "as_of",
    "label": "现价数据时点",
    "labelEn": "Price data timestamp",
    "type": "string",
    "unit": "",
    "example": "2026-09-15T15:31:58+08:00",
    "role": "meta"
  },
  {
    "path": "adj",
    "label": "复权口径",
    "labelEn": "Adjustment basis",
    "type": "string",
    "unit": "",
    "example": "none",
    "role": "meta"
  }
];
