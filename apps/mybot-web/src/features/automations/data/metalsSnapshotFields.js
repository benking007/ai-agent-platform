// GENERATED from metals_snapshot outputs by sync-workflow-contract.mjs
export const METALS_SNAPSHOT_FIELDS = [
  {
    "path": "xau_usd",
    "label": "伦敦金现价",
    "labelEn": "London gold price",
    "type": "number",
    "unit": "USD/oz",
    "role": "threshold"
  },
  {
    "path": "xau_change_percent",
    "label": "伦敦金涨跌幅",
    "labelEn": "London gold change",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "xag_usd",
    "label": "伦敦银现价",
    "labelEn": "London silver price",
    "type": "number",
    "unit": "USD/oz",
    "role": "threshold"
  },
  {
    "path": "xag_change_percent",
    "label": "伦敦银涨跌幅",
    "labelEn": "London silver change",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "gsr",
    "label": "实时金银比",
    "labelEn": "Live gold/silver ratio",
    "type": "number",
    "unit": "倍",
    "role": "threshold"
  },
  {
    "path": "gsr_percentile_250d",
    "label": "金银比250日分位（日频·不含现价·<）",
    "labelEn": "GSR 250d pct (daily series, exclusive <)",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "xau_percentile_250d",
    "label": "金价250日分位（快照日·含现价·≤）",
    "labelEn": "Gold 250d pct (snapshot dates, inclusive ≤)",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "sge_premium_pct",
    "label": "沪伦现货价差",
    "labelEn": "Shanghai/London spot premium",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "au_comex_spread",
    "label": "沪金主力-COMEX价差",
    "labelEn": "SHFE gold/COMEX futures spread",
    "type": "number",
    "unit": "USD/oz",
    "role": "threshold"
  },
  {
    "path": "gld_tons",
    "label": "GLD持仓",
    "labelEn": "GLD holdings",
    "type": "number",
    "unit": "t",
    "role": "threshold"
  },
  {
    "path": "gld_change_tons",
    "label": "GLD持仓变化",
    "labelEn": "GLD holdings change",
    "type": "number",
    "unit": "t",
    "role": "threshold"
  },
  {
    "path": "slv_tons",
    "label": "SLV持仓",
    "labelEn": "SLV holdings",
    "type": "number",
    "unit": "t",
    "role": "threshold"
  },
  {
    "path": "slv_change_tons",
    "label": "SLV持仓变化",
    "labelEn": "SLV holdings change",
    "type": "number",
    "unit": "t",
    "role": "threshold"
  },
  {
    "path": "gold_etf_entry_value",
    "label": "黄金ETF进场读数",
    "labelEn": "Gold ETF entry value",
    "type": "number",
    "unit": "",
    "role": "threshold"
  },
  {
    "path": "gold_etf_entry_state",
    "label": "黄金ETF进场状态",
    "labelEn": "Gold ETF entry state",
    "type": "string",
    "unit": "",
    "role": "state",
    "options": [
      {
        "value": "进场",
        "label": "进场",
        "labelEn": "Entry"
      },
      {
        "value": "观望",
        "label": "观望",
        "labelEn": "Wait"
      },
      {
        "value": "未就绪",
        "label": "未就绪",
        "labelEn": "Not ready"
      }
    ]
  },
  {
    "path": "gold_smart_money_value",
    "label": "黄金聪明钱读数",
    "labelEn": "Gold smart money value",
    "type": "number",
    "unit": "",
    "role": "threshold"
  },
  {
    "path": "gold_smart_money_state",
    "label": "黄金聪明钱状态",
    "labelEn": "Gold smart money state",
    "type": "string",
    "unit": "",
    "role": "state",
    "options": [
      {
        "value": "承接强",
        "label": "承接强",
        "labelEn": "Strong support"
      },
      {
        "value": "承接偏弱",
        "label": "承接偏弱",
        "labelEn": "Weak support"
      },
      {
        "value": "承接一般",
        "label": "承接一般",
        "labelEn": "Normal support"
      },
      {
        "value": "当前无活跃下跌段",
        "label": "当前无活跃下跌段",
        "labelEn": "No active decline"
      },
      {
        "value": "未就绪",
        "label": "未就绪",
        "labelEn": "Not ready"
      }
    ]
  },
  {
    "path": "gold_crowding_value",
    "label": "黄金拥挤度读数",
    "labelEn": "Gold crowding value",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "gold_crowding_state",
    "label": "黄金拥挤度状态",
    "labelEn": "Gold crowding state",
    "type": "string",
    "unit": "",
    "role": "state",
    "options": [
      {
        "value": "极端拥挤",
        "label": "极端拥挤",
        "labelEn": "Extremely crowded"
      },
      {
        "value": "偏拥挤",
        "label": "偏拥挤",
        "labelEn": "Crowded"
      },
      {
        "value": "极端折价",
        "label": "极端折价",
        "labelEn": "Extreme discount"
      },
      {
        "value": "偏折价",
        "label": "偏折价",
        "labelEn": "Discount"
      },
      {
        "value": "正常",
        "label": "正常",
        "labelEn": "Normal"
      },
      {
        "value": "未就绪",
        "label": "未就绪",
        "labelEn": "Not ready"
      }
    ]
  },
  {
    "path": "gold_anchoring_value",
    "label": "黄金定价锚读数",
    "labelEn": "Gold anchoring value",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "gold_anchoring_state",
    "label": "黄金定价锚状态",
    "labelEn": "Gold anchoring state",
    "type": "string",
    "unit": "",
    "role": "state",
    "options": [
      {
        "value": "利率模式",
        "label": "利率模式",
        "labelEn": "Rate regime"
      },
      {
        "value": "央行模式",
        "label": "央行模式",
        "labelEn": "Central bank regime"
      },
      {
        "value": "混合",
        "label": "混合",
        "labelEn": "Mixed"
      },
      {
        "value": "未就绪",
        "label": "未就绪",
        "labelEn": "Not ready"
      }
    ]
  },
  {
    "path": "gold_sge_premium_value",
    "label": "黄金溢价率读数",
    "labelEn": "Gold SGE premium value",
    "type": "number",
    "unit": "%",
    "role": "threshold"
  },
  {
    "path": "gold_sge_premium_state",
    "label": "黄金溢价率状态",
    "labelEn": "Gold SGE premium state",
    "type": "string",
    "unit": "",
    "role": "state",
    "options": [
      {
        "value": "偏高",
        "label": "偏高",
        "labelEn": "High"
      },
      {
        "value": "偏低",
        "label": "偏低",
        "labelEn": "Low"
      },
      {
        "value": "正常",
        "label": "正常",
        "labelEn": "Normal"
      },
      {
        "value": "未就绪",
        "label": "未就绪",
        "labelEn": "Not ready"
      }
    ]
  },
  {
    "path": "gold_gsr_value",
    "label": "日频金银比读数",
    "labelEn": "Daily gold/silver ratio value",
    "type": "number",
    "unit": "倍",
    "role": "threshold"
  },
  {
    "path": "gold_gsr_state",
    "label": "日频金银比状态",
    "labelEn": "Daily gold/silver ratio state",
    "type": "string",
    "unit": "",
    "role": "state",
    "options": [
      {
        "value": "偏高",
        "label": "偏高",
        "labelEn": "High"
      },
      {
        "value": "偏低",
        "label": "偏低",
        "labelEn": "Low"
      },
      {
        "value": "正常",
        "label": "正常",
        "labelEn": "Normal"
      },
      {
        "value": "未就绪",
        "label": "未就绪",
        "labelEn": "Not ready"
      }
    ]
  },
  {
    "path": "symbol",
    "label": "品种代码",
    "labelEn": "Symbol",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "name",
    "label": "品种名称",
    "labelEn": "Name",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "as_of",
    "label": "采集时点",
    "labelEn": "Collection timestamp",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "xau_as_of",
    "label": "金价时点",
    "labelEn": "Gold quote timestamp",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "xag_as_of",
    "label": "银价时点",
    "labelEn": "Silver quote timestamp",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "factors_as_of",
    "label": "六因子日期",
    "labelEn": "Factor date",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "gld_as_of",
    "label": "GLD持仓日期",
    "labelEn": "GLD holdings date",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "slv_as_of",
    "label": "SLV持仓日期",
    "labelEn": "SLV holdings date",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "spread_as_of",
    "label": "价差时点",
    "labelEn": "Spread timestamp",
    "type": "string",
    "unit": "",
    "role": "meta"
  },
  {
    "path": "note",
    "label": "数据说明",
    "labelEn": "Data notes",
    "type": "string",
    "unit": "",
    "role": "meta"
  }
];
