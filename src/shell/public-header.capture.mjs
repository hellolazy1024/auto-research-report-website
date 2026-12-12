// Real browser layout guard; start Vite with VITE_WORKBENCH_MODE=enabled.
// RESEARCH_UI_PLAYWRIGHT_PATH=/path/to/playwright node src/shell/public-header.capture.mjs
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.RESEARCH_UI_PLAYWRIGHT_PATH || 'playwright');
const browser = await chromium.launch({
  ...(process.env.RESEARCH_UI_BROWSER ? { channel: process.env.RESEARCH_UI_BROWSER } : {}),
  headless: true, ignoreDefaultArgs: ['--hide-scrollbars'],
});
const longName = 'Long account name for header regression 01234567890123456789';
const login = { authenticated: true, csrf_token: 'local-fixture', expires_at: '2099-01-01T00:00:00Z', member: {
  user_id: 'demo-owner', username: 'long-account', display_name: longName, auth_provider: 'local',
  github_id: null, github_login: null, is_admin: false, status: 'active',
  daily_generation_limit: 5, active_job_limit: 1, authz_version: 2, role: 'researcher',
} };
const base = process.env.RESEARCH_UI_BASE_URL || 'http://127.0.0.1:5173';
try {
  for (const width of [1920, 1801, 1800, 1441, 1440, 1280, 1024, 768, 602, 601, 600, 390, 360]) {
    for (const authenticated of [false, true]) {
      const theme = authenticated ? 'dark' : 'light';
      const context = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: theme, locale: 'zh-CN', serviceWorkers: 'block' });
      try {
        const page = await context.newPage();
        const errors = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.addInitScript(value => localStorage.setItem('sage-research-theme', value), theme);
        await page.route('**/api/session', route => route.fulfill({ json: authenticated ? login : { authenticated: false } }));
        for (const route of ['#/reports', '#/reports/2026-11-11']) {
          await page.goto(base + '/' + route);
          const account = page.locator(authenticated ? '.site-header .wb-header-account > summary' : '.site-header a.wb-header-signin');
          await account.waitFor();
          await page.waitForFunction(theme => document.documentElement.dataset.theme === theme, theme);
          await page.evaluate(() => document.fonts.ready);
          // Force a classic vertical scrollbar rather than relying on overlay scrollbars.
          await page.addStyleTag({ content: 'html { overflow-y: scroll !important; } html::-webkit-scrollbar { width: 15px; }' });
          const check = (selector, focus = false) => page.evaluate(({ selector, focus }) => {
            const root = document.documentElement, el = document.querySelector(selector);
            const rect = el.getBoundingClientRect(), style = getComputedStyle(el);
            const ring = focus ? Math.max(0, parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset)) : 0;
            return { client: root.clientWidth, scroll: root.scrollWidth, left: rect.left - ring, right: rect.right + ring,
              top: rect.top - ring, bottom: rect.bottom + ring, height: root.clientHeight,
              focused: el.matches(':focus-visible'), ring, outlineStyle: style.outlineStyle };
          }, { selector, focus });
          const label = width + ' ' + theme + ' ' + route;
          const assertBounds = (m, name) => {
            assert.ok(m.scroll <= m.client, label + ' document overflow: ' + JSON.stringify(m));
            assert.ok(m.left >= -0.5 && m.right <= m.client + 0.5 && m.top >= -0.5 && m.bottom <= m.height + 0.5,
              label + ' ' + name + ' clipped: ' + JSON.stringify(m));
          };
          assertBounds(await check('.site-header .site-header-actions'), 'actions');
          const selector = authenticated ? '.site-header .wb-header-account > summary' : '.site-header a.wb-header-signin';
          assertBounds(await check(selector), 'account');
          if (width >= 600 && width <= 602) assert.ok(await page.evaluate(() => document.documentElement.clientWidth < innerWidth), label + ' classic scrollbar required');
          for (let n = 0; n < 40 && !(await account.evaluate(el => el.matches(':focus-visible'))); n++) await page.keyboard.press('Tab');
          const focused = await check(selector, true);
          assert.ok(focused.focused && focused.ring > 0 && !['none', 'hidden'].includes(focused.outlineStyle), label + ' keyboard focus ring missing');
          assertBounds(focused, 'keyboard focus');
          if (authenticated) {
            await page.keyboard.press('Enter');
            await page.locator('.site-header .wb-account-menu').waitFor();
            assertBounds(await check('.site-header .wb-account-menu'), 'open menu');
            await page.keyboard.press('Escape');
            assert.equal(await account.evaluate(el => el.parentElement.open), false);
          }
          const scrollY = await page.evaluate(() => {
            const shell = document.querySelector('.site-shell-root');
            shell.style.minHeight = '150vh';
            window.scrollTo({ top: 150, behavior: 'instant' });
            return window.scrollY;
          });
          assert.ok(scrollY > 0, label + ' document did not scroll');
          const headerTop = await page.locator('.site-header').evaluate(el => el.getBoundingClientRect().top);
          assert.ok(Math.abs(headerTop) <= 0.5, label + ' header did not stick: ' + headerTop);
        }
        assert.deepEqual(errors, []);
      } finally { await context.close(); }
    }
  }
} finally { await browser.close(); }
console.log('Public header browser regression guard passed');
