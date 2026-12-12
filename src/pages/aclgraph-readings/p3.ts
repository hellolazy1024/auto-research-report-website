import type { TopicLayout } from './types';

export default {
  "objects": {
    "chain": {
      "title": "算子依赖",
      "detail": "投影、注意力与通信",
      "x": 1,
      "y": 1
    },
    "plan": {
      "title": "执行计划",
      "detail": "拆批、融合与发射顺序",
      "x": 3,
      "y": 1
    },
    "lanes": {
      "title": "并发资源",
      "detail": "计算单元、带宽与流",
      "x": 5,
      "y": 1
    },
    "service": {
      "title": "服务窗口",
      "detail": "完成请求、首词与吞吐",
      "x": 1,
      "y": 3
    },
    "consumer": {
      "title": "下游消费者",
      "detail": "何时拿到所需数据",
      "x": 3,
      "y": 3
    },
    "budget": {
      "title": "容量预算",
      "detail": "工作区与 KV 余量",
      "x": 5,
      "y": 3
    }
  },
  "relations": {
    "schedule": {
      "from": "chain",
      "to": "plan",
      "verb": "编排"
    },
    "share": {
      "from": "plan",
      "to": "lanes",
      "verb": "发射"
    },
    "arrive": {
      "from": "plan",
      "to": "consumer",
      "verb": "交付"
    },
    "capacity": {
      "from": "lanes",
      "to": "budget",
      "verb": "占用"
    },
    "finish": {
      "from": "consumer",
      "to": "service",
      "verb": "完成"
    }
  }
} satisfies TopicLayout;
