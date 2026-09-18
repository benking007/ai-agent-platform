// GENERATED FILE — do not edit by hand.
// Source: services/myfund/contracts/workflow-node-contract.json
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
        "watch"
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
          "dataset"
        ],
        "outputs": [
          "dataset",
          "text"
        ]
      },
      "accepts_from": [
        "data_script",
        "gate"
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
      "truthy"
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
        "ne"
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
  "notify_channels": [
    "wechat",
    "feishu",
    "dingtalk",
    "email",
    "qq"
  ],
  "output_formats": [
    "markdown",
    "html"
  ]
});

export default WORKFLOW_NODE_CONTRACT;
