"""CLI entrypoints for the Automated Coding Task Factory (`python -m factory ...`)."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from factory.analyzer import analyze_repository, harvest_pass_to_pass_in_docker
from factory.compliance import run_compliance_audit, run_doctor
from factory.config import DEFAULT_BASE_COMMIT, FactoryConfig
from factory.context_engine import ContextEngine, TokenCounter
from factory.generator import collect_pytest_nodeids
from factory.models import FactoryRunSummary, FeatureProposal, PromptChunk
from factory.mutator import run_mutation_suite_for_task
from factory.orchestrator import run_factory_pipeline
from factory.packager import package_harbor_task
from factory.reporter import write_validation_report
from factory.verifier import run_harbor
from factory.worktree import DisposableWorktree


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = FactoryConfig.from_env(
        repo_path=Path(args.repo).resolve(),
        base_commit=args.base_commit,
        package_root=args.package_root,
        num_tasks=args.num_tasks,
        output_dir=Path(args.output_dir),
        logs_dir=Path(args.logs_dir),
        report_path=Path(args.report_path),
        llm_provider=args.provider,
        llm_model=args.model,
        max_retries=args.max_retries,
        mutants_per_task=args.mutants_per_task,
        use_offline_bundle=args.offline_bundle,
        resume=args.resume,
    )
    summary = run_factory_pipeline(cfg)
    return 0 if summary.all_acceptance_criteria_passed else 1


def _cmd_analyze(args: argparse.Namespace) -> int:
    t0 = time.perf_counter()
    repo_map = analyze_repository(
        repo_path=args.repo,
        base_commit=args.base_commit,
        package_root=args.package_root,
        cache_db_path=args.cache_db,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(repo_map.model_dump_json(indent=2), encoding="utf-8")

    print(f"Analyzed {repo_map.package_root} @ {repo_map.base_commit[:12]} in {elapsed_ms:.1f} ms")
    print(f"  Merkle root : {repo_map.merkle_root[:16]}...")
    print(f"  Files       : {repo_map.total_files} ({repo_map.total_lines:,} lines)")
    print(f"  Raw tokens  : {repo_map.total_raw_tokens:,}")
    print(f"  Cache       : {repo_map.cache_hits} hits / {repo_map.cache_misses} misses")
    print(f"  Public API  : {len(repo_map.public_exports)} top-level exports")

    if args.harvest_p2p:
        print("Harvesting container-verified baseline pass_to_pass suite via Docker...")
        p2p = harvest_pass_to_pass_in_docker(
            base_commit=repo_map.base_commit,
            cache_dir=Path(args.cache_db).parent,
            repo_path=args.repo,
            use_offline_bundle=args.offline_bundle,
            force_refresh=args.force_refresh,
        )
        print(f"  pass_to_pass: {len(p2p)} verified passing tests")
    return 0


def _cmd_benchmark_context(args: argparse.Namespace) -> int:
    counter = TokenCounter()
    t0 = time.perf_counter()
    repo_map = analyze_repository(
        repo_path=args.repo,
        base_commit=args.base_commit,
        package_root=args.package_root,
        cache_db_path=args.cache_db,
        token_counter=counter,
    )
    first_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    repo_map_cached = analyze_repository(
        repo_path=args.repo,
        base_commit=args.base_commit,
        package_root=args.package_root,
        cache_db_path=args.cache_db,
        token_counter=counter,
    )
    cached_ms = (time.perf_counter() - t1) * 1000.0

    engine = ContextEngine(repo_map, token_counter=counter)

    print(f"=== Context Engine Benchmark ({counter.backend}) ===")
    print(f"Repo: {repo_map.package_root} @ {repo_map.base_commit[:12]}")
    print(
        f"Merkle root: {repo_map.merkle_root[:16]}... | "
        f"Total raw repo: {repo_map.total_raw_tokens:,} tokens ({repo_map.total_lines:,} lines)"
    )
    print(
        f"Index speed: first={first_ms:.1f} ms ({repo_map.cache_hits} hits/{repo_map.cache_misses} misses), "
        f"cached={cached_ms:.1f} ms ({repo_map_cached.cache_hits} hits/{repo_map_cached.cache_misses} misses)"
    )
    print()

    subsystems = [
        ("Parameter Parsing", "src/click/parser.py", ["_OptionParser.add_option", "_OptionParser.parse_args"]),
        ("Type System", "src/click/types.py", ["Choice.__init__", "Choice.convert"]),
        ("Help & Formatting", "src/click/formatting.py", ["HelpFormatter.write_dl", "wrap_text"]),
        ("Core / Context & Env", "src/click/core.py", ["Option.__init__", "Option.resolve_envvar_value"]),
        ("Shell Completion", "src/click/shell_completion.py", ["CompletionItem", "ShellComplete.get_completions"]),
    ]

    print("--- 1. Aider-Style PageRank RepoMap (Budget: 1,200 tokens) ---")
    for label, mod_path, _ in subsystems:
        rmap = engine.render_repo_map(focus_modules=[mod_path], max_tokens=1200)
        toks = counter.count(rmap)
        reduction = (1.0 - toks / repo_map.total_raw_tokens) * 100.0
        top_ppr = sorted(
            engine.graph.personalized_pagerank(focus_modules=[mod_path]).items(),
            key=lambda kv: kv[1],
            reverse=True,
        )[:3]
        top_str = ", ".join(f"{Path(k).name}({v:.2f})" for k, v in top_ppr)
        print(f"  {label:<22} -> {toks:>4} tok ({reduction:5.1f}% saved vs full repo) | Top PPR: {top_str}")

    print()
    print("--- 2. Claude-Style AST Symbol-Slice Zoom (Budget: 2,400 tokens) ---")
    with DisposableWorktree(args.repo, repo_map.base_commit) as wt:
        for label, mod_path, syms in subsystems:
            sl = engine.zoom_target_context(wt.path, mod_path, syms, max_tokens=2400)
            print(
                f"  {label:<22} ({Path(mod_path).name:<20}) -> "
                f"raw {sl.raw_file_tokens:>6,} tok -> zoomed {sl.sliced_tokens:>4,} tok "
                f"({sl.reduction_pct:5.1f}% saved)"
            )

    print()
    print("--- 3. VS Code prompt-tsx Priority Prompt Packing (Budget: 3,800 tokens, Groq 8k-TPM safe) ---")
    with DisposableWorktree(args.repo, repo_map.base_commit) as wt:
        core_zoom = engine.zoom_target_context(
            wt.path,
            "src/click/core.py",
            ["Option.__init__", "Option.resolve_envvar_value"],
            max_tokens=2200,
        )
        rmap = engine.render_repo_map(
            focus_modules=["src/click/core.py"],
            query="option envvar default value resolve",
            max_tokens=1100,
        )
        chunks = [
            PromptChunk(
                name="system_rules",
                content="SYSTEM: Produce clean search-replace edits preserving 100% backward compatibility.",
                priority=100,
                pinned=True,
                section="static",
            ),
            PromptChunk(
                name="target_zoom_code",
                content=core_zoom.content,
                priority=90,
                pinned=True,
                section="dynamic",
            ),
            PromptChunk(
                name="pagerank_repo_map",
                content=rmap,
                priority=60,
                pinned=False,
                section="dynamic",
            ),
            PromptChunk(
                name="optional_extra_notes",
                content="EXTRA AUXILIARY LOGS:\n" + ("debug line\n" * 600),
                priority=10,
                pinned=False,
                section="dynamic",
            ),
        ]
        packed = engine.budgeter.pack(chunks, max_tokens=3800)
        print(
            f"  Packed: {packed.used_tokens:,}/{packed.budget_tokens:,} tok "
            f"(static prefix={packed.static_tokens}, dynamic={packed.dynamic_tokens})"
        )
        print(f"  Included: {packed.included_chunks}")
        print(f"  Pruned  : {packed.pruned_chunks}")

    if args.json:
        print(json.dumps({"merkle_root": repo_map.merkle_root, "raw_tokens": repo_map.total_raw_tokens}))
    return 0


def _cmd_smoke_sandbox(args: argparse.Namespace) -> int:
    """Phase 1 Exit Gate: verify Harbor 0.25.x nop=0.0, oracle=1.0, and AST mutation kill without any LLM key."""
    print("[Smoke 1/4] Harvesting Docker-verified pass_to_pass baseline...")
    p2p = harvest_pass_to_pass_in_docker(
        base_commit=args.base_commit,
        cache_dir=".factory_cache",
        repo_path=args.repo,
        use_offline_bundle=args.offline_bundle,
    )
    print(f"  Harvested {len(p2p)} verified pass_to_pass tests.")

    smoke_tests = (
        "import pytest\n"
        "from click.formatting import format_banner_line\n\n"
        "def test_banner_centered():\n"
        "    assert format_banner_line('Hi', width=6, fill='=') == '==Hi=='\n\n"
        "def test_banner_truncation_passthrough():\n"
        "    assert format_banner_line('HelloWorld', width=5) == 'HelloWorld'\n\n"
        "def test_banner_invalid_width():\n"
        "    with pytest.raises(ValueError):\n"
        "        format_banner_line('Hi', width=0)\n\n"
        "def test_banner_invalid_fill():\n"
        "    with pytest.raises(ValueError):\n"
        "        format_banner_line('Hi', width=10, fill='--')\n"
    )

    # Generate a clean synthetic smoke patch in a disposable worktree on src/click/formatting.py
    print("[Smoke 2/4] Creating smoke patch in disposable worktree...")
    with DisposableWorktree(args.repo, args.base_commit) as wt:
        target = wt.path / "src/click/formatting.py"
        src = target.read_text(encoding="utf-8")
        addition = (
            "\n\n"
            "def format_banner_line(title: str, width: int = 40, fill: str = '-') -> str:\n"
            '    """Format a centered banner line for Phase 1 Harbor sandbox verification."""\n'
            "    if width <= 0:\n"
            '        raise ValueError("width must be positive")\n'
            "    if len(fill) != 1:\n"
            '        raise ValueError("fill must be a single character")\n'
            "    if len(title) >= width:\n"
            "        return title\n"
            "    return title.center(width, fill)\n"
        )
        target.write_text(src + addition, encoding="utf-8")
        patch_diff = wt.export_patch()
        f2p = collect_pytest_nodeids(smoke_tests, src_dir=wt.path / "src")

    proposal = FeatureProposal(
        task_id="smoke_01",
        subsystem_slug="help_formatting",
        subsystem_name="Help & Output Formatting",
        title="Sandbox smoke test for format_banner_line",
        summary="Phase 1 Harbor 0.25.x end-to-end verification smoke task.",
        target_files=["src/click/formatting.py"],
        target_symbols=["format_banner_line"],
        proposed_new_names=["format_banner_line"],
        public_api_contract="click.formatting.format_banner_line(title, width=40, fill='-') -> str",
        edge_cases=["width <= 0 raises ValueError", "len(fill) != 1 raises ValueError", "len(title) >= width returns title"],
        error_behavior="Raises ValueError on invalid width or fill.",
        why_feature_not_bugfix="New formatting helper function.",
    )

    with tempfile.TemporaryDirectory(prefix="factory_smoke_sandbox_") as tmp:
        tmp_root = Path(tmp)
        task_dir = tmp_root / "smoke_01"
        logs_dir = tmp_root / "logs"
        package_harbor_task(
            task_dir=task_dir,
            proposal=proposal,
            base_commit=args.base_commit,
            instruction_md="# Sandbox Smoke Task\nImplement `click.formatting.format_banner_line(title, width=40, fill='-')`.\n",
            test_feature_py=smoke_tests,
            fail_to_pass=f2p,
            pass_to_pass=p2p,
            patch_diff=patch_diff,
            repo_path=args.repo,
            use_offline_bundle=args.offline_bundle,
        )

        print("[Smoke 3/4] Running Harbor nop & oracle inside Docker...")
        nop_res = run_harbor(task_dir, "nop", logs_dir / "nop", no_delete=False)
        oracle_res = run_harbor(task_dir, "oracle", logs_dir / "oracle", no_delete=False)
        print(f"  nop    reward = {nop_res.reward} (expected 0.0, {nop_res.duration_sec}s)")
        print(f"  oracle reward = {oracle_res.reward} (expected 1.0, {oracle_res.duration_sec}s)")

        print("[Smoke 4/4] Running AST mutation suite (2 mutants)...")
        muts = run_mutation_suite_for_task(
            task_id="smoke_01",
            task_dir=task_dir,
            logs_dir=logs_dir / "mutants",
            repo_path=args.repo,
            base_commit=args.base_commit,
            num_mutants=2,
        )
        for m in muts:
            print(f"  mutant {m.mutant_id} [{m.operator}] -> reward={m.oracle_reward} ({m.status})")

        ok = (
            nop_res.reward == 0.0
            and oracle_res.reward == 1.0
            and len(muts) >= 2
            and all(m.status == "KILLED" for m in muts)
        )
        print("SMOKE SANDBOX RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1


def _cmd_verify_task(args: argparse.Namespace) -> int:
    logs_dir = Path(args.logs_dir)
    nop_res = run_harbor(args.task_dir, "nop", logs_dir / "nop", no_delete=not args.delete)
    oracle_res = run_harbor(args.task_dir, "oracle", logs_dir / "oracle", no_delete=not args.delete)
    print(f"nop    reward = {nop_res.reward} (f2p_passed={len(nop_res.f2p_passed)}, {nop_res.duration_sec}s)")
    print(
        f"oracle reward = {oracle_res.reward} "
        f"(f2p_passed={len(oracle_res.f2p_passed)}, p2p_failed={len(oracle_res.p2p_failed)}, {oracle_res.duration_sec}s)"
    )
    return 0 if (nop_res.reward == 0.0 and oracle_res.reward == 1.0) else 1


def _cmd_mutate_task(args: argparse.Namespace) -> int:
    results = run_mutation_suite_for_task(
        task_id=Path(args.task_dir).name,
        task_dir=args.task_dir,
        logs_dir=args.logs_dir,
        repo_path=args.repo,
        base_commit=args.base_commit,
        num_mutants=args.num_mutants,
    )
    killed = sum(1 for r in results if r.status == "KILLED")
    for r in results:
        print(f"  {r.mutant_id} [{r.operator}] {r.target_file}:{r.target_line} -> reward={r.oracle_reward} ({r.status})")
    pct = (killed / len(results) * 100.0) if results else 0.0
    print(f"Mutation Kill Rate: {killed}/{len(results)} ({pct:.1f}%)")
    return 0 if pct >= 90.0 else 1


def _cmd_report(args: argparse.Namespace) -> int:
    summary = FactoryRunSummary.model_validate_json(Path(args.summary_json).read_text(encoding="utf-8"))
    out = write_validation_report(summary, args.output)
    print(f"Wrote validation report to {out}")
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    import uvicorn

    from factory.web_ui import create_app

    app = create_app(workspace_root=Path(args.workspace).resolve())
    print(f"Starting BenchForge Studio at http://{args.host}:{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _print_audit_report(title: str, report, as_json: bool = False) -> int:
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0 if report.passed else 1
    print(f"\n=== {title} ===")
    for chk in report.checks:
        tag = f"[{chk.status:4s}]"
        print(f"  {tag} {chk.name:<28s} {chk.detail}")
    if report.task_results:
        print("\n  Task Package Summary:")
        print(f"  {'TASK':<10s} {'SUBSYSTEM':<22s} {'NOP':<6s} {'ORACLE':<7s} {'F2P':<5s} {'P2P':<6s} {'LICENSE':<14s} {'STATUS'}")
        for t in report.task_results:
            ok = (
                not t["lint_errors"]
                and t["leakage_passed"]
                and not t["security_issues"]
                and t["nop_reward"] == 0.0
                and t["oracle_reward"] == 1.0
            )
            nop_s = "null" if t["nop_reward"] is None else f"{t['nop_reward']:.1f}"
            orc_s = "null" if t["oracle_reward"] is None else f"{t['oracle_reward']:.1f}"
            print(
                f"  {t['task_id']:<10s} {t['subsystem']:<22s} {nop_s:<6s} {orc_s:<7s} "
                f"{t['f2p_count']:<5d} {t['p2p_count']:<6d} {t['license']:<14s} {'PASS' if ok else 'FAIL'}"
            )
            for err in t["lint_errors"] + t["leakage_violations"] + t["security_issues"]:
                print(f"      -> {err}")
    print(f"\nOVERALL RESULT: {'PASS' if report.passed else 'FAIL'}\n")
    return 0 if report.passed else 1


def _cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(
        workspace_root=args.workspace,
        repo_path=args.repo,
        base_commit=args.base_commit,
    )
    return _print_audit_report("BenchForge Environment Preflight (doctor)", report, as_json=args.json)


def _cmd_audit(args: argparse.Namespace) -> int:
    report = run_compliance_audit(
        workspace_root=args.workspace,
        tasks_dir=args.tasks_dir,
        logs_dir=args.logs_dir,
        repo_path=args.repo,
        base_commit=args.base_commit,
        min_tasks=args.min_tasks,
    )
    return _print_audit_report("BenchForge Track 1 Compliance Audit", report, as_json=args.json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m factory",
        description="Automated Feature-Development Coding Task Factory for Harbor 0.25.x",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Primary end-to-end command
    p_run = sub.add_parser("run", help="Run full end-to-end task factory pipeline")
    p_run.add_argument("--repo", required=True, help="Path to clean local clone of pallets/click")
    p_run.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_run.add_argument("--package-root", default="src/click", help="Relative package path")
    p_run.add_argument("--num-tasks", type=int, default=5, help="Number of diverse tasks to generate")
    p_run.add_argument("--output-dir", default="tasks", help="Directory for generated Harbor task folders")
    p_run.add_argument("--logs-dir", default="validation_logs", help="Directory for raw Harbor & mutation logs")
    p_run.add_argument("--report-path", default="VALIDATION_REPORT.md", help="Path for generated report")
    p_run.add_argument("--provider", default=None, help="Override LLM provider (groq|gemini|openai|anthropic|openrouter)")
    p_run.add_argument("--model", default=None, help="Override LLM model ID")
    p_run.add_argument("--max-retries", type=int, default=3, help="Max self-healing retries per task")
    p_run.add_argument("--mutants-per-task", type=int, default=3, help="Number of mutants per accepted task")
    p_run.add_argument("--offline-bundle", action="store_true", help="Bundle local git repo inside Dockerfile context")
    p_run.add_argument("--resume", action="store_true", help="Skip tasks that are already accepted and mutated")
    p_run.set_defaults(func=_cmd_run)

    # Analyze
    p_analyze = sub.add_parser("analyze", help="Analyze target repo via Merkle-cached AST indexer")
    p_analyze.add_argument("--repo", required=True, help="Path to local target git clone")
    p_analyze.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_analyze.add_argument("--package-root", default="src/click", help="Relative path to Python package")
    p_analyze.add_argument("--cache-db", default=".factory_cache/ast_index.sqlite", help="SQLite AST cache path")
    p_analyze.add_argument("--output", default=None, help="Optional path to write repo_map.json")
    p_analyze.add_argument("--harvest-p2p", action="store_true", help="Also harvest Docker-verified pass_to_pass.json")
    p_analyze.add_argument("--offline-bundle", action="store_true", help="Use local git bundle in Docker build")
    p_analyze.add_argument("--force-refresh", action="store_true", help="Rebuild Docker baseline cache")
    p_analyze.set_defaults(func=_cmd_analyze)

    # Context Engine Benchmark
    p_bench = sub.add_parser(
        "benchmark-context",
        help="Benchmark VS Code/Aider/Cursor token savings on the target repo",
    )
    p_bench.add_argument("--repo", required=True, help="Path to local target git clone")
    p_bench.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_bench.add_argument("--package-root", default="src/click", help="Relative path to Python package")
    p_bench.add_argument("--cache-db", default=".factory_cache/ast_index.sqlite", help="SQLite AST cache path")
    p_bench.add_argument("--json", action="store_true", help="Also print machine-readable JSON summary")
    p_bench.set_defaults(func=_cmd_benchmark_context)

    # Phase 1 Harbor Sandbox Smoke Test (zero LLM calls)
    p_smoke = sub.add_parser(
        "smoke-sandbox",
        help="Verify Docker + Harbor 0.25.x nop=0.0, oracle=1.0, and AST mutation kill without an API key",
    )
    p_smoke.add_argument("--repo", required=True, help="Path to local target git clone")
    p_smoke.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_smoke.add_argument("--offline-bundle", action="store_true", help="Use local git bundle in Docker build")
    p_smoke.set_defaults(func=_cmd_smoke_sandbox)

    # Verify a single Harbor task directory
    p_ver = sub.add_parser("verify-task", help="Run Harbor nop + oracle on a single task directory")
    p_ver.add_argument("task_dir", help="Path to Harbor task directory")
    p_ver.add_argument("--logs-dir", default="validation_logs/single_verify", help="Logs output directory")
    p_ver.add_argument("--delete", action="store_true", help="Delete Harbor containers after run")
    p_ver.set_defaults(func=_cmd_verify_task)

    # Mutate a single Harbor task directory
    p_mut = sub.add_parser("mutate-task", help="Run automated AST mutation suite on an accepted task")
    p_mut.add_argument("task_dir", help="Path to Harbor task directory")
    p_mut.add_argument("--repo", required=True, help="Path to local target git clone")
    p_mut.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_mut.add_argument("--logs-dir", default="validation_logs/single_mutants", help="Mutant logs directory")
    p_mut.add_argument("--num-mutants", type=int, default=3, help="Number of mutants to run")
    p_mut.set_defaults(func=_cmd_mutate_task)

    # Regenerate VALIDATION_REPORT.md
    p_rep = sub.add_parser("report", help="Render VALIDATION_REPORT.md from factory_summary.json")
    p_rep.add_argument("--summary-json", default="validation_logs/factory_summary.json")
    p_rep.add_argument("--output", default="VALIDATION_REPORT.md")
    p_rep.set_defaults(func=_cmd_report)

    # Launch Web Control Room & Task Inspector GUI
    p_ui = sub.add_parser("ui", help="Launch the local FastAPI Web GUI Control Room")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    p_ui.add_argument("--workspace", default=".", help="Factory workspace root directory")
    p_ui.set_defaults(func=_cmd_ui)

    # Preflight environment diagnostics
    p_doc = sub.add_parser("doctor", help="Check Docker, Harbor 0.25.x, Git, Python, disk space, and API keys")
    p_doc.add_argument("--workspace", default=".", help="Factory workspace root directory")
    p_doc.add_argument("--repo", default=None, help="Optional path to local target git clone")
    p_doc.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Expected 40-char base commit SHA")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output")
    p_doc.set_defaults(func=_cmd_doctor)

    # Standalone Track 1 compliance & task-package audit
    p_aud = sub.add_parser("audit", help="Audit all generated Harbor tasks & logs against Track 1 acceptance criteria")
    p_aud.add_argument("--workspace", default=".", help="Factory workspace root directory")
    p_aud.add_argument("--tasks-dir", default="tasks", help="Generated Harbor tasks directory")
    p_aud.add_argument("--logs-dir", default="validation_logs", help="Harbor validation logs directory")
    p_aud.add_argument("--repo", default=None, help="Path to local target git clone for AST overlap check")
    p_aud.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Expected 40-char base commit SHA")
    p_aud.add_argument("--min-tasks", type=int, default=5, help="Minimum expected task count")
    p_aud.add_argument("--json", action="store_true", help="Emit JSON output")
    p_aud.set_defaults(func=_cmd_audit)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
