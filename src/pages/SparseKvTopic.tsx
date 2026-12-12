import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import AclGraphAnalysis from "./AclGraphAnalysis";
import { resolveAclGraphSearch } from "./AclGraphTopic";
import TopicDetailLayout from "./TopicDetailLayout";
import type { Topic } from "./TopicPages";
import { getAclGraphRepositoryCounts } from "./aclgraph-analysis";
import { sparseKvProblems, sparseKvStats } from "./sparse-kv-data";
import "./sparse-kv.css";

const path = "/topics/sparse-kv";
const sections = [
  { id: "guide", label: "导引", search: "" },
  { id: "analysis", label: "专题剖析", search: "view=analysis" },
] as const;

const prCounts = {
  SGLang: getAclGraphRepositoryCounts(sparseKvProblems)["sgl-project/sglang"],
  "vllm-ascend": sparseKvStats.ascendPrs,
};

function analysisLink(problem: string, card?: string) {
  const search = new URLSearchParams({ view: "analysis", problem });
  if (card) search.set("card", card);
  return `${path}?${search}`;
}

export { SparseKvTopicCard } from "./TopicDirectoryCards";

const history = ["A", "B", "C", "D", "E", "F", "G", "H"];
const nativeSelection = ["B", "F", "H"];
const initialDevice = ["B", "D", "H"];
const prefetchChoices = [
  { id: "demand", label: "按需回载", candidate: null },
  { id: "hit", label: "提前搬 F", candidate: "F" },
  { id: "miss", label: "提前搬 C", candidate: "C" },
] as const;

function ResidencyExample() {
  const [choice, setChoice] = useState<(typeof prefetchChoices)[number]>(prefetchChoices[0]);
  const beforeSelection = choice.candidate ? ["B", choice.candidate, "H"] : initialDevice;
  const synchronous = nativeSelection.filter(id => !beforeSelection.includes(id));
  const wasted = choice.candidate && !nativeSelection.includes(choice.candidate) ? choice.candidate : null;
  return <figure className="sparse-kv-figure">
    <figcaption>一次 Decode 的选集和设备槽位</figcaption>
    <p>示意使用 8 个历史 KV 单元与 3 个设备槽位。初始驻留 B、D、H。预取若及时完成，就替换最先可淘汰的 D。</p>
    <div className="sparse-kv-options" role="group" aria-label="KV 回载策略">
      {prefetchChoices.map(option => <button type="button" key={option.id} aria-pressed={choice.id === option.id} onClick={() => setChoice(option)}>{option.label}</button>)}
    </div>
    <dl className="sparse-kv-cache">
      <div><dt>主机保存的历史</dt><dd>{history.map(id => <span key={id}>{id}</span>)}</dd></div>
      <div><dt>选集确认前的设备驻留</dt><dd>{beforeSelection.map(id => <span key={id}>{id}</span>)}</dd></div>
      <div className="sparse-kv-selected"><dt>原生选集 · 注意力实际读取</dt><dd>{nativeSelection.map(id => <span key={id}>{id}</span>)}</dd></div>
    </dl>
    <p className="sparse-kv-result" role="status">
      同步回载 {synchronous.length} 个{synchronous.length > 0 ? `（${synchronous.join("、")}）` : ""}。{wasted ? `预取的 ${wasted} 未被本步使用。` : choice.candidate ? "F 在注意力读取前已经到达。" : "F 在选集确认后从主机回载。"}
    </p>
  </figure>;
}

const toolWindows = [
  { label: "较短窗口", duration: 1 },
  { label: "较长窗口", duration: 3.5 },
];

function ToolWindowFigure() {
  const requiredBatches = 4;
  const batchTime = 0.8;
  return <figure className="sparse-kv-figure">
    <figcaption>同样假定完美预测，工具窗里能搬完多少？</figcaption>
    <p>算例。当前设备还缺 4 批等量的 KV，假设预测提前完成，每批串行提交到完成用时 0.8 ms。</p>
    <div className="sparse-kv-oracle">
      {toolWindows.map(({ label, duration }) => {
        const completed = Math.min(requiredBatches, Math.floor(duration / batchTime));
        return <section key={label} aria-label={label}>
          <h3>{label} · {duration} ms</h3>
          <p>窗口内完成 <strong>{completed} / {requiredBatches} 批</strong></p>
          <div className="sparse-kv-track" aria-hidden="true"><span style={{ width: `${completed / requiredBatches * 100}%` }} /></div>
        </section>;
      })}
    </div>
    <p>实际服务还要扣掉预测和协调开销，并以各层读取为截止时间。提前完成的字节数和用户看到的请求时延需各自测量。</p>
  </figure>;
}

function SparseKvGuide() {
  return <article className="sparse-kv-guide" aria-label="稀疏 KV 导引">
    <section>
      <h2>每一步只读少量历史，为什么还需要保存更多 KV？</h2>
      <p>处理长文档或多轮 Agent 对话时，模型把历史位置的键（Key，K）和值（Value，V）保存在 KV 缓存中。生成时，模型用当前查询（Query，Q）与历史的 K 比较相关性，再按相关性汇总对应的 V。原生稀疏模型先用索引器选出当前查询需要的历史位置，主注意力只读取这些位置的 KV。下一步可能选到其他位置，所以历史仍需可读。将主 KV 放在主机内存、把热集留在设备，可以缓解高带宽显存（HBM）的容量压力。</p>
      <ResidencyExample />
      <p>这里的无损指，同一模型配置下，缓存策略只改变数据的位置和搬运时机。预测落空后按原生结果回载，注意力仍取 B、F、H。工程验证还应核对物理地址、数值和输出 token。</p>
      <div className="sparse-kv-links">
        <Link to={analysisLink("residency-budget")}>主机与设备各留多少缓存</Link>
        <Link to={analysisLink("lossless-prefetch")}>回载怎样与索引计算重叠</Link>
      </div>
    </section>
    <section>
      <h2>DeepSeek-V4-Flash 的 Top-k 选中了什么？</h2>
      <p>DeepSeek-V3.2 的 DSA 在 token 层面选择 MLA 缓存。V4-Flash 的 CSA 先沿序列压缩，再给压缩后的条目打分并选择最多 512 个 C4 单元。运行时还要通过页表把选出的逻辑 ID 解析为当前设备槽位。</p>
      <figure className="sparse-kv-figure">
        <figcaption>V4-Flash 的三条历史读取路径</figcaption>
        <ul className="sparse-kv-paths" role="list">
          <li><h3>CSA · C4</h3><p>历史以步长 4 压缩 → 索引器选择最多 512 个压缩单元 → 稀疏注意力读取。</p></li>
          <li><h3>HCA · C128</h3><p>历史以步长 128 压缩 → 注意力读取全部因果可见的压缩条目。</p></li>
          <li><h3>滑动窗口 · SWA</h3><p>直接读取最近最多 128 个 token 的未压缩 KV，补足压缩分支遗漏的局部细节。</p></li>
        </ul>
        <p>CSA 与 HCA 在 Flash 的层间交替，前两层使用纯滑窗。C4 压缩有重叠输入依赖，不能把一个 C4 ID 直接当成某个 token 或物理槽位。</p>
        <Link to={analysisLink("native-selection", "paper-deepseek-v4")}>查看 V4 技术报告解读与配置依据</Link>
      </figure>
    </section>
    <section>
      <h2>Agent 发出工具调用后，可以利用等待时间做什么？</h2>
      <p>例如客服 Agent 等待银行查询或库存查询返回时，推理引擎可以根据已知工具类型、请求历史和缓存访问，尝试提前搬下一轮仍有效的 KV。工具返回后，模型照常计算自己的 Top-k。系统在注意力开始前补齐未到达的数据。能否受益取决于预测、提交、传输和实际可用时间。</p>
      <figure className="sparse-kv-figure">
        <figcaption>工具调用与回载的先后关系</figcaption>
        <ol className="sparse-kv-steps">
          <li><strong>发出工具</strong><span>记录此时已知的候选信息</span></li>
          <li><strong>等待返回</strong><span>在预算内预取可用 KV</span></li>
          <li><strong>恢复推理</strong><span>确认原生选集并补齐缺失</span></li>
        </ol>
      </figure>
      <ToolWindowFigure />
      <div className="sparse-kv-links">
        <Link to={analysisLink("agent-window")}>查看 Agent 工具窗的证据与待验证问题</Link>
      </div>
    </section>
  </article>;
}

export default function SparseKvTopic({ topic }: { topic: Topic }) {
  const [query, setQuery] = useSearchParams();
  const { section, problemId, normalizedParams, needsNormalize } = resolveAclGraphSearch(query, sparseKvProblems);

  useEffect(() => {
    if (!problemId) window.scrollTo(0, 0);
  }, [section, problemId]);
  useEffect(() => {
    if (needsNormalize) setQuery(normalizedParams, { replace: true });
  }, [needsNormalize, normalizedParams, setQuery]);

  return <TopicDetailLayout title={topic.title} subtitle="原生稀疏注意力的选集、设备驻留和无损预取"
    sections={sections.map(({ id, label, search }) => ({
      label, to: { pathname: path, search }, current: id === section ? "page" : undefined,
    }))}>
    {section === "guide" ? <SparseKvGuide /> : <AclGraphAnalysis problems={sparseKvProblems} testId="sparse-kv-analysis" copy={{
      eyebrow: "",
      title: "原生选集确定后，KV 怎样及时到达注意力层？",
      scope: "聚焦原生稀疏模型的 KV 寻址、主机卸载与精确回载。重点跟踪 DeepSeek-V4-Flash 和 Agent 工具窗口，按模型、引擎、设备和负载核对证据。",
      background: "背景与场景",
      progress: "现有工作与进展",
      opportunity: "研究机会",
      showStepTags: false,
    }} problemLabels={{ papers: "相关论文", count: "个技术问题" }}
      renderProgressLinks={problem => problem.id === "agent-window" && <div className="sparse-kv-links">
        <Link replace to={analysisLink("residency-budget", "paper-leansparse")}>LeanSparse 的 Open-SWE 回放条件</Link>
      </div>} />}
  </TopicDetailLayout>;
}
