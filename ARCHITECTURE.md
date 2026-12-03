# Technical Architecture: BenchForge — Automated Coding Task Factory (Track 1)

## 1. System Overview

**BenchForge** is an end-to-end, self-healing Python pipeline (`python -m factory run ...`) built for **Innodata AI Hackathon — Track 1 (Coding Task Factory)**. Given any clean local Git clone of **`pallets/click`** (`v8.5.1`, `BSD-3-Clause`, pinned commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`), BenchForge autonomously analyzes the codebase, ideates **5 substantively distinct feature-development tasks**, generates complete **Harbor `0.25.x`** task packages, verifies `nop = 0.0` and `oracle = 1.0` inside isolated Docker containers, executes surgical AST mutation testing (`>= 90%` kill rate), and generates `VALIDATION_REPORT.md` plus raw Harbor logs — with **zero manual edits** to any generated task.

```mermaid
flowchart TD
    subgraph Inputs["1. Clean Inputs & Secrets Isolation"]
        R["Local Git Clone: pallets/click @ cf19179e8e2f"]
        E["Env API Keys (x-goog-api-key / Bearer, never written to tasks)"]
        CLI["CLI Entrypoint: python -m factory run"]
    end

    subgraph Indexing["2. Repository Analysis & Zero-GPU Context Engine"]
        A["analyzer.py: Merkle SHA-256 SQLite AST Index"]
        P2P["Docker Baseline Harvester: 2,434 Verified pass_to_pass Tests"]
        CE["context_engine.py: PageRank RepoMap + BM25 + AST Symbol Zoom + PromptBudgeter"]
    end

    subgraph IdeateGen["3. Diversity Ideation & Spec-First Generation"]
        ID["ideator.py: 5 Disjoint Subsystems + Backup Slots + AST/Antonym/Git Novelty Gate"]
        SPEC["generator.py: Generate instruction.md -> Leakage Audit"]
        TEST["generator.py: Generate test_feature.py -> Verbatim Spec-to-Test Audit -> 0.3s Local NOP Pre-Check"]
        WT["DisposableWorktree: Search-Replace Patch + ast.parse + Local Smoke Test -> git diff"]
    end

    subgraph HarborVerify["4. Harbor 0.25.x Packaging, Verification & Mutation Lab"]
        PKG["packager.py: Emit task.toml (schema 1.4), Dockerfile, solve.sh, test.sh, isolated grade.py"]
        VER["verifier.py: Harbor nop (0.0) & oracle (1.0) in Docker + 3-Retry Self-Healing Loop"]
        OVL["auditor.py: Cross-Task AST Diff Overlap Audit (0 File / 0 Symbol Overlap)"]
        MUT["mutator.py: Surgical Diff-Targeted AST Mutants -> Harbor oracle (< 1.0) + Test Hardening"]
    end

    subgraph Outputs["5. Verified Deliverables & Control Interfaces"]
        TASKS["tasks/task_01 .. task_05 (Harbor 0.25.x Packages)"]
        REP["VALIDATION_REPORT.md + validation_logs/ Raw Evidence"]
        UI["BenchForge Studio Web UI (FastAPI + SSE) & doctor/audit CLI"]
    end

    R --> CLI
    E --> CLI
    CLI --> A
    CLI --> P2P
    A --> CE
    CE --> ID
    ID --> SPEC
    SPEC --> TEST
    TEST --> WT
    WT --> PKG
    P2P --> PKG
    PKG --> VER
    VER --> OVL
    OVL --> MUT
    MUT --> TASKS
    MUT --> REP
    TASKS --> UI
    REP --> UI
```

---

## 2. Key Architectural Decisions

### 2.1 Zero-GPU Token Optimization Engine (`factory/context_engine.py`)
`pallets/click/src/click/` spans **12,706 lines / 100,342 raw tokens** (`core.py` alone is 31,779 tokens). Rather than dumping entire files into LLM prompts (which degrades edit precision and breaks strict rate limits such as free-tier `8,000 TPM`), BenchForge implements six deterministic, zero-GPU context compression techniques inspired by **VS Code Copilot**, **Aider**, **Cursor**, and **Claude Code / SWE-agent**:
1. **Merkle Tree SHA-256 + SQLite Cache (`MerkleASTCache`):** Hashes every `.py` file and computes a directory Merkle root; unchanged modules load from SQLite in ~60 ms instead of re-parsing.
2. **Symbol Dependency Graph + Personalized PageRank (`SymbolGraph`):** Weights import, inheritance, and AST identifier-reference edges between modules and runs Personalized PageRank biased toward the target subsystem.
3. **Binary-Search Token-Budgeted RepoMap (`render_repo_map`):** Packs elided class/method signatures into a tight `~1,000–1,200` token ceiling (~99% reduction vs. raw repo).
4. **Zero-GPU Okapi BM25 Lexical Index (`BM25SymbolIndex`):** Splits CamelCase/snake_case identifiers for exact symbol discovery with negligible RAM overhead.
5. **AST Symbol-Slice Zoom (`zoom_target_context`):** Extracts only file imports + verbatim target class/method lines (whole-class zoom for classes `<= 220` lines) + elided sibling method signatures (`core.py`: `31,779` → `~2,350` tokens, >92% reduction).
6. **Priority Atomic Prompt Packing (`PromptBudgeter`) + Log Compaction (`compact_pytest_output`):** Enforces strict token budgets while pinning static system instructions at the prompt prefix (maximizing provider KV prefix cache hits) and compacting verbose `pytest` tracebacks during self-healing retries.

```mermaid
flowchart LR
    RAW["src/click/*.py (17 files, 12,706 lines, 100,342 raw tokens)"] --> MERKLE["MerkleASTCache (SHA-256 + SQLite, ~60ms warm load)"]
    MERKLE --> GRAPH["SymbolGraph + Personalized PageRank (biased to target subsystem)"]
    MERKLE --> BM25["BM25SymbolIndex (CamelCase + snake_case lexical search)"]
    MERKLE --> ZOOM["AST Symbol-Slice Zoom (imports + target class/method + elided siblings)"]
    GRAPH --> RMAP["Binary-Search RepoMap (~1,100 tokens, 99% reduction)"]
    BM25 --> RMAP
    RMAP --> PACK["PromptBudgeter (Pinned Static Prefix + Priority Dynamic Payload)"]
    ZOOM --> PACK
    LOGS["Verbose pytest Tracebacks"] --> COMP["compact_pytest_output"] --> PACK
    PACK --> LLM["LLMClient (TPM/RPM Pacer + SQLite Response Cache + Pydantic v2 Repair)"]
```

### 2.2 Clean Git Isolation (`factory/worktree.py`)
All AST analysis, oracle patch generation, `git apply --check` validation, local smoke tests, and mutation diff generation execute inside ephemeral `git worktree add --detach` directories managed by `DisposableWorktree` (`try/finally` cleanup with `git worktree remove --force` + `git worktree prune`). The supplied base clone is verified clean (`git status --porcelain == ""`) before and after every run.

### 2.3 Task Variation Strategy & Upstream Novelty Gate (`factory/ideator.py`, `factory/auditor.py`)
- **Disjoint Subsystem Partitioning with Backup Slots:** Each of the 5 tasks is assigned an exclusive architectural subsystem and exclusive owned source file:
  - Primary slots (`CLICK_SUBSYSTEMS`):
    1. **Type System (`ParamType`)** — `src/click/types.py`
    2. **Help & Output Formatting** — `src/click/formatting.py`
    3. **Core Context, Command & Env Handling** — `src/click/core.py`
    4. **Shell Completion** — `src/click/shell_completion.py`
    5. **CLI Testing Harness (`CliRunner`)** — `src/click/testing.py`
  - Backup disjoint slots (`BACKUP_CLICK_SUBSYSTEMS`) used automatically if a primary slot exhausts retries:
    6. **Terminal UI & Styling** — `src/click/termui.py`
    7. **Parameter & Command Decorators** — `src/click/decorators.py`
  - Delivered verified task matrix (`tasks/task_01`–`tasks/task_05`) spans 5 completely disjoint subsystems and source files (`types.py`, `formatting.py`, `termui.py`, `decorators.py`, `testing.py`) with concrete behavioral differences (regex validation type, definition-list highlighting, centralized ANSI theme styling, env-var injection decorator, and test-result assertion helper).
- **Programmatic Upstream Novelty & Scope Gate:** Every proposed symbol/parameter name is programmatically checked against:
  1. The full AST `RepoMap` (module symbols, class attributes, method names, and signature parameters),
  2. Stem/antonym collision rules (preventing near-duplicates like `case_insensitive` when `case_sensitive` already exists),
  3. `git log --all -S <symbol> -- src/click` to reject previously existing upstream symbols,
  4. Scope regex filters rejecting bug fixes, regressions, security exploits, or network/credential dependencies.
- **Cross-Task AST Diff Overlap Audit:** After all 5 patches pass Harbor verification, `extract_modified_symbols_from_patch` maps unified diff lines onto Python AST nodes and mathematically verifies **0 overlapping files and 0 overlapping functions/methods**.

### 2.4 Spec-First Isolation, Search-Replace Patching & Spec-to-Test Auditing (`factory/generator.py`, `factory/auditor.py`)
- `instruction.md` and `tests/test_feature.py` are generated **before** the reference patch (`solution/patch.diff`) so internal implementation hints cannot leak into the agent specification.
- `check_instruction_leakage` statically rejects line numbers, `#L` anchors, `@@` diff markers, and harness filenames.
- `audit_spec_to_test` extracts every `test_*` function via AST and invokes an independent LLM auditor that must supply an exact verbatim `spec_quote` from `instruction.md` (verified programmatically with Unicode/ellipsis normalization) for every test.
- **Fast Local `NOP_LEAK` Pre-Check (`_find_local_nop_leaks`):** Before generating any patch or spinning up Docker, `test_feature.py` runs locally (~0.3s) against an unmodified worktree of Click `8.5.1`; any test passing on baseline Click is tightened immediately before packaging.
- **No LLM-Authored Unified Diffs:** The oracle generator emits structured search-and-replace `PatchEditBundle` edits applied via an Aider-style fuzzy line matcher (plus `__APPEND__` for new module-level helpers), verified with `ast.parse`, locally smoke-tested against both `test_feature.py` and targeted baseline regression tests (with automated test-side API reconciliation if needed), and exported via `git diff`.

### 2.5 Harbor `0.25.x` Contract & Subprocess-Isolated Verifier (`factory/packager.py`, `factory/templates/grade.py`)
- Emits Harbor `0.25.x` `schema_version = "1.4"` `task.toml` with `[verifier] environment_mode = "shared"` and full `[metadata]` fields (`repository`, `repo_name`, `release_tag`, `language`, `license = "BSD-3-Clause"`, 40-char `base_commit`, `subsystem`, `difficulty`, `category`).
- Uses a deterministic `environment/Dockerfile` (`python:3.12-slim`, `git`, `patch`, `less` for `test_echo_via_pager`, `flit_core>=3.11,<4`, editable install `pip install --no-build-isolation --no-deps -e /app`) so BuildKit builds the base layer **once** and reuses cache across all `nop`, `oracle`, retry, and mutant runs.
- `pass_to_pass.json` (`2,434` baseline tests) is harvested **inside that exact Docker image**, and `fail_to_pass.json` is collected programmatically via `pytest --collect-only` against the patched worktree `src/`.
- **Subprocess-Isolated Grading (`tests/grade.py`):** Feature tests (`f2p`) and regression tests (`p2p`) run in **two separate Python subprocesses** so global module state changes in feature tests (e.g., mutating `click.STRING` or `click` singletons) can never pollute baseline `p2p` tests (such as `pickle` round-trip tests). `tests/test.sh` pre-seeds `/logs/verifier/reward.txt` with `0.0`, writes `/logs/verifier/details.json`, enforces the exact reward formula (`p2p_failed > 0 -> 0.0`, all `f2p` pass -> `1.0`, partial `f2p` pass -> fractional share), and always exits `0` (zero `null` rewards).

### 2.6 Failure-Classified Self-Healing Loop & Backup Fallback (`factory/verifier.py`, `factory/orchestrator.py`)
Runs `harbor run -p <task_dir> -a nop -k 1 -o <out> --no-delete -y` and `-a oracle`, classifying failures into four buckets (max 3 retries/task):
- `NOP_LEAK` (`nop > 0.0`) → tightens leaking tests in `test_feature.py`, re-runs Spec-to-Test Audit, re-collects `fail_to_pass.json`, and re-verifies both `nop` and `oracle`.
- `REGRESSION_BREAK` (`oracle < 1.0` & `p2p_failed > 0`) → compacts failing `p2p` tracebacks and repairs `solution/patch.diff` inside a disposable worktree.
- `ORACLE_FAIL` (`oracle < 1.0` & `p2p_failed == 0`) → compacts failing `f2p` tracebacks and repairs `solution/patch.diff`.
- `ENV_CRASH` (`reward is None`) → lints `task.toml`, `Dockerfile`, `solve.sh`, `test.sh`, verifies `git apply`, and rebuilds.
- If a primary subsystem still fails after max retries, the orchestrator automatically falls back to an unused disjoint backup subsystem (`BACKUP_CLICK_SUBSYSTEMS`) while archiving prior attempt logs for transparency.

```mermaid
sequenceDiagram
    participant Orch as Orchestrator
    participant LLM as LLMClient
    participant Aud as Auditor
    participant WT as DisposableWorktree
    participant Har as Harbor + Docker

    Orch->>LLM: 1. Ideate feature for exclusive subsystem
    Orch->>Aud: Check AST + Antonym + git log -S Novelty Gate
    Orch->>LLM: 2. Generate instruction.md (spec-first, before patch)
    Orch->>Aud: Static Leakage Check (no line numbers / diffs / harness files)
    Orch->>LLM: 3. Generate tests/test_feature.py from instruction.md
    Orch->>Aud: Independent Spec-to-Test Verbatim Quote Audit
    Orch->>WT: 4. Fast 0.3s Local NOP Pre-Check on unpatched Click
    alt Any test passes on unpatched Click
        Orch->>LLM: Tighten leaking tests before Docker
    end
    Orch->>LLM: 5. Generate Search-Replace PatchEditBundle
    Orch->>WT: Apply edits + ast.parse + Local Smoke & Regression Check -> git diff
    Orch->>Har: 6. Package Harbor 0.25.x folder & run -a nop
    Har-->>Orch: nop reward (must be 0.0)
    Orch->>Har: 7. Run -a oracle (applies solve.sh + runs f2p & 2,434 p2p)
    Har-->>Orch: oracle reward (must be 1.0)
    loop Max 3 Self-Healing Retries if nop != 0.0 or oracle != 1.0
        Orch->>Orch: Classify: NOP_LEAK / REGRESSION_BREAK / ORACLE_FAIL / ENV_CRASH
        Orch->>LLM: Repair test_feature.py or patch.diff using compacted tracebacks
        Orch->>Har: Re-package and re-run Harbor nop + oracle
    end
    alt Still unaccepted after retries
        Orch->>Orch: Fall back to next unused disjoint backup subsystem
    end
```

### 2.7 Surgical AST Mutation Testing & Automated Test Hardening (`factory/mutator.py`, `factory/orchestrator.py`)
Applies `solution/patch.diff` in a worktree, identifies exact diff-modified executable AST lines (skipping docstrings, comments, and annotations), and applies offset-exact source mutations across diverse operators (`remove_validation_guard`, `invert_conditional`, `flip_comparison`, `flip_bool_op`, `corrupt_return`, `flip_bool_literal`, `flip_arithmetic`) with LLM semantic fallback if fewer than 3 sites exist. Every mutant is verified syntactically (`ast.parse`) and via `git apply --check`, then evaluated under Harbor `oracle` to confirm `reward < 1.0`.
- **Mutation-Guided Test Hardening (`_harden_task_if_survivors`):** If a task has surviving mutants, the orchestrator automatically asks the LLM to append spec-justified edge-case tests targeting the survived behaviors, stages candidate Harbor `nop` + `oracle` checks in isolated temp directories, and promotes the hardened suite only when `nop = 0.0`, `oracle = 1.0`, Spec-to-Test audit passes, and the kill rate strictly improves.

```mermaid
flowchart TD
    subgraph Container["Inside Harbor Docker Container (python:3.12-slim)"]
        TSH["tests/test.sh: Pre-seed /logs/verifier/reward.txt = 0.0"]
        GPY["tests/grade.py: Subprocess-Isolated Grader"]
        SP1["Subprocess 1: pytest test_feature.py (f2p suite)"]
        SP2["Subprocess 2: pytest /app/tests (2,434 p2p baseline suite)"]
        MATH["Reward Formula: p2p_failed > 0 -> 0.0; all f2p pass -> 1.0; else f2p_passed / f2p_total"]
        OUT["Write reward.txt + details.json -> Always exit 0 (Zero null crashes)"]
        TSH --> GPY
        GPY --> SP1
        GPY --> SP2
        SP1 --> MATH
        SP2 --> MATH
        MATH --> OUT
    end

    subgraph MutLab["Automated AST Mutation Lab (factory/mutator.py)"]
        PD["Verified solution/patch.diff"]
        MAP["Map Diff Lines to Executable Python AST Nodes"]
        OPS["Apply Diverse AST Operators (invert_conditional, flip_comparison, remove_validation_guard, corrupt_return)"]
        CHECK["Verify ast.parse + git apply --check"]
        HMUT["Run Harbor -a oracle on Mutant Patch"]
        DEC{"Mutant oracle reward < 1.0?"}
        KILLED["KILLED (Tests detected broken implementation)"]
        SURV["SURVIVED -> _harden_task_if_survivors (stage temp nop/oracle -> promote only if kill rate improves)"]
        PD --> MAP --> OPS --> CHECK --> HMUT --> DEC
        DEC -->|"Yes"| KILLED
        DEC -->|"No"| SURV
    end
```

### 2.8 Preflight Diagnostics, Compliance Auditor & Local Studio UI (`factory/compliance.py`, `factory/web_ui.py`)
- `python -m factory doctor` validates Python, Git, Docker Engine, Harbor `0.25.x`, disk space, clean target clone, and LLM API key availability without ever exposing raw secrets.
- `python -m factory audit` independently validates all generated task packages against every Track 1 rule (Harbor schema, `base_commit`, `repository`, `license`, zero leakage, network/credential-free tests, zero AST file/symbol overlap, verified `nop=0.0`/`oracle=1.0`, and `>= 90%` mutation kill rate).
- `python -m factory ui` launches **BenchForge Studio**, a local FastAPI + SSE web dashboard for running the pipeline live and inspecting specifications, diffs, tests, Spec-to-Test audits, Context Engine savings, and Mutation Lab results.

---

## 3. Core Assumptions & Declared Models, Agents & Reused Components

Per the **Innodata AI Hackathon Participant Guide (Model & Tool Usage)**, all models, AI coding assistants, and reused open-source components are explicitly declared below:

### 3.1 Declared LLM Models & API Backends
- **Primary Pipeline Generation Model (used to generate all 5 submitted tasks `tasks/task_01`–`tasks/task_05`):**
  - **Google Gemini `gemini-3.1-flash-lite`** (`FACTORY_LLM_PROVIDER=gemini`, `FACTORY_LLM_MODEL=gemini-3.1-flash-lite`, invoked via Google Generative Language REST API using the `x-goog-api-key` HTTP header with `GEMINI_API_KEY` read strictly from environment variables).
- **Additional Supported & Tested Pipeline Backends (`factory/llm.py`):**
  - Groq (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b` via `GROQ_API_KEY`) — tested during early development; replaced with `gemini-3.1-flash-lite` for full 5-task generation due to Groq free-tier `8,000 TPM` / `200,000 TPD` caps.
  - OpenAI (`gpt-4.1` via `OPENAI_API_KEY`), Anthropic (`claude-sonnet-4-20250514` via `ANTHROPIC_API_KEY`), OpenRouter (`anthropic/claude-sonnet-4` via `OPENROUTER_API_KEY`), and custom OpenAI-compatible local endpoints (`FACTORY_LLM_BASE_URL`).

### 3.2 Declared AI Coding Assistants Used During Pipeline Development
- **Google Antigravity** (agentic coding assistant) was used to assist in designing, implementing, debugging, and testing the BenchForge pipeline codebase (`factory/`, `tests/`, docs, and local Web UI).
- **Zero Manual Task Edits:** All 5 delivered Harbor task packages (`tasks/task_01`–`tasks/task_05` — including every `instruction.md`, `tests/test_feature.py`, `solution/patch.diff`, `fail_to_pass.json`, `pass_to_pass.json`, `Dockerfile`, and `task.toml`) were generated, verified, and mutated autonomously by the BenchForge CLI pipeline (`0` manual fixes).

### 3.3 Reused Open-Source Components & Runtime Dependencies
| Component | Version / Pin | License | Role |
|---|---|---|---|
| `pallets/click` | `v8.5.1` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) | BSD-3-Clause | Track 1 starter target repository |
| `harbor` | `0.25.0` (`>=0.25.0,<0.26.0`) | Apache-2.0 | Containerized task evaluation (`nop` / `oracle`) |
| Docker Engine + `python:3.12-slim` | Docker `29.1.5` / Python `3.12` | Apache-2.0 / PSF | Isolated task build & execution sandbox |
| `pytest` + `flit_core` | `pytest>=8.0`, `flit_core>=3.11,<4` | MIT / BSD-3-Clause | Target test runner & editable package builder |
| `pydantic` | `>=2.7` (v2) | MIT | Strict JSON schema validation for LLM outputs & telemetry |
| `httpx` | `>=0.27` | BSD-3-Clause | Provider-agnostic LLM HTTP client with retry/backoff |
| `tiktoken` | `>=0.7` | MIT | Exact token counting for RepoMap & PromptBudgeter |
| `fastapi` + `uvicorn` | `>=0.115` / `>=0.30` | MIT / BSD-3-Clause | Local BenchForge Studio Web UI & SSE streaming |
| Python Standard Library | Python `>=3.11` (`3.12.3`) | PSF | `ast`, `sqlite3`, `hashlib`, `subprocess`, `tomllib`, `difflib` |

### 3.4 Core Operational Assumptions
- Runs on a Linux host with Python `>= 3.11`, Git, Docker daemon accessible to the user, and `harbor 0.25.x` on `PATH` (or inside the active virtualenv).
- Target repository is supplied as a clean local Git clone checked out at `base_commit` (`--repo <path> --base-commit <sha>`).
- Model API keys are provided exclusively via environment variables (or a gitignored `.env` file) and are never written into task packages, validation logs, or Git history.
- Generated tests are strictly offline (no external network calls, no real credentials) and deterministic inside `python:3.12-slim`.
