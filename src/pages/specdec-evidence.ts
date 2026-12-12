// Canonical cards: a work cited under several problems shares one technical summary.
export type SpecDecEvidence = {
  kind: "paper" | "pr";
  title: string;
  href: string;
  summary: string;
  problem: string;
  method: string;
  outcome: string;
  locator: string;
  status?: "已合并" | "开放" | "已关闭未合并";
  id?: string;
  venue?: string;
  authors?: string[];
  readDepth?: string;
  checkedAt?: string;
  fullTitle?: string;
  repository?: string;
  number?: number;
  mergedAt?: string;
  sourceRevision?: string;
  review?: { result: string; conditions: string; limits: string };
  sourceReview?: { date: string; level: string };
  paperDetail?: { scenario: string; impact: string; designs: { title: string; mechanism: string }[]; engineering: string };
  platform?: { label: string; basis: string };
  evidenceRefs?: { section: string; sourceUrl: string; excerpt: string; kind: "原文摘录" | "原文数据摘要" | "已有解读摘要" | "原文摘要镜像" }[];
};

export const specDecEvidence = {
  "paper:SpecDec++": {
    "kind": "paper",
    "title": "SpecDec++",
    "href": "https://arxiv.org/abs/2405.19715v3",
    "summary": "自适应候选长度与提前停止。",
    "problem": "固定候选长度对易预测与难预测前缀付出相同的草稿计算，继续预测的边际收益可能低于新增前向成本。",
    "method": "把停止草稿生成建模为马尔可夫决策过程，利用候选质量预测决定继续还是交给目标验证。",
    "outcome": "Alpaca/HumanEval/GSM8K 的估计吞吐为18.88/20.61/20.95 tok/s，固定K基线17.62/18.55/19.14 tok/s；§5.2–5.3使用回归估计的 forward time 计算吞吐。阈值依赖成本假设和训练出的接受预测头，不直接涵盖批内共享预算。",
    "locator": "arXiv v3 · §§4.2–4.4、5.1–5.3、Table 1、Appendix D.2",
    "venue": "arXiv 2024",
    "readDepth": "论文机制与实验",
    "authors": [
      "Kaixuan Huang",
      "Xudong Guo",
      "Mengdi Wang"
    ],
    "fullTitle": "SpecDec++: Boosting Speculative Decoding via Adaptive Candidate Lengths",
    "review": {
      "result": "Alpaca/HumanEval/GSM8K：18.88/20.61/20.95 tok/s，对照17.62/18.55/19.14；相对固定K +7.2%/+11.1%/+9.5%。",
      "conditions": "Llama-2-chat 7B draft/70B target，BF16；固定K从2–14调优，动态阈值从0.1–0.9调优；§5.2–5.3使用回归估计 forward time 得到吞吐。",
      "limits": "阈值最优性依赖论文成本假设；需要训练、校准接受预测头，不涵盖批内共享预算。"
    },
    "evidenceRefs": [
      {
        "section": "§4.2–4.4",
        "sourceUrl": "https://arxiv.org/html/2405.19715v3",
        "excerpt": "将候选长度选择建模为 MDP；在论文成本假设下阈值策略最优，训练 conditional acceptance prediction head 实现动态停止。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.1–5.3, Table 1",
        "sourceUrl": "https://arxiv.org/html/2405.19715v3",
        "excerpt": "Alpaca/HumanEval/GSM8K：固定 K 17.62/18.55/19.14 tok/s，SpecDec++ 18.88/20.61/20.95 tok/s；使用估计 forward cost 计算吞吐。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "单请求使用独立小模型进行逐步草稿生成。",
      "impact": "固定 K 无法同时减少被丢弃的草稿和目标调用。",
      "designs": [
        {
          "title": "接受预测头",
          "mechanism": "训练候选的条件接受概率估计"
        },
        {
          "title": "停止阈值",
          "mechanism": "累计拒绝概率越过阈值便转入验证。"
        }
      ],
      "engineering": "适用于可逐步停止的 AR 草稿；阈值需匹配草稿/目标成本，非批级预算方案。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法与实验章节"
    }
  },
  "paper:Expert Bytes / Best Draft Length": {
    "kind": "paper",
    "title": "Expert Bytes / Best Draft Length",
    "href": "https://arxiv.org/abs/2610.34440v1",
    "summary": "分离专家请求字节与实际内核带宽，推导投机收益阈值及最优长度。",
    "problem": "MoE 验证扩大 token 行数时可能访问更多不同专家；最优草稿长度不能只由接受率推导。",
    "method": "以路由记录计算专家请求字节，以独立 kernel benchmark 测有效带宽，建立整步成本 V(K)。在几何接受率 a 下，以 (1+a+…+a^K)/V(K) 选择草稿长度。",
    "outcome": "12种引擎/模型/深度配置中10种交叉点误差≤1行（事后拟合）；DeepSeek-V2-Lite CUDA 事前测时在22种接受率下最优K误差≤1，最坏吞吐损失2.9%/4.1%（深度512/4096）。 Metal 未校准非专家代价时吞吐损失最高22.5%；模型间带宽不可直接迁移，真实drafter、非几何接受和batch>1待验证。Lean只覆盖部分结果，代码/数据需向作者索取。",
    "locator": "§§1–3.1, Eqs.(5–7)；§§3.2–3.5, Eq.(8), Appendix B.3；§§4.1–4.4, Table 4, §5",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Yuzheng Lan"
    ],
    "fullTitle": "Speculative Decoding for Mixture-of-Experts Models: Expert Bytes, Kernel Bandwidth and the Best Draft Length",
    "review": {
      "result": "12种引擎/模型/深度配置中10种交叉点误差≤1行（事后拟合）；DeepSeek-V2-Lite CUDA 事前测时在22种接受率下最优K误差≤1，最坏吞吐损失2.9%/4.1%（深度512/4096）。",
      "conditions": "M4 Max Metal/MLX-LM、RTX4070 Ti SUPER llama.cpp CUDA；量化MoE、batch1，WikiText-103 trace；主实验用低开销oracle draft模拟接受率。",
      "limits": "Metal 未校准非专家代价时吞吐损失最高22.5%；模型间带宽不可直接迁移，真实drafter、非几何接受和batch>1待验证。Lean只覆盖部分结果，代码/数据需向作者索取。"
    },
    "evidenceRefs": [
      {
        "section": "§§1–3.1, Eqs.(5–7)",
        "excerpt": "去重收益取决于请求字节比与带宽比；实测 r=0.32–0.75。",
        "sourceUrl": "https://arxiv.org/pdf/2610.34440v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§§3.2–3.5, Eq.(8), Appendix B.3",
        "excerpt": "整步成本不等式、单调阶梯及误差界；相邻长度判据需附加条件。",
        "sourceUrl": "https://arxiv.org/pdf/2610.34440v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§§4.1–4.4, Table 4, §5",
        "excerpt": "事后交叉点10/12；事前CUDA 22/22，Metal非专家代价未校准时最大损失22.5%。",
        "sourceUrl": "https://arxiv.org/pdf/2610.34440v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "稀疏 MoE 的小批验证及 grouped expert kernel。",
      "impact": "额外验证行扩大专家权重访问集合，字节与带宽共同决定验证时间。",
      "designs": [
        {
          "title": "专家复用的实际价值",
          "mechanism": "同等固定成本下，去重字节比 u 必须小于有效带宽比 r 才减少时延；per-slot 的重复请求可能命中片上缓存，不能按专家数量直接估算 HBM 流量。"
        },
        {
          "title": "投机收益与最优长度",
          "mechanism": "额外整步代价 V(K)−V(0) 必须小于期望接受草稿数乘 V(0)。当 V 固定且接受为几何分布时，最优 K 随 a 单调阶梯变化；只有递增凸代价等条件下才能仅比较相邻 K。"
        },
        {
          "title": "独立标定与误差",
          "mechanism": "分离去重/逐槽 kernel 的带宽、非专家固定项和 draft/host 成本，用路由 trace 预测交叉点；推导带宽误差对速度及长度选择的影响。"
        }
      ],
      "engineering": "可作为 MoE 成本模型设计参照；Metal/CUDA/MLX 测量不可直接替代 Ascend 实测。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "arXiv v1 正文 §§1–5、Table 4、Appendices B/D/E"
    }
  },
  "paper:DSpark": {
    "kind": "paper",
    "title": "DSpark",
    "href": "https://arxiv.org/abs/2607.05147v1",
    "summary": "置信估计与半自回归草稿。",
    "problem": "块并行草稿忽略后续位置对实际前序候选的条件依赖；固定验证全块还可能浪费高并发下的 target 工作。",
    "method": "并行主干产生表示，再以轻量 Markov 顺序头条件化于实际前序 token；自适应验证结合前缀接受估计和实测成本选择预算。",
    "outcome": "DeepSeek-V4真实流量，在匹配吞吐下相对生产MTP-1，V4-Flash每用户速率+60–85%，V4-Pro +57–78%。固定全块草稿成本仍存在；Appendix A分析事后候选筛选引入的采样偏差。",
    "locator": "arXiv v1 · §§3.1–3.2、4.3.3、5.1–5.4、Algorithm 1、Figs.6–8、Appendix A",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Xin Cheng",
      "Xingkai Yu",
      "Chenze Shao",
      "Jiashi Li",
      "Yunfan Xiong",
      "Yi Qian",
      "Jiaqi Zhu",
      "Shirong Ma",
      "Xiaokang Zhang",
      "Jiasheng Ye",
      "Qinyu Chen",
      "Chengqi Deng",
      "Jiping Yu",
      "Damai Dai",
      "Zhengyan Zhang",
      "Yixuan Wei",
      "Yixuan Tan",
      "Wenkai Yang",
      "Runxin Xu",
      "Yu Wu",
      "Zhean Xu",
      "Xuanyu Wang",
      "Muyang Chen",
      "Rui Tian",
      "Xiao Bi",
      "Zhewen Hao",
      "Shaoyuan Chen",
      "Huanqi Cao",
      "Wentao Zhang",
      "Anyi Xu",
      "Huishuai Zhang",
      "Dongyan Zhao",
      "Wenfeng Liang"
    ],
    "fullTitle": "DSpark: Confidence-Scheduled Speculative Decoding with Semi-Autoregressive Generation",
    "review": {
      "result": "匹配系统吞吐下，相对生产MTP-1：V4-Flash每用户生成速率+60–85%，V4-Pro +57–78%。置信校准ECE约从3–8%降至平均1%。",
      "conditions": "DeepSeek-V4-Flash/Pro真实线上流量；§5.1草稿三层MoE、SW attention 128、最大块5；置信校准分析见§4.3.3。",
      "limits": "架构与调度联合收益；Markov顺序成本和固定全块草稿仍存在；严格SLA低利用率基线不能当作代表性加速；Appendix A说明选择偏差。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1–3.2 / Algorithm 1",
        "sourceUrl": "https://arxiv.org/html/2607.05147v1",
        "excerpt": "并行主干后接Markov头；校准条件置信度后累乘前缀生存率，用硬件step容量曲线联合决定请求预算。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3.3 / Fig.6",
        "sourceUrl": "https://arxiv.org/html/2607.05147v1",
        "excerpt": "原置信预测ECE 3–8%，校准后平均约1%；排名能力与绝对校准均影响吞吐目标。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.4 / Figs.7–8",
        "sourceUrl": "https://arxiv.org/html/2607.05147v1",
        "excerpt": "DeepSeek-V4真实流量、匹配系统吞吐：Flash 每用户生成速率+60–85%，Pro +57–78%；与生产MTP-1比较。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.4 Limitations / Appendix A",
        "sourceUrl": "https://arxiv.org/html/2607.05147v1",
        "excerpt": "固定全块草稿仍有不可回收的成本；事后依赖抽样结果的筛选可能改变有效提议分布。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "在线高并发服务使用并行块草稿。",
      "impact": "独立位置预测导致后缀接受下降；全块验证挤占批容量。",
      "designs": [
        {
          "title": "半自回归头",
          "mechanism": "并行主干先产生块表示，Markov 头以实际前一候选为条件进行精化"
        },
        {
          "title": "置信校准",
          "mechanism": "估计并校准条件接受概率，累乘为前缀生存率"
        },
        {
          "title": "全局预算",
          "mechanism": "根据当前负载和实测 step 曲线选择各请求验证长度。"
        }
      ],
      "engineering": "论文 §5 记录 DeepSeek-V4 生产部署；公开引擎的具体支持及精确采样规则需按版本核对。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "架构、调度与线上实验章节"
    }
  },
  "vllm#63421": {
    "kind": "pr",
    "title": "vLLM #63421 · Triton 化 AV 预算选择",
    "href": "https://github.com/vllm-project/vllm/pull/63421",
    "status": "已合并",
    "summary": "消除服务中的重复编译并降低选择成本。",
    "problem": "AV 预算绑定原先依赖 torch.compile 动态形状，服务中出现重复编译与较高 host/device 选择成本。",
    "method": "将全局前缀候选预算选择替换为 warmup 时 JIT 的单次 Triton kernel，使用相同 top-k 选择规则。",
    "outcome": "H200 作者报告 host 76–90→约15 μs，GPU 85–100→22–30 μs；Qwen3-4B DSpark K7 GSM8K c16 4783→6803 tok/s，与预编译方案6756近似。收益包含消除编译停顿，不能归为纯 kernel 加速。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 63421,
    "fullTitle": "[Spec Decode] Replace torch.compile'd AV draft-budget selection with a Triton kernel",
    "mergedAt": "2026-10-26T21:25:24Z",
    "sourceRevision": "d28c23065300ee5b45dc9504f28a12be222d36bf",
    "evidenceRefs": [
      {
        "section": "Claims / Validation · H200",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/63421",
        "excerpt": "host76–90→约15 μs，GPU85–100→22–30 μs；Qwen3-4B+DSpark c16的GSM8K吞吐中位数4783→6803 tok/s，预编译对照6756 tok/s；稳态TTFT/TPOT不变。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/worker/gpu/spec_decode/adaptive_verification.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/63421/files",
        "excerpt": "累积前缀生存率转为可排序整数位表示，容量外置−1；二分阈值、计数及行内并列分配在同一Triton launch完成；预算与请求数不作为编译特化维度。预热与稳定态分别对照。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 H200、CUDA；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "host 76–90→约15 μs，GPU 85–100→22–30 μs；4783→6803 tok/s，预编译方案6756 tok/s。",
      "conditions": "H200；Qwen3-4B、DSpark K7、GSM8K、c16。",
      "limits": "收益包含消除编译停顿，不等于纯 kernel 加速。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:ForeSpark": {
    "kind": "paper",
    "title": "ForeSpark",
    "href": "https://arxiv.org/abs/2611.13442v2",
    "summary": "联合草稿与验证预算。",
    "problem": "仅在草稿生成后裁剪验证候选，无法追回已支付的并行草稿成本；重载下两阶段争夺计算预算。",
    "method": "在草稿前估计每请求候选生成价值并分配草稿位置；生成后再用更充分的候选信息分配验证预算，以 joint scheduling 减少两侧无效工作。",
    "outcome": "Qwen3-14B TP8 H100，ShareGPT-Decode匹配交互速率，相对同草稿无JS最高1.37×吞吐。ShareGPT-E2E双SLO达标率90%时容量相对最强基线1.20×；温度1相对DSpark最高1.76×吞吐。极重纯decode负载AR仍有最高吞吐。",
    "locator": "arXiv v2 · §§5–6、7.1–7.5、Figs.8–9、12c",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Jaeyong Song",
      "Daniel Wang",
      "Pratyush Patel",
      "Jonny Kong",
      "Preyas Shah",
      "Shobhit Kanaujia"
    ],
    "fullTitle": "ForeSpark: Joint Draft and Verification Budget Scheduling for Parallel Speculative Decoding",
    "review": {
      "result": "Qwen3-14B ShareGPT-Decode 相对同草稿无JS最高1.37×、DSpark 1.77×吞吐（匹配交互）；E2E 90%双SLO容量相对最强基线1.20×；温度1相对DSpark最高1.76×。",
      "conditions": "vLLM 0.30.0，Qwen3-14B BF16 TP8、8×H100 96GB；K最大15，默认greedy，ShareGPT；温度1另见§7.5。",
      "limits": "高负载收益取决于实际变长执行及估计器开销；Qwen3-14B纯decode最高负载AR仍有最高吞吐；采样实验不单独证明分布等价。"
    },
    "evidenceRefs": [
      {
        "section": "§5.2–5.4 / §6",
        "sourceUrl": "https://arxiv.org/html/2611.13442v2",
        "excerpt": "用目标当前特征在生成前估计不同草稿长度，联合分配，再根据生成后的估计分配验证；TP rank0广播保证一致。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§7.1–7.2 / Fig.8",
        "sourceUrl": "https://arxiv.org/html/2611.13442v2",
        "excerpt": "Qwen3-14B, TP8 H100, greedy, K≤15: ShareGPT-Decode 匹配交互速率时，相对同草稿无JS最多1.37×、DSpark 1.77×、最强基线1.31×。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§7.2 / Fig.9",
        "sourceUrl": "https://arxiv.org/html/2611.13442v2",
        "excerpt": "ShareGPT-E2E, TTFT与TPOT同时达标率90%：Qwen3-14B相对最强基线1.20×、DSpark 1.51×请求到达容量。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§7.5 / Fig.12c",
        "sourceUrl": "https://arxiv.org/html/2611.13442v2",
        "excerpt": "Qwen3-14B ShareGPT-E2E 温度1.0，相对BW、DSpark、AR吞吐最高1.39×/1.76×/1.70×；是采样性能证据而非单独分布证明。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "并行块草稿且高负载下共享设备预算。",
      "impact": "事后裁剪验证无法追回草稿已经执行的工作。",
      "designs": [
        {
          "title": "草稿前估计",
          "mechanism": "用当前目标特征估计各长度的有效进度"
        },
        {
          "title": "联合调度",
          "mechanism": "同时决定批内草稿和验证长度"
        },
        {
          "title": "草稿后分配",
          "mechanism": "利用更完整的信息重新分配验证位置。"
        }
      ],
      "engineering": "要求草稿实际执行形状随长度变化；仅缩短验证长度无法获得同等收益。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "架构、实现与实验章节"
    }
  },
  "paper:EVICT": {
    "kind": "paper",
    "title": "EVICT",
    "href": "https://aclanthology.org/2026.findings-emnlp.380/",
    "summary": "成本感知候选验证。",
    "problem": "MoE 验证较宽候选树时会激活额外专家；最大接受长度未必对应最高有效输出率。",
    "method": "在 EAGLE 类候选树上，以前缀接受概率和预标定的验证长度—时延曲线评估收益，保留祖先闭合的候选子树再执行 target。",
    "outcome": "Qwen3-30B-A3B，SGLang batch1，六任务平均tok/s：T=0 AR144.46、EAGLE-3 176.34、EVICT202.82；T=1分别141.40、170.11、195.17。启动时长度曲线为平均代价代理，并非实际专家集合和跨rank等待模型。",
    "locator": "EMNLP Findings 2026 · §§3.2–3.3、Table 1, pp.8028–8029",
    "venue": "Findings EMNLP 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Lehan Pan",
      "Ziyang Tao",
      "Xiao Wang",
      "Zhimeng Zhao",
      "Meng Wang",
      "Yanyong Zhang"
    ],
    "fullTitle": "Making Every Verified Token Count: Adaptive Verification for MoE Speculative Decoding",
    "review": {
      "result": "六任务平均tok/s：T=0 AR144.46/EAGLE-3 176.34/EVICT202.82；T=1 AR141.40/EAGLE-3 170.11/EVICT195.17。",
      "conditions": "Qwen3-30B-A3B，A100 80GB，SGLang，主实验batch1；Alpaca、GSM8K、HumanEval、QA、MT-Bench、CNN/DM；Table 1。",
      "limits": "长度查表代表平均成本，不是逐轮专家集合或多rank等待的精确预测；批量另有实验条件。"
    },
    "evidenceRefs": [
      {
        "section": "§3.2.2–3.2.3 Eqs.(9–10), pp.8028–8029",
        "sourceUrl": "https://aclanthology.org/2026.findings-emnlp.380.pdf",
        "excerpt": "最大化候选前缀期望输出与启动时测得平均step成本之比；成本不是本轮具体专家集合的精确预测。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.3, p.8029",
        "sourceUrl": "https://aclanthology.org/2026.findings-emnlp.380.pdf",
        "excerpt": "SGLang预捕获多个目标验证宽度的CUDA Graph；将在线选择融合到draft graph。",
        "kind": "原文数据摘要"
      },
      {
        "section": "Table 1, p.8029",
        "sourceUrl": "https://aclanthology.org/2026.findings-emnlp.380.pdf",
        "excerpt": "Qwen3-30B-A3B六任务平均tok/s：T=0 AR144.46 / EAGLE-3 176.34 / EVICT202.82；T=1 AR141.40 / EAGLE-3 170.11 / EVICT195.17。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "小批、低时延的 MoE 树验证。",
      "impact": "更多节点触发更多专家，接受收益未必覆盖额外成本。",
      "designs": [
        {
          "title": "收益排序",
          "mechanism": "以节点分数累计估计候选前缀的期望有效进度"
        },
        {
          "title": "代价查表",
          "mechanism": "启动时对可用验证长度画像，选择收益/成本最大者"
        },
        {
          "title": "图执行",
          "mechanism": "预捕获不同验证长度的目标图，将在线选择融合进草稿图。"
        }
      ],
      "engineering": "论文 §3.3 为 SGLang CUDA Graph 集成；迁移需支持变长验证与相应执行图。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法与实验表"
    }
  },
  "paper:HybridSpec": {
    "kind": "paper",
    "title": "HybridSpec",
    "href": "https://arxiv.org/abs/2611.04055v1",
    "summary": "首层路由修正、GPU 条件图和并行 GDN 提交联合缩短验证。",
    "problem": "GDN+MoE 目标中，宽验证既增加专家权重访问，又需要保存或恢复递推状态，统一固定长度不一定经济。",
    "method": "按校准的前缀接受概率与目标成本选择名义验证宽度 w0，在首个 MoE router 前多执行一行，根据实际路由决定是否保留；conditional graph 选择后续宽度，GDN 用分块三角求解和紧凑因子重建接受状态。",
    "outcome": "三模型相对AR 1.88/1.83/1.75×。Qwen3.6消融：固定宽度7为1.54×、nominal-only 1.73×、默认GDN 1.74×、DFlash 1.37×；四客户端497 vs DFlash451 tok/s（+10%）。 ρ是固定trace近似，首层/后续新增专家相关性0.49–0.52；长度消融含两阶段与路由。精确算术正确性要求prefix不受后续行影响（无容量限制MoE）、point-mass规则；不是通用p/q拒绝采样证明。",
    "locator": "§3.1–3.3, Eqs.(4–6), Appendix A.2；§3.4, Appendix C.2 Propositions 1–2；§4.3 Table 3, Appendix D.2/E.7",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Haiyu Wang",
      "Sai Qian Zhang",
      "Zechun Liu",
      "Steven Li"
    ],
    "fullTitle": "HybridSpec: Throughput-Aware Speculative Decoding for Hybrid GDN-MoE Models",
    "review": {
      "result": "三模型相对AR 1.88/1.83/1.75×。Qwen3.6消融：固定宽度7为1.54×、nominal-only 1.73×、默认GDN 1.74×、DFlash 1.37×；四客户端497 vs DFlash451 tok/s（+10%）。",
      "conditions": "SGLang、单请求greedy为主，SPEED-Bench；Qwen3.6-35B-A3B A100；四客户端单一共享宽度，独立标定。",
      "limits": "ρ是固定trace近似，首层/后续新增专家相关性0.49–0.52；长度消融含两阶段与路由。精确算术正确性要求prefix不受后续行影响（无容量限制MoE）、point-mass规则；不是通用p/q拒绝采样证明。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1–3.3, Eqs.(4–6), Appendix A.2",
        "excerpt": "G−ρC、首router探测额外一行与conditional graph；rho和cost固定校准。",
        "sourceUrl": "https://arxiv.org/pdf/2611.04055v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.4, Appendix C.2 Propositions 1–2",
        "excerpt": "三角求解、接受状态重建；greedy/point-mass证明及前缀因果、无专家容量限制假设。",
        "sourceUrl": "https://arxiv.org/pdf/2611.04055v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 Table 3, Appendix D.2/E.7",
        "excerpt": "1.83× vs各消融；ReplaySSM tuned B1对照后局部仍1.16–2.42×；四客户端497/451 tok/s。",
        "sourceUrl": "https://arxiv.org/pdf/2611.04055v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "GDN 与 MoE 混合模型的投机执行。",
      "impact": "验证变宽同时增加专家访问和递推状态维护代价。",
      "designs": [
        {
          "title": "Pooled throughput 选择器",
          "mechanism": "最大化 G−ρC 而非逐轮 G/C；ρ在独立 calibration trace 上估计，推理时以校准置信度和entropy得到前缀概率，固定参数。"
        },
        {
          "title": "两阶段验证",
          "mechanism": "Stage0执行w0+1至首router（不执行专家）；新增expert数估计后续层代价，边际接受收益超过ρ乘新增代价才保留一行。Stage1复用保留hidden states，不重跑Stage0；两级conditional CUDA graph免CPU读回。"
        },
        {
          "title": "GDN与正确性",
          "mechanism": "按三角系统并行计算输出，保留z/k/g等因子，一次kernel重建各层接受状态。非终止轮提交anchor及A个草稿、输出A个草稿与新anchor；随机验证用point-mass，避免读候选路由后筛选随机q产生偏差。"
        }
      ],
      "engineering": "对应混合模型的成本和状态契约；与现有引擎的 RecoverSSM 接口需单独匹配。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "arXiv v1 正文 §§2–4、Appendices A–E（正确性、校准及批量）"
    }
  },
  "vllm#66612": {
    "kind": "pr",
    "title": "vLLM #66612 · 按实际 K 收缩 DFlash 草稿",
    "href": "https://github.com/vllm-project/vllm/pull/66612",
    "status": "开放",
    "summary": "动态 K 减少逻辑长度后，草稿不再总以最大宽度执行。",
    "problem": "Dynamic SD 将逻辑 K 减小后，DFlash/DFlash2 仍按最大 K7 运行草稿 query pass。",
    "method": "新增 opt-in narrow flag，以实际 K+1 行执行草稿，按宽度准备可用执行图。",
    "outcome": "单 H100 Qwen3-8B、MT-Bench greedy、c128：DFlash2 11331→13917 tok/s（+22.8%），最佳静态 K1 为14203；plain DFlash 接受长度1.67→1.62。额外图宽度与质量变化使该功能默认关闭。作者记录图数量53→207、捕获+2秒、显存1.49→1.50GiB；8个greedy prompts中7个逐字匹配。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 66612,
    "fullTitle": "[Spec Decode] Narrow the DFlash/DFlash2 draft block to the scheduled K under dynamic SD",
    "sourceRevision": "18ab3ccddc254ea6b197a6baa9545f0cc558d3da",
    "evidenceRefs": [
      {
        "section": "Validation · DFlash2 dynamic rows, c=128",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/66612",
        "excerpt": "dynamic: 11331 tok/s, ITL 18.49 ms, AL 1.74; dynamic + narrowing: 13917 tok/s, ITL 14.74 ms, AL 1.73; static K=1: 14203 tok/s, ITL 14.40 ms, AL 1.72.",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/worker/gpu/spec_decode/dflash/speculator.py; vllm/model_executor/models/qwen3_dflash2.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/66612/files",
        "excerpt": "按动态调度表生成实际支持的K及sample_cols，graph capture按query width区分；DFlash2 grouped-conv使用运行时block size缓冲。并非先跑完整草稿再丢尾部。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 H100、CUDA、B300；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "DFlash2 输出11331→13917 tok/s（+22.8%）；最佳静态K1为14203。plain DFlash AL 1.67→1.62；图53→207，捕获+2 s，显存1.49→1.50 GiB；greedy 7/8逐字匹配。",
      "conditions": "单H100 80GB；Qwen3-8B、MT-Bench、greedy、K最大7、c128；512输出token，prefix caching关闭。",
      "limits": "默认关闭；块内 mask 交互使宽度变化可能改变草稿；DSpark、XPress、LiLiCorr 不支持此 flag。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#68129": {
    "kind": "pr",
    "title": "vLLM #68129 · 避免验证宽度触发 prefill plan",
    "href": "https://github.com/vllm-project/vllm/pull/68129",
    "status": "已合并",
    "summary": "Step5 SWA 的均匀验证不再受四行阈值限制。",
    "problem": "Step5 PrimTS SWA 的 decode plan 原仅允许均匀 q_len≤4，MTP6 等更长验证落入 prefill plan。",
    "method": "扩大允许的均匀验证 query 长度至配置的 K+1，复用 paged decode 路径并添加回归测试。",
    "outcome": "4×GB300、TP4+EP、FP8 KV、MTP6、random 1024/512，c64 1155→1250 tok/s（+8.2%），c1 62→61。依赖 PrimTS SWA 及均匀布局，非一般 Attention 提速。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 68129,
    "fullTitle": "[Perf][Step5] Keep PrimTS SWA verify batches on the decode plan",
    "mergedAt": "2026-11-19T04:08:47Z",
    "sourceRevision": "e1d79317d4a0b869d90c3e8e7428b551dadac2ce",
    "evidenceRefs": [
      {
        "section": "Overview",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68129",
        "excerpt": "Follow-up to #62550. PrimTS SWA attention now keeps speculative verify batches on its paged decode plan for every draft length, instead of only up to four query tokens.",
        "kind": "原文摘录"
      },
      {
        "section": "Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68129",
        "excerpt": "Step5, TP4 + EP, PrimTS attention, FP8 KV, MTP `num_speculative_tokens=6`, `--block-size 64`, random 1024 in / 512 out, steady-state round. Both arms include #66951, which this configuration needs to start (see Details).",
        "kind": "原文摘录"
      },
      {
        "section": "Validation / Details",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68129",
        "excerpt": "4×GB300、TP4+EP、FP8 KV、MTP6、随机1024/512：c64 1155→1250、c16 474→491、c1 62→61 tok/s；BF16 KV不受影响，decode阈值max(4,K+1)。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/models/step5/nvidia/prims_ts.py; vllm/models/step5/nvidia/sparse_attention.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68129/files",
        "excerpt": "传入推测长度配置并扩大decode query长度上限；仅当n=requests×qlen且qlen在上限内走decode plan，不能把任意短prefill当decode。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 GB300、CUDA、H200；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "c64 1155→1250 tok/s（+8.2%）；c1 62→61。",
      "conditions": "4×GB300、TP4+EP、FP8 KV、MTP6、random 1024/512。",
      "limits": "PrimTS SWA、均匀布局；非一般 Attention 提速。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#23808": {
    "kind": "pr",
    "title": "vLLM-Ascend #23808 · MegaTree 动态节点预算",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23808",
    "status": "开放",
    "summary": "根据并发裁剪祖先闭合的候选树，并匹配图宽度。",
    "problem": "固定 MegaTree 节点预算在并发上升时仍可能让 target 验证过多候选。",
    "method": "MRV2 scheduler 根据运行请求数裁剪祖先闭合的树前缀；async 保留完整 proposal 以便下一轮增宽，均匀批匹配 ACLGraph。",
    "outcome": "提供可配置节点预算及 eager fallback；依赖 #23324，PR 测试栏尚未完成，暂无可核查性能收益。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 23808,
    "fullTitle": "[Feature][Spec Decode] Add adaptive tree node budgets on Ascend",
    "sourceRevision": "decadb414354ac2f77d5a071c56354754ed4098b",
    "evidenceRefs": [
      {
        "section": "Does this PR introduce any user-facing change?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23808",
        "excerpt": "Set tree_spec_config.budget_by_batch_size in additional_config to enable adaptive budgets. Omitting the field keeps the fixed-budget behavior.",
        "kind": "原文摘录"
      },
      {
        "section": "What this PR does / How was this patch tested?",
        "excerpt": "按running decode请求数选预算：配置32、[[4,16],[8,8]]时<4请求32节点，4–7请求16，≥8请求8；保留祖先闭合前缀，非兼容capture走eager。测试栏仍为todo。",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23808",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/core/tree_scheduler.py; vllm_ascend/attention/tree_spec.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23808/files",
        "excerpt": "按非prefill运行请求数选预算，缩短spec token列表，临时调整scheduler预算后恢复原草稿深度；只有支持的均匀width能走对应图，否则eager。堆叠diff含#23324底层树实现，不重复归因。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend MRV2 · 待验证",
      "basis": "依赖 #23324 的 DFlash2 Tree；预算控制接口已提出，PR 测试栏为 todo，未有可核查硬件结果。"
    },
    "review": {
      "result": "可配置节点预算与 eager fallback；暂无可核查性能收益。",
      "conditions": "依赖 #23324；测试栏尚未完成。",
      "limits": "不能由接口实现推断变长树的性能收益或硬件支持。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:BatchSpec": {
    "kind": "paper",
    "title": "BatchSpec",
    "href": "https://aclanthology.org/2026.findings-emnlp.498/",
    "summary": "批内不规则状态与 Hybrid 验证。",
    "problem": "矩形、右对齐批处理在各请求接受长度不同后，位置编号、mask 与 KV 可能失去同步，导致错误序列。",
    "method": "诊断连续矩形batch中不同接受长度引发位置、mask和KV错位；EQSPEC统一重对齐，EXSPEC将请求还原为独立ragged状态，优先拼接等长组，仅在无匹配时重对齐。",
    "outcome": "Table2 EQSPEC/EXSPEC对B1无SD的exact match90.8–97.3%，DSD/BSP近零；Fig5连续布局重对齐最高占38%时延，EXSPEC B8约3×吞吐。剩余差异与batch浮点/argmax一致，不能叫bit-exact；Appendix F明确paged/varlen消除矩形对齐不变量，不直接推广至vLLM/SGLang。",
    "locator": "§3.1 Eq2 / Algorithm1；§3.2 Fig4；§4 Table2/Fig5及Appendix F",
    "venue": "Findings EMNLP 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Ranran Haoran Zhang",
      "Soumik Dey",
      "Ashirbad Mishra",
      "Hansi Wu",
      "Binbin Li",
      "Rui Zhang"
    ],
    "fullTitle": "Correctness Forensics for Batch Speculative Decoding: Diagnosing the Ragged Tensor Problem",
    "review": {
      "result": "Table2 EQSPEC/EXSPEC对B1无SD的exact match90.8–97.3%，DSD/BSP近零；Fig5连续布局重对齐最高占38%时延，EXSPEC B8约3×吞吐。",
      "conditions": "A10080GB、PyTorch2.7、HF4.51.3、greedy K5，三模型族及SpecBench；Fig5归一化到各自B1。",
      "limits": "剩余差异与batch浮点/argmax一致，不能叫bit-exact；Appendix F明确paged/varlen消除矩形对齐不变量，不直接推广至vLLM/SGLang。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1 Eq2 / Algorithm1",
        "excerpt": "δ_i=L′−L−a_i，token、mask、positions、KV同时重排。",
        "sourceUrl": "https://aclanthology.org/2026.findings-emnlp.498.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.2 Fig4",
        "excerpt": "SequencePool与等长组，失败才重对齐。",
        "sourceUrl": "https://aclanthology.org/2026.findings-emnlp.498.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4 Table2/Fig5及Appendix F",
        "excerpt": "exact/partial match定位错误；重对齐最高38%，现代paged layout不受I1约束。",
        "sourceUrl": "https://aclanthology.org/2026.findings-emnlp.498.pdf",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "矩形右对齐的多请求投机批。",
      "impact": "各请求接受长度不同可能使 mask、位置编号及缓存失配。",
      "designs": [
        {
          "title": "布局不变量",
          "mechanism": "左padding与内容长度之和等于batch宽度，位置ID与有效KV对应；不同接受数要求同步重排。"
        },
        {
          "title": "EQSPEC",
          "mechanism": "L′=max(c_i+a_i)，δ_i=L′−L−a_i；重新左padding、mask、position ID、KV shift；bonus尚无KV需下一步forward。"
        },
        {
          "title": "EXSPEC",
          "mechanism": "SequencePool保存独立状态；EOS即移除，滑窗扫描等长组并拼接，fallback才unpad–append–repad。"
        }
      ],
      "engineering": "适用于存在 ragged tensor 布局问题的批实现；应以具体 cache layout 和数值一致性契约为准。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "会议全文 §§2–4及Appendix F：同步不变量、调度和数值对照"
    }
  },
  "paper:Twig": {
    "kind": "paper",
    "title": "Twig",
    "href": "https://arxiv.org/abs/2608.01651v2",
    "summary": "因子化递推状态与树形验证。",
    "problem": "Hybrid Attention 树验证中逐节点递推存在串行依赖，保存每个节点完整矩阵状态也消耗大量内存。",
    "method": "将 gated delta 递推改写为祖先掩码下的三角系统，按值通道分块并行计算，保存紧凑因子并只重建接受路径。",
    "outcome": "作者报告 tree-verify kernel 3.4–7.7×、离线解码最高 4.72× AR（不同层级）。Qwen3.5-9B 相对 FP64 参考，Twig 状态最大 NRMSE 4.42×10⁻⁷；有限精度、树深和资源占用决定适用性。",
    "locator": "arXiv v2 · §§IV-A–D、V、VI-B/VI-E/VI-F/VI-I、Table VII",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Li Wang",
      "Yi Su",
      "Xiabao Wu",
      "Chiran You",
      "Yongchao Liu",
      "Zhan Qiu",
      "Juelu Zhang",
      "Jiajun Zheng",
      "Fangxin Liu",
      "Jie Zhang",
      "Chen Tian",
      "Chengying Huan"
    ],
    "fullTitle": "Twig: Parallel and Memory-Efficient Tree Speculative Decoding for Hybrid-Attention LLMs",
    "review": {
      "result": "单层tree verify 3.4–7.7×；A100 B16 822→110 μs，GB10 B16 3420→443 μs；离线最高4.72× AR、2.03×最强tree baseline。",
      "conditions": "Qwen3.5-9B kernel对照同proposal tree与draft输出；A100/GB10，B1/B16；离线跨四模型。",
      "limits": "kernel与端到端分母不同；数值精度、树深、资源占用及状态commit决定适用性。"
    },
    "evidenceRefs": [
      {
        "section": "§IV-A–D",
        "sourceUrl": "https://arxiv.org/html/2608.01651v2",
        "excerpt": "祖先依赖改写为三角系统；value-tiled并行verify，状态以逐token因子保存，仅重建接受路径。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§VI-F Table VII",
        "sourceUrl": "https://arxiv.org/html/2608.01651v2",
        "excerpt": "Qwen3.5-9B同候选树/草稿输出：A100 B1 174→50.6 μs、B16 822→110 μs；GB10 B1 333→66.6 μs、B16 3420→443 μs。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§VI-B/VI-E",
        "sourceUrl": "https://arxiv.org/html/2608.01651v2",
        "excerpt": "离线吞吐最高4.72× SGLang AR、2.03×最强tree baseline；线上agent的指标与离线核时长分开。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "带 gated delta 递推层的 Hybrid Attention 树验证。",
      "impact": "祖先状态串行依赖与逐节点完整状态快照限制吞吐。",
      "designs": [
        {
          "title": "并行验证",
          "mechanism": "将祖先递推改写为三角系统"
        },
        {
          "title": "Value tiling",
          "mechanism": "按值通道分块，组织并行核"
        },
        {
          "title": "因子化状态",
          "mechanism": "只在接受路径上重建提交状态。"
        }
      ],
      "engineering": "论文有生产引擎集成章节；移植需复核递推数值、树 mask 与物理缓存提交接口。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法、性能与状态章节"
    }
  },
  "sglang#40001": {
    "kind": "pr",
    "title": "SGLang #40001 · PP 与 Hybrid 状态提交",
    "href": "https://github.com/sgl-project/sglang/pull/40001",
    "status": "已合并",
    "summary": "修复非末级 PP 状态未提交与 microbatch 配对错误。",
    "problem": "PP 的非末级 stage 未提交 KDA/Mamba 接受状态；PP4 的延迟接受结果还可能配错 microbatch 或被覆写 scratch。",
    "method": "各 stage 按回传接受信息提交状态，并将目标 slot 与暂存行关联到对应 microbatch，避免使用另一轮 forward metadata。",
    "outcome": "GB300、GSM8K-200、GLM-5.3-Flash PP2×TP2+MTP，0.745→0.990，AL 3.51→3.39；PP4 从崩溃到0.990。修复的是状态一致性，不是性能提升；准确率检查不等同于分布证明。",
    "locator": "PR description · Motivation / Modifications / Validation",
    "checkedAt": "2026-12-01",
    "repository": "sgl-project/sglang",
    "number": 40001,
    "fullTitle": "[Spec][PP] Fix hybrid recurrent-state commit and micro-batch pairing under PP x speculative decoding",
    "mergedAt": "2026-09-30T20:05:40Z",
    "sourceRevision": "78ca48b8908f027557591b118f49d9236a0b32b9",
    "evidenceRefs": [
      {
        "section": "Accuracy / validation",
        "excerpt": "GB300、GSM8K 200题、MTP steps3 topk1：GLM-5.3-Flash PP2×TP2准确率0.745→0.990、AL3.51→3.39；TP4 baseline 0.985/3.40；PP4×TP1 crash→0.990/3.39；非hybrid DeepSeek-V4 PP2保持0.985。",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/40001",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · python/sglang/srt/managers/scheduler_pp_mixin.py; python/sglang/kernels/ops/mamba/mamba_state_scatter_triton.py",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/40001/files",
        "excerpt": "保存前向microbatch快照并中继accept indices，非末级也提交对应状态；scatter使用显式源scratch行并校验形状，不能用重新组成的microbatch位置当稳定索引。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 GB300；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "准确率0.745→0.990，AL 3.51→3.39；PP4从崩溃到0.990。",
      "conditions": "GB300、GSM8K-200、GLM-5.3-Flash PP2×TP2+MTP。",
      "limits": "状态一致性修复，非性能提升；准确率不等于分布证明。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:ReplaySSM": {
    "kind": "paper",
    "title": "ReplaySSM",
    "href": "https://arxiv.org/abs/2610.13778v1",
    "summary": "以检查点与记录重建递推状态。",
    "problem": "每个验证位置保存完整递推矩阵会放大中间状态容量和写流量，拒绝后还需恢复接受边界。",
    "method": "保留递推 checkpoint 与近期输入记录，验证不逐位置写完整状态；提交时更新有效记录边界，刷新时只将已接受输入回放入 checkpoint。",
    "outcome": "论文摘要报告batch256四种混合模型标准解码相对tuned vLLM 1.20–1.47×，两种120B级模型投机吞吐约1.8× vLLM SpecDec；主导状态流量约减半。回放输入、刷新周期与精度契约仍需计入，不是纯回滚加速。",
    "locator": "arXiv v1 · §§3.4–5.2、7、Eq.(6)、Appendices B.3/D",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Ze-Wei Liou",
      "Harris Nover",
      "Amey Naik",
      "Andrii Skliar",
      "Igor Shovkun",
      "Ido Shahaf",
      "Tri Dao"
    ],
    "fullTitle": "ReplaySSM: Cache SSM Inputs, Not State",
    "review": {
      "result": "batch256标准解码1.20–1.47× tuned vLLM；两个120B级模型投机吞吐约1.8× vLLM SD；主导状态流量约减半。",
      "conditions": "四种Mamba-2/GDN混合模型；论文vLLM实现，§7及Appendix E。",
      "limits": "需计入输入回放、刷新周期、精度和cache生命周期；收益不是单一回滚加速。"
    },
    "evidenceRefs": [
      {
        "section": "§3.4–5.1",
        "sourceUrl": "https://arxiv.org/html/2610.13778v1",
        "excerpt": "将递推状态表示为checkpoint+近期输入，延迟刷新完整状态，接受后更新buffer边界；主导state traffic约减半。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.2 Eq.(6) / Appendix B.3",
        "sourceUrl": "https://arxiv.org/html/2610.13778v1",
        "excerpt": "output-only verifier对Mamba-2直接计算readout；GDN先解T×T三角系统，无需逐候选物化完整矩阵。",
        "kind": "原文数据摘要"
      },
      {
        "section": "Abstract / §7",
        "sourceUrl": "https://arxiv.org/html/2610.13778v1",
        "excerpt": "batch256四种混合模型标准解码1.20–1.47× tuned vLLM；两个120B级模型投机吞吐约1.8× vLLM SD。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "Mamba-2/GDN 混合模型的标准与投机解码。",
      "impact": "频繁完整状态读写使低算术强度递推受访存限制，状态回滚也昂贵。",
      "designs": [
        {
          "title": "Checkpoint 与输入记录",
          "mechanism": "延迟刷新完整状态，拒绝时移动有效输入边界"
        },
        {
          "title": "Output-only verification",
          "mechanism": "不物化未被消费的候选中间状态，直接计算 readout。"
        }
      ],
      "engineering": "论文在 vLLM 上实现 Mamba-2/GDN；其他后端须匹配回放窗口、刷新和精度契约。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法、公式与评测章节"
    }
  },
  "vllm#66595": {
    "kind": "pr",
    "title": "vLLM #66595 · 在下一次验证中回放接受 token",
    "href": "https://github.com/vllm-project/vllm/pull/66595",
    "status": "开放",
    "summary": "采样后只记录待提交计数，缓存边界和请求离开时仍完成提交。",
    "problem": "KDA RecoverSSM 每轮采样后立即 flush/commit，限制 replay 与下一次验证的组合。",
    "method": "把上一轮已接受 token 的回放放到下一次 verify；采样后只记录 pending count，缓存块完成、请求退出/抢占时先 fold。",
    "outcome": "GLM-5.3-Flash TP4 MTP5 FP32 KDA state，c128 输出吞吐+5.4%；verify+commit batch1 0.97×，batch8–128 1.03–1.13×。需遵守 APC align、请求生命周期与 checkpoint 边界。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 66595,
    "fullTitle": "[KDA][Spec Decode] RecoverSSM: replay the accepted tokens in the next verify",
    "sourceRevision": "cdced7fb9741c8eca9661c56883ea9828b90fcd3",
    "evidenceRefs": [
      {
        "section": "Validation · throughput and verify+commit",
        "excerpt": "GB200 TP4 GLM-5.3-Flash MTP5 FP32 KDA；synthetic AL3.61、random1024/1024、每行单次运行：c16 3158→3183、c128 9275→9780 tok/s；后者TPOT12.99→12.28ms。microbench batch1 0.371→0.383ms、batch8 0.785→0.695、batch128 8.864→7.950。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/66595",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/models/kimi_k3/nvidia/kda_metadata.py; vllm/models/kimi_k3/nvidia/ops/recoverssm.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/66595/files",
        "excerpt": "request slot保存pending与replay记录，下一轮verify在覆盖记录前回放已接受token；对齐、checkpoint迁移或请求离开时及时fold，避免延迟提交越过生命周期。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 GB200、CUDA；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "c128输出吞吐+5.4%；verify+commit batch1 0.97×、batch8–128 1.03–1.13×。",
      "conditions": "GLM-5.3-Flash、TP4、MTP5、FP32 KDA state。；作者吞吐对照为synthetic AL3.61、random1024/1024，每行单次运行。",
      "limits": "APC align、请求生命周期与checkpoint边界需遵守。；合成接受率测量不等于真实任务吞吐，HumanEval等结果需按原表分别解释。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#23335": {
    "kind": "pr",
    "title": "vLLM-Ascend #23335 · 异步 RecoverSSM 与 CPU 长度同步",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23335",
    "status": "开放",
    "summary": "侧流提交与图回放；同版本异步消融未证明稳定净收益。",
    "problem": "RecoverSSM 的 CPU 长度快照等待及采样后恢复工作阻塞下一阶段；多个恢复组分别发射还产生开销。",
    "method": "登记可直接消费设备长度的 backend/builder，producer/consumer 同步跳过；侧流 Plan/Compact/Commit，ready/done 与所有权 fence，兼容组共享 graph replay，启动前预算 graph 内存。",
    "outcome": "2026-11-30 A5同版本消融：capture+async / capture+sync 输出10072.487 / 10106.231 tok/s，平均TPOT15.841 / 15.817 ms；稳定子集10905.083 / 10780.194 tok/s，方向相反。单次配对实验未证明异步稳定净收益，作者建议此负载优先opt-in capture+sync。历史不同冻结源码Off/TileLang联合结果9440.956→10158.420 tok/s（+7.60%），TPOT17.032→15.712 ms，不可归因于async或CPU同步消除。测量使用clean composition直接子提交，实验cap显式64，非clean HEAD实测。PP=PCP=DCP=1；D prefix关闭，async/capture默认关闭；主线HEAD硬件CI待完成。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 23335,
    "fullTitle": "[Performance] Optimize Qwen RecoverSSM scheduling and CPU synchronization",
    "sourceRevision": "bc07b65265087a7be11ed3f8659788d955f7aca8",
    "evidenceRefs": [
      {
        "section": "Final A5 integration validation (2026-11-30)",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23335",
        "excerpt": "组合9b8d885；CPU回归1209通过/15跳过；实际NPU测量为子提交9ecfbd7（显式默认64），不是clean组合新实测。",
        "kind": "原文数据摘要"
      },
      {
        "section": "Same-version serial/parallel ablation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23335",
        "excerpt": "Capture+async / capture+sync：10072.487 / 10106.231 tok/s，15.841 / 15.817 ms mean TPOT；稳定808请求子集10905.083 / 10780.194 tok/s。作者明确指出未证明稳定净收益。",
        "kind": "原文数据摘要"
      },
      {
        "section": "Historical joint RecoverSSM benefit (different frozen source)",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23335",
        "excerpt": "历史Off/TileLang集成98240e9a9：9440.956 / 10158.420 tok/s，17.032 / 15.712 ms TPOT。不能与新消融交叉计算，亦非单独async或CPU同步优化收益。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/attention/gdn_recoverssm_execution.py; vllm_ascend/ops/triton/mamba/stage_gdn_commit.py; vllm_ascend/worker/v2/model_runner.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23335/files",
        "excerpt": "CommitJob携带独立页索引/offset；合并仅兼容输入的group，stage元数据供独立commit图复用，runner在必要边界等待；额外图显存从KV预算预留。配置限定PP=PCP=DCP=1，async仅指定Qwen4Exp MTP。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A5 · 集成验证",
      "basis": "A5 八卡 P/D 集成分支同版本 async/sync 消融；并非 clean HEAD 新实测，D prefix off，colocated APC 未覆盖。"
    },
    "review": {
      "result": "同版本 async/sync 10072.487/10106.231 tok/s，TPOT15.841/15.817 ms；稳定子集10905.083/10780.194 tok/s，未证明稳定净收益。历史联合Off/TileLang +7.60%为不同冻结源码，不是async单项。",
      "conditions": "A5 P4+D4、TP2×DP2/EP4、W4A8全48层、C192/N1000、输入16396/输出1024、MTP3、BF16 SSM；P prefix on/D prefix off；两组capture/merge均开启，唯一启动参数差异async_commit。测量子提交9ecfbd7，clean组合9b8d885。",
      "limits": "单次配对，子集与全量方向相反；长任务区间重叠非成本消除。默认开关关闭，colocated APC和更宽拓扑未覆盖，clean HEAD硬件CI仍待。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#22548": {
    "kind": "pr",
    "title": "vLLM-Ascend #22548 · TileLang RecoverSSM 算子",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/22548",
    "status": "开放",
    "summary": "A3 专用四 token verify、commit 与 PLE compact。",
    "problem": "A3 GDN 恢复的 verify、checkpoint commit 与 PLE 卷积历史 compact 在小宽度场景存在访存和执行开销。",
    "method": "TileLang 四 token verify 批量组织跨步读写及 gate preprocessing，多层 checkpoint commit、PLE compact 保留参考 FP32 递推及 BF16 舍入点。",
    "outcome": "A3 Qwen 集成版本、DP2/TP0、c62、MTP3、15 active rows：四-token verify P50 173.15→127.65 μs；12-layer checkpoint commit 1099.24→473.48 μs；单层 PLE history compact 3624.30→14.72 μs。完整 PD 吞吐从上一 TileLang 版本2440.93→2474.65 tok/s（+1.38%），仍低于禁用 RecoverSSM 的2483.85 tok/s（−0.37%）。硬件结果来自集成分支，算子时长存在重叠；compact 结果限 PLE 路径，不能外推 GDN convolution。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 22548,
    "fullTitle": "[Performance][A3] Add TileLang RecoverSSM verify, commit and PLE compact operators",
    "sourceRevision": "0c465ae0407a10b200e5d2dbb13f9650316b711e",
    "evidenceRefs": [
      {
        "section": "How was this patch tested? · end-to-end PD",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22548",
        "excerpt": "RecoverSSM disabled: 2483.85 tok/s, TPOT 19.7203 ms; previous TileLang: 2440.93, 20.4722; four-token TileLang: 2474.65, 20.0422.",
        "kind": "原文数据摘要"
      },
      {
        "section": "Per-operator performance on Ascend A3",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22548",
        "excerpt": "GDN verify 173.15→127.65 μs; 12-layer checkpoint commit 1099.24→473.48 μs; one-layer PLE compact 3624.30→14.72 μs.",
        "kind": "原文数据摘要"
      },
      {
        "section": "Per-operator performance on Ascend A3",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22548",
        "excerpt": "Kernel durations can overlap other device work; the end-to-end throughput comparison above measures the net result.",
        "kind": "原文摘录"
      },
      {
        "section": "关键实现 diff · vllm_ascend/ops/tilelang_recoverssm/dispatch.py; model_verify.py; commit.py; compact.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22548/files",
        "excerpt": "A3设备名及dtype/形状/stride检查控制opt-in dispatch；四token verify、BF16 checkpoint commit、通道连续conv compact分别走专用kernel；不满足geometry时不可假定同一收益。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A3 · 集成验证",
      "basis": "A3 Qwen 集成版本硬件算子与 PD 结果；V3.1 更新另记录 CANN 9.3.0 NPU 算子测试。"
    },
    "review": {
      "result": "verify P50 173.15→127.65 μs；checkpoint commit 1099.24→473.48 μs；PLE compact 3624.30→14.72 μs。完整PD：2440.93→2474.65 tok/s（+1.38%）；禁用RecoverSSM为2483.85 tok/s。",
      "conditions": "A3 Qwen集成（main 536f084cc + #22045 8b42aa478及PD/精度适配）；DP2/TP0、c62、15 active rows/16-row graph、MTP3、prefix caching；每组五个decode steps。",
      "limits": "集成版硬件实验；算子时长可能重叠；PLE单层compact不可外推GDN convolution。端到端吞吐仍低于RecoverSSM disabled 0.37%。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:Windowed-MTP": {
    "kind": "paper",
    "title": "Windowed-MTP",
    "href": "https://arxiv.org/abs/2607.21535v2",
    "summary": "原生 MTP 的有界历史注意力。",
    "problem": "百万 token 历史下，原生 MTP 的全上下文注意力可能比轻量 Hybrid target 的验证更昂贵。",
    "method": "草稿只读取近期窗口及 attention sink，目标仍使用完整上下文；紧凑环形 KV 进一步回收草稿侧物理存储，而不仅减少注意力读。",
    "outcome": "1M上下文，单GPU SGLang相对原生MTP的acceptance-free每轮速率为1.28–1.44×，即耗时约降低21.9–30.6%；各自最佳深度下TPOT 1.18–1.41×。ring回收总KV 7.7–11.1%，Qwen-35B单B200可容纳5→6个1M请求。滑窗已合入，ring未上游。",
    "locator": "arXiv v2 · §§4–6、Table 5、Fig.4、Appendix A",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Alagappan Valliappan"
    ],
    "fullTitle": "Windowed-MTP: Removing the Full-Context Draft-KV Tax at Million-Token Context",
    "review": {
      "result": "1M、单GPU，摘要每轮速率1.28–1.44×（约21.9–30.6%耗时降低）；各自最优深度下TPOT 1.18–1.41×；ring回收总KV 7.7–11.1%，Qwen-35B单B200容纳5→6个1M请求。",
      "conditions": "SGLang 0.5.12.post1+patch，三种GDN/Mamba2混合模型；Table 5：B1、niah_multiquery_enum、各自最佳深度。",
      "limits": "匹配接受长度才可把每轮加速等同TPOT收益；滑窗与ring分别改变读集合及实际容量；ring当前未上游。"
    },
    "evidenceRefs": [
      {
        "section": "Abstract / §4",
        "sourceUrl": "https://arxiv.org/html/2607.21535v2",
        "excerpt": "1M context下相对原生MTP的acceptance-free每轮速率比1.28–1.44×，即同口径耗时约下降21.9–30.6%；目标仍完整上下文。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6 Table 5",
        "sourceUrl": "https://arxiv.org/html/2607.21535v2",
        "excerpt": "1M、B=1，三个模型各自最佳深度：native→windowed TPOT为5.47→3.89、6.09→5.15、7.42→5.34 ms；比值1.41/1.18/1.39。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6 Fig.4 / Appendix A",
        "sourceUrl": "https://arxiv.org/html/2607.21535v2",
        "excerpt": "draft pool占总KV 7.7–11.1%；紧凑ring使Qwen-35B在单B200最优可行内存设置下由5→6个1M并发。",
        "kind": "原文数据摘要"
      },
      {
        "section": "Appendix A, Engine and flags",
        "sourceUrl": "https://arxiv.org/html/2607.21535v2",
        "excerpt": "SGLang 0.5.12.post1 (3489ce04)+patch；windowing已由#32673合入，ring buffer尚未上游。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "百万 token 历史的混合模型原生 MTP。",
      "impact": "草稿完整注意力在每步重复扫描历史，成本可接近目标。",
      "designs": [
        {
          "title": "Draft-only window",
          "mechanism": "只读近期窗口与 sink，目标仍完整验证"
        },
        {
          "title": "Compact ring",
          "mechanism": "重用草稿槽位将逻辑工作集缩减转化为物理容量。"
        }
      ],
      "engineering": "论文附录 A：滑窗已通过 SGLang #32673 合入，紧凑 ring buffer 尚未上游；该实现依赖 Triton draft backend。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法、强基线与实现附录"
    }
  },
  "paper:DLite": {
    "kind": "paper",
    "title": "DLite",
    "href": "https://arxiv.org/abs/2610.23787",
    "summary": "从目标特征构造历史无关草稿。",
    "problem": "Agent 长历史不断引入外部观测，传统草稿独立历史 KV 增长且接受率可能下降。",
    "method": "以目标模型局部上下文特征替代独立历史 KV，训练局部并行预测器与轻量顺序头；利用目标已经编码的历史信息预测。",
    "outcome": "Qwen3-4B、H800、AgentLongBench、块 7，DFlash / DSpark / DLite 接受长度 1.14 / 1.84 / 2.51，相对 AR 0.95× / 1.45× / 2.07×（Table 3）。结构和训练同时变化；同训练条件的无历史、128/512 窗口对照更适合归因历史接口。",
    "locator": "Table 3",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Jiaming Xu",
      "Hanzhen Wang",
      "Tianlang Zhao",
      "Jiewen Xiao",
      "Chengze Yuan",
      "Jiayi Pan",
      "Yongkang Zhou",
      "Jiancai Ye",
      "Yu Wang",
      "Guohao Dai"
    ],
    "fullTitle": "DLite: History-free Speculative Decoding for Agentic AI",
    "review": {
      "result": "DFlash / DSpark / DLite 接受长度 1.14 / 1.84 / 2.51，相对 AR 0.95× / 1.45× / 2.07×（Table 3）。",
      "conditions": "Qwen3-4B、H800、AgentLongBench、块7。",
      "limits": "结构与训练同时变化；同训练条件的无历史、128/512窗口对照更适合归因历史接口。"
    },
    "evidenceRefs": [
      {
        "section": "Table 3 · AgentLongBench, Qwen3-4B",
        "sourceUrl": "https://arxiv.org/html/2610.23787v1",
        "excerpt": "在块长 7、H800 下，DFlash / DSpark / DLite 的接受长度分别为 1.14 / 1.84 / 2.51，相对 AR 加速为 0.95× / 1.45× / 2.07×。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "Agent 多轮交互累积长历史。",
      "impact": "独立草稿历史缓存及注意力访问增加，预测收益下降。",
      "designs": [
        {
          "title": "目标特征接口",
          "mechanism": "利用目标已编码的历史替代独立草稿 KV"
        },
        {
          "title": "局部草稿",
          "mechanism": "并行预测配合轻量顺序头。"
        }
      ],
      "engineering": "需要匹配目标特征与训练草稿；不能将独立缓存消除推广到任意 drafter。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法与实验表"
    }
  },
  "paper:AgentSpec": {
    "kind": "paper",
    "title": "AgentSpec",
    "href": "https://aclanthology.org/2026.emnlp-main.585/",
    "summary": "面向 Agent 批处理的结构隔离草稿与动态预算。",
    "problem": "多 Agent 批推理中轨迹片段之间的重复性不同，跨语义段匹配及统一草稿长度可能造成大量无效候选。",
    "method": "利用agent语义块隔离历史候选检索，基于同块、同query续写前缀一致程度分配动态batch草稿长度。",
    "outcome": "§5.7 Table6两模块分别有效且组合最好，结构隔离贡献更大；Table2相对强基线最高+104% goodput，部分传统SD低于AR。依赖可识别语义边界、重复历史与query关联；不能外推普通聊天。前缀保底可能影响严格预算，需实测。",
    "locator": "§4.1 Algorithm1；§4.2 Eqs1–3；§5.7 Table6",
    "venue": "EMNLP 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Xin Wang",
      "Ziming Miao",
      "Yi Zhu",
      "Hui Shen",
      "Zhongwei Wan",
      "Fan Yang",
      "Mi Zhang"
    ],
    "fullTitle": "AgentSpec: Speculative Decoding for Batch Inference of LLM Agents",
    "review": {
      "result": "§5.7 Table6两模块分别有效且组合最好，结构隔离贡献更大；Table2相对强基线最高+104% goodput，部分传统SD低于AR。",
      "conditions": "四个模型族、五类agent workload、vLLM一致服务配置；goodput按论文tokens/s口径。",
      "limits": "依赖可识别语义边界、重复历史与query关联；不能外推普通聊天。前缀保底可能影响严格预算，需实测。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1 Algorithm1",
        "excerpt": "PDA跟踪块，块隔离cache与检索。",
        "sourceUrl": "https://aclanthology.org/2026.emnlp-main.585.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.2 Eqs1–3",
        "excerpt": "冗余分数、低支持惩罚、按请求动态长度。",
        "sourceUrl": "https://aclanthology.org/2026.emnlp-main.585.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.7 Table6",
        "excerpt": "结构隔离与预算分配消融，前者贡献较大。",
        "sourceUrl": "https://aclanthology.org/2026.emnlp-main.585.pdf",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "多 Agent 的批推理，工作流片段具有异质重复性。",
      "impact": "跨片段检索与统一长度使候选预算浪费。",
      "designs": [
        {
          "title": "结构隔离",
          "mechanism": "应用提供start/end tags；缓存token→string映射及服务端增量PDA，按application/query识别语义块，块内检索。"
        },
        {
          "title": "冗余评分",
          "mechanism": "g=(c/n)p(n)，p(n)=g_min+(1−g_min)(1−e^(1−n))；n个候选中c个同意高频前缀，低support降权。"
        },
        {
          "title": "预算分配",
          "mechanism": "B_t=floor(α/bz)，按g_i/Σg分配，并以最可信前缀长度作为下限；不能把近似预算说成严格hard cap。"
        }
      ],
      "engineering": "适合可识别工作流片段且存在重复的应用；普通对话与低重复任务需独立评价。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "会议全文 §§4–5.7、Algorithms1–2、消融"
    }
  },
  "paper:AsymSpec": {
    "kind": "paper",
    "title": "AsymSpec",
    "href": "https://aclanthology.org/2026.emnlp-main.2311/",
    "summary": "上下文不对称推测解码。",
    "problem": "Agent 历史长且持续变化，较大验证模型的完整上下文访问昂贵。",
    "method": "小drafter分别读取full/comp上下文并产生logits a,b；大verifier仅看comp产生t。以同模型差δ=a−b修正信息丢失，CDA门控决定接受候选或输出融合argmax。",
    "outcome": "Table1 K2 text capability汇总1.45× Ceiling吞吐、0.23× compute；Table6 LongBench Floor45.0，CDA52.8，raw aug56.9，SCD-style48.0，本法59.7，Ceiling65.5。原文明确不保持严格target分布；FLOPs不是实际设备时延，需承担双drafter KV与压缩代价。不能与无损SD同一质量契约。",
    "locator": "§3 Fig1/Eqs1–4；§4 Table1；§6 Table6",
    "venue": "EMNLP 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Sheng Liang",
      "Yongyue Zhang",
      "Nathanael Brian",
      "Hang Lv",
      "Hao Wang",
      "Chen Zhang",
      "Yong Liu"
    ],
    "fullTitle": "AsymSpec: Context-Asymmetric Speculative Decoding for Agentic LLMs",
    "review": {
      "result": "Table1 K2 text capability汇总1.45× Ceiling吞吐、0.23× compute；Table6 LongBench Floor45.0，CDA52.8，raw aug56.9，SCD-style48.0，本法59.7，Ceiling65.5。",
      "conditions": "压缩verifier与full-context Ceiling对比，LongBench消融4B drafter/K2/γ0.5；GAIA等独立协议。",
      "limits": "原文明确不保持严格target分布；FLOPs不是实际设备时延，需承担双drafter KV与压缩代价。不能与无损SD同一质量契约。"
    },
    "evidenceRefs": [
      {
        "section": "§3 Fig1/Eqs1–4",
        "excerpt": "full与comp小模型差值、JSD gate及融合argmax。",
        "sourceUrl": "https://aclanthology.org/2026.emnlp-main.2311.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4 Table1",
        "excerpt": "压缩协议、1.45×吞吐/0.23×compute。",
        "sourceUrl": "https://aclanthology.org/2026.emnlp-main.2311.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6 Table6",
        "excerpt": "同模型差值的增量及不完全恢复。",
        "sourceUrl": "https://aclanthology.org/2026.emnlp-main.2311.pdf",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "Agent 长历史中目标模型的全上下文验证。",
      "impact": "目标历史访问成本高，直接裁剪可能损失任务能力。",
      "designs": [
        {
          "title": "非对称状态",
          "mechanism": "full drafter与base drafter共享权重但KV分离；target不持有完整输入。"
        },
        {
          "title": "CDA",
          "mechanism": "以JSD调节γeff=γ exp(−D)，范围γ/2到γ；若softmax(t)[d_i]>γeff softmax(b)[d_i]则接纳。"
        },
        {
          "title": "δ融合",
          "mechanism": "首拒绝输出argmax(t+β(a−b))；这是有损steering，不是严格随机RS。跨模态依赖词表对齐。"
        }
      ],
      "engineering": "工程上是质量—效率折中；不能作为原完整目标的无损推测替代。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "会议全文 §§3–6、Eqs1–4及Table6"
    }
  },
  "paper:REST": {
    "kind": "paper",
    "title": "REST",
    "href": "https://aclanthology.org/2024.naacl-long.88/",
    "summary": "从文本匹配与检索生成草稿。",
    "problem": "额外神经草稿的前向及权重驻留可能抵消推测收益，而代码和文本存在可检索的重复延续。",
    "method": "以预构建context-continuation datastore替代小模型；最长suffix exact match检索续写，按Trie前缀频率选择固定节点预算，树attention共享前缀。",
    "outcome": "Table2 CodeLlama7B HumanEval greedy baseline27.89ms/token，0.9GB datastore15.28ms/1.83×，4.4GB13.98ms/1.99×，检索成本0.2→0.5ms。领域相关；更大datastore同时增加检索开销。单batch结果不能证明高并发吞吐；候选树与合法target采样应区分。",
    "locator": "§3 Algorithm1；§3 Algorithm2；§5 Table2",
    "venue": "NAACL 2024",
    "readDepth": "论文机制与实验",
    "authors": [
      "Zhenyu He",
      "Zexuan Zhong",
      "Tianle Cai",
      "Jason D. Lee",
      "Di He"
    ],
    "fullTitle": "REST: Retrieval-Based Speculative Decoding",
    "review": {
      "result": "Table2 CodeLlama7B HumanEval greedy baseline27.89ms/token，0.9GB datastore15.28ms/1.83×，4.4GB13.98ms/1.99×，检索成本0.2→0.5ms。",
      "conditions": "7B/13B单batch，代码与MT-Bench，分别greedy/nucleus；原文Table1与消融配置不同。",
      "limits": "领域相关；更大datastore同时增加检索开销。单batch结果不能证明高并发吞吐；候选树与合法target采样应区分。"
    },
    "evidenceRefs": [
      {
        "section": "§3 Algorithm1",
        "excerpt": "最长suffix exact match及suffix array。",
        "sourceUrl": "https://aclanthology.org/2024.naacl-long.88.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3 Algorithm2",
        "excerpt": "频次加权Trie、固定节点预算与共享前缀。",
        "sourceUrl": "https://aclanthology.org/2024.naacl-long.88.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5 Table2",
        "excerpt": "datastore大小、检索时间和token时延的联合变化。",
        "sourceUrl": "https://aclanthology.org/2024.naacl-long.88.pdf",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "代码及具有可检索重复片段的生成任务。",
      "impact": "额外草稿模型权重与串行前向可能抵消加速。",
      "designs": [
        {
          "title": "检索",
          "mechanism": "suffix array从最长16-token suffix逐步缩短至匹配，无dense retrieval forward。"
        },
        {
          "title": "树构造",
          "mechanism": "续写prefix插入Trie并累计频次；按权重保留c个高频节点，BFS编码伪序列，用拓扑mask验证。"
        },
        {
          "title": "代价",
          "mechanism": "检索+Trie成本与datastore规模、领域匹配相关；不需要训练draft，但不意味着无额外存储。"
        }
      ],
      "engineering": "适合重复性高且检索开销可控的场景；需计入索引空间与查询成本。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "会议全文 §§3–5、Algorithms1–2与datastore消融"
    }
  },
  "paper:MagicDec": {
    "kind": "paper",
    "title": "MagicDec",
    "href": "https://proceedings.iclr.cc/paper_files/paper/2025/hash/13f972adf12bdf886583d48cd528002f-Abstract-Conference.html",
    "summary": "使用低成本草稿 KV 支撑长上下文推测。",
    "problem": "长上下文下目标 KV 读取昂贵，但独立草稿若也反复访问完整历史，推测开销会随之增长。",
    "method": "将加速比拆成预期进度Ω与draft/verify相对成本；通过固定容量StreamingLLM草稿KV使草稿历史读不随上下文增长，长序列时target读KV主导，验证成本相对增加较少。",
    "outcome": "Llama2-7B-32K+TinyLlama1.1B B128：S1024 0.94×，S4000 1.32×，S8000 1.60×；S8000 B32为1.27×，支持长上下文高batch收益。短序列同配置可能负收益；稀疏草稿降低成本但可能损失接受率，收益依赖模型、KV dtype与kernel。",
    "locator": "§3 Eq.3 / Figs2–4；§4–5.2；§5.3 Table",
    "venue": "ICLR 2025",
    "readDepth": "论文机制与实验",
    "authors": [
      "Ranajoy Sadhukhan",
      "Jian Chen",
      "Zhuoming Chen",
      "Vashisth Tiwari",
      "Ruihang Lai",
      "Jinyuan Shi",
      "Ian En-Hsu Yen",
      "Avner May",
      "Tianqi Chen",
      "Beidi Chen"
    ],
    "fullTitle": "MagicDec: Breaking the Latency-Throughput Tradeoff for Long Context Generation with Speculative Decoding",
    "review": {
      "result": "Llama2-7B-32K+TinyLlama1.1B B128：S1024 0.94×，S4000 1.32×，S8000 1.60×；S8000 B32为1.27×，支持长上下文高batch收益。",
      "conditions": "预印本v3，8 A100 TP8；Table分解T_D、T_V、Ω与AR时延，StreamingLLM预算256/512及不同γ单列。",
      "limits": "短序列同配置可能负收益；稀疏草稿降低成本但可能损失接受率，收益依赖模型、KV dtype与kernel。"
    },
    "evidenceRefs": [
      {
        "section": "§3 Eq.3 / Figs2–4",
        "excerpt": "随B/S变化的draft和verify归一化成本及预期进度。",
        "sourceUrl": "https://arxiv.org/html/2408.11049v3",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4–5.2",
        "excerpt": "固定draft KV、self/standalone GQA及专门attention实现。",
        "sourceUrl": "https://arxiv.org/html/2408.11049v3",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.3 Table",
        "excerpt": "B128、S1k/8k分别0.94/1.60×，实际成本分项。",
        "sourceUrl": "https://arxiv.org/html/2408.11049v3",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "长上下文、大批服务中的草稿与目标 KV 访问。",
      "impact": "完整草稿 KV 随历史增长，可能抵消额外有效输出。",
      "designs": [
        {
          "title": "拐点模型",
          "mechanism": "speedup=Ω/(γ T_D/T_T+T_V(γ)/T_T)；B,S影响draft/target算存瓶颈。"
        },
        {
          "title": "草稿KV固定",
          "mechanism": "self-speculation或独立GQA drafter保留sink与recent tokens；target完整KV验证不变。"
        },
        {
          "title": "GQA执行",
          "mechanism": "按head展开query、插入零K/V并修正LSE以适配优化attention路径；成本拐点依赖实际kernel。"
        }
      ],
      "engineering": "可用于选择长上下文草稿策略；设备和目标后端不同需重新确定成本曲线。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v3 §§3–5，成本分析、稀疏draft KV与长上下文实测"
    }
  },
  "paper:LongSpec": {
    "kind": "paper",
    "title": "LongSpec",
    "href": "https://aclanthology.org/2026.acl-long.83/",
    "summary": "有界草稿 KV 与位置/验证处理。",
    "problem": "长历史下额外草稿自注意力缓存与候选共享历史验证增加内存访问。",
    "method": "单层草稿复用target特征并限制草稿KV，anchor-offset位置训练模拟长上下文位置分布，target验证将共享历史Flash-Decoding与小规模树mask attention精确合并。",
    "outcome": "Fig5单轮target attention由HF实现49.92ms降至12.54ms，draft与target FFN近似；Fig4 anchor-offset训练达到同loss快3.93×。attention消融的分母是HF实现，不能当作相对最新FA kernel端到端提升；位置训练近似及窗口适用性仍由acceptance决定。",
    "locator": "§3.1–3.2；§3.3 / Appendix A；§4.3 Figs4–5",
    "venue": "ACL 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Penghui Yang",
      "Cunxiao Du",
      "Fengzhuo Zhang",
      "Haonan Wang",
      "Tianyu Pang",
      "Chao Du",
      "Bo An"
    ],
    "fullTitle": "LongSpec: Long-Context Lossless Speculative Decoding with Efficient Drafting and Verification",
    "review": {
      "result": "Fig5单轮target attention由HF实现49.92ms降至12.54ms，draft与target FFN近似；Fig4 anchor-offset训练达到同loss快3.93×。",
      "conditions": "arXiv预印本v1而非会议最终版；长上下文任务及QwQ-32B长输出实验。",
      "limits": "attention消融的分母是HF实现，不能当作相对最新FA kernel端到端提升；位置训练近似及窗口适用性仍由acceptance决定。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1–3.2",
        "excerpt": "轻量draft与anchor-offset、模拟推测可见性。",
        "sourceUrl": "https://arxiv.org/html/2502.17421v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.3 / Appendix A",
        "excerpt": "拆分历史与树attention并聚合归一化，保持mask正确性。",
        "sourceUrl": "https://arxiv.org/html/2502.17421v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 Figs4–5",
        "excerpt": "同loss训练3.93×；attention49.92→12.54ms。",
        "sourceUrl": "https://arxiv.org/html/2502.17421v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "长历史和长输出任务。",
      "impact": "草稿缓存、位置分布失配及树验证共享历史访问均增加成本。",
      "designs": [
        {
          "title": "常数草稿KV",
          "mechanism": "单Transformer block，以target历史信息支撑预测，限制自身草稿窗口；与长历史独立drafter区分。"
        },
        {
          "title": "位置训练",
          "mechanism": "anchor-offset近似长上下文相对位置，训练中模拟推测位置可见性，用短训练数据适配长推理。"
        },
        {
          "title": "Hybrid Tree Attention",
          "mechanism": "历史prefix与树候选分别计算attention，用各自logsumexp进行归一化合并，不对整段长历史构造密集树mask。"
        }
      ],
      "engineering": "需要对应草稿训练、位置编码和验证 kernel；三个机制的贡献需分离。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3–4（轻量草稿、位置训练及attention消融）"
    }
  },
  "vllm#63245": {
    "kind": "pr",
    "title": "vLLM #63245 · EAGLE-3 draft-only context window",
    "href": "https://github.com/vllm-project/vllm/pull/63245",
    "status": "开放",
    "summary": "目标保留完整上下文，草稿注意力只看最后 N 个 token。",
    "problem": "EAGLE-3 在长上下文中候选接受长度可能大幅下降，完整草稿历史还增加注意力开销。",
    "method": "增加 draft_context_window，只限制草稿 attention 范围；按 window 拆分 attention group，保留完整 target 上下文和现有 KV 规格。",
    "outcome": "单 A40、Llama-3.1-8B、K3 greedy batch1、每长度6 prompts：32K AL1.06→2.14、16→34 tok/s（window2048）。未默认开启，草稿 KV 仍是 full spec，不能声称等比例节省显存。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 63245,
    "fullTitle": "[Spec Decode] Add draft_context_window for EAGLE-3 drafters",
    "sourceRevision": "b954f968ae909c82b8a4d237fd2b112a0ec63dec",
    "evidenceRefs": [
      {
        "section": "Overview",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/63245",
        "excerpt": "Adds `draft_context_window` for EAGLE-3: the drafter attends to its last N tokens, with no checkpoint edit. Same field name as #61261 (DFlash, DSpark). Supersedes #53827.",
        "kind": "原文摘录"
      },
      {
        "section": "Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/63245",
        "excerpt": "Llama-3.1-8B-Instruct with nebius/EAGLE3-Llama-3.1-8B-Instruct, K=3, greedy, batch 1, one A40, 6 prompts per length.",
        "kind": "原文摘录"
      },
      {
        "section": "Validation · acceptance length by context",
        "excerpt": "A40、Llama-3.1-8B-Instruct EAGLE3 K3 greedy B1：8K/16K/32K原AL1.68/1.05/1.06，window2048后2.12/2.18/2.14；32K 16→34 tok/s。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/63245",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/config/speculative.py; vllm/model_executor/models/llama_eagle3.py; vllm/v1/worker/gpu/spec_decode/utils.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/63245/files",
        "excerpt": "仅EAGLE3非parallel drafting启用窗口；设置draft层sliding_attention并检查每层实际window。attention路径保留full KV的条件与减少读取区分，不能直接当KV容量缩减。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 A40；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "32K AL1.06→2.14、16→34 tok/s（window2048）。",
      "conditions": "单A40、Llama-3.1-8B、K3 greedy、batch1、每长度6 prompts。",
      "limits": "未默认开启；草稿KV仍是full spec，不能推断等比例省显存。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#64109": {
    "kind": "pr",
    "title": "vLLM #64109 · DFlash/DSpark 草稿 KV 仅保留必要尾部",
    "href": "https://github.com/vllm-project/vllm/pull/64109",
    "status": "已合并",
    "summary": "按实际消费窗口和 in-flight margin 分配块。",
    "problem": "DFlash/DSpark 草稿的 SWA KV 只在目标尾部使用，但通用 sliding-window manager 为整个 prefill chunk 预留块。",
    "method": "DFlashSlidingWindowManager 按窗口加 in-flight margin 计算尾部块需求及 admission reservation；prefix hit 只要求随后真正消费的草稿块。",
    "outcome": "GB300、Qwen3.8-27B BF16 DSpark K7、window2048，旧实现版本测 KV capacity 1256723→1390712（+10.7%）。24GiB cap 下实测吞吐、抢占、命中率无显著变化；分组/页填充不变，后续 rebase 未重跑 GPU。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 64109,
    "fullTitle": "[Core][Spec Decode] Back only the tail of DFlash/DSpark sliding-window drafter KV",
    "mergedAt": "2026-11-17T18:08:51Z",
    "sourceRevision": "af5bac91c21b9f5daf0afc3ada99e2c590ac597c",
    "evidenceRefs": [
      {
        "section": "Purpose",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/64109",
        "excerpt": "A DFlash or DSpark drafter's sliding-window layers are managed by the plain `SlidingWindowManager`, like a target SWA layer:",
        "kind": "原文摘录"
      },
      {
        "section": "Changes",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/64109",
        "excerpt": "Since #61452, allocation policy lives on the KV cache manager as a frozen `Params` dataclass, and a layer returns `Manager.layer_config(spec, **params)`. This PR follows that design.",
        "kind": "原文摘录"
      },
      {
        "section": "Test Plan",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/64109",
        "excerpt": "pytest tests/v1/core/test_single_type_kv_cache_manager.py -k dflash",
        "kind": "原文摘录"
      },
      {
        "section": "Test Result · GPU A/B on rack4",
        "excerpt": "GB300旧版，每组3次：0.9 util KV token 1256723→1390712；24GiB固定cap为164602→182151，均+10.7%；固定cap probe峰值11请求、prefix hit 0.4535不变、吞吐/抢占无显著变化；最新registry修改CPU 1351通过，未重跑GPU。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/64109",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/core/single_type_kv_cache_manager.py; vllm/v1/core/kv_cache_coordinator.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/64109/files",
        "excerpt": "新增DFlashSlidingWindowManager及leading unbacked block计算，以null block表示无需物理背书的历史位置；按主模型已计算/请求长度保守推断可达范围，并计入in-flight/lookahead，低估只多分配，高估可能误跳读取。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 GB300；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "KV capacity 1256723→1390712（+10.7%）；24GiB cap下吞吐、抢占、命中率无显著变化。",
      "conditions": "GB300、Qwen3.8-27B BF16 DSpark K7、window2048；旧实现版本。",
      "limits": "分组/页填充不变；后续rebase未重跑GPU。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#61589": {
    "kind": "pr",
    "title": "vLLM #61589 · Lookahead block hash",
    "href": "https://github.com/vllm-project/vllm/pull/61589",
    "status": "已合并",
    "summary": "缓存身份包含下一个 token，避免 EAGLE/MTP 命中时丢弃最后一块。",
    "problem": "EAGLE/EAGLE3/MTP 的块末草稿 KV 依赖下一 token，旧 prefix hit 必须丢弃最后匹配块以免错复用。",
    "method": "将 lookahead token 纳入 block hash 和 KV event，仅在匹配时复用草稿 KV；多模块 MTP 根据模块数处理 lookahead。",
    "outcome": "Qwen3.5-2B MTP1重复1367-token prompt：命中544→1088，与无spec一致。单GB200 Qwen3.6-27B MTP4 prefix_repetition命中率72.7→85.0%，请求吞吐9.09→12.43 req/s，mean TTFT404→318ms；GSM8K0.4359不变。1256 CPU测试通过。仅本地APC；hash格式扩展存在CPU代价。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 61589,
    "fullTitle": "[Core][Spec Decode] Lookahead block hashes for EAGLE prefix caching",
    "mergedAt": "2026-10-26T06:26:45Z",
    "sourceRevision": "9cc08bfe366e8ad3ac9fe7d53a64dd3847041a38",
    "evidenceRefs": [
      {
        "section": "Validation · local prefix cache",
        "excerpt": "Qwen3.5-2B+MTP1, unit544, 1367-token prompt重复两次：无spec 1088，旧MTP 544，lookahead 1088。另一个GB200 Qwen3.6-27B MTP4 prefix_repetition：命中率72.7→85.0%，9.09→12.43 req/s，mean TTFT404→318ms，GSM8K0.4359不变。1256 CPU测试通过；哈希有成本。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/61589",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/core/kv_cache_utils.py; vllm/v1/core/sched/scheduler.py; vllm/model_executor/layers/mamba/checkpoint.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/61589/files",
        "excerpt": "hash extra keys加入lookahead token及相关多模态键；hash未完整的尾block不缓存；启用时取消eagle block drop并同步checkpoint边界，KV transfer配置禁用该路径。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 GB200；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "重复prompt命中544→1088；独立Qwen3.6-27B prefix_repetition命中率72.7→85.0%，请求吞吐9.09→12.43 req/s，mean TTFT404→318ms；1256 CPU测试通过。",
      "conditions": "单GB200；命中边界Qwen3.5-2B MTP1/unit544/1367-token prompt；吞吐Qwen3.6-27B MTP4 prefix_repetition。",
      "limits": "仅本地APC，connector仍用旧格式；哈希成本随block size/文本及多模态变化，不能把命中收益当作纯decode收益。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#62769": {
    "kind": "pr",
    "title": "vLLM #62769 · 统一 TP rank 的自适应验证决策",
    "href": "https://github.com/vllm-project/vllm/pull/62769",
    "status": "已合并",
    "summary": "由 rank0 广播预算与逐请求容量。",
    "problem": "DSpark AV 的 host budget 与 device capacities 若来自不同 TP rank 的局部置信度，可能产生不一致 token 布局及 collective hang。",
    "method": "rank0 先广播总 draft budget，裁剪步再广播逐请求 capacities，然后统一构造 cu_num_logits/query_start_loc。",
    "outcome": "真实TP2/4测试验证budget与各请求边界一致。31通过/7跳过，真实rank测试10/10。作者ROCm serving对照c1/c16/c64吞吐变化+0.9/+0.1/−0.1%；trimmed step无重叠时最坏额外约64–68μs。修复正确性，未证明稳定加速。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 62769,
    "fullTitle": "[Bugfix][Spec Decode] Synchronize adaptive DSpark decisions across TP ranks",
    "mergedAt": "2026-11-11T01:58:43Z",
    "sourceRevision": "bfb1abb204e9b19526ee499da198913bb399dadf",
    "evidenceRefs": [
      {
        "section": "Test Plan",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62769",
        "excerpt": "- `pytest tests/v1/spec_decode/test_adaptive_verification.py`, plus `mypy` / `ruff` via the pre-commit pins.",
        "kind": "原文摘录"
      },
      {
        "section": "Test Result · TP layout and serving",
        "excerpt": "真实TP2/4 gloo测试涵盖预算tie、等总量不同请求边界和64随机step；真实rank测试10/10，31 passed/7 skipped。ROCm实验c1/c16/c64输出+0.9/+0.1/−0.1%，约64–68μs为trimmed step无重叠最坏额外成本。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62769",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/worker/gpu/spec_decode/adaptive_verification.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62769/files",
        "excerpt": "TP rank0广播host draft_budget与device capacities，避免同一逻辑batch的rank选择不同宽度；collective成本纳入验证，并非提高接受率。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "ROCm · Ascend 待核验",
      "basis": "真实 TP 布局测试与 ROCM_ATTN serving 结果；具体 Ascend 后端及通信代价需另行确认。"
    },
    "review": {
      "result": "多rank测试10/10；31 passed/7 skipped。c1/c16/c64输出变化+0.9/+0.1/−0.1%；trimmed step无重叠最坏额外约64–68μs。",
      "conditions": "Qwen3-4B+DSpark K7、V2 runner、ROCM_ATTN；TP2/4 gloo布局回归及真实通信测试。",
      "limits": "正确性修复，吞吐基本持平；同步代价与平台、拓扑和重叠有关，不等同专家负载均衡。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#20242": {
    "kind": "pr",
    "title": "vLLM-Ascend #20242 · MC2 专家分发屏蔽图 padding",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/20242",
    "status": "已合并",
    "summary": "在图重放前刷新有效行，阻止虚假行制造热点。",
    "problem": "FULL decode graph padding 行使用相同输入，MC2 将其集中路由至同一 rank，成为每层 MoE straggler。",
    "method": "图 replay 前在 runner 刷新 is_padding，MC2 将其与原 SP/DP mask 合并；draft 路径同步维护有效行。",
    "outcome": "48层 Kimi-K3 W4A8、TP16/EP16、DSpark K7，c1 TPOT92.5→83.9ms，c9 108.5→106.1，c16 无 padding 基本不变。慢 rank GMM491→353 μs；AllGather/AllToAll、A2/310P、多节点未验证。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 20242,
    "fullTitle": "[BugFix][MoE] Mask graph padding rows in Ascend MC2 dispatch",
    "mergedAt": "2026-11-13T09:44:25Z",
    "sourceRevision": "dad8f38c4a03a5e3688a3730aab59155316a4858",
    "evidenceRefs": [
      {
        "section": "Testing",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20242",
        "excerpt": "- vLLM main: https://github.com/vllm-project/vllm/commit/24420b7a341af37a9bc3186e6fc6062512e0aa58",
        "kind": "原文摘录"
      },
      {
        "section": "How was this patch tested? · padding ablation",
        "excerpt": "48层Kimi-K3 W4A8、TP16/EP16 K7：c1 8/16 padding TPOT92.5→83.9ms；c9 8/80 padding 108.5→106.1ms；c16 0/128 padding 113.1→113.3ms；最慢rank GMM491→353μs。未验证A2/310P、AllGather/AllToAll及多节点。",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20242",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/ops/fused_moe/prepare_finalize.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20242/files",
        "excerpt": "MC2 mask与runner真实padding mask合并，按ubatch/replace_allreduce/shape缓存；SP转换后仍检查长度；profile、PCP>1和不可用context保持原路径，避免错误屏蔽有效行。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend · MC2",
      "basis": "作者 Kimi-K3 TP16/EP16 MC2 padding 实验；A2、310P、AllGather/AllToAll及多节点未验证。"
    },
    "review": {
      "result": "c1 TPOT92.5→83.9ms，c9 108.5→106.1，c16基本不变；慢rank GMM491→353 μs。",
      "conditions": "48层Kimi-K3 W4A8、TP16/EP16、DSpark K7；c16无padding。",
      "limits": "AllGather/AllToAll、A2/310P、多节点未验证。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#70191": {
    "kind": "pr",
    "title": "vLLM #70191 · DP 同步后填充 DSpark 验证预算",
    "href": "https://github.com/vllm-project/vllm/pull/70191",
    "status": "开放",
    "summary": "在已选择 FULL graph 的容量内接纳更多既有草稿。",
    "problem": "DP 同步后选择的 FULL graph 容量可能高于 DSpark 预分配验证预算，已有候选被过度裁剪。",
    "method": "在保留原 dispatch graph descriptor 与 DP padded shape 的条件下，对符合要求的 rank 重新填充已调度草稿，受图容量及 sampler 上限约束。",
    "outcome": "两节点各8×H20 的 P/D：DeepSeek-V4.1-Flash-1017 c128 shared-prefix 输出+1.71%、P99 TPOT−16.27%；GLM-5.3-Flash 输出+11.8%、mean TPOT−10.4%。后者 P99 变化在基线波动内；不新增候选，也非通用动态 EP。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 70191,
    "fullTitle": "[Perf][Spec Decode] Refill DSpark verification budget after DP sync",
    "sourceRevision": "9a0c8b1c6e0c605523faaee777d30cffd0e4d574",
    "evidenceRefs": [
      {
        "section": "Validation · Method and results",
        "excerpt": "DeepSeek-V4.1-Flash-1017 P/D两次窗口平均9528.11→9690.91 tok/s，P99 TPOT31.64→26.49ms；GLM-5.3-Flash 2668→2983 tok/s，mean TPOT10.70→9.59ms；GLM P99变化在基线波动内。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70191",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/worker/gpu/model_runner.py; vllm/v1/worker/gpu/spec_decode/adaptive_verification.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70191/files",
        "excerpt": "DP同步后以实际token容量重新计算DSpark可用draft budget，同时限制总logits与bonus行；更新batch state，PCP场景不启用。不是增加proposal本身。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 CUDA；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "DeepSeek-V4.1-Flash-1017输出+1.71%、P99 TPOT−16.27%；GLM-5.3-Flash输出+11.8%、mean TPOT−10.4%。",
      "conditions": "两节点各8×H20的P/D；DeepSeek实验c128 shared-prefix。",
      "limits": "GLM P99变化在基线波动内；不新增候选，非通用动态EP。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#70653": {
    "kind": "pr",
    "title": "vLLM #70653 · DFlash2 跨 TP 候选分数归约",
    "href": "https://github.com/vllm-project/vllm/pull/70653",
    "status": "开放",
    "summary": "在选择候选前聚合条件分数，避免 rank 近似平局分歧。",
    "problem": "DFlash2 候选条件分数的 TP 局部舍入可能改变接近并列的选择，导致不同 rank 的 token 与 KV 位置分歧。",
    "method": "在 gather candidate IDs 后对完整条件分数做一次 TP AllReduce；所有 rank 基于同一 logits 走候选链，概率 verifier 缓存对应行。",
    "outcome": "2×RTX PRO 5000 Blackwell、TP2，448题重放中13个分歧 proposal step、1个 KV split 降为0；greedy 小样本吞吐1116.3→1115.1 tok/s。概率模式需一致使用归约 logits，额外通信不可忽略。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 70653,
    "fullTitle": "[Bugfix][Spec Decode] All-reduce DFlash2 candidate scores before draft selection",
    "sourceRevision": "09853991c136b4f99b7625891c855fc175bfea3b",
    "evidenceRefs": [
      {
        "section": "Validation · TP2 benchmark",
        "excerpt": "2×RTX PRO 5000 Blackwell：greedy T0 1116.3→1115.1 tok/s、84/96准确率不变；T0.7 1054.6→1094.9 tok/s、229/288→241/288。12项相关回归通过；正确性修复不等于稳定随机吞吐提升。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70653",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/worker/gpu/spec_decode/dflash2/speculator.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70653/files",
        "excerpt": "候选selector产生各rank分数，TP>1时all-reduce后再选候选，消除rank间局部分数不一致；新增通信开销与正确性修复分开评价。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend 待核验",
      "basis": "原始 PR 属于 vllm-project/vllm；尚无独立确认的 Ascend 支持证据。"
    },
    "review": {
      "result": "448题重放中13个分歧proposal step、1个KV split降为0；greedy小样本吞吐1116.3→1115.1 tok/s。",
      "conditions": "2×RTX PRO 5000 Blackwell、TP2。",
      "limits": "概率模式需一致使用归约logits；额外通信不可忽略。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:EAGLE-3": {
    "kind": "paper",
    "title": "EAGLE-3",
    "href": "https://proceedings.neurips.cc/paper_files/paper/2025/hash/c7b5a35ea98b62512a869c19ea7b03cb-Abstract-Conference.html",
    "summary": "多层特征融合与训练时测试。",
    "problem": "草稿预测目标下一层特征的约束及训练时真实特征与推理时预测特征的差异，限制 token 对齐。",
    "method": "移除EAGLE的特征回归约束，融合target低中高层特征，直接预测token；训练时展开draft自身输出作为后续输入，并以tree动态构建候选。",
    "outcome": "Table3短链vLLM对无SD，B2 EAGLE3 1.75× vs EAGLE1.30×；B32 1.36× vs0.93×；B56 1.01× vs0.71×。主实验最高6.5× AR。训练结构与数据规模共同改变；6.5×不能代替实际batch收益；输出正确性依赖实际验证规则。",
    "locator": "§3.1–3.2 Fig6；§4.1–4.2；§4.3 Table3",
    "venue": "NeurIPS 2025",
    "readDepth": "论文机制与实验",
    "authors": [
      "Yuhui Li",
      "Fangyun Wei",
      "Chao Zhang",
      "Hongyang Zhang"
    ],
    "fullTitle": "EAGLE-3: Scaling up Inference Acceleration of Large Language Models via Training-Time Test",
    "review": {
      "result": "Table3短链vLLM对无SD，B2 EAGLE3 1.75× vs EAGLE1.30×；B32 1.36× vs0.93×；B56 1.01× vs0.71×。主实验最高6.5× AR。",
      "conditions": "预印本v1；聊天和推理模型、多个任务。Table3与主树实验框架不同且禁用树、最大链长2。",
      "limits": "训练结构与数据规模共同改变；6.5×不能代替实际batch收益；输出正确性依赖实际验证规则。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1–3.2 Fig6",
        "excerpt": "移除feature loss，多层特征融合；训练反馈a并调整mask。",
        "sourceUrl": "https://arxiv.org/html/2503.01840v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.1–4.2",
        "excerpt": "以target生成数据训练，比较结构与训练数据；指标为speedup和acceptance。",
        "sourceUrl": "https://arxiv.org/html/2503.01840v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 Table3",
        "excerpt": "短链B32 EAGLE3 1.36×、EAGLE0.93×；B56 1.01×与0.71×。",
        "sourceUrl": "https://arxiv.org/html/2503.01840v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "目标特征辅助的自回归草稿训练与推理。",
      "impact": "特征拟合限制 token 预测，训练与自回归推理输入不一致。",
      "designs": [
        {
          "title": "目标特征融合",
          "mechanism": "融合多个target层隐状态投影为draft输入；后续步使用draft自产表示，不要求回归target顶层特征。"
        },
        {
          "title": "Training-time test",
          "mechanism": "训练中反馈预测表示，多步模拟真实draft输入；原始前缀三角mask，后续独立位置对应对角mask，避免错误跨位置关联。"
        },
        {
          "title": "部署对照",
          "mechanism": "树式单请求加速与短链批吞吐分开；后者用不同框架、最大链长2。"
        }
      ],
      "engineering": "需匹配目标 checkpoint、草稿权重和特征接口；逐步草稿仍有依赖。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3.1–3.2、4.1–4.3 与训练/吞吐消融"
    }
  },
  "paper:DFlash": {
    "kind": "paper",
    "title": "DFlash",
    "href": "https://arxiv.org/abs/2602.06036v2",
    "summary": "单次草稿主干并行生成候选块。",
    "problem": "自回归草稿每增加一个候选需一次串行主干前向，限制推测深度。",
    "method": "以目标隐藏特征为条件训练块扩散草稿，在共享主干的一次前向中并行预测多个位置，由目标模型验证。",
    "outcome": "论文报告超过6× AR、最高2.5× EAGLE-3加速比；Table 9在Qwen3-4B固定5层、块8下，GSM8K逐层KV注入相对仅输入融合τ3.5→4.2、2.9×→3.3× AR。训练、特征与执行同时影响收益。",
    "locator": "arXiv v2 · §§3.2、4.1–4.2、5.3–5.5、Table 9、Appendix A.3–A.4",
    "venue": "ICML 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Jian Chen",
      "Yesheng Liang",
      "Zhijian Liu"
    ],
    "fullTitle": "DFlash: Block Diffusion for Flash Speculative Decoding",
    "review": {
      "result": "摘要报告特定模型/任务超过6× AR、最高2.5× EAGLE-3加速比；Table 9固定5层块8，GSM8K input fusion 2.9×→KV injection 3.3×，τ3.5→4.2。",
      "conditions": "Qwen3-4B Table 9，5层草稿、块8；主实验跨模型/任务，serving与长历史见§5.3–5.4。",
      "limits": "训练、目标特征及并行块共同影响收益；默认4K训练草稿在8K–32K接受退化，不能把全部收益归于块并行。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1–4.2 / Appendix A.3",
        "sourceUrl": "https://arxiv.org/html/2602.06036v2",
        "excerpt": "块扩散一次产生候选；融合目标多层特征，投影到每个草稿层的K/V缓存，而非仅在输入融合。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.5.5 Table 9",
        "sourceUrl": "https://arxiv.org/html/2602.06036v2",
        "excerpt": "Qwen3-4B、5层草稿、块8；GSM8K DFlash input fusion τ3.5/2.9×，KV injection τ4.2/3.3×。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.3–5.4",
        "sourceUrl": "https://arxiv.org/html/2602.06036v2",
        "excerpt": "论文分别分析 serving 并发及长上下文；训练长度与推理长度不匹配影响接受。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "目标模型辅助的块并行草稿。",
      "impact": "AR 草稿每增加一枚候选增加串行前向；长草稿的条件质量也受限制。",
      "designs": [
        {
          "title": "并行块",
          "mechanism": "在一次前向中预测多个 mask 位置"
        },
        {
          "title": "逐层 KV 注入",
          "mechanism": "将融合目标特征投影到各草稿层 KV 并复用"
        },
        {
          "title": "训练",
          "mechanism": "按块扩散预测任务训练草稿以匹配推理。"
        }
      ],
      "engineering": "论文 §5.3 和附录 A.4 有 serving 评测；需匹配目标特征、草稿 checkpoint 与块宽，DFlash2 不等于原 DFlash。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法、训练与消融实验"
    }
  },
  "vllm-ascend#22473": {
    "kind": "pr",
    "title": "vLLM-Ascend #22473 · FA3 路径跳过 CPU 长度同步",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/22473",
    "status": "已合并",
    "summary": "使用设备侧拒绝修正后的长度。",
    "problem": "Step5 MTP 等草稿实际可直接消费设备 sequence lengths，却被仅支持 DSpark 的 fast-path 条件挡住，产生 D2H 和主线程 wait。",
    "method": "检查实际 speculator.attn_groups，只有所有已初始化组均使用 FA3 才同时跳过 token-count snapshot 和事件等待；保留混合组及 PP override。",
    "outcome": "单节点 Step5 decode-only 16K输入/1K输出，draft 至下一 target 的 profile 间隔2.264525→0.057296 ms；120 CPU UT 通过。指标为阶段间空泡，不是整轮 TPOT。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 22473,
    "fullTitle": "[Performance] Skip CPU length synchronization for FA3",
    "mergedAt": "2026-11-20T06:37:48Z",
    "sourceRevision": "fb489a9b2a65c07a8c81cbd50991b23c88afeac7",
    "evidenceRefs": [
      {
        "section": "What this PR does / why we need it?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22473",
        "excerpt": "Skip the CPU token-count copy and synchronization when all initialized draft attention groups use FA3, which consumes rejection-corrected sequence lengths directly on the device.",
        "kind": "原文摘录"
      },
      {
        "section": "How was this patch tested?",
        "excerpt": "单节点Step5 decode-only，16K/1K；120 CPU UT通过；作者profile中draft到下一target的gap由2.264525→0.057296ms（−2.207ms），非整轮TPOT。",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22473",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/worker/v2/model_runner.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22473/files",
        "excerpt": "初始化时检查所有draft attention backend均为目标FA3类，使用device上已修正length的契约跳过CPU length同步；混合或未知backend不跳过。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend · FA3",
      "basis": "单节点 Step5 decode-only 实验，所有 draft attention groups 使用 FA3 才可跳过 CPU count copy。"
    },
    "review": {
      "result": "draft至下一target的profile间隔2.264525→0.057296 ms；120 CPU UT通过。",
      "conditions": "单节点Step5 decode-only、16K输入/1K输出；草稿attention groups使用FA3。",
      "limits": "指标是阶段间空泡，不是整轮TPOT。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:Weights That Stay": {
    "kind": "paper",
    "title": "Weights That Stay",
    "href": "https://arxiv.org/abs/2611.00506v1",
    "summary": "降低草稿精化阶段的权重访问与执行成本。",
    "problem": "半自回归草稿的顺序精化反复执行输出投影，即使主干已并行，权重搬运仍可能处于关键路径。",
    "method": "将反复访问的投影权重分片驻留于片上，在连续预测步骤中复用，并通过融合减少发射及中间读写。",
    "outcome": "作者§5.2/5.3报告SGLang client throughput Qwen3-4B最高+12.3%、8B +8.6%，H100 B1 Markov walk最高11.6×（不同分母）。融合与驻留分开消融；大词表部分驻留、INT8提议概率和寄存器溢出影响收益；公开集成补丁依赖非公开fork。",
    "locator": "§§5.2–5.7；作者 dspark-markov-walk README",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Xinwei Qiang",
      "Ziyi Xu",
      "Zaifeng Pan",
      "Chang Chen",
      "Yufei Ding"
    ],
    "fullTitle": "Weights That Stay: On-Chip Megakernels for Serial Heads in Speculative Decoding",
    "review": {
      "result": "Qwen3-4B/8B client throughput最高+12.3%/+8.6%；H100 B1 Markov walk最高11.6×。",
      "conditions": "SGLang集成；§5.2/5.3；融合与驻留分别消融。",
      "limits": "两个指标分母不同；大词表部分驻留、INT8概率与寄存器溢出影响收益；补丁依赖非公开fork。"
    },
    "evidenceRefs": [
      {
        "section": "§2.2 / Eqs.(1–4)",
        "excerpt": "固定V×r投影在每步复用，依赖只由小状态传递；低batch算术强度约2B/p。",
        "sourceUrl": "https://arxiv.org/html/2611.00506v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.3–5.4 / Fig.10–12",
        "excerpt": "H100 B1 V152k最长walk最高11.6×；同为INT8的融合消融使拟合每步成本改善1.49×，驻留再改善2.53×。248k词表仍需约41MB/step，B1为4.4×。",
        "sourceUrl": "https://arxiv.org/html/2611.00506v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "半自回归草稿的顺序输出头。",
      "impact": "相邻位置重复读取投影权重，串行 head 可能暴露在关键路径。",
      "designs": [
        {
          "title": "片上驻留",
          "mechanism": "分片保留反复使用的权重"
        },
        {
          "title": "融合执行",
          "mechanism": "跨预测步骤复用数据，减少发射与中间读写。"
        },
        {
          "title": "跨CTA状态推进",
          "mechanism": "固定CTA词表行所有权，在kernel内完成全局token选择和状态交换；融合本身不等同于驻留。"
        }
      ],
      "engineering": "依赖片上容量、词表布局和硬件；已有 CUDA/SGLang 实验不等同 Ascend 实现。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法与实验消融章节"
    }
  },
  "vllm#68701": {
    "kind": "pr",
    "title": "vLLM #68701 · Kimi GQA DSpark 专用草稿路径",
    "href": "https://github.com/vllm-project/vllm/pull/68701",
    "status": "已合并",
    "summary": "草稿 751→463 μs，整步 8.39→8.12 ms。",
    "problem": "Kimi-K3.1 GQA SWA DSpark 草稿仍走通用执行路径，而 MLA preview 已有 latency-specialized drafter。",
    "method": "将 Qwen3DSparkModel 接入专用草稿执行器，在 decode_backend=latency_specialized 下复用专用实现。",
    "outcome": "8×B300 TP8+DCP8、K4 batch1，draft751→463 μs（−38%），整步8.39→8.12 ms（−3.2%）；target verify 约7.2ms。局部加速受阶段占比约束，普通配置不变。GPU kernel归类（有重叠）：GEMM277→164μs、Markov146→45、LM Head47→47；6个prompt吞吐差异在噪声范围。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 68701,
    "fullTitle": "[Kimi K3.1][Specialized decode] Serve GQA DSpark drafts on the specialized drafter",
    "mergedAt": "2026-11-19T20:21:44Z",
    "sourceRevision": "b2cac033ac1c2de10e9736113bd0dac399dc3c78",
    "evidenceRefs": [
      {
        "section": "Details",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68701",
        "excerpt": "- The draft attention stays on the stock FLASH_ATTN sliding-window path (~70 µs of the step); the preview drafter's folded MLA attention does not apply to GQA.",
        "kind": "原文摘录"
      },
      {
        "section": "Validation · TP8+DCP8 rows",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68701",
        "excerpt": "8×B300、batch1/K4：stock/PR draft751/463 μs，target7244/7271 μs，整步8391/8123 μs，单流325.7/330.7 tok/s。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/models/kimi_k3/nvidia/specialized_decode/drafter/gqa.py; drafter/model.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68701/files",
        "excerpt": "SpecializedQwen3DSparkModel加入GQA注册和token-major context KV projection，复用目标embedding/TP通信；fused weight identity或bias不符合条件则回退super路径。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 B300；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "draft751→463 μs（−38%），整步8.39→8.12 ms（−3.2%）；target verify约7.2ms；GEMM277→164、Markov146→45、LM Head47→47 μs；6个prompt吞吐差异在噪声内。",
      "conditions": "8×B300 TP8+DCP8、K4、batch1；kernel归类存在重叠。",
      "limits": "局部收益受关键路径占比约束；普通配置不变。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#20254": {
    "kind": "pr",
    "title": "vLLM-Ascend #20254 · 拒绝采样 ACL Graph 回放",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/20254",
    "status": "开放",
    "summary": "固定 launch shape 并将多个采样 kernel 一次回放。",
    "problem": "910B MRV2 rejection sampling 的四个 Triton dispatch 串行触发 host 固定开销，设备执行本身仅约110–170 μs。",
    "method": "将模型固定 launch shapes 编译期常量化，将 block stats、拒绝、resample 与 finalize 捕获至专用 ACL Graph，保留 device RNG。",
    "outcome": "910B TP8 DSpark K5 profile，host1.98→0.53ms；150请求、c6 serving 输出174.95→181.60 tok/s，mean TPOT29.58→28.94ms。未固定逐请求 seed，接受率波动；ITL未明显改善。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 20254,
    "fullTitle": "[Performance] replay rejection sampling kernels from one ACL graph",
    "sourceRevision": "7ae7a4bceed10e900841865a162a75e931396003",
    "evidenceRefs": [
      {
        "section": "What this PR does / why we need it?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20254",
        "excerpt": "side takes only ~110-170 us while the Python/host side costs ~1.98 ms per",
        "kind": "原文摘录"
      },
      {
        "section": "User-facing changes",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20254",
        "excerpt": "- None. No new configuration, no API change. Sampling results are",
        "kind": "原文摘录"
      },
      {
        "section": "Measured impact · per-call and E2E",
        "excerpt": "910B TP8 DSpark K5，host per-call约1.98→0.53ms；150请求/c6、7.5M输入/52.5K输出：174.95→181.60输出tok/s，mean TPOT29.58→28.94ms，median26.78→26.95ms；mean ITL58.66→58.78ms，AL1.96→2.01。每verify轮11.20→11.08ms。",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20254",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/worker/v2/spec_decode/rejection_sampler_utils.py; vllm_ascend/ops/triton/spec_decode/resample.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/20254/files",
        "excerpt": "metadata pack把动态request/logits索引写入固定容量graph buffer，padding请求为no-op；vocab geometry作为constexpr，运行时计数不特化，避免重复launch/capture。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend 910B",
      "basis": "910B TP8 DSpark K5 profiler 和 c6 serving 实验；非其他后端的等价验证。"
    },
    "review": {
      "result": "host1.98→0.53ms；serving输出174.95→181.60 tok/s，mean TPOT29.58→28.94ms。",
      "conditions": "910B TP8 DSpark K5；150请求、c6。",
      "limits": "未固定逐请求seed，接受率波动；ITL未明显改善。；AL1.96→2.01，归因宜以每verify轮11.20→11.08ms及独立profile共同判断。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#23657": {
    "kind": "pr",
    "title": "vLLM-Ascend #23657 · DSpark reduced-vocabulary 采样",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23657",
    "status": "开放",
    "summary": "每个 Markov 步在紧凑词表中采样，最后一次映射至 target 空间。",
    "problem": "DSpark Markov 每步将32K draft vocab 扩为248320 target vocab，反复计算大量 masked logits。",
    "method": "在 reduced vocab 完成概率采样与 logits 缓存，映射选中 token，全部精化结束后一次导出 target-space verifier cache。",
    "outcome": "2×910B3 TP2/DP1/EP BF16 K7、短输入36–37/输出256、T0.7，c4 188.62→204.45 tok/s（+8.39%），c16 474.26→500.82（+5.60%），后者 P95 TPOT略升。16 slots 额外6.84MiB/rank；仅支持严格递增、从0起的映射及部分 sampler。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 23657,
    "fullTitle": "[Performance] Reduce MRV2 DSpark probabilistic sampling overhead for reduced vocabularies",
    "sourceRevision": "5e217325b41c55480c6e789eadc37c2b43adf912",
    "evidenceRefs": [
      {
        "section": "What this PR does / why we need it?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23657",
        "excerpt": "MRV2 DSpark's existing probabilistic drafting path expands reduced-vocabulary logits to the target vocabulary at every Markov step. This repeats full-vocabulary processing even though most target entries are masked.",
        "kind": "原文摘录"
      },
      {
        "section": "Validation scope",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23657",
        "excerpt": "Hardware evidence covers A2, TP2, replicated draft caches and 16 request slots. A3/A5, PCP, xlite and larger sparse request capacities have not been benchmarked. Full remote CI and CODEOWNERS review remain required.",
        "kind": "原文摘录"
      },
      {
        "section": "Model performance · median of five runs",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23657",
        "excerpt": "2×910B3、TP2/DP1/EP、BF16 K7、T0.7：c4基线188.62→204.45 tok/s，c16 474.26→500.82 tok/s（分别+8.39%、+5.60%）。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/worker/v2/spec_decode/dspark/speculator.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23657/files",
        "excerpt": "检查draft→target映射范围、严格递增及0起始后启用compact logits缓存；watermarker和自定义sample_sequential走原路径。实际proposal概率及目标词表id映射必须匹配。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A2 · 910B3",
      "basis": "作者 2×910B3、TP2、16 slots 硬件结果，A3/A5、PCP、xlite 和更大 sparse capacity 未测。"
    },
    "review": {
      "result": "c4 188.62→204.45 tok/s（+8.39%），c16 474.26→500.82（+5.60%），后者P95 TPOT略升。",
      "conditions": "2×910B3、TP2/DP1/EP、BF16 K7、输入36–37/输出256、T0.7。",
      "limits": "16 slots额外6.84MiB/rank；严格递增、从0起映射及部分sampler。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:BanditSpec": {
    "kind": "paper",
    "title": "BanditSpec",
    "href": "https://proceedings.mlr.press/v267/hou25h.html",
    "summary": "在线 bandit 配置选择。",
    "problem": "不同草稿配置的收益随生成任务变化，预先选择固定配置可能无法适应在线输入。",
    "method": "将drafter或K作为bandit arm，按每轮实际接受进度更新UCBSpec或EXP3Spec，到EOS结束；理论优化停止轮数，不直接优化wall-time。",
    "outcome": "Table1 Qwen2-7B DebugBench上EAGLE2 126.01 tok/s，UCBSpec151.37，EXP3Spec151.73；LLaMA3-8B UCBSpec135.34 vs119.12。Regret针对调用轮数；各arm时延、显存、切换代价并非该理论目标；实际条件期望可能不平稳。",
    "locator": "§3；§4 Assumption4.1 / Algorithm4；§5 Algorithm5；§6.1 Table1",
    "venue": "ICML 2025",
    "readDepth": "论文机制与实验",
    "authors": [
      "Yunlong Hou",
      "Fengzhuo Zhang",
      "Cunxiao Du",
      "Xuan Zhang",
      "Jiachun Pan",
      "Tianyu Pang",
      "Chao Du",
      "Vincent Tan",
      "Zhuoran Yang"
    ],
    "fullTitle": "BanditSpec: Adaptive Speculative Decoding via Bandit Algorithms",
    "review": {
      "result": "Table1 Qwen2-7B DebugBench上EAGLE2 126.01 tok/s，UCBSpec151.37，EXP3Spec151.73；LLaMA3-8B UCBSpec135.34 vs119.12。",
      "conditions": "LLaMA3-8B/Qwen2-7B，PLD/REST/SuffixTree/EAGLE2作为arm，四任务；另有长度选择实验。",
      "limits": "Regret针对调用轮数；各arm时延、显存、切换代价并非该理论目标；实际条件期望可能不平稳。"
    },
    "evidenceRefs": [
      {
        "section": "§3",
        "excerpt": "arm选择及EOS停止时间，优化E[ST]。",
        "sourceUrl": "https://arxiv.org/html/2505.15141v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4 Assumption4.1 / Algorithm4",
        "excerpt": "历史条件期望固定、UCBSpec。",
        "sourceUrl": "https://arxiv.org/html/2505.15141v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5 Algorithm5",
        "excerpt": "importance-weighted loss与anytime EXP3。",
        "sourceUrl": "https://arxiv.org/html/2505.15141v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.1 Table1",
        "excerpt": "Qwen2 DebugBench126.01→151.37/151.73 tok/s。",
        "sourceUrl": "https://arxiv.org/html/2505.15141v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "生成任务变化时动态选择推测配置。",
      "impact": "固定配置不适应随时间变化的候选收益。",
      "designs": [
        {
          "title": "Stochastic模型",
          "mechanism": "条件于历史的每arm期望进度固定，但不要求各轮独立；UCB置信半径和停止规则适配随机结束。"
        },
        {
          "title": "Adversarial模型",
          "mechanism": "EXP3Spec以(L+1−Y)/(L p)估计选中arm损失，学习率随t衰减，不依赖已知horizon。"
        },
        {
          "title": "系统映射",
          "mechanism": "每轮选择arm后执行合法SpecDecSub；需要维持所选草稿的状态，切换成本与时延差异在停止轮数目标外。"
        }
      ],
      "engineering": "适合能低成本切换的配置集合；要核算探索和状态、图切换成本。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3–6、stopping-time regret与实验协议"
    }
  },
  "paper:SmartSpec": {
    "kind": "paper",
    "title": "SmartSpec",
    "href": "https://arxiv.org/abs/2406.14066v1",
    "summary": "面向 Serving goodput 的推测优化。",
    "problem": "低负载投机可以改善单请求延迟，高负载增加验证工作却可能影响服务吞吐和其他请求。",
    "method": "以每步预计有效输出/批执行时间作为goodput，建模draft/target前向成本并使用滑动接受率，选择批及提议长度；高载可关闭草稿prefill。",
    "outcome": "主文§7.1在低请求率接近长K静态策略，高载接近AR，报告平均请求时延最高改善3.2×。goodput定义为预计输出/执行时间，非SLO达标率；移动α及几何模型不保证逐请求精准。草稿prefill禁用是请求生命周期级，不是可瞬时恢复的资源开关。",
    "locator": "§4.3–4.4 Eqs.(4–9)；§5 Algorithm 2；§5 Prefill disabling / §7.1",
    "venue": "arXiv 2024 (v1)",
    "readDepth": "论文机制与实验",
    "authors": [
      "Xiaoxuan Liu",
      "Cade Daniel",
      "Langxiang Hu",
      "Woosuk Kwon",
      "Zhuohan Li",
      "Xiangxi Mo",
      "Alvin Cheung",
      "Zhijie Deng",
      "Ion Stoica",
      "Hao Zhang"
    ],
    "fullTitle": "Optimizing Speculative Decoding for Serving Large Language Models Using Goodput",
    "review": {
      "result": "主文§7.1在低请求率接近长K静态策略，高载接近AR，报告平均请求时延最高改善3.2×。",
      "conditions": "论文v1，Vicuna7B/33B、Llama2-70B等模型及Arena/ShareGPT/Spider；含真实时延与单独simulation实验。",
      "limits": "goodput定义为预计输出/执行时间，非SLO达标率；移动α及几何模型不保证逐请求精准。草稿prefill禁用是请求生命周期级，不是可瞬时恢复的资源开关。"
    },
    "evidenceRefs": [
      {
        "section": "§4.3–4.4 Eqs.(4–9)",
        "excerpt": "前向时间依赖上下文/批tokens，几何接受期望含bonus。",
        "sourceUrl": "https://arxiv.org/html/2406.14066v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5 Algorithm 2",
        "excerpt": "按预计goodput选择batch与长度，并检查slot约束。",
        "sourceUrl": "https://arxiv.org/html/2406.14066v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5 Prefill disabling / §7.1",
        "excerpt": "高比例K0时跳过新请求draft prefill并整请求禁用SD；低载接受预测不准时略输静态长K。",
        "sourceUrl": "https://arxiv.org/html/2406.14066v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "低负载交互与高负载共享批之间切换。",
      "impact": "局部 token 时延改善可能牺牲其他请求的服务收益。",
      "designs": [
        {
          "title": "成本与输出模型",
          "mechanism": "Tbatch=Tdraft+Ttarget，AR drafter按步累加不同活跃请求；几何接受模型l=(1−α^(k+1))/(1−α)。"
        },
        {
          "title": "批级选择",
          "mechanism": "Algorithm2枚举候选batch和长度、检查slot容量并最大化goodput；树分支另用独立性近似。"
        },
        {
          "title": "Prefill禁用",
          "mechanism": "近期开K0比例超过阈值（作者用0.7）时，对新请求跳过草稿prefill；该请求后续也不使用SD，因为没有维护draft KV。"
        }
      ],
      "engineering": "此卡为 v1 摘要；真实资源回收及当前引擎支持需单独验证。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§4–7（代价模型、调度算法及实验）"
    }
  },
  "paper:AdaServe": {
    "kind": "paper",
    "title": "AdaServe",
    "href": "https://doi.org/10.1145/3767295.3769315",
    "summary": "面向多 SLO 的推测预算。",
    "problem": "请求有不同 TPOT SLO，统一候选预算可能使紧约束请求错过目标，最大总输出也不等于最大 goodput。",
    "method": "已知路径概率时先为各请求选择满足期望接受长度的最高分节点，再按全局路径概率用完预算；实际以draft logits近似概率，beam search预生成候选树，避免每选一个节点做一次draft decode；不可满足所有SLO时优先高需求并限制单请求节点占用。",
    "outcome": "Llama-3.1-70B、4×A100、Llama-3.2-1B 草稿、混合 TPOT SLO，作者相对最佳所测基线最高1.9× TPOT 达标 goodput。该口径不含 TTFT 约束，不能与普通吞吐直接比较。",
    "locator": "§6、Figs.8–9",
    "venue": "EuroSys 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Zikun Li",
      "Zhuofu Chen",
      "Remi Delacourt",
      "Gabriele Oliaro",
      "Zeyu Wang",
      "Qinghan Chen",
      "Shuhuai Lin",
      "April Yang",
      "Zhihao Zhang",
      "Zhuoming Chen",
      "Yi-Hsiang Lai",
      "Xinhao Cheng",
      "Xupeng Miao",
      "Zhihao Jia"
    ],
    "fullTitle": "AdaServe: Accelerating Multi-SLO LLM Serving with SLO-Customized Speculative Decoding",
    "review": {
      "result": "相对最佳所测基线最高1.9× TPOT达标goodput。",
      "conditions": "Llama-3.1-70B、4×A100、Llama-3.2-1B草稿、混合TPOT SLO。",
      "limits": "不含TTFT约束，不可与普通吞吐直接比较。；理论最优假设已知真实路径概率且可行，实际使用近似概率与截断候选，不保证全局最优或硬SLO。"
    },
    "evidenceRefs": [
      {
        "section": "预印本 §6.1 Metrics",
        "excerpt": "goodput定义为达到各自平均TPOT SLO的请求产生的tokens/s；请求比例与到达率可改变收益。",
        "sourceUrl": "https://arxiv.org/abs/2501.12162",
        "kind": "原文数据摘要"
      },
      {
        "section": "预印本 §6.2 Figs.8–11",
        "excerpt": "两模型对最佳基线goodput最高1.9×和1.7×；严格SLO比例变化时最高+30%/+64%；改变SLO尺度最高1.38×。",
        "sourceUrl": "https://arxiv.org/abs/2501.12162",
        "kind": "原文数据摘要"
      },
      {
        "section": "预印本 §§4.1–4.3, Algorithm1/2",
        "sourceUrl": "https://arxiv.org/abs/2501.12162",
        "excerpt": "先满足各请求期望接受量，再选全局最高路径概率节点；实际以draft logits近似，用beam search预生成，资源不足时n_max限制单请求占用。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "多个请求具有不同 TPOT SLO。",
      "impact": "统一预算可能使紧时延请求不达标。",
      "designs": [
        {
          "title": "约束优化",
          "mechanism": "按TPOT SLO推导每请求所需期望接受数；先达标再最大化全批有效输出，父节点路径概率不小于子节点保证连通性。"
        },
        {
          "title": "Speculate–Select",
          "mechanism": "用beam search并行扩展候选，Theorem4.1给出包含理想树的宽深条件；实际截断宽深是近似。"
        },
        {
          "title": "不足预算时的控制",
          "mechanism": "按所需接受长度降序优先，单请求n_max防止低概率分支耗尽预算。"
        }
      ],
      "engineering": "适合多 SLO 场景；需区分是否纳入 TTFT、排队和到达过程。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "arXiv预印本 §§3–6、Algorithm1/2、Theorem4.1（会议版标题另列）"
    }
  },
  "paper:TableTune": {
    "kind": "paper",
    "title": "TableTune",
    "href": "https://arxiv.org/abs/2610.38968v2",
    "summary": "分离实测执行成本与在线接受反馈；自动标定 vLLM batch→K 配置。",
    "problem": "固定 K 与手写长度表不能适应 batch、GPU、引擎及候选接受分布的变化；调度本身的 graph 切换和草稿常驻成本也会抵消收益。",
    "method": "Tuner 在真实 serving path 中测量 T(B,k)，以最大草稿长度统计逐位置前缀生存率 a_i，选择最大 B(1+Σa_i)/T(B,k) 的长度；controller 利用请求的实际 drafted/accepted 计数纠正接受率并重建表，受已捕获 graph 宽度约束。",
    "outcome": "H100 V2 五种草稿设置中四种相对各负载事后最优固定长度损失≤6%，另一种≥88%；MoE 文档表最大损失18%，实测表≤3%。DFlash 的零接受画像低估真实成本，合并容差只能部分修复，c128仍落后最佳固定K约10%。控制器只纠正接受率而不纠正成本。",
    "locator": "arXiv v2 §§2–5、6.1–6.7、7；Tables 1–2, Figs. 3–5",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Abhishek Malvankar",
      "Paul Castro",
      "Nick Mitchell"
    ],
    "fullTitle": "TableTune: Measured, Self-Correcting Draft-Length Tables for Dynamic Speculative Decoding",
    "review": {
      "result": "H100 V2 EAGLE-3 实测表/控制器最大损失3.3%/3.0%，TurboSpec/Nightjar重实现9.3%/11.8%；DFlash workload switch追回旧表损失的96%。llm-d 两副本 Qwen3-32B TP2 在高负载下较固定K3最多+32%、文档表+25%。",
      "conditions": "H100 80GB SXM，V2 nightly 43b4aaea；主实验 Qwen3-4B 系列、短代码 prompt、温度1.0，1–128闭环请求，通常三次平均。llm-d 为4张H100上两个TP2副本。对比各负载事后最优固定K或其他SD策略，不是无投机AR收益。",
      "limits": "零接受 profile 漏掉随接受量增长的工作；DFlash K8真实step为画像1.3–1.9×（B6–38），c128仍约落后最优K10%；controller不更新T。V1动态表退化piecewise graph，部分V2 K2→K1切换会stall，K=0仍非真正AR；长上下文、多节点、P/D、大MoE未覆盖。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1–4.2, Eq.(1)",
        "excerpt": "T=(t65−t1)/64；合成拒绝保持batch；τ=1+Σa_i；先验权重2000、计数每次重建减半，探索每50步可选。",
        "sourceUrl": "https://arxiv.org/html/2610.38968v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.3 Fig.3",
        "excerpt": "EAGLE3最大损失3.3%（表）、3.0%（控制器），TurboSpec-style 9.3%、Nightjar-style 11.8%；比较重实现且省略部分原方法功能。",
        "sourceUrl": "https://arxiv.org/html/2610.38968v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.4 Table 2 / §6.5 Fig.5",
        "excerpt": "+58%来自人为mistuned表，非正常默认；DFlash切换追回96%损失；llm-d Qwen3-32B高载较固定K3 +32%、文档表+25%。",
        "sourceUrl": "https://arxiv.org/html/2610.38968v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.6–7",
        "excerpt": "V1 piecewise graph使固定K3在c1–32损失24–34%；K0在H100比no-spec慢19–22%；DFlash真实K8成本1.3–1.9×画像，c128仍有10% gap；controller无法修复成本误差。",
        "sourceUrl": "https://arxiv.org/html/2610.38968v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "vLLM dynamic SD 在负载变化时按 batch size 选择每步统一 K；不同模型、GPU、运行时的成本曲线存在非线性跳变。",
      "impact": "手写表可能使低载浪费权重读取机会、高载过度验证；直接线性拟合还可能漏掉 kernel/graph 的离散阈值。",
      "designs": [
        {
          "title": "固定批量的执行成本画像",
          "mechanism": "逐K启动真实drafter，使用单段表及合成0%接受保持B恒定；1/65输出时差除64，取三次中位，密集采样小B、大B步进采样。避免将不同接受长度造成的步数差当作单步成本。"
        },
        {
          "title": "前缀生存率与长度决策",
          "mechanism": "用最大K的160条样例统计每个位置接受数/草稿数，估计a_i=P(A≥i)，令τ(k)=1+Σ_{i≤k}a_i；最大化Bτ/T。对间歇n-gram再乘proposal rate。前缀一致性是假设，并非所有变宽drafter都必然满足。"
        },
        {
          "title": "表压缩与在线估计",
          "mechanism": "相邻B只有预测收益超过0.5%才切换，合并宽度不足起点25%的区间；controller按位置累积drafted/accepted，先验与实测计数融合，重建时衰减历史；可探索、先验衰减、hysteresis避免锁死和抖动。"
        },
        {
          "title": "执行图约束与真实关闭",
          "mechanism": "V2仅允许起始表中已有full graph的K；V1的piecewise graph额外发射成本、V2某些宽度切换stall、K0仍保留drafter分别是三个不同工程约束。"
        }
      ],
      "engineering": "已有 vLLM plugin/tuner 和 llm-d 配置部署；适合对现有Dynamic SD实测标定。真正改善 cost error 需在线残差、重测或其他成本模型，论文控制器仅更新acceptance；Ascend需独立测图宽度、同步及状态成本。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "正式 v2 全文：设计、实现、六组实验和限制"
    }
  },
  "paper:SPEED-Bench": {
    "kind": "paper",
    "title": "SPEED-Bench",
    "href": "https://proceedings.mlr.press/v306/abramovich26a.html",
    "summary": "统一且多样化的推测解码评测。",
    "problem": "单一任务或随机合成输入的接受率可能掩盖真实生成内容、历史和负载差异。",
    "method": "区分语义多样性Qualitative split和真实文本固定ISL/难度Throughput split；统一在vLLM/TensorRT-LLM测接受长度及throughput-latency曲线，避免random prompt的偏差。",
    "outcome": "§8.5 GPT-OSS120B EAGLE3长ISL超过训练长度时接受明显退化，推理时YaRN可部分恢复；§8.4测不同BS与DL的latency/throughput Pareto。语义代表性不等于生产流量代表性；随机输入不适合直接代表真实性能，固定ISL评估仍非动态线上SLO。",
    "locator": "§5 Algorithm1；§6–7；§8.4–8.5 / Appendices E/G/H",
    "venue": "ICML 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Talor Abramovich",
      "Maor Ashkenazi",
      "Izzy Putterman",
      "Benjamin Chislett",
      "Tiyasa Mitra",
      "Bita Darvish Rouhani",
      "Ran Zilberstein",
      "Yonatan Geifman"
    ],
    "fullTitle": "SPEED-Bench: A Unified and Diverse Benchmark for Speculative Decoding",
    "review": {
      "result": "§8.5 GPT-OSS120B EAGLE3长ISL超过训练长度时接受明显退化，推理时YaRN可部分恢复；§8.4测不同BS与DL的latency/throughput Pareto。",
      "conditions": "v2预印本，与ICML会议页面同标题/作者；不同checkpoint、runtime、ISL需记录，Appendix I列设置。",
      "limits": "语义代表性不等于生产流量代表性；随机输入不适合直接代表真实性能，固定ISL评估仍非动态线上SLO。"
    },
    "evidenceRefs": [
      {
        "section": "§5 Algorithm1",
        "excerpt": "greedy选取与local swap，降低样本间embedding相似。",
        "sourceUrl": "https://arxiv.org/html/2604.09557v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6–7",
        "excerpt": "固定ISL/难度数据及统一engine测量。",
        "sourceUrl": "https://arxiv.org/html/2604.09557v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§8.4–8.5 / Appendices E/G/H",
        "excerpt": "合成输入偏差，长ISL训练与YaRN影响。",
        "sourceUrl": "https://arxiv.org/html/2604.09557v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "对不同推测方法进行可比较的任务和吞吐评测。",
      "impact": "随机输入或少量任务可能掩盖接受长度与负载差异。",
      "designs": [
        {
          "title": "语义多样性",
          "mechanism": "在embedding空间贪心选低相似样本，再局部交换降低组内相似度；不是简单均匀抽样。"
        },
        {
          "title": "吞吐数据",
          "mechanism": "固定输入长度桶1k–32k及三种难度，每桶支持高达512样本。"
        },
        {
          "title": "诊断偏差",
          "mechanism": "随机输入可能诱发重复回答、topic latching及MoE expert不平衡；真实step时间和接受长度共同影响加速。"
        }
      ],
      "engineering": "作为可复用评测入口，不是加速机制；跨后端应统一指标和 baseline。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v2 §§5–8与Appendices E/G/H：数据选取、指标及偏差"
    }
  },
  "paper:Speculative Decoding: Performance or Illusion?": {
    "kind": "paper",
    "title": "Speculative Decoding: Performance or Illusion?",
    "href": "https://arxiv.org/abs/2601.11580v2",
    "summary": "审视推测加速评价。",
    "problem": "接受率、局部解码速度和服务吞吐的口径不同，使用不匹配的基线可能夸大实际优化。",
    "method": "vLLM多模型/任务/batch端到端profiling，SGLang单独比较链/树；拆分draft、verify、sampling等时间和内存，并以token位置/请求级接受分布驱动oracle模拟。",
    "outcome": "Llama3.1-8B、InstructCoder、batch1，n-gram 最佳固定 K=5 约 2.1× AR，已知接受长度的 oracle 约 2.75×；Oracle_Combine 理想组合最多再获 2.2×，但依赖完美方法与接受长度预测，且忽略恢复 EAGLE 草稿 KV 的代价，不是实测可部署增益。",
    "locator": "arXiv v2 §§3–8，尤其 §8.1–8.2、Figs.10–12",
    "venue": "MLSys 2026",
    "readDepth": "原文关键章节核验",
    "authors": [
      "Xiaoxuan Liu",
      "Jiaxiang Yu",
      "Jongseok Park",
      "Ion Stoica",
      "Alvin Cheung"
    ],
    "fullTitle": "Speculative Decoding: Performance or Illusion?",
    "review": {
      "result": "n-gram最佳固定K=5约2.1× AR，已知接受长度oracle约2.75×；Oracle_Combine理想组合最多再获2.2×。；实际SGLang树K21在B64所有测试任务/两个模型低于AR，K3链仍正收益；Llama3.1-8B GSM8K EAGLE B1→128为1.73→1.21×。",
      "conditions": "Llama3.1-8B、InstructCoder、batch1。",
      "limits": "oracle依赖完美方法及接受长度预测，忽略EAGLE草稿KV恢复代价，不是可部署实测收益。；链/树使用不同attention backend；单模型单任务不可外推。"
    },
    "evidenceRefs": [
      {
        "section": "§8.2 Fig.12",
        "excerpt": "Oracle_Combine 每位置先知选择EAGLE或n-gram中接受跨度较长者，再使用真实接受长度作为提议长度；相对最佳固定策略最高额外2.2×。InstructCoder空间最大，GSM8K组合收益很小。",
        "sourceUrl": "https://arxiv.org/html/2601.11580v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.2 Fig2 / §4.1 Eq1",
        "sourceUrl": "https://arxiv.org/html/2601.11580v2",
        "excerpt": "固定depth3的K21树在B64全测试组合负收益；K3链仍正收益。Eq1假设target并行验证近似单步成本，高负载下可能不成立。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "比较不同草稿及推测配置的可部署收益。",
      "impact": "不匹配基线和理想 oracle 会混淆局部接受收益与实际系统收益。",
      "designs": [
        {
          "title": "成本分解",
          "mechanism": "Eq1的几何期望假设低batch target并行verify成本近似单token；compute-bound时不成立。"
        },
        {
          "title": "链与树对照",
          "mechanism": "固定depth3比较K3/6/21，chain与tree使用不同attention backend，评估系统整体而非纯拓扑。"
        },
        {
          "title": "分布驱动oracle",
          "mechanism": "使用实际接受trace，按真实接受长度与最佳方法先知选择模拟上界；不计算实际切换恢复成本。"
        }
      ],
      "engineering": "Oracle 不包含所有配置切换和状态恢复成本，不能作为实际部署结果。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "arXiv v2 §§3–8、时间分解、接受分布与oracle"
    }
  },
  "vllm#65175": {
    "kind": "pr",
    "title": "vLLM #65175 · XPress 接入 acceptance estimator",
    "href": "https://github.com/vllm-project/vllm/pull/65175",
    "status": "已合并",
    "summary": "修复 AV 未获得置信输入。",
    "problem": "XPress 未向 AV estimator 写入 logits，预算读取未初始化置信度，几乎只验证第一个候选。",
    "method": "将实际采样所用的分布 logits 接入 acceptance estimator，让预算基于有效估计。",
    "outcome": "单 H100 Qwen3-8B XPress K15、SPEED-Bench greedy，修复后 c1/c8 相比 AV off 仍慢约8%，c32 起更快；c32 off/on 4468/5389 tok/s。体现估计器修复与负载收益边界的区别。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 65175,
    "fullTitle": "[Spec Decode] Support XPress + Acceptance Estimator",
    "mergedAt": "2026-11-03T12:27:11Z",
    "sourceRevision": "9132bccd77919c7ee3ac9f3bd4d709767797464e",
    "evidenceRefs": [
      {
        "section": "Performance · concurrency grid",
        "excerpt": "H100 Qwen3-8B XPress K15、greedy、SPEED-Bench throughput_1K、3次30s稳态中位数。AV off/旧AV on/修复后on：c1 408/118/375，c8 2494/812/2291，c32 4468/2227/5389，c64 4471/2856/6242，c128 4967/3665/6810 tok/s；修复仍有低载负收益。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/65175",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/model_executor/models/qwen3_xpress.py; vllm/v1/worker/gpu/spec_decode/xpress/speculator.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/65175/files",
        "excerpt": "XPress refinement可选择返回最后一轮logits，acceptance estimator启用才请求并传sample映射；保留top-c或全词表对应分数，不增加额外完整draft forward。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 H100；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "修复后c1/c8相较AV off仍慢约8%；c32起更快，c32 off/on 4468/5389 tok/s。",
      "conditions": "单H100、Qwen3-8B、XPress K15、SPEED-Bench greedy。",
      "limits": "估计器正确不等于所有负载下有净收益。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#62784": {
    "kind": "pr",
    "title": "vLLM #62784 · 无请求消费候选时跳过 drafting",
    "href": "https://github.com/vllm-project/vllm/pull/62784",
    "status": "已合并",
    "summary": "所有 DP rank 都无需草稿时令 K=0。",
    "problem": "非末 prefill chunk、即将达到 max_tokens 的请求及 P/D 纯 P 端无法消费本轮生成草稿。",
    "method": "scheduler 判断所有 DP rank 都无需草稿时令 K=0，EAGLE/MTP 保留草稿 prefill KV 同步；DFlash 仅存 context KV，跳过 query pass。",
    "outcome": "单 GB300 Qwen3-8B、64×16K prompt、1 output、chunk512，prefill-only throughput EAGLE3 +1.9%、DFlash +7.3%；chunk2048 较小。KV 同步仍需执行，不能视作普通 AR 路径。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 62784,
    "fullTitle": "[Spec Decode][MRV2] Skip drafting in steps where no request can use the drafts",
    "mergedAt": "2026-10-22T21:48:04Z",
    "sourceRevision": "7937584f2cd0458b0838f4f114a8d6fd26bfde00",
    "evidenceRefs": [
      {
        "section": "Validation · Prefill-only throughput",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62784",
        "excerpt": "GB300, Qwen3-8B, 64×16384-token prompts, one output, chunk512: EAGLE3 33834→34473 total tok/s (+1.9%); DFlash 32367→34730 (+7.3%).",
        "kind": "原文数据摘要"
      },
      {
        "section": "Validation · 1P1D prefill throughput",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62784",
        "excerpt": "chunk512: EAGLE3 28447→29043 (+2.1%); DFlash 28527→29524 (+3.4%).",
        "kind": "原文数据摘要"
      },
      {
        "section": "Validation · Equivalence",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62784",
        "excerpt": "80/80 outputs equal for EAGLE3 and DFlash with VLLM_BATCH_INVARIANT=1; 1P1D and DP=2 each 40/40 outputs equal.",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/core/sched/scheduler.py; vllm/v1/worker/gpu/dp_utils.py; vllm/v1/worker/gpu/spec_decode/dflash/speculator.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/62784/files",
        "excerpt": "未完成prefill或必然达到输出上限的请求无需下一轮草稿；仅所有rank都同意时K=0。DFlash仍写hidden states和context KV；target-dependent AR保留必要状态更新但skip sample。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 GB300、CUDA；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "prefill-only throughput EAGLE3 +1.9%、DFlash +7.3%；chunk2048收益较小。",
      "conditions": "单GB300、Qwen3-8B、64×16K prompt、1 output、chunk512。",
      "limits": "KV同步仍需执行，不等于真正AR路径。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#67291": {
    "kind": "pr",
    "title": "vLLM #67291 · context-KV-only P 取消草稿 builder",
    "href": "https://github.com/vllm-project/vllm/pull/67291",
    "status": "已合并",
    "summary": "P/D prefill 不使用草稿 attention 时不构造其 metadata/workspace。",
    "problem": "context-KV-only P 节点不执行 DFlash draft attention，却仍创建 draft metadata builders 和 FlashInfer workspace。",
    "method": "保留草稿 KV groups 与 kernel-block layout，但不创建其 builder；所有 runner 消费者跳过无 builder group，D 节点不变。",
    "outcome": "GB300 1P1D NIXL、Qwen3-8B DFlash K16、max batched tokens32768，FA target 释放4GiB workspace、KV blocks+1.9%；FlashInfer target 2GiB、+1.0%。保留交接布局；并发长提示一轮出现单条输出差异，重复未复现。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 67291,
    "fullTitle": "[Spec Decode][MRV2] Build no draft attention metadata on a context-K/V-only prefill",
    "mergedAt": "2026-11-14T06:16:51Z",
    "sourceRevision": "f7cfe4da98b071b2df7965fad5f8b02b504e85e1",
    "evidenceRefs": [
      {
        "section": "Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/67291",
        "excerpt": "- `Qwen/Qwen3-8B` + `z-lab/Qwen3-8B-DFlash-b16` (k=16), draft on FlashInfer, `--max-num-batched-tokens 32768`: each draft workspace is 32,768 tokens × 32 query heads × 128 × 16 B = 2 GiB.",
        "kind": "原文摘录"
      },
      {
        "section": "Details",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/67291",
        "excerpt": "On `main`, on a prefill instance with `prefill_context_kv_only` and a FlashInfer draft:",
        "kind": "原文摘录"
      },
      {
        "section": "Validation · P/D workspace & cache",
        "excerpt": "GB300 Qwen3-8B DFlash K16 max batched tokens32768；FLASH_ATTN target两块2GiB workspace→0，KV blocks20720→21120；FLASHINFER target一块2GiB→0，KV blocks20680→20880；32/32 greedy一致。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/67291",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/worker/gpu/attn_utils.py; vllm/v1/worker/gpu/model_runner.py; vllm/v1/worker/utils.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/67291/files",
        "excerpt": "prefill_context_kv_only下对纯draft层group不建metadata builder；调用方统一过滤空builder组，保留draft context KV。不是删除所有draft attention或缓存。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 CUDA、GB300；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "FA target释放4GiB workspace、KV blocks+1.9%；FlashInfer target 2GiB、+1.0%。",
      "conditions": "GB300、1P1D NIXL、Qwen3-8B、DFlash K16、max batched tokens32768。",
      "limits": "保留交接布局；并发长提示一轮单条输出差异，重复未复现。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#22485": {
    "kind": "pr",
    "title": "vLLM-Ascend #22485 · 移除 DSpark 无消费者的 HC buffer",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/22485",
    "status": "已合并",
    "summary": "按实际状态所有权而非通用 use_eagle 判定分配。",
    "problem": "DeepSeek V4.1 以 use_eagle 通用谓词分配 HC buffer，DSpark 实际使用独立辅助特征，导致无用缓存和拷贝。",
    "method": "仅在 V4.1 HC 分配条件排除 DSpark，保留 MTP/EAGLE/DFlash 行为，并让已有无 buffer 路径处理 gather。",
    "outcome": "作者 PD 测试 P HC/rank320MiB→0、自动 KV budget17.06→17.37GiB，D TPOT12.354→12.291ms，P 基本不变。合成请求高接受率，P文本189/192匹配，严格 logprob 等价尚未确认。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 22485,
    "fullTitle": "[BugFix][Model] Skip unused DeepSeek V4.1 HC buffer for DSpark",
    "mergedAt": "2026-11-20T08:27:44Z",
    "sourceRevision": "e16e0b57bbb5a8a065338dc509411658104ccd4b",
    "evidenceRefs": [
      {
        "section": "How was this patch tested? · allocation and serving",
        "excerpt": "P HC/rank 320MiB→0，自动KV budget17.06→17.37GiB；D HC6.5625MiB→0，KV16.54→16.55GiB。D TPOT12.354→12.291ms，PD输出8039→8144 tok/s；P prefill2264.6→2267.4ms。14 CPU测试通过。",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22485",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/models/deepseek_v41/model.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/22485/files",
        "excerpt": "修改DeepSeek V4.1模型的DSpark专用HC buffer分配路径，释放不用的target-side缓存；显存可转为KV容量，不能按释放字节直接推导decode提速。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A3 · P/D",
      "basis": "两 A3 节点的 P/D 测试、DSpark HC buffer 释放；自动 KV budget 会利用释放容量。"
    },
    "review": {
      "result": "P HC/rank320MiB→0、自动KV budget17.06→17.37GiB，D TPOT12.354→12.291ms，P基本不变。",
      "conditions": "作者PD测试；合成请求高接受率。",
      "limits": "P文本189/192匹配；严格logprob等价尚未确认。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "sglang#50966": {
    "kind": "pr",
    "title": "SGLang #50966 · steps=0 原地提交",
    "href": "https://github.com/sgl-project/sglang/pull/50966",
    "status": "开放",
    "summary": "使单 token KDA verify 避免重复读取及 fold 状态。",
    "problem": "KDA ReplaySSM 在 adaptive steps=0 时仍写 ring 并 fold，重复读写 FP32 状态，抵消高负载回退价值。",
    "method": "对满足条件的 EAGLE-family 单 token verify 原地更新 temporal，跳过 ring fold，保留 track snapshot 与 conv rollback。",
    "outcome": "B300 GLM-5.3-Flash NVFP4 TP4，batch448 普通 AR22.49ms，steps0 25.99→22.67ms；batch128 12.23→11.64ms（AR11.39）。仅覆盖特定 ReplaySSM 路径，草稿权重/KV 驻留未解决。数字来自v0.5.23 backport组合，尚未完成main端到端测量。",
    "locator": "PR description · Motivation / Modifications / Validation",
    "checkedAt": "2026-12-01",
    "repository": "sgl-project/sglang",
    "number": 50966,
    "fullTitle": "[Perf] kda-replayssm: Commit a one-token verify in place",
    "sourceRevision": "af802023ef4bda29c034fc7269a42c9dec506816",
    "evidenceRefs": [
      {
        "section": "Motivation",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/50966",
        "excerpt": "On GLM-5.3-Flash NVFP4 (TP4, B300), this made a `steps=0` step 7–16% slower than a decode step without speculative decoding at the same batch size. It removed most of the reason to fall back to `steps=0` at high load.",
        "kind": "原文摘录"
      },
      {
        "section": "Speed Tests and Profiling / Accuracy Tests",
        "excerpt": "B300 GLM-5.3-Flash NVFP4 TP4，AR/旧steps0/新steps0：B128 11.39/12.23/11.64ms，B256 15.83/17.62/16.05，B448 22.49/25.99/22.67。GSM8K c300 AR556/600、adaptive+change548/600，c4 90/100→93/100；55 H200 kernel测试通过。",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/50966",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · python/sglang/kernels/ops/attention/linear/kda_replayssm_spec_decode.py; python/sglang/srt/layers/attention/linear/kernels/kda_triton.py",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/50966/files",
        "excerpt": "EAGLE-family且draft_token_num=1时verify改用原位decode写state，commit按同一predicate跳过fold；仍保留tracking，ragged layout不走该路径，避免两次更新。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 B300、H200；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "batch448 AR22.49ms，steps0 25.99→22.67ms；batch128 12.23→11.64ms（AR11.39）。",
      "conditions": "B300、GLM-5.3-Flash NVFP4 TP4；v0.5.23 backport组合。",
      "limits": "仅特定ReplaySSM路径；草稿权重/KV驻留未解决，main端到端测量未完成。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:Leviathan et al.": {
    "kind": "paper",
    "title": "Fast Inference from Transformers via Speculative Decoding",
    "href": "https://proceedings.mlr.press/v202/leviathan23a.html",
    "summary": "标准精确推测采样的概率合同。",
    "problem": "目标串行采样昂贵，但草稿预测错误不能改变目标输出分布。",
    "method": "小模型沿实际条件q生成γ个候选；target并行计算每个候选位置及下一位置p，按min(1,p/q)逐个接纳；首拒绝从归一化正残差采样，全接受则从target下一位置采样。",
    "outcome": "论文T5-XXL对标准T5X报告2–3×加速；Algorithm1保证目标采样分布保持。分布等价不意味着随机seed逐token相同；变更候选筛选或proposal law须重新证明，iid近似不能当作真实动态接受模型。",
    "locator": "§2.3 Algorithm1；§3.1–3.2 Eq1/Lemma3.3；Appendix A.1",
    "venue": "ICML 2023",
    "readDepth": "论文机制与实验",
    "authors": [
      "Yaniv Leviathan",
      "Matan Kalman",
      "Yossi Matias"
    ],
    "fullTitle": "Fast Inference from Transformers via Speculative Decoding",
    "review": {
      "result": "论文T5-XXL对标准T5X报告2–3×加速；Algorithm1保证目标采样分布保持。",
      "conditions": "原论文模型与T5X基线；理论期望公式采用独立同分布简化；采样分布含实际temperature等变换。",
      "limits": "分布等价不意味着随机seed逐token相同；变更候选筛选或proposal law须重新证明，iid近似不能当作真实动态接受模型。"
    },
    "evidenceRefs": [
      {
        "section": "§2.3 Algorithm1",
        "excerpt": "先采q再按p/q接受，首拒绝采正残差，全部通过采bonus。",
        "sourceUrl": "https://proceedings.mlr.press/v202/leviathan23a/leviathan23a.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.1–3.2 Eq1/Lemma3.3",
        "excerpt": "iid几何期望与总变差接受率。",
        "sourceUrl": "https://proceedings.mlr.press/v202/leviathan23a/leviathan23a.pdf",
        "kind": "原文数据摘要"
      },
      {
        "section": "Appendix A.1",
        "excerpt": "单token概率守恒证明。",
        "sourceUrl": "https://proceedings.mlr.press/v202/leviathan23a/leviathan23a.pdf",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "串行自回归目标采样，使用较廉价的近似模型。",
      "impact": "直接采用草稿候选会改变目标分布。",
      "designs": [
        {
          "title": "概率质量守恒",
          "mechanism": "接受质量q(x)min(1,p/q)=min(p,q)，拒绝总质量恰为Σ(p−q)_+，两者相加还原p。"
        },
        {
          "title": "每轮输出",
          "mechanism": "取首拒绝前缀与一个校正token；全接纳时额外bonus，输出1..γ+1。"
        },
        {
          "title": "成本模型",
          "mechanism": "iid接受率α假设下E[τ]=(1−α^(γ+1))/(1−α)，α=Σmin(p,q)；实际链条件相关时用prefix survival。"
        }
      ],
      "engineering": "不要求修改目标架构或训练；具体候选选择必须满足算法的实际分布前提。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "ICML原文 §§2–3、Algorithm1与Appendix A.1"
    }
  },
  "paper:Block Verification": {
    "kind": "paper",
    "title": "Block Verification Accelerates Speculative Decoding",
    "href": "https://arxiv.org/abs/2403.10444v3",
    "summary": "利用联合块概率改进接受和修正。",
    "problem": "逐 token 拒绝规则的局部决策限制同轮输出，即使目标已计算候选块分布。",
    "method": "利用多个位置的条件概率选择接受长度并构造匹配的残差修正。",
    "outcome": "论文报告相对逐 token 验证约5–8%墙钟收益；§6.2 H100 Vicuna、γ=8 的温度0.2/0.6/1.0对照为1.66%/4.24%/6.07%，greedy退化为逐token验证。理论最优性限固定长度外循环及给定提议条件，不代表任意树或动态筛选。",
    "locator": "arXiv v3 · Algorithm 2、Theorems 1–2、§6.1–6.2、Tables 1–2",
    "venue": "ICLR 2025",
    "readDepth": "论文机制与实验",
    "authors": [
      "Ziteng Sun",
      "Uri Mendlovic",
      "Yaniv Leviathan",
      "Asaf Aharoni",
      "Ahmad Beirami",
      "Jae Hun Ro",
      "Ananda Theertha Suresh"
    ],
    "fullTitle": "Block Verification Accelerates Speculative Decoding",
    "review": {
      "result": "PALM-2 实验平均墙钟加速2.30×→2.45×（+6.49%）；Vicuna Spec-Bench 温度0.2/0.6/1.0 相对TokenV +1.66%/+4.24%/+6.07%。",
      "conditions": "PALM-2实验见§6.1；Vicuna-7B-v1.3/68M、单H100、batch1、γ=8、max generation 1024、三次平均（Table 2）。",
      "limits": "温度0退化为逐token验证；定理依赖固定块外循环及给定提议条件，非任意树或动态选择的最优证明。"
    },
    "evidenceRefs": [
      {
        "section": "§3 Algorithm 2 / §4 Theorems 1–2",
        "sourceUrl": "https://arxiv.org/html/2403.10444v3",
        "excerpt": "联合整个候选块的接受随机性；在论文固定块外循环假设下保持目标分布，并最大化期望输出长度。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.1 Table 1 / Fig.5",
        "sourceUrl": "https://arxiv.org/html/2403.10444v3",
        "excerpt": "PALM-2 实验的一组平均 wall-clock speedup 由2.30×升到2.45×，相对增加6.49%；更长候选不一定更快。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.2 Table 2",
        "sourceUrl": "https://arxiv.org/html/2403.10444v3",
        "excerpt": "H100、batch1、Vicuna-7B/68M、γ=8、三次平均；温度0.2/0.6/1.0时相对TokenV的wall-clock增益1.66%/4.24%/6.07%。温度0退化为TokenV。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "目标已计算固定长度候选块的条件分布。",
      "impact": "局部逐 token 接受决策未最大化期望输出。",
      "designs": [
        {
          "title": "联合接受",
          "mechanism": "协调不同位置的接受随机性，依据全块条件概率确定接受长度"
        },
        {
          "title": "残差纠正",
          "mechanism": "匹配联合规则构造修正分布。"
        }
      ],
      "engineering": "适合固定块、给定提议的随机采样；温度为0时退化为逐 token 验证。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法、定理与实验表"
    }
  },
  "paper:SpecInfer": {
    "kind": "paper",
    "title": "SpecInfer",
    "href": "https://arxiv.org/abs/2305.09781v4",
    "summary": "共享祖先的候选树与路径验证。",
    "problem": "单链首次不匹配后无法利用其他延续，独立多链重复前缀计算。",
    "method": "小模型以扩展或合并产生候选树；按树拓扑构造attention mask，在一次target forward验证共享前缀的多分支；DFS更新缓存，分别实现greedy及多步随机验证。",
    "outcome": "Table3 LLaMA7B/68M宽5深8，Alpaca直接target sampling每轮1.87 tokens，MSS 2.38；其他任务约1.26–1.28×。Fig11树并行解码对sequence-based实现大batch最高1.8×。MSS比较固定树的验证进度，不是端到端相同比例加速；2024分布式实现能力与现代vLLM不同，不能外推当前基线。",
    "locator": "§§3–4.2；§4.3 Theorem4.2；§6.5–6.6 Fig11/Table3",
    "venue": "ASPLOS 2024",
    "readDepth": "论文机制与实验",
    "authors": [
      "Xupeng Miao",
      "Gabriele Oliaro",
      "Zhihao Zhang",
      "Xinhao Cheng",
      "Zeyu Wang",
      "Zhengxin Zhang",
      "Rae Ying Yee Wong",
      "Alan Zhu",
      "Lijie Yang",
      "Xiaoxiang Shi",
      "Chunan Shi",
      "Zhuoming Chen",
      "Daiyaan Arfeen",
      "Reyna Abhyankar",
      "Zhihao Jia"
    ],
    "fullTitle": "SpecInfer: Accelerating Generative Large Language Model Serving with Tree-based Speculative Inference and Verification",
    "review": {
      "result": "Table3 LLaMA7B/68M宽5深8，Alpaca直接target sampling每轮1.87 tokens，MSS 2.38；其他任务约1.26–1.28×。Fig11树并行解码对sequence-based实现大batch最高1.8×。",
      "conditions": "两节点各4张A10 24GB、100Gbps网络；主树扩展配置〈1,1,3,1,1,1,1,1〉，分布式与offloading基线单独设置。",
      "limits": "MSS比较固定树的验证进度，不是端到端相同比例加速；2024分布式实现能力与现代vLLM不同，不能外推当前基线。"
    },
    "evidenceRefs": [
      {
        "section": "§§3–4.2",
        "excerpt": "扩展/合并构树、拓扑mask及DFS KV更新。",
        "sourceUrl": "https://arxiv.org/html/2305.09781v4",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 Theorem4.2",
        "excerpt": "MSS按实际各小模型概率逐步验证，保证输出分布。",
        "sourceUrl": "https://arxiv.org/html/2305.09781v4",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.5–6.6 Fig11/Table3",
        "excerpt": "固定树比较MSS与naive sampling；Alpaca1.87→2.38，树attention单独实验最高1.8×。",
        "sourceUrl": "https://arxiv.org/html/2305.09781v4",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "多候选树在分布式生成系统中验证。",
      "impact": "单链不能覆盖其他延续，独立链重复计算前缀。",
      "designs": [
        {
          "title": "候选拓扑",
          "mechanism": "扩展树在每层指定分叉数，或合并多个小模型生成的序列，节点共享前缀。"
        },
        {
          "title": "树验证",
          "mechanism": "祖先拓扑mask使节点只依赖路径祖先；DFS复用和提交KV，避免重复验证共享前缀。"
        },
        {
          "title": "MSS",
          "mechanism": "逐个候选进行概率接受并更新剩余分布；Theorem4.2在算法前提下保证随机输出分布与target相同。"
        }
      ],
      "engineering": "后端须支持树 mask、位置索引和接受路径 KV 提交；不能仅替换候选生成器。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v4 §§3–6，tree attention、MSS定理与系统实验"
    }
  },
  "paper:Sequoia": {
    "kind": "paper",
    "title": "Sequoia",
    "href": "https://arxiv.org/abs/2402.12374v3",
    "summary": "硬件感知的树拓扑与采样验证。",
    "problem": "固定树拓扑不适应设备、验证预算与温度。",
    "method": "根据离线分支接受概率做树拓扑DP，按实际target verify成本及draft深度选择size/depth；节点兄弟无放回采样并维护剩余target分布。",
    "outcome": "Fig4固定验证算法的拓扑消融每轮token最高比独立序列多33%；固定拓扑另比较随机验证在不同温度下的收益。离线分支概率是近似，不是每请求真实接受分布；DP保证的是该模型下期望进度，硬件优化也不是任意runtime最优。",
    "locator": "§3.1 Algorithm1；§3.2 Algorithm2 / Appendix F.2.1；§4.1–4.2",
    "venue": "NeurIPS 2024",
    "readDepth": "论文机制与实验",
    "authors": [
      "Zhuoming Chen",
      "Avner May",
      "Ruslan Svirschevski",
      "Yuhsun Huang",
      "Max Ryabinin",
      "Zhihao Jia",
      "Beidi Chen"
    ],
    "fullTitle": "Sequoia: Scalable, Robust, and Hardware-aware Speculative Decoding",
    "review": {
      "result": "Fig4固定验证算法的拓扑消融每轮token最高比独立序列多33%；固定拓扑另比较随机验证在不同温度下的收益。",
      "conditions": "原文分别测试GPU常驻与offloading；设备、温度、target/draft组合需要分别标定。",
      "limits": "离线分支概率是近似，不是每请求真实接受分布；DP保证的是该模型下期望进度，硬件优化也不是任意runtime最优。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1 Algorithm1",
        "excerpt": "DP递推及离线概率输入。",
        "sourceUrl": "https://arxiv.org/html/2402.12374v3",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.2 Algorithm2 / Appendix F.2.1",
        "excerpt": "剩余分布与无放回采样；单候选optimal transport、cover性质。",
        "sourceUrl": "https://arxiv.org/html/2402.12374v3",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.1–4.2",
        "excerpt": "实测成本选择size/depth；分离拓扑和验证算法消融。",
        "sourceUrl": "https://arxiv.org/html/2402.12374v3",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "设备、验证预算、温度不同的树投机。",
      "impact": "固定树宽深未针对执行成本及采样适配。",
      "designs": [
        {
          "title": "树拓扑DP",
          "mechanism": "T[n,b]=max_m(T[n−m,b−1]+P[b]Tmax[m])，T[1,0]=1。分支接受概率固定且共享，离线计算。"
        },
        {
          "title": "设备代价优化",
          "mechanism": "以G(n,d)/(t(n)+d c)比较树大小和深度；t(n)及c由设备实测，固定拓扑允许CUDA graph。"
        },
        {
          "title": "随机验证",
          "mechanism": "拒绝后R←norm(max(R−D,0))，移除已拒候选并重新归一化D；D为空时在未拒绝词上均匀采样。"
        }
      ],
      "engineering": "论文 offloading 加速依赖权重驻留条件；常驻设备 serving 需重新比较。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v3 §§3–4，Algorithm1–2与分离消融"
    }
  },
  "paper:DForkTree": {
    "kind": "paper",
    "title": "DForkTree",
    "href": "https://arxiv.org/abs/2611.12356v2",
    "summary": "以分支历史 PMI 修正块草稿边缘分数，并在 GPU 构造固定预算树。",
    "problem": "块并行预测的边缘分数在偏离主链时不再对应实际分支前缀。",
    "method": "离线统计 target 生成文本的 n-gram，以实际分支前缀的 PMI 重加权逐位置候选并保留尾部概率；逐深度 GPU top-W 搜索取得固定候选集合内的代理最优树。各树方法共用闭式 GDN verifier。",
    "outcome": "32节点主表Qwen3.5-4B/9B平均4.07/4.75× AR。固定64节点/23位置：marginal515、bigram PMI543、trigram单权重550、fork-aware554 tok/s；0.7%差异置信区间含零。相对DDTree多接受0.60 token/轮，其中96%来自分叉及之后。 最优性限代理分数和top-M集合；链DFlash使用native verifier，端到端差异包含verifier。未测高并发；greedy逐token一致率约1/3（native DFlash亦如此），随机采样检查不等于任意验证规则证明。",
    "locator": "§3 Fig.2；§4.1–4.4, Eqs.(2–4), Proposition 4.3；§§5.1–5.4, Tables 1–2, Appendix B；Appendices A/B/I",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Zhicheng Zheng",
      "Cheng Zhang",
      "Chenkai Tang",
      "Tianxiang Zhao"
    ],
    "fullTitle": "DForkTree: Accelerating Speculative Decoding with Fork-Aware Block Diffusion Draft Trees",
    "review": {
      "result": "32节点主表Qwen3.5-4B/9B平均4.07/4.75× AR。固定64节点/23位置：marginal515、bigram PMI543、trigram单权重550、fork-aware554 tok/s；0.7%差异置信区间含零。相对DDTree多接受0.60 token/轮，其中96%来自分叉及之后。",
      "conditions": "SGLang0.5.22，RTX5090，batch1，BF16 Qwen3.5-4B/9B，848 prompts、最多2048输出；主表树基线块16、本法24；训练外统计100K目标响应，9B复用4B计数。",
      "limits": "最优性限代理分数和top-M集合；链DFlash使用native verifier，端到端差异包含verifier。未测高并发；greedy逐token一致率约1/3（native DFlash亦如此），随机采样检查不等于任意验证规则证明。"
    },
    "evidenceRefs": [
      {
        "section": "§3 Fig.2",
        "excerpt": "主链89%、刚分叉18%；re-anchor首token29%→84%；不同分组不可混算。",
        "sourceUrl": "https://arxiv.org/html/2611.12356v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.1–4.4, Eqs.(2–4), Proposition 4.3",
        "excerpt": "保留tail mass、PMI权重及GPU top-W精确代理搜索，闭式GDN状态提交。",
        "sourceUrl": "https://arxiv.org/html/2611.12356v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§§5.1–5.4, Tables 1–2, Appendix B",
        "excerpt": "匹配预算消融515/543/550/554；0.7% CI含0；主表块宽/链verifier有差异；96%增量来自分支。",
        "sourceUrl": "https://arxiv.org/html/2611.12356v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "Appendices A/B/I",
        "excerpt": "随机sampling interval核查、greedy BF16近tie差异；batch1，target生成语料及DFlash2仅offline。",
        "sourceUrl": "https://arxiv.org/html/2611.12356v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "基于块扩散的树候选。",
      "impact": "边缘预测分数无法准确表达离开主链后的条件概率。",
      "designs": [
        {
          "title": "分叉条件失配",
          "mechanism": "主链top1准确率89%，刚分叉18%；重跑草稿的首个后续token准确率29%→84%（不同分组）。说明错误与前缀条件有关，不只是模型容量。"
        },
        {
          "title": "PMI 重加权",
          "mechanism": "log q+λ log[P(c|a,b)/P(c)]，避免重复计入词频；保留top-M外的尾质量，首位置不修正。λ=0.3/0.6对应主链/分叉后；条件独立是假设，权重用于缓解偏差。"
        },
        {
          "title": "GPU 搜索与共享 verifier",
          "mechanism": "路径分数单调，逐深度保留 W≥B 个前缀可恢复全局top-B（固定候选及代理分布下）；批量查PMI、固定shape CUDA graph。各树对照共用祖先mask GDN与闭式commit，避免把状态kernel差异算作树评分增益。"
        }
      ],
      "engineering": "依赖目标历史、专用树验证与状态接口；边际 fork 权重收益需匹配预算比较。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "arXiv v2 正文 §§2–5、Appendices A–I（2026-11-12修订）"
    }
  },
  "paper:JetSpec": {
    "kind": "paper",
    "title": "JetSpec",
    "href": "https://arxiv.org/abs/2606.18394v5",
    "summary": "因果并行草稿改善树分支条件。",
    "problem": "AR 草稿有路径条件但随深度串行；块扩散草稿并行却难以获得分支条件概率。",
    "method": "用冻结target多层特征及block-causal draft representation训练并行头，soft-label forward KL对齐；一次前向产出深度分布，按分数best-first构树。",
    "outcome": "Qwen3-8B H100 greedy budget256，MATH500 9.64×、MT-Bench4.58× AR；serving H100 B1预算16→128为224→553.3 tok/s，B16最优预算32为3.81×、128降为2.80×；Table7 causal head对γ更稳健。表示因果不等于真实分支条件概率；同深度分布仍共享。T1实验不是任意构树/随机规则正确性证明；训练数据、loss与架构共同影响收益。",
    "locator": "§3.2 Eqs.(3–4)；§3.3–3.4；§4.3 Table 11 / §4.4 Tables 6–7",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Lanxiang Hu",
      "Zhaoxiang Feng",
      "Yulun Wu",
      "Haoran Yuan",
      "Yujie Zhao",
      "Yu-Yang Qian",
      "Bojun Wang",
      "Peng Zhao",
      "Daxin Jiang",
      "Yibo Zhu",
      "Tajana Rosing",
      "Hao Zhang"
    ],
    "fullTitle": "JetSpec: Breaking the Scaling Ceiling of Speculative Decoding with Parallel Tree Drafting",
    "review": {
      "result": "Qwen3-8B H100 greedy budget256，MATH500 9.64×、MT-Bench4.58× AR；serving H100 B1预算16→128为224→553.3 tok/s，B16最优预算32为3.81×、128降为2.80×；Table7 causal head对γ更稳健。",
      "conditions": "Qwen3-8B/30B-A3B non-thinking；主结果及vLLM serving为不同配置，Table6 target regenerated对照原corpus。",
      "limits": "表示因果不等于真实分支条件概率；同深度分布仍共享。T1实验不是任意构树/随机规则正确性证明；训练数据、loss与架构共同影响收益。"
    },
    "evidenceRefs": [
      {
        "section": "§3.2 Eqs.(3–4)",
        "excerpt": "block-causal mask只作用于draft hidden states，位置表示融合先前表示。",
        "sourceUrl": "https://arxiv.org/html/2606.18394v5",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.3–3.4",
        "excerpt": "target-aligned序列训练与forward KL；用one-pass depth distribution建树。",
        "sourceUrl": "https://arxiv.org/html/2606.18394v5",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 Table 11 / §4.4 Tables 6–7",
        "excerpt": "B16 budget32优于128；模型重生成监督明显优于原corpus；causal head在不同γ下更稳健。",
        "sourceUrl": "https://arxiv.org/html/2606.18394v5",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "并行草稿需要构造分支条件候选。",
      "impact": "AR 路径条件与块并行效率难以兼得。",
      "designs": [
        {
          "title": "表示级因果",
          "mechanism": "draft位置i可见prefix和前面位置的hidden representations，不能看后续；不是对每条已采样实际分支逐步前向。"
        },
        {
          "title": "目标对齐训练",
          "mechanism": "target regenerated continuations、anchor block及soft-label forward KL；Table6对照同数据混合的原corpus监督。"
        },
        {
          "title": "树扩展与验证",
          "mechanism": "一次计算的深度分布用于多个分支，best-first预算构树；target tree attention验证；采样时需核对实际诱导的proposal law。"
        }
      ],
      "engineering": "需要专门训练草稿与相应树执行器；作者项目的单流高预算不代表在线容量。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v5 §§3.2–3.4、4.2–4.4、树构造与serving对照"
    }
  },
  "paper:DistillSpec": {
    "kind": "paper",
    "title": "DistillSpec",
    "href": "https://proceedings.iclr.cc/paper_files/paper/2024/hash/8766fbc68e1ed1cdef712ce273e0a363-Abstract-Conference.html",
    "summary": "按草稿实际访问分布改善目标对齐。",
    "problem": "一般语言建模训练与投机草稿访问的前缀和采样分布不完全一致。",
    "method": "以draft自产序列做on-policy KD，优化与target的分布对齐；TVD与单步接受率有直接关系，但实际蒸馏divergence和解码策略需联合选择。",
    "outcome": "GSM8K蒸馏后迁移23个BBH reasoning任务，greedy速度比1.93→2.21×，non-greedy1.78→2.02×；T5-Small迁移T5-XXL较标准SD快7–37%。TVD理论与块效率的iid近似不总一致；有损SD和更换/蒸馏target的收益不能列为无损draft训练增益。",
    "locator": "§4 Theorem4.1；§5.1 Fig3；§5.2–5.3",
    "venue": "ICLR 2024",
    "readDepth": "论文机制与实验",
    "authors": [
      "Yongchao Zhou",
      "Kaifeng Lyu",
      "Ankit Singh Rawat",
      "Aditya Krishna Menon",
      "Afshin Rostamizadeh",
      "Sanjiv Kumar",
      "Jean-François Kagy",
      "Rishabh Agarwal"
    ],
    "fullTitle": "DistillSpec: Improving Speculative Decoding via Knowledge Distillation",
    "review": {
      "result": "GSM8K蒸馏后迁移23个BBH reasoning任务，greedy速度比1.93→2.21×，non-greedy1.78→2.02×；T5-Small迁移T5-XXL较标准SD快7–37%。",
      "conditions": "原始预印本；T5模型、多个任务，target logits白盒蒸馏。",
      "limits": "TVD理论与块效率的iid近似不总一致；有损SD和更换/蒸馏target的收益不能列为无损draft训练增益。"
    },
    "evidenceRefs": [
      {
        "section": "§4 Theorem4.1",
        "excerpt": "on-policy data的接受率下界与TVD。",
        "sourceUrl": "https://arxiv.org/abs/2310.08461",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.1 Fig3",
        "excerpt": "target/draft生成训练数据，BBH迁移。",
        "sourceUrl": "https://arxiv.org/abs/2310.08461",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.2–5.3",
        "excerpt": "divergence按任务调参；区分lossy lenience。",
        "sourceUrl": "https://arxiv.org/abs/2310.08461",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "草稿模型蒸馏及不同采样任务。",
      "impact": "普通训练分布与实际草稿前缀、目标采样不一致。",
      "designs": [
        {
          "title": "对齐目标",
          "mechanism": "单步接受质量Σmin(p,q)=1−TVD；训练目标是draft-target兼容性而非draft独立任务分数。"
        },
        {
          "title": "On-policy",
          "mechanism": "小draft生成训练前缀，target提供logits；Theorem4.1以on-policy TVD loss约束sequence-level接受率。"
        },
        {
          "title": "训练配方",
          "mechanism": "按任务、greedy/non-greedy选择divergence；实验直接优化TVD通常并非最好，分别比较有损宽松验证。"
        }
      ],
      "engineering": "适用于可重新训练的草稿；目标也被蒸馏的组合不等于固定目标无损收益。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "原始预印本 §§4–5、Theorem4.1与迁移消融"
    }
  },
  "paper:REAL Loss": {
    "kind": "paper",
    "title": "REAL Loss",
    "href": "https://arxiv.org/abs/2611.14399",
    "summary": "直接优化实际随机采样的期望接受长度。",
    "problem": "逐位置 token loss 或代理块目标未必优化真实 propose-and-accept 前缀生存率。",
    "method": "按真实propose-and-accept路径质量计算EAL；用path weights校正WTV忽略分支的偏差，Rao–Blackwellize末位置降低梯度方差，结合辅助CE训练。",
    "outcome": "Table 1九任务五种子：REAL 4.792、无RB 4.791、DBLast 4.749、static LK4.740、WTV4.715、VSD4.657。RB aggregate梯度方差降低52–58%；greedy static LK4.544略高于REAL4.537。平均AL差距小；无RB在T1几乎等效，主要贡献在方差及跨温度；未给出对应端到端加速，不能宣称打败完整部署的其他drafter。",
    "locator": "§3.1 Eq.(13)；§3.2–3.5 Eqs.(14–19)；§4.2 Table 1 / §4.4 Table 3",
    "venue": "arXiv 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Yu Tian"
    ],
    "fullTitle": "REAL Loss: Optimizing Real Expected Acceptance Length for Speculative Decoding",
    "review": {
      "result": "Table 1九任务五种子：REAL 4.792、无RB 4.791、DBLast 4.749、static LK4.740、WTV4.715、VSD4.657。RB aggregate梯度方差降低52–58%；greedy static LK4.544略高于REAL4.537。",
      "conditions": "Qwen3.6-35B-A3B + Domino；统一loss级重实现与辅助CE，三epoch、五种子，随机 serving。",
      "limits": "平均AL差距小；无RB在T1几乎等效，主要贡献在方差及跨温度；未给出对应端到端加速，不能宣称打败完整部署的其他drafter。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1 Eq.(13)",
        "excerpt": "反例真实EAL梯度+.20、WTV−.12，说明分支质量重加权可能反转梯度。",
        "sourceUrl": "https://arxiv.org/html/2611.14399v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.2–3.5 Eqs.(14–19)",
        "excerpt": "真实接受路径质量、path weighting、条件边际化与辅助CE。",
        "sourceUrl": "https://arxiv.org/html/2611.14399v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.2 Table 1 / §4.4 Table 3",
        "excerpt": "随机AL 4.792 vs 4.791/4.749等；greedy static LK略优；RB aggregate variance降低52–58%。",
        "sourceUrl": "https://arxiv.org/html/2611.14399v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "随机推测采样中的草稿训练。",
      "impact": "逐位置损失与真正的接受前缀期望不一致。",
      "designs": [
        {
          "title": "协方差偏差",
          "mechanism": "WTV将幸存质量按目标路径分布重新分配，而真实路径质量为∏min(p,q)；Eq.13反例在θ=.5目标值同为.96，但梯度+.20与−.12。"
        },
        {
          "title": "真实路径估计",
          "mechanism": "用目标样本与路径重要性权重估计尾和EAL，保留实际接受路径依赖；条件边际化最后位置得到branch estimator。"
        },
        {
          "title": "训练损失",
          "mechanism": "λ(1−J_branch/γ)+(1−λ)CE；训练结构与推理不改，验证真实随机接受而非单token准确率。"
        }
      ],
      "engineering": "需训练目标与实际 verifier 匹配；当前对照控制草稿结构，未直接给出端到端吞吐增益。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "§3 目标推导与§4.2、4.4 消融"
    }
  },
  "paper:NanoSpec": {
    "kind": "paper",
    "title": "NanoSpec",
    "href": "https://proceedings.mlr.press/v306/chen26fm.html",
    "summary": "利用词表局部性降低草稿输出投影成本。",
    "problem": "大词表 LM Head 投影在多步草稿中重复执行，局部候选通常只需要少量词元。",
    "method": "每步构建极小active vocabulary，结合prompt/prefill高概率词与前轮draft tree及target验证top tokens；GPU resident滑动窗口及异步gather将稀疏weight读取转换为dense LM Head。",
    "outcome": "v2 Table3：Llama3.1-8B EAGLE3 362.2→430.0 tok/s，接受长度均4.25；Llama3.2-1B 739.6→944.8，AL 3.45→3.39。Table5异步gather完整项394.6（正文写392.7，原文内部不一致），无异步364.1。 Table5与正文数字不一致，保留两值；词表裁剪改变实际q；异步gather是否完全隐藏取决于硬件、batch与backbone时长。70B+ verify占比增大后Amdahl限制收益；会议PDF未逐页对照。",
    "locator": "arXiv v2 §§3–5、Tables 3/5/6",
    "venue": "ICML 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Zhiyang Chen",
      "Daliang Xu",
      "Yinyuan Zhang",
      "Chenghua Wang",
      "Mengwei Xu",
      "Yun Ma"
    ],
    "fullTitle": "NanoSpec: Accelerating Speculative Decoding using Minimalist In-Context Vocabularies",
    "review": {
      "result": "v2 Table3：Llama3.1-8B EAGLE3 362.2→430.0 tok/s，接受长度均4.25；Llama3.2-1B 739.6→944.8，AL 3.45→3.39。Table5异步gather完整项394.6（正文写392.7，原文内部不一致），无异步364.1。",
      "conditions": "arXiv v2正式题名，与ICML摘要对应；Table3七任务均值，Table5 Llama3.1-8B SpecBench消融。",
      "limits": "Table5与正文数字不一致，保留两值；词表裁剪改变实际q；异步gather是否完全隐藏取决于硬件、batch与backbone时长。70B+ verify占比增大后Amdahl限制收益；会议PDF未逐页对照。"
    },
    "evidenceRefs": [
      {
        "section": "ICML 2026摘要",
        "sourceUrl": "https://proceedings.mlr.press/v306/chen26fm.html",
        "kind": "原文数据摘要",
        "excerpt": "正式摘要报告超过40倍词表缩减、平均draft time下降51.6%、EAGLE2/3端到端1.17–1.29×。"
      },
      {
        "section": "§3.2–3.3",
        "excerpt": "prompt/prefill与动态草稿/验证候选联合词表；GPU状态与双stream gather。",
        "sourceUrl": "https://arxiv.org/html/2605.26444v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "Table3",
        "excerpt": "EAGLE3 8B 362.2→430.0 tok/s，AL4.25不变；1B 739.6→944.8，AL3.45→3.39。",
        "sourceUrl": "https://arxiv.org/html/2605.26444v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.5 Table5",
        "excerpt": "313.3/351.4/364.1/394.6 tok/s；正文末句写392.7，保留原文差异。",
        "sourceUrl": "https://arxiv.org/html/2605.26444v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.6 Table6 / §5",
        "excerpt": "FP16 8B单配置额外24.02MB，随batch线性增长；大target verify主导限制总体收益。",
        "sourceUrl": "https://arxiv.org/html/2605.26444v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "多步草稿重复执行大词表输出投影。",
      "impact": "局部候选只需少量词元，完整投影造成冗余。",
      "designs": [
        {
          "title": "动态词表",
          "mechanism": "维护候选token stream；加入draft tree所有不同词及target验证top-K，不只加入已接受token；滑窗保持时序局部性。"
        },
        {
          "title": "设备端更新",
          "mechanism": "GPU bitmap及无锁CUDA kernel去重与维护active index，避免CPU同步。"
        },
        {
          "title": "异步投影",
          "mechanism": "在draft backbone计算期间收集所需W_head行到连续缓冲，再dense GEMM；与naive indexed GEMM区分。"
        }
      ],
      "engineering": "词表映射与实际 proposal distribution 必须一致；不同硬件实现需验证。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "arXiv v2 §§3–5、Tables 3/5/6、ICML摘要"
    }
  },
  "paper:Saguaro": {
    "kind": "paper",
    "title": "Speculative Speculative Decoding (Saguaro)",
    "href": "https://proceedings.iclr.cc/paper_files/paper/2026/hash/1b96f01343ff10150e6719eb163e1536-Abstract-Conference.html",
    "summary": "预测验证结果，提前生成下一轮候选。",
    "problem": "下一轮草稿依赖当前目标验证结果，草稿内部并行并不能消除轮间依赖。",
    "method": "在独立draft设备上预测target验证的接受长度及bonus，预先生成各可能结果后的下一轮草稿；命中cache即返回，miss按batch选择fallback。",
    "outcome": "原文报告最高2×优化SD、5× AR；不同温度比较几何与均匀fan-out，平均相对最强SD约+30%。额外GPU和缓存构建消耗必须计入；概率最优fan-out依赖power-law/iid近似；采样downweight不能沿用未变更的q。",
    "locator": "§4.1 Theorem12；§4.2 Definition14/Theorem15；§4.3 Theorem17 / §5",
    "venue": "ICLR 2026",
    "readDepth": "论文机制与实验",
    "authors": [
      "Tanishq Kumar",
      "Tri Dao",
      "Avner May"
    ],
    "fullTitle": "Speculative Speculative Decoding",
    "review": {
      "result": "原文报告最高2×优化SD、5× AR；不同温度比较几何与均匀fan-out，平均相对最强SD约+30%。",
      "conditions": "独立draft硬件；主实验Llama3.1-70B TP4 H100、Llama3.2-1B独立H100，四任务；另扫batch/温度。",
      "limits": "额外GPU和缓存构建消耗必须计入；概率最优fan-out依赖power-law/iid近似；采样downweight不能沿用未变更的q。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1 Theorem12",
        "excerpt": "几何fan-out与全接受端点。",
        "sourceUrl": "https://arxiv.org/html/2603.03251v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.2 Definition14/Theorem15",
        "excerpt": "top-F概率downweight与残差命中。",
        "sourceUrl": "https://arxiv.org/html/2603.03251v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 Theorem17 / §5",
        "excerpt": "batch相关fallback与实际设备对照。",
        "sourceUrl": "https://arxiv.org/html/2603.03251v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "当前验证与下一轮草稿存在同请求跨轮依赖。",
      "impact": "轮内并行仍无法消除下一轮草稿等待。",
      "designs": [
        {
          "title": "验证结果缓存",
          "mechanism": "按接受长度k分配预测bonus fan-out，几何衰减且全接受端点特殊；在假设下优化命中率，不增加当前target验证树。"
        },
        {
          "title": "Cache-aware采样",
          "mechanism": "降低top-F已缓存词的proposal概率，增加其残差质量及bonus命中率；实际q参与精确RS，acceptance与cache hit权衡。"
        },
        {
          "title": "Fallback",
          "mechanism": "低batch可用精确较慢primary，超过b*选择快速backup，避免大batch单miss使所有请求等待。"
        }
      ],
      "engineering": "依赖可管理的额外计算及缓存；不等同跨请求流水。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3–5、Theorems12/15/17和系统边界"
    }
  },
  "paper:WISP": {
    "kind": "paper",
    "title": "WISP",
    "href": "https://arxiv.org/abs/2601.11652v2",
    "summary": "异构端云草稿与云端验证批调度。",
    "problem": "边缘草稿和云端目标解耦后，通信、验证干扰及 SLO 成为独立成本。",
    "method": "边缘设备运行草稿、集中GPU做verifier；预测首次拒绝以提前停止无效草稿，验证batch同时满足内存预算和各请求SLO deadline，优先紧急EDF再按utility填充。",
    "outcome": "Table2 Qwen3-32B Class4容量WISP86、central41、SLED21设备；Table3 goodput631.86/326.12/170.82 tokens/s。容量指满足SLO设备数，不是单GPU并发；SLED无prefix caching形成基线差异；非同设备SD比较。",
    "locator": "§4.1；§4.2–4.3 Algorithm1/Eqs15–16；§5.2 Tables2–3",
    "venue": "PACM/POMACS 2026 (SIGMETRICS)",
    "readDepth": "论文机制与实验",
    "authors": [
      "Xiangchen Li",
      "Jiakun Fan",
      "Qingyuan Wang",
      "Dimitrios Spatharakis",
      "Saeid Ghafouri",
      "Hans Vandierendonck",
      "Deepu John",
      "Bo Ji",
      "Ali R. Butt",
      "Dimitrios S. Nikolopoulos"
    ],
    "fullTitle": "WISP: Waste- and Interference-Suppressed Distributed Speculative LLM Serving at the Edge via Dynamic Drafting and SLO-Aware Batching",
    "review": {
      "result": "Table2 Qwen3-32B Class4容量WISP86、central41、SLED21设备；Table3 goodput631.86/326.12/170.82 tokens/s。",
      "conditions": "边缘/集中异构部署；SLO classes2/4/6/8 tokens/s，按端到端token速度判违约，goodput仅统计verified committed tokens。",
      "limits": "容量指满足SLO设备数，不是单GPU并发；SLED无prefix caching形成基线差异；非同设备SD比较。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1",
        "excerpt": "拒绝预测器与过度草稿成本。",
        "sourceUrl": "https://arxiv.org/html/2601.11652v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.2–4.3 Algorithm1/Eqs15–16",
        "excerpt": "deadline及memory约束，EDF与utility贪心。",
        "sourceUrl": "https://arxiv.org/html/2601.11652v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.2 Tables2–3",
        "excerpt": "Class4设备数86/41/21及系统goodput。",
        "sourceUrl": "https://arxiv.org/html/2601.11652v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "边缘草稿和云端目标解耦的网络服务。",
      "impact": "跨网络传输、验证干扰及 SLO 共同影响容量。",
      "designs": [
        {
          "title": "拒绝预测",
          "mechanism": "二分类预测候选被拒绝的可能性，停止后续无效draft；错判的机会成本与额外计算分开。"
        },
        {
          "title": "SLO约束调度",
          "mechanism": "每个dispatch对tentative batch估计显存、完成时刻及最早deadline；EDF先接关键请求，再utility greedy填充，非全局最优。"
        },
        {
          "title": "验证引擎",
          "mechanism": "批量一步验证、分页KV与prefix cache复用；系统收益也来自减少基线的prefix重复计算。"
        }
      ],
      "engineering": "适用于端云网络架构，非 TP/EP collective 方案。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v2 §§4–5，Algorithm1、容量和goodput定义"
    }
  },
  "paper:EfficientRollout": {
    "kind": "paper",
    "title": "EfficientRollout",
    "href": "https://arxiv.org/abs/2606.18967",
    "summary": "适应持续更新的 RL policy 与长尾 rollout。",
    "problem": "训练中的 policy 不断更新，固定 drafter 会漂移；rollout 批次逐渐缩小。",
    "method": "每训练step从当前policy通过W4 RTN刷新自草稿，按B/S与block efficiency校准roofline判断何时由AR转入SD；训练步间依照τ反馈与patience调整γ。",
    "outcome": "Qwen2.5-7B AR→EfficientRollout rollout82.4→62.4s、step132.6→111.9s；14B always-on quantized SD反慢126.6→131.4s，完整方法104.9s；Llama3.1-8B rollout126.4→112.2s。不是通用线上动态反复启停；每训练step刷新有成本。Fig.5固定γ5/11对照分别−13.5/−11.8%，自适应−19.6%，与主表不同实验。",
    "locator": "§4.1–4.3 Algorithm 1；§5.2 Table 2；§5.3 Figs.4–5",
    "venue": "NeurIPS 2026（v2注明接收）",
    "readDepth": "论文机制与实验",
    "authors": [
      "Minseo Kim",
      "Minjae Lee",
      "Seunghyuk Oh",
      "Kevin Galim",
      "Donghoon Kim",
      "Coleman Hooper",
      "Harman Singh",
      "Amir Gholami",
      "Hyung Il Koo",
      "Wonjun Kang"
    ],
    "fullTitle": "EfficientRollout: System-Aware Self-Speculative Decoding for RL Rollouts",
    "review": {
      "result": "Qwen2.5-7B AR→EfficientRollout rollout82.4→62.4s、step132.6→111.9s；14B always-on quantized SD反慢126.6→131.4s，完整方法104.9s；Llama3.1-8B rollout126.4→112.2s。",
      "conditions": "veRL AR对照，Qwen2.5-7B/14B、Llama3.1-8B；Table 2包括量化准备时间。",
      "limits": "不是通用线上动态反复启停；每训练step刷新有成本。Fig.5固定γ5/11对照分别−13.5/−11.8%，自适应−19.6%，与主表不同实验。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1–4.3 Algorithm 1",
        "excerpt": "RTN W4当前policy、roofline(B,S,τ,γ)选择AR→SD、patience长度更新。",
        "sourceUrl": "https://arxiv.org/html/2606.18967v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.2 Table 2",
        "excerpt": "7B rollout−24.2%、step−15.6%；14B常开自草稿+3.8%时延、完整方法−17.1%；量化准备1.3/2.6s。",
        "sourceUrl": "https://arxiv.org/html/2606.18967v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.3 Figs.4–5",
        "excerpt": "仅关闭早期6–11%步骤就改善rollout；固定γ与自适应消融，不等于主表。",
        "sourceUrl": "https://arxiv.org/html/2606.18967v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "RL rollout 中 policy 更新与 active batch 缩小。",
      "impact": "固定草稿可能与更新后的 policy 失配，长尾阶段最优策略改变。",
      "designs": [
        {
          "title": "及时刷新自草稿",
          "mechanism": "每训练step对FFN和QKVO权重量化，减少rollout尾部权重读；避免外部drafter随policy更新失配。"
        },
        {
          "title": "一次性regime toggle",
          "mechanism": "根据B、S、τ、γ预测收益，早期大batch AR，进入有利长尾后开启SD，Algorithm 1不反复关闭。"
        },
        {
          "title": "训练步级长度调整",
          "mechanism": "有序γ集合、上下阈值与连续P步patience；随RL策略变尖锐、接受提高选择更长草稿。"
        }
      ],
      "engineering": "适用于 RL rollout；与静态在线服务的 SLO goodput 不同。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v2 §4、Table 2、§5.3 机制和控制消融"
    }
  },
  "vllm-ascend#23324": {
    "kind": "pr",
    "title": "vLLM-Ascend #23324 · MegaTree 树形验证",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23324",
    "status": "开放",
    "summary": "NPU 树构建、祖先 mask 与路径提交。",
    "problem": "树节点需要独立 KV slot、深度位置和合法 GDN/conv 状态。",
    "method": "DFlash2 codebook 打分、best-first 固定节点预算、祖先 mask、tree-aware Triton 递推与 KV compact；草稿和目标分别捕获 ACLGraph。",
    "outcome": "A3 Qwen3.8-27B+DFlash2 BS1 FULL_DECODE_ONLY，GSM8K 线性K15 148.37→树预算32 189.77 tok/s；MRCR 50.07→51.15，接近线性K7 51.16。当前greedy、PP/CP=1，非随机树验证证明。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 23324,
    "fullTitle": "[Feature][Spec Decode] Add Tree Speculative Decoding on Ascend",
    "sourceRevision": "8ac2b98b8ef34f56f2cacb89284777ed8210dc53",
    "evidenceRefs": [
      {
        "section": "What this PR does / why we need it?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23324",
        "excerpt": "- **Reduce decode preparation overhead.** Fuse target input preparation into one Triton launch for decode-only tree batches and use FA3 device-side attention tiling for eligible DFlash2 drafts.",
        "kind": "原文摘录"
      },
      {
        "section": "How was this patch tested?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23324",
        "excerpt": "Default configuration: Qwen3.8-27B+DFlash2 on A3, BS=1, 100 samples per dataset, FULL_DECODE_ONLY mode, max_model_len=2048",
        "kind": "原文摘录"
      },
      {
        "section": "3. Concurrency Performance",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23324",
        "excerpt": "**gsm8k** , num speculative tokens=15, tree node budget=32, TP=4",
        "kind": "原文摘录"
      },
      {
        "section": "1. Multi-Dataset Performance / tree node budget ablation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23324",
        "excerpt": "GSM8K线性K15/树预算32：148.37/189.77 tok/s；树预算16/64为186.18/154.65。MRCR线性K7/K15/树32为51.16/50.07/51.15 tok/s。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm_ascend/core/tree_scheduler.py; vllm_ascend/attention/attention_mask.py; vllm_ascend/ops/gdn.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23324/files",
        "excerpt": "树预算与draft深度分离，scheduler按树width留token/KV空间；显式祖先visibility mask、GDN indexed verify和专用draft FA3共同实现。配置限制BF16 Qwen3.x hybrid + DFlash2 K15且PP/CP=1。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A3 · Tree",
      "basis": "A3 Qwen3.8-27B+DFlash2、FULL_DECODE_ONLY；greedy、PP/CP=1。"
    },
    "review": {
      "result": "GSM8K线性K15 148.37→树预算32 189.77 tok/s；MRCR 50.07→51.15，近似线性K7 51.16。",
      "conditions": "A3、Qwen3.8-27B+DFlash2、BS1、FULL_DECODE_ONLY。",
      "limits": "当前greedy、PP/CP=1；非随机树验证证明。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#23193": {
    "kind": "pr",
    "title": "vLLM-Ascend #23193 · DFlash2 anchor-first query width",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23193",
    "status": "已合并",
    "summary": "修复 packed batch 中 grouped conv 跨请求读取。",
    "problem": "anchor-first 实际K行，原实现按fill-in K+1分组，导致请求间 hidden states 混合。",
    "method": "从配置解析实际 query width 并校验冲突，保留fill-in K+1，增加跨请求隔离回归。",
    "outcome": "当前 PR 正文：vLLM v0.34.0 定向 UT 17 passed/2 skipped、广泛 CPU UT 3943 passed；vLLM c410543d 定向 UT 19 passed、广泛 CPU UT 3950 passed。A3 上既有等价修订 Qwen3-4B K7 TP1 c4 两波8/8与单请求输出一致；Qwen3.8-27B 被非投机 GDN baseline 错误阻塞。非性能优化。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm-ascend",
    "number": 23193,
    "fullTitle": "[BugFix] Fix DFlash2 grouped conv block_size for anchor-first query layout",
    "mergedAt": "2026-12-01T02:49:35Z",
    "sourceRevision": "fa568d50a2c5731ce3d5264f4b6728002c08f15f",
    "evidenceRefs": [
      {
        "section": "What this PR does / why we need it?",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23193",
        "excerpt": "Previously, DFlash2Qwen3DecoderLayer.__init__ hardcoded block_size = 1 + num_speculative_tokens for DFlashGroupedConv.",
        "kind": "原文数据摘要"
      },
      {
        "section": "How was this patch tested? · Local/remote CPU dual-baseline verification",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23193",
        "excerpt": "v0.34.0: 17 passed, 2 skipped targeted; 3943 passed broad CPU UT. c410543d: 19 passed targeted; 3950 passed broad CPU UT.",
        "kind": "原文数据摘要"
      },
      {
        "section": "How was this patch tested? · Untested boundaries",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23193",
        "excerpt": "Qwen3.8-27B E2E was blocked by an unrelated baseline GDN kernel error",
        "kind": "原文摘录"
      },
      {
        "section": "关键实现 diff · vllm_ascend/models/qwen3_dflash2.py; vllm_ascend/attention/dsa_v1.py; vllm_ascend/ops/triton/dspark_swa_indices.py",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23193/files",
        "excerpt": "grouped conv block_size取实际num_query_tokens或anchor配置推导width而非一律K+1；SWA索引覆盖window+query width，kernel tile向上取2次幂而非直接使用384对齐宽度。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A3 · 前序版本验证",
      "basis": "A3/CANN 9.2.1 前一等价修订硬件 E2E 与最新 CPU 双基线；未将 blocked Qwen3.8 E2E 当作通过。"
    },
    "review": {
      "result": "v0.34.0 定向17 passed/2 skipped、广泛3943 passed；c410543d 定向19 passed、广泛3950 passed；既有硬件8/8一致。",
      "conditions": "CPU双基线验证（36ff0823，非GitHub CI）；前一等价修订A3/CANN9.2.1、Qwen3-4B K7 TP1 c4。",
      "limits": "Qwen3.8-27B E2E受非投机GDN基线错误阻塞；fresh CI E2E在PR正文中仍待完成。修复正确性而非性能。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#70590": {
    "kind": "pr",
    "title": "vLLM #70590 · 状态化 logits processor 的投机约束验证",
    "href": "https://github.com/vllm-project/vllm/pull/70590",
    "status": "开放",
    "summary": "补充 MRV2 状态化 logits processor 的投机解码文档、示例与GPU测试。",
    "problem": "现有文档不足以解释投机时每个候选行的上下文及状态化处理器如何按已提交和临时候选更新状态；已有示例拒绝投机模式。",
    "method": "补充文档、接口 docstring、ban_after_trigger 示例及 GPU 单测，描述行级前缀条件、被 mask 的候选处理和 post_update 状态维护。并非通用 verifier 算法修改。",
    "outcome": "GB10/CUDA13：OPT-125m ngram K3，三请求无禁用词违规，GPU单测3 passed；Qwen3.6 MTP2 greedy和T0.8示例均通过。负对照说明逐候选行约束的重要性；不是对所有随机采样模式的分布证明。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 70590,
    "fullTitle": "[Doc][Spec Decode] Document stateful custom logits processors under speculative decoding",
    "sourceRevision": "ceacf9ffab0ec19df5f97445c937329fcd7e6ca8",
    "evidenceRefs": [
      {
        "section": "Overview",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70590",
        "excerpt": "Documents how a stateful Model Runner V2 custom logits processor stays correct under speculative decoding",
        "kind": "原文摘录"
      },
      {
        "section": "Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70590",
        "excerpt": "GPU test: 3 passed in 4.04s; OPT-125m ngram: 900 drafts, 469 accepted, no banned token in 3 requests; Qwen3.6 MTP2 greedy and temperature 0.8: OK.",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · docs/features/custom_logitsprocs.md; examples/features/logits_processor/ban_after_trigger.py; tests/v1/sample/test_ban_after_trigger.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/70590/files",
        "excerpt": "明确K+1 logits行、局部position与已提交/暂定token历史；示例只从committed更新状态、分别mask draft行，测试slot回收/恢复。synthetic acceptance和forcing例外；拒绝batch-sharded sampling。接口契约/示例而非核心采样器新优化。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 CUDA；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "GPU测试3 passed；OPT-125m ngram K3三请求无禁用词违规；Qwen3.6 MTP2 greedy及T0.8示例均OK。",
      "conditions": "GB10/CUDA13；OPT-125m ngram K3及Qwen3.6-35B-A3B NVFP4 MTP2。",
      "limits": "文档/示例/测试改动，非通用运行时修复；非随机分布证明。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "sglang#34043": {
    "kind": "pr",
    "title": "SGLang #34043 · Radix hit 与 Hybrid short-conv 状态",
    "href": "https://github.com/sgl-project/sglang/pull/34043",
    "status": "已合并",
    "summary": "修复 DFlash/DSpark cache hit 恢复零卷积状态。",
    "problem": "Mamba tracking 被 prefill graph capture 条件错误限制，radix cache hit 恢复零 short-conv。",
    "method": "解除 speculative tracking guard，处理 capture warmup 与静态 buffer padding。",
    "outcome": "相同10.5K prompt、缓存8960，修复前fresh/resume logits差0.5–3.0且top1翻转，修复后逐步差0。选定70题SWE-bench子集不代表总体正确率。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "sgl-project/sglang",
    "number": 34043,
    "fullTitle": "[srt] Fix sconv state memory corruption on specdec",
    "mergedAt": "2026-08-09T13:42:54Z",
    "sourceRevision": "e06543e0887fdd4c56580ac16df2cdbaec8dd021",
    "evidenceRefs": [
      {
        "section": "Verification · fresh vs cache-resumed prefix",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/34043",
        "excerpt": "Byte-identical 10.5k-token prompts, cached=8960: pre-fix verify logits deviate 0.5–3.0, greedy top-1 flips; post-fix bit-identical at every step.",
        "kind": "原文数据摘要"
      },
      {
        "section": "Verification · SWE-bench subset",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/34043",
        "excerpt": "70-problem subset: DSpark reward 0.486 vs non-spec 0.471 on fixed build; pre-fix 0.257 vs 0.457.",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · python/sglang/srt/layers/attention/linear/inkling_sconv_backend.py; python/sglang/srt/model_executor/runner_utils/buffers.py",
        "sourceUrl": "https://github.com/sgl-project/sglang/pull/34043/files",
        "excerpt": "graph warmup使用inert track mask/index/length，replay复制有效tracking并清零无效和尾部行；避免fresh/resume状态污染，非性能PR。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend 待核验",
      "basis": "原始 PR 属于 sgl-project/sglang；尚无独立确认的 Ascend 支持证据。"
    },
    "review": {
      "result": "修复前fresh/resume logits差0.5–3.0且top1翻转；修复后逐步差0。",
      "conditions": "相同10.5K prompt、缓存8960；选定70题SWE-bench子集。",
      "limits": "选定子集不代表总体正确率。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#68677": {
    "kind": "pr",
    "title": "vLLM #68677 · 长历史 width-9 验证 split-KV",
    "href": "https://github.com/vllm-project/vllm/pull/68677",
    "status": "开放",
    "summary": "按上下文选择额外 target FULL graph。",
    "problem": "固定8枚草稿加anchor的9行验证在长历史和少量Q blocks时并行度不足。",
    "method": "指定SM90/GQA额外捕获split-KV图，活跃请求KV长度上界达到2048时选择；短请求保留原图。",
    "outcome": "H100 TP1 BF16，Qwen3-4B+DFlash2 batch5、3×256+2×4096，输出768.9→1033.5 tok/s；全短+1.1%且其他复测可负收益。变量宽度不在范围。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-01",
    "repository": "vllm-project/vllm",
    "number": 68677,
    "fullTitle": "[Perf] Select split-KV for long-context width-9 Triton verification",
    "sourceRevision": "e814a3f8f13a94a956584f5ea66d129a76e7ed11",
    "evidenceRefs": [
      {
        "section": "Claims and limitations · fixed width nine target graph",
        "excerpt": "H100 SM90 BF16 TP1，每cell四批中位数，含prefill；Qwen3-4B+DFlash2全短5×256 1830.6→1851.6 tok/s，3×256+2×4096 768.9→1033.5，3×256+2×16384 175.7→238.5；DeepSeek-R1-Distill-Llama-8B+EAGLE3混合长短+45.1%/+57.0%。2048是暂定KV cutoff，非通用阈值。",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68677",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff · vllm/v1/attention/backends/triton_attn.py; vllm/v1/worker/gpu/cudagraph_utils.py; vllm/v1/worker/gpu/model_runner.py",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/68677/files",
        "excerpt": "固定width9、32Q/8KV/128 head、BF16等资格下额外capture long-KV split-K图；replay按实际KV长度选图，限制max requests及3D临时空间。短请求不保证获益。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "原始 PR 正文提及 H100、B300；不构成 Ascend 支持证明。"
    },
    "review": {
      "result": "输出768.9→1033.5 tok/s；全短+1.1%且其他复测可负收益。；同模型3×256+2×16384为175.7→238.5 tok/s（+35.7%）。",
      "conditions": "H100 TP1 BF16、Qwen3-4B+DFlash2、batch5、3×256+2×4096。；含prefill的输出吞吐，每cell四批中位数。",
      "limits": "变量宽度不在范围。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:ECHO": {
    "kind": "paper",
    "title": "ECHO",
    "fullTitle": "ECHO: Elastic Speculative Decoding with Sparse Gating for High-Concurrency Scenarios",
    "href": "https://proceedings.mlr.press/v306/hu26ar.html",
    "venue": "ICML 2026",
    "authors": [
      "Xinyi Hu",
      "Yuhao Shen",
      "Zhang Baolin",
      "Hengxin Zhang",
      "Jun Dai",
      "Shuang Ge",
      "Chen Lei",
      "Yue Li",
      "Mingcheng Wan"
    ],
    "summary": "面向高并发的深宽预算调度。",
    "problem": "静态树浪费验证容量，动态树的判断误差与 kernel 适配会抵消收益。",
    "method": "把batch候选树看作super-tree，固定验证预算；在离线标定AUC高的少数depth做置信门控，低负载截深扩宽，高负载让出预算给其他高置信请求。",
    "outcome": "§5.3 Llama3.1-8B B256 dense gating10978 vs sparse11551 tok/s；Qwen3-235B固定阈值3046→depth-aware3207 tok/s（+5.3%）。离线阈值和置信漂移可能影响泛化；稀疏门控不是学习真实条件proposal分布；峰值5.35×非所有负载。",
    "locator": "§3.2 Eqs5–6；§3.3 Algorithm1；§5.3 Fig5",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "§5.3 Llama3.1-8B B256 dense gating10978 vs sparse11551 tok/s；Qwen3-235B固定阈值3046→depth-aware3207 tok/s（+5.3%）。",
      "conditions": "v1预印本，SGLang EAGLE3 backbone；重实现OPT-Tree/DDD作为对照；warmup按model-dataset标定。",
      "limits": "离线阈值和置信漂移可能影响泛化；稀疏门控不是学习真实条件proposal分布；峰值5.35×非所有负载。"
    },
    "evidenceRefs": [
      {
        "section": "§3.2 Eqs5–6",
        "excerpt": "max path score与AUC校准depth。",
        "sourceUrl": "https://arxiv.org/html/2604.09603v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.3 Algorithm1",
        "excerpt": "固定预算与优先级，低负载扩宽、高负载跨请求。",
        "sourceUrl": "https://arxiv.org/html/2604.09603v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.3 Fig5",
        "excerpt": "dense gate与fixed threshold的独立消融。",
        "sourceUrl": "https://arxiv.org/html/2604.09603v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "高并发下共享候选树验证容量。",
      "impact": "静态树浪费预算，复杂动态树可能增加调度成本。",
      "designs": [
        {
          "title": "稀疏门控",
          "mechanism": "累积路径log q，层confidence为exp(max path score)；warmup用accept/reject AUC选sweet spots并按depth标定阈值。"
        },
        {
          "title": "弹性分配",
          "mechanism": "优先延伸高置信请求，余量再扩宽截断树；满载时跨请求转移预算，低载时请求内扩宽。"
        },
        {
          "title": "执行约束",
          "mechanism": "固定总验证预算控制compute-bound开销，集成SGLang；区别于生成完整树再裁剪。"
        }
      ],
      "engineering": "作者使用 SGLang；其他后端需支持相应树形执行布局。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3–5，Algorithm1、深度门控和消融"
    }
  },
  "paper:D-cut": {
    "kind": "paper",
    "title": "D-cut",
    "fullTitle": "D-cut: Adaptive Verification Depth Pruning for Batched Speculative Decoding",
    "href": "https://arxiv.org/abs/2607.14647",
    "venue": "arXiv 2026",
    "authors": [
      "Tianyu Liu",
      "Yuhao Shen",
      "Rui Cen",
      "Junhan Shi",
      "Jiebin Zhang",
      "Guangshuo Qin",
      "Hong Liu",
      "Song Liu",
      "Guanghua Yu",
      "Jianchen Zhu"
    ],
    "summary": "跨请求分配验证深度。",
    "problem": "并行草稿能够廉价产生长候选，但高并发时接受率不同的请求争夺验证计算。",
    "method": "固定并行草稿长度，以逐位置 confidence 的前缀乘积估计边际进度；在四个离散全局验证预算中最大化预计进度/实测step代价。对随机提议的RS，改用因果shifted confidence并约束预算决策时机。",
    "outcome": "高并发平均加速1.26→1.65×，MoE最高3.0× AR；图2b同B16验证深度4→16，H20约16→36ms而H800约8→9ms。随机提议的RS证明依赖因果接纳（Appendix B），不能直接套用主文inclusive score的事后argmax；因果早停不保证全局最优；仍执行完整草稿，profile离散bucket。",
    "locator": "§3.2–3.3 Eqs.(2–5)；§4.1 / Fig.2b；Appendix B",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "高并发平均加速1.26→1.65×，MoE最高3.0× AR；图2b同B16验证深度4→16，H20约16→36ms而H800约8→9ms。",
      "conditions": "六个dense/MoE目标、H20节点，另测H800，5任务，主结果c32，扫c4–64；默认greedy draft与target-only verifier，§4.5改target温度为1。",
      "limits": "随机提议的RS证明依赖因果接纳（Appendix B），不能直接套用主文inclusive score的事后argmax；因果早停不保证全局最优；仍执行完整草稿，profile离散bucket。"
    },
    "evidenceRefs": [
      {
        "section": "§3.2–3.3 Eqs.(2–5)",
        "excerpt": "前缀乘积估计生存率，四个预算比率；目标最大化全批预期advance/预标定完整step成本。",
        "sourceUrl": "https://arxiv.org/html/2607.14647v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.1 / Fig.2b",
        "excerpt": "greedy draft、target-only verification为默认；H20/H800验证成本变化显著不同。",
        "sourceUrl": "https://arxiv.org/html/2607.14647v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "Appendix B",
        "excerpt": "shifted score、frontier causal stop或历史预定预算保证当前token留存不依赖自身proposal；事后argmax可能引入选择偏差。",
        "sourceUrl": "https://arxiv.org/html/2607.14647v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "高并发下多个请求使用并行草稿。",
      "impact": "不同前缀接受概率导致固定验证深度浪费批容量。",
      "designs": [
        {
          "title": "跨请求前缀预算",
          "mechanism": "每个请求的bonus/root必保留，s(i,k)=∏_{t≤k}c(i,t)，单调排序保留前缀。"
        },
        {
          "title": "离散图预算",
          "mechanism": "ρ∈{0.25,0.5,0.75,1}，K=max(B,ceil(ρB(D+1)))，启动画像C(B,ρ)，选择top-K分数和/C最大者。"
        },
        {
          "title": "因果采样",
          "mechanism": "对随机draft，位置k的评分仅依赖前k−1候选；不能事后全局argmax窥视后代。采用frontier逐项不可撤销接纳并早停，或用历史信息先固定K，再shifted top-K；标准RS使用实际p/q。"
        }
      ],
      "engineering": "需确保逻辑裁剪实际减少后端工作；平台适配尚不能从摘要推定。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "§3 方法、§4 实验协议及 Appendix B 随机采样证明"
    }
  },
  "paper:D3Tree": {
    "kind": "paper",
    "title": "D3Tree",
    "fullTitle": "D3Tree: Learning to Prune Block-Diffusion Draft Trees for Efficient Verification",
    "href": "https://arxiv.org/abs/2611.11371v1",
    "venue": "arXiv 2026",
    "authors": [
      "Hong Nie",
      "Zhangchi Gao",
      "Jun Yu",
      "Bo Wang",
      "Jianqing Sun",
      "Shengping Liu"
    ],
    "summary": "区分候选构建排名与验证价值排名，用学习式节点生存率和跨请求预算控制树宽。",
    "problem": "固定或单请求成本选树仅沿draft marginal ranking取前缀；同深度的分支价值不同，重载时每个无效节点实际占用目标query row。",
    "method": "先按 DDTree 的边缘路径对数概率构造B个候选，再用2H+2参数Bernoulli head估计同深度/token的条件匹配分数；祖先链乘积S决定保留节点。低载保留全树，高载按所有请求S全局阈值及tile对齐预算剪枝，打包执行祖先mask和有效路径提交。",
    "outcome": "六个VLM、17任务同runtime；70/72 verifier×benchmark group×load 配置最快。Table IV跨17任务汇总c64相对AR 1.28–1.81×；Gemma4 E2B的DDTree B15为0.32×而D3Tree为1.81×，τ4.83→4.18，验证节点15→6.5。DSpark对照只实现长度head，非完整调度器；低载不剪枝。",
    "locator": "arXiv v1 §§III-A–H, IV-A–F；Eqs.(8–18),(31–36); Tables III–IV",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Table IV Gemma4 E2B c64：DDTree B15 0.32× AR，D3Tree 1.81×；τ/verified draft nodes 4.83/15→4.18/6.5；六模型跨17任务c64 1.28–1.81×。70/72分组负载最快。",
      "conditions": "六个Qwen3.5/InternVL3.5/Gemma4 VLM，冻结6层DFlash式draft、32K词表、D=B=15，greedy；RTX6000 Ada/A6000，另测A800/5090；vLLM同runtime及graph，最多64并发，1024输出上限，吞吐含prefill。",
      "limits": "head同深度同token共享q，不能解释为精确逐分支条件概率；阈值并列可超过节点预算，prefill行额外加入。低载保留全树；DSpark只复现chain head而非完整scheduler，joint adaptation未参与主实验。仅greedy，路径相关penalty/mask/logits processor不支持，非随机树采样证明。"
    },
    "evidenceRefs": [
      {
        "section": "§III-B–D, Eqs.(8–18)",
        "excerpt": "B为构建预算，N为保留节点，W=N+1；同depth/token共享2H+2参数head；只监督父路径匹配reference的节点；实验冻结draft。",
        "sourceUrl": "https://arxiv.org/html/2611.11371v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§III-E, Eqs.(31–33)",
        "excerpt": "低载全树；高载以全批S阈值和tile64预算选节点；ties全保留、prefill另计；hybrid较早剪枝。",
        "sourceUrl": "https://arxiv.org/html/2611.11371v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§III-F–H",
        "excerpt": "按depth设position，祖先mask与连续KV槽分离；greedy遍历并提交路径，GDN replay。路径相关penalty/mask/processor不支持。",
        "sourceUrl": "https://arxiv.org/html/2611.11371v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§IV-A, Table IV",
        "excerpt": "同6层DFlash式draft和vLLM runtime；DSpark仅chain head。Gemma4 E2B c64 DDTree B15 0.32×、D3Tree 1.81× AR，τ/rows 4.83/15→4.18/6.5。",
        "sourceUrl": "https://arxiv.org/html/2611.11371v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "DFlash式并行块草稿已给出位置边缘分布；线上batch中多个请求的候选树竞争目标验证容量。",
      "impact": "增加树覆盖可提高有效进度，却会放大target query rows；单请求cost-selected tree不随竞争变化，draft概率也不等同reference path命中。",
      "designs": [
        {
          "title": "构建与验证排名解耦",
          "mechanism": "固定D和B，按Σlog p_d(y)用GPU best-first heap建树；共享归一化边缘分布，不对siblings重归一化。N≤B为实际保留的非根节点，target宽度W=N+1。"
        },
        {
          "title": "条件生存率及监督",
          "mechanism": "q(d,a)=sigmoid(w_h·h_d+w_e·e_a+αlog p_d(a)+b)，同深度/token共用q；S(v)=S(parent)q(v)，单调性保证阈值剪枝祖先闭合。仅匹配reference的父路径下监督正节点与负siblings，忽略错误父路径后代；冻结draft训练head。"
        },
        {
          "title": "可选联合训练",
          "mechanism": "以保留reference path和首个缺失位置调整D-PACE token权重，另加prefix ranking loss；离散树构建和剪枝stop-gradient。主实验均为head-only，不能归因于joint训练。"
        },
        {
          "title": "Tile对齐的批预算",
          "mechanism": "R≤R_full取δ=0；高载按全批第N_tot大S设阈值，N_tot=s ceil(R(1+n̄)/s)−R。Ada上s64、Dense R_full8、Hybrid 4；阈值ties全保留，故不是严格硬上限，prefill另计。"
        },
        {
          "title": "目标验证与提交",
          "mechanism": "各树变长打包，depth RoPE与连续KV slot分离；Triton paged attention使用祖先bias并保留每请求历史，greedy走匹配子节点，bonus与接受路径KV compact，GDN回放有效路径。GPU构建/剪枝配合persistent buffer及graph，避免host复制。"
        }
      ],
      "engineering": "比较D3Tree与DSpark应控制相同drafter和完整scheduler；分离构建B、保留N、实际tile和GDN提交成本。head需要对应checkpoint训练；NPU实现须重测tile阈值、图覆盖、ragged mask及状态接口。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "正式 v1 全文：算法、训练、GPU执行、实验与基线"
    }
  },
  "paper:CAST": {
    "kind": "paper",
    "title": "CAST",
    "fullTitle": "Inference-Cost-Aware Dynamic Tree Construction for Efficient Inference in Large Language Models",
    "href": "https://proceedings.iclr.cc/paper_files/paper/2026/hash/7f9923be721e32592466d9a49c6364e1-Abstract-Conference.html",
    "venue": "ICLR 2026",
    "authors": [
      "Yinrong Hong",
      "Zhiquan Tan",
      "Kai Hu"
    ],
    "summary": "硬件与批大小感知的候选树。",
    "problem": "EAGLE 类动态树主要关注候选质量，跨设备和不同 batch 的执行成本可能不同。",
    "method": "预测draft/target在(B,context,n)下的时延，扩展阶段按边际效用/成本阈值剪枝宽度，再以历史层间预测质量决定深度；reranking阶段用target代价选择最终节点数。",
    "outcome": "Table1 B1 T0 Vicuna13B HumanEval EAGLE3 4.73→CAST5.18× AR；GSM8K4.00→3.98、Alpaca3.86→3.80。Llama3.3-70B HumanEval4.98→5.23×。阈值选择非全局最优，部分任务退化；批padding假设不能直接解释ragged serving和EP最慢rank。",
    "locator": "§4.1 Algorithm1；§4.2；§5.1 Table1",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Table1 B1 T0 Vicuna13B HumanEval EAGLE3 4.73→CAST5.18× AR；GSM8K4.00→3.98、Alpaca3.86→3.80。Llama3.3-70B HumanEval4.98→5.23×。",
      "conditions": "arXiv v1，六任务、多模型、B1和batch实验分列；设备查表需重新标定。",
      "limits": "阈值选择非全局最优，部分任务退化；批padding假设不能直接解释ragged serving和EP最慢rank。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1 Algorithm1",
        "excerpt": "枚举边际效用/代价，深度用历史质量比与阈值。",
        "sourceUrl": "https://arxiv.org/html/2510.26577v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.2",
        "excerpt": "target成本reranking，选择实际验证节点数。",
        "sourceUrl": "https://arxiv.org/html/2510.26577v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.1 Table1",
        "excerpt": "Vicuna13B HumanEval改善，GSM8K与Alpaca略退化。",
        "sourceUrl": "https://arxiv.org/html/2510.26577v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "动态候选树在不同 GPU 和 batch 上运行。",
      "impact": "相同候选拓扑可能对应不同物理验证成本。",
      "designs": [
        {
          "title": "设备画像",
          "mechanism": "draft和target分别建立(B,c,n) lookup table；批内context以padding处理。"
        },
        {
          "title": "宽深剪枝",
          "mechanism": "Algorithm1比较所有(i,j)的增量效用/增量成本，取满足阈值的最大索引；深度依据历史置信增益ratio与成本阈值。"
        },
        {
          "title": "目标验证预算",
          "mechanism": "rerank累计路径分数，用target成本再运行选择算法；不同于仅在已生成树上固定topK。"
        }
      ],
      "engineering": "需在目标运行时重新标定成本及有效执行形状。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§4–5，Algorithm1与逐任务性能"
    }
  },
  "paper:MineDraft": {
    "kind": "paper",
    "title": "MineDraft",
    "fullTitle": "MineDraft: A Framework for Batch Parallel Speculative Decoding",
    "href": "https://proceedings.mlr.press/v306/tang26w.html",
    "venue": "ICML 2026",
    "authors": [
      "Zhenwei Tang",
      "Arun Verma",
      "Zijian Zhou",
      "Zhaoxuan Wu",
      "Alok Prakash",
      "Daniela Rus",
      "Bryan Kian Hsiang Low"
    ],
    "summary": "跨请求批的草稿与验证流水。",
    "problem": "同一请求的草稿与验证串行依赖使草稿耗时暴露在整轮关键路径。",
    "method": "将请求拆为两批，独立draft GPU与target GPU组交替执行草稿和验证；在另一批验证时并行草稿，降低阶段串行等待，需处理批平衡与请求生命周期。",
    "outcome": "Fig3 Qwen3-32B 0.6/1.7/4B draft配置相对标准SD最大平均增益57.95–75.68%；相对最佳baseline平均38.62–65.02%；Fig4与EAGLE组合最大平均+22.09%。不是同卡/同总设备预算加速；Fig5部分标准SD因HBM OOM，不能算速度比；chunked prefill禁用，draft>verify时流水受限。",
    "locator": "§3–5；§6 Figs3–5；Appendix B profiling / Q&A",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Fig3 Qwen3-32B 0.6/1.7/4B draft配置相对标准SD最大平均增益57.95–75.68%；相对最佳baseline平均38.62–65.02%；Fig4与EAGLE组合最大平均+22.09%。",
      "conditions": "五张L40或H100，TP4+独立draft GPU；ShareGPT/Arena/SpecBench/Tough，多个model setting；作者实现vLLM plugin。",
      "limits": "不是同卡/同总设备预算加速；Fig5部分标准SD因HBM OOM，不能算速度比；chunked prefill禁用，draft>verify时流水受限。"
    },
    "evidenceRefs": [
      {
        "section": "§3–5",
        "excerpt": "两批流水与额外GPU配置。",
        "sourceUrl": "https://arxiv.org/html/2603.18016v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6 Figs3–5",
        "excerpt": "吞吐对照及标准SD OOM。",
        "sourceUrl": "https://arxiv.org/html/2603.18016v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "Appendix B profiling / Q&A",
        "excerpt": "draft65.75ms vs verify50.70ms示例；禁用chunked prefill。",
        "sourceUrl": "https://arxiv.org/html/2603.18016v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "请求批可以被拆成两个独立草稿/验证批。",
      "impact": "同请求串行依赖使草稿成本直接暴露。",
      "designs": [
        {
          "title": "Batch parallelism",
          "mechanism": "两批交替draft/verify，每批依赖仍成立；不同批间用流水重叠，区别于同请求未来分支缓存。"
        },
        {
          "title": "资源配置",
          "mechanism": "target TP4，额外一张GPU独立服务draft；改善HBM contention但增加总设备数。"
        },
        {
          "title": "调度约束",
          "mechanism": "实测draft/verify时长决定流水平衡，较大drafter可能反成瓶颈；当前实现假设禁用chunked prefill。"
        }
      ],
      "engineering": "作者以 vLLM plugin 接入；需核算两批资源竞争、等待和 SLO。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3–6、Appendix B及implementation限制"
    }
  },
  "paper:SpecSearch": {
    "kind": "paper",
    "title": "SpecSearch",
    "fullTitle": "SpecSearch: Towards Hardware-Aware Efficient Speculative Decoding",
    "href": "https://arxiv.org/abs/2611.22296",
    "venue": "arXiv 2026",
    "authors": [
      "Selin Yildirim",
      "Ali Zeyrek",
      "Deming Chen"
    ],
    "summary": "硬件与负载联合决定投机配置。",
    "problem": "最优方法、K 和精度受设备、显存和 workload 共同约束。",
    "method": "分析成本模型缩小配置空间，再用标定或跨 GPU 学习预测器选择配置。",
    "outcome": "摘要报告四GPU完整标定平均2.01× AR、1.36× vLLM SD；学习器1.30× SD，保留标定吞吐97.36%。结论段AR比值写2.09×。RTX5090短输出DFlash在c2为3.50×、c64为0.76× AR。仅单一target/DFlash；学习器只选静态配置。",
    "locator": "arXiv v1 · Abstract、Fig.2、§§IV、VI–VIII",
    "readDepth": "原文关键章节核验",
    "review": {
      "result": "摘要：2.01× AR、1.36× SD；预测器1.30× SD且保留标定吞吐97.36%。RTX5090短输出c2/c64为3.50×/0.76× AR。",
      "conditions": "Qwen3-4B与DFlash；RTX5090、H100、L40、MI300X；完整标定与held-out GPU预测两种方案。",
      "limits": "仅单一target/drafter；预测器仅静态策略，H100中并发有误差；结论段AR比值2.09×与摘要2.01×不同，采用摘要口径。"
    },
    "evidenceRefs": [
      {
        "section": "Fig.2 / §I",
        "sourceUrl": "https://arxiv.org/html/2611.22296v1",
        "excerpt": "Qwen3-4B DFlash, RTX5090短输出：并发2时3.50× AR，64时0.76×。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§IV-A–C",
        "sourceUrl": "https://arxiv.org/html/2611.22296v1",
        "excerpt": "成本模型排除不可行配置；完整标定测AR、K、精度及动态策略；held-out GPU预测器只选静态配置。",
        "kind": "原文数据摘要"
      },
      {
        "section": "Abstract / §VII–VIII",
        "sourceUrl": "https://arxiv.org/html/2611.22296v1",
        "excerpt": "摘要完整标定2.01× AR、1.36× SD，学习器1.30× SD，保留标定吞吐97.36%；结论段AR比值写2.09×，本文采用摘要口径并保留差异。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "不同 GPU、工作负载与显存约束下选择 vLLM 投机策略。",
      "impact": "固定方法、精度和 K 在某些并发下可能比 AR 慢。",
      "designs": [
        {
          "title": "分析模型",
          "mechanism": "排除超显存配置并定位临界 batch"
        },
        {
          "title": "完整标定",
          "mechanism": "测量可行配置，生成静态及动态 K 策略"
        },
        {
          "title": "学习预测",
          "mechanism": "使用校准数据与 Qwen3-4B LoRA 预测未见 GPU 的静态配置。"
        }
      ],
      "engineering": "论文 §VII：仅单一 target/DFlash，学习预测器目前仅静态配置；不代表动态在线启停或 Ascend 结果。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "方法、结果与限制章节"
    }
  },
  "paper:EAGLE-Pangu": {
    "kind": "paper",
    "title": "EAGLE-Pangu",
    "fullTitle": "EAGLE-Pangu: Accelerator-Safe Tree Speculative Decoding on Ascend NPUs",
    "href": "https://arxiv.org/abs/2603.08088",
    "venue": "arXiv 2026",
    "authors": [
      "Chang Han",
      "Yijie Hu",
      "Jingling Liu"
    ],
    "summary": "Ascend 候选树、缓存分支提交与安全索引。",
    "problem": "迁移 EAGLE 树验证时，mask、缓存布局和索引语义不一定兼容 NPU 后端。",
    "method": "为Pangu+Ascend设计branchable KV抽象，以dummy-root与非负祖先索引替代不安全sentinel；fused teacher树mask验证和eager reference共同核查路径提交。",
    "outcome": "Table 1 240 turns，baseline/EA平均17.65/22.42 tok/s，mean speedup1.27×、p50 1.21×、p99 2.46×；accept_L均值3.17；独立预算扫最高mean1.48×。p99是speedup分布高分位，不是尾延迟；非在线并发收益。论文未给出具体卡型的通用兼容证明，随机采样不在主协议；naive draft context truncation可能抵消收益。",
    "locator": "§3.1–3.2；§3.3 / §5.1；§5.2 Table 1",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Table 1 240 turns，baseline/EA平均17.65/22.42 tok/s，mean speedup1.27×、p50 1.21×、p99 2.46×；accept_L均值3.17；独立预算扫最高mean1.48×。",
      "conditions": "Pangu+Ascend teacher，batch1 greedy，160 prompts/240 turns（HumanEval-style及MT-Bench），max_new_tokens1024；预算扫256。",
      "limits": "p99是speedup分布高分位，不是尾延迟；非在线并发收益。论文未给出具体卡型的通用兼容证明，随机采样不在主协议；naive draft context truncation可能抵消收益。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1–3.2",
        "excerpt": "branchable cache、dummy root row0和祖先表结构不变量。",
        "sourceUrl": "https://arxiv.org/html/2603.08088v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§3.3 / §5.1",
        "excerpt": "fused teacher树mask及eager参考；greedy batch1，160 prompts。",
        "sourceUrl": "https://arxiv.org/html/2603.08088v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.2 Table 1",
        "excerpt": "17.65→22.42 tok/s，mean1.27×、p99 speedup2.46×，accept_L3.17。",
        "sourceUrl": "https://arxiv.org/html/2603.08088v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "Ascend NPU 上移植 EAGLE 树验证。",
      "impact": "GPU 树 mask、缓存分支与索引语义不能直接照搬。",
      "designs": [
        {
          "title": "分支与提交",
          "mechanism": "候选缓存保持分支独立，按接受path indices提交；前缀共享的fast reorder。"
        },
        {
          "title": "安全索引",
          "mechanism": "额外dummy root row0，非根编号1..M，移除负索引；祖先表、padding和batch mask保证不越界及合法祖先。"
        },
        {
          "title": "验证路径",
          "mechanism": "融合prefix-cache与speculative tokens，树mask使每行只能看祖先及已提交历史；保留eager reference。"
        }
      ],
      "engineering": "论文提供 Ascend 原型证据，不直接证明当前 vLLM-Ascend main 或随机采样支持。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "v1 §§3–5，tensor语义与性能协议"
    }
  },
  "paper:DDTree": {
    "kind": "paper",
    "title": "DDTree",
    "fullTitle": "Accelerating Speculative Decoding with Block Diffusion Draft Trees",
    "href": "https://arxiv.org/abs/2604.12989v1",
    "venue": "arXiv 2026",
    "authors": [
      "Liran Ringel",
      "Yaniv Romano"
    ],
    "summary": "用块草稿边缘分布构造候选树。",
    "problem": "DFlash 并行预测整块但仅验证一条链，错失替代分支。",
    "method": "对逐位置分布定义代理路径分数，以 best-first heap 在固定节点预算下选出前缀闭合树，用 ancestor-only mask 一次验证。",
    "outcome": "Table 1：Qwen3-8B MATH-500 T=0，DFlash 5.56× AR、τ7.79，DDTree 7.52×、τ10.73；每任务、模型、温度选择最优节点预算。最优性针对代理目标，不等于真实概率或墙钟最优。",
    "locator": "arXiv v1 · §§4.2–4.4、Algorithm 1、Proposition 3、§5.1–5.2、Table 1",
    "readDepth": "原文关键章节核验",
    "review": {
      "result": "Qwen3-8B MATH-500 T=0：DFlash 5.56× AR、τ7.79→DDTree 7.52×、τ10.73（含bonus）。",
      "conditions": "8 H200 benchmark，Qwen3-4B/8B/Coder-30B-A3B，T=0/1；Table 1逐模型/任务/温度选最优节点预算16–1024。",
      "limits": "代理目标最优不等于真实分支概率或墙钟最优；最佳预算选择不可直接作为在线静态策略；需要tree attention及KV compact。"
    },
    "evidenceRefs": [
      {
        "section": "§4.2–4.3 Algorithm 1 / Proposition 3",
        "sourceUrl": "https://arxiv.org/html/2604.12989v1",
        "excerpt": "以边缘概率log和为代理，max-heap每次扩展下一兄弟及首个子节点，O(B log B)构造固定预算代理最优树。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.4",
        "sourceUrl": "https://arxiv.org/html/2604.12989v1",
        "excerpt": "按树深设置position id，祖先mask评分；目标采样命中子节点则继续，未命中则停止并压缩KV。",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.1–5.2 Table 1",
        "sourceUrl": "https://arxiv.org/html/2604.12989v1",
        "excerpt": "8 H200 benchmark，Qwen3-8B MATH-500 T=0：DFlash 5.56× AR、τ7.79；DDTree 7.52×、τ10.73；按任务/模型/温度选最优预算16–1024。",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "DFlash 单次块草稿已经输出各位置分布。",
      "impact": "只取一条轨迹浪费其他候选；盲目增加分支增加验证成本。",
      "designs": [
        {
          "title": "代理分数",
          "mechanism": "以边缘概率乘积为路径代理"
        },
        {
          "title": "Best-first heap",
          "mechanism": "在固定节点预算内选前缀闭合树"
        },
        {
          "title": "树验证",
          "mechanism": "祖先 mask 评分，按目标采样结果走树，压缩 KV。"
        }
      ],
      "engineering": "论文 §4.4 使用目标自身解码规则走树；工程需要 tree attention 与 KV compact，最佳预算随设备和负载变化。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "算法与实验章节"
    }
  },
  "paper:Wavefront": {
    "kind": "paper",
    "title": "Wavefront",
    "fullTitle": "Wavefront: Low-Rank Drafting with Parallel Causal Refinement for Speculative Decoding",
    "href": "https://arxiv.org/abs/2611.31638",
    "venue": "arXiv 2026",
    "authors": [
      "Huy Huu Nguyen",
      "Xin Huang"
    ],
    "summary": "低秩基础预测与并行因果精化。",
    "problem": "DSpark 顺序修正头经常覆盖原始预测，完整 LM Head 的高成本基础预测仍需执行；修正沿位置传播。",
    "method": "保留并行backbone，用rank受限投影产生seed，再以严格因果全前缀head迭代精化整个block；训练base anchor和corrected logits，固定迭代轮数以利CUDA graph。",
    "outcome": "Qwen3-8B GSM8K c1 K7：readout 0.44→0.07ms，head 0.33→0.19ms，整步8.93→8.40ms；P4–6吞吐峰值，选P5。严格因果有限次稳定针对greedy更新；采样需匹配实际proposal，论文§4.4描述按实际corrected distribution验证。训练与执行共同改变；不把局部head节省当作E2E比例。",
    "locator": "§4.1–4.4 Eqs.(3–11)；§6.4 Fig.6；§6.5 Fig.7 / Table 11",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Qwen3-8B GSM8K c1 K7：readout 0.44→0.07ms，head 0.33→0.19ms，整步8.93→8.40ms；P4–6吞吐峰值，选P5。",
      "conditions": "Qwen3-8B、DFlash backbone、K7、rank512，Fig.6–7；原文还对比Qwen3.8-27B和c≤32。",
      "limits": "严格因果有限次稳定针对greedy更新；采样需匹配实际proposal，论文§4.4描述按实际corrected distribution验证。训练与执行共同改变；不把局部head节省当作E2E比例。"
    },
    "evidenceRefs": [
      {
        "section": "§4.1–4.4 Eqs.(3–11)",
        "excerpt": "低秩base、整块Jacobi全前缀head及base anchor；固定P便于完整graph。",
        "sourceUrl": "https://arxiv.org/html/2611.31638v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.4 Fig.6",
        "excerpt": "rank512 K7 c1 greedy，P4–6吞吐最高，AL在P6–7趋饱和。",
        "sourceUrl": "https://arxiv.org/html/2611.31638v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.5 Fig.7 / Table 11",
        "excerpt": "GSM8K c1，readout0.44→0.07、head0.33→0.19、step8.93→8.40ms；其余阶段相近。",
        "sourceUrl": "https://arxiv.org/html/2611.31638v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "半自回归草稿的完整 LM Head 与顺序因果修正。",
      "impact": "重复高成本基础预测及位置传播限制草稿关键路径。",
      "designs": [
        {
          "title": "低秩seed",
          "mechanism": "q=W_z h，U=W_base q，替代全词表大投影；backbone与base只计算一次。"
        },
        {
          "title": "全前缀因果head",
          "mechanism": "每次并行pass读取前一轮整块，位置k仅观察先前slots；与Markov只看k−1不同，多个位置可在一轮稳定。"
        },
        {
          "title": "训练及graph",
          "mechanism": "0.1 CE+0.9 L1 teacher匹配，base anchor权重1→0.3退火；固定P免host收敛检查。"
        }
      ],
      "engineering": "需训练适配草稿结构，收益由训练及 GPU 执行共同产生。"
    },
    "sourceReview": {
      "date": "2026-12-01",
      "level": "§§3–4、6.3–6.5 与关键路径消融"
    }
  }
,
  "vllm#71059": {
    "kind": "pr",
    "title": "vLLM #71059 · 按调度 K 执行 DSpark 草稿",
    "href": "https://github.com/vllm-project/vllm/pull/71059",
    "status": "开放",
    "summary": "动态预算同步缩减草稿实际计算与图宽度。",
    "problem": "调度缩短 K 时并行草稿仍执行最大宽度，可能浪费前向和触发 eager 回退。",
    "method": "根据运行时 K 选择草稿图、anchor/采样索引及 Markov 步数，保留不支持变宽的模型路径。",
    "outcome": "B128 proposal p50 10.530→3.739 ms，输出吞吐 2380.6→2483.3 tok/s；B64 吞吐 +6.8%；B36/B73 吞吐下降；B128 基线 eager 而新路径 FULL，收益包含图覆盖变化。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm",
    "number": 71059,
    "fullTitle": "[Perf][Spec Decode] Run DSpark drafts at the scheduled width",
    "sourceRevision": "751da9bdfc35b7e116d84a38021a805f110db2b0",
    "review": {
      "result": "B128 proposal p50 10.530→3.739 ms，输出吞吐 2380.6→2483.3 tok/s；B64 吞吐 +6.8%。",
      "conditions": "DeepSeek-V4.1-Flash、8×H100、TP8，K=7/3/1；每点两次128-token运行，GPU实验为重构前等价版本。",
      "limits": "B36/B73 吞吐下降；B128 基线 eager 而新路径 FULL，收益包含图覆盖变化。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/71059",
        "excerpt": "B128 proposal p50 10.530→3.739 ms，输出吞吐 2380.6→2483.3 tok/s；B64 吞吐 +6.8%；DeepSeek-V4.1-Flash、8×H100、TP8，K=7/3/1；每点两次128-token运行，GPU实验为重构前等价版本。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/71059/files",
        "excerpt": "按当前 K 组织 sample indices、图 token 数与 context KV staging；测试宽→窄→宽及 anchor 对齐。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "DeepSeek-V4.1-Flash、8×H100、TP8，K=7/3/1；每点两次128-token运行，GPU实验为重构前等价版本。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#23825": {
    "kind": "pr",
    "title": "Ascend #23825 · 并行草稿动态宽度 ACLGraph",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23825",
    "status": "开放",
    "summary": "将调度宽度映射到 eager 和 FULL 草稿执行。",
    "problem": "固定 max_K 草稿前向抵消动态投机的部分收益。",
    "method": "DynamicDraftWidthMixin 与多宽度图描述符同步调整 query、采样及元数据；DFlash2 使用 runtime_block_size，动态参数去特化。",
    "outcome": "TP2 c32 K1 输出 456.79→479.15 tok/s（+4.89%），Mean ITL −5.62%；c16 吞吐 +0.53%；C-Eval 100 题 64→63%，不能据此证明逐 token 等价；LiLiCorr 保留全宽，部分 DSpark 路径受限。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm-ascend",
    "number": 23825,
    "fullTitle": "[Performance][SpecDecode] Narrow DFlash/DFlash2/DSpark draft query width under dynamic SD",
    "sourceRevision": "8c03cdba36e153d9aab3c6212793f77321b8c652",
    "review": {
      "result": "TP2 c32 K1 输出 456.79→479.15 tok/s（+4.89%），Mean ITL −5.62%；c16 吞吐 +0.53%。",
      "conditions": "2×Atlas 800I A2，Qwen3-30B-A3B+DFlash，动态 K7/5/3/1；另有单卡910B4 parity。",
      "limits": "C-Eval 100 题 64→63%，不能据此证明逐 token 等价；LiLiCorr 保留全宽，部分 DSpark 路径受限。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23825",
        "excerpt": "TP2 c32 K1 输出 456.79→479.15 tok/s（+4.89%），Mean ITL −5.62%；c16 吞吐 +0.53%；2×Atlas 800I A2，Qwen3-30B-A3B+DFlash，动态 K7/5/3/1；另有单卡910B4 parity。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23825/files",
        "excerpt": "DynamicDraftWidthMixin、DFlashAclGraphManager、DFlash2 runtime_block_size 与候选采样 kernel 动态参数；测试窄宽采样前缀。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A2 实测",
      "basis": "2×Atlas 800I A2，Qwen3-30B-A3B+DFlash，动态 K7/5/3/1；另有单卡910B4 parity。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#24338": {
    "kind": "pr",
    "title": "Ascend #24338 · Target Sampling 与 Verification ACLGraph",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/24338",
    "status": "开放",
    "summary": "扩展图覆盖至 LM Head、采样与变长验证。",
    "problem": "Backbone 图重放后 LM Head 与拒绝采样仍 eager，暴露多次 host dispatch。",
    "method": "独立采样图按 bucket 捕获，临时 logits 共享全局池，持久 I/O 独立；处理 sentinel、跨流写后读/读后写约束与图销毁。",
    "outcome": "A2 B64 probabilistic post-LM-head 690.3→331.3 μs；A3 c16 stochastic decode 399.70→424.00 tok/s（+6.1%）；默认关闭；部分 masked_token_ids 配置回退 eager；阶段降幅不等于整轮降幅。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm-ascend",
    "number": 24338,
    "fullTitle": "[Performance][MRV2] Capture target sampling and speculative verification in ACLGraph",
    "sourceRevision": "bf3195ea6b738857e49cb27cc3bf8ee50a6c0120",
    "review": {
      "result": "A2 B64 probabilistic post-LM-head 690.3→331.3 μs；A3 c16 stochastic decode 399.70→424.00 tok/s（+6.1%）。",
      "conditions": "单卡 A2 microbenchmark；8-die A3 DeepSeek-V4.1-Flash W4A8、DSpark K3、TP8，FULL_DECODE_ONLY；Serving 数据来自 pre-rebase 2bd31e50e2。",
      "limits": "默认关闭；部分 masked_token_ids 配置回退 eager；阶段降幅不等于整轮降幅。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/24338",
        "excerpt": "A2 B64 probabilistic post-LM-head 690.3→331.3 μs；A3 c16 stochastic decode 399.70→424.00 tok/s（+6.1%）；单卡 A2 microbenchmark；8-die A3 DeepSeek-V4.1-Flash W4A8、DSpark K3、TP8，FULL_DECODE_ONLY；Serving 数据来自 pre-rebase 2bd31e50e2。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/24338/files",
        "excerpt": "TargetSamplingAclGraphRunner、持久 staging、输出 copy/PP stream 等待、sentinel、profile_only 与 sleep/wakeup 生命周期。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A2/A3 实测",
      "basis": "单卡 A2 microbenchmark；8-die A3 DeepSeek-V4.1-Flash W4A8、DSpark K3、TP8，FULL_DECODE_ONLY；Serving 数据来自 pre-rebase 2bd31e50e2。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#72106": {
    "kind": "pr",
    "title": "vLLM #72106 · 实际接受深度驱动投机启停",
    "href": "https://github.com/vllm-project/vllm/pull/72106",
    "status": "开放",
    "summary": "基于在线接受表现识别静态 batch schedule 无法识别的负收益。",
    "problem": "同并发下语言及结构化约束可使接受长度显著不同，固定 K 难以同时适配。",
    "method": "RealizedTauController 用 EMA、冷却、窄/宽探测及 epoch 管理 ACTIVE/TRIPPED/PROBING。",
    "outcome": "低接受 CN RAG+XGrammar c64：固定 K4 2054.89、fallback 4703.73、常驻 K0 4949.69、纯 AR 5314.07 tok/s；高接受 EN c64 fallback 6400.48 vs K4 6360.75；目前是 batch aggregate、EAGLE-3 专用 opt-in；K0 不等于释放草稿资源或纯 AR。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm",
    "number": 72106,
    "fullTitle": "[Spec Decode] Add scheduler-level realized-tau dynamic-K fallback for EAGLE-3",
    "sourceRevision": "771cbe7349a6207f1cc23fc14908dedf28d55af6",
    "review": {
      "result": "低接受 CN RAG+XGrammar c64：固定 K4 2054.89、fallback 4703.73、常驻 K0 4949.69、纯 AR 5314.07 tok/s；高接受 EN c64 fallback 6400.48 vs K4 6360.75。",
      "conditions": "RTX 6000D、Qwen3-8B-FP8+EAGLE-3 K4，FULL_DECODE_ONLY，每点两次；GPU实验8fed855746。",
      "limits": "目前是 batch aggregate、EAGLE-3 专用 opt-in；K0 不等于释放草稿资源或纯 AR。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/72106",
        "excerpt": "低接受 CN RAG+XGrammar c64：固定 K4 2054.89、fallback 4703.73、常驻 K0 4949.69、纯 AR 5314.07 tok/s；高接受 EN c64 fallback 6400.48 vs K4 6360.75；RTX 6000D、Qwen3-8B-FP8+EAGLE-3 K4，FULL_DECODE_ONLY，每点两次；GPU实验8fed855746。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/72106/files",
        "excerpt": "realized_tau.py 状态机与 scheduler epoch，测试窄探测、宽确认、异步旧 epoch 隔离。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "RTX 6000D、Qwen3-8B-FP8+EAGLE-3 K4，FULL_DECODE_ONLY，每点两次；GPU实验8fed855746。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#24605": {
    "kind": "pr",
    "title": "Ascend #24605 · 短验证 query 的递推 checkpoint",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/24605",
    "status": "已合并",
    "summary": "保持上轮接受状态与本轮查询宽度的独立语义。",
    "problem": "接近 max_model_len 时，本轮短 query 可能小于上轮 accepted count；按本轮裁切 checkpoint 行导致非法索引。",
    "method": "使用 native recurrent API 完整二维 strided checkpoint table，保留真实 query length 和历史 accepted count，统一 capture/replay 路径。",
    "outcome": "作者报告 383 个 CPU UT、22 个单卡 NPU 用例通过，包含短 query 与重放状态对照；依赖 native FLA V2 的二维索引契约；不主张通用性能收益。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm-ascend",
    "number": 24605,
    "fullTitle": "[BugFix][GDN] Preserve native recurrent checkpoints for short speculative queries",
    "mergedAt": "2026-12-05T07:49:02Z",
    "sourceRevision": "5abe5e42da14181ccaf09e2350d117400ec480f9",
    "review": {
      "result": "作者报告 383 个 CPU UT、22 个单卡 NPU 用例通过，包含短 query 与重放状态对照。",
      "conditions": "A3 容器、d6088f4cd；A2/A3/A5 profile 路由测试不等于三类实机覆盖。",
      "limits": "依赖 native FLA V2 的二维索引契约；不主张通用性能收益。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/24605",
        "excerpt": "作者报告 383 个 CPU UT、22 个单卡 NPU 用例通过，包含短 query 与重放状态对照；A3 容器、d6088f4cd；A2/A3/A5 profile 路由测试不等于三类实机覆盖。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/24605/files",
        "excerpt": "短尾 query 原生二维 state index、K0 上轮 accepted state、NPUGraph replay 与参考递推状态比较。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A3 实测",
      "basis": "A3 容器、d6088f4cd；A2/A3/A5 profile 路由测试不等于三类实机覆盖。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#23540": {
    "kind": "pr",
    "title": "Ascend #23540 · K=0 的 DSpark KV 写入生命周期",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/23540",
    "status": "已合并",
    "summary": "草稿跳过时仍维护缓存发布边界。",
    "problem": "chunked prefill 的 K0 仍更新 context KV，但跳过 query attention 后末层 write_finish 未提交。",
    "method": "将普通池内 DSpark 草稿层的 restore/save 移到 speculator 步边界，按物理层识别别名；排除 companion cache。",
    "outcome": "作者复现 lease-tracking 错误并验证修复，65 个选定 CPU 测试通过；仅验证对应写入完成与租约错误，不是吞吐或模型精度结论。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm-ascend",
    "number": 23540,
    "fullTitle": "[BugFix] Finalize DSpark layerwise KV writes when drafts are skipped",
    "mergedAt": "2026-12-01T02:39:36Z",
    "sourceRevision": "fc964c3676233db2945f2a925b9c83abc7ca9353",
    "review": {
      "result": "作者复现 lease-tracking 错误并验证修复，65 个选定 CPU 测试通过。",
      "conditions": "16×Ascend A3，DeepSeek-V4-Flash-0731-w8a8，DP4/PCP4，AscendStore layerwise、K7。",
      "limits": "仅验证对应写入完成与租约错误，不是吞吐或模型精度结论。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23540",
        "excerpt": "作者复现 lease-tracking 错误并验证修复，65 个选定 CPU 测试通过；16×Ascend A3，DeepSeek-V4-Flash-0731-w8a8，DP4/PCP4，AscendStore layerwise、K7。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/23540/files",
        "excerpt": "step-boundary save/restore 测试覆盖有/无 query hooks、companion cache ownership、load-only。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend A3 实测",
      "basis": "16×Ascend A3，DeepSeek-V4-Flash-0731-w8a8，DP4/PCP4，AscendStore layerwise、K7。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#71185": {
    "kind": "pr",
    "title": "vLLM #71185 · DMTP 原生 MTP 与块草稿",
    "href": "https://github.com/vllm-project/vllm/pull/71185",
    "status": "开放",
    "summary": "原生 MTP 首 token 与后续并行草稿联合。",
    "problem": "单一并行草稿可能未利用目标原生预测层的条件信息。",
    "method": "用 native MTP 预测 T1，DFlash2 以 T1 与 MTP hidden residual 生成后续块。",
    "outcome": "GSM8K K7 接受长度6.31–6.32 vs DFlash2 6.26–6.29；c1/c8/c32 相对 AR 4.90×/3.20×/1.15×，吞吐仍比 DFlash2 低约5%；native MTP step 仍在图外；需要训练 checkpoint，随机请求回退，不能将接受长度直接换算为速度。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm",
    "number": 71185,
    "fullTitle": "[Spec Decode] Add DMTP: native MTP first token + DFlash2 block drafting",
    "sourceRevision": "968de2866c04df619004d21f1c0c493099f76228",
    "review": {
      "result": "GSM8K K7 接受长度6.31–6.32 vs DFlash2 6.26–6.29；c1/c8/c32 相对 AR 4.90×/3.20×/1.15×，吞吐仍比 DFlash2 低约5%。",
      "conditions": "单 H20、Qwen3.8-27B+DMTP BF16 TP1、greedy。",
      "limits": "native MTP step 仍在图外；需要训练 checkpoint，随机请求回退，不能将接受长度直接换算为速度。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/71185",
        "excerpt": "GSM8K K7 接受长度6.31–6.32 vs DFlash2 6.26–6.29；c1/c8/c32 相对 AR 4.90×/3.20×/1.15×，吞吐仍比 DFlash2 低约5%；单 H20、Qwen3.8-27B+DMTP BF16 TP1、greedy。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/71185/files",
        "excerpt": "原生 MTP state 与 DFlash2 residual 连接、greedy selector、eager chunked prefill 与 graph 对照。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "单 H20、Qwen3.8-27B+DMTP BF16 TP1、greedy。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm#72618": {
    "kind": "pr",
    "title": "vLLM #72618 · 启动画像覆盖 Rejection Sampling",
    "href": "https://github.com/vllm-project/vllm/pull/72618",
    "status": "开放",
    "summary": "把多行验证的峰值显存纳入 KV 容量计算。",
    "problem": "普通 sampler dummy run 仅每请求一行，遗漏拒绝采样多行 FP32 logits 和 top-k/top-p workspace。",
    "method": "按最大验证 shape 及 adaptive chunk 上限构造 profile，复用真实 sample 路径。",
    "outcome": "作者 L4 K8 示例：启动画像 460.65→1939.82 MiB，真实生成峰值1711.06 MiB；输出 hash 不变；修复峰值低估而非减少显存；数值取决于词表、K、batch 与 sampling backend。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm",
    "number": 72618,
    "fullTitle": "[Bugfix][MRV2][Spec Decode] Profile rejection sampling during startup",
    "sourceRevision": "ec850a296c8e2e0966d029fac1911aeccf75f919",
    "review": {
      "result": "作者 L4 K8 示例：启动画像 460.65→1939.82 MiB，真实生成峰值1711.06 MiB；输出 hash 不变。",
      "conditions": "1×NVIDIA L4、eager、CUDA13.2；另有 OPT-125m ngram K8 GPU 回归。",
      "limits": "修复峰值低估而非减少显存；数值取决于词表、K、batch 与 sampling backend。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/72618",
        "excerpt": "作者 L4 K8 示例：启动画像 460.65→1939.82 MiB，真实生成峰值1711.06 MiB；输出 hash 不变；1×NVIDIA L4、eager、CUDA13.2；另有 OPT-125m ngram K8 GPU 回归。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm/pull/72618/files",
        "excerpt": "_verification_batch_shape、profile_rejection_sampling 与 GPU peak-memory regression。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "GPU/CUDA 证据 · Ascend 待核验",
      "basis": "1×NVIDIA L4、eager、CUDA13.2；另有 OPT-125m ngram K8 GPU 回归。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "vllm-ascend#24719": {
    "kind": "pr",
    "title": "Ascend #24719 · 概率采样残差与累计质量精度",
    "href": "https://github.com/vllm-project/vllm-ascend/pull/24719",
    "status": "开放",
    "summary": "定位有限精度下的残差与累计概率边界。",
    "problem": "残差质量舍入为零时默认 token0；sum 与 cumsum 舍入差异可能使阈值超出最后一个累计区间。",
    "method": "修正 resample 零质量 fallback 与累计质量边界，增加确定性回归。",
    "outcome": "作者在 950PR 上复现未修复版本 gap14/16/18/20 时 token0 为64/64；6个 Triton CPU interpreter 测试通过；开放修复；特定数值反例不等于完整随机分布等价证明。",
    "locator": "PR description · Motivation / Changes / Validation",
    "checkedAt": "2026-12-08",
    "repository": "vllm-project/vllm-ascend",
    "number": 24719,
    "fullTitle": "[Bugfix][DSpark] Fix probabilistic sampling and rejection resampling accuracy on NPU",
    "sourceRevision": "07eee307de5d6d11e1402a28e0d5fe43f6a63ef3",
    "review": {
      "result": "作者在 950PR 上复现未修复版本 gap14/16/18/20 时 token0 为64/64；6个 Triton CPU interpreter 测试通过。",
      "conditions": "V129280、top_p0.95、temp1、B64，单独 rejection_sample sweep。",
      "limits": "开放修复；特定数值反例不等于完整随机分布等价证明。"
    },
    "evidenceRefs": [
      {
        "section": "PR description · Validation",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/24719",
        "excerpt": "作者在 950PR 上复现未修复版本 gap14/16/18/20 时 token0 为64/64；6个 Triton CPU interpreter 测试通过；V129280、top_p0.95、temp1、B64，单独 rejection_sample sweep。",
        "kind": "原文数据摘要"
      },
      {
        "section": "关键实现 diff",
        "sourceUrl": "https://github.com/vllm-project/vllm-ascend/pull/24719/files",
        "excerpt": "categorical_sample.py、resample.py 的零质量及阈值修复，真实 Philox 边界测试。",
        "kind": "原文数据摘要"
      }
    ],
    "platform": {
      "label": "Ascend 950PR 实测",
      "basis": "V129280、top_p0.95、temp1、B64，单独 rejection_sample sweep。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "PR正文、关键实现diff及验证条件核查"
    }
  },
  "paper:CurveK": {
    "kind": "paper",
    "title": "CurveK",
    "href": "https://arxiv.org/abs/2612.05252v1",
    "summary": "用逐请求接受深度估计批级吞吐曲线。",
    "problem": "相同平均接受深度或首位置接受概率可能对应不同的最优 K，批内请求的前缀接受分布需要分别建模。",
    "method": "对每请求已接受深度做 EWMA，全接受且 K 未达上限时以 k+1 作延续估计；先截断再聚合得到 L(k)，最大化 (1+L(k))/(1+k·cr)，K=0 后周期探测。",
    "outcome": "8B 六组对照相对 OTF/TurboSpec 平均 +8.5%/+9.9%；混合流 B128 为3360.04 tok/s，AR 3246.23；紧 SLO 下90%达标的最高到达率10 req/s，AR 7.5，BanditSpec 同为10；全接受的 k+1 是启发式而非观测；批共享 K、成本一次标定（可替换逐长度表）；相对事后最佳固定 K，随机采样平均 −0.76%。",
    "locator": "§§4–6, Tables 1–4, Apps. E/G/I",
    "venue": "arXiv 2026",
    "authors": [
      "Guanghui Wang",
      "Ting Ma",
      "Zhiyong Yang",
      "Zitai Wang",
      "Meizhen Liu",
      "Jinfeng Li",
      "Longtao Huang",
      "Hui Xue",
      "Haiwen Hong",
      "Qianqian Xu",
      "Qingming Huang"
    ],
    "fullTitle": "CurveK: Throughput-Curve Estimation for Batched Speculative Decoding",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "8B 六组对照相对 OTF/TurboSpec 平均 +8.5%/+9.9%；混合流 B128 为3360.04 tok/s，AR 3246.23；紧 SLO 下90%达标的最高到达率10 req/s，AR 7.5，BanditSpec 同为10。",
      "conditions": "vLLM V1，LLaMA3.1-8B/Qwen3-8B、A100；LLaMA3.3-70B、A100/H20 TP4；greedy 与 T=1；三种子；默认 K7、cr0.08、β0.5。",
      "limits": "全接受的 k+1 是启发式而非观测；批共享 K、成本一次标定（可替换逐长度表）；相对事后最佳固定 K，随机采样平均 −0.76%。"
    },
    "evidenceRefs": [
      {
        "section": "§5.1–5.3 / App. E",
        "excerpt": "全接受截尾用 k+1 启发式，逐请求 EWMA 后截断聚合；K0 周期探测。",
        "sourceUrl": "https://arxiv.org/pdf/2612.05252v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6 / Tables 2–4",
        "excerpt": "B128 混合吞吐3360.04 vs AR3246.23；紧 SLO 10 req/s，与 BanditSpec 并列；移除延续估计平均损失约9%。",
        "sourceUrl": "https://arxiv.org/pdf/2612.05252v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "App. G / §6.4",
        "excerpt": "支持逐长度成本表；oracle 比较是成本模型下的选择分数而非真实 serving 上界。",
        "sourceUrl": "https://arxiv.org/pdf/2612.05252v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "vLLM V1，LLaMA3.1-8B/Qwen3-8B、A100；LLaMA3.3-70B、A100/H20 TP4；greedy 与 T=1；三种子；默认 K7、cr0.08、β0.5。",
      "impact": "相同平均接受深度或首位置接受概率可能对应不同的最优 K，批内请求的前缀接受分布需要分别建模。",
      "designs": [
        {
          "title": "接受深度",
          "mechanism": "维护请求级标量 EWMA，再用 min(k,μ_i) 聚合；避免先取批均值造成的 Jensen gap。"
        },
        {
          "title": "成本与决策",
          "mechanism": "O(BK) 打分，支持 K0；使用固定 cr 或实测长度成本表，定期短草稿恢复反馈。"
        }
      ],
      "engineering": "可直接作为动态 K baseline；须区分调度逻辑长度、物理草稿/验证 shape 与成本曲线，在线更新成本并非本文机制。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§4–6, Tables 1–4, Apps. E/G/I"
    }
  },
  "paper:HeadStart": {
    "kind": "paper",
    "title": "HeadStart",
    "href": "https://arxiv.org/abs/2612.06227v1",
    "summary": "从 verifier 中间层预测验证结果并重叠下一轮草稿。",
    "problem": "并行草稿内部虽无逐 token 前向，下一轮仍需等待当前验证的拒绝位置与修正 token。",
    "method": "中间 tap 预测 correction/bonus outcome，以低秩残差近似缺失的后层特征，在第二 CUDA stream 打包多个续写；仅命中边界、anchor 与上下文的分支复用。",
    "outcome": "单 H200 paired sequential drafter 对照提升1.03–1.11×（AR-normalized +12–54 pp）；平均 verifier 时间增加4.6%；固定8+4分支预算平均 AL 下降1.7%；需训练 probe 与早期 context adapter；DSpark Markov head 在 verdict 后仅对命中分支运行；未命中需重新草稿，greedy 结果不能外推随机采样或高并发。",
    "locator": "§§3.1–3.5, 4.1–4.5, Tables 2–5, Apps. C/F/G",
    "venue": "arXiv 2026",
    "authors": [
      "Disha Maheshwari",
      "Yong Liu",
      "Yingyan (Celine) Lin"
    ],
    "fullTitle": "HeadStart: Verifier-Guided Parallel Drafting for Speculative Decoding",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "单 H200 paired sequential drafter 对照提升1.03–1.11×（AR-normalized +12–54 pp）；平均 verifier 时间增加4.6%；固定8+4分支预算平均 AL 下降1.7%。",
      "conditions": "Qwen3-4B/8B/14B、DFlash/DSpark block8（另4B block16），BF16 batch1 greedy，CUDA Graph，2048 cap、三次重复；7套任务。",
      "limits": "需训练 probe 与早期 context adapter；DSpark Markov head 在 verdict 后仅对命中分支运行；未命中需重新草稿，greedy 结果不能外推随机采样或高并发。"
    },
    "evidenceRefs": [
      {
        "section": "§3.1–3.5 / Eq.7",
        "excerpt": "使用 tap、低秩残差、packed branches 与匹配复用；DSpark 仅复用 backbone。",
        "sourceUrl": "https://arxiv.org/pdf/2612.06227v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.1–4.4 / Table 4 / App. G",
        "excerpt": "batch1 greedy；相对 paired sequential 1.03–1.11×；相同输出，AL 平均 −1.7%。",
        "sourceUrl": "https://arxiv.org/pdf/2612.06227v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.5 / Table 5",
        "excerpt": "JetSpec++ 引擎单 H100 Qwen3-8B，GSM8K/HumanEval 对照1.43–1.51×；不是通用 serving 并发结果。",
        "sourceUrl": "https://arxiv.org/pdf/2612.06227v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "Qwen3-4B/8B/14B、DFlash/DSpark block8（另4B block16），BF16 batch1 greedy，CUDA Graph，2048 cap、三次重复；7套任务。",
      "impact": "并行草稿内部虽无逐 token 前向，下一轮仍需等待当前验证的拒绝位置与修正 token。",
      "designs": [
        {
          "title": "Outcome probe",
          "mechanism": "轻量 probe 联合预测 first rejection position 与 correction token；bonus selector 单独处理全接受。"
        },
        {
          "title": "Early context",
          "mechanism": "中间层近似 late tap 并加训练低秩残差；隔离各分支 KV 与状态。"
        },
        {
          "title": "匹配复用",
          "mechanism": "并发打包 backbone，命中才复用；miss 走顺序 draft，DSpark 顺序修正仍在 verdict 后。"
        }
      ],
      "engineering": "同设备 overlap 需同时衡量 verifier contention、命中率与草稿额外资源。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§3.1–3.5, 4.1–4.5, Tables 2–5, Apps. C/F/G"
    }
  },
  "paper:DStreamer": {
    "kind": "paper",
    "title": "DStreamer",
    "href": "https://arxiv.org/abs/2612.04814v1",
    "summary": "共享目标 KV 的单步 diffusion adapter 与接受对齐训练。",
    "problem": "高并发时独立 draft KV 和 proposal 开销影响吞吐；在线 RLVR 的 target policy 变化导致 speculative drift。",
    "method": "rank256 八层 adapter 直接读取选定 target 层 KV；consistency distillation 初始化，再以路径级接受 reward 优化；DStreamer++ 在 policy 更新前用当前 verifier 评分。",
    "outcome": "Qwen3-4B GSM8K 匹配单请求输出速率最高3.8× AR 系统吞吐；HumanEval/MBPP 约2.4–2.5×。同步 RLVR 1.93–2.15× AR，适配与接受评分约占一个已画像训练步3.8%；训练 30K diffusion 初始化+10K acceptance RL；factorized proposal 仍缺少真实块内条件依赖；重点为高吞吐而非 batch1，RLVR 限同步流程。",
    "locator": "§§3.1–3.4, 4.1–4.4, Fig.6, Apps. C/F/G/H.5",
    "venue": "arXiv 2026",
    "authors": [
      "Nikhil Bhendawade",
      "Chris Bartels",
      "Lokesh Boominathan",
      "Seyed Mohsen Moosavi Dezfooli",
      "Moin Nabi",
      "Irina Belousova"
    ],
    "fullTitle": "DStreamer: Acceptance-Aligned Diffusion Streaming for High-Throughput Serving and Online RLVR",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Qwen3-4B GSM8K 匹配单请求输出速率最高3.8× AR 系统吞吐；HumanEval/MBPP 约2.4–2.5×。同步 RLVR 1.93–2.15× AR，适配与接受评分约占一个已画像训练步3.8%。",
      "conditions": "vLLM 单 H100 80GB、BF16 TP1 FA3、并发64–1024；Qwen3-4B/GPT-OSS-20B；同步 GRPO 8×H100、Qwen3-4B/8B/14B。",
      "limits": "训练 30K diffusion 初始化+10K acceptance RL；factorized proposal 仍缺少真实块内条件依赖；重点为高吞吐而非 batch1，RLVR 限同步流程。"
    },
    "evidenceRefs": [
      {
        "section": "§3 / App. C / Table 3",
        "excerpt": "八层 rank256 adapter、固定层映射；30K 初始化与10K acceptance RL。",
        "sourceUrl": "https://arxiv.org/pdf/2612.04814v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 / Fig.6",
        "excerpt": "单 H100 vLLM 连续批；3.8× 是匹配 per-request rate 的系统吞吐而非固定并发加速。",
        "sourceUrl": "https://arxiv.org/pdf/2612.04814v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.4 / Apps. F/G/H.5",
        "excerpt": "同步 GRPO 1.93–2.15×，适配约3.8%画像步；factorized proposal 有 joint–marginal gap。",
        "sourceUrl": "https://arxiv.org/pdf/2612.04814v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "vLLM 单 H100 80GB、BF16 TP1 FA3、并发64–1024；Qwen3-4B/GPT-OSS-20B；同步 GRPO 8×H100、Qwen3-4B/8B/14B。",
      "impact": "高并发时独立 draft KV 和 proposal 开销影响吞吐；在线 RLVR 的 target policy 变化导致 speculative drift。",
      "designs": [
        {
          "title": "共享 KV",
          "mechanism": "八层 adapter 读取固定目标层的 KV；不需要独立 draft cache。"
        },
        {
          "title": "路径级 RL",
          "mechanism": "consistency distillation 后用 prefix-sensitive path reward 训练并行 proposal。"
        },
        {
          "title": "在线适配",
          "mechanism": "当前 policy 完成 rollout 后留存 CPU replay 记录、复用 GPU target KV；目标与 adapter 梯度分离。"
        }
      ],
      "engineering": "代码与模型由作者提供；吞吐 frontier、训练时间、独立缓存容量分别评价；附录 G 给出精确验证与 on-policy 合同。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§3.1–3.4, 4.1–4.4, Fig.6, Apps. C/F/G/H.5"
    }
  },
  "paper:FreeLong": {
    "kind": "paper",
    "title": "FreeLong",
    "href": "https://arxiv.org/abs/2612.03576v1",
    "summary": "将相关历史信息移入草稿有效范围。",
    "problem": "长输入同时增加注意力稀释与相关内容距离；后者在受测 drafter 的训练长度或 attention window 外更显著。",
    "method": "目标单层4个 semantic retrieval heads 用最近8个输出 query 为输入句子打分；选句、重复前三句并保留近期512 token，重编号到约2048-token 工作集；目标仍验证完整历史。",
    "outcome": "10个公开草稿在32K/128K 的 RULER/AgentLongBench AL 为原草稿1.8–2.6×/1.2–2.6×；单 H100 SGLang 6对模型解码1.2–2.3×原草稿；Qwen3-4B DFlash RULER 32K 由1.3× AR 到2.8×；工作集构造需目标注意力打分及重排，受检索质量限制；单请求解码速度不代表高并发容量或端到端吞吐。",
    "locator": "§§3–5, Fig.5–6, Tables 1–3, Apps. G/I",
    "venue": "arXiv 2026",
    "authors": [
      "Xiaolin Lin",
      "Kai-Chiang Wu",
      "Freddy Gabbay",
      "Shaoyi Huang",
      "Bing Li",
      "Grace Li Zhang"
    ],
    "fullTitle": "Far, Not Just Long: What Limits Long-Context Speculative Decoding",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "10个公开草稿在32K/128K 的 RULER/AgentLongBench AL 为原草稿1.8–2.6×/1.2–2.6×；单 H100 SGLang 6对模型解码1.2–2.3×原草稿；Qwen3-4B DFlash RULER 32K 由1.3× AR 到2.8×。",
      "conditions": "EAGLE-3/DFlash/DSpark，RULER greedy、AgentLongBench 官方采样；SGLang 单请求、首 token 后时间。",
      "limits": "工作集构造需目标注意力打分及重排，受检索质量限制；单请求解码速度不代表高并发容量或端到端吞吐。"
    },
    "evidenceRefs": [
      {
        "section": "§3 / Fig.1,4",
        "excerpt": "距离、有效训练/窗口范围与输入长度正交对照。",
        "sourceUrl": "https://arxiv.org/pdf/2612.03576v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4 / Fig.5 / App. I",
        "excerpt": "四 retrieval heads、最近8 query、2K工作集及512近期 tokens，重排位置。",
        "sourceUrl": "https://arxiv.org/pdf/2612.03576v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5.1–5.4 / Table 1 / Fig.6",
        "excerpt": "单 H100 SGLang 6对模型，1.2–2.3×原草稿；速度为首 token 后单请求。",
        "sourceUrl": "https://arxiv.org/pdf/2612.03576v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "EAGLE-3/DFlash/DSpark，RULER greedy、AgentLongBench 官方采样；SGLang 单请求、首 token 后时间。",
      "impact": "长输入同时增加注意力稀释与相关内容距离；后者在受测 drafter 的训练长度或 attention window 外更显著。",
      "designs": [
        {
          "title": "距离诊断",
          "mechanism": "独立改变输入总长度及所需文本距离，区分 proximity law 与 attention dilution。"
        },
        {
          "title": "工作集",
          "mechanism": "SRH 选句、近期 token 与重复高分句；重新编号位置，目标历史不裁剪。"
        }
      ],
      "engineering": "免重训；适合对比 Windowed、SpecExtend、全历史草稿；额外检索和缓存 gather 成本应计入。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§3–5, Fig.5–6, Tables 1–3, Apps. G/I"
    }
  },
  "paper:LinearSpec": {
    "kind": "paper",
    "title": "LinearSpec",
    "href": "https://arxiv.org/abs/2612.02985v1",
    "summary": "从 Hybrid VLM 的目标递推状态与 Attention KV 直接草拟。",
    "problem": "独立 drafter KV 增加长上下文 prefill 和显存；窗口化草稿可能失去远距离信息。",
    "method": "继承并微调顶层三 GDN 加一 Attention，entry projection 估计输入，GDN/conv 使用 scratch copies，Attention 读取目标 KV；successor read/context pointer 与 fused sequential head 生成草稿。",
    "outcome": "Qwen3.5-4B 128K page-image 文档 pooled 解码相对 DFlash/DSpark +17.1%/+8.6%；32K c32 文本 pool 962K vs555K、同时运行29 vs16、平均 TTFT 18.6 vs41.5s、总吞吐+7.7%（vs DSpark）；短提示相对 DSpark 可慢10.1%；SGLang 基线全长存储5个窗口层，若采用紧凑窗口分配，32K pool 差距估计由73%降至19%。",
    "locator": "§§4–6, Tables 2–5, Apps. B.3/C.3/E.2, Table 25",
    "venue": "arXiv 2026",
    "authors": [
      "Haiyu Wang",
      "Sai Qian Zhang",
      "Steven Li"
    ],
    "fullTitle": "LinearSpec: Drafting from the Target's Memory for Long-Context Speculative Decoding in Hybrid Vision-Language Models",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "Qwen3.5-4B 128K page-image 文档 pooled 解码相对 DFlash/DSpark +17.1%/+8.6%；32K c32 文本 pool 962K vs555K、同时运行29 vs16、平均 TTFT 18.6 vs41.5s、总吞吐+7.7%（vs DSpark）。",
      "conditions": "SGLang Qwen3.5-4B（另2B/9B），相同数据训练；App. E.2 A100 80GB，文本 mem fraction0.85、32K c1–32。",
      "limits": "短提示相对 DSpark 可慢10.1%；SGLang 基线全长存储5个窗口层，若采用紧凑窗口分配，32K pool 差距估计由73%降至19%。"
    },
    "evidenceRefs": [
      {
        "section": "§4 / App. B.3",
        "excerpt": "顶层四层继承；scratch GDN/conv 状态不写目标缓存；目标验证后独立提交。",
        "sourceUrl": "https://arxiv.org/pdf/2612.02985v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§5 / Table 2",
        "excerpt": "128K 文档 pooled +17.1%/+8.6%；短输入与 DFlash 接近但可低于 DSpark。",
        "sourceUrl": "https://arxiv.org/pdf/2612.02985v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "App. E.2 / Table 25",
        "excerpt": "32K c32：29 vs16活跃请求、TTFT18.6 vs41.5s、总吞吐+7.7%；紧凑窗口反事实容量差约19%。",
        "sourceUrl": "https://arxiv.org/pdf/2612.02985v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "SGLang Qwen3.5-4B（另2B/9B），相同数据训练；App. E.2 A100 80GB，文本 mem fraction0.85、32K c1–32。",
      "impact": "独立 drafter KV 增加长上下文 prefill 和显存；窗口化草稿可能失去远距离信息。",
      "designs": [
        {
          "title": "Target memory",
          "mechanism": "复制目标 GDN 状态及卷积历史，读取最后 Attention KV；草稿状态用后丢弃，目标独占提交。"
        },
        {
          "title": "预测与读出",
          "mechanism": "entry projection、successor read、context pointer 与顺序 GDN head；15步在一个 kernel 内执行。"
        }
      ],
      "engineering": "容量实验支持长上下文场景；需按实际 KV allocator、递推状态大小和 copy 成本比较。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§4–6, Tables 2–5, Apps. B.3/C.3/E.2, Table 25"
    }
  }
,
  "paper:PaPaSpec": {
    "kind": "paper",
    "title": "PaPaSpec",
    "href": "https://arxiv.org/abs/2611.37439v1",
    "summary": "前缀与深度因果条件化支持宏观并行草稿。",
    "problem": "多层 target latent conditioning 通常须等待验证完成，限制跨轮重叠与草稿深度。",
    "method": "按前缀及当前已完成 verifier 层提供 latent；SSD cache 预备可能 anchor 的草稿，重复中间层提高接受长度；并发版采用 anchor-free placeholder 与 Markov correction。",
    "outcome": "双 H100 单请求 Qwen3-8B greedy 平均5.98× AR（D-PACE 5.08×）；vLLM Gemma4-26B-A4B 1K/2K 输入 c1–16 相对 D-PACE +1.7–11.1%，c32 −1.5%/−2.3%；主实验额外 GPU；高并发 draft compute 无法稳定隐藏；CPU AMX 方案较 D-PACE +3.1%（Gemma4，B4）。",
    "locator": "§§3.1–3.3, 4.1–4.4, Tables 1–4, Apps. A.3–A.4",
    "venue": "arXiv 2026",
    "authors": [
      "Michael Hersche",
      "Ilias Mc Auliffe",
      "Nicolas Menet",
      "Abbas Rahimi"
    ],
    "fullTitle": "Parallel-Parallel Speculative Decoding",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "双 H100 单请求 Qwen3-8B greedy 平均5.98× AR（D-PACE 5.08×）；vLLM Gemma4-26B-A4B 1K/2K 输入 c1–16 相对 D-PACE +1.7–11.1%，c32 −1.5%/−2.3%。",
      "conditions": "主实验 target 与 drafter 各一 H100，DFlash/D-PACE 单 H100；HF compiled graphs、vLLM0.31；block16（并发 block8），greedy/T1。",
      "limits": "主实验额外 GPU；高并发 draft compute 无法稳定隐藏；CPU AMX 方案较 D-PACE +3.1%（Gemma4，B4）。"
    },
    "evidenceRefs": [
      {
        "section": "§3 / Fig.1",
        "excerpt": "条件化只读已算 target 层与前缀，循环层精化草稿。",
        "sourceUrl": "https://arxiv.org/pdf/2611.37439v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.1 / Table 1",
        "excerpt": "双 H100 对单 H100 baseline，Qwen3-8B greedy 5.98 vs5.08× AR。",
        "sourceUrl": "https://arxiv.org/pdf/2611.37439v1",
        "kind": "原文数据摘要"
      },
      {
        "section": "§4.3 / Tables 3–4",
        "excerpt": "并发 c32 收益为负；CPU W8A8 AMX 方案 +3.1%。",
        "sourceUrl": "https://arxiv.org/pdf/2611.37439v1",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "主实验 target 与 drafter 各一 H100，DFlash/D-PACE 单 H100；HF compiled graphs、vLLM0.31；block16（并发 block8），greedy/T1。",
      "impact": "多层 target latent conditioning 通常须等待验证完成，限制跨轮重叠与草稿深度。",
      "designs": [
        {
          "title": "Prefix/depth causal",
          "mechanism": "每一草稿层只读已经可用的 target prefix/verify latents。"
        },
        {
          "title": "Looping",
          "mechanism": "复用中间层，在验证时间内增加草稿计算。"
        },
        {
          "title": "并发策略",
          "mechanism": "anchor-free 草稿避免单请求 miss 阻塞整批，再以轻量 correction head 接入真实 anchor。"
        }
      ],
      "engineering": "需要训练新 drafter、异构执行与层间 latent 传递；与 HeadStart 同 GPU 的不同资源预算对照。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§3.1–3.3, 4.1–4.4, Tables 1–4, Apps. A.3–A.4"
    }
  }
,
  "paper:DMTP": {
    "kind": "paper",
    "title": "DMTP",
    "href": "https://arxiv.org/abs/2611.37561v2",
    "summary": "以原生 MTP 初始化块草稿首 token。",
    "problem": "并行草稿首位置拒绝会使整个后续块失效；原生 MTP 首 token 质量较高但多步串行。",
    "method": "native MTP 预测 T1，DFlash 以 A/T1 双 anchor 续写 T2–TK；仅在 T1 embedding 加零初始化的 MTP hidden residual。",
    "outcome": "SGLang Qwen3.6-35B-A3B TP4 B32 Code/Math/Agent 相对 DFlash 吞吐+17.10–23.75%；App. A.2 Code/SWE 每轮额外0.403/0.550ms；首 token matched 对照前缀位移 AL +5.97–9.90%；依赖目标 native MTP 及训练适配；低并发 Agent 的 prefill/调度可抵消收益；主 serving 对照并非 DFlash2；vLLM #71185 的 MTP eager 结果不能与论文直接合并。",
    "locator": "§§3–6.5, Fig.7, App. A.2 Table 3, §8",
    "venue": "arXiv 2026",
    "authors": [
      "Yuhao Shen",
      "Jianuo Huang",
      "Yi Zhang",
      "Yang Xu",
      "Hao Yu",
      "Xin Wang",
      "Yucheng Li",
      "Huiqiang Jiang",
      "Xi Lin",
      "Di Liu",
      "Jun Zhang",
      "Tianyu Liu",
      "Bo Zheng",
      "Dayiheng Liu",
      "Jianwei Zhang",
      "Cong Wang"
    ],
    "fullTitle": "DMTP: A Better First Token for Block Drafting via MTP",
    "readDepth": "论文机制与实验",
    "review": {
      "result": "SGLang Qwen3.6-35B-A3B TP4 B32 Code/Math/Agent 相对 DFlash 吞吐+17.10–23.75%；App. A.2 Code/SWE 每轮额外0.403/0.550ms；首 token matched 对照前缀位移 AL +5.97–9.90%。",
      "conditions": "SGLang TP4、K7、T=1 target-only sampling，B2–32；Code/Math/Agent；另有 exact rejection sampling 的适配/训练实验。",
      "limits": "依赖目标 native MTP 及训练适配；低并发 Agent 的 prefill/调度可抵消收益；主 serving 对照并非 DFlash2；vLLM #71185 的 MTP eager 结果不能与论文直接合并。"
    },
    "evidenceRefs": [
      {
        "section": "§3 / Fig.1 / §4",
        "excerpt": "首位置生存与双 anchor，T1-only residual 不改变 target-context KV 接口。",
        "sourceUrl": "https://arxiv.org/pdf/2611.37561v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "§6.4 / Fig.7",
        "excerpt": "TP4 B32 相对 DFlash +17.10–23.75%；target-only sampling，非 DFlash2 serving 对照。",
        "sourceUrl": "https://arxiv.org/pdf/2611.37561v2",
        "kind": "原文数据摘要"
      },
      {
        "section": "App. A.2 Table 3 / §8",
        "excerpt": "每轮+0.403/0.550ms，额外 T1 head/embedding/fusion约0.27–0.29ms；冻结 MTP 的领域依赖。",
        "sourceUrl": "https://arxiv.org/pdf/2611.37561v2",
        "kind": "原文数据摘要"
      }
    ],
    "paperDetail": {
      "scenario": "SGLang TP4、K7、T=1 target-only sampling，B2–32；Code/Math/Agent；另有 exact rejection sampling 的适配/训练实验。",
      "impact": "并行草稿首位置拒绝会使整个后续块失效；原生 MTP 首 token 质量较高但多步串行。",
      "designs": [
        {
          "title": "首 token",
          "mechanism": "原生预训练 MTP 生成首候选，改善 OOD 与 prefix survival。"
        },
        {
          "title": "Dual anchor",
          "mechanism": "A/T1 条件化块续写，隐藏状态只注入 T1 embedding。"
        },
        {
          "title": "运行时",
          "mechanism": "MTP/DFlash 图重放、device metadata 与固定槽更新；全词表首 token head 占新增成本约一半。"
        }
      ],
      "engineering": "适合联合研究模型适配与 MTP 执行成本；需保留原生 MTP、DFlash2 与实际 graph coverage 强基线。"
    },
    "sourceReview": {
      "date": "2026-12-08",
      "level": "§§3–6.5, Fig.7, App. A.2 Table 3, §8"
    }
  }
} satisfies Record<string, SpecDecEvidence>;

export function evidence(id: keyof typeof specDecEvidence): SpecDecEvidence {
  return { ...specDecEvidence[id], id };
}
