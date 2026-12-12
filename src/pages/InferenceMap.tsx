import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowUp, ArrowUpRight, Box, Cable, ChevronDown, ChevronLeft, ChevronRight, GitBranch, List, Recycle, Search, Sparkles } from "lucide-react";
import { Link } from "react-router-dom";
import InferenceStageDemo from "./InferenceStageDemo";
import ChapterIntro from "./ChapterIntro";
import CompleteInferenceFlow from "./CompleteInferenceFlow";
import type { ChapterIntros } from "./chapter-intros";
import "./inference-map.css";
import inferenceStages from "../inference-stages.json";

const labels = { ...inferenceStages, classification_conflict: "分类不一致" };

type Stage = keyof typeof labels;
export type IndexedPR = { day: string; version: string; stage: string; number: string; workId: string; title: string; originalTitle?: string; searchText?: string };

const stages = Object.keys(inferenceStages) as (keyof typeof inferenceStages)[];
const main = [
  { key: "scheduling", action: "排队 → 成批" },
  { key: "prefill", action: "输入 → KV 与首 token" },
  { key: "decode", action: "复用 KV → 逐步生成" },
  { key: "output_return", action: "边生成 → 边返回" },
] as const;
const supportArt = {
  startup: { icon: Box, note: "服务启动时" },
  pd_transfer: { icon: Cable, note: "可选 · 从输入到生成" },
  speculative: { icon: Sparkles, note: "可选 · 草稿 → 验证" },
  resource_reclaim: { icon: Recycle, note: "结束后释放引用 · 缓存按条件复用" },
} as const;

function isAscend({ workId }: IndexedPR) {
  return workId.startsWith("github:vllm-project/vllm-ascend#");
}

function StageVolume({ total, ascend, max }: { total: number; ascend: number; max: number }) {
  const upstream = total - ascend;
  return (
    <span className="map-v2-volume">
      <span className="map-v2-count" aria-hidden="true"><b>{total}</b> PR</span>
      <span className="map-v2-sr-only">{total} 个 PR，vLLM {upstream} 个，vLLM Ascend {ascend} 个</span>
      <span className="map-v2-track" aria-hidden="true" title={`vLLM ${upstream} · vLLM Ascend ${ascend}`}>
        <span className="map-v2-upstream" style={{ width: 100 * upstream / max + "%" }} />
        <span className="map-v2-ascend" style={{ width: 100 * ascend / max + "%" }} />
      </span>
    </span>
  );
}

export function PRList({ items, searchLabel = "搜索所选环节 PR", emptyMessage = "当前日期与来源范围内，这个环节没有收录 PR。" }: {
  items: IndexedPR[]; searchLabel?: string; emptyMessage?: string;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const size = 8;
  const needle = query.trim().toLowerCase().replace(/^#\s*/, "");
  const matching = items.filter(({ title, workId }) => `${title} ${workId}`.toLowerCase().includes(needle));
  const pages = Math.ceil(matching.length / size);
  const current = Math.min(page, Math.max(0, pages - 1));
  return (
    <div className="map-v2-details">
      <div className="map-v2-detail-heading">
        <label className="map-v2-search">
          <Search size={16} aria-hidden />
          <input type="search" name="pr" autoComplete="off" aria-label={searchLabel} placeholder="搜索标题或 PR 编号…" value={query}
            onChange={(event) => { setQuery(event.target.value); setPage(0); }} />
        </label>
      </div>
      <div className="map-v2-pr-list" aria-live="polite">
        {matching.slice(current * size, (current + 1) * size).map((item) => {
          const ascend = isAscend(item);
          const search = new URLSearchParams({ section: item.number, version: item.version });
          return (
            <Link key={item.workId} className="map-v2-pr-row" to={{ pathname: `/reports/${item.day}`, search: search.toString() }}>
              <span className="map-v2-repo">{ascend ? "vLLM Ascend" : "vLLM"} <b>#{item.workId.split("#").at(-1)}</b></span>
              <span className="map-v2-pr-title"><strong>{item.title}</strong></span>
              <time dateTime={item.day}>{item.day}</time>
              <ArrowUpRight size={16} aria-hidden />
            </Link>
          );
        })}
        {!matching.length && <p className="map-v2-empty">{needle ? "没有匹配的 PR，试试其他关键词。" : emptyMessage}</p>}
      </div>
      {pages > 0 && <div className="map-v2-pagination">
        <span role="status">共 {matching.length} 个 · 第 {current + 1} / {pages} 页</span>
        <div>
          <button type="button" aria-label="上一页 PR" disabled={current === 0} onClick={() => setPage(current - 1)}><ChevronLeft size={17} /></button>
          <button type="button" aria-label="下一页 PR" disabled={current + 1 >= pages} onClick={() => setPage(current + 1)}><ChevronRight size={17} /></button>
        </div>
      </div>}
    </div>
  );
}

export default function InferenceMap({ entries, intros = {}, selection, select, scope }: {
  entries: IndexedPR[]; intros?: ChapterIntros; selection: string | null; select: (stage: Stage) => void; scope: string;
}) {
  const layout = useRef<HTMLDivElement>(null);
  const [jumpTo, setJumpTo] = useState<{ stage: Stage }>();
  const [fullFlow, setFullFlow] = useState(false);
  const panel = useId();
  const grouped = new Map<string, { items: IndexedPR[]; ascend: number }>();
  for (const entry of entries) {
    const group = grouped.get(entry.stage) ?? { items: [], ascend: 0 };
    group.items.push(entry);
    if (isAscend(entry)) group.ascend++;
    grouped.set(entry.stage, group);
  }
  const count = (stage: Stage) => grouped.get(stage)?.items.length ?? 0;
  const busiest = stages.reduce((best, stage) => count(stage) > count(best) ? stage : best);
  const max = Math.max(1, count(busiest));
  const selected = selection && Object.hasOwn(labels, selection)
    ? selection as Stage
    : count(busiest) ? busiest : undefined;
  const conflicts = count("classification_conflict");

  useLayoutEffect(() => {
    if (!jumpTo || selected !== jumpTo.stage) return;
    const heading = document.getElementById(panel + "-title");
    const compact = layout.current && getComputedStyle(layout.current).getPropertyValue("--map-compact").trim() === "1";
    if (compact || fullFlow) heading?.focus({ preventScroll: true });
    heading?.scrollIntoView?.({ block: compact || fullFlow ? "start" : "nearest" });
    setJumpTo(undefined);
  }, [jumpTo, panel, selected, fullFlow]);

  function choose(stage: Stage) {
    select(stage);
    setJumpTo({ stage });
  }

  function stageButton(stage: Stage, content: ReactNode, main = false) {
    return (
      <button type="button" id={panel + "-" + stage}
        data-stage={stage}
        className={main ? "map-v2-node map-v2-primary" : "map-v2-node"}
        aria-pressed={selected === stage} aria-controls={panel} onClick={() => choose(stage)}>
        {content}
      </button>
    );
  }

  return (
    <section className="inference-map-v2" aria-labelledby={panel + "-map-title"}>
      <header className="map-v2-heading">
        <div>
          <div className="map-v2-title-row">
            <h2 id={panel + "-map-title"}>沿着推理流程，查看社区改动</h2>
            <button type="button" className="map-v2-flow-toggle" aria-pressed={fullFlow}
              aria-expanded={fullFlow} aria-controls={panel + "-selector"} onClick={() => setFullFlow(current => !current)}>
              <GitBranch size={15} aria-hidden />显示完整连线
            </button>
          </div>
          <p>跟随同一条请求，理解每一步的输入、变化与结果，再查看对应的实际 PR。</p>
        </div>
        <div className="map-v2-communities" aria-label="社区图例">
          <span><i className="map-v2-upstream" />vLLM</span>
          <span><i className="map-v2-ascend" />vLLM Ascend</span>
        </div>
      </header>
      <div className="map-v2-layout" ref={layout}>
        <div className="map-v2-selector" id={panel + "-selector"}>
          {fullFlow ? <CompleteInferenceFlow entries={entries} selection={selected ?? null} onSelect={choose} embedded /> : (
          <div className="map-v2-diagram" role="group" aria-label="推理流程与社区改动" aria-describedby={panel + "-flow-description"}>
          <p id={panel + "-flow-description"} className="map-v2-sr-only">
            服务启动时准备模型。请求经调度与输入处理开始生成；后续调度、生成与流式返回交替推进。
            P/D 分离时，输入处理经由缓存交接进入循环生成。推测解码是循环生成的可选分支。
            请求结束后释放资源引用；符合条件且未被淘汰的缓存可供后续请求复用。
          </p>
          <div className="map-v2-flow">
            {stages.map((stage) => {
              const volume = <StageVolume total={count(stage)} ascend={grouped.get(stage)?.ascend ?? 0} max={max} />;
              const step = main.findIndex(({ key }) => key === stage);
              if (step >= 0) {
                return (
                  <div key={stage} className={`map-v2-stage map-v2-main-step map-v2-${stage}`}>
                    {stageButton(stage, <>
                      <span className="map-v2-main-label">
                        <span className="map-v2-order" aria-hidden="true">0{step + 1}</span>
                        <span><strong className="map-v2-node-name">{labels[stage]}</strong><small>{main[step].action}</small></span>
                      </span>
                      {volume}
                    </>, true)}
                  </div>
                );
              }

              const { icon: Icon, note } = supportArt[stage as keyof typeof supportArt];
              return (
                <div key={stage} className={`map-v2-stage map-v2-support-step map-v2-${stage}`}>
                  {stageButton(stage, <>
                    <span className="map-v2-support-label">
                      <Icon size={17} aria-hidden />
                      <span><strong className="map-v2-node-name">{labels[stage]}</strong><small>{note}</small></span>
                    </span>
                    {volume}
                  </>)}
                </div>
              );
            })}
          </div>
          <p className="map-v2-flow-note">主线按依赖关系阅读；实际执行中，调度、循环生成与流式返回会交替推进。</p>
          </div>)}
          {!!(conflicts || selected === "classification_conflict") && (
            <div className="map-v2-unplaced">
              {stageButton("classification_conflict", <><span>分类不一致</span><strong>{conflicts} PR</strong></>)}
            </div>
          )}
        </div>
        <span className="map-v2-sr-only" role="status">
          {selected ? labels[selected] + "，" + count(selected) + " 个 PR" : "当前范围内暂无已定位的 PR"}
        </span>
        <section id={panel} className="map-v2-workbench" aria-labelledby={panel + "-title"}>
          <header className="map-v2-workbench-heading">
            <div>
              {selected && selected !== "classification_conflict" && <span className="map-v2-example">流程示意</span>}
              <h3 id={panel + "-title"} tabIndex={-1}>{selected ? labels[selected] : "当前范围内暂无已定位的 PR"}</h3>
            </div>
            {selected && <button type="button" className="map-v2-return"
              onClick={() => {
                const node = layout.current?.querySelector<HTMLElement>(`.map-v2-selector [data-stage="${selected}"]`);
                node?.focus({ preventScroll: true });
                node?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
              }}><ArrowUp size={14} aria-hidden />返回所选环节</button>}
          </header>
          {selected && selected !== "classification_conflict" && <InferenceStageDemo key={selected} stage={selected} onSelect={choose} />}
          {selected && selected !== "classification_conflict" && <div className="map-v2-report-context"><ChapterIntro chapter={intros[selected]} omitIntroPrefix /></div>}
          {selected ? (
            <details key={selected + scope} className="map-v2-evidence" open={count(selected) > 0}>
              <summary><List size={16} aria-hidden />查看 {count(selected)} 条实际 PR <ChevronDown size={17} aria-hidden /></summary>
              <PRList items={grouped.get(selected)?.items ?? []} />
            </details>
          ) : <p className="map-v2-empty">可选择任一环节播放演示，或调整来源与日期查看实际 PR。</p>}
        </section>
      </div>
      <p className="map-v2-footnote">数量按所选日期与来源内的不同 PR 统计，分类沿用日报一级标题。问题总结为范围内最近一日的适用原文，点击板块可阅读全文及依据；不代表多日汇总结论。</p>
    </section>
  );
}
