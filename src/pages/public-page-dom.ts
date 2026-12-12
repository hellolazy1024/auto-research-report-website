/** Shared by the reader and the offline Chromium snapshot publisher. */
export type PageBlock = {
  text: string;
  context: string;
  media?: string;
  imageUrl?: string;
  fingerprint?: string;
};
export type PageDocument = { page: string; route: string; title: string; blocks: PageBlock[] };
export type RenderedBlock = {
  element: Element;
  nodes: Text[];
  text: string;
  context: string;
  graphic?: Element;
};

export function publicPageRoute(hash: string) {
  const [path, search] = hash.replace(/^#/, "").split("?");
  if (
    !/^\/(?:$|contributors$|reports(?:\/(?:latest|\d{4}-\d{2}-\d{2}))?$|(?:topics|group-mods)(?:\/[a-z0-9-]+)?$)/.test(
      path,
    )
  )
    return null;
  const input = new URLSearchParams(search);
  if (input.get("view") === "analysis-source") return null;
  const query = new URLSearchParams();
  for (const name of [
    "view",
    "version",
    "card",
    "problem",
    "edition",
    "tab",
    "snapshot",
    "relation",
    "question",
  ]) {
    const value = input.get(name);
    if (value && (name !== "problem" || input.has("card") || ["/topics/pipeline-reordering", "/topics/aclgraph"].includes(path))) query.set(name, value);
  }
  if (path === "/topics/aclgraph" && input.get("panel") === "materials") {
    for (const name of ["panel", "q", "kind"]) {
      const value = input.get(name);
      if (value) query.set(name, value);
    }
  }
  if (
    path === "/topics/speculative-decoding" &&
    !query.has("edition") &&
    (input.has("read") || input.get("part")?.startsWith("survey-"))
  )
    query.set("edition", "2026-11-18");
  return path + (query.size ? "?" + query : "");
}

const skip =
  "script,style,template,textarea,input,select,[contenteditable]:not([contenteditable=false]),[data-page-feedback],[data-selection-ignore=true],.public-selection-rail,.site-chat,[role=status],[role=alert],button:not(.acl-summary-card),nav";
const semantic =
  "h1,h2,h3,h4,h5,h6,p,th,td,li,dt,dd,figcaption,summary,blockquote,pre,caption,label,article,section,div";
export function usesReportSelection(range: Range, root: Element) {
  const parent = (node: Node) =>
    node.nodeType === Node.ELEMENT_NODE ? (node as Element) : node.parentElement;
  const first = parent(range.startContainer)?.closest("[data-report-pointer]");
  const last = parent(range.endContainer)?.closest("[data-report-pointer]");
  return Boolean(
    first &&
      last &&
      (first === last ||
        !Array.from(
          root.querySelectorAll(
            "[data-selection-barrier],td:not([data-report-pointer]),dd:not([data-report-pointer]),figcaption:not([data-report-pointer])",
          ),
        ).some((el) => !el.closest("[data-report-pointer]") && range.intersectsNode(el))),
  );
}

export function feedbackGraphicAt(target: Element, event: Event): Element | null {
  const direct = target.closest("img,svg,canvas");
  if (direct) {
    const rect = direct.getBoundingClientRect();
    return rect.width >= 28 && rect.height >= 24 && !direct.closest('[aria-hidden="true"]') ? direct : null;
  }
  if (!(event instanceof MouseEvent)) return null;
  // Read-only charts can deliberately send pointer events to a containing layer.
  const container = target.closest("figure") ?? target.parentElement ?? target;
  for (const image of container.querySelectorAll("img,svg[role=img],canvas")) {
    const box = image.getBoundingClientRect();
    if (
      box.width >= 28 &&
      box.height >= 24 &&
      event.clientX >= box.left &&
      event.clientX <= box.right &&
      event.clientY >= box.top &&
      event.clientY <= box.bottom
    )
      return image;
  }
  return null;
}

export function publicPageRoot(): Element | null {
  const root = document.getElementById("main-content");
  return root?.querySelector("dialog[open], [role=dialog][aria-modal=true]") ?? root;
}
export function pageBlocks(root: Element): RenderedBlock[] {
  const blocks: RenderedBlock[] = [];
  let heading = "";
  function visit(el: Element) {
    if (el.matches(skip)) return;
    if (/^H[1-4]$/.test(el.tagName)) heading = (el.textContent ?? "").trim();
    if (el.matches("img,svg,canvas")) {
      const box = el.getBoundingClientRect();
      if (el.matches("img") || el.getAttribute("role") === "img" || (box.width >= 90 && box.height >= 40)) {
        const label =
          el.getAttribute("alt") ||
          el.getAttribute("aria-label") ||
          el.querySelector("title")?.textContent ||
          el.closest("figure")?.querySelector("figcaption")?.textContent ||
          heading ||
          "页面插图";
        // Decorative icons are excluded from the text projection as well.
        if (box.width >= 28 && box.height >= 24 && !el.closest("[aria-hidden=true]"))
          blocks.push({
            element: el,
            graphic: el,
            nodes: [],
            text: label.trim() || "页面插图",
            context: heading,
          });
      }
      if (el instanceof SVGElement && blocks.at(-1)?.graphic === el) {
        for (const label of el.querySelectorAll("text")) {
          const walker = document.createTreeWalker(label, NodeFilter.SHOW_TEXT),
            nodes: Text[] = [];
          while (walker.nextNode()) nodes.push(walker.currentNode as Text);
          const text = nodes.map((n) => n.data).join("");
          if (text.trim()) blocks.push({ element: label, nodes, text, context: heading });
        }
      }
      return;
    }
    for (const child of el.childNodes) {
      if (child.nodeType === 1) {
        visit(child as Element);
        continue;
      }
      if (child.nodeType !== 3 || !child.textContent) continue;
      const owner = el.closest(semantic) ?? el;
      const prev = blocks.at(-1);
      if (prev?.element === owner && !prev.graphic) {
        prev.text += child.textContent;
        prev.nodes.push(child as Text);
      } else
        blocks.push({ element: owner, nodes: [child as Text], text: child.textContent, context: heading });
    }
  }
  visit(root);
  return blocks
    .filter((b) => b.text.trim())
    .map((b) => {
      const cell = b.element.closest("td,th") as HTMLTableCellElement | null;
      if (cell) {
        const table = cell.closest("table"),
          row = cell.parentElement;
        const column = table?.querySelector("thead tr:last-child")?.children[cell.cellIndex]?.textContent;
        b.context = [headingForTable(table), row?.firstElementChild?.textContent, column]
          .filter(Boolean)
          .join(" · ");
      }
      return b;
    });
}
function headingForTable(table: HTMLTableElement | null) {
  return table?.caption?.textContent || table?.getAttribute("aria-label") || "表格";
}

export async function byteHash(bytes: ArrayBuffer) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
export async function graphicFingerprint(el: Element): Promise<string | undefined> {
  if (el instanceof HTMLImageElement) {
    const url = new URL(el.currentSrc || el.src, location.href);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return;
    if (url.origin !== location.origin)
      return byteHash(new TextEncoder().encode("external-image:" + url.href).buffer);
    const response = await fetch(url.href, { credentials: "omit" });
    if (!response.ok || !response.headers.get("content-type")?.startsWith("image/")) return;
    return byteHash(await response.arrayBuffer());
  }
  if (el instanceof SVGElement) {
    const clone = el.cloneNode(true) as SVGElement;
    if (clone.hasAttribute("data-feedback-focusable"))
      for (const attr of ["tabindex", "aria-keyshortcuts", "data-feedback-focusable"])
        clone.removeAttribute(attr);
    // React and chart libraries allocate document-local ids independently on every mount.
    const ids = new Map(Array.from(clone.querySelectorAll("[id]"), (n, i) => [n.id, "id" + i]));
    for (const node of [clone, ...clone.querySelectorAll("*")]) {
      for (const attr of Array.from(node.attributes)) {
        if (attr.name === "id") node.setAttribute(attr.name, ids.get(attr.value) || "root");
        else if (attr.name === "aria-labelledby" || attr.name === "aria-describedby")
          node.removeAttribute(attr.name);
        else if (attr.value.includes("#"))
          node.setAttribute(
            attr.name,
            attr.value.replace(/#([\w:.-]+)/g, (s, id) => (ids.has(id) ? "#" + ids.get(id) : s)),
          );
      }
    }
    return byteHash(new TextEncoder().encode(clone.outerHTML).buffer);
  }
  if (el instanceof HTMLCanvasElement) return byteHash(new TextEncoder().encode(el.toDataURL()).buffer);
}

export function matchPageRange(visible: RenderedBlock[], from: number, to: number, snapshot: PageBlock[]) {
  const same = (a: RenderedBlock, b?: PageBlock) =>
    b && a.text === b.text && a.context === b.context && Boolean(a.graphic) === Boolean(b.fingerprint);
  const matches = (start: number) =>
    visible.slice(from, to + 1).every((b, i) => same(b, snapshot[start + i]));
  if (from < 0 || to < from) return -1;
  const candidates = snapshot.flatMap((b, i) => (same(visible[from], b) && matches(i) ? [i] : []));
  if (candidates.length === 1) {
    const target = candidates[0];
    const count = visible.filter(
      (block, index) =>
        same(block, snapshot[target]) &&
        visible
          .slice(from, to + 1)
          .every(
            (_, offset) =>
              visible[index + offset] && same(visible[index + offset], snapshot[target + offset]),
          ),
    ).length;
    if (count === 1) return target;
  }
  if (
    candidates.includes(from) &&
    visible.length === snapshot.length &&
    visible.every((b, i) => same(b, snapshot[i]))
  )
    return from;
  return -1;
}
