import type { TopicLayout } from './types';

export default {
  "objects": {
    "branch": {
      "title": "请求分支",
      "detail": "输入、条件与身份",
      "x": 1,
      "y": 1
    },
    "batch": {
      "title": "调度与组批",
      "detail": "共享前缀、预算和分桶",
      "x": 3,
      "y": 1
    },
    "subgraph": {
      "title": "设备子图",
      "detail": "编码、草稿或验证",
      "x": 5,
      "y": 1
    },
    "external": {
      "title": "外部执行",
      "detail": "主机条件与工具返回",
      "x": 1,
      "y": 3
    },
    "commit": {
      "title": "请求提交点",
      "detail": "接受、取消或重试",
      "x": 3,
      "y": 3
    },
    "result": {
      "title": "候选结果",
      "detail": "词元树与设备完成事件",
      "x": 5,
      "y": 3
    }
  },
  "relations": {
    "group": {
      "from": "branch",
      "to": "batch",
      "verb": "组批"
    },
    "capture": {
      "from": "batch",
      "to": "subgraph",
      "verb": "选图"
    },
    "verify": {
      "from": "subgraph",
      "to": "result",
      "verb": "验证"
    },
    "accept": {
      "from": "result",
      "to": "commit",
      "verb": "提交"
    },
    "tool": {
      "from": "external",
      "to": "commit",
      "verb": "返回"
    }
  }
} satisfies TopicLayout;
