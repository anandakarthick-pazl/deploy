// Preloaded into every Playwright process (NODE_OPTIONS=-r) by qa_worker.py.
//
// This server cannot reach its own public IPv4 (the router has no NAT
// hairpin), so https://testing-packworx.pazl.info times out from here even
// though it works for everyone else. The hostnames nginx serves locally
// arrive in QA_LOCAL_HOSTS and are answered with loopback, so API checks go
// straight to the local nginx with the real Host header, SNI and certificate.
// Chromium gets the same mapping through --host-resolver-rules (see config).
const dns = require('dns');

const hosts = new Set(
  (process.env.QA_LOCAL_HOSTS || '').split(',').map(h => h.trim().toLowerCase()).filter(Boolean),
);

if (hosts.size) {
  const original = dns.lookup;
  dns.lookup = function lookup(hostname, options, callback) {
    if (typeof options === 'function') { callback = options; options = {}; }
    if (typeof options === 'number') options = { family: options };
    options = options || {};
    if (hostname && hosts.has(String(hostname).toLowerCase())) {
      const family = options.family === 6 ? 6 : 4;
      const address = family === 6 ? '::1' : '127.0.0.1';
      if (options.all) return process.nextTick(callback, null, [{ address, family }]);
      return process.nextTick(callback, null, address, family);
    }
    return original.call(dns, hostname, options, callback);
  };

  // Playwright's API client resolves through the promise API.
  const originalPromise = dns.promises.lookup;
  dns.promises.lookup = async function lookup(hostname, options) {
    if (typeof options === 'number') options = { family: options };
    options = options || {};
    if (hostname && hosts.has(String(hostname).toLowerCase())) {
      const family = options.family === 6 ? 6 : 4;
      const address = family === 6 ? '::1' : '127.0.0.1';
      return options.all ? [{ address, family }] : { address, family };
    }
    return originalPromise.call(dns.promises, hostname, options);
  };
}
