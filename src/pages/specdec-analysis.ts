import { evidence, type SpecDecEvidence } from "./specdec-evidence";
export type { SpecDecEvidence } from "./specdec-evidence";
export type SpecDecProblem = { id: string; title: string; background: string; limitations: string; opportunity: string; evidence: SpecDecEvidence[] };

// Problem-driven review. Paper entries retain their recorded reading depth; PR metadata checked 2026-12-01.
export const specDecProblems: SpecDecProblem[] = [
  {
    id:"physical-budget", title:"架构感知的验证成本与草稿—验证联合预算",
    background:"在线 Serving 中，同一批次往往包含代码、自然语言和工具调用等不同生成任务，其逐位置接受概率与历史长度均不相同。在固定 K 的推测解码中，低置信请求的后部候选可能被大量拒绝；高置信请求却可能因统一长度而无法进一步摊薄目标模型调用。并发升高后，验证行还会与正常输出位置争用计算资源。\n\n这种代价并不是候选数量的线性函数。Dense 模型的额外行可以共享权重读取，MoE 模型则可能激活此前未访问的专家；长上下文 Attention 的 KV 访问、Hybrid 模型的递推状态以及后端 Graph bucket 同样影响边际成本。逻辑 K 下降也未必令物理 query block 缩小，验证长度跨过内核阈值时甚至可能切换到另一种执行计划。",
    limitations:"已有机制已从固定 K 推进到按批配置、逐请求预算分配、架构感知成本与草稿生成前控制。现阶段的主要差异在于决策粒度、成本信息的获取方式，以及逻辑预算能否转换为实际设备工作量。\n\nSpecDec++ 从候选置信度及停止策略出发减少低价值草稿；EVICT 结合候选预期收益与测得的 MoE 验证代价选择候选，HybridSpec 利用目标模型前段路由信息估计实例相关代价。长度曲线便宜但只能反映平均成本，早期路由探测能提供更具体的信息却需要额外执行。Expert Bytes / Best Draft Length 分离请求字节与有效带宽：固定成本相同时，仅当去重字节比 u 小于带宽比 r，去重才更快；其最优 K 随接受率单调变化的结论依赖几何接受及固定成本曲线。HybridSpec 用 G−ρC 优化 pooled throughput，首 router 多探测一行并用 conditional graph 执行修正宽度；首层路由只是不完全的后续专家代价代理。消融显示长度选择贡献最大，路由与 GDN kernel 另有增益，不能直接相加。\n\nvLLM 已提供按 batch size 配置 K 的 Dynamic SD，以及按逐请求 survival probability 和启动时实测成本分配全局预算的 Adaptive Verification。#63421 以单次 Triton kernel 降低预算选择本身的开销；#66612 则揭示即使调度已缩短 K，DFlash 草稿仍可能按最大宽度运行。#68129 修复 Step5 验证超过四个 query 时落入 prefill plan 的问题。Ascend #23808 将节点预算扩展至祖先闭合的 MegaTree，但变长节点预算还受图覆盖限制。\n\nForeSpark 把控制前移至并行草稿生成之前，以减少生成后不验证的候选；其与 DSpark 的比较说明联合控制有价值，但生成前的信息不如生成后丰富。逻辑预算转化为物理收益还依赖实际图与 kernel；随机采样的筛选正确性在专门问题中讨论。\n\nDeepInfer 的 MTP variable-length scheduler 已把启动画像与运行时 forward/sampler 残差估计结合；#68677 则说明即使 K 固定，长短历史混合仍可能需要不同 target graph。下一步应比较预测误差与执行路径切换的机会成本，而非重复学习长度表。\n\nD-cut、ECHO 和 D3Tree 已覆盖跨请求线性/树形预算及物理 tile 对齐。D3Tree 低负载保留完整树，高负载学习式生存率与执行形状共同决定收益；其 DSpark 对照只复现长度 head。\n\nvLLM #71059 与 Ascend #23825 将运行时 K 映射到并行草稿实际宽度及对应图，实测表明草稿局部降幅与服务收益并不等价。CurveK 从逐请求 EWMA 接受深度构造批共享 K 的吞吐曲线，并支持 K=0 后定期探测；固定成本标定与逐请求物理预算是不同控制层次。",
    opportunity:"重点是可部署成本模型与真实执行形状的联合优化，而非再增加一个长度选择器。固定候选轨迹，比较启动画像、在线残差与路由感知模型的预测误差；再比较最优固定 K、Dynamic SD、Adaptive Verification 和 ForeSpark 类生成前控制，计入决策、graph 切换及候选生成成本。只有预测改善能够转化为实际执行行、ITL 或 goodput 收益时，复杂控制器才有价值。",
    evidence:[
      evidence("paper:D-cut"),
      evidence("paper:ECHO"),
      evidence("paper:D3Tree"),
      evidence("paper:SpecDec++"),
      evidence("paper:Expert Bytes / Best Draft Length"),
      evidence("paper:DSpark"),
      evidence("vllm#63421"),
      evidence("paper:ForeSpark"),
      evidence("paper:EVICT"),
      evidence("paper:HybridSpec"),
      evidence("vllm#66612"),
      evidence("vllm#68129"),
      evidence("vllm-ascend#23808"),
      evidence("vllm#68677"),
      evidence("vllm#71059"),
      evidence("vllm-ascend#23825"),
      evidence("paper:CurveK")
    ]
  },
  {
    id:"state-commit", title:"递推与混合架构中的组合式状态恢复和提交",
    background:"当推测解码验证 K 个候选后只接受其中 A 个时，下一轮模型必须从接受的已计算前缀继续。Transformer Attention 的 KV 通常能够通过有效长度与页表排除未接受后缀，而 GDN、KDA 或 SSM 递推将多个位置的信息合入同一状态，简单缩短 token 数无法恢复正确的矩阵状态。混合模型还包含短卷积历史、Attention KV 和位置元数据，需要让各分量对应同一个逻辑计算边界。\n\n在线 Serving 的连续批处理、抢占恢复、APC 以及流水并行会使暂存状态在不同批次和设备阶段之间传递。输出 token 已经确认也不意味着其对应的所有目标状态已完成计算；异步执行如果提前复用缓冲区或发布缓存块，可能令后续请求读到错误状态。",
    limitations:"接受前缀的状态正确性已有 checkpoint、replay、专用算子和生命周期修复等实现。研究重点不在重新发明回滚，而在跨缓存、流水并行与异步提交时维持同一计算边界并减少必要等待。\n\nBatchSpec 的关键问题是连续矩形张量的布局同步不变量；原文附录 F 明确 paged/varlen 布局不受同一对齐不变量约束；ReplaySSM 通过检查点与输入记录重建有效状态，减少每个候选位置保留完整状态的需求；Twig 将树形递推状态因子化，支持并行验证后只恢复接受路径。它们分别改善状态存储、恢复或候选几何，但具体布局、精度及可复用条件不同。\n\n工程证据进一步说明正确的递推算子并不足够。SGLang #40001 发现非末级 PP stage 没有提交接受状态，且较深流水中回传结果可能与另一 microbatch 的暂存行配对；接受长度正常时准确率仍可能显著下降。vLLM #66595 提议把接受 token 的 replay 放入下一轮 verify，在缓存块边界或请求离开时仍须先完成提交。Ascend #23335 将 RecoverSSM 提交移到侧流，协调 ready/done 事件、资源所有权、异常和连接器边界；#22548 提供专用 TileLang verify/commit，降低算子本身的代价。后两项仍为开放提案。#23335 的 A5 同版本同步/异步消融未证明稳定净收益；历史 +7.60% 属不同源码的联合优化。\n\n因此，回滚算子、状态表示、请求身份及执行生命周期是不同问题；局部算子更快不保证异步流水中合法的状态提交可以被完全隐藏。\n\n#23193（已合入）的 anchor-first grouped-conv 宽度错误及 SGLang #34043 的 radix 命中状态污染表明，正确性还取决于实际 query layout 与缓存身份。组合式协议应先从这些失效模式提取不变量，而不是默认重写全部状态管理。\n\nAscend #24605 与 #23540 分别明确了跨轮 checkpoint 索引以及 K=0 时草稿缓存写入完成的语义。",
    opportunity:"从已存在的 ReplaySSM、RecoverSSM 和状态恢复失败案例出发，明确 Attention KV、递推矩阵及卷积历史在接受、抢占、缓存发布、PP 传递中的共同计算边界。先验证同一接受路径的状态与 logits 是否一致，再比较同步提交、延迟 replay、侧流提交的实际内存流量与暴露等待。若跨边界组合没有冗余同步或复制，则不必引入新的公共协议。",
    evidence:[
      evidence("paper:BatchSpec"),
      evidence("paper:Twig"),
      evidence("sglang#40001"),
      evidence("paper:ReplaySSM"),
      evidence("paper:HybridSpec"),
      evidence("vllm#66595"),
      evidence("vllm-ascend#23335"),
      evidence("vllm-ascend#22548"),
      evidence("sglang#34043"),
      evidence("vllm-ascend#23193"),
      evidence("vllm-ascend#24605"),
      evidence("vllm-ascend#23540")
    ]
  },
  {
    id:"history", title:"长上下文与智能体任务中的草稿—目标信息协同",
    background:"长上下文推理与 Agent 多轮任务使两种原本不明显的成本同时增长：目标模型验证需要读更长的历史，草稿模型如果维护完整 KV 或重新投影目标隐藏特征，也要支付额外的计算和显存成本。当目标使用混合或线性 Attention 时，目标每轮推进可能很便宜，完整历史草稿反而成为瓶颈。\n\n另一方面，Agent 工作流中的工具调用格式、代码片段、重复模板与多轮反馈具有不同于一般对话的冗余结构。预测下一个局部片段未必需要草稿保留目标模型的所有历史，但过度删除信息会损伤特定任务的接受率，增加重新验证的次数。草稿与目标的历史表示是否必须相同，是值得独立研究的问题。",
    limitations:"已有方法分别减少草稿历史访问、草稿 KV 分配和改变候选信息来源。三者对接受进度、访存与容量的影响不同，且不应与裁剪目标模型上下文的有损方法混淆。\n\nMagicDec 和 LongSpec 说明有界或稀疏草稿 KV 能降低长上下文成本；Windowed-MTP 针对原生预测模块的完整历史代价限制草稿注意力窗口；论文附录 A 记录滑窗已由 SGLang #32673 合入，但紧凑 ring buffer 尚未上游，读取集合缩减不能直接视为物理容量回收。DLite 从目标局部特征进行历史无关预测，AgentSpec 利用工作流的语义分段与 Agent-level redundancy 组织候选和预算。它们分别改变草稿历史访问、信息接口、候选来源与批内分配，不能统一归为简单的 KV 压缩。AsymSpec 将完整上下文与压缩上下文的小模型分布差异用于修正目标 logits，且以 CDA gate 控制接受；原文明示不严格保持目标分布，属于不同的质量—效率契约。\n\n社区 #63245 的 EAGLE-3 draft-only window 在 A40 的 32K 实验中同时改善接受长度与速度，说明历史缩减有时能够修正草稿对长历史的适应问题；#64109 则只为 DFlash/DSpark 实际会读取的尾部保留 KV 块，主要降低容量预留。两者的作用机制不同。#61589 通过 lookahead token 扩展本地 prefix cache 的块身份，解决部分草稿依赖块后一个 token 时的错误复用条件。REST 以文本匹配与检索代替神经草稿，为历史复用提供另一种信息接口。在 #61589 的单 GB200 Qwen3.6-27B prefix-repetition 实验中，命中率由 72.7% 升至 85.0%，请求吞吐由 9.09 升至 12.43 req/s。#64109 的固定 24 GiB 容量实验则虽增加 10.7% 的 KV tokens，峰值运行请求数仍为 11、吞吐变化在噪声内。两者分别说明修复缓存复用边界与减少容量预留可能影响不同瓶颈。\n\nFreeLong 将相关信息距离与总长度区分开；LinearSpec 与 DStreamer 直接利用目标状态，减少独立草稿缓存。LinearSpec 的并发实验也表明，容量回收可改善排队时延，而满载吞吐仍受 prefill 和计算制约。",
    opportunity:"核心是草稿究竟需要多少历史信息，以及保存这些信息的成本。优先对同一 checkpoint 做窗口开关和物理 KV 分配的正交对照，再比较目标局部特征、检索与任务结构感知方法。按上下文长度和工作流阶段测接受进度、草稿访存、KV 容量及 goodput；目标始终保留完整上下文作为无损基线，有损压缩另按质量契约评价。",
    evidence:[
      evidence("paper:Windowed-MTP"),
      evidence("paper:DLite"),
      evidence("paper:AgentSpec"),
      evidence("paper:AsymSpec"),
      evidence("paper:REST"),
      evidence("paper:MagicDec"),
      evidence("paper:LongSpec"),
      evidence("vllm#63245"),
      evidence("vllm#64109"),
      evidence("vllm#61589"),
      evidence("sglang#34043"),
      evidence("paper:FreeLong"),
      evidence("paper:LinearSpec"),
      evidence("paper:DStreamer")
    ]
  },
  {
    id:"distributed", title:"分布式投机的通信契约与专家负载协调",
    background:"大模型在线部署常使用 TP、DP、EP 或 PP 的组合。在 MoE 的 collective-coupled 配置中，额外验证 token 不仅增加 GEMM 行数，也改变专家覆盖、跨设备 dispatch/combine 和每个 rank 的工作量。若某个专家 rank 接收到大量候选，其余 rank 可能在通信边界等待；图填充产生的无效行甚至可能集中路由到一个专家。\n\n不同请求的接受概率及并发度因 rank 而异，局部最优 K 未必相同。但各 rank 不能任意决定参与 collective 的布局与顺序；同样总行数也可能对应不同的逐请求边界。问题在于怎样保留有价值的异质性，同时使共享通信计划合法且代价可控。",
    limitations:"多卡投机已有 TP 决策一致性、padding mask 与 DP 图容量协调等工程机制。它们分别解决不同层面的正确性和效率问题；专家路由与最慢 rank 的联合代价仍依赖部署条件。\n\nHybridSpec 利用路由信息改善验证成本选择，其主实验的固定候选及统一验证长度与多 rank 不规则执行仍是不同场景。vLLM Dynamic SD 对存在 DP collective 耦合的 MoE 默认回退至静态 K；#62769 则由 TP rank0 广播 Adaptive Verification 的预算和逐请求容量，解决布局分歧：真实 TP2/4 回归覆盖等总量但请求边界不同的情形，作者的 ROCm serving 对照 c1/c16/c64 吞吐变化分别为 +0.9%、+0.1%、−0.1%；trimmed step 的无重叠最坏附加通信约 64–68 μs。#70653 进一步针对 DFlash2 近似平局造成的跨 TP 候选分歧，在选择前汇总条件分数；该方案增加归约，性能与一致性需要共同衡量。\n\nAscend #20242 修复 FULL graph 无效填充行造成的 MC2 专家热点。其 TP16/EP16 对照中，c1 有 8/16 padding 行，TPOT 92.5→83.9 ms；c16 无 padding，113.1→113.3 ms。该条件性结果将虚假填充负载和真实专家热点区分开。vLLM #70191 尝试在 DP 同步选择图之后，利用已确定图容量接纳更多 DSpark 候选，减少预算过于保守导致的空闲。这些机制分别优化决策一致性、虚假行与图容量使用，尚不能由单一长度曲线解释真实专家路由、慢 rank 和通信重叠之间的关系。\n\nWISP 则研究端云草稿与验证的异构部署，以验证时延估计和 SLO 批调度控制干扰；其网络契约不能与 TP/EP collective 混为一谈，但提供了不同的资源协调基线。",
    opportunity:"在现有 TP 一致性、MC2 padding mask 和 DP refill 基础上，固定共享图容量、候选和路由轨迹，比较统一预算与实际有效行分配。观察专家负载、dispatch/combine、最慢 rank 等待及尾延迟。只有局部预算协调的收益超过新增通信和形状约束，才值得设计新策略；普通 MoE 负载均衡本身不属于这里的独立贡献。",
    evidence:[
      evidence("paper:EVICT"),
      evidence("paper:HybridSpec"),
      evidence("vllm#62769"),
      evidence("vllm-ascend#20242"),
      evidence("vllm#70191"),
      evidence("vllm#70653"),
      evidence("paper:WISP")
    ]
  },
  {
    id:"critical-path", title:"草稿—验证—采样的关键路径与算子协同",
    background:"低并发交互式推理往往以降低每个输出 token 的等待时间为目标。并行草稿虽然减少模型前向次数，但顺序精化、LM Head、跨 rank 归约、拒绝采样、metadata 及 device/host 同步仍可能串行暴露。更高并发下，验证内核、状态访存和通信又可能替代草稿成为瓶颈。单阶段耗时只有处于执行依赖图的关键路径上，才直接影响整轮时延。\n\n不同草稿架构的计算形态也不同：小型 AR 草稿重复访问权重，EAGLE 利用目标特征仍有多轮预测，DFlash 将多个预测位置并行化，DSpark 在并行主干后保留 Markov 精化。对于后者，进一步加速主干未必能够消除顺序采样和概率缓存成本。",
    limitations:"现有工作已通过并行草稿、专用执行器、图捕获、同步消除、权重驻留和融合减少串行开销。需要先确定哪一阶段仍暴露在整轮关键路径，再解释各局部收益。\n\nEAGLE-3、DFlash 与 DSpark 改变了草稿计算依赖；Weights That Stay 将串行 head 的不可变投影权重驻留到整个 walk：H100 B1、V152k 的同 INT8 消融中，单次融合使拟合每步成本改善 1.49×，驻留再改善 2.53×；V248k 的部分驻留仍需约 41 MB/step。融合、驻留与词表裁剪是不同的数据移动优化。工业实现已开始复用目标专用执行器并融合草稿阶段。vLLM #68701 在 Kimi K3.1 的专用 DSpark 路径中将草稿耗时由 751 降至 463 μs，但完整 step 仅由约 8.39 降至 8.12 ms，原草稿占比不足一成。这说明局部降幅很大时，整轮收益仍受 Target Verify 主导。\n\nAscend #20254 针对 910B 的拒绝采样 host dispatch 开销提议将多 kernel 纳入单次 ACL Graph；#22473 在所有草稿 attention groups 使用 FA3 的条件下跳过 CPU 长度回读，作者的 Step5 decode-only profile 中草稿至下一目标前向的间隔由约 2.265 ms 降至 0.057 ms。#23657 进一步针对 DSpark 的 reduced vocabulary，让 Markov 每步在紧凑词表中采样，最后映射至目标词表，代价是额外的紧凑缓存与支持条件。已有融合、异步及图优化逐步移动关键路径，因此不能仅以某个历史慢 kernel 为研究动机。\n\nNanoSpec 的动态紧凑词表将草稿输出投影变为信息选择与数据搬运问题；Saguaro 尝试在当前验证期间预测提交路径并提前草拟下一轮。后者改变跨轮依赖图，原文使用独立 draft GPU；几何 fan-out 与 proposal 概率重加权必须分别对照，不能当作同设备 stream 优化。\n\nWavefront 以低秩 base 与固定轮次并行因果精化减少全词表投影和顺序依赖；MineDraft 将不同请求批的草稿和验证重叠，原实验 TP4 target 外另加独立 draft GPU，且禁用 chunked prefill；和 Saguaro 针对同请求未来提交路径的提前投机不同。应把跨批流水作为独立基线：若双批导致 target 利用率下降、额外 KV 常驻或排队时延上升，隐藏草稿不一定改善服务。\n\nAscend #24338 将 LM Head、采样及变长验证纳入图重放；DMTP 的接受长度略高于 DFlash2，但原生 MTP 步仍在图外，作者报告吞吐略低。HeadStart 在单 H200 上通过预测验证结果重叠跨轮草稿，PaPaSpec 则以 prefix/depth-causal conditioning 逐步消费目标 latent，主要对照额外使用一张 H100。DMTP 论文的 SGLang TP4 图执行实现相对 DFlash 提升吞吐；与 vLLM 的 eager MTP 步形成不同的执行条件。",
    opportunity:"以真实整轮执行 DAG 找出仍暴露的串行依赖，按可消除的时间占比选择融合、权重驻留、设备端 metadata、跨批流水或跨轮预计算。固定候选用于归因，真实生成用于端到端验证；与现有专用执行器和图重放比较，并计入额外设备、显存及排队成本。草稿已非关键路径时，应优先优化验证或状态流量。",
    evidence:[
      evidence("paper:MineDraft"),
      evidence("paper:EAGLE-3"),
      evidence("paper:DFlash"),
      evidence("vllm-ascend#22473"),
      evidence("paper:DSpark"),
      evidence("paper:Weights That Stay"),
      evidence("vllm#68701"),
      evidence("vllm-ascend#20254"),
      evidence("vllm-ascend#23657"),
      evidence("paper:NanoSpec"),
      evidence("paper:Saguaro"),
      evidence("paper:Wavefront"),
      evidence("vllm-ascend#24338"),
      evidence("paper:HeadStart"),
      evidence("vllm#71185"),
      evidence("paper:PaPaSpec"),
      evidence("paper:DMTP")
    ]
  },
  {
    id:"profitability",title:"动态服务负载下的投机启停、资源回收与性能评测",
    background:"实际请求到达率、生成长度与内容分布并不稳定。交互服务可能在低并发时追求 ITL，在突发负载时转向吞吐和 SLO goodput；RL rollout 则从大批量逐渐进入少量长尾请求。投机配置在一个稳定 operating point 上有效，不意味着在整段服务轨迹上有效。\n\n即使将 K 设置为 0，推测框架仍可能保留草稿权重、KV、概率缓存和 graph workspace，或者继续执行状态维护与特殊采样路径。因而关闭候选、恢复普通解码执行、释放推测资源是三个不同层次的问题；固定 batch 测试难以揭示资源迁移、冷启动、重新捕获和重新填充缓存带来的转换成本。",
    limitations:"已有策略能够按负载选择 K、提议方法或验证预算，社区也已处理部分不必要的 prefill 资源与运行时开销。是否真正回到 AR 路径、释放显存及改善动态负载 goodput，是不同层次的评价。\n\nBanditSpec 利用 bandit 选择推测配置，SmartSpec 从 goodput 优化服务，AdaServe 将验证预算与多 SLO 关联，TableTune 则测量 batch size × draft length 成本表，运行时只纠正接受率而不更新成本。其 DFlash K8 实际 step 成本可达零接受画像的 1.3–1.9 倍，c128 仍落后最优固定 K 约 10%；这正是静态成本画像的边界。SmartSpec 的草稿 prefill 禁用则作用于新请求整个生命周期，不是瞬时启停。这些策略可以改善稳定或变化负载下的配置选择，但实际部署还取决于候选配置是否同时驻留、图捕获与可用 KV 容量是否发生变化。SPEED-Bench 与 Performance or Illusion? 进一步强调任务分布与基线设置对评价的影响。\n\nvLLM #65175 修复 XPress 的接受率估计器后，AV 在 c1/c8 仍约损失 8% 吞吐，而 c32 起超过关闭 AV 的配置，证明修复算法后仍有实际收益边界。#62784 已在没有请求需要候选时令 K=0，但仍维护草稿上下文状态；#67291 在 P/D 的 context-KV-only prefill 路径取消无用的草稿 metadata builder 与 workspace。Ascend #22485 按实际状态消费者释放 DSpark 不使用的 HC buffer。SGLang #50966 的作者实验中 steps=0 的 KDA ReplaySSM 路径仍比真正普通解码慢 7–16%，因而提议原地提交单 token。这些工作表明策略启停与真实资源生命周期必须共同考察。\n\nEfficientRollout 进一步面向持续更新的 RL policy，通过量化自草稿和长尾负载启停避免独立草稿漂移；其 v2 Table 2 报告相对 accelerated AR rollout 基线，rollout 时延最高下降 24.2%、RL 端到端时延最高下降 15.6%；训练场景的完整 rollout 完成时间不能与在线服务 goodput 混用。\n\nSpecSearch 已将方法、长度与精度联合选择纳入设备和 workload 搜索；其完整标定支持动态 K，而学习预测器目前仅选静态配置。因此新的启停机制需要超越静态配置画像，显式衡量切换和资源恢复成本。Performance or Illusion? 的组合 proposer oracle 假设完美选择，且未计草稿 KV 恢复，适合作为理想上界而非部署结果。\n\nvLLM #72106 通过实际接受深度与分阶段探测识别负收益并恢复投机；#72618 说明拒绝采样峰值还会影响 KV 容量画像。两者分别涉及控制策略与资源预算。",
    opportunity:"研究不同运行模式何时值得切换，而非重复求最优 K。先在相同硬件预算与流量轨迹下对照真正 AR、常驻 K=0、最佳固定投机及已有在线策略，再测显存释放、草稿状态恢复、图重捕获等切换成本。针对突发到达、P/D 和 RL 长尾分别比较容量、SLO goodput 与尾延迟，判断低频或动态切换是否存在净收益。",
    evidence:[
      evidence("paper:SpecSearch"),
      evidence("paper:BanditSpec"),
      evidence("paper:SmartSpec"),
      evidence("paper:AdaServe"),
      evidence("paper:TableTune"),
      evidence("paper:SPEED-Bench"),
      evidence("paper:Speculative Decoding: Performance or Illusion?"),
      evidence("vllm#65175"),
      evidence("vllm#62784"),
      evidence("vllm#67291"),
      evidence("vllm-ascend#22485"),
      evidence("sglang#50966"),
      evidence("paper:EfficientRollout"),
      evidence("vllm#72106"),
      evidence("vllm#72618"),
      evidence("paper:CurveK")
    ]
  },
  {
    id:"sampling-correctness", title:"推测采样的输出正确性与生成约束",
    background:"标准推测解码允许草稿与目标模型的分布不同，但候选只有在符合验证规则时才能成为输出。贪心解码要求保持目标模型的确定性选择；随机解码则要求最终输出遵循目标模型的参考采样分布，而不是要求不同随机运行逐字相同。若基于已采样 token 重新筛选候选、修改词表支持或跨位置应用 grammar/禁用词约束，验证器必须使用实际提议与目标分布，不能把候选行视为相互独立的普通请求。否则，即使接受率较高、吞吐改善，也可能改变输出分布或违反生成约束。",
    limitations:"标准线性推测采样的分布正确性已有明确算法与证明。Leviathan et al. 的 Algorithm 1 使用实际条件提议分布进行接受与残差纠正；Block Verification 在给定提议及固定长度条件下改变验证规则，仍保持目标分布并改善期望输出；temperature=0 时退化为逐 token 验证。两者为正确性分析提供成熟参照。\n\n扩展机制的关键是保持这些证明的前提。DSpark 的 Appendix A 说明事后候选筛选可能改变有效 proposal law；ForeSpark 在草稿生成之前控制预算，改变了决策时机；§7.5 亦报告 temperature=1 的吞吐实验，但性能对照并非随机分布证明。HybridSpec 在读取候选路由后仍可保持分布，是因为采用 point-mass 验证且选择先于验证随机数，并要求目标前缀因果性；不能推广到随机 q 的标准 p/q 拒绝采样。D-cut 的 Appendix B 则给出因果接纳或预定预算的随机提议处理。工程方面，vLLM #70590 补充 MRV2 状态化 logits processor 的文档、示例和 GPU 测试，说明候选行的条件上下文以及禁用词约束如何在投机模式中保持有效；该 PR 并非通用运行时修复，其测试也不能代替分布证明。树拓扑、祖先 mask 和状态提交则在候选树及状态恢复问题中另行讨论。\n\nAscend #24719 进一步暴露有限精度下残差质量为零及累计概率阈值越界等问题，适合纳入具体的数值正确性回归。",
    opportunity:"标准线性精确推测采样已有成熟解决方法。扩展到动态筛选、树/块验证或约束生成时，明确实际 proposal law、选择信息与约束状态，优先复用适用的已证明规则。通过小词表概率枚举、随机分布测试和多轮状态 oracle 检查前提；仅在存在具体反例或未覆盖的生成约束时设计新的 verifier。",
    evidence:[
      evidence("paper:Leviathan et al."),
      evidence("paper:Block Verification"),
      evidence("paper:DSpark"),
      evidence("paper:ForeSpark"),
      evidence("paper:HybridSpec"),
      evidence("paper:D-cut"),
      evidence("vllm#70590"),
      evidence("vllm-ascend#24719")
    ]
  },
  {
    id:"tree-verification",
    title:"候选几何、分支条件与验证规则的协同设计",
    background:"候选树能够在一次目标前向中覆盖多个可能延续，但节点数、深度、分支条件概率和实际物理执行行是不同变量。块并行草稿输出的边缘分布未必适用于离开主链后的前缀；树越宽，未访问分支的 KV、递推状态和验证算力越可能成为无效工作。更重要的是，树结构和采样规则共同决定真正的 proposal law，评分较高并不意味着可以任意接受。",
    limitations:"已有候选树通过共享前缀和祖先约束增加覆盖范围，且已有硬件成本感知拓扑和动态裁剪方法。此处重点是候选几何、物理执行形状与状态提交；验证规则的分布正确性单独讨论。\n\nSpecInfer 用祖先 mask 共享前缀，Sequoia 联合树拓扑、设备成本与验证算法。Block Verification 表明即使候选不变，改变合法接受规则也可提高期望输出；标准推测采样的分布证明则要求实际条件提议分布。DDTree 从块扩散的逐位置边缘分布构造固定预算树，DForkTree 诊断主链之外的条件前缀失配，以离线 target 生成语料的 PMI 重加权分支，保留候选外尾部质量；JetSpec 在草稿隐藏表示上施加块内因果约束，改善深度分布，但仍用共享深度分布构树，并非对实际每条采样分支重新前向。DForkTree 的 Table 2 在固定 64 节点/23 位置下将 marginal scores 的 515 tok/s 提高到单权重 trigram PMI 的 550 tok/s，而 fork-aware 权重进一步达到 554 tok/s。主要增益来自历史信息；v2 Appendix B 明确 0.7% 的额外分叉权重收益置信区间含零。其 GPU 搜索最优性限代理路径分数和固定候选集合。JetSpec 则需要专门训练，单流高预算和线上 vLLM 实验是两类证据。Ascend #23324 提议将树构建、祖先注意力、GDN/卷积、KV compact 和 ACLGraph 集成到 MRV2，GSM8K 的线性 K15→树预算 32 从 148.37 到 189.77 tok/s，但 MRCR 树预算 32 为 51.15 tok/s，基本等于线性 K7 的 51.16；#23808 进一步动态裁剪树。#70590 还说明采样约束本身可以有跨位置状态，不能把每个候选行当作独立请求。\n\nCAST、ECHO 与 D3Tree 分别将硬件成本、批内深宽竞争和学习式节点生存率纳入树优化；必须比较相同候选质量和有效物理行约束。EAGLE-Pangu 的 NPU 分支提交、安全索引及 eager 对照进一步说明树移植需要验证后端状态不变量，不只是实现一个 tree attention kernel。",
    opportunity:"固定 drafter、候选深度、有效验证节点与 verifier，比较边缘概率、PMI、学习式分支评分和重条件化的增量价值；再固定树比较构建与状态提交成本。重点诊断真 token 不在候选集合和排名错误两种失效，区分代理最优树与真实墙钟最优。以链式强基线、高并发与长历史共同检验树是否仍有收益。",
    evidence:[
      evidence("paper:CAST"),
      evidence("paper:ECHO"),
      evidence("paper:D3Tree"),
      evidence("paper:EAGLE-Pangu"),
      evidence("paper:Leviathan et al."),
      evidence("paper:SpecInfer"),
      evidence("paper:Sequoia"),
      evidence("paper:Block Verification"),
      evidence("paper:DForkTree"),
      evidence("paper:JetSpec"),
      evidence("paper:DSpark"),
      evidence("vllm-ascend#23324"),
      evidence("vllm-ascend#23808"),
      evidence("vllm#70590"),
      evidence("paper:DDTree")
    ]
  },
  {
    id:"draft-alignment",
    title:"草稿训练、表示与 Serving 有效进度的协同优化",
    background:"草稿更准确不一定更快。训练目标可能优化逐 token 准确率或 KL，却未优化首次拒绝之前的有效前缀；模型加深、特征注入、词表投影和自回归精化又增加实际执行成本。目标 checkpoint、温度与任务分布变化时，同一个训练好的草稿也可能失去收益。这里研究如何改变提议本身，与固定候选轨迹上的执行优化不同。",
    limitations:"草稿训练、目标特征、并行结构及词表局部性已有多种优化路径。接受长度是中间指标；比较草稿设计必须同时控制目标、训练条件、实际执行成本与验证契约。\n\nDistillSpec 将蒸馏数据与解码策略对齐，EAGLE-3 通过多层目标特征和 training-time test 缓解训练推理差异；DFlash 改用并行块主干，DSpark 引入顺序精化。REAL Loss 直接针对真实随机采样期望接受长度，而非仅用 greedy token accuracy；其同一 Domino 草稿的五种子对照中随机接受长度 4.792 对 4.740（static LK），而 greedy 下 static LK 略优；主要价值在纠正路径估计偏差及降低梯度方差，而非已证明服务加速。Wavefront 使用低秩 base 和读取块内全部前缀的并行修正头，改变草稿结构及执行依赖。NanoSpec 与 Ascend #23657 则从词表局部性和 reduced-vocab 采样改变实际 LM Head/Markov 成本，说明草稿结构与执行接口都决定收益。\n\nDStreamer 的接受对齐训练与 DMTP 的原生预测层复用进一步表明，草稿训练与运行时成本需要联合比较。",
    opportunity:"以同 target、训练预算、部署资源和质量契约下的接受进度—实际成本 Pareto 前沿评价草稿。分别做同结构不同 loss、同训练条件不同表示/依赖结构、固定候选的 runtime 消融。优先用公开草稿验证实际任务分布中的 headroom；只有候选质量成为主导瓶颈，才值得引入新训练方法。",
    evidence:[
      evidence("paper:DistillSpec"),
      evidence("paper:EAGLE-3"),
      evidence("paper:DFlash"),
      evidence("paper:DSpark"),
      evidence("paper:REAL Loss"),
      evidence("paper:NanoSpec"),
      evidence("paper:JetSpec"),
      evidence("vllm-ascend#23657"),
      evidence("vllm#66612"),
      evidence("paper:Wavefront"),
      evidence("paper:DStreamer"),
      evidence("vllm#71185"),
      evidence("paper:DMTP")
    ]
  }
];

export type SpecDecBaselineSource = { title: string; href: string; note: string };

// Public upstream implementation sources are distinct from paper/PR cards.
export const specDecBaselineSources: Record<string, SpecDecBaselineSource[]> = {
  "physical-budget": [
    {
      "title": "vLLM Dynamic SD",
      "href": "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/dynamic_speculative_decoding.md",
      "note": "按 batch size 查表选择 K（含0）；耦合 MoE DP 回退静态 K，dense 独立 DP 不同。"
    },
    {
      "title": "vLLM Adaptive Verification",
      "href": "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/adaptive_verification.md",
      "note": "全局 survival probability 排序 + startup 形状成本画像；当前快照要求 FULL graph、支持 device-decided query length，排除 LoRA/PP。"
    },
    {
      "title": "DeepInfer variable-length MTP scheduler",
      "href": "https://github.com/deepseek-ai/DeepInfer/blob/a679bb86ce36e883a98a97733492b686e5b9a08e/csrc/engine/mtp_varlen.hpp",
      "note": "维护 sampler 滑动中位数和分 graph size 的 forward 残差估计，结合启动画像进行动态预算。"
    }
  ],
  "state-commit": [
    {
      "title": "vLLM-Ascend SpecDec guide",
      "href": "https://github.com/vllm-project/vllm-ascend/blob/518e373bc375500675e0568eb091495e28eb0ac3/docs/source/user_guide/feature_guide/speculative_decoding.md",
      "note": "模型、方法、硬件和验证规则支持以具体版本为准。"
    },
    {
      "title": "SGLang SpecDec guide",
      "href": "https://github.com/sgl-project/sglang/blob/f4c16239a557734690ff6652e392f36ac3788798/docs/docs/advanced_features/speculative_decoding.mdx",
      "note": "区分 MTP、DFlash、block verification 与 overlap 的支持条件。"
    }
  ],
  "history": [
    {
      "title": "SGLang #32673 · Built-in EAGLE/MTP draft window",
      "href": "https://github.com/sgl-project/sglang/pull/32673",
      "note": "已合入；共享 draft-decode index builder 缩短 KV 列表，适用 Triton 与 FlashInfer draft backend。论文中的 ring-buffer reclaim 不属于此 PR。"
    },
    {
      "title": "DeepInfer deployment Q&A",
      "href": "https://github.com/deepseek-ai/DeepInfer/blob/a679bb86ce36e883a98a97733492b686e5b9a08e/doc/inference_deployment_qa.md",
      "note": "YOCO/SWA 的 APC hit 与可回溯尾部、DSpark变长验证相互约束；生产部署机制实例。"
    }
  ],
  "distributed": [
    {
      "title": "vLLM Dynamic SD",
      "href": "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/dynamic_speculative_decoding.md",
      "note": "按 batch size 查表选择 K（含0）；耦合 MoE DP 回退静态 K，dense 独立 DP 不同。"
    },
    {
      "title": "vLLM Adaptive Verification",
      "href": "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/adaptive_verification.md",
      "note": "全局 survival probability 排序 + startup 形状成本画像；当前快照要求 FULL graph、支持 device-decided query length，排除 LoRA/PP。"
    }
  ],
  "critical-path": [
    {
      "title": "DeepInfer TileLang verification scheduling",
      "href": "https://github.com/deepseek-ai/DeepInfer/blob/a679bb86ce36e883a98a97733492b686e5b9a08e/deepinfer/model_executor/layers/tilelang_ops/schedule_mtp_varlen.py",
      "note": "实际变长验证的设备执行入口；硬件、编译环境及模型条件需匹配。"
    }
  ],
  "profitability": [
    {
      "title": "vLLM Dynamic SD",
      "href": "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/dynamic_speculative_decoding.md",
      "note": "按 batch size 查表选择 K（含0）；耦合 MoE DP 回退静态 K，dense 独立 DP 不同。"
    }
  ],
  "sampling-correctness": [
    {
      title: "vLLM Rejection Sampler",
      href: "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/vllm/v1/worker/gpu/spec_decode/rejection_sampler.py",
      note: "核查目标与草稿概率、接受前缀和修正 token 的实际实现；具体方法和采样配置以该源码快照为准。"
    },
    {
      title: "vLLM Adaptive Verification",
      href: "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/adaptive_verification.md",
      note: "核查动态验证适用条件和候选预算的控制边界。"
    }
  ],
  "tree-verification": [
    {
      "title": "vLLM-Ascend SpecDec guide",
      "href": "https://github.com/vllm-project/vllm-ascend/blob/518e373bc375500675e0568eb091495e28eb0ac3/docs/source/user_guide/feature_guide/speculative_decoding.md",
      "note": "模型、方法、硬件和验证规则支持以具体版本为准。"
    },
    {
      "title": "vLLM Adaptive Verification",
      "href": "https://github.com/vllm-project/vllm/blob/24bf1ef10180c6c773ac67ef722877e0f0b4ab22/docs/features/speculative_decoding/adaptive_verification.md",
      "note": "全局 survival probability 排序 + startup 形状成本画像；当前快照要求 FULL graph、支持 device-decided query length，排除 LoRA/PP。"
    }
  ],
  "draft-alignment": [
    {
      "title": "vLLM Speculators",
      "href": "https://github.com/vllm-project/speculators",
      "note": "公开草稿训练、模型与部署工程入口；训练权重、目标特征接口和实际 verifier 需配套。"
    },
    {
      "title": "DFlash author code",
      "href": "https://github.com/z-lab/dflash/tree/07ebd93db9f472af339b644bb70221ad8428328a",
      "note": "固定源码入口；原始 DFlash 与后续 DFlash2 需要分别匹配论文、模型与实现。"
    }
  ]
};

// Context-specific contributions for materials reused across several problems.
export const specDecRelevance: Record<string, Record<string, string>> = {
  "physical-budget": {
    "paper:CurveK": "基于实际接受进度估计不同 K 的边际收益，以实测成本曲线选择批共享宽度。",
    "paper:D-cut": "跨请求前缀预算和实测成本选择。",
    "paper:ECHO": "批内候选深度与宽度竞争下的预算分配。",
    "paper:D3Tree": "条件生存率估计与 GEMM tile 对齐预算。",
    "paper:DSpark": "置信驱动验证预算及事后筛选的概率边界。",
    "paper:EVICT": "以测得的 MoE 验证代价评估候选边际收益。",
    "paper:HybridSpec": "利用早期路由信息估计实例相关验证成本。",
    "vllm#66612": "逻辑 K 的缩减必须传递到草稿物理 query 宽度。",
    "vllm-ascend#23808": "预算变长时需维持祖先闭合与执行图覆盖。",
    "paper:ForeSpark": "将联合预算决策前移至草稿生成前。"
  },
  "state-commit": {
    "paper:HybridSpec": "混合模型执行中的验证与状态恢复联合代价。",
    "sglang#34043": "缓存命中后恢复的卷积状态必须对应有效前缀。"
  },
  "history": {
    "paper:DStreamer": "共享目标层 KV 降低独立草稿历史的驻留与访问成本；仍需计入 adapter 计算。",
    "sglang#34043": "相同文本前缀不保证物理缓存恢复的状态正确。"
  },
  "distributed": {
    "paper:EVICT": "MoE 验证平均代价模型是跨 rank 成本研究的对照，而非通信契约方案。",
    "paper:HybridSpec": "路由感知验证与多客户端统一长度的实验边界。"
  },
  "critical-path": {
    "vllm#71185": "DMTP 的原生 MTP 首步仍在图外，接受长度改善不必然转化为整轮加速。",
    "paper:DMTP": "原生 MTP 首步与并行块草稿的串并行组合；计入首步额外耗时及图覆盖条件。",
    "paper:DSpark": "并行主干之后仍有顺序 Markov 精化开销。",
    "paper:EAGLE-3": "目标特征辅助候选仍有逐步草稿依赖。",
    "paper:DFlash": "并行块生成改变草稿关键路径。",
    "vllm-ascend#23657": "紧凑词表缩减每步 Markov 采样的实际工作量。",
    "paper:NanoSpec": "动态词表选择与访存改变 draft time。",
    "paper:Wavefront": "低秩投影和固定轮次并行因果精化改变依赖。"
  },
  "profitability": {
    "paper:CurveK": "接受曲线在线更新与批共享 K 的吞吐/SLO 对照；成本标定和启发式外推限定适用范围。"
  },
  "sampling-correctness": {
    "paper:Leviathan et al.": "线性精确推测采样的接受和残差纠正规则。",
    "paper:Block Verification": "合法替代验证规则及其分布保证。",
    "paper:DSpark": "Appendix A 给出事后候选选择的采样偏差边界。",
    "paper:ForeSpark": "草稿前控制与草稿后筛选的决策时机区别。",
    "paper:HybridSpec": "确定候选的 point-mass 验证及路由筛选正确性前提。",
    "paper:D-cut": "Appendix B 的随机提议因果接纳与预算约束。",
    "vllm#70590": "状态化 logits processor 的候选行语义、示例与 GPU 功能测试。"
  },
  "tree-verification": {
    "paper:ECHO": "统一批树中节点深度与宽度的组织。",
    "paper:D3Tree": "节点生存率剪枝与硬件形状约束。",
    "paper:DSpark": "块并行提议的条件依赖及其对分叉的限制。",
    "paper:Leviathan et al.": "树扩展必须尊重标准精确采样的实际提议前提。",
    "paper:Block Verification": "固定候选条件下比较验证规则，而非混同拓扑收益。",
    "paper:JetSpec": "块内表示级因果训练改善候选排序，不等于逐实际分支条件化。",
    "vllm-ascend#23808": "祖先闭合的动态节点预算及 eager fallback。",
    "vllm#70590": "候选验证行还可能携带跨位置的采样约束；该文档及测试说明其具体语义。"
  },
  "draft-alignment": {
    "paper:DStreamer": "接受对齐训练针对有效前缀进度优化共享 KV 的 diffusion adapter。",
    "vllm#71185": "原生 MTP 首 token 改善接受长度，但实际 Serving 仍受图外执行成本影响。",
    "paper:DMTP": "双 anchor 与 MTP hidden residual 联合改善块草稿首位置及后续前缀的接受进度。",
    "paper:DSpark": "Markov 条件化改善块内后续候选。",
    "paper:EAGLE-3": "多层目标特征与 training-time test 的训练对齐。",
    "paper:DFlash": "并行块草稿结构及目标特征注入。",
    "paper:NanoSpec": "动态词表改变提议表示与部署成本。",
    "paper:JetSpec": "因果表示训练、目标对齐与候选质量。",
    "vllm-ascend#23657": "严格递增 reduced-vocab 映射限定采样接口。",
    "vllm#66612": "缩短块宽可能改变候选质量，不能当作纯执行优化。",
    "paper:Wavefront": "低秩基础预测、因果精化与训练结构的联合影响。"
  }
};
