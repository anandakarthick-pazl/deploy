// Packworx: validation on every Add form, as the logged-in test account.
//
// Two kinds of test, both from forms.json:
//   - "empty form is rejected": click Save on the empty form and expect each
//     of the form's required-field messages;
//   - checks: enter one bad value (an invalid email, a too-short number, a
//     name of only spaces…) and expect the form to show its message for it.
// Either way the form must stay open and send nothing to the API. Nothing is
// ever saved: the read-only guard answers any write the page attempts, and a
// write reaching for the API fails the test, because it means the form let
// bad data through.
const { test, expect, cfg } = require('../fixtures');
const { joinUrl, screenshot } = require('../../lib/common');
const { forms: FORMS, checks: CHECKS } = require('./forms.json');

const url = p => joinUrl(cfg.base_url, p);
const escapeRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const expected = (testInfo, text) => testInfo.annotations.push({ type: 'expected', description: text });
const apiHost = cfg.api_base_url ? new URL(cfg.api_base_url).host : null;
const FORM = Object.fromEntries(FORMS.map(f => [f.name, f]));

// "/valid email/i" in forms.json is a regular expression, anything else
// the message text.
const message = s => {
  const m = /^\/(.*)\/([a-z]*)$/.exec(s);
  return m ? new RegExp(m[1], m[2]) : s;
};
const describe = s => /^\/.*\/[a-z]*$/.test(s) ? `a message matching ${s}` : `"${s}"`;

// "*name": the form's only name-like input, for forms whose field names vary.
const field = (page, name) => page.locator(name.startsWith('*')
  ? `main input[name*="${name.slice(1)}" i]:visible`
  : `main [name="${name}"]:visible`).first();

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {});
}

async function openForm(page, f) {
  await page.goto(url(f.href));
  await settle(page);
  await expect(page, 'the saved login no longer works').not.toHaveURL(/\/login/);
  const add = page.locator('main a:visible, main button:visible')
    .filter({ hasText: new RegExp(`^\\s*\\+?\\s*${escapeRe(f.add)}\\s*$`) }).first();
  await expect(add, `"${f.add}" button not found`).toBeVisible();
  await add.click();
  if (f.option) {
    await page.getByRole('button', { name: f.option, exact: true })
      .or(page.getByRole('menuitem', { name: f.option, exact: true })).first().click();
  }
  await settle(page);
  return page.getByRole('button', { name: f.save || 'Save', exact: true }).first();
}

// Saves and checks the form stayed put and nothing reached the API.
async function saveAndExpect(page, guard, save, messages) {
  const before = page.url();
  const sent = guard.blocked.length;
  await save.click();
  for (const m of messages) {
    await expect.soft(page.getByText(message(m)).filter({ visible: true }).first(), `${describe(m)} did not appear`).toBeVisible({ timeout: 5_000 });
  }
  const writes = guard.blocked.slice(sent).filter(b => apiHost && new URL(b.split(' ')[1]).host === apiHost);
  expect(writes, 'the form sent a save request to the API').toEqual([]);
  expect(page.url(), 'the form closed or moved on').toBe(before);
}

test.describe.configure({ mode: 'parallel' });

for (const f of FORMS) {
  test(`Form: ${f.name} — empty form is rejected`, { tag: '@flowlogin' }, async ({ page, guard, pageErrors }, testInfo) => {
    expected(testInfo, `Saving the empty ${f.name} form shows: ${f.required.join('; ')}. The form stays open and nothing is saved.`);
    let save;
    await test.step(`Open ${f.href} and click "${f.add}"${f.option ? ` → "${f.option}"` : ''}`, async () => {
      save = await openForm(page, f);
      await expect(save, `"${f.save || 'Save'}" button not found`).toBeVisible();
    });
    await test.step(`Click "${f.save || 'Save'}" without filling anything in`, async () => {
      await saveAndExpect(page, guard, save, f.required);
      await screenshot(page, testInfo, `form-${f.name}-empty`);
    });
    expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
  });
}

for (const c of CHECKS) {
  const f = FORM[c.form];
  test(`Form: ${f.name} — ${c.what} is rejected`, { tag: '@flowlogin' }, async ({ page, guard, pageErrors }, testInfo) => {
    expected(testInfo, `Entering ${c.what} (${JSON.stringify(c.value)}) in ${f.name} → ${c.field.replace('*', '')} and saving shows ${describe(c.error)}; nothing is saved.`);
    let save;
    await test.step(`Open ${f.href} and click "${f.add}"${f.option ? ` → "${f.option}"` : ''}`, async () => {
      save = await openForm(page, f);
    });
    await test.step(`Enter ${JSON.stringify(c.value)} in ${c.field.replace('*', '')}`, async () => {
      await field(page, c.field).fill(c.value);
    });
    await test.step(`Click "${f.save || 'Save'}"`, async () => {
      await saveAndExpect(page, guard, save, [c.error]);
      await screenshot(page, testInfo, `form-${f.name}-${c.field}`);
    });
    expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
  });
}
