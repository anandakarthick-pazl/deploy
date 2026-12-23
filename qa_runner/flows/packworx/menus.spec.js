// Packworx: every sidebar menu, as the logged-in test account.
//
// One test per menu in menus.json: start on the dashboard, click the menu in
// the sidebar (expanding its section if needed), check the page loads with a
// heading and no errors, then open its Add/New form — without saving. Where
// the Add button opens a choice menu ("options"), every choice is opened in
// turn; "opens" names text that only appears once the form is up (for pages
// that open an in-page builder rather than a new page or dialog). The
// read-only guard holds back anything the pages try to write.
const { test, expect, cfg } = require('../fixtures');
const { joinUrl, screenshot } = require('../../lib/common');
const MENUS = require('./menus.json');

const url = p => joinUrl(cfg.base_url, p);
const escapeRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const sidebar = page => page.locator('aside, nav').filter({ has: page.locator('a[data-tour^="nav:"]') }).first();
const expected = (testInfo, text) => testInfo.annotations.push({ type: 'expected', description: text });

// Collapsed sidebar sections don't render their links; open them until the
// menu shows up. Only chevrons inside the sidebar are clicked.
async function menuLink(page, href) {
  const link = page.locator(`a[data-tour="nav:${href}"]`);
  for (let i = 0; i < 8 && !(await link.isVisible().catch(() => false)); i++) {
    const closed = sidebar(page).locator('button:has(svg.lucide-chevron-right)');
    if (!(await closed.count())) break;
    await closed.first().click();
  }
  return link;
}

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {});
}

async function openFromSidebar(page, m) {
  await page.goto(url('/dashboard'));
  await settle(page);
  await expect(page, 'the saved login no longer works').not.toHaveURL(/\/login/);
  const link = await menuLink(page, m.href);
  await expect(link, `"${m.name}" is not in the sidebar`).toBeVisible();
  await link.click();
  await expect(page).toHaveURL(new RegExp(`${escapeRe(m.href)}(\\?|$)`));
  await settle(page);
}

// Clicks Add (and a choice, if given) and checks a form came up.
async function openAddForm(page, m, choice) {
  const add = page.locator('main a:visible, main button:visible')
    .filter({ hasText: new RegExp(`^\\s*\\+?\\s*${escapeRe(m.add)}\\s*$`) }).first();
  await expect(add, `"${m.add}" button not found on ${m.name}`).toBeVisible();
  const before = page.url();
  await add.click();
  if (choice) {
    const option = page.getByRole('button', { name: choice, exact: true })
      .or(page.getByRole('menuitem', { name: choice, exact: true })).first();
    await expect(option, `"${choice}" is not in the "${m.add}" menu`).toBeVisible();
    await option.click();
  }
  await settle(page);
  const label = choice ? `"${m.add}" → "${choice}"` : `"${m.add}"`;
  if (m.opens) {
    await expect(page.getByText(m.opens).first(), `${label} did not show "${m.opens}"`).toBeVisible();
  } else {
    // An Add button opens a new page or a dialog with a form.
    const opened = page.url() !== before
      || await page.locator('[role=dialog]:visible, form:visible').first().isVisible().catch(() => false);
    expect(opened, `${label} opened neither a page nor a form`).toBeTruthy();
  }
  await expect(page, `${label} redirected to an error page`).not.toHaveURL(/\/error\//);
}

test('Sidebar shows every known menu', { tag: '@flowlogin' }, async ({ page }, testInfo) => {
  expected(testInfo, `All ${MENUS.length} known menus are in the sidebar.`);
  await test.step('Open the dashboard and expand every sidebar section', async () => {
    await page.goto(url('/dashboard'));
    await settle(page);
    for (const m of MENUS) await menuLink(page, m.href);
  });
  await test.step('Compare the sidebar with the known menu list', async () => {
    const shown = await page.locator('a[data-tour^="nav:"]').evaluateAll(as => as.map(a => a.getAttribute('data-tour').slice(4)));
    const known = MENUS.map(m => m.href);
    for (const extra of shown.filter(h => !known.includes(h))) {
      testInfo.annotations.push({ type: 'warning', description: `new menu not in menus.json yet: ${extra}` });
    }
    await screenshot(page, testInfo, 'sidebar');
    expect(known.filter(h => !shown.includes(h)), 'menus missing from the sidebar').toEqual([]);
  });
});

for (const m of MENUS) {
  test(`Menu: ${m.name}`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
    const choices = m.options || [null];
    expected(testInfo, `${m.name} opens from the sidebar with its heading and no errors`
      + (m.add ? `; "${m.add}"${m.options ? ` → ${m.options.join(' / ')}` : ''} opens the form.` : '.'));

    await test.step(`Click "${m.name}" in the sidebar`, async () => {
      await openFromSidebar(page, m);
    });
    await test.step('Check the page loaded', async () => {
      await expect(page, `${m.name} redirected to an error page`).not.toHaveURL(/\/error\//);
      await expect(page.locator('main h1, main h2, h1').first(), `${m.name} shows no heading`).toBeVisible();
      await screenshot(page, testInfo, m.href);
      expect(pageErrors, `uncaught JavaScript errors on ${m.name}`).toEqual([]);
    });
    if (!m.add) return;

    for (const [i, choice] of choices.entries()) {
      const label = choice ? `Click "${m.add}" → "${choice}" (not saved)` : `Click "${m.add}" (not saved)`;
      await test.step(label, async () => {
        if (i > 0) await openFromSidebar(page, m);
        await openAddForm(page, m, choice);
        await screenshot(page, testInfo, `${m.href}-add${choice ? `-${choice}` : ''}`);
        expect(pageErrors, `uncaught JavaScript errors after ${label}`).toEqual([]);
      });
    }
  });
}
