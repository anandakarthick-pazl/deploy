// Packworx: list, view and edit pages, as the logged-in test account.
//
// From pages.json, for each module:
//   List   — the table shows the expected columns; a search with no match
//            shows the empty message; a search for the first record finds it;
//            the Filters panel opens; long lists page forward.
//   View   — clicking the first record opens its view page with the same data.
//   Edit   — the view page's Edit opens the edit form filled in with the
//            record; clearing the required field and saving shows the
//            validation message; Cancel leaves without saving.
// View and edit need a record: when the test account has none for a module
// the test is skipped with the reason, and shows as Blocked in the report.
// Nothing is saved — the read-only guard answers any write, and a write that
// reaches for the API fails the test.
const { test, expect, cfg } = require('../fixtures');
const { joinUrl, screenshot } = require('../../lib/common');
const { pages: PAGES } = require('./pages.json');

const url = p => joinUrl(cfg.base_url, p);
const escapeRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const expected = (testInfo, text) => testInfo.annotations.push({ type: 'expected', description: text });
const apiHost = cfg.api_base_url ? new URL(cfg.api_base_url).host : null;
const NO_RECORDS = 'the test account has no records in this module yet';

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {});
}

async function openList(page, p) {
  await page.goto(url(p.href));
  await settle(page);
  await expect(page, 'the saved login no longer works').not.toHaveURL(/\/login/);
  await expect(page.locator('main table').first(), `${p.name} shows no table`).toBeVisible();
}

const rows = page => page.locator('main table tbody tr').filter({ has: page.locator('td:nth-child(2)') });
const search = (page, p) => page.locator(`main input[placeholder="${p.search}"]:visible`).first();

// The first record's name: the first line of its NAME (or USER) column, else
// of the second column — what a person would search for and see on its page.
async function firstRecordKey(page) {
  const headers = (await page.locator('main table thead th').allInnerTexts()).map(h => h.trim().toUpperCase());
  let col = headers.findIndex(h => /NAME/.test(h));
  if (col < 0) col = headers.findIndex(h => /USER/.test(h));
  if (col < 0) col = 1;
  // A name cell can carry a badge ("Admin" + "Full access"): take its first text.
  const cell = rows(page).first().locator('td').nth(col);
  const text = await cell.evaluate(td => {
    const walker = document.createTreeWalker(td, NodeFilter.SHOW_TEXT);
    for (let n; (n = walker.nextNode());) if (n.textContent.trim()) return n.textContent;
    return td.innerText;
  });
  return text.trim();
}

// Writes the guard held back that were meant for the app's API.
const apiWrites = (guard, from = 0) =>
  guard.blocked.slice(from).filter(b => apiHost && new URL(b.split(' ')[1]).host === apiHost);

async function openFirstRecord(page, p) {
  await openList(page, p);
  test.skip(!(await rows(page).count()), NO_RECORDS);
  const key = await firstRecordKey(page);
  await rows(page).first().locator('td').nth(1).click();
  await settle(page);
  return key;
}

test.describe.configure({ mode: 'parallel' });

for (const p of PAGES) {
  test(`List: ${p.name} — table columns`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
    expected(testInfo, `${p.href} shows a table with the columns ${p.columns.join(', ')}.`);
    await test.step(`Open ${p.href}`, async () => {
      await openList(page, p);
    });
    await test.step('Compare the column headers', async () => {
      const headers = (await page.locator('main table').first().locator('thead th').allInnerTexts())
        .map(h => h.trim()).filter(Boolean);
      await screenshot(page, testInfo, `list-${p.href}`);
      expect(headers, 'the table columns changed').toEqual(p.columns);
    });
    expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
  });

  if (p.search) {
    test(`List: ${p.name} — search with no match`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
      expected(testInfo, `Searching for a value that matches nothing shows "${p.noMatch}"; clearing the search shows the list again.`);
      let before = 0;
      await test.step(`Open ${p.href}`, async () => {
        await openList(page, p);
        before = await rows(page).count();
      });
      await test.step('Search for "zzqx-no-such-record"', async () => {
        await search(page, p).fill('zzqx-no-such-record');
        await expect(page.getByText(p.noMatch, { exact: false }).first(), `"${p.noMatch}" did not appear`).toBeVisible();
        await expect(rows(page).filter({ hasNotText: p.noMatch }), 'records still listed').toHaveCount(0);
      });
      await test.step('Clear the search', async () => {
        await search(page, p).fill('');
        await expect(rows(page), 'the list did not come back').toHaveCount(before);
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });

    test(`List: ${p.name} — search finds a record`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
      expected(testInfo, 'Searching for the first record\'s name keeps that record in the list.');
      let key;
      await test.step(`Open ${p.href} and note the first record`, async () => {
        await openList(page, p);
        test.skip(!(await rows(page).count()), NO_RECORDS);
        key = await firstRecordKey(page);
      });
      await test.step(`Search for the first record's name`, async () => {
        testInfo.annotations.push({ type: 'info', description: `searched for "${key}"` });
        await search(page, p).fill(key);
        await settle(page);
        await expect(rows(page).filter({ hasText: key }).first(), `"${key}" is not in the results`).toBeVisible();
        await expect(page.getByText(p.noMatch).first()).toBeHidden();
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });
  }

  if (p.filters) {
    test(`List: ${p.name} — Filters panel`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
      expected(testInfo, `Filters opens "${p.filters}"; Apply Filters and Reset both work without errors.`);
      await test.step(`Open ${p.href}`, async () => {
        await openList(page, p);
      });
      await test.step('Click "Filters"', async () => {
        await page.getByRole('button', { name: 'Filters', exact: true }).click();
        await expect(page.getByText(p.filters, { exact: true }).first(), `"${p.filters}" did not open`).toBeVisible();
        await screenshot(page, testInfo, `filters-${p.href}`);
      });
      await test.step('Click "Apply Filters"', async () => {
        await page.getByRole('button', { name: 'Apply Filters', exact: true }).click();
        await settle(page);
        await expect(page.locator('main table').first()).toBeVisible();
      });
      await test.step('Open Filters again and click "Reset"', async () => {
        await page.getByRole('button', { name: 'Filters', exact: true }).click();
        await page.getByRole('button', { name: 'Reset', exact: true }).click();
        await settle(page);
        await expect(page.locator('main table').first()).toBeVisible();
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });
  }

  if (p.paged) {
    test(`List: ${p.name} — next page`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
      expected(testInfo, 'With more records than one page holds, Next shows the following records (21 onwards).');
      let first;
      await test.step(`Open ${p.href}`, async () => {
        await openList(page, p);
        const range = page.getByText(/^1–\d+ of \d+$/).first();
        await expect(range, 'no "1–20 of …" range shown').toBeVisible();
        const [, per, total] = /^1–(\d+) of (\d+)$/.exec((await range.innerText()).trim()).map(Number);
        test.skip(total <= per, 'only one page of records in the test account');
        first = await rows(page).first().innerText();
      });
      await test.step('Click "Next"', async () => {
        await page.getByRole('button', { name: /^Next( page)?$/ }).click();
        await settle(page);
        await expect(page.getByText(/^21–\d+ of \d+$/).first(), 'the range did not move to 21–…').toBeVisible();
        expect(await rows(page).first().innerText(), 'page 2 shows the same records').not.toBe(first);
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });
  }

  if (p.detail === 'dialog') {
    test(`View: ${p.name} — record details`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
      expected(testInfo, 'Clicking the first entry opens its details.');
      await test.step(`Open ${p.href} and click the first entry`, async () => {
        await openFirstRecord(page, p);
        await expect(page.getByRole('dialog').first(), 'no details opened').toBeVisible();
        await screenshot(page, testInfo, `view-${p.href}`);
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });
  }

  if (p.view) {
    test(`View: ${p.name} — record page`, { tag: '@flowlogin' }, async ({ page, pageErrors }, testInfo) => {
      expected(testInfo, `Clicking the first record opens its view page${typeof p.view === 'string' ? ` ("${p.view}")` : ''} showing that record; Back returns to the list.`);
      let key;
      await test.step(`Open ${p.href} and click the first record`, async () => {
        key = await openFirstRecord(page, p);
        await expect(page, 'the record did not open').not.toHaveURL(new RegExp(`${escapeRe(p.href)}$`));
        await expect(page, 'the record opened an error page').not.toHaveURL(/\/error\//);
      });
      await test.step('Check the page shows the record', async () => {
        if (typeof p.view === 'string') {
          await expect(page.locator('main h1, main h2').first()).toHaveText(p.view);
        }
        await expect.poll(async () => {
          const values = await page.locator('main input, main textarea').evaluateAll(es => es.map(e => e.value));
          return values.join('\n') + '\n' + await page.locator('main').innerText();
        }, { message: `the view page does not show "${key}"` }).toContain(key);
        await screenshot(page, testInfo, `view-${p.href}`);
      });
      await test.step('Click "Back"', async () => {
        const back = page.locator('main').getByRole('button', { name: 'Back', exact: true });
        test.skip(!(await back.count()), 'the view page has no Back button');
        await back.first().click();
        await expect(page).toHaveURL(new RegExp(`${escapeRe(p.href)}(\\?|$)`));
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });

    test(`Edit: ${p.name} — edit form`, { tag: '@flowlogin' }, async ({ page, guard, pageErrors }, testInfo) => {
      expected(testInfo, `Edit on the first record opens ${p.edit ? `"${p.edit}"` : 'the edit form'} filled in with that record`
        + (p.required ? `; clearing ${p.field} and saving shows "${p.required}"` : '') + '; Cancel leaves without saving.');
      let key;
      const sent = guard.blocked.length;
      await test.step(`Open the first record and click "Edit"`, async () => {
        key = await openFirstRecord(page, p);
        // The view page loads the record (and its buttons) after it opens.
        await expect.poll(async () => page.locator('main').innerText()
          + (await page.locator('main input').evaluateAll(es => es.map(e => e.value))).join('\n'),
        { message: `the view page does not show "${key}"` }).toContain(key);
        const edit = page.locator('main').getByRole('button', { name: 'Edit', exact: true })
          .or(page.locator('main').getByRole('link', { name: 'Edit', exact: true })).first();
        await edit.waitFor({ timeout: 5_000 }).catch(() => {});
        test.skip(!(await edit.count()), 'this record has no Edit option (a built-in record)');
        await edit.click();
        await settle(page);
        await expect(page, 'Edit did not open an edit page').toHaveURL(/edit/i);
      });
      await test.step('Check the form is filled in with the record', async () => {
        await expect(page.locator('main h1, main h2').first()).toHaveText(p.edit || /^Edit/);
        await expect.poll(async () => (await page.locator('main input:visible, main textarea:visible')
          .evaluateAll(es => es.map(e => e.value))).join('\n'),
        { message: `the edit form is not filled in with "${key}"` }).toContain(key);
        await expect(page.locator('main').getByRole('button', { name: 'Save', exact: true })).toBeVisible();
        await screenshot(page, testInfo, `edit-${p.href}`);
      });
      if (p.required) {
        await test.step(`Clear ${p.field} and click "Save" (not saved)`, async () => {
          const before = page.url();
          await page.locator(`main [name="${p.field}"]:visible`).first().fill('');
          await page.locator('main').getByRole('button', { name: 'Save', exact: true }).click();
          await expect(page.getByText(p.required).filter({ visible: true }).first(), `"${p.required}" did not appear`).toBeVisible();
          expect(page.url(), 'the form closed or moved on').toBe(before);
        });
      }
      await test.step('Click "Cancel"', async () => {
        const cancel = page.locator('main').getByRole('button', { name: 'Cancel', exact: true });
        if (await cancel.count()) {
          page.once('dialog', d => d.accept());
          await cancel.first().click();
          await settle(page);
          await expect(page, 'Cancel stayed on the edit page').not.toHaveURL(/edit/i);
        }
        expect(apiWrites(guard, sent), 'the edit form sent a save request to the API').toEqual([]);
      });
      expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
    });
  }
}
