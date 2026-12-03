"""FastAPI Web Control Room & Inspector GUI for the Automated Coding Task Factory (`python -m factory ui`)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from factory.analyzer import analyze_repository
from factory.config import (
    DEFAULT_BASE_COMMIT,
    PROVIDER_API_KEY_ENV,
    PROVIDER_DEFAULT_MODELS,
    detect_provider_from_env,
    load_dotenv_file,
)
from factory.context_engine import ContextEngine, TokenCounter
from factory.verifier import get_harbor_version
from factory.worktree import DisposableWorktree

STATIC_DIR = Path(__file__).parent / "static"


class JobRequest(BaseModel):
    action: Literal["run", "smoke-sandbox", "verify-task", "mutate-task"] = "run"
    repo: str = ".cache/click"
    base_commit: str = DEFAULT_BASE_COMMIT
    num_tasks: int = Field(default=5, ge=1, le=5)
    provider: str | None = None
    model: str | None = None
    max_retries: int = Field(default=3, ge=0, le=5)
    mutants_per_task: int = Field(default=3, ge=0, le=5)
    task_id: str | None = None
    offline_bundle: bool = False
    resume: bool = False


class _JobManager:
    """Thread-safe single-job subprocess runner with ring-buffered live log streaming."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._logs: deque[tuple[int, str]] = deque(maxlen=4000)
        self._seq = 0
        self.status: Literal["idle", "running", "succeeded", "failed", "cancelled"] = "idle"
        self.action: str = ""
        self.command: list[str] = []
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.exit_code: int | None = None

    def _append_log(self, line: str) -> None:
        with self._lock:
            self._seq += 1
            self._logs.append((self._seq, line))

    def snapshot(self) -> dict:
        with self._lock:
            elapsed = None
            if self.started_at is not None:
                end = self.finished_at if self.finished_at is not None else time.time()
                elapsed = round(end - self.started_at, 1)
            return {
                "status": self.status,
                "action": self.action,
                "command": " ".join(self.command),
                "exit_code": self.exit_code,
                "elapsed_sec": elapsed,
                "log_seq": self._seq,
            }

    def logs_since(self, after_seq: int) -> list[tuple[int, str]]:
        with self._lock:
            return [(s, line) for s, line in self._logs if s > after_seq]

    def start(self, req: JobRequest) -> dict:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                raise HTTPException(status_code=409, detail="A factory job is already running.")

            cmd = self._build_command(req)
            self._logs.clear()
            self._seq = 0
            self.status = "running"
            self.action = req.action
            self.command = cmd
            self.started_at = time.time()
            self.finished_at = None
            self.exit_code = None

            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(self.workspace_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )

        self._append_log(f"$ {' '.join(cmd)}")
        t = threading.Thread(target=self._reader_loop, daemon=True)
        t.start()
        return self.snapshot()

    def _build_command(self, req: JobRequest) -> list[str]:
        py = sys.executable
        if req.action == "smoke-sandbox":
            cmd = [py, "-m", "factory", "smoke-sandbox", "--repo", req.repo, "--base-commit", req.base_commit]
            if req.offline_bundle:
                cmd.append("--offline-bundle")
            return cmd
        if req.action == "verify-task":
            if not req.task_id:
                raise HTTPException(status_code=400, detail="task_id is required for verify-task")
            safe_tid = Path(req.task_id).name
            return [
                py,
                "-m",
                "factory",
                "verify-task",
                str(self.workspace_root / "tasks" / safe_tid),
                "--logs-dir",
                str(self.workspace_root / "validation_logs" / safe_tid),
            ]
        if req.action == "mutate-task":
            if not req.task_id:
                raise HTTPException(status_code=400, detail="task_id is required for mutate-task")
            safe_tid = Path(req.task_id).name
            return [
                py,
                "-m",
                "factory",
                "mutate-task",
                str(self.workspace_root / "tasks" / safe_tid),
                "--repo",
                req.repo,
                "--base-commit",
                req.base_commit,
                "--logs-dir",
                str(self.workspace_root / "validation_logs" / safe_tid / "mutants"),
                "--num-mutants",
                str(req.mutants_per_task),
            ]
        # Default: full `run`
        cmd = [
            py,
            "-m",
            "factory",
            "run",
            "--repo",
            req.repo,
            "--base-commit",
            req.base_commit,
            "--num-tasks",
            str(req.num_tasks),
            "--output-dir",
            "tasks",
            "--logs-dir",
            "validation_logs",
            "--report-path",
            "VALIDATION_REPORT.md",
            "--max-retries",
            str(req.max_retries),
            "--mutants-per-task",
            str(req.mutants_per_task),
        ]
        if req.provider:
            cmd.extend(["--provider", req.provider])
        if req.model:
            cmd.extend(["--model", req.model])
        if req.offline_bundle:
            cmd.append("--offline-bundle")
        if req.resume:
            cmd.append("--resume")
        return cmd

    def _reader_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for raw_line in proc.stdout:
                self._append_log(raw_line.rstrip("\r\n"))
        finally:
            rc = proc.wait()
            with self._lock:
                self.exit_code = rc
                self.finished_at = time.time()
                if self.status != "cancelled":
                    self.status = "succeeded" if rc == 0 else "failed"
            self._append_log(f"[Job finished with exit_code={rc}]")

    def cancel(self) -> dict:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return self.snapshot()
            self.status = "cancelled"
            self._proc.terminate()
        self._append_log("[Job cancelled by user]")
        return self.snapshot()


def create_app(workspace_root: Path | str | None = None) -> FastAPI:
    """Create the FastAPI Control Room app bound cleanly to `workspace_root`."""
    root = Path(workspace_root or Path.cwd()).resolve()
    load_dotenv_file(root / ".env")
    jobs = _JobManager(root)

    app = FastAPI(
        title="BenchForge — Autonomous Coding Benchmark Factory",
        version="1.0.0",
    )
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.svg")
    def favicon() -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
            '<rect width="24" height="24" rx="6" fill="#09090b"/>'
            '<path d="M12 3L20 7.5V16.5L12 21L4 16.5V7.5L12 3Z" fill="#18181b" stroke="#e4e4e7" stroke-width="1.8"/>'
            '<path d="M8 10.5H16L14.7 13.8H9.3L8 10.5Z" fill="#fafafa"/>'
            "</svg>"
        )
        return Response(content=svg, media_type="image/svg+xml")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        return HTMLResponse(content=html_path.read_text(encoding="utf-8"))

    @app.get("/api/status")
    def api_status() -> dict:
        load_dotenv_file(root / ".env")
        active_provider = detect_provider_from_env()
        active_model = os.environ.get("FACTORY_LLM_MODEL", "").strip() or PROVIDER_DEFAULT_MODELS.get(
            active_provider, ""
        )
        # Never expose actual API key values to browser — only boolean availability!
        providers_configured = {
            prov: bool(os.environ.get(env_var, "").strip())
            for prov, env_var in PROVIDER_API_KEY_ENV.items()
            if prov != "custom"
        }
        default_repo = ".cache/click" if (root / ".cache" / "click").is_dir() else ""
        return {
            "workspace": str(root),
            "harbor_version": get_harbor_version(),
            "default_repo": default_repo,
            "default_base_commit": DEFAULT_BASE_COMMIT,
            "active_provider": active_provider,
            "active_model": active_model,
            "provider_defaults": PROVIDER_DEFAULT_MODELS,
            "providers_configured": providers_configured,
            "job": jobs.snapshot(),
        }

    @app.get("/api/summary")
    def api_summary() -> dict:
        summary_path = root / "validation_logs" / "factory_summary.json"
        if summary_path.is_file():
            try:
                data = json.loads(summary_path.read_text(encoding="utf-8"))
                return {"has_summary": True, "summary": data}
            except Exception:
                pass

        # Fallback: assemble partial live telemetry from individual tasks/ & validation_logs/
        tasks_list: list[dict] = []
        tasks_dir = root / "tasks"
        logs_dir = root / "validation_logs"
        if tasks_dir.is_dir():
            for tdir in sorted(tasks_dir.iterdir()):
                if not tdir.is_dir():
                    continue
                t_id = tdir.name
                tel_path = logs_dir / t_id / "telemetry.json"
                if tel_path.is_file():
                    try:
                        tasks_list.append(json.loads(tel_path.read_text(encoding="utf-8")))
                        continue
                    except Exception:
                        pass
                tasks_list.append(
                    {
                        "task_id": t_id,
                        "task_dir": str(tdir),
                        "subsystem_slug": "",
                        "subsystem_name": "In Progress",
                        "title": t_id,
                        "accepted": False,
                        "retries_used": 0,
                        "final_nop_reward": None,
                        "final_oracle_reward": None,
                        "f2p_count": 0,
                        "p2p_count": 0,
                        "mutants": [],
                        "modified_files": [],
                        "modified_symbols": [],
                    }
                )
        return {
            "has_summary": False,
            "summary": {
                "timestamp_utc": "",
                "base_commit": DEFAULT_BASE_COMMIT,
                "harbor_version": get_harbor_version(),
                "llm_provider": detect_provider_from_env(),
                "llm_model": os.environ.get("FACTORY_LLM_MODEL", ""),
                "total_duration_sec": 0.0,
                "total_prompt_tokens": 0,
                "total_completion_tokens": 0,
                "llm_cache_hits": 0,
                "p2p_baseline_count": 0,
                "tasks": tasks_list,
                "file_overlaps": [],
                "symbol_overlaps": [],
                "mutants_total": 0,
                "mutants_killed": 0,
                "mutation_kill_rate": 0.0,
                "all_acceptance_criteria_passed": False,
            },
        }

    @app.get("/api/tasks/{task_id}")
    def api_task_detail(task_id: str) -> dict:
        # Prevent path traversal
        if "/" in task_id or "\\" in task_id or ".." in task_id:
            raise HTTPException(status_code=400, detail="Invalid task_id")
        tdir = (root / "tasks" / task_id).resolve()
        if not tdir.is_dir() or tdir.parent != (root / "tasks").resolve():
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")

        def read_opt(p: Path) -> str:
            return p.read_text(encoding="utf-8") if p.is_file() else ""

        f2p = []
        f2p_path = tdir / "tests" / "fail_to_pass.json"
        if f2p_path.is_file():
            f2p = json.loads(f2p_path.read_text(encoding="utf-8"))

        p2p_count = 0
        p2p_path = tdir / "tests" / "pass_to_pass.json"
        if p2p_path.is_file():
            p2p_count = len(json.loads(p2p_path.read_text(encoding="utf-8")))

        telemetry = None
        tel_path = root / "validation_logs" / task_id / "telemetry.json"
        if tel_path.is_file():
            telemetry = json.loads(tel_path.read_text(encoding="utf-8"))

        mutant_diffs: dict[str, str] = {}
        mut_root = root / "validation_logs" / task_id / "mutants"
        if mut_root.is_dir():
            for mdir in sorted(mut_root.iterdir()):
                mdiff = mdir / "mutant.diff"
                if mdiff.is_file():
                    mutant_diffs[mdir.name] = mdiff.read_text(encoding="utf-8")

        return {
            "task_id": task_id,
            "instruction_md": read_opt(tdir / "instruction.md"),
            "patch_diff": read_opt(tdir / "solution" / "patch.diff"),
            "solve_sh": read_opt(tdir / "solution" / "solve.sh"),
            "test_feature_py": read_opt(tdir / "tests" / "test_feature.py"),
            "task_toml": read_opt(tdir / "task.toml"),
            "dockerfile": read_opt(tdir / "environment" / "Dockerfile"),
            "fail_to_pass": f2p,
            "pass_to_pass_count": p2p_count,
            "telemetry": telemetry,
            "mutant_diffs": mutant_diffs,
        }

    @app.get("/api/report", response_class=PlainTextResponse)
    def api_report() -> PlainTextResponse:
        report_path = root / "VALIDATION_REPORT.md"
        if not report_path.is_file():
            return PlainTextResponse("# No validation report yet.\nRun the pipeline to generate VALIDATION_REPORT.md.\n")
        return PlainTextResponse(report_path.read_text(encoding="utf-8"))

    @app.get("/api/context-benchmark")
    def api_context_benchmark(
        repo: str = ".cache/click",
        base_commit: str = DEFAULT_BASE_COMMIT,
    ) -> dict:
        repo_path = (root / repo).resolve() if not Path(repo).is_absolute() else Path(repo).resolve()
        if not repo_path.is_dir():
            raise HTTPException(status_code=404, detail=f"Repository not found: {repo}")

        counter = TokenCounter()
        t0 = time.perf_counter()
        repo_map = analyze_repository(
            repo_path=repo_path,
            base_commit=base_commit,
            cache_db_path=root / ".factory_cache" / "ast_index.sqlite",
            token_counter=counter,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        engine = ContextEngine(repo_map, token_counter=counter)

        targets = [
            ("Type System", "src/click/types.py", ["Choice.__init__", "Choice.convert"]),
            ("Help & Formatting", "src/click/formatting.py", ["HelpFormatter.write_dl", "wrap_text"]),
            ("Core / Context & Env", "src/click/core.py", ["Option.__init__", "Option.resolve_envvar_value"]),
            ("Shell Completion", "src/click/shell_completion.py", ["CompletionItem", "ShellComplete.get_completions"]),
            ("CLI Testing Harness", "src/click/testing.py", ["CliRunner.invoke", "Result"]),
        ]
        rows: list[dict] = []
        with DisposableWorktree(repo_path, repo_map.base_commit) as wt:
            for label, mod_path, syms in targets:
                rmap = engine.render_repo_map(focus_modules=[mod_path], max_tokens=1200)
                rmap_toks = counter.count(rmap)
                sl = engine.zoom_target_context(wt.path, mod_path, syms, max_tokens=2400)
                top_ppr = sorted(
                    engine.graph.personalized_pagerank(focus_modules=[mod_path]).items(),
                    key=lambda kv: kv[1],
                    reverse=True,
                )[:3]
                rows.append(
                    {
                        "subsystem": label,
                        "module": mod_path,
                        "repo_map_tokens": rmap_toks,
                        "repo_map_saved_pct": round((1.0 - rmap_toks / repo_map.total_raw_tokens) * 100.0, 1),
                        "raw_file_tokens": sl.raw_file_tokens,
                        "zoomed_tokens": sl.sliced_tokens,
                        "zoom_saved_pct": sl.reduction_pct,
                        "top_pagerank": [
                            {"file": Path(k).name, "score": round(v, 3)} for k, v in top_ppr
                        ],
                    }
                )

        return {
            "tokenizer": counter.backend,
            "base_commit": repo_map.base_commit,
            "merkle_root": repo_map.merkle_root,
            "total_files": repo_map.total_files,
            "total_lines": repo_map.total_lines,
            "total_raw_tokens": repo_map.total_raw_tokens,
            "index_ms": elapsed_ms,
            "cache_hits": repo_map.cache_hits,
            "cache_misses": repo_map.cache_misses,
            "subsystems": rows,
        }

    @app.post("/api/jobs/run")
    def api_job_run(req: JobRequest) -> dict:
        return jobs.start(req)

    @app.post("/api/jobs/cancel")
    def api_job_cancel() -> dict:
        return jobs.cancel()

    @app.get("/api/jobs/stream")
    async def api_job_stream(after: int = 0) -> StreamingResponse:
        async def event_gen():
            cursor = after
            last_ping = time.time()
            while True:
                entries = jobs.logs_since(cursor)
                for seq, line in entries:
                    cursor = seq
                    payload = json.dumps({"seq": seq, "line": line})
                    yield f"event: log\ndata: {payload}\n\n"
                snap = jobs.snapshot()
                if time.time() - last_ping >= 1.2 or entries:
                    yield f"event: status\ndata: {json.dumps(snap)}\n\n"
                    last_ping = time.time()
                await asyncio.sleep(0.35)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
