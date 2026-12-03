"""Repository Analyzer: Git commit verification, Merkle-cached Python AST indexing, and RepoMap extraction."""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from factory.context_engine import MerkleASTCache, TokenCounter, compute_merkle_root
from factory.models import ClassDef, FunctionDef, ImportInfo, ModuleIndex, RepoMap
from factory.packager import render_dockerfile
from factory.worktree import DisposableWorktree, verify_clean_commit


def _first_doc_line(node: ast.AST) -> str:
    doc = ast.get_docstring(node, clean=True)
    if not doc:
        return ""
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:120]
    return ""


def _unparse_safe(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, list[str]]:
    """Build a compact, exact Python signature string and ordered parameter name list."""
    args = node.args
    parts: list[str] = []
    param_names: list[str] = []

    def fmt_arg(a: ast.arg, default: ast.expr | None = None) -> str:
        param_names.append(a.arg)
        s = a.arg
        if a.annotation is not None:
            s += f": {_unparse_safe(a.annotation)}"
        if default is not None:
            default_str = _unparse_safe(default)
            if len(default_str) > 32:
                default_str = "..."
            s += f" = {default_str}"
        return s

    all_pos = [*args.posonlyargs, *args.args]
    num_pos_defaults = len(args.defaults)
    pos_default_offset = len(all_pos) - num_pos_defaults

    for idx, arg in enumerate(all_pos):
        default = args.defaults[idx - pos_default_offset] if idx >= pos_default_offset else None
        parts.append(fmt_arg(arg, default))
        if args.posonlyargs and idx == len(args.posonlyargs) - 1:
            parts.append("/")

    if args.vararg is not None:
        param_names.append(args.vararg.arg)
        s = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            s += f": {_unparse_safe(args.vararg.annotation)}"
        parts.append(s)
    elif args.kwonlyargs:
        parts.append("*")

    for kwarg, kwdefault in zip(args.kwonlyargs, args.kw_defaults):
        parts.append(fmt_arg(kwarg, kwdefault))

    if args.kwarg is not None:
        param_names.append(args.kwarg.arg)
        s = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            s += f": {_unparse_safe(args.kwarg.annotation)}"
        parts.append(s)

    ret = f" -> {_unparse_safe(node.returns)}" if node.returns is not None else ""
    return f"({', '.join(parts)}){ret}", param_names


def _node_start_line(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> int:
    if node.decorator_list:
        return min(d.lineno for d in node.decorator_list)
    return node.lineno


def _collect_referenced_names(node: ast.AST) -> list[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            names.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.add(sub.attr)
    return sorted(names)


def _extract_exports(tree: ast.Module) -> list[str]:
    """Extract explicit __all__ entries, or public re-exports from __init__.py."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    if isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                        return [
                            elt.value
                            for elt in node.value.elts
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                        ]
    return []


def _parse_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    qual_prefix: str = "",
) -> FunctionDef:
    sig, param_names = _format_signature(node)
    qualname = f"{qual_prefix}.{node.name}" if qual_prefix else node.name
    is_public = not node.name.startswith("_")
    return FunctionDef(
        name=node.name,
        qualname=qualname,
        signature=sig,
        param_names=param_names,
        decorators=[_unparse_safe(d) for d in node.decorator_list],
        docstring_summary=_first_doc_line(node),
        start_line=_node_start_line(node),
        end_line=node.end_lineno or node.lineno,
        is_public=is_public,
        is_async=isinstance(node, ast.AsyncFunctionDef),
        referenced_names=_collect_referenced_names(node),
    )


def _parse_class(node: ast.ClassDef) -> ClassDef:
    methods: list[FunctionDef] = []
    class_attrs: list[str] = []
    for item in node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods.append(_parse_function(item, qual_prefix=node.name))
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            class_attrs.append(item.target.id)
        elif isinstance(item, ast.Assign):
            for tgt in item.targets:
                if isinstance(tgt, ast.Name):
                    class_attrs.append(tgt.id)

    return ClassDef(
        name=node.name,
        qualname=node.name,
        bases=[_unparse_safe(b) for b in node.bases],
        decorators=[_unparse_safe(d) for d in node.decorator_list],
        docstring_summary=_first_doc_line(node),
        start_line=_node_start_line(node),
        end_line=node.end_lineno or node.lineno,
        is_public=not node.name.startswith("_"),
        methods=methods,
        class_attributes=sorted(set(class_attrs)),
        referenced_names=_collect_referenced_names(node),
    )


def _rel_path_to_module_name(rel_path: str, package_root: str) -> str:
    p = Path(rel_path)
    root = Path(package_root)
    # Keep top package directory name (e.g. src/click/core.py -> click.core)
    pkg_parent = root.parent
    try:
        sub = p.relative_to(pkg_parent)
    except ValueError:
        sub = p
    parts = list(sub.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def parse_python_module(
    file_path: Path,
    rel_path: str,
    package_root: str,
    token_counter: TokenCounter,
    sha256: str,
) -> ModuleIndex:
    """Parse a single Python source file into a structured ModuleIndex."""
    source = file_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_path)

    imports: list[ImportInfo] = []
    classes: list[ClassDef] = []
    functions: list[FunctionDef] = []
    constants: list[str] = []

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(
                    ImportInfo(module=alias.name, names=[], level=0, line=node.lineno)
                )
        elif isinstance(node, ast.ImportFrom):
            imports.append(
                ImportInfo(
                    module=node.module or "",
                    names=[alias.name for alias in node.names],
                    level=node.level,
                    line=node.lineno,
                )
            )
        elif isinstance(node, ast.ClassDef):
            classes.append(_parse_class(node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(_parse_function(node))
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id != "__all__":
                    constants.append(tgt.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            constants.append(node.target.id)

    exports = _extract_exports(tree)
    # In __init__.py files without __all__, imported symbols form the top-level public API
    if not exports and Path(rel_path).name == "__init__.py":
        inferred: set[str] = set()
        for imp in imports:
            for name in imp.names:
                if name != "*" and not name.startswith("_"):
                    inferred.add(name)
        for cls in classes:
            if cls.is_public:
                inferred.add(cls.name)
        for fn in functions:
            if fn.is_public:
                inferred.add(fn.name)
        exports = sorted(inferred)

    return ModuleIndex(
        rel_path=rel_path,
        module_name=_rel_path_to_module_name(rel_path, package_root),
        sha256=sha256,
        line_count=len(source.splitlines()),
        char_count=len(source),
        raw_token_count=token_counter.count(source),
        docstring_summary=_first_doc_line(tree),
        exports=exports,
        imports=imports,
        classes=classes,
        functions=functions,
        top_level_constants=sorted(set(constants)),
        referenced_names=_collect_referenced_names(tree),
    )


def analyze_repository(
    repo_path: Path | str,
    base_commit: str,
    package_root: str = "src/click",
    cache_db_path: Path | str | None = ".factory_cache/ast_index.sqlite",
    token_counter: TokenCounter | None = None,
) -> RepoMap:
    """Analyze a Python repository at an exact commit inside a clean disposable Git worktree."""
    repo_path = Path(repo_path).resolve()
    resolved_commit = verify_clean_commit(repo_path, base_commit)
    counter = token_counter or TokenCounter()
    cache = MerkleASTCache(cache_db_path) if cache_db_path is not None else None

    with DisposableWorktree(repo_path, resolved_commit) as wt:
        pkg_dir = wt.path / package_root
        if not pkg_dir.exists():
            raise FileNotFoundError(
                f"Package root '{package_root}' not found in {repo_path}@{resolved_commit}"
            )

        py_files = sorted(pkg_dir.rglob("*.py"))
        file_hashes: dict[str, str] = {}
        modules: list[ModuleIndex] = []
        cache_hits = 0
        cache_misses = 0

        for py_file in py_files:
            rel_path = py_file.relative_to(wt.path).as_posix()
            digest = hashlib.sha256(py_file.read_bytes()).hexdigest()
            file_hashes[rel_path] = digest

            cached = cache.get(rel_path, digest) if cache is not None else None
            if cached is not None:
                modules.append(cached)
                cache_hits += 1
            else:
                mod = parse_python_module(
                    file_path=py_file,
                    rel_path=rel_path,
                    package_root=package_root,
                    token_counter=counter,
                    sha256=digest,
                )
                if cache is not None:
                    cache.put(mod)
                modules.append(mod)
                cache_misses += 1

    merkle_root = compute_merkle_root(file_hashes)

    # Identify top-level package exports from `<package_root>/__init__.py`
    init_rel = (Path(package_root) / "__init__.py").as_posix()
    public_exports: list[str] = []
    for mod in modules:
        if mod.rel_path == init_rel:
            public_exports = list(mod.exports)
            break

    return RepoMap(
        repo_path=str(repo_path),
        base_commit=resolved_commit,
        package_root=package_root,
        merkle_root=merkle_root,
        total_files=len(modules),
        total_lines=sum(m.line_count for m in modules),
        total_raw_tokens=sum(m.raw_token_count for m in modules),
        cache_hits=cache_hits,
        cache_misses=cache_misses,
        public_exports=public_exports,
        modules=modules,
    )


_HARVEST_SCRIPT = r"""
import json, sys, pytest

class Recorder:
    def __init__(self):
        self.passed = []
        self.failed = []
        self.skipped = []

    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            if report.passed:
                self.passed.append(report.nodeid)
            elif report.failed:
                self.failed.append(report.nodeid)
        elif report.when in ("setup", "teardown") and report.failed:
            self.failed.append(report.nodeid)
        elif report.when == "setup" and report.skipped:
            self.skipped.append(report.nodeid)

rec = Recorder()
rc = int(pytest.main(["/app/tests", "--rootdir=/app", "-q", "--tb=short", "--no-header"], plugins=[rec]))
print("HARVEST_JSON_BEGIN")
print(json.dumps({"rc": rc, "passed": sorted(set(rec.passed)), "failed": sorted(set(rec.failed)), "skipped_count": len(set(rec.skipped))}))
print("HARVEST_JSON_END")
"""


def harvest_pass_to_pass_in_docker(
    base_commit: str,
    cache_dir: Path | str = ".factory_cache",
    image_tag: str = "coding-factory-click-base:8.5.1",
    repo_path: Path | str | None = None,
    use_offline_bundle: bool = False,
    force_refresh: bool = False,
) -> list[str]:
    """Build the canonical task Docker image and harvest verified baseline pass_to_pass pytest node IDs."""
    dockerfile_text = render_dockerfile(
        base_commit=base_commit,
        use_offline_bundle=use_offline_bundle,
    )
    df_hash = hashlib.sha256(dockerfile_text.encode("utf-8")).hexdigest()[:16]
    cache_path = Path(cache_dir) / f"pass_to_pass_{base_commit[:12]}_{df_hash}.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    if cache_path.is_file() and not force_refresh:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(cached, list) and cached:
            return cached

    with tempfile.TemporaryDirectory(prefix="factory_docker_base_") as tmp:
        ctx_dir = Path(tmp)
        (ctx_dir / "Dockerfile").write_text(dockerfile_text, encoding="utf-8")
        if use_offline_bundle and repo_path is not None:
            subprocess.run(
                ["git", "-C", str(repo_path), "bundle", "create", str(ctx_dir / "repo.bundle"), base_commit],
                check=True,
                capture_output=True,
                text=True,
            )

        build = subprocess.run(
            ["docker", "build", "-t", image_tag, str(ctx_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if build.returncode != 0:
            raise RuntimeError(
                f"Failed to build base Docker image {image_tag}:\n{build.stdout[-1500:]}\n{build.stderr[-1500:]}"
            )

    run = subprocess.run(
        ["docker", "run", "--rm", "-w", "/app", image_tag, "python3", "-c", _HARVEST_SCRIPT],
        capture_output=True,
        text=True,
        check=False,
    )
    if run.returncode != 0 or "HARVEST_JSON_BEGIN" not in run.stdout:
        raise RuntimeError(
            f"Baseline pytest harvest inside Docker failed (rc={run.returncode}):\n"
            f"{run.stdout[-1500:]}\n{run.stderr[-1500:]}"
        )

    payload_str = run.stdout.split("HARVEST_JSON_BEGIN", 1)[1].split("HARVEST_JSON_END", 1)[0].strip()
    data = json.loads(payload_str)
    if data["failed"]:
        raise RuntimeError(
            f"Baseline pytest suite at {base_commit} has failing tests inside Docker: {data['failed'][:10]}"
        )
    passed: list[str] = data["passed"]
    if not passed:
        raise RuntimeError("Baseline pytest harvest returned 0 passing tests!")

    cache_path.write_text(json.dumps(passed, indent=2) + "\n", encoding="utf-8")
    return passed

