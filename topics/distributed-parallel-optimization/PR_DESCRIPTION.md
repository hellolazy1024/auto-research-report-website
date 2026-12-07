# 提交说明

此文件按《社区研报技术专题开发指南》要求准备。用户于2026-12-02明确授权推送分支并创建PR；提交前检查保留在验证报告中，不代表远端CI已经通过。

建议标题：`feat(topics): 新增分布式并行计算优化专题`

目标仓库：`intellistream/auto-research-report-website`；目标分支：`main`；开发分支：`codex/distributed-parallel-optimization`。

以下为可用于评审的正文：

---

## 专题名称与关联任务

新增「分布式并行计算优化」，关联 #138，入口为 `/#/topics/distributed-parallel-optimization`。首期聚焦大模型推理的多设备计算切分、数据交换和扩展效率，覆盖单机多卡及跨节点布局。

Closes #138

## 修改的板块

- **导引**：介绍 DP、TP、PP、EP、CP 的切分对象和设备协作；提供原创切分图、两节点拓扑、计算/通信反例、PP时间线和EP热点交互。所有教学数字显式标注假设。
- **专题剖析**：按配置与拓扑、集合通信与重叠、PP阶段不均衡、上下文分片与正确性、专家热点五个问题组织；每题采用「背景与场景—现有工作与进展—研究机会」。5篇论文与4个PR均提供「研究问题—优化方法—效果与边界」完整详情及来源定位。
- **网站接入**：复用现有布局、目录、分析、弹窗、校验与路由；目录末尾追加，接入全局搜索及社区内容索引，保留原专题排序。补充SGLang仓库标签与计数，支持筛选、检索、问题/卡片稳定链接及键盘操作。
- **维护资料**：独立的问题/论文/PR维护源、生成校验脚本、最新版Issue快照、来源登记及验证报告。

## 主要内容与原始材料

论文起点包括 [AlpaServe v2](https://arxiv.org/html/2302.11665v2)、[FlashOverlap v2](https://arxiv.org/html/2504.19519v2)、[在线PP研究](https://www.usenix.org/system/files/osdi26-hwang.pdf)、[LoongServe v2](https://arxiv.org/html/2404.09526v2)，并补充通信压缩研究。逐篇版本、方法/实验/限制核读位置见仓库文件 `topics/distributed-parallel-optimization/paper-sources.md`；所有论文标记为正文重点核读，不冒称全文精读或本地复现。

工程材料包括 [vLLM #66027](https://github.com/vllm-project/vllm/pull/66027)、[vLLM-Ascend #22983](https://github.com/vllm-project/vllm-ascend/pull/22983)、[vLLM-Ascend #23597](https://github.com/vllm-project/vllm-ascend/pull/23597)与[SGLang #47574](https://github.com/sgl-project/sglang/pull/47574)。固定head、合入状态、补丁定位及测试记录见仓库文件 `topics/distributed-parallel-optimization/pr-sources.md`。

内容明确区分：AlpaServe非自回归与模拟评估的适用范围；GPU结果与Ascend依据；[vLLM-Ascend #22983](https://github.com/vllm-project/vllm-ascend/pull/22983)的CPU布局、planner估计、正确性和后续实测；[vLLM-Ascend #23597](https://github.com/vllm-project/vllm-ascend/pull/23597)仅正确性修复；[SGLang #47574](https://github.com/sgl-project/sglang/pull/47574)的真实路由统计、迁移正确性与其他组合提交性能。没有把这些工作组成未经来源支持的落地链。

跨实例控制面、单卡算子、KV量化/复用、请求调度、完整MoE EPLB、具体流水执行重排及SLO策略通过相邻专题交叉引用；ACL Graph p4用于图执行的跨rank一致性边界。

## 本地检查结果

- `npm run check:topic-survey`、维护源生成一致性和 `git diff --check` 通过。
- Node22相关组件测试：当前源码6文件、128/128通过（排除临时校验副本）；社区内容索引：19/19通过。另覆盖日报索引加载/失败时专题PR仍可见、键盘选择一致及PR身份去重。
- `VITE_BASE_PATH=/auto-research-report-website/`、`VITE_WORKBENCH_MODE=public` 下 `npm run build` 通过TypeScript、专题/Group MOD前置检查及生产构建；专题chunk775.58kB，存在大chunk警告。
- Chrome在生产构建的仓库子路径预览中检查通过：桌面9张卡片直达和刷新、导引/剖析切换、筛选检索、全局搜索、空结果、前进后退、键盘打开/关闭和焦点恢复；日报索引503时本地SGLang结果仍可见和打开。390px窄屏检查导引、问题导航及空PCP查询卡片详情，未遍历全部卡片；无页面运行异常或横向溢出。

详细记录、复跑命令及截图见仓库文件 `topics/distributed-parallel-optimization/verification.md`。完整套件的既有Windows符号链接、Unix可执行文件及缺少FastAPI/uvicorn环境限制仍保留记录，不宣称全套测试全绿。Website工作流的后端pytest/ruff、wheel安装、全量npm测试及工作台构建仍须由CI验证；本地检查不代表CI已通过。没有进行本地GPU/NPU性能复验。指南未给出“七问法”完整定义，问题已交代场景、触发、行为、影响和约束，不能认证严格符合该未提供的方法定义。
