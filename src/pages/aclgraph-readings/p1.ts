import type { TopicLayout } from './types';

export default {
  "objects": {
    "shape": {
      "title": "请求形状",
      "detail": "输入长度与图桶",
      "x": 1,
      "y": 1
    },
    "bucket": {
      "title": "图集合",
      "detail": "捕获、命中或回退",
      "x": 3,
      "y": 1
    },
    "pool": {
      "title": "图与工作区",
      "detail": "驻留缓冲、专家槽位",
      "x": 5,
      "y": 1
    },
    "queue": {
      "title": "请求队列",
      "detail": "准入、抢占与等待",
      "x": 1,
      "y": 3
    },
    "kv": {
      "title": "KV 块池",
      "detail": "物理页与前缀共享",
      "x": 3,
      "y": 3
    },
    "budget": {
      "title": "可用 HBM",
      "detail": "权重和图驻留后的余量",
      "x": 5,
      "y": 3
    }
  },
  "relations": {
    "choose": {
      "from": "shape",
      "to": "bucket",
      "verb": "选桶"
    },
    "resident": {
      "from": "bucket",
      "to": "pool",
      "verb": "驻留"
    },
    "charge": {
      "from": "pool",
      "to": "budget",
      "verb": "占用"
    },
    "allocate": {
      "from": "budget",
      "to": "kv",
      "verb": "分配"
    },
    "admit": {
      "from": "kv",
      "to": "queue",
      "verb": "准入"
    }
  }
} satisfies TopicLayout;
