# Project Plan: Automated Coding Task Factory (Track 1)

**Client:** Innodata AI Hackathon Evaluation Committee  
**Project:** Automated Feature-Development Task Factory for Harbor (`0.25.x`)  
**Target Repository:** `pallets/click` (Release `8.5.1`, Base Commit: `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`)  
**Final Presentation:** December 20, 2026  

---

## 1. Executive Summary
We require an **end-to-end automated Coding Task Factory**—not hand-crafted tasks. Given a local clone of `pallets/click` checked out at a clean, passing commit, your application must autonomously analyze the repository, ideate **5 substantively different feature-development tasks**, generate complete Harbor-compatible task packages, and prove every task's validity inside isolated Docker containers.

**Core Mandate:** Pipeline reliability and repeatability take precedence over manual fixes. We will execute your pipeline in a standardized Docker environment to verify that it reproduces valid tasks end-to-end.

---

## 2. Scope & Constraints
* **In Scope:** New feature-development tasks or behavioral changes to existing public APIs.
* **Out of Scope:** Bug fixes, features that already exist upstream, tasks starting from a modified repository, security exploits, or tests requiring external network access/credentials.
* **Runtime Standards:**
  * Orchestrator: Python CLI (`python -m factory run ...`) with model API keys read strictly from environment variables.
  * Target Execution: Python + `pytest` inside Docker via **Harbor CLI (`0.25.x`)**.
  * Clean Git Isolation: All patch generation must run in disposable Git worktrees; the base clone must never be dirtied.

---

## 3. Functional Requirements (What You Must Build)

### 3.1 Repository Analyzer (`factory/analyzer.py`)
* Check out the exact 40-character `base_commit` and verify the baseline `pytest` suite passes.
* Parse `src/click/` via Python AST to extract a structured map of modules, classes, public methods, and docstrings.
* Harvest verified `pytest` node IDs to populate `tests/pass_to_pass.json`.

### 3.2 Diversity-Enforced Feature Ideator (`factory/ideator.py`)
* Generate **5 substantively distinct feature proposals**—simple rewording or parameter renaming will be rejected.
* **Subsystem Partitioning:** Assign each task to a distinct architectural subsystem (e.g., Parameter Parsing, Type System, Help/Formatting, Context/Env Handling, Shell Completion/Testing).
* **Upstream Novelty Gate:** Programmatically check proposed symbol/option names against the AST and git history to confirm the feature does not already exist.

### 3.3 Spec, Test & Oracle Generator (`factory/generator.py`)
* **`instruction.md`:** Write a self-contained, unambiguous feature specification (API signatures, edge cases, error behavior). This is the *only* file an evaluated AI agent will see—do not leak internal implementation hints or line numbers.
* **`tests/`:** Generate focused `pytest` feature tests (`test_feature.py`) plus `fail_to_pass.json` and `pass_to_pass.json`.
* **Spec-to-Test Audit:** Run an automated check verifying that every test assertion is explicitly justified by `instruction.md`.
* **`solution/`:** Generate a clean reference implementation inside a temporary Git worktree, export `solution/patch.diff`, and generate an executable `solution/solve.sh`.

### 3.4 Harbor Packager & Verifier (`factory/packager.py`, `factory/verifier.py`)
* Package each task into the strict Harbor `0.25.x` directory contract (`task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/`, `tests/`).
* Implement `tests/test.sh` to enforce the exact reward matrix:
  * Any `pass_to_pass` failure → reward `0.0`.
  * All `fail_to_pass` pass (and no regressions) → reward `1.0`.
  * Partial `fail_to_pass` pass → fractional share of passing feature tests.
  * Always exit `0` after writing `/logs/verifier/reward.txt` (no `null` crashes).
* **Failure-Classified Self-Healing Loop (Max 3 retries/task):**
  * `NOP_LEAK` (`nop > 0.0`) → tighten `test_feature.py`.
  * `REGRESSION_BREAK` / `ORACLE_FAIL` (`oracle < 1.0`) → repair `solution/patch.diff` using `pytest` tracebacks.
  * `ENV_CRASH` (`reward == null`) → lint and rebuild `Dockerfile` / `test.sh`.

### 3.5 Automated Mutation Tester (`factory/mutator.py`)
* For every accepted task, automatically generate **2–3 deliberately broken variants** of `solution/patch.diff` (e.g., flipping a conditional, removing an edge-case check, or returning early).
* Re-run Harbor `oracle` on each mutant and verify the reward drops strictly below `1.0`.

---

## 4. Expected Deliverables
Your final submission must contain the following five components:

1. **Runnable Source Code:** Clean, documented repository with `README.md`, setup instructions, `.env.example`, and a single-command CLI entry point.
2. **5 Sample Task Packages:** Complete, inspectable Harbor task folders (`tasks/task_01` through `tasks/task_05`) pinned to `base_commit` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).
3. **Validation Evidence (`VALIDATION_REPORT.md` + Raw Logs):**
   * Exact `harbor run` logs for `nop` and `oracle` passes across all 5 tasks.
   * Task Diversity Matrix (showing zero file/symbol overlap across tasks).
   * Mutation testing logs and overall **Mutation Kill Rate**.
   * Telemetry on auto-healed failures, retry counts, and any manual fixes.
4. **Technical Explanation (`ARCHITECTURE.md`):** Design decisions, core assumptions, declared models/tools used, and task variation strategy.
5. **Walkthrough Demo Video:** End-to-end screen recording showing the CLI running from a clean repo to Harbor-verified task packages.

---

## 5. Acceptance Criteria (Definition of Done)
The project will be accepted only when all of the following pass:

| Criterion | Target Standard |
|---|---|
| **Baseline (`nop`) Check** | `harbor run -p <task_dir> -a nop -k 1 -o <out> --no-delete -y` returns **`reward = 0.0`** on all 5 tasks. |
| **Oracle (`oracle`) Check** | `harbor run -p <task_dir> -a oracle -k 1 -o <out> --no-delete -y` returns **`reward = 1.0`** on all 5 tasks. |
| **Environment Stability** | Zero `null` rewards or unhandled Docker/Harbor crashes. |
| **Mutation Kill Rate** | **≥ 90%** of generated mutants score `< 1.0` under `oracle`. |
| **Task Diversity** | 5 distinct subsystems targeted with zero overlapping core function edits. |
| **Repeatability** | A fresh run of the CLI in a clean Docker host reproduces valid tasks without manual code editing. |

---

## 6. Recommended Execution Milestones
* **Phase 1 — Foundation & Harbor Sandbox:** Lock `pallets/click` at `8.5.1` (`cf19179`), verify `Dockerfile` + `test.sh` + `task.toml` manually with 1 dummy task passing `nop=0.0` and `oracle=1.0`.
* **Phase 2 — Analyzer & Ideator:** Build AST indexer, `pass_to_pass` collector, and 5-subsystem diversity ideator with novelty check.
* **Phase 3 — Generator & Self-Healing Loop:** Implement `instruction.md`, test, and worktree patch generation wired into the automated Harbor retry loop.
* **Phase 4 — Mutation Testing & Reporting:** Add `mutator.py`, Spec-to-Test Auditor, and auto-generated `VALIDATION_REPORT.md`.
* **Phase 5 — Final Run & Packaging:** Execute a clean end-to-end run, freeze the 5 output packages, write `ARCHITECTURE.md`, and record the demo video.