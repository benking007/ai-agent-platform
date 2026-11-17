// GENERATED FILE — do not edit by hand.
// Source: services/invstbot/contracts/workflow-node-contract.json
// Regenerate: node scripts/sync-workflow-contract.mjs  (verify: --check)

function deepFreeze(value) {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.freeze(value);
    Object.values(value).forEach(deepFreeze);
  }
  return value;
}

export const WORKFLOW_NODE_CONTRACT = deepFreeze({
  "$comment": "工作流节点契约（跨端单一事实源，ADR-0001）。后端 app/workflow/contract.py 启动期加载；前端 apps/myfund-web/src/lib/workflowContract.js 由 scripts/sync-workflow-contract.mjs 同步生成并由测试比对。node_types 的键顺序即前端面板顺序；修改任一条目先写 ADR。",
  "schema_version": 1,
  "graph": {
    "version": 1,
    "mode": "workflow"
  },
  "port_types": [
    "dataset",
    "factor",
    "text",
    "report"
  ],
  "node_types": {
    "prompt": {
      "category": "harness",
      "singleton": true,
      "palette": true,
      "ports": {
        "inputs": [
          "dataset",
          "factor"
        ],
        "outputs": [
          "text"
        ]
      },
      "accepts_from": [
        "data_api",
        "data_factor",
        "data_script",
        "gate",
        "watch",
        "branch",
        "trigger"
      ]
    },
    "data_api": {
      "category": "material",
      "singleton": false,
      "palette": true,
      "ports": {
        "inputs": [],
        "outputs": [
          "dataset"
        ]
      },
      "accepts_from": []
    },
    "data_factor": {
      "category": "material",
      "singleton": false,
      "palette": true,
      "ports": {
        "inputs": [],
        "outputs": [
          "factor"
        ]
      },
      "accepts_from": []
    },
    "data_script": {
      "category": "sentinel",
      "singleton": false,
      "palette": true,
      "ports": {
        "inputs": [
          "dataset"
        ],
        "outputs": [
          "dataset"
        ]
      },
      "accepts_from": [
        "data_script",
        "gate",
        "watch"
      ]
    },
    "gate": {
      "category": "sentinel",
      "singleton": false,
      "palette": false,
      "ports": {
        "inputs": [
          "dataset",
          "factor"
        ],
        "outputs": [
          "dataset",
          "text"
        ]
      },
      "accepts_from": [
        "data_script",
        "gate",
        "data_api",
        "data_factor"
      ]
    },
    "watch": {
      "category": "sentinel",
      "singleton": false,
      "palette": true,
      "ports": {
        "inputs": [
          "dataset"
        ],
        "outputs": [
          "dataset",
          "text"
        ]
      },
      "accepts_from": []
    },
    "branch": {
      "category": "harness",
      "singleton": false,
      "palette": false,
      "ports": {
        "inputs": [
          "dataset",
          "factor"
        ],
        "outputs": [
          "dataset",
          "text"
        ]
      },
      "accepts_from": [
        "data_script",
        "gate",
        "watch",
        "data_api",
        "data_factor"
      ]
    },
    "output": {
      "category": "sink",
      "singleton": true,
      "palette": true,
      "ports": {
        "inputs": [
          "text"
        ],
        "outputs": [
          "report"
        ]
      },
      "accepts_from": [
        "prompt"
      ]
    },
    "notify": {
      "category": "sink",
      "singleton": false,
      "palette": true,
      "ports": {
        "inputs": [
          "text",
          "report"
        ],
        "outputs": []
      },
      "accepts_from": [
        "prompt",
        "output",
        "gate",
        "watch"
      ]
    },
    "product": {
      "label": "产品",
      "labelEn": "Product",
      "category": "material",
      "singleton": false,
      "palette": true,
      "lowering": "tech_snapshot_chain",
      "ports": {
        "inputs": [],
        "outputs": [
          "dataset"
        ]
      },
      "accepts_from": [],
      "data_schema": {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "symbol"
        ],
        "properties": {
          "symbol": {
            "type": "string",
            "minLength": 1
          }
        }
      }
    },
    "indicator": {
      "label": "指标",
      "labelEn": "Indicator",
      "category": "material",
      "singleton": false,
      "palette": true,
      "lowering": "tech_snapshot_chain",
      "ports": {
        "inputs": [
          "dataset"
        ],
        "outputs": [
          "dataset"
        ]
      },
      "accepts_from": [
        "product"
      ],
      "data_schema": {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "field",
          "op",
          "value"
        ],
        "properties": {
          "field": {
            "type": "string",
            "minLength": 1
          },
          "op": {
            "type": "string",
            "enum": [
              "gt",
              "gte",
              "lt",
              "lte",
              "eq",
              "ne",
              "between",
              "not_between"
            ]
          },
          "value": {},
          "value2": {}
        }
      }
    },
    "trigger": {
      "label": "触发",
      "labelEn": "Trigger",
      "category": "material",
      "singleton": false,
      "palette": true,
      "lowering": "tech_snapshot_chain",
      "ports": {
        "inputs": [
          "dataset"
        ],
        "outputs": [
          "dataset"
        ]
      },
      "accepts_from": [
        "indicator"
      ],
      "data_schema": {
        "type": "object",
        "additionalProperties": false,
        "required": [
          "intervalSec",
          "dailyLimit",
          "offHours"
        ],
        "properties": {
          "intervalSec": {
            "type": "integer",
            "minimum": 60
          },
          "dailyLimit": {
            "type": "integer",
            "minimum": 0,
            "maximum": 100
          },
          "offHours": {
            "type": "boolean"
          },
          "cooldownSec": {
            "type": "integer",
            "minimum": 0
          },
          "action": {
            "type": "string",
            "enum": [
              "trigger_run",
              "notify_only"
            ]
          }
        }
      }
    }
  },
  "sentinel": {
    "types": [
      "data_script",
      "gate",
      "watch"
    ],
    "ops": [
      "eq",
      "ne",
      "gt",
      "gte",
      "lt",
      "lte",
      "contains",
      "truthy",
      "between",
      "not_between"
    ],
    "compare_field_ops": [
      "eq",
      "ne",
      "gt",
      "gte",
      "lt",
      "lte"
    ],
    "ops_by_value_type": {
      "number": [
        "gt",
        "gte",
        "lt",
        "lte",
        "eq",
        "ne",
        "between",
        "not_between"
      ],
      "string": [
        "eq",
        "ne",
        "contains"
      ],
      "bool": [
        "truthy"
      ]
    },
    "field_roles": [
      "threshold",
      "base",
      "state",
      "meta"
    ],
    "watch_actions": [
      "trigger_run",
      "notify_only"
    ],
    "gate_on_miss": "silent",
    "watch": {
      "min_interval_sec": 60,
      "default_interval_sec": 300,
      "default_cooldown_sec": 1800,
      "default_action": "trigger_run",
      "daily_limit_max": 100
    },
    "script_default_timeout_sec": 60
  },
  "data_api": {
    "$comment": "data_api 节点对 fin-data 的请求策略（ADR-0002：工作流可见面 = 策略可运行面）。后端 app/workflow/fin_policy.py 与前端 src/lib/finRequestPolicy.js 各自派生同一判定；前端目录只展示策略放行的条目。模板段 {name} 由节点 params 同名值绑定后再过策略；缺失时按 path_param_inference 从任务目标/当日推断。",
    "path_prefix": "/api/v1/",
    "path_segment_pattern": "^[A-Za-z0-9_-]+(?:\\.[A-Za-z0-9_-]+)*$",
    "path_param_pattern": "^\\{([a-z][a-z0-9_]*)(?::[a-z]+)?\\}$",
    "deny_segments": [
      "admin",
      "cron",
      "jobs",
      "mirror",
      "data-mirror",
      "quality",
      "internal",
      "debug"
    ],
    "post_allow_exact": [
      "/api/v1/screen/execute",
      "/api/v1/macro/query",
      "/api/v1/composite/onepage/interpret",
      "/api/v1/composite/fund-market-ai-pick"
    ],
    "post_allow_prefixes": [
      "/api/v1/qieman/tools/"
    ],
    "path_param_inference": {
      "security": [
        "ts_code",
        "symbol",
        "code",
        "stock_code"
      ],
      "date": [
        "date",
        "trade_date",
        "start_date",
        "end_date"
      ]
    }
  },
  "notify_channels": [
    "wechat",
    "feishu",
    "dingtalk",
    "email",
    "qq",
    "mybot"
  ],
  "output_formats": [
    "markdown",
    "html"
  ]
});

export default WORKFLOW_NODE_CONTRACT;
