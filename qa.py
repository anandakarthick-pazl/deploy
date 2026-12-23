"""
Playwright testing — per-branch test suites and test runs.

A branch's suite lists UI pages and API checks against its *deployed* URLs.
"Run tests" snapshots the chosen items onto a TestRun row and publishes the
run id to RabbitMQ; qa_worker.py runs Playwright and writes the results back.

Text formats used by the suite form (one item per line, `#` = comment):
    pages       /path | Name | text that must appear
    api checks  METHOD /path | expected status(es) | Name | body must contain | max ms | JSON body
    headers     Header-Name: value
"""

import os
from datetime import datetime, timezone
from pathlib import Path

from flask import (Blueprint, Response, abort, flash, jsonify, redirect, render_template,
                   request, send_from_directory, url_for)
from flask_login import current_user

import audit
import qa_queue
import qa_reports
from qa_flows import available_flows
from models import Branch, TestRun, TestSuite, db
from permissions import requires_permission

qa_bp = Blueprint("qa", __name__)

RUN_ROOT = Path(os.getenv("QA_RUN_ROOT", "/var/lib/packwork-deploy/test-runs"))
LOG_DIR  = Path(os.getenv("QA_LOG_DIR", "/var/log/packwork-deploy/tests"))
METHODS  = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
EMAIL_MODES = {"always": "Always — “testing started” + the report",
               "failures": "Only when tests fail",
               "never": "Never"}

# preset -> Playwright projects. Pages run in the desktop/mobile projects,
# API checks in the api project.
PRESETS = {
    "smoke":  ("Smoke",   "Desktop pages + API checks — use after every change", ["desktop", "api"]),
    "full":   ("Full",    "Desktop + mobile pages + API checks — before a release", ["desktop", "mobile", "api"]),
    "ui":     ("UI only", "Desktop + mobile pages", ["desktop", "mobile"]),
    "api":    ("API only", "API checks", ["api"]),
    "custom": ("Custom",  "Pick exactly what to run", None),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _check_branch_access(branch):
    if not branch or not branch.repo:
        abort(404)
    if not current_user.can_access_repo(branch.repo):
        abort(403)


def _check_run_access(run):
    if run.branch_id:
        _check_branch_access(Branch.query.get(run.branch_id))
    elif not current_user.is_admin:
        abort(403)


def _lines(text: str):
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if line and not line.startswith("#"):
            yield line


def _fields(line: str, n: int) -> list:
    parts = [p.strip() for p in line.split("|", n - 1)]
    return parts + [""] * (n - len(parts))


def parse_pages(text: str) -> list:
    out = []
    for line in _lines(text):
        path, name, expect_text = _fields(line, 3)
        if not (path.startswith("/") or path.startswith("http")):
            raise ValueError(f"Page '{path}' must start with / or http")
        item = {"path": path}
        if name:
            item["name"] = name
        if expect_text:
            item["expect_text"] = expect_text
        out.append(item)
    return out


def parse_api_checks(text: str) -> list:
    out = []
    for line in _lines(text):
        target, status, name, contains, max_ms, body = _fields(line, 6)
        method, _, path = target.partition(" ")
        method, path = method.upper(), path.strip()
        if method not in METHODS or not path:
            raise ValueError(f"API check '{line}' must start with a method and path, e.g. GET /health")
        for code in status.replace(",", " ").split():
            if not code.isdigit():
                raise ValueError(f"API check '{line}': status '{status}' must be numbers like 200 or 200 401")
        if max_ms and not max_ms.isdigit():
            raise ValueError(f"API check '{line}': max ms '{max_ms}' must be a number")
        item = {"method": method, "path": path}
        for key, val in (("status", status), ("name", name), ("contains", contains),
                         ("max_ms", max_ms), ("body", body)):
            if val:
                item[key] = int(val) if key == "max_ms" else val
        out.append(item)
    return out


def parse_headers(text: str) -> dict:
    out = {}
    for line in _lines(text):
        name, sep, value = line.partition(":")
        if not sep or not name.strip():
            raise ValueError(f"Header '{line}' must look like Name: value")
        out[name.strip()] = value.strip()
    return out


def pages_text(pages) -> str:
    rows = []
    for p in pages or []:
        parts = [p.get("path", ""), p.get("name", ""), p.get("expect_text", "")]
        while parts and not parts[-1]:
            parts.pop()
        rows.append(" | ".join(parts))
    return "\n".join(rows)


def api_checks_text(checks) -> str:
    rows = []
    for c in checks or []:
        parts = [f"{c.get('method', 'GET')} {c.get('path', '')}", str(c.get("status", "")),
                 c.get("name", ""), c.get("contains", ""), str(c.get("max_ms", "")), c.get("body", "")]
        while parts and not parts[-1]:
            parts.pop()
        rows.append(" | ".join(parts))
    return "\n".join(rows)


def headers_text(headers) -> str:
    return "\n".join(f"{k}: {v}" for k, v in (headers or {}).items())


def page_label(p: dict) -> str:
    return f"{p['name']} ({p['path']})" if p.get("name") else p["path"]


def check_label(c: dict) -> str:
    base = f"{c.get('method', 'GET')} {c.get('path')}"
    return f"{c['name']} — {base}" if c.get("name") else base


for _fn in (pages_text, api_checks_text, headers_text, page_label, check_label, available_flows):
    qa_bp.add_app_template_global(_fn)


def usable_flows(suite: TestSuite, flow_ids) -> list:
    """The given flows that exist, are switched on for the suite, and may run:
    login flows need the suite's login, write flows need allow_write_flows."""
    avail = available_flows()
    out = []
    for fid in flow_ids or []:
        f = avail.get(fid)
        if (not f or fid not in (suite.flows or [])
                or (f["needs_login"] and not suite.login_enabled)
                or (f["writes"] and not suite.allow_write_flows)):
            continue
        out.append(fid)
    return out


def build_selection(suite: TestSuite, devices: list, pages: list, checks: list,
                    private_pages: list = (), run_login: bool = False, flows: list = ()) -> dict:
    """Turn what was ticked into Playwright projects and snapshot the items.

    `devices` is any of desktop / mobile / api. Projects with nothing to run
    are dropped. Logged-in pages run in desktop-login / mobile-login, which
    depend on `auth` (the login test); Playwright runs that first itself.
    """
    devices = [d for d in devices if d in ("desktop", "mobile", "api")]
    ui = [d for d in devices if d != "api"]
    login = suite.login_enabled
    private_pages = list(private_pages) if login else []

    projects = []
    if pages:
        projects += ui
    if private_pages:
        projects += [f"{d}-login" for d in ui]
    if checks and "api" in devices:
        projects.append("api")
    flows = usable_flows(suite, flows)
    avail = available_flows()
    if any(not avail[f]["needs_login"] for f in flows):
        projects.append("flow")
    if any(avail[f]["needs_login"] for f in flows):
        projects.append("flow-login")
    api_use_login = bool(login and suite.api_use_login and "api" in projects)
    if login and (run_login or api_use_login or any(p.endswith("-login") for p in projects)):
        projects.append("auth")
        if suite.login_check_invalid:
            projects.append("login-check")

    return {
        "projects": projects,
        "base_url": suite.base_url,
        "api_base_url": suite.api_base_url,
        "pages": pages if any(p in projects for p in ("desktop", "mobile")) else [],
        "private_pages": private_pages if any(p.endswith("-login") for p in projects) else [],
        "api_checks": checks if "api" in projects else [],
        "api_use_login": api_use_login,
        "flows": flows,
    }


def active_run(branch_id: int):
    return (TestRun.query
            .filter(TestRun.branch_id == branch_id,
                    TestRun.status.in_(("queued", "running", "cancelling")))
            .order_by(TestRun.id.desc()).first())


def create_run(branch: Branch, selection: dict, preset: str, triggered_by: str,
               trigger_type: str = "manual", deploy_id=None) -> TestRun:
    """Insert the run and publish it. A failed publish leaves the run in `error`."""
    run = TestRun(
        branch_id=branch.id, repo_name=branch.repo.name, branch_name=branch.name,
        deploy_id=deploy_id, preset=preset, selection=selection, status="queued",
        triggered_by=triggered_by, trigger_type=trigger_type,
    )
    db.session.add(run)
    db.session.commit()
    try:
        qa_queue.publish_run(run.id)
    except Exception as e:
        run.status = "error"
        run.error = f"Could not queue the run on RabbitMQ: {e}"
        db.session.commit()
    return run


def run_for_deploy(branch_id: int, deploy_id, triggered_by: str):
    """Called after a successful deploy. Returns the run id, or None."""
    suite = TestSuite.query.filter_by(branch_id=branch_id).first()
    if not suite or not suite.run_after_deploy or active_run(branch_id):
        return None
    preset = suite.after_deploy_preset if suite.after_deploy_preset in PRESETS else "smoke"
    projects = PRESETS[preset][2] or PRESETS["smoke"][2]
    # Flows that create data never run on their own after a deploy.
    flows = [f for f in (suite.flows or []) if not available_flows().get(f, {}).get("writes")]
    selection = build_selection(suite, projects, suite.pages or [], suite.api_checks or [],
                                suite.private_pages or [], run_login=True, flows=flows)
    if not selection["projects"]:
        return None
    branch = Branch.query.get(branch_id)
    return create_run(branch, selection, preset, triggered_by,
                      trigger_type="deploy", deploy_id=deploy_id).id


def _log_tail(run_id: int, limit: int = 30_000) -> str:
    path = LOG_DIR / f"{run_id}.log"
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Suite configuration
# ---------------------------------------------------------------------------
@qa_bp.route("/branches/<int:branch_id>/tests/suite", methods=["GET", "POST"])
@requires_permission("tests.manage")
def suite_edit(branch_id):
    branch = Branch.query.get_or_404(branch_id)
    _check_branch_access(branch)
    suite = TestSuite.query.filter_by(branch_id=branch.id).first()
    form = request.form if request.method == "POST" else None

    if request.method == "POST":
        try:
            pages   = parse_pages(form.get("pages", ""))
            private = parse_pages(form.get("private_pages", ""))
            checks  = parse_api_checks(form.get("api_checks", ""))
            headers = parse_headers(form.get("api_headers", ""))
            base_url = form.get("base_url", "").strip().rstrip("/")
            api_url  = form.get("api_base_url", "").strip().rstrip("/")
            if pages and not base_url.startswith(("http://", "https://")):
                raise ValueError("Site URL must start with http:// or https:// when pages are listed.")
            if api_url and not api_url.startswith(("http://", "https://")):
                raise ValueError("API URL must start with http:// or https://")
            if checks and not (api_url or base_url):
                raise ValueError("API checks need an API URL (or a Site URL to fall back to).")
            preset = form.get("after_deploy_preset", "smoke")
            if preset not in PRESETS or preset == "custom":
                preset = "smoke"

            # Login: an empty password field keeps the saved one, so the form
            # never has to send it back to the browser.
            login_path = form.get("login_path", "").strip()
            login_user = form.get("login_username", "").strip()
            login_pass = form.get("login_password", "") or (suite.login_password if suite else "")
            if login_path:
                if not (login_path.startswith("/") or login_path.startswith(("http://", "https://"))):
                    raise ValueError("Login page must start with / or http")
                if not base_url:
                    raise ValueError("The login flow needs the Site URL.")
                if not (login_user and login_pass):
                    raise ValueError("The login flow needs a test username and password.")
            if private and not login_path:
                raise ValueError("Pages that need login require the Login section to be filled in.")

            read_only = bool(form.get("read_only"))
            if read_only:
                unsafe = [check_label(c) for c in checks if c["method"] not in SAFE_METHODS]
                if unsafe:
                    raise ValueError("Read-only mode allows only GET, HEAD and OPTIONS API checks — these could "
                                     "change data: " + "; ".join(unsafe))
            recipients = [r.strip() for r in form.get("report_recipients", "").replace("\n", ",").split(",")
                          if r.strip()]
            for r in recipients:
                if "@" not in r:
                    raise ValueError(f"'{r}' is not an email address.")
            flows = [f for f in form.getlist("flow") if f in available_flows()]
            if any(available_flows()[f]["needs_login"] for f in flows) and not login_path:
                raise ValueError("A flow you ticked needs login — fill in the Login section.")
            email_mode = form.get("email_mode", "always")
            if email_mode not in EMAIL_MODES:
                email_mode = "always"
        except ValueError as e:
            flash(str(e), "danger")
            return render_template("test_suite_form.html", branch=branch, suite=suite, form=form,
                                   presets=PRESETS, email_modes=EMAIL_MODES)

        if suite is None:
            suite = TestSuite(branch_id=branch.id)
            db.session.add(suite)
        suite.base_url, suite.api_base_url = base_url or None, api_url or None
        suite.pages, suite.api_checks, suite.api_headers = pages, checks, headers or None
        suite.private_pages = private
        if login_path:
            suite.login_path, suite.login_username, suite.login_password = login_path, login_user, login_pass
        else:
            # Turning login off also forgets the stored test credentials.
            suite.login_path = suite.login_username = suite.login_password = None
        for field in ("success", "pre_click", "user_selector", "pass_selector",
                      "submit_selector", "token_key"):
            setattr(suite, f"login_{field}", form.get(f"login_{field}", "").strip() or None)
        suite.login_check_invalid = bool(form.get("login_check_invalid"))
        suite.api_use_login = bool(form.get("api_use_login"))
        suite.read_only = read_only
        suite.flows = flows or None
        suite.allow_write_flows = bool(form.get("allow_write_flows"))
        suite.email_mode = email_mode
        suite.report_recipients = recipients or None
        suite.strict_console   = bool(form.get("strict_console"))
        suite.run_after_deploy = bool(form.get("run_after_deploy"))
        suite.after_deploy_preset = preset
        suite.warmup_seconds  = max(0, min(300, int(form.get("warmup_seconds") or 10)))
        suite.timeout_seconds = max(60, min(3600, int(form.get("timeout_seconds") or 900)))
        db.session.commit()
        audit.log("tests.suite_update", "branch", branch.id, f"{branch.repo.name}/{branch.name}",
                  details={"pages": len(pages), "private_pages": len(private),
                           "api_checks": len(checks), "login": suite.login_enabled,
                           "run_after_deploy": suite.run_after_deploy})
        flash(f"Test suite saved: {len(pages)} public page(s), {len(private)} logged-in page(s), "
              f"{len(checks)} API check(s){', login flow on' if suite.login_enabled else ''}.", "success")
        return redirect(url_for("qa.start", branch_id=branch.id))

    return render_template("test_suite_form.html", branch=branch, suite=suite, form=None,
                           presets=PRESETS, email_modes=EMAIL_MODES)


# ---------------------------------------------------------------------------
# Start a run
# ---------------------------------------------------------------------------
@qa_bp.route("/branches/<int:branch_id>/tests", methods=["GET", "POST"])
@requires_permission("tests.run")
def start(branch_id):
    branch = Branch.query.get_or_404(branch_id)
    _check_branch_access(branch)
    suite = TestSuite.query.filter_by(branch_id=branch.id).first()
    if suite is None or not (suite.pages or suite.api_checks or suite.login_path or suite.flows):
        flash("Set up this branch's test suite first: which pages to open and which APIs to call.", "info")
        if current_user.has_permission("tests.manage"):
            return redirect(url_for("qa.suite_edit", branch_id=branch.id))
        return redirect(url_for("admin.repo_detail", repo_id=branch.repo_id))

    if request.method == "POST":
        running = active_run(branch.id)
        if running:
            flash("A test run is already queued or running for this branch.", "warning")
            return redirect(url_for("qa.run_detail", run_id=running.id))

        # Test account typed on this page is saved on the branch's suite, so
        # the next run uses it. An empty password keeps the saved one.
        if suite.login_path:
            new_user = request.form.get("login_username", "").strip()
            new_pass = request.form.get("login_password", "")
            if (new_user and new_user != suite.login_username) or new_pass:
                suite.login_username = new_user or suite.login_username
                if new_pass:
                    suite.login_password = new_pass
                db.session.commit()
                audit.log("tests.credentials_update", "branch", branch.id,
                          f"{branch.repo.name}/{branch.name}",
                          details={"username": suite.login_username, "password_changed": bool(new_pass)})
            if request.form.get("run_login") and not suite.login_enabled:
                flash("Enter the test username and password to run the login test.", "warning")
                return redirect(url_for("qa.start", branch_id=branch.id))

        preset = request.form.get("preset", "smoke")
        if preset not in PRESETS:
            preset = "custom"
        projects = [p for p in ("desktop", "mobile", "api") if request.form.get(f"project_{p}")]
        page_idx  = {int(i) for i in request.form.getlist("page") if i.isdigit()}
        check_idx = {int(i) for i in request.form.getlist("check") if i.isdigit()}
        private_idx = {int(i) for i in request.form.getlist("private_page") if i.isdigit()}
        pages   = [p for i, p in enumerate(suite.pages or []) if i in page_idx]
        private = [p for i, p in enumerate(suite.private_pages or []) if i in private_idx]
        checks  = [c for i, c in enumerate(suite.api_checks or []) if i in check_idx]

        selection = build_selection(suite, projects, pages, checks, private,
                                    run_login=bool(request.form.get("run_login")),
                                    flows=request.form.getlist("flow"))
        if not selection["projects"]:
            flash("Nothing to run — tick at least one page with Desktop/Mobile, one API check with API, "
                  "a flow, or Test login.", "warning")
            return redirect(url_for("qa.start", branch_id=branch.id))

        run = create_run(branch, selection, preset, current_user.username)
        audit.log("tests.run", "branch", branch.id, f"{branch.repo.name}/{branch.name}",
                  details={"run_id": run.id, "preset": preset, "projects": selection["projects"]})
        if run.status == "error":
            flash(run.error, "danger")
        return redirect(url_for("qa.run_detail", run_id=run.id))

    recent = (TestRun.query.filter_by(branch_id=branch.id)
              .order_by(TestRun.id.desc()).limit(10).all())
    return render_template("test_start.html", branch=branch, suite=suite, presets=PRESETS,
                           recent=recent, running=active_run(branch.id))


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------
@qa_bp.route("/tests")
@requires_permission("tests.view")
def runs():
    q = TestRun.query.order_by(TestRun.id.desc())
    if not current_user.is_admin:
        allowed = [b.id for r in current_user.repos for b in r.branches]
        q = q.filter(TestRun.branch_id.in_(allowed or [0]))
    return render_template("test_runs.html", runs=q.limit(100).all())


@qa_bp.route("/tests/runs/<int:run_id>")
@requires_permission("tests.view")
def run_detail(run_id):
    run = TestRun.query.get_or_404(run_id)
    _check_run_access(run)
    branch = Branch.query.get(run.branch_id) if run.branch_id else None
    has_report = (RUN_ROOT / str(run.id) / "report" / "index.html").exists()
    return render_template("test_run.html", run=run, branch=branch, has_report=has_report,
                           log=_log_tail(run.id))


@qa_bp.route("/tests/runs/<int:run_id>/status")
@requires_permission("tests.view")
def run_status(run_id):
    """Polled by the run page while the run is active."""
    run = TestRun.query.get_or_404(run_id)
    _check_run_access(run)
    return jsonify(status=run.status, done=not run.is_active, log=_log_tail(run.id),
                   total=run.total, passed=run.passed, failed=run.failed, error=run.error)


@qa_bp.route("/tests/runs/<int:run_id>/cancel", methods=["POST"])
@requires_permission("tests.run")
def run_cancel(run_id):
    run = TestRun.query.get_or_404(run_id)
    _check_run_access(run)
    if run.status == "queued":
        # The worker skips any run that is no longer queued when its message comes up.
        run.status, run.finished_at = "cancelled", datetime.now(timezone.utc).replace(tzinfo=None)
        run.error = "Cancelled before it started."
    elif run.status == "running":
        run.status = "cancelling"
    else:
        flash("This run has already finished.", "info")
        return redirect(url_for("qa.run_detail", run_id=run.id))
    db.session.commit()
    audit.log("tests.cancel", "test_run", run.id, f"{run.repo_name}/{run.branch_name}")
    flash("Cancelling — the worker stops the run within a few seconds.", "info")
    return redirect(url_for("qa.run_detail", run_id=run.id))


@qa_bp.route("/tests/runs/<int:run_id>/report/")
@qa_bp.route("/tests/runs/<int:run_id>/report/<path:filename>")
@requires_permission("tests.view")
def run_report(run_id, filename="index.html"):
    """Playwright's HTML report, served as-is (it uses relative asset paths)."""
    run = TestRun.query.get_or_404(run_id)
    _check_run_access(run)
    return send_from_directory(RUN_ROOT / str(run.id) / "report", filename)


@qa_bp.route("/tests/runs/<int:run_id>/test-cases")
@qa_bp.route("/tests/runs/<int:run_id>/bugs", endpoint="run_bug_report")
@requires_permission("tests.view")
def run_case_report(run_id):
    """Test case report or bug report — printable HTML, or ?format=csv."""
    run = TestRun.query.get_or_404(run_id)
    _check_run_access(run)
    panel = request.url_root.rstrip("/")
    bugs = request.path.endswith("/bugs")
    if request.args.get("format") == "csv":
        rows = (qa_reports.bug_rows if bugs else qa_reports.test_case_rows)(run, panel)
        name = f"{'bug-report' if bugs else 'test-cases'}-run-{run.id}.csv"
        fields = qa_reports.BUG_FIELDS if bugs else qa_reports.CASE_FIELDS
        return Response(qa_reports.render_csv(rows, fields), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}"})
    render = qa_reports.render_bugs_html if bugs else qa_reports.render_test_cases_html
    return Response(render(run, panel), mimetype="text/html")


@qa_bp.route("/tests/runs/<int:run_id>/screens/<path:filename>")
@requires_permission("tests.view")
def run_screenshot(run_id, filename):
    run = TestRun.query.get_or_404(run_id)
    _check_run_access(run)
    return send_from_directory(RUN_ROOT / str(run.id) / "screens", filename)
