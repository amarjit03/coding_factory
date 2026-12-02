"""CLI entrypoints for the Automated Coding Task Factory."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from factory.analyzer import analyze_repository
from factory.context_engine import ContextEngine, TokenCounter
from factory.models import PromptChunk
from factory.worktree import DisposableWorktree

DEFAULT_BASE_COMMIT = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"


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

    # Measure Merkle-cached re-analysis speed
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
    print(f"Merkle root: {repo_map.merkle_root[:16]}... | Total raw repo: {repo_map.total_raw_tokens:,} tokens ({repo_map.total_lines:,} lines)")
    print(f"Index speed: first={first_ms:.1f} ms ({repo_map.cache_hits} hits/{repo_map.cache_misses} misses), cached={cached_ms:.1f} ms ({repo_map_cached.cache_hits} hits/{repo_map_cached.cache_misses} misses)")
    print()

    # 1. Personalized PageRank RepoMap benchmark across Click's 5 subsystems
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m factory",
        description="Automated Feature-Development Coding Task Factory for Harbor 0.25.x",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_analyze = sub.add_parser("analyze", help="Analyze target repo via Merkle-cached AST indexer")
    p_analyze.add_argument("--repo", required=True, help="Path to local target git clone")
    p_analyze.add_argument("--base-commit", default=DEFAULT_BASE_COMMIT, help="Exact 40-char commit SHA")
    p_analyze.add_argument("--package-root", default="src/click", help="Relative path to Python package")
    p_analyze.add_argument("--cache-db", default=".factory_cache/ast_index.sqlite", help="SQLite AST cache path")
    p_analyze.add_argument("--output", default=None, help="Optional path to write repo_map.json")
    p_analyze.set_defaults(func=_cmd_analyze)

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

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
