"""Automated VALIDATION_REPORT.md generator backed by real Harbor logs and telemetry."""

from __future__ import annotations

from pathlib import Path

from factory.models import FactoryRunSummary


def _fmt_reward(val: float | None) -> str:
    if val is None:
        return "`null`"
    return f"`{val:.4f}`" if 0.0 < val < 1.0 else f"`{val:.1f}`"


def render_validation_report(summary: FactoryRunSummary, base_dir: Path | None = None) -> str:
    """Render Deliverable #3 (`VALIDATION_REPORT.md`) strictly from verified run telemetry."""
    lines: list[str] = []
    lines.append("# Validation Report — Automated Coding Task Factory (Track 1)\n")
    lines.append(f"- **Generated (UTC):** `{summary.timestamp_utc}`")
    lines.append(f"- **Target Repository:** `{summary.repo_path}`")
    lines.append(f"- **Pinned Base Commit:** `{summary.base_commit}`")
    lines.append(f"- **Harbor CLI Version:** `{summary.harbor_version}`")
    lines.append(f"- **LLM Provider / Model:** `{summary.llm_provider}` / `{summary.llm_model}`")
    lines.append(f"- **Baseline Verified `pass_to_pass` Tests:** `{summary.p2p_baseline_count}`")
    lines.append(
        f"- **Token Usage:** `{summary.total_prompt_tokens:,}` prompt / "
        f"`{summary.total_completion_tokens:,}` completion (`{summary.llm_cache_hits}` cache hits)"
    )
    lines.append(f"- **Total Pipeline Duration:** `{summary.total_duration_sec:.1f}s`")
    lines.append(f"- **Manual Fixes Applied:** `{sum(t.manual_fixes for t in summary.tasks)}`")
    status_badge = "PASS" if summary.all_acceptance_criteria_passed else "FAIL"
    lines.append(f"- **Overall Definition of Done:** **{status_badge}**\n")

    # 1. Core Verification Summary
    lines.append("## 1. Harbor Verification Summary (`nop` & `oracle`)\n")
    lines.append(
        "| Task | Subsystem | Feature Title | `nop` Reward | `oracle` Reward | `f2p` | `p2p` | Retries | Status |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for t in summary.tasks:
        st = "ACCEPTED" if t.accepted else "FAILED"
        lines.append(
            f"| `{t.task_id}` | {t.subsystem_name} | {t.title} | "
            f"{_fmt_reward(t.final_nop_reward)} | {_fmt_reward(t.final_oracle_reward)} | "
            f"{t.f2p_count} | {t.p2p_count} | {t.retries_used} | **{st}** |"
        )
    lines.append("")

    # 2. Task Diversity Matrix (Zero File/Symbol Overlap)
    lines.append("## 2. Task Diversity Matrix\n")
    lines.append("| Task | Subsystem | Modified Source Files | Modified AST Symbols |")
    lines.append("|---|---|---|---|")
    for t in summary.tasks:
        files_str = ", ".join(f"`{f}`" for f in t.modified_files) or "*(none)*"
        syms_str = ", ".join(f"`{s}`" for s in t.modified_symbols) or "*(none)*"
        lines.append(f"| `{t.task_id}` | {t.subsystem_name} | {files_str} | {syms_str} |")
    lines.append("")
    lines.append(
        f"- **Cross-Task File Overlaps:** `{len(summary.file_overlaps)}` "
        + (f"({', '.join(summary.file_overlaps)})" if summary.file_overlaps else "(Zero file overlap verified)")
    )
    lines.append(
        f"- **Cross-Task Symbol Overlaps:** `{len(summary.symbol_overlaps)}` "
        + (f"({', '.join(summary.symbol_overlaps)})" if summary.symbol_overlaps else "(Zero symbol overlap verified)")
    )
    lines.append("")

    # 3. Spec-to-Test Audit Summary
    lines.append("## 3. Spec-to-Test & Leakage Audit\n")
    lines.append("| Task | Leakage Check | Justified Tests | Audit Status |")
    lines.append("|---|---|---|---|")
    for t in summary.tasks:
        if t.audit is None:
            lines.append(f"| `{t.task_id}` | N/A | N/A | N/A |")
        else:
            leak = "PASS" if t.audit.leakage.passed else f"FAIL ({len(t.audit.leakage.violations)})"
            just = f"{t.audit.justified_tests}/{t.audit.total_tests}"
            st = "PASS" if t.audit.passed else "FAIL"
            lines.append(f"| `{t.task_id}` | {leak} | {just} | **{st}** |")
    lines.append("")

    # 4. Mutation Testing Results
    lines.append("## 4. Automated Mutation Testing Results\n")
    lines.append(
        f"**Overall Mutation Kill Rate:** `{summary.mutants_killed}/{summary.mutants_total}` "
        f"(**{summary.mutation_kill_rate:.1f}%**, target `>= 90.0%`)\n"
    )
    lines.append("| Task | Mutant ID | Operator | Target File:Line | Description | Oracle Reward | Result |")
    lines.append("|---|---|---|---|---|---|---|")
    for t in summary.tasks:
        for m in t.mutants:
            loc = f"`{m.target_file}:{m.target_line}`" if m.target_line else f"`{m.target_file}`"
            lines.append(
                f"| `{m.task_id}` | `{m.mutant_id}` | `{m.operator}` | {loc} | "
                f"{m.description} | {_fmt_reward(m.oracle_reward)} | **{m.status}** |"
            )
    lines.append("")

    # 5. Self-Healing Telemetry & Retry Log
    lines.append("## 5. Self-Healing Telemetry & Retry History\n")
    lines.append("| Task | Attempt | `nop` | `oracle` | Classification | Automated Action | Duration |")
    lines.append("|---|---|---|---|---|---|---|")
    for t in summary.tasks:
        for a in t.attempts:
            nop_r = a.nop_result.reward if a.nop_result else None
            orc_r = a.oracle_result.reward if a.oracle_result else None
            lines.append(
                f"| `{t.task_id}` | {a.attempt} | {_fmt_reward(nop_r)} | {_fmt_reward(orc_r)} | "
                f"`{a.failure_class}` | {a.repair_action} | {a.duration_sec:.1f}s |"
            )
    lines.append("")

    # 6. Raw Harbor Run Commands & Log Paths
    lines.append("## 6. Exact Harbor Commands & Raw Log Evidence\n")
    for t in summary.tasks:
        lines.append(f"### `{t.task_id}` — {t.title}")
        final_attempt = t.attempts[-1] if t.attempts else None
        if final_attempt and final_attempt.nop_result:
            cmd_str = " ".join(final_attempt.nop_result.command)
            rel_out = final_attempt.nop_result.output_dir
            if base_dir:
                try:
                    rel_out = str(Path(rel_out).resolve().relative_to(base_dir.resolve()))
                except ValueError:
                    pass
            lines.append(f"- **nop:** `{cmd_str}` → logs: `{rel_out}`")
        if final_attempt and final_attempt.oracle_result:
            cmd_str = " ".join(final_attempt.oracle_result.command)
            rel_out = final_attempt.oracle_result.output_dir
            if base_dir:
                try:
                    rel_out = str(Path(rel_out).resolve().relative_to(base_dir.resolve()))
                except ValueError:
                    pass
            lines.append(f"- **oracle:** `{cmd_str}` → logs: `{rel_out}`")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def write_validation_report(summary: FactoryRunSummary, output_path: Path | str) -> Path:
    out = Path(output_path).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    md = render_validation_report(summary, base_dir=out.parent)
    out.write_text(md, encoding="utf-8")
    return out
