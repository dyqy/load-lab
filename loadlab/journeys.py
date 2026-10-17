from __future__ import annotations

import json
from pathlib import Path

DEMO_JOURNEY = {
    "id": "demo_browse",
    "name": "Harbor Notes browse",
    "demo": True,
    "summary": "Homepage, guide, an expand action, a harmless search, then back home. Paths match the local demo fixture.",
    "steps": [
        {
            "action": "open",
            "path": "/",
            "selector": "body",
            "expect_status": 200,
            "expect_text": "Harbor Notes",
        },
        {
            "action": "click_link",
            "path": "/guide",
            "selector": "a#nav-guide",
            "expect_status": 200,
            "expect_text": "Field guide",
        },
        {
            "action": "click",
            "path": "/guide",
            "selector": "#expand",
            "expect_status": 200,
            "expect_text": "Capacity notes",
        },
        {
            "action": "search",
            "path": "/search",
            "selector": "input[name='q']",
            "submit_selector": "#search-submit",
            "text": "capacity",
            "expect_status": 200,
            "expect_text": "Results for capacity",
        },
        {
            "action": "click_link",
            "path": "/",
            "selector": "a#nav-home",
            "expect_status": 200,
            "expect_text": "Harbor Notes",
        },
    ],
}


def load_scenarios(directory: Path) -> list[dict]:
    scenarios = [DEMO_JOURNEY]
    if not directory.is_dir():
        return scenarios
    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or "steps" not in payload:
            continue
        payload["id"] = str(payload.get("id") or path.stem)
        payload["source"] = str(path)
        scenarios = [item for item in scenarios if item["id"] != payload["id"]]
        scenarios.append(payload)
    return scenarios
