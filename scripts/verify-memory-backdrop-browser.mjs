/**
 * Native pointer/keyboard regression for a built workbench with an isolated, read-only API fixture.
 * MEMORY_TEST_ORIGIN=http://127.0.0.1:5228 (never a production origin).
 * PLAYWRIGHT_MODULE_PATH may point to an existing Playwright index.mjs; no lockfile change is needed.
 * MEMORY_TEST_WIDTH optionally selects one of 1440/2560/390 for a focused run.
 * MEMORY_TEST_OUTPUT must be a new directory. The fixture supplies ready/not_enabled/failed scenarios
 * through /api/__qa/scenario/:name, like the local memory-drawer acceptance fixture.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const origin = new URL(process.env.MEMORY_TEST_ORIGIN || 'http://127.0.0.1:5228');
assert.ok(origin.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(origin.hostname), 'Use an isolated loopback preview');
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE_PATH
  ? pathToFileURL(resolve(process.env.PLAYWRIGHT_MODULE_PATH)).href : 'playwright');
const viewports = [[1440, 900], [2560, 1175], [390, 844]].filter(([width]) =>
  !process.env.MEMORY_TEST_WIDTH || width === Number(process.env.MEMORY_TEST_WIDTH));
assert.ok(viewports.length, 'Choose a supported viewport width');
const output = resolve(process.env.MEMORY_TEST_OUTPUT || `.qa/memory-backdrop-${Date.now()}`);
await mkdir(output, { recursive: false });
const browser = await chromium.launch({ headless: true });
const checks = [], errors = [], writes = [], blockedExternal = [];
const button = (page, name) => page.getByRole('button', { name, exact: true });
const input = page => page.getByRole('textbox', { name: '消息', exact: true });
const dialog = page => page.getByRole('dialog', { name: '我的记忆', exact: true });
const hash = bytes => createHash('sha256').update(bytes).digest('hex');

async function snapshot(page) {
  return page.evaluate(() => {
    const root = document.querySelector('.wb-agent-workspace');
    const backdrop = document.querySelector('.wb-agent-memory-backdrop');
    const s = getComputedStyle(backdrop);
    return {
      open: root.dataset.memoryOpen, theme: document.documentElement.dataset.theme,
      sidebarInert: root.querySelector('.wb-agent-sidebar').hasAttribute('inert'),
      splitInert: root.querySelector('.wb-agent-split').hasAttribute('inert'),
      headerInert: document.querySelector('header')?.hasAttribute('inert'),
      backdropInert: !!backdrop.closest('[inert], [aria-hidden="true"]'),
      hover: backdrop.matches(':hover'), active: backdrop.matches(':active'), focusVisible: backdrop.matches(':focus-visible'),
      background: s.backgroundColor, borderWidth: s.borderWidth, borderRadius: s.borderRadius,
      boxShadow: s.boxShadow, pointerEvents: s.pointerEvents, outline: s.outline,
      draft: root.querySelector('textarea').value,
      activeLabel: document.activeElement?.getAttribute('aria-label'), activeText: document.activeElement?.textContent?.trim(),
      activeTag: document.activeElement?.tagName,
      focusInert: !!document.activeElement?.closest('[inert], [hidden]'),
      focusInDialog: !!root.querySelector('[role="dialog"]')?.contains(document.activeElement),
      activeFocusVisible: document.activeElement?.matches(':focus-visible'),
      overflow: document.documentElement.scrollWidth > innerWidth,
    };
  });
}
async function settled(page) {
  await page.locator('.wb-agent-memory-drawer').evaluate(el => Promise.all(el.getAnimations().map(a => a.finished.catch(() => {}))));
}
async function openMemory(page, status, width) {
  if (width < 1024) await button(page, '打开项目与对话').click();
  const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/agent/memories');
  await button(page, '我的记忆').click();
  assert.equal((await response).status(), status);
  await dialog(page).waitFor();
  await dialog(page).getByText('正在加载长期记忆…', { exact: true }).waitFor({ state: 'hidden' });
  await settled(page);
}
async function assertClosed(page, width, draft) {
  await dialog(page).waitFor({ state: 'hidden' });
  await page.waitForFunction(() => document.activeElement?.tagName !== 'BODY' && !document.activeElement?.closest('[inert], [hidden]'));
  const state = await snapshot(page);
  assert.equal(state.open, 'false');
  assert.equal(state.sidebarInert, width < 1024, 'closed mobile sidebar keeps its own inert state');
  assert.equal(state.splitInert, false);
  assert.equal(state.headerInert, false);
  assert.equal(state.draft, draft);
  assert.equal(state.focusInert, false);
  if (width < 1024) assert.equal(state.activeTag, 'TEXTAREA');
  else assert.equal(state.activeText, '我的记忆');
  await button(page, '如何把一个研究方向拆成可验证的问题？').click();
  await page.getByRole('dialog', { name: '替换现有草稿' }).getByRole('button', { name: '替换现有草稿', exact: true }).click();
  await input(page).press('End'); await input(page).pressSequentially('（未发送）');
  assert.equal(await input(page).inputValue(), '如何把一个研究方向拆成可验证的问题？（未发送）');
  if (width >= 1024) {
    await button(page, '折叠侧栏').click();
    assert.equal(await page.locator('.wb-agent-workspace').getAttribute('data-sidebar-collapsed'), 'true');
    await button(page, '展开侧栏').click();
    assert.equal(await page.locator('.wb-agent-workspace').getAttribute('data-sidebar-collapsed'), 'false');
  }
}
async function pointerStates(page, label, save) {
  const overlay = await page.locator('.wb-agent-memory-backdrop').boundingBox();
  const drawer = await dialog(page).boundingBox();
  const surface = await page.locator('.wb-agent-memory-drawer').boundingBox();
  const panelPoint = { x: drawer.x + drawer.width / 2, y: drawer.y + drawer.height / 2 };
  const leftPoint = { x: (overlay.x + surface.x) / 2, y: overlay.y + overlay.height / 2 };
  const exposed = surface.x - overlay.x > 32;
  await page.mouse.move(panelPoint.x, panelPoint.y, { steps: 5 });
  const rest = await snapshot(page);
  // Compare the exposed interior; the workspace's rounded clipping edge can rasterize differently on repaint.
  const clip = exposed ? { x: overlay.x + 16, y: overlay.y + 16, width: Math.floor(surface.x - overlay.x - 32), height: Math.floor(overlay.height - 32) } : undefined;
  const restPixels = clip ? hash(await page.screenshot({ clip })) : null;
  if (save) await page.screenshot({ path: resolve(output, `${label}-panel.png`) });
  await page.mouse.move(exposed ? leftPoint.x : drawer.x + 8, leftPoint.y, { steps: 8 });
  const hover = await snapshot(page);
  const hoverPixels = clip ? hash(await page.screenshot({ clip })) : null;
  if (save) await page.screenshot({ path: resolve(output, `${label}-hover.png`) });
  const states = { rest, hover, exposed, clip, restPixels, hoverPixels };
  // Save the failing native state and images before asserting, so the old build is a useful control.
  await writeFile(resolve(output, `${label}-pointer.json`), JSON.stringify(states, null, 2) + '\n');
  if (exposed) {
    assert.equal(hover.hover, true);
    assert.equal(await page.evaluate(p => document.elementFromPoint(p.x, p.y)?.classList.contains('wb-agent-memory-backdrop'), leftPoint), true);
    assert.equal(hover.background, rest.background, 'memory backdrop becomes opaque on hover');
    assert.equal(hoverPixels, restPixels, 'exposed backdrop pixels change on pointer enter');
    const pointerDown = page.evaluate(() => new Promise(resolve => document.addEventListener('pointerdown', event =>
      resolve({ backdrop: event.target instanceof Element && event.target.classList.contains('wb-agent-memory-backdrop'), button: event.button }),
    { once: true, capture: true })));
    await page.mouse.down();
    states.pointerDown = await pointerDown;
    states.pressed = await snapshot(page);
    assert.deepEqual(states.pointerDown, { backdrop: true, button: 0 }, 'native pointer down reaches the backdrop');
    // The modal focus guard may clear the browser's :active flag when it returns focus inside.
    assert.equal(states.pressed.open, 'true');
    assert.equal(states.pressed.background, rest.background);
    assert.equal(states.pressed.borderWidth, '0px');
    if (save) await page.screenshot({ path: resolve(output, `${label}-pressed.png`) });
    // Release over the panel: this exercises :active without triggering the close click yet.
    await page.mouse.move(panelPoint.x, panelPoint.y, { steps: 8 }); await page.mouse.up();
  } else {
    assert.equal(hover.hover, false, 'the full-width mobile panel covers its backdrop');
    await page.mouse.move(panelPoint.x, panelPoint.y, { steps: 8 });
  }
  states.returned = await snapshot(page);
  assert.equal(states.returned.open, 'true');
  assert.equal(states.returned.hover, false);
  for (const state of [rest, hover, states.returned, ...(states.pressed ? [states.pressed] : [])]) {
    assert.equal(state.background, 'rgba(20, 39, 31, 0.5)');
    assert.equal(state.borderWidth, '0px'); assert.equal(state.borderRadius, '0px'); assert.equal(state.boxShadow, 'none');
    assert.equal(state.pointerEvents, 'auto'); assert.equal(state.backdropInert, false);
    assert.equal(state.sidebarInert, true); assert.equal(state.splitInert, true); assert.equal(state.headerInert, true);
    assert.equal(state.overflow, false);
  }
  await button(page, '关闭我的记忆').press('Shift+Tab');
  assert.equal((await snapshot(page)).activeText, '刷新记忆');
  await page.keyboard.press('Tab');
  states.keyboard = await snapshot(page);
  assert.equal(states.keyboard.activeLabel, '关闭我的记忆'); assert.equal(states.keyboard.focusInDialog, true);
  assert.equal(states.keyboard.activeFocusVisible, true); assert.equal(states.keyboard.focusVisible, false);
  assert.equal(states.keyboard.background, rest.background);
  await writeFile(resolve(output, `${label}-pointer.json`), JSON.stringify(states, null, 2) + '\n');
  if (save) await page.screenshot({ path: resolve(output, `${label}-keyboard.png`) });
  return { exposed, stablePixels: exposed ? hoverPixels === restPixels : null, states };
}

try {
  for (const [width, height] of viewports) for (const theme of ['light', 'dark']) {
    for (const [scenario, status] of [['not_enabled', 503], ['ready', 200], ['failed', 500]]) {
      const ctx = await browser.newContext({ viewport: { width, height }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai', serviceWorkers: 'block' });
      await ctx.addInitScript(t => localStorage.setItem('sage-research-theme', t), theme);
      await ctx.route('**/*', route => {
        const request = route.request(), url = new URL(request.url());
        if (url.origin !== origin.origin) { blockedExternal.push(url.origin); return route.abort(); }
        if (!['GET', 'HEAD'].includes(request.method())) { writes.push({ method: request.method(), path: url.pathname }); return route.abort(); }
        return route.continue();
      });
      const page = await ctx.newPage(); page.on('pageerror', error => errors.push(error.message));
      page.setDefaultTimeout(5000);
      const label = `${width}-${theme}-${scenario}`;
      try {
        await page.goto(new URL(`/api/__qa/scenario/${scenario}`, origin).href);
        await input(page).waitFor();
        assert.equal((await snapshot(page)).theme, theme);
        let pointer;
        const methods = width >= 1024 ? ['button', 'escape', 'backdrop'] : ['button', 'escape'];
        for (const method of methods) for (let cycle = 1; cycle <= 2; cycle++) {
          const draft = `保留草稿-${label}-${method}-${cycle}`;
          await input(page).fill(draft); await openMemory(page, status, width);
          if (!pointer) pointer = await pointerStates(page, label, scenario === 'not_enabled');
          if (method === 'button') await button(page, '关闭我的记忆').click();
          else if (method === 'escape') await button(page, '关闭我的记忆').press('Escape');
          else {
            const box = await dialog(page).boundingBox();
            const backdrop = await page.locator('.wb-agent-memory-backdrop').boundingBox();
            await page.mouse.click((backdrop.x + box.x) / 2, backdrop.y + 80);
          }
          await assertClosed(page, width, draft);
          checks.push({ width, height, theme, scenario, method, cycle, stablePixels: pointer.stablePixels,
            draft: true, restoredFocus: true, backgroundIsolation: true, examples: true, nativeTyping: true });
        }
      } finally { await ctx.close(); }
    }
  }
  assert.deepEqual(writes, [], 'no business write requests'); assert.deepEqual(errors, [], 'no application errors');
  const result = { passed: checks.length, checks, writes, errors, blockedExternal: [...new Set(blockedExternal)], browserVersion: browser.version() };
  await writeFile(resolve(output, 'checks.json'), JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify({ output, passed: checks.length, writes: writes.length, errors: errors.length, browserVersion: browser.version() }));
} catch (error) {
  await writeFile(resolve(output, 'failure.json'), JSON.stringify({ error: String(error), checks, writes, errors }, null, 2) + '\n');
  throw error;
} finally { await browser.close(); }
