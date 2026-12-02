"""Unit tests for the Merkle-cached AST Analyzer and VS Code/Aider/Cursor Context Engine."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory.analyzer import analyze_repository
from factory.context_engine import (
    BM25SymbolIndex,
    ContextEngine,
    PromptBudgeter,
    SymbolGraph,
    TokenCounter,
    compact_pytest_output,
    compute_merkle_root,
)
from factory.models import PromptChunk
from factory.worktree import DisposableWorktree, verify_clean_commit

CLICK_REPO = Path("/home/amarjit-singh/coding_factory/.cache/click")
CLICK_COMMIT = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"


def test_merkle_root_deterministic_and_change_sensitive() -> None:
    h1 = compute_merkle_root({"src/a.py": "aaa", "src/sub/b.py": "bbb"})
    h2 = compute_merkle_root({"src/sub/b.py": "bbb", "src/a.py": "aaa"})
    h3 = compute_merkle_root({"src/a.py": "aaa", "src/sub/b.py": "ccc"})
    assert h1 == h2
    assert h1 != h3


def test_prompt_budgeter_priority_pruning_and_static_prefix() -> None:
    budgeter = PromptBudgeter(TokenCounter())
    chunks = [
        PromptChunk(
            name="sys_rules",
            content="STATIC RULES: Return strict JSON.",
            priority=100,
            pinned=True,
            section="static",
        ),
        PromptChunk(
            name="target_code",
            content="def target(x: int) -> int:\n    return x + 1",
            priority=90,
            pinned=True,
            section="dynamic",
        ),
        PromptChunk(
            name="medium_context",
            content="class Helper:\n    pass\n" * 10,
            priority=50,
            pinned=False,
            section="dynamic",
        ),
        PromptChunk(
            name="low_group_a",
            content="LOW PRIORITY NOISE A\n" * 150,
            priority=15,
            pinned=False,
            section="dynamic",
            group="noise_group",
        ),
        PromptChunk(
            name="low_group_b",
            content="LOW PRIORITY NOISE B\n",
            priority=80,
            pinned=False,
            section="dynamic",
            group="noise_group",
        ),
    ]

    packed = budgeter.pack(chunks, max_tokens=200)
    assert packed.used_tokens <= 200
    assert "sys_rules" in packed.included_chunks
    assert "target_code" in packed.included_chunks
    # Atomic group must drop both members together
    assert "low_group_a" in packed.pruned_chunks
    assert "low_group_b" in packed.pruned_chunks
    # Static prefix strictly precedes dynamic payload
    assert packed.full_text.startswith(packed.static_prefix)


def test_compact_pytest_output_strips_noise_and_respects_budget() -> None:
    raw = (
        "\x1b[31m============================= test session starts ==============================\x1b[0m\n"
        "collected 800 items\n"
        "tests/test_a.py ................................................................\n"
        "=================================== FAILURES ===================================\n"
        "____________________________ test_new_option_fails _____________________________\n"
        "    def test_new_option_fails():\n"
        ">       assert result.exit_code == 0\n"
        "E       AssertionError: assert 2 == 0\n"
        "/usr/local/lib/python3.12/site-packages/_pytest/runner.py:123: noise frame\n"
        + ("/usr/local/lib/python3.12/site-packages/extra.py:99: noise\n" * 120)
        + "=========================== short test summary info ============================\n"
        "FAILED test_feature.py::test_new_option_fails - AssertionError: assert 2 == 0\n"
        "========================= 1 failed, 799 passed in 3.2s =========================\n"
    )
    counter = TokenCounter()
    compacted = compact_pytest_output(raw, max_tokens=200, token_counter=counter)
    assert counter.count(compacted) <= 200
    assert "test_new_option_fails" in compacted
    assert "AssertionError" in compacted
    assert "\x1b[" not in compacted
    assert "site-packages/extra.py" not in compacted


@pytest.mark.skipif(not CLICK_REPO.exists(), reason="Local Click 8.5.1 clone not present")
def test_click_end_to_end_merkle_cache_pagerank_bm25_and_zoom(tmp_path: Path) -> None:
    cache_db = tmp_path / "ast_cache.sqlite"
    counter = TokenCounter()

    # Cold run: all cache misses
    repo_map_1 = analyze_repository(
        repo_path=CLICK_REPO,
        base_commit=CLICK_COMMIT,
        cache_db_path=cache_db,
        token_counter=counter,
    )
    assert repo_map_1.total_files >= 15
    assert repo_map_1.cache_hits == 0
    assert repo_map_1.cache_misses == repo_map_1.total_files
    assert "Command" in repo_map_1.public_exports

    # Warm run: 100% Merkle SHA-256 SQLite cache hits
    repo_map_2 = analyze_repository(
        repo_path=CLICK_REPO,
        base_commit=CLICK_COMMIT,
        cache_db_path=cache_db,
        token_counter=counter,
    )
    assert repo_map_2.merkle_root == repo_map_1.merkle_root
    assert repo_map_2.cache_hits == repo_map_2.total_files
    assert repo_map_2.cache_misses == 0

    engine = ContextEngine(repo_map_2, token_counter=counter)

    # Personalized PageRank prioritizes focused module
    ppr_types = engine.graph.personalized_pagerank(focus_modules=["src/click/types.py"])
    top_mod = max(ppr_types.items(), key=lambda kv: kv[1])[0]
    assert top_mod == "src/click/types.py"

    # BM25 finds relevant symbols without vector embeddings
    hits = engine.bm25.search("help formatter write definition list", top_k=5)
    assert any("formatting.py" in rel for rel, _, _ in hits)

    # Binary-search RepoMap respects strict token budget
    rmap = engine.render_repo_map(focus_modules=["src/click/types.py"], max_tokens=1000)
    assert rmap
    assert counter.count(rmap) <= 1000
    assert "src/click/types.py" in rmap

    # AST Symbol-Slice Zoom achieves dramatic reduction on huge src/click/core.py
    with DisposableWorktree(CLICK_REPO, CLICK_COMMIT) as wt:
        sl = engine.zoom_target_context(
            wt.path,
            "src/click/core.py",
            ["Option.__init__", "Option.resolve_envvar_value"],
            max_tokens=2400,
        )
        assert sl.sliced_tokens <= 2400
        assert sl.reduction_pct >= 85.0
        assert "def resolve_envvar_value" in sl.content
        assert "elided sibling methods on Option" in sl.content

    # Verify base Click clone remained 100% clean
    assert verify_clean_commit(CLICK_REPO, CLICK_COMMIT) == CLICK_COMMIT
