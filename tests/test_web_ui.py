"""Unit tests for the FastAPI Web GUI Control Room (`factory/web_ui.py`)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factory.web_ui import create_app

WORKSPACE = Path("/home/amarjit-singh/coding_factory")


def test_web_ui_serves_html_and_redacts_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_secret = "SUPER_SECRET_KEY_VALUE_12345"
    monkeypatch.setenv("GEMINI_API_KEY", fake_secret)

    app = create_app(workspace_root=WORKSPACE)
    client = TestClient(app)

    # 1) HTML BenchForge Studio & static assets serve cleanly
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "BenchForge" in r_home.text
    assert fake_secret not in r_home.text

    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/favicon.svg").status_code == 200

    # 2) /api/status returns provider availability booleans, NEVER raw keys
    r_status = client.get("/api/status")
    assert r_status.status_code == 200
    assert fake_secret not in r_status.text
    data = r_status.json()
    assert data["providers_configured"]["gemini"] is True
    assert "harbor_version" in data

    # 3) /api/summary & /api/report load cleanly
    r_sum = client.get("/api/summary")
    assert r_sum.status_code == 200
    assert "summary" in r_sum.json()

    r_rep = client.get("/api/report")
    assert r_rep.status_code == 200
    assert "#" in r_rep.text

    # 4) Path traversal is blocked on /api/tasks/{task_id}
    r_bad = client.get("/api/tasks/..%2F.env")
    assert r_bad.status_code in (400, 404)

    # 5) Inspect generated task_01 if present
    if (WORKSPACE / "tasks" / "task_01").is_dir():
        r_t1 = client.get("/api/tasks/task_01")
        assert r_t1.status_code == 200
        t1 = r_t1.json()
        assert t1["task_id"] == "task_01"
        assert t1["instruction_md"]
        assert t1["patch_diff"]
        assert t1["test_feature_py"]


@pytest.mark.skipif(not (WORKSPACE / ".cache" / "click").is_dir(), reason="Local Click clone not present")
def test_web_ui_context_benchmark_endpoint() -> None:
    app = create_app(workspace_root=WORKSPACE)
    client = TestClient(app)
    r = client.get("/api/context-benchmark")
    assert r.status_code == 200
    data = r.json()
    assert data["total_raw_tokens"] > 50000
    assert len(data["subsystems"]) == 5
    assert all(row["repo_map_saved_pct"] >= 95.0 for row in data["subsystems"])
