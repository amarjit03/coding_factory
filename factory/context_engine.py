"""Token-efficient repository context engine inspired by VS Code Copilot, Aider, Cursor, and Claude Code.

Implements six zero-GPU, low-RAM optimization layers:
1. Merkle SHA-256 + SQLite incremental AST cache (Cursor / Aider)
2. Symbol dependency graph + Personalized PageRank (Aider)
3. Zero-GPU Okapi BM25 lexical symbol search with identifier splitting (VS Code / Cursor)
4. Binary-search token-budgeted AST skeleton RepoMap (Aider)
5. AST Symbol-Slice Zoom: imports + exact target lines + elided sibling methods (Claude Code)
6. Priority-based atomic prompt packing + static-first KV prefix layout (@vscode/prompt-tsx)
7. Pytest traceback & log compaction for low-token self-healing retries (SWE-agent)
"""

from __future__ import annotations

import ast
import hashlib
import math
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

from factory.models import (
    ClassDef,
    ContextSlice,
    FunctionDef,
    ModuleIndex,
    PackedPrompt,
    PromptChunk,
    RepoMap,
)

# ---------------------------------------------------------------------------
# 1. Token Counter (tiktoken with calibrated offline fallback)
# ---------------------------------------------------------------------------

_FALLBACK_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\sA-Za-z0-9_]|\n")


class TokenCounter:
    """Fast token estimator using tiktoken (cl100k_base) with safe offline fallback."""

    def __init__(self, encoding_name: str = "cl100k_base") -> None:
        self._encoding = None
        self.backend = "fallback"
        try:
            import tiktoken  # type: ignore

            self._encoding = tiktoken.get_encoding(encoding_name)
            self.backend = f"tiktoken:{encoding_name}"
        except Exception:
            self._encoding = None

    def count(self, text: str) -> int:
        if not text:
            return 0
        if self._encoding is not None:
            return len(self._encoding.encode(text, disallowed_special=()))
        # Calibrated fallback (~within 5-10% of cl100k_base on Python code)
        tokens = _FALLBACK_TOKEN_RE.findall(text)
        return max(1, int(len(tokens) * 0.85))


# ---------------------------------------------------------------------------
# 2. Merkle Tree Hasher & SQLite AST Cache (Cursor / Aider inspired)
# ---------------------------------------------------------------------------


def compute_merkle_root(file_hashes: dict[str, str]) -> str:
    """Compute a deterministic Merkle-tree root hash over sorted (rel_path, sha256) leaves."""
    if not file_hashes:
        return hashlib.sha256(b"").hexdigest()

    # Group leaves by parent directory recursively up to root
    dir_entries: dict[str, list[tuple[str, str]]] = defaultdict(list)
    all_dirs: set[str] = {""}
    for rel_path, digest in sorted(file_hashes.items()):
        p = Path(rel_path)
        parent = "" if str(p.parent) == "." else p.parent.as_posix()
        dir_entries[parent].append((p.name, f"blob:{digest}"))
        cur = parent
        while True:
            all_dirs.add(cur)
            if not cur:
                break
            cur_parent = Path(cur).parent.as_posix()
            cur = "" if cur_parent == "." else cur_parent

    # Process directories deepest-first
    sorted_dirs = sorted(all_dirs, key=lambda d: (d.count("/") + (1 if d else 0)), reverse=True)
    dir_hashes: dict[str, str] = {}
    for d in sorted_dirs:
        entries = list(dir_entries.get(d, []))
        # Attach direct child directory hashes
        for child_dir, child_hash in dir_hashes.items():
            if not child_dir:
                continue
            parent = Path(child_dir).parent.as_posix()
            parent = "" if parent == "." else parent
            if parent == d:
                entries.append((Path(child_dir).name, f"tree:{child_hash}"))
        entries.sort(key=lambda item: item[0])
        h = hashlib.sha256()
        for name, tagged in entries:
            h.update(f"{name}\0{tagged}\n".encode("utf-8"))
        dir_hashes[d] = h.hexdigest()

    return dir_hashes[""]


class MerkleASTCache:
    """SQLite content-addressable cache mapping (rel_path, sha256) -> ModuleIndex JSON."""

    def __init__(self, cache_path: Path | str) -> None:
        self.cache_path = Path(cache_path)
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.cache_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ast_modules (
                    rel_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (rel_path, sha256)
                )
                """
            )
            conn.commit()

    def get(self, rel_path: str, sha256: str) -> ModuleIndex | None:
        with sqlite3.connect(self.cache_path) as conn:
            row = conn.execute(
                "SELECT payload FROM ast_modules WHERE rel_path = ? AND sha256 = ?",
                (rel_path, sha256),
            ).fetchone()
        if row is None:
            return None
        try:
            return ModuleIndex.model_validate_json(row[0])
        except Exception:
            return None

    def put(self, module_index: ModuleIndex) -> None:
        payload = module_index.model_dump_json()
        with sqlite3.connect(self.cache_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO ast_modules (rel_path, sha256, payload)
                VALUES (?, ?, ?)
                """,
                (module_index.rel_path, module_index.sha256, payload),
            )
            conn.commit()


# ---------------------------------------------------------------------------
# 3. Symbol Dependency Graph + Personalized PageRank (Aider inspired)
# ---------------------------------------------------------------------------


class SymbolGraph:
    """Directed weighted module dependency graph with Personalized PageRank scoring."""

    def __init__(self, repo_map: RepoMap) -> None:
        self.repo_map = repo_map
        self.nodes: list[str] = [m.rel_path for m in repo_map.modules]
        self.edges: dict[str, dict[str, float]] = {n: defaultdict(float) for n in self.nodes}
        self._build_graph()

    def _build_graph(self) -> None:
        # Map symbol names and module names -> defining rel_path(s)
        mod_name_to_path: dict[str, str] = {}
        symbol_to_paths: dict[str, set[str]] = defaultdict(set)

        for mod in self.repo_map.modules:
            mod_name_to_path[mod.module_name] = mod.rel_path
            short_name = mod.module_name.rsplit(".", 1)[-1]
            mod_name_to_path.setdefault(short_name, mod.rel_path)

            for cls in mod.classes:
                symbol_to_paths[cls.name].add(mod.rel_path)
            for fn in mod.functions:
                symbol_to_paths[fn.name].add(mod.rel_path)

        for mod in self.repo_map.modules:
            src = mod.rel_path
            pkg_parts = mod.module_name.split(".")
            parent_pkg = ".".join(pkg_parts[:-1]) if len(pkg_parts) > 1 else mod.module_name

            # 1) Explicit imports (strong architectural signal: weight 3.0)
            for imp in mod.imports:
                target_mod = imp.module
                if imp.level > 0:
                    base_parts = pkg_parts[:-imp.level] if imp.level < len(pkg_parts) else pkg_parts[:1]
                    target_mod = ".".join([*base_parts, imp.module]) if imp.module else ".".join(base_parts)
                dst = mod_name_to_path.get(target_mod) or mod_name_to_path.get(target_mod.rsplit(".", 1)[-1])
                if dst and dst != src:
                    self.edges[src][dst] += 3.0
                for imported_name in imp.names:
                    for candidate in symbol_to_paths.get(imported_name, ()):
                        if candidate != src:
                            self.edges[src][candidate] += 2.0
                    # Handle `from . import types` where `types` is a submodule
                    sub_candidate = mod_name_to_path.get(f"{parent_pkg}.{imported_name}")
                    if sub_candidate and sub_candidate != src:
                        self.edges[src][sub_candidate] += 2.5

            # 2) Class inheritance (weight 4.0)
            for cls in mod.classes:
                for base in cls.bases:
                    base_leaf = base.split(".")[-1].split("[")[0].strip()
                    for candidate in symbol_to_paths.get(base_leaf, ()):
                        if candidate != src:
                            self.edges[src][candidate] += 4.0

            # 3) Body identifier references (weight scaled inversely by ambiguity)
            ref_counts = Counter(mod.referenced_names)
            for ref_name, count in ref_counts.items():
                targets = symbol_to_paths.get(ref_name)
                if not targets:
                    continue
                # Downweight very common / ambiguous names
                weight = min(3.0, math.log1p(count)) / len(targets)
                for dst in targets:
                    if dst != src:
                        self.edges[src][dst] += weight

    def personalized_pagerank(
        self,
        focus_modules: Iterable[str] = (),
        damping: float = 0.85,
        iterations: int = 35,
    ) -> dict[str, float]:
        """Compute Personalized PageRank biased toward focus_modules."""
        n = len(self.nodes)
        if n == 0:
            return {}

        focus_set = {m for m in focus_modules if m in self.edges}
        teleport: dict[str, float] = {}
        if focus_set:
            # 80% teleport mass on focused modules, 20% distributed across repo
            focus_share = 0.80 / len(focus_set)
            bg_share = 0.20 / n
            for node in self.nodes:
                teleport[node] = bg_share + (focus_share if node in focus_set else 0.0)
        else:
            for node in self.nodes:
                teleport[node] = 1.0 / n

        ranks = dict(teleport)

        # Precompute outgoing weight totals
        out_totals: dict[str, float] = {
            node: sum(weights.values()) for node, weights in self.edges.items()
        }

        for _ in range(iterations):
            new_ranks = {node: (1.0 - damping) * teleport[node] for node in self.nodes}
            dangling_mass = 0.0
            for src in self.nodes:
                total_w = out_totals[src]
                if total_w <= 0.0:
                    dangling_mass += ranks[src]
                    continue
                src_rank = ranks[src]
                for dst, w in self.edges[src].items():
                    new_ranks[dst] += damping * src_rank * (w / total_w)

            if dangling_mass > 0.0:
                for node in self.nodes:
                    new_ranks[node] += damping * dangling_mass * teleport[node]

            ranks = new_ranks

        # Normalize to [0, 1] sum=1.0
        total = sum(ranks.values()) or 1.0
        return {k: v / total for k, v in ranks.items()}


# ---------------------------------------------------------------------------
# 4. Zero-GPU BM25 Lexical Symbol Index (VS Code / Cursor sparse retrieval)
# ---------------------------------------------------------------------------

_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\b)|\d+")


def split_code_tokens(text: str) -> list[str]:
    """Split CamelCase, snake_case, and prose into lowercase searchable terms."""
    tokens: list[str] = []
    for raw in re.findall(r"[A-Za-z0-9_]+", text):
        for part in raw.split("_"):
            if not part:
                continue
            subparts = _CAMEL_RE.findall(part)
            if subparts:
                tokens.extend(s.lower() for s in subparts if len(s) >= 2)
            elif len(part) >= 2:
                tokens.append(part.lower())
    return tokens


class BM25SymbolIndex:
    """In-memory Okapi BM25 search over every class, method, and function in RepoMap."""

    def __init__(self, repo_map: RepoMap, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.docs: list[tuple[str, str, Counter[str], int]] = []  # (rel_path, qualname, tf, len)
        self.df: Counter[str] = Counter()
        self.avg_dl: float = 1.0
        self._index(repo_map)

    def _index(self, repo_map: RepoMap) -> None:
        total_len = 0
        for mod in repo_map.modules:
            for cls in mod.classes:
                text = f"{mod.module_name} {cls.name} {' '.join(cls.bases)} {cls.docstring_summary}"
                toks = split_code_tokens(text)
                self._add_doc(mod.rel_path, cls.qualname, toks)
                total_len += len(toks)
                for m in cls.methods:
                    mtext = (
                        f"{mod.module_name} {cls.name} {m.name} "
                        f"{' '.join(m.param_names)} {m.docstring_summary}"
                    )
                    mtoks = split_code_tokens(mtext)
                    self._add_doc(mod.rel_path, m.qualname, mtoks)
                    total_len += len(mtoks)
            for fn in mod.functions:
                ftext = (
                    f"{mod.module_name} {fn.name} "
                    f"{' '.join(fn.param_names)} {fn.docstring_summary}"
                )
                ftoks = split_code_tokens(ftext)
                self._add_doc(mod.rel_path, fn.qualname, ftoks)
                total_len += len(ftoks)

        if self.docs:
            self.avg_dl = max(1.0, total_len / len(self.docs))

    def _add_doc(self, rel_path: str, qualname: str, tokens: list[str]) -> None:
        tf = Counter(tokens)
        self.docs.append((rel_path, qualname, tf, len(tokens)))
        for term in tf:
            self.df[term] += 1

    def search(self, query: str, top_k: int = 10) -> list[tuple[str, str, float]]:
        """Return top_k (rel_path, qualname, bm25_score) matches for query."""
        q_terms = split_code_tokens(query)
        if not q_terms or not self.docs:
            return []
        n_docs = len(self.docs)
        scores: list[tuple[str, str, float]] = []
        for rel_path, qualname, tf, dl in self.docs:
            score = 0.0
            for term in q_terms:
                freq = tf.get(term, 0)
                if freq == 0:
                    continue
                df = self.df[term]
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1.0 - self.b + self.b * (dl / self.avg_dl))
                score += idf * (freq * (self.k1 + 1.0)) / denom
            if score > 0.0:
                scores.append((rel_path, qualname, score))
        scores.sort(key=lambda x: x[2], reverse=True)
        return scores[:top_k]


# ---------------------------------------------------------------------------
# 5. Priority-Based Atomic Prompt Budgeter (@vscode/prompt-tsx inspired)
# ---------------------------------------------------------------------------


class PromptBudgeter:
    """Packs PromptChunks under max_tokens using priority pruning + static-first KV prefix order."""

    def __init__(self, token_counter: TokenCounter | None = None) -> None:
        self.counter = token_counter or TokenCounter()

    def pack(self, chunks: list[PromptChunk], max_tokens: int) -> PackedPrompt:
        if max_tokens <= 0:
            raise ValueError("max_tokens must be positive")

        # Keep original insertion order within static vs dynamic sections for deterministic prefix
        indexed = list(enumerate(chunks))
        active_indices: set[int] = {i for i, _ in indexed}

        def render_indices(indices: set[int]) -> tuple[str, str, str]:
            static_parts = [
                c.content.strip()
                for i, c in indexed
                if i in indices and c.section == "static" and c.content.strip()
            ]
            dynamic_parts = [
                c.content.strip()
                for i, c in indexed
                if i in indices and c.section == "dynamic" and c.content.strip()
            ]
            static_text = "\n\n".join(static_parts)
            dynamic_text = "\n\n".join(dynamic_parts)
            if static_text and dynamic_text:
                full = f"{static_text}\n\n{dynamic_text}"
            else:
                full = static_text or dynamic_text
            return static_text, dynamic_text, full

        # Group droppable units (single ungrouped chunks or atomic named groups)
        units: list[tuple[int, int, list[int]]] = []  # (min_priority, last_idx, [indices])
        grouped: dict[str, list[int]] = defaultdict(list)
        for i, chunk in indexed:
            if chunk.pinned:
                continue
            if chunk.group is not None:
                grouped[chunk.group].append(i)
            else:
                units.append((chunk.priority, i, [i]))

        for _, member_indices in grouped.items():
            # If any member in the atomic group is pinned, skip pruning the group
            if any(chunks[idx].pinned for idx in member_indices):
                continue
            min_prio = min(chunks[idx].priority for idx in member_indices)
            units.append((min_prio, max(member_indices), member_indices))

        # Prune lowest-priority units first (tie-break: drop later-added units first)
        units.sort(key=lambda u: (u[0], -u[1]))

        pruned: list[str] = []
        static_text, dynamic_text, full_text = render_indices(active_indices)
        used_tokens = self.counter.count(full_text)

        for _, _, member_indices in units:
            if used_tokens <= max_tokens:
                break
            for idx in member_indices:
                if idx in active_indices:
                    active_indices.remove(idx)
                    pruned.append(chunks[idx].name)
            static_text, dynamic_text, full_text = render_indices(active_indices)
            used_tokens = self.counter.count(full_text)

        included = [chunks[i].name for i, _ in indexed if i in active_indices]
        return PackedPrompt(
            static_prefix=static_text,
            dynamic_payload=dynamic_text,
            full_text=full_text,
            budget_tokens=max_tokens,
            used_tokens=used_tokens,
            static_tokens=self.counter.count(static_text),
            dynamic_tokens=self.counter.count(dynamic_text),
            included_chunks=included,
            pruned_chunks=pruned,
        )


# ---------------------------------------------------------------------------
# 6. Unified ContextEngine (RepoMap + AST Symbol-Slice Zoom + Log Compaction)
# ---------------------------------------------------------------------------


def _format_function_skeleton(fn: FunctionDef, indent: str = "") -> str:
    doc = f"  # {fn.docstring_summary}" if fn.docstring_summary else ""
    prefix = "async def " if fn.is_async else "def "
    return f"{indent}{prefix}{fn.name}{fn.signature}: ...{doc}"


class ContextEngine:
    """High-level repository context builder combining PageRank, BM25, AST Zoom, and PromptBudgeter."""

    def __init__(
        self,
        repo_map: RepoMap,
        token_counter: TokenCounter | None = None,
    ) -> None:
        self.repo_map = repo_map
        self.counter = token_counter or TokenCounter()
        self.graph = SymbolGraph(repo_map)
        self.bm25 = BM25SymbolIndex(repo_map)
        self.budgeter = PromptBudgeter(self.counter)

    def render_repo_map(
        self,
        focus_modules: Iterable[str] = (),
        query: str | None = None,
        max_tokens: int = 1200,
        include_private: bool = False,
    ) -> str:
        """Render a PageRank-ranked, binary-search packed AST skeleton within max_tokens."""
        focus_list = list(focus_modules)
        ppr = self.graph.personalized_pagerank(focus_modules=focus_list)

        # Optional BM25 symbol boost when a task query is supplied
        bm25_symbol_boost: dict[tuple[str, str], float] = {}
        bm25_mod_boost: dict[str, float] = defaultdict(float)
        if query:
            hits = self.bm25.search(query, top_k=25)
            max_hit = hits[0][2] if hits else 1.0
            for rel_path, qualname, score in hits:
                norm = score / max_hit
                bm25_symbol_boost[(rel_path, qualname)] = norm
                bm25_mod_boost[rel_path] = max(bm25_mod_boost[rel_path], norm)

        # Build ranked list of (score, rel_path, symbol_entry_text)
        # Each entry is compact so binary search selects the richest prefix within max_tokens.
        ranked_entries: list[tuple[float, str, str]] = []
        focus_set = set(focus_list)
        for mod in self.repo_map.modules:
            mod_score = ppr.get(mod.rel_path, 0.0)
            if mod.rel_path in focus_set:
                mod_score += 1.0
            mod_score += 0.35 * bm25_mod_boost.get(mod.rel_path, 0.0)

            for cls in mod.classes:
                if not include_private and not cls.is_public and mod.rel_path not in focus_set:
                    continue
                bases_str = f"({', '.join(cls.bases)})" if cls.bases else ""
                doc = f"  # {cls.docstring_summary}" if cls.docstring_summary else ""
                lines = [f"class {cls.name}{bases_str}:{doc}"]
                for m in cls.methods:
                    if not include_private and not m.is_public and m.name != "__init__":
                        continue
                    lines.append(_format_function_skeleton(m, indent="    "))
                sym_boost = bm25_symbol_boost.get((mod.rel_path, cls.qualname), 0.0)
                ranked_entries.append((mod_score + 0.5 * sym_boost + 0.05, mod.rel_path, "\n".join(lines)))

            for fn in mod.functions:
                if not include_private and not fn.is_public and mod.rel_path not in focus_set:
                    continue
                sym_boost = bm25_symbol_boost.get((mod.rel_path, fn.qualname), 0.0)
                ranked_entries.append(
                    (mod_score + 0.5 * sym_boost, mod.rel_path, _format_function_skeleton(fn))
                )

        ranked_entries.sort(key=lambda item: item[0], reverse=True)
        if not ranked_entries:
            return ""

        def format_prefix(count: int) -> str:
            grouped: dict[str, list[str]] = defaultdict(list)
            order: list[str] = []
            for _, rel_path, text in ranked_entries[:count]:
                if rel_path not in grouped:
                    order.append(rel_path)
                grouped[rel_path].append(text)
            blocks: list[str] = []
            for rel_path in order:
                blocks.append(f"# {rel_path}\n" + "\n".join(grouped[rel_path]))
            return "\n\n".join(blocks)

        # Aider-style binary search over entry count to tightly fit max_tokens
        lo, hi = 1, len(ranked_entries)
        best_text = ""
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = format_prefix(mid)
            toks = self.counter.count(candidate)
            if toks <= max_tokens:
                best_text = candidate
                lo = mid + 1
            else:
                hi = mid - 1

        if not best_text:
            # Even 1 large class exceeded budget: fall back to class headers + focused methods only
            first_rel = ranked_entries[0][1]
            first_lines = ranked_entries[0][2].splitlines()
            acc = [f"# {first_rel}"]
            for line in first_lines:
                trial = "\n".join([*acc, line])
                if self.counter.count(trial) > max_tokens:
                    break
                acc.append(line)
            best_text = "\n".join(acc)

        return best_text

    def zoom_target_context(
        self,
        repo_root: Path | str,
        rel_path: str,
        target_symbols: list[str],
        max_tokens: int = 2400,
        include_line_numbers: bool = False,
    ) -> ContextSlice:
        """Extract imports + verbatim target class/method bodies + elided sibling signatures.

        Supports symbol targets formatted as `ClassName`, `ClassName.method_name`, or `func_name`.
        """
        repo_root = Path(repo_root)
        file_path = repo_root / rel_path
        source = file_path.read_text(encoding="utf-8")
        raw_lines = source.splitlines()
        raw_tokens = self.counter.count(source)

        mod = self.repo_map.module_by_path(rel_path)
        if mod is None:
            raise KeyError(f"Module {rel_path} not present in RepoMap")

        tree = ast.parse(source, filename=rel_path)

        # 1) Collect compact header (imports + short top-level assignments before first class/def)
        header_lines: list[str] = []
        included_ranges: list[tuple[int, int]] = []
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                start, end = node.lineno, node.end_lineno or node.lineno
                header_lines.extend(raw_lines[start - 1 : end])
                included_ranges.append((start, end))

        # Normalize requested targets into class-level vs specific method-level
        requested_classes: set[str] = set()
        requested_methods: dict[str, set[str]] = defaultdict(set)
        requested_funcs: set[str] = set()
        for sym in target_symbols:
            if "." in sym:
                cls_name, meth_name = sym.split(".", 1)
                requested_methods[cls_name].add(meth_name)
            else:
                requested_classes.add(sym)
                requested_funcs.add(sym)

        def fmt_span(start: int, end: int) -> str:
            chunk = raw_lines[start - 1 : end]
            if include_line_numbers:
                return "\n".join(f"{ln}: {line}" for ln, line in enumerate(chunk, start=start))
            return "\n".join(chunk)

        sections: list[PromptChunk] = []
        if header_lines:
            sections.append(
                PromptChunk(
                    name="file_imports",
                    content=f"# File: {rel_path} (imports)\n" + "\n".join(header_lines),
                    priority=95,
                    pinned=True,
                    section="dynamic",
                )
            )

        # 2) Extract zoomed classes / methods
        for cls in mod.classes:
            want_whole_class = cls.name in requested_classes
            want_methods = requested_methods.get(cls.name, set())
            if not want_whole_class and not want_methods:
                continue

            # If a target class is compact (<= 220 lines, e.g. Choice, HelpFormatter, IntRange,
            # CompletionItem, CliRunner), include ALL its methods verbatim so search-replace edits
            # can reach helper methods (to_info_dict, get_metavar, get_invalid_choice_message, etc.).
            cls_line_span = cls.end_line - cls.start_line + 1
            if cls_line_span <= 220:
                want_whole_class = True

            # Class header lines up to first method (docstring + class attributes)
            first_method_line = min((m.start_line for m in cls.methods), default=cls.end_line + 1)
            cls_header_end = min(cls.end_line, first_method_line - 1)
            cls_header = fmt_span(cls.start_line, cls_header_end)
            included_ranges.append((cls.start_line, cls_header_end))

            sections.append(
                PromptChunk(
                    name=f"class_header:{cls.name}",
                    content=cls_header,
                    priority=92,
                    pinned=True,
                    section="dynamic",
                )
            )

            sibling_lines: list[str] = []
            for m in cls.methods:
                if want_whole_class or m.name in want_methods:
                    body = fmt_span(m.start_line, m.end_line)
                    included_ranges.append((m.start_line, m.end_line))
                    prio = 90 if (m.name in want_methods or m.name == "__init__") else 70
                    sections.append(
                        PromptChunk(
                            name=f"method:{cls.qualname}.{m.name}",
                            content=body,
                            priority=prio,
                            pinned=(m.name in want_methods),
                            section="dynamic",
                        )
                    )
                else:
                    # Compact signature-only elision (drop long docstrings to fit more siblings)
                    prefix = "async def " if m.is_async else "def "
                    sibling_lines.append(f"    {prefix}{m.name}{m.signature}: ...")

            if sibling_lines:
                # Pack siblings progressively so PromptBudgeter keeps as many as fit in budget
                # rather than dropping all siblings atomically on a small overflow.
                remaining_budget = max(0, max_tokens - self.counter.count("\n\n".join(s.content for s in sections)))
                kept_siblings: list[str] = []
                header = f"    # ... elided sibling methods on {cls.name}:"
                for sig_line in sibling_lines:
                    candidate = "\n".join([header, *kept_siblings, sig_line])
                    if self.counter.count(candidate) + 20 > remaining_budget:
                        break
                    kept_siblings.append(sig_line)
                if kept_siblings:
                    sections.append(
                        PromptChunk(
                            name=f"siblings:{cls.name}",
                            content="\n".join([header, *kept_siblings]),
                            priority=40,
                            pinned=False,
                            section="dynamic",
                        )
                    )

        # 3) Extract zoomed top-level functions
        for fn in mod.functions:
            if fn.name in requested_funcs:
                body = fmt_span(fn.start_line, fn.end_line)
                included_ranges.append((fn.start_line, fn.end_line))
                sections.append(
                    PromptChunk(
                        name=f"function:{fn.name}",
                        content=body,
                        priority=90,
                        pinned=True,
                        section="dynamic",
                    )
                )

        # 4) Always include the exact last 12 lines of the file so new classes/helpers can be cleanly appended
        if len(raw_lines) > 15:
            tail_start = max(1, len(raw_lines) - 11)
            tail_text = fmt_span(tail_start, len(raw_lines))
            sections.append(
                PromptChunk(
                    name="file_tail",
                    content=f"# End of {rel_path} (last 12 verbatim lines — safe anchor for appending new classes/functions):\n{tail_text}",
                    priority=35,
                    pinned=False,
                    section="dynamic",
                )
            )

        packed = self.budgeter.pack(sections, max_tokens=max_tokens)
        sliced_tokens = packed.used_tokens
        reduction = (1.0 - (sliced_tokens / raw_tokens)) * 100.0 if raw_tokens > 0 else 0.0

        return ContextSlice(
            rel_path=rel_path,
            target_symbols=target_symbols,
            content=packed.full_text,
            raw_file_tokens=raw_tokens,
            sliced_tokens=sliced_tokens,
            reduction_pct=round(reduction, 2),
            included_line_ranges=included_ranges,
        )


# ---------------------------------------------------------------------------
# 7. Pytest Traceback & Log Compactor (SWE-agent inspired)
# ---------------------------------------------------------------------------

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[mK]")


def compact_pytest_output(
    raw_output: str,
    max_tokens: int = 600,
    token_counter: TokenCounter | None = None,
) -> str:
    """Compact verbose pytest stdout/stderr to failing tests + essential assertion lines."""
    counter = token_counter or TokenCounter()
    cleaned = _ANSI_RE.sub("", raw_output).replace("\r\n", "\n")
    lines = cleaned.splitlines()

    kept: list[str] = []
    in_failures = False
    in_summary = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("===") and "FAILURES" in stripped:
            in_failures = True
            in_summary = False
            kept.append(line)
            continue
        if stripped.startswith("===") and "short test summary info" in stripped:
            in_failures = False
            in_summary = True
            kept.append(line)
            continue
        if stripped.startswith("===") and ("failed" in stripped or "error" in stripped or "passed" in stripped):
            kept.append(line)
            continue

        if in_summary:
            if stripped.startswith(("FAILED ", "ERROR ")):
                kept.append(line)
        elif in_failures:
            # Skip verbose site-packages internal frames unless it's an assertion/error line
            if "site-packages/" in line and not stripped.startswith(("E ", ">", "___")):
                continue
            kept.append(line)

    result = "\n".join(kept).strip()
    if not result:
        # Fallback: keep tail of raw log (errors during collection/import)
        result = "\n".join(lines[-40:]).strip()

    # Enforce strict max_tokens ceiling preserving head (failure names) + tail (summary)
    if counter.count(result) <= max_tokens:
        return result

    out_lines = result.splitlines()
    # Keep last summary lines + as many leading failure lines as fit
    tail = out_lines[-12:]
    head: list[str] = []
    tail_text = "\n".join(tail)
    marker = "\n... [compacted traceback] ...\n"
    for line in out_lines[:-12]:
        trial = "\n".join([*head, line]) + marker + tail_text
        if counter.count(trial) > max_tokens:
            break
        head.append(line)
    return ("\n".join(head) + marker + tail_text).strip()
