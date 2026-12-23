// Packworx: landing page → Register Company → a new company.
//
// The last test really creates a company (and its admin user) through the
// site, so this flow is marked `writes: true` in manifest.json and only runs
// when the suite allows flows that create data. Companies are named
// "E2E Test <date time>" so they are easy to find and remove. The admin email
// is on example.com, a reserved domain that never receives mail, so the
// credentials email the app sends goes nowhere.
const { test, expect, cfg } = require('../fixtures');
const { joinUrl, screenshot } = require('../../lib/common');

const url = p => joinUrl(cfg.base_url, p);
const expected = (testInfo, text) => testInfo.annotations.push({ type: 'expected', description: text });
const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);   // 20261223113005

async function openCompanyDetails(page) {
  await page.goto(url('/register'));
  await page.getByRole('button', { name: 'Continue with Free Trial' }).click();
  await expect(page.locator('input[name=company_name]')).toBeVisible();
}

// The agreement checkbox stays disabled until every agreement has been opened
// and scrolled to the end — read them the way a person would. The reader
// steps through them: "Next agreement" after each, "Done" on the last.
async function readAgreements(page) {
  const consent = page.locator('label').filter({ has: page.locator('input[type=checkbox]') }).first();
  await consent.locator('button[type=button]').first().click();
  const reader = page.getByRole('dialog');
  await expect(reader, 'the agreement reader did not open').toBeVisible();
  for (let doc = 0; doc < 10 && await reader.isVisible(); doc++) {
    const title = await reader.getAttribute('aria-label');
    const next = reader.getByRole('button', { name: /^(Next agreement|Done)$/ });
    const text = reader.locator('[tabindex="0"]').last();
    for (let tries = 0; tries < 40 && !(await next.isEnabled()); tries++) {
      await text.hover();
      await page.mouse.wheel(0, 4000);
      await page.waitForTimeout(150);
    }
    await expect(next, `"${title}" was not marked as read after scrolling to the end`).toBeEnabled();
    await next.click();
    await page.waitForTimeout(300);
  }
  await expect(reader, 'the agreement reader did not close').toBeHidden();
  return consent.locator('input[type=checkbox]');
}

// Serial, and no retry: a retried registration would create a second company.
test.describe.configure({ mode: 'serial', retries: 0 });

test('Landing page opens and links to company registration', { tag: '@flow' }, async ({ page, pageErrors }, testInfo) => {
  expected(testInfo, 'The landing page loads with the PackWorkx title; "Register Company" opens the plan step of /register.');
  const register = page.getByRole('link', { name: /Register (Your )?Company/i }).first();
  await test.step('Open the landing page', async () => {
    await page.goto(url('/'));
    await expect(page).toHaveTitle(/PackWorkx/i);
    await expect(register).toBeVisible();
    await screenshot(page, testInfo, 'landing');
  });
  await test.step('Click "Register Company"', async () => {
    await register.click();
    await expect(page).toHaveURL(/\/register$/);
    await expect(page.getByRole('button', { name: 'Continue with Free Trial' })).toBeVisible();
  });
  expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
});

test('Registration form rejects empty and invalid details', { tag: '@flow' }, async ({ page, pageErrors }, testInfo) => {
  expected(testInfo, 'Empty required fields and an invalid email/GSTIN show their error messages, and nothing is submitted.');
  const submit = page.getByRole('button', { name: /Register Company/i });
  await test.step('Open /register and choose "Continue with Free Trial"', async () => {
    await openCompanyDetails(page);
  });
  await test.step('Submit the empty form', async () => {
    await submit.click();
    for (const msg of ['Company name is required', 'Company email is required',
                       'Admin name is required', 'Admin email is required']) {
      await expect(page.getByText(msg), `"${msg}" should show for an empty form`).toBeVisible();
    }
  });
  await test.step('Enter an invalid email and GSTIN, submit again', async () => {
    await page.locator('input[name=company_email]').fill('not-an-email');
    await page.locator('input[name=gstin]').fill('12345');
    await submit.click();
    await expect(page.getByText('Invalid email address').first()).toBeVisible();
    await expect(page.getByText('Invalid GSTIN format')).toBeVisible();
    await screenshot(page, testInfo, 'register-validation');
    await expect(page, 'an invalid form must not leave the page').toHaveURL(/\/register$/);
  });
  expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
});

test('Register a new company on the free trial', { tag: '@flow' }, async ({ page, pageErrors }, testInfo) => {
  const company = `E2E Test ${stamp.slice(0, 8)} ${stamp.slice(8, 12)}`;
  const companyEmail = `e2e-company-${stamp}@example.com`;
  const adminEmail = `e2e-admin-${stamp}@example.com`;

  expected(testInfo, 'The company is registered (API success) and the app shows the login page or "Registration submitted!".');

  await test.step('Open /register and choose "Continue with Free Trial"', async () => {
    await openCompanyDetails(page);
  });
  await test.step(`Fill in company "${company}" and admin ${adminEmail}`, async () => {
    await page.locator('input[name=company_name]').fill(company);
    await page.locator('input[name=company_email]').fill(companyEmail);
    await page.locator('input[name=phone]').fill('+91-9000000000');
    await page.locator('input[name=admin_name]').fill('E2E Admin');
    await page.locator('input[name=admin_email]').fill(adminEmail);
  });
  await test.step('Read every agreement to the end and accept them', async () => {
    if (await page.locator('input[type=checkbox]').count()) {
      const agree = await readAgreements(page);
      await expect(agree, 'the agreement checkbox stayed disabled after reading').toBeEnabled();
      await agree.check();
    }
    await screenshot(page, testInfo, 'register-filled');
  });
  let body = {};
  await test.step('Click "Register Company"', async () => {
    const created = page.waitForResponse(r => r.request().method() === 'POST'
      && /\/super-admin\/companies\/?$/.test(new URL(r.url()).pathname));
    await page.getByRole('button', { name: /Register Company/i }).click();
    const res = await created;
    body = await res.json().catch(() => ({}));
    testInfo.annotations.push({ type: 'info', description: `created "${company}", admin ${adminEmail}` });
    expect(res.status(), `registration API answered ${res.status()}: ${JSON.stringify(body).slice(0, 300)}`).toBeLessThan(400);
    expect(body.success, `registration was refused: ${body.message || JSON.stringify(body).slice(0, 300)}`).toBeTruthy();
  });
  await test.step('Check the confirmation (login page or "Registration submitted!")', async () => {
    await expect(page.getByText('Registration submitted!').or(page.locator('input[type=password]')))
      .toBeVisible({ timeout: 15_000 });
    if (body.data?.requires_approval) {
      testInfo.annotations.push({ type: 'info', description: 'the company is waiting for Super Admin approval' });
    }
    await screenshot(page, testInfo, 'register-done');
  });
  expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
});
