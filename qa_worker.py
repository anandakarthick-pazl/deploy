"""
Playwright test worker — consumes test runs from RabbitMQ.

Runs as packwork-test-worker.service under the unprivileged `packwork-qa`
user: tests only open URLs, so unlike deploys they never need root.

For each {"run_id": N} message:
  1. write the run's config.json (pages + API checks picked in the panel)
  2. `npx playwright test` in qa_runner/ against the deployed URLs
  3. parse results.json into test_results rows; HTML report + screenshots
     stay in RUN_ROOT/<id>/ where the panel serves them

One run at a time (prefetch 1). A message is acked only when its run has
finished, so a worker crash makes RabbitMQ redeliver the run.
"""

import functools
import html
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pika
from flask import Flask

import qa_queue
import qa_reports
from qa_flows import available_flows
from models import AppSettings, Branch, TestResult, TestRun, TestSuite, db

BASE_DIR    = Path(__file__).resolve().parent
RUNNER_DIR  = BASE_DIR / "qa_runner"
RUN_ROOT    = Path(os.getenv("QA_RUN_ROOT", "/var/lib/packwork-deploy/test-runs"))
LOG_DIR     = Path(os.getenv("QA_LOG_DIR", "/var/log/packwork-deploy/tests"))
BROWSERS    = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "/var/lib/packwork-deploy/playwright/browsers")
NGINX_SITES = Path(os.getenv("QA_NGINX_SITES", "/etc/nginx/sites-enabled"))

log = logging.getLogger("qa_worker")


def _utcnow() -> datetime:
    """Naive UTC, matching how models.py stores every timestamp."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def make_app() -> Flask:
    """Just enough Flask for the models — no blueprints, no scheduler."""
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        f"mysql+pymysql://{os.getenv('DB_USER', 'root')}:{os.getenv('DB_PASSWORD', '')}"
        f"@{os.getenv('DB_HOST', 'localhost')}:{os.getenv('DB_PORT', '3306')}"
        f"/{os.getenv('DB_NAME', 'packworx_deploy')}?charset=utf8mb4"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 280}
    db.init_app(app)
    return app


def local_hostnames() -> list[str]:
    """Every hostname nginx serves on this box.

    The server cannot reach its own public IPv4 (no NAT hairpin on the
    router), so these are pointed at 127.0.0.1 for the test run only —
    see qa_runner/local-hosts.js.
    """
    names = set()
    try:
        for f in NGINX_SITES.iterdir():
            try:
                text = f.read_text(errors="replace")
            except OSError:
                continue
            for m in re.finditer(r"^\s*server_name\s+([^;]+);", text, re.M):
                for name in m.group(1).split():
                    if "." in name and not name.startswith(("~", "*")):
                        names.add(name.lower())
    except OSError:
        log.exception("could not read %s", NGINX_SITES)
    return sorted(names)


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _clean(text: str | None, limit: int = 4000) -> str | None:
    if not text:
        return None
    return _ANSI.sub("", text)[:limit]


def _walk_specs(suite):
    for spec in suite.get("specs", []):
        yield spec
    for child in suite.get("suites", []):
        yield from _walk_specs(child)


# Projects that need the suite's login settings, and how results are grouped.
LOGIN_PROJECTS = {"auth", "login-check", "desktop-login", "mobile-login", "flow-login"}
SUITE_OF = {"api": "api", "auth": "login", "login-check": "login", "flow": "flow", "flow-login": "flow"}

_STATUS = {"expected": "passed", "unexpected": "failed", "flaky": "flaky", "skipped": "skipped"}


def project_slug(name) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(name or "x").lower())


def parse_results(run: TestRun, results_path: Path) -> None:
    data = json.loads(results_path.read_text())
    counts = {"passed": 0, "failed": 0, "skipped": 0, "flaky": 0}
    with_warnings = 0
    for top in data.get("suites", []):
        for spec in _walk_specs(top):
            for t in spec.get("tests", []):
                attempts = t.get("results") or [{}]
                last = attempts[-1]
                status = _STATUS.get(t.get("status"), "failed")
                counts[status] = counts.get(status, 0) + 1

                annotations = (last.get("annotations") or []) or (t.get("annotations") or [])
                screenshot, notes, warned, expected, skip_reason = None, [], False, None, None
                for a in annotations:
                    kind, desc = a.get("type"), a.get("description") or ""
                    if kind == "screenshot":
                        screenshot = desc
                    elif kind == "expected":
                        expected = desc
                    elif kind == "warning":
                        notes.append(desc)
                        warned = True
                    elif kind == "info":
                        notes.append(f"info: {desc}")
                    elif kind == "skip" and desc:
                        skip_reason = f"Not run: {desc}"
                with_warnings += warned

                # A test that fails before taking its own screenshot still has
                # Playwright's failure screenshot — keep that one instead.
                if not screenshot:
                    for att in last.get("attachments") or []:
                        src = att.get("path")
                        if att.get("name") == "screenshot" and src and os.path.isfile(src):
                            screenshot = f"failure-{project_slug(t.get('projectName'))}-{len(run.results)}.png"
                            shots_dir = results_path.parent / "screens"
                            shots_dir.mkdir(exist_ok=True)
                            shutil.copyfile(src, shots_dir / screenshot)
                            break

                errors = [e.get("message") for e in (last.get("errors") or []) if e.get("message")]
                if not errors and (last.get("error") or {}).get("message"):
                    errors = [last["error"]["message"]]

                project = t.get("projectName") or "?"
                run.results.append(TestResult(
                    run_id=run.id,
                    project=project,
                    suite=SUITE_OF.get(project, "ui"),
                    title=spec.get("title", "?")[:500],
                    expected=(expected or "")[:1000] or None,
                    steps=[{"title": st.get("title", "")[:300], "ok": not st.get("error")}
                           for st in (last.get("steps") or [])][:40] or None,
                    status=status,
                    duration_ms=int(sum(r.get("duration", 0) for r in attempts)),
                    error=_clean("\n\n".join(errors)) or (skip_reason if status == "skipped" else None),
                    warnings=notes[:50] or None,
                    screenshot=screenshot,
                ))

    # Playwright skips everything that depends on a failed login without
    # saying why; say it on each skipped row.
    db.session.flush()
    login_failed = any(r.project == "auth" and r.status == "failed" for r in run.results)
    if login_failed:
        for r in run.results:
            if r.status == "skipped" and (r.project.endswith("-login") or r.project == "api"):
                r.error = "Not run: the login test failed, so there was no logged-in session."

    run.passed, run.failed = counts["passed"], counts["failed"]
    run.skipped, run.flaky = counts["skipped"], counts["flaky"]
    run.total = sum(counts.values())
    run.warnings = with_warnings
    stats = data.get("stats") or {}
    if stats.get("duration") is not None:
        run.duration_ms = int(stats["duration"])
    run.status = "failed" if run.failed else "passed"
    if run.total == 0:
        run.status = "error"
        run.error = "Playwright found no tests to run for this selection."


def _child_env(run_dir: Path) -> dict:
    """A clean environment: the worker's own env holds the panel's DB and SMTP
    secrets (from /etc/packwork-deploy.env) and must not reach node."""
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": os.getenv("HOME", "/var/lib/packwork-deploy/playwright"),
        "LANG": "C.UTF-8",
        "CI": "1",
        "PLAYWRIGHT_BROWSERS_PATH": BROWSERS,
        "QA_RUN_DIR": str(run_dir),
        "QA_LOCAL_HOSTS": ",".join(local_hostnames()),
        "NODE_OPTIONS": f"-r {RUNNER_DIR / 'local-hosts.js'}",
    }


def _current_status(run_id: int) -> str | None:
    # End the open transaction first: under MySQL's REPEATABLE READ a session
    # keeps seeing its first snapshot, so a Stop click would never show up.
    db.session.commit()
    db.session.expire_all()
    row = db.session.get(TestRun, run_id)
    return row.status if row else None


def execute(app: Flask, run_id: int) -> None:
    with app.app_context():
        run = db.session.get(TestRun, run_id)
        if run is None:
            log.warning("run %s no longer exists — dropping message", run_id)
            return
        if run.status == "cancelling":
            run.status, run.finished_at = "cancelled", _utcnow()
            db.session.commit()
            return
        if run.status not in ("queued", "running"):
            log.info("run %s already %s — skipping", run_id, run.status)
            return

        suite = TestSuite.query.filter_by(branch_id=run.branch_id).first() if run.branch_id else None
        selection = run.selection or {}
        projects = selection.get("projects") or []

        # A redelivered message (worker died mid-run) starts the run over.
        TestResult.query.filter_by(run_id=run.id).delete()
        run.status, run.started_at, run.error = "running", _utcnow(), None
        db.session.commit()
        if suite is not None:
            notify_started(run, suite)

        run_dir = RUN_ROOT / str(run.id)
        log_path = LOG_DIR / f"{run.id}.log"
        shutil.rmtree(run_dir, ignore_errors=True)
        run_dir.mkdir(parents=True)

        def fail(message: str, status: str = "error"):
            run.status, run.error, run.finished_at = status, message[:4000], _utcnow()
            db.session.commit()

        if suite is None:
            return fail("This branch has no test suite any more.")
        if not projects:
            return fail("Nothing was selected to test.")

        timeout = max(60, int(suite.timeout_seconds or 900))
        config = {
            "run_id": run.id,
            "base_url": selection.get("base_url") or suite.base_url,
            "api_base_url": selection.get("api_base_url") or suite.api_base_url,
            "pages": selection.get("pages") or [],
            "private_pages": selection.get("private_pages") or [],
            "api_checks": selection.get("api_checks") or [],
            # Headers and the login password are secrets: read live from the
            # suite, never stored on the run, and the file is deleted when the
            # run ends.
            "api_headers": suite.api_headers or {},
            "api_use_login": bool(selection.get("api_use_login")),
            "strict_console": bool(suite.strict_console),
            "read_only": bool(suite.read_only),
            "flows": selection.get("flows") or [],
            # Re-checked at run time: the suite may have withdrawn permission
            # since the run was queued.
            "write_flows": [f for f in (selection.get("flows") or [])
                            if suite.allow_write_flows and available_flows().get(f, {}).get("writes")],
            "retries": 1,
            "workers": 2,
        }
        if LOGIN_PROJECTS & set(projects):
            if not suite.login_enabled:
                return fail("This run needs the login flow, but the suite's login settings are incomplete.")
            config["login"] = {
                "path": suite.login_path,
                "username": suite.login_username,
                "password": suite.login_password,
                "success": suite.login_success,
                "pre_click": suite.login_pre_click,
                "user_selector": suite.login_user_selector,
                "pass_selector": suite.login_pass_selector,
                "submit_selector": suite.login_submit_selector,
                "token_key": suite.login_token_key,
                "check_invalid": "login-check" in projects,
            }
        config_path = run_dir / "config.json"
        config_path.touch(mode=0o600)
        config_path.write_text(json.dumps(config, indent=2))

        cmd = ["npx", "--no-install", "playwright", "test"] + [f"--project={p}" for p in projects]
        # With flows, name the spec files so only the chosen flows load
        # (panel.spec.js stays in when any generated test is selected).
        if config["flows"]:
            files = [available_flows()[f]["file"] for f in config["flows"] if f in available_flows()]
            if set(projects) - {"flow", "flow-login", "auth", "login-check"} or "auth" in projects:
                files.insert(0, "panel.spec.js")
            cmd += files
        with open(log_path, "w", encoding="utf-8") as lf:
            lf.write(f"=== Test run #{run.id} · {run.repo_name}/{run.branch_name} ===\n")
            lf.write(f"Projects: {', '.join(projects)}\n")
            lf.write(f"Pages: {len(config['pages'])} · API checks: {len(config['api_checks'])}\n")
            lf.write(f"Started: {datetime.now():%Y-%m-%d %H:%M:%S}\n\n")
            lf.flush()

            if run.trigger_type == "deploy" and suite.warmup_seconds:
                lf.write(f"waiting {suite.warmup_seconds}s for the app to come up after the deploy…\n")
                lf.flush()
                time.sleep(int(suite.warmup_seconds))

            lf.write("$ " + " ".join(cmd) + "\n\n")
            lf.flush()
            proc = subprocess.Popen(
                cmd, cwd=RUNNER_DIR, env=_child_env(run_dir),
                stdout=lf, stderr=subprocess.STDOUT, start_new_session=True,
            )
            deadline = time.monotonic() + timeout
            stopped = None
            while proc.poll() is None:
                time.sleep(2)
                if _current_status(run.id) == "cancelling":
                    stopped = "cancelled"
                elif time.monotonic() > deadline:
                    stopped = "timeout"
                if stopped:
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                    lf.write(f"\n=== stopped: {stopped} ===\n")
                    break

        # The config holds the password; auth.json and token.txt the test
        # account's live session. None of it may outlive the run.
        for secret in ("config.json", "auth.json", "token.txt"):
            (run_dir / secret).unlink(missing_ok=True)
        db.session.expire_all()
        run = db.session.get(TestRun, run_id)

        if stopped == "cancelled":
            return fail("Cancelled by user.", status="cancelled")
        if stopped == "timeout":
            return fail(f"Run exceeded the suite's {timeout}s limit and was stopped.")

        results = run_dir / "results.json"
        if not results.exists():
            tail = log_path.read_text(errors="replace")[-1500:]
            return fail(f"Playwright exited with code {proc.returncode} and wrote no results.\n\n{tail}")
        try:
            parse_results(run, results)
        except Exception as e:
            log.exception("could not parse results for run %s", run.id)
            return fail(f"Could not read Playwright results: {e}")
        run.finished_at = _utcnow()
        db.session.commit()
        log.info("run %s finished: %s (%s/%s passed)", run.id, run.status, run.passed, run.total)


# ---------------------------------------------------------------------------
# Email — "testing started" when a run begins, the report when it ends.
# Same SMTP settings as deploy mails: Settings page values over the env file.
# ---------------------------------------------------------------------------
BASE_URL = os.getenv("BASE_URL", "https://deploy.pazl.info").rstrip("/")
MAX_SHOTS = 6


def _smtp_config() -> dict:
    cfg = {
        "host": os.getenv("SMTP_HOST", "smtp.gmail.com"), "port": int(os.getenv("SMTP_PORT", "587")),
        "user": os.getenv("SMTP_USER", ""), "password": os.getenv("SMTP_PASS", ""), "use_tls": True,
        "from": os.getenv("MAIL_FROM", "") or os.getenv("SMTP_USER", ""),
        "from_name": os.getenv("MAIL_FROM_NAME", "Packwork Deploy"),
    }
    s = db.session.get(AppSettings, 1)
    if s:
        for key, attr in (("host", "smtp_host"), ("port", "smtp_port"), ("user", "smtp_user"),
                          ("password", "smtp_password"), ("from", "mail_from"), ("from_name", "mail_from_name")):
            if getattr(s, attr):
                cfg[key] = getattr(s, attr)
        if s.smtp_use_tls is not None:
            cfg["use_tls"] = bool(s.smtp_use_tls)
    return cfg


def _recipients(suite: TestSuite) -> list[str]:
    """Suite's report recipients, else the branch's, else the repo's deploy recipients, else MAIL_TO."""
    branch = db.session.get(Branch, suite.branch_id)
    for src in (suite.report_recipients, branch.recipients if branch else None,
                branch.repo.recipients if branch else None, os.getenv("MAIL_TO", "")):
        if isinstance(src, str):
            src = src.split(",")
        found = [r.strip() for r in (src or []) if r and r.strip()]
        if found:
            return found
    return []


def _send(subject: str, body: str, recipients: list, attachments=()) -> None:
    import smtplib
    from email.message import EmailMessage

    cfg = _smtp_config()
    if not (cfg["user"] and cfg["password"]):
        raise RuntimeError("SMTP is not configured (Settings page or SMTP_USER/SMTP_PASS)")
    sender = cfg["from"] or cfg["user"]
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{cfg['from_name']} <{sender}>" if cfg.get("from_name") else sender
    msg["To"] = ", ".join(recipients)
    msg.set_content("This email needs an HTML-capable mail client.")
    msg.add_alternative(body, subtype="html")
    for name, data, maintype, subtype in attachments:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    with smtplib.SMTP(cfg["host"], int(cfg["port"]), timeout=30) as smtp:
        if cfg.get("use_tls", True):
            smtp.starttls()
        smtp.login(cfg["user"], cfg["password"])
        smtp.send_message(msg)


def _mail(run: TestRun, suite: TestSuite, subject: str, body: str, attachments=()) -> None:
    """Send and record the outcome on the run. Never raises: a mail problem
    must not change a test result."""
    try:
        to = _recipients(suite)
        if not to:
            raise RuntimeError("no recipients — set Report recipients in the test suite")
        _send(subject, body, to, attachments)
        run.emailed_to, run.emailed_at, run.email_error = ", ".join(to)[:1000], _utcnow(), None
    except Exception as e:
        log.warning("email for run %s failed: %s", run.id, e)
        run.email_error = str(e)[:1000]
    db.session.commit()


def _frame(color: str, title: str, subtitle: str, inner: str) -> str:
    return f"""<html><body style="font-family:Arial,sans-serif;color:#222;">
<div style="max-width:760px;margin:auto;border:1px solid #e0e0e0;border-radius:8px;overflow:hidden;">
  <div style="background:{color};color:white;padding:16px 20px;">
    <h2 style="margin:0;">{html.escape(title)}</h2>
    <div style="opacity:.95;font-size:14px;">{html.escape(subtitle)}</div>
  </div>
  <div style="padding:18px 20px;font-size:14px;">{inner}</div>
</div></body></html>"""


def _what(run: TestRun) -> str:
    sel = run.selection or {}
    parts = []
    if sel.get("pages"):
        parts.append(f"{len(sel['pages'])} public page(s)")
    if sel.get("private_pages"):
        parts.append(f"{len(sel['private_pages'])} logged-in page(s)")
    if sel.get("api_checks"):
        parts.append(f"{len(sel['api_checks'])} API check(s)")
    if "auth" in (sel.get("projects") or []):
        parts.append("login")
    if sel.get("flows"):
        parts.append(f"{len(sel['flows'])} flow(s)")
    return ", ".join(parts) or "—"


def notify_started(run: TestRun, suite: TestSuite) -> None:
    if suite.email_mode != "always":
        return
    sel = run.selection or {}
    rows = [
        ("Repo / branch", f"{run.repo_name} / {run.branch_name}"),
        ("Started by", f"{run.triggered_by or '—'} ({run.trigger_type})"),
        ("Testing", _what(run)),
        ("Devices", ", ".join(p for p in (sel.get("projects") or []) if p in ("desktop", "mobile", "api")) or "—"),
        ("Site", sel.get("base_url") or "—"),
        ("Mode", "read-only (no data is changed)" if suite.read_only else "read/write"),
    ]
    table = "".join(f"<tr><td style='padding:3px 12px 3px 0;'><b>{html.escape(k)}</b></td>"
                    f"<td>{html.escape(str(v))}</td></tr>" for k, v in rows)
    body = _frame("#0d6efd", "Testing started", f"{run.repo_name} · {run.branch_name} · run #{run.id}",
                  f"<table style='border-collapse:collapse;'>{table}</table>"
                  f"<p style='margin-top:18px;'><a href='{BASE_URL}/tests/runs/{run.id}'>Watch it live &rarr;</a></p>"
                  f"<p style='color:#666;'>The report follows by email when the run finishes.</p>")
    _mail(run, suite, f"[{run.repo_name}/{run.branch_name}] Testing started — run #{run.id}", body)


def notify_finished(run_id: int) -> None:
    db.session.expire_all()
    run = db.session.get(TestRun, run_id)
    if run is None or run.status not in ("passed", "failed", "error") or not run.branch_id:
        return
    suite = TestSuite.query.filter_by(branch_id=run.branch_id).first()
    if suite is None or suite.email_mode == "never" or (suite.email_mode == "failures" and run.status == "passed"):
        return

    color = {"passed": "#198754", "failed": "#dc3545"}.get(run.status, "#6c757d")
    verdict = {"passed": "PASSED", "failed": "FAILED", "error": "ERROR"}[run.status]
    seconds = f"{run.duration_ms / 1000:.1f}s" if run.duration_ms else "—"
    summary = (f"<p style='font-size:16px;'><b>{run.passed}</b> of <b>{run.total}</b> passed"
               + (f" · <b style='color:#dc3545;'>{run.failed} failed</b>" if run.failed else "")
               + (f" · {run.skipped} skipped" if run.skipped else "")
               + (f" · {run.flaky} flaky" if run.flaky else "")
               + f" · {seconds}</p>")
    if run.error:
        summary += (f"<pre style='background:#fff3f3;border:1px solid #f5c2c7;padding:10px;white-space:pre-wrap;'>"
                    f"{html.escape(run.error[:3000])}</pre>")

    order = {"failed": 0, "flaky": 1, "skipped": 2, "passed": 3}
    rows, shots = [], []
    for t in sorted(run.results, key=lambda t: (order.get(t.status, 9), t.suite, t.project)):
        tone = {"passed": "#198754", "failed": "#dc3545", "flaky": "#b58105"}.get(t.status, "#6c757d")
        err = (f"<div style='color:#b02a37;font-size:12px;white-space:pre-wrap;'>{html.escape(qa_reports.short_error(t.error))}</div>"
               if t.error else "")
        warns = [w for w in (t.warnings or []) if not w.startswith("info:")]
        note = f"<div style='color:#8a6d00;font-size:12px;'>{len(warns)} warning(s)</div>" if warns else ""
        rows.append(f"<tr><td style='padding:6px 8px;border-top:1px solid #eee;'>{html.escape(t.title)}{err}{note}</td>"
                    f"<td style='padding:6px 8px;border-top:1px solid #eee;'>{html.escape(t.project)}</td>"
                    f"<td style='padding:6px 8px;border-top:1px solid #eee;color:{tone};'><b>{t.status}</b></td></tr>")
        if t.status in ("failed", "flaky") and t.screenshot and len(shots) < MAX_SHOTS:
            path = RUN_ROOT / str(run.id) / "screens" / t.screenshot
            if path.is_file() and path.stat().st_size < 2_000_000:
                shots.append((t.screenshot, path.read_bytes(), "image", "png"))

    table = ("<table style='border-collapse:collapse;width:100%;font-size:13px;'>"
             "<tr style='text-align:left;'><th style='padding:6px 8px;'>Test</th><th style='padding:6px 8px;'>Where</th>"
             "<th style='padding:6px 8px;'>Result</th></tr>" + "".join(rows) + "</table>") if rows else ""
    links = (f"<p style='margin-top:18px;'><a href='{BASE_URL}/tests/runs/{run.id}'>Open the run</a>"
             f" &nbsp;·&nbsp; <a href='{BASE_URL}/tests/runs/{run.id}/report/'>Full Playwright report</a></p>")
    n_bugs = len(qa_reports.bug_rows(run, BASE_URL))
    links += (f"<p style='color:#666;'>Attached: the test case report"
              + (f" and the bug report ({n_bugs} bug(s))" if n_bugs else "")
              + (f", and screenshots of {len(shots)} failed page(s)" if shots else "") + ".</p>")
    shots.insert(0, (f"test-case-report-run-{run.id}.html",
                     qa_reports.render_test_cases_html(run, BASE_URL).encode(), "text", "html"))
    if n_bugs:
        shots.insert(1, (f"bug-report-run-{run.id}.html",
                         qa_reports.render_bugs_html(run, BASE_URL).encode(), "text", "html"))
    body = _frame(color, f"Tests {verdict}", f"{run.repo_name} · {run.branch_name} · run #{run.id}",
                  summary + table + links)
    _mail(run, suite, f"[{run.repo_name}/{run.branch_name}] Tests {verdict} — {run.passed}/{run.total} passed · run #{run.id}",
          body, shots)


# run_id -> thread. A dropped connection redelivers the unacked message while
# the first attempt may still be running; it must not start a second copy.
_active: dict[int, threading.Thread] = {}


def _ack(channel, tag):
    if channel.is_open:
        channel.basic_ack(tag)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    app = make_app()
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    while True:
        try:
            conn = pika.BlockingConnection(qa_queue.connection_params(heartbeat=60))
            ch = conn.channel()
            qa_queue.declare(ch)
            ch.basic_qos(prefetch_count=1)

            def on_message(channel, method, _props, body, conn=conn):
                try:
                    run_id = int(json.loads(body)["run_id"])
                except Exception:
                    log.error("bad message %r — dropping", body[:200])
                    channel.basic_ack(method.delivery_tag)
                    return

                ack = functools.partial(_ack, channel, method.delivery_tag)
                running = _active.get(run_id)
                if running and running.is_alive():
                    log.info("run %s redelivered while still running — acking when it ends", run_id)
                    threading.Thread(
                        target=lambda: (running.join(), conn.add_callback_threadsafe(ack)),
                        daemon=True,
                    ).start()
                    return

                # Run in a thread so this connection keeps answering heartbeats
                # during long runs; ack from the connection's own thread.
                def work():
                    try:
                        execute(app, run_id)
                    except Exception:
                        log.exception("run %s crashed", run_id)
                        with app.app_context():
                            row = db.session.get(TestRun, run_id)
                            if row and row.is_active:
                                row.status, row.finished_at = "error", _utcnow()
                                row.error = "The test worker crashed — see journalctl -u packwork-test-worker."
                                db.session.commit()
                    finally:
                        try:
                            with app.app_context():
                                notify_finished(run_id)
                        except Exception:
                            log.exception("report email for run %s failed", run_id)
                        _active.pop(run_id, None)
                        conn.add_callback_threadsafe(ack)

                t = threading.Thread(target=work, name=f"run-{run_id}", daemon=True)
                _active[run_id] = t
                t.start()

            ch.basic_consume(queue=qa_queue.QUEUE, on_message_callback=on_message)
            log.info("waiting for test runs on %s", qa_queue.QUEUE)
            ch.start_consuming()
        except pika.exceptions.AMQPError as e:
            log.warning("RabbitMQ connection lost (%s) — reconnecting in 5s", e)
            time.sleep(5)


if __name__ == "__main__":
    main()
