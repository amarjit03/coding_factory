# BenchForge — Autonomous Coding Benchmark Factory (Track 1)

**BenchForge** is an end-to-end automated feature-development coding task factory built for the **Innodata AI Hackathon (Track 1)**. Given a clean local clone of **`pallets/click` (`v8.5.1`, `BSD-3-Clause`, base commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`)**, it autonomously analyzes the codebase, ideates **5 substantively distinct feature tasks**, packages each into **Harbor `0.25.x`**, proves `nop = 0.0` and `oracle = 1.0` across all `2,434` baseline regression tests inside isolated Docker containers, runs surgical AST mutation testing (`92.9%` kill rate), and generates `VALIDATION_REPORT.md` — plus a local **BenchForge Studio** Web UI (`python -m factory ui`).

---

## Submission Deliverables Map

| Deliverable | Path | Status |
|---|---|---|
| **1. Runnable Source Code** | `factory/`, `tests/`, `pyproject.toml`, `.env.example` | Verified (`pytest` passes, `0` secrets tracked) |
| **2. 5 Harbor `0.25.x` Task Packages** | `tasks/task_01` – `tasks/task_05` | All 5 verified (`nop = 0.0`, `oracle = 1.0`, `0` AST overlap) |
| **3. Validation Evidence & Raw Logs** | [VALIDATION_REPORT.md](VALIDATION_REPORT.md), `validation_logs/` | Raw Harbor `nop`, `oracle`, retry, and mutant logs (`13/14` = `92.9%` kill rate) |
| **4. Technical Explanation** | [ARCHITECTURE.md](ARCHITECTURE.md) | Full architecture, assumptions, diversity strategy, declared models & tools |

---

## Quick Start (Reproducing End-to-End on a Clean Docker Host)

### 1. Prerequisites
- Python `3.11+`
- Docker Engine running and accessible without `sudo`
- Git
- Harbor CLI `0.25.x` (installed automatically by `pip install -e .` via `harbor>=0.25.0,<0.26.0`)
- An LLM API key exported as an environment variable (`GEMINI_API_KEY` recommended; also supports `GROQ_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`)

### 2. Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

### 3. Configure Environment
Export your API key directly in the shell or copy `.env.example` to `.env` (gitignored; keys are read strictly from environment variables):
```bash
cp .env.example .env
# Recommended proven configuration:
export FACTORY_LLM_PROVIDER=gemini
export FACTORY_LLM_MODEL=gemini-3.1-flash-lite
export GEMINI_API_KEY="<your-gemini-api-key>"
```

### 4. Supply or Clone `pallets/click` at the Pinned Commit (`v8.5.1`)
You can pass **any** clean local clone of `pallets/click` via `--repo <path>`, or clone it into `.cache/click`:
```bash
git clone https://github.com/pallets/click.git .cache/click
git -C .cache/click checkout --detach cf19179e8e2fd54c601378cec9e0d21bb12b6fb1
```

### 5. Run Preflight Check (`doctor`)
Verify Docker, Harbor `0.25.x`, Git, Python, disk space, clean target clone, and API key availability:
```bash
python -m factory doctor --repo .cache/click
```

### 6. Run the Full Factory Pipeline (Single Command)
```bash
python -m factory run \
  --repo .cache/click \
  --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
  --num-tasks 5 \
  --output-dir tasks \
  --logs-dir validation_logs \
  --report-path VALIDATION_REPORT.md
```
> Pass `--offline-bundle` if Docker build containers do not have outbound GitHub access (bundles the local clone directly into each task's Docker build context).

### 7. Independently Audit Generated Packages (`audit`)
Verify all 5 generated task packages against every Harbor `0.25.x` and Track 1 acceptance rule (schema, `base_commit`, `repository`, `license`, zero leakage, offline/security scope, zero AST overlap, verified `nop=0.0`/`oracle=1.0`, and `>= 90%` mutation kill rate):
```bash
python -m factory audit --repo .cache/click
```

---

## CLI Subcommands

| Command | Description |
|---|---|
| `python -m factory doctor [--repo <path>]` | Preflight check for Python, Git, Docker, Harbor `0.25.x`, disk space, repo cleanliness, and API keys. |
| `python -m factory run --repo <path> ...` | Run the complete end-to-end automated task factory pipeline. |
| `python -m factory audit [--repo <path>]` | Independently audit all generated Harbor task folders & validation logs against Track 1 criteria. |
| `python -m factory ui --port 8080` | Launch **BenchForge Studio** (`http://127.0.0.1:8080`) with live SSE logs, diff viewer, Spec-to-Test audit, Mutation Lab, and Context Engine benchmark. |
| `python -m factory analyze --repo <path> --harvest-p2p` | Run Merkle-cached AST indexing and harvest Docker-verified `pass_to_pass.json`. |
| `python -m factory benchmark-context --repo <path>` | Benchmark VS Code/Aider/Cursor token savings (PageRank RepoMap, AST Zoom, PromptBudgeter). |
| `python -m factory smoke-sandbox --repo <path>` | Verify Docker + Harbor `0.25.x` (`nop=0.0`, `oracle=1.0`, AST mutation kill) with zero LLM API calls. |
| `python -m factory verify-task tasks/task_01` | Run Harbor `nop` + `oracle` checks on a single task package. |
| `python -m factory mutate-task tasks/task_01 --repo <path>` | Run the automated AST mutation testing suite on a single task package. |
| `python -m factory report --summary-json validation_logs/factory_summary.json` | Regenerate `VALIDATION_REPORT.md` from saved telemetry. |

---

## Running Factory Unit Tests
```bash
pytest -v
```

## Documentation
- [VALIDATION_REPORT.md](VALIDATION_REPORT.md) — Verified Harbor `nop`/`oracle` results, diversity matrix, Spec-to-Test audit, mutation testing (`92.9%`), failure cases, and reproducible Harbor commands.
- [ARCHITECTURE.md](ARCHITECTURE.md) — System architecture, core assumptions, task variation strategy, and full declaration of models, AI assistants, and reused components.
- [CONTEXT_OPTIMIZATION_RESEARCH.md](CONTEXT_OPTIMIZATION_RESEARCH.md) — Zero-GPU token optimization benchmarks implemented in `factory/context_engine.py`.
- [BUILD_PLAN.md](BUILD_PLAN.md) — Detailed technical blueprint and execution milestones.
