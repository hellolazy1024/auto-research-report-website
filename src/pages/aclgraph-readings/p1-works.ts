import type { WorkLayout } from './types';

export default [
  {
    "id": "paper-kwon2023vllm",
    "name": "PagedAttention",
    "edge": "admit",
    "input": "增长中的序列",
    "dependency": "空闲物理块",
    "actor": "KV 块管理器",
    "observer": "请求调度器",
    "links": [
      "申请空间",
      "提供空块",
      "决定准入"
    ],
    "states": [
      "连续预留",
      "按块分配"
    ]
  },
  {
    "id": "paper-prabhu2025vattention",
    "name": "vAttention",
    "edge": "allocate",
    "input": "连续虚拟区间",
    "dependency": "物理页池",
    "actor": "页映射器",
    "observer": "注意力内核",
    "links": [
      "指定地址",
      "供应物理页",
      "建立映射"
    ],
    "states": [
      "大物理页",
      "小物理页"
    ]
  },
  {
    "id": "paper-she2026plaserve",
    "name": "PLA-Serve",
    "edge": "choose",
    "input": "预填充长度",
    "dependency": "图桶与等待期限",
    "actor": "预填充调度器",
    "observer": "请求队列",
    "links": [
      "分流",
      "限定等待",
      "交付批次"
    ],
    "states": [
      "直接组批",
      "限时匹配图桶"
    ]
  },
  {
    "id": "paper-liu2025xllm",
    "name": "xLLM",
    "edge": "resident",
    "input": "可参数化的子图",
    "dependency": "固定地址共享池",
    "actor": "图执行器",
    "observer": "解码请求",
    "links": [
      "选择子图",
      "提供缓冲",
      "重放"
    ],
    "states": [
      "逐算子执行",
      "共享池图执行"
    ]
  },
  {
    "id": "pr-vllm-ascend-18604",
    "name": "Ascend #18604",
    "edge": "resident",
    "input": "本轮所需专家",
    "dependency": "稳定设备槽位",
    "actor": "专家装载与图选择器",
    "observer": "解码图",
    "links": [
      "指定专家",
      "限制容量",
      "匹配图"
    ],
    "states": [
      "完整驻留配置",
      "按需装载"
    ]
  },
  {
    "id": "pr-vllm-ascend-22485",
    "name": "Ascend #22485",
    "edge": "charge",
    "input": "DSpark 输入约定",
    "dependency": "自动显存预算",
    "actor": "隐藏态缓冲构造器",
    "observer": "KV 缓存",
    "links": [
      "判断消费",
      "计算余额",
      "供给缓存"
    ],
    "states": [
      "总是分配",
      "按消费分配"
    ]
  },
  {
    "id": "pr-vllm-66523",
    "name": "vLLM #66523",
    "edge": "charge",
    "input": "预热 KV 地址",
    "dependency": "设备物理页",
    "actor": "启动分配器",
    "observer": "编码器图与 KV 缓存",
    "links": [
      "保留地址",
      "归还物理页",
      "重新定容"
    ],
    "states": [
      "先定满 KV",
      "捕获后扩容"
    ]
  },
  {
    "id": "pr-vllm-68552",
    "name": "vLLM #68552",
    "edge": "choose",
    "input": "平台图能力",
    "dependency": "用户配置",
    "actor": "图桶策略接口",
    "observer": "捕获计划",
    "links": [
      "查询策略",
      "覆盖默认值",
      "生成图桶"
    ],
    "states": [
      "公共默认策略",
      "平台选择策略"
    ]
  }
] satisfies WorkLayout[];
