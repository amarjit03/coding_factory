# BenchForge — Autonomous Coding Benchmark Factory (Track 1)

**BenchForge** is an end-to-end automated feature-development coding task factory targeting **`pallets/click` (`v8.5.1`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`)**, generating and proving **Harbor `0.25.x`** task packages inside isolated Docker containers — complete with a local **BenchForge Studio** Web UI (`python -m factory ui`).

## Quick Start

### 1. Prerequisites
- Python `3.11+`
- Docker Engine (accessible without `sudo`)
- Git
- An LLM API key (`GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `OPENROUTER_API_KEY`)

### 2. Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

### 3. Configure Environment
Copy `.env.example` to `.env` and export your chosen API key (keys are read strictly from environment variables):
```bash
cp .env.example .env
# Edit .env and set FACTORY_LLM_PROVIDER, FACTORY_LLM_MODEL, and the corresponding *_API_KEY
```

### 4. Clone Target Repository (`pallets/click` @ `8.5.1`)
```bash
git clone https://github.com/pallets/click.git .cache/click
git -C .cache/click checkout --detach cf19179e8e2fd54c601378cec9e0d21bb12b6fb1
```

### 5. Run the Full Factory Pipeline (Single Command)
```bash
python -m factory run \
  --repo .cache/click \
  --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
  --num-tasks 5 \
  --output-dir tasks \
  --logs-dir validation_logs \
  --report-path VALIDATION_REPORT.md
```

## Useful Subcommands

| Command | Description |
|---|---|
| `python -m factory ui --port 8080` | Launch the local Web GUI Control Room (`http://127.0.0.1:8080`) with live SSE logs, diff viewer, audit & mutation inspector, and Context Engine benchmark. |
| `python -m factory analyze --repo .cache/click --harvest-p2p` | Run Merkle-cached AST indexing and harvest Docker-verified `pass_to_pass.json`. |
| `python -m factory benchmark-context --repo .cache/click` | Benchmark VS Code/Aider/Cursor token savings (PageRank RepoMap, AST Zoom, PromptBudgeter). |
| `python -m factory smoke-sandbox --repo .cache/click` | Verify Docker + Harbor `0.25.x` (`nop=0.0`, `oracle=1.0`, AST mutation kill) with zero API calls. |
| `python -m factory verify-task tasks/task_01` | Run Harbor `nop` + `oracle` checks on a single task package. |
| `python -m factory mutate-task tasks/task_01 --repo .cache/click` | Run the automated AST mutation testing suite on a single task package. |
| `python -m factory report --summary-json validation_logs/factory_summary.json` | Regenerate `VALIDATION_REPORT.md` from saved telemetry. |

## Running Factory Unit Tests
```bash
pytest -v
```

## Architecture & Research Documentation
- [ARCHITECTURE.md](ARCHITECTURE.md) — System design, assumptions, diversity strategy, self-healing loop, and mutation engine.
- [CONTEXT_OPTIMIZATION_RESEARCH.md](CONTEXT_OPTIMIZATION_RESEARCH.md) — Research & benchmark of VS Code / Aider / Cursor / Claude Code token-saving techniques implemented in `factory/context_engine.py`.
- [BUILD_PLAN.md](BUILD_PLAN.md) — Detailed technical blueprint and execution milestones.
