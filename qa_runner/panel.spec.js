// Tests generated from the branch's test suite in the deploy panel.
//   @login   — log in with the suite's test account, save the session
//              (auth.json) and any token found.
//   @badlogin — optional: a wrong password must be rejected.
//   @ui      — open each public page: HTTP < 400, not blank, no uncaught JS
//              errors, full-page screenshot. Console errors and failed
//              requests are warnings unless the suite is in strict mode.
//   @private — the same checks on pages that need login, opened with the
//              saved session; also fails if the page bounced back to login.
//   @api     — call each endpoint: expected status, optional body text and
//              response-time limit; with "use login", sends the token too.
//
// Read-only mode (the default): every browser request that could change data
// (anything but GET/HEAD/OPTIONS) is answered inside the browser with an empty
// 200 and never reaches the server; each one is listed as a warning. API
// checks refuse such methods. The only writes let through are the login
// form's own submit.
const fs = require('fs');
const path = require('path');
const { test, expect } = require('@playwright/test');

const runDir = process.env.QA_RUN_DIR;
const cfg = JSON.parse(fs.readFileSync(path.join(runDir, 'config.json'), 'utf8'));
const shotsDir = path.join(runDir, 'screens');
const authFile = path.join(runDir, 'auth.json');
const tokenFile = path.join(runDir, 'token.txt');
fs.mkdirSync(shotsDir, { recursive: true });

function joinUrl(base, p) {
  if (/^https?:\/\//i.test(p || '')) return p;
  return String(base || '').replace(/\/+$/, '') + '/' + String(p || '').replace(/^\/+/, '');
}
const slug = s => String(s).replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '').slice(0, 80) || 'root';
const escapeRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

// Installs the read-only guard on a page. `state.allow` lets that many write
// requests through (used only for the login submit); everything else is
// answered locally. Faking a response rather than aborting keeps the app from
// throwing "Failed to fetch", which would otherwise fail the page check.
async function guardWrites(page) {
  const state = { allow: 0, blocked: [] };
  if (!cfg.read_only) return state;
  await page.route('**/*', route => {
    const req = route.request();
    if (SAFE_METHODS.has(req.method())) return route.continue();
    if (state.allow > 0) {
      state.allow -= 1;
      return route.continue();
    }
    state.blocked.push(`${req.method()} ${req.url().slice(0, 200)}`);
    return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
  });
  return state;
}

function reportBlocked(testInfo, state) {
  for (const b of state.blocked) {
    testInfo.annotations.push({ type: 'warning', description: `read-only: not sent ${b}` });
  }
}

async function screenshot(page, testInfo, name) {
  const file = `${testInfo.project.name}-${slug(name)}${testInfo.retry ? `-retry${testInfo.retry}` : ''}.png`;
  await page.screenshot({ path: path.join(shotsDir, file), fullPage: true }).catch(() => {});
  testInfo.annotations.push({ type: 'screenshot', description: file });
}

// ---------------------------------------------------------------------------
// Login
// ---------------------------------------------------------------------------
const USER_FIELDS = [
  'input[type=email]', 'input[autocomplete=username]', 'input[name*=user i]', 'input[name*=email i]',
  'input[name*=login i]', 'input[id*=user i]', 'input[id*=email i]', 'input[type=text]',
];
const PASS_FIELDS = ['input[type=password]'];
const SUBMIT_BUTTONS = [
  'form button[type=submit]', 'form input[type=submit]', 'button[type=submit]',
  'button:has-text("Sign in")', 'button:has-text("Log in")', 'button:has-text("Login")',
];

async function firstVisible(page, custom, fallbacks) {
  for (const sel of custom ? [custom] : fallbacks) {
    const loc = page.locator(sel).first();
    if (await loc.isVisible().catch(() => false)) return loc;
  }
  return null;
}

// Typed through the DOM rather than locator.fill(): fill() writes the value
// into the step title, which would put the password in the HTML report.
async function setValue(locator, value) {
  await locator.click();
  await locator.evaluate((el, v) => {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }, value);
}

async function submitLogin(page, login, password) {
  const guard = await guardWrites(page);
  await page.goto(joinUrl(cfg.base_url, login.path), { waitUntil: 'load' });
  if (login.pre_click) await page.getByText(login.pre_click).first().click();

  const user = await firstVisible(page, login.user_selector, USER_FIELDS);
  expect(user, 'username field not found — set its selector in the test suite').toBeTruthy();
  const pass = await firstVisible(page, login.pass_selector, PASS_FIELDS);
  expect(pass, 'password field not found — set its selector in the test suite').toBeTruthy();

  await setValue(user, login.username);
  await setValue(pass, password);
  const loginUrl = page.url();
  const submit = await firstVisible(page, login.submit_selector, SUBMIT_BUTTONS);
  // Read-only window for the login itself: a few writes may go out until the
  // page moves on — whatever the next page sends is held back again.
  guard.allow = 3;
  page.on('framenavigated', frame => { if (frame === page.mainFrame()) guard.allow = 0; });
  if (submit) await submit.click();
  else await pass.press('Enter');
  return { loginUrl, guard };
}

const passwordVisible = page => page.locator('input[type=password]:visible');

// The token an SPA keeps for its API calls: the named storage key, or else
// the first JWT-shaped value in localStorage / sessionStorage.
async function findToken(page, key) {
  return page.evaluate((key) => {
    const stores = [window.localStorage, window.sessionStorage];
    if (key) {
      for (const s of stores) { const v = s.getItem(key); if (v) return { key, value: v }; }
      return null;
    }
    const jwt = /eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+/;
    for (const s of stores) {
      for (let i = 0; i < s.length; i++) {
        const k = s.key(i); const m = (s.getItem(k) || '').match(jwt);
        if (m) return { key: k, value: m[0] };
      }
    }
    return null;
  }, key || null);
}

if (cfg.login) {
  const login = cfg.login;

  test('Login with the test account', { tag: '@login' }, async ({ page }, testInfo) => {
    const { loginUrl, guard } = await submitLogin(page, login, login.password);

    if (login.success && login.success.startsWith('/')) {
      await expect(page, `after login the URL should contain ${login.success} — check the test username and password`)
        .toHaveURL(new RegExp(escapeRe(login.success)), { timeout: 20_000 });
    } else if (login.success) {
      await expect(page.getByText(login.success).first(),
        `"${login.success}" should appear after login — check the test username and password`)
        .toBeVisible({ timeout: 20_000 });
    } else {
      await expect(page, 'still on the login page — check the username and password')
        .not.toHaveURL(loginUrl, { timeout: 20_000 });
      await expect(passwordVisible(page), 'a password field is still showing after login').toHaveCount(0);
    }
    await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {});
    await screenshot(page, testInfo, 'after-login');
    reportBlocked(testInfo, guard);

    await page.context().storageState({ path: authFile });
    const token = await findToken(page, login.token_key);
    if (token) {
      fs.writeFileSync(tokenFile, token.value, { mode: 0o600 });
      testInfo.annotations.push({ type: 'info', description: `session token found in storage key "${token.key}"` });
    } else if (cfg.api_use_login) {
      testInfo.annotations.push({
        type: 'warning',
        description: login.token_key
          ? `no value in storage key "${login.token_key}" — API checks will use cookies only`
          : 'no token found in localStorage/sessionStorage — API checks will use cookies only',
      });
    }
  });

  if (login.check_invalid) {
    test('Login rejects a wrong password', { tag: '@badlogin' }, async ({ page }, testInfo) => {
      const { loginUrl, guard } = await submitLogin(page, login, `${login.password}-wrong-${Date.now()}`);
      await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {});
      await page.waitForTimeout(1500);
      await screenshot(page, testInfo, 'wrong-password');
      reportBlocked(testInfo, guard);
      await expect(passwordVisible(page), 'the login form disappeared after a wrong password').not.toHaveCount(0);
      expect(new URL(page.url()).pathname, 'navigated away from login after a wrong password')
        .toBe(new URL(loginUrl).pathname);
    });
  }
}

// ---------------------------------------------------------------------------
// Pages
// ---------------------------------------------------------------------------
async function checkPage(page, testInfo, pg, { needsLogin }) {
  const consoleErrors = [];
  const pageErrors = [];
  const badRequests = [];
  const guard = await guardWrites(page);
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 300)); });
  page.on('pageerror', e => pageErrors.push(String(e.message || e).slice(0, 300)));
  page.on('response', r => {
    if (r.status() >= 400) badRequests.push(`${r.status()} ${r.request().method()} ${r.url().slice(0, 200)}`);
  });
  page.on('requestfailed', r => {
    badRequests.push(`FAILED ${r.method()} ${r.url().slice(0, 200)} (${r.failure()?.errorText || '?'})`);
  });

  const url = joinUrl(cfg.base_url, pg.path);
  const resp = await page.goto(url, { waitUntil: 'load' });
  // SPAs keep fetching after "load"; give them a moment, but polling or a
  // websocket may mean the network never idles — that alone is not a failure.
  let idle = true;
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => { idle = false; });
  await screenshot(page, testInfo, pg.path);

  // Record warnings before asserting, so they survive a failed assertion.
  if (!idle) testInfo.annotations.push({ type: 'warning', description: 'network did not go idle within 10s' });
  for (const e of consoleErrors) testInfo.annotations.push({ type: 'warning', description: `console: ${e}` });
  for (const b of badRequests) testInfo.annotations.push({ type: 'warning', description: `request: ${b}` });
  reportBlocked(testInfo, guard);

  expect(resp, `no response for ${url}`).not.toBeNull();
  expect(resp.status(), `HTTP status of ${url}`).toBeLessThan(400);
  if (needsLogin) {
    const loginPath = new URL(joinUrl(cfg.base_url, cfg.login.path)).pathname;
    const here = new URL(page.url()).pathname;
    expect(here === loginPath || here.startsWith(loginPath + '/'),
      `${pg.path} sent the logged-in user back to the login page (${here})`).toBeFalsy();
    await expect(passwordVisible(page), `${pg.path} is showing a login form to a logged-in user`).toHaveCount(0);
  }
  const text = (await page.locator('body').innerText().catch(() => '')).trim();
  const elements = await page.locator('body *').count();
  expect(text.length > 0 || elements > 3, `${url} rendered a blank page`).toBeTruthy();
  if (pg.expect_text) await expect(page.locator('body')).toContainText(pg.expect_text);
  expect(pageErrors, 'uncaught JavaScript errors').toEqual([]);
  if (cfg.strict_console) {
    expect(consoleErrors, 'console errors (strict mode)').toEqual([]);
    expect(badRequests, 'failed requests (strict mode)').toEqual([]);
  }
}

const pageLabel = pg => (pg.name ? `${pg.name} (${pg.path})` : pg.path);

for (const pg of cfg.pages || []) {
  test(`Page: ${pageLabel(pg)}`, { tag: '@ui' }, async ({ page }, testInfo) => {
    await checkPage(page, testInfo, pg, { needsLogin: false });
  });
}

for (const pg of cfg.private_pages || []) {
  test(`Logged-in page: ${pageLabel(pg)}`, { tag: '@private' }, async ({ page }, testInfo) => {
    await checkPage(page, testInfo, pg, { needsLogin: true });
  });
}

// ---------------------------------------------------------------------------
// API checks
// ---------------------------------------------------------------------------
for (const c of cfg.api_checks || []) {
  const method = (c.method || 'GET').toUpperCase();

  test(`API: ${c.name || `${method} ${c.path}`}`, { tag: '@api' }, async ({ request }, testInfo) => {
    expect(!cfg.read_only || SAFE_METHODS.has(method),
      `read-only mode: ${method} could change data, so it was not sent`).toBeTruthy();
    const url = joinUrl(cfg.api_base_url || cfg.base_url, c.path);
    const headers = { ...(cfg.api_headers || {}) };
    const hasAuth = Object.keys(headers).some(h => h.toLowerCase() === 'authorization');
    if (cfg.api_use_login && !hasAuth && fs.existsSync(tokenFile)) {
      const token = fs.readFileSync(tokenFile, 'utf8').trim();
      headers.Authorization = /^bearer /i.test(token) ? token : `Bearer ${token}`;
    }
    const opts = { method, headers, failOnStatusCode: false };
    if (c.body) {
      try { opts.data = JSON.parse(c.body); } catch { opts.data = c.body; }
    }

    const started = Date.now();
    const res = await request.fetch(url, opts);
    const ms = Date.now() - started;
    const body = await res.text();
    testInfo.annotations.push({ type: 'info', description: `${res.status()} in ${ms} ms` });

    const preview = body.slice(0, 300);
    if (c.status) {
      const expected = String(c.status).split(/[,\s]+/).filter(Boolean).map(Number);
      expect(expected, `${method} ${url} returned ${res.status()} — body: ${preview}`).toContain(res.status());
    } else {
      expect(res.status(), `${method} ${url} — body: ${preview}`).toBeLessThan(400);
    }
    if (c.contains) expect(body, 'response body').toContain(c.contains);
    if (c.max_ms) expect(ms, 'response time (ms)').toBeLessThanOrEqual(Number(c.max_ms));
  });
}
