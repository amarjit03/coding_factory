"""Preflight diagnostics (`doctor`) and Hackathon/Harbor compliance auditor (`audit`)."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory.auditor import (
    audit_cross_task_diversity,
    check_instruction_leakage,
    extract_modified_symbols_from_patch,
)
from factory.config import (
    DEFAULT_BASE_COMMIT,
    PROVIDER_API_KEY_ENV,
    detect_provider_from_env,
    load_dotenv_file,
)
from factory.models import FactoryRunSummary, TaskDiversityEntry
from factory.packager import lint_task_package
from factory.verifier import get_harbor_version, resolve_harbor_bin

_DISALLOWED_NETWORK_MODULES = {
    "requests",
    "urllib",
    "urllib3",
    "httpx",
    "aiohttp",
    "socket",
    "http",
    "ftplib",
    "smtplib",
    "paramiko",
}
_SECRET_PATTERNS = re.compile(
    r"(gsk_[A-Za-z0-9]{10,}|AIza[A-Za-z0-9_-]{20,}|AQ\.Ab8[A-Za-z0-9_-]{10,}|"
    r"sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
)


@dataclass
class CheckResult:
    name: str
    status: str  # "PASS" | "WARN" | "FAIL"
    detail: str


@dataclass
class AuditReport:
    checks: list[CheckResult] = field(default_factory=list)
    task_results: list[dict[str, Any]] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.status != "FAIL" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": [
                {"name": c.name, "status": c.status, "detail": c.detail}
                for c in self.checks
            ],
            "tasks": self.task_results,
        }


def run_doctor(
    workspace_root: Path | str = ".",
    repo_path: Path | str | None = None,
    base_commit: str = DEFAULT_BASE_COMMIT,
) -> AuditReport:
    """Run environment preflight checks for Docker, Harbor 0.25.x, Git, Python, disk, and API keys."""
    root = Path(workspace_root).resolve()
    load_dotenv_file(root / ".env")
    report = AuditReport()

    # 1. Python version >= 3.11
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        report.checks.append(CheckResult("python", "PASS", f"Python {py_ver}"))
    else:
        report.checks.append(CheckResult("python", "FAIL", f"Python {py_ver} (< 3.11 required)"))

    # 2. Git CLI
    git_bin = shutil.which("git")
    if git_bin:
        gv = subprocess.run([git_bin, "--version"], capture_output=True, text=True, check=False).stdout.strip()
        report.checks.append(CheckResult("git", "PASS", gv or git_bin))
    else:
        report.checks.append(CheckResult("git", "FAIL", "git not found on PATH"))

    # 3. Docker daemon
    docker_bin = shutil.which("docker")
    if not docker_bin:
        report.checks.append(CheckResult("docker", "FAIL", "docker not found on PATH"))
    else:
        proc = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            report.checks.append(CheckResult("docker", "PASS", f"Docker Engine {proc.stdout.strip()}"))
        else:
            err = (proc.stderr or proc.stdout).strip().splitlines()[:1]
            report.checks.append(
                CheckResult("docker", "FAIL", f"Docker daemon unreachable: {' '.join(err)}")
            )

    # 4. Harbor CLI 0.25.x
    try:
        h_ver = get_harbor_version()
        h_bin = resolve_harbor_bin()
        if h_ver.startswith("0.25."):
            report.checks.append(CheckResult("harbor", "PASS", f"harbor {h_ver} ({h_bin})"))
        elif h_ver and h_ver != "unknown":
            report.checks.append(CheckResult("harbor", "WARN", f"harbor {h_ver} (Track 1 targets 0.25.x)"))
        else:
            report.checks.append(CheckResult("harbor", "FAIL", "harbor CLI not found or failed --version"))
    except Exception as exc:
        report.checks.append(CheckResult("harbor", "FAIL", f"harbor check failed: {exc}"))

    # 5. Disk space
    usage = shutil.disk_usage(root)
    free_gb = usage.free / (1024**3)
    if free_gb >= 4.0:
        report.checks.append(CheckResult("disk_space", "PASS", f"{free_gb:.1f} GiB free"))
    elif free_gb >= 1.5:
        report.checks.append(CheckResult("disk_space", "WARN", f"{free_gb:.1f} GiB free (recommend >= 4 GiB)"))
    else:
        report.checks.append(CheckResult("disk_space", "FAIL", f"Only {free_gb:.1f} GiB free"))

    # 6. LLM provider & API key (strictly env vars; never prints secret value)
    provider = detect_provider_from_env()
    env_var = PROVIDER_API_KEY_ENV.get(provider, "FACTORY_LLM_API_KEY")
    has_key = bool(os.environ.get(env_var, "").strip())
    configured = [
        p for p, ev in PROVIDER_API_KEY_ENV.items()
        if p != "custom" and bool(os.environ.get(ev, "").strip())
    ]
    if has_key or provider == "custom":
        report.checks.append(
            CheckResult(
                "llm_api_key",
                "PASS",
                f"Active provider '{provider}' ({env_var} set); available providers: {', '.join(configured) or provider}",
            )
        )
    else:
        report.checks.append(
            CheckResult(
                "llm_api_key",
                "WARN",
                f"No API key found for '{provider}' ({env_var} unset). Export {env_var} or create .env before running `factory run`.",
            )
        )

    # 7. Target repo check (if supplied or default .cache/click exists)
    candidate_repo = Path(repo_path).resolve() if repo_path else (root / ".cache" / "click")
    if candidate_repo.exists():
        head = subprocess.run(
            ["git", "-C", str(candidate_repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(candidate_repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if dirty:
            report.checks.append(
                CheckResult("target_repo", "FAIL", f"{candidate_repo} has uncommitted changes")
            )
        elif head != base_commit:
            report.checks.append(
                CheckResult(
                    "target_repo",
                    "WARN",
                    f"{candidate_repo} is at {head[:10]}, expected base_commit {base_commit[:10]}",
                )
            )
        else:
            report.checks.append(
                CheckResult("target_repo", "PASS", f"Clean clone at pinned commit {head[:12]}")
            )
    else:
        report.checks.append(
            CheckResult(
                "target_repo",
                "WARN",
                f"Target clone not found at {candidate_repo} (pass --repo <path> when running `factory run`)",
            )
        )

    return report


def _check_security_and_network_scope(test_py: str, patch_diff: str) -> list[str]:
    """Verify tests make no external network calls, contain no real secrets, and avoid exploit calls."""
    issues: list[str] = []
    if _SECRET_PATTERNS.search(test_py) or _SECRET_PATTERNS.search(patch_diff):
        issues.append("Detected credential/API-key-like token pattern in test or patch")

    try:
        tree = ast.parse(test_py)
    except SyntaxError as exc:
        issues.append(f"SyntaxError parsing test_feature.py: {exc}")
        return issues

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in _DISALLOWED_NETWORK_MODULES:
                    issues.append(f"Disallowed network module imported in tests: '{alias.name}'")
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            if top in _DISALLOWED_NETWORK_MODULES:
                issues.append(f"Disallowed network module imported in tests: '{node.module}'")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in {"system", "popen"} and isinstance(node.func.value, ast.Name) and node.func.value.id == "os":
                issues.append("Disallowed os.system/os.popen call in test_feature.py")
    return issues


def _latest_reward_in_dir(log_subdir: Path) -> float | None:
    """Locate the most recent Harbor verifier/reward.txt value under a log directory."""
    if not log_subdir.exists():
        return None
    candidates = sorted(
        log_subdir.rglob("verifier/reward.txt"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return None
    raw = candidates[0].read_text(encoding="utf-8").strip()
    try:
        return float(raw)
    except ValueError:
        return None


def run_compliance_audit(
    workspace_root: Path | str = ".",
    tasks_dir: Path | str = "tasks",
    logs_dir: Path | str = "validation_logs",
    repo_path: Path | str | None = None,
    base_commit: str = DEFAULT_BASE_COMMIT,
    min_tasks: int = 5,
    min_mutation_kill_rate: float = 90.0,
) -> AuditReport:
    """Audit generated Harbor task packages & validation evidence against all Track 1 rules."""
    root = Path(workspace_root).resolve()
    t_root = Path(tasks_dir) if Path(tasks_dir).is_absolute() else (root / tasks_dir)
    l_root = Path(logs_dir) if Path(logs_dir).is_absolute() else (root / logs_dir)
    report = AuditReport()

    # 1. Deliverables presence
    required_docs = ["README.md", "ARCHITECTURE.md", "VALIDATION_REPORT.md", ".env.example"]
    missing_docs = [d for d in required_docs if not (root / d).is_file()]
    if missing_docs:
        report.checks.append(CheckResult("deliverable_docs", "FAIL", f"Missing: {', '.join(missing_docs)}"))
    else:
        report.checks.append(CheckResult("deliverable_docs", "PASS", "All required docs present"))

    # 2. Ensure .env is not tracked in git
    if (root / ".git").exists():
        env_tracked = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--error-unmatch", ".env"],
            capture_output=True,
            text=True,
            check=False,
        )
        if env_tracked.returncode == 0:
            report.checks.append(CheckResult("secret_hygiene", "FAIL", ".env is tracked by git!"))
        else:
            report.checks.append(CheckResult("secret_hygiene", "PASS", ".env is not tracked by git"))

    # 3. Discover task directories
    task_dirs = sorted(
        [p for p in t_root.iterdir() if p.is_dir() and p.name.startswith("task_")],
        key=lambda p: p.name,
    ) if t_root.exists() else []
    if len(task_dirs) < min_tasks:
        report.checks.append(
            CheckResult("task_count", "FAIL", f"Found {len(task_dirs)} tasks in {t_root} (need >= {min_tasks})")
        )
        return report
    report.checks.append(CheckResult("task_count", "PASS", f"Found {len(task_dirs)} Harbor task packages"))

    # 4. Per-task structural, Harbor schema, leakage, security, and reward checks
    patches_by_task: dict[str, str] = {}
    all_lint_ok = True
    all_leak_ok = True
    all_sec_ok = True
    all_rewards_ok = True
    subsystems_seen: list[str] = []

    for td in task_dirs:
        tid = td.name
        lint_errors = lint_task_package(td)
        if lint_errors:
            all_lint_ok = False

        meta_commit = ""
        meta_repo = ""
        meta_license = ""
        meta_sub = ""
        meta_title = tid
        try:
            parsed = tomllib.loads((td / "task.toml").read_text(encoding="utf-8"))
            md = parsed.get("metadata", {})
            meta_title = str(parsed.get("task", {}).get("description", tid))
            meta_commit = str(md.get("base_commit", ""))
            meta_repo = str(md.get("repository", ""))
            meta_license = str(md.get("license", ""))
            meta_sub = str(md.get("subsystem", ""))
            if meta_sub:
                subsystems_seen.append(meta_sub)
            if base_commit and meta_commit != base_commit:
                lint_errors.append(f"base_commit mismatch ({meta_commit} != {base_commit})")
                all_lint_ok = False
        except Exception:
            pass

        instr = (td / "instruction.md").read_text(encoding="utf-8") if (td / "instruction.md").is_file() else ""
        leak = check_instruction_leakage(instr)
        if not leak.passed:
            all_leak_ok = False

        test_py = (td / "tests" / "test_feature.py").read_text(encoding="utf-8") if (td / "tests" / "test_feature.py").is_file() else ""
        patch_diff = (td / "solution" / "patch.diff").read_text(encoding="utf-8") if (td / "solution" / "patch.diff").is_file() else ""
        patches_by_task[tid] = patch_diff

        sec_issues = _check_security_and_network_scope(test_py, patch_diff)
        if sec_issues:
            all_sec_ok = False

        nop_r = _latest_reward_in_dir(l_root / tid / "nop")
        orc_r = _latest_reward_in_dir(l_root / tid / "oracle")
        if nop_r != 0.0 or orc_r != 1.0:
            all_rewards_ok = False

        f2p_cnt = 0
        p2p_cnt = 0
        try:
            f2p_cnt = len(json.loads((td / "tests" / "fail_to_pass.json").read_text(encoding="utf-8")))
            p2p_cnt = len(json.loads((td / "tests" / "pass_to_pass.json").read_text(encoding="utf-8")))
        except Exception:
            pass

        report.task_results.append(
            {
                "task_id": tid,
                "title": meta_title,
                "subsystem": meta_sub,
                "base_commit": meta_commit,
                "repository": meta_repo,
                "license": meta_license,
                "f2p_count": f2p_cnt,
                "p2p_count": p2p_cnt,
                "nop_reward": nop_r,
                "oracle_reward": orc_r,
                "lint_errors": lint_errors,
                "leakage_passed": leak.passed,
                "leakage_violations": leak.violations,
                "security_issues": sec_issues,
            }
        )

    report.checks.append(
        CheckResult(
            "harbor_package_schema",
            "PASS" if all_lint_ok else "FAIL",
            "All task.toml, Dockerfile, scripts, and JSON lists valid (Harbor 0.25.x + repo/license metadata)"
            if all_lint_ok
            else "One or more task packages failed Harbor schema/lint checks",
        )
    )
    report.checks.append(
        CheckResult(
            "instruction_leakage",
            "PASS" if all_leak_ok else "FAIL",
            "Zero implementation/harness leaks across all instruction.md files"
            if all_leak_ok
            else "Leakage detected in one or more instruction.md files",
        )
    )
    report.checks.append(
        CheckResult(
            "security_and_offline_tests",
            "PASS" if all_sec_ok else "FAIL",
            "All feature tests are network-free, credential-free, and within security scope"
            if all_sec_ok
            else "Security/network issue detected in feature tests or patches",
        )
    )
    report.checks.append(
        CheckResult(
            "harbor_rewards_matrix",
            "PASS" if all_rewards_ok else "FAIL",
            "All tasks verified on disk: nop = 0.0 and oracle = 1.0 (0 null rewards)"
            if all_rewards_ok
            else "One or more tasks missing verified nop=0.0 or oracle=1.0 reward.txt logs",
        )
    )

    # 5. Distinct subsystems + Cross-task AST file & symbol overlap check
    unique_subsystems = len(set(subsystems_seen))
    if unique_subsystems == len(task_dirs):
        report.checks.append(
            CheckResult("subsystem_diversity", "PASS", f"{unique_subsystems}/{len(task_dirs)} distinct subsystems")
        )
    else:
        report.checks.append(
            CheckResult("subsystem_diversity", "FAIL", f"Duplicate subsystems detected ({subsystems_seen})")
        )

    candidate_repo = Path(repo_path).resolve() if repo_path else (root / ".cache" / "click")
    if candidate_repo.exists():
        div_entries: list[TaskDiversityEntry] = []
        for tr in report.task_results:
            tid = tr["task_id"]
            m_files, m_syms = extract_modified_symbols_from_patch(
                repo_path=candidate_repo,
                base_commit=base_commit,
                patch_diff=patches_by_task.get(tid, ""),
            )
            tr["modified_files"] = m_files
            tr["modified_symbols"] = m_syms
            div_entries.append(
                TaskDiversityEntry(
                    task_id=tid,
                    title=tr.get("title", tid),
                    subsystem_name=tr["subsystem"],
                    modified_files=m_files,
                    modified_symbols=m_syms,
                )
            )
        file_overlaps, sym_overlaps = audit_cross_task_diversity(div_entries)
        if not file_overlaps and not sym_overlaps:
            report.checks.append(
                CheckResult("zero_ast_overlap", "PASS", "0 file overlaps and 0 AST symbol overlaps across all tasks")
            )
        else:
            report.checks.append(
                CheckResult(
                    "zero_ast_overlap",
                    "FAIL",
                    f"Overlaps detected: files={file_overlaps}, symbols={sym_overlaps}",
                )
            )
    else:
        report.checks.append(
            CheckResult("zero_ast_overlap", "WARN", f"Skipped AST symbol diff audit ({candidate_repo} not found)")
        )

    # 6. Mutation kill rate & manual fixes from factory_summary.json
    summary_path = l_root / "factory_summary.json"
    if summary_path.is_file():
        summary = FactoryRunSummary.model_validate_json(summary_path.read_text(encoding="utf-8"))
        kill_pct = summary.mutation_kill_rate
        manual_total = sum(t.manual_fixes for t in summary.tasks)
        report.checks.append(
            CheckResult(
                "mutation_kill_rate",
                "PASS" if (summary.mutants_total > 0 and kill_pct >= min_mutation_kill_rate) else "FAIL",
                f"{summary.mutants_killed}/{summary.mutants_total} ({kill_pct:.1f}%, target >= {min_mutation_kill_rate:.0f}%)",
            )
        )
        report.checks.append(
            CheckResult(
                "zero_manual_fixes",
                "PASS" if manual_total == 0 else "WARN",
                f"{manual_total} manual fixes recorded",
            )
        )
    else:
        report.checks.append(
            CheckResult("mutation_kill_rate", "WARN", f"{summary_path} not found")
        )

    return report
