import type { AclGraphProblem } from "./aclgraph-analysis";
import {
  ampd, cronus, distServe, flowKv, fluidPd, kairos, libra, loongServe, memServe, mooncake, netKv, pdServe,
  ppd, pragmatic, prefillDeflection, splitwise, star, taiChi, tent,
} from "./pd-disaggregation-papers";
import {
  ascendAddresses, ascendDcp, asyncReservation, hostPool, kvFetchMetrics, mooncakeLostPeer,
  nixlBidirectional, nixlLease, nixlPush, nixlReshard, sglangAbort,
} from "./pd-disaggregation-prs";

export const pdProblems: AclGraphProblem[] = [
  {
    id: "capacity", slug: "capacity", index: 1, shortTitle: "阶段容量与部署",
    title: "同一批设备，该怎样在共置和分离之间选择并配置容量？",
    priorityBadge: "部署与调度",
    gap: {
      background: "部署前已经知道模型、设备拓扑和业务 SLO。流量从长输入短输出转向短输入长输出，或前缀命中率下降时，原来均衡的配比可能失效。继续沿用固定两池，瓶颈一端排队，另一端空转，两组还各自占用模型权重和交接资源。需要决定执行方式、两端副本数、并行、放置与调整时机，受到总设备、显存和链路容量约束。",
      existingLimitations: "DistServe 先估算各阶段可达承载率，再把并行、复制与可用的拓扑组合起来。Splitwise 将设备类型、功率和价格也纳入选择。两者奠定阶段画像的做法。Pragmatic Exploration 让共置和分离分别调优，再比较前沿：长输入及紧交互目标更可能受益，生成占重且目标宽松时共置可以省资源。Ascend P/D-Serve 与 Dynamo Planner 都让容量随负载变，前者按业务和 RoCE 域组织，后者靠阶段画像和预测补偿冷启动。预测失准或网络受限时，速率匹配仍需要重新校准。",
      researchOpportunity: "针对流量突变快于扩容的服务，测量冷启动、图预热、在途请求排空和前缀冷却的实际时间。记录固定配比、提前扩容和带滞回调整下损失的达标请求数及卡时。只有失配持续的时间足以弥补这些代价，切换才可能划算。测试应同时保留调优后的共置基线。",
      keyTakeaway: "先对两端分别画像，再按相同到达过程、总卡数和 SLO 比较完整工作点。设备并行度和 P/D 副本比要分别记录。",
    },
    papers: [distServe, splitwise, pdServe, pragmatic], prs: [],
  },
  {
    id: "routing", slug: "routing", index: 2, shortTitle: "配对、准入与排队",
    title: "P 能按时做完时，什么时候可以确定 D 也接得住？",
    priorityBadge: "部署与调度",
    gap: {
      background: "部署与实例池已固定。突发流量下，负载视图滞后，轮询或只选最快 P 可能提前产出一批等待交接的 KV。若抢先为每条请求在 D 分配接收页，等待传输的作业可能又占掉正在推进的批次需要的页。入口需要用两端剩余工作、有效前缀、可分配页与截止时间决定配对和准入。阶段内仍要决定已接纳任务的顺序。",
      existingLimitations: "P/D-Serve 用本地拒绝反推上游转发，缩短依赖中心旧负载的等待。Mooncake 在 P 的选择中计入命中和补算。DistServe 的按需 Pull 让 P 暂存数据，为 D 延后接收提供余地。vLLM #44560 在 D 的异步加载等场景扣除在途输入工作尚需的页，解决引擎级互等，跨节点配对和生成期所需页仍另算。Kairos 的优先级与批次余量能保护已准入任务的时限，只有 D 可接力时，这种局部调度才能兑现端到端收益。",
      researchOpportunity: "在 D 页紧张且 P 有余力的突发场景，对比不预留、D 精确前缀后缀预算、带过期时间的保守预留。先固定阶段内调度，扫负载上报滞后与输出长度误差。观测 P 已完成但无法接力的请求占比、D 空置预留的页秒数、拒绝与超时、端到端达标吞吐。若只是把等待从 D 转给 P，达标吞吐应能暴露这一点。",
      keyTakeaway: "配对决定去哪里，准入决定什么时候开始占资源，局部排序决定谁先执行。三处可以分别观测和消融。",
    },
    papers: [kairos], prs: [asyncReservation],
  },
  {
    id: "handoff", slug: "handoff", index: 3, shortTitle: "KV 交接协议",
    title: "两端页表和分片不同，D 怎样拿到已经写完的正确 KV？",
    priorityBadge: "KV 交接与复用",
    gap: {
      background: "已选定 P、D，下一步要把某请求的 KV 写进目标页。P 写完和 D 分配接收页的事件可能先后到达，设备组的 TP、DCP、层范围或数据格式也可能不同。只发 P 的物理地址，D 既不知道自己的目标页，也无法确认目标组该消费哪部分。输入是逻辑 token 位置、层与张量范围、两端的布局和页表，输出是每段读写范围和可消费事件。",
      existingLimitations: "Push/Pull 首先决定由谁发起 DMA。NIXL 初版 Push 允许源就绪和目标注册分别到达，匹配后才 WRITE。传输粒度是另一项选择：按请求推送仍等 P 完工，按层发出则可隐藏部分搬运。须重排时，NVFP4 按 KV 头连续布局切分，Ascend Mooncake 双侧 DCP 对齐 token 条带，HiSparse 则按层匹配 GPU/主机区及各组缺失后缀。逻辑相同的数据能否交接，取决于实际存储布局、连接器与完成协议。",
      researchOpportunity: "这些映射已有专项实现。部署回归可对每种拓扑检查源/目标片段字节、跨 chunk 尾部、空条带以及完成通知顺序，再对短输出做端到端一致性验证。有了跨平台对照前，先把不支持的配置作为兼容性边界记录。",
      keyTakeaway: "发起方向、搬运粒度、分片映射和消费时序是四项独立条件。两端能够单独启动并不代表能接通。",
    },
    papers: [], prs: [nixlPush, ascendDcp, nixlReshard, hostPool],
  },
  {
    id: "network-tail", slug: "network-tail", index: 4, shortTitle: "传输尾延迟",
    title: "P 已有可传的 KV，请求的交接为什么仍卡在尾部？",
    priorityBadge: "KV 交接与复用",
    gap: {
      background: "长输入的离散页面需构造大量描述符。多个请求同时到达送出点时，P→D 交接还会和缓存回填争用 NIC、PCIe 或架顶交换机上行。只在客户端看 TTFT，会把 D 没有接收页、端侧提交慢、真实网络排队和搬完后没有生成槽混在一起。要按请求测出关键等待，区分有效字节、提交、完成和 D 可执行事件。",
      existingLimitations: "FlowKV 将离散 KV 汇到连续缓冲，Ascend Mooncake #22661 保留现有传输调用并减少描述符和元数据。它们优化端侧开销。端点可选时，NetKV 加入拓扑和在途流信号减少碰撞，结果来自模拟。端点已定且有多条路径时，TENT 在传输层按切片分配 rail，端到端实机对照来自 HiCache 回填，另有优先级调度的传输微基准。vLLM 分阶段 gauge 可先判断请求堆在哪个阶段，但还需逐请求时间戳和网卡遥测来给尾延迟归因。",
      researchOpportunity: "固定两端实现，先分别制造同样字节数下的碎片、突发同步输送、以及外部回填竞争。区分低提交率与高背景占用后，再比较按在途字节准入和路径调度。跨租户报告 P99 交接、首二 token 间隔、背景流完成时间和达标吞吐。只有共享瓶颈被实测，流分类和优先级才有依据。",
      keyTakeaway: "提高空载带宽、优化端侧提交、在路由层避开共享路径，可以缓解不同环节的等待。",
    },
    papers: [flowKv, netKv, tent], prs: [ascendAddresses, kvFetchMetrics],
  },
  {
    id: "cache-reuse", slug: "cache-reuse", index: 5, shortTitle: "跨请求复用",
    title: "下一轮命中了旧 KV，什么时候值得跨池回填而不是重算？",
    priorityBadge: "KV 交接与复用",
    gap: {
      background: "第二轮多了工具结果或新对话，上一轮的部分历史在 P、部分生成状态在 D，或由共享缓存池保留。只看最长匹配可能选择排队更长、需要跨机搬更多字节的一端。决策需要输入前缀身份、缓存位置和可用期、未命中的范围与搬运代价，输出复用层级、选址与补算范围。层和模型版本、token 位置与有效租约必须兼容。",
      existingLimitations: "Mooncake 用目录和代价模型挑 P，考虑排队、远端前缀回填和增量计算。MemServe 通过共享接口让活跃状态和可跨请求复用的生成历史进入同一调度，实测局限于单机。NIXL 双向 Pull 让下一轮 P 可回读上一轮 D 的多余命中，只传必要 KV 并保留重算路径。就地命中省算力且少跨端流量，远端命中省算力但占网络，阈值和目录的代价由不同强度的网络竞争决定。",
      researchOpportunity: "针对 D 持有长历史、P 在本地仅命中短前缀的会话，比较固定 token 拉取阈值和按排队/网络估计动态阈值。对同一会话轨迹注入回填流竞争，记录双向有效字节、P 端节省的计算时长、D 端保留的页秒与联合 SLO。若动态信号过时，验证退回本地计算的代价是否更小。",
      keyTakeaway: "判断远端复用要以『比本地多省了多少计算』与『关键路径多等了多久』为口径，同时计算保留和干扰成本。",
    },
    papers: [mooncake, memServe], prs: [nixlBidirectional],
  },
  {
    id: "flexible-execution", slug: "flexible-execution", index: 6, shortTitle: "灵活分离",
    title: "P 排长队或 D 已有历史时，哪些 Prefill 可以留在 D？",
    priorityBadge: "执行边界与可靠性",
    gap: {
      background: "严格分离把新输入发给 P，但在多轮会话或突发请求中，P 可能排队很长，D 可能已有历史且生成预算宽裕。让 D 执行 Prefill 会少一段排队或数据搬运，也会拉长活跃 Decode 的步长。需要用新输入、缓存、P 端等待和 D 端预测生成时延选择位置及每步预算。约束包含已有请求的生成 SLO 与接收端显存。",
      existingLimitations: "AMPD 对绑定会话的 D 做本地/远端选择，重点是避免增量 Prefill 的往返。Arun 等的 Prefill Deflection 可把突发中新请求整段转给 D，并已实现按步时延估计选 chunk。TaiChi 用两类混合实例配置不同 chunk 预算，还能迁移已经生成一段的请求，优化平均 TPOT 与达标率。LoongServe 是相邻路线：改变一条长请求占用的序列并行组，解决另一种资源弹性问题。",
      researchOpportunity: "动态 chunk 已有原型，下一步可验证的是预测误差如何影响转派决策。用多轮回放叠加突发背景，比较固定裕量、随近期步时延误差变化的裕量与严格分离。记录被转派请求省下的首 token 等待、原有请求的 P99 ITL、接收页峰值与误判回退。若只满足平均 TPOT，仍要单列流式停顿。",
      keyTakeaway: "省下的是这条请求的远端等待，代价落在 D 上所有共享该批次的请求。评估时须看原有流和新流。",
    },
    papers: [ampd, prefillDeflection, taiChi, loongServe], prs: [],
  },
  {
    id: "failure-recovery", slug: "failure-recovery", index: 7, shortTitle: "失效与回收",
    title: "取消、断连或租约过期后，何时能安全复用两端的页？",
    priorityBadge: "执行边界与可靠性",
    gap: {
      background: "请求还在接收队列时，P 可能宣告失败、D 可能取消、租约可能过期，同时 DMA 还未完成。只靠业务请求的结束状态回收页会让在途传输读写已重用的内存；一律等固定超时又会长期占住页。需要分辨请求身份、传输是否已提交并完成、块仍由谁持有，决定失败、重试或重算以及何时释放源页与目标页。",
      existingLimitations: "Mooncake #65575 使控制面收到 P 失联后及时结束拉取。NIXL #66011 让 D 端在提交 READ 前按租约估计拒绝过期地址，这一判断依赖时钟与心跳估计。NIXL Push 的 #66795 另为提交中和在途写保留源页。SGLang 的取消补丁处理 P 应用层取消后的显式通知，随后依赖既有的等待在途写和释放协议。候选连接器的失败通知、停止搬运和页回收须各核查。",
      researchOpportunity: "针对实现做生命周期验证：分别覆盖未分配、已注册未发、已提交、完成但通知延迟以及取消后迟到完成。检查是否只结算一次、双方能否结束持有，并记录客户端已收到多少 token。只有传输完成语义和输出位置都能确定时，才有条件研究透明续传。",
      keyTakeaway: "地址租约决定还可不可以提交，完成或可靠取消决定延长的页持有期是否已经结束，客户端是否看到输出决定能否直接重试。",
    },
    papers: [], prs: [nixlLease, mooncakeLostPeer, sglangAbort],
  },
  {
    id: "multiturn-handoff", slug: "multiturn-handoff", index: 8, shortTitle: "多轮增量 Prefill 的轮中交接",
    title: "D₀ 已算完几个输入块，何时值得让 D₁ 接着算？",
    priorityBadge: "执行边界与可靠性",
    gap: {
      background: "多轮工具调用返回一段较长输入。持有会话历史 KV 的 D₀ 开始增量 Prefill，完成几个 chunk 后，新的解码流让 D₀ 变忙，或 D₁ 刚好腾出容量。此时还有输入要算，本轮尚未输出首 token。调度器可以留在 D₀、求助专用 P，或让 D₁ 续算。若 D₁ 代算后交回，D₀ 要能读取新 KV。若 D₁ 接管后续生成，还要给解码和下一轮会话留下空间。",
      existingLimitations: "轮首选址的 AMPD 和 PPD 利用原 D 的历史命中，节省往返。Libra、Cronus 和 FluidPD 已让两端接力算同一输入，分别在到达、派发前或 P 等待队列中确定 token 切点。DepthPivot 在派发时固定层切点，D 收到边界隐藏状态就能续算，前面各层的 KV 可在生成前到齐。若按 token 改派下一个 chunk，D₁ 在每层算注意力时就要读该层的历史 KV。执行中，FlowPrefill 能在原 P 抢占和恢复，TaiChi 与 STAR 能迁移已开始生成的请求。所核论文未给出增量 Prefill 已在 D₀ 执行后，依据新负载改派 D₁ 的端到端对照。",
      researchOpportunity: "在同一套 1P+2D 上重放短对话与长工具返回，让轮首策略和轮中策略同样能选 P、D₀、D₁，仅后者能在已完成的 chunk 边界重新决定。先估计交接免费时能挽回多少违约，再加入实际 KV 就绪时间。分别记录目标缺失字节、D₀/D₁ 原有流的 P99 ITL、当前会话首二 token 间隔和联合 SLO 达标吞吐。若实际轨迹多为单块增量，或负载在一轮内一直稳定，轮中决策的机会就很少。",
      keyTakeaway: "接手者要读到历史和本轮已完成的前缀。比较收益时统一算到首 token 已产生且后续 Decode 已就绪，并另测客户端看到首、次 token 的时间。",
    },
    papers: [ppd, fluidPd, libra, cronus, star], prs: [],
  },
];
