"""Hand-written Playwright flows available to test suites.

Each app keeps its flows in qa_runner/flows/<app>/ with a manifest.json:
    {"app": "Packworx", "flows": [{"id": "packworx/menus", "title": ..., "description": ...,
                                    "needs_login": true, "writes": false}, ...]}
The flow's spec file is qa_runner/flows/<id>.spec.js.
"""

import json
from pathlib import Path

FLOWS_DIR = Path(__file__).resolve().parent / "qa_runner" / "flows"


def available_flows() -> dict:
    """flow id -> {app, title, description, needs_login, writes, file}, in manifest order."""
    out = {}
    for manifest in sorted(FLOWS_DIR.glob("*/manifest.json")):
        try:
            data = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        for f in data.get("flows", []):
            spec = FLOWS_DIR / f"{f['id']}.spec.js"
            if not spec.is_file():
                continue
            out[f["id"]] = {
                "app": data.get("app", manifest.parent.name),
                "title": f.get("title", f["id"]),
                "description": f.get("description", ""),
                "needs_login": bool(f.get("needs_login")),
                "writes": bool(f.get("writes")),
                "file": f"flows/{f['id']}.spec.js",
            }
    return out
