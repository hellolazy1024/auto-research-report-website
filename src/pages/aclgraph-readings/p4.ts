import type { TopicLayout } from './types';

export default {
  "objects": {
    "route": {
      "title": "词元路由",
      "detail": "真实行与专家归属",
      "x": 1,
      "y": 1
    },
    "send": {
      "title": "发送缓冲",
      "detail": "有效行、分片与顺序",
      "x": 3,
      "y": 1
    },
    "recv": {
      "title": "接收缓冲",
      "detail": "行布局与本地图桶",
      "x": 5,
      "y": 1
    },
    "group": {
      "title": "通信参与组",
      "detail": "真实与空闲 rank",
      "x": 1,
      "y": 3
    },
    "signal": {
      "title": "完成信号",
      "detail": "可见性与通信次序",
      "x": 3,
      "y": 3
    },
    "expert": {
      "title": "本地消费者",
      "detail": "专家或下游流水段",
      "x": 5,
      "y": 3
    }
  },
  "relations": {
    "mask": {
      "from": "route",
      "to": "send",
      "verb": "筛行"
    },
    "wire": {
      "from": "send",
      "to": "recv",
      "verb": "传输"
    },
    "join": {
      "from": "group",
      "to": "signal",
      "verb": "参与"
    },
    "publish": {
      "from": "send",
      "to": "signal",
      "verb": "通知"
    },
    "launch": {
      "from": "signal",
      "to": "expert",
      "verb": "放行"
    },
    "layout": {
      "from": "recv",
      "to": "expert",
      "verb": "装配"
    }
  }
} satisfies TopicLayout;
