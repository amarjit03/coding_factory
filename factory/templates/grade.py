#!/usr/bin/env python3
"""Self-contained Harbor verifier grading script bundled inside every task's tests/ directory.

Runs fail_to_pass and pass_to_pass in SEPARATE Python subprocesses so global singletons
(e.g. click.STRING / click.INT / os.environ) can never leak across suites.

Enforces the exact reward matrix from plan.md:
- Any pass_to_pass failure (or missing expected pass_to_pass test) -> reward 0.0
- All fail_to_pass pass (and no regressions) -> reward 1.0
- Partial fail_to_pass pass (and no regressions) -> fractional passed / total
- Never exits non-zero; always writes /logs/verifier/reward.txt and details.json.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

_SUBPROCESS_RUNNER = r"""
import json, os, sys, pytest

class _OutcomeRecorder:
    def __init__(self):
        self.outcomes = {}
        self.failures = {}

    def pytest_runtest_logreport(self, report):
        nodeid = report.nodeid
        if report.when == "call":
            self.outcomes[nodeid] = report.outcome
            if report.failed:
                self.failures[nodeid] = str(report.longrepr)[:4000]
        elif report.when in ("setup", "teardown") and report.failed:
            self.outcomes[nodeid] = "failed"
            self.failures[nodeid] = str(report.longrepr)[:4000]
        elif report.when == "setup" and report.skipped:
            self.outcomes.setdefault(nodeid, "skipped")

    def pytest_collectreport(self, report):
        if report.failed:
            self.failures[f"COLLECT::{report.nodeid}"] = str(report.longrepr)[:4000]

out_json = sys.argv[1]
pytest_args = sys.argv[2:]
rec = _OutcomeRecorder()
rc = int(pytest.main(pytest_args, plugins=[rec]))
with open(out_json, "w", encoding="utf-8") as fh:
    json.dump({"rc": rc, "outcomes": rec.outcomes, "failures": rec.failures}, fh)
"""


def _run_pytest_isolated(pytest_args: list[str], cwd: Path) -> tuple[int, dict[str, str], dict[str, str]]:
    """Run pytest in a fresh isolated subprocess and return (rc, outcomes, failures)."""
    with tempfile.NamedTemporaryFile(prefix="grade_", suffix=".json", delete=False) as tf:
        out_path = Path(tf.name)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _SUBPROCESS_RUNNER, str(out_path), *pytest_args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )
        if out_path.is_file() and out_path.stat().st_size > 0:
            data = json.loads(out_path.read_text(encoding="utf-8"))
            return int(data["rc"]), dict(data["outcomes"]), dict(data["failures"])
        return proc.returncode, {}, {"SUBPROCESS_ERROR": (proc.stdout + "\n" + proc.stderr)[-3000:]}
    finally:
        out_path.unlink(missing_ok=True)


def _format_reward(value: float) -> str:
    if value <= 0.0:
        return "0.0"
    if value >= 1.0:
        return "1.0"
    return f"{value:.6f}"


def compute_reward(
    f2p_expected: list[str],
    p2p_expected: list[str],
    f2p_outcomes: dict[str, str],
    p2p_outcomes: dict[str, str],
) -> tuple[float, list[str], list[str], list[str]]:
    """Pure reward calculator matching the exact Harbor reward matrix."""
    p2p_failed = [nid for nid in p2p_expected if p2p_outcomes.get(nid) != "passed"]
    f2p_passed = [nid for nid in f2p_expected if f2p_outcomes.get(nid) == "passed"]
    f2p_failed = [nid for nid in f2p_expected if f2p_outcomes.get(nid) != "passed"]

    if p2p_failed:
        return 0.0, f2p_passed, f2p_failed, p2p_failed
    if not f2p_expected:
        return 0.0, f2p_passed, f2p_failed, p2p_failed

    score = len(f2p_passed) / len(f2p_expected)
    return score, f2p_passed, f2p_failed, p2p_failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Harbor task verifier grader")
    parser.add_argument("--test-dir", required=True)
    parser.add_argument("--repo-dir", default="/app")
    parser.add_argument("--reward-file", default="/logs/verifier/reward.txt")
    parser.add_argument("--details-file", default="/logs/verifier/details.json")
    args = parser.parse_args(argv)

    test_dir = Path(args.test_dir).resolve()
    repo_dir = Path(args.repo_dir).resolve()
    reward_file = Path(args.reward_file)
    details_file = Path(args.details_file)
    reward_file.parent.mkdir(parents=True, exist_ok=True)
    details_file.parent.mkdir(parents=True, exist_ok=True)

    reward = 0.0
    details: dict = {"reward": 0.0, "error": None}

    try:
        f2p_expected: list[str] = json.loads((test_dir / "fail_to_pass.json").read_text(encoding="utf-8"))
        p2p_expected: list[str] = json.loads((test_dir / "pass_to_pass.json").read_text(encoding="utf-8"))

        # 1) Isolated subprocess for feature tests
        f2p_rc, f2p_outcomes, f2p_failures = _run_pytest_isolated(
            [
                str(test_dir / "test_feature.py"),
                f"--rootdir={test_dir}",
                "-o",
                "addopts=",
                "--tb=short",
                "-q",
                "--no-header",
            ],
            cwd=test_dir,
        )

        # 2) Isolated subprocess for baseline pass_to_pass regression suite
        p2p_rc = 0
        p2p_outcomes: dict[str, str] = {}
        p2p_failures: dict[str, str] = {}
        if p2p_expected:
            p2p_rc, p2p_outcomes, p2p_failures = _run_pytest_isolated(
                [
                    str(repo_dir / "tests"),
                    f"--rootdir={repo_dir}",
                    "--tb=short",
                    "-q",
                    "--no-header",
                ],
                cwd=repo_dir,
            )

        reward, f2p_passed, f2p_failed, p2p_failed = compute_reward(
            f2p_expected=f2p_expected,
            p2p_expected=p2p_expected,
            f2p_outcomes=f2p_outcomes,
            p2p_outcomes=p2p_outcomes,
        )

        details = {
            "reward": reward,
            "f2p_rc": f2p_rc,
            "p2p_rc": p2p_rc,
            "f2p_total": len(f2p_expected),
            "f2p_passed_count": len(f2p_passed),
            "f2p_passed": f2p_passed,
            "f2p_failed": f2p_failed,
            "f2p_tracebacks": f2p_failures,
            "p2p_total": len(p2p_expected),
            "p2p_failed_count": len(p2p_failed),
            "p2p_failed": p2p_failed[:50],
            "p2p_tracebacks": {k: p2p_failures[k] for k in list(p2p_failures)[:15]},
            "error": None,
        }
    except Exception as exc:
        reward = 0.0
        details = {
            "reward": 0.0,
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
        }

    reward_file.write_text(_format_reward(reward) + "\n", encoding="utf-8")
    details_file.write_text(json.dumps(details, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
