"""Typed Pydantic v2 data models for the Automated Coding Task Factory."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Repository Analysis & Context Models
# ---------------------------------------------------------------------------


class FunctionDef(BaseModel):
    """AST metadata for a function or class method."""

    name: str
    qualname: str
    signature: str
    param_names: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)
    docstring_summary: str = ""
    start_line: int
    end_line: int
    is_public: bool = True
    is_async: bool = False
    referenced_names: list[str] = Field(default_factory=list)


class ClassDef(BaseModel):
    """AST metadata for a class definition."""

    name: str
    qualname: str
    bases: list[str] = Field(default_factory=list)
    decorators: list[str] = Field(default_factory=list)
    docstring_summary: str = ""
    start_line: int
    end_line: int
    is_public: bool = True
    methods: list[FunctionDef] = Field(default_factory=list)
    class_attributes: list[str] = Field(default_factory=list)
    referenced_names: list[str] = Field(default_factory=list)


class ImportInfo(BaseModel):
    """Structured import statement inside a Python module."""

    module: str
    names: list[str] = Field(default_factory=list)
    level: int = 0
    line: int


class ModuleIndex(BaseModel):
    """Complete AST summary of a single Python source file."""

    rel_path: str
    module_name: str
    sha256: str
    line_count: int
    char_count: int
    raw_token_count: int
    docstring_summary: str = ""
    exports: list[str] = Field(default_factory=list)
    imports: list[ImportInfo] = Field(default_factory=list)
    classes: list[ClassDef] = Field(default_factory=list)
    functions: list[FunctionDef] = Field(default_factory=list)
    top_level_constants: list[str] = Field(default_factory=list)
    referenced_names: list[str] = Field(default_factory=list)


class RepoMap(BaseModel):
    """Merkle-fingerprinted structural map of an analyzed Python repository."""

    repo_path: str
    base_commit: str
    package_root: str
    merkle_root: str
    total_files: int
    total_lines: int
    total_raw_tokens: int
    cache_hits: int = 0
    cache_misses: int = 0
    public_exports: list[str] = Field(default_factory=list)
    modules: list[ModuleIndex] = Field(default_factory=list)

    def module_by_path(self, rel_path: str) -> ModuleIndex | None:
        for mod in self.modules:
            if mod.rel_path == rel_path:
                return mod
        return None

    def module_by_name(self, module_name: str) -> ModuleIndex | None:
        for mod in self.modules:
            if mod.module_name == module_name:
                return mod
        return None


class PromptChunk(BaseModel):
    """Atomic prompt component with @vscode/prompt-tsx-inspired priority semantics."""

    name: str
    content: str
    priority: int = 50
    pinned: bool = False
    section: Literal["static", "dynamic"] = "dynamic"
    group: str | None = None


class PackedPrompt(BaseModel):
    """Result of priority-based prompt packing."""

    static_prefix: str
    dynamic_payload: str
    full_text: str
    budget_tokens: int
    used_tokens: int
    static_tokens: int
    dynamic_tokens: int
    included_chunks: list[str] = Field(default_factory=list)
    pruned_chunks: list[str] = Field(default_factory=list)


class ContextSlice(BaseModel):
    """AST-zoomed excerpt of a source file focused on target symbols."""

    rel_path: str
    target_symbols: list[str]
    content: str
    raw_file_tokens: int
    sliced_tokens: int
    reduction_pct: float
    included_line_ranges: list[tuple[int, int]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Ideation, Generation, Auditing, Verification & Mutation Models
# ---------------------------------------------------------------------------


class SubsystemSpec(BaseModel):
    """Disjoint subsystem definition owning exclusive source files."""

    slug: str
    display_name: str
    owned_files: list[str]
    description: str
    focus_hints: list[str] = Field(default_factory=list)


class FeatureProposal(BaseModel):
    """Structured feature-development task proposal returned by the ideator."""

    task_id: str
    subsystem_slug: str
    subsystem_name: str
    title: str
    summary: str
    target_files: list[str]
    target_symbols: list[str] = Field(
        description="Existing symbols to extend (e.g. 'Choice.__init__', 'HelpFormatter.write_dl')."
    )
    proposed_new_names: list[str] = Field(
        description="All newly introduced parameter, method, class, or attribute names."
    )
    public_api_contract: str
    edge_cases: list[str] = Field(min_length=3)
    error_behavior: str
    why_feature_not_bugfix: str


class NoveltyCheckResult(BaseModel):
    """Result of programmatic AST + git history novelty verification."""

    passed: bool
    ast_collisions: list[str] = Field(default_factory=list)
    git_history_hits: list[str] = Field(default_factory=list)
    scope_violations: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class EditOperation(BaseModel):
    """Single validated search-and-replace block inside a target repository file."""

    file: str
    search: str
    replace: str


class PatchEditBundle(BaseModel):
    """Structured list of search-and-replace edits produced by the generator."""

    rationale: str = ""
    edits: list[EditOperation] = Field(min_length=1)


class LeakageCheckResult(BaseModel):
    """Result of static leakage audit on instruction.md."""

    passed: bool
    violations: list[str] = Field(default_factory=list)


class AssertionAuditItem(BaseModel):
    """Traceability record mapping one test function in test_feature.py to instruction.md."""

    test_name: str
    justified: bool
    spec_quote: str = ""
    quote_verified_in_spec: bool = False
    issue: str = ""


class SpecTestAuditReport(BaseModel):
    """Full Spec-to-Test traceability and leakage audit output."""

    leakage: LeakageCheckResult
    items: list[AssertionAuditItem] = Field(default_factory=list)
    total_tests: int = 0
    justified_tests: int = 0
    passed: bool = False


class GeneratedTaskArtifacts(BaseModel):
    """In-memory bundle of artifacts generated for a single task before/after packaging."""

    proposal: FeatureProposal
    instruction_md: str
    test_feature_py: str
    fail_to_pass: list[str]
    patch_diff: str
    audit: SpecTestAuditReport


FailureClass = Literal[
    "NONE",
    "NOP_LEAK",
    "REGRESSION_BREAK",
    "ORACLE_FAIL",
    "ENV_CRASH",
]


class HarborRunResult(BaseModel):
    """Parsed result from a single `harbor run` execution."""

    agent: Literal["nop", "oracle"]
    command: list[str]
    exit_code: int
    output_dir: str
    reward: float | None = None
    trial_dir: str | None = None
    reward_file: str | None = None
    details_file: str | None = None
    f2p_passed: list[str] = Field(default_factory=list)
    f2p_failed: list[str] = Field(default_factory=list)
    p2p_failed: list[str] = Field(default_factory=list)
    failure_excerpt: str = ""
    stdout_tail: str = ""
    stderr_tail: str = ""
    duration_sec: float = 0.0


class AttemptTelemetry(BaseModel):
    """Telemetry for a single verification + self-healing cycle."""

    attempt: int
    nop_result: HarborRunResult | None = None
    oracle_result: HarborRunResult | None = None
    failure_class: FailureClass = "NONE"
    repair_action: str = ""
    duration_sec: float = 0.0


class MutantResult(BaseModel):
    """Outcome of running Harbor oracle against one deliberately broken patch mutant."""

    task_id: str
    mutant_id: str
    operator: str
    description: str
    target_file: str
    target_line: int | None = None
    oracle_reward: float | None = None
    status: Literal["KILLED", "SURVIVED", "ERROR"] = "ERROR"
    log_dir: str = ""
    command: list[str] = Field(default_factory=list)
    duration_sec: float = 0.0


class TaskDiversityEntry(BaseModel):
    """Extracted modified files and AST symbols for cross-task overlap audit."""

    task_id: str
    subsystem_name: str
    title: str
    modified_files: list[str] = Field(default_factory=list)
    modified_symbols: list[str] = Field(default_factory=list)


class TaskTelemetry(BaseModel):
    """Complete verification, audit, diversity, and mutation record for one task."""

    task_id: str
    task_dir: str
    subsystem_slug: str
    subsystem_name: str
    title: str
    accepted: bool = False
    retries_used: int = 0
    manual_fixes: int = 0
    final_nop_reward: float | None = None
    final_oracle_reward: float | None = None
    f2p_count: int = 0
    p2p_count: int = 0
    audit: SpecTestAuditReport | None = None
    attempts: list[AttemptTelemetry] = Field(default_factory=list)
    mutants: list[MutantResult] = Field(default_factory=list)
    modified_files: list[str] = Field(default_factory=list)
    modified_symbols: list[str] = Field(default_factory=list)


class FactoryRunSummary(BaseModel):
    """Top-level report schema written to telemetry and rendered to VALIDATION_REPORT.md."""

    timestamp_utc: str
    repo_path: str
    base_commit: str
    harbor_version: str
    llm_provider: str
    llm_model: str
    total_duration_sec: float
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    llm_cache_hits: int = 0
    p2p_baseline_count: int = 0
    tasks: list[TaskTelemetry] = Field(default_factory=list)
    file_overlaps: list[str] = Field(default_factory=list)
    symbol_overlaps: list[str] = Field(default_factory=list)
    mutants_total: int = 0
    mutants_killed: int = 0
    mutation_kill_rate: float = 0.0
    all_acceptance_criteria_passed: bool = False
