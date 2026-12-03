"""BenchForge CLI (`benchforge` / `python -m factory`) — production command-line interface."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

from factory import __version__
from factory.analyzer import analyze_repository, harvest_pass_to_pass_in_docker
from factory.cli_ui import (
    LivePipelineDashboard,
    collect_task_inventory,
    make_console,
    render_audit_report,
    render_banner,
    render_context_benchmark,
    render_error,
    render_task_inspect,
    render_task_list,
)
from factory.compliance import run_compliance_audit, run_doctor
from factory.config import (
    DEFAULT_BASE_COMMIT,
    PROVIDER_API_KEY_ENV,
    PROVIDER_DEFAULT_MODELS,
    FactoryConfig,
)
from factory.context_engine import ContextEngine, TokenCounter
from factory.generator import collect_pytest_nodeids
from factory.models import FactoryRunSummary, FeatureProposal, PromptChunk
from factory.mutator import run_mutation_suite_for_task
from factory.orchestrator import run_factory_pipeline
from factory.packager import package_harbor_task
from factory.reporter import write_validation_report
from factory.verifier import run_harbor
from factory.worktree import DisposableWorktree

_SECRET_SCAN_RE = re.compile(
    r"(gsk_[A-Za-z0-9]{10,}|AIza[A-Za-z0-9_-]{20,}|AQ\.Ab8[A-Za-z0-9_-]{10,}|"
    r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
)


def _resolve_task_dir(task_ref: str, tasks_dir: str = "tasks") -> Path:
    """Resolve either a task ID (`task_01`) or a directory path (`tasks/task_01`)."""
    p = Path(task_ref)
    if p.is_dir() and (p / "task.toml").is_file():
        return p.resolve()
    candidate = Path(tasks_dir) / task_ref
    if candidate.is_dir() and (candidate / "task.toml").is_file():
        return candidate.resolve()
    raise FileNotFoundError(
        f"Harbor task package '{task_ref}' not found (checked '{p}' and '{candidate}'). "
        f"Run `benchforge list` to see available tasks."
    )


# ---------------------------------------------------------------------------
# Core Pipeline Commands
# ---------------------------------------------------------------------------


def _cmd_run(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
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
    use_live = not args.plain and not args.no_color and not args.quiet and sys.stdout.isatty()
    if use_live:
        with LivePipelineDashboard(console, num_tasks=cfg.num_tasks, enabled=True) as dash:
            summary = run_factory_pipeline(cfg, on_event=dash.handle_event)
    else:
        summary = run_factory_pipeline(cfg)
    return 0 if summary.all_acceptance_criteria_passed else 1


def _cmd_analyze(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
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

    p2p_count: int | None = None
    if args.harvest_p2p:
        if not getattr(args, "json", False):
            console.print("[dim]Harvesting container-verified baseline pass_to_pass suite via Docker...[/dim]")
        p2p = harvest_pass_to_pass_in_docker(
            base_commit=repo_map.base_commit,
            cache_dir=Path(args.cache_db).parent,
            repo_path=args.repo,
            use_offline_bundle=args.offline_bundle,
            force_refresh=args.force_refresh,
        )
        p2p_count = len(p2p)

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "package_root": repo_map.package_root,
                    "base_commit": repo_map.base_commit,
                    "merkle_root": repo_map.merkle_root,
                    "total_files": repo_map.total_files,
                    "total_lines": repo_map.total_lines,
                    "total_raw_tokens": repo_map.total_raw_tokens,
                    "cache_hits": repo_map.cache_hits,
                    "cache_misses": repo_map.cache_misses,
                    "public_exports": len(repo_map.public_exports),
                    "elapsed_ms": round(elapsed_ms, 2),
                    "pass_to_pass_count": p2p_count,
                },
                indent=2,
            )
        )
        return 0

    render_banner(console, f"AST Repository Analyzer ({elapsed_ms:.1f} ms)")
    console.print(f"  [bold]Package:[/bold]    {repo_map.package_root} @ [cyan]{repo_map.base_commit[:12]}[/cyan]")
    console.print(f"  [bold]Merkle:[/bold]     [dim]{repo_map.merkle_root[:16]}...[/dim]")
    console.print(f"  [bold]Files:[/bold]      {repo_map.total_files} ({repo_map.total_lines:,} lines, {repo_map.total_raw_tokens:,} raw tokens)")
    console.print(f"  [bold]SQLite:[/bold]     {repo_map.cache_hits} hits / {repo_map.cache_misses} misses")
    console.print(f"  [bold]Public API:[/bold] {len(repo_map.public_exports)} top-level exports")
    if p2p_count is not None:
        console.print(f"  [bold]Baseline:[/bold]   [green]{p2p_count}[/green] Docker-verified pass_to_pass tests")
    return 0


def _cmd_benchmark_context(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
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
    analyze_repository(
        repo_path=args.repo,
        base_commit=args.base_commit,
        package_root=args.package_root,
        cache_db_path=args.cache_db,
        token_counter=counter,
    )
    cached_ms = (time.perf_counter() - t1) * 1000.0

    engine = ContextEngine(repo_map, token_counter=counter)
    subsystems = [
        ("Parameter Parsing", "src/click/parser.py", ["_OptionParser.add_option", "_OptionParser.parse_args"]),
        ("Type System", "src/click/types.py", ["Choice.__init__", "Choice.convert"]),
        ("Help & Formatting", "src/click/formatting.py", ["HelpFormatter.write_dl", "wrap_text"]),
        ("Core / Context & Env", "src/click/core.py", ["Option.__init__", "Option.resolve_envvar_value"]),
        ("Shell Completion", "src/click/shell_completion.py", ["CompletionItem", "ShellComplete.get_completions"]),
    ]

    repo_maps: list[dict[str, Any]] = []
    for label, mod_path, _ in subsystems:
        rmap = engine.render_repo_map(focus_modules=[mod_path], max_tokens=1200)
        toks = counter.count(rmap)
        reduction = (1.0 - toks / repo_map.total_raw_tokens) * 100.0
        top_ppr = sorted(
            engine.graph.personalized_pagerank(focus_modules=[mod_path]).items(),
            key=lambda kv: kv[1],
            reverse=True,
        )[:3]
        repo_maps.append(
            {
                "name": label,
                "tokens": toks,
                "saved_pct": round(reduction, 1),
                "top_ppr": ", ".join(f"{Path(k).name}({v:.2f})" for k, v in top_ppr),
            }
        )

    zooms: list[dict[str, Any]] = []
    with DisposableWorktree(args.repo, repo_map.base_commit) as wt:
        for label, mod_path, syms in subsystems:
            sl = engine.zoom_target_context(wt.path, mod_path, syms, max_tokens=2400)
            zooms.append(
                {
                    "name": label,
                    "file": Path(mod_path).name,
                    "raw_tokens": sl.raw_file_tokens,
                    "zoomed_tokens": sl.sliced_tokens,
                    "saved_pct": round(sl.reduction_pct, 1),
                }
            )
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

    data = {
        "tokenizer": counter.backend,
        "package_root": repo_map.package_root,
        "base_commit": repo_map.base_commit,
        "merkle_root": repo_map.merkle_root,
        "raw_tokens": repo_map.total_raw_tokens,
        "total_lines": repo_map.total_lines,
        "first_ms": round(first_ms, 1),
        "cached_ms": round(cached_ms, 1),
        "repo_maps": repo_maps,
        "zooms": zooms,
        "packing": {
            "used_tokens": packed.used_tokens,
            "budget_tokens": packed.budget_tokens,
            "static_tokens": packed.static_tokens,
            "dynamic_tokens": packed.dynamic_tokens,
            "included_chunks": packed.included_chunks,
            "pruned_chunks": packed.pruned_chunks,
        },
    }

    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    render_context_benchmark(console, data)
    return 0


def _cmd_smoke_sandbox(args: argparse.Namespace) -> int:
    """Verify Harbor 0.25.x nop=0.0, oracle=1.0, and AST mutation kill without any LLM key."""
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    render_banner(console, "Zero-API-Key Harbor Docker Smoke Test")

    console.print("[bold][1/4][/bold] Harvesting Docker-verified pass_to_pass baseline...")
    p2p = harvest_pass_to_pass_in_docker(
        base_commit=args.base_commit,
        cache_dir=".factory_cache",
        repo_path=args.repo,
        use_offline_bundle=args.offline_bundle,
    )
    console.print(f"      Harvested [green]{len(p2p)}[/green] verified pass_to_pass tests.")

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

    console.print("[bold][2/4][/bold] Creating smoke patch in disposable worktree...")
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

        console.print("[bold][3/4][/bold] Running Harbor nop & oracle inside Docker...")
        nop_res = run_harbor(task_dir, "nop", logs_dir / "nop", no_delete=False)
        oracle_res = run_harbor(task_dir, "oracle", logs_dir / "oracle", no_delete=False)
        console.print(f"      nop    reward = {nop_res.reward} (expected 0.0, {nop_res.duration_sec}s)")
        console.print(f"      oracle reward = {oracle_res.reward} (expected 1.0, {oracle_res.duration_sec}s)")

        console.print("[bold][4/4][/bold] Running AST mutation suite (2 mutants)...")
        muts = run_mutation_suite_for_task(
            task_id="smoke_01",
            task_dir=task_dir,
            logs_dir=logs_dir / "mutants",
            repo_path=args.repo,
            base_commit=args.base_commit,
            num_mutants=2,
        )
        for m in muts:
            console.print(f"      mutant {m.mutant_id} [{m.operator}] -> reward={m.oracle_reward} ({m.status})")

        ok = (
            nop_res.reward == 0.0
            and oracle_res.reward == 1.0
            and len(muts) >= 2
            and all(m.status == "KILLED" for m in muts)
        )
        console.print(f"\n[bold {'green' if ok else 'red'}]SMOKE SANDBOX RESULT: {'PASS' if ok else 'FAIL'}[/bold {'green' if ok else 'red'}]")
        return 0 if ok else 1


# ---------------------------------------------------------------------------
# Inspection, Verification & Mutation Commands
# ---------------------------------------------------------------------------


def _cmd_list(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    tasks_dir = Path(args.tasks_dir)
    logs_dir = Path(args.logs_dir)
    items = collect_task_inventory(tasks_dir, logs_dir)
    if args.json:
        print(json.dumps(items, indent=2))
        return 0
    render_task_list(console, items, tasks_dir)
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    task_dir = _resolve_task_dir(args.task, tasks_dir=args.tasks_dir)
    logs_dir = Path(args.logs_dir)
    if args.json:
        payload = render_task_inspect(
            make_console(quiet=True),
            task_dir,
            logs_dir,
            show_meta=True,
        )
        print(json.dumps(payload, indent=2))
        return 0

    render_task_inspect(
        console,
        task_dir,
        logs_dir,
        show_spec=args.spec,
        show_diff=args.diff,
        show_tests=args.tests,
        show_audit=args.audit,
        show_mutants=args.mutants,
        show_meta=args.meta,
    )
    return 0


def _cmd_verify_task(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    targets: list[Path] = []
    if getattr(args, "all", False):
        tdir = Path(args.tasks_dir)
        targets = sorted(
            [p for p in tdir.iterdir() if p.is_dir() and (p / "task.toml").is_file()],
            key=lambda p: p.name,
        )
        if not targets:
            raise FileNotFoundError(f"No Harbor tasks found in {tdir}")
    else:
        if not args.task_dir:
            raise ValueError("Provide a task ID/path (e.g. `task_01`) or pass `--all`.")
        targets = [_resolve_task_dir(args.task_dir, tasks_dir=getattr(args, "tasks_dir", "tasks"))]

    all_ok = True
    results_json: list[dict[str, Any]] = []
    json_mode = bool(getattr(args, "json", False))
    if not json_mode:
        render_banner(console, f"Harbor 0.25.x Verification ({len(targets)} task{'s' if len(targets) != 1 else ''})")

    for td in targets:
        base_logs = Path(args.logs_dir) / td.name if len(targets) > 1 else Path(args.logs_dir)
        if json_mode:
            nop_res = run_harbor(td, "nop", base_logs / "nop", no_delete=not args.delete)
            oracle_res = run_harbor(td, "oracle", base_logs / "oracle", no_delete=not args.delete)
        else:
            with console.status(f"[bold]Running Harbor nop & oracle on {td.name}...[/bold]"):
                nop_res = run_harbor(td, "nop", base_logs / "nop", no_delete=not args.delete)
                oracle_res = run_harbor(td, "oracle", base_logs / "oracle", no_delete=not args.delete)
        ok = nop_res.reward == 0.0 and oracle_res.reward == 1.0
        all_ok = all_ok and ok
        results_json.append(
            {
                "task_id": td.name,
                "nop_reward": nop_res.reward,
                "oracle_reward": oracle_res.reward,
                "f2p_passed": len(oracle_res.f2p_passed),
                "p2p_failed": len(oracle_res.p2p_failed),
                "passed": ok,
            }
        )
        if not getattr(args, "json", False):
            console.print(
                f"  [bold cyan]{td.name}[/bold cyan]  "
                f"nop={nop_res.reward} ({nop_res.duration_sec:.1f}s)  ·  "
                f"oracle={oracle_res.reward} (f2p={len(oracle_res.f2p_passed)}, p2p_failed={len(oracle_res.p2p_failed)}, {oracle_res.duration_sec:.1f}s)  ·  "
                f"[bold {'green' if ok else 'red'}]{'PASS' if ok else 'FAIL'}[/bold {'green' if ok else 'red'}]"
            )

    if getattr(args, "json", False):
        print(json.dumps({"passed": all_ok, "results": results_json}, indent=2))
    return 0 if all_ok else 1


def _cmd_mutate_task(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    task_dir = _resolve_task_dir(args.task_dir, tasks_dir=getattr(args, "tasks_dir", "tasks"))
    json_mode = bool(getattr(args, "json", False))
    if not json_mode:
        render_banner(console, f"Surgical AST Mutation Suite · {task_dir.name}")
        with console.status(f"[bold]Running {args.num_mutants} AST mutants against {task_dir.name}...[/bold]"):
            results = run_mutation_suite_for_task(
                task_id=task_dir.name,
                task_dir=task_dir,
                logs_dir=args.logs_dir,
                repo_path=args.repo,
                base_commit=args.base_commit,
                num_mutants=args.num_mutants,
            )
    else:
        results = run_mutation_suite_for_task(
            task_id=task_dir.name,
            task_dir=task_dir,
            logs_dir=args.logs_dir,
            repo_path=args.repo,
            base_commit=args.base_commit,
            num_mutants=args.num_mutants,
        )
    killed = sum(1 for r in results if r.status == "KILLED")
    pct = (killed / len(results) * 100.0) if results else 0.0
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "task_id": task_dir.name,
                    "killed": killed,
                    "total": len(results),
                    "kill_rate": round(pct, 1),
                    "mutants": [r.model_dump() for r in results],
                },
                indent=2,
            )
        )
        return 0 if pct >= 90.0 else 1

    for r in results:
        tag = "[green]KILLED[/green]" if r.status == "KILLED" else "[yellow]SURVIVED[/yellow]"
        console.print(f"  {r.mutant_id:<12} [{r.operator:<23}] {r.target_file}:{r.target_line} -> reward={r.oracle_reward}  {tag}")
    console.print(f"\n  [bold]Mutation Kill Rate:[/bold] {killed}/{len(results)} ({pct:.1f}%)")
    return 0 if pct >= 90.0 else 1


# ---------------------------------------------------------------------------
# Diagnostics, Audit, Report, Init, Bundle, Completion & Studio UI
# ---------------------------------------------------------------------------


def _cmd_report(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    summary = FactoryRunSummary.model_validate_json(Path(args.summary_json).read_text(encoding="utf-8"))
    out = write_validation_report(summary, args.output)
    console.print(f"[green]Wrote validation report to[/green] {out}")
    return 0


def _cmd_ui(args: argparse.Namespace) -> int:
    import uvicorn

    from factory.web_ui import create_app

    console = make_console(no_color=args.no_color, quiet=args.quiet)
    app = create_app(workspace_root=Path(args.workspace).resolve())
    render_banner(console, f"BenchForge Studio · http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    report = run_doctor(
        workspace_root=args.workspace,
        repo_path=args.repo,
        base_commit=args.base_commit,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0 if report.passed else 1
    render_audit_report(console, "Environment Preflight (doctor)", report)
    return 0 if report.passed else 1


def _cmd_audit(args: argparse.Namespace) -> int:
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    report = run_compliance_audit(
        workspace_root=args.workspace,
        tasks_dir=args.tasks_dir,
        logs_dir=args.logs_dir,
        repo_path=args.repo,
        base_commit=args.base_commit,
        min_tasks=args.min_tasks,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0 if report.passed else 1
    render_audit_report(console, "Track 1 Compliance Audit", report)
    return 0 if report.passed else 1


def _cmd_init(args: argparse.Namespace) -> int:
    """Interactive onboarding wizard: configure .env (chmod 600) & clone pinned pallets/click."""
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    root = Path(args.workspace).resolve()
    render_banner(console, "Interactive Setup Wizard (init)")

    env_path = root / ".env"
    provider = args.provider or "gemini"
    model = args.model or PROVIDER_DEFAULT_MODELS.get(provider, "gemini-3.1-flash-lite")

    if not args.non_interactive:
        console.print("[bold]1. LLM Provider Configuration[/bold] (keys are saved ONLY to gitignored `.env`)")
        raw_p = input(f"   Provider [gemini/groq/openai/anthropic/openrouter] (default: {provider}): ").strip().lower()
        if raw_p in PROVIDER_API_KEY_ENV:
            provider = raw_p
        default_m = PROVIDER_DEFAULT_MODELS.get(provider, model)
        raw_m = input(f"   Model ID (default: {default_m}): ").strip()
        model = raw_m or default_m
        env_var = PROVIDER_API_KEY_ENV[provider]
        existing_key = os.environ.get(env_var, "").strip()
        if existing_key:
            console.print(f"   [green]{env_var} is already exported in your shell environment.[/green]")
            api_key = ""
        else:
            api_key = getpass.getpass(f"   Enter {env_var} (leave blank to edit .env later): ").strip()
    else:
        env_var = PROVIDER_API_KEY_ENV.get(provider, "GEMINI_API_KEY")
        api_key = ""

    if not env_path.exists() or args.force:
        lines = [
            "# Generated by `benchforge init` (gitignored — NEVER commit this file)",
            f"FACTORY_LLM_PROVIDER={provider}",
            f"FACTORY_LLM_MODEL={model}",
            f"{env_var}={api_key}",
            "FACTORY_MAX_PROMPT_TOKENS=6000",
            "FACTORY_TPM_LIMIT=60000",
            "FACTORY_RPM_LIMIT=14",
            "FACTORY_MAX_RETRIES=3",
            "FACTORY_MUTANTS_PER_TASK=3",
            "",
        ]
        env_path.write_text("\n".join(lines), encoding="utf-8")
        os.chmod(env_path, 0o600)
        console.print(f"  [green]Created[/green] {env_path} (permissions 0600)")
    else:
        console.print(f"  [dim]Keeping existing {env_path} (pass --force to overwrite)[/dim]")

    click_dir = root / ".cache" / "click"
    if click_dir.exists():
        console.print(f"  [green]Target clone already present:[/green] {click_dir}")
    else:
        do_clone = args.clone_click
        if not args.non_interactive and not do_clone:
            ans = input(f"   Clone pallets/click @ {DEFAULT_BASE_COMMIT[:12]} into .cache/click? [Y/n]: ").strip().lower()
            do_clone = ans in ("", "y", "yes")
        if do_clone:
            click_dir.parent.mkdir(parents=True, exist_ok=True)
            console.print("  Cloning pallets/click...")
            subprocess.run(["git", "clone", "https://github.com/pallets/click.git", str(click_dir)], check=True)
            subprocess.run(["git", "-C", str(click_dir), "checkout", "--detach", DEFAULT_BASE_COMMIT], check=True)
            console.print(f"  [green]Checked out pinned commit {DEFAULT_BASE_COMMIT[:12]}[/green]")

    console.print("\n  [bold]Running preflight doctor...[/bold]")
    report = run_doctor(workspace_root=root, repo_path=click_dir if click_dir.exists() else None)
    render_audit_report(console, "Post-Init Preflight", report)
    return 0 if report.passed else 1


def _cmd_bundle(args: argparse.Namespace) -> int:
    """Create a clean, secret-scanned, judge-ready .tar.gz submission bundle."""
    console = make_console(no_color=args.no_color, quiet=args.quiet)
    root = Path(args.workspace).resolve()
    out_path = Path(args.out).resolve()
    if not args.json:
        render_banner(console, "Judge-Ready Submission Bundler")

    if not args.skip_audit:
        audit = run_compliance_audit(
            workspace_root=root,
            tasks_dir=args.tasks_dir,
            logs_dir=args.logs_dir,
        )
        if not audit.passed:
            render_audit_report(console, "Compliance Audit Failed — Bundle Aborted", audit)
            return 1

    include_entries = [
        "README.md",
        "ARCHITECTURE.md",
        "VALIDATION_REPORT.md",
        "pyproject.toml",
        ".env.example",
        ".gitignore",
        ".github",
        "factory",
        "tests",
        args.tasks_dir,
        args.logs_dir,
        "docs",
    ]
    exclude_names = {
        ".env",
        ".venv",
        "venv",
        ".git",
        ".cache",
        ".factory_cache",
        ".factory_state",
        ".factory_tmp",
        "__pycache__",
        ".pytest_cache",
        ".DS_Store",
    }

    files_to_pack: list[tuple[Path, str]] = []
    for entry in include_entries:
        src = root / entry
        if not src.exists():
            continue
        if src.is_file():
            files_to_pack.append((src, src.relative_to(root).as_posix()))
        else:
            for p in sorted(src.rglob("*")):
                if not p.is_file():
                    continue
                rel_parts = p.relative_to(root).parts
                if any(part in exclude_names or part.endswith(".egg-info") for part in rel_parts):
                    continue
                if p.suffix in (".pyc", ".pyo"):
                    continue
                files_to_pack.append((p, p.relative_to(root).as_posix()))

    # Strict secret scan on every file before archiving
    secret_hits: list[str] = []
    for fpath, rel in files_to_pack:
        if fpath.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".ico", ".sqlite", ".db"):
            continue
        try:
            text = fpath.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if _SECRET_SCAN_RE.search(text):
            secret_hits.append(rel)

    if secret_hits:
        render_error(
            console,
            "Secret Scan Failed — Bundle Aborted",
            f"Detected credential-like token in: {', '.join(secret_hits)}",
            hint="Remove any hardcoded API keys before packaging a submission archive.",
        )
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    archive_prefix = "benchforge-submission"
    with tarfile.open(out_path, "w:gz") as tf:
        for fpath, rel in files_to_pack:
            tf.add(fpath, arcname=f"{archive_prefix}/{rel}", recursive=False)

    size_kb = out_path.stat().st_size / 1024.0
    if args.json:
        print(json.dumps({"bundle": str(out_path), "files": len(files_to_pack), "size_kb": round(size_kb, 1)}, indent=2))
        return 0

    console.print(f"  [bold green]PASS[/bold green] Secret scan clean across [bold]{len(files_to_pack)}[/bold] deliverable files")
    console.print(f"  [bold green]DONE[/bold green] Wrote [cyan]{out_path}[/cyan] ({size_kb:.1f} KiB)")
    return 0


def _cmd_completion(args: argparse.Namespace) -> int:
    """Emit shell completion script for bash, zsh, or fish."""
    cmds = (
        "init doctor run list inspect verify verify-task mutate mutate-task "
        "audit analyze benchmark-context smoke-sandbox report bundle ui completion"
    )
    if args.shell == "bash":
        print(
            f'# Add to ~/.bashrc: eval "$(benchforge completion bash)"\n'
            f"_benchforge_complete() {{\n"
            f'  local cur="${{COMP_WORDS[COMP_CWORD]}}"\n'
            f'  if [[ $COMP_CWORD -eq 1 ]]; then\n'
            f'    COMPREPLY=( $(compgen -W "{cmds}" -- "$cur") )\n'
            f"  fi\n"
            f"}}\n"
            f"complete -F _benchforge_complete benchforge"
        )
    elif args.shell == "zsh":
        print(
            f'# Add to ~/.zshrc: eval "$(benchforge completion zsh)"\n'
            f"_benchforge() {{\n"
            f"  local -a subcmds\n"
            f"  subcmds=({cmds})\n"
            f'  _describe "command" subcmds\n'
            f"}}\n"
            f"compdef _benchforge benchforge"
        )
    else:
        print(
            "# Save to ~/.config/fish/completions/benchforge.fish\n"
            + "\n".join(
                f"complete -c benchforge -n '__fish_use_subcommand' -a '{c}'"
                for c in cmds.split()
            )
        )
    return 0


# ---------------------------------------------------------------------------
# Argument Parser & Entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    global_flags = argparse.ArgumentParser(add_help=False)
    global_flags.add_argument("--no-color", action="store_true", help="Disable ANSI color output")
    global_flags.add_argument("-v", "--verbose", action="store_true", help="Show full tracebacks on errors")
    global_flags.add_argument("-q", "--quiet", action="store_true", help="Suppress decorative CLI output")

    parser = argparse.ArgumentParser(
        prog="benchforge",
        parents=[global_flags],
        description=(
            f"BenchForge v{__version__} — Automated Feature-Development Coding Task Factory for Harbor 0.25.x\n"
            "Works identically as `benchforge <cmd>` or `python -m factory <cmd>`."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"benchforge {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    # 1. init
    p_init = sub.add_parser("init", parents=[global_flags], help="Interactive setup wizard (.env + pallets/click clone)")
    p_init.add_argument("--workspace", default=".", help="Workspace root directory")
    p_init.add_argument("--provider", default=None, help="Default LLM provider")
    p_init.add_argument("--model", default=None, help="Default LLM model ID")
    p_init.add_argument("--clone-click", action="store_true", help="Clone pinned pallets/click without prompting")
    p_init.add_argument("--non-interactive", action="store_true", help="Skip interactive prompts")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .env")
    p_init.set_defaults(func=_cmd_init)

    # 2. doctor
    p_doc = sub.add_parser("doctor", parents=[global_flags], help="Preflight check: Docker, Harbor 0.25.x, Git, Python, disk & keys")
    p_doc.add_argument("--workspace", default=".", help="Factory workspace root directory")
    p_doc.add_argument("--repo", default=None, help="Optional path to local target git clone")
    p_doc.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Expected 40-char base commit SHA")
    p_doc.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_doc.set_defaults(func=_cmd_doctor)

    # 3. run
    p_run = sub.add_parser("run", parents=[global_flags], help="Run full end-to-end automated task factory pipeline")
    p_run.add_argument("--repo", required=True, help="Path to clean local clone of pallets/click")
    p_run.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_run.add_argument("--package-root", default="src/click", help="Relative package path")
    p_run.add_argument("--num-tasks", type=int, default=5, help="Number of diverse tasks to generate")
    p_run.add_argument("--output-dir", default="tasks", help="Directory for generated Harbor task folders")
    p_run.add_argument("--logs-dir", default="validation_logs", help="Directory for raw Harbor & mutation logs")
    p_run.add_argument("--report-path", default="VALIDATION_REPORT.md", help="Path for generated report")
    p_run.add_argument("--provider", default=None, help="Override LLM provider (gemini|groq|openai|anthropic|openrouter)")
    p_run.add_argument("--model", default=None, help="Override LLM model ID")
    p_run.add_argument("--max-retries", type=int, default=3, help="Max self-healing retries per task")
    p_run.add_argument("--mutants-per-task", type=int, default=3, help="Number of mutants per accepted task")
    p_run.add_argument("--offline-bundle", action="store_true", help="Bundle local git repo inside Dockerfile context")
    p_run.add_argument("--resume", action="store_true", help="Skip tasks that are already accepted and mutated")
    p_run.add_argument("--plain", action="store_true", help="Use plain streaming line logs instead of Rich Live dashboard")
    p_run.set_defaults(func=_cmd_run)

    # 4. list
    p_list = sub.add_parser("list", parents=[global_flags], help="List all generated Harbor task packages and their scores")
    p_list.add_argument("--tasks-dir", default="tasks", help="Generated Harbor tasks directory")
    p_list.add_argument("--logs-dir", default="validation_logs", help="Harbor validation logs directory")
    p_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_list.set_defaults(func=_cmd_list)

    # 5. inspect
    p_insp = sub.add_parser("inspect", parents=[global_flags], help="Inspect a task's spec, diff, tests, audit & mutants in terminal")
    p_insp.add_argument("task", help="Task ID (e.g. task_01) or path (e.g. tasks/task_01)")
    p_insp.add_argument("--tasks-dir", default="tasks", help="Base tasks directory")
    p_insp.add_argument("--logs-dir", default="validation_logs", help="Validation logs directory")
    p_insp.add_argument("--spec", action="store_true", help="Render instruction.md")
    p_insp.add_argument("--diff", action="store_true", help="Show syntax-highlighted solution/patch.diff")
    p_insp.add_argument("--tests", action="store_true", help="Show syntax-highlighted tests/test_feature.py")
    p_insp.add_argument("--audit", action="store_true", help="Show Spec-to-Test verbatim quote audit table")
    p_insp.add_argument("--mutants", action="store_true", help="Show AST mutation kill table")
    p_insp.add_argument("--meta", action="store_true", help="Show task.toml metadata")
    p_insp.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_insp.set_defaults(func=_cmd_inspect)

    # 6. verify & verify-task
    for alias, htxt in (
        ("verify", "Run Harbor nop + oracle on a task (or --all tasks)"),
        ("verify-task", "Alias for `verify`: run Harbor nop + oracle on a task directory"),
    ):
        p_ver = sub.add_parser(alias, parents=[global_flags], help=htxt)
        p_ver.add_argument("task_dir", nargs="?", default=None, help="Task ID (task_01) or path (tasks/task_01)")
        p_ver.add_argument("--all", action="store_true", help="Verify every task in --tasks-dir")
        p_ver.add_argument("--tasks-dir", default="tasks", help="Base tasks directory")
        p_ver.add_argument("--logs-dir", default="validation_logs/single_verify", help="Logs output directory")
        p_ver.add_argument("--delete", action="store_true", help="Delete Harbor containers after run")
        p_ver.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
        p_ver.set_defaults(func=_cmd_verify_task)

    # 7. mutate & mutate-task
    for alias, htxt in (
        ("mutate", "Run surgical AST mutation suite on a task"),
        ("mutate-task", "Alias for `mutate`: run automated AST mutation suite on a task"),
    ):
        p_mut = sub.add_parser(alias, parents=[global_flags], help=htxt)
        p_mut.add_argument("task_dir", help="Task ID (task_01) or path (tasks/task_01)")
        p_mut.add_argument("--repo", required=True, help="Path to local target git clone")
        p_mut.add_argument("--tasks-dir", default="tasks", help="Base tasks directory")
        p_mut.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
        p_mut.add_argument("--logs-dir", default="validation_logs/single_mutants", help="Mutant logs directory")
        p_mut.add_argument("--num-mutants", type=int, default=3, help="Number of mutants to run")
        p_mut.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
        p_mut.set_defaults(func=_cmd_mutate_task)

    # 8. audit
    p_aud = sub.add_parser("audit", parents=[global_flags], help="Audit all generated Harbor tasks & logs against Track 1 rules")
    p_aud.add_argument("--workspace", default=".", help="Factory workspace root directory")
    p_aud.add_argument("--tasks-dir", default="tasks", help="Generated Harbor tasks directory")
    p_aud.add_argument("--logs-dir", default="validation_logs", help="Harbor validation logs directory")
    p_aud.add_argument("--repo", default=None, help="Path to local target git clone for AST overlap check")
    p_aud.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Expected 40-char base commit SHA")
    p_aud.add_argument("--min-tasks", type=int, default=5, help="Minimum expected task count")
    p_aud.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_aud.set_defaults(func=_cmd_audit)

    # 9. analyze
    p_analyze = sub.add_parser("analyze", parents=[global_flags], help="Analyze target repo via Merkle-cached AST indexer")
    p_analyze.add_argument("--repo", required=True, help="Path to local target git clone")
    p_analyze.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_analyze.add_argument("--package-root", default="src/click", help="Relative path to Python package")
    p_analyze.add_argument("--cache-db", default=".factory_cache/ast_index.sqlite", help="SQLite AST cache path")
    p_analyze.add_argument("--output", default=None, help="Optional path to write repo_map.json")
    p_analyze.add_argument("--harvest-p2p", action="store_true", help="Also harvest Docker-verified pass_to_pass.json")
    p_analyze.add_argument("--offline-bundle", action="store_true", help="Use local git bundle in Docker build")
    p_analyze.add_argument("--force-refresh", action="store_true", help="Rebuild Docker baseline cache")
    p_analyze.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_analyze.set_defaults(func=_cmd_analyze)

    # 10. benchmark-context
    p_bench = sub.add_parser("benchmark-context", parents=[global_flags], help="Benchmark zero-GPU token compression savings")
    p_bench.add_argument("--repo", required=True, help="Path to local target git clone")
    p_bench.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_bench.add_argument("--package-root", default="src/click", help="Relative path to Python package")
    p_bench.add_argument("--cache-db", default=".factory_cache/ast_index.sqlite", help="SQLite AST cache path")
    p_bench.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_bench.set_defaults(func=_cmd_benchmark_context)

    # 11. smoke-sandbox
    p_smoke = sub.add_parser("smoke-sandbox", parents=[global_flags], help="Verify Docker + Harbor 0.25.x without an LLM key")
    p_smoke.add_argument("--repo", required=True, help="Path to local target git clone")
    p_smoke.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_smoke.add_argument("--offline-bundle", action="store_true", help="Use local git bundle in Docker build")
    p_smoke.set_defaults(func=_cmd_smoke_sandbox)

    # 12. report
    p_rep = sub.add_parser("report", parents=[global_flags], help="Render portable VALIDATION_REPORT.md from factory_summary.json")
    p_rep.add_argument("--summary-json", default="validation_logs/factory_summary.json")
    p_rep.add_argument("--output", default="VALIDATION_REPORT.md")
    p_rep.set_defaults(func=_cmd_report)

    # 13. bundle
    p_bun = sub.add_parser("bundle", parents=[global_flags], help="Audit, secret-scan & export a judge-ready .tar.gz submission")
    p_bun.add_argument("--workspace", default=".", help="Workspace root directory")
    p_bun.add_argument("--tasks-dir", default="tasks", help="Tasks directory to include")
    p_bun.add_argument("--logs-dir", default="validation_logs", help="Validation logs directory to include")
    p_bun.add_argument("--out", default="benchforge-submission.tar.gz", help="Output .tar.gz archive path")
    p_bun.add_argument("--skip-audit", action="store_true", help="Skip compliance audit gate before bundling")
    p_bun.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_bun.set_defaults(func=_cmd_bundle)

    # 14. ui
    p_ui = sub.add_parser("ui", parents=[global_flags], help="Launch local BenchForge Studio Web UI")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    p_ui.add_argument("--workspace", default=".", help="Factory workspace root directory")
    p_ui.set_defaults(func=_cmd_ui)

    # 15. completion
    p_comp = sub.add_parser("completion", parents=[global_flags], help="Generate shell tab-completion script (bash|zsh|fish)")
    p_comp.add_argument("shell", choices=["bash", "zsh", "fish"], help="Target shell")
    p_comp.set_defaults(func=_cmd_completion)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = make_console(no_color=getattr(args, "no_color", False), quiet=getattr(args, "quiet", False))
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        console.print("\n[bold yellow]Interrupted by user (Ctrl+C). Cleaning up temporary worktrees...[/bold yellow]")
        repo_arg = getattr(args, "repo", None)
        if repo_arg and Path(repo_arg).exists():
            subprocess.run(["git", "-C", str(repo_arg), "worktree", "prune"], capture_output=True, check=False)
        return 130
    except FileNotFoundError as exc:
        render_error(console, "File Not Found", str(exc))
        if getattr(args, "verbose", False):
            traceback.print_exc()
        return 2
    except Exception as exc:
        render_error(
            console,
            f"BenchForge Error ({type(exc).__name__})",
            str(exc),
            hint="Re-run with --verbose to inspect the full Python traceback.",
        )
        if getattr(args, "verbose", False):
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
