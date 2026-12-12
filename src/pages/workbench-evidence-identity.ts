import type { Entry } from "../types";
import type { AclGraphCard } from "./aclgraph-analysis";
import type { Source as TopicSource } from "../features/group-mods/types";
import type { PaperIdentity } from "./workbench-research-contracts";

const empty = (): PaperIdentity => ({ arxivId: null, version: null, prKey: null, baseSha: null, headSha: null, checkedAt: null });

/** Same canonical rules as PR-1. Bare IDs retain an unknown version. */
export function parseEvidenceArxiv(value: string): Pick<PaperIdentity, "arxivId" | "version"> | null {
  if (typeof value !== "string" || value.length > 500) return null;
  let candidate = value.trim();
  if (/^arxiv:/i.test(candidate)) candidate = candidate.slice(6).trim();
  else if (candidate.includes("://")) {
    try {
      const url = new URL(candidate);
      const authority = /^https?:\/\/([^/?#]*)/i.exec(candidate)?.[1].toLowerCase();
      if (!["http:", "https:"].includes(url.protocol) || !["arxiv.org", "www.arxiv.org", "export.arxiv.org"].includes(authority ?? "")
        || url.username || url.password || !/^\/(abs|pdf)\//.test(url.pathname)) return null;
      candidate = url.pathname.slice(5).replace(/\.pdf$/, "");
    } catch { return null; }
  }
  const match = /^(\d{4}\.\d{4,5}|[a-z][a-z.-]+\/\d{7})(?:v([1-9][0-9]*))?$/.exec(candidate);
  if (!match || (match[2] && Number(match[2]) > 2_147_483_647)) return null;
  return { arxivId: match[1], version: match[2] ? Number(match[2]) : null };
}
export function normalizeEvidencePr(value: string): string | null {
  if (typeof value !== "string" || value.length > 500) return null;
  let candidate = value.trim().toLowerCase();
  if (candidate.includes("://")) {
    try {
      const url = new URL(candidate);
      const match = /^\/([^/]+)\/([^/]+)\/pull\/([1-9][0-9]*)\/?$/.exec(url.pathname);
      const authority = /^https?:\/\/([^/?#]*)/.exec(candidate)?.[1];
      if (!["http:", "https:"].includes(url.protocol) || !["github.com", "www.github.com"].includes(authority ?? "")
        || url.username || url.password || !match) return null;
      candidate = `${match[1]}/${match[2]}#${match[3]}`;
    } catch { return null; }
  }
  return candidate.length <= 200 && /^[a-z0-9][a-z0-9-]*\/[a-z0-9_.-]+#[1-9][0-9]*$/.test(candidate) ? candidate : null;
}
export function normalizeEvidenceIdentity(value: string): PaperIdentity | null {
  const arxiv = parseEvidenceArxiv(value);
  if (arxiv) return { ...empty(), ...arxiv };
  const prKey = normalizeEvidencePr(value);
  return prKey ? { ...empty(), prKey } : null;
}
export type EvidenceIdentityEntry<T> = { value: T; identity: PaperIdentity };
export function matchEvidenceIdentity(query: string, identity: PaperIdentity): boolean {
  const normalized = normalizeEvidenceIdentity(query);
  if (!normalized) return false;
  return normalized.arxivId !== null
    ? normalized.arxivId === identity.arxivId && (normalized.version === null || normalized.version === identity.version)
    : normalized.prKey === identity.prKey;
}
function identities<T>(value: T, candidates: readonly (string | undefined)[]): EvidenceIdentityEntry<T>[] {
  const unique = new Map<string, EvidenceIdentityEntry<T>>();
  for (const candidate of candidates) {
    const identity = candidate ? normalizeEvidenceIdentity(candidate) : null;
    if (identity) unique.set(JSON.stringify(identity), { value, identity });
  }
  return [...unique.values()];
}
export function indexAclGraphEvidence(cards: readonly AclGraphCard[]): EvidenceIdentityEntry<AclGraphCard>[] {
  return cards.flatMap(card => identities(card, card.kind === "paper"
    ? [card.arxivId, card.url] : [`${card.repository}#${card.number}`, card.url]));
}
export function indexDailyEvidence(entries: readonly Entry[]): EvidenceIdentityEntry<Entry>[] {
  return entries.flatMap(entry => identities(entry, [entry.card.work_id, ...entry.card.content.source_links.map(link => link.url)]));
}
export function indexTopicEvidence(sources: readonly TopicSource[]): EvidenceIdentityEntry<TopicSource>[] {
  return sources.flatMap(source => identities(source, [source.canonicalWorkId, source.url]).map(row => {
    if (!row.identity.prKey) return row;
    const sha = (value: unknown) => typeof value === "string" && /^[a-f0-9]{40}$/.test(value) ? value : null;
    return { ...row, identity: { ...row.identity, baseSha: sha(source.version?.baseSha), headSha: sha(source.version?.headSha),
      // The publication records a calendar date, represented at UTC midnight.
      checkedAt: /^\d{4}-\d{2}-\d{2}$/.test(source.observedOn) && Number.isFinite(Date.parse(source.observedOn)) ? `${source.observedOn}T00:00:00Z` : null } };
  }));
}
