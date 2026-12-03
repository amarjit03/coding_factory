# Codebase Context Storage & Retrieval Architecture — BenchForge

This document explains in detail **how BenchForge parses, stores, indexes, retrieves, slices, and caches codebase context** across `pallets/click` (`17` source files, `12,706` lines, `100,342` raw tokens) — using **zero GPUs, zero embedding models, and zero external vector databases**.

![BenchForge 3-Tier Codebase Context Storage & Retrieval Architecture](diagrams/05_context_storage_architecture.svg)

---

## 1. Why a 3-Tier AST + Graph + Lexical Store (Instead of Raw Files or Vector DBs)?

Dumping raw source files into LLM prompts (`100,342` tokens for `src/click/`, with `core.py` alone taking `31,779` tokens) causes three severe problems:
1. **Rate-limit & cost failure:** Free/budget tiers (e.g. `8,000–60,000 TPM`) reject or throttle huge prompts immediately.
2. **Degraded edit precision:** Irrelevant lines dilute attention and increase hallucinated search-replace anchors.
3. **Vector DB overhead & staleness:** Dense vector embeddings require GPU/API embedding calls, add hundreds of MB of dependencies, and still lose exact Python AST boundaries (`start_line..end_line`), inheritance chains, and exact parameter signatures.

BenchForge solves this with a **deterministic 3-tier storage architecture** implemented in [`factory/analyzer.py`](../factory/analyzer.py), [`factory/context_engine.py`](../factory/context_engine.py), and [`factory/models.py`](../factory/models.py):

- **Tier 1 (On Disk):** Content-addressed **SQLite Merkle AST cache** + JSON snapshots + SHA-256 LLM response cache.
- **Tier 2 (In Memory, ~1–2 MB RAM):** Typed **Pydantic AST tree**, **Weighted Symbol Dependency Graph (Personalized PageRank)**, and **Okapi BM25 lexical index**.
- **Tier 3 (On-Demand Prompt Assembly):** **Binary-search RepoMap**, **AST Symbol-Slice Zoom** from clean Git worktrees, **Priority PromptBudgeter**, and **pytest traceback compactor**.

---

## 2. Tier 1 — Persistent On-Disk Storage (`.factory_cache/` & `.factory_state/`)

All persistent cache artifacts live under `.factory_cache/` and `.factory_state/`. Both directories are **gitignored** so the repository stays clean and every cache automatically rebuilds on any fresh host or Docker runner.

| File Path | Typical Size | Storage Format | Primary Key / Cache Key | Purpose |
|---|---:|---|---|---|
| `.factory_cache/ast_index.sqlite` | `~360 KB` | SQLite (`ast_modules`) | `(rel_path, sha256)` | Content-addressed parsed AST metadata (`ModuleIndex` JSON) per Python file. |
| `.factory_state/repo_map.json` | `~675 KB` | JSON (`RepoMap`) | Merkle root (`sha256`) | Full aggregated repository snapshot used by CLI, ideator, auditor, and BenchForge Studio UI. |
| `.factory_cache/pass_to_pass_<commit>_<hash>.json` | `~196 KB` | JSON (`list[str]`) | `(base_commit[:12], dockerfile_sha[:16])` | Caches all `2,434` Docker-verified baseline Click `pytest` node IDs. |
| `.factory_cache/llm_cache.sqlite` | `~2.0 MB` | SQLite (`llm_cache`) | `SHA-256(provider, model, prompts, temp, salt)` | Caches LLM responses & token usage for fast retries and `--resume`. |

### 2.1 SQLite Merkle AST Cache (`MerkleASTCache`)

Defined in `factory/context_engine.py`:

```sql
CREATE TABLE IF NOT EXISTS ast_modules (
    rel_path TEXT NOT NULL,
    sha256   TEXT NOT NULL,
    payload  TEXT NOT NULL,
    PRIMARY KEY (rel_path, sha256)
);
```

**How Incremental Indexing & Merkle Fingerprinting Work:**
1. During `analyze_repository()`, BenchForge opens a read-only `DisposableWorktree` checked out at `base_commit` (`cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`).
2. For every `.py` file under `src/click/`, it computes `sha256 = hashlib.sha256(file_bytes).hexdigest()`.
3. It checks `MerkleASTCache.get(rel_path, sha256)`:
   - **Cache Hit:** Loads and validates the stored `ModuleIndex` JSON directly from SQLite without invoking Python's `ast.parse` (~60–100 ms across all 17 Click modules).
   - **Cache Miss:** Parses the AST, extracts classes, methods, exact signatures, parameter names, decorators, 1-line docstrings, line spans, imports, and referenced identifiers, then persists the result via `INSERT OR REPLACE`.
4. Finally, `compute_merkle_root(file_hashes)` builds a **bottom-up directory Merkle tree** (deepest directories first), hashing sorted `blob:<file_sha256>` leaves and `tree:<subdir_hash>` child directories into a single deterministic root fingerprint (e.g. `fc6593128691afe0...`). Any 1-byte change anywhere in the package changes the Merkle root deterministically.

### 2.2 What Is Stored Inside `RepoMap` / `ModuleIndex` (and What Is NOT)

Notice an intentional design choice: **BenchForge does NOT duplicate raw source code inside `ast_index.sqlite` or `repo_map.json`**. Instead, it stores compact structural metadata plus **exact line spans (`start_line..end_line`)**, and reads verbatim source lines on demand from the clean Git worktree only when zooming into a specific edit target.

```json
{
  "rel_path": "src/click/types.py",
  "module_name": "click.types",
  "sha256": "a91f...",
  "line_count": 1152,
  "raw_token_count": 11044,
  "exports": ["ParamType", "Choice", "IntRange", "..."],
  "imports": [
    { "module": "typing", "names": ["*"], "level": 0, "line": 4 }
  ],
  "classes": [
    {
      "name": "StringParamType",
      "qualname": "StringParamType",
      "bases": ["ParamType"],
      "docstring_summary": "The default string parameter type.",
      "start_line": 286,
      "end_line": 318,
      "is_public": true,
      "class_attributes": ["name"],
      "methods": [
        {
          "name": "convert",
          "qualname": "StringParamType.convert",
          "signature": "(self, value: t.Any, param: Parameter | None, ctx: Context | None) -> t.Any",
          "param_names": ["self", "value", "param", "ctx"],
          "start_line": 292,
          "end_line": 312,
          "is_public": true
        }
      ]
    }
  ],
  "functions": [],
  "referenced_names": ["ParamType", "BadParameter", "Context", "..."]
}
```

This metadata powers **four** distinct parts of the factory simultaneously:
- **Context compression** (`ContextEngine`),
- **Upstream novelty gating** (`ideator.py` checks proposed symbol/parameter names against every existing class, attribute, method, and `param_names` list),
- **Exact line-range zooming** (`zoom_target_context`), and
- **Cross-task AST overlap verification** (`auditor.py`).

---

## 3. Tier 2 — In-Memory Zero-GPU Retrieval Indexes (`ContextEngine`)

Once `RepoMap` is loaded, `ContextEngine` builds two pure-Python in-memory indexes in milliseconds (~1–2 MB RAM):

### 3.1 Weighted Symbol Dependency Graph + Personalized PageRank (`SymbolGraph`)

Inspired by **Aider's RepoMap**, `SymbolGraph` models the repository as a directed weighted graph where nodes are module paths (`src/click/*.py`) and edge weights encode architectural coupling:

| Dependency Relationship | Edge Direction | Weight Added |
|---|---|---:|
| **Class Inheritance** (`class Foo(Base)`) | `child_module -> base_module` | `+4.0` |
| **Explicit Module Import** (`import click.types` / `from .types import ...`) | `importer -> target_module` | `+3.0` |
| **Submodule Package Import** (`from . import types`) | `importer -> submodule` | `+2.5` |
| **Imported Symbol Reference** (`from .core import Context`) | `importer -> defining_module` | `+2.0` |
| **Body Identifier References** (`referenced_names` across AST) | `caller -> defining_module` | `+min(3.0, log1p(count)) / ambiguity` |

**Personalized PageRank (`personalized_pagerank`):**
- **Teleport vector:** When targeting a subsystem (`focus_modules`), **80% of teleportation mass** is placed on the focused file(s) and **20%** is distributed uniformly across the rest of the repository (preserving awareness of shared foundations like `core.py`, `types.py`, and `_compat.py`).
- **Convergence:** Runs **35 power iterations** with damping factor `d = 0.85` (handling dangling nodes cleanly) and normalizes ranks to sum to `1.0`.

### 3.2 Okapi BM25 Lexical Symbol Index (`BM25SymbolIndex`)

Inspired by **VS Code Copilot / Cursor sparse retrieval**, `BM25SymbolIndex` indexes every **class**, **method**, and **function** in `RepoMap` as a searchable document containing `module_name + symbol_name + bases/param_names + docstring_summary`:

- **Code-aware tokenizer (`split_code_tokens`):** Splits both `CamelCase` (`HelpFormatter` → `["help", "formatter"]`) and `snake_case` (`shell_complete` → `["shell", "complete"]`), discarding 1-character noise.
- **Scoring parameters:** Standard Okapi BM25 with `k1 = 1.5` and `b = 0.75`:
  $$\text{score}(q, d) = \sum_{t \in q} \ln\!\left(1 + \frac{N - \text{df}(t) + 0.5}{\text{df}(t) + 0.5}\right) \cdot \frac{\text{tf}(t,d)\,(k_1 + 1)}{\text{tf}(t,d) + k_1\left(1 - b + b\,\frac{|d|}{\text{avgdl}}\right)}$$

---

## 4. Tier 3 — On-Demand Slicing, Prompt Packing & Log Compaction

Context is never dumped wholesale into an LLM call. Instead, `ContextEngine` produces the **smallest exact slice** needed for each step:

### 4.1 Binary-Search Token-Budgeted RepoMap (`render_repo_map`)
1. Computes a combined relevance score for every public class and function:
   $$\text{entry\_score} = \text{PPR}(\text{module}) + \mathbb{1}_{\text{focus}} + 0.35\,\text{BM25}_{\text{mod}} + 0.50\,\text{BM25}_{\text{sym}}$$
2. Sorts all elided skeletons (`class Foo(Bar):` + `def method(self, ...): ... # 1-line doc`) from highest to lowest score.
3. Runs a **binary search** over the prefix count `[1 .. N]` using exact `tiktoken` (`cl100k_base`) token counting to select the richest map that fits strictly under `max_tokens` (typically `1,100–1,200` tokens — a **98.8–99.0% token reduction** vs. the full repository).

### 4.2 AST Symbol-Slice Zoom (`zoom_target_context`)
When generating or repairing a reference patch (`solution/patch.diff`), the LLM needs **verbatim source lines** (not elided skeletons) so search-and-replace anchors match byte-for-byte. `zoom_target_context`:
1. Reads the target file directly from the clean `DisposableWorktree`.
2. Extracts **top-of-file imports** (`ast.Import` / `ast.ImportFrom`).
3. Uses the stored `start_line..end_line` spans from `RepoMap` to include:
   - Full verbatim source of the targeted class (for classes `<= 220` lines) or targeted method(s), plus
   - Compact **elided signatures** (`def sibling(...): ...`) for untouched sibling methods so the LLM knows every available helper without paying token cost for unrelated bodies.
4. Packs the resulting chunks under `max_tokens` (typically `2,400` tokens).

### 4.3 Priority Atomic Prompt Packing (`PromptBudgeter`)
Inspired by **`@vscode/prompt-tsx`**, every prompt is assembled from typed `PromptChunk(name, content, priority, pinned, section, group)` units:
- **Static-First Prefix Ordering:** All `section="static"` chunks (system instructions, output schema contract) are placed strictly before `section="dynamic"` chunks — preserving identical prompt prefixes across calls to maximize provider **KV prefix cache hits**.
- **Deterministic Pruning:** Unpinned chunks (or named atomic `group`s pruned all-or-nothing) are dropped from lowest priority upward until `used_tokens <= max_tokens`.
- **Traceback Compaction (`compact_pytest_output`):** During Harbor self-healing retries, verbose `pytest` stdout/stderr is stripped down to failing test node IDs, error lines, and assertion diffs (>80% reduction).

---

## 5. Measured Benchmark Results on `pallets/click` (`v8.5.1`)

Measured live via `python -m factory benchmark-context --repo .cache/click` using `tiktoken:cl100k_base` on commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`:

- **Total Raw Package Size (`src/click/`):** `17` files · `12,706` lines · **`100,342` raw tokens**
- **Merkle Root:** `fc6593128691afe0a1c152557e83b8dbdd5ed4d7bbac8235b7b462fde36ea7fa`
- **SQLite Warm Reload Speed:** `~103 ms` (`17/17` cache hits, `0` AST re-parses)

### 5.1 RepoMap Compression (Budget: `1,200` tokens vs. `100,342` raw tokens)

| Target Subsystem | Rendered RepoMap Tokens | Token Savings vs. Full Repo | Top Personalized PageRank Modules |
|---|---:|---:|---|
| Parameter Parsing (`parser.py`) | `981` | **99.0%** | `_compat.py (0.19)`, `types.py (0.15)`, `parser.py (0.15)` |
| Type System (`types.py`) | `1,176` | **98.8%** | `types.py (0.32)`, `_compat.py (0.24)`, `utils.py (0.18)` |
| Help & Formatting (`formatting.py`) | `1,108` | **98.9%** | `_compat.py (0.24)`, `types.py (0.18)`, `formatting.py (0.13)` |
| Core / Context & Env (`core.py`) | `995` | **99.0%** | `_compat.py (0.20)`, `core.py (0.20)`, `types.py (0.17)` |
| Shell Completion (`shell_completion.py`) | `988` | **99.0%** | `_compat.py (0.18)`, `types.py (0.16)`, `core.py (0.15)` |

### 5.2 AST Symbol-Slice Zoom Compression (Budget: `2,400` tokens)

| Target File | Raw File Tokens | Zoomed Tokens | Token Savings |
|---|---:|---:|---:|
| `src/click/core.py` | `31,779` | `2,359` | **92.6%** |
| `src/click/types.py` | `11,044` | `1,613` | **85.4%** |
| `src/click/parser.py` | `4,371` | `970` | **77.8%** |
| `src/click/shell_completion.py` | `6,005` | `1,361` | **77.3%** |
| `src/click/formatting.py` | `2,304` | `2,087` | **9.4%** *(already compact)* |

---

## 6. How Each Pipeline Stage Uses Stored Context

| Pipeline Stage | Module | Stored Context Consumed |
|---|---|---|
| **1. Feature Ideation** | `factory/ideator.py` | PageRank `render_repo_map()` + existing module public API inventory from `RepoMap` (prevents duplicate features & stem/antonym collisions). |
| **2. Spec Generation** | `factory/generator.py` | Public-only `render_repo_map()` (never sees private code or line numbers, keeping `instruction.md` leak-free). |
| **3. Feature Test Generation** | `factory/generator.py` | `instruction.md` + Click `8.5.1` public method signatures from `RepoMap` (prevents method-arity mismatches). |
| **4. Oracle Patch Generation** | `factory/generator.py` | `zoom_target_context()` (verbatim target class/method + top imports) + file tail for `__APPEND__` helpers. |
| **5. Self-Healing Retries** | `factory/verifier.py` | `compact_pytest_output()` + `zoom_target_context()` packed via `PromptBudgeter`. |
| **6. Diversity & Mutation Audits** | `factory/auditor.py`, `factory/mutator.py` | AST node line ranges mapped against `solution/patch.diff` to guarantee `0` symbol overlap and surgical AST mutation sites. |

---

## 7. Inspecting & Benchmarking Context Storage Locally

Run these commands from the repository root to inspect the live storage and reproduce all benchmark numbers above:

```bash
# 1. Run live token compression & warm-cache benchmark
python -m factory benchmark-context --repo .cache/click

# 2. Re-run Merkle-cached AST analysis and inspect summary stats
python -m factory analyze --repo .cache/click

# 3. Inspect cached SQLite AST rows directly
python -c '
import sqlite3
con = sqlite3.connect(".factory_cache/ast_index.sqlite")
for path, sha, size in con.execute("SELECT rel_path, substr(sha256,1,12), length(payload) FROM ast_modules ORDER BY rel_path"):
    print(f"{path:<32} sha={sha}  json={size:>6} bytes")
'
```
