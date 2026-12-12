import { validId } from "./workbench-api";
import type { ReportPanelTab } from "./workbench-agent-contracts";
export const adminLocation = "/research/admin";
export const archivesLocation = "/research/archives";
export const loginLocation = "/login";
export const registerLocation = "/register";
export type ResearchContext = { path: string; scrollY: number };
export type AgentReportTab = ReportPanelTab;
const agentReportTabs = new Set<string>(["original", "outline", "notes"]);

/** Accept tree_builder's kb:<digest> IDs, section anchors and bounded JSON Pointers. */
export function validSectionParam(value: string): boolean {
  return value.length >= 1 && value.length <= 128 && !/[^A-Za-z0-9._:/~-]/.test(value) && !value.includes("..");
}

export function researchPath(search = "") {
  const params = new URLSearchParams(search), studies = params.getAll("study"), conversations = params.getAll("conversation"), jobs = params.getAll("job");
  const projects = params.getAll("project"), sessions = params.getAll("session"), tabs = params.getAll("tab"), sections = params.getAll("section");
  const views = params.getAll("view"), overview = views.length === 1 && views[0] === "reports";
  if ([studies, conversations, jobs, projects, sessions, tabs, sections, views].some(values => values.length > 1)
    || (studies.length > 0 && conversations.length > 0)
    || ((studies.length > 0 || conversations.length > 0) && (projects.length > 0 || sessions.length > 0))
    || [...studies, ...conversations, ...jobs, ...projects, ...sessions].some(id => !validId(id))
    || views.some(view => view !== "reports") || tabs.some(tab => !agentReportTabs.has(tab)) || sections.some(section => !validSectionParam(section))
    || (jobs.length > 0 && !studies.length && !conversations.length && !projects.length && !sessions.length && !overview)
    || ((tabs.length > 0 || sections.length > 0) && !jobs.length)) return "/research";
  const next = new URLSearchParams();
  if (studies[0]) next.set("study", studies[0]);
  if (conversations[0]) next.set("conversation", conversations[0]);
  if (projects[0]) next.set("project", projects[0]);
  if (sessions[0]) next.set("session", sessions[0]);
  if (jobs[0]) next.set("job", jobs[0]);
  if (tabs[0]) next.set("tab", tabs[0]);
  if (sections[0]) next.set("section", sections[0]);
  if (overview) next.set("view", "reports");
  return "/research" + (next.size ? "?" + next : "");
}

/** Share the return-path allowlist; invalid or conflicting coordinates yield defaults. */
export function parseAgentResearchParams(search: string): {
  projectId?: string; sessionId?: string; jobId?: string; tab: AgentReportTab; section?: string; overview: boolean;
  legacyStudyId?: string; legacyConversationId?: string; invalid: boolean;
} {
  const path = researchPath(search);
  const params = new URLSearchParams(path.split("?")[1]);
  const input = new URLSearchParams(search);
  const invalid = [...input].some(([key, value]) => params.getAll(key).length !== 1 || params.get(key) !== value)
    || (search.replace(/^\?/, "").length > 0 && !params.size);
  return {
    invalid,
    legacyStudyId: params.get("study") || undefined,
    legacyConversationId: params.get("conversation") || undefined,
    projectId: params.get("project") || undefined,
    sessionId: params.get("session") || undefined,
    jobId: params.get("job") || undefined,
    tab: (params.get("tab") || "original") as AgentReportTab,
    section: params.get("section") || undefined,
    overview: params.get("view") === "reports",
  };
}
export function safeResearchContext(value: unknown): ResearchContext | undefined {
  if (!value || typeof value !== "object") return;
  const { path, scrollY } = value as Partial<ResearchContext>;
  if (typeof path !== "string" || !/^\/research(?:\?|$)/.test(path) || path.includes("#")) return;
  const clean = researchPath(path.includes("?") ? path.slice(path.indexOf("?")) : "");
  if (clean !== path) return;
  return { path: clean, scrollY: typeof scrollY === "number" && Number.isFinite(scrollY) ? Math.max(0, Math.min(scrollY, 10000000)) : 0 };
}

/** OAuth returns only to a known route inside this site's hash router. */
export function siteLoginReturn(pathname: string, search = ""): string {
  if (pathname === "/feedback") return "/#/feedback";
  if (pathname === adminLocation || pathname === archivesLocation) return "/#" + pathname;
  if (pathname === "/research") return "/#" + researchPath(search);
  if (!/^\/(?:$|(?:feedback-source|reports|topics|group-mods|contributors|statistics|items|runs)(?:\/|$))/.test(pathname)) return "/#/";
  const safe = (path: string) => {
    if (path.length > 2048 || !path.startsWith("/#/")) return false;
    try {
      let decoded = path;
      for (let i = 0; i < 3; i++) decoded = decodeURIComponent(decoded);
      return !/[\\\u0000-\u0020\u007f]/.test(decoded) && !decoded.slice(2).includes("#");
    } catch { return false; }
  };
  const base = "/#" + pathname;
  if (!safe(base)) return "/#/";
  const full = base + search;
  return (!search || search.startsWith("?")) && safe(full) ? full : base;
}

/** Validate every decoding layer before handing a target to the hash router or OAuth. */
export function safeNextPath(raw: string | null | undefined, fallback = "/research"): string {
  if (raw === "/feedback") return raw;
  if (!raw || raw.length > 2046 || raw !== raw.trim()) return fallback;
  const question = raw.indexOf("?"), pathname = question < 0 ? raw : raw.slice(0, question);
  // Only single-encoded query spaces normalize safely through the backend's unquote.
  const search = question < 0 ? "" : raw.slice(question).replace(/%20/gi, "+");
  const normalized = pathname + search;
  let decoded = normalized;
  for (let i = 0; i <= 3; i++) {
    if (!decoded.startsWith("/") || decoded.startsWith("//") || /[\\\u0000-\u0020\u007f#]|\s/u.test(decoded)) return fallback;
    const pathname = decoded.split("?")[0];
    if (/\s/.test(pathname) || /^\/(?:login|register)/i.test(pathname) || pathname.split("/").some(part => part === "." || part === "..")) return fallback;
    // Routes are deliberately allowlisted; auth endpoints and unknown routes never qualify.
    if (!/^\/(?:$|research(?:\/(?:admin|archives))?$|(?:feedback-source|reports|topics|group-mods|contributors|statistics|items|runs)(?:\/[^/?]+)*$)/.test(pathname)) return fallback;
    if (!decoded.includes("%")) break;
    if (i === 3) return fallback;
    try { decoded = decodeURIComponent(decoded); } catch { return fallback; }
  }
  // Encoded route segments are unnecessary for these fixed entry points.
  if (pathname === "/research") return researchPath(search);
  if (pathname === adminLocation || pathname === archivesLocation) return pathname;
  return normalized;
}
export function loginRouteFor(pathname: string, search = ""): string {
  const next = pathname === loginLocation || pathname === registerLocation
    ? safeNextPath(new URLSearchParams(search).get("next")) : safeNextPath(pathname + search);
  return `${loginLocation}?next=${encodeURIComponent(next)}`;
}
export function registerRouteFor(next: string): string {
  return `${registerLocation}?next=${encodeURIComponent(safeNextPath(next))}`;
}
export function githubLoginHref(next: string): string {
  return `/auth/github/login?${new URLSearchParams({ return_to: "/#" + safeNextPath(next) })}`;
}
