export type LifecycleStage = "load" | "graph" | "ready" | "request" | "release";
export type MapTone = "neutral" | "active" | "warning" | "inactive";
type Pair<T> = readonly [T, T];

export type RuntimeObject = {
  id: string;
  column: 1 | 2 | 3;
  row: 1 | 2;
  span?: 2;
  kind: string;
  title: string;
  detail: string | Pair<string>;
  tone?: Pair<MapTone>;
};

export type ObjectRelation = {
  from: string;
  to: string;
  label: string | Pair<string>;
  tone?: Pair<MapTone>;
};

export type LifecycleMap = {
  cardId: string;
  name: string;
  stages?: readonly LifecycleStage[];
  question: string;
  intervention: { object: string; action: string };
  outcomeObject: string;
  states: Pair<string>;
  objects: readonly RuntimeObject[];
  relations: readonly ObjectRelation[];
  effect: Pair<string>;
  measurement?: { paired?: true; label: string; value: Pair<string>; condition: string };
  boundary: string;
};

// Schematic topology only. Results, conditions and claims are supplied by JSON.
export type LifecycleLayout = Pick<LifecycleMap, 'cardId' | 'name' | 'states' | 'relations' | 'outcomeObject'> & { interventionObject: string; objects: Omit<RuntimeObject, 'detail'>[] };
export const lifecycleLayouts: LifecycleLayout[] = [
  {
    "cardId": "pr-vllm-67279",
    "name": "vLLM #67279",
    "states": [
      "旧关闭流程",
      "修复后关闭"
    ],
    "interventionObject": "engine",
    "outcomeObject": "pool",
    "objects": [
      {
        "id": "engine",
        "column": 1,
        "row": 1,
        "kind": "GPUModelRunner",
        "title": "引擎关闭入口",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "graph",
        "column": 2,
        "row": 1,
        "kind": "图对象",
        "title": "CUDA 图实例",
        "tone": [
          "inactive",
          "inactive"
        ]
      },
      {
        "id": "cache",
        "column": 1,
        "row": 2,
        "kind": "进程内库缓存",
        "title": "ATen 的 cuBLAS 缓存",
        "tone": [
          "warning",
          "active"
        ]
      },
      {
        "id": "workspace",
        "column": 2,
        "row": 2,
        "kind": "隐含分配",
        "title": "辅助流工作区",
        "tone": [
          "warning",
          "active"
        ]
      },
      {
        "id": "pool",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "PyTorch CUDA 分配器",
        "title": "全局图池",
        "tone": [
          "warning",
          "active"
        ]
      }
    ],
    "relations": [
      {
        "from": "engine",
        "to": "graph",
        "label": "销毁"
      },
      {
        "from": "graph",
        "to": "pool",
        "label": "计数归零",
        "tone": [
          "inactive",
          "inactive"
        ]
      },
      {
        "from": "engine",
        "to": "cache",
        "label": [
          "未清理",
          "触发清理"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "from": "cache",
        "to": "workspace",
        "label": [
          "持有",
          "释放"
        ],
        "tone": [
          "warning",
          "active"
        ]
      },
      {
        "from": "workspace",
        "to": "pool",
        "label": [
          "占用活跃块",
          "归还活跃块"
        ],
        "tone": [
          "warning",
          "active"
        ]
      }
    ]
  },
  {
    "cardId": "paper-zeng2025medusa",
    "name": "Medusa",
    "states": [
      "直接初始化",
      "离线物化后"
    ],
    "interventionObject": "artifact",
    "outcomeObject": "engine",
    "objects": [
      {
        "id": "artifact",
        "column": 1,
        "row": 1,
        "kind": "离线产物",
        "title": "物化归档",
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "id": "graph",
        "column": 2,
        "row": 1,
        "kind": "图运行时",
        "title": "图与内核资源",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "weights",
        "column": 1,
        "row": 2,
        "kind": "模型输入",
        "title": "模型权重"
      },
      {
        "id": "resources",
        "column": 2,
        "row": 2,
        "kind": "设备分配",
        "title": "权重与 KV 缓冲",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "engine",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "在线实例",
        "title": "推理引擎"
      }
    ],
    "relations": [
      {
        "from": "artifact",
        "to": "graph",
        "label": [
          "无可用产物",
          "恢复图上下文"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "from": "weights",
        "to": "resources",
        "label": "加载与分配"
      },
      {
        "from": "resources",
        "to": "graph",
        "label": "提供地址"
      },
      {
        "from": "graph",
        "to": "engine",
        "label": [
          "捕获后交付",
          "重建后交付"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "resources",
        "to": "engine",
        "label": "可用权重与 KV"
      }
    ]
  },
  {
    "cardId": "paper-kabakibo2026breakingice",
    "name": "Breaking the Ice",
    "states": [
      "仅量总时长",
      "按依赖归因"
    ],
    "interventionObject": "compile",
    "outcomeObject": "metrics",
    "objects": [
      {
        "id": "cache",
        "column": 1,
        "row": 1,
        "kind": "磁盘产物",
        "title": "编译缓存"
      },
      {
        "id": "compile",
        "column": 2,
        "row": 1,
        "kind": "准备环节",
        "title": "引擎初始化任务",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "shapes",
        "column": 1,
        "row": 2,
        "kind": "配置输入",
        "title": "预定捕获尺寸"
      },
      {
        "id": "capture",
        "column": 2,
        "row": 2,
        "kind": "设备图",
        "title": "图捕获任务",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "metrics",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "测量口径",
        "title": "引擎初始化日志"
      }
    ],
    "relations": [
      {
        "from": "cache",
        "to": "compile",
        "label": "决定需否编译"
      },
      {
        "from": "shapes",
        "to": "capture",
        "label": "决定捕获量"
      },
      {
        "from": "compile",
        "to": "metrics",
        "label": [
          "计入总计时",
          "分段打点"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "capture",
        "to": "metrics",
        "label": [
          "计入总计时",
          "单列耗时"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      }
    ]
  },
  {
    "cardId": "paper-liu2026foundry",
    "name": "Foundry",
    "states": [
      "重新预热捕获",
      "从归档恢复"
    ],
    "interventionObject": "builder",
    "outcomeObject": "exec",
    "objects": [
      {
        "id": "archive",
        "column": 1,
        "row": 1,
        "kind": "离线归档",
        "title": "图模板与节点参数",
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "id": "builder",
        "column": 2,
        "row": 1,
        "kind": "在线图构建",
        "title": "图构建器",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "record",
        "column": 1,
        "row": 2,
        "kind": "离线归档",
        "title": "二进制与地址记录",
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "id": "context",
        "column": 2,
        "row": 2,
        "kind": "新进程 CUDA 上下文",
        "title": "内核句柄与设备映射",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "exec",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "运行对象",
        "title": "可执行图"
      }
    ],
    "relations": [
      {
        "from": "archive",
        "to": "builder",
        "label": [
          "归档未用",
          "提供拓扑"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "from": "record",
        "to": "context",
        "label": [
          "归档未用",
          "重载和重映射"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "from": "context",
        "to": "builder",
        "label": [
          "预热就绪",
          "校验依赖"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "builder",
        "to": "exec",
        "label": [
          "从头捕获",
          "构造图实例"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "context",
        "to": "exec",
        "label": "绑定地址与函数"
      }
    ]
  },
  {
    "cardId": "pr-vllm-ascend-21921",
    "name": "Ascend #21921",
    "states": [
      "通用分段",
      "静态特化"
    ],
    "interventionObject": "compiler",
    "outcomeObject": "request",
    "objects": [
      {
        "id": "prefill",
        "column": 1,
        "row": 1,
        "kind": "形状输入",
        "title": "prefill 词元桶"
      },
      {
        "id": "decode",
        "column": 1,
        "row": 2,
        "kind": "形状输入",
        "title": "decode 请求批量"
      },
      {
        "id": "compiler",
        "column": 2,
        "row": 1,
        "kind": "启动准备",
        "title": "分段编译器",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "request",
        "column": 2,
        "row": 2,
        "kind": "请求路径",
        "title": "同条件首请求"
      },
      {
        "id": "artifact",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "执行产物",
        "title": "对应形状的图分段",
        "tone": [
          "neutral",
          "active"
        ]
      }
    ],
    "relations": [
      {
        "from": "prefill",
        "to": "compiler",
        "label": "给出预填充形状"
      },
      {
        "from": "decode",
        "to": "compiler",
        "label": "给出生成形状"
      },
      {
        "from": "compiler",
        "to": "artifact",
        "label": [
          "准备通用产物",
          "生成特化产物"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "request",
        "to": "artifact",
        "label": "命中并执行"
      }
    ]
  },
  {
    "cardId": "pr-vllm-ascend-22754",
    "name": "Ascend #22754",
    "states": [
      "兼容命中",
      "版本或设备失配"
    ],
    "interventionObject": "gate",
    "outcomeObject": "artifact",
    "objects": [
      {
        "id": "archive",
        "column": 1,
        "row": 1,
        "kind": "磁盘缓存",
        "title": "已有静态内核运行包"
      },
      {
        "id": "gate",
        "column": 2,
        "row": 1,
        "kind": "提案检查点",
        "title": "兼容性校验",
        "tone": [
          "active",
          "warning"
        ]
      },
      {
        "id": "environment",
        "column": 1,
        "row": 2,
        "kind": "本次启动",
        "title": "设备与运行环境"
      },
      {
        "id": "compile",
        "column": 2,
        "row": 2,
        "kind": "回退路径",
        "title": "重新编译",
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "id": "artifact",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "在线加载",
        "title": "可安装的内核运行包"
      }
    ],
    "relations": [
      {
        "from": "archive",
        "to": "gate",
        "label": "读构建记录"
      },
      {
        "from": "environment",
        "to": "gate",
        "label": "提供当前配置"
      },
      {
        "from": "gate",
        "to": "artifact",
        "label": [
          "命中后安装",
          "拒绝旧包"
        ],
        "tone": [
          "active",
          "inactive"
        ]
      },
      {
        "from": "gate",
        "to": "compile",
        "label": [
          "跳过编译",
          "回退编译"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "from": "compile",
        "to": "artifact",
        "label": [
          "无需新产物",
          "生成兼容包"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      }
    ]
  },
  {
    "cardId": "paper-zeng2026gcr",
    "name": "GCR",
    "states": [
      "完整检查点",
      "GCR 增量检查点"
    ],
    "interventionObject": "shadow",
    "outcomeObject": "buffers",
    "objects": [
      {
        "id": "driver",
        "column": 1,
        "row": 1,
        "kind": "设备运行时",
        "title": "GPU 驱动"
      },
      {
        "id": "control",
        "column": 2,
        "row": 1,
        "kind": "控制路径",
        "title": "控制状态快照"
      },
      {
        "id": "shadow",
        "column": 1,
        "row": 2,
        "kind": "主机跟踪",
        "title": "写入区间追踪",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "buffers",
        "column": 2,
        "row": 2,
        "kind": "数据路径",
        "title": "设备缓冲数据",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "restore",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "恢复入口",
        "title": "新进程的 GPU 状态"
      }
    ],
    "relations": [
      {
        "from": "driver",
        "to": "control",
        "label": "保存控制状态"
      },
      {
        "from": "shadow",
        "to": "buffers",
        "label": [
          "完整范围",
          "标出脏区间"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "control",
        "to": "restore",
        "label": "还原控制状态"
      },
      {
        "from": "buffers",
        "to": "restore",
        "label": [
          "载入完整数据",
          "基线叠加增量"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      }
    ]
  },
  {
    "cardId": "pr-vllm-67583",
    "name": "vLLM #67583",
    "states": [
      "分散在各路径",
      "草案的生命周期接口"
    ],
    "interventionObject": "hooks",
    "outcomeObject": "pool",
    "objects": [
      {
        "id": "engine",
        "column": 1,
        "row": 1,
        "kind": "启动与关闭",
        "title": "模型执行器",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "hooks",
        "column": 2,
        "row": 1,
        "kind": "模型接口",
        "title": "模型生命周期回调",
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "id": "budget",
        "column": 1,
        "row": 2,
        "kind": "容量规划",
        "title": "设备内存预算"
      },
      {
        "id": "kv",
        "column": 2,
        "row": 2,
        "kind": "设备内存",
        "title": "KV 容量规划",
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "id": "pool",
        "column": 3,
        "row": 1,
        "span": 2,
        "kind": "模型自有资源",
        "title": "图与持久状态池"
      }
    ],
    "relations": [
      {
        "from": "engine",
        "to": "hooks",
        "label": [
          "调用分散路径",
          "按序执行回调"
        ],
        "tone": [
          "inactive",
          "active"
        ]
      },
      {
        "from": "hooks",
        "to": "pool",
        "label": [
          "各自管理",
          "准备并清理"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      },
      {
        "from": "budget",
        "to": "kv",
        "label": "给出总额"
      },
      {
        "from": "pool",
        "to": "kv",
        "label": [
          "占用设备内存",
          "申报执行内存"
        ],
        "tone": [
          "neutral",
          "active"
        ]
      }
    ]
  }
];
