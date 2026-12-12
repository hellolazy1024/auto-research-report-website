import type { TopicLayout } from './types';

export default {
  "objects": {
    "request": {
      "title": "本轮请求",
      "detail": "身份、批量与顺序",
      "x": 1,
      "y": 1
    },
    "writer": {
      "title": "元数据生产者",
      "detail": "参数、长度与块表",
      "x": 3,
      "y": 1
    },
    "buffer": {
      "title": "持久缓冲",
      "detail": "槽位、地址与值",
      "x": 5,
      "y": 1
    },
    "signal": {
      "title": "完成事件",
      "detail": "本轮通知与屏障",
      "x": 1,
      "y": 3
    },
    "reader": {
      "title": "消费内核",
      "detail": "读取输入与有效行",
      "x": 3,
      "y": 3
    },
    "binding": {
      "title": "设备地址映射",
      "detail": "捕获快照与物理页",
      "x": 5,
      "y": 3
    }
  },
  "relations": {
    "range": {
      "from": "request",
      "to": "writer",
      "verb": "定范围"
    },
    "value": {
      "from": "writer",
      "to": "buffer",
      "verb": "刷新"
    },
    "binding": {
      "from": "buffer",
      "to": "binding",
      "verb": "绑定"
    },
    "consume": {
      "from": "binding",
      "to": "reader",
      "verb": "读取"
    },
    "ready": {
      "from": "signal",
      "to": "reader",
      "verb": "放行"
    }
  }
} satisfies TopicLayout;
