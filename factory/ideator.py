"""Diversity-enforced 5-subsystem feature ideator with programmatic AST + git history novelty gate."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from factory.context_engine import ContextEngine
from factory.llm import LLMClient
from factory.models import (
    FeatureProposal,
    NoveltyCheckResult,
    PromptChunk,
    RepoMap,
    SubsystemSpec,
)

# ---------------------------------------------------------------------------
# 5 Disjoint Architectural Subsystems for pallets/click (Zero File Overlap!)
# ---------------------------------------------------------------------------

CLICK_SUBSYSTEMS: list[SubsystemSpec] = [
    SubsystemSpec(
        slug="type_system",
        display_name="Type System (ParamType)",
        owned_files=["src/click/types.py"],
        description="Concrete parameter types: Choice, IntRange, FloatRange, DateTime, Path, Tuple, StringParamType, or a new ParamType subclass.",
        focus_hints=["Choice", "IntRange", "FloatRange", "DateTime", "Path", "Tuple", "StringParamType"],
    ),
    SubsystemSpec(
        slug="help_formatting",
        display_name="Help & Output Formatting",
        owned_files=["src/click/formatting.py"],
        description="HelpFormatter, definition lists, usage lines, text wrapping, section rendering, and option column layout.",
        focus_hints=["HelpFormatter", "wrap_text", "join_options", "measure_required_width"],
    ),
    SubsystemSpec(
        slug="core_context_env",
        display_name="Core Context, Command & Env Handling",
        owned_files=["src/click/core.py"],
        description="Context lifecycle, Command/Group resolution, Parameter/Option/Argument envvar/default/invocation handling.",
        focus_hints=["Context", "Command", "Group", "Parameter", "Option", "Argument"],
    ),
    SubsystemSpec(
        slug="shell_completion",
        display_name="Shell Completion",
        owned_files=["src/click/shell_completion.py"],
        description="CompletionItem metadata, ShellComplete orchestration, and Bash/Zsh/Fish completion formatting/filtering.",
        focus_hints=["CompletionItem", "ShellComplete", "BashComplete", "ZshComplete", "FishComplete"],
    ),
    SubsystemSpec(
        slug="testing_harness",
        display_name="CLI Testing Harness (CliRunner)",
        owned_files=["src/click/testing.py"],
        description="CliRunner invocation utilities, isolated filesystem, env/stdin capture, and Result inspection helpers.",
        focus_hints=["CliRunner", "Result"],
    ),
]

BACKUP_CLICK_SUBSYSTEMS: list[SubsystemSpec] = [
    SubsystemSpec(
        slug="terminal_ui",
        display_name="Terminal UI & Styling",
        owned_files=["src/click/termui.py"],
        description="Terminal styling (style/unstyle/secho), prompt/confirm helpers, progressbar, and formatting utilities.",
        focus_hints=["style", "unstyle", "secho", "prompt", "confirm", "progressbar"],
    ),
    SubsystemSpec(
        slug="parameter_decorators",
        display_name="Parameter & Command Decorators",
        owned_files=["src/click/decorators.py"],
        description="Declarative CLI parameter/command decorators (@option, @argument, @command, @group, pass_context).",
        focus_hints=["option", "argument", "command", "group", "pass_context", "make_pass_decorator"],
    ),
]

_BUGFIX_RE = re.compile(
    r"\b(fix(?:es|ing)?\s+(?:a\s+)?bug|bug\s*fix|regression|crash(?:es|ing)?|security\s+exploit|vulnerability)\b",
    re.IGNORECASE,
)
_NETWORK_RE = re.compile(
    r"\b(http://|https://|requests\.|urllib|socket|external\s+api|oauth|api\s+key|credentials?)\b",
    re.IGNORECASE,
)


def select_subsystems(repo_map: RepoMap, num_tasks: int = 5) -> list[SubsystemSpec]:
    """Select `num_tasks` disjoint subsystems present in RepoMap."""
    existing_paths = {m.rel_path for m in repo_map.modules}
    available: list[SubsystemSpec] = []
    for spec in [*CLICK_SUBSYSTEMS, *BACKUP_CLICK_SUBSYSTEMS]:
        valid_files = [f for f in spec.owned_files if f in existing_paths]
        if valid_files:
            available.append(spec.model_copy(update={"owned_files": valid_files}))

    # Dynamic fallback for non-Click repositories: pick top largest non-__init__ modules
    if len(available) < num_tasks:
        used_files = {f for s in available for f in s.owned_files}
        candidates = sorted(
            [
                m
                for m in repo_map.modules
                if m.rel_path not in used_files
                and not Path(m.rel_path).name.startswith("_")
                and m.line_count >= 50
            ],
            key=lambda m: m.line_count,
            reverse=True,
        )
        for mod in candidates:
            if len(available) >= num_tasks:
                break
            slug = Path(mod.rel_path).stem
            available.append(
                SubsystemSpec(
                    slug=slug,
                    display_name=f"Module {slug}",
                    owned_files=[mod.rel_path],
                    description=mod.docstring_summary or f"Public API in {mod.rel_path}",
                    focus_hints=[c.name for c in mod.classes[:5]] + [f.name for f in mod.functions[:5]],
                )
            )

    return available[:num_tasks]


def _normalize_identifier_stems(name: str) -> set[str]:
    """Normalize snake_case / CamelCase identifier tokens stripping negation prefixes (e.g. case_insensitive -> {case, sensitive})."""
    raw_parts = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\b)|\d+", name.replace("-", "_"))
    stems: set[str] = set()
    for part in raw_parts:
        low = part.lower()
        if low in ("no", "non", "not", "allow", "disallow", "enable", "disable", "use", "with", "is", "has"):
            continue
        for neg_prefix in ("insensitive", "invalid", "inactive"):
            if low == neg_prefix:
                low = low[2:]
        if low.startswith(("un", "in")) and len(low) >= 6:
            # e.g. insensitive -> sensitive, unordered -> ordered
            stems.add(low[2:])
        stems.add(low)
    return {s for s in stems if len(s) >= 3}


def _render_module_existing_api(repo_map: RepoMap, owned_files: list[str]) -> str:
    """Render a compact inventory of ALL existing public classes, __init__ params, and methods in owned_files."""
    lines: list[str] = []
    for rel in owned_files:
        mod = repo_map.module_by_path(rel)
        if mod is None:
            continue
        lines.append(f"# {rel} (existing public API — DO NOT duplicate or invert any parameter/method below)")
        for cls in mod.classes:
            if not cls.is_public:
                continue
            init_m = next((m for m in cls.methods if m.name == "__init__"), None)
            init_sig = init_m.signature if init_m else "()"
            pub_methods = [m.name for m in cls.methods if m.is_public][:16]
            lines.append(f"- class {cls.name}{init_sig} | methods: {', '.join(pub_methods)}")
        pub_fns = [f"{fn.name}{fn.signature}" for fn in mod.functions if fn.is_public][:20]
        if pub_fns:
            lines.append("- functions: " + "; ".join(pub_fns))
    return "\n".join(lines)


def check_proposal_novelty(
    proposal: FeatureProposal,
    subsystem: SubsystemSpec,
    repo_map: RepoMap,
    repo_path: Path | str,
    existing_proposals: list[FeatureProposal] = (),
) -> NoveltyCheckResult:
    """Programmatic Upstream Novelty & Scope Gate (AST + git history + cross-task disjointness)."""
    ast_collisions: list[str] = []
    git_hits: list[str] = []
    scope_violations: list[str] = []
    reasons: list[str] = []

    # 1) Scope checks: must stay strictly within subsystem's disjoint owned files
    owned_set = set(subsystem.owned_files)
    if not proposal.target_files:
        scope_violations.append("target_files is empty")
    for tf in proposal.target_files:
        if tf not in owned_set:
            scope_violations.append(
                f"Target file '{tf}' is outside subsystem '{subsystem.slug}' owned files {sorted(owned_set)}"
            )

    # Reject private underscore classes/functions as primary targets (must be public API)
    for sym in proposal.target_symbols:
        top = sym.split(".", 1)[0]
        if top.startswith("_"):
            scope_violations.append(
                f"Target symbol '{sym}' is private (starts with '_'). Target ONLY public Click APIs."
            )
        if sym in ("ParamType", "ParamType.__init__", "ParamType.convert"):
            scope_violations.append(
                f"Do not modify abstract base class '{sym}' (subclasses override convert() without calling super()). "
                "Target ONE concrete class (e.g. Choice, IntRange, DateTime, Path, StringParamType) or add a new ParamType subclass."
            )

    # Check against out-of-scope keywords (bugfixes, network/credentials)
    combined_text = f"{proposal.title}\n{proposal.summary}\n{proposal.public_api_contract}"
    if _BUGFIX_RE.search(proposal.title) or _BUGFIX_RE.search(proposal.summary):
        scope_violations.append("Proposal sounds like a bug fix rather than a new feature.")
    if _NETWORK_RE.search(combined_text):
        scope_violations.append("Proposal references network access or external credentials.")

    # Cross-task zero file & symbol overlap check
    prior_files = {f for p in existing_proposals for f in p.target_files}
    prior_symbols = {s for p in existing_proposals for s in p.target_symbols}
    prior_new_names = {n for p in existing_proposals for n in p.proposed_new_names}

    overlap_files = set(proposal.target_files) & prior_files
    if overlap_files:
        scope_violations.append(f"Overlaps files with earlier task(s): {sorted(overlap_files)}")
    overlap_syms = set(proposal.target_symbols) & prior_symbols
    if overlap_syms:
        scope_violations.append(f"Overlaps target symbols with earlier task(s): {sorted(overlap_syms)}")
    overlap_names = set(proposal.proposed_new_names) & prior_new_names
    if overlap_names:
        scope_violations.append(f"Reuses proposed new name(s) from earlier task: {sorted(overlap_names)}")

    # 2) AST Collision Check across owned module(s) and full RepoMap
    if not proposal.proposed_new_names:
        ast_collisions.append("proposed_new_names must list at least one newly introduced symbol/parameter.")

    # Gather all existing class/method/function/parameter names in target files & MRO
    target_class_names = {s.split(".", 1)[0] for s in proposal.target_symbols}
    existing_module_symbols: set[str] = set()
    existing_target_class_members: set[str] = set()
    existing_target_params: set[str] = set()

    for mod in repo_map.modules:
        if mod.rel_path in owned_set:
            for fn in mod.functions:
                existing_module_symbols.add(fn.name)
                if fn.name in target_class_names or fn.qualname in proposal.target_symbols:
                    existing_target_params.update(fn.param_names)
            for cls in mod.classes:
                existing_module_symbols.add(cls.name)
                if cls.name in target_class_names:
                    existing_target_class_members.update(cls.class_attributes)
                    for m in cls.methods:
                        existing_target_class_members.add(m.name)
                        if m.name == "__init__" or f"{cls.name}.{m.name}" in proposal.target_symbols:
                            existing_target_params.update(m.param_names)

    for raw_name in proposal.proposed_new_names:
        clean_name = raw_name.strip().lstrip("-")
        leaf = clean_name.split(".")[-1]
        if not leaf or len(leaf) < 2:
            continue
        if leaf in existing_module_symbols:
            ast_collisions.append(f"Proposed symbol '{leaf}' already exists at module level in {sorted(owned_set)}")
        if leaf in existing_target_class_members:
            ast_collisions.append(f"Proposed method/attribute '{leaf}' already exists on target class(es) {sorted(target_class_names)}")
        if leaf in existing_target_params:
            ast_collisions.append(f"Proposed parameter '{leaf}' already exists in target signature(s)")

        # Semantic stem/antonym collision check (e.g. catches `case_insensitive` vs existing `case_sensitive`)
        prop_stems = _normalize_identifier_stems(leaf)
        if len(prop_stems) >= 2:
            for existing_p in existing_target_params | existing_target_class_members:
                ex_stems = _normalize_identifier_stems(existing_p)
                if len(ex_stems) >= 2 and ex_stems.issubset(prop_stems):
                    ast_collisions.append(
                        f"Proposed name '{leaf}' semantically duplicates/inverts existing '{existing_p}' on target class"
                    )
                    break

    # 3) Git History Novelty Check (`git log --all -S <name>`)
    repo_root = Path(repo_path)
    for raw_name in proposal.proposed_new_names:
        leaf = raw_name.strip().split(".")[-1]
        # Only run exact pickaxe search on distinctive multi-word / identifier names (>= 6 chars)
        if len(leaf) < 6 or not re.match(r"^[A-Za-z_][A-Za-z0-9_]+$", leaf):
            continue
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "log", "--all", "-S", leaf, "--oneline", "-n", "3"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            # Verify whether the symbol actually appeared in src/click/ history
            src_proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "log",
                    "--all",
                    "-S",
                    leaf,
                    "--oneline",
                    "-n",
                    "3",
                    "--",
                    "src/click",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if src_proc.returncode == 0 and src_proc.stdout.strip():
                first_hit = src_proc.stdout.strip().splitlines()[0]
                git_hits.append(f"Symbol '{leaf}' appears in src/click git history: {first_hit}")

    reasons.extend(scope_violations)
    reasons.extend(ast_collisions)
    reasons.extend(git_hits)

    return NoveltyCheckResult(
        passed=not reasons,
        ast_collisions=ast_collisions,
        git_history_hits=git_hits,
        scope_violations=scope_violations,
        reasons=reasons,
    )


_IDEATOR_SYSTEM = """You are a principal Python library architect designing novel, realistic feature-development benchmark tasks for `pallets/click` (v8.5.1).

STRICT RULES:
1. Propose ONE substantive, clean, self-contained NEW FEATURE (not a bug fix, not already in Click, no external network/credentials).
2. The implementation MUST edit ONLY the assigned subsystem's owned file(s) so all 5 tasks have ZERO file/symbol overlap.
3. Preserve 100% backward compatibility with existing Click APIs and defaults (all 2,434 existing Click tests must keep passing!).
   - Any new optional parameter MUST default to preserving existing Click behavior (e.g. `False`, `None`, or a no-op default) — NEVER change existing default behavior!
4. Target ONLY PUBLIC classes/functions (never private `_Internal` classes). Expose the feature cleanly through existing public classes/functions in the assigned module (e.g. a new optional keyword parameter on an existing public class/method, a new public method on an existing public class, or a new public helper/class importable from that module). Do NOT require editing `src/click/__init__.py` or other modules!
5. Keep the feature well-scoped: target ONE concrete public class/function (NEVER abstract base class `ParamType`, whose subclasses override `convert()` without calling `super()`) OR add ONE brand-new standalone public class/helper in the assigned module. Implementable cleanly in ~25–75 lines of idiomatic Python with clear, deterministic behavior and at least 5 crisp, testable edge cases.
6. Every proposed new parameter/method/class name MUST be distinctive (snake_case or CamelCase, >= 6 chars) and NOT already exist in Click.
"""


def ideate_for_subsystem(
    task_id: str,
    subsystem: SubsystemSpec,
    repo_map: RepoMap,
    context_engine: ContextEngine,
    llm: LLMClient,
    repo_path: Path | str,
    existing_proposals: list[FeatureProposal] = (),
    max_attempts: int = 4,
    max_prompt_tokens: int = 3800,
    round_salt: str = "r1",
) -> tuple[FeatureProposal, NoveltyCheckResult]:
    """Generate one verified, novel, disjoint FeatureProposal for a subsystem."""
    existing_api_inventory = _render_module_existing_api(repo_map, subsystem.owned_files)
    repo_skeleton = context_engine.render_repo_map(
        focus_modules=subsystem.owned_files,
        query=" ".join(subsystem.focus_hints),
        max_tokens=min(1100, max_prompt_tokens // 3),
        include_private=False,
    )

    prior_summary = (
        "\n".join(
            f"- {p.task_id} [{p.subsystem_name}]: {p.title} (files={p.target_files}, new_names={p.proposed_new_names})"
            for p in existing_proposals
        )
        or "None yet."
    )

    rejection_feedback = ""
    last_proposal: FeatureProposal | None = None
    last_check: NoveltyCheckResult | None = None

    for attempt in range(1, max_attempts + 1):
        chunks = [
            PromptChunk(
                name="system_rules",
                content=_IDEATOR_SYSTEM,
                priority=100,
                pinned=True,
                section="static",
            ),
            PromptChunk(
                name="subsystem_assignment",
                content=(
                    f"TASK SLOT: {task_id}\n"
                    f"SUBSYSTEM: {subsystem.display_name} (slug='{subsystem.slug}')\n"
                    f"EXCLUSIVE OWNED FILES (edit ONLY these): {subsystem.owned_files}\n"
                    f"SUBSYSTEM FOCUS: {subsystem.description}\n"
                    f"KEY SYMBOLS IN SUBSYSTEM: {subsystem.focus_hints}\n\n"
                    f"ALREADY SELECTED TASKS (must be substantively different):\n{prior_summary}"
                ),
                priority=95,
                pinned=True,
                section="dynamic",
            ),
            PromptChunk(
                name="existing_api_inventory",
                content=f"EXISTING MODULE API INVENTORY (DO NOT DUPLICATE OR INVERT):\n{existing_api_inventory}",
                priority=92,
                pinned=True,
                section="dynamic",
            ),
            PromptChunk(
                name="pagerank_repo_map",
                content=f"COMPACT AST REPOSITORY MAP (focused on {subsystem.owned_files}):\n```python\n{repo_skeleton}\n```",
                priority=65,
                pinned=False,
                section="dynamic",
            ),
        ]
        if rejection_feedback:
            chunks.append(
                PromptChunk(
                    name="rejection_feedback",
                    content=(
                        f"PREVIOUS PROPOSAL REJECTED BY NOVELTY/SCOPE GATE (Attempt {attempt - 1}):\n"
                        f"{rejection_feedback}\n"
                        "Propose a completely fresh, non-colliding feature for this subsystem."
                    ),
                    priority=98,
                    pinned=True,
                    section="dynamic",
                )
            )

        packed = context_engine.budgeter.pack(chunks, max_tokens=max_prompt_tokens)
        proposal = llm.complete_structured(
            system_prompt=packed.static_prefix,
            user_prompt=packed.dynamic_payload,
            schema=FeatureProposal,
            temperature=0.55 if attempt == 1 else 0.75,
            max_tokens=1600,
            cache_salt=f"ideate:{task_id}:{subsystem.slug}:{round_salt}:a{attempt}",
            bypass_cache=(attempt > 1 or round_salt != "r1"),
        )
        # Normalize fixed slot metadata
        proposal = proposal.model_copy(
            update={
                "task_id": task_id,
                "subsystem_slug": subsystem.slug,
                "subsystem_name": subsystem.display_name,
            }
        )

        check = check_proposal_novelty(
            proposal=proposal,
            subsystem=subsystem,
            repo_map=repo_map,
            repo_path=repo_path,
            existing_proposals=list(existing_proposals),
        )
        last_proposal, last_check = proposal, check
        if check.passed:
            return proposal, check

        rejection_feedback = "\n".join(f"- {r}" for r in check.reasons)

    assert last_proposal is not None and last_check is not None
    raise RuntimeError(
        f"Failed to ideate a novel feature for {task_id} ({subsystem.slug}) after {max_attempts} attempts. "
        f"Last rejection reasons: {last_check.reasons}"
    )


def ideate_all_tasks(
    repo_map: RepoMap,
    context_engine: ContextEngine,
    llm: LLMClient,
    repo_path: Path | str,
    num_tasks: int = 5,
    max_prompt_tokens: int = 3800,
) -> list[FeatureProposal]:
    """Generate `num_tasks` substantively distinct, novelty-verified feature proposals."""
    subsystems = select_subsystems(repo_map, num_tasks=num_tasks)
    proposals: list[FeatureProposal] = []
    for idx, subsystem in enumerate(subsystems, start=1):
        task_id = f"task_{idx:02d}"
        proposal, _ = ideate_for_subsystem(
            task_id=task_id,
            subsystem=subsystem,
            repo_map=repo_map,
            context_engine=context_engine,
            llm=llm,
            repo_path=repo_path,
            existing_proposals=proposals,
            max_prompt_tokens=max_prompt_tokens,
        )
        proposals.append(proposal)
    return proposals
