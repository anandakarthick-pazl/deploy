// One config serves every repo: qa_worker.py writes the run's config.json
// into QA_RUN_DIR and selects projects with --project. Dependencies (the
// `auth` login project) run automatically when a project needs them.
const fs = require('fs');
const path = require('path');
const { defineConfig, devices } = require('@playwright/test');

const runDir = process.env.QA_RUN_DIR;
if (!runDir) throw new Error('QA_RUN_DIR is not set — this config is driven by qa_worker.py');
const cfg = JSON.parse(fs.readFileSync(path.join(runDir, 'config.json'), 'utf8'));

const localHosts = (process.env.QA_LOCAL_HOSTS || '').split(',').filter(Boolean);
const launchOptions = localHosts.length
  ? { args: ['--host-resolver-rules=' + localHosts.map(h => `MAP ${h} 127.0.0.1`).join(', ')] }
  : {};

// Written by the login test (panel.spec.js) and deleted by the worker after the run.
const authFile = path.join(runDir, 'auth.json');
const apiNeedsLogin = Boolean(cfg.login && cfg.api_use_login);

module.exports = defineConfig({
  testDir: __dirname,
  // panel.spec.js is generated from the suite; flows/<app>/*.spec.js are
  // hand-written journeys listed in flows/<app>/manifest.json.
  testMatch: ['panel.spec.js', 'flows/**/*.spec.js'],
  outputDir: path.join(runDir, 'artifacts'),
  timeout: cfg.test_timeout_ms || 60_000,
  retries: cfg.retries ?? 1,
  workers: cfg.workers || 2,
  reporter: [
    ['list'],
    ['json', { outputFile: path.join(runDir, 'results.json') }],
    ['html', { outputFolder: path.join(runDir, 'report'), open: 'never' }],
  ],
  use: {
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    // A service worker can send requests that page.route() never sees.
    serviceWorkers: cfg.read_only ? 'block' : 'allow',
    launchOptions,
  },
  projects: [
    // Logged-in projects keep no trace: a trace records request headers and
    // storage, i.e. the test account's session.
    { name: 'auth',    grep: /@login\b/, use: { ...devices['Desktop Chrome'], trace: 'off' } },
    // Separate from `auth` so a failure here never skips the logged-in tests.
    { name: 'login-check', grep: /@badlogin\b/, use: { ...devices['Desktop Chrome'], trace: 'off' } },
    {
      name: 'api', grep: /@api\b/,
      dependencies: apiNeedsLogin ? ['auth'] : [],
      use: apiNeedsLogin ? { storageState: authFile, trace: 'off' } : {},
    },
    { name: 'desktop', grep: /@ui\b/, use: { ...devices['Desktop Chrome'] } },
    { name: 'mobile',  grep: /@ui\b/, use: { ...devices['Pixel 7'] } },
    {
      name: 'desktop-login', grep: /@private\b/, dependencies: ['auth'],
      use: { ...devices['Desktop Chrome'], storageState: authFile, trace: 'off' },
    },
    {
      name: 'mobile-login', grep: /@private\b/, dependencies: ['auth'],
      use: { ...devices['Pixel 7'], storageState: authFile, trace: 'off' },
    },
    { name: 'flow', grep: /@flow\b/, use: { ...devices['Desktop Chrome'] } },
    {
      name: 'flow-login', grep: /@flowlogin\b/, dependencies: ['auth'],
      use: { ...devices['Desktop Chrome'], storageState: authFile, trace: 'off' },
    },
  ],
});
