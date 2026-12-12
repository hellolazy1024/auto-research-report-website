import type { WorkLayout } from './types';

export default [
  {
    "id": "paper-zhu2025nanoflow",
    "name": "NanoFlow",
    "edge": "schedule",
    "input": "算子依赖",
    "dependency": "计算、通信与访存资源",
    "actor": "流水搜索器",
    "observer": "解码流水",
    "links": [
      "拆分微批",
      "估计干扰",
      "安排重叠"
    ],
    "states": [
      "仅拆批",
      "拆批并重叠"
    ]
  },
  {
    "id": "paper-kamath2025pod",
    "name": "POD-Attention",
    "edge": "share",
    "input": "预填充注意力",
    "dependency": "解码注意力",
    "actor": "融合内核调度器",
    "observer": "流多处理器",
    "links": [
      "提供计算任务",
      "提供访存任务",
      "分派线程块"
    ],
    "states": [
      "独立内核",
      "融合调度"
    ]
  },
  {
    "id": "paper-chen2025opara",
    "name": "Opara",
    "edge": "share",
    "input": "独立算子",
    "dependency": "资源需求估计",
    "actor": "多流图调度器",
    "observer": "图内关键路径",
    "links": [
      "识别并行",
      "选择顺序",
      "捕获计划"
    ],
    "states": [
      "顺序图",
      "交错发射"
    ]
  },
  {
    "id": "paper-zhao2023autograph",
    "name": "AutoGraph",
    "edge": "schedule",
    "input": "可替换子图",
    "dependency": "多流关键路径",
    "actor": "联合搜索器",
    "observer": "设备重放计时",
    "links": [
      "枚举候选",
      "估算代价",
      "实测纠偏"
    ],
    "states": [
      "分别优化",
      "联合搜索"
    ]
  },
  {
    "id": "pr-vllm-ascend-19716",
    "name": "Ascend #19716",
    "edge": "arrive",
    "input": "WKV 投影",
    "dependency": "专家分发",
    "actor": "完整图发射计划",
    "observer": "下游注意力",
    "links": [
      "提前发射",
      "占用资源",
      "等待投影"
    ],
    "states": [
      "顺序投影",
      "图内重叠"
    ]
  },
  {
    "id": "pr-vllm-ascend-19909",
    "name": "Ascend #19909",
    "edge": "share",
    "input": "打包任务",
    "dependency": "图桶容量",
    "actor": "并发资源分配器",
    "observer": "FlashMLA 注意力",
    "links": [
      "提交任务",
      "限定规模",
      "让出资源"
    ],
    "states": [
      "完整并行度",
      "按桶限额"
    ]
  },
  {
    "id": "pr-vllm-63483",
    "name": "vLLM #63483",
    "edge": "finish",
    "input": "两个微批",
    "dependency": "张量并行全归约",
    "actor": "执行调度器",
    "observer": "服务请求",
    "links": [
      "交替推进",
      "穿插通信",
      "完成请求"
    ],
    "states": [
      "单批推进",
      "双微批重叠"
    ]
  },
  {
    "id": "pr-vllm-66812",
    "name": "vLLM #66812",
    "edge": "capacity",
    "input": "路由与共享专家",
    "dependency": "图内工作区",
    "actor": "融合专家执行器",
    "observer": "可服务的请求",
    "links": [
      "合并计算",
      "释放空间",
      "改变吞吐"
    ],
    "states": [
      "默认 KV 预算",
      "等 KV 对照"
    ]
  }
] satisfies WorkLayout[];
