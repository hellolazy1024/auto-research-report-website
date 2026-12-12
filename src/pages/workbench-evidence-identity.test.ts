// @vitest-environment node
import { describe, expect, it } from "vitest";
import { getAclGraphProblems } from "./aclgraph-analysis";
import { indexAclGraphEvidence, indexDailyEvidence, indexTopicEvidence, matchEvidenceIdentity, normalizeEvidenceIdentity, normalizeEvidencePr, parseEvidenceArxiv } from "./workbench-evidence-identity";
import type { Entry } from "../types";
import type { Source } from "../features/group-mods/types";

describe("canonical evidence identities", () => {
  it.each(["2610.35868", "arXiv:2610.35868", "https://arxiv.org/abs/2610.35868", "https://arxiv.org/pdf/2610.35868.pdf"])("keeps a bare identity's version unknown: %s", value => {
    expect(parseEvidenceArxiv(value)).toEqual({ arxivId: "2610.35868", version: null });
  });
  it.each(["2610.35868v2", "arXiv:2610.35868v2", "https://arxiv.org/pdf/2610.35868v2.pdf?download=1"])("separates explicit versions: %s", value => {
    expect(parseEvidenceArxiv(value)).toEqual({ arxivId: "2610.35868", version: 2 });
  });
  it("supports legacy IDs and rejects malformed identities and misleading URLs", () => {
    expect(parseEvidenceArxiv("hep-th/9901001v3")).toEqual({ arxivId: "hep-th/9901001", version: 3 });
    for (const value of ["2610.35868v0", "2610.35868v2147483648", "A paper title", "https://evil.org/abs/2610.35868", "https://arxiv.org.evil/abs/2610.35868", "https://user@arxiv.org/abs/2610.35868", "https://arxiv.org:443/abs/2610.35868"]) expect(normalizeEvidenceIdentity(value)).toBeNull();
  });
  it("normalizes PR case and preserves identity without title matching", () => {
    expect(normalizeEvidencePr("Owner/Repo#123")).toBe("owner/repo#123");
    expect(normalizeEvidencePr("https://GitHub.com/OWNER/REPO/pull/123")).toBe("owner/repo#123");
    expect(normalizeEvidencePr("Owner/Repo#0")).toBeNull();
    expect(normalizeEvidencePr("https://github.com:443/owner/repo/pull/1")).toBeNull();
    const identity = normalizeEvidenceIdentity("arxiv:2610.35868v2")!;
    expect(matchEvidenceIdentity("2610.35868", identity)).toBe(true);
    expect(matchEvidenceIdentity("2610.35868v1", identity)).toBe(false);
    expect(matchEvidenceIdentity("same title", identity)).toBe(false);
    expect(matchEvidenceIdentity("OWNER/REPO#123", normalizeEvidenceIdentity("owner/repo#123")!)).toBe(true);
  });
  it("adapts the actual ACL Graph index using typed card identities", () => {
    const cards = getAclGraphProblems().flatMap(problem => [...problem.papers, ...problem.prs]);
    const indexed = indexAclGraphEvidence(cards);
    expect(indexed.length).toBeGreaterThan(0);
    const paper = indexed.find(row => row.identity.arxivId)!;
    const pr = indexed.find(row => row.identity.prKey)!;
    expect(matchEvidenceIdentity(`https://arxiv.org/abs/${paper.identity.arxivId}`, paper.identity)).toBe(true);
    expect(matchEvidenceIdentity(pr.identity.prKey!.toUpperCase(), pr.identity)).toBe(true);
  });
  it("adapts daily and MOD topic links without comparing titles", () => {
    const entry = { card: { work_id: "not-an-id", content: { source_links: [{ url: "https://arxiv.org/abs/2610.35868v2" }] } } } as Entry;
    const source = { canonicalWorkId: "not-an-id", url: "https://github.com/OWNER/REPO/pull/1" } as Source;
    expect(indexDailyEvidence([entry])[0].identity.version).toBe(2);
    expect(indexTopicEvidence([source])[0].identity.prKey).toBe("owner/repo#1");
  });
});
