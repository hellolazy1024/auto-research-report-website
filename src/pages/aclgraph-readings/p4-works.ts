import type { WorkLayout } from './types';

export default [
  {
    "id": "paper-hong2026flashoverlap",
    "name": "FlashOverlap",
    "edge": "publish",
    "input": "矩阵乘输出块",
    "dependency": "块与逻辑行的对应",
    "actor": "分组发布器",
    "observer": "集合通信",
    "links": [
      "生产分块",
      "重排行号",
      "通知就绪"
    ],
    "states": [
      "整组等待",
      "按组发布"
    ]
  },
  {
    "id": "paper-aimuyo2025flashmoe",
    "name": "FlashMoE",
    "edge": "launch",
    "input": "真实词元",
    "dependency": "设备就绪标记",
    "actor": "常驻专家任务",
    "observer": "本地专家批次",
    "links": [
      "传有效行",
      "触发任务",
      "本地补齐"
    ],
    "states": [
      "整组处理",
      "就绪驱动"
    ]
  },
  {
    "id": "paper-zhu2025megascaleinfer",
    "name": "MegaScale-Infer",
    "edge": "launch",
    "input": "注意力副本",
    "dependency": "定向传输缓冲",
    "actor": "专家微批流水",
    "observer": "解码服务",
    "links": [
      "聚合词元",
      "传递微批",
      "执行专家"
    ],
    "states": [
      "单微批往返",
      "乒乓微批"
    ]
  },
  {
    "id": "paper-zuo2025cloudmatrix384",
    "name": "CloudMatrix384",
    "edge": "publish",
    "input": "专家派发流",
    "dependency": "对等静态缓冲",
    "actor": "双流通信流水",
    "observer": "专家接收端",
    "links": [
      "写入分片",
      "发布完成",
      "启动消费"
    ],
    "states": [
      "等待派发完成",
      "非对称双流流水"
    ]
  },
  {
    "id": "pr-vllm-ascend-20242",
    "name": "Ascend #20242",
    "edge": "mask",
    "input": "图桶行",
    "dependency": "本轮有效行标记",
    "actor": "专家派发器",
    "observer": "最慢专家卡",
    "links": [
      "产生候选",
      "屏蔽填充",
      "分派词元"
    ],
    "states": [
      "全桶路由",
      "仅有效行路由"
    ]
  },
  {
    "id": "pr-vllm-ascend-22200",
    "name": "Ascend #22200",
    "edge": "join",
    "input": "真实请求批次",
    "dependency": "空闲 DP 参与方",
    "actor": "词嵌入 TP 通信组",
    "observer": "集合操作",
    "links": [
      "发起通信",
      "补齐参与者",
      "完成集合"
    ],
    "states": [
      "空闲方跳过",
      "空闲方参与"
    ]
  },
  {
    "id": "pr-vllm-66465",
    "name": "vLLM #66465",
    "edge": "wire",
    "input": "上游真实行",
    "dependency": "接收端图桶",
    "actor": "流水通信通道",
    "observer": "下游执行图",
    "links": [
      "切出真行",
      "指定本地容量",
      "装配输入"
    ],
    "states": [
      "传整块填充",
      "传真实词元"
    ]
  },
  {
    "id": "pr-vllm-66799",
    "name": "vLLM #66799",
    "edge": "mask",
    "input": "组批词元",
    "dependency": "实际行数",
    "actor": "分组专家路由",
    "observer": "专家计算量",
    "links": [
      "提供行",
      "裁剪路由",
      "派发专家"
    ],
    "states": [
      "路由整批",
      "跳过填充"
    ]
  }
] satisfies WorkLayout[];
