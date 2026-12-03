"""Automated Mutation Tester: surgical diff-targeted Python AST mutator + LLM fallback + Harbor oracle runner."""

from __future__ import annotations

import ast
import copy
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from factory.auditor import parse_diff_changed_lines
from factory.llm import LLMClient
from factory.models import EditOperation, MutantResult, PatchEditBundle
from factory.verifier import run_harbor
from factory.worktree import DisposableWorktree


@dataclass
class _CandidateMutation:
    operator: str
    description: str
    rel_path: str
    line: int
    start_offset: int
    end_offset: int
    replacement: str


def _line_col_to_offset(source: str, lineno: int, col_offset: int) -> int:
    """Convert 1-based lineno + UTF-8 byte col_offset from Python AST into str char index."""
    lines = source.splitlines(keepends=True)
    prefix_chars = sum(len(lines[i]) for i in range(lineno - 1))
    line_bytes = lines[lineno - 1].encode("utf-8")
    col_chars = len(line_bytes[:col_offset].decode("utf-8"))
    return prefix_chars + col_chars


def _is_docstring_expr(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _contains_raise(stmts: list[ast.stmt]) -> bool:
    return any(isinstance(s, ast.Raise) for s in stmts)


def _discover_ast_mutations(
    rel_path: str,
    source: str,
    changed_lines: set[int],
) -> list[_CandidateMutation]:
    """Find syntactically valid, behavioral AST mutation sites strictly on diff-changed lines."""
    tree = ast.parse(source, filename=rel_path)

    # Collect annotation nodes & docstring nodes so we never generate equivalent/non-executable mutants
    skip_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.returns is not None:
                for sub in ast.walk(node.returns):
                    skip_nodes.add(id(sub))
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                if arg.annotation is not None:
                    for sub in ast.walk(arg.annotation):
                        skip_nodes.add(id(sub))
            if node.args.vararg and node.args.vararg.annotation:
                for sub in ast.walk(node.args.vararg.annotation):
                    skip_nodes.add(id(sub))
            if node.args.kwarg and node.args.kwarg.annotation:
                for sub in ast.walk(node.args.kwarg.annotation):
                    skip_nodes.add(id(sub))
            if node.body and _is_docstring_expr(node.body[0]):
                for sub in ast.walk(node.body[0]):
                    skip_nodes.add(id(sub))
        elif isinstance(node, (ast.ClassDef, ast.Module)):
            if node.body and _is_docstring_expr(node.body[0]):
                for sub in ast.walk(node.body[0]):
                    skip_nodes.add(id(sub))
        elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
            for sub in ast.walk(node.annotation):
                skip_nodes.add(id(sub))

    candidates: list[_CandidateMutation] = []

    def add_candidate(operator: str, desc: str, target: ast.AST, replacement: str) -> None:
        if id(target) in skip_nodes:
            return
        lineno = getattr(target, "lineno", None)
        col = getattr(target, "col_offset", None)
        end_lineno = getattr(target, "end_lineno", None)
        end_col = getattr(target, "end_col_offset", None)
        if None in (lineno, col, end_lineno, end_col):
            return
        if not any(lineno <= ln <= end_lineno for ln in changed_lines):
            return
        s_off = _line_col_to_offset(source, lineno, col)
        e_off = _line_col_to_offset(source, end_lineno, end_col)
        if source[s_off:e_off] == replacement:
            return
        mutated = source[:s_off] + replacement + source[e_off:]
        try:
            ast.parse(mutated, filename=rel_path)
        except SyntaxError:
            return
        candidates.append(
            _CandidateMutation(
                operator=operator,
                description=desc,
                rel_path=rel_path,
                line=lineno,
                start_offset=s_off,
                end_offset=e_off,
                replacement=replacement,
            )
        )

    cmp_flip_map = {
        ast.Eq: ast.NotEq(),
        ast.NotEq: ast.Eq(),
        ast.Lt: ast.GtE(),
        ast.LtE: ast.Gt(),
        ast.Gt: ast.LtE(),
        ast.GtE: ast.Lt(),
        ast.In: ast.NotIn(),
        ast.NotIn: ast.In(),
        ast.Is: ast.IsNot(),
        ast.IsNot: ast.Is(),
    }

    for node in ast.walk(tree):
        if id(node) in skip_nodes:
            continue

        # 1) Remove edge-case validation guard (`if ...: raise ...`)
        if isinstance(node, ast.If) and _contains_raise(node.body) and not node.orelse:
            add_candidate(
                "remove_validation_guard",
                f"Disable validation guard raising exception at line {node.lineno}",
                node.test,
                "False",
            )

        # 2) Invert conditional branch (`if cond:` -> `if not (cond):`)
        if isinstance(node, ast.If):
            orig_test = ast.unparse(node.test)
            # Skip `if t.TYPE_CHECKING:` guards
            if "TYPE_CHECKING" not in orig_test:
                add_candidate(
                    "invert_conditional",
                    f"Invert conditional `if {orig_test[:40]}` at line {node.lineno}",
                    node.test,
                    f"(not ({orig_test}))",
                )

        # 3) Flip comparison operator
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            op_type = type(node.ops[0])
            if op_type in cmp_flip_map:
                flipped = copy.deepcopy(node)
                flipped.ops = [cmp_flip_map[op_type]]
                add_candidate(
                    "flip_comparison",
                    f"Flip comparison operator `{op_type.__name__}` at line {node.lineno}",
                    node,
                    f"({ast.unparse(flipped)})",
                )

        # 4) Flip boolean operator (`and` <-> `or`)
        if isinstance(node, ast.BoolOp):
            flipped_bool = copy.deepcopy(node)
            flipped_bool.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
            add_candidate(
                "flip_bool_op",
                f"Flip boolean `{type(node.op).__name__}` at line {node.lineno}",
                node,
                f"({ast.unparse(flipped_bool)})",
            )

        # 5) Corrupt non-None return statement (`return x` -> `return None`)
        if isinstance(node, ast.Return) and node.value is not None:
            if not (isinstance(node.value, ast.Constant) and node.value.value is None):
                add_candidate(
                    "corrupt_return",
                    f"Corrupt return value to `None` at line {node.lineno}",
                    node.value,
                    "None",
                )

        # 6) Flip boolean constant (`True` <-> `False`) inside executable statements
        if isinstance(node, ast.Constant) and isinstance(node.value, bool):
            add_candidate(
                "flip_bool_literal",
                f"Flip boolean literal `{node.value}` -> `{not node.value}` at line {node.lineno}",
                node,
                str(not node.value),
            )

        # 7) Perturb arithmetic binary op (`+` <-> `-`)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
            flipped_bin = copy.deepcopy(node)
            flipped_bin.op = ast.Sub() if isinstance(node.op, ast.Add) else ast.Add()
            add_candidate(
                "flip_arithmetic",
                f"Flip arithmetic `{type(node.op).__name__}` at line {node.lineno}",
                node,
                f"({ast.unparse(flipped_bin)})",
            )

    return candidates


def _select_diverse_mutations(
    candidates: list[_CandidateMutation],
    count: int = 3,
) -> list[_CandidateMutation]:
    """Select up to `count` diverse mutations spreading across operator types and distinct lines."""
    # Prefer high-signal behavioral operators first
    op_priority = {
        "remove_validation_guard": 0,
        "invert_conditional": 1,
        "flip_comparison": 2,
        "corrupt_return": 3,
        "flip_bool_op": 4,
        "flip_bool_literal": 5,
        "flip_arithmetic": 6,
    }
    ordered = sorted(candidates, key=lambda c: (op_priority.get(c.operator, 99), c.line))

    selected: list[_CandidateMutation] = []
    used_ops: set[str] = set()
    used_lines: set[tuple[str, int]] = set()

    # Pass 1: distinct operator AND distinct line
    for cand in ordered:
        if len(selected) >= count:
            break
        if cand.operator not in used_ops and (cand.rel_path, cand.line) not in used_lines:
            selected.append(cand)
            used_ops.add(cand.operator)
            used_lines.add((cand.rel_path, cand.line))

    # Pass 2: distinct line (allow repeating operator if needed)
    for cand in ordered:
        if len(selected) >= count:
            break
        if (cand.rel_path, cand.line) not in used_lines:
            selected.append(cand)
            used_lines.add((cand.rel_path, cand.line))

    # Pass 3: any remaining distinct candidate
    for cand in ordered:
        if len(selected) >= count:
            break
        if cand not in selected:
            selected.append(cand)

    return selected


def generate_mutant_patches(
    repo_path: Path | str,
    base_commit: str,
    oracle_patch_diff: str,
    *,
    num_mutants: int = 3,
    llm: LLMClient | None = None,
) -> list[tuple[str, str, str, int | None, str]]:
    """Generate `num_mutants` deliberately broken variants of oracle_patch_diff.

    Returns list of tuples: (operator, description, target_file, target_line, mutant_patch_diff).
    """
    changed_by_file = parse_diff_changed_lines(oracle_patch_diff)
    if not changed_by_file:
        return []

    mutants: list[tuple[str, str, str, int | None, str]] = []
    seen_diffs: set[str] = {oracle_patch_diff.strip()}

    with DisposableWorktree(repo_path, base_commit) as wt:
        # Apply oracle patch once to obtain the patched Python AST
        apply_proc = subprocess.run(
            ["git", "-C", str(wt.path), "apply", "--whitespace=nowarn", "-"],
            input=oracle_patch_diff,
            capture_output=True,
            text=True,
            check=False,
        )
        if apply_proc.returncode != 0:
            raise RuntimeError(f"Mutator could not apply oracle patch.diff: {apply_proc.stderr}")

        patched_sources: dict[str, str] = {}
        all_candidates: list[_CandidateMutation] = []
        for rel_path, changed_lines in changed_by_file.items():
            fpath = wt.path / rel_path
            if fpath.is_file() and rel_path.endswith(".py"):
                src = fpath.read_text(encoding="utf-8")
                patched_sources[rel_path] = src
                all_candidates.extend(_discover_ast_mutations(rel_path, src, changed_lines))

        chosen = _select_diverse_mutations(all_candidates, count=num_mutants * 2)

        for cand in chosen:
            if len(mutants) >= num_mutants:
                break
            orig_src = patched_sources[cand.rel_path]
            mutated_src = (
                orig_src[: cand.start_offset]
                + cand.replacement
                + orig_src[cand.end_offset :]
            )
            fpath = wt.path / cand.rel_path
            fpath.write_text(mutated_src, encoding="utf-8")
            try:
                mutant_diff = wt.export_patch()
            finally:
                # Restore patched source for next mutant
                fpath.write_text(orig_src, encoding="utf-8")

            if not mutant_diff.strip() or mutant_diff.strip() in seen_diffs:
                continue

            # Verify mutant diff applies cleanly to unmodified base commit
            with DisposableWorktree(repo_path, base_commit) as check_wt:
                ok, _ = check_wt.check_patch(mutant_diff)
                if not ok:
                    continue

            seen_diffs.add(mutant_diff.strip())
            mutants.append((cand.operator, cand.description, cand.rel_path, cand.line, mutant_diff))

        # Semantic LLM fallback if AST discovery yielded fewer than num_mutants
        if len(mutants) < num_mutants and llm is not None:
            needed = num_mutants - len(mutants)
            for idx in range(needed):
                try:
                    bundle = llm.complete_structured(
                        system_prompt=(
                            "You are a mutation testing engine. Introduce ONE subtle, syntactically valid "
                            "behavioral bug (e.g., omit an edge-case check, return wrong value, skip normalization) "
                            "into the newly added code shown in the diff. Return a PatchEditBundle."
                        ),
                        user_prompt=(
                            f"Oracle patch:\n```diff\n{oracle_patch_diff[:3000]}\n```\n"
                            f"Target files: {sorted(patched_sources.keys())}\n"
                            f"Generate mutant #{idx + 1} distinct from previous mutants."
                        ),
                        schema=PatchEditBundle,
                        temperature=0.6,
                        max_tokens=1000,
                        cache_salt=f"llm_mutant:{hash(oracle_patch_diff)}:{idx}",
                    )
                    modified_files: list[str] = []
                    applied_ok = True
                    for op in bundle.edits:
                        rel = op.file.strip().lstrip("./")
                        if rel not in patched_sources:
                            applied_ok = False
                            break
                        cur = (wt.path / rel).read_text(encoding="utf-8")
                        if cur.count(op.search) != 1:
                            applied_ok = False
                            break
                        nxt = cur.replace(op.search, op.replace, 1)
                        ast.parse(nxt, filename=rel)
                        (wt.path / rel).write_text(nxt, encoding="utf-8")
                        modified_files.append(rel)
                    if applied_ok and modified_files:
                        mdiff = wt.export_patch()
                        if mdiff.strip() and mdiff.strip() not in seen_diffs:
                            seen_diffs.add(mdiff.strip())
                            mutants.append(
                                (
                                    "llm_semantic_bug",
                                    bundle.rationale or f"LLM behavioral mutant #{idx + 1}",
                                    modified_files[0],
                                    None,
                                    mdiff,
                                )
                            )
                except Exception:
                    pass
                finally:
                    for rel, orig_src in patched_sources.items():
                        (wt.path / rel).write_text(orig_src, encoding="utf-8")

    return mutants


def run_mutation_suite_for_task(
    task_id: str,
    task_dir: Path | str,
    logs_dir: Path | str,
    repo_path: Path | str,
    base_commit: str,
    *,
    num_mutants: int = 3,
    harbor_bin: str = "harbor",
    llm: LLMClient | None = None,
) -> list[MutantResult]:
    """Generate 2-3 broken patch variants for an accepted task and verify Harbor oracle reward < 1.0."""
    task_path = Path(task_dir).resolve()
    mutants_log_root = Path(logs_dir).resolve()
    mutants_log_root.mkdir(parents=True, exist_ok=True)

    oracle_patch = (task_path / "solution" / "patch.diff").read_text(encoding="utf-8")
    generated = generate_mutant_patches(
        repo_path=repo_path,
        base_commit=base_commit,
        oracle_patch_diff=oracle_patch,
        num_mutants=num_mutants,
        llm=llm,
    )

    results: list[MutantResult] = []
    for idx, (operator, desc, target_file, target_line, mutant_diff) in enumerate(generated, start=1):
        mutant_id = f"{task_id}_m{idx}"
        mutant_log_dir = mutants_log_root / mutant_id
        mutant_log_dir.mkdir(parents=True, exist_ok=True)
        # Save the mutant diff alongside the Harbor logs for auditability
        (mutant_log_dir / "mutant.diff").write_text(mutant_diff, encoding="utf-8")

        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix=f"factory_mut_{mutant_id}_") as tmp:
            mut_task_dir = Path(tmp) / task_id
            shutil.copytree(task_path, mut_task_dir)
            (mut_task_dir / "solution" / "patch.diff").write_text(mutant_diff, encoding="utf-8")

            # Use --delete on temporary mutant containers to conserve host disk while preserving all logs
            run_res = run_harbor(
                task_dir=mut_task_dir,
                agent="oracle",
                output_dir=mutant_log_dir / "harbor_oracle",
                harbor_bin=harbor_bin,
                no_delete=False,
            )

        dur = round(time.perf_counter() - t0, 2)
        if run_res.reward is None:
            status = "ERROR"
        elif run_res.reward < 1.0:
            status = "KILLED"
        else:
            status = "SURVIVED"

        results.append(
            MutantResult(
                task_id=task_id,
                mutant_id=mutant_id,
                operator=operator,
                description=desc,
                target_file=target_file,
                target_line=target_line,
                oracle_reward=run_res.reward,
                status=status,
                log_dir=str(mutant_log_dir),
                command=run_res.command,
                duration_sec=dur,
            )
        )

    return results
