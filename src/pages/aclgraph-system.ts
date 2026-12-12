// Layout only. Scientific statements are projected from the calibrated JSON.
import type { TopicLayout } from './aclgraph-readings/types';
export const systemObjects = {
  "archive": {
    "title": "持久化产物",
    "detail": "权重、图模板、内核包",
    "x": 1,
    "y": 1
  },
  "build": {
    "title": "图构建器",
    "detail": "编译、捕获或重建",
    "x": 3,
    "y": 1
  },
  "graph": {
    "title": "可执行图",
    "detail": "拓扑与已绑定的节点",
    "x": 5,
    "y": 1
  },
  "checkpoint": {
    "title": "检查点",
    "detail": "控制状态与缓冲数据",
    "x": 1,
    "y": 3
  },
  "context": {
    "title": "进程运行状态",
    "detail": "内核、地址和设备数据",
    "x": 3,
    "y": 3
  },
  "service": {
    "title": "服务实例",
    "detail": "接单、执行、交付首词",
    "x": 5,
    "y": 3
  },
  "pool": {
    "title": "设备内存池",
    "detail": "分配块与可回收容量",
    "x": 1,
    "y": 5
  },
  "owners": {
    "title": "资源持有者",
    "detail": "图、库缓存、模型状态",
    "x": 3,
    "y": 5
  },
  "close": {
    "title": "引擎关闭入口",
    "detail": "等待完成、触发清理",
    "x": 5,
    "y": 5
  }
};
export const systemRelations = {
  "reuse": {
    "from": "archive",
    "to": "build",
    "verb": "读取"
  },
  "capture": {
    "from": "build",
    "to": "graph",
    "verb": "构造"
  },
  "bind": {
    "from": "context",
    "to": "build",
    "verb": "绑定"
  },
  "restore": {
    "from": "checkpoint",
    "to": "context",
    "verb": "恢复"
  },
  "dispatch": {
    "from": "graph",
    "to": "service",
    "verb": "重放"
  },
  "serve": {
    "from": "context",
    "to": "service",
    "verb": "供给"
  },
  "drain": {
    "from": "service",
    "to": "close",
    "verb": "排空"
  },
  "cleanup": {
    "from": "close",
    "to": "owners",
    "verb": "清理"
  },
  "release": {
    "from": "owners",
    "to": "pool",
    "verb": "归还"
  }
};
export default { objects: systemObjects, relations: systemRelations } satisfies TopicLayout;
