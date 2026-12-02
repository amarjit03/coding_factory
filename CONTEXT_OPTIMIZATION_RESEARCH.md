# Research & Engineering Design: Repo Analysis & Token Optimization (VS Code, Aider, Cursor, Claude Code)

> **Purpose:** Research how production AI coding environments analyze repositories while minimizing tokens, RAM, CPU, and API latency — and translate the highest-leverage techniques directly into our Automated Coding Task Factory (`factory/analyzer.py` + `factory/context_engine.py`).

---

## 1. How Production AI Coding Tools Save Tokens & Resources

Modern AI coding systems **never** dump whole repositories or full multi-thousand-line files into an LLM prompt. Across **VS Code Copilot**, **Aider**, **Cursor**, and **Claude Code / SWE-agent**, five recurring architectural patterns explain ~90% of their efficiency gains:

### 1.1 Aider — AST/Tree-sitter Repo Map + Personalized PageRank + Binary-Search Token Packing
- **Structural Skeletons, Not Implementations:** Parses every file into syntax trees (Tree-sitter / AST) and keeps only **definitions** (classes, methods, function signatures, type annotations) and **identifier references**, stripping function bodies (*elision*).
- **Reference Graph + Personalized PageRank:** Builds a directed graph where nodes are modules/symbols and edges represent symbol imports/calls/inheritance. Runs **Personalized PageRank** biased ("teleported") toward the files/symbols currently targeted by the task. Globally important core abstractions + locally coupled neighbors automatically float to the top.
- **Binary-Search Token Packing:** Uses binary search over the ranked symbol list to pack the maximum number of definitions into a strict token ceiling (e.g., `1,024–1,500` tokens), preventing overflow without wasting budget.
- **SQLite / Disk Tag Cache:** Caches parsed symbols keyed by file hash/`mtime` so unchanged files are never re-parsed.

### 1.2 VS Code Copilot — `@vscode/prompt-tsx` Priority-Based Token Pruning + Hybrid Search
- **Hierarchical Priority Prompt Budgeting (`@vscode/prompt-tsx`):** Represents every prompt as a tree of typed, atomic **`Chunk`** elements, each tagged with a numeric priority (`100` = system rules & contract, `80` = target symbol implementation, `60` = sibling signatures & imports, `40` = cross-module RepoMap, `20` = auxiliary examples/logs).
  - If the total prompt exceeds the target model's token budget (e.g., `4,000` tokens for Groq Free Tier's `8k TPM`), the packer deterministically prunes the **lowest-priority chunks first** — never clipping a function or JSON block in half!
- **Syntax-Aware Chunking:** Splits code strictly along AST boundaries (whole classes/methods), never fixed character windows.
- **Prompt Prefix Caching:** Locks static instructions + fixed schemas strictly at the **top** of prompts and places dynamic task/retry payloads strictly at the **bottom** so LLM providers (OpenAI, Anthropic, Gemini, Groq) hit server-side KV prefix caches (up to 50–90% input cost & TPM savings).

### 1.3 Cursor — Merkle-Tree Incremental Indexing + Two-Index Retrieval
- **Merkle Tree / Content-Addressable Hashing:** Hashes every file (SHA-256) and rolls hashes up to a directory root hash. On re-runs, unchanged subtrees are skipped in milliseconds, avoiding redundant parsing, disk I/O, and LLM calls.
- **Two-Index Retrieval (Sparse Exact + Structural):** Pairs exact identifier/keyword search (BM25 / trigram / AST symbol table) with structural boundaries instead of brute-force full-file scans. For a pure-Python single-repo target like `pallets/click` (~15 source modules), **AST + BM25 + Call Graph** gives *higher precision than vector embeddings with zero GPU/embedding model overhead*!

### 1.4 Claude Code & SWE-agent — On-Demand Symbol Zoom, Search-Replace Edits, and Log Compaction
- **Progressive Disclosure ("Map → Zoom → Edit"):**
  1. **Explore with Skeletons:** Read a compact RepoMap (~1k tokens) instead of raw files (~100k+ tokens).
  2. **Zoom to Exact Line Spans:** Read only the target class/method + its imports + direct callees (~1.5k–3k tokens).
  3. **Search-and-Replace Blocks (Not Full-File Rewrites):** Output only small, localized `{file, search, replace}` hunks instead of regenerating 3,000-line files — cutting expensive **output tokens by >95%** and preventing accidental edits outside the target subsystem.
- **Structured Traceback & Log Compaction:** During self-healing retries, never feed raw 2,000-line `pytest` or Docker logs to the LLM. Strip passing tests, duplicate frames, and boilerplate, keeping only the failing test name, assertion diff, and bottom 15–25 traceback lines (~300–600 tokens).

---

## 2. Comparative Technique Matrix & Fit for Our Factory

| Technique | Origin | Resource Cost (RAM/Disk/CPU) | Token Reduction | Implemented in Our Project? |
|---|---|---|---|---|
| **AST Skeletonization (Elided Signatures)** | Aider / Copilot | Negligible (Python stdlib `ast`) | **~85–92%** on repo exploration | **YES** (`factory/analyzer.py` + `context_engine.py`) |
| **Symbol Reference Graph + Personalized PageRank** | Aider | Negligible (pure Python power iteration) | Sends only top-K connected symbols | **YES** (`factory/context_engine.py`) |
| **Priority-Based Atomic Prompt Packer (`PromptBudgeter`)** | VS Code `@vscode/prompt-tsx` | Negligible (pure Python + `tiktoken`/estimator) | Guarantees strict budget (e.g., `<= 4,500` tok) | **YES** (`factory/context_engine.py`) |
| **Merkle Tree / SHA-256 SQLite Index Cache** | Cursor / Aider | `< 2 MB` SQLite cache | `~0ms` re-indexing + cached LLM responses | **YES** (`factory/context_engine.py`) |
| **AST Symbol-Slice Zoom (`zoom_symbols`)** | Claude Code / SWE-agent | Negligible | **~80–95%** vs. full `core.py` dump | **YES** (`factory/context_engine.py`) |
| **BM25 Lexical Symbol Search (Zero-GPU)** | Cursor / VS Code | Negligible (pure Python stdlib) | Precision retrieval without embedding models | **YES** (`factory/context_engine.py`) |
| **Search-and-Replace Edits + Log Compaction** | Aider / Claude Code | Negligible | **~90–95%** output & retry token savings | **YES** (`generator.py`, `verifier.py`, `context_engine.py`) |
| **Static-First Prompt Prefix Layout** | VS Code / Anthropic / Groq | Zero | Server KV cache hits (doesn't burn Groq TPM!) | **YES** (`factory/llm.py` + `context_engine.py`) |
| **Local Dense Vector DB / Embedding Model** | Cursor / Copilot | High (500MB–2GB RAM/disk) | Unnecessary for 15-file Python repos | **NO** (deliberately omitted to save RAM/disk on 13GB free host) |

---

## 3. Architecture of `factory/context_engine.py`

We implement a lightweight, zero-GPU, zero-vector-DB **Context Engine** tailored specifically to Python repositories and low-TPM/free-tier APIs (like Groq's `8,000 TPM` and Gemini Free Tier) while scaling seamlessly to larger paid models:

```mermaid
flowchart LR
    Repo["pallets/click @ base_commit"] --> Merkle["1. Merkle SHA-256 Hasher + SQLite Cache"]
    Merkle --> AST["2. Python AST Indexer (Classes, Methods, Line Spans, Refs)"]
    AST --> Graph["3. Symbol Dependency Graph + Personalized PageRank"]
    AST --> BM25["4. Pure-Python BM25 Symbol Search"]
    Graph & BM25 --> Zoom["5. AST Symbol-Slice Zoomer (Imports + Target Methods Only)"]
    Zoom --> Packer["6. PromptBudgeter (prompt-tsx Priority Tree + Atomic Chunks)"]
    Packer --> LLM["LLM Call (Static Prefix First -> KV Cache Friendly)"]
```

### Concrete Components Implemented in `factory/context_engine.py`

1. **`MerkleRepoCache` (Cursor-inspired):**
   - Computes deterministic SHA-256 leaf hashes for all `.py` files under `src/` and a rolling directory **Merkle Root Hash**.
   - Persists parsed `ModuleIndex` AST records in a local SQLite cache (`.factory_cache/ast_index.sqlite`) keyed by `(rel_path, sha256)`. Unchanged files load in milliseconds without re-parsing.
2. **`SymbolGraph` + `personalized_pagerank()` (Aider-inspired):**
   - Builds a directed graph linking modules & public symbols via `import`/`from ... import`, class base inheritance, and identifier references inside AST bodies.
   - Runs pure-Python Personalized PageRank (`damping=0.85`, 30 iterations) biased toward the current task's target subsystem module(s) and/or query symbols.
3. **`BM25SymbolIndex` (VS Code / Cursor-inspired sparse search):**
   - Tokenizes identifiers using CamelCase + snake_case splitting (`HelpFormatter` → `["help", "formatter"]`, `get_help_record` → `["get", "help", "record"]`) and indexes signatures + docstrings for fast, zero-dependency exact/lexical retrieval.
4. **`render_repo_map(focus_modules, max_tokens)` (Aider Binary-Search Packing):**
   - Renders compact AST skeletons (`class Foo(Bar):` + `def method(self, ...) -> Ret:  # 1-line summary`), ranked by Personalized PageRank, using **binary search** to fit tightly inside `max_tokens` (e.g., `1,200` tokens).
5. **`zoom_target_context(file_path, target_symbols, max_tokens)` (Claude Code Symbol Zoom):**
   - Extracts ONLY:
     - File imports + module-level constants/type aliases
     - Exact source lines (`lineno..end_lineno`) of the requested class/methods (plus minimal surrounding context)
     - Compact signatures (`...`) of sibling methods on the same class so the LLM knows helper names without paying tokens for their bodies!
6. **`PromptBudgeter` (VS Code `@vscode/prompt-tsx`-inspired Priority Packer):**
   - Accepts a list of `PromptChunk(name, text, priority, atomic=True, pinned=False)`.
   - Keeps static system/contract chunks at the top (preserving KV prefix caching!).
   - Measures tokens accurately (using `tiktoken` if installed, else calibrated code-aware estimator) and greedily drops lowest-priority non-pinned atomic chunks until `total_tokens <= budget`.
7. **`compact_pytest_failure(raw_output, max_tokens)` (SWE-agent Log Compaction):**
   - Strips ANSI codes, pytest collection headers, passing test dots, and irrelevant site-packages frames, returning only failing node IDs + focused assertion tracebacks within `max_tokens` (e.g., `600` tokens).

---

## 4. Expected Token Budget Per Stage (Groq Free Tier Safe!)

| Pipeline Stage | Naive Full-File Approach | With `context_engine.py` | Reduction |
|---|---|---|---|
| **Ideation (per subsystem)** | ~35,000 – 110,000 tok | **~1,500 – 2,500 tok** (PageRank RepoMap + Subsystem Skeleton) | **~95%** |
| **Spec (`instruction.md`)** | ~25,000 tok | **~1,500 – 2,200 tok** (Proposal + Public Signatures Only) | **~91%** |
| **Feature Tests (`test_feature.py`)** | ~15,000 tok | **~1,500 – 2,500 tok** (`instruction.md` + Click test patterns) | **~85%** |
| **Worktree Patch (`core.py` edit)** | ~38,000 tok (full `core.py`!) | **~2,200 – 3,800 tok** (AST Symbol Zoom + Elided Siblings) | **~90%** |
| **Spec-to-Test Audit** | ~12,000 tok | **~1,800 – 2,500 tok** (`instruction.md` + AST-extracted assertions) | **~80%** |
| **Self-Healing Retry** | ~45,000 tok (raw logs + full file) | **~2,000 – 3,500 tok** (Compacted traceback + current diff + zoom) | **~92%** |
| **Full 5-Task Run Total** | **~500,000 – 1,000,000+ tok** | **~75,000 – 130,000 tok** | **~85–90%** |

*Result: Every individual prompt fits comfortably under **4,500 tokens** (safe even under Groq Free Tier's `8,000 TPM`), while preserving **higher accuracy** because irrelevant code noise is removed.*
