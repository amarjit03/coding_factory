# Validation Evidence & Raw Harbor Logs (Deliverable #3)

This directory contains the complete, unedited execution logs produced by **Harbor `0.25.0`** inside Docker containers, backing every metric in [`../VALIDATION_REPORT.md`](../VALIDATION_REPORT.md).

## Directory Layout

```text
validation_logs/
├── factory_summary.json       # Full machine-readable telemetry (tokens, retries, audit, diversity, mutants)
└── task_01/ .. task_05/
    ├── telemetry.json         # Per-task structured execution, Spec-to-Test audit, and mutation record
    ├── nop/                   # Harbor baseline run (`-a nop`) -> verifier/reward.txt == 0.0
    ├── oracle/                # Harbor reference run (`-a oracle`) -> verifier/reward.txt == 1.0
    ├── attempt_*_nop/         # Preserved pre-fallback self-healing failure logs (`task_03`, `task_04`)
    └── mutants/
        └── task_0X_m1..m3/    # Surgical AST mutant diff (`mutant.diff`) + Harbor oracle run (`reward < 1.0`)
```

## Quick Judge Verification Commands

Inspect every raw `nop` and `oracle` reward written by Harbor on disk:

```bash
# All 5 baseline nop rewards (all 0.0)
head -n 1 validation_logs/task_*/nop/*/*/verifier/reward.txt

# All 5 oracle rewards (all 1.0)
head -n 1 validation_logs/task_*/oracle/*/*/verifier/reward.txt

# All 14 AST mutation oracle rewards (13/14 = 92.9% strictly < 1.0)
head -n 1 validation_logs/task_*/mutants/*/harbor_oracle/*/*/verifier/reward.txt
```

Or run the automated compliance verifier across all packages and logs in one command:

```bash
python -m factory audit --repo .cache/click
```
