# BenchForge — Automated Coding Task Factory (Track 1)

**Innodata AI Hackathon — Track 1 Submission**  
**Target Starter Repository:** `pallets/click` (`v8.5.1`, License: `BSD-3-Clause`, Pinned Base Commit: `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`)  
**Evaluation Harness:** Harbor CLI `0.25.x` (`harbor 0.25.0`) inside isolated Docker containers

**BenchForge** is an end-to-end automated feature-development coding task factory — not hand-crafted tasks. Given a clean local Git clone of `pallets/click` at a passing commit, it autonomously indexes the repository via Merkle-cached Python AST analysis, ideates **5 substantively distinct feature tasks** across disjoint subsystems, generates leak-free specifications (`instruction.md`), Spec-to-Test audited `pytest` suites, and clean Git worktree patches, verifies **`nop = 0.0`** and **`oracle = 1.0`** across all **`2,434` baseline regression tests** inside Docker via Harbor, proves test strength via surgical AST mutation testing (**`92.9%` kill rate**), and compiles `VALIDATION_REPORT.md` — plus a local **BenchForge Studio** Web UI (`python -m factory ui`).

---

## Verified Acceptance Metrics

| Evaluation Criterion | Target Standard | BenchForge Result |
|---|---|---|
| **Baseline (`nop`) Check** | `reward = 0.0` on all 5 tasks | **5/5 PASS** (`0.0` on `task_01`–`task_05`) |
| **Oracle (`oracle`) Check** | `reward = 1.0` on all 5 tasks | **5/5 PASS** (`1.0` across all `2,434` `p2p` tests) |
| **Environment Stability** | Zero `null` rewards or Harbor/Docker crashes | **0 `null` rewards** |
| **Mutation Kill Rate** | `>= 90%` mutants score `< 1.0` under `oracle` | **`13/14` (`92.9%`)** |
| **Task Diversity & Novelty** | 5 distinct subsystems, zero overlapping core edits | **5/5 disjoint files**, **`0` file / `0` AST symbol overlaps** |
| **Manual Fixes Applied** | Fully automated pipeline | **`0` manual fixes** |

---

## Hackathon Deliverables Guide (For Judges)

| # | Official Deliverable | Where to Inspect | Summary |
|---|---|---|---|
| **1** | **Runnable Source Code** | [`factory/`](factory/), [`tests/`](tests/), [`pyproject.toml`](pyproject.toml), [`.env.example`](.env.example) | Clean Python CLI (`python -m factory ...`), `20/20` unit & compliance tests, GitHub Actions CI, zero secrets tracked. |
| **2** | **Sample Outputs (5 Tasks)** | [`tasks/`](tasks/) ([`tasks/README.md`](tasks/README.md)) | 5 complete Harbor `0.25.x` packages (`task_01`–`task_05`) pinned to `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1` with `repository`, `license`, `fail_to_pass.json`, `pass_to_pass.json`, `Dockerfile`, and `patch.diff`. |
| **3** | **Validation Evidence** | [`VALIDATION_REPORT.md`](VALIDATION_REPORT.md), [`validation_logs/`](validation_logs/) ([`validation_logs/README.md`](validation_logs/README.md)) | Exact Harbor `nop`/`oracle` logs, diversity matrix, Spec-to-Test audits, AST mutation results (`92.9%`), preserved pre-fallback failure logs, and `0` manual fixes. |
| **4** | **Technical Explanation** | [`ARCHITECTURE.md`](ARCHITECTURE.md) | System architecture, zero-GPU token optimization, task variation & novelty gate, self-healing loop, core assumptions, and full declaration of all models, AI coding assistants, and reused components. |

---

## Repository Structure

```text
coding_factory/
├── README.md                    # Setup, reproduction commands, and judge navigation guide
├── ARCHITECTURE.md              # Deliverable #4: Technical architecture & declared models/tools
├── VALIDATION_REPORT.md         # Deliverable #3: Full validation report & reproducible Harbor commands
├── pyproject.toml               # Python packaging & dependencies (harbor>=0.25.0,<0.26.0)
├── .env.example                 # Environment variable template (API keys read strictly from env)
├── factory/                     # Deliverable #1: Automated Coding Task Factory source code
│   ├── cli.py & cli_ui.py       # Installable `benchforge` CLI + Rich terminal tables & live dashboard
│   ├── orchestrator.py          # End-to-end pipeline, backup-subsystem fallback & mutation hardening
│   ├── analyzer.py              # Merkle-cached Python AST indexer & Docker p2p baseline harvester
│   ├── context_engine.py        # Zero-GPU PageRank RepoMap, BM25, AST Symbol Zoom & PromptBudgeter
│   ├── ideator.py               # 5 disjoint subsystems + backup slots + AST/antonym/git novelty gate
│   ├── generator.py             # Spec-first generation, local NOP pre-check, search-replace worktree patching
│   ├── auditor.py               # Leakage audit, verbatim Spec-to-Test audit, cross-task AST overlap check
│   ├── packager.py              # Harbor 0.25.x (schema 1.4) packager & validator
│   ├── verifier.py              # Harbor CLI runner & 3-retry failure-classified self-healing loop
│   ├── mutator.py               # Surgical diff-targeted Python AST mutator & Harbor oracle runner
│   ├── compliance.py            # Preflight diagnostics (`doctor`) & Track 1 compliance auditor (`audit`)
│   ├── reporter.py              # Portable VALIDATION_REPORT.md renderer
│   ├── llm.py                   # Provider-agnostic REST client (Gemini, Groq, OpenAI, Anthropic, OpenRouter)
│   ├── worktree.py              # Ephemeral DisposableWorktree manager (keeps base repo 100% clean)
│   ├── web_ui.py & static/      # Local BenchForge Studio Web UI (FastAPI + SSE)
│   └── templates/grade.py       # Subprocess-isolated Harbor reward grader (zero null crashes)
├── tasks/                       # Deliverable #2: 5 Harbor 0.25.x verified task packages
│   ├── README.md                # Index of task_01..task_05 + Harbor verification commands
│   └── task_01/ .. task_05/
├── validation_logs/             # Deliverable #3: Raw Harbor nop, oracle, retry, and mutation logs
│   ├── README.md                # Raw log guide & one-liner reward verification commands
│   ├── factory_summary.json
│   └── task_01/ .. task_05/
├── tests/                       # Automated unit, context-engine, Web UI, and compliance test suite
├── docs/                        # Supporting technical deep-dives, diagrams & engineering notes
│   ├── CODEBASE_CONTEXT_STORAGE.md
│   ├── CONTEXT_OPTIMIZATION_RESEARCH.md
│   ├── BUILD_PLAN.md
│   ├── PRODUCT_SHOWCASE_PLAN.md
│   ├── PROJECT_PLAN.md
│   └── diagrams/                # Native SVG architecture & context-storage diagrams
└── .github/workflows/ci.yml     # Automated CI: pytest, JS syntax check, compliance audit & secret scan
```

---

## Setup & Execution Instructions (Clean Docker Host)

### 1. Prerequisites
- Linux host with **Python `3.11+`**, **Git**, and **Docker Engine** (running and accessible without `sudo`)
- **Harbor CLI `0.25.x`** (installed automatically via `pip install -e .`)
- An LLM API key exported in your environment (`GEMINI_API_KEY` recommended; also supports `GROQ_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`)

### 2. Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e .
```

### 3. Clone (or Point to) Clean `pallets/click` at Pinned Commit (`v8.5.1`)
```bash
git clone https://github.com/pallets/click.git .cache/click
git -C .cache/click checkout --detach cf19179e8e2fd54c601378cec9e0d21bb12b6fb1
```
*(Judges can supply any existing clean local clone path via `--repo /path/to/click`.)*

### 4. Configure API Key (Environment Variables Only)
```bash
export FACTORY_LLM_PROVIDER=gemini
export FACTORY_LLM_MODEL=gemini-3.1-flash-lite
export GEMINI_API_KEY="<your-gemini-api-key>"
```
*(Or copy `.env.example` to `.env` — `.env` is gitignored and never packaged.)*

### 5. Quick Judge Verification (3 Commands)
After `pip install -e .`, the **`benchforge`** CLI binary is installed on your `PATH` *(every command also works identically as `python -m factory <cmd>`)*.

```bash
# 1. Verify Docker, Harbor 0.25.x, Git, Python, clean repo, and API key
benchforge doctor --repo .cache/click

# 2. Independently audit all 5 submitted task packages & logs against Track 1 rules
benchforge audit --repo .cache/click

# 3. Inspect any generated task (spec, diff, tests, audit, mutants) directly in terminal
benchforge list
benchforge inspect task_01 --spec --diff --mutants

# 4. Run the automated unit, CLI & compliance test suite
pytest -v
```

### 6. Reproduce the Full Pipeline End-to-End (Single Command)
To test a clean fresh run without overwriting the submitted `tasks/` directory:
```bash
benchforge run \
  --repo .cache/click \
  --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
  --num-tasks 5 \
  --output-dir /tmp/benchforge_repro/tasks \
  --logs-dir /tmp/benchforge_repro/validation_logs \
  --report-path /tmp/benchforge_repro/VALIDATION_REPORT.md
```
> Add `--offline-bundle` if Docker build containers do not have outbound GitHub access, or `--plain` for plain non-live logs.

### 7. Launch Local BenchForge Studio Web UI (Optional Interactive Inspector)
```bash
benchforge ui --host 127.0.0.1 --port 8080
```
Open **http://127.0.0.1:8080** to visually explore all 5 tasks, diffs, Spec-to-Test audits, Mutation Lab scores, Context Engine benchmarks, and live SSE pipeline logs.

---

## Full CLI Reference (`benchforge` / `python -m factory`)

All commands support global flags `--no-color`, `-q/--quiet`, `-v/--verbose`, and `--json` (for CI/scripting).

| Command | Purpose |
|---|---|
| `benchforge init` | Interactive onboarding wizard: configures `.env` (`chmod 600`) and clones pinned `pallets/click`. |
| `benchforge doctor [--repo <path>]` | Preflight check for Python, Git, Docker, Harbor `0.25.x`, disk space, clean repo, and API key. |
| `benchforge run --repo <path> ...` | Run the full end-to-end automated task factory pipeline with Rich live terminal dashboard. |
| `benchforge list` | Rich summary table of all generated Harbor tasks (`nop`, `oracle`, `f2p/p2p`, mutation kills). |
| `benchforge inspect <task_id> [--spec\|--diff\|--tests\|--audit\|--mutants]` | Syntax-highlighted terminal inspector for any task package. |
| `benchforge verify <task_id \| --all>` | Run Harbor `nop` + `oracle` checks on one task or all tasks (alias: `verify-task`). |
| `benchforge mutate <task_id> --repo <path>` | Run surgical AST mutation testing on a single task (alias: `mutate-task`). |
| `benchforge audit [--repo <path>]` | Audit generated Harbor task packages & logs against every Track 1 acceptance rule. |
| `benchforge analyze --repo <path> --harvest-p2p` | Run Merkle-cached AST indexing and harvest Docker-verified `pass_to_pass.json`. |
| `benchforge benchmark-context --repo <path>` | Benchmark VS Code/Aider/Cursor zero-GPU token compression savings. |
| `benchforge smoke-sandbox --repo <path>` | Verify Docker + Harbor `0.25.x` (`nop=0.0`, `oracle=1.0`, AST mutation kill) with zero LLM API calls. |
| `benchforge report --summary-json validation_logs/factory_summary.json` | Regenerate portable `VALIDATION_REPORT.md` from saved telemetry. |
| `benchforge bundle --out benchforge-submission.tar.gz` | Audit, secret-scan, and package a clean judge-ready `.tar.gz` submission archive. |
| `benchforge completion bash\|zsh\|fish` | Emit shell tab-completion script (`eval "$(benchforge completion bash)"`). |
| `benchforge ui --port 8080` | Launch local BenchForge Studio Web UI (`http://127.0.0.1:8080`). |
