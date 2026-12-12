// Local-only visual fixture. Install Playwright separately and set its module path.
// VITE_WORKBENCH_MODE=enabled npm run dev, then:
// RESEARCH_UI_PLAYWRIGHT_PATH=/path/to/playwright node src/pages/research-ui-polish.capture.mjs before|after
import { createRequire } from 'node:module';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.RESEARCH_UI_PLAYWRIGHT_PATH || 'playwright');
const phase = process.argv[2] || 'after';
assert.ok(['before', 'after'].includes(phase));
const output = resolve('docs/screenshots/research-ui-polish');
await mkdir(output, { recursive: true });
const stamp = '2026-12-04T08:00:00Z';
const project = { id: 'demo-project', name: 'ACL Graph', description: '', createdAt: stamp, updatedAt: stamp, reportCount: 0, activeJobCount: 0 };
const sessions = [
  { sessionId: 'demo-session', studyId: project.id, title: '新对话', memoryMode: 'confirm_first', createdAt: stamp },
  { sessionId: 'demo-ideas', studyId: project.id, title: '图推理的研究思路', memoryMode: 'confirm_first', createdAt: stamp },
  { sessionId: 'demo-standalone', studyId: null, title: '本周论文阅读计划', memoryMode: 'confirm_first', createdAt: stamp },
];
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
const browser = await chromium.launch({ channel: process.env.RESEARCH_UI_BROWSER || 'msedge', headless: true });
const results = [];
try {
  for (const [name, width, height, theme] of [
    ['1440-light', 1440, 900, 'light'], ['1440-dark', 1440, 900, 'dark'],
    ['1280', 1280, 800, 'light'], ['1024', 1024, 768, 'light'], ['390-mobile', 390, 844, 'light'],
  ]) {
    const context = await browser.newContext({ viewport: { width, height }, colorScheme: theme, locale: 'zh-CN', timezoneId: 'America/Los_Angeles', serviceWorkers: 'block' });
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(theme => localStorage.setItem('sage-research-theme', theme), theme);
    await page.route('**/api/**', async route => {
      const url = new URL(route.request().url());
      let data;
      if (url.pathname === '/api/session') data = login;
      else if (url.pathname === '/api/agent/usage') data = usage;
      else if (url.pathname === '/api/agent/sessions') data = { sessions, total: sessions.length, hasMore: false };
      else if (url.pathname.endsWith('/research-cards')) data = { sessionId: 'demo-session', cards: [] };
      else if (url.pathname.endsWith('/settings')) data = { use_reports: true, use_notes: true, use_global_memory: false, use_public_daily: true };
      else if (/\/agent\/sessions\/[^/]+$/.test(url.pathname)) data = { ...sessions.find(item => url.pathname.endsWith(item.sessionId)), messages: [] };
      else if (url.pathname === '/api/research/studies') data = { studies: [project], total: 1, offset: 0, limit: 20 };
      else if (url.pathname.endsWith('/usage')) data = { ...usage.track1, accepted: 0 };
      else data = { items: [], jobs: [], reports: [], conversations: [], total: 0, limit: 20, offset: 0 };
      await route.fulfill({ json: data });
    });
    await page.goto('http://127.0.0.1:5173/#/research?project=demo-project&session=demo-session');
    await page.getByRole('heading', { name: '从一个研究问题开始' }).waitFor();
    await page.getByRole('textbox', { name: phase === 'before' ? 'Agent 消息' : '消息' }).waitFor();
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: resolve(output, `${phase}-${name}.png`) });
    if (phase === 'after') {
      const dimensions = await page.evaluate(() => {
        const luminance = color => color.match(/[\d.]+/g).slice(0, 3).map(Number).map(value => value / 255).map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4).reduce((sum, value, index) => sum + value * [.2126, .7152, .0722][index], 0);
        const primary = getComputedStyle(document.querySelector('.wb-agent-new-actions > .wb-agent-primary'));
        const contrast = (a, b) => (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
        return {
          pageOverflow: document.documentElement.scrollHeight > innerHeight || document.documentElement.scrollWidth > innerWidth,
          width: document.querySelector('.wb-agent-workspace').getBoundingClientRect().width,
          reader: getComputedStyle(document.querySelector('.wb-agent-reader')).display,
          primaryContrast: contrast(luminance(primary.color), luminance(primary.backgroundColor)),
        };
      });
      assert.equal(dimensions.pageOverflow, false, `${name}: page must not scroll`);
      assert.ok(dimensions.width >= width - 50, `${name}: workbench should fill the viewport`);
      assert.ok(dimensions.primaryContrast >= 4.5, `${name}: primary text contrast`);
      assert.equal(dimensions.reader !== 'none', width >= 1440, `${name}: report defaults`);
      assert.equal(await page.getByText('Track 1 Deep Research', { exact: true }).count(), 0);
      await page.getByRole('button', { name: '如何把一个研究方向拆成可验证的问题？', exact: true }).click();
      assert.equal(await page.getByRole('textbox', { name: phase === 'before' ? 'Agent 消息' : '消息' }).inputValue(), '如何把一个研究方向拆成可验证的问题？');
      await page.getByRole('button', { name: width >= 1440 ? '收起报告栏' : '打开报告栏', exact: true }).click();
      if (width < 1440) {
        await page.getByRole('button', { name: '关闭报告栏', exact: true }).click();
      }
      if (width < 1024) {
        await page.getByRole('button', { name: '打开项目与对话', exact: true }).click();
        await page.getByRole('dialog', { name: '项目与对话', exact: true }).waitFor();
      } else {
        await page.getByRole('button', { name: '折叠侧栏', exact: true }).click();
        assert.equal(await page.locator('.wb-agent-workspace').getAttribute('data-sidebar-collapsed'), 'true');
        await page.getByRole('button', { name: '展开侧栏', exact: true }).click();
      }
      await page.getByRole('button', { name: '项目操作：ACL Graph', exact: true }).click();
      await page.getByRole('menuitem', { name: '删除项目', exact: true }).click();
      await page.getByRole('alertdialog', { name: '确认删除' }).waitFor();
      await page.getByRole('button', { name: '取消删除', exact: true }).click();
      assert.deepEqual(errors, [], `${name}: no browser errors`);
      results.push({ name, ...dimensions, checks: 'layout, examples, report toggle, sidebar toggle, project menu, delete confirmation, quota absence', errors });
    }
    await context.close();
  }
  await writeFile(resolve(output, `${phase}-checks.json`), JSON.stringify(results, null, 2) + '\n');
} finally { await browser.close(); }
console.log(`Captured ${phase}: 5 local mock screenshots`);
