import Foundation

/// Snapshot fields mirrored from myfund-web's generated techSnapshotFields and
/// metalsSnapshotFields at origin/main af57f8b. Keep identifiers/units/options
/// aligned with the backend contract; users select translated labels.
struct WorkflowIndicatorField: Decodable, Sendable, Identifiable {
    struct Option: Decodable, Sendable, Identifiable {
        let value: String
        let label: String
        var id: String { value }
    }
    let path: String
    let label: String
    let type: String
    let unit: String
    let group: String
    let options: [Option]
    var id: String { path }
    var isNumber: Bool { type == "number" }
    var operators: [String] {
        isNumber ? ["gt", "gte", "lt", "lte", "eq", "ne", "between", "not_between"] : ["eq", "ne"]
    }
}

enum WorkflowIndicatorCatalog {
    static let fields: [WorkflowIndicatorField] = {
        // This embedded, generated JSON is validated by catalog contract tests.
        guard let result = try? JSONDecoder().decode([WorkflowIndicatorField].self, from: Data(json.utf8)) else {
            preconditionFailure("Invalid bundled indicator catalog")
        }
        return result
    }()
    static func field(_ path: String) -> WorkflowIndicatorField? { fields.first { $0.path == path } }
    static func fields(for symbol: String?) -> [WorkflowIndicatorField] {
        let metal = ["XAUUSD", "XAGUSD"].contains(symbol?.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() ?? "")
        return fields.filter { ($0.group == "metal") == metal }
    }
    static func groupTitle(_ group: String) -> String {
        ["price": "价格", "average": "均线", "volume": "成交量", "oscillator": "动量指标", "channel": "布林通道", "valuation": "估值", "metal": "贵金属", "metadata": "数据口径"] [group] ?? group
    }
    static func groups(in fields: [WorkflowIndicatorField]) -> [String] {
        let order = ["price", "average", "volume", "oscillator", "channel", "valuation", "metal", "metadata"]
        let present = Set(fields.map(\.group))
        return order.filter { present.contains($0) } + present.subtracting(order).sorted()
    }
    static func matching(_ query: String, in fields: [WorkflowIndicatorField]) -> [WorkflowIndicatorField] {
        let terms = query.split(whereSeparator: { $0.isWhitespace }).map(String.init)
        guard !terms.isEmpty else { return fields }
        return fields.filter { field in
            let text = ([field.label, field.path, field.unit, groupTitle(field.group)] + field.options.map(\.label)).joined(separator: " ")
            return terms.allSatisfy { text.localizedCaseInsensitiveContains($0) }
        }
    }
    static func operatorTitle(_ op: String) -> String {
        ["gt": "大于", "gte": "大于等于", "lt": "小于", "lte": "小于等于", "eq": "等于", "ne": "不等于", "between": "介于区间", "not_between": "不在区间"] [op] ?? op
    }
    private static let json = #"""
[
  {"path":"price_source","label":"价格来源","type":"string","unit":"","group":"metadata","options":[]},
  {"path":"name","label":"证券名称","type":"string","unit":"","group":"metadata","options":[]},
  {"path":"as_of","label":"现价数据时点","type":"string","unit":"","group":"metadata","options":[]},
  {"path":"adj","label":"复权口径","type":"string","unit":"","group":"metadata","options":[]},
  {
    "path": "last",
    "label": "最新价",
    "type": "number",
    "unit": "报价币种（A股：元）",
    "group": "price",
    "options": []
  },
  {
    "path": "prev_close",
    "label": "昨收价",
    "type": "number",
    "unit": "报价币种（A股：元）",
    "group": "price",
    "options": []
  },
  {
    "path": "change_percent",
    "label": "涨跌幅",
    "type": "number",
    "unit": "%",
    "group": "price",
    "options": []
  },
  {
    "path": "ma5",
    "label": "五日均线",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "ma10",
    "label": "十日均线",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "ma20",
    "label": "二十日均线",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "ma60",
    "label": "六十日均线",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "ma_align",
    "label": "均线排列",
    "type": "string",
    "unit": "",
    "group": "average",
    "options": [
      {
        "value": "golden",
        "label": "多头排列"
      },
      {
        "value": "bear",
        "label": "空头排列"
      },
      {
        "value": "mixed",
        "label": "均线交织"
      }
    ]
  },
  {
    "path": "price_vs_ma20",
    "label": "价格相对二十日均线",
    "type": "string",
    "unit": "",
    "group": "average",
    "options": [
      {
        "value": "above",
        "label": "高于 MA20"
      },
      {
        "value": "below",
        "label": "低于 MA20"
      }
    ]
  },
  {
    "path": "ma5_cross_ma20",
    "label": "五日穿越二十日均线",
    "type": "string",
    "unit": "",
    "group": "average",
    "options": [
      {
        "value": "golden",
        "label": "MA5 上穿 MA20"
      },
      {
        "value": "dead",
        "label": "MA5 下穿 MA20"
      },
      {
        "value": "none",
        "label": "未发生"
      }
    ]
  },
  {
    "path": "vol",
    "label": "最近日线成交量",
    "type": "number",
    "unit": "手（统一100股；港股非交易所每手）",
    "group": "volume",
    "options": []
  },
  {
    "path": "vol_ma5",
    "label": "五日平均成交量",
    "type": "number",
    "unit": "手（统一100股；港股非交易所每手）",
    "group": "volume",
    "options": []
  },
  {
    "path": "vol_ratio_5d",
    "label": "五日相对成交量",
    "type": "number",
    "unit": "倍",
    "group": "volume",
    "options": []
  },
  {
    "path": "vol_state",
    "label": "量能状态",
    "type": "string",
    "unit": "",
    "group": "volume",
    "options": [
      {
        "value": "heavy",
        "label": "放量"
      },
      {
        "value": "light",
        "label": "缩量"
      },
      {
        "value": "normal",
        "label": "正常"
      }
    ]
  },
  {
    "path": "macd_dif",
    "label": "MACD快线",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "macd_dea",
    "label": "MACD信号线",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "macd_hist",
    "label": "MACD柱",
    "type": "number",
    "unit": "报价币种",
    "group": "average",
    "options": []
  },
  {
    "path": "macd_cross",
    "label": "MACD交叉",
    "type": "string",
    "unit": "",
    "group": "average",
    "options": [
      {
        "value": "golden",
        "label": "金叉"
      },
      {
        "value": "dead",
        "label": "死叉"
      },
      {
        "value": "none",
        "label": "未发生"
      }
    ]
  },
  {
    "path": "kdj_k",
    "label": "KDJ的K值",
    "type": "number",
    "unit": "",
    "group": "oscillator",
    "options": []
  },
  {
    "path": "kdj_d",
    "label": "KDJ的D值",
    "type": "number",
    "unit": "",
    "group": "oscillator",
    "options": []
  },
  {
    "path": "kdj_j",
    "label": "KDJ的J值",
    "type": "number",
    "unit": "",
    "group": "oscillator",
    "options": []
  },
  {
    "path": "kdj_cross",
    "label": "KDJ交叉",
    "type": "string",
    "unit": "",
    "group": "oscillator",
    "options": [
      {
        "value": "golden",
        "label": "金叉"
      },
      {
        "value": "dead",
        "label": "死叉"
      },
      {
        "value": "none",
        "label": "未发生"
      }
    ]
  },
  {
    "path": "rsi6",
    "label": "六日相对强弱",
    "type": "number",
    "unit": "",
    "group": "oscillator",
    "options": []
  },
  {
    "path": "rsi14",
    "label": "十四日相对强弱",
    "type": "number",
    "unit": "",
    "group": "oscillator",
    "options": []
  },
  {
    "path": "boll_upper",
    "label": "布林上轨",
    "type": "number",
    "unit": "报价币种",
    "group": "channel",
    "options": []
  },
  {
    "path": "boll_mid",
    "label": "布林中轨",
    "type": "number",
    "unit": "报价币种",
    "group": "channel",
    "options": []
  },
  {
    "path": "boll_lower",
    "label": "布林下轨",
    "type": "number",
    "unit": "报价币种",
    "group": "channel",
    "options": []
  },
  {
    "path": "boll_pos",
    "label": "布林位置",
    "type": "string",
    "unit": "",
    "group": "channel",
    "options": [
      {
        "value": "upper",
        "label": "触及或超出上轨"
      },
      {
        "value": "mid",
        "label": "在中轨"
      },
      {
        "value": "lower",
        "label": "触及或超出下轨"
      },
      {
        "value": "inside",
        "label": "轨内"
      }
    ]
  },
  {
    "path": "boll_break",
    "label": "布林突破",
    "type": "string",
    "unit": "",
    "group": "channel",
    "options": [
      {
        "value": "up",
        "label": "向上突破上轨"
      },
      {
        "value": "down",
        "label": "向下突破下轨"
      },
      {
        "value": "none",
        "label": "未突破"
      }
    ]
  },
  {
    "path": "turnover_rate",
    "label": "换手率",
    "type": "number",
    "unit": "%",
    "group": "volume",
    "options": []
  },
  {
    "path": "volume_ratio",
    "label": "量比",
    "type": "number",
    "unit": "倍",
    "group": "volume",
    "options": []
  },
  {
    "path": "pe_ttm",
    "label": "滚动市盈率",
    "type": "number",
    "unit": "倍",
    "group": "valuation",
    "options": []
  },
  {
    "path": "pe",
    "label": "市盈率",
    "type": "number",
    "unit": "倍",
    "group": "valuation",
    "options": []
  },
  {
    "path": "pb",
    "label": "市净率",
    "type": "number",
    "unit": "倍",
    "group": "valuation",
    "options": []
  },
  {
    "path": "total_mv",
    "label": "总市值",
    "type": "number",
    "unit": "万元（A股）",
    "group": "valuation",
    "options": []
  },
  {
    "path": "xau_usd",
    "label": "伦敦金现价",
    "type": "number",
    "unit": "USD/oz",
    "group": "metal",
    "options": []
  },
  {
    "path": "xau_change_percent",
    "label": "伦敦金涨跌幅",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "xag_usd",
    "label": "伦敦银现价",
    "type": "number",
    "unit": "USD/oz",
    "group": "metal",
    "options": []
  },
  {
    "path": "xag_change_percent",
    "label": "伦敦银涨跌幅",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "gsr",
    "label": "实时金银比",
    "type": "number",
    "unit": "倍",
    "group": "metal",
    "options": []
  },
  {
    "path": "gsr_percentile_250d",
    "label": "金银比250日分位（日频·不含现价·<）",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "xau_percentile_250d",
    "label": "金价250日分位（快照日·含现价·≤）",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "sge_premium_pct",
    "label": "沪伦现货价差",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "au_comex_spread",
    "label": "沪金主力-COMEX价差",
    "type": "number",
    "unit": "USD/oz",
    "group": "metal",
    "options": []
  },
  {
    "path": "gld_tons",
    "label": "GLD持仓",
    "type": "number",
    "unit": "t",
    "group": "metal",
    "options": []
  },
  {
    "path": "gld_change_tons",
    "label": "GLD持仓变化",
    "type": "number",
    "unit": "t",
    "group": "metal",
    "options": []
  },
  {
    "path": "slv_tons",
    "label": "SLV持仓",
    "type": "number",
    "unit": "t",
    "group": "metal",
    "options": []
  },
  {
    "path": "slv_change_tons",
    "label": "SLV持仓变化",
    "type": "number",
    "unit": "t",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_etf_entry_value",
    "label": "黄金ETF进场读数",
    "type": "number",
    "unit": "",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_etf_entry_state",
    "label": "黄金ETF进场状态",
    "type": "string",
    "unit": "",
    "group": "metal",
    "options": [
      {
        "value": "进场",
        "label": "进场"
      },
      {
        "value": "观望",
        "label": "观望"
      },
      {
        "value": "未就绪",
        "label": "未就绪"
      }
    ]
  },
  {
    "path": "gold_smart_money_value",
    "label": "黄金聪明钱读数",
    "type": "number",
    "unit": "",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_smart_money_state",
    "label": "黄金聪明钱状态",
    "type": "string",
    "unit": "",
    "group": "metal",
    "options": [
      {
        "value": "承接强",
        "label": "承接强"
      },
      {
        "value": "承接偏弱",
        "label": "承接偏弱"
      },
      {
        "value": "承接一般",
        "label": "承接一般"
      },
      {
        "value": "当前无活跃下跌段",
        "label": "当前无活跃下跌段"
      },
      {
        "value": "未就绪",
        "label": "未就绪"
      }
    ]
  },
  {
    "path": "gold_crowding_value",
    "label": "黄金拥挤度读数",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_crowding_state",
    "label": "黄金拥挤度状态",
    "type": "string",
    "unit": "",
    "group": "metal",
    "options": [
      {
        "value": "极端拥挤",
        "label": "极端拥挤"
      },
      {
        "value": "偏拥挤",
        "label": "偏拥挤"
      },
      {
        "value": "极端折价",
        "label": "极端折价"
      },
      {
        "value": "偏折价",
        "label": "偏折价"
      },
      {
        "value": "正常",
        "label": "正常"
      },
      {
        "value": "未就绪",
        "label": "未就绪"
      }
    ]
  },
  {
    "path": "gold_anchoring_value",
    "label": "黄金定价锚读数",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_anchoring_state",
    "label": "黄金定价锚状态",
    "type": "string",
    "unit": "",
    "group": "metal",
    "options": [
      {
        "value": "利率模式",
        "label": "利率模式"
      },
      {
        "value": "央行模式",
        "label": "央行模式"
      },
      {
        "value": "混合",
        "label": "混合"
      },
      {
        "value": "未就绪",
        "label": "未就绪"
      }
    ]
  },
  {
    "path": "gold_sge_premium_value",
    "label": "黄金溢价率读数",
    "type": "number",
    "unit": "%",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_sge_premium_state",
    "label": "黄金溢价率状态",
    "type": "string",
    "unit": "",
    "group": "metal",
    "options": [
      {
        "value": "偏高",
        "label": "偏高"
      },
      {
        "value": "偏低",
        "label": "偏低"
      },
      {
        "value": "正常",
        "label": "正常"
      },
      {
        "value": "未就绪",
        "label": "未就绪"
      }
    ]
  },
  {
    "path": "gold_gsr_value",
    "label": "日频金银比读数",
    "type": "number",
    "unit": "倍",
    "group": "metal",
    "options": []
  },
  {
    "path": "gold_gsr_state",
    "label": "日频金银比状态",
    "type": "string",
    "unit": "",
    "group": "metal",
    "options": [
      {
        "value": "偏高",
        "label": "偏高"
      },
      {
        "value": "偏低",
        "label": "偏低"
      },
      {
        "value": "正常",
        "label": "正常"
      },
      {
        "value": "未就绪",
        "label": "未就绪"
      }
    ]
  }
]
"""#
}
