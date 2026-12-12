import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { specDecProblems, specDecBaselineSources, specDecRelevance, type SpecDecEvidence, type SpecDecProblem } from "./specdec-analysis";
import { AnalysisSelection } from "./AnalysisSelection";
import { analysisPointer, specSections } from "./analysis-text";
import "./aclgraph-analysis.css";
import "./specdec-analysis.css";

export type EvidenceFilter = "all" | "paper" | "pr";
type Entry = { problem: SpecDecProblem; card: SpecDecEvidence };

const analysisSections = specSections(specDecProblems);
const allEntries: Entry[] = specDecProblems.flatMap(problem => problem.evidence.map(card => ({ problem, card })));
const cardId = (card: SpecDecEvidence) => card.id ?? card.href;

export function findSpecDecEntry(problemId: string | null, id: string | null): Entry | undefined {
  if (!id) return undefined;
  return allEntries.find(entry => entry.problem.id === problemId && cardId(entry.card) === id)
    ?? allEntries.find(entry => cardId(entry.card) === id);
}

export function filterSpecDecProblems(kind: EvidenceFilter, query: string) {
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return specDecProblems.map(problem => {
    const context = [problem.id, problem.title, problem.background, problem.limitations, problem.opportunity,
      ...(specDecBaselineSources[problem.id] ?? []).flatMap(source => [source.title, source.note])].join(" ");
    const candidates = problem.evidence.filter(card => kind === "all" || card.kind === kind);
    const contextText = context.toLowerCase();
    const contextMatches = terms.every(term => contextText.includes(term));
    const searchable = candidates.map(card => ({
      card,
      text: [cardId(card), card.title, card.fullTitle, card.summary, card.problem, card.method,
        card.outcome, card.locator, card.venue, card.repository, card.status, card.readDepth, card.platform?.label,
        card.platform?.basis, card.paperDetail?.scenario, card.paperDetail?.impact, card.paperDetail?.engineering,
        ...(card.paperDetail?.designs.flatMap(d => [d.title, d.mechanism]) ?? []),
        ...(card.evidenceRefs?.flatMap(ref => [ref.section, ref.excerpt]) ?? []),
        specDecRelevance[problem.id]?.[cardId(card)], ...(card.authors ?? [])].join(" ").toLowerCase(),
    }));
    // Prefer material-level matches; problem text is a fallback for broader topic searches.
    const direct = searchable.filter(row => terms.every(term => row.text.includes(term)));
    const evidence = (direct.length ? direct : searchable.filter(row =>
      terms.every(term => row.text.includes(term) || contextText.includes(term)))).map(row => row.card);
    return { problem, evidence, contextMatches };
  }).filter(row => row.evidence.length > 0 || (kind === "all" && row.contextMatches));
}

function referencedParagraph(body: string, cards: SpecDecEvidence[]): ReactNode[] {
  const refs = cards.flatMap(card => {
    const aliases = card.kind === "paper" ? [card.title, card.id?.replace(/^paper:/, "")]
      : [card.number ? "#" + card.number : card.title.match(/#\d+/)?.[0]];
    return aliases.filter((label): label is string => Boolean(label)).map(label => ({ label, href: card.href }));
  }).sort((a, b) => b.label.length - a.label.length);
  const output: ReactNode[] = [];
  let cursor = 0;
  while (cursor < body.length) {
    let selected: (typeof refs)[number] | undefined;
    let offset = body.length;
    for (const ref of refs) {
      // Bare PR numbers are linked only if unambiguous within this problem.
      if (ref.label.startsWith("#") && refs.some(other => other.label === ref.label && other.href !== ref.href)) continue;
      let next = body.indexOf(ref.label, cursor);
      while (next >= 0 && ref.label.startsWith("#") && /[0-9]/.test(body[next + ref.label.length] || "")) next = body.indexOf(ref.label, next + ref.label.length);
      if (next >= 0 && next < offset) { offset = next; selected = ref; }
    }
    if (!selected) { output.push(body.slice(cursor)); break; }
    if (offset > cursor) output.push(body.slice(cursor, offset));
    output.push(<a key={offset} href={selected.href} target="_blank" rel="noreferrer">{selected.label}</a>);
    cursor = offset + selected.label.length;
  }
  return output;
}

function displayTitle(card: SpecDecEvidence) {
  return card.kind === "paper" ? card.fullTitle ?? card.title : card.title.replace(/^.*? · /, "");
}

function EvidenceMeta({ card }: { card: SpecDecEvidence }) {
  return <span className="acl-summary-meta">
    <span className={`acl-badge acl-tone-${card.kind === "paper" ? "blue" : "teal"}`}>{card.kind === "paper" ? "论文" : "PR"}</span>
    {card.kind === "paper" ? <>
      {card.venue && <span className="acl-badge acl-tone-gray">{card.venue}</span>}
      {card.readDepth && <span className="acl-badge acl-tone-gray">{card.readDepth}</span>}
    </> : <>
      <span className="acl-summary-repository">{card.repository} #{card.number}</span>
      {card.status && <span className={`acl-badge acl-tone-${card.status === "已合并" ? "green" : card.status === "开放" ? "blue" : "gray"}`}>{card.status}</span>}
      {card.platform && <span className={`acl-badge acl-tone-${card.repository === "vllm-project/vllm-ascend" ? "teal" : "gray"}`}>{card.platform.label}</span>}
    </>}
  </span>;
}

function EvidenceDialog({ entry, scope, setScope, previous, next, onSelect, onClose, position, total }: {
  entry: Entry; scope: "problem" | "all"; setScope: (value: "problem" | "all") => void;
  previous?: Entry; next?: Entry; onSelect: (entry: Entry) => void; onClose: () => void;
  position: number; total: number;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    if (node && !node.open) node.showModal();
    return () => { if (node?.open) node.close(); };
  }, []);
  const { card, problem } = entry;
  useEffect(() => { if (dialog.current) dialog.current.scrollTop = 0; }, [card.id, problem.id]);
  const relevance = specDecRelevance[problem.id]?.[cardId(card)];
  const refs = card.evidenceRefs ?? [];
  const fields: [string, string][] = card.review ? [
    ["性能与验证结果", card.review.result], ["实验条件", card.review.conditions], ["适用限制", card.review.limits],
  ] : [["效果与限制", card.outcome]];
  if (card.platform) fields.push(["Ascend 适用性依据", card.platform.basis]);
  if (card.paperDetail) fields.push(["工程适用性", card.paperDetail.engineering]);
  return <dialog ref={dialog} className="sd-evidence-dialog" aria-labelledby="sd-evidence-title"
    onCancel={event => { event.preventDefault(); onClose(); }}
    onKeyDown={event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.key === "ArrowLeft" && previous) { event.preventDefault(); onSelect(previous); }
      if (event.key === "ArrowRight" && next) { event.preventDefault(); onSelect(next); }
    }}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="sd-dialog-inner">
      <header className="sd-dialog-header">
        <div><p className="sd-dialog-context">{problem.title}</p><EvidenceMeta card={card}/><h2 id="sd-evidence-title">{displayTitle(card)}</h2>
          {card.kind === "pr" && card.fullTitle && <p className="acl-summary-orig" lang="en">{card.fullTitle}</p>}
          {card.authors?.length ? <p className="sd-card-authors">{card.authors.join("、")}</p> : null}
        </div>
        <button type="button" onClick={onClose} aria-label="关闭证据详情">关闭 ×</button>
      </header>
      <p className="sd-dialog-summary">{card.summary}</p>
      {relevance && <p className="sd-card-relevance"><strong>与当前问题的关系：</strong>{relevance}</p>}
      <div className="sd-card-detail">
        <section className="acl-v2-section"><h3>1. 研究问题</h3>{card.paperDetail ? <dl className="acl-v2-field-grid">{[["场景", card.paperDetail.scenario], ["已有问题", card.problem], ["影响", card.paperDetail.impact]].map(([label, value]) => <div key={label}><dt>{label}</dt><dd><p>{value}</p></dd></div>)}</dl> : <p>{card.problem}</p>}</section>
        <section className="acl-v2-section"><h3>2. 优化方法</h3><div className="acl-v2-key-idea"><strong>核心机制</strong><p>{card.method}</p></div>{card.paperDetail && <div className="acl-v2-design-list" aria-label="核心设计">{card.paperDetail.designs.map((design, index) => <div className="acl-v2-design-item" key={design.title}><span className="acl-badge acl-tone-indigo">Design {index + 1}</span><h4>{design.title}</h4><p>{design.mechanism}</p></div>)}</div>}</section>
        <section className="acl-v2-section"><h3>3. 效果与边界</h3>
          <dl className="acl-v2-field-grid">{fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd><p>{value}</p></dd></div>)}</dl>
        </section>
        <section className="acl-v2-section" aria-label="证据出处">
          <details className="acl-v2-evidence" open><summary>证据出处（{refs.length} 条）</summary>
            <ol>{refs.map((ref, i) => <li key={i}>
              <div className="acl-evidence-heading"><strong>{ref.section}</strong><span className="acl-badge acl-tone-gray">{ref.kind}</span>
                <a href={ref.sourceUrl} target="_blank" rel="noreferrer">{ref.kind === "原文摘要镜像" ? "查看摘要镜像 ↗" : "核查原文 ↗"}</a></div>
              {ref.kind === "原文摘录" ? <blockquote><p>{ref.excerpt}</p></blockquote> : <p>{ref.excerpt}</p>}
            </li>)}</ol>
          </details>
        </section>
        <footer>{refs.length === 0 && <span>原始证据定位：{card.locator}</span>}{card.sourceReview && <span>原文复核：{card.sourceReview.date} · {card.sourceReview.level}</span>}{card.checkedAt && <span>PR 状态核查：{card.checkedAt}</span>}
          {card.mergedAt && <span>合入时间：{card.mergedAt}</span>}
          {card.sourceRevision && <span>核查时 PR head：<code>{card.sourceRevision}</code></span>}
          <a href={card.href} target="_blank" rel="noreferrer">查看原始来源 ↗</a>
        </footer>
      </div>
      <nav className="sd-dialog-nav" aria-label="证据连续阅读">
        <div role="group" aria-label="阅读范围">
          <button type="button" aria-pressed={scope === "problem"} onClick={() => setScope("problem")}>当前问题</button>
          <button type="button" aria-pressed={scope === "all"} onClick={() => setScope("all")}>全专题</button>
          <span role="status" className="sd-dialog-position">{position + 1} / {total}{scope === "all" ? " 次关联" : " 张卡片"}</span>
        </div>
        <div><button type="button" disabled={!previous} onClick={() => previous && onSelect(previous)}>← 上一张</button>
          <button type="button" disabled={!next} onClick={() => next && onSelect(next)}>下一张 →</button></div>
      </nav>
    </div>
  </dialog>;
}

export default function SpecDecAnalysis() {
  const [params, setParams] = useSearchParams();
  const [kind, setKind] = useState<EvidenceFilter>("all");
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<"problem" | "all">("problem");
  const rows = filterSpecDecProblems(kind, query);
  const active = findSpecDecEntry(params.get("problem"), params.get("card"));
  const problemId = active?.problem.id ?? params.get("problem");
  const unique = new Map(allEntries.map(entry => [cardId(entry.card), entry.card]));
  const cards = [...unique.values()];
  const paperCount = cards.filter(card => card.kind === "paper").length;
  const prCount = cards.filter(card => card.kind === "pr").length;
  const latestReview = cards.flatMap(card => [card.sourceReview?.date, card.checkedAt]).filter(Boolean).sort().at(-1);
  const visible = rows.reduce((sum, row) => sum + row.evidence.length, 0);
  const sequence = scope === "problem" && active ? allEntries.filter(entry => entry.problem.id === active.problem.id) : allEntries;
  const position = active ? sequence.findIndex(entry => entry.problem.id === active.problem.id && cardId(entry.card) === cardId(active.card)) : -1;

  useEffect(() => {
    if (!active && problemId) document.getElementById("sd-problem-" + problemId)?.scrollIntoView({ block: "start" });
  }, [problemId, active]);
  function selectEntry(entry: Entry) {
    const next = new URLSearchParams(params);
    next.set("view", "analysis"); next.set("problem", entry.problem.id); next.set("card", cardId(entry.card));
    setParams(next, { replace: true });
  }
  function closeEntry() {
    const next = new URLSearchParams(params); next.delete("card");
    if (active) next.set("problem", active.problem.id);
    setParams(next, { replace: true });
  }
  function jump(problem: SpecDecProblem) {
    setKind("all"); setQuery("");
    const next = new URLSearchParams(params);
    next.set("view", "analysis"); next.set("problem", problem.id); next.delete("card");
    setParams(next, { replace: true });
    window.requestAnimationFrame(() => document.getElementById("sd-problem-" + problem.id)?.scrollIntoView({ block: "start" }));
  }

  return <AnalysisSelection topic="speculative-decoding" sections={analysisSections}><article className="specdec-analysis acl-analysis">
    <header className="sd-analysis-intro">
      <p className="specdec-guide-eyebrow">PROBLEM-DRIVEN ANALYSIS</p>
      <h2>推测解码的关键技术问题与进展</h2>
      <p>覆盖草稿生成、目标验证与状态提交，以及贯穿执行循环的服务调度、硬件效率与性能评测。先理解已有解决方案，再判断其适用边界与后续机会。</p>
      <p className="sd-analysis-count">{specDecProblems.length} 个技术问题 · {paperCount} 篇独立论文 · {prCount} 条独立 PR · {allEntries.length} 次资源关联{latestReview && <> · 最近复核 {latestReview}</>}</p>
    </header>
    <div className="sd-scope-map" aria-label="推测解码技术问题定位">
      <div><strong>服务调度与运行模式</strong><span>动态预算 · 投机启停 · 容量与评测</span></div>
      <div className="sd-scope-stages"><div><strong>Draft</strong><span>草稿训练 · 历史信息</span></div><span aria-hidden="true">→</span><div><strong>Verify</strong><span>候选树 · 采样正确性</span></div><span aria-hidden="true">→</span><div><strong>Commit</strong><span>KV · 递推状态</span></div></div>
      <div><strong>设备与分布式执行</strong><span>关键路径 · 算子协同 · 多卡通信</span></div>
    </div>
    <nav className="sd-analysis-jump" aria-label="技术问题导航">{specDecProblems.map((problem, index) =>
      <button key={problem.id} type="button" aria-current={problemId === problem.id ? "location" : undefined} onClick={() => jump(problem)}>{String(index + 1).padStart(2, "0")} · {problem.title}</button>)}</nav>
    <div className="sd-analysis-filter">
      <div role="group" aria-label="证据类型">{(["all", "paper", "pr"] as const).map(value =>
        <button key={value} type="button" aria-pressed={kind === value} onClick={() => setKind(value)}>{value === "all" ? "全部" : value === "paper" ? "论文" : "工程 PR"}</button>)}</div>
      <input type="search" aria-label="搜索研究问题与证据" value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索问题、方法、作者、PR 编号"/>
      {query && <button type="button" onClick={() => setQuery("")}>清空</button>}
    </div>
    <p role="status" className="sd-filter-count">显示 {rows.length} 个问题 · {visible} 次资源关联</p>
    {rows.length === 0 && <button type="button" onClick={() => { setKind("all"); setQuery(""); }}>没有匹配结果，重置筛选</button>}
    {rows.map(({ problem, evidence }) => <section key={problem.id} id={"sd-problem-" + problem.id} className="sd-analysis-problem" aria-labelledby={"sd-heading-" + problem.id}>
      <h2 id={"sd-heading-" + problem.id}><span>{String(specDecProblems.indexOf(problem) + 1).padStart(2, "0")}</span> <span data-report-pointer={analysisPointer(specDecProblems.indexOf(problem))}>{problem.title}</span></h2>
      <div className="sd-analysis-gap">{([["背景（痛点与场景）", problem.background], ["现有工作与进展", problem.limitations], ["研究机会", problem.opportunity]] as const).map(([title, body], index) =>
        <div key={title}><p className="specdec-guide-eyebrow">0{index + 1}</p><h3 data-report-pointer={analysisPointer(specDecProblems.indexOf(problem), index)}>{title}</h3>{body.split("\n\n").map((paragraph, i) => <p key={i} data-report-pointer={analysisPointer(specDecProblems.indexOf(problem), index, i)}>{referencedParagraph(paragraph, problem.evidence)}</p>)}</div>)}</div>
      {problem.id === "history" && <p><Link to="/group-mods/diffspec?view=compare">相关 MOD：DiffSpec ↗</Link></p>}
      <details className="sd-baselines" data-selection-barrier><summary>官方文档与公开实现（{specDecBaselineSources[problem.id]?.length ?? 0}）</summary>
        {(specDecBaselineSources[problem.id] ?? []).map(source => <div key={source.href}><a href={source.href} target="_blank" rel="noreferrer">{source.title} ↗</a><p>{source.note}</p></div>)}
      </details>
      {(["paper", "pr"] as const).map(value => {
        const group = evidence.filter(card => card.kind === value);
        return group.length > 0 && <div key={value} className="sd-analysis-evidence">
          <h3>{value === "paper" ? "相关论文" : "社区工程 PR"} · {group.length}</h3>
          <div className="sd-analysis-cards">{group.map(card => <article key={cardId(card)} className="sd-evidence-card">
            <button type="button" className={`acl-summary-card acl-summary-${card.kind}`} aria-haspopup="dialog" onClick={() => selectEntry({ problem, card })}>
              <EvidenceMeta card={card}/><span className="acl-summary-title">{displayTitle(card)}</span>
              {card.kind === "pr" && card.fullTitle && <span className="acl-summary-orig" lang="en">{card.fullTitle}</span>}
              {card.authors?.length ? <span className="acl-summary-authors">{card.authors.slice(0, 3).join("、")}{card.authors.length > 3 ? " 等" : ""}</span> : null}
              <span className="acl-summary-hook">{card.kind === "pr" ? card.summary : specDecRelevance[problem.id]?.[cardId(card)] ?? card.summary}</span><span className="acl-summary-open">查看完整分析 ↗</span>
            </button>
            <a href={card.href} target="_blank" rel="noreferrer" className="sd-card-source">原始来源 ↗</a>
          </article>)}</div>
        </div>;
      })}
    </section>)}
    <footer className="sd-analysis-archive"><Link to={{search:"view=evidence"}}>PR 与趋势 →</Link></footer>
    {active && <EvidenceDialog entry={active} scope={scope} setScope={setScope} position={position} total={sequence.length} previous={sequence[position - 1]} next={sequence[position + 1]} onSelect={selectEntry} onClose={closeEntry}/>}
  </article></AnalysisSelection>;
}
