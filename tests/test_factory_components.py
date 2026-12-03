"""Comprehensive unit tests for all Coding Task Factory modules (zero LLM API key required)."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory.analyzer import analyze_repository
from factory.auditor import (
    audit_cross_task_diversity,
    check_instruction_leakage,
    extract_modified_symbols_from_patch,
    extract_test_functions,
    parse_diff_changed_lines,
)
from factory.ideator import CLICK_SUBSYSTEMS, check_proposal_novelty, select_subsystems
from factory.llm import extract_json_object
from factory.models import (
    FactoryRunSummary,
    FeatureProposal,
    HarborRunResult,
    MutantResult,
    TaskDiversityEntry,
    TaskTelemetry,
)
from factory.mutator import generate_mutant_patches
from factory.packager import lint_task_package, package_harbor_task
from factory.reporter import render_validation_report
from factory.templates.grade import compute_reward
from factory.verifier import classify_failure
from factory.worktree import DisposableWorktree

CLICK_REPO = Path("/home/amarjit-singh/coding_factory/.cache/click")
CLICK_COMMIT = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"


def test_grade_reward_matrix_exact() -> None:
    f2p = ["t.py::a", "t.py::b", "t.py::c", "t.py::d"]
    p2p = ["base.py::x", "base.py::y"]

    # 1) All pass -> 1.0
    r, fp, ff, pf = compute_reward(
        f2p, p2p, {k: "passed" for k in f2p}, {k: "passed" for k in p2p}
    )
    assert r == 1.0 and len(fp) == 4 and not ff and not pf

    # 2) Partial f2p pass, all p2p pass -> fractional 0.5
    r, fp, ff, pf = compute_reward(
        f2p,
        p2p,
        {"t.py::a": "passed", "t.py::b": "passed", "t.py::c": "failed", "t.py::d": "failed"},
        {k: "passed" for k in p2p},
    )
    assert r == 0.5 and len(fp) == 2 and len(ff) == 2 and not pf

    # 3) Any p2p regression -> strictly 0.0 even when 100% f2p pass!
    r, fp, ff, pf = compute_reward(
        f2p,
        p2p,
        {k: "passed" for k in f2p},
        {"base.py::x": "passed", "base.py::y": "failed"},
    )
    assert r == 0.0 and pf == ["base.py::y"]

    # 4) All f2p fail (nop baseline) -> 0.0
    r, fp, ff, pf = compute_reward(
        f2p, p2p, {k: "failed" for k in f2p}, {k: "passed" for k in p2p}
    )
    assert r == 0.0 and not fp


def test_failure_classifier_all_branches() -> None:
    def mk(agent, reward, p2p_failed=None):
        return HarborRunResult(
            agent=agent,
            command=["harbor", "run"],
            exit_code=0,
            output_dir="/tmp/out",
            reward=reward,
            p2p_failed=p2p_failed or [],
        )

    assert classify_failure(mk("nop", None), None) == "ENV_CRASH"
    assert classify_failure(mk("nop", 0.25), None) == "NOP_LEAK"
    assert classify_failure(mk("nop", 0.0), mk("oracle", None)) == "ENV_CRASH"
    assert classify_failure(mk("nop", 0.0), mk("oracle", 0.0, p2p_failed=["tests/test_a.py::t1"])) == "REGRESSION_BREAK"
    assert classify_failure(mk("nop", 0.0), mk("oracle", 0.75)) == "ORACLE_FAIL"
    assert classify_failure(mk("nop", 0.0), mk("oracle", 1.0)) == "NONE"


def test_instruction_leakage_audit() -> None:
    clean_spec = (
        "# Feature Specification\n\n"
        "Add a `normalize_whitespace: bool = False` keyword parameter to `click.Choice`.\n"
        "When set to `True`, leading and trailing whitespace is stripped and internal runs of "
        "whitespace are collapsed to a single space before matching against allowed choices.\n"
        "Raises `click.BadParameter` when the normalized value does not match any choice.\n"
    )
    assert check_instruction_leakage(clean_spec).passed

    leaky_spec = clean_spec + "\nEdit line 412 in src/click/types.py and run test_feature.py.\n"
    res = check_instruction_leakage(leaky_spec)
    assert not res.passed
    assert any("line_number_ref" in v for v in res.violations)
    assert any("harness_file_ref" in v for v in res.violations)


def test_extract_json_object_variants() -> None:
    assert extract_json_object('{"a": 1}') == '{"a": 1}'
    assert extract_json_object('Here is the JSON:\n```json\n{"a": 2}\n```') == '{"a": 2}'
    assert extract_json_object('Result: {"nested": {"x": true}} trailing text') == '{"nested": {"x": true}}'


def test_extract_test_functions() -> None:
    code = (
        "import pytest\n\n"
        "def helper():\n    return 1\n\n"
        "@pytest.mark.parametrize('x', [1, 2])\n"
        "def test_one(x):\n    assert x > 0\n\n"
        "def test_two():\n    assert helper() == 1\n"
    )
    fns = extract_test_functions(code)
    assert [name for name, _ in fns] == ["test_one", "test_two"]
    assert "@pytest.mark.parametrize" in fns[0][1]


def test_cross_task_diversity_audit() -> None:
    entries_clean = [
        TaskDiversityEntry(
            task_id="task_01",
            subsystem_name="Types",
            title="A",
            modified_files=["src/click/types.py"],
            modified_symbols=["src/click/types.py::Choice.convert"],
        ),
        TaskDiversityEntry(
            task_id="task_02",
            subsystem_name="Formatting",
            title="B",
            modified_files=["src/click/formatting.py"],
            modified_symbols=["src/click/formatting.py::HelpFormatter.write_dl"],
        ),
    ]
    fo, so = audit_cross_task_diversity(entries_clean)
    assert fo == [] and so == []

    entries_overlap = [
        *entries_clean,
        TaskDiversityEntry(
            task_id="task_03",
            subsystem_name="Types2",
            title="C",
            modified_files=["src/click/types.py"],
            modified_symbols=["src/click/types.py::Choice.convert"],
        ),
    ]
    fo2, so2 = audit_cross_task_diversity(entries_overlap)
    assert len(fo2) == 1 and len(so2) == 1


@pytest.mark.skipif(not CLICK_REPO.exists(), reason="Local Click 8.5.1 clone not present")
def test_novelty_gate_detects_existing_click_params_and_allows_novel(tmp_path: Path) -> None:
    repo_map = analyze_repository(CLICK_REPO, CLICK_COMMIT, cache_db_path=tmp_path / "cache.sqlite")
    subsystems = select_subsystems(repo_map, num_tasks=5)
    assert len(subsystems) == 5
    # Verify all 5 subsystems have strictly disjoint owned_files
    all_files = [f for s in subsystems for f in s.owned_files]
    assert len(all_files) == len(set(all_files))

    type_sub = next(s for s in CLICK_SUBSYSTEMS if s.slug == "type_system")

    # Existing parameter `case_sensitive` on `Choice.__init__` MUST be rejected!
    colliding = FeatureProposal(
        task_id="task_02",
        subsystem_slug=type_sub.slug,
        subsystem_name=type_sub.display_name,
        title="Add case sensitivity option to Choice",
        summary="Support case-insensitive choice matching.",
        target_files=["src/click/types.py"],
        target_symbols=["Choice.__init__", "Choice.convert"],
        proposed_new_names=["case_sensitive"],
        public_api_contract="Choice(choices, case_sensitive=True)",
        edge_cases=["upper", "lower", "invalid"],
        error_behavior="Raises BadParameter.",
        why_feature_not_bugfix="New feature.",
    )
    res_bad = check_proposal_novelty(colliding, type_sub, repo_map, CLICK_REPO)
    assert not res_bad.passed
    assert res_bad.ast_collisions

    # Antonym duplicate `case_insensitive` on `Choice` MUST ALSO be rejected!
    antonym = colliding.model_copy(update={"proposed_new_names": ["case_insensitive"]})
    res_antonym = check_proposal_novelty(antonym, type_sub, repo_map, CLICK_REPO)
    assert not res_antonym.passed
    assert res_antonym.ast_collisions

    # Genuinely novel parameter on Choice MUST pass!
    novel = FeatureProposal(
        task_id="task_02",
        subsystem_slug=type_sub.slug,
        subsystem_name=type_sub.display_name,
        title="Add alias mapping support to Choice",
        summary="Allow mapping alternative alias strings to canonical choice values.",
        target_files=["src/click/types.py"],
        target_symbols=["Choice.__init__", "Choice.convert"],
        proposed_new_names=["choice_aliases_map"],
        public_api_contract="Choice(choices, choice_aliases_map=None)",
        edge_cases=["unknown alias", "case folding", "duplicate alias"],
        error_behavior="Raises ValueError on invalid alias target.",
        why_feature_not_bugfix="Adds canonical alias resolution to Choice.",
    )
    res_ok = check_proposal_novelty(novel, type_sub, repo_map, CLICK_REPO)
    assert res_ok.passed, res_ok.reasons


@pytest.mark.skipif(not CLICK_REPO.exists(), reason="Local Click 8.5.1 clone not present")
def test_ast_mutator_packager_and_symbol_diff_extractor(tmp_path: Path) -> None:
    with DisposableWorktree(CLICK_REPO, CLICK_COMMIT) as wt:
        target = wt.path / "src/click/formatting.py"
        orig = target.read_text(encoding="utf-8")
        addition = (
            "\n\n"
            "def format_banner_line(title: str, width: int = 40, fill: str = '-') -> str:\n"
            "    if width <= 0:\n"
            '        raise ValueError("width must be positive")\n'
            "    if len(fill) != 1:\n"
            '        raise ValueError("fill must be single char")\n'
            "    if len(title) >= width:\n"
            "        return title\n"
            "    return title.center(width, fill)\n"
        )
        target.write_text(orig + addition, encoding="utf-8")
        patch_diff = wt.export_patch()

    # 1) Diff parser & AST symbol extractor
    changed = parse_diff_changed_lines(patch_diff)
    assert "src/click/formatting.py" in changed
    mfiles, msyms = extract_modified_symbols_from_patch(CLICK_REPO, CLICK_COMMIT, patch_diff)
    assert mfiles == ["src/click/formatting.py"]
    assert msyms == ["src/click/formatting.py::format_banner_line"]

    # 2) AST mutator produces 3 distinct, syntactically valid, clean-applying mutants
    mutants = generate_mutant_patches(CLICK_REPO, CLICK_COMMIT, patch_diff, num_mutants=3)
    assert len(mutants) == 3
    ops = {m[0] for m in mutants}
    assert len(ops) >= 2

    # 3) Harbor 0.25.x packager passes Harbor TaskConfig + bash -n + Python lint
    proposal = FeatureProposal(
        task_id="task_03",
        subsystem_slug="help_formatting",
        subsystem_name="Help & Output Formatting",
        title="Add format_banner_line helper",
        summary="Centered banner formatting utility.",
        target_files=["src/click/formatting.py"],
        target_symbols=["format_banner_line"],
        proposed_new_names=["format_banner_line"],
        public_api_contract="format_banner_line(title, width=40, fill='-')",
        edge_cases=["width <= 0", "len(fill) != 1", "long title"],
        error_behavior="Raises ValueError.",
        why_feature_not_bugfix="New helper.",
    )
    pkg_dir = package_harbor_task(
        task_dir=tmp_path / "task_03",
        proposal=proposal,
        base_commit=CLICK_COMMIT,
        instruction_md="# Banner Helper\nImplement `format_banner_line`.\n",
        test_feature_py="def test_x():\n    assert True\n",
        fail_to_pass=["test_feature.py::test_x"],
        pass_to_pass=[],
        patch_diff=patch_diff,
    )
    assert lint_task_package(pkg_dir) == []


def test_validation_report_rendering() -> None:
    summary = FactoryRunSummary(
        timestamp_utc="2026-12-03T00:00:00Z",
        repo_path="/repo/click",
        base_commit=CLICK_COMMIT,
        harbor_version="0.25.0",
        llm_provider="groq",
        llm_model="openai/gpt-oss-120b",
        total_duration_sec=120.5,
        p2p_baseline_count=750,
        tasks=[
            TaskTelemetry(
                task_id="task_01",
                task_dir="tasks/task_01",
                subsystem_slug="type_system",
                subsystem_name="Type System",
                title="Add aliases to Choice",
                accepted=True,
                retries_used=0,
                final_nop_reward=0.0,
                final_oracle_reward=1.0,
                f2p_count=10,
                p2p_count=750,
                modified_files=["src/click/types.py"],
                modified_symbols=["src/click/types.py::Choice.convert"],
                mutants=[
                    MutantResult(
                        task_id="task_01",
                        mutant_id="task_01_m1",
                        operator="invert_conditional",
                        description="Flip guard",
                        target_file="src/click/types.py",
                        target_line=310,
                        oracle_reward=0.4,
                        status="KILLED",
                    )
                ],
            )
        ],
        mutants_total=1,
        mutants_killed=1,
        mutation_kill_rate=100.0,
        all_acceptance_criteria_passed=True,
    )
    md = render_validation_report(summary)
    assert "# Validation Report" in md
    assert "Task Diversity Matrix" in md
    assert "100.0%" in md
    assert "**PASS**" in md


@pytest.mark.skipif(not CLICK_REPO.exists(), reason="Local Click 8.5.1 clone not present")
def test_generator_end_to_end_with_mock_llm_and_real_worktree(tmp_path: Path) -> None:
    """Verify full generate_task_artifacts flow (spec -> tests -> audit -> worktree patch -> collect f2p)."""
    from factory.context_engine import ContextEngine
    from factory.generator import generate_task_artifacts
    from factory.models import AssertionAuditItem, EditOperation, PatchEditBundle

    repo_map = analyze_repository(CLICK_REPO, CLICK_COMMIT, cache_db_path=tmp_path / "cache.sqlite")
    ce = ContextEngine(repo_map)

    proposal = FeatureProposal(
        task_id="task_mock",
        subsystem_slug="help_formatting",
        subsystem_name="Help & Output Formatting",
        title="Add format_banner_line helper to click.formatting",
        summary="Adds a centered banner line formatting helper.",
        target_files=["src/click/formatting.py"],
        target_symbols=["wrap_text"],
        proposed_new_names=["format_banner_line"],
        public_api_contract="click.formatting.format_banner_line(title: str, width: int = 40, fill: str = '-') -> str",
        edge_cases=["width <= 0 raises ValueError", "len(fill) != 1 raises ValueError", "title >= width returns title"],
        error_behavior="Raises ValueError on invalid width or fill.",
        why_feature_not_bugfix="New formatting helper function.",
    )

    spec_md = (
        "# Feature: `click.formatting.format_banner_line`\n\n"
        "Add a public function `format_banner_line(title: str, width: int = 40, fill: str = '-') -> str` "
        "to `click.formatting`.\n\n"
        "## Behavior\n"
        "- Centers `title` to `width` using `fill` via `title.center(width, fill)`.\n"
        "- If `width <= 0`, raises `ValueError`.\n"
        "- If `len(fill) != 1`, raises `ValueError`.\n"
        "- If `len(title) >= width`, returns `title` unchanged.\n"
    )
    test_py = (
        "```python\n"
        "import pytest\n"
        "from click.formatting import format_banner_line\n\n"
        "def test_centers_title():\n"
        "    assert format_banner_line('Hi', width=6, fill='=') == '==Hi=='\n\n"
        "def test_invalid_width_raises():\n"
        "    with pytest.raises(ValueError):\n"
        "        format_banner_line('Hi', width=0)\n"
        "```"
    )

    class _FakeLLM:
        def complete(self, system_prompt, user_prompt, **kwargs):
            salt = kwargs.get("cache_salt", "")
            if salt.startswith("spec:"):
                return spec_md
            if salt.startswith("tests:"):
                return test_py
            raise AssertionError(f"Unexpected complete salt: {salt}")

        def complete_structured(self, system_prompt, user_prompt, schema, **kwargs):
            salt = kwargs.get("cache_salt", "")
            if salt.startswith("audit:"):
                return schema.model_validate(
                    {
                        "items": [
                            {
                                "test_name": "test_centers_title",
                                "justified": True,
                                "spec_quote": "Centers `title` to `width` using `fill` via `title.center(width, fill)`.",
                            },
                            {
                                "test_name": "test_invalid_width_raises",
                                "justified": True,
                                "spec_quote": "If `width <= 0`, raises `ValueError`.",
                            },
                        ]
                    }
                )
            if salt.startswith("patch:"):
                # Read exact tail of formatting.py for verbatim search-replace
                src = (CLICK_REPO / "src/click/formatting.py").read_text(encoding="utf-8")
                tail = "\n".join(src.splitlines()[-6:])
                addition = (
                    "\n\n"
                    "def format_banner_line(title: str, width: int = 40, fill: str = '-') -> str:\n"
                    "    if width <= 0:\n"
                    "        raise ValueError('width must be positive')\n"
                    "    if len(fill) != 1:\n"
                    "        raise ValueError('fill must be a single character')\n"
                    "    if len(title) >= width:\n"
                    "        return title\n"
                    "    return title.center(width, fill)\n"
                )
                return PatchEditBundle(
                    rationale="Add format_banner_line",
                    edits=[EditOperation(file="src/click/formatting.py", search=tail, replace=tail + addition)],
                )
            raise AssertionError(f"Unexpected structured salt: {salt}")

    artifacts = generate_task_artifacts(
        proposal=proposal,
        repo_path=CLICK_REPO,
        base_commit=CLICK_COMMIT,
        context_engine=ce,
        llm=_FakeLLM(),  # type: ignore[arg-type]
    )
    assert artifacts.audit.passed
    assert artifacts.audit.justified_tests == 2
    assert artifacts.fail_to_pass == [
        "test_feature.py::test_centers_title",
        "test_feature.py::test_invalid_width_raises",
    ]
    assert "def format_banner_line" in artifacts.patch_diff

