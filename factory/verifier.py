"""Harbor 0.25.x runner, reward/details parser, failure classifier, and max-3-retry self-healing loop."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal

from factory.context_engine import ContextEngine, compact_pytest_output
from factory.generator import repair_patch_from_tracebacks, repair_tests_for_nop_leak
from factory.llm import LLMClient
from factory.models import (
    AttemptTelemetry,
    FailureClass,
    GeneratedTaskArtifacts,
    HarborRunResult,
    TaskTelemetry,
)
from factory.packager import lint_task_package, package_harbor_task


def resolve_harbor_bin(preferred: str = "harbor") -> str:
    """Locate the harbor CLI binary (preferring the active Python virtualenv)."""
    venv_candidate = Path(sys.executable).parent / "harbor"
    if venv_candidate.is_file():
        return str(venv_candidate)
    found = shutil.which(preferred)
    if found:
        return found
    raise FileNotFoundError(
        f"Harbor CLI '{preferred}' not found. Install harbor>=0.25.0,<0.26.0 in your active environment."
    )


def get_harbor_version(harbor_bin: str = "harbor") -> str:
    try:
        bin_path = resolve_harbor_bin(harbor_bin)
        proc = subprocess.run([bin_path, "--version"], capture_output=True, text=True, check=False)
        return (proc.stdout or proc.stderr).strip() or "unknown"
    except Exception:
        return "unknown"


def _parse_reward_from_files(out_dir: Path) -> tuple[float | None, Path | None, Path | None, Path | None]:
    """Locate reward.txt, details.json, and trial directory produced by `harbor run -o <out_dir>`."""
    reward: float | None = None
    reward_file: Path | None = None
    details_file: Path | None = None
    trial_dir: Path | None = None

    # 1) Look for verifier/reward.txt (most direct source written by test.sh/grade.py)
    reward_files = sorted(out_dir.rglob("reward.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    if reward_files:
        reward_file = reward_files[0]
        trial_dir = reward_file.parent.parent
        raw = reward_file.read_text(encoding="utf-8").strip()
        try:
            reward = float(raw)
        except ValueError:
            reward = None

    # 2) Look for verifier/details.json written by grade.py
    detail_files = sorted(out_dir.rglob("details.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if detail_files:
        details_file = detail_files[0]
        if trial_dir is None:
            trial_dir = details_file.parent.parent

    # 3) Fallback: parse Harbor's result.json if reward.txt was not directly readable
    if reward is None:
        result_files = sorted(out_dir.rglob("result.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for rf in result_files:
            try:
                data = json.loads(rf.read_text(encoding="utf-8"))
            except Exception:
                continue
            # Trial-level result.json format: verifier_result.rewards.reward
            v_res = data.get("verifier_result") if isinstance(data, dict) else None
            if isinstance(v_res, dict):
                rewards = v_res.get("rewards")
                if isinstance(rewards, dict) and rewards.get("reward") is not None:
                    try:
                        reward = float(rewards["reward"])
                        trial_dir = trial_dir or rf.parent
                        break
                    except (TypeError, ValueError):
                        pass

    return reward, trial_dir, reward_file, details_file


def run_harbor(
    task_dir: Path | str,
    agent: Literal["nop", "oracle"],
    output_dir: Path | str,
    *,
    harbor_bin: str = "harbor",
    no_delete: bool = True,
    timeout_sec: int = 600,
) -> HarborRunResult:
    """Execute the exact required `harbor run` command and parse reward + verifier diagnostics."""
    bin_path = resolve_harbor_bin(harbor_bin)
    task_path = Path(task_dir).resolve()
    out_path = Path(output_dir).resolve()
    if out_path.exists():
        shutil.rmtree(out_path)
    out_path.mkdir(parents=True, exist_ok=True)

    cmd = [
        bin_path,
        "run",
        "-p",
        str(task_path),
        "-a",
        agent,
        "-k",
        "1",
        "-o",
        str(out_path),
    ]
    if no_delete:
        cmd.append("--no-delete")
    else:
        cmd.append("--delete")
    cmd.append("-y")

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        exit_code = proc.returncode
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        exit_code = 124
        stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        stderr = f"Harbor timed out after {timeout_sec}s"
    duration = round(time.perf_counter() - t0, 2)

    # Persist exact raw CLI stdout/stderr for auditability
    (out_path / "harbor_cli.log").write_text(
        f"$ {' '.join(cmd)}\nexit_code={exit_code}\nduration_sec={duration}\n\n"
        f"=== STDOUT ===\n{stdout}\n\n=== STDERR ===\n{stderr}\n",
        encoding="utf-8",
    )

    reward, trial_dir, reward_file, details_file = _parse_reward_from_files(out_path)

    f2p_passed: list[str] = []
    f2p_failed: list[str] = []
    p2p_failed: list[str] = []
    failure_excerpt = ""

    if details_file is not None and details_file.is_file():
        try:
            d = json.loads(details_file.read_text(encoding="utf-8"))
            f2p_passed = list(d.get("f2p_passed") or [])
            f2p_failed = list(d.get("f2p_failed") or [])
            p2p_failed = list(d.get("p2p_failed") or [])
            tb_parts: list[str] = []
            if d.get("error"):
                tb_parts.append(f"GRADER ERROR: {d['error']}\n{d.get('traceback', '')}")
            for k, v in (d.get("p2p_tracebacks") or {}).items():
                tb_parts.append(f"[P2P FAIL] {k}\n{v}")
            for k, v in (d.get("f2p_tracebacks") or {}).items():
                tb_parts.append(f"[F2P FAIL] {k}\n{v}")
            failure_excerpt = "\n\n".join(tb_parts)
        except Exception:
            pass

    if not failure_excerpt and (reward is None or (agent == "oracle" and reward < 1.0)):
        failure_excerpt = (stdout[-2000:] + "\n" + stderr[-2000:]).strip()

    return HarborRunResult(
        agent=agent,
        command=cmd,
        exit_code=exit_code,
        output_dir=str(out_path),
        reward=reward,
        trial_dir=str(trial_dir) if trial_dir else None,
        reward_file=str(reward_file) if reward_file else None,
        details_file=str(details_file) if details_file else None,
        f2p_passed=f2p_passed,
        f2p_failed=f2p_failed,
        p2p_failed=p2p_failed,
        failure_excerpt=failure_excerpt,
        stdout_tail=stdout[-1500:],
        stderr_tail=stderr[-1500:],
        duration_sec=duration,
    )


def classify_failure(
    nop_result: HarborRunResult | None,
    oracle_result: HarborRunResult | None,
) -> FailureClass:
    """Classify Harbor verification outcome per plan.md Section 3.4."""
    if nop_result is None or nop_result.reward is None:
        return "ENV_CRASH"
    if nop_result.reward > 0.0:
        return "NOP_LEAK"

    if oracle_result is None or oracle_result.reward is None:
        return "ENV_CRASH"
    if oracle_result.reward >= 1.0:
        return "NONE"
    if oracle_result.p2p_failed:
        return "REGRESSION_BREAK"
    return "ORACLE_FAIL"


def verify_and_heal_task(
    artifacts: GeneratedTaskArtifacts,
    task_dir: Path | str,
    logs_dir: Path | str,
    pass_to_pass: list[str],
    repo_path: Path | str,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    *,
    max_retries: int = 3,
    harbor_bin: str = "harbor",
    use_offline_bundle: bool = False,
    max_prompt_tokens: int = 4200,
) -> tuple[GeneratedTaskArtifacts, TaskTelemetry]:
    """Package, run Harbor nop + oracle, and self-heal up to `max_retries` times."""
    task_path = Path(task_dir).resolve()
    task_logs = Path(logs_dir).resolve()
    task_logs.mkdir(parents=True, exist_ok=True)

    current = artifacts
    attempts: list[AttemptTelemetry] = []
    accepted = False
    final_nop: float | None = None
    final_oracle: float | None = None

    total_runs = 1 + max_retries
    for attempt_idx in range(1, total_runs + 1):
        t0 = time.perf_counter()

        # Package (or re-package) Harbor task folder
        package_harbor_task(
            task_dir=task_path,
            proposal=current.proposal,
            base_commit=base_commit,
            instruction_md=current.instruction_md,
            test_feature_py=current.test_feature_py,
            fail_to_pass=current.fail_to_pass,
            pass_to_pass=pass_to_pass,
            patch_diff=current.patch_diff,
            repo_path=repo_path,
            use_offline_bundle=use_offline_bundle,
        )

        # Save each attempt under logs_dir/nop (latest) and archive prior attempts cleanly
        nop_out = task_logs / (f"attempt_{attempt_idx}_nop" if attempt_idx > 1 else "nop")
        oracle_out = task_logs / (f"attempt_{attempt_idx}_oracle" if attempt_idx > 1 else "oracle")

        nop_res = run_harbor(task_path, "nop", nop_out, harbor_bin=harbor_bin, no_delete=True)
        oracle_res: HarborRunResult | None = None

        # Only run oracle if nop did not crash or leak
        if nop_res.reward is not None and nop_res.reward == 0.0:
            oracle_res = run_harbor(task_path, "oracle", oracle_out, harbor_bin=harbor_bin, no_delete=True)

        fclass = classify_failure(nop_res, oracle_res)
        final_nop = nop_res.reward
        final_oracle = oracle_res.reward if oracle_res else None
        repair_action = ""

        if fclass == "NONE":
            # Ensure canonical `logs_dir/nop` and `logs_dir/oracle` point to the accepted passing logs
            if attempt_idx > 1:
                for canonical, src in ((task_logs / "nop", nop_out), (task_logs / "oracle", oracle_out)):
                    if canonical.exists():
                        shutil.rmtree(canonical)
                    shutil.copytree(src, canonical)
            accepted = True
            attempts.append(
                AttemptTelemetry(
                    attempt=attempt_idx,
                    nop_result=nop_res,
                    oracle_result=oracle_res,
                    failure_class="NONE",
                    repair_action="Accepted (nop=0.0, oracle=1.0)",
                    duration_sec=round(time.perf_counter() - t0, 2),
                )
            )
            break

        # Perform failure-classified repair if retry budget remains
        repair_failed = False
        if attempt_idx < total_runs:
            retry_num = attempt_idx
            try:
                if fclass == "NOP_LEAK":
                    leaking = nop_res.f2p_passed or current.fail_to_pass
                    repair_action = f"NOP_LEAK repair #{retry_num}: tightened {len(leaking)} leaking tests in test_feature.py"
                    current = repair_tests_for_nop_leak(
                        artifacts=current,
                        passing_nop_tests=leaking,
                        repo_path=repo_path,
                        base_commit=base_commit,
                        context_engine=context_engine,
                        llm=llm,
                        retry_num=retry_num,
                        max_prompt_tokens=max_prompt_tokens,
                    )
                elif fclass in ("REGRESSION_BREAK", "ORACLE_FAIL"):
                    assert oracle_res is not None
                    compacted = compact_pytest_output(
                        oracle_res.failure_excerpt,
                        max_tokens=700,
                        token_counter=context_engine.counter,
                    )
                    repair_action = (
                        f"{fclass} repair #{retry_num}: repaired solution/patch.diff in worktree "
                        f"(p2p_failed={len(oracle_res.p2p_failed)}, f2p_failed={len(oracle_res.f2p_failed)})"
                    )
                    current = repair_patch_from_tracebacks(
                        artifacts=current,
                        failure_class=fclass,
                        compacted_tracebacks=compacted,
                        repo_path=repo_path,
                        base_commit=base_commit,
                        context_engine=context_engine,
                        llm=llm,
                        retry_num=retry_num,
                        max_prompt_tokens=max_prompt_tokens,
                    )
                else:  # ENV_CRASH
                    lint_errs = lint_task_package(task_path)
                    repair_action = (
                        f"ENV_CRASH repair #{retry_num}: re-linted & rebuilt Harbor task package "
                        f"(lint_errors={lint_errs})"
                    )
                    err_text = (oracle_res.failure_excerpt if oracle_res else nop_res.failure_excerpt) or ""
                    if "git apply" in err_text or "patch does not apply" in err_text:
                        current = repair_patch_from_tracebacks(
                            artifacts=current,
                            failure_class="ENV_CRASH",
                            compacted_tracebacks=err_text[:1200],
                            repo_path=repo_path,
                            base_commit=base_commit,
                            context_engine=context_engine,
                            llm=llm,
                            retry_num=retry_num,
                            max_prompt_tokens=max_prompt_tokens,
                        )
            except Exception as repair_exc:
                repair_failed = True
                repair_action = f"{fclass} repair #{retry_num} failed: {type(repair_exc).__name__}: {repair_exc}"

        attempts.append(
            AttemptTelemetry(
                attempt=attempt_idx,
                nop_result=nop_res,
                oracle_result=oracle_res,
                failure_class=fclass,
                repair_action=repair_action or "Retry budget exhausted",
                duration_sec=round(time.perf_counter() - t0, 2),
            )
        )
        # Never waste a Harbor cycle re-running identical files if the repair step itself failed
        if repair_failed:
            break

    telemetry = TaskTelemetry(
        task_id=current.proposal.task_id,
        task_dir=str(task_path),
        subsystem_slug=current.proposal.subsystem_slug,
        subsystem_name=current.proposal.subsystem_name,
        title=current.proposal.title,
        accepted=accepted,
        retries_used=max(0, len(attempts) - 1),
        manual_fixes=0,
        final_nop_reward=final_nop,
        final_oracle_reward=final_oracle,
        f2p_count=len(current.fail_to_pass),
        p2p_count=len(pass_to_pass),
        audit=current.audit,
        attempts=attempts,
    )
    (task_logs / "telemetry.json").write_text(telemetry.model_dump_json(indent=2), encoding="utf-8")
    return current, telemetry
