"""Spec, Test, and Disposable-Worktree Oracle Patch Generator with AST-Zoomed Context."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from pydantic import BaseModel

from factory.auditor import audit_spec_to_test
from factory.context_engine import ContextEngine, compact_pytest_output
from factory.llm import LLMClient
from factory.models import (
    EditOperation,
    FeatureProposal,
    GeneratedTaskArtifacts,
    PatchEditBundle,
    PromptChunk,
    RepoMap,
    SpecTestAuditReport,
)
from factory.worktree import DisposableWorktree

_PYTHON_FENCE_RE = re.compile(r"```(?:python|py)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_python_code(raw: str) -> str:
    text = raw.strip()
    m = _PYTHON_FENCE_RE.search(text)
    if m:
        return m.group(1).strip() + "\n"
    return text + "\n"


def _strip_markdown_outer_fence(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```markdown") or text.startswith("```md"):
        lines = text.splitlines()
        if lines and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip() + "\n"
    return text + "\n"


def collect_pytest_nodeids(
    test_code: str,
    src_dir: Path | str | None = None,
    python_bin: str | None = None,
) -> list[str]:
    """Programmatically collect exact pytest node IDs from test_feature.py using --rootdir isolation.

    When `src_dir` is provided (e.g. a patched worktree's `src/` directory), it is prepended
    to PYTHONPATH so top-level imports of newly added public symbols resolve cleanly.
    """
    py = python_bin or sys.executable
    with tempfile.TemporaryDirectory(prefix="factory_collect_") as tmp:
        tmp_path = Path(tmp)
        test_file = tmp_path / "test_feature.py"
        test_file.write_text(test_code, encoding="utf-8")

        collector = (
            "import json, pytest\n"
            "class C:\n"
            "    def __init__(self): self.ids = []\n"
            "    def pytest_collection_modifyitems(self, items):\n"
            "        self.ids = [it.nodeid for it in items]\n"
            "c = C()\n"
            "pytest.main(['test_feature.py', '--collect-only', '--rootdir=.', '-o', 'addopts=', '-q'], plugins=[c])\n"
            "print('NODEIDS_JSON=' + json.dumps(c.ids))\n"
        )
        env = dict(os.environ)
        if src_dir is not None:
            src_str = str(Path(src_dir).resolve())
            env["PYTHONPATH"] = src_str + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [py, "-c", collector],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        for line in proc.stdout.splitlines():
            if line.startswith("NODEIDS_JSON="):
                import json

                ids = json.loads(line.split("=", 1)[1])
                if ids:
                    return ids
        raise RuntimeError(
            f"Failed to collect pytest node IDs from test_feature.py:\n{proc.stdout}\n{proc.stderr}"
        )


def collect_nodeids_with_patch(
    test_code: str,
    repo_path: Path | str,
    base_commit: str,
    patch_diff: str,
) -> list[str]:
    """Apply patch_diff in a disposable worktree and collect exact pytest node IDs."""
    with DisposableWorktree(repo_path, base_commit) as wt:
        subprocess.run(
            ["git", "-C", str(wt.path), "apply", "--whitespace=nowarn", "-"],
            input=patch_diff,
            capture_output=True,
            text=True,
            check=True,
        )
        return collect_pytest_nodeids(test_code, src_dir=wt.path / "src")


def _fuzzy_line_replace(content: str, search: str, replace: str) -> tuple[str | None, str]:
    """Aider-style fallback: match search block ignoring trailing spaces per line when exact match fails."""
    c_lines = content.splitlines(keepends=True)
    s_lines = [ln.rstrip() for ln in search.splitlines()]
    if not s_lines:
        return None, "empty search"

    n = len(s_lines)
    matches: list[int] = []
    for i in range(0, len(c_lines) - n + 1):
        window = [c_lines[i + j].rstrip("\r\n").rstrip() for j in range(n)]
        if window == s_lines:
            matches.append(i)

    if len(matches) == 1:
        idx = matches[0]
        rep = replace
        if not rep.endswith("\n") and c_lines[idx + n - 1].endswith("\n"):
            rep += "\n"
        new_content = "".join(c_lines[:idx]) + rep + "".join(c_lines[idx + n :])
        return new_content, ""
    if len(matches) > 1:
        return None, f"matched {len(matches)} times even with trailing-whitespace tolerance"

    # Provide exact file excerpt around the first non-empty search line to guide instant retry
    first_nonempty = next((ln.strip() for ln in s_lines if ln.strip()), "")
    hint = ""
    if first_nonempty:
        for i, raw_ln in enumerate(c_lines):
            if first_nonempty in raw_ln:
                snippet = "".join(c_lines[max(0, i - 1) : min(len(c_lines), i + 18)])
                hint = f"\nActual verbatim lines around {first_nonempty!r}:\n```python\n{snippet}\n```"
                break
    return None, f"search block not found (first line: {search.splitlines()[0]!r}).{hint}"


def apply_edits_in_worktree(
    wt_path: Path,
    edits: list[EditOperation],
    allowed_files: set[str],
) -> list[str]:
    """Apply validated search-and-replace edits strictly within allowed_files. Returns error list."""
    errors: list[str] = []
    # Validate all edits before mutating disk
    pending: dict[Path, str] = {}
    for idx, op in enumerate(edits, start=1):
        rel = op.file.strip().lstrip("./")
        if rel not in allowed_files:
            errors.append(
                f"Edit #{idx} targets disallowed file '{rel}'. Only {sorted(allowed_files)} may be modified."
            )
            continue
        fpath = wt_path / rel
        if not fpath.is_file():
            errors.append(f"Edit #{idx} file does not exist: {rel}")
            continue
        content = pending.get(fpath, fpath.read_text(encoding="utf-8"))
        if op.search.strip() == "__APPEND__":
            sep = "\n\n" if content and not content.endswith("\n\n") else ""
            pending[fpath] = content.rstrip("\n") + sep + op.replace.lstrip("\n")
            if not pending[fpath].endswith("\n"):
                pending[fpath] += "\n"
            continue
        if not op.search:
            errors.append(f"Edit #{idx} has empty search block.")
            continue
        count = content.count(op.search)
        if count == 1:
            pending[fpath] = content.replace(op.search, op.replace, 1)
            continue
        if count > 1:
            errors.append(
                f"Edit #{idx} search block matched {count} times in {rel}; include more surrounding lines for uniqueness."
            )
            continue
        # Fallback: trailing-whitespace-tolerant line match (Aider pattern)
        replaced, reason = _fuzzy_line_replace(content, op.search, op.replace)
        if replaced is not None:
            pending[fpath] = replaced
        else:
            errors.append(f"Edit #{idx} in {rel}: {reason}")

    if errors:
        return errors

    # Write and syntax-verify modified Python files
    for fpath, new_content in pending.items():
        if fpath.suffix == ".py":
            try:
                ast.parse(new_content, filename=str(fpath))
            except SyntaxError as exc:
                src_lines = new_content.splitlines()
                ln = exc.lineno or 1
                ctx = "\n".join(
                    f"{i + 1}: {src_lines[i]}"
                    for i in range(max(0, ln - 4), min(len(src_lines), ln + 3))
                )
                errors.append(
                    f"SyntaxError in {fpath.name} line {ln} after applying edits: {exc.msg}\n"
                    f"Context around line {ln}:\n{ctx}"
                )
                return errors

    for fpath, new_content in pending.items():
        fpath.write_text(new_content, encoding="utf-8")
    return []


def _run_local_smoke_test(
    wt_path: Path,
    test_feature_py: str,
    python_bin: str | None = None,
) -> tuple[bool, str]:
    """Run fast local pytest smoke test against the worktree's src/ before invoking Docker/Harbor."""
    py = python_bin or sys.executable
    with tempfile.TemporaryDirectory(prefix="factory_smoke_") as tmp:
        tmp_dir = Path(tmp)
        (tmp_dir / "test_feature.py").write_text(test_feature_py, encoding="utf-8")
        env = dict(os.environ)
        src_path = str(wt_path / "src")
        env["PYTHONPATH"] = src_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [py, "-m", "pytest", "test_feature.py", "--rootdir=.", "-o", "addopts=", "-q", "--tb=short"],
            cwd=str(tmp_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        combined = (proc.stdout + "\n" + proc.stderr).strip()
        return proc.returncode == 0, combined


def _find_local_nop_leaks(
    repo_path: Path | str,
    base_commit: str,
    test_feature_py: str,
    python_bin: str | None = None,
) -> list[str]:
    """Run test_feature.py against unpatched base Click (~0.3s) and return any tests that PASS (NOP leaks)."""
    py = python_bin or sys.executable
    with DisposableWorktree(repo_path, base_commit) as wt:
        with tempfile.TemporaryDirectory(prefix="factory_nop_precheck_") as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "test_feature.py").write_text(test_feature_py, encoding="utf-8")
            env = dict(os.environ)
            src_path = str(wt.path / "src")
            env["PYTHONPATH"] = src_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            proc = subprocess.run(
                [py, "-m", "pytest", "test_feature.py", "--rootdir=.", "-o", "addopts=", "-v", "--tb=no"],
                cwd=str(tmp_dir),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            leaks: list[str] = []
            for line in proc.stdout.splitlines():
                m = re.match(r"^(test_feature\.py::\S+)\s+PASSED\b", line.strip())
                if m:
                    leaks.append(m.group(1))
            return leaks


# ---------------------------------------------------------------------------
# Stage A: instruction.md
# ---------------------------------------------------------------------------

_SPEC_SYSTEM = """You are writing `instruction.md` for a coding benchmark task on `pallets/click` (v8.5.1).

CRITICAL RULES:
1. `instruction.md` is the ONLY document an evaluated AI agent will see. It must be 100% self-contained and unambiguous.
2. Specify exact public import paths, class/method/function signatures, keyword argument names, types, default values, return values, edge cases, and exact exception types raised on invalid inputs.
3. Explicitly state backward-compatibility requirements (existing defaults and behavior remain unchanged).
4. Include 2–3 concise, concrete Python usage examples showing inputs and expected outputs/behavior.
5. STRICTLY FORBIDDEN: Do NOT mention line numbers (e.g. "line 42"), git diffs (`@@`, `patch.diff`), test files (`test_feature.py`, `solve.sh`, `reward.txt`), or internal implementation hints. Describe ONLY the public behavioral contract.
"""


def generate_instruction_md(
    proposal: FeatureProposal,
    context_engine: ContextEngine,
    llm: LLMClient,
    max_prompt_tokens: int = 3800,
    audit_feedback: str = "",
    attempt_salt: str = "v1",
) -> str:
    """Generate a self-contained, leak-free public specification (`instruction.md`)."""
    public_map = context_engine.render_repo_map(
        focus_modules=proposal.target_files,
        query=" ".join(proposal.target_symbols),
        max_tokens=1100,
        include_private=(proposal.subsystem_slug == "parameter_parsing"),
    )

    chunks = [
        PromptChunk(name="sys", content=_SPEC_SYSTEM, priority=100, pinned=True, section="static"),
        PromptChunk(
            name="proposal",
            content=(
                f"FEATURE PROPOSAL:\n"
                f"Title: {proposal.title}\n"
                f"Subsystem: {proposal.subsystem_name}\n"
                f"Target Module(s): {proposal.target_files}\n"
                f"Target Symbols: {proposal.target_symbols}\n"
                f"New Public Names: {proposal.proposed_new_names}\n"
                f"Summary: {proposal.summary}\n"
                f"Public API Contract: {proposal.public_api_contract}\n"
                f"Edge Cases to Specify Clearly:\n"
                + "\n".join(f"- {ec}" for ec in proposal.edge_cases)
                + f"\nError Behavior: {proposal.error_behavior}\n"
            ),
            priority=95,
            pinned=True,
            section="dynamic",
        ),
        PromptChunk(
            name="public_signatures",
            content=f"EXISTING PUBLIC SIGNATURES FOR REFERENCE (do not leak private details):\n```python\n{public_map}\n```",
            priority=60,
            pinned=False,
            section="dynamic",
        ),
    ]
    if audit_feedback:
        chunks.append(
            PromptChunk(
                name="audit_feedback",
                content=f"AUDIT ISSUES TO FIX IN instruction.md:\n{audit_feedback}",
                priority=98,
                pinned=True,
                section="dynamic",
            )
        )

    packed = context_engine.budgeter.pack(chunks, max_tokens=max_prompt_tokens)
    raw = llm.complete(
        system_prompt=packed.static_prefix,
        user_prompt=packed.dynamic_payload,
        temperature=0.2,
        max_tokens=2000,
        cache_salt=f"spec:{proposal.task_id}:{attempt_salt}",
        bypass_cache=(attempt_salt != "v1"),
    )
    return _strip_markdown_outer_fence(raw)


# ---------------------------------------------------------------------------
# Stage B: tests/test_feature.py
# ---------------------------------------------------------------------------

_TESTS_SYSTEM = """You are writing a focused `pytest` test file (`test_feature.py`) verifying ONLY the public specification in `instruction.md` for `pallets/click` (v8.5.1).

CRITICAL RULES:
1. Write 8 to 10 independent, focused `test_*` functions covering core functionality, edge cases, combinations, and error behavior.
2. EVERY SINGLE `test_*` function MUST exercise the NEW feature (e.g. pass the new keyword argument, call the new method/class, or assert the new behavior) so that 100% of test functions FAIL on unmodified Click 8.5.1 (ZERO nop leaks!).
   - NEVER write standalone baseline tests that only test pre-existing Click behavior without using the new feature.
3. CLICK 8.5.1 API & CliRunner ACCURACY (READ CAREFULLY!):
   - `CliRunner().invoke(cmd, args)` catches `click.ClickException` / `click.BadParameter` / `click.UsageError`, prints the error to `result.output`, and terminates with `SystemExit(2)`. Therefore `result.exception` is `SystemExit(2)`, NEVER `click.BadParameter`!
     * When testing errors via `CliRunner`, assert `result.exit_code != 0` (e.g. `assert result.exit_code == 2`).
     * When testing `Result.exception` for an unhandled command error, keep default `catch_exceptions=True` (using `catch_exceptions=False` re-raises immediately before returning a `Result`!).
     * When testing `pytest.raises(click.BadParameter)` or `pytest.raises(ValueError)`, invoke the class/method/function DIRECTLY (e.g. `param_type.convert("bad", None, None)`), NOT through `CliRunner.invoke()`.
   - Beware whitespace & ANSI quirks: NEVER call `output.strip()` when asserting leading indentation spaces; `click.style(text)` appends ANSI reset `\x1b[0m` when `reset=True`; `HelpFormatter.write_dl()` sizes the first column dynamically from the longest term (`col_spacing=2` default), NOT a fixed 30-char width.
   - Match Click 8.5.1 exact method signatures from the reference signatures below (e.g., `ParamType.get_metavar(param, ctx)`, `ParamType.get_missing_message(param, ctx)`, `ParamType.shell_complete(ctx, param, incomplete)`).
   - Import any newly added class/function directly from its defining submodule specified in `instruction.md` (e.g. `from click.types import ...`, `from click.formatting import ...`, `from click.shell_completion import ...`, `from click.testing import ...`). Never assume new symbols are re-exported on top-level `click`, and never mutate global Click singletons (`click.STRING`, `click.INT`).
4. EVERY assertion MUST be explicitly justified by `instruction.md`:
   - Check documented exception classes (`pytest.raises(ValueError)`, `pytest.raises(click.BadParameter)`), NOT undocumented exact prose strings!
   - Do not assert undocumented internal attributes or private methods.
5. Keep tests 100% deterministic, fast (<1s), self-contained (`tmp_path` if needed), with ZERO external network access.
6. Output ONLY valid, runnable Python code (inside a single ```python block).
"""


def _fix_common_click_test_imports(code: str) -> str:
    """Fix common Click submodule import oversights (e.g. click.testing.CliRunner without import click.testing)."""
    fixed = code
    for cls_name in ("IntParamType", "StringParamType", "FloatParamType", "BoolParamType", "UUIDParameterType"):
        if f"click.{cls_name}" in fixed:
            fixed = fixed.replace(f"click.{cls_name}", f"click.types.{cls_name}")
    prepend: list[str] = []
    if "click.testing." in fixed and "import click.testing" not in fixed:
        prepend.append("import click.testing")
    if "click.types." in fixed and "import click.types" not in fixed:
        prepend.append("import click.types")
    if "click.formatting." in fixed and "import click.formatting" not in fixed:
        prepend.append("import click.formatting")
    if "click.shell_completion." in fixed and "import click.shell_completion" not in fixed:
        prepend.append("import click.shell_completion")
    if prepend:
        fixed = "\n".join(prepend) + "\n" + fixed
    return fixed


def generate_test_feature_py(
    proposal: FeatureProposal,
    instruction_md: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    max_prompt_tokens: int = 3800,
    repair_feedback: str = "",
    previous_test_code: str = "",
    attempt_salt: str = "v1",
) -> str:
    """Generate focused feature pytest suite strictly derived from instruction.md + Click 8.5.1 public signatures."""
    public_sigs = context_engine.render_repo_map(
        focus_modules=proposal.target_files,
        query=" ".join(proposal.target_symbols),
        max_tokens=750,
        include_private=False,
    )
    chunks = [
        PromptChunk(name="sys", content=_TESTS_SYSTEM, priority=100, pinned=True, section="static"),
        PromptChunk(
            name="instruction",
            content=f"=== instruction.md ===\n{instruction_md}",
            priority=95,
            pinned=True,
            section="dynamic",
        ),
        PromptChunk(
            name="click_851_public_signatures",
            content=(
                "CLICK 8.5.1 PUBLIC SIGNATURES REFERENCE (use exact method arities when calling existing methods):\n"
                f"```python\n{public_sigs}\n```"
            ),
            priority=65,
            pinned=False,
            section="dynamic",
        ),
    ]
    if previous_test_code:
        chunks.append(
            PromptChunk(
                name="previous_test_code",
                content=f"EXISTING test_feature.py (make minimal surgical fixes only):\n```python\n{previous_test_code}\n```",
                priority=97,
                pinned=True,
                section="dynamic",
            )
        )
    if repair_feedback:
        chunks.append(
            PromptChunk(
                name="repair_feedback",
                content=f"ISSUES TO FIX IN test_feature.py:\n{repair_feedback}",
                priority=98,
                pinned=True,
                section="dynamic",
            )
        )

    packed = context_engine.budgeter.pack(chunks, max_tokens=max_prompt_tokens)
    raw = llm.complete(
        system_prompt=packed.static_prefix,
        user_prompt=packed.dynamic_payload,
        temperature=0.15,
        max_tokens=2400,
        cache_salt=f"tests:{proposal.task_id}:{attempt_salt}",
        bypass_cache=(attempt_salt != "v1"),
    )
    code = _fix_common_click_test_imports(_extract_python_code(raw))
    # Validate Python syntax; retry once if syntactically invalid
    try:
        ast.parse(code, filename="test_feature.py")
    except SyntaxError as exc:
        fix_raw = llm.complete(
            system_prompt=_TESTS_SYSTEM,
            user_prompt=(
                f"Fix the SyntaxError ({exc}) in this pytest file and return ONLY valid Python code:\n"
                f"```python\n{code}\n```"
            ),
            temperature=0.0,
            max_tokens=2400,
            cache_salt=f"tests:{proposal.task_id}:{attempt_salt}:synfix",
            bypass_cache=True,
        )
        code = _fix_common_click_test_imports(_extract_python_code(fix_raw))
        ast.parse(code, filename="test_feature.py")
    return code


# ---------------------------------------------------------------------------
# Stage D: Oracle Reference Implementation in Disposable Git Worktree
# ---------------------------------------------------------------------------

_PATCH_SYSTEM = """You are implementing a clean, idiomatic reference solution for `pallets/click` (v8.5.1) strictly fulfilling `instruction.md`.

CRITICAL RULES:
1. Edit ONLY the allowed target file(s) using exact Search-and-Replace blocks (`PatchEditBundle`).
2. Every `search` string MUST match the existing source code VERBATIM (exact indentation, quotes, and newlines) and appear ONCE in the file. Include 2–4 lines of surrounding context in `search` so it is unique. To append a brand-new class or helper function to the end of a file, you may set `search` to `"__APPEND__"` and put the new code in `replace`.
3. Preserve 100% backward compatibility with all existing Click APIs, type annotations, and tests (`filterwarnings = ["error"]` is enabled in Click, so trigger ZERO warnings!).
4. Keep changes minimal, clean, well-typed (`from __future__ import annotations` / `typing as t` conventions matching Click), and strictly scoped to the assigned module.
"""


def generate_oracle_patch_in_worktree(
    proposal: FeatureProposal,
    instruction_md: str,
    test_feature_py: str,
    repo_path: Path | str,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    max_prompt_tokens: int = 4200,
    extra_feedback: str = "",
    attempt_salt: str = "v1",
) -> str:
    """Generate a verified unified patch.diff inside a disposable Git worktree using AST-zoomed context."""
    allowed_files = set(proposal.target_files)
    feedback = extra_feedback

    with DisposableWorktree(repo_path, base_commit) as wt:
        # Build AST-zoomed source slices for each allowed target file.
        # Auto-expand target_symbols with any class/method names mentioned in instruction.md or feedback!
        expanded_symbols = list(proposal.target_symbols)
        mention_text = instruction_md + "\n" + feedback
        for rel_path in proposal.target_files:
            mod = context_engine.repo_map.module_by_path(rel_path)
            if mod is None:
                continue
            for cls in mod.classes:
                if cls.name in mention_text:
                    for m in cls.methods:
                        if m.name in mention_text and f"{cls.name}.{m.name}" not in expanded_symbols:
                            expanded_symbols.append(f"{cls.name}.{m.name}")
            for fn in mod.functions:
                if fn.name in mention_text and fn.name not in expanded_symbols:
                    expanded_symbols.append(fn.name)

        zoom_blocks: list[str] = []
        zoom_budget = max(1800, (max_prompt_tokens - 1400) // max(1, len(proposal.target_files)))
        for rel_path in proposal.target_files:
            mod = context_engine.repo_map.module_by_path(rel_path)
            if mod is None:
                continue
            # If the whole file is already small (e.g. formatting.py ~2.3k tok), send full file for exact search-replace;
            # otherwise use AST Symbol-Slice Zoom (e.g. core.py 31.7k -> ~2.4k tok!).
            if mod.raw_token_count <= zoom_budget:
                raw_text = (wt.path / rel_path).read_text(encoding="utf-8")
                zoom_blocks.append(f"# Full file: {rel_path}\n```python\n{raw_text}\n```")
            else:
                sl = context_engine.zoom_target_context(
                    wt.path,
                    rel_path,
                    expanded_symbols,
                    max_tokens=zoom_budget,
                    include_line_numbers=False,
                )
                zoom_blocks.append(
                    f"# AST-Zoomed excerpt of {rel_path} (verbatim lines for search-replace):\n"
                    f"```python\n{sl.content}\n```"
                )

        zoomed_code_str = "\n\n".join(zoom_blocks)

        last_err = ""
        for inner_try in range(1, 6):
            # Reset worktree cleanly between inner tries
            subprocess.run(["git", "-C", str(wt.path), "checkout", "--", "."], check=False, capture_output=True)

            chunks = [
                PromptChunk(name="sys", content=_PATCH_SYSTEM, priority=100, pinned=True, section="static"),
                PromptChunk(
                    name="target_info",
                    content=(
                        f"ALLOWED FILES TO EDIT (STRICT — DO NOT TOUCH ANY OTHER FILE): {sorted(allowed_files)}\n\n"
                        f"=== instruction.md ===\n{instruction_md}"
                    ),
                    priority=95,
                    pinned=True,
                    section="dynamic",
                ),
                PromptChunk(
                    name="zoomed_source",
                    content=zoomed_code_str,
                    priority=90,
                    pinned=True,
                    section="dynamic",
                ),
            ]
            if feedback:
                chunks.append(
                    PromptChunk(
                        name="feedback",
                        content=f"PREVIOUS ATTEMPT ERRORS TO FIX:\n{feedback}",
                        priority=98,
                        pinned=True,
                        section="dynamic",
                    )
                )

            packed = context_engine.budgeter.pack(chunks, max_tokens=max_prompt_tokens)
            bundle = llm.complete_structured(
                system_prompt=packed.static_prefix,
                user_prompt=packed.dynamic_payload,
                schema=PatchEditBundle,
                temperature=0.1 if inner_try == 1 else 0.2,
                max_tokens=2800,
                cache_salt=f"patch:{proposal.task_id}:{attempt_salt}:t{inner_try}",
                bypass_cache=(attempt_salt != "v1" or inner_try > 1),
            )

            apply_errors = apply_edits_in_worktree(wt.path, bundle.edits, allowed_files)
            if apply_errors:
                last_err = "\n".join(apply_errors)
                feedback = (
                    "Search-and-replace failed to apply cleanly:\n"
                    f"{last_err}\n"
                    "Copy exact verbatim lines (including exact leading indentation) from the source excerpt for `search`."
                )
                continue

            # Fast local smoke check against test_feature.py (~0.5s) before exporting to Harbor!
            smoke_ok, smoke_out = _run_local_smoke_test(wt.path, test_feature_py)
            if not smoke_ok:
                compacted = compact_pytest_output(smoke_out, max_tokens=650, token_counter=context_engine.counter)
                last_err = compacted
                feedback = (
                    "Your edits applied cleanly, but local feature tests failed:\n"
                    f"{compacted}\n"
                    "Fix the implementation so ALL feature tests pass while staying 100% faithful to instruction.md."
                )
                continue

            # Fast local regression pre-check (~3s) against Click's existing tests (fail-fast `-x`)
            if smoke_ok and inner_try < 5 and (wt.path / "tests").is_dir():
                env = dict(os.environ)
                src_path = str(wt.path / "src")
                env["PYTHONPATH"] = src_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
                reg_proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        str(wt.path / "tests"),
                        f"--rootdir={wt.path}",
                        "-k",
                        "not test_echo_via_pager",
                        "-x",
                        "-q",
                        "--tb=short",
                    ],
                    cwd=str(wt.path),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if reg_proc.returncode != 0:
                    compacted_reg = compact_pytest_output(
                        (reg_proc.stdout + "\n" + reg_proc.stderr).strip(),
                        max_tokens=550,
                        token_counter=context_engine.counter,
                    )
                    last_err = compacted_reg
                    feedback = (
                        "Your edits passed feature tests, but broke an existing Click regression test:\n"
                        f"{compacted_reg}\n"
                        "Preserve 100% backward compatibility when the new feature option/parameter is not used."
                    )
                    continue

            patch_diff = wt.export_patch()
            if not patch_diff.strip():
                last_err = "Exported patch.diff is empty."
                feedback = "Your edits produced an empty diff. Implement the full feature."
                continue

            # Validate `git apply --check` against an untouched base worktree
            with DisposableWorktree(repo_path, base_commit) as check_wt:
                clean_ok, clean_err = check_wt.check_patch(patch_diff)
                if not clean_ok:
                    last_err = f"git apply --check failed: {clean_err}"
                    feedback = last_err
                    continue

            return patch_diff

        raise RuntimeError(
            f"Failed to generate valid oracle patch for {proposal.task_id} after 5 inner tries: {last_err}"
        )


def generate_task_artifacts(
    proposal: FeatureProposal,
    repo_path: Path | str,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    max_prompt_tokens: int = 4200,
) -> GeneratedTaskArtifacts:
    """End-to-end generator: instruction.md -> test_feature.py -> Spec-to-Test Audit -> worktree patch.diff."""
    instruction_md = generate_instruction_md(
        proposal=proposal,
        context_engine=context_engine,
        llm=llm,
        max_prompt_tokens=max_prompt_tokens,
        attempt_salt="v1",
    )
    test_feature_py = generate_test_feature_py(
        proposal=proposal,
        instruction_md=instruction_md,
        context_engine=context_engine,
        llm=llm,
        max_prompt_tokens=max_prompt_tokens,
        attempt_salt="v1",
    )

    # Spec-to-Test & Leakage Audit with automatic refinement (up to 2 audit cycles)
    audit: SpecTestAuditReport | None = None
    for cycle in range(1, 3):
        audit = audit_spec_to_test(
            instruction_md=instruction_md,
            test_feature_py=test_feature_py,
            llm=llm,
            cache_salt=f"{proposal.task_id}:c{cycle}",
        )
        if audit.passed:
            break

        if not audit.leakage.passed:
            leak_msg = "\n".join(f"- {v}" for v in audit.leakage.violations)
            instruction_md = generate_instruction_md(
                proposal=proposal,
                context_engine=context_engine,
                llm=llm,
                max_prompt_tokens=max_prompt_tokens,
                audit_feedback=f"Remove all leakage violations:\n{leak_msg}",
                attempt_salt=f"leakfix_{cycle}",
            )

        unjustified = [it for it in audit.items if not it.justified]
        if unjustified:
            issue_lines = "\n".join(
                f"- {it.test_name}: {it.issue or 'Not explicitly justified by instruction.md'}"
                for it in unjustified
            )
            test_feature_py = generate_test_feature_py(
                proposal=proposal,
                instruction_md=instruction_md,
                context_engine=context_engine,
                llm=llm,
                max_prompt_tokens=max_prompt_tokens,
                repair_feedback=(
                    "The Spec-to-Test Auditor flagged unjustified assertions in these tests:\n"
                    f"{issue_lines}\n"
                    "Revise test_feature.py so EVERY assertion is explicitly justified by instruction.md "
                    "AND every test still exercises the new feature (fails on unmodified base Click)."
                ),
                attempt_salt=f"auditfix_{cycle}",
            )

    assert audit is not None
    # Final re-audit if refined on cycle 2
    if not audit.passed:
        audit = audit_spec_to_test(
            instruction_md=instruction_md,
            test_feature_py=test_feature_py,
            llm=llm,
            cache_salt=f"{proposal.task_id}:final",
        )

    # Fast local NOP_LEAK pre-check (~0.3s against unpatched Click) before patch generation & Docker
    for local_nop_try in range(1, 3):
        nop_leaks = _find_local_nop_leaks(repo_path, base_commit, test_feature_py)
        if not nop_leaks:
            break
        test_feature_py = generate_test_feature_py(
            proposal=proposal,
            instruction_md=instruction_md,
            context_engine=context_engine,
            llm=llm,
            max_prompt_tokens=max_prompt_tokens,
            previous_test_code=test_feature_py,
            repair_feedback=(
                f"LOCAL NOP_LEAK PRE-CHECK: These tests PASSED on unmodified Click 8.5.1 (before any patch):\n"
                + "\n".join(f"- {nid}" for nid in nop_leaks)
                + "\nRewrite ONLY those leaking tests so EVERY test invokes the new parameter/method/behavior "
                "specified in instruction.md and FAILS on unmodified Click 8.5.1."
            ),
            attempt_salt=f"local_nop_{local_nop_try}",
        )
        audit = audit_spec_to_test(
            instruction_md=instruction_md,
            test_feature_py=test_feature_py,
            llm=llm,
            cache_salt=f"{proposal.task_id}:local_nop_{local_nop_try}",
        )

    # Generate reference patch inside disposable Git worktree.
    # If local smoke tests fail due to a Click 8.5.1 API usage bug or self-contradictory assertion
    # inside test_feature.py itself (e.g. CliRunner SystemExit(2), catch_exceptions=False, .strip()
    # removing expected whitespace, or wrong Click default spacing), run 1 automated test reconciliation
    # + re-audit before retrying patch generation!
    try:
        patch_diff = generate_oracle_patch_in_worktree(
            proposal=proposal,
            instruction_md=instruction_md,
            test_feature_py=test_feature_py,
            repo_path=repo_path,
            base_commit=base_commit,
            context_engine=context_engine,
            llm=llm,
            max_prompt_tokens=max_prompt_tokens,
            attempt_salt="v1",
        )
    except RuntimeError as patch_err:
        err_str = str(patch_err)
        if any(
            hint in err_str
            for hint in (
                "SystemExit(",
                "missing 1 required positional argument",
                "unexpected keyword argument",
                "AttributeError",
                "catch_exceptions=False",
                "AssertionError",
            )
        ):
            test_feature_py = generate_test_feature_py(
                proposal=proposal,
                instruction_md=instruction_md,
                context_engine=context_engine,
                llm=llm,
                max_prompt_tokens=max_prompt_tokens,
                previous_test_code=test_feature_py,
                repair_feedback=(
                    "Local verification against Click 8.5.1 failed after 5 patch attempts, indicating a likely "
                    f"test-side Click API or expectation mismatch in test_feature.py:\n{err_str[:1600]}\n\n"
                    "Make ONLY minimal surgical fixes to the failing test calls/assertions above so they align "
                    "strictly with instruction.md and Click 8.5.1 conventions (preserve all passing tests and "
                    "ensure zero tests pass on unmodified Click 8.5.1)."
                ),
                attempt_salt="api_reconcile",
            )
            audit = audit_spec_to_test(
                instruction_md=instruction_md,
                test_feature_py=test_feature_py,
                llm=llm,
                cache_salt=f"{proposal.task_id}:api_reconcile",
            )
            patch_diff = generate_oracle_patch_in_worktree(
                proposal=proposal,
                instruction_md=instruction_md,
                test_feature_py=test_feature_py,
                repo_path=repo_path,
                base_commit=base_commit,
                context_engine=context_engine,
                llm=llm,
                max_prompt_tokens=max_prompt_tokens,
                attempt_salt="v2",
            )
        else:
            raise

    # Programmatically collect exact fail_to_pass node IDs against the patched worktree
    fail_to_pass = collect_nodeids_with_patch(
        test_code=test_feature_py,
        repo_path=repo_path,
        base_commit=base_commit,
        patch_diff=patch_diff,
    )

    return GeneratedTaskArtifacts(
        proposal=proposal,
        instruction_md=instruction_md,
        test_feature_py=test_feature_py,
        fail_to_pass=fail_to_pass,
        patch_diff=patch_diff,
        audit=audit,
    )


# ---------------------------------------------------------------------------
# Self-Healing Repair Helpers (called by verifier.py)
# ---------------------------------------------------------------------------


def repair_tests_for_nop_leak(
    artifacts: GeneratedTaskArtifacts,
    passing_nop_tests: list[str],
    repo_path: Path | str,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    retry_num: int,
    max_prompt_tokens: int = 4200,
) -> GeneratedTaskArtifacts:
    """Tighten test_feature.py so zero tests pass on unmodified base Click (`nop == 0.0`)."""
    feedback = (
        f"NOP_LEAK DETECTED: On unmodified Click 8.5.1 (before any patch), the following tests PASSED:\n"
        + "\n".join(f"- {nid}" for nid in passing_nop_tests)
        + "\nRewrite or tighten those test functions so EVERY SINGLE test in test_feature.py invokes the "
        "new API/parameter/behavior described in instruction.md and FAILS on unmodified Click 8.5.1. "
        "Keep every assertion strictly justified by instruction.md."
    )
    new_tests = generate_test_feature_py(
        proposal=artifacts.proposal,
        instruction_md=artifacts.instruction_md,
        context_engine=context_engine,
        llm=llm,
        max_prompt_tokens=max_prompt_tokens,
        previous_test_code=artifacts.test_feature_py,
        repair_feedback=feedback,
        attempt_salt=f"nop_heal_{retry_num}",
    )
    new_audit = audit_spec_to_test(
        instruction_md=artifacts.instruction_md,
        test_feature_py=new_tests,
        llm=llm,
        cache_salt=f"{artifacts.proposal.task_id}:nop_heal_{retry_num}",
    )
    new_f2p = collect_nodeids_with_patch(
        test_code=new_tests,
        repo_path=repo_path,
        base_commit=base_commit,
        patch_diff=artifacts.patch_diff,
    )
    return artifacts.model_copy(
        update={
            "test_feature_py": new_tests,
            "fail_to_pass": new_f2p,
            "audit": new_audit,
        }
    )


def harden_tests_for_surviving_mutants(
    task_id: str,
    proposal: FeatureProposal,
    instruction_md: str,
    test_feature_py: str,
    patch_diff: str,
    surviving_mutant_diffs: list[tuple[str, str, str]],
    repo_path: Path | str,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    max_prompt_tokens: int = 4200,
) -> tuple[str, list[str], SpecTestAuditReport]:
    """Add spec-justified tests targeting surviving behavioral mutants (keeps all existing tests)."""
    mut_summary = "\n\n".join(
        f"--- Surviving Mutant {mid} ({desc}) ---\n```diff\n{mdiff[:1400]}\n```"
        for mid, desc, mdiff in surviving_mutant_diffs
    )
    feedback = (
        "MUTATION TEST HARDENING:\n"
        "The following deliberately broken patch variant(s) SURVIVED (scored 1.0) because test_feature.py "
        "did not assert the affected documented behavior:\n"
        f"{mut_summary}\n\n"
        "KEEP all existing passing test_* functions intact and ADD 1–2 focused, independent test_* functions "
        "that exercise the documented behavior broken by the mutant(s) above (e.g., testing default parameter values "
        "without passing the argument explicitly, or testing explicit color=True/edge-case branches specified in instruction.md).\n"
        "STRICT RULES:\n"
        "1. Every new assertion MUST be explicitly justified by instruction.md.\n"
        "2. Every new test MUST fail on unmodified Click 8.5.1 (zero nop leaks) AND pass on the valid oracle patch."
    )
    hardened_py = generate_test_feature_py(
        proposal=proposal,
        instruction_md=instruction_md,
        context_engine=context_engine,
        llm=llm,
        max_prompt_tokens=max_prompt_tokens,
        previous_test_code=test_feature_py,
        repair_feedback=feedback,
        attempt_salt=f"mut_harden_{len(surviving_mutant_diffs)}",
    )
    new_audit = audit_spec_to_test(
        instruction_md=instruction_md,
        test_feature_py=hardened_py,
        llm=llm,
        cache_salt=f"{task_id}:mut_harden",
    )
    new_f2p = collect_nodeids_with_patch(
        test_code=hardened_py,
        repo_path=repo_path,
        base_commit=base_commit,
        patch_diff=patch_diff,
    )
    return hardened_py, new_f2p, new_audit


def repair_patch_from_tracebacks(
    artifacts: GeneratedTaskArtifacts,
    failure_class: str,
    compacted_tracebacks: str,
    repo_path: Path | str,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    retry_num: int,
    max_prompt_tokens: int = 4200,
) -> GeneratedTaskArtifacts:
    """Repair solution/patch.diff in a disposable worktree using Harbor pytest tracebacks."""
    feedback = (
        f"HARBOR VERIFICATION FAILURE ({failure_class}, retry #{retry_num}):\n"
        f"Previous patch.diff (failed inside Docker):\n```diff\n{artifacts.patch_diff[:2500]}\n```\n\n"
        f"Compacted pytest failure output:\n```\n{compacted_tracebacks}\n```\n\n"
        "Generate a clean, complete set of search-and-replace edits against the unmodified base source code "
        "that fixes all failures above AND preserves 100% backward compatibility with all existing Click tests."
    )
    new_patch = generate_oracle_patch_in_worktree(
        proposal=artifacts.proposal,
        instruction_md=artifacts.instruction_md,
        test_feature_py=artifacts.test_feature_py,
        repo_path=repo_path,
        base_commit=base_commit,
        context_engine=context_engine,
        llm=llm,
        max_prompt_tokens=max_prompt_tokens,
        extra_feedback=feedback,
        attempt_salt=f"heal_{failure_class}_{retry_num}",
    )
    return artifacts.model_copy(update={"patch_diff": new_patch})
