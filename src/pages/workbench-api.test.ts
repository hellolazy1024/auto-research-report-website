import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { WorkbenchApi, WorkbenchError, TimeoutError, isTimeout, isAbort, parseJob, parseMember, parseAdminRecord, parseAdminReport, workbenchEntry, workbenchLoginEntry, validUsageDay } from "./workbench-api";
const member = { user_id: "a", github_id: 11, github_login: "controlled-a", is_admin: false, status: "active", daily_generation_limit: 5, active_job_limit: 1 };
const session = { authenticated: true, member, csrf_token: "test-csrf", expires_at: "2099-01-01T00:00:00Z" };
const study = { id: "s1", name: "测试研究", description: "", createdAt: "2026-11-28T00:00:00Z", updatedAt: "2026-11-28T00:00:00Z", reportCount: 0, activeJobCount: 0 };
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(new Date("2026-11-29T00:00:00Z")); });
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers(); });
describe("unified local authentication contract", () => {
  const local = { ...member, auth_provider: "local", github_id: null, github_login: null, username: "Alice.dev_1", display_name: "Alice" };
  const localSession = { ...session, member: local, csrf_token: "a".repeat(64) };
  it.each(["\uFEFF", "   ", "", "\u200B\u200C\u200D\u2060", "\u200E", "\u2061", "\u034F", "\u00A0", "\u3000"])("falls back to username for visually empty member display name %j", async display_name => {
    const raw = { ...local, display_name };
    expect(parseMember(raw).display_name).toBe(local.username);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ members: [raw] })));
    expect((await new WorkbenchApi().members()).items[0].display_name).toBe(local.username);
  });
  it.each(["login", "register"])("supersedes a slow %s without letting its late response replace the new credentials", async kind => {
    let resolveOld!: (value: Response) => void;
    const bob = { ...localSession, member: { ...local, user_id: "bob", username: "Bob", display_name: "Bob" }, csrf_token: "bob-csrf" };
    const fetcher = vi.fn().mockImplementationOnce(() => new Promise<Response>(done => { resolveOld = done; }))
      .mockResolvedValueOnce(json(bob, 201)).mockResolvedValueOnce(json(study));
    vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi();
    const old = kind === "login" ? api.localLogin("Alice", "password") : api.localRegister("Alice", "password");
    const rejected = expect(old).rejects.toMatchObject({ name: "AbortError" });
    expect((await api.localRegister("Bob", "password")).member.username).toBe("Bob");
    expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
    resolveOld(json(localSession)); await rejected;
    await api.createStudy("测试研究", "", "operation");
    expect(fetcher.mock.calls[2][1].headers["X-CSRF-Token"]).toBe("bob-csrf");
  });
  it.each(["cancelAuth", "caller"])("rejects late auth after %s cancellation without restoring credentials", async cancellation => {
    for (const kind of ["login", "register"]) {
      let resolve!: (value: Response) => void;
      const fetcher = vi.fn().mockImplementation(() => new Promise<Response>(done => { resolve = done; })); vi.stubGlobal("fetch", fetcher);
      const api = new WorkbenchApi(), controller = new AbortController();
      const pending = kind === "login" ? api.localLogin("Alice", "password", controller.signal) : api.localRegister("Alice", "password", "Alice", controller.signal);
      const rejected = expect(pending).rejects.toMatchObject({ name: "AbortError" });
      if (cancellation === "cancelAuth") api.cancelAuth(); else controller.abort();
      api.clear(); resolve(json(localSession)); await rejected;
      expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
      await expect(api.createStudy("测试研究", "", "operation")).rejects.toMatchObject({ code: "authentication_required" });
      expect(fetcher).toHaveBeenCalledTimes(1);
    }
  });
  it("keeps the newer auth controller cancellable after an older request finishes", async () => {
    const resolves: ((value: Response) => void)[] = [];
    const fetcher = vi.fn().mockImplementation(() => new Promise<Response>(done => resolves.push(done))); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi();
    const alice = expect(api.localLogin("Alice", "password")).rejects.toMatchObject({ name: "AbortError" });
    const bob = expect(api.localRegister("Bob", "password")).rejects.toMatchObject({ name: "AbortError" });
    await alice;
    api.cancelAuth(); await bob;
    expect(fetcher.mock.calls[1][1].signal.aborted).toBe(true);
    resolves.forEach(resolve => resolve(json(localSession)));
    await expect(api.logout()).rejects.toMatchObject({ code: "authentication_required" });
  });
  it.each(["login", "register"])("does not send %s when the caller signal is already aborted", async kind => {
    const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(), controller = new AbortController(); controller.abort();
    await expect(kind === "login" ? api.localLogin("Alice", "password", controller.signal) : api.localRegister("Alice", "password", undefined, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetcher).not.toHaveBeenCalled();
  });
  it.each(["clear", "cancelPending"] as const)("keeps local auth independent from %s during an anonymous session check", async operation => {
    let resolve!: (value: Response) => void;
    const fetcher = vi.fn().mockImplementationOnce(() => new Promise<Response>(done => { resolve = done; })).mockResolvedValueOnce(json(study)); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(), pending = api.localLogin("Alice", "password");
    api[operation](); expect(fetcher.mock.calls[0][1].signal.aborted).toBe(false);
    resolve(json(localSession)); await pending; await api.createStudy("测试研究", "", "operation");
    expect(fetcher.mock.calls[1][1].headers["X-CSRF-Token"]).toBe(localSession.csrf_token);
  });
  it("parses local, legacy GitHub and unlogged GitHub member identities", () => {
    expect(parseMember(local)).toMatchObject(local);
    expect(parseMember({ ...local, display_name: undefined }).display_name).toBe("Alice.dev_1");
    expect(parseMember(member)).toMatchObject({ auth_provider: "github", username: member.github_login, display_name: member.github_login });
    expect(parseMember({ ...member, auth_provider: "github", github_login: "", username: "legacy" }).username).toBe("legacy");
    expect(parseMember({ ...member, auth_provider: "github", github_login: "", username: "", display_name: "" })).toMatchObject({ auth_provider: "github", github_id: 11, github_login: "", username: "", display_name: "" });
    for (const value of [{ ...local, username: "" }, { ...local, username: undefined }, { ...local, github_id: 12 }, { ...member, github_id: 0 }, { ...member, github_id: -1 }, { ...member, github_login: "" }, { ...local, auth_provider: "other" }, { ...local, auth_provider: null }, {}]) expect(() => parseMember(value)).toThrow(WorkbenchError);
  });
  it.each(["github", "local"] as const)("accepts the v3 auth_kind mirror for %s members", provider => {
    const raw = provider === "local" ? local : member;
    expect(parseMember({ ...raw, auth_provider: provider, auth_kind: provider })).toMatchObject({ auth_provider: provider, auth_kind: provider });
    expect(parseMember({ ...raw, auth_provider: provider })).toMatchObject({ auth_provider: provider, auth_kind: provider });
  });
  it.each(["github", "local"] as const)("accepts an auth_kind-only %s identity", provider => {
    const raw: Record<string, unknown> = { ...(provider === "local" ? local : member), auth_kind: provider };
    delete raw.auth_provider;
    expect(parseMember(raw)).toMatchObject({ auth_provider: provider, auth_kind: provider, github_id: raw.github_id, github_login: raw.github_login });
  });
  it.each([null, "", "unknown", 0, true, {}, []])("rejects invalid auth metadata %j even with another valid provider", invalid => {
    expect(() => parseMember({ ...local, auth_kind: invalid })).toThrowError(expect.objectContaining({ code: "invalid_response" }));
    expect(() => parseMember({ ...local, auth_kind: "local", auth_provider: invalid })).toThrowError(expect.objectContaining({ code: "invalid_response" }));
  });
  it.each(["github", "local"] as const)("rejects a mismatched auth_kind for a valid %s identity", provider => {
    const raw = provider === "local" ? local : member;
    expect(() => parseMember({ ...raw, auth_provider: provider, auth_kind: provider === "local" ? "github" : "local" }))
      .toThrowError(expect.objectContaining({ code: "invalid_response" }));
  });
  it.each(["login", "register"])("%s sends only frozen fields without CSRF, preserves password spaces and authenticates future writes", async kind => {
    const fetcher = vi.fn().mockResolvedValueOnce(json(localSession, kind === "register" ? 201 : 200)).mockResolvedValueOnce(new Response(null, { status: 204 })); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi();
    const result = kind === "register" ? await api.localRegister("Alice.dev_1", "  secret password  ", " Alice ") : await api.localLogin("Alice.dev_1", "  secret password  ");
    expect(result.member).toMatchObject(local);
    expect(fetcher.mock.calls[0][0]).toBe(`/auth/local/${kind}`);
    expect(fetcher.mock.calls[0][1]).toMatchObject({ method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error", headers: { "Content-Type": "application/json" } });
    expect(fetcher.mock.calls[0][1].headers["X-CSRF-Token"]).toBeUndefined();
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ username: "Alice.dev_1", password: "  secret password  ", ...(kind === "register" ? { displayName: "Alice" } : {}) });
    await api.logout(); expect(fetcher.mock.calls[1][1].headers["X-CSRF-Token"]).toBe(localSession.csrf_token);
  });
  it("omits blank display names and exposes the distinct /auth/me endpoint", async () => {
    const fetcher = vi.fn().mockImplementation(async () => json(localSession)); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(); await api.localRegister("Alice.dev_1", "password", "   ");
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ username: "Alice.dev_1", password: "password" });
    await api.me(); expect(fetcher.mock.calls[1][0]).toBe("/auth/me");
    await api.session(); expect(fetcher.mock.calls[2][0]).toBe("/api/session");
  });
  it.each([[400,"invalid_input"], [401,"invalid_credentials"], [403,"member_disabled"], [403,"origin_rejected"], [409,"username_taken"], [413,"input_too_large"], [413,"request_too_large"], [415,"json_required"], [429,"account_locked"], [429,"rate_limited"], [503,"auth_unavailable"]])("returns safe form errors for %s %s without rejecting the current session", async (status, code) => {
    const fetcher = vi.fn().mockImplementation(async () => json({ detail: { code, message: "Traceback token=SECRET" } }, Number(status))); vi.stubGlobal("fetch", fetcher);
    for (const kind of ["login", "register"]) {
      const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected;
      const failure = await (kind === "login" ? api.localLogin("Alice.dev_1", "password") : api.localRegister("Alice.dev_1", "password")).catch(error => error);
      expect(failure).toMatchObject({ code, status, uncertain: false }); expect(failure.message).toMatch(/[\u4e00-\u9fff]/); expect(failure.message).not.toMatch(/Traceback|SECRET/); expect(rejected).not.toHaveBeenCalled();
    }
  });
  it.each(["60", "Sun, 29 Nov 2026 00:01:00 GMT"])("renders a safe Retry-After hint for %s", async retry => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: { code: "account_locked" } }), { status: 429, headers: { "Retry-After": retry } })));
    await expect(new WorkbenchApi().localLogin("Alice.dev_1", "password")).rejects.toThrow("60 秒后重试");
  });
  it("never reports malformed local responses as a session rejection", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response("Traceback SECRET", { status: 403 })));
    const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected;
    await expect(api.localLogin("Alice", "password")).rejects.toMatchObject({ code: "invalid_response" }); expect(rejected).not.toHaveBeenCalled();
  });
  it.each(["login", "register", "me"])("%s validates expiry, active membership and successful payloads", async kind => {
    const api = new WorkbenchApi();
    const request = () => kind === "me" ? api.me() : kind === "login" ? api.localLogin("Alice", "password") : api.localRegister("Alice", "password");
    for (const [payload, code] of [[{ ...localSession, expires_at: "2000-01-01T00:00:00Z" }, "session_expired"], [{ ...localSession, member: { ...local, status: "disabled" } }, "member_disabled"], [{ ...localSession, csrf_token: "" }, "invalid_response"], [{ ...localSession, authenticated: false }, "invalid_response"], [{ ...localSession, member: {} }, "invalid_response"]] as const) {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json(payload))); await expect(request()).rejects.toMatchObject({ code });
    }
  });
  it("cancels an earlier anonymous check and private reads when local login adopts a new owner", async () => {
    let resolve!: (value: Response) => void;
    const fetcher = vi.fn().mockImplementationOnce(() => new Promise<Response>(done => { resolve = done; })).mockResolvedValueOnce(json(localSession)); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(); const old = api.session(); const rejected = expect(old).rejects.toMatchObject({ name: "AbortError" });
    await api.localLogin("Alice.dev_1", "password"); resolve(json(session)); await rejected;
  });
  describe.each(["login", "register"])("session checks superseded by local %s", kind => {
    it.each([200, 401, 403])("cancels a stale %s before authentication finishes", async status => {
      let resolveCheck!: (response: Response) => void, resolveAuth!: (response: Response) => void;
      const fetcher = vi.fn().mockImplementationOnce(() => new Promise<Response>(done => { resolveCheck = done; }))
        .mockImplementationOnce(() => new Promise<Response>(done => { resolveAuth = done; }))
        .mockResolvedValueOnce(new Response(null, { status: 204 }));
      vi.stubGlobal("fetch", fetcher);
      const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected;
      const stale = expect(api.session()).rejects.toMatchObject({ name: "AbortError" });
      const auth = kind === "login" ? api.localLogin("Alice", "password") : api.localRegister("Alice", "password");
      resolveCheck(status === 200 ? json(session) : json({ detail: { code: status === 401 ? "authentication_required" : "member_disabled" } }, status));
      await stale;
      expect(rejected).not.toHaveBeenCalled();
      resolveAuth(json(localSession)); await auth; await api.logout();
      expect(fetcher.mock.calls[2][1].headers["X-CSRF-Token"]).toBe(localSession.csrf_token);
    });
  });
  it("uses the same origin allowlist for public login entry", () => {
    expect(workbenchLoginEntry("https://research.example.org")).toBe("https://research.example.org/#/login");
    for (const value of [undefined, "http://example.org", "//example.org", "https://user:pass@example.org", "https://example.org/path", "https://example.org/?secret=x", "https://a.trycloudflare.com"]) expect(workbenchLoginEntry(value)).toBeUndefined();
  });
  it.each(["https:///example.org", "https://\\example.org", "https://example.org/a/..", "https://example.org//", "https://a.trycloudflare.com.", "https:evil.com", "https://example.org.\n", "https://example.org\u0000", "https://example.org.", "https://trycloudflare.com", "https://trycloudflare.com.", "https://exam\tple.org"])("rejects malformed or temporary workbench origin %j", origin => {
    expect(workbenchEntry(origin)).toBeUndefined(); expect(workbenchLoginEntry(origin)).toBeUndefined();
  });
  it("projects nullable GitHub identities and local usernames through every admin response", async () => {
    const identity = { userId: "local-user", githubLogin: null, username: "Alice.dev_1" }, date = "2026-11-28T00:00:00Z";
    const record = { ...identity, id: "job", studyId: "study", number: 1, query: "test", days: 30, status: "complete", createdAt: date };
    const report = { ...record, reportId: "job", jobId: "job", finishedAt: date, userReadableUntil: new Date(Date.parse(date) + 30 * 86400000).toISOString(), reportArchived: false, contentState: "ready", reportVersion: "1", formats: {} };
    expect(parseAdminRecord(record)).toMatchObject(identity); expect(parseAdminReport(report)).toMatchObject(identity);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json({ total: 1, jobs: [{ ...record, status: "queued" }] })).mockResolvedValueOnce(json({ day: "2026-11-28", usage: [identity] })).mockResolvedValueOnce(json({ events: [{ action: "local.login", actorUserId: "local-user", actorGithubLogin: null, actorUsername: identity.username, targetUserId: "target", targetGithubLogin: null, targetUsername: "Bob.dev_1" }] })));
    const api = new WorkbenchApi(); expect((await api.queue()).items[0]).toMatchObject({ githubLogin: null, username: identity.username });
    expect((await api.adminUsage("2026-11-28")).items[0]).toMatchObject(identity);
    expect((await api.audit()).items[0]).toMatchObject({ actorGithubLogin: null, actorUsername: identity.username, targetGithubLogin: null, targetUsername: "Bob.dev_1" });
    expect(parseAdminRecord({ ...record, username: "unsafe/name" }).username).toBeUndefined();
  });
});
describe("same-origin workbench client", () => {
  it("rejects missing identity before a write and uses CSRF and a stable operation key once authenticated", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json(study)); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(); await expect(api.createStudy("研究", "", "op")).rejects.toMatchObject({ status: 401 });
    expect(fetcher).not.toHaveBeenCalled(); await api.session(); await api.createStudy("研究", "", "same-operation");
    expect(fetcher.mock.calls[1][0]).toBe("/api/research/studies");
    expect(fetcher.mock.calls[1][1]).toMatchObject({ credentials: "same-origin", cache: "no-store", redirect: "error", headers: { "X-CSRF-Token": "test-csrf", "Idempotency-Key": "same-operation" } });
    expect(JSON.parse(fetcher.mock.calls[1][1].body)).toEqual({ name: "研究", description: "" });
  });
  it("does not retry uncertain submissions or silently switch endpoints", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockRejectedValueOnce(new TypeError("network")); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(); await api.session(); await expect(api.generate("s1", "测试问题", 30, "operation")).rejects.toMatchObject({ uncertain: true }); expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it("rejects parent mismatches and report paths outside the authenticated job", () => {
    const job = { id: "j1", studyId: "s1", number: 1, query: "测试问题", days: 30, createdAt: "2026-11-28T00:00:00Z", status: "complete" };
    expect(() => parseJob(job, "s2")).toThrow();
    for (const url of ["https://other.org/report.html", "/api/research/jobs/j1/report.html", "/api/research/studies/s2/jobs/j1/report.html"]) expect(() => parseJob({ ...job, report: { html: url } }, "s1")).toThrow();
    expect(parseJob({ ...job, report: { html: "/api/research/studies/s1/jobs/j1/report.html" } }, "s1").report?.html).toContain("/studies/s1/jobs/j1/");
  });
  it("shows the producer needs_revision result as a review warning", () => {
    const job = parseJob({ id: "j1", studyId: "s1", number: 1, query: "测试问题", days: 30,
      createdAt: "2026-11-28T00:00:00Z", status: "complete",
      reviewStatus: "needs_revision", synthesisStatus: "insufficient_evidence" }, "s1");
    expect(job.reviewStatus).toBe("needs_review");
    expect(job.synthesisStatus).toBe("insufficient_evidence");
  });
  it("invalidates late responses after identity is cleared", async () => {
    let resolve!: (response: Response) => void;
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => new Promise<Response>((done) => { resolve = done; })));
    const api = new WorkbenchApi(); const request = api.study("s1"); api.clear(); resolve(json(study)); await expect(request).rejects.toMatchObject({ name: "AbortError" });
  });
  it("notifies session rejection on direct protected file access", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: { code: "not_authenticated", message: "请重新登录" } }, 401)));
    const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected;
    await expect(api.report("s1", "j1", "pdf")).rejects.toMatchObject({ status: 401 }); expect(rejected).toHaveBeenCalledOnce();
  });
  it("accepts only a fixed clean HTTPS origin for the public gateway", () => {
    expect(workbenchEntry("https://research.example.org")).toBe("https://research.example.org/#/research");
    for (const input of [undefined, "http://example.org", "//example.org", "https://name:secret@example.org", "https://example.org/path", "https://example.org/?token=x", "https://a.trycloudflare.com"]) expect(workbenchEntry(input)).toBeUndefined();
  });
});


describe("session-check classification and account boundaries", () => {
  it.each([[401, "authentication_required"], [403, "member_not_allowed"], [503, "github_unavailable"]])("leaves %s/%s session classification to the provider", async (status, code) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: { code } }, Number(status))));
    const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected;
    await expect(api.session()).rejects.toMatchObject({ code, status }); expect(rejected).not.toHaveBeenCalled();
  });
  it("invalidates the previous account's late protected response and uses the new account's CSRF", async () => {
    let resolve!: (response: Response) => void;
    const next = { ...session, member: { ...member, user_id: "b", github_id: 22, github_login: "controlled-b" }, csrf_token: "b-csrf" };
    const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockImplementationOnce(() => new Promise<Response>((done) => { resolve = done; }))
      .mockResolvedValueOnce(json(next)).mockResolvedValueOnce(json(study)); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected; await api.session();
    const oldRead = api.study("s1"); await api.session(); resolve(json({ detail: { code: "session_revoked" } }, 401));
    await expect(oldRead).rejects.toMatchObject({ name: "AbortError" }); expect(rejected).not.toHaveBeenCalled();
    await api.createStudy("研究", "", "new-account-operation");
    expect(fetcher.mock.calls[3][1].headers["X-CSRF-Token"]).toBe("b-csrf");
  });
  it("does not let a late malformed protected body revoke a newly validated account", async () => {
    let rejectBody!: (reason?: unknown) => void;
    const response = new Response("", { status: 401 });
    response.json = () => new Promise((_, reject) => { rejectBody = reject; });
    const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(response)
      .mockResolvedValueOnce(json({ ...session, member: { ...member, user_id: "b" } })); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected; await api.session();
    const oldRead = api.study("s1"); await Promise.resolve(); await api.session(); rejectBody(new SyntaxError("late malformed response"));
    await expect(oldRead).rejects.toMatchObject({ name: "AbortError" }); expect(rejected).not.toHaveBeenCalled();
  });
  it("does not accept an already-expired successful session response", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ ...session, expires_at: "2000-01-01T00:00:00Z" })));
    await expect(new WorkbenchApi().session()).rejects.toMatchObject({ code: "session_expired", status: 401 });
  });
});


it("preserves producer quality outcomes independently of legacy review normalization", () => {
  const job = parseJob({ id: "j", studyId: "s1", number: 8, query: "质量状态", days: 30, status: "complete", createdAt: "2026-11-28T00:00:00Z", reviewStatus: "needs_revision", synthesisStatus: "insufficient_evidence" }, "s1");
  expect(job.reviewOutcome).toBe("needs_revision"); expect(job.synthesisOutcome).toBe("insufficient_evidence");
});


describe("safe administration projections", () => {
  it("uses a confirmed member response and rejects a different target as uncertain", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({ member: { ...member, daily_generation_limit: 8, active_job_limit: 2 } })).mockResolvedValueOnce(json({ member: { ...member, user_id: "other" } }));
    vi.stubGlobal("fetch", fetcher); const api = new WorkbenchApi(); await api.session();
    expect(await api.updateMember("a", { daily_generation_limit: 7, active_job_limit: 1 })).toMatchObject({ user_id: "a", daily_generation_limit: 8, active_job_limit: 2 });
    await expect(api.updateMember("a", { daily_generation_limit: 7 })).rejects.toMatchObject({ uncertain: true });
  });
  it("preserves the historical day and already-net charge, without manufacturing missing counts or copying private fields", async () => {
    const payload = { day: "2026-11-27", usage: [{ userId: "not-first-page", githubLogin: "historical-user", day: "2026-11-27", accepted: 4, charged: 3, refunded: 1, succeeded: 2, active: 99, query: "private query", report: "private report" }] };
    const fetcher = vi.fn().mockResolvedValue(json(payload)); vi.stubGlobal("fetch", fetcher); const api = new WorkbenchApi(); const result = await api.adminUsage("2026-11-27");
    expect(result.day).toBe("2026-11-27"); expect(result.items[0].usage.charged).toBe(3); expect(result.items[0].usage.failed).toBeUndefined();
    expect(result.items[0]).toMatchObject({ userId: "not-first-page", githubLogin: "historical-user" }); expect(JSON.stringify(result)).not.toMatch(/active|private/);
    expect(fetcher.mock.calls[0][0]).toBe("/api/admin/research/usage?day=2026-11-27");
  });
  it("rejects a missing or mismatched day and invalid calendar dates instead of calling them today", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json({ usage: [] })).mockResolvedValueOnce(json({ day: "2026-11-28", usage: [] })));
    const api = new WorkbenchApi(); await expect(api.adminUsage("2026-11-27")).rejects.toMatchObject({ code: "invalid_response" }); await expect(api.adminUsage("2026-11-27")).rejects.toMatchObject({ code: "invalid_response" });
    expect(validUsageDay("2026-02-30")).toBe(false); expect(validUsageDay("2026-11-27")).toBe(true);
  });
  it("projects only queue metadata, preserves missing durations, and follows the actual audit cursor", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(json({ total: 1, jobs: [{ id: "job", studyId: "study", userId: "owner", githubLogin: "owner-name", status: "running", waitSeconds: 12.5, runningSeconds: null, query: "private", model: "private" }] }))
      .mockResolvedValueOnce(json({ events: [{ id: "evt", action: "member.update", userId: "admin", actorType: "member", actorGithubLogin: "admin-name", targetUserId: "target", targetGithubLogin: "target-name", query: "private", exception: "private" }], total: 101, next_offset: 100 }));
    vi.stubGlobal("fetch", fetcher); const api = new WorkbenchApi(); const queue = await api.queue();
    expect(queue.items[0]).toMatchObject({ waitSeconds: 12.5, runningSeconds: null, githubLogin: "owner-name" }); expect(JSON.stringify(queue)).not.toContain("private");
    const audit = await api.audit(50); expect(audit.nextOffset).toBe(100); expect(audit.items[0]).toMatchObject({ userId: "admin", targetUserId: "target", actorType: "member" }); expect(JSON.stringify(audit)).not.toContain("private");
    expect(fetcher.mock.calls[1][0]).toBe("/api/admin/audit?limit=50&offset=50");
  });
  it("notifies permission rejection for admin requests so cached management data can be cleared", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: { code: "admin_required" } }, 403)));
    const api = new WorkbenchApi(), rejected = vi.fn(); api.onSessionRejected = rejected; await expect(api.members()).rejects.toMatchObject({ status: 403 }); expect(rejected).toHaveBeenCalledOnce();
  });
});


it("distinguishes the website's explicit pre-acceptance readiness rejection from unknown generation outcomes", async () => {
  const error = (code: string) => json({ detail: { code, message: "研究服务暂不可接收新的生成，请稍后重试。" } }, 503);
  const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(error("not_ready")).mockResolvedValueOnce(error("not_ready"))
    .mockResolvedValueOnce(error("service_unavailable")).mockResolvedValueOnce(error("not_ready"));
  vi.stubGlobal("fetch", fetcher); const api = new WorkbenchApi(); await api.session();
  await expect(api.generate("s1", "原研究问题", 30, "generation-key")).rejects.toMatchObject({ code: "not_ready", status: 503, uncertain: false });
  await expect(api.retry("s1", "j1", "retry-key")).rejects.toMatchObject({ code: "not_ready", uncertain: false });
  await expect(api.generate("s1", "原研究问题", 30, "generation-key")).rejects.toMatchObject({ code: "service_unavailable", uncertain: true });
  await expect(api.updateMember("a", { daily_generation_limit: 7 })).rejects.toMatchObject({ code: "not_ready", uncertain: true });
  expect(fetcher).toHaveBeenCalledTimes(5);
});

const receiptJob = { id: "accepted", studyId: "s1", number: 1, query: "已受理的问题", days: 30, status: "queued", createdAt: study.createdAt };
describe("bounded research quality projection", () => {
  const quality = { bodyProduced: true, evidence: { papersRetrieved: 2, papersRead: 1, directSources: 1, relatedSources: 1 }, missingRequirements: ["minimal_validation"], reasonCodes: ["missing_output"], nextActions: [{ action: "adjust_terms", label: "调整检索词" }], issues: [], issuesTruncated: false };
  const sufficient = { ...quality, qualityStatus: "sufficient", missingRequirements: [], reasonCodes: [], nextActions: [] };
  it.each(["sufficient", "limited", "insufficient", "unavailable", "unknown"])("preserves %s, short title and the full original query separately", qualityStatus => {
    const query = "完整原提问，不能被短标题替换。".repeat(30);
    const result = parseJob({ ...receiptJob, status: "complete", query, title: "😀".repeat(33), quality: { ...(qualityStatus === "sufficient" ? sufficient : quality), qualityStatus }, report: { html: "/api/research/studies/s1/jobs/accepted/report.html" } }, "s1");
    expect(result.query).toBe(query); expect([...result.title!]).toHaveLength(32);
    expect(result.qualityStatus).toBe(qualityStatus); expect(result.quality?.qualityStatus).toBe(qualityStatus);
    expect(result.report?.html).toContain("/accepted/report.html");
    if (qualityStatus !== "unknown") expect(result.evidence).toEqual(quality.evidence);
  });
  it.each([undefined, null, [], "sufficient", {}, { qualityStatus: "sufficient" }, { ...quality, qualityStatus: "sufficient", evidence: { ...quality.evidence, papersRead: true } }])("does not infer sufficient from legacy flags or malformed quality %j", value => {
    const result = parseJob({ ...receiptJob, status: "complete", quality: value, synthesisStatus: "generated", reviewStatus: "approved" }, "s1");
    expect(result.qualityStatus).toBe("unknown"); expect(result.bodyProduced).toBeNull();
  });
  it.each([
    { version: 1, status: "sufficient", bodyProduced: false, evidence: { papersRetrieved: 0, papersRead: 0, directSources: 0, relatedSources: 0 }, missingRequirements: ["research_questions"], reasonCodes: ["question_unanswered"], nextActions: [] },
    { bodyProduced: false }, { bodyProduced: null }, { bodyProduced: undefined },
    { missingRequirements: ["research_questions"] },
    { evidence: { ...quality.evidence, directSources: 0 } },
    { evidence: { papersRetrieved: 0, papersRead: 0, directSources: 0, relatedSources: 0 } },
    ...["no_papers", "no_papers_read", "papers_not_cited_in_body", "paper_reading_unavailable", "empty_synthesis", "invalid_citations", "no_direct_evidence", "related_only_pr", "question_unanswered", "missing_output", "review_not_approved", "source_limited", "budget_exhausted", "source_unavailable", "model_unavailable", "missing_requirements", "insufficient_evidence", "review_rejected", "unavailable", "deadline_exceeded", "unknown_failure"].map(code => ({ reasonCodes: [code] })),
  ])("fails closed for contradictory sufficient quality %j", overrides => {
    const result = parseJob({ ...receiptJob, status: "complete", quality: { ...sufficient, ...overrides } }, "s1");
    expect(result.qualityStatus).toBe("unknown"); expect(result.quality?.qualityStatus).toBe("unknown");
    expect(result.bodyProduced).toBeNull(); expect(result.evidence).toEqual({});
    expect(result.missingRequirements).toEqual([]); expect(result.reasonCodes).toEqual([]); expect(result.nextActions).toEqual([]);
  });
  it("preserves sufficient with direct PR evidence and no papers", () => {
    const evidence = { papersRetrieved: 0, papersRead: 0, directSources: 1, relatedSources: 0 };
    const result = parseJob({ ...receiptJob, quality: { ...sufficient, evidence } }, "s1");
    expect(result.qualityStatus).toBe("sufficient"); expect(result.bodyProduced).toBe(true); expect(result.evidence).toEqual(evidence);
  });
  it("bounds arrays and excludes unknown action payloads from projected metadata", () => {
    const result = parseJob({ ...receiptJob, quality: { ...quality, qualityStatus: "limited", missingRequirements: Array.from({ length: 20 }, (_, index) => `output_${index}_` + "x".repeat(1000)), nextActions: [{ action: "auto_paid_retry", label: "自动重跑" }, { action: "expand_days", label: "扩大时间范围", url: "https://evil.test", trace: "private trace" }] } }, "s1");
    expect(result.missingRequirements).toHaveLength(8); expect(result.missingRequirements?.every(value => value.length <= 128)).toBe(true);
    expect(result.nextActions).toEqual([{ action: "expand_days", label: "扩大时间范围" }]);
    expect(JSON.stringify(result.quality)).not.toMatch(/private|https/);
  });
});
describe("accepted submission receipt validation", () => {
  it.each(["generate", "retry", "createStudy"] as const)("keeps %s uncertain after a malformed 2xx receipt", async method => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({ id: "incomplete" }, 202)));
    const api = new WorkbenchApi(); await api.session();
    const operation = method === "generate" ? api.generate("s1", "原参数", 30, "original")
      : method === "retry" ? api.retry("s1", "failed", "original") : api.createStudy("原名称", "", "original");
    await expect(operation).rejects.toMatchObject({ uncertain: true, status: 200, code: "invalid_response", message: expect.stringMatching(/无法解析.*尚未确认/) });
  });
  it.each(["generate", "retry"] as const)("preserves a specific field-validation error from %s", async method => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({ ...receiptJob, report: { html: "/wrong-report.html" } })));
    const api = new WorkbenchApi(); await api.session();
    await expect(method === "generate" ? api.generate("s1", "原参数", 30, "same") : api.retry("s1", "failed", "same"))
      .rejects.toMatchObject({ uncertain: true, status: 200, code: "invalid_report_path" });
  });
  it("leaves invalid identifiers, missing CSRF, and explicit 4xx rejections definite", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(json(session)).mockResolvedValueOnce(json({ detail: { code: "quota_exceeded" } }, 429))
      .mockResolvedValueOnce(new Response("invalid JSON", { status: 400 })); vi.stubGlobal("fetch", fetcher);
    const api = new WorkbenchApi();
    await expect(api.generate("s1", "原参数", 30, "same")).rejects.toMatchObject({ uncertain: false, status: 401 });
    await expect(api.retry("../s1", "failed", "same")).rejects.toMatchObject({ uncertain: false }); expect(fetcher).not.toHaveBeenCalled();
    await api.session();
    await expect(api.generate("s1", "原参数", 30, "same")).rejects.toMatchObject({ uncertain: false, status: 429 });
    await expect(api.retry("s1", "failed", "same")).rejects.toMatchObject({ uncertain: false, status: 400 });
  });
});

describe("request deadlines and real cancellation", () => {
  const drain = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
  it.each(["fetch", "blob", "json"] as const)("times out a stalled %s even if it ignores abort", async stage => {
    vi.useFakeTimers();
    const response = stage === "blob" ? new Response("", { headers: { "content-type": "text/html" } }) : json(study);
    if (stage === "blob") response.blob = vi.fn(() => new Promise<Blob>(() => {}));
    if (stage === "json") response.json = vi.fn(() => new Promise(() => {}));
    vi.stubGlobal("fetch", vi.fn(() => stage === "fetch" ? new Promise<Response>(() => {}) : Promise.resolve(response)));
    const api = new WorkbenchApi();
    const result = (stage === "json" ? api.study("s1") : api.report("s1", "j1", "html")).catch(error => error);
    await drain(); await vi.advanceTimersByTimeAsync(14_999);
    let settled = false; void result.then(() => { settled = true; }); await drain(); expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1); const error = await result;
    expect(error).toBeInstanceOf(TimeoutError); expect(error).toMatchObject({ name: "TimeoutError", code: "timeout", status: 0, uncertain: false });
    expect(error.message).toBe(stage === "json" ? "请求超时，请稍后重试。" : "读取报告文件超时，请检查网络后重试。");
    expect(isTimeout(error)).toBe(true); expect(isAbort(error)).toBe(false); expect(vi.getTimerCount()).toBe(0);
  });
  it.each(["fetch", "blob", "json"] as const)("classifies an external abort during %s as cancellation and removes listeners", async stage => {
    vi.useFakeTimers(); let internal!: AbortSignal;
    const response = stage === "blob" ? new Response("", { headers: { "content-type": "text/html" } }) : json(study);
    if (stage === "blob") response.blob = () => new Promise<Blob>(() => {});
    if (stage === "json") response.json = () => new Promise(() => {});
    vi.stubGlobal("fetch", vi.fn((_path, options) => { internal = options.signal; return stage === "fetch" ? new Promise<Response>(() => {}) : Promise.resolve(response); }));
    const controller = new AbortController(), api = new WorkbenchApi();
    const result = (stage === "json" ? api.study("s1", controller.signal) : api.report("s1", "j1", "html", controller.signal)).catch(error => error);
    await drain(); const remove = vi.spyOn(internal, "removeEventListener"); controller.abort(); const error = await result;
    expect(error).toMatchObject({ name: "AbortError" }); expect(isAbort(error)).toBe(true); expect(isTimeout(error)).toBe(false);
    expect(remove).toHaveBeenCalledWith("abort", expect.any(Function)); expect(vi.getTimerCount()).toBe(0);
  });
  it.each(["fetch", "json"] as const)("marks a write %s deadline uncertain at 30 seconds", async stage => {
    vi.useFakeTimers();
    const response = json(receiptJob); response.json = () => new Promise(() => {});
    vi.stubGlobal("fetch", vi.fn().mockResolvedValueOnce(json(session)).mockImplementationOnce(() => stage === "fetch" ? new Promise(() => {}) : Promise.resolve(response)));
    const api = new WorkbenchApi(); await api.session(); const result = api.generate("s1", "原问题", 30, "original-key").catch(error => error);
    await drain(); await vi.advanceTimersByTimeAsync(30_000);
    const error = await result;
    expect(error).toBeInstanceOf(TimeoutError); expect(error).toMatchObject({ code: "timeout", status: 0, uncertain: true, message: "请求超时，提交结果尚未确认。请检查本次提交结果，不要新建另一次生成。" });
    expect(isAbort(error)).toBe(false); expect(vi.getTimerCount()).toBe(0);
  });
  it("gives external cancellation priority over a simultaneous deadline", async () => {
    vi.useFakeTimers(); vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    const controller = new AbortController(), api = new WorkbenchApi(), result = api.study("s1", controller.signal).catch(error => error);
    vi.advanceTimersByTime(15_000); controller.abort(); expect(isAbort(await result)).toBe(true);
    expect(isTimeout(new WorkbenchError("timeout", "timeout"))).toBe(true);
  });
});
