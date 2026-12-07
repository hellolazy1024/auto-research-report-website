# 内容审核修改记录

日期：2026-12-04（Asia/Shanghai）。对应 Issue #138、PR #139，修改基于审核版本 `45eb748370582a1bf295c9db09e451f46a5ebcf2`。本记录说明三条意见的修改及本地验证，供后续复审对照。

## 意见 1：先解释计算对象，再讲设备切分

- 导引第一节以一条 8-token 请求和四层模型介绍 token、激活、Prefill/Decode、查询 Q、键 K、值 V 和 KV Cache；说明保存的状态如何被后续查询使用。
- 在首次使用 rank 前说明通信组内的进程编号，以及教学例子中一个进程对应一张卡的假设。
- CP 图明确 A/B 卡分别保存哪段 K/V、B 卡计算第 8 个位置的查询，以及跨卡交换和合并结果的依赖。补充因果访问范围和结果恢复的含义。
- PP 图解释批次与微批，时间线说明 A/B/C 是同一轮拆出的三组请求工作，均需依次通过两个阶段；列明输入就绪、无组间生成依赖和理想耗时条件。
- 第四节沿用前面的请求说明长输入与历史 K/V；空分片例子区分有效查询、padding 和仍须参与的数据协作。

## 意见 2：将实现辨析移到进阶阅读

第一节只保留“名称相近不代表切分对象和通信相同”的提醒。Megatron SP、LoongServe ESP 和 vLLM PCP/DCP 的实现说明移到第四节末尾的进阶折叠区，默认收起，支持鼠标和键盘操作。

## 意见 3：补全公式参数、长度口径和条件

在 #22983 卡片的优化方法及证据摘记中明确：

- P 为 PCP 并行度，即 PCP 组内 rank 数，不是 DCP 并行度。
- 两式比较单个请求本轮调度、切分前，因尾块不足而仍需整请求复制的最大 Prefill token 数，不是每 rank 行数或已有 KV 长度。
- 说明限于该 PR 的 Ascend MRV2 双块切分路径，PCP>1 且 DCP>1。
- PCP8 时旧式 `(2P−1)²=225`，新式 `3P−1=23`；225-token 请求可以切成每 rank 28/29 token。补充长度 2P 可正常分块，避免把最大复制长度误读成连续阈值。

复核了 [旧预算实现](https://github.com/vllm-project/vllm-ascend/blob/8120485ea5db8a7ef3ba3f0387c84e011133f5a5/vllm_ascend/utils.py#L104-L107) 和 [PR head 的切分实现](https://github.com/vllm-project/vllm-ascend/blob/eccac8454d244e870029ee348674ca4491769aff/vllm_ascend/worker/v2/pcp_manager.py)。维护源 `prs.json` 与生成展示数据 `problems.json` 同步；没有新增性能结论。

## 本轮检查

| 检查 | 结果 |
| --- | --- |
| `npm run check:topic-survey` | 通过，维护源与生成展示数据一致 |
| 相关组件测试 | Node 22：专题及共享分析/详情组件 2 个文件，91/91 通过 |
| 生产构建 | TypeScript、Vite 及 prebuild 检查通过；专题 chunk 780.06 kB，仍有大于 500 kB 的警告 |
| 桌面浏览器 | 1440×1000，9 张卡片直达/刷新、筛选、检索、历史导航、全局搜索、键盘和焦点检查通过；新增进阶区默认收起，鼠标和 Enter 可切换 |
| 窄屏浏览器 | 390×844，导引、进阶区、问题导航及空查询卡片通过；另检查 #22983 公式分段及滚动阅读，无横向溢出 |
| 截图与内容复核 | 查看改动区域的实际渲染，复核 CP/PP、进阶说明及公式说明与相邻文字一致 |
| `git diff --check` | 通过 |

组件测试命令：

```sh
node node_modules/vitest/vitest.mjs run src/pages/distributed-parallel.test.tsx src/pages/aclgraph-analysis.test.tsx --exclude ".qa/**"
```

生产构建使用 `VITE_BASE_PATH=/auto-research-report-website/` 和 `VITE_WORKBENCH_MODE=public`，浏览器在同一子路径预览。初次浏览器运行因预览服务未设置该路径而超时，设置一致后通过。Windows 自动转换的六个冻结 bundle 先逐一确认仅有行尾差异，构建时使用 HEAD 的 LF 字节，结束后恢复原工作树字节；这些文件未纳入修改。

本轮检查针对内容修订及其展示，没有重新运行仓库全量测试，也没有进行 GPU/NPU 性能复验。此前测试结果与环境限制仍见 [历史验证记录](verification.md)。

本轮本地截图：[桌面导引](verification/desktop-guide.png)、[窄屏导引](verification/review-mobile-guide.png)、[#22983 公式说明](verification/review-formula.png)、[窄屏公式说明](verification/review-formula-mobile.png)。
