// Helpers shared by panel.spec.js and the hand-written flows in flows/.
const fs = require('fs');
const path = require('path');

const runDir = process.env.QA_RUN_DIR;
const cfg = JSON.parse(fs.readFileSync(path.join(runDir, 'config.json'), 'utf8'));
const shotsDir = path.join(runDir, 'screens');
fs.mkdirSync(shotsDir, { recursive: true });

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

function joinUrl(base, p) {
  if (/^https?:\/\//i.test(p || '')) return p;
  return String(base || '').replace(/\/+$/, '') + '/' + String(p || '').replace(/^\/+/, '');
}

const slug = s => String(s).replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '').slice(0, 80) || 'root';

async function screenshot(page, testInfo, name) {
  const file = `${testInfo.project.name}-${slug(name)}${testInfo.retry ? `-retry${testInfo.retry}` : ''}.png`;
  await page.screenshot({ path: path.join(shotsDir, file), fullPage: true }).catch(() => {});
  testInfo.annotations.push({ type: 'screenshot', description: file });
}

// Read-only guard. `state.allow` lets that many write requests through (only
// the login submit uses it); every other request that could change data is
// answered inside the browser with an empty 200 and never reaches the server.
// Faking a response rather than aborting keeps the app from throwing
// "Failed to fetch", which would otherwise fail the page check.
async function guardWrites(page, { enabled = cfg.read_only } = {}) {
  const state = { allow: 0, blocked: [] };
  if (!enabled) return state;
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

module.exports = { cfg, runDir, shotsDir, SAFE_METHODS, joinUrl, slug, screenshot, guardWrites, reportBlocked };
