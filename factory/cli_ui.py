"""Rich terminal presentation layer for the BenchForge CLI (`benchforge`)."""

from __future__ import annotations

import json
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from factory import __version__
from factory.compliance import AuditReport


def make_console(no_color: bool = False, quiet: bool = False) -> Console:
    """Create a Rich Console respecting --no-color, NO_COLOR, and --quiet."""
    disable_color = no_color or bool(os.environ.get("NO_COLOR"))
    return Console(
        no_color=disable_color,
        quiet=quiet,
        highlight=not disable_color,
    )


def render_banner(console: Console, subtitle: str = "") -> None:
    """Print a sleek BenchForge header line."""
    title = Text()
    title.append("BenchForge", style="bold white")
    title.append(f" v{__version__}", style="dim")
    if subtitle:
        title.append("  ·  ", style="dim")
        title.append(subtitle, style="bright_black")
    console.print(Panel(title, border_style="bright_black", box=box.ROUNDED, padding=(0, 2)))


def _status_markup(status: str) -> str:
    s = status.upper()
    if s in ("PASS", "ACCEPTED", "KILLED", "OK", "DONE"):
        return f"[bold green]{s}[/bold green]"
    if s in ("WARN", "RETRY", "RUNNING", "SURVIVED", "HARDEN"):
        return f"[bold yellow]{s}[/bold yellow]"
    if s in ("FAIL", "FAILED", "ERROR"):
        return f"[bold red]{s}[/bold red]"
    return f"[dim]{s}[/dim]"


def _fmt_reward_cell(val: float | None, expected: float | None = None) -> str:
    if val is None:
        return "[bold red]null[/bold red]"
    txt = f"{val:.4f}" if 0.0 < val < 1.0 else f"{val:.1f}"
    if expected is not None:
        if val == expected:
            return f"[green]{txt}[/green]"
        return f"[bold red]{txt}[/bold red]"
    return txt


def render_audit_report(console: Console, title: str, report: AuditReport) -> None:
    """Render doctor / compliance audit checks and optional task summary table."""
    render_banner(console, title)

    tbl = Table(
        box=box.SIMPLE_HEAVY,
        border_style="bright_black",
        header_style="bold white",
        expand=True,
        show_edge=False,
    )
    tbl.add_column("Status", width=8, no_wrap=True)
    tbl.add_column("Check", style="bold", width=28, no_wrap=True)
    tbl.add_column("Details", style="white")

    for chk in report.checks:
        tbl.add_row(_status_markup(chk.status), chk.name, chk.detail)
    console.print(tbl)

    if report.task_results:
        tt = Table(
            title="Harbor 0.25.x Task Packages",
            title_style="bold white",
            box=box.ROUNDED,
            border_style="bright_black",
            header_style="bold white",
            expand=True,
        )
        tt.add_column("Task", style="bold cyan", no_wrap=True)
        tt.add_column("Subsystem", overflow="fold")
        tt.add_column("nop", justify="right", no_wrap=True)
        tt.add_column("oracle", justify="right", no_wrap=True)
        tt.add_column("f2p", justify="right", no_wrap=True)
        tt.add_column("p2p", justify="right", no_wrap=True)
        tt.add_column("License", no_wrap=True)
        tt.add_column("Status", justify="center", no_wrap=True)

        for t in report.task_results:
            ok = (
                not t["lint_errors"]
                and t["leakage_passed"]
                and not t["security_issues"]
                and t["nop_reward"] == 0.0
                and t["oracle_reward"] == 1.0
            )
            tt.add_row(
                t["task_id"],
                t["subsystem"] or "-",
                _fmt_reward_cell(t["nop_reward"], expected=0.0),
                _fmt_reward_cell(t["oracle_reward"], expected=1.0),
                str(t["f2p_count"]),
                str(t["p2p_count"]),
                t["license"] or "-",
                _status_markup("PASS" if ok else "FAIL"),
            )
        console.print(tt)

        for t in report.task_results:
            errs = t["lint_errors"] + t["leakage_violations"] + t["security_issues"]
            if errs:
                console.print(f"[bold red]{t['task_id']} issues:[/bold red]")
                for e in errs:
                    console.print(f"  [red]•[/red] {e}")

    verdict_style = "green" if report.passed else "red"
    verdict_text = "OVERALL RESULT: PASS" if report.passed else "OVERALL RESULT: FAIL"
    console.print(
        Panel(
            f"[bold {verdict_style}]{verdict_text}[/bold {verdict_style}]",
            border_style=verdict_style,
            box=box.ROUNDED,
            padding=(0, 2),
        )
    )


def collect_task_inventory(tasks_dir: Path, logs_dir: Path) -> list[dict[str, Any]]:
    """Scan tasks_dir and logs_dir and return structured metadata for every task package."""
    if not tasks_dir.is_dir():
        return []

    summary_map: dict[str, dict[str, Any]] = {}
    summary_file = logs_dir / "factory_summary.json"
    if summary_file.is_file():
        try:
            raw_sum = json.loads(summary_file.read_text(encoding="utf-8"))
            for item in raw_sum.get("tasks", []):
                if isinstance(item, dict) and item.get("task_id"):
                    summary_map[item["task_id"]] = item
        except Exception:
            pass

    items: list[dict[str, Any]] = []
    for td in sorted(
        [p for p in tasks_dir.iterdir() if p.is_dir() and (p / "task.toml").is_file()],
        key=lambda p: p.name,
    ):
        tid = td.name
        parsed: dict[str, Any] = {}
        try:
            parsed = tomllib.loads((td / "task.toml").read_text(encoding="utf-8"))
        except Exception:
            pass
        task_sec = parsed.get("task", {})
        meta_sec = parsed.get("metadata", {})

        f2p_cnt = 0
        p2p_cnt = 0
        try:
            f2p_cnt = len(json.loads((td / "tests" / "fail_to_pass.json").read_text(encoding="utf-8")))
            p2p_cnt = len(json.loads((td / "tests" / "pass_to_pass.json").read_text(encoding="utf-8")))
        except Exception:
            pass

        # Load per-task telemetry.json or fall back to factory_summary.json
        tel: dict[str, Any] = summary_map.get(tid, {})
        tel_file = logs_dir / tid / "telemetry.json"
        if tel_file.is_file():
            try:
                tel = json.loads(tel_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        mutants = tel.get("mutants", []) if isinstance(tel, dict) else []
        mut_killed = sum(1 for m in mutants if m.get("status") == "KILLED")
        mut_total = len(mutants)

        nop_r = tel.get("final_nop_reward") if isinstance(tel, dict) else None
        orc_r = tel.get("final_oracle_reward") if isinstance(tel, dict) else None

        # Fallback directly to latest reward.txt files if telemetry missing
        for kind in ("nop", "oracle"):
            cur = nop_r if kind == "nop" else orc_r
            if cur is None and (logs_dir / tid / kind).is_dir():
                rfiles = sorted(
                    (logs_dir / tid / kind).rglob("verifier/reward.txt"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if rfiles:
                    try:
                        val = float(rfiles[0].read_text(encoding="utf-8").strip())
                        if kind == "nop":
                            nop_r = val
                        else:
                            orc_r = val
                    except ValueError:
                        pass

        accepted = bool(tel.get("accepted")) if isinstance(tel, dict) and "accepted" in tel else (nop_r == 0.0 and orc_r == 1.0)
        items.append(
            {
                "task_id": tid,
                "path": str(td),
                "title": task_sec.get("description") or tel.get("title") or tid,
                "subsystem": meta_sec.get("subsystem") or tel.get("subsystem_slug") or "-",
                "subsystem_name": tel.get("subsystem_name") or meta_sec.get("subsystem") or "-",
                "base_commit": meta_sec.get("base_commit", ""),
                "repository": meta_sec.get("repository", ""),
                "license": meta_sec.get("license", ""),
                "f2p_count": f2p_cnt,
                "p2p_count": p2p_cnt,
                "nop_reward": nop_r,
                "oracle_reward": orc_r,
                "mutants_killed": mut_killed,
                "mutants_total": mut_total,
                "modified_files": tel.get("modified_files", []) if isinstance(tel, dict) else [],
                "modified_symbols": tel.get("modified_symbols", []) if isinstance(tel, dict) else [],
                "accepted": accepted,
            }
        )
    return items


def render_task_list(console: Console, items: list[dict[str, Any]], tasks_dir: Path) -> None:
    """Render Rich table of discovered Harbor task packages."""
    render_banner(console, f"Task Packages ({tasks_dir})")
    if not items:
        console.print(f"[yellow]No Harbor task packages found in {tasks_dir}.[/yellow]")
        return

    tbl = Table(
        box=box.ROUNDED,
        border_style="bright_black",
        header_style="bold white",
        expand=True,
    )
    tbl.add_column("Task", style="bold cyan", no_wrap=True)
    tbl.add_column("Subsystem", overflow="fold")
    tbl.add_column("Feature Title", min_width=20)
    tbl.add_column("nop", justify="right", no_wrap=True)
    tbl.add_column("oracle", justify="right", no_wrap=True)
    tbl.add_column("f2p/p2p", justify="right", no_wrap=True)
    tbl.add_column("Mutants", justify="right", no_wrap=True)
    tbl.add_column("Status", justify="center", no_wrap=True)

    total_k = 0
    total_m = 0
    for it in items:
        total_k += it["mutants_killed"]
        total_m += it["mutants_total"]
        mut_cell = f"{it['mutants_killed']}/{it['mutants_total']}" if it["mutants_total"] else "-"
        if it["mutants_total"] and it["mutants_killed"] == it["mutants_total"]:
            mut_cell = f"[green]{mut_cell}[/green]"
        elif it["mutants_total"]:
            mut_cell = f"[yellow]{mut_cell}[/yellow]"
        tbl.add_row(
            it["task_id"],
            it["subsystem"],
            it["title"],
            _fmt_reward_cell(it["nop_reward"], expected=0.0),
            _fmt_reward_cell(it["oracle_reward"], expected=1.0),
            f"{it['f2p_count']}/{it['p2p_count']}",
            mut_cell,
            _status_markup("ACCEPTED" if it["accepted"] else "FAILED"),
        )
    console.print(tbl)

    accepted_cnt = sum(1 for it in items if it["accepted"])
    kill_pct = (100.0 * total_k / total_m) if total_m else 0.0
    console.print(
        f"  [dim]Summary:[/dim] [bold]{accepted_cnt}/{len(items)}[/bold] accepted  ·  "
        f"[dim]Mutation Kill Rate:[/dim] [bold]{total_k}/{total_m} ({kill_pct:.1f}%)[/bold]  ·  "
        f"[dim]Inspect any task:[/dim] [bold white]benchforge inspect {items[0]['task_id']}[/bold white]"
    )


def render_task_inspect(
    console: Console,
    task_dir: Path,
    logs_dir: Path,
    *,
    show_spec: bool = False,
    show_diff: bool = False,
    show_tests: bool = False,
    show_audit: bool = False,
    show_mutants: bool = False,
    show_meta: bool = False,
) -> dict[str, Any]:
    """Load and render a detailed terminal inspection view for a single Harbor task package."""
    tid = task_dir.name
    toml_raw = (task_dir / "task.toml").read_text(encoding="utf-8")
    parsed_toml = tomllib.loads(toml_raw)
    task_sec = parsed_toml.get("task", {})
    meta_sec = parsed_toml.get("metadata", {})

    instruction_md = (task_dir / "instruction.md").read_text(encoding="utf-8") if (task_dir / "instruction.md").is_file() else ""
    patch_diff = (task_dir / "solution" / "patch.diff").read_text(encoding="utf-8") if (task_dir / "solution" / "patch.diff").is_file() else ""
    test_py = (task_dir / "tests" / "test_feature.py").read_text(encoding="utf-8") if (task_dir / "tests" / "test_feature.py").is_file() else ""
    f2p = json.loads((task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8")) if (task_dir / "tests" / "fail_to_pass.json").is_file() else []
    p2p = json.loads((task_dir / "tests" / "pass_to_pass.json").read_text(encoding="utf-8")) if (task_dir / "tests" / "pass_to_pass.json").is_file() else []

    telemetry: dict[str, Any] = {}
    tel_file = logs_dir / tid / "telemetry.json"
    if tel_file.is_file():
        try:
            telemetry = json.loads(tel_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    payload = {
        "task_id": tid,
        "task_dir": str(task_dir),
        "title": task_sec.get("description", tid),
        "metadata": meta_sec,
        "f2p_count": len(f2p),
        "p2p_count": len(p2p),
        "fail_to_pass": f2p,
        "instruction_md": instruction_md,
        "patch_diff": patch_diff,
        "test_feature_py": test_py,
        "telemetry": telemetry,
    }

    explicit_any = any((show_spec, show_diff, show_tests, show_audit, show_mutants, show_meta))
    render_banner(console, f"Task Inspector · {tid}")

    # Always show compact overview header
    nop_r = telemetry.get("final_nop_reward")
    orc_r = telemetry.get("final_oracle_reward")
    muts = telemetry.get("mutants", [])
    mut_k = sum(1 for m in muts if m.get("status") == "KILLED")
    ov = Table.grid(padding=(0, 2))
    ov.add_column(style="bold dim", width=16)
    ov.add_column(style="white")
    ov.add_row("Feature", f"[bold white]{payload['title']}[/bold white]")
    ov.add_row("Subsystem", f"{telemetry.get('subsystem_name') or meta_sec.get('subsystem', '-')}")
    ov.add_row("Repository", f"{meta_sec.get('repo_name', '-')} @ [cyan]{meta_sec.get('base_commit', '-')[:12]}[/cyan] ({meta_sec.get('license', '-')})")
    ov.add_row("Rewards", f"nop = {_fmt_reward_cell(nop_r, 0.0)}  ·  oracle = {_fmt_reward_cell(orc_r, 1.0)}  ·  f2p = {len(f2p)}  ·  p2p = {len(p2p)}")
    if telemetry.get("modified_files"):
        ov.add_row("Modified Files", ", ".join(telemetry["modified_files"]))
    if telemetry.get("modified_symbols"):
        ov.add_row("AST Symbols", ", ".join(telemetry["modified_symbols"]))
    if muts:
        ov.add_row("Mutations", f"[bold]{mut_k}/{len(muts)}[/bold] killed")
    console.print(Panel(ov, title=f"[bold]{tid}[/bold]", border_style="bright_black", box=box.ROUNDED))

    if show_meta or not explicit_any:
        console.print(
            Panel(
                Syntax(toml_raw.strip(), "toml", theme="monokai", word_wrap=True),
                title="task.toml",
                border_style="bright_black",
                box=box.ROUNDED,
            )
        )

    if show_spec:
        console.print(
            Panel(
                Markdown(instruction_md),
                title="instruction.md (Sole Prompt Seen by Coding Agents)",
                border_style="bright_black",
                box=box.ROUNDED,
                padding=(1, 2),
            )
        )

    if show_diff or not explicit_any:
        console.print(
            Panel(
                Syntax(patch_diff.strip(), "diff", theme="monokai", word_wrap=True),
                title="solution/patch.diff",
                border_style="bright_black",
                box=box.ROUNDED,
            )
        )

    if show_tests:
        console.print(
            Panel(
                Syntax(test_py.strip(), "python", theme="monokai", line_numbers=True, word_wrap=True),
                title="tests/test_feature.py",
                border_style="bright_black",
                box=box.ROUNDED,
            )
        )

    if (show_audit or not explicit_any) and telemetry.get("audit"):
        aud = telemetry["audit"]
        at = Table(
            title=f"Spec-to-Test Traceability Audit ({aud.get('justified_tests', 0)}/{aud.get('total_tests', 0)} Justified)",
            title_style="bold white",
            box=box.SIMPLE_HEAVY,
            border_style="bright_black",
            expand=True,
        )
        at.add_column("Test Function", style="cyan", width=34)
        at.add_column("Status", width=8, justify="center")
        at.add_column("Verbatim Quote in instruction.md", style="white")
        for item in aud.get("items", []):
            ok = bool(item.get("justified"))
            at.add_row(
                item.get("test_name", "-"),
                _status_markup("PASS" if ok else "FAIL"),
                (item.get("spec_quote") or "-")[:110],
            )
        console.print(at)

    if (show_mutants or not explicit_any) and muts:
        mt = Table(
            title=f"AST Mutation Lab ({mut_k}/{len(muts)} Killed)",
            title_style="bold white",
            box=box.SIMPLE_HEAVY,
            border_style="bright_black",
            expand=True,
        )
        mt.add_column("Mutant", style="bold", width=12)
        mt.add_column("Operator", style="cyan", width=24)
        mt.add_column("Location", width=24)
        mt.add_column("Oracle", justify="right", width=8)
        mt.add_column("Result", justify="center", width=10)
        for m in muts:
            loc = f"{m.get('target_file', '')}:{m.get('target_line', '')}"
            mt.add_row(
                m.get("mutant_id", "-"),
                m.get("operator", "-"),
                loc,
                _fmt_reward_cell(m.get("oracle_reward")),
                _status_markup(m.get("status", "-")),
            )
        console.print(mt)

    if not explicit_any:
        console.print(
            f"  [dim]More views:[/dim] [white]benchforge inspect {tid} --spec[/white]  ·  "
            f"[white]--tests[/white]  ·  [white]--diff[/white]  ·  [white]--audit[/white]  ·  [white]--mutants[/white]"
        )

    return payload


def render_context_benchmark(console: Console, data: dict[str, Any]) -> None:
    """Render ContextEngine benchmark results in Rich tables."""
    render_banner(console, f"Zero-GPU Context Engine Benchmark ({data['tokenizer']})")
    console.print(
        f"  [bold]Repo:[/bold] {data['package_root']} @ [cyan]{data['base_commit'][:12]}[/cyan]  ·  "
        f"[bold]Merkle:[/bold] [dim]{data['merkle_root'][:16]}...[/dim]  ·  "
        f"[bold]Raw:[/bold] {data['raw_tokens']:,} tokens ({data['total_lines']:,} lines)  ·  "
        f"[bold]Warm Index:[/bold] [green]{data['cached_ms']:.1f} ms[/green]"
    )

    t1 = Table(
        title="1. Aider-Style PageRank RepoMap (Budget: 1,200 tokens)",
        title_style="bold white",
        box=box.ROUNDED,
        border_style="bright_black",
        expand=True,
    )
    t1.add_column("Subsystem", style="bold")
    t1.add_column("RepoMap Tokens", justify="right")
    t1.add_column("Saved vs. Full Repo", justify="right", style="bold green")
    t1.add_column("Top Personalized PageRank Modules", style="dim")
    for row in data["repo_maps"]:
        t1.add_row(row["name"], f"{row['tokens']:,}", f"{row['saved_pct']:.1f}%", row["top_ppr"])
    console.print(t1)

    t2 = Table(
        title="2. Claude-Style AST Symbol-Slice Zoom (Budget: 2,400 tokens)",
        title_style="bold white",
        box=box.ROUNDED,
        border_style="bright_black",
        expand=True,
    )
    t2.add_column("Subsystem", style="bold")
    t2.add_column("Target File", style="cyan")
    t2.add_column("Raw Tokens", justify="right")
    t2.add_column("Zoomed Tokens", justify="right")
    t2.add_column("Saved", justify="right", style="bold green")
    for row in data["zooms"]:
        t2.add_row(
            row["name"],
            row["file"],
            f"{row['raw_tokens']:,}",
            f"{row['zoomed_tokens']:,}",
            f"{row['saved_pct']:.1f}%",
        )
    console.print(t2)

    pack = data["packing"]
    console.print(
        Panel(
            f"[bold]PromptBudgeter:[/bold] {pack['used_tokens']:,}/{pack['budget_tokens']:,} tokens "
            f"(static prefix={pack['static_tokens']}, dynamic={pack['dynamic_tokens']})\n"
            f"[dim]Included:[/dim] {', '.join(pack['included_chunks'])}  ·  "
            f"[dim]Pruned:[/dim] {', '.join(pack['pruned_chunks']) or 'none'}",
            title="3. VS Code prompt-tsx Priority Packing",
            border_style="bright_black",
            box=box.ROUNDED,
        )
    )


def render_error(console: Console, title: str, message: str, hint: str = "") -> None:
    """Render a crisp, actionable error panel without raw Python traceback noise."""
    body = f"[bold red]{message}[/bold red]"
    if hint:
        body += f"\n\n[dim]Hint:[/dim] {hint}"
    console.print(Panel(body, title=f"[bold red]{title}[/bold red]", border_style="red", box=box.ROUNDED))


class LivePipelineDashboard:
    """Live Rich dashboard for `benchforge run` (auto-disables Live when stdout is non-TTY)."""

    def __init__(self, console: Console, num_tasks: int, *, enabled: bool = True) -> None:
        self.console = console
        self.num_tasks = num_tasks
        self.interactive = enabled and console.is_terminal and not console.quiet
        self._live: Live | None = None
        self._start = time.perf_counter()
        self.stage_text = "Initializing pipeline..."
        self.last_note = ""
        self.tasks: dict[str, dict[str, str]] = {
            f"task_{i:02d}": {
                "subsystem": "-",
                "stage": "PENDING",
                "nop": "-",
                "oracle": "-",
                "mutants": "-",
                "status": "PENDING",
            }
            for i in range(1, num_tasks + 1)
        }

    def __enter__(self) -> LivePipelineDashboard:
        if self.interactive:
            self._live = Live(self._render(), console=self.console, refresh_per_second=6, transient=False)
            self._live.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._live is not None:
            self._live.update(self._render())
            self._live.__exit__(exc_type, exc_val, exc_tb)
            self._live = None

    def handle_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type", "")
        if etype == "stage":
            self.stage_text = str(event.get("message", ""))
        elif etype == "task_update":
            tid = str(event.get("task_id", ""))
            if tid in self.tasks:
                row = self.tasks[tid]
                for k in ("subsystem", "stage", "nop", "oracle", "mutants", "status"):
                    if k in event and event[k] is not None:
                        row[k] = str(event[k])
            if event.get("note"):
                self.last_note = f"[{tid}] {event['note']}"
        elif etype == "note":
            self.last_note = str(event.get("message", ""))

        if self._live is not None:
            self._live.update(self._render())

    def _render(self) -> Panel:
        elapsed = time.perf_counter() - self._start
        tbl = Table(box=box.SIMPLE_HEAVY, border_style="bright_black", expand=True)
        tbl.add_column("Task", style="bold cyan", width=9)
        tbl.add_column("Subsystem", width=26)
        tbl.add_column("Stage", width=24)
        tbl.add_column("nop", justify="right", width=6)
        tbl.add_column("oracle", justify="right", width=7)
        tbl.add_column("Mutants", justify="right", width=8)
        tbl.add_column("Status", justify="center", width=10)

        for tid, row in self.tasks.items():
            tbl.add_row(
                tid,
                row["subsystem"],
                row["stage"],
                row["nop"],
                row["oracle"],
                row["mutants"],
                _status_markup(row["status"]),
            )

        header = Text()
        header.append(f"BenchForge v{__version__} Pipeline", style="bold white")
        header.append(f"  ·  Elapsed: {elapsed:.1f}s", style="dim")
        header.append(f"\nStage: ", style="bold dim")
        header.append(self.stage_text, style="white")
        if self.last_note:
            header.append(f"\nLast:  ", style="bold dim")
            header.append(self.last_note[:110], style="dim")

        return Panel(
            Group(header, tbl),
            border_style="bright_black",
            box=box.ROUNDED,
            padding=(0, 1),
        )
