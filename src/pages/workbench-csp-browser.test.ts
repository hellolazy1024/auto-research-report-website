// @vitest-environment node
/** Permanent production-build gate (requires local Edge):
 * VITE_WORKBENCH_MODE=enabled npm run build
 * WORKBENCH_CSP_BROWSER=1 npx vitest run src/pages/workbench-csp-browser.test.ts --maxWorkers=1
 * Uses only local synthetic API data; makes no provider/model calls.
 */
import { createServer, type Server, type ServerResponse } from "node:http";
import { readFile, readdir, mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import { chromium, type Browser } from "playwright-core";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { DEFAULT_PROJECT_SETTINGS } from "./workbench-agent-state";
import { NATURE_SKILLS } from "./workbench-agent-skills";
import {
  encodeSkillRunEvent, researchArtifactsFixture, skillRunArtifactFixture, skillRunEventFixture,
  skillRunManifestFixture, skillRunPartialFixture,
} from "./workbench-skill-runs-fixtures";
import type { Session } from "./workbench-api";

describe.skipIf(process.env.WORKBENCH_CSP_BROWSER !== "1")("production CSP / real Edge gate", () => {
  let browser: Browser, server: Server, origin: string, csp: string;
  let loggedIn = false, calls: { method: string; path: string; body: Record<string, unknown> }[] = [];
  let run = structuredClone(skillRunPartialFixture);
  const unexpected: string[] = [], results: unknown[] = [];
  const evidenceDir = process.env.ITEM60_EVIDENCE_DIR || path.join(os.tmpdir(), "item60-csp");
  const login: Session = { authenticated: true, csrf_token: "offline-csrf", expires_at: "2099-01-01T00:00:00Z", member: {
    user_id: "owner-A", username: "owner-A", display_name: "Owner", auth_provider: "local", github_id: null, github_login: null,
    is_admin: false, status: "active", authz_version: 1, role: "researcher", daily_generation_limit: 10, active_job_limit: 2,
  } };
  const stamp = "2026-12-10T00:00:00Z";
  const session = { sessionId: "s1", studyId: "p1", title: "会话 p1", memoryMode: "confirm_first", createdAt: stamp };
  const project = { id: "p1", name: "项目 p1", description: "", createdAt: stamp, updatedAt: stamp, reportCount: 0, activeJobCount: 0 };
  function json(response: ServerResponse, value: unknown, status = 200) {
    response.writeHead(status, { "Content-Type": "application/json" }); response.end(JSON.stringify(value));
  }
  beforeAll(async () => {
    // Read the actual production header. No duplicated policy that can drift or relax.
    const security = await readFile("server/src/research_workbench/security.py", "utf8");
    const block = security.match(/^CSP = \(([\s\S]*?)^\)/m)![1];
    csp = [...block.matchAll(/"[^"\n]*"/g)].map(match => JSON.parse(match[0])).join("");
    expect(csp).toContain("script-src 'self';"); expect(csp).not.toContain("'unsafe-eval'");
    const assets = (await readdir("dist/assets")).filter(name => name.endsWith(".js"));
    expect(assets.length).toBeGreaterThan(0);
    for (const file of assets) {
      const content = await readFile(path.join("dist/assets", file), "utf8");
      expect(/Error compiling schema|ajv\/dist\/2020|class Ajv|function Ajv/.test(content), file).toBe(false);
    }
    server = createServer(async (request, response) => {
      response.setHeader("Content-Security-Policy", csp);
      const pathname = new URL(request.url!, "http://local.test").pathname;
      try {
        if (pathname.startsWith("/api/") || pathname.startsWith("/auth/")) {
          let raw = ""; for await (const chunk of request) raw += chunk;
          const body = raw ? JSON.parse(raw) : {}, method = request.method!;
          calls.push({ path: pathname, method, body });
          if (["/api/session", "/auth/me"].includes(pathname)) return loggedIn ? json(response, login) : json(response, { detail: { code: "unauthenticated" } }, 401);
          if (pathname === "/api/research/studies") return json(response, { studies: [project], total: 1, offset: 0, limit: 20 });
          if (pathname.endsWith("/jobs")) return json(response, { jobs: [], total: 0, offset: 0, limit: 20 });
          if (pathname === "/api/agent/sessions") return json(response, { sessions: [session], hasMore: false, total: 1 });
          if (pathname === "/api/agent/sessions/s1") return json(response, { ...session, messages: [], turns: [] });
          if (pathname.endsWith("/settings")) return json(response, DEFAULT_PROJECT_SETTINGS);
          if (pathname === "/api/agent/local-files") return json(response, { files: [], total: 0, offset: 0, limit: 100 });
          if (pathname === "/api/agent/local-files/limits") return json(response, {
            limits: { singleFileBytes: { pdf: 1000000, txt: 1000000, md: 1000000, html: 1000000 }, accountBytes: 10000000, accountFiles: 100 },
            usage: { bytes: 0, files: 0 }, remaining: { bytes: 10000000, files: 100 },
          });
          if (pathname.endsWith("/research-cards")) return json(response, { sessionId: "s1", cards: [] });
          if (pathname === "/api/agent/usage") return json(response, {
            track1: { charged: 0, dailyGenerationLimit: 10, active: 0, activeJobLimit: 2, resetsAt: "2099-01-01T00:00:00Z" },
            track2: { configured: true, state: "ready", limits: { turns: 100, tokens: 10000, costNusd: 1000000, activeExecutions: 2, activeStreams: 2 },
              used: { turns: 0, tokens: 0, costNusd: 0, activeExecutions: 0, activeStreams: 0 }, resetsAt: "2099-01-01T00:00:00Z" },
          });
          if (pathname.endsWith("/evidence")) return json(response, { items: researchArtifactsFixture.evidence, nextCursor: null });
          if (pathname.endsWith("/judgments")) return json(response, { items: researchArtifactsFixture.judgments, nextCursor: null });
          if (pathname.endsWith("/mechanism-matrix")) return json(response, { items: researchArtifactsFixture.matrix });
          if (pathname.endsWith("/material-manifests")) return json(response, {
            ...skillRunManifestFixture, manifest: { ...skillRunManifestFixture.manifest!, query: body.query, mode: body.mode },
          }, 201);
          if (pathname.endsWith("/skill-runs") && method === "POST") {
            run = { ...structuredClone(skillRunPartialFixture), skillKey: body.skillKey, manifestId: body.manifestId }; return json(response, run, 202);
          }
          if (pathname.endsWith("/events")) {
            response.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
            // A real HTTP stream, split across writes, consumed by the production SSE client.
            const wire = encodeSkillRunEvent(skillRunEventFixture("run.phase", { phase: "causal_chain_reading" }, 6, 6))
              + encodeSkillRunEvent(skillRunEventFixture("run.heartbeat", { heartbeatAt: "2099-01-01T01:00:00Z" }, 7, 7))
              + encodeSkillRunEvent(skillRunEventFixture("artifact.updated", { artifactId: "reading-A", artifactRevision: 1, state: "partial" }, 8, 8))
              + encodeSkillRunEvent(skillRunEventFixture("run.terminal", { state: "completed", nextStage: null, errorCode: null }, 9, 9));
            run = { ...run, revision: 9, phase: "causal_chain_reading", heartbeatAt: "2099-01-01T01:00:00Z", state: "completed", nextStage: null, errorCode: null };
            response.write(wire.slice(0, 23)); response.end(wire.slice(23));
            return;
          }
          if (pathname.includes("/artifacts/")) return json(response, skillRunArtifactFixture);
          if (pathname.includes("/skill-runs/")) return json(response, run);
          unexpected.push(`${method} ${pathname}`); return json(response, { error: "unmocked route" }, 500);
        }
        if (pathname === "/__csp_probe") {
          response.writeHead(200, { "Content-Type": "text/html" }); response.end('<script src="/__csp_probe.js"></script>'); return;
        }
        if (pathname === "/__csp_probe.js") {
          response.writeHead(200, { "Content-Type": "text/javascript" });
          response.end('try { new Function("return 1")(); } catch (e) { window.probeError = e.name; }'); return;
        }
        // Edge requests this automatically even though the app declares no favicon.
        if (pathname === "/favicon.ico") { response.writeHead(204); response.end(); return; }
        const relative = decodeURIComponent(pathname).replace(/^\/+/, "") || "index.html";
        const file = path.resolve("dist", relative);
        if (!file.startsWith(path.resolve("dist") + path.sep)) throw new Error("Unsafe static path");
        const content = await readFile(file);
        const mime: Record<string, string> = { ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml", ".webp": "image/webp", ".png": "image/png", ".woff2": "font/woff2" };
        response.writeHead(200, { "Content-Type": mime[path.extname(file)] || "application/octet-stream" }); response.end(content);
      } catch (error) { unexpected.push(`${pathname}: ${String(error)}`); response.writeHead(500); response.end("Local gate server error"); }
    });
    await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
    const address = server.address(); if (!address || typeof address === "string") throw new Error("Missing local server address");
    origin = `http://127.0.0.1:${address.port}`;
    browser = await chromium.launch({ channel: "msedge", headless: true });
    await mkdir(evidenceDir, { recursive: true });
  }, 30_000);
  afterAll(async () => {
    if (browser) {
      await writeFile(path.join(evidenceDir, "strict-csp-results.json"), JSON.stringify({ browser: browser.version(), csp, results, unexpected }, null, 2));
      await browser.close();
    }
    server?.closeAllConnections();
    if (server) await new Promise<void>(resolve => server.close(() => resolve()));
  });
  async function observedPage() {
    const context = await browser.newContext({ bypassCSP: false, viewport: { width: 1440, height: 1000 } });
    await context.addInitScript(() => {
      const state = window as typeof window & { cspViolations: string[] };
      state.cspViolations = [];
      document.addEventListener("securitypolicyviolation", event => state.cspViolations.push(`${event.effectiveDirective}: ${event.blockedURI}`));
    });
    const page = await context.newPage(), errors: string[] = [], consoleCsp: string[] = [], notFound: string[] = [];
    page.on("pageerror", error => errors.push(`${error.name}: ${error.message}`));
    page.on("console", message => { if (/EvalError|Content Security Policy|violates.*directive|Error compiling schema/i.test(message.text())) consoleCsp.push(message.text()); });
    page.on("response", response => { if (response.status() === 404) notFound.push(response.url()); });
    const clean = async (name: string) => {
      const violations = await page.evaluate(() => (window as typeof window & { cspViolations: string[] }).cspViolations);
      const result = { name, errors, consoleCsp, violations, notFound };
      results.push(result);
      expect(result).toEqual({ name, errors: [], consoleCsp: [], violations: [], notFound: [] });
      expect(unexpected).toEqual([]);
    };
    return { page, context, clean };
  }
  it("proves the production header actively blocks string compilation (negative control)", async () => {
    const { page, context } = await observedPage();
    try {
      const response = await page.goto(`${origin}/__csp_probe`);
      expect(response!.headers()["content-security-policy"]).toBe(csp);
      await page.waitForFunction(() => (window as typeof window & { probeError: string }).probeError === "EvalError");
      expect(await page.evaluate(() => (window as typeof window & { cspViolations: string[] }).cspViolations)).toContain("script-src: eval");
      results.push({ name: "negative control", evalBlocked: true });
    } finally { await context.close(); }
  });
  it.each(["/research", "/reports/latest", "/topics"])("renders anonymous %s with no CSP, uncaught or 404 errors", async route => {
    loggedIn = false; calls = [];
    const { page, context, clean } = await observedPage();
    try {
      const response = await page.goto(`${origin}/#${route}`);
      expect(response!.headers()["content-security-policy"]).toBe(csp);
      if (route === "/research") {
        await page.locator("main .wb-login .wb-actions a").first().waitFor();
        expect(await page.locator("main").innerText()).not.toContain("正在打开研究查询…");
        expect(calls.some(call => call.path === "/api/session")).toBe(true);
      } else if (route === "/topics") await page.getByRole("heading", { name: "技术专题", exact: true }).waitFor();
      else await page.locator(".reader-v3 .reader-title-block").waitFor();
      await page.waitForLoadState("networkidle");
      await page.screenshot({ path: path.join(evidenceDir, `anonymous-${route.split("/").at(-1)}.png`) });
      await clean(`anonymous ${route}`);
    } finally { await context.close(); }
  }, 30_000);
  it.each(Object.entries(NATURE_SKILLS))("runs %s through manifest, all four API clients and real SSE under strict CSP", async (key, skill) => {
    loggedIn = true; calls = [];
    const { page, context, clean } = await observedPage();
    try {
      await page.goto(`${origin}/#/research?project=p1&session=s1`);
      await page.getByRole("button", { name: "会话 p1", exact: true }).waitFor();
      const input = page.getByRole("textbox", { name: "消息", exact: true });
      await input.fill(`@${skill.label} 分析这篇论文的机制与实验`);
      await page.getByRole("button", { name: "发送", exact: true }).click();
      await page.getByRole("region", { name: "材料确认清单", exact: true }).waitFor();
      expect(calls.filter(call => call.path.endsWith("/skill-runs"))).toHaveLength(0);
      const manifest = calls.find(call => call.path.endsWith("/material-manifests"))!;
      expect(manifest.body).toMatchObject({ mode: "local_skill", projectId: "p1" });
      expect(manifest.body.selections).toHaveLength(3);
      await page.getByRole("button", { name: "按以上材料和费用范围确认", exact: true }).click();
      await page.getByText(skillRunArtifactFixture.markdown, { exact: true }).waitFor();
      await page.getByText("2099-01-01T01:00:00Z", { exact: true }).waitFor();
      await page.getByText("causal_chain_reading", { exact: true }).waitFor();
      await page.getByText("已完成", { exact: true }).waitFor();
      expect(calls.find(call => call.path.endsWith("/skill-runs"))!.body.skillKey).toBe(key);
      for (const name of ["报告", "证据篮子", "机制矩阵与探新卡", "Skill 产物与运行"]) {
        await page.getByRole("tab", { name, exact: true }).click();
        await page.getByRole("tabpanel", { name, exact: true }).waitFor();
        if (name === "证据篮子") expect(await page.getByLabel("项目 p1 证据条数").innerText()).toBe("3");
        if (name === "机制矩阵与探新卡") {
          await page.getByRole("region", { name: "机制对照矩阵", exact: true }).waitFor();
          expect(await page.locator("[data-relation='supports']").count()).toBe(1);
          expect(await page.locator("[data-relation='unknown']").count()).toBe(1);
          await page.getByRole("button", { name: "探新卡", exact: true }).click();
          expect(await page.getByRole("textbox", { name: "判断内容", exact: true }).inputValue()).toBe(researchArtifactsFixture.judgments[0].claim);
        }
      }
      for (const suffix of ["/evidence", "/judgments", "/mechanism-matrix", "/material-manifests", "/skill-runs", "/events", "/artifacts/reading-A"]) {
        expect(calls.some(call => call.path.endsWith(suffix)), suffix).toBe(true);
      }
      expect(calls.some(call => call.path.endsWith("/turns"))).toBe(false);
      await page.screenshot({ path: path.join(evidenceDir, `skill-${key}.png`) });
      await clean(`Nature Skill ${key}`);
    } catch (error) {
      await page.screenshot({ path: path.join(evidenceDir, `failure-${key}.png`) });
      throw error;
    } finally { await context.close(); }
  }, 30_000);
});
