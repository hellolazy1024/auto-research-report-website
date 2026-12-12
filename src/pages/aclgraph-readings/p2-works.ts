import type { WorkLayout } from './types';

export default [
  {
    "id": "paper-ghosh2026grace",
    "name": "GraCE",
    "edge": "value",
    "input": "当前请求参数",
    "dependency": "稳定参数槽",
    "actor": "重放内核",
    "observer": "本轮计算",
    "links": [
      "提供新值",
      "间接寻址",
      "消费参数"
    ],
    "states": [
      "固定捕获参数",
      "逐轮刷新参数"
    ]
  },
  {
    "id": "paper-yang2026polygraph",
    "name": "PolyGraph",
    "edge": "range",
    "input": "本轮形状",
    "dependency": "定址计划缓冲",
    "actor": "设备执行计划",
    "observer": "活跃任务",
    "links": [
      "生成计划",
      "发布范围",
      "跳过空任务"
    ],
    "states": [
      "逐形状建图",
      "计划驱动重放"
    ]
  },
  {
    "id": "paper-jin2026eventtensor",
    "name": "EventTensor",
    "edge": "ready",
    "input": "生产任务",
    "dependency": "显式依赖描述",
    "actor": "设备任务调度器",
    "observer": "消费任务",
    "links": [
      "发布事件",
      "编译依赖",
      "放行任务"
    ],
    "states": [
      "按阶段等待",
      "按事件调度"
    ]
  },
  {
    "id": "paper-zhang2026moonbright",
    "name": "MoonBright",
    "edge": "binding",
    "input": "虚拟地址",
    "dependency": "已有页表与缓存",
    "actor": "GPU 映射器",
    "observer": "后续访存",
    "links": [
      "提交区间",
      "判断旧映射",
      "发布页表"
    ],
    "states": [
      "旧地址复用",
      "新地址映射"
    ]
  },
  {
    "id": "pr-vllm-ascend-21191",
    "name": "Ascend #21191",
    "edge": "value",
    "input": "本轮查询边界",
    "dependency": "已有设备缓冲",
    "actor": "草稿图输入准备",
    "observer": "注意力消费者",
    "links": [
      "更新长度",
      "复用缓冲",
      "读取边界"
    ],
    "states": [
      "图内再次复制",
      "复用设备值"
    ]
  },
  {
    "id": "pr-vllm-ascend-22156",
    "name": "Ascend #22156",
    "edge": "range",
    "input": "查询边界",
    "dependency": "KV 长度与块表",
    "actor": "草稿输入构造器",
    "observer": "注意力后端",
    "links": [
      "重写边界",
      "裁齐行数",
      "提交元数据"
    ],
    "states": [
      "只改查询边界",
      "三组行数对齐"
    ]
  },
  {
    "id": "pr-vllm-52440",
    "name": "vLLM #52440",
    "edge": "binding",
    "input": "当前设备张量",
    "dependency": "捕获地址快照",
    "actor": "重放前守卫",
    "observer": "诊断结果",
    "links": [
      "收集指针",
      "比对地址",
      "报告失配"
    ],
    "states": [
      "直接重放",
      "调试守卫提案"
    ]
  },
  {
    "id": "pr-vllm-67181",
    "name": "vLLM #67181",
    "edge": "ready",
    "input": "专家输出",
    "dependency": "跨轮复用的就绪标记",
    "actor": "专家合并内核",
    "observer": "逐次执行参考",
    "links": [
      "发布结果",
      "控制放行",
      "对照输出"
    ],
    "states": [
      "沿用旧标记",
      "屏障前清零"
    ]
  }
] satisfies WorkLayout[];
