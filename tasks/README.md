# Sample Outputs — 5 Verified Harbor `0.25.x` Task Packages (Deliverable #2)

All 5 task packages below were generated **autonomously** by BenchForge (`python -m factory run`) targeting **`pallets/click`** (`v8.5.1`, License: `BSD-3-Clause`, pinned base commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`) with **zero manual edits**, **zero file/AST symbol overlaps**, and verified **`nop = 0.0` / `oracle = 1.0`** in Docker via **Harbor `0.25.0`**.

## Inspectable Task Packages

| Package | Subsystem | Feature | Modified File & AST Symbols | `nop` | `oracle` | `f2p` / `p2p` | Mutants Killed |
|---|---|---|---|---|---|---|---|
| [`task_01/`](task_01/) | Type System (`ParamType`) | Add `RegexMatch` ParamType for strict input validation | `src/click/types.py` (`RegexMatch.__init__`, `RegexMatch.convert`) | `0.0` | `1.0` | `8` / `2434` | `3/3` |
| [`task_02/`](task_02/) | Help & Output Formatting | Add Dynamic Definition List Highlighting Support | `src/click/formatting.py` (`HelpFormatter.write_dl`) | `0.0` | `1.0` | `9` / `2434` | `2/2` |
| [`task_03/`](task_03/) | Terminal UI & Styling | Add `theme_style` / `secho_styled` centralized ANSI styling | `src/click/termui.py` (`theme_style`, `secho_styled`) | `0.0` | `1.0` | `9` / `2434` | `2/3` |
| [`task_04/`](task_04/) | Parameter & Command Decorators | Introduce `@pass_env_var` to inject environment variables | `src/click/decorators.py` (`pass_env_var`) | `0.0` | `1.0` | `8` / `2434` | `3/3` |
| [`task_05/`](task_05/) | CLI Testing Harness (`CliRunner`) | Add `Result.assert_output_contains` helper | `src/click/testing.py` (`Result.assert_output_contains`) | `0.0` | `1.0` | `11` / `2434` | `3/3` |

## Standard Harbor `0.25.x` Package Layout

Every `task_0X/` folder follows the strict Harbor `0.25.x` (`schema_version = "1.4"`) contract:

```text
task_0X/
├── task.toml                  # Harbor 0.25.x metadata: repository, release_tag, license, 40-char base_commit
├── instruction.md             # Sole requirement specification visible to evaluated coding agents (0 leaks)
├── environment/
│   └── Dockerfile             # Builds pallets/click @ cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 in python:3.12-slim
├── solution/
│   ├── patch.diff             # Reference oracle patch exported from disposable Git worktree
│   └── solve.sh               # Applies patch.diff cleanly inside /app
└── tests/
    ├── test_feature.py        # Focused, network-free pytest feature tests (100% Spec-to-Test audited)
    ├── fail_to_pass.json      # Exact pytest node IDs for new feature tests
    ├── pass_to_pass.json      # All 2,434 Docker-verified baseline click regression test node IDs
    ├── grade.py               # Subprocess-isolated reward grader (f2p & p2p run in separate processes)
    └── test.sh                # Harbor verifier entrypoint (always exits 0 after writing reward.txt)
```

## Re-Running Any Task Directly with Harbor CLI

```bash
# Baseline check (expected reward: 0.0)
harbor run -p tasks/task_01 -a nop -k 1 -o /tmp/check_task01_nop --no-delete -y

# Oracle check (expected reward: 1.0)
harbor run -p tasks/task_01 -a oracle -k 1 -o /tmp/check_task01_oracle --no-delete -y
```
