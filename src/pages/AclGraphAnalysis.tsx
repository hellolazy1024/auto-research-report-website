import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AnalysisSelection, type AnalysisTopic } from "./AnalysisSelection";
import { analysisPointer, graphSections } from "./analysis-text";
import { ArrowLeft, ArrowRight, ArrowUpRight, ChevronRight, Search, X } from "lucide-react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  ACLGRAPH_PROBLEMS,
  ASSESSMENT_BADGES,
  ASCEND_APPLICABILITY_BADGES,
  READ_DEPTH_BADGES,
  VLLM_STATUS_BADGES,
  findAclGraphCardById,
  formatRepositoryLabel,
  formatPrStateBadge,
  getAclGraphAnalysisStats,
  getAclGraphRepositoryCounts,
  getAdjacentAclGraphCards,
  getVenueBadge,
  safeAnalysisUrl,
  type AclGraphCard,
  type AclGraphModalEntry,
  type AclGraphProblem,
} from "./aclgraph-analysis";
import AclGraphCardModal, { AclGraphBadge, type AclGraphModalNavScope } from "./AclGraphCardModal";
import SummaryCard from "./AclGraphSummaryCard";
import { lifecycleBrief, type EvidenceContext } from "./aclgraph-lifecycle-brief";
import "./aclgraph-analysis.css";

export type AclGraphCardFilter = "all" | "paper" | "pr";

export function formatProblemNumber(index: number): string {
  return String(index).padStart(2, "0");
}

function searchText(value: unknown): string {
  if (Array.isArray(value)) return value.map(searchText).join(" ");
  if (value && typeof value === "object") return Object.values(value).map(searchText).join(" ");
  return typeof value === "string" || typeof value === "number" ? String(value) : "";
}

export function filterAclGraphProblems(problems: readonly AclGraphProblem[], kindFilter: AclGraphCardFilter, keyword: string, materialsOnly = false, generalTopic = false) {
  const prNumber = materialsOnly && /^#?\d+$/.test(keyword.trim()) ? Number(keyword.trim().replace(/^#/, "")) : undefined;
  const terms = keyword.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return problems.map(problem => {
    const context = materialsOnly ? "" : searchText({ id: problem.id, slug: problem.slug, title: problem.title, shortTitle: problem.shortTitle, priorityBadge: problem.priorityBadge, gap: problem.gap, definition: problem.definition, assessment: problem.assessment });
    const matches = (card: AclGraphCard) => {
      if (prNumber !== undefined) return card.kind === "pr" && card.number === prNumber;
      if (card.kind === "paper") {
        const metadata = `${getVenueBadge(card.venueTier, card.venueName)?.label ?? ""} ${READ_DEPTH_BADGES[card.readDepth].label}`;
        const haystack = `${context} ${metadata} ${searchText(card)}`.toLowerCase();
        return terms.every(term => haystack.includes(term));
      }
      const { vllmStatus, ascendApplicability, ...details } = card;
      const status = generalTopic ? formatPrStateBadge(card.state, card.mergedAt).label
        : `${VLLM_STATUS_BADGES[vllmStatus].label} ${ASCEND_APPLICABILITY_BADGES[ascendApplicability].label}`;
      const metadata = `${formatRepositoryLabel(card.repository)} #${card.number} PR ${card.number} ${status}`;
      const haystack = `${context} ${metadata} ${searchText(generalTopic ? details : card)}`.toLowerCase();
      return terms.every(term => haystack.includes(term));
    };
    const papers = kindFilter === "pr" ? [] : problem.papers.filter(matches);
    const prs = kindFilter === "paper" ? [] : problem.prs.filter(matches);
    return { problem, papers, prs, totalVisible: papers.length + prs.length };
  }).filter(row => row.totalVisible > 0 || (!materialsOnly && kindFilter === "all" && (
    terms.length === 0 || terms.every(term => searchText({ title: row.problem.title, gap: row.problem.gap, definition: row.problem.definition, assessment: row.problem.assessment }).toLowerCase().includes(term))
  )));
}

function scrollToProblem(problemId: string) {
  if (typeof document === "undefined" || typeof window === "undefined") return;
  document.getElementById(`problem-${problemId}`)?.scrollIntoView({
    behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    block: "start",
  });
}

type ProblemGroup = { id: string; title: string; problems: readonly AclGraphProblem[] };

type ProblemLabels = {
  background: string; progress: string; opportunity: string; count: string;
  navigation: string; papers: string; empty: string;
};

export type AnalysisCopy = {
  eyebrow?: string;
  title?: string;
  scope?: string;
  background?: string;
  progress?: string;
  opportunity?: string;
  paperGroup?: string;
  showStepTags?: boolean;
};

export default function AclGraphAnalysis({
  problems: ungroupedProblems = ACLGRAPH_PROBLEMS,
  problemGroups,
  generalTopic = false,
  topic,
  heading = "以真实工程与学术痛点为纲，剥离伪 Gap，逐一拆解论文与社区 PR",
  eyebrow = "PROBLEM-DRIVEN RESEARCH GAP ANALYSIS",
  testId = "aclgraph-analysis",
  problemLabels,
  renderProblemFooter,
  globalScopeLabel,
  copy = {},
  renderRelatedEvidence,
  renderProgressLinks,
  renderProblemReading,
  paginateProblems = false,
}: {
  problems?: readonly AclGraphProblem[]; heading?: string; eyebrow?: string; testId?: string;
  topic?: AnalysisTopic;
  problemGroups?: readonly ProblemGroup[];
  generalTopic?: boolean;
  problemLabels?: Partial<ProblemLabels>;
  globalScopeLabel?: string;
  renderProblemFooter?: (problem: AclGraphProblem) => ReactNode;
  copy?: AnalysisCopy;
  renderRelatedEvidence?: (problem: AclGraphProblem) => ReactNode;
  renderProgressLinks?: (problem: AclGraphProblem) => ReactNode;
  renderProblemReading?: (problem: AclGraphProblem, openCard: (card: AclGraphCard, context?: EvidenceContext) => void) => ReactNode;
  paginateProblems?: boolean;
}) {
  const problems = useMemo(() => problemGroups ? problemGroups.flatMap(group => group.problems) : ungroupedProblems, [problemGroups, ungroupedProblems]);
  const labels: ProblemLabels = {
    background: copy.background ?? "背景（痛点与场景）",
    progress: copy.progress ?? "现有工作局限",
    opportunity: copy.opportunity ?? "研究机会（Research Gap）",
    count: "大核心问题", navigation: "核心问题导航", papers: "学术论文精读",
    empty: "专题剖析内容正在装载中。",
    ...problemLabels,
  };
  const [query, setQuery] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const [inlineKind, setInlineKind] = useState<AclGraphCardFilter>("all");
  const [inlineKeyword, setInlineKeyword] = useState("");
  const [evidenceOrigin, setEvidenceOrigin] = useState<{ cardId: string; context: EvidenceContext }>();
  const [navScope, setNavScope] = useState<AclGraphModalNavScope>("problem");
  const [activeProblemId, setActiveProblemId] = useState(() => problems.find(problem => problem.id === query.get("problem"))?.id ?? problems[0]?.id);
  const jumpFrame = useRef<number | undefined>(undefined);
  const analysisRoot = useRef<HTMLDivElement>(null);
  const cardOpener = useRef<HTMLElement | null>(null);
  const problemNav = useRef<HTMLElement>(null);
  const lastProblemPage = useRef<string | undefined>(undefined);
  const sections = useMemo(() => graphSections(problems, topic === "inference-diagnosis"), [problems, topic]);
  const stats = getAclGraphAnalysisStats(problems);
  const otherRepositories = Object.entries(getAclGraphRepositoryCounts(problems)).filter(([repository]) => !["vllm-project/vllm", "vllm-project/vllm-ascend"].includes(repository));
  const cardParam = query.get("card");
  const activeEntry = cardParam ? findAclGraphCardById(cardParam, problems) : undefined;
  const problemParam = activeEntry?.problem.id ?? query.get("problem");
  const isMaterialSearch = paginateProblems && query.get("panel") === "materials";
  const selectedProblem = paginateProblems && !isMaterialSearch ? problems.find(problem => problem.id === problemParam) : undefined;
  const selectedIndex = selectedProblem ? problems.indexOf(selectedProblem) : -1;
  const previousProblem = problems[selectedIndex - 1];
  const nextProblem = problems[selectedIndex + 1];
  const isProblemOverview = paginateProblems && !selectedProblem && !isMaterialSearch;
  const searchKind = query.get("kind");
  const kindFilter = isMaterialSearch ? (searchKind === "paper" || searchKind === "pr" ? searchKind : "all") : inlineKind;
  const keyword = isMaterialSearch ? query.get("q") ?? "" : inlineKeyword;
  const hasMaterialQuery = isMaterialSearch && keyword.trim() !== "";
  const filteredProblems = selectedProblem
    ? [{ problem: selectedProblem, papers: selectedProblem.papers, prs: selectedProblem.prs, totalVisible: selectedProblem.papers.length + selectedProblem.prs.length }]
    : !paginateProblems || hasMaterialQuery ? filterAclGraphProblems(problems, kindFilter, keyword, isMaterialSearch, generalTopic) : [];
  const adjacent = activeEntry ? getAdjacentAclGraphCards(activeEntry.card.id, problems) : undefined;
  const previous = navScope === "problem" ? adjacent?.withinProblem.previous : adjacent?.previous;
  const next = navScope === "problem" ? adjacent?.withinProblem.next : adjacent?.next;

  useEffect(() => {
    if (paginateProblems || !problemParam || !problems.some(problem => problem.id === problemParam)) return;
    setActiveProblemId(problemParam);
    if (!cardParam) scrollToProblem(problemParam);
  }, [paginateProblems, problemParam, cardParam, problems]);

  useEffect(() => {
    const pageId = isMaterialSearch ? "materials" : selectedProblem?.id;
    if (!paginateProblems || lastProblemPage.current === pageId) return;
    lastProblemPage.current = pageId;
    problemNav.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
    analysisRoot.current?.scrollIntoView({ behavior: "instant", block: "start" });
    if (!cardParam) {
      const focusId = isMaterialSearch ? "acl-material-search-input"
        : selectedProblem ? `acl-problem-heading-${selectedProblem.id}` : "acl-problem-overview-title";
      document.getElementById(focusId)?.focus({ preventScroll: true });
    }
  }, [paginateProblems, isMaterialSearch, selectedProblem, cardParam]);

  useEffect(() => {
    if (!paginateProblems || cardParam) return;
    if (cardOpener.current?.isConnected) cardOpener.current.focus({ preventScroll: true });
    else if (selectedProblem) document.getElementById(`acl-problem-heading-${selectedProblem.id}`)?.focus({ preventScroll: true });
  }, [paginateProblems, cardParam, selectedProblem]);

  useEffect(() => () => {
    if (jumpFrame.current !== undefined) window.cancelAnimationFrame(jumpFrame.current);
  }, []);

  function selectEntry(entry: AclGraphModalEntry) {
    const params = new URLSearchParams(query);
    params.set("view", "analysis");
    params.set("problem", entry.problem.id);
    params.set("card", entry.card.id);
    setActiveProblemId(entry.problem.id);
    const openingFromResults = isMaterialSearch && !activeEntry;
    setQuery(params, {
      replace: !openingFromResults,
      state: openingFromResults ? { fromMaterialResults: true } : location.state,
    });
  }

  function openCard(card: AclGraphCard, context?: EvidenceContext) {
    cardOpener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setEvidenceOrigin(context ? { cardId: card.id, context } : undefined);
    const entry = findAclGraphCardById(card.id, problems);
    if (entry) selectEntry(entry);
  }

  function closeCard() {
    setEvidenceOrigin(undefined);
    if (isMaterialSearch && location.state?.fromMaterialResults) {
      navigate(-1);
      return;
    }
    const params = new URLSearchParams(query);
    params.set("view", "analysis");
    params.delete("card");
    if (isMaterialSearch) params.delete("problem");
    setQuery(params, { replace: true });
  }

  function jumpToProblem(problem: AclGraphProblem) {
    if (!filteredProblems.some(row => row.problem.id === problem.id)) {
      setInlineKind("all");
      setInlineKeyword("");
    }
    setActiveProblemId(problem.id);
    const params = new URLSearchParams(query);
    params.set("view", "analysis");
    params.set("problem", problem.id);
    params.delete("card");
    setQuery(params, { replace: true });
    if (jumpFrame.current !== undefined) window.cancelAnimationFrame(jumpFrame.current);
    jumpFrame.current = window.requestAnimationFrame(() => scrollToProblem(problem.id));
  }

  function resetFilters() {
    setInlineKind("all");
    setInlineKeyword("");
  }

  function changeKeyword(value: string) {
    if (!isMaterialSearch) {
      setInlineKeyword(value);
      return;
    }
    const params = new URLSearchParams(query);
    if (value) params.set("q", value);
    else params.delete("q");
    if (!value.trim()) params.delete("kind");
    setQuery(params, { replace: true });
  }

  function changeKind(filter: AclGraphCardFilter) {
    if (!isMaterialSearch) {
      setInlineKind(filter);
      return;
    }
    const params = new URLSearchParams(query);
    if (filter === "all") params.delete("kind");
    else params.set("kind", filter);
    setQuery(params, { replace: true });
  }

  function problemLink(problem?: AclGraphProblem, panel?: "materials") {
    const params = new URLSearchParams(query);
    params.set("view", "analysis");
    params.delete("panel");
    params.delete("q");
    params.delete("kind");
    params.delete("card");
    if (problem) params.set("problem", problem.id);
    else params.delete("problem");
    if (panel) params.set("panel", panel);
    return { search: params.toString() };
  }

  // Dedicated archives exist only for explicitly identified analysis topics.
  // Other callers use the public page archive for their own route.
  function pointerFor(problem: AclGraphProblem, group?: number, paragraph?: number) {
    return topic ? analysisPointer(problems.indexOf(problem), group, paragraph) : undefined;
  }

  const typeFilters = <div className="acl-filter-types" role="group" aria-label={isMaterialSearch ? "结果的材料类型" : "卡片类型筛选"}>
    {([
      ["all", isMaterialSearch ? "全部类型" : `全部 (${stats.totalCards})`],
      ["paper", isMaterialSearch ? "论文" : `仅看论文 (${stats.papers})`],
      ["pr", isMaterialSearch ? "工程 PR" : `仅看 PR (${stats.prs})`],
    ] as const).map(([filter, label]) => <button key={filter} type="button" aria-pressed={kindFilter === filter} onClick={() => changeKind(filter)}>{label}</button>)}
  </div>;
  const CardGroupHeading = isMaterialSearch || problemGroups ? "h4" : "h3";

  const QuestionHeading = problemGroups ? "h3" : "h2";
  const QuestionSubheading = problemGroups ? "h4" : "h3";
  function renderProblem({ problem, papers, prs }: (typeof filteredProblems)[number]) {
        const reading = selectedProblem === problem ? renderProblemReading?.(problem, openCard) : undefined;
        return <section
        key={problem.id}
        id={`problem-${problem.id}`}
        className={`acl-problem-section${isMaterialSearch ? " acl-problem-result" : ""}`}
        aria-labelledby={`acl-problem-heading-${problem.id}`}
      >
        {isMaterialSearch ? <h3 id={`acl-problem-heading-${problem.id}`} className="acl-problem-result-heading">
          <Link to={problemLink(problem)}>问题 {formatProblemNumber(problem.index)} · {problem.shortTitle} <ArrowUpRight size={16} aria-hidden="true" /></Link>
        </h3> : <header className="acl-problem-header">
          <div className="acl-problem-meta">
            {!problemGroups && <><strong className="acl-problem-number">问题 {formatProblemNumber(problem.index)}</strong>
            <span className="acl-badge acl-tone-orange">{problem.priorityBadge}</span></>}
            {problem.assessment && <AclGraphBadge badge={ASSESSMENT_BADGES[problem.assessment.status]} />}
            <span className="acl-problem-count">{problem.papers.length} 篇论文 · {problem.prs.length} 条 PR</span>
          </div>
          <QuestionHeading data-report-pointer={pointerFor(problem)} id={`acl-problem-heading-${problem.id}`} className="acl-problem-heading" tabIndex={selectedProblem ? -1 : undefined}>{problem.title}</QuestionHeading>

        </header>}

        {!isMaterialSearch && <>
        <div className="acl-gap-panel">
          <div className="acl-gap-grid">
            <div className="acl-gap-step acl-gap-background">
              {copy.showStepTags !== false && <span className="acl-gap-step-tag">01</span>}
              <QuestionSubheading data-report-pointer={pointerFor(problem, 0)}>{labels.background}</QuestionSubheading>
              <p data-report-pointer={pointerFor(problem, 0, 0)}>{problem.gap.background}</p>
            </div>
            <div className="acl-gap-step acl-gap-limits">
              {copy.showStepTags !== false && <span className="acl-gap-step-tag">02</span>}
              <QuestionSubheading data-report-pointer={pointerFor(problem, 1)}>{problem.assessment ? "已有进展与边界" : labels.progress}</QuestionSubheading>
              <p data-report-pointer={pointerFor(problem, 1, 0)}>{problem.gap.existingLimitations}</p>
              {renderProgressLinks?.(problem)}
            </div>
            <div className="acl-gap-step acl-gap-opportunity">
              {copy.showStepTags !== false && <span className="acl-gap-step-tag">03</span>}
              <QuestionSubheading data-report-pointer={pointerFor(problem, 2)}>{problem.assessment ? "下一步判断" : labels.opportunity}</QuestionSubheading>
              <p data-report-pointer={pointerFor(problem, 2, 0)}>{problem.gap.researchOpportunity.trim() || problem.assessment?.reason || "暂无明确研究机会。"}</p>
            </div>
          </div>
          {problem.gap.keyTakeaway && <div className="acl-gap-takeaway"><strong data-report-pointer={pointerFor(problem, 3)}>关键判断</strong><p data-report-pointer={pointerFor(problem, 3, 0)}>{problem.gap.keyTakeaway}</p></div>}
          {(problem.definition || problem.assessment) && <details className="acl-problem-boundaries">
            <summary>查看问题边界与 A / B / C 判断依据</summary>
            {sections[problems.indexOf(problem)].groups.map((group, index) => index >= (problem.gap.keyTakeaway ? 4 : 3) && <div key={group.title}>
              <h3 data-report-pointer={pointerFor(problem, index)}>{group.title}</h3>
              {group.paragraphs.map((paragraph, j) => <p key={j} data-report-pointer={pointerFor(problem, index, j)}>{group.title === "源码与版本依据"
                ? <a href={safeAnalysisUrl(problem.assessment?.sourceRefs?.[j].sourceUrl)} target="_blank" rel="noopener noreferrer">{paragraph}</a> : paragraph}</p>)}
            </div>)}
          </details>}
          {renderRelatedEvidence?.(problem)}
        </div>

        </>}
        {reading}

        {!isMaterialSearch && renderProblemFooter?.(problem)}
        {!reading && <div className="acl-cards-block" data-selection-barrier>
          {papers.length > 0 && <div className="acl-card-group">
            <CardGroupHeading className="acl-card-group-title"><span className="acl-card-group-dot acl-paper-dot" />{copy.paperGroup ?? labels.papers} · {papers.length} 篇</CardGroupHeading>
            <div className="acl-card-grid">{papers.map(card => <SummaryCard key={card.id} card={card} onOpen={() => openCard(card)} generalTopic={generalTopic} />)}</div>
          </div>}
          {prs.length > 0 && <div className="acl-card-group">
            <CardGroupHeading className="acl-card-group-title"><span className="acl-card-group-dot acl-pr-dot" />社区工程 PR · {prs.length} 条</CardGroupHeading>
            <div className="acl-card-grid">{prs.map(card => <SummaryCard key={card.id} card={card} onOpen={() => openCard(card)} generalTopic={generalTopic} />)}</div>
          </div>}
        </div>}
      </section>;
  }

  const content = <div className={`acl-analysis${paginateProblems ? " acl-analysis-paged" : ""}`} data-testid={testId} ref={analysisRoot}>
    {isProblemOverview && <header className="acl-problem-directory-heading">
      <h2 id="acl-problem-overview-title" tabIndex={-1}>{copy.title ?? heading}</h2>
      <Link className="acl-material-search-link" to={problemLink(undefined, "materials")}><Search size={16} aria-hidden="true" /> 搜索论文与 PR</Link>
    </header>}
    {isMaterialSearch && <header className="acl-material-heading">
      <Link className="acl-material-return" to={problemLink()}><ArrowLeft size={16} aria-hidden="true" /> 问题目录</Link>
      <h2>搜索论文与 PR</h2>
      <p>搜索范围涵盖本专题全部问题的论文与工程 PR。</p>
    </header>}
    {!paginateProblems && <header className="acl-analysis-overview">
      {copy.eyebrow !== "" && <p className="acl-analysis-eyebrow">{copy.eyebrow ?? eyebrow}</p>}
      <h2>{copy.title ?? heading}</h2>
      {copy.scope && <p>{copy.scope}</p>}
      <div className="acl-analysis-stats" aria-label="专题剖析统计">
        <span><strong>{stats.problems}</strong> {labels.count}</span>
        <span>{stats.papers === stats.fulltextPapers ? `${stats.fulltextPapers} 篇全文论文` : `${stats.papers} 篇论文（全文 ${stats.fulltextPapers}）`}</span>
        <span>{stats.prs} 条工程 PR <small>{!generalTopic && <>vLLM Ascend {stats.ascendPrs} · vLLM {stats.upstreamPrs}</>}{otherRepositories.map(([repository, count]) => <span key={repository}> · {formatRepositoryLabel(repository)} {count}</span>)}</small></span>
        <span className="acl-analysis-tip">点击卡片查看完整剖析 <ArrowUpRight size={14} aria-hidden="true" /></span>
      </div>
    </header>}

    {selectedProblem && <nav className="acl-problem-tabs" aria-label={labels.navigation} ref={problemNav}>
      <Link className="acl-problem-tabs-overview" to={problemLink()}><ArrowLeft size={15} aria-hidden="true" /> 问题目录</Link>
      <Link className="acl-material-search-link" to={problemLink(undefined, "materials")}><Search size={16} aria-hidden="true" /> 搜索论文与 PR</Link>
      <div className="acl-problem-tab-list">
        {problems.map(problem => <Link key={problem.id} to={problemLink(problem)} aria-current={selectedProblem === problem ? "page" : undefined}>
          <span>{formatProblemNumber(problem.index)}</span> {problem.shortTitle}
        </Link>)}
      </div>
      <select className="acl-problem-select" aria-label="切换当前问题" value={selectedProblem.id} onChange={event => {
        const problem = problems.find(row => row.id === event.target.value);
        if (problem) setQuery(problemLink(problem).search);
      }}>
        {problems.map(problem => <option key={problem.id} value={problem.id}>{formatProblemNumber(problem.index)} {problem.shortTitle}</option>)}
      </select>
    </nav>}
    {!paginateProblems && problemGroups && <nav className="acl-problem-jump-groups" aria-label={labels.navigation}>
      {problemGroups.map(group => <div key={group.id} role="group" aria-label={group.title}>
        <strong>{group.title}</strong><div className="acl-problem-jump">
          {group.problems.map(problem => <button key={problem.id} type="button" aria-current={activeProblemId === problem.id ? "location" : undefined} onClick={() => jumpToProblem(problem)}>{problem.shortTitle}</button>)}
        </div>
      </div>)}
    </nav>}
    {!paginateProblems && !problemGroups && <nav className="acl-problem-jump" aria-label={labels.navigation}>
      {problems.map(problem => <button key={problem.id} type="button" aria-current={activeProblemId === problem.id ? "location" : undefined} onClick={() => jumpToProblem(problem)}>
        <span>{formatProblemNumber(problem.index)}</span>{problem.shortTitle}
      </button>)}
    </nav>}

    {(!paginateProblems || isMaterialSearch) && <div className="acl-filter-bar">
      {!isMaterialSearch && typeFilters}
      <div className="acl-filter-search">
        <Search size={16} aria-hidden="true" />
        <input type="search" id={isMaterialSearch ? "acl-material-search-input" : undefined} aria-label="筛选论文或 PR 卡片" placeholder={isMaterialSearch ? "输入论文标题、PR 编号或关键词" : "搜索问题、论文、PR 编号、方法或关键词…"} value={keyword} onChange={event => changeKeyword(event.target.value)} />
        {keyword && <button type="button" aria-label="清空卡片搜索" onClick={() => changeKeyword("")}><X size={15} aria-hidden="true" /></button>}
      </div>
    </div>}
    {hasMaterialQuery && <div className="acl-material-results-toolbar">
      <p role="status">{filteredProblems.reduce((count, row) => count + row.totalVisible, 0)} 条匹配材料</p>
      {typeFilters}
    </div>}

    {isProblemOverview && problems.length > 0 && <nav className="acl-problem-index" aria-label={labels.navigation}>
      <ol>
        {problems.map(problem => <li key={problem.id}><Link className="acl-problem-index-link" to={problemLink(problem)}>
          <span className="acl-problem-index-number" aria-label={`问题 ${formatProblemNumber(problem.index)}`}>{formatProblemNumber(problem.index)}</span>
          <strong>{problem.shortTitle}</strong>
          <span className="acl-problem-index-summary">{problem.gap.keyTakeaway}</span>
          <ChevronRight size={18} aria-hidden="true" />
        </Link></li>)}
      </ol>
    </nav>}
    {problems.length === 0 ? <div className="acl-analysis-empty" role="status">{labels.empty}</div>
      : isProblemOverview || (isMaterialSearch && !hasMaterialQuery) ? null
      : filteredProblems.length === 0 ? <div className="acl-analysis-empty" role="status">
        <p>当前筛选条件下没有匹配的论文或 PR 卡片</p>
        {!isMaterialSearch && <button type="button" onClick={resetFilters}>重置筛选</button>}
      </div> : (problemGroups ? problemGroups.map(group => {
        const rows = filteredProblems.filter(({ problem }) => group.problems.includes(problem));
        return rows.length ? <section key={group.id} className="acl-analysis-part" aria-labelledby={`acl-analysis-part-${group.id}`}>
          <h2 id={`acl-analysis-part-${group.id}`}>{group.title}</h2>
          {rows.map(renderProblem)}
        </section> : null;
      }) : filteredProblems.map(renderProblem))}

    {selectedProblem && <nav className="acl-problem-pagination" aria-label="相邻问题">
      {previousProblem && <Link to={problemLink(previousProblem)}>
        <span><ArrowLeft size={15} aria-hidden="true" /> 上一题</span><strong>{previousProblem.shortTitle}</strong>
      </Link>}
      {nextProblem && <Link className="acl-problem-next" to={problemLink(nextProblem)}>
        <span>下一题 <ArrowRight size={15} aria-hidden="true" /></span><strong>{nextProblem.shortTitle}</strong>
      </Link>}
    </nav>}

    {activeEntry && <AclGraphCardModal
      entry={activeEntry}
      generalTopic={generalTopic}
      brief={renderProblemReading ? lifecycleBrief(activeEntry.card, evidenceOrigin?.cardId === activeEntry.card.id ? evidenceOrigin.context : undefined) : undefined}
      problemCardTotal={activeEntry.problem.papers.length + activeEntry.problem.prs.length}
      globalCardTotal={stats.totalCards}
      globalScopeLabel={globalScopeLabel}
      navScope={navScope}
      onNavScopeChange={setNavScope}
      previous={previous}
      next={next}
      onSelectEntry={selectEntry}
      onClose={closeCard}
    />}
  </div>;
  return topic ? <AnalysisSelection topic={topic} sections={sections}>{content}</AnalysisSelection> : content;
}
