import { describe, expect, it } from "vitest";
import { researchPath, safeResearchContext, siteLoginReturn, safeNextPath, loginRouteFor, registerRouteFor, githubLoginHref } from "./workbench-navigation";
describe("safe management return context", () => {
  it("keeps only opaque study/report identities", () => {
    expect(researchPath("?study=s1&job=j1&token=discard")).toBe("/research?study=s1&job=j1");
    expect(safeResearchContext({ path: "/research?study=s1&job=j1", scrollY: 600 })).toEqual({ path: "/research?study=s1&job=j1", scrollY: 600 });
  });
  it("rejects external, malformed or ambiguous return targets", () => {
    for (const path of ["https://other.org", "//other.org", "/research/admin", "/research?study=s1&study=s2", "/research?study=../private", "/research?job=j1", "/research?study=s1#token", "/research?token=secret"]) expect(safeResearchContext({ path, scrollY: 1 })).toBeUndefined();
  });
});

describe("unified auth return paths", () => {
  it("normalizes single-encoded query spaces without losing the OAuth target", () => {
    const next = safeNextPath("/reports?q=foo%20bar");
    expect(next).toBe("/reports?q=foo+bar");
    const returnTo = new URL(githubLoginHref(next), "https://test.org").searchParams.get("return_to")!;
    expect(returnTo).toBe("/#/reports?q=foo+bar");
    let decoded = returnTo;
    for (let i = 0; i < 3; i++) {
      decoded = decodeURIComponent(decoded);
      expect(decoded).not.toMatch(/[\\\u0000-\u0020\u007f]/);
      expect(decoded.slice(2)).not.toContain("#");
    }
    expect(new URLSearchParams(next.split("?")[1]).get("q")).toBe("foo bar");
    expect(new URL(githubLoginHref("/reports?q=foo%20bar"), "https://test.org").searchParams.get("return_to")).toBe(returnTo);
  });
  it.each([2046, 2047, 2048])("reserves two characters for the OAuth prefix at next length %s", length => {
    const next = "/reports?q=" + "a".repeat(length - "/reports?q=".length);
    expect(next).toHaveLength(length);
    expect(safeNextPath(next)).toBe(length === 2046 ? next : "/research");
    const returnTo = new URL(githubLoginHref(next), "https://test.org").searchParams.get("return_to")!;
    expect(returnTo.length).toBeLessThanOrEqual(2048);
    if (length === 2046) expect(returnTo).toHaveLength(2048);
  });
  it.each(["/reports/foo%20bar", "/reports?q=foo%2520bar", "/reports?q=foo%252520bar", "/reports?q=foo bar", "/reports?q=foo%C2%A0bar", "/reports?q=foo%E2%80%A8bar"])("rejects pathname, raw, or repeatedly encoded spaces: %s", next => {
    expect(safeNextPath(next)).toBe("/research");
  });
  it.each(["%00", "%1f", "%7f", "%5c", "%23", "%C2%A0", "%E2%80%A8", "%E2%80%A9", "%E3%80%80"])("rejects unsafe character %s at every decoding layer", encoded => {
    for (let depth = 0; depth <= 3; depth++) {
      expect(safeNextPath(`/reports?q=foo${encoded}bar`)).toBe("/research");
      encoded = encodeURIComponent(encoded);
    }
  });
  it.each([undefined, null, "", " ", " /reports", "/reports ", "//evil.com", "https://evil.com", "http://evil.com", "javascript:alert(1)", "data:text/html,x", "vbscript:x", "/\\evil.com", "%2F%2Fevil.com", "/%252f%252fevil.com", "/reports/%255cevil.com", "/topics/%2523evil", "/login", "/login/other", "/login?next=/topics", "/register", "/register-more", "/LOGIN", "/unknown", "/auth/me", "/research/unknown", "/reports/../login", "/reports/%252e%252e/login", "/reports\u0000", "/topics?x=%250d%250a", "/reports?x=%2525255c", "/reports#evil", "/reports?x=%", "/" + "x".repeat(2048)])("rejects unsafe target %s", (input) => {
    expect(safeNextPath(input)).toBe("/research"); expect(safeNextPath(input, "/")).toBe("/");
  });
  it.each(["/", "/reports", "/reports/2026-11-28?version=abc", "/topics/aclgraph", "/group-mods/mod-1/prs", "/contributors", "/statistics", "/items?repo=vllm", "/runs?day=2026-11-28", "/topics?q=%E7%A0%94%E7%A9%B6"])('preserves known public route %s', path => expect(safeNextPath(path)).toBe(path));
  it("normalizes private context, strips admin queries and never nests auth pages", () => {
    expect(safeNextPath("/research?study=s1&job=j1&secret=x")).toBe("/research?study=s1&job=j1");
    expect(safeNextPath("/research?job=j1")).toBe("/research");
    expect(safeNextPath("/research/admin?x=discard")).toBe("/research/admin");
    expect(safeNextPath("/research/archives?x=discard")).toBe("/research/archives");
    for (const route of ["/login", "/register"]) {
      expect(loginRouteFor(route, "?next=%2Freports%3Fversion%3Dabc")).toBe("/login?next=%2Freports%3Fversion%3Dabc");
      expect(loginRouteFor(route, "?next=%2Fregister")).toBe("/login?next=%2Fresearch");
    }
    expect(loginRouteFor("/")).toBe("/login?next=%2F");
    expect(registerRouteFor("//evil.com")).toBe("/register?next=%2Fresearch");
    expect(new URL(githubLoginHref("/research?study=s1&job=j1"), "https://test.org").searchParams.get("return_to")).toBe("/#/research?study=s1&job=j1");
    expect(new URL(githubLoginHref("//evil.com"), "https://test.org").searchParams.get("return_to")).toBe("/#/research");
  });
});


describe("same-site login return", () => {
  it("preserves public route context and only valid private identifiers", () => {
    expect(siteLoginReturn("/reports/2026-11-28", "?version=abc&section=chapter-3")).toBe("/#/reports/2026-11-28?version=abc&section=chapter-3");
    expect(siteLoginReturn("/research/archives", "?unsafe=discard")).toBe("/#/research/archives");
    expect(siteLoginReturn("/topics/aclgraph")).toBe("/#/topics/aclgraph");
    expect(siteLoginReturn("/group-mods/mod-1/prs")).toBe("/#/group-mods/mod-1/prs");
    expect(siteLoginReturn("/research", "?study=s1&job=j1&token=discard")).toBe("/#/research?study=s1&job=j1");
    expect(siteLoginReturn("/research/admin", "?return_to=https://other.org")).toBe("/#/research/admin");
  });
  it("never produces an external, injected or unrecognized return target", () => {
    for (const path of ["https://other.org", "//other.org", "/auth/github/callback", "/unknown", "/reports/%255cother", "/topics/%2523private", "/reports/\\other", "/reports/has space"]) expect(siteLoginReturn(path)).toBe("/#/");
    expect(siteLoginReturn("/reports", "?x=%250d%250aLocation:https://other.org")).toBe("/#/reports");
    expect(siteLoginReturn("/topics", "?x=%" )).toBe("/#/topics");
    expect(siteLoginReturn("/reports", "#//other.org")).toBe("/#/reports");
  });
});
