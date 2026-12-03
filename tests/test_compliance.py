"""Unit tests for Track 1 compliance auditing, preflight doctor, task.toml metadata, and portable reports."""

from __future__ import annotations

import tomllib
from pathlib import Path

from factory.compliance import _check_security_and_network_scope, run_compliance_audit, run_doctor
from factory.models import FactoryRunSummary
from factory.packager import render_task_toml
from factory.reporter import render_validation_report

WORKSPACE = Path(__file__).resolve().parent.parent


def test_render_task_toml_includes_repo_license_and_validates_harbor() -> None:
    raw = render_task_toml(
        task_id="task_99",
        title="Add sample feature",
        subsystem_slug="type_system",
        base_commit="cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
    )
    parsed = tomllib.loads(raw)
    md = parsed["metadata"]
    assert md["repository"] == "https://github.com/pallets/click"
    assert md["repo_name"] == "pallets/click"
    assert md["release_tag"] == "8.5.1"
    assert md["language"] == "python"
    assert md["license"] == "BSD-3-Clause"
    assert len(md["base_commit"]) == 40

    from harbor.models.task.config import TaskConfig

    cfg = TaskConfig.model_validate_toml(raw)
    assert cfg.metadata["license"] == "BSD-3-Clause"
    assert cfg.metadata["repository"] == "https://github.com/pallets/click"


def test_security_and_network_scope_catches_disallowed_imports_and_secrets() -> None:
    clean_test = "import click\ndef test_ok():\n    assert click is not None\n"
    assert _check_security_and_network_scope(clean_test, "") == []

    bad_net = "import requests\ndef test_net():\n    requests.get('https://example.com')\n"
    issues = _check_security_and_network_scope(bad_net, "")
    assert any("requests" in i for i in issues)

    synthetic_token = "gsk" + "_" + "1234567890abcdef1234567890"
    bad_secret = f"KEY = '{synthetic_token}'\n"
    issues_sec = _check_security_and_network_scope("def test_x(): pass\n", bad_secret)
    assert any("token pattern" in i for i in issues_sec)


def test_doctor_and_compliance_audit_pass_on_workspace() -> None:
    doc = run_doctor(workspace_root=WORKSPACE)
    assert doc.passed, [c for c in doc.checks if c.status == "FAIL"]

    aud = run_compliance_audit(
        workspace_root=WORKSPACE,
        tasks_dir="tasks",
        logs_dir="validation_logs",
    )
    assert aud.passed, [c for c in aud.checks if c.status == "FAIL"]
    assert len(aud.task_results) == 5
    for tr in aud.task_results:
        assert tr["nop_reward"] == 0.0
        assert tr["oracle_reward"] == 1.0
        assert tr["license"] == "BSD-3-Clause"
        assert tr["repository"] == "https://github.com/pallets/click"


def test_validation_report_uses_portable_paths_and_documents_failure_cases() -> None:
    summary_path = WORKSPACE / "validation_logs" / "factory_summary.json"
    summary = FactoryRunSummary.model_validate_json(summary_path.read_text(encoding="utf-8"))
    for sim_base in (WORKSPACE, Path("/home/runner/work/coding_factory/coding_factory")):
        md = render_validation_report(
            summary,
            base_dir=sim_base,
            logs_dir=WORKSPACE / "validation_logs",
        )
        assert str(sim_base) not in md
        assert "/home/amarjit-singh/" not in md
        assert "harbor run -p tasks/task_01 -a nop" in md
        assert "logs: `validation_logs/task_01/nop`" in md
        assert "Failure Cases, Automated Recovery & Manual Fixes" in md
        assert "Manual Fixes to Generated Task Packages:" in md
        assert "BSD-3-Clause" in md


def test_gemini_uses_header_not_url_query_key() -> None:
    llm_src = (WORKSPACE / "factory" / "llm.py").read_text(encoding="utf-8")
    assert "x-goog-api-key" in llm_src
    assert "?key={api_key}" not in llm_src


def test_local_nop_leak_precheck_detects_baseline_passing_test() -> None:
    from factory.config import DEFAULT_BASE_COMMIT
    from factory.generator import _find_local_nop_leaks

    repo = WORKSPACE / ".cache" / "click"
    if not repo.exists():
        return
    sample_tests = (
        "import click\n"
        "def test_leaking_baseline():\n"
        "    assert click.style('ok') is not None\n"
        "def test_properly_failing():\n"
        "    from click.types import NonExistentBrandNewType\n"
        "    assert NonExistentBrandNewType is not None\n"
    )
    leaks = _find_local_nop_leaks(repo, DEFAULT_BASE_COMMIT, sample_tests)
    assert leaks == ["test_feature.py::test_leaking_baseline"]

