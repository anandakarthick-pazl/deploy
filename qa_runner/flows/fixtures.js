// `test` for hand-written flows: every page gets the read-only guard unless
// this flow is allowed to write (the flow says `writes: true` in its app's
// manifest.json AND the suite ticks "Allow flows that create data"), and
// uncaught page errors are collected for the flow to assert on.
const path = require('path');
const base = require('@playwright/test');
const { cfg, guardWrites, reportBlocked } = require('../lib/common');

// "packworx/register-company" for flows/packworx/register-company.spec.js
const flowId = file => path.relative(__dirname, file).replace(/\\/g, '/').replace(/\.spec\.js$/, '');

const test = base.test.extend({
  guard: [async ({ page }, use, testInfo) => {
    const writes = (cfg.write_flows || []).includes(flowId(testInfo.file));
    const state = await guardWrites(page, { enabled: cfg.read_only && !writes });
    if (writes) testInfo.annotations.push({ type: 'info', description: 'this flow may create data' });
    await use(state);
    reportBlocked(testInfo, state);
  }, { auto: true }],

  pageErrors: async ({ page }, use) => {
    const errors = [];
    page.on('pageerror', e => errors.push(String(e.message || e).slice(0, 300)));
    await use(errors);
  },
});

module.exports = { test, expect: base.expect, cfg, flowId };
