"""Test case report and bug report for a test run.

Built from the stored TestRun / TestResult rows, as printable HTML (also
attached to the report email) or CSV for spreadsheets. No Flask here, so
qa.py and qa_worker.py render exactly the same thing.

Severity in the bug report is a first guess for triage:
  High   — the login, a flow that creates data, a server error (5xx), an
           uncaught JavaScript error or an error page
  Medium — any other failed check
  Low    — passed only on retry (flaky)
"""

import csv
import html
import io
import re
from collections import Counter

MODULES = {
    "auth": "Login", "login-check": "Login", "api": "API",
    "desktop": "Pages (desktop)", "mobile": "Pages (mobile)",
    "desktop-login": "Logged-in pages (desktop)", "mobile-login": "Logged-in pages (mobile)",
    "flow": "Flows", "flow-login": "Flows (logged in)",
}
DEVICES = {"mobile": "Chromium · Pixel 7 (mobile)", "mobile-login": "Chromium · Pixel 7 (mobile)",
           "api": "HTTP client (no browser)"}
STATUS = {"passed": "Pass", "failed": "Fail", "skipped": "Blocked", "flaky": "Flaky"}
ORDER = {"login": 0, "flow": 1, "ui": 2, "api": 3}


def short_error(err: str | None) -> str:
    """The first paragraph plus Expected/Received lines — the call log and code
    frame stay on the run page and in the Playwright report."""
    if not err:
        return ""
    paragraphs = err.strip().split("\n\n")
    keep = [paragraphs[0].strip()]
    keep += [ln.strip() for ln in err.splitlines()
             if ln.strip().startswith(("Expected", "Received")) and ln.strip() not in keep]
    return re.sub(r"^Error:\s*", "", "\n".join(keep))[:600]


def _module(r) -> str:
    if r.title.startswith("Form:"):
        return "Forms"
    for prefix, module in (("List:", "List pages"), ("View:", "View pages"), ("Edit:", "Edit pages")):
        if r.title.startswith(prefix):
            return module
    if r.title.startswith("Menu:") or r.title.startswith("Sidebar"):
        return "Menus"
    return MODULES.get(r.project, r.project)


def _ordered(results):
    return sorted(results, key=lambda r: (ORDER.get(r.suite, 9), _module(r), r.project, r.id))


def _steps(r) -> list[str]:
    return [s["title"] for s in (r.steps or [])]


def _actual(r) -> str:
    if r.status == "passed":
        return "As expected."
    if r.status == "flaky":
        return "Passed only on the second attempt; the first attempt failed."
    return short_error(r.error) or ("Not run." if r.status == "skipped" else "Failed.")


def _severity(r) -> str:
    if r.status == "flaky":
        return "Low"
    err = (r.error or "").lower()
    if (r.project == "auth" or "may create data" in " ".join(r.warnings or [])
            or "uncaught javascript" in err or "error page" in err or re.search(r"\b5\d\d\b", err)):
        return "High"
    return "Medium"


def test_case_rows(run, panel_url: str) -> list[dict]:
    rows = []
    for n, r in enumerate(_ordered(run.results), 1):
        rows.append({
            "id": f"TC-{n:03d}",
            "module": _module(r),
            "title": r.title,
            "device": DEVICES.get(r.project, "Chromium · desktop"),
            "steps": _steps(r) or ["Run the check"],
            "expected": r.expected or "",
            "actual": _actual(r),
            "status": STATUS.get(r.status, r.status),
            "seconds": f"{(r.duration_ms or 0) / 1000:.1f}",
            "screenshot": f"{panel_url}/tests/runs/{run.id}/screens/{r.screenshot}" if r.screenshot else "",
        })
    return rows


def bug_rows(run, panel_url: str) -> list[dict]:
    cases = {(c["title"], c["device"]): c["id"] for c in test_case_rows(run, panel_url)}
    rows = []
    for r in _ordered(run.results):
        if r.status not in ("failed", "flaky"):
            continue
        steps = r.steps or []
        failed_at = next((i for i, s in enumerate(steps) if not s.get("ok")), None)
        repro = [s["title"] + ("   ← fails here" if i == failed_at else "") for i, s in enumerate(steps)]
        first_line = (short_error(r.error).splitlines() or ["intermittent failure"])[0]
        rows.append({
            "id": f"BUG-{len(rows) + 1:03d}",
            "title": f"{r.title}: {first_line}"[:200],
            "module": _module(r),
            "severity": _severity(r),
            "status": "Open",
            "test_case": cases.get((r.title, DEVICES.get(r.project, "Chromium · desktop")), ""),
            "environment": f"{(run.selection or {}).get('base_url') or ''} · {DEVICES.get(r.project, 'Chromium · desktop')}",
            "steps": repro or ["Run the check"],
            "expected": r.expected or "",
            "actual": _actual(r),
            "screenshot": f"{panel_url}/tests/runs/{run.id}/screens/{r.screenshot}" if r.screenshot else "",
        })
    return rows


def observations(run) -> list[tuple[str, int]]:
    """Warnings that did not fail a test (console errors, failed requests…),
    most frequent first. Read-only holds are expected and left out."""
    seen = Counter()
    for r in run.results:
        for w in r.warnings or []:
            if not w.startswith(("info:", "read-only:")):
                seen[w] += 1
    return seen.most_common(50)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
_CSS = """
body{font-family:Arial,Helvetica,sans-serif;color:#1f2937;margin:24px;font-size:13px}
h1{font-size:20px;margin:0 0 4px} .sub{color:#6b7280;margin-bottom:16px}
.meta{display:flex;flex-wrap:wrap;gap:8px 24px;margin:0 0 16px;padding:10px 14px;background:#f8fafc;border:1px solid #e5e7eb;border-radius:6px}
.meta b{color:#374151}
table{border-collapse:collapse;width:100%} th,td{border:1px solid #e5e7eb;padding:6px 8px;vertical-align:top;text-align:left}
th{background:#f1f5f9;font-size:12px} ol{margin:0;padding-left:18px}
.Pass{color:#15803d;font-weight:bold} .Fail{color:#b91c1c;font-weight:bold} .Blocked{color:#6b7280;font-weight:bold}
.Flaky{color:#b45309;font-weight:bold} .High{color:#b91c1c;font-weight:bold} .Medium{color:#b45309;font-weight:bold}
.Low{color:#2563eb;font-weight:bold} .err{white-space:pre-wrap;color:#991b1b} .fail-step{color:#b91c1c;font-weight:bold}
@media print{body{margin:8mm} a{color:inherit}}
"""


def _e(s) -> str:
    return html.escape(str(s or ""))


def _meta(run, title: str, counts: str) -> str:
    sel = run.selection or {}
    when = run.started_at.strftime("%Y-%m-%d %H:%M UTC") if run.started_at else "—"
    items = [("Run", f"#{run.id}"), ("Repo / branch", f"{run.repo_name} / {run.branch_name}"),
             ("Site", sel.get("base_url") or "—"), ("API", sel.get("api_base_url") or "—"),
             ("Started", when), ("By", f"{run.triggered_by or '—'} ({run.trigger_type})"), ("Result", counts)]
    meta = "".join(f"<span><b>{_e(k)}:</b> {_e(v)}</span>" for k, v in items)
    return (f"<h1>{_e(title)}</h1><div class='sub'>{_e(run.repo_name)} · {_e(run.branch_name)} · "
            f"Playwright test run #{run.id}</div><div class='meta'>{meta}</div>")


def _ol(items, fail_marker=False) -> str:
    lis = []
    for s in items:
        cls = " class='fail-step'" if fail_marker and s.endswith("← fails here") else ""
        lis.append(f"<li{cls}>{_e(s)}</li>")
    return "<ol>" + "".join(lis) + "</ol>"


def _shot(url: str) -> str:
    return f"<a href='{_e(url)}'>view</a>" if url else "—"


def render_test_cases_html(run, panel_url: str) -> str:
    rows = test_case_rows(run, panel_url)
    c = Counter(r["status"] for r in rows)
    counts = f"{len(rows)} cases · {c['Pass']} pass · {c['Fail']} fail · {c['Blocked']} blocked · {c['Flaky']} flaky"
    body = "".join(
        f"<tr><td>{r['id']}</td><td>{_e(r['module'])}</td><td>{_e(r['title'])}<div class='sub'>{_e(r['device'])}</div></td>"
        f"<td>{_ol(r['steps'])}</td><td>{_e(r['expected'])}</td>"
        f"<td class='{'err' if r['status'] in ('Fail', 'Blocked') else ''}'>{_e(r['actual'])}</td>"
        f"<td class='{r['status']}'>{r['status']}</td><td>{r['seconds']}s</td><td>{_shot(r['screenshot'])}</td></tr>"
        for r in rows)
    return (f"<!doctype html><meta charset='utf-8'><title>Test case report · run #{run.id}</title><style>{_CSS}</style>"
            + _meta(run, "Test case report", counts)
            + "<table><tr><th>ID</th><th>Module</th><th>Test case</th><th>Steps</th><th>Expected result</th>"
              "<th>Actual result</th><th>Status</th><th>Time</th><th>Screenshot</th></tr>" + body + "</table>")


def render_bugs_html(run, panel_url: str) -> str:
    rows = bug_rows(run, panel_url)
    sev = Counter(r["severity"] for r in rows)
    counts = (f"{len(rows)} bug(s) · {sev['High']} high · {sev['Medium']} medium · {sev['Low']} low"
              if rows else "no bugs found")
    if rows:
        table = ("<table><tr><th>ID</th><th>Bug</th><th>Severity</th><th>Steps to reproduce</th>"
                 "<th>Expected</th><th>Actual</th><th>Screenshot</th></tr>" + "".join(
                     f"<tr><td>{r['id']}<div class='sub'>{_e(r['test_case'])}</div></td>"
                     f"<td><b>{_e(r['title'])}</b><div class='sub'>{_e(r['module'])} · {_e(r['environment'])} · {r['status']}</div></td>"
                     f"<td class='{r['severity']}'>{r['severity']}</td><td>{_ol(r['steps'], True)}</td>"
                     f"<td>{_e(r['expected'])}</td><td class='err'>{_e(r['actual'])}</td><td>{_shot(r['screenshot'])}</td></tr>"
                     for r in rows) + "</table>")
    else:
        table = "<p class='Pass'>No failed or flaky tests in this run.</p>"
    obs = observations(run)
    if obs:
        table += ("<h1 style='margin-top:24px;font-size:16px'>Observations (warnings, not failures)</h1>"
                  "<table><tr><th>Warning</th><th>Seen in tests</th></tr>"
                  + "".join(f"<tr><td>{_e(w)}</td><td>{n}</td></tr>" for w, n in obs) + "</table>")
    return (f"<!doctype html><meta charset='utf-8'><title>Bug report · run #{run.id}</title><style>{_CSS}</style>"
            + _meta(run, "Bug report", counts) + table
            + "<p class='sub' style='margin-top:16px'>Severity is a first guess for triage: High = login, data-creating "
              "flow, server error, JavaScript error or error page; Medium = other failures; Low = passed only on retry.</p>")


CASE_FIELDS = ["id", "module", "title", "device", "steps", "expected", "actual", "status", "seconds", "screenshot"]
BUG_FIELDS = ["id", "title", "module", "severity", "status", "test_case", "environment", "steps",
              "expected", "actual", "screenshot"]


def render_csv(rows: list[dict], fields: list[str]) -> str:
    """CSV with a header row even when there are no rows (a run with no bugs)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for r in rows:
        w.writerow({k: " | ".join(f"{i + 1}. {s}" for i, s in enumerate(v)) if isinstance(v, list) else v
                    for k, v in r.items()})
    return "﻿" + buf.getvalue()   # BOM so Excel reads UTF-8
