import PublicPageNotes, {type PageNotesDocument} from "./PublicPageNotes";
import PublicNotesDrawer from "./PublicNotesDrawer";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useLocation, useParams, useSearchParams } from "react-router-dom";
import { useWorkbenchSession } from "./WorkbenchSession";
import { workbenchLoginEntry } from "./workbench-api";
import {
  encodePublicAnchor,
  resolvePublicSelection,
  sourceIdentity,
  type PublicSelection,
} from "./public-content-source";
import PublicContentSelection from "./PublicContentSelection";
import {
  byteHash,
  graphicFingerprint,
  feedbackGraphicAt,
  matchPageRange,
  pageBlocks,
  publicPageRoot,
  publicPageRoute,
  usesReportSelection,
  type PageDocument,
  type RenderedBlock,
} from "./public-page-dom";
import "./content-feedback.css";
import { publicPinnedBlocks } from "./public-reader-notes";

const base = import.meta.env.BASE_URL + "feedback-pages/";
const workbench = import.meta.env.VITE_WORKBENCH_MODE === "enabled";
const mirrorLogin = workbenchLoginEntry(import.meta.env.VITE_WORKBENCH_ORIGIN);
const digest = /^[a-f0-9]{64}$/;
const pointer = (i: number) => "/blocks/" + i;
const projection = (doc: PageDocument) => new Map(publicPinnedBlocks(doc).map(({ block, index }) => [pointer(index), block.text]));
async function loadDocument(version: string, signal: AbortSignal) {
  if (!digest.test(version)) throw Error("原文版本无效。");
  const r = await fetch(base + "documents/" + version + ".json", { signal });
  if (!r.ok) throw Error("该版本的原文暂不可用。");
  const bytes = await r.arrayBuffer();
  if ((await byteHash(bytes)) !== version) throw Error("该版本的原文核验失败。");
  return JSON.parse(new TextDecoder().decode(bytes)) as PageDocument;
}

export function PinnedPublicPage() {
  const { id } = useParams(),
    [params] = useSearchParams(),
    version = params.get("version") ?? "";
  const [noteSelection,setNoteSelection]=useState<PublicSelection|null>(null);
  const [requestedNotes,setRequestedNotes]=useState<string[]|null>(null);
  const [result, setResult] = useState<{ version: string; doc?: PageDocument }>();
  useEffect(() => {
    const c = new AbortController();
    loadDocument(version, c.signal)
      .then((doc) => {
        if (!c.signal.aborted) setResult({ version, doc });
      })
      .catch(() => {
        if (!c.signal.aborted) setResult({ version });
      });
    return () => c.abort();
  }, [version]);
  const doc = result?.version === version && result.doc?.page === id ? result.doc : undefined;
  const blocks = useMemo(() => (doc ? projection(doc) : new Map<string, string>()), [doc]);
  if (!doc)
    return (
      <p role="status">
        {result?.version === version ? "该版本的页面原文暂不可用。" : "正在读取固定版本原文…"}
      </p>
    );
  return (
    <PublicContentSelection source={{ kind: "page", id: doc.page, version }} blocks={blocks} onAddNote={setNoteSelection} onOpenNotes={setRequestedNotes}>
      <article className="feedback-card page-feedback-source">
        <h1>{doc.title}</h1>
        {publicPinnedBlocks(doc).map(({ block: b, index: i }) => (
          <div key={i}>
            {b.context && b.context !== doc.blocks[i - 1]?.context && <h3>{b.context}</h3>}
            {b.imageUrl && /^https?:\/\//.test(b.imageUrl) && (
              <a href={b.imageUrl} target="_blank" rel="noreferrer">
                外链图片原地址
              </a>
            )}
            {b.media && digest.test(b.media) && (
              <img
                className="feedback-figure"
                alt={b.text}
                src={base + "media/" + b.media + ".png"}
                loading="lazy"
              />
            )}
            <p data-report-pointer={pointer(i)}>{b.text}</p>
          </div>
        ))}
      </article>
      <PublicNotesDrawer source={{kind:"page",id:doc.page,version}} selection={noteSelection} onSelectionHandled={()=>setNoteSelection(null)} requestedNotes={requestedNotes} onRequestedNotesHandled={()=>setRequestedNotes(null)} />
    </PublicContentSelection>
  );
}

function boundary(blocks: RenderedBlock[], node: Node, offset: number, end: boolean) {
  let textNode = node,
    units = offset;
  if (node.nodeType !== Node.TEXT_NODE) {
    const child = node.childNodes[end ? offset - 1 : offset];
    if (!child) return;
    const within = blocks.flatMap((b) => b.nodes).filter((n) => child.contains(n));
    const n = end ? within.at(-1) : within[0];
    if (!n) return;
    textNode = n;
    units = end ? n.length : 0;
  }
  const index = blocks.findIndex((b) => b.nodes.includes(textNode as Text));
  if (index < 0) return;
  const nodes = blocks[index].nodes;
  const prefix =
    nodes
      .slice(0, nodes.indexOf(textNode as Text))
      .map((n) => n.data)
      .join("") + (textNode.textContent ?? "").slice(0, units);
  return { index, offset: Array.from(prefix).length };
}

const emptySource = {kind: "page" as const, id: "pending", version: "0".repeat(64)};
const emptyBlocks = new Map<string, string>();
type Candidate = { selection: PublicSelection; blocks: Map<string, string>; container: HTMLElement; context: string; media?: string; imageUrl?: string };
export function PageContentFeedback() {
  const location = useLocation();
  const route = publicPageRoute(location.pathname + location.search);
  const state = useWorkbenchSession();
  const owner = state?.session?.member.user_id;
  const cancelCapture = useRef(() => {});
  const [notePage,setNotePage]=useState<(PageNotesDocument & {route:string;owner?:string})>();
  const [noteSelection,setNoteSelection]=useState<PublicSelection|null>(null);
  const [candidate, setCandidate] = useState<Candidate>();
  const [notice, setNotice] = useState("");
  const [host, setHost] = useState<Element>();
  const [pageChoice, setPageChoice] = useState<Candidate>();
  useEffect(() => {
    setCandidate(undefined);
    setNotePage(undefined); setNoteSelection(null);
    setNotice("");
    setHost(undefined);
    setPageChoice(undefined);
    if (!route || (!workbench && !mirrorLogin && import.meta.env.VITE_PUBLIC_SELECTION_PREVIEW !== "true"))
      return;
    const controller = new AbortController();
    document.documentElement.setAttribute("data-page-feedback-enabled", "");
    let generation = 0,
      timer = 0,
      draggedButton: Element | null = null;
    let activeRange = "";
    let completedRange = "";
    cancelCapture.current = () => { ++generation; window.clearTimeout(timer); activeRange = ""; completedRange = ""; };
    let pending: Promise<{ version: string; doc: PageDocument }> | undefined;
    let pendingRoute = "";
    function published(root: Element) {
      const daily = root.querySelector<HTMLElement>("[data-feedback-day][data-feedback-version]")?.dataset;
      const key = daily ? "/reports/" + daily.feedbackDay + "?version=" + daily.feedbackVersion : route!;
      if (key !== pendingRoute) {
        pending = undefined;
        pendingRoute = key;
      }
      return (pending ??= (async () => {
        const r = await fetch(base + "index.json", { signal: controller.signal, cache: "no-cache" });
        if (!r.ok) throw Error("反馈原文目录暂不可用，请稍后重试。");
        const index = (await r.json()) as Record<string, string>;
        if (!Object.hasOwn(index, key)) throw Error("此页面状态尚无可核验的公开版本。");
        const version = index[key];
        return { version, doc: await loadDocument(version, controller.signal) };
      })().catch((e) => {
        pending = undefined;
        throw e;
      }));
    }
    // Reuse the adapter's verified publication; restore topic notes without requiring a new selection.
    const preload=requestAnimationFrame(()=>{
      const root=publicPageRoot();
      if(workbench && route?.startsWith("/topics/") && root instanceof HTMLElement && !root.querySelector("[data-report-pointer]")){
        void published(root).then(({doc,version})=>{
          if(!controller.signal.aborted) {
            setNotePage({source:{kind:"page",id:doc.page,version},doc,container:root,route,owner});
            setHost(root.matches("dialog,[role=dialog]") ? root : document.body);
          }
        }).catch(()=>{/* Capture keeps the existing, actionable publication error message. */});
      }
    });
    async function capture(graphic?: Element) {
      const root = publicPageRoot(),
        s = window.getSelection();
      if (!root || (!graphic && (!s?.rangeCount || s.isCollapsed))) return;
      const range = !graphic && s?.rangeCount ? s.getRangeAt(0) : undefined;
      if (range && (!root.contains(range.startContainer) || !root.contains(range.endContainer))) return;
      const el = (n: Node) => (n.nodeType === 1 ? (n as Element) : n.parentElement);
      if (
        range &&
        (el(range.startContainer)?.closest("[data-page-feedback],[data-selection-ignore=true],input,textarea,[contenteditable=true]") ||
          el(range.endContainer)?.closest("[data-page-feedback],[data-selection-ignore=true]"))
      )
        return;
      if (range && usesReportSelection(range, root)) {
        ++generation;
        setCandidate(undefined);
        setNotice("");
        return;
      }
      const serial = ++generation;
      const rendered = pageBlocks(root);
      const imageIndex = graphic ? rendered.findIndex((b) => b.graphic === graphic) : -1;
      const first = range
        ? boundary(rendered, range.startContainer, range.startOffset, false)
        : { index: imageIndex, offset: 0 };
      const last = range
        ? boundary(rendered, range.endContainer, range.endOffset, true)
        : { index: imageIndex, offset: Array.from(rendered[imageIndex]?.text ?? "").length };
      if (!first || !last || first.index < 0 || last.index < first.index) return;
      const rangeId = [
        first.index,
        first.offset,
        last.index,
        last.offset,
        rendered[first.index].text,
        rendered[last.index].text,
      ].join("|");
      if (!graphic && completedRange === rangeId) return;
      completedRange = "";
      if (activeRange !== rangeId) {
        activeRange = rangeId;
        setCandidate(undefined);
        setNotice("");
        setPageChoice(undefined);
      }
      setHost(root.matches("dialog,[role=dialog]") ? root : document.body);
      let fallback: Candidate | undefined;
      try {
        const { version, doc } = await published(root);
        if (controller.signal.aborted || generation !== serial) return;
        const source = { kind: "page" as const, id: doc.page, version };
        const blocks = projection(doc);
        if(workbench && route?.startsWith("/topics/") && root instanceof HTMLElement)
          setNotePage({source,doc,container:root,route,owner});
        const heading = doc.blocks.findIndex((b) => b.text.trim() === doc.title);
        if (heading >= 0) {
          const title = doc.blocks[heading].text;
          const target = {
            dailyReportId: sourceIdentity(source),
            anchor: encodePublicAnchor(pointer(heading), 0, Array.from(title).length),
          };
          fallback = {
            selection: resolvePublicSelection(source, blocks, target, title),
            blocks, container: root as HTMLElement,
            context: "整页反馈 · " + doc.title,
          };
        }
        if (rendered.slice(first.index, last.index + 1).some((b) => b.element.checkVisibility?.() === false))
          throw Error("选区中有隐藏段落，请展开后重新选取。");
        const start = matchPageRange(rendered, first.index, last.index, doc.blocks);
        if (start < 0) throw Error("当前选区与已发布原文不一致，请刷新或缩短选区后重试。");
        const end = start + last.index - first.index,
          block = doc.blocks[start];
        for (let i = first.index; i <= last.index; i++) {
          const figure = rendered[i].graphic,
            publishedBlock = doc.blocks[start + i - first.index];
          if (
            figure &&
            ((!publishedBlock.media && !publishedBlock.imageUrl) ||
              (await graphicFingerprint(figure)) !== publishedBlock.fingerprint)
          )
            throw Error("图片当前状态与已归档的版本不同。");
        }
        const anchor = encodePublicAnchor(pointer(start), first.offset, last.offset, pointer(end));
        const selection = resolvePublicSelection(source, blocks, {
          dailyReportId: sourceIdentity(source),
          anchor,
        });
        if (controller.signal.aborted || generation !== serial) return;
        setPageChoice(undefined);
        setNotice("");
        completedRange = rangeId;
        setCandidate({
          selection, blocks, container: root as HTMLElement,
          context: block.context,
          media: graphic ? block.media : undefined,
          imageUrl: graphic ? block.imageUrl : undefined,
        });
      } catch (e) {
        if (!controller.signal.aborted && generation === serial) {
          setCandidate(undefined);
          setPageChoice(fallback);
          setNotice(e instanceof Error ? e.message : "原文暂不可用。");
        }
      }
    }
    function finish(event: Event) {
      const target = event.target instanceof Element ? event.target : null;
      if (!target || target.closest("[data-page-feedback],[data-selection-ignore=true],.public-selection-rail,input,textarea,select"))
        return;
      const root = publicPageRoot();
      if (!root?.contains(target)) return;
      window.clearTimeout(timer);
      const s = window.getSelection(),
        range = s?.rangeCount ? s.getRangeAt(0) : undefined;
      const image = feedbackGraphicAt(target, event);
      if (s && !s.isCollapsed && range && root.contains(range.commonAncestorContainer)) {
        const card = target.closest("button.acl-summary-card");
        if (card && card.contains(range.commonAncestorContainer)) draggedButton = card;
        if (!s.toString().trim() && image) void capture(image);
        else void capture();
        return;
      }
      if (
        image &&
        !target.closest("button,a,[role=button],nav") &&
        pointerStart && event instanceof MouseEvent &&
        Math.hypot(event.clientX - pointerStart.x, event.clientY - pointerStart.y) < 6 &&
        pageBlocks(root).some((b) => b.graphic === image)
      ) {
        void capture(image);
        return;
      }
      ++generation;
    }
    function click(e: MouseEvent) {
      if (draggedButton && e.target instanceof Node && draggedButton.contains(e.target)) {
        e.stopPropagation();
        e.preventDefault();
      }
      draggedButton = null;
    }
    let pointerStart: {x: number; y: number} | undefined;
    function down(event: Event) {
      draggedButton = null;
      pointerStart = event instanceof MouseEvent ? {x: event.clientX, y: event.clientY} : undefined;
      if (event.target instanceof Element && !event.target.closest("[data-selection-ignore=true]")) ++generation;
    }
    function focusImages() {
      const root = publicPageRoot();
      if (!root) return;
      for (const image of root.querySelectorAll("img, svg[role=img], figure svg, canvas")) {
        if (
          image.closest("button,a,[data-page-feedback],[data-selection-ignore=true],[aria-hidden=true]") ||
          image.hasAttribute("tabindex")
        )
          continue;
        image.setAttribute("tabindex", "0");
        image.setAttribute("aria-keyshortcuts", "Enter");
        image.setAttribute("data-feedback-focusable", "");
      }
    }
    focusImages();
    const main = document.getElementById("main-content");
    const observer = new MutationObserver(focusImages);
    if (main) observer.observe(main, { childList: true, subtree: true });
    function change() {
      window.clearTimeout(timer);
      if (document.activeElement?.closest("[data-page-feedback],[data-selection-ignore=true],input,textarea,select")) return;
      if (!window.getSelection()?.isCollapsed) timer = window.setTimeout(() => void capture(), 150);
    }
    function keyboard(e: KeyboardEvent) {
      const image = e.target instanceof Element ? e.target.closest("[data-feedback-focusable]") : null;
      if (image && image === e.target && e.key === "Enter") {
        e.preventDefault();
        void capture(image);
        return;
      }
    }
    document.addEventListener("pointerdown", down, true);
    document.addEventListener("pointerup", finish);
    document.addEventListener("selectionchange", change);
    document.addEventListener("click", click, true);
    document.addEventListener("keydown", keyboard, true);
    const unregister = state?.onClearMemory?.(() => {
      ++generation;
      setCandidate(undefined);
      setNoteSelection(null);
      setPageChoice(undefined);
      setNotice("");
    });
    return () => {
      cancelAnimationFrame(preload);
      observer.disconnect();
      main?.querySelectorAll("[data-feedback-focusable]").forEach((el) => {
        el.removeAttribute("tabindex");
        el.removeAttribute("aria-keyshortcuts");
        el.removeAttribute("data-feedback-focusable");
      });
      unregister?.();
      document.documentElement.removeAttribute("data-page-feedback-enabled");
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("pointerdown", down, true);
      document.removeEventListener("pointerup", finish);
      document.removeEventListener("selectionchange", change);
      document.removeEventListener("click", click, true);
      document.removeEventListener("keydown", keyboard, true);
    };
  }, [route, owner, location.key, state?.onClearMemory]);
  const notes=notePage?.route===route && notePage.owner===owner ? <PublicPageNotes key={route} document={notePage} selection={noteSelection} onSelectionHandled={()=>setNoteSelection(null)}/> : null;
  if (!host) return notes;
  const selected = candidate ?? pageChoice;
  const container = selected?.container ?? publicPageRoot();
  if (!(container instanceof HTMLElement)) return notes;
  return <>{notes}{createPortal(<PublicContentSelection
    onAddNote={workbench && route?.startsWith("/topics/") && candidate && !candidate.media && !candidate.imageUrl && !container.querySelector('[data-report-pointer]') ? setNoteSelection : undefined}
    source={selected?.selection.source ?? (notePage?.route===route && notePage.owner===owner ? notePage.source : emptySource)}
    blocks={selected?.blocks ?? emptyBlocks}
    external={{container, selection: candidate?.selection ?? null, message: notice,
      context: candidate?.context, media: candidate?.media, imageUrl: candidate?.imageUrl,
      allowAI: Boolean(route?.startsWith("/topics/") && !candidate?.media && !candidate?.imageUrl),
      onMessage: setNotice,
      onDismiss: () => { cancelCapture.current(); setCandidate(undefined); setNotice(""); setPageChoice(undefined); },
      additionalActions: !candidate && pageChoice ? <button type="button" onClick={() => {
        setCandidate(pageChoice); setPageChoice(undefined); setNotice("");
      }}>改为反馈整页（引用页面标题）</button> : undefined,
    }}
  >{null}</PublicContentSelection>, host)}</>;
}
