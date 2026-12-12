import type { WorkLayout } from './types';

export default [
  {
    "id": "paper-zheng2024sglang",
    "name": "SGLang",
    "edge": "group",
    "input": "结构化程序分支",
    "dependency": "共享前缀缓存",
    "actor": "推理调度器",
    "observer": "程序完成时间",
    "links": [
      "提交分支",
      "匹配前缀",
      "调度执行"
    ],
    "states": [
      "独立调用",
      "共享前缀与分支调度"
    ]
  },
  {
    "id": "paper-miao2024specinfer",
    "name": "SpecInfer",
    "edge": "accept",
    "input": "草稿词元树",
    "dependency": "目标模型分布",
    "actor": "树验证器",
    "observer": "已提交输出",
    "links": [
      "提供候选",
      "核验分支",
      "提交前缀"
    ],
    "states": [
      "逐词元生成",
      "树形并行验证"
    ]
  },
  {
    "id": "paper-huang2022taskflow",
    "name": "Taskflow",
    "edge": "tool",
    "input": "主机条件任务",
    "dependency": "设备子图完成事件",
    "actor": "异构任务调度器",
    "observer": "后继任务",
    "links": [
      "选择分支",
      "通知就绪",
      "释放后继"
    ],
    "states": [
      "图外手动等待",
      "依赖驱动"
    ]
  },
  {
    "id": "paper-fegade2024acrobat",
    "name": "ACRoBat",
    "edge": "group",
    "input": "动态控制流",
    "dependency": "可预测的批处理模式",
    "actor": "编译器与运行时",
    "observer": "实际执行批次",
    "links": [
      "保留分支",
      "预分析分组",
      "运行时组批"
    ],
    "states": [
      "运行时分析",
      "编译期预分析"
    ]
  },
  {
    "id": "pr-vllm-ascend-22172",
    "name": "Ascend #22172",
    "edge": "verify",
    "input": "本地草稿模型",
    "dependency": "目标验证图",
    "actor": "GLM 推测执行器",
    "observer": "接受的词元",
    "links": [
      "产生草稿",
      "验证候选",
      "交付前缀"
    ],
    "states": [
      "MTP 三步",
      "DFlash2 七步"
    ]
  },
  {
    "id": "pr-vllm-ascend-22217",
    "name": "Ascend #22217",
    "edge": "capture",
    "input": "新音频输入",
    "dependency": "外围同步与位置表",
    "actor": "音频准备路径",
    "observer": "引擎步骤",
    "links": [
      "提交音频",
      "准备位置",
      "启动编码"
    ],
    "states": [
      "同步准备",
      "移除外围同步"
    ]
  },
  {
    "id": "pr-vllm-66067",
    "name": "vLLM #66067",
    "edge": "capture",
    "input": "图预算",
    "dependency": "模型专有元数据",
    "actor": "视觉编码入口",
    "observer": "编码器输出",
    "links": [
      "选择路径",
      "装配元数据",
      "对照输出"
    ],
    "states": [
      "逐模型接入",
      "共享入口"
    ]
  },
  {
    "id": "pr-vllm-68831",
    "name": "vLLM #68831",
    "edge": "capture",
    "input": "音频卷积输出",
    "dependency": "编码器图预算",
    "actor": "编码层执行器",
    "observer": "音频请求",
    "links": [
      "传入特征",
      "匹配预算",
      "执行编码"
    ],
    "states": [
      "即时编码",
      "预算内重放"
    ]
  }
] satisfies WorkLayout[];
