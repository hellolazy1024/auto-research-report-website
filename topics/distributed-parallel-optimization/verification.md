# Issue #138 验证记录

## 内容审核修订（2026-12-04）

针对内容审核的三条意见已补充导引对象说明、调整进阶内容位置并解释 #22983 的公式口径。本轮修改、91 项相关组件测试、构建、桌面与窄屏检查及截图见 [内容审核修改记录](content-review-20261204.md)。下文为此前交付阶段的历史记录。

## Issue 对齐检查（2026-12-02，历史记录）

用户要求提交前再次核对，复核结论见 [preflight-review.md](preflight-review.md)。下表已更新为这次修复后的最终本地结果。

本轮依据 Issue 更新标记 `2026-12-02T12:15:28Z` 与用户提供的《技术专题开发指引 (1).md》补充。`git fetch origin main` 后 main 仍为 `09c1bb2624d8d374a3479198557dd6979b8e4e0b`；沿用独立开发分支 `codex/distributed-parallel-optimization`，保留此前本地成果。本轮没有新建提交、推送、创建 PR、合并或部署。按用户最新要求，远端写入等待明确同意；本地说明见 [PR_DESCRIPTION.md](PR_DESCRIPTION.md)。

当前内容为 **5个问题、5篇论文、4个PR**：新增 AlpaServe 配置/统计复用卡、SGLang 专家热点卡，补 DP/EP 图与固定负载热点切换，共8个可访问图对象。保留已有稳定ID，新卡归属p1/p5。SGLang在目录、统计、搜索与社区索引中独立识别，不计入vLLM或vLLM-Ascend仓库数量。两名交叉审阅者核对了新卡、问题总结和来源边界，已修正将PP执行延迟泛化为所有模型并行代价的表述。

| 本轮检查 | 结果 |
| --- | --- |
| `npm run check:topic-survey` | 通过，维护源与生成数据一致；在 `npm run build` 的 prebuild 中再次执行 |
| Node22定向Vitest | **6文件、128/128通过**：新专题、ACL Graph共享分析/弹窗、推理瓶颈定位、目录、全局搜索及索引缺失时的交互；只统计当前源码 |
| `node --test scripts/tests/community-corpus.node.mjs` | **19/19通过**；四个PR各有唯一专题观察，维护碎片不重复入库 |
| `npm run build` | 按CI设置 `VITE_BASE_PATH=/auto-research-report-website/`、`VITE_WORKBENCH_MODE=public` 后通过TypeScript和Vite构建，prebuild专题与6个Group MOD快照检查通过；专题chunk775.58kB，保留500kB警告 |
| `node scripts/verify-distributed-parallel-browser.mjs` | Chrome 145，在生产构建的仓库子路径预览通过：1440×1000遍历9张卡片直达/刷新和来源链接、筛选/空结果、历史导航、焦点/Tab及全局搜索；390×844检查导引、问题导航及空PCP查询卡片详情。未在窄屏遍历全部卡片；无页面异常或横向溢出 |
| 日报索引故障回归 | 新浏览器上下文拦截 `flow-index.json` 返回503，本地SGLang结果仍可见且Enter打开对应详情；组件测试另覆盖加载未完成、失败、无匹配及身份去重计数 |
| DP/EP补充浏览器检查 | 桌面键盘切换热点与窄屏切回均衡通过；相同8个token、共同0–6刻度，热点6/2时慢设备决定6单位、另一设备等待4单位 |
| `git diff --check` | 通过 |

本轮最终日志位于忽略目录 `.qa/distributed-parallel/preflight-{component-tests,corpus,build,browser}.log`，Vitest结构化结果为 `preflight-vitest.json`，浏览器结果为 `browser-results.json`。可复跑脚本保留在 `scripts/verify-distributed-parallel-browser.mjs`。截图更新在本目录 `verification/`；DP/EP局部截图也在 `.qa/distributed-parallel/dp-ep-{desktop,narrow}.png`。补充内容没有真实GPU/NPU复验；AlpaServe、SGLang报告的结果是来源证据。附件没有给出“七问法”完整定义，该格式细节仍按维护说明明确标为待对齐。

**计数更正：** 前一轮报告的10文件/242项含 `.qa/pcheck` 临时补丁校验副本的5个旧测试文件，不能当作当前源码独立测试总数。本次通过 `vitest list --filesOnly` 发现后，使用 `--exclude ".qa/**"` 并核对JSON报告，仅当前6个文件128项。确认临时副本工作树干净且树哈希仍为原补丁演练结果后已清除该副本，保存的补丁和记录不受影响；随后无exclude的文件枚举也只剩当前6个文件。前一轮测试没有因此新增失败，但总数以128项为准。

当前源码定向测试的完整命令（Node22，与CI同主版本）：

```sh
npx --yes --package=node@22 node node_modules/vitest/vitest.mjs run src/pages/distributed-parallel.test.tsx src/pages/aclgraph-analysis.test.tsx src/pages/topic-directory.test.tsx src/shell/CommandSearchModal.test.tsx src/shell/CommandSearchModal.interaction.test.tsx src/pages/inference-diagnosis.test.tsx --exclude ".qa/**"
node --test scripts/tests/community-corpus.node.mjs
```

源码测试分布：ACL Graph 83、全局搜索16、索引部分可用交互5、专题目录6、新专题8、推理优化定位10。六项合计128；索引脚本另计19。

本轮没有重复运行所有无关测试，下面保留首次实现时已执行的完整检查和环境限制。不能把上面的定向通过解读成最新main全套测试全绿。旧 `.qa/issue-138-delivery/` 补丁已标注为历史版本，不包含本轮补充。

## 首次实现的历史验证记录

日期：2026-12-02。开发分支：`codex/distributed-parallel-optimization`。开工时远端 main 为 `0feae139fe68598389da1b0ad446e284b5d8fe72`，工作树干净；提交前远端更新，已无冲突 rebase 到 `09c1bb2624d8d374a3479198557dd6979b8e4e0b`。本次只交付可评审分支，不合并或部署。

## 交付与证据范围

- 导引与专题剖析双入口；4个问题、4张论文卡、3张PR卡；问题 p1 使用关联证据，不复制其他问题的卡片。
- 切分图、两节点拓扑、计算/通信教学交互和PP微批时间线均独立编写。教学数字是假设，不是模型性能预测。
- 复用现有布局、目录卡、剖析、弹窗、数据校验与路由；目录末尾追加，接入全站检索和社区内容索引。
- 维护源、原始版本与核读定位见 [README](README.md)、[论文来源](paper-sources.md)、[PR来源](pr-sources.md)。论文均为正文重点核读，未标全文精读。没有本地GPU/NPU复验；来源性能不代表本站复现结果。

## 自动检查

| 检查 | 实际结果 |
| --- | --- |
| `npm run check:topic-survey` | 通过：两个既有综述及新专题维护源/生成数据一致性 |
| 新专题测试 | 6/6通过：证据身份、教学边界、导航焦点、过滤检索/空结果、全部卡片深链接、参数归一化 |
| 目录与全站搜索 | 20/20通过 |
| 社区语料 | 19/19通过，三个PR各有唯一专题观察记录，维护碎片不重复入库 |
| `npm run build`（更新后的main） | 通过 TypeScript 与 Vite 生产构建；保留较大chunk警告（专题chunk约768kB），未把警告当作构建失败 |
| `python -m unittest discover -s scripts`（更新后的main） | 63项运行，62通过、1跳过，退出码0 |
| `npm test` | 已运行；脚本测试70项中69通过，1项Windows符号链接权限 `EPERM` 阻止继续，不标全绿 |
| 脚本其余检查 | 明确排除上述受限用例后69/69通过；workbench release 20/20通过 |
| 原开工基线完整Vitest，Node22 | 61文件、1191/1191通过 |
| 更新后的main完整Vitest，Node22 | 67文件：2054通过、7失败、12未执行；其中2个冻结bundle哈希失败恢复LF后定向group-mod 24/24通过；其余限制见下文 |

本机默认 Node v25.8.1 对现有测试的 localStorage/Blob 环境产生兼容问题；因此使用 CI 同主版本的 Node v22.23.5 复验，而非修改无关测试。Node22命令：`npx --yes --package=node@22 node node_modules/vitest/vitest.mjs run`。

更新后的main新增工作台测试有独立环境限制：`workbench-phase2c-live-server.test.mjs` 中5项依赖无扩展的Unix shell临时执行文件，Windows spawn 返回 `ENOENT`；`workbench-phase2c-fullstack-e2e.test.tsx` 的 beforeAll 找不到可导入 FastAPI/uvicorn 的Python，12项未执行。以上测试及 `phase2c-live-server.mjs` 与main一致，本专题未修改。需由仓库Linux CI与配置好的后端环境完成验收；本记录不声称最新main全套测试通过。

Windows `core.autocrlf=true` 还会改写6个冻结group bundle的行尾，导致哈希不符。已逐一确认内容与HEAD相同，仅在检查时还原HEAD的LF字节，未修改manifest或将bundle纳入提交；检查结束恢复原工作树状态。这是本地校验准备，不是专题数据改动。

## 浏览器检查

使用本机 Chrome 145.0.7632.160 / Playwright，1440×1000及390×844视口，开启 `prefers-reduced-motion: reduce`。不是实体手机或完整辅助技术审计。

- 导引章节点击后焦点移动到标题；教学选择器可展示通信抵消计算收益的反例。
- 导引/剖析切换、浏览器后退/前进，论文/PR筛选，关键词全文检索、空结果与重置。
- 七张卡片全部通过URL直达及刷新，包含问题/方法/效果边界与原始来源链接。
- Enter打开卡片，Escape关闭并还原焦点；重复Tab保持在弹窗内。
- 全局搜索 `66027` 可直达独立PR卡片；窄屏问题导航、详情和关闭可用，无横向页面溢出。
- 桌面/窄屏截图已人工查看；另捕获暗色主题截图。浏览器未报告页面运行异常。外部来源通过原文核读和href核对，不宣称所有外链在所有网络环境均可用。

可复跑脚本：`scripts/verify-distributed-parallel-browser.mjs`。先启动本地Vite服务，再临时安装 `npm install --no-save --package-lock=false playwright`（不改依赖声明），执行 `node scripts/verify-distributed-parallel-browser.mjs`；默认使用已安装Chrome及`http://127.0.0.1:5173/`，可通过`TOPIC_TEST_ORIGIN`设置含结尾斜杠的站点根URL。截图和结果写入被Git忽略的`.qa/distributed-parallel/`。完整本地测试日志也保存在该目录。

提交中附 [桌面导引截图](verification/desktop-guide.png) 与 [窄屏详情截图](verification/mobile-card.png)，供评审对照。它们是本地页面截图，不代表已部署。

## 待评审项

- 指南未提供“七问法”完整定义，维护源保留待对齐，不自行宣称完整符合。
- 核对首期问题粒度与平台适用边界，尤其#66027合入后的拓扑/后端审查、#22983不同证据层级和#23597无独立性能结论。
- Linux CI与后端环境相关测试结果需独立查看；无需为本专题安装或运行GPU/NPU推理环境。
