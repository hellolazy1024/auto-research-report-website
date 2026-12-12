import type { AgentCitation, AgentParagraph } from "./workbench-agent-contracts";

const object = (value: unknown): value is Record<string, unknown> => value !== null && typeof value === "object" && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === "string" && value.length > 0;

/** Reuse a source's real target, not a transport/event ID or a model-supplied label. */
export function agentCitationIdentity(citation: AgentCitation & { jobId?: string }): string | undefined {
  if (text(citation.resourceId) && !citation.url) return JSON.stringify(["resource", citation.resourceId]);
  if (text(citation.fileId) && text(citation.parseVersion) && text(citation.locationId)) return JSON.stringify(["file", citation.fileId, citation.parseVersion, citation.locationId]);
  if (citation.publicTarget && text(citation.publicTarget.dailyReportId) && text(citation.publicTarget.anchor)) return JSON.stringify(["public", citation.publicTarget.dailyReportId, citation.publicTarget.anchor]);
  const reportId = citation.jobId || citation.reportId;
  if (text(reportId)) return JSON.stringify(["report", reportId, citation.sectionId || citation.jsonPointer || ""]);
  if (text(citation.url)) { try { return JSON.stringify(["url", new URL(citation.url).href]); } catch { return; } }
  if (citation.sourceDeleted && text(citation.fileId)) return JSON.stringify(["deleted-file", citation.fileId, citation.parseVersion || "", citation.locationId || ""]);
}

/** A bad source entry must not discard the paragraph's readable text. */
export function normalizeAgentParagraphs(value: unknown): AgentParagraph[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap(paragraph => !object(paragraph) || typeof paragraph.text !== "string" ? [] : [{
    text: paragraph.text,
    citations: Array.isArray(paragraph.citations) ? paragraph.citations.filter(object) as AgentCitation[] : [],
  }]);
}

export interface AgentLiveParagraph extends AgentParagraph { paragraphIndex: number; started?: boolean; }
export function updateAgentParagraph(paragraphs: AgentLiveParagraph[] | undefined, paragraphIndex: number, update: (paragraph: AgentLiveParagraph) => AgentLiveParagraph): AgentLiveParagraph[] {
  const existing = paragraphs?.find(paragraph => paragraph.paragraphIndex === paragraphIndex);
  const updated = update(existing || { paragraphIndex, text: "", citations: [] });
  return [...(paragraphs || []).filter(paragraph => paragraph.paragraphIndex !== paragraphIndex), updated].sort((a, b) => a.paragraphIndex - b.paragraphIndex);
}
export const messageParagraphs = (paragraphs: AgentLiveParagraph[]): AgentParagraph[] => paragraphs.map(({ text, citations }) => ({ text, citations }));
