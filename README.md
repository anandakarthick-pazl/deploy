# Packwork Deploy

Deployment control panel behind **https://deploy.pazl.info** — a Flask app that
receives GitHub webhooks, runs deploys, and doubles as a general server-ops
console (file manager, PTY terminal, systemd control, server monitor).

## Running it

Served by gunicorn under systemd, proxied by nginx:

```
nginx (deploy.pazl.info) → 127.0.0.1:9000 → gunicorn → deploy_webhook:app
```

| | |
|---|---|
| Service | `packwork-deploy.service` (runs as root) |
| Working dir | `/srv/code/Source_Code/packworx/deploy` |
| Secrets | `/etc/packwork-deploy.env` — **never** committed |
| Database | MySQL `packworx_deploy` |
| Logs | `/var/log/packwork-deploy.{access,error}.log` |

## Setup from a clean checkout

`venv/` is deliberately not tracked:

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp deploy.env.example /etc/packwork-deploy.env   # then fill in real values
venv/bin/python migrate.py
```

## How a deploy runs

`_run_deploy()` in `deploy_webhook.py` picks a runner — `LocalRunner`
(subprocess) or `RemoteRunner` (SSH, per `repo.server_id`) — then:

1. `git rev-parse HEAD` → old SHA (an unborn HEAD is tolerated: first deploy)
2. `git fetch origin <branch>`
3. `git reset --hard origin/<branch>` — **local edits are discarded**
4. diff old..new, or list the whole tree on an initial checkout
5. run `branch.commands` in order, stopping at the first non-zero exit
6. optional health check, then email + Slack notification

Post-deploy commands run **only when the SHA changed**. A re-deploy with no new
commits syncs git and stops there.

`auto_deploy = false` short-circuits before step 1: it records an `awaiting`
deploy and emails for approval instead.

## Playwright testing

Each branch can have a **test suite**: UI pages to open and API endpoints to
call on the *deployed* site. **Run tests** on the repo page lets you pick a
preset (Smoke, Full, UI only, API only) or individual pages and checks.

```
panel (qa.py) → RabbitMQ vhost "packwork", queue packwork.test_runs
             → packwork-test-worker.service (qa_worker.py, user packwork-qa)
             → npx playwright test in qa_runner/ → results back in MySQL
```

| | |
|---|---|
| Worker service | `packwork-test-worker.service` (unit file in this repo), runs as `packwork-qa`, not root |
| Queue | `AMQP_URL` in `/etc/packwork-deploy.env`; RabbitMQ user `packwork_deploy`, vhost `packwork` |
| Runner | `qa_runner/` — `@playwright/test` pinned; `npm install` there after a fresh checkout |
| Browsers | `/var/lib/packwork-deploy/playwright/browsers` (`PLAYWRIGHT_BROWSERS_PATH`) |
| Reports, screenshots | `/var/lib/packwork-deploy/test-runs/<run id>/` |
| Run logs | `/var/log/packwork-deploy/tests/<run id>.log` |

Page checks fail on HTTP ≥ 400, a blank page, or an uncaught JavaScript error.
Console errors and failed requests are warnings unless the suite is in strict
mode. Ticking *run after every deploy* queues the suite after each successful
deploy; a test failure never changes the deploy's own result.

**Login flow.** A suite can hold a test account (stored per branch; the Run
tests page can change it, and an empty password keeps the saved one). The
`auth` project logs in once, saves the session, and the *pages that need
login* (and, optionally, API checks with the found token) run as that user.
If the login fails, those tests are skipped and say why. The password is
typed through the DOM, not `fill()`, so it never appears in the report, and
logged-in projects keep no trace.

**Read-only mode** (default on): API checks may only GET/HEAD/OPTIONS, and in
the browser every other request is answered locally with an empty 200 and
listed as a warning — it never reaches the app. Only the login form's own
submit is let through (until the page navigates, at most 3 requests).

**Email.** With *always*, a "Testing started" mail when the worker picks a run
up and the report when it ends (failed-page screenshots attached); *failures*
sends only failed reports. Recipients: the suite's, else the branch's, else
the repo's deploy recipients. Same SMTP settings as deploy mails.

**Flows** are hand-written end-to-end journeys for one app, kept as code in
`qa_runner/flows/<app>/` with a `manifest.json` (id, title, `needs_login`,
`writes`). A suite switches flows on; the Run tests page lists them. Flows use
`flows/fixtures.js`, which applies the read-only guard to every page unless
the flow is marked `writes: true` **and** the suite ticks *Allow flows that
create data*. Write flows never run automatically after a deploy, and run
without retries. Wrap actions in `test.step()` and record the expected result
as an `expected` annotation — both feed the reports.

Packworx flows (`flows/packworx/`): `register-company` (landing page →
register a company — creates data) and `menus` (every sidebar menu from
`menus.json`, and each Add form opened without saving).

**Reports.** Every run has a *test case report* (`/tests/runs/<id>/test-cases`)
and a *bug report* (`/tests/runs/<id>/bugs`), as printable HTML or `?format=csv`
for Excel, built by `qa_reports.py`; both are attached to the report email.

This server cannot reach its own public IPv4 (no NAT hairpin), so for test
runs only, every hostname in nginx's `server_name` lines is mapped to
127.0.0.1 — Chromium via `--host-resolver-rules`, API checks via
`qa_runner/local-hosts.js`. TLS and Host headers are unchanged.

## Layout

| Module | Purpose |
|---|---|
| `deploy_webhook.py` | app factory, webhook receiver, deploy engine |
| `admin.py` | dashboard, repos/branches, deploy history, rollback |
| `mirrors.py` | push a branch to a second git remote (snapshot, not history) |
| `file_manager.py` / `fs.py` | browse, edit, upload, chmod, delete |
| `server_monitor.py` | CPU/mem/disk stats, systemd service control |
| `terminal.py` / `terminal_pty.py` | one-shot commands + interactive PTY |
| `servers.py` / `ssh.py` / `remote_stats.py` | remote servers over SSH |
| `auth.py` / `permissions.py` | login, TOTP, 27-key RBAC |
| `api.py` | bearer-token API for programmatic deploys |
| `scheduler.py` | APScheduler cron builds + metrics sampling |
| `qa.py` / `qa_queue.py` / `qa_worker.py` | Playwright test suites, RabbitMQ publish, test worker |
| `qa_flows.py` / `qa_reports.py` | flow manifests; test case + bug reports |

Permissions are defined in code (`permissions.py`); roles in the database just
map to those keys. `is_admin` bypasses every check.

## Updating this app

It is registered in its own panel, but **auto-deploy is off** — a bad push here
breaks the tool you would use to fix it. The restart is deferred via
`systemd-run` so it cannot kill the deploy that triggered it, and `py_compile`
gates the restart so a syntax error leaves the old process running.

If the panel is ever broken, recover from a shell, not the web UI:

```bash
cd /srv/code/Source_Code/packworx/deploy
git reset --hard <last-good-sha>
systemctl restart packwork-deploy.service
```
