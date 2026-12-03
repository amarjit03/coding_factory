# Technical Architecture: Automated Coding Task Factory (Track 1)

## 1. System Overview

The **Automated Coding Task Factory** is a deterministic, self-healing Python pipeline (`python -m factory run ...`) that turns a clean Git clone of `pallets/click` (`v8.5.1`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) into **5 substantively distinct, Harbor `0.25.x`-verified feature-development tasks** plus mutation testing evidence and an auto-generated `VALIDATION_REPORT.md`.

```mermaid
flowchart TD
    A["CLI: python -m factory run"] --> B["analyzer.py: Merkle-Cached AST Index + Docker Baseline p2p Harvest"]
    B --> C["context_engine.py: PageRank RepoMap + BM25 + AST Symbol Zoom + PromptBudgeter"]
    C --> D["ideator.py: 5 Disjoint Subsystems + AST/Git Novelty Gate"]
    D --> E["generator.py: instruction.md -> test_feature.py -> auditor.py -> Worktree Search-Replace Patch"]
    E --> F["packager.py: Harbor 0.25.x Task Package (schema 1.4, grade.py, test.sh, solve.sh)"]
    F --> G["verifier.py: Harbor nop (0.0) & oracle (1.0) + 3-Retry Failure-Classified Self-Healing"]
    G --> H["auditor.py: Cross-Task AST Diff Overlap Check (0 File/Symbol Overlap)"]
    H --> I["mutator.py: 3 Surgical Diff-Targeted AST Mutants/Task + Harbor Oracle Verification"]
    I --> J["reporter.py: Auto-Generated VALIDATION_REPORT.md + Raw Logs + Telemetry"]
```

---

## 2. Key Architectural Decisions

### 2.1 Zero-GPU Token Optimization Engine (`factory/context_engine.py`)
`pallets/click/src/click/` spans **12,706 lines / 100,342 tokens** (`core.py` alone is 31,779 tokens). Rather than dumping raw files into LLM prompts (which wastes tokens, hurts edit accuracy, and breaks low-TPM tiers like Groq Free Tier's `8,000 TPM`), we implement six techniques inspired by **VS Code Copilot**, **Aider**, **Cursor**, and **Claude Code / SWE-agent**:
1. **Merkle Tree SHA-256 + SQLite Cache (`MerkleASTCache`):** Hashes every `.py` file and computes a directory Merkle root; unchanged modules load from SQLite in ~60 ms instead of re-parsing.
2. **Symbol Dependency Graph + Personalized PageRank (`SymbolGraph`):** Weights import, inheritance, and AST identifier-reference edges between modules and runs Personalized PageRank biased toward the target subsystem.
3. **Binary-Search Token-Budgeted RepoMap (`render_repo_map`):** Packs elided class/method signatures into a tight `~1,000–1,200` token ceiling (~99% reduction vs. raw repo).
4. **Zero-GPU Okapi BM25 Lexical Index (`BM25SymbolIndex`):** Splits CamelCase/snake_case identifiers for exact symbol discovery with ~0 MB RAM overhead.
5. **AST Symbol-Slice Zoom (`zoom_target_context`):** Extracts only file imports + verbatim target class/method lines + elided sibling method signatures (`core.py`: `31,779` → `~2,350` tokens, >92% reduction).
6. **Priority Atomic Prompt Packing (`PromptBudgeter`) + Log Compaction (`compact_pytest_output`):** Enforces strict token budgets while pinning static system instructions at the prompt prefix (maximizing provider KV prefix cache hits) and compacting verbose `pytest` tracebacks during self-healing retries.

### 2.2 Clean Git Isolation (`factory/worktree.py`)
All AST analysis, oracle patch generation, `git apply --check` validation, and mutation diff generation occur inside ephemeral `git worktree add --detach` directories managed by `DisposableWorktree` (`try/finally` cleanup with `git worktree remove --force` + `prune`). The base clone is verified clean (`git status --porcelain == ""`) before and after every run.

### 2.3 Task Diversity & Upstream Novelty Strategy (`factory/ideator.py`, `factory/auditor.py`)
- **Disjoint Subsystem Partitioning:** Each of the 5 tasks is assigned an exclusive architectural subsystem and exclusive owned source file:
  1. **Parameter & Option Parsing** (`src/click/parser.py`)
  2. **Type System** (`src/click/types.py`)
  3. **Help & Output Formatting** (`src/click/formatting.py`)
  4. **Core Context, Command & Env Handling** (`src/click/core.py`)
  5. **Shell Completion** (`src/click/shell_completion.py`)
- **Programmatic Upstream Novelty Gate:** Every proposed symbol/parameter name is programmatically checked against (a) the full AST `RepoMap` (module symbols, class attributes, method names, and signature parameters) and (b) `git log --all -S <symbol> -- src/click`. Proposals referencing bug fixes, network/credentials, or overlapping files/symbols are automatically rejected and re-ideated.
- **Cross-Task AST Diff Overlap Audit:** After all 5 patches pass Harbor verification, `extract_modified_symbols_from_patch` maps unified diff lines onto Python AST nodes and mathematically verifies **0 overlapping files and 0 overlapping functions/methods**.

### 2.4 Spec-First Isolation & Spec-to-Test Auditing (`factory/generator.py`, `factory/auditor.py`)
- `instruction.md` and `tests/test_feature.py` are generated **before** the reference patch (`solution/patch.diff`) so implementation details cannot bleed into the prompt.
- `check_instruction_leakage` statically rejects line numbers, `#L` anchors, `@@` diff markers, and harness filenames.
- `audit_spec_to_test` extracts every `test_*` function via AST and runs an independent LLM auditor that must supply an exact verbatim `spec_quote` from `instruction.md` (verified programmatically via substring matching) for every test.
- **No LLM-Authored Unified Diffs:** The oracle generator emits structured search-and-replace `PatchEditBundle` edits verified for exact unique matches, parsed with `ast.parse`, smoke-tested locally, and exported via `git diff`.

### 2.5 Harbor `0.25.x` Contract & Zero-Null Verifier (`factory/packager.py`, `factory/templates/grade.py`)
- Uses Harbor `0.25.x` `schema_version = "1.4"` with `[verifier] environment_mode = "shared"` so `tests/test.sh` evaluates the modified `/app` container directly.
- Identical `environment/Dockerfile` across all 5 tasks (`python:3.12-slim`, `flit_core>=3.11,<4`, editable install `pip install --no-build-isolation --no-deps -e /app`) ensures BuildKit builds the base image **once** and caches every subsequent `nop`, `oracle`, retry, and mutant run.
- `pass_to_pass.json` is harvested **inside that exact Docker image** (preventing host-vs-container locale/environment mismatches), and `fail_to_pass.json` is harvested programmatically via `pytest --collect-only --rootdir=.`.
- `tests/test.sh` pre-seeds `/logs/verifier/reward.txt` with `0.0`, invokes `tests/grade.py` (which uses an in-memory `pytest` plugin to record exact node IDs without JUnit XML name mangling), writes `/logs/verifier/details.json`, and always exits `0`.

### 2.6 Failure-Classified Self-Healing Loop (`factory/verifier.py`)
Runs `harbor run -p <task_dir> -a nop -k 1 -o <out> --no-delete -y` and `-a oracle`, classifying any failure into one of four buckets (max 3 retries/task):
- `NOP_LEAK` (`nop > 0.0`) → tightens leaking tests in `test_feature.py`, re-runs Spec-to-Test Audit, re-collects `fail_to_pass.json`, and re-verifies both `nop` and `oracle`.
- `REGRESSION_BREAK` (`oracle < 1.0` & `p2p_failed > 0`) → compacts failing `p2p` tracebacks and repairs `solution/patch.diff` inside a disposable worktree.
- `ORACLE_FAIL` (`oracle < 1.0` & `p2p_failed == 0`) → compacts failing `f2p` tracebacks and repairs `solution/patch.diff`.
- `ENV_CRASH` (`reward is None`) → lints `task.toml`, `Dockerfile`, `solve.sh`, `test.sh`, verifies `git apply`, and rebuilds.

### 2.7 Surgical AST Mutation Testing (`factory/mutator.py`)
Applies `solution/patch.diff` in a worktree, identifies exact diff-modified executable AST lines (skipping docstrings, comments, and type annotations), and performs offset-exact source mutations across diverse operators (`remove_validation_guard`, `invert_conditional`, `flip_comparison`, `flip_bool_op`, `corrupt_return`, `flip_bool_literal`, `flip_arithmetic`) with LLM semantic fallback if fewer than 3 sites exist. Every mutant is verified syntactically (`ast.parse`) and via `git apply --check`, then evaluated under Harbor `oracle` to confirm `reward < 1.0`.

---

## 3. Core Assumptions & Declared Models / Tools

- **Runtime Environment:** Linux host with Python `>= 3.11`, Git, Docker daemon, and Harbor CLI `0.25.x` (`harbor 0.25.0`).
- **Models & Provider Abstraction (`factory/llm.py`):** Provider-agnostic REST client (`httpx`) with TPM/RPM pacing, `Retry-After` backoff, SQLite response caching, and strict Pydantic v2 JSON validation. Supports `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, and `OPENROUTER_API_KEY` read strictly from environment variables.
- **Tools & Libraries:** `harbor>=0.25.0,<0.26.0`, `pydantic>=2.7`, `httpx>=0.27`, `pytest>=8.0`, `tiktoken>=0.7`, Python stdlib (`ast`, `sqlite3`, `hashlib`, `subprocess`, `tomllib`).
