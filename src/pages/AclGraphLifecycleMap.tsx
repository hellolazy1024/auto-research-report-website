import { ArrowDown, ArrowLeft, ArrowRight, ArrowUp, Archive, Check, ChevronDown, ChevronRight, CircleDot, Database, Fingerprint, GitBranch, HardDrive, Layers, Network, Power, ScanLine, Server, Workflow, Wrench } from "lucide-react";
import { useId, useLayoutEffect, useRef, useState, type ReactNode, type CSSProperties } from "react";
import type { EvidenceContext } from "./aclgraph-lifecycle-brief";
import { type AclGraphCard } from "./aclgraph-analysis";
import { type LifecycleMap, type MapTone } from "./aclgraph-lifecycle-maps";
import type { ReadingModel, ResearchThread } from "./aclgraph-readings/types";
import "./aclgraph-lifecycle-map.css";
import "./aclgraph-system.css";

const glyphs = { archive: Archive, build: Workflow, graph: Network, checkpoint: Database, context: Fingerprint, service: Server, pool: HardDrive, owners: Layers, close: Power };
type Snapshot = 0 | 1;
type PlottedLink = { path: string; x: number; y: number; label: string; tone: MapTone };
type LinkLayout = { width: number; height: number; links: PlottedLink[] };
const tones: readonly MapTone[] = ["neutral", "active", "warning", "inactive"];

function snapshotLabel(label: string | readonly [string, string], snapshot: Snapshot) {
  return typeof label === "string" ? label : label[snapshot];
}

function plotLinks(board: HTMLElement, map: LifecycleMap, snapshot: Snapshot): LinkLayout {
  const bounds = board.getBoundingClientRect();
  const vertical = getComputedStyle(board).getPropertyValue("--object-axis").trim() === "vertical";
  const objects = new Map([...board.querySelectorAll<HTMLElement>("[data-object-id]")].map(element => [
    element.dataset.objectId,
    element.getBoundingClientRect(),
  ]));
  const columns = new Map(map.objects.map(object => [object.id, object.column]));
  const links = map.relations.flatMap(link => {
    const a = objects.get(link.from);
    const b = objects.get(link.to);
    if (!a || !b) return [];

    const horizontal = (columns.get(link.from) !== columns.get(link.to)) !== vertical;
    const aX = a.left + a.width / 2;
    const bX = b.left + b.width / 2;
    const aY = a.top + a.height / 2;
    const bY = b.top + b.height / 2;
    const port = (point: number, start: number, end: number) => Math.max(start + 17, Math.min(end - 17, point));
    const x1 = (horizontal ? (aX < bX ? a.right : a.left) : aX) - bounds.left;
    const x2 = (horizontal ? (aX < bX ? b.left : b.right) : port(aX, b.left, b.right)) - bounds.left;
    const y1 = (horizontal ? aY : (aY < bY ? a.bottom : a.top)) - bounds.top;
    const y2 = (horizontal ? port(aY, b.top, b.bottom) : (aY < bY ? b.top : b.bottom)) - bounds.top;
    const x = (x1 + x2) / 2;
    const y = (y1 + y2) / 2;
    const path = horizontal
      ? `M ${x1} ${y1} C ${x} ${y1} ${x} ${y2} ${x2} ${y2}`
      : `M ${x1} ${y1} C ${x1} ${y} ${x2} ${y} ${x2} ${y2}`;

    return [{ path, x, y, label: snapshotLabel(link.label, snapshot), tone: link.tone?.[snapshot] ?? "neutral" }];
  });
  return { width: bounds.width, height: bounds.height, links };
}

function ObjectGraph({ map, snapshot }: { map: LifecycleMap; snapshot: Snapshot }) {
  const boardRef = useRef<HTMLDivElement>(null);
  const arrowId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const [layout, setLayout] = useState<LinkLayout>();

  useLayoutEffect(() => {
    const board = boardRef.current;
    if (!board) return;
    const measure = () => setLayout(plotLinks(board, map, snapshot));
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(board);
    return () => observer.disconnect();
  }, [map, snapshot]);

  const names = new Map(map.objects.map(object => [object.id, object.title]));
  const description = map.relations.map(link =>
    names.get(link.from) + "，" + snapshotLabel(link.label, snapshot) + "，" + names.get(link.to)
  ).join("。");
  return <div ref={boardRef} aria-description={description} className="acl-object-board" role="group" aria-label={`${map.name} · ${map.states[snapshot]}`}>
      {layout && <svg className="acl-object-lines" viewBox={`0 0 ${layout.width} ${layout.height}`} aria-hidden="true">
        <defs>
          {tones.map(tone => <marker key={tone} id={`${arrowId}-${tone}`} markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto" markerUnits="userSpaceOnUse">
            <path d="M 1 1 L 7 4 L 1 7 Z" className="acl-object-line-head" data-tone={tone} />
          </marker>)}
        </defs>
        {layout.links.map(({ path, tone }, index) => <path key={index} d={path} className="acl-object-line" data-tone={tone}
          markerEnd={tone === "inactive" ? undefined : `url(#${arrowId}-${tone})`} />)}
        {layout.links.map(({ x, y, label, tone }, index) => <text key={index} x={x} y={y} className="acl-object-line-label" data-tone={tone}>
          {label}
        </text>)}
      </svg>}
      {map.objects.map(object => <div
        key={object.id}
        data-object-id={object.id}
        data-tone={object.tone?.[snapshot] ?? "neutral"}
        className="acl-runtime-object"
        style={{ "--object-col": object.column, "--object-row": object.row, "--object-span": object.span ?? 1 } as CSSProperties}
      >
        <div className="acl-object-role">
          {object.id === map.intervention.object && <span className="acl-map-pin"><Wrench size={12} aria-hidden="true" />工作点</span>}
          {object.id === map.outcomeObject && <span className="acl-map-pin acl-map-result"><CircleDot size={12} aria-hidden="true" />观察点</span>}
          <span className="acl-runtime-kind">{object.kind}</span>
        </div>
        <strong>{object.title}</strong>
        <div className="acl-runtime-detail">
          {typeof object.detail === "string" ? <span>{object.detail}</span> : object.detail.map((detail, index) =>
            <span key={index} data-visible={snapshot === index} aria-hidden={snapshot !== index}>{detail}</span>)}
        </div>
      </div>)}
    </div>;
}

function LifecycleComparison({ map, snapshot, setSnapshot }: {
  map: LifecycleMap; snapshot: Snapshot; setSnapshot: (value: Snapshot) => void;
}) {

  return <div className="acl-object-comparison">
    <div className="acl-object-comparison-header">
      <div><span className="acl-case-name">{map.name}</span><h4>{map.question}</h4></div>
      <div className="acl-reading-switches" role="group" aria-label="对照运行状态">
        {map.states.map((state, index) => <button key={state} type="button" aria-pressed={snapshot === index}
          onClick={() => setSnapshot(index === 0 ? 0 : 1)}>{snapshot === index && <Check size={14} aria-hidden="true" />}{state}</button>)}
      </div>
    </div>
    <p className="acl-object-intervention"><Wrench size={16} aria-hidden="true" /><strong>这项工作</strong><span>{map.intervention.action}</span></p>
    <ObjectGraph map={map} snapshot={snapshot} />
    <div className="acl-object-outcome" aria-live="polite">
      {map.measurement && <div className="acl-object-measurement">
        <span>{map.measurement.label}</span>
        {map.measurement.paired ? <div className="acl-measured-pair">
          {map.measurement.value.map((value, index) => <div key={value} data-current={index === snapshot}>
            <small>{map.states[index]}</small><strong>{value}</strong>
          </div>)}
        </div> : <strong>{map.measurement.value[snapshot]}</strong>}
        <small>{map.measurement.condition}</small>
      </div>}
      <div className="acl-object-effect"><strong><ScanLine size={14} aria-hidden="true" />{map.states[snapshot]} · 结果</strong><p>{map.effect[snapshot]}</p></div>
    </div>

    <p className="acl-figure-boundary"><strong>证据边界</strong><span>{map.boundary}</span></p>
  </div>;
}

function RelatedWorks({ items, select }: {
  items: { cardId: string; name: string }[];
  select: (id: string) => void;
}) {
  const group = useRef<HTMLDivElement>(null);
  const [order, setOrder] = useState<string[]>([]);
  useLayoutEffect(() => {
    const container = group.current;
    if (!container) return;
    const buttons = [...container.querySelectorAll("button")];
    const pack = () => {
      const width = container.getBoundingClientRect().width;
      const gap = parseFloat(getComputedStyle(container).columnGap);
      const pending = buttons.map(button => ({
        id: button.value, width: button.getBoundingClientRect().width, index: Number(button.dataset.index),
      })).sort((a, b) => b.width - a.width || a.index - b.index);
      const rows: { ids: string[]; used: number }[] = [];
      for (const item of pending) {
        const row = rows.find(row => row.used + gap + item.width <= width);
        if (row) {
          row.ids.push(item.id);
          row.used += gap + item.width;
        } else {
          rows.push({ ids: [item.id], used: item.width });
        }
      }
      const next = rows.flatMap(row => row.ids);
      setOrder(previous => next.length === previous.length && next.every((id, i) => id === previous[i]) ? previous : next);
    };
    pack();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(pack);
    observer.observe(container);
    buttons.forEach(button => observer.observe(button));
    return () => observer.disconnect();
  }, [items]);

  const ranked = items.map((item, index) => ({ ...item, index, rank: order.indexOf(item.cardId) }));
  return <div className="acl-related" ref={group}><span>也涉及这条关系</span>
    {ranked.sort((a, b) => a.rank - b.rank).map(item =>
      <button key={item.cardId} value={item.cardId} data-index={item.index} type="button"
        onClick={() => select(item.cardId)}>{item.name}<ChevronRight size={13} aria-hidden="true" /></button>
    )}
  </div>;
}

export default function AclGraphLifecycleMap({ model, cards, openCard, heading }: {
  model: ReadingModel;
  heading: ReactNode;
  cards: readonly AclGraphCard[];
  openCard: (card: AclGraphCard, context?: EvidenceContext) => void;
}) {
  const { objects: systemObjects, relations: systemRelations, placements: systemEvidence, research: researchPaths, works: lifecycleMaps } = model;
  const objectIds = Object.keys(systemObjects);
  const relationIds = Object.keys(systemRelations);
  const [edge, setEdge] = useState(systemEvidence[model.defaultSource]?.primary ?? relationIds[0]);
  const [object, setObject] = useState<string>();
  const [source, setSource] = useState(model.defaultSource);
  const [view, setView] = useState<"system" | "work">("system");
  const [path, setPath] = useState<ResearchThread>();
  const [snapshots, setSnapshots] = useState<Record<string, Snapshot>>({});
  const titleRef = useRef<HTMLHeadingElement>(null);
  const linkedPath = researchPaths.find(item => item.annotations[edge]);
  function locate(next: ResearchThread, selectedEdge: string, material?: string) {
    setView("system");
    setObject(undefined);
    setPath(next);
    setEdge(selectedEdge);
    if (material) setSource(material);
    titleRef.current?.focus({ preventScroll: true });
    titleRef.current?.scrollIntoView({ block: "start" });
  }
  const relation = systemRelations[edge];
  const catalog = cards.filter(card => systemEvidence[card.id]).map(card => {
    const detail = lifecycleMaps.find(map => map.cardId === card.id);
    const name = detail?.name ?? (card.kind === "pr" ? card.repository.split("/").at(-1) + " #" + card.number : card.title);
    return { cardId: card.id, name, card, detail };
  });
  const related = catalog.filter(map => systemEvidence[map.cardId].notes[edge]);
  const current = related.find(map => map.cardId === source) ?? related[0];
  const placement = current && systemEvidence[current.cardId];
  const card = current?.card;
  const adjacent = (id: string, node: string) => systemRelations[id].from === node || systemRelations[id].to === node;
  const note = placement?.notes[edge];
  const paths = path ? relationIds.filter(id => path.annotations[id]) : object ? relationIds.filter(id => adjacent(id, object)) : relationIds.filter(id => placement?.notes[id]);
  const objectMaterials = object ? catalog.filter(item => paths.some(id => systemEvidence[item.cardId].notes[id])) : [];
  const selectMaterial = (id: string) => {
    setPath(undefined);
    setSource(id);
    setObject(undefined);
    setEdge(systemEvidence[id].primary);
  };
  const selectObject = (id: string) => {
    const attached = relationIds.filter(key => adjacent(key, id));
    setPath(undefined);
    setObject(id);
    setEdge(attached.includes(edge) ? edge : attached.find(key => placement?.notes[key]) ?? attached[0]);
  };

  return <>
    {heading && <header className="acl-reading-heading">{heading}</header>}
    <figure className="acl-reading-figure acl-lifecycle-object-figure acl-system" aria-labelledby={`acl-existing-${model.id}`}>
    <figcaption className="acl-system-caption">
      <div><h3 className="acl-section-heading" ref={titleRef} id={`acl-existing-${model.id}`} tabIndex={-1}>现有工作改了哪些环节？</h3>
        <p>机制示意（非同条件实验快照）</p><p>{view === "system" ? "点选对象或连线查看材料，来源只支撑标注的局部机制。" : "各材料保留各自平台与条件；状态切换用于讲解机制。"}</p></div>
      <label className="acl-material-picker">按材料定位
        <select value={current?.cardId ?? ""} onChange={event => selectMaterial(event.target.value)}>
          {!current && <option value="">此关系暂无直接材料</option>}
          {["paper", "pr"].map(kind => <optgroup key={kind} label={kind === "paper" ? "论文" : "工程 PR"}>
            {catalog.filter(item => item.cardId.startsWith(kind + "-")).map(item => <option value={item.cardId} key={item.cardId}>{item.name}</option>)}
          </optgroup>)}
        </select><ChevronDown size={16} aria-hidden="true" />
      </label>
    </figcaption>
    <div className="acl-map-switch acl-reading-switches" role="group" aria-label="机制图视图">
      <button type="button" aria-pressed={view === "system"} onClick={() => setView("system")}><Network size={15} />系统机制图</button>
      <button type="button" disabled={!current?.detail} aria-pressed={view === "work"} onClick={() => setView("work")}><Layers size={15} />单项工作对照</button>
    </div>
    {view === "work" && current?.detail ? <LifecycleComparison key={current.cardId} map={current.detail}
      snapshot={snapshots[current.cardId] ?? 0}
      setSnapshot={value => setSnapshots(previous => ({ ...previous, [current.cardId]: value }))} /> : <>
    {path && <div className="acl-path-caption"><strong>研究机会</strong><span>{path.label}</span>
      <button type="button" onClick={() => setPath(undefined)}>退出定位</button></div>}
    <div className="acl-system-board" role="group" data-rows={Math.max(...objectIds.map(id => systemObjects[id].y))} aria-label={model.id === "p5" ? "实例生命周期对象与关系" : model.title}>
      {objectIds.map(id => {
        const node = systemObjects[id];
        const Icon = glyphs[id as keyof typeof glyphs] ?? Network;
        const incoming = path && paths.find(key => systemRelations[key].to === id);
        return <button type="button" key={id} className="acl-system-node" data-node={id}
          data-traced={paths.some(key => adjacent(key, id))} data-endpoint={relation.from === id || relation.to === id} aria-label={node.title} aria-pressed={object === id}
          onClick={() => selectObject(id)} style={{gridColumn: node.x, gridRow: node.y}}>
          <Icon size={17} aria-hidden="true" /><strong className="acl-node-name">{node.title}</strong>
          <strong className="acl-node-compact">{id === "context" ? "进程状态" : id === "close" ? "关闭入口" : node.title}</strong>
          <small>{node.detail}</small>
          {incoming && <span className="acl-path-note">{systemRelations[incoming].verb} · {path?.annotations[incoming]}</span>}
        </button>;
      })}
      {relationIds.map(id => {
        const link = systemRelations[id];
        const a = systemObjects[link.from], b = systemObjects[link.to];
        const vertical = a.x === b.x;
        const Arrow = vertical ? (a.y < b.y ? ArrowDown : ArrowUp) : (a.x < b.x ? ArrowRight : ArrowLeft);
        return <button type="button" key={id} data-relation={id} className="acl-system-edge" data-linked={paths.includes(id)}
          data-vertical={vertical} aria-pressed={id === edge} aria-label={[a.title, link.verb, b.title, path?.annotations[id]].filter(Boolean).join(" · ")}
          onClick={() => {setEdge(id); setObject(undefined); if (!path?.annotations[id]) setPath(undefined);}}
          style={{gridColumn: (a.x + b.x) / 2, gridRow: (a.y + b.y) / 2}}>
          <span>{link.verb}</span><Arrow size={17} aria-hidden="true" />
        </button>;
      })}
    </div>
    {object && <div className="acl-object-index">
      <div><strong>{systemObjects[object].title}</strong><span>{systemObjects[object].detail}</span></div>
      <div role="group" aria-label="与此对象关联的材料">{objectMaterials.map(item => <button key={item.cardId} type="button"
        aria-pressed={item.cardId === current?.cardId} onClick={() => {
          const entry = systemEvidence[item.cardId];
          setEdge(entry.notes[edge] ? edge : paths.includes(entry.primary) ? entry.primary : paths.find(id => entry.notes[id])!);
          setSource(item.cardId);
        }}>{item.name}</button>)}</div>
    </div>}
    </>}
    <section className="acl-relation-story" aria-label="当前关系的问题背景、现有工作、适用边界与研究机会">
      <header><GitBranch size={17} aria-hidden="true" /><strong>{systemObjects[relation.from].title}</strong>
        <span>{relation.verb} →</span><strong>{systemObjects[relation.to].title}</strong></header>
      <div className="acl-story-columns" aria-live="polite">
        <section className="acl-story-background">
          <h4>问题背景</h4>
          <p className="acl-background-lead">{relation.background.lead}</p>
          <p>{relation.background.detail}</p>
        </section>
        <section className="acl-progress-column">
          {current && note && <>
            <h4 className="acl-progress-title">现有工作<span>{placement.kind}</span></h4>
            <strong className="acl-story-source">{current.name}</strong>
            <p>{note.finding}</p><small>材料整体摘要；只定位当前关系，不表示完整系统已验证。</small>
            <ul>{card?.evidenceRefs.filter(ref => note.evidenceRefIds.includes(ref.refId)).map(ref => <li key={ref.refId}><a href={ref.sourceUrl ?? card.url} target="_blank" rel="noopener noreferrer">{ref.section}</a> · {ref.quoteExcerpt}</li>)}</ul>
          </>}
          <div className="acl-relation-limit"><h4>{note ? "适用边界" : "证据缺口"}</h4>
            <p>{note?.limit ?? (edge === "drain" ? "排空是通用正确性约束；本题暂无直接证据，不独立列为研究机会。" : "此处只表示机制约束，本题暂无直接材料；不能据此判断领域尚未解决。")}</p>
          </div>
          {current && card && <button type="button" className="acl-work-source" aria-haspopup="dialog"
            aria-label={`打开 ${current.name} 工作详情`} onClick={event => {
              event.currentTarget.focus({ preventScroll: true });
              openCard(card, { label: systemObjects[relation.from].title + " → " + systemObjects[relation.to].title,
                claim: note?.finding ?? card.summaryLine });
            }}>工作详情 <ChevronRight size={15} aria-hidden="true" /></button>}
          {related.length > 1 && <RelatedWorks items={related.filter(item => item !== current)} select={setSource} />}
        </section>
        {relation.future && <section className="acl-story-future"><h4>编辑综合 · 待验证</h4><p>{relation.future}</p>
          {linkedPath && <button type="button" className="acl-locate-path" onClick={() => locate(linkedPath, edge)}>在系统图中定位</button>}
          {relation.experiment && <details key={edge}><summary>验证条件</summary><p>{relation.experiment}</p></details>}
        </section>}
      </div>
    </section>
  </figure>
  <section className="acl-reading-section acl-research-discussion" aria-labelledby={`acl-research-discussion-${model.id}`}>
    <h3 id={`acl-research-discussion-${model.id}`} className="acl-section-heading">研究机会 · {researchPaths.length}</h3>
    {!researchPaths.length && <p>{model.assessment?.reason ?? "暂无明确研究候选。"}</p>}
    <div className="acl-discussion-grid">
      {researchPaths.map(opportunity => <article key={opportunity.entry}>
        <h4>{opportunity.question}</h4>
        <ul className="acl-reading-points">{opportunity.evidence.map(point => <li key={point}>{point}</li>)}</ul>
        <p className="acl-discussion-inference">{opportunity.inference}</p>
        <p>来源：{opportunity.sourceIds.map(id => cards.find(card => card.id === id)?.title).join("；")}。证据：{opportunity.evidenceRefIds.join("、")}</p>
        <button type="button" className="acl-locate-path"
          aria-label={`在机制图中定位：${opportunity.question}`}
          onClick={() => locate(opportunity, opportunity.entry, opportunity.sourceIds[0])}>
          <Network size={15} aria-hidden="true" />在机制图中定位
        </button>
      </article>)}
    </div>
  </section>
  </>;
}
