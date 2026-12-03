"""Automated auditors: Instruction Leakage Audit, Spec-to-Test Traceability Audit, and Cross-Task AST Diff Overlap Audit."""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from pathlib import Path
from pydantic import BaseModel, Field

from factory.llm import LLMClient
from factory.models import (
    AssertionAuditItem,
    LeakageCheckResult,
    SpecTestAuditReport,
    TaskDiversityEntry,
)
from factory.worktree import DisposableWorktree

# ---------------------------------------------------------------------------
# 1. Static Instruction Leakage Audit
# ---------------------------------------------------------------------------

_LEAK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("line_number_ref", re.compile(r"\b(?:line|lines)\s+\d+\b", re.IGNORECASE)),
    ("github_line_anchor", re.compile(r"#L\d+(?:-L\d+)?\b")),
    ("diff_hunk_marker", re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+\d+(?:,\d+)?\s+@@", re.MULTILINE)),
    ("harness_file_ref", re.compile(r"\b(?:test_feature\.py|patch\.diff|solve\.sh|fail_to_pass\.json|pass_to_pass\.json|reward\.txt|grade\.py)\b")),
    ("internal_impl_hint", re.compile(r"\b(?:in\s+your\s+patch|edit\s+line\s+\d+|oracle\s+solution)\b", re.IGNORECASE)),
]


def check_instruction_leakage(instruction_md: str) -> LeakageCheckResult:
    """Verify instruction.md does not leak line numbers, diff hunks, or test harness internals."""
    violations: list[str] = []
    if len(instruction_md.strip()) < 200:
        violations.append("instruction.md is too short (< 200 chars) to be self-contained.")

    for name, pattern in _LEAK_PATTERNS:
        matches = pattern.findall(instruction_md)
        if matches:
            sample = matches[0] if isinstance(matches[0], str) else str(matches[0])
            violations.append(f"Leakage pattern '{name}' matched: {sample!r}")

    return LeakageCheckResult(passed=not violations, violations=violations)


# ---------------------------------------------------------------------------
# 2. AST Test Extractor & Spec-to-Test Traceability Audit
# ---------------------------------------------------------------------------


def extract_test_functions(test_code: str) -> list[tuple[str, str]]:
    """Parse test_feature.py with Python AST and return [(test_name, source_snippet)]."""
    tree = ast.parse(test_code, filename="test_feature.py")
    lines = test_code.splitlines()
    extracted: list[tuple[str, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            start = min((d.lineno for d in node.decorator_list), default=node.lineno)
            end = node.end_lineno or node.lineno
            snippet = "\n".join(lines[start - 1 : end])
            extracted.append((node.name, snippet))
    return extracted


def _normalize_ws(text: str) -> str:
    # Normalize Unicode hyphens/dashes, smart quotes, markdown inline formatting, and whitespace
    cleaned = (
        text.replace("\u2010", "-")
        .replace("\u2011", "-")
        .replace("\u2012", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u00a0", " ")
    )
    cleaned = re.sub(r"[`*_]", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _verify_quote_in_spec(quote: str, norm_spec: str) -> bool:
    """Verify quote appears verbatim (or as ellipsis-split spans / high-overlap clause) in instruction.md."""
    norm_quote = _normalize_ws(quote)
    if len(norm_quote) < 8:
        return False
    if norm_quote in norm_spec:
        return True
    # Handle ellipses (`...` or `…`) inserted by LLM when quoting a long sentence
    segments = [seg.strip(" ,;:-.") for seg in re.split(r"\.\.\.|…", norm_quote) if len(seg.strip()) >= 8]
    if segments and all(seg in norm_spec for seg in segments):
        return True
    # Fallback: check high content-word overlap (>= 80%) against normalized spec
    q_words = [w for w in re.findall(r"[a-z0-9_]{3,}", norm_quote)]
    if len(q_words) >= 4:
        spec_words = set(re.findall(r"[a-z0-9_]{3,}", norm_spec))
        overlap = sum(1 for w in q_words if w in spec_words) / len(q_words)
        if overlap >= 0.85:
            return True
    return False


class _LLMAuditResponse(BaseModel):
    items: list[AssertionAuditItem] = Field(default_factory=list)


_AUDITOR_SYSTEM = """You are a strict, independent benchmark quality auditor.
You receive ONLY `instruction.md` (the sole document an evaluated AI agent sees) and the test functions from `tests/test_feature.py`.

Your job is to verify whether EVERY assertion and expected behavior in EVERY test function is EXPLICITLY justified by `instruction.md`.

STRICT RULES:
1. For each test function (`test_*`), decide `justified: true` ONLY if every parameter name, default value, return value, edge case, and exception type asserted in the test is explicitly specified in `instruction.md`.
2. Provide `spec_quote`: a short, exact verbatim substring copied directly from `instruction.md` (15–160 characters) that justifies the test.
3. Mark `justified: false` and explain in `issue` if the test asserts ANY undocumented behavior, undocumented exact error-message text, undocumented parameter name/order, or undocumented edge case.
4. Be fair on exception types: if `instruction.md` says "raises `ValueError`" and the test checks `pytest.raises(ValueError)`, that IS justified. If the test checks an exact error message string NOT stated in `instruction.md`, mark `justified: false`.
"""


def audit_spec_to_test(
    instruction_md: str,
    test_feature_py: str,
    llm: LLMClient,
    cache_salt: str = "",
) -> SpecTestAuditReport:
    """Run both static Leakage Audit and LLM Spec-to-Test Traceability Audit."""
    leakage = check_instruction_leakage(instruction_md)
    extracted = extract_test_functions(test_feature_py)
    if not extracted:
        return SpecTestAuditReport(
            leakage=leakage,
            items=[],
            total_tests=0,
            justified_tests=0,
            passed=False,
        )

    tests_block = "\n\n".join(f"# Function: {name}\n{src}" for name, src in extracted)
    user_prompt = (
        f"=== instruction.md ===\n{instruction_md}\n\n"
        f"=== Extracted Test Functions ({len(extracted)} total) ===\n```python\n{tests_block}\n```\n\n"
        "Audit every single test function above and return one AssertionAuditItem per test function."
    )

    resp = llm.complete_structured(
        system_prompt=_AUDITOR_SYSTEM,
        user_prompt=user_prompt,
        schema=_LLMAuditResponse,
        temperature=0.0,
        max_tokens=2200,
        cache_salt=f"audit:{cache_salt}",
    )

    # Programmatically verify that every spec_quote actually exists in instruction.md
    norm_spec = _normalize_ws(instruction_md)
    by_name = {item.test_name: item for item in resp.items}
    verified_items: list[AssertionAuditItem] = []

    for test_name, _ in extracted:
        item = by_name.get(test_name)
        if item is None:
            verified_items.append(
                AssertionAuditItem(
                    test_name=test_name,
                    justified=False,
                    spec_quote="",
                    quote_verified_in_spec=False,
                    issue="Auditor omitted this test function.",
                )
            )
            continue

        quote_ok = _verify_quote_in_spec(item.spec_quote, norm_spec)
        is_justified = bool(item.justified and quote_ok)
        issue = item.issue
        if item.justified and not quote_ok:
            issue = (issue + " " if issue else "") + "spec_quote was not found in instruction.md."

        verified_items.append(
            AssertionAuditItem(
                test_name=test_name,
                justified=is_justified,
                spec_quote=item.spec_quote,
                quote_verified_in_spec=quote_ok,
                issue=issue,
            )
        )

    justified_count = sum(1 for it in verified_items if it.justified)
    passed = leakage.passed and (justified_count == len(extracted))
    return SpecTestAuditReport(
        leakage=leakage,
        items=verified_items,
        total_tests=len(extracted),
        justified_tests=justified_count,
        passed=passed,
    )


# ---------------------------------------------------------------------------
# 3. Cross-Task AST Diff Overlap Auditor (Zero-Overlap Diversity Proof)
# ---------------------------------------------------------------------------

_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+b/(.+)$")
_DIFF_HUNK_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


def parse_diff_changed_lines(patch_diff: str) -> dict[str, set[int]]:
    """Parse a unified git diff and return {rel_path: set_of_new_file_changed_line_numbers}."""
    changed: dict[str, set[int]] = defaultdict(set)
    current_file: str | None = None
    new_line = 0

    for line in patch_diff.splitlines():
        if line.startswith("+++ "):
            m = _DIFF_FILE_RE.match(line)
            if m and m.group(1) != "/dev/null":
                current_file = m.group(1).strip()
            else:
                current_file = None
            continue
        if line.startswith("--- "):
            continue
        m_hunk = _DIFF_HUNK_RE.match(line)
        if m_hunk:
            new_line = int(m_hunk.group(3))
            continue
        if current_file is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            changed[current_file].add(new_line)
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            # Record deletion anchored at current new_line position
            changed[current_file].add(max(1, new_line))
        elif line.startswith(" ") or line == "":
            new_line += 1

    return dict(changed)


def extract_modified_symbols_from_patch(
    repo_path: Path | str,
    base_commit: str,
    patch_diff: str,
) -> tuple[list[str], list[str]]:
    """Apply patch in a disposable worktree and map diff-changed lines to exact AST symbols."""
    changed_by_file = parse_diff_changed_lines(patch_diff)
    modified_files = sorted(changed_by_file.keys())
    modified_symbols: set[str] = set()

    if not modified_files:
        return [], []

    with DisposableWorktree(repo_path, base_commit) as wt:
        ok, err = wt.check_patch(patch_diff)
        if ok:
            import subprocess

            subprocess.run(
                ["git", "-C", str(wt.path), "apply", "--whitespace=nowarn", "-"],
                input=patch_diff,
                capture_output=True,
                text=True,
                check=False,
            )

        for rel_path, lines in changed_by_file.items():
            file_path = wt.path / rel_path
            if not file_path.is_file() or not rel_path.endswith(".py"):
                continue
            try:
                tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=rel_path)
            except SyntaxError:
                continue

            matched_any = False
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    cls_start = min((d.lineno for d in node.decorator_list), default=node.lineno)
                    cls_end = node.end_lineno or node.lineno
                    if not any(cls_start <= ln <= cls_end for ln in lines):
                        continue
                    method_matched = False
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            m_start = min((d.lineno for d in item.decorator_list), default=item.lineno)
                            m_end = item.end_lineno or item.lineno
                            if any(m_start <= ln <= m_end for ln in lines):
                                modified_symbols.add(f"{rel_path}::{node.name}.{item.name}")
                                method_matched = True
                                matched_any = True
                    if not method_matched:
                        modified_symbols.add(f"{rel_path}::{node.name}")
                        matched_any = True
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    f_start = min((d.lineno for d in node.decorator_list), default=node.lineno)
                    f_end = node.end_lineno or node.lineno
                    if any(f_start <= ln <= f_end for ln in lines):
                        modified_symbols.add(f"{rel_path}::{node.name}")
                        matched_any = True
            if not matched_any:
                modified_symbols.add(f"{rel_path}::<module>")

    return modified_files, sorted(modified_symbols)


def audit_cross_task_diversity(
    entries: list[TaskDiversityEntry],
) -> tuple[list[str], list[str]]:
    """Return (file_overlaps, symbol_overlaps) across all generated tasks."""
    file_owners: dict[str, list[str]] = defaultdict(list)
    sym_owners: dict[str, list[str]] = defaultdict(list)

    for entry in entries:
        for f in entry.modified_files:
            file_owners[f].append(entry.task_id)
        for s in entry.modified_symbols:
            sym_owners[s].append(entry.task_id)

    file_overlaps = [
        f"{f} touched by {', '.join(owners)}"
        for f, owners in sorted(file_owners.items())
        if len(owners) > 1
    ]
    symbol_overlaps = [
        f"{s} touched by {', '.join(owners)}"
        for s, owners in sorted(sym_owners.items())
        if len(owners) > 1
    ]
    return file_overlaps, symbol_overlaps
