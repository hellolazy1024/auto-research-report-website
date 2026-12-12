import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { ArrowUpRight, BookOpen, CalendarDays, Compass, GitPullRequest, Layers, Search, X } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useModSearchIndex } from "../features/group-mods/search";
import { searchMods } from "../features/group-mods/selectors";
import type { FlowIndex } from "../pages/chapter-intros";
import type { TopicIndex } from "../pages/TopicPages";
import { uniquePRs } from "../pages/ReportTrends";
import { useJson, type Catalog } from "../pages/report-preview-data";
import { ACLGRAPH_PROBLEMS, formatRepositoryLabel, getAclGraphAnalysisStats, getAclGraphCardEntries, type AclGraphProblem } from "../pages/aclgraph-analysis";
import { rsiAnalysisPath, rsiProblems } from "../pages/rsi-analysis";
import { DISTRIBUTED_PARALLEL_PROBLEMS, DISTRIBUTED_PARALLEL_PATH } from "../pages/distributed-parallel";

const normalizePRSearch = (value: string) => value.toLowerCase().replace(/[-_\u2010-\u2015]+/g, " ").replace(/\s+/g, " ").trim();

const pipelineTopicSearchEntry = {
  id: "pipeline-reordering", title: "流水线优化",
  description: "导引与专题剖析：主机与设备衔接、微批拆分、计算通信跨设备执行、主机与设备协同、设备内算子间流水；执行重叠与流水空泡。",
};
const aclGraphDescription = "导引 · 专题剖析：理解图捕获与重放，按核心问题拆解 Research Gap、论文方法与社区 PR。";
const rsiCards = getAclGraphCardEntries(rsiProblems);
const topicKeywords: Record<string, string> = {
  "pipeline-reordering": "pipeline optimization reordering 流水线重排 overlap async scheduling DBO microbatch NanoFlow Opara FlashOverlap CloudMatrix384 StreamEP StreamInfer 跨设备执行 主机与设备协同 设备内算子间 TTFT TPOT 流水空泡 64145 66052 63483 19716 19909 66465",
  "distributed-inference-control-plane": "distributed inference control plane RIDE ThunderAgent MORI Dynamo Llumnix Ray 分布式推理控制面 放行 恢复 路由 排空",
  "speculative-decoding": "speculative decoding 推测解码 草稿 验证 EAGLE MTP DFlash",
  "distributed-parallel-optimization": "distributed parallel optimization data parallelism tensor parallelism pipeline parallelism expert parallelism context parallelism sequence parallelism DP TP PP EP CP PCP DCP AllReduce AllGather ReduceScatter AllToAll 数据并行 专家并行 专家热点 分布式并行计算优化 跨卡 跨节点 拓扑 通信",
  "kv-quantization": "KV 量化 KV 缓存量化 KV cache quantization",
  "kv-eviction": "KV驱逐 KV 驱逐 KV eviction prefix cache preemption retraction 前缀驱逐 抢占 回撤",
  "operator-optimization": "kernel optimization 算子融合 访存 OPset Persistent MatMul GEMM SwiGLU Triton Ascend 矩阵乘 冗余清零 Hydragen FlashAttention Flash Attention 共享前缀 级联注意力 HBM",
  rsi: "recursive self-improvement self-evolving inference systems 推理引擎 递归自优化 热更新 算子优化 kernel optimization",
  "pd-disaggregation": "PD分离 P/D 分离 PD混部 Prefill Decode Disaggregation 解耦 多轮增量 轮中交接 跨D接力 Memory Plane AMPD PPD FluidPD Libra Cronus DepthPivot FlowPrefill TaiChi STAR",
  "sparse-kv": "sparse KV DeepSeek-V4-Flash CSA DSA ECHO HiSparse LeanSparse Agent 工具窗口 Top-k",
};

const stageCatalog = [
  { key: "startup", label: "模型准备", en: "Startup & Model Loading", desc: "权重加载、量化初始化、图捕获预热" },
  { key: "scheduling", label: "请求调度", en: "Request Scheduling", desc: "连续批处理、队列准入、多模态预算" },
  { key: "prefill", label: "输入处理", en: "Prefill", desc: "并行编码提示词、建立 KV 缓存与首 token" },
  { key: "pd_transfer", label: "P/D 缓存交接", en: "KV Disaggregation", desc: "分离部署下跨节点 KV 缓存推拉传输" },
  { key: "decode", label: "循环生成", en: "Autoregressive Decode", desc: "复用 KV 缓存逐词元生成、融合 MoE/注意力" },
  { key: "speculative", label: "推测解码", en: "Speculative Decoding", desc: "草稿模型采样与目标模型并行验证" },
  { key: "output_return", label: "输出返回", en: "Streaming Output", desc: "增量解码、工具调用解析与流式返回" },
  { key: "resource_reclaim", label: "资源回收与缓存保留", en: "Reclaim & Prefix Reuse", desc: "释放请求占用、保留前缀缓存供后续复用" },
] as const;

const stageLabels: Record<string, string> = Object.fromEntries(stageCatalog.map((s) => [s.key, s.label]));

type SearchCategory = "all" | "pr" | "report" | "topic" | "mod";

type SearchResultItem = {
  id: string;
  kind: "topic" | "stage" | "report" | "pr" | "mod";
  title: string;
  subtitle: string;
  badge?: string;
  badgeTone?: "vllm" | "ascend" | "topic" | "stage" | "report";
  to: string;
};

export function computeCommandSearchResults({ query, category, topics, days, catalog, deduplicatedPRs, mods, aclProblems }: {
  query: string;
  category: SearchCategory;
  topics?: ReadonlyArray<Pick<TopicIndex["topics"][number], "id" | "title" | "description">>;
  days: string[];
  catalog?: Catalog;
  deduplicatedPRs: ReturnType<typeof uniquePRs>;
  mods: Parameters<typeof searchMods>[0];
  aclProblems: readonly AclGraphProblem[];
}): SearchResultItem[] {
  const needle = query.trim().toLowerCase().replace(/^#\s*/, "");
  const list: SearchResultItem[] = [];

  // 1. Topics & Stages
  if (category === "all" || category === "topic") {
    const searchTopics = topics ?? [
      {
        id: "aclgraph",
        title: "ACL Graph",
        description: aclGraphDescription,
      },
      {
        id: "speculative-decoding",
        title: "推测解码",
        description: "跟踪草稿模型、候选词元生成与验证，以及推测解码运行时适配",
      },
      {
        id: "distributed-inference-control-plane",
        title: "分布式推理控制面",
        description: "分布式请求调度、分布式 KV 优化、分布式多实例优化。",
      },
      {
        id: "distributed-parallel-optimization",
        title: "分布式并行计算优化",
        description: "大模型推理多设备协同：并行配置、集合通信、流水线与专家负载、长上下文分片。",
      },
      { id: "rsi", title: "推理引擎自进化（RSI）", description: "算子搜索、引擎演化、在线更新与独立验收。" },
      { id: "operator-optimization", title: "算子优化", description: "OPset 的矩阵清零与门控融合、Hydragen 的共享前缀和 FlashAttention 的分块计算。" },
    ];
    const topicsWithPipeline = searchTopics.some(t => t.id === pipelineTopicSearchEntry.id)
      ? searchTopics : [...searchTopics, pipelineTopicSearchEntry];
    for (const t of topicsWithPipeline) {
      if (t.id === "rsi" && needle) {
        for (const { problem, card } of rsiCards) {
          if (card.kind !== "paper") continue;
          const fields = [card.title, card.id, card.arxivId, card.url, card.summaryLine];
          if (!fields.some(value => value?.toLowerCase().includes(needle))) continue;
          list.push({
            id: `topic-rsi-card-${card.id}`,
            kind: "topic",
            title: card.title,
            subtitle: card.summaryLine,
            badge: "论文详情",
            badgeTone: "topic",
            to: rsiAnalysisPath(problem.id, card.id),
          });
        }
      }
      if (t.id === "distributed-parallel-optimization") {
        const problems = DISTRIBUTED_PARALLEL_PROBLEMS;
        const topicMatch = !needle || `${t.title} ${t.description} ${topicKeywords[t.id]}`.toLowerCase().includes(needle);
        const matchedProblems = problems.filter(problem => topicMatch || JSON.stringify(problem).toLowerCase().includes(needle));
        if (matchedProblems.length || topicMatch) {
          for (const [view, label] of [["guide", "导引"], ["analysis", "专题剖析"]] as const) {
            list.push({ id: `topic-${t.id}-${view}`, kind: "topic", title: `${t.title} · ${label}`,
              subtitle: t.description, badge: label, badgeTone: "topic",
              to: DISTRIBUTED_PARALLEL_PATH + (view === "analysis" ? "?view=analysis" : "") });
          }
        }
        for (const problem of matchedProblems) {
          const params = new URLSearchParams({ view: "analysis", problem: problem.id });
          list.push({ id: `topic-${t.id}-problem-${problem.id}`, kind: "topic", title: `${t.title} · ${problem.shortTitle}`,
            subtitle: problem.title, badge: "核心问题", badgeTone: "topic", to: `${DISTRIBUTED_PARALLEL_PATH}?${params}` });
          // Card bodies, limitations and evidence locations are searchable, with one stable detail target per card.
          for (const card of [...problem.papers, ...problem.prs]) {
            if (!needle || !JSON.stringify(card).toLowerCase().includes(needle)) continue;
            params.set("card", card.id);
            list.push({ id: `topic-${t.id}-card-${card.id}`, kind: "topic",
              title: card.kind === "paper" ? card.title : `${card.repository} #${card.number} · ${card.displayTitle}`,
              subtitle: card.summaryLine, badge: card.kind === "paper" ? "论文详情" : "PR 详情", badgeTone: "topic",
              to: `${DISTRIBUTED_PARALLEL_PATH}?${params}` });
          }
        }
        continue;
      }
      if (t.id === "aclgraph") {
        const stats = getAclGraphAnalysisStats(aclProblems);
        const problemEntries = aclProblems.map(problem => ({
          problem,
          keywords: [problem.id, problem.title, problem.shortTitle, ...Object.values(problem.gap),
            ...problem.papers.flatMap(card => [card.title, card.summaryLine]),
            ...problem.prs.flatMap(card => [card.title, card.displayTitle, card.summaryLine, String(card.number), `#${card.number}`]),
          ].join(" ").toLowerCase(),
        }));
        const hay = `ACL Graph aclgraph acl graph 昇腾 图执行 捕获 重放 回放 动态状态 专题 ${aclGraphDescription} ${problemEntries.map(entry => entry.keywords).join(" ")}`.toLowerCase();
        if (!needle || hay.includes(needle)) {
          list.push({
            id: "topic-aclgraph-guide",
            kind: "topic",
            title: "ACL Graph · 导引",
            subtitle: "理解昇腾图执行的捕获、重放与动态状态",
            badge: "导引",
            badgeTone: "topic",
            to: "/topics/aclgraph",
          }, {
            id: "topic-aclgraph-analysis",
            kind: "topic",
            title: "ACL Graph · 专题剖析",
            subtitle: stats.problems > 0
              ? `${stats.problems} 大核心问题 · ${stats.papers} 篇论文 · ${stats.prs} 条 PR · Research Gap 与证据剖析`
              : aclGraphDescription,
            badge: "专题剖析",
            badgeTone: "topic",
            to: "/topics/aclgraph?view=analysis",
          });
        }
        for (const { problem, keywords } of problemEntries) {
          if (!needle || keywords.includes(needle) || "aclgraph acl graph 图执行 专题剖析".includes(needle)) {
            const params = new URLSearchParams({ view: "analysis", problem: problem.id });
            list.push({
              id: `topic-aclgraph-problem-${problem.id}`,
              kind: "topic",
              title: `ACL Graph · 问题 ${String(problem.index).padStart(2, "0")} · ${problem.shortTitle}`,
              subtitle: problem.title,
              badge: "核心问题",
              badgeTone: "topic",
              to: `/topics/aclgraph?${params.toString()}`,
            });
          }
        }
        continue;
      }
      const hay = `${t.title} ${t.description} ${topicKeywords[t.id] ?? ""}`.toLowerCase();
      if (!needle || hay.includes(needle)) {
        list.push({
          id: `topic-${t.id}`,
          kind: "topic",
          title: `${t.title} · 技术专题`,
          subtitle: t.description,
          badge: "技术专题",
          badgeTone: "topic",
          to: `/topics/${t.id}`,
        });
      }
    }

    for (const stage of stageCatalog) {
      const hay = `${stage.label} ${stage.en} ${stage.desc} ${stage.key}`.toLowerCase();
      if (!needle || hay.includes(needle)) {
        list.push({
          id: `stage-${stage.key}`,
          kind: "stage",
          title: stage.label,
          subtitle: `${stage.en} · ${stage.desc}`,
          badge: "推理环节",
          badgeTone: "stage",
          to: `/?stage=${stage.key}`,
        });
      }
    }
  }

  if (category === "all" || category === "mod") {
    for (const m of searchMods(mods, query).slice(0, category === "mod" ? 40 : 5)) {
      list.push({id:"mod-"+m.componentId,kind:"mod",title:m.displayName,subtitle:m.problemSummary,badge:m.eligibilityLabel,badgeTone:"topic",to:"/group-mods/"+m.componentId});
    }
  }

  // 2. Daily Reports
  if (category === "all" || category === "report") {
    const matchedDays = days.filter((d) => !needle || d.includes(needle) || "日报 研报".includes(needle));
    for (const day of matchedDays.slice(0, category === "report" ? 25 : needle ? 6 : 4)) {
      const rec = catalog?.days[day];
      const ver = rec?.versions.find((v) => v.sha256 === rec.current);
      const counts = ver?.counts;
      list.push({
        id: `report-${day}`,
        kind: "report",
        title: `${day} 推理性能日报`,
        subtitle: counts
          ? `vLLM ${counts.upstream} 项 · vLLM Ascend ${counts.ascend} 项${counts.papers ? ` · 论文 ${counts.papers} 篇` : ""}`
          : "阅读当日完整社区工程日报",
        badge: "日报",
        badgeTone: "report",
        to: `/reports/${day}`,
      });
    }
  }

  // 3. Engineering PRs
  if (category === "all" || category === "pr") {
    // The all/topic views already include the matching topic cards above.
    if (category === "pr") for (const problem of DISTRIBUTED_PARALLEL_PROBLEMS) {
      for (const card of problem.prs) {
        if (needle && !JSON.stringify(card).toLowerCase().includes(needle)) continue;
        const params = new URLSearchParams({ view: "analysis", problem: problem.id, card: card.id });
        const isAscend = card.repository.endsWith("/vllm-ascend");
        const isVllm = card.repository === "vllm-project/vllm";
        list.push({ id: `topic-pr-${card.prId}`, kind: "pr", title: card.displayTitle, subtitle: card.summaryLine,
          badge: `${isAscend ? "Ascend" : isVllm ? "vLLM" : formatRepositoryLabel(card.repository)} #${card.number}`, badgeTone: isAscend ? "ascend" : isVllm ? "vllm" : "topic",
          to: `${DISTRIBUTED_PARALLEL_PATH}?${params}` });
      }
    }
    const prNeedle = normalizePRSearch(needle);
    const matchedPRs = needle
      ? deduplicatedPRs.filter((item) => {
          const prNum = item.workId.split("#").at(-1) ?? "";
          const repoName = item.workId.includes("vllm-ascend") ? "vllm-ascend ascend 昇腾" : "vllm upstream";
          const stageName = stageLabels[item.stage] ?? item.stage;
          return !!prNeedle && normalizePRSearch(`${item.title} ${item.originalTitle ?? ""} ${item.searchText ?? ""} ${prNum} ${item.day} ${repoName} ${stageName} ${item.number}`)
            .includes(prNeedle);
        })
      : deduplicatedPRs.slice(0, 8);

    for (const pr of matchedPRs.slice(0, category === "pr" ? 40 : needle ? 18 : 6)) {
      const isAscend = pr.workId.includes("vllm-ascend");
      const prNum = pr.workId.split("#").at(-1);
      const search = new URLSearchParams({ section: pr.number, version: pr.version });
      list.push({
        id: `pr-${pr.workId}`,
        kind: "pr",
        title: pr.title,
        subtitle: `${pr.day} · ${stageLabels[pr.stage] ?? "待分类"} · 条目 ${pr.number}`,
        badge: `${isAscend ? "Ascend" : "vLLM"} #${prNum}`,
        badgeTone: isAscend ? "ascend" : "vllm",
        to: `/reports/${pr.day}?${search.toString()}`,
      });
    }
  }

  return list;
}

export interface CommandSearchModalProps {
  open: boolean;
  onClose: () => void;
  days: string[];
  catalog?: Catalog;
  initialQuery?: string;
}

export default function CommandSearchModal({ open, onClose, days, catalog, initialQuery = "" }: CommandSearchModalProps) {
  const fallbackCatalog = useJson<Catalog>(open && !catalog ? "catalog.json" : undefined);
  const resolvedCatalog = catalog || fallbackCatalog?.data;
  const resolvedDays = days.length ? days : Object.keys(resolvedCatalog?.days || {}).sort().reverse();
  const modIndex = useModSearchIndex(open);
  const [query, setQuery] = useState(initialQuery);
  const [category, setCategory] = useState<SearchCategory>("all");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();

  const flowResult = useJson<FlowIndex>(open ? "flow-index.json" : undefined);
  const topicResult = useJson<TopicIndex>(open ? "topics.json" : undefined);

  useEffect(() => {
    if (!open) return;
    setActiveIndex(0);
    const frame = requestAnimationFrame(() => inputRef.current?.focus());
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [open, onClose]);

  const deduplicatedPRs = useMemo(() => {
    const raw = flowResult?.data?.entries;
    if (!Array.isArray(raw)) return [];
    return uniquePRs(raw);
  }, [flowResult?.data]);

  const knownPrCount = useMemo(() => new Set([
    ...deduplicatedPRs.map(pr => pr.workId),
    ...DISTRIBUTED_PARALLEL_PROBLEMS.flatMap(problem => problem.prs.map(pr => pr.prId)),
  ]).size, [deduplicatedPRs]);

  const results = useMemo(() => computeCommandSearchResults({
    query, category, topics: topicResult?.data?.topics, days: resolvedDays, catalog: resolvedCatalog,
    deduplicatedPRs, mods: modIndex.data?.modSearchIndex || [], aclProblems: ACLGRAPH_PROBLEMS,
  }), [resolvedCatalog, category, resolvedDays, deduplicatedPRs, query, topicResult?.data, modIndex.data]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query, category]);

  function selectResult(item: SearchResultItem) {
    onClose();
    navigate(item.to);
  }

  function handleKeyDown(event: ReactKeyboardEvent) {
    if (!results.length) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      const next = (activeIndex + 1) % results.length;
      setActiveIndex(next);
      listRef.current?.querySelectorAll<HTMLElement>("[data-result-index]")[next]?.scrollIntoView({ block: "nearest" });
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      const prev = (activeIndex - 1 + results.length) % results.length;
      setActiveIndex(prev);
      listRef.current?.querySelectorAll<HTMLElement>("[data-result-index]")[prev]?.scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter") {
      event.preventDefault();
      const chosen = results[activeIndex];
      if (chosen) selectResult(chosen);
    }
  }

  if (!open) return null;

  return (
    <div className="cmd-backdrop" role="presentation" onClick={onClose}>
      <div
        className="cmd-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="全局快速检索"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={handleKeyDown}
      >
        <div className="cmd-input-row">
          <Search size={18} className="cmd-search-icon" aria-hidden />
          <input
            ref={inputRef}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索 PR、日期、专题、MOD 名称或维护者…"
            aria-label="全局搜索关键词"
            autoComplete="off"
          />
          {query && (
            <button type="button" className="cmd-clear-btn" aria-label="清空输入" onClick={() => setQuery("")}>
              <X size={15} />
            </button>
          )}
          <button type="button" className="cmd-esc-btn" onClick={onClose}>
            ESC
          </button>
        </div>

        <div className="cmd-tabs" role="tablist" aria-label="搜索范围筛选">
          {(
            [
              ["all", "全部"],
              ["pr", `工程 PR (${knownPrCount}${flowResult?.data ? "" : " 已知"})`],
              ["report", `日报期次 (${resolvedDays.length})`],
              ["topic", "专题与推理环节"],
              ["mod", "组内 MOD"],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={category === key}
              className={category === key ? "cmd-tab active" : "cmd-tab"}
              onClick={() => setCategory(key)}
            >
              {label}
            </button>
          ))}
        </div>

        {category === "mod" && modIndex.error && <p className="cmd-empty" role="alert">{modIndex.error}；其他检索仍可使用。</p>}
        {category === "pr" && !flowResult?.data && <p className="cmd-empty" role={flowResult?.error ? "alert" : "status"}>
          {flowResult?.error ? "日报 PR 索引暂不可用；仍可检索已加载的专题 PR。" : "正在载入日报 PR 索引；专题 PR 可正常检索。"}
        </p>}
        <div className="cmd-results" ref={listRef} role="listbox" aria-label="搜索结果">
          {results.length === 0 ? (
            <div className="cmd-empty">
              <p>未找到与 “{query}” 匹配的条目</p>
              <small>可尝试搜索 PR 编号（如 66324）、算子名称（如 FlashAttn / MoE / KV）或日期。</small>
            </div>
          ) : (
            results.map((item, idx) => {
              const Icon =
                item.kind === "pr"
                  ? GitPullRequest
                  : item.kind === "report"
                    ? CalendarDays
                    : item.kind === "topic"
                      ? BookOpen
                      : Compass;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="option"
                  aria-selected={idx === activeIndex}
                  data-result-index={idx}
                  className={idx === activeIndex ? "cmd-item active" : "cmd-item"}
                  onMouseEnter={() => setActiveIndex(idx)}
                  onClick={() => selectResult(item)}
                >
                  <span className={`cmd-item-icon cmd-tone-${item.badgeTone ?? "stage"}`}>
                    <Icon size={16} aria-hidden />
                  </span>
                  <span className="cmd-item-body">
                    <span className="cmd-item-top">
                      <strong>{item.title}</strong>
                      {item.badge && (
                        <span className={`cmd-badge cmd-tone-${item.badgeTone ?? "stage"}`}>{item.badge}</span>
                      )}
                    </span>
                    <small>{item.subtitle}</small>
                  </span>
                  <ArrowUpRight size={15} className="cmd-item-arrow" aria-hidden />
                </button>
              );
            })
          )}
        </div>

        <footer className="cmd-footer">
          <span>
            <kbd>↑</kbd> <kbd>↓</kbd> 选择
          </span>
          <span>
            <kbd>Enter</kbd> 跳转
          </span>
          <span>
            <kbd>Esc</kbd> 关闭
          </span>
          <span className="cmd-footer-brand">
            <Layers size={13} aria-hidden /> SAGE 推理研报索引
          </span>
        </footer>
      </div>
    </div>
  );
}
