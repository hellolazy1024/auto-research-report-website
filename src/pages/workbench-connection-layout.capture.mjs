// Local browser regression: start Vite with VITE_WORKBENCH_MODE=enabled.
// RESEARCH_UI_PLAYWRIGHT_PATH=/path/to/playwright node src/pages/workbench-connection-layout.capture.mjs
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.RESEARCH_UI_PLAYWRIGHT_PATH || 'playwright');
const stamp = '2026-12-04T08:00:00Z';
const project = { id: 'demo-project', name: 'ACL Graph', description: '', createdAt: stamp, updatedAt: stamp, reportCount: 0, activeJobCount: 0 };
const sessions = [
  { sessionId: 'demo-session', studyId: project.id, title: '新对话', memoryMode: 'confirm_first', createdAt: stamp },
  { sessionId: 'demo-ideas', studyId: project.id, title: '图推理的研究思路', memoryMode: 'confirm_first', createdAt: stamp },
  { sessionId: 'demo-standalone', studyId: null, title: '本周论文阅读计划', memoryMode: 'confirm_first', createdAt: stamp },
];
sessions.push(...Array.from({ length: 30 }, (_, i) => ({
  ...sessions[0], sessionId: 'history-' + i, title: '历史对话 ' + i,
})));
const reportPath = '/api/research/studies/demo-project/jobs/demo-report/report.html';
const report = {
  id: 'demo-report', reportId: 'demo-report', studyId: project.id, projectId: project.id,
  projectName: project.name, conversationId: 'legacy-conversation', conversationName: '历史研究',
  status: 'complete', deleteState: 'none', number: 1, query: '已生成的连接回归报告', days: 30,
  createdAt: stamp, report: { html: reportPath, json: reportPath.replace(/html$/, 'json') },
  userReadableUntil: '2099-01-01T00:00:00Z',
};
const messages = Array.from({ length: 30 }, (_, i) => ({
  messageId: 'message-' + i, turnId: 'turn-' + i, sessionId: sessions[0].sessionId, role: 'user',
  body: '对话历史 ' + i, createdAt: stamp, references: [], sourceRefs: [],
}));
const draft = { projectId: project.id, query: '已接受的生成任务', days: 30 };
const accepted = {
  ...draft, draft, toolName: 'research_query', sessionId: sessions[0].sessionId,
  callId: 'accepted-call', turnId: 'accepted-turn', createdAt: Date.parse(stamp) / 1000,
  status: 'confirmed', jobId: 'in-progress-job', jobStatus: 'queued', reportReady: false,
};
const usage = {
  track1: { timezone: 'Asia/Shanghai', day: '2026-12-04', resetsAt: '2026-12-04T16:00:00Z', dailyGenerationLimit: 5, activeJobLimit: 1, charged: 0, refunded: 0, succeeded: 0, failed: 0, active: 0 },
  track2: { timezone: 'UTC', day: '2026-12-04', resetsAt: '2026-12-05T00:00:00Z', currency: 'USD', configured: true, state: 'ready',
    limits: { turns: 100, tokens: 1000000, costNusd: 5000000000, activeExecutions: 1, activeStreams: 2, burst60s: 5 },
    used: { turns: 0, tokens: 0, costNusd: 0, activeExecutions: 0, activeStreams: 0, burst60s: 0 }, remaining: { turns: 100, tokens: 1000000, costNusd: 5000000000, activeExecutions: 1, activeStreams: 2, burst60s: 5 } },
};
const login = { authenticated: true, csrf_token: 'local-visual-fixture', expires_at: '2099-01-01T00:00:00Z', member: {
  user_id: 'demo-owner', username: 'demo', display_name: '演示账号', auth_provider: 'local', github_id: null, github_login: null,
  is_admin: false, status: 'active', daily_generation_limit: 5, active_job_limit: 1, authz_version: 2, role: 'researcher',
} };
const browser = await chromium.launch({ ...(process.env.RESEARCH_UI_BROWSER ? { channel: process.env.RESEARCH_UI_BROWSER } : {}), headless: true });
try {
  for (const [width, height] of [[1920, 1040], [1440, 900], [1440, 768], [1440, 640]]) {
    const context = await browser.newContext({ viewport: { width, height }, serviceWorkers: 'block', locale: 'zh-CN' });
    try {
      const page = await context.newPage();
      page.setDefaultTimeout(8000);
      let offline = false, releaseValidation, legacy = false;
      const writes = [];
      await page.route('**/api/**', async route => {
        const { pathname } = new URL(route.request().url());
        if (route.request().method() !== 'GET') writes.push(pathname);
        let data;
        if (pathname === '/api/session') {
          if (releaseValidation) await releaseValidation.promise;
          if (offline) return route.abort('failed');
          const { authz_version, ...legacyMember } = login.member;
          data = { ...login, member: { ...(legacy ? legacyMember : login.member), is_admin: true } };
        } else if (pathname === '/api/agent/usage') data = usage;
        else if (pathname === '/api/agent/sessions') data = { sessions, total: sessions.length, hasMore: false };
        else if (pathname === '/api/agent/sessions/demo-session/research-cards') data = { sessionId: 'demo-session', cards: [accepted] };
        else if (pathname.endsWith('/settings')) data = { use_reports: true, use_notes: true, use_global_memory: false, use_public_daily: true };
        else if (pathname === '/api/agent/sessions/demo-session') data = { ...sessions[0], messages };
        else if (pathname === '/api/research/studies') data = { studies: [project], total: 1, offset: 0, limit: 20 };
        else if (pathname.endsWith('/usage')) data = { ...usage.track1, accepted: 1 };
        else if (pathname === '/api/research/reports/demo-report') data = report;
        else if (pathname === '/api/research/studies/demo-project/jobs') data = { jobs: [report], total: 1, offset: 0, limit: 20 };
        else if (pathname === reportPath) {
          return route.fulfill({ contentType: 'text/html; charset=utf-8', body: '<h1>报告原文正文</h1>' + '<p>用于验证阅读位置的正文。</p>'.repeat(80) });
        } else if (pathname === reportPath.replace(/html$/, 'json')) {
          data = { title: report.query, sections: [{ title: '报告结构化正文', paragraphs: Array.from({ length: 80 }, (_, i) => '报告段落 ' + i) }] };
        } else data = { items: [], jobs: [], reports: [], conversations: [], total: 0, limit: 20, offset: 0, next_cursor: null };
        await route.fulfill({ json: data });
      });
      const base = process.env.RESEARCH_UI_BASE_URL || 'http://127.0.0.1:5173';
      const research = '/#/research?project=demo-project&session=demo-session';
      await page.goto(base + research + '&job=demo-report&tab=original');
      const composer = page.getByRole('textbox', { name: '消息', exact: true });
      const send = page.locator('.wb-agent-send');
      const notice = page.locator('.workbench > .wb-notice').filter({ hasText: '已暂停新的操作' });
      await composer.waitFor();
      await composer.fill('keep this unsent draft');
      const card = page.getByRole('region', { name: '研究进度' }).filter({ hasText: draft.query });
      await card.waitFor({ state: 'attached' });
      await page.getByText('报告段落 0', { exact: true }).waitFor();
      const reader = page.locator('.wb-report-panel-body-agent > [role="tabpanel"]:visible');
      const scrollers = [page.locator('.wb-agent-sidebar-scroll'), page.locator('.wb-message-history')];
      async function scrollPositions(readerOpen, set = false) {
        const regions = readerOpen ? [...scrollers, reader] : scrollers;
        assert.equal(await page.evaluate(() => window.scrollY), 0);
        return Promise.all(regions.map(region => region.evaluate((el, set) => {
          if (set) el.scrollTop = 100;
          return { top: el.scrollTop, range: el.scrollHeight - el.clientHeight, overflow: getComputedStyle(el).overflowY };
        }, set)));
      }
      const measure = () => page.evaluate(() => {
        const rect = selector => {
          const r = document.querySelector(selector).getBoundingClientRect();
          return { top: r.top, bottom: r.bottom, height: r.height };
        };
        return { workspace: rect('.wb-agent-workspace'), composer: rect('.wb-agent-compose-area'),
          send: rect('.wb-agent-send'), viewport: document.documentElement.clientHeight };
      });
      const bounds = async () => {
        const m = await measure();
        assert.ok(m.workspace.top >= 0 && m.workspace.bottom <= m.viewport + 0.5, JSON.stringify(m));
        assert.ok(m.composer.height > 0 && m.send.height > 0 && m.composer.bottom <= m.workspace.bottom + 0.5 && m.send.bottom <= m.workspace.bottom + 0.5, JSON.stringify(m));
        assert.equal(await composer.inputValue(), 'keep this unsent draft');
        return m;
      };
      for (const readerOpen of [true, false]) {
        const workspace = page.locator('.wb-agent-workspace');
        if ((await workspace.getAttribute('data-reader-open')) !== String(readerOpen)) {
          await page.getByRole('button', { name: readerOpen ? '打开报告栏' : '收起报告栏', exact: true }).click();
        }
        assert.equal(await workspace.getAttribute('data-reader-open'), String(readerOpen));
        const baseline = await bounds();
        assert.equal(await card.getByRole('status').textContent(), '排队中');
        const initialScroll = await scrollPositions(readerOpen, true);
        for (const m of initialScroll) {
          assert.match(m.overflow, /^(auto|scroll)$/);
          assert.ok(m.range >= 100 && m.top === 100, JSON.stringify(initialScroll));
        }
        const assertPreserved = async () => {
          assert.deepEqual((await scrollPositions(readerOpen)).map(m => m.top), initialScroll.map(m => m.top));
          assert.equal(await card.getByRole('status').textContent(), '排队中');
          if (readerOpen) {
            assert.ok(page.url().includes('job=demo-report'), page.url());
            assert.equal(await page.getByText('报告段落 0', { exact: true }).count(), 1);
          }
        };
        for (let i = 0; i < 2; i++) {
          offline = true;
          await page.evaluate(() => window.dispatchEvent(new Event('focus')));
          await notice.waitFor();
          const during = await bounds();
          assert.ok(during.workspace.height < baseline.workspace.height, 'banner must consume workspace height');
          assert.equal(await send.isDisabled(), true, 'existing write pause must remain');
          assert.equal(await workspace.getAttribute('data-reader-open'), String(readerOpen));
          await assertPreserved();
          let resume;
          releaseValidation = { promise: new Promise(resolve => { resume = resolve; }) };
          await notice.getByRole('button', { name: '重试', exact: true }).click();
          try {
            await notice.getByRole('button', { name: '正在检查…', exact: true }).waitFor();
            await bounds();
            assert.equal(await send.isDisabled(), true);
            await assertPreserved();
          } finally {
            // First retry stays offline; the following retry recovers.
            releaseValidation = undefined;
            resume();
          }
          await notice.getByRole('button', { name: '重试', exact: true }).waitFor();
          await assertPreserved();
          offline = false;
          await notice.getByRole('button', { name: '重试', exact: true }).click();
          await notice.waitFor({ state: 'hidden' });
          await page.waitForFunction(() => !document.querySelector('.wb-agent-send').disabled);
          const recovered = await bounds();
          await assertPreserved();
          assert.ok(Math.abs(recovered.workspace.height - baseline.workspace.height) <= 1, 'workspace must recover its original height');
        }
      }
      assert.deepEqual(writes, [], 'auth interruption must not duplicate or cancel accepted work');
      if (width === 1440 && height === 768) {
        for (const [path, heading] of [['archives', '已归档报告'], ['admin', '管理后台']]) {
          await page.goto(base + '/#/research/' + path);
          await page.getByRole('heading', { name: heading, level: 1, exact: true }).waitFor();
          assert.equal(await page.locator('.workbench').evaluate(el => getComputedStyle(el).display), 'block');
        }
        legacy = true;
        await page.goto(base + '/#/research');
        await page.reload();
        await page.locator('[data-workbench-view="research"] > .wb-workspace-layout').waitFor();
        assert.equal(await page.locator('.workbench').evaluate(el => getComputedStyle(el).display), 'block');
      }
    } finally { await context.close(); }
  }
} finally { await browser.close(); }
console.log('Connection banner layout regression guard passed');
