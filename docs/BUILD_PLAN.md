# Build Plan & Technical Blueprint: Automated Coding Task Factory (Track 1)

> **Source Spec:** `plan.md` — Innodata AI Hackathon (Automated Feature-Development Task Factory for Harbor `0.25.x`)  
> **Target Repository:** `pallets/click` (`v8.5.1`, commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`)  
> **Target Completion:** Before December 20, 2026  

---

## 1. Analysis of `plan.md`

### 1.1 Core Mandate & Evaluation Reality
The hackathon is **not** judging five hand-crafted benchmark tasks; it is judging an **autonomous, repeatable software pipeline** (`python -m factory run ...`) that judges will re-run inside a clean Docker host to prove it generates valid Harbor `0.25.x` feature-development tasks end-to-end without manual edits.

Every architectural decision therefore optimizes for:
1. **Determinism & Reliability** — zero brittle shell escaping, zero hand-written diffs from LLMs, strict schemas, and container-verified baselines.
2. **Strict Harbor `0.25.x` Compliance** — exact directory contract, zero `null` rewards, clean `nop = 0.0` and `oracle = 1.0`.
3. **Provable Quality Gates** — programmatic novelty verification, zero-overlap subsystem diversity, automated Spec-to-Test auditing, failure-classified self-healing, and `>= 90%` mutation kill rate.
4. **Full Auditability** — auto-generated `VALIDATION_REPORT.md`, raw Harbor logs, diversity matrices, and retry telemetry.

### 1.2 Acceptance Criteria Breakdown

| Criterion | Required Standard | Automated Enforcement Mechanism |
|---|---|---|
| **Baseline (`nop`)** | `reward = 0.0` on all 5 tasks | `verifier.py` parses Harbor trial output; any `> 0.0` triggers `NOP_LEAK` repair. |
| **Oracle (`oracle`)** | `reward = 1.0` on all 5 tasks | `verifier.py` checks `1.0`; `< 1.0` triggers `REGRESSION_BREAK` or `ORACLE_FAIL` repair. |
| **Environment Stability** | Zero `null` rewards or Docker/Harbor crashes | `tests/test.sh` + `tests/grade.py` trap all failures and always write `/logs/verifier/reward.txt` then `exit 0`. |
| **Mutation Kill Rate** | `>= 90%` of mutants score `< 1.0` under `oracle` | `mutator.py` runs 3 AST/semantic mutants per task (15 total; target `100%`, >=14/15 required) + optional test hardening. |
| **Task Diversity** | 5 distinct subsystems, zero overlapping core edits | `ideator.py` enforces disjoint module partitioning; `auditor.py` verifies 0 overlapping modified symbols/files via AST diff. |
| **Repeatability** | Clean CLI run reproduces valid tasks with zero manual fixes | Single CLI entry point `python -m factory run ...`, disposable Git worktrees, env-only API keys, pinned dependencies. |

### 1.3 Local Environment Audit (Baseline Snapshot)
Checked on the current workspace host (`/home/amarjit-singh/coding_factory`):

| Dependency | Status | Action Needed |
|---|---|---|
| **Python** | Installed (`Python 3.12.3`) | Create isolated `.venv` for the factory. |
| **Docker** | Installed & accessible without `sudo` (`Docker 29.1.5`) | Ready for Harbor container runs. |
| **Git** | Installed (`/usr/bin/git`) | Clone `pallets/click` and pin to `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`. |
| **Harbor CLI (`0.25.x`)** | **Not installed** (`harbor: command not found`) | Install `harbor>=0.25.0,<0.26.0` in `.venv` and inspect `harbor run --help` in Phase 1. |
| **LLM API Keys** | **Not exported** in current shell | Configure `.env` (gitignored) + `.env.example` with chosen provider credentials. |

### 1.4 Critical Risks & Architectural Mitigations

| Risk / Hidden Trap | Why Naive Pipelines Fail | How Our Design Prevents It |
|---|---|---|
| **Non-editable `click` install inside container** | Patching `/app/src/click` has no effect if `click` was copied into `site-packages`, causing silent `ORACLE_FAIL`. | `Dockerfile` installs `pip install --no-build-isolation --no-deps -e /app` (plus runtime/test deps) so patches take effect immediately. |
| **Host vs. Container `pass_to_pass` mismatch** | Tests passing on host Ubuntu may skip/fail inside `python:3.12-slim` (locale, TTY, extra packages), causing `REGRESSION_BREAK` on every task. | Harvest & validate `pass_to_pass.json` **inside the exact same Docker base image** (`LC_ALL=C.UTF-8`, `LANG=C.UTF-8`). |
| **LLM-authored unified diffs (`patch.diff`)** | LLMs miscount hunk line numbers (`@@ -a,b +c,d @@`) and context whitespace, causing `git apply` failures. | Never ask an LLM to write raw `.diff` files. Apply validated search/replace edits inside a disposable Git worktree and export `patch.diff` via `git diff`. |
| **Slow Docker rebuilds (25–40+ runs)** | Re-cloning and re-installing `pytest` for 5 tasks × (`nop` + `oracle` + 3 mutants + retries) burns 20+ minutes and risks network flakes. | Keep `environment/Dockerfile` **byte-for-byte identical** across all 5 tasks (all pinned to `base_commit`) so Docker builds once (~25s) and hits 100% BuildKit cache on every subsequent run (~0.5s). |
| **Shell quoting & path breakage in `test.sh`** | Passing 800+ parametrized `pytest` node IDs on a bash command line breaks on spaces/quotes/brackets; hardcoded `/tests` or `/solution` paths can mismatch Harbor mounts. | Resolve paths dynamically via `BASH_SOURCE[0]` and delegate grading to `tests/grade.py`, which invokes `pytest.main(...)` in Python and parses JUnit XML / pytest reports directly. |
| **LLM typos in `fail_to_pass.json`** | Mismatched node ID strings cause `0.0` rewards even when tests pass. | Generate `fail_to_pass.json` programmatically via `pytest --collect-only` run with `--rootdir` pinned to the test directory. |
| **`NOP_LEAK` from backward-compat tests** | Putting standalone regression tests inside `test_feature.py` makes `nop > 0.0`. | Enforce rule: **every** test in `test_feature.py` must exercise the new API/behavior (and fail on base `click`). Regression coverage belongs strictly in `pass_to_pass.json`. |
| **Over-specified or leaking `instruction.md`** | Tests asserting undocumented error strings fail fair agents; leaking internal line numbers violates `plan.md`. | Dual-gate `auditor.py`: static regex/AST leakage check + independent LLM assertion-to-spec traceability matrix verifying verbatim quotes in `instruction.md`. |
| **Equivalent / syntax-broken mutants** | Mutating comments/docstrings leaves reward `1.0` (low kill rate); syntax errors produce trivial/unrealistic mutants. | Target only **executable AST nodes on diff-modified lines** (flip conditionals, comparisons, boolean ops, remove validation guards, early returns) + `ast.parse` & `git apply --check` validation. |
| **Dirtying the base Git clone** | Interrupted runs leave untracked files or modified HEAD in the target repo. | Strictly use `git worktree add --detach` inside a temp directory wrapped in `try/finally` cleanup (`git worktree remove --force` + `prune`). Assert `git status --porcelain` is empty before & after runs. |

---

## 2. End-to-End System Architecture

### 2.1 High-Level Pipeline Flow

```mermaid
flowchart TD
    A["CLI Entry: python -m factory run"] --> B["1. Analyzer (analyzer.py)"]
    B --> B1["Verify clean git clone & checkout base_commit"]
    B --> B2["AST index src/click/ -> RepoMap JSON"]
    B --> B3["Run baseline pytest in base Docker image -> pass_to_pass.json"]

    B1 & B2 & B3 --> C["2. Diversity Ideator (ideator.py)"]
    C --> C1["Assign 5 disjoint subsystems & owned modules"]
    C --> C2["LLM generates 1 feature spec proposal per subsystem"]
    C --> C3["Programmatic Novelty Gate (AST + git log check)"]
    C3 -- "Collision found" --> C2
    C3 -- "5 novel, disjoint proposals" --> D["3. Per-Task Pipeline (Tasks 01..05)"]

    subgraph TaskLoop ["Per-Task Generation, Verification & Self-Healing (Max 3 Retries)"]
        D --> E["Generator (generator.py)"]
        E --> E1["Generate instruction.md (public spec only)"]
        E --> E2["Generate tests/test_feature.py"]
        E --> E3["Spec-to-Test & Leakage Audit (auditor.py)"]
        E3 -- "Unjustified assertion / leak" --> E1
        E3 -- "Audit pass" --> E4["Generate patch inside disposable git worktree"]
        E4 --> E5["Fast local pre-check: ast.parse + git apply --check + pytest --collect-only"]
        E5 --> F["Packager (packager.py): Emit Harbor 0.25.x folder"]
        F --> G["Harbor Verifier (verifier.py)"]
        G --> G1["Run Harbor nop (expect 0.0)"]
        G1 --> G2["Run Harbor oracle (expect 1.0)"]
        G2 --> H{"Pass? (nop==0.0 & oracle==1.0)"}
        H -- "No (attempt < 3)" --> I["Failure Classifier & Targeted Repair"]
        I -- "NOP_LEAK -> tighten tests" --> E2
        I -- "REGRESSION_BREAK / ORACLE_FAIL -> fix worktree patch" --> E4
        I -- "ENV_CRASH -> lint & rebuild Dockerfile/scripts" --> F
    end

    H -- "Yes" --> J["4. Cross-Task Diversity & Overlap Audit"]
    J --> K["5. Automated Mutation Tester (mutator.py)"]
    K --> K1["Generate 3 AST/semantic mutants per task"]
    K1 --> K2["Run Harbor oracle on each mutant (expect < 1.0)"]
    K2 --> L["6. Reporter (reporter.py)"]
    L --> L1["Emit VALIDATION_REPORT.md + telemetry.json + raw logs"]
```

### 2.2 Core Design Principles
1. **Strict Separation of Specification vs. Implementation**:
   - `instruction.md` and `tests/test_feature.py` are generated **before** the reference patch (`solution/patch.diff`), strictly from the public API surface + feature proposal. This guarantees `instruction.md` cannot accidentally leak implementation details from `patch.diff`, and `test_feature.py` tests the **specification**, not the oracle's internals.
2. **Typed Intermediate Artifacts (Resume-Friendly)**:
   - Every stage persists Pydantic-validated JSON checkpoints under `.factory_state/` (e.g., `repo_map.json`, `proposals.json`, `task_01_audit.json`, `task_01_telemetry.json`), enabling deterministic inspection, reporting, and `--resume` during development while staying completely clean in fresh runs.
3. **Provider-Agnostic LLM Layer (`factory/llm.py`)**:
   - Reads model config and keys exclusively from environment variables (`.env.example`), supports structured JSON schema enforcement with retry-on-validation-error, logs token/latency metrics, and avoids vendor lock-in.

---

## 3. Repository & Output Directory Layouts

### 3.1 Factory Project Structure (`/home/amarjit-singh/coding_factory/`)

```text
coding_factory/
├── plan.md                      # Original client specification
├── BUILD_PLAN.md                # This technical blueprint
├── CONTEXT_OPTIMIZATION_RESEARCH.md # Research & design for VS Code/Aider/Cursor token optimization
├── ARCHITECTURE.md              # Deliverable #4: final technical explanation
├── VALIDATION_REPORT.md         # Deliverable #3: auto-generated validation report
├── README.md                    # Setup, usage, and reproducibility guide
├── .env.example                 # Required environment variables template
├── .gitignore                   # Ignore .env, .venv, .cache, .factory_tmp, __pycache__
├── pyproject.toml               # Package metadata, pinned deps (harbor>=0.25,<0.26)
├── factory/
│   ├── __init__.py
│   ├── __main__.py              # Entrypoint for `python -m factory`
│   ├── cli.py                   # CLI commands: run, analyze, benchmark-context, verify-task, mutate-task, report
│   ├── config.py                # Settings loaded from CLI args + env vars
│   ├── models.py                # Pydantic schemas (RepoMap, FeatureProposal, AuditResult, etc.)
│   ├── llm.py                   # Provider-agnostic LLM client (Groq/Gemini/OpenAI/Anthropic) + TPM pacing & cache
│   ├── worktree.py              # Safe disposable git worktree context manager
│   ├── analyzer.py              # Step 1: Git pin, Merkle-cached AST indexer, Docker baseline pass_to_pass harvester
│   ├── context_engine.py        # VS Code/Aider/Cursor token engine: PageRank RepoMap, BM25, AST Zoom, PromptBudgeter
│   ├── ideator.py               # Step 2: 5-subsystem partitioner, feature ideator, novelty gate
│   ├── generator.py             # Step 3: instruction.md, test_feature.py, worktree oracle patcher
│   ├── auditor.py               # Spec-to-Test traceability, leakage audit, AST diff overlap audit
│   ├── packager.py              # Step 4a: Harbor 0.25.x task folder & templates generator
│   ├── verifier.py              # Step 4b: Harbor CLI runner, reward parser, self-healing loop
│   ├── mutator.py               # Step 5: AST + semantic patch mutator & Harbor mutant runner
│   ├── reporter.py              # Step 6: VALIDATION_REPORT.md & diversity matrix generator
│   └── templates/               # Static/parameterized templates for Harbor files
│       ├── Dockerfile.j2
│       ├── task.toml.j2
│       ├── solve.sh.j2
│       ├── test.sh.j2
│       └── grade.py             # Standalone Python grading script bundled into every task
├── tests/                       # Unit tests for the factory codebase itself
│   ├── test_analyzer.py
│   ├── test_ideator_novelty.py
│   ├── test_auditor.py
│   ├── test_mutator.py
│   └── test_grade_script.py
├── tasks/                       # Deliverable #2: 5 generated Harbor 0.25.x task packages
│   ├── task_01/
│   ├── task_02/
│   ├── task_03/
│   ├── task_04/
│   └── task_05/
└── validation_logs/             # Deliverable #3: Raw Harbor nop/oracle/mutant logs + telemetry
    ├── baseline/
    ├── task_01/
    │   ├── nop/
    │   ├── oracle/
    │   ├── mutants/
    │   └── telemetry.json
    └── ...
```

### 3.2 Generated Harbor `0.25.x` Task Package Layout (`tasks/task_XX/`)

```text
tasks/task_01/
├── task.toml                    # Harbor 0.25.x metadata, timeouts, container resources
├── instruction.md               # Self-contained agent prompt (ONLY file seen by evaluated agent)
├── environment/
│   └── Dockerfile               # Clean Python 3.12 container with click@cf19179 editable install
├── solution/
│   ├── patch.diff               # Clean unified git diff generated from disposable worktree
│   └── solve.sh                 # Executable script applying patch.diff inside /app
└── tests/
    ├── test.sh                  # Executable Harbor verifier entrypoint (always exits 0)
    ├── grade.py                 # Self-contained stdlib Python test runner + reward calculator
    ├── test_feature.py          # Focused pytest feature tests (all must fail on base commit)
    ├── fail_to_pass.json        # Exact pytest node IDs collected from test_feature.py
    └── pass_to_pass.json        # Verified baseline pytest node IDs from click@cf19179
```

---

## 4. Detailed Module-by-Module Specification

### 4.1 `factory/worktree.py` — Clean Git Isolation
- Implements a Python context manager `DisposableWorktree(repo_path, base_commit, temp_root)`.
- On `__enter__`:
  - Verifies `repo_path` has clean `git status --porcelain` (or refuses to proceed without dirtying it).
  - Verifies `base_commit` resolves to an exact 40-char commit SHA (`git rev-parse --verify <sha>^{commit}`).
  - Runs `git -C <repo_path> worktree add --detach <tmp_dir> <base_commit>`.
- Helper methods:
  - `export_patch()` → runs `git add -N .` (so newly created files are captured if any, without committing) and `git diff --no-ext-diff HEAD`, then resets intent-to-add.
  - `check_patch_cleanly(patch_text)` → creates/uses clean state and runs `git apply --check`.
- On `__exit__` (always runs, even on exceptions):
  - Runs `git -C <repo_path> worktree remove --force <tmp_dir>` and `git -C <repo_path> worktree prune`.

### 4.2 `factory/analyzer.py` — Repository Analyzer
1. **Git Verification**:
   - Validates local clone at `--repo`, checks out exact `base_commit` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) inside a disposable worktree (never mutating user's working tree if `--readonly` or cleanly checking out exact SHA if requested).
2. **AST Indexer (`src/click/`)**:
   - Walks every `.py` file under `src/click/`.
   - Extracts for each module:
     - Module path, line count, module docstring, `__all__` exports, imports.
     - Top-level functions: name, signature (args, kwonlyargs, defaults, annotations), decorators, line span, docstring, visibility (`public` vs `_private`).
     - Classes: name, base classes, class attributes, docstring, line span, and all methods (signatures, parameter names, decorators, docstrings, line spans).
   - Also parses `src/click/__init__.py` to identify the exact **top-level exported public API** (`click.*`).
   - Serializes to structured `RepoMap` (`repo_map.json`).
3. **Container-Verified Baseline `pass_to_pass.json` Harvester**:
   - Builds the shared base task Docker image once from the canonical `Dockerfile` template.
   - Runs `pytest /app/tests --junitxml=/tmp/baseline.xml -q` **inside that Docker container**.
   - Asserts `0` failures and `0` errors on the baseline suite (fails fast if baseline is broken!).
   - Extracts every **passed** (excluding skipped/xfailed) pytest node ID cleanly (via a small pytest collector script inside the container that prints exact node IDs of `outcome == "passed"` tests).
   - Writes the sorted, deterministic list to `baseline_pass_to_pass.json`.

### 4.3 `factory/ideator.py` — Diversity-Enforced Feature Ideator
1. **Subsystem Partitioning (Dynamic + Guardrailed)**:
   - Partitions `pallets/click` into **5 non-overlapping architectural subsystems** with disjoint primary owned modules so no two tasks touch the same core source file or functions:

   | Slot | Subsystem | Exclusive Target Module(s) | Example Public API Surface |
   |---|---|---|---|
   | **Task 01** | **Parameter & Option Parsing** | `src/click/parser.py` | `_OptionParser`, `ParsingState`, option/arg parsing mechanics exposed via Click commands/parsers |
   | **Task 02** | **Type System** | `src/click/types.py` | `ParamType`, `Choice`, `IntRange`, `FloatRange`, `DateTime`, `Path`, `Tuple`, `StringParamType` |
   | **Task 03** | **Help & Formatting** | `src/click/formatting.py` | `HelpFormatter`, `wrap_text`, `join_options`, definition lists, section/usage formatting |
   | **Task 04** | **Context, Command & Env Handling** | `src/click/core.py` | `Context`, `Command`, `Group`, `Parameter`, `Option`, `Argument` (envvar, defaults, lifecycle, invocation) |
   | **Task 05** | **Shell Completion / Testing Harness** | `src/click/shell_completion.py` (or `src/click/testing.py`) | `CompletionItem`, `ShellComplete`, `BashComplete`/`ZshComplete`/`FishComplete` (or `CliRunner`, `Result`) |

   *(Note: In Phase 1, we will inspect `pallets/click` at `cf19179` directly to confirm `parser.py` vs `termui.py` vs `testing.py` vs `shell_completion.py` module structures and adjust the partition map dynamically from `RepoMap` so all 5 slots map to rich, active public modules with zero file overlap!)*

2. **Structured Ideation Prompting**:
   - Feeds the LLM **only** the `RepoMap` summary of that subsystem's owned module(s) + public API + list of already-selected proposals (to reinforce cross-task semantic distinctness).
   - Requires structured JSON `FeatureProposal`:
     - `task_id`, `subsystem`, `title`, `summary`
     - `target_files`: must be a subset of the subsystem's exclusive allowed files!
     - `target_symbols`: list of existing classes/methods modified or new public classes/methods/kwargs added
     - `proposed_new_names`: explicit list of every new parameter/method/class/attribute name
     - `public_api_contract`: exact signatures, default values (preserving 100% backward compatibility!), return types, and error types
     - `edge_cases`: at least 5 concrete edge cases to test
     - `why_feature_not_bugfix`: explicit rationale confirming new functionality / behavioral enhancement

3. **Programmatic Upstream Novelty Gate** (No manual trust of LLM claims!):
   - **Check A — AST Symbol & Parameter Collision**:
     - For each `name` in `proposed_new_names`: verify it does not already exist on the target class, its base classes (MRO), or module namespace in `RepoMap`.
   - **Check B — Git History Search**:
     - Run `git -C <repo> log --all -S "<name>" --oneline -n 5` and `git -C <repo> log -n 200 --grep="<keyword>"` to detect features that already exist upstream or were previously implemented/reverted.
   - **Check C — Scope & Backward-Compatibility Gate**:
     - Reject bug-fix phrasing ("fix", "crash", "regression"), external network/credential dependencies, or breaking changes to existing defaults (which would immediately fail `pass_to_pass`).
   - **Check D — Cross-Task Disjointness Gate**:
     - Programmatically assert `set(p_i.target_files).isdisjoint(p_j.target_files)` and `set(p_i.target_symbols).isdisjoint(p_j.target_symbols)` across all 5 proposals.
   - Any failure rejects the proposal and re-ideates that specific slot (up to 4 attempts) with the exact rejection reason fed back to the LLM.

### 4.4 `factory/generator.py` — Spec, Test & Oracle Generator
Runs per proposal in three cleanly isolated stages:

1. **Stage A: Generate `instruction.md`**
   - Input: `FeatureProposal` + public class/method signatures & docstrings from `RepoMap` (NO private implementation bodies, NO line numbers).
   - Output: Clean, self-contained Markdown specification covering:
     - Feature overview & motivation
     - Exact public API signatures (imports, class/method names, parameter names, types, defaults)
     - Detailed behavioral rules & interaction with existing APIs
     - Explicit edge cases & boundary behavior
     - Exact error/exception types raised on invalid inputs
     - Concrete input/output examples
     - Backward-compatibility guarantee (existing defaults/behavior remain unchanged)

2. **Stage B: Generate `tests/test_feature.py`**
   - Input: **`instruction.md` ONLY** + Click's public testing conventions (`click.testing.CliRunner`, `pytest`).
   - Strict Rules:
     - 8 to 15 focused, independent `test_*` functions covering normal paths, edge cases, error paths, and combinations.
     - **Every** test function MUST exercise the new feature so that **100% of tests fail on unmodified `base_commit`** (prevents `NOP_LEAK`).
     - Zero external network calls, zero filesystem side-effects outside `tmp_path`, deterministic execution.
     - No assertions on undocumented exact error prose (assert exception class like `pytest.raises(click.BadParameter)` or documented behavior/codes/substrings explicitly stated in `instruction.md`).

3. **Stage C: Run `auditor.py` (Spec-to-Test & Leakage Audit)**
   - Runs **before** writing the oracle patch!
   - If any leakage or unjustified test assertion is found, automatically refines `instruction.md` or `test_feature.py` (up to 2 audit cycles) until 100% pass.

4. **Stage D: Generate Reference Implementation in Disposable Git Worktree**
   - Opens `DisposableWorktree(repo_path, base_commit)`.
   - Reads the exact target file(s) from the worktree (bounded to the subsystem's allowed files!).
   - LLM produces structured **Search-and-Replace Edit Operations** (`[{file, search, replace}]`) — NOT raw diffs!
   - Applies edits with strict uniqueness check (`content.count(search) == 1`). If a search block fails to match, provides surrounding line context and retries edit generation.
   - Runs **Fast Local Pre-Check** inside the worktree:
     1. `ast.parse` on all modified files and `test_feature.py` (syntax check).
     2. Verifies modified files are strictly within allowed subsystem scope (enforces zero file/symbol overlap!).
     3. Exports `solution/patch.diff` via `git diff --no-ext-diff HEAD`.
     4. Verifies `git apply --check` on a clean base commit.
     5. Runs `pytest --collect-only` on `test_feature.py` (with `--rootdir`) to programmatically harvest `fail_to_pass.json`.
     6. Optional fast local smoke test (`PYTHONPATH=<worktree>/src pytest test_feature.py`) to catch obvious implementation bugs in ~1 second before spinning up Harbor!

### 4.5 `factory/auditor.py` — Automated Auditors
Three independent programmatic + LLM gates:

1. **Instruction Leakage Audit**:
   - Regex checks rejecting line numbers (`line \d+`, `L\d+`), diff markers (`@@`, `patch.diff`), verifier/harness references (`test_feature.py`, `solve.sh`, `fail_to_pass`, `reward.txt`), and undocumented private symbols (`_[a-zA-Z0-9_]+` not in public API).
2. **Spec-to-Test Traceability Audit**:
   - Uses Python `ast` to parse `tests/test_feature.py` and list every `test_*` function and its assertion/raises lines.
   - Calls an independent LLM judge with ONLY `instruction.md` and `test_feature.py`.
   - Returns structured `SpecTestAuditReport`:
     - For every test function: `justified: bool`, `spec_quote: str`, `unjustified_details: list[str]`.
     - Programmatically verifies `spec_quote` actually exists (whitespace-normalized) inside `instruction.md`!
     - Computes `justification_rate = justified_tests / total_tests` (must be `100%`).
3. **Cross-Task AST Diff Overlap Audit**:
   - Parses all 5 finalized `solution/patch.diff` files + AST of modified files to extract exact modified `(file_path, qualname)` symbols per task.
   - Asserts **zero overlapping modified functions/methods/classes** (and targets **zero overlapping modified source files**) across all 5 tasks.
   - Emits the **Task Diversity Matrix** for `VALIDATION_REPORT.md`.

### 4.6 `factory/packager.py` — Harbor `0.25.x` Task Packager
Generates every file in `tasks/task_XX/` with LF line endings and executable permissions (`0o755`) on `solve.sh` and `test.sh`.

#### `task.toml` Blueprint *(exact field names verified against `harbor==0.25.x` in Phase 1)*
```toml
version = "1.0"

[metadata]
author_name = "Automated Coding Task Factory"
author_email = "factory@local"
difficulty = "medium"
category = "feature-development"
tags = ["python", "click", "{{ subsystem_slug }}"]

[verifier]
timeout_sec = 180.0

[agent]
timeout_sec = 600.0

[environment]
build_timeout_sec = 600.0
cpus = 2
memory = "4G"
storage = "10G"
```

#### `environment/Dockerfile` Blueprint *(identical across all 5 tasks for 100% layer cache hit)*
```dockerfile
FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    patch \
    less \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN git clone https://github.com/pallets/click.git /app \
    && git checkout cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    && pip install --no-cache-dir --upgrade pip pytest "flit_core>=3.11,<4" \
    && pip install --no-cache-dir --no-build-isolation --no-deps -e /app

CMD ["/bin/bash"]
```
*(Verified against `pallets/click` 8.5.1 `pyproject.toml`: Click uses `flit_core>=3.11,<4`, requires Python `>=3.10`, sets `filterwarnings = ["error"]`, and excludes stress tests via `addopts = "-m 'not stress'"`.)*

#### `solution/solve.sh` Blueprint
```bash
#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd /app

git apply --whitespace=nowarn "${SCRIPT_DIR}/patch.diff"
```

#### `tests/test.sh` Blueprint *(Zero-Crash / Never-Null Contract)*
```bash
#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p /logs/verifier

# Guarantee reward.txt exists even if Python crashes unexpectedly
echo "0.0" > /logs/verifier/reward.txt

python3 "${SCRIPT_DIR}/grade.py" \
  --test-dir "${SCRIPT_DIR}" \
  --repo-dir "/app" \
  --reward-file "/logs/verifier/reward.txt" \
  --details-file "/logs/verifier/details.json" \
  || true

exit 0
```

#### `tests/grade.py` Exact Reward Matrix Implementation
Pure Python stdlib + `pytest` (zero external dependencies):
1. Loads `fail_to_pass.json` (list of expected feature test node IDs) and `pass_to_pass.json` (list of baseline Click test node IDs).
2. Runs `pytest` on `test_feature.py` with `cwd=test_dir`, `--rootdir=test_dir`, and a tiny inline `pytest` plugin (or `pytest.main` with a custom `Collector/Report` plugin class in memory!) that records exact `{nodeid: outcome}` without any JUnit XML classname-mangling ambiguity!
   - **Why an in-memory `pytest` plugin inside `grade.py` is superior to JUnit XML**: JUnit XML rewrites parametrized node IDs and module prefixes differently from pytest node IDs. Calling `pytest.main([...], plugins=[OutcomeRecorder()])` captures the **exact** `report.nodeid` and `report.outcome` (`passed`/`failed`/`skipped`) for every single test cleanly and deterministically!
3. Runs `pytest.main(["/app/tests", "-q", "--tb=short", "--no-header"], plugins=[p2p_recorder])` with `cwd="/app"`.
4. Computes reward strictly per `plan.md` Section 3.4:
   - Check `pass_to_pass`: if **any** node ID in `pass_to_pass.json` did not have `outcome == "passed"` → `reward = 0.0` (regression!).
   - Otherwise, count `f2p_passed = sum(1 for nid in fail_to_pass if f2p_outcomes.get(nid) == "passed")`.
   - If `len(fail_to_pass) == 0` → `reward = 0.0`.
   - Else `reward = f2p_passed / len(fail_to_pass)` (formatted as `0.0` if 0, `1.0` if all pass, or `f"{reward:.6f}"` if fractional).
5. Writes `/logs/verifier/reward.txt` atomically and dumps full diagnostic breakdown (failing `f2p` IDs, failing `p2p` IDs, captured tracebacks) to `/logs/verifier/details.json`.
6. Wraps `main()` in `try/except Exception` so an unhandled exception logs traceback to `details.json`, writes `0.0` to `reward.txt`, and exits `0`.

### 4.7 `factory/verifier.py` — Harbor Runner & Failure-Classified Self-Healing Loop

Executes the exact required Harbor commands via `subprocess.run`:
```bash
harbor run -p <task_dir> -a nop    -k 1 -o <out_dir>/nop    --no-delete -y
harbor run -p <task_dir> -a oracle -k 1 -o <out_dir>/oracle --no-delete -y
```

#### Self-Healing State Machine (Max 3 Retries / Task)

```mermaid
stateDiagram-v2
    [*] --> RunNop
    RunNop --> EnvCrash: reward is null / harbor crash
    RunNop --> NopLeak: nop_reward > 0.0
    RunNop --> RunOracle: nop_reward == 0.0

    RunOracle --> EnvCrash: reward is null / harbor crash
    RunOracle --> RegressionBreak: oracle < 1.0 & p2p_failures > 0
    RunOracle --> OracleFail: oracle < 1.0 & p2p_failures == 0
    RunOracle --> Accepted: oracle_reward == 1.0

    NopLeak --> RepairTests: Tighten test_feature.py + re-audit
    RegressionBreak --> RepairPatch: Repair patch.diff in worktree using p2p tracebacks
    OracleFail --> RepairPatch: Repair patch.diff (or reconcile test vs spec)
    EnvCrash --> RepairEnv: Lint Dockerfile/solve.sh/test.sh + re-check git apply

    RepairTests --> CheckBudget
    RepairPatch --> CheckBudget
    RepairEnv --> CheckBudget

    CheckBudget --> RunNop: retries <= 3 (always re-verify BOTH nop & oracle)
    CheckBudget --> FailedTask: retries > 3 (optionally replace proposal from backup slot)
    Accepted --> [*]
```

**Failure Classification & Exact Repair Actions:**
- **`NOP_LEAK`** (`nop_reward > 0.0`):
  - Reads `details.json` from Harbor's `nop` verifier log to find which exact `test_*` functions passed on unmodified Click.
  - Feeds those passing tests + `instruction.md` to `generator.py` to strengthen assertions so every test requires the new feature.
  - Re-runs Spec-to-Test Audit, re-collects `fail_to_pass.json`, re-packages, and re-runs **both** `nop` and `oracle`.
- **`REGRESSION_BREAK`** (`oracle_reward == 0.0` and `p2p_failures > 0`):
  - Extracts failing `pass_to_pass` test names + tracebacks from `details.json`.
  - Feeds them + current `patch.diff` into the worktree patcher with explicit instruction to restore backward compatibility without breaking `instruction.md`.
  - Exports updated `patch.diff`, re-packages, and re-runs `oracle` (and `nop` if needed).
- **`ORACLE_FAIL`** (`oracle_reward < 1.0` and `p2p_failures == 0`):
  - Extracts failing `fail_to_pass` tracebacks from `details.json`.
  - First checks whether `patch.diff` violates `instruction.md` (90% of cases → repairs implementation in worktree). If the test contradicts `instruction.md`, repairs `test_feature.py` + re-runs Spec-to-Test Audit + re-verifies `nop = 0.0`.
- **`ENV_CRASH`** (`reward is None` or Harbor non-zero exit):
  - Inspects Harbor stdout/stderr, Docker build logs, and `solve.sh` / `test.sh` outputs.
  - Runs `bash -n`, LF normalization, `chmod +x`, `git apply --check`, and `task.toml` TOML validation, then re-packages and retries.
- **Exhausted Retry Fallback**: If a task still fails after 3 self-healing retries, log full telemetry and allow the orchestrator (configurable via `--allow-proposal-fallback`) to ideate a replacement feature for that same subsystem so a single tricky edge-case proposal doesn't abort the entire 5-task run!

### 4.8 `factory/mutator.py` — Automated Mutation Tester

Generates **3 deliberately broken, syntactically valid, behavioral variants** of `solution/patch.diff` per accepted task (15 mutants total across 5 tasks):

1. **Diff-Targeted AST Mutation Engine (Primary — Deterministic & Fast)**:
   - Applies `solution/patch.diff` in a disposable worktree and computes the exact set of added/modified line numbers per Python file.
   - Walks the AST of modified files and collects candidate mutation sites strictly on those diff-modified executable lines (skipping docstrings, comments, type annotations, and imports):
     - **M1 — Conditional / Guard Inversion**: `if cond:` → `if not (cond):`, or remove an error-checking `if ...: raise ...` guard (replace body with `pass`).
     - **M2 — Comparison / Boolean Operator Flip**: `==` ↔ `!=`, `<` ↔ `>=`, `>` ↔ `<=`, `in` ↔ `not in`, `is` ↔ `is not`, `and` ↔ `or`.
     - **M3 — Return / Value Corruption**: `return expr` → `return None` (or flip boolean literal `True` ↔ `False`, or perturb integer constant `n` → `n + 1`).
   - Selects **3 diverse mutation sites** (prioritizing distinct functions/branches and distinct operator categories).
   - Unparses / splices the mutated file, verifies `ast.parse` succeeds, exports mutant `patch.diff` via `git diff`, and verifies `git apply --check` succeeds.
2. **Semantic LLM Mutator (Fallback)**:
   - If a compact patch yields `< 3` distinct AST mutation sites, asks the LLM to produce a subtle behavioral bug on the diff hunks (e.g., skipping an edge case, wrong default, returning early), validated with `ast.parse` and `git apply --check`.
3. **Harbor Oracle Evaluation**:
   - Copies the accepted task into a temporary mutant task folder, replaces `solution/patch.diff` with `mutant_i.diff`, and runs `harbor run -p <mutant_task_dir> -a oracle -k 1 -o <mutant_log_dir> -y`.
   - Marks mutant **KILLED** if `reward is not None and reward < 1.0`, **SURVIVED** if `reward == 1.0`, **ERROR** if `reward is None`.
4. **Optional Test Hardening (If Kill Rate `< 90%`)**:
   - If a mutant survives (`reward == 1.0`), inspects the exact mutated line + `instruction.md` and generates a targeted spec-justified test case to kill the surviving mutant (then re-runs Spec-to-Test Audit, `nop`, `oracle`, and re-tests mutants).

### 4.9 `factory/reporter.py` — Validation Evidence Generator
Automatically builds `VALIDATION_REPORT.md` from verified run logs and `telemetry.json`:
1. **Run Metadata**: Timestamp, target repo, exact 40-char `base_commit`, Harbor version, LLM model(s), total runtime, manual fixes count (`0`).
2. **Core Verification Table**: `task_01`..`task_05` showing subsystem, feature title, `nop` reward (`0.0`), `oracle` reward (`1.0`), `f2p` count, `p2p` count, retry count, and links to exact raw Harbor logs.
3. **Task Diversity Matrix**: Subsystem, primary/modified files, modified AST symbols/functions, pairwise file overlap (`0`), pairwise symbol overlap (`0`).
4. **Spec-to-Test Audit Matrix**: Total assertions audited, justified %, leakage checks passed.
5. **Mutation Testing Report**: Per-mutant table (task, mutant ID, mutation operator, target line/symbol, Harbor `oracle` reward, status `KILLED`/`SURVIVED`) + aggregate **Mutation Kill Rate (%)**.
6. **Self-Healing Telemetry Log**: Every non-zero retry event with failure class (`NOP_LEAK` / `REGRESSION_BREAK` / `ORACLE_FAIL` / `ENV_CRASH`), root-cause summary, and automated recovery outcome.

---

## 5. Phased Execution Roadmap & Exit Gates

| Phase | Target Scope | Concrete Deliverables | Mandatory Exit Gate (Do Not Proceed Until Met) |
|---|---|---|---|
| **Phase 1: Foundation & Harbor Sandbox** | Setup `.venv`, install `harbor>=0.25,<0.26`, clone `pallets/click` @ `cf19179`, confirm exact `harbor run` CLI flags & `task.toml` schema, build `Dockerfile` + `solve.sh` + `test.sh` + `grade.py`. | Working 1-task sandbox prototype + verified base Docker image + `worktree.py` + `llm.py` + `models.py`. | Manual dummy task passes `harbor run -a nop` (`0.0`) AND `harbor run -a oracle` (`1.0`) with zero `null` rewards and verified log parsing. |
| **Phase 2: Analyzer & Diversity Ideator** | Build `analyzer.py` (AST indexer + Docker baseline `pass_to_pass` harvester) and `ideator.py` (5-subsystem partitioner + AST/git novelty gate). | `python -m factory analyze` & `ideator.py` producing 5 verified disjoint feature proposals + unit tests. | Baseline `pass_to_pass.json` harvested inside Docker with 0 failures; 5 novel proposals pass AST/git novelty & disjointness gates. |
| **Phase 3: Generator, Auditor & Self-Healing Verifier** | Build `generator.py`, `auditor.py` (Spec-to-Test + leakage), `packager.py`, and `verifier.py` (Harbor loop + 3-retry self-healing classifier). | End-to-end generation + verification for 1 task, then scaled to all 5 tasks. | All 5 generated tasks achieve `nop = 0.0`, `oracle = 1.0`, `100%` spec-to-test justification, `0` symbol overlap, and clean git status. |
| **Phase 4: Mutation Testing & Auto-Reporting** | Build `mutator.py` (3 AST/semantic mutants/task + Harbor oracle evaluation) and `reporter.py` (auto-generated `VALIDATION_REPORT.md`). | Full `python -m factory run` pipeline including mutation testing + report generation + unit test suite. | Overall **Mutation Kill Rate `>= 90%`** (target `100%`); `VALIDATION_REPORT.md` generated cleanly from real logs. |
| **Phase 5: Clean End-to-End Run, Docs & Demo** | Wipe outputs, execute a single clean `python -m factory run ...` from scratch with zero manual edits; write `README.md`, `.env.example`, `ARCHITECTURE.md`; record demo video. | Frozen `tasks/task_01..05`, `validation_logs/`, `VALIDATION_REPORT.md`, `ARCHITECTURE.md`, demo video. | Fresh single-command run passes **every** Acceptance Criterion in `plan.md` Section 5 with zero manual intervention. |

---

## 6. CLI Contract

```bash
# Primary single-command end-to-end execution (judge evaluation command)
python -m factory run \
  --repo /path/to/click \
  --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
  --num-tasks 5 \
  --output-dir tasks \
  --logs-dir validation_logs \
  --report-path VALIDATION_REPORT.md

# Granular utility subcommands (helpful for development & debugging)
python -m factory analyze --repo /path/to/click --base-commit cf19179e8e2fd54c601378cec9e0d21bb12b6fb1
python -m factory verify-task tasks/task_01 --logs-dir validation_logs/task_01
python -m factory mutate-task tasks/task_01 --logs-dir validation_logs/task_01/mutants
python -m factory report --tasks-dir tasks --logs-dir validation_logs --output VALIDATION_REPORT.md
```

Environment variables (`.env.example`):
```dotenv
# LLM provider: groq | gemini | openai | anthropic | openrouter
FACTORY_LLM_PROVIDER=groq
FACTORY_LLM_MODEL=openai/gpt-oss-120b
GROQ_API_KEY=
GEMINI_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
OPENROUTER_API_KEY=

# Token & rate-limit budgeting (safe defaults for Groq Free Tier 8k TPM / 200k TPD)
FACTORY_MAX_PROMPT_TOKENS=4200
FACTORY_TPM_LIMIT=7500
FACTORY_RPM_LIMIT=25
FACTORY_MAX_RETRIES=3
FACTORY_MUTANTS_PER_TASK=3
```

---

## 7. Open Decisions to Confirm Before Starting Phase 1

1. **Primary LLM Provider & Model**: Which API key / model will we run the factory with (e.g., Gemini, Anthropic Claude, OpenAI, or OpenRouter)? `factory/llm.py` will support multiple providers cleanly via env vars, so confirming the primary model ensures smooth Phase 1 testing.
2. **Dockerfile Repo Acquisition Mode**:
   - **Default (Recommended)**: `git clone https://github.com/pallets/click.git /app && git checkout cf19179...` inside `Dockerfile` — tiny task packages (~30KB each) and 100% Docker layer caching across all 5 tasks.
   - **Offline Fallback Option**: Bundle a minimal local git bundle inside `environment/` if the judge's Docker build environment has no outbound internet access. (We can optionally support `--offline-bundle` as a CLI flag!)
3. **Target Clone Location**: Should we keep the local read-only clone of `pallets/click` in a sibling directory (e.g., `/home/amarjit-singh/click` or `.cache/click` inside workspace, gitignored) so it never gets committed into the submission repo?
