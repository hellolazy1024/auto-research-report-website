import { agentCitationIdentity } from "./workbench-agent-paragraphs";
import type { LocalFileAnchor } from "./workbench-local-files-types";
import type { AgentCitation, AgentMessage, AgentParagraph, StructuredReferenceChip } from "./workbench-agent-contracts";
import { Link } from "react-router-dom";
import { publicSelectionPath } from "./public-content-source";
import { AGENT_SKILL_LABELS, normalizeRequestedSkill } from "./workbench-agent-skills";

export function AgentSkillBadge({ skill }: { skill: unknown }) {
  const name = normalizeRequestedSkill(skill);
  return name ? <span className="wb-agent-message-skill" data-kind="skill" data-skill={name} aria-label={`技能：${AGENT_SKILL_LABELS[name]}`}>@{AGENT_SKILL_LABELS[name]}</span> : null;
}

function publicReferencePath(reference: StructuredReferenceChip): string | undefined {
  if (reference.kind !== "public_selection" || !reference.dailyReportId || !reference.anchor) return;
  try { return publicSelectionPath({ dailyReportId: reference.dailyReportId, anchor: reference.anchor }); }
  catch { return; }
}

export function isSafeHttpUrl(url: string): boolean {
  if (typeof url !== "string" || url !== url.trim() || !/^https?:\/\//i.test(url) || /[\\\u0000-\u0020\u007f-\u009f]/.test(url)) return false;
  try { const parsed = new URL(url); return (parsed.protocol === "http:" || parsed.protocol === "https:") && !!parsed.hostname && !parsed.username && !parsed.password; }
  catch { return false; }
}
export function AgentCitations({ citations, onOpenReport, onOpenLocalFile }: { citations: AgentCitation[]; onOpenLocalFile?: (anchor: LocalFileAnchor) => void; onOpenReport?: (id: string, sectionId?: string) => void }) {
  return <ul className="wb-agent-citations" aria-label="回答引用">{citations.map((citation: AgentCitation & { jobId?: string }, index) => {
    const id = citation.jobId || citation.reportId, title = citation.title || citation.sourcePath || `来源 ${index + 1}`;
    let publicPath: string | undefined;
    try { if (citation.publicTarget) publicPath = publicSelectionPath(citation.publicTarget); } catch { /* Invalid targets cannot become links. */ }
    return <li key={citation.citationId || citation.resourceId || citation.url || `${id}:${index}`}>
      {citation.sourceDeleted ? <span>来源已删除</span> : citation.fileId && citation.parseVersion && citation.locationId && onOpenLocalFile ? <button type="button" onClick={() => onOpenLocalFile(citation as LocalFileAnchor)}>{title}</button> : publicPath ? <Link to={publicPath}>{title} · 定位原文</Link> : id && onOpenReport ? <button type="button" onClick={() => onOpenReport(id, citation.sectionId)}>{title}</button>
        : citation.url && isSafeHttpUrl(citation.url) ? <a href={citation.url} rel="noopener noreferrer" target="_blank">{title}</a> : <span>{title}</span>}
    </li>;
  })}</ul>;
}
export function AgentReferenceBadges({ references, onOpenReport }: { references: StructuredReferenceChip[]; onOpenReport?: (id: string, sectionId?: string) => void }) {
  return <div className="wb-agent-reference-bar">{references.map(reference => <span key={reference.id} data-ref-id={reference.id} data-kind={reference.kind} className="wb-agent-reference-chip">
    {publicReferencePath(reference) ? <Link to={publicReferencePath(reference)!}>{reference.label} · 定位原文</Link> : reference.reportId && onOpenReport ? <button type="button" onClick={() => onOpenReport(reference.reportId!, reference.sectionId)}>{reference.label}</button> : <span>{reference.label}</span>}
  </span>)}</div>;
}
type CitationCallbacks = { onOpenLocalFile?: (anchor: LocalFileAnchor) => void; onOpenReport?: (id: string, sectionId?: string) => void };
type CitationTarget = { kind: "deleted" } | { kind: "local" } | { kind: "public"; href: string } | { kind: "external"; href: string } | { kind: "report"; id: string };
function paragraphCitationTarget(citation: AgentCitation & { jobId?: string }, callbacks: CitationCallbacks): CitationTarget | undefined {
  if (citation.sourceDeleted) return { kind: "deleted" };
  if ([citation.fileId, citation.parseVersion, citation.locationId].every(value => typeof value === "string" && value.length > 0) && callbacks.onOpenLocalFile) return { kind: "local" };
  if (citation.publicTarget) {
    try { return { kind: "public", href: publicSelectionPath(citation.publicTarget) }; } catch { /* An invalid target is not an entry. */ }
  }
  const id = citation.jobId || citation.reportId;
  if (typeof id === "string" && id && callbacks.onOpenReport) return { kind: "report", id };
  if (typeof citation.url === "string" && isSafeHttpUrl(citation.url)) return { kind: "external", href: citation.url };
}
function ParagraphAnswer({ paragraphs, ...callbacks }: { paragraphs: AgentParagraph[] } & CitationCallbacks) {
  const numbers = new Map<string, number>(), unavailable = new Set<string>();
  for (const paragraph of paragraphs) for (const citation of paragraph.citations) {
    const identity = agentCitationIdentity(citation);
    if (identity && citation.sourceDeleted) unavailable.add(identity);
  }
  return <div className="wb-agent-paragraphs">{paragraphs.map((paragraph, index) => {
    if (!paragraph.text.trim()) return null;
    const seen = new Set<string>();
    const sources = paragraph.citations.flatMap(citation => {
      const identity = agentCitationIdentity(citation), target = paragraphCitationTarget(citation, callbacks);
      if (!identity || !target || seen.has(identity)) return [];
      seen.add(identity);
      if (!numbers.has(identity)) numbers.set(identity, numbers.size + 1);
      return [{ citation, identity, target: unavailable.has(identity) ? { kind: "deleted" as const } : target, number: numbers.get(identity)! }];
    });
    const key = (paragraph as AgentParagraph & { paragraphIndex?: number }).paragraphIndex ?? index;
    return <div key={key} className="wb-agent-paragraph" data-paragraph-index={key}>
      <div className="wb-agent-message-body" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{paragraph.text}</div>
      {sources.length > 0 && <ul className="wb-agent-citations wb-agent-paragraph-citations" aria-label={`第 ${index + 1} 段来源`}>{sources.map(({ citation, identity, target, number }) => {
        const label = `来源 ${number}`, title = citation.title || citation.sourcePath || undefined;
        return <li key={identity}>{target.kind === "deleted" ? <span className="wb-agent-citation-unavailable">来源已删除</span>
          : target.kind === "local" ? <button className="wb-agent-citation-chip" type="button" title={title} onClick={() => callbacks.onOpenLocalFile!(citation as LocalFileAnchor)}>{label}</button>
          : target.kind === "report" ? <button className="wb-agent-citation-chip" type="button" title={title} onClick={() => callbacks.onOpenReport!(target.id, citation.sectionId)}>{label}</button>
          : target.kind === "public" ? <Link className="wb-agent-citation-chip" to={target.href} title={title}>{label}</Link>
          : <a className="wb-agent-citation-chip" href={target.href} title={title} rel="noopener noreferrer" target="_blank">{label}</a>}</li>;
      })}</ul>}
    </div>;
  })}</div>;
}
export default function WorkbenchAgentMessage({ message, onOpenReport, onOpenLocalFile, streaming = false }: {
  message: AgentMessage; onOpenLocalFile?: (anchor: LocalFileAnchor) => void; onOpenReport?: (id: string, sectionId?: string) => void; streaming?: boolean;
}) {
  const paragraphAnswer = message.role === "assistant" && message.paragraphs !== undefined;
  return <article className={`wb-agent-message wb-agent-message-${message.role}`} data-message-id={message.messageId} aria-label={message.role === "user" ? "你的消息" : "助手消息"}>
    <div className="wb-agent-message-label">{message.role === "user" ? "你" : message.role === "system" ? "系统" : "助手"}{streaming && " · 正在回答"}
      {message.role === "user" && !message.sourceRedacted && <AgentSkillBadge skill={message.requestedSkill} />}
    </div>
    {message.sourceRedacted ? <><p>该消息引用的原始来源已过期或删除，正文已隐藏。</p>{(message.citations?.some(citation => citation.sourceDeleted) || message.paragraphs?.some(paragraph => paragraph.citations.some(citation => citation.sourceDeleted))) && <p>来源已删除</p>}</> : paragraphAnswer ?
      <ParagraphAnswer paragraphs={message.paragraphs!} onOpenReport={onOpenReport} onOpenLocalFile={onOpenLocalFile} /> : <>
      <div className="wb-agent-message-body" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{message.body}</div>
      {!!message.references?.length && <AgentReferenceBadges references={message.references} onOpenReport={onOpenReport} />}
      {message.citationNotice && <p className="wb-agent-meta">{message.citationNotice}</p>}
      {!!message.citations?.length && <AgentCitations citations={message.citations} onOpenReport={onOpenReport} onOpenLocalFile={onOpenLocalFile} />}
    </>}
  </article>;
}
