"""End-to-end Coding Task Factory orchestrator (`python -m factory run ...`)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from factory.analyzer import analyze_repository, harvest_pass_to_pass_in_docker
from factory.auditor import audit_cross_task_diversity, extract_modified_symbols_from_patch
from factory.config import FactoryConfig
from factory.context_engine import ContextEngine, TokenCounter
from factory.generator import generate_task_artifacts, harden_tests_for_surviving_mutants
from factory.ideator import ideate_for_subsystem, select_subsystems
from factory.llm import LLMClient
from factory.models import (
    FactoryRunSummary,
    FeatureProposal,
    GeneratedTaskArtifacts,
    SubsystemSpec,
    TaskDiversityEntry,
    TaskTelemetry,
)
from factory.mutator import run_mutation_suite_for_task
from factory.packager import package_harbor_task
from factory.reporter import write_validation_report
from factory.verifier import get_harbor_version, run_harbor, verify_and_heal_task
from factory.worktree import verify_clean_commit


def _try_load_resumable_task(
    task_id: str,
    task_dir: Path,
    task_logs: Path,
    repo_path: Path,
    base_commit: str,
    mutants_per_task: int,
) -> tuple[TaskTelemetry, FeatureProposal] | None:
    """Reuse an already-accepted, mutated task when `--resume` is enabled."""
    tel_path = task_logs / "telemetry.json"
    patch_path = task_dir / "solution" / "patch.diff"
    if not (tel_path.is_file() and patch_path.is_file()):
        return None
    try:
        tel = TaskTelemetry.model_validate_json(tel_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    if not (tel.accepted and tel.final_nop_reward == 0.0 and tel.final_oracle_reward == 1.0):
        return None
    if mutants_per_task > 0 and not tel.mutants:
        return None

    mod_files, mod_syms = extract_modified_symbols_from_patch(
        repo_path=repo_path,
        base_commit=base_commit,
        patch_diff=patch_path.read_text(encoding="utf-8"),
    )
    tel = tel.model_copy(update={"modified_files": mod_files, "modified_symbols": mod_syms})
    stub_proposal = FeatureProposal(
        task_id=task_id,
        subsystem_slug=tel.subsystem_slug,
        subsystem_name=tel.subsystem_name,
        title=tel.title,
        summary=tel.title,
        target_files=mod_files or [],
        target_symbols=[s.split("::", 1)[-1] for s in mod_syms],
        proposed_new_names=[s.split(".")[-1] for s in mod_syms] or [task_id],
        public_api_contract=tel.title,
        edge_cases=["reused", "accepted", "verified"],
        error_behavior="Verified in previous run.",
        why_feature_not_bugfix="Verified feature.",
    )
    return tel, stub_proposal


def _harden_task_if_survivors(
    task_id: str,
    task_dir: Path,
    task_logs: Path,
    telemetry: TaskTelemetry,
    proposal: FeatureProposal,
    pass_to_pass: list[str],
    repo_path: Path,
    base_commit: str,
    context_engine: ContextEngine,
    llm: LLMClient,
    config: FactoryConfig,
) -> TaskTelemetry:
    """If any mutant survived (reward == 1.0), automatically harden test_feature.py and re-verify Harbor."""
    survivors = [m for m in telemetry.mutants if m.status == "SURVIVED"]
    if not survivors or not config.enable_test_hardening:
        return telemetry

    surv_diffs: list[tuple[str, str, str]] = []
    for m in survivors:
        mdiff_path = Path(m.log_dir) / "mutant.diff"
        if mdiff_path.is_file():
            surv_diffs.append((m.mutant_id, m.description, mdiff_path.read_text(encoding="utf-8")))
    if not surv_diffs:
        return telemetry

    print(
        f"  -> [{task_id}] Mutation-guided test hardening for {len(surv_diffs)} surviving mutant(s)...",
        flush=True,
    )
    orig_instruction = (task_dir / "instruction.md").read_text(encoding="utf-8")
    orig_tests = (task_dir / "tests" / "test_feature.py").read_text(encoding="utf-8")
    orig_patch = (task_dir / "solution" / "patch.diff").read_text(encoding="utf-8")
    orig_f2p_text = (task_dir / "tests" / "fail_to_pass.json").read_text(encoding="utf-8")

    try:
        hardened_py, new_f2p, new_audit = harden_tests_for_surviving_mutants(
            task_id=task_id,
            proposal=proposal,
            instruction_md=orig_instruction,
            test_feature_py=orig_tests,
            patch_diff=orig_patch,
            surviving_mutant_diffs=surv_diffs,
            repo_path=repo_path,
            base_commit=base_commit,
            context_engine=context_engine,
            llm=llm,
            max_prompt_tokens=config.max_prompt_tokens,
        )
        if not new_audit.passed:
            print(f"     Hardened tests did not pass Spec-to-Test Audit ({new_audit.justified_tests}/{new_audit.total_tests}); keeping original.", flush=True)
            return telemetry

        # Re-package and verify hardened tests pass Harbor nop=0.0 & oracle=1.0
        package_harbor_task(
            task_dir=task_dir,
            proposal=proposal,
            base_commit=base_commit,
            instruction_md=orig_instruction,
            test_feature_py=hardened_py,
            fail_to_pass=new_f2p,
            pass_to_pass=pass_to_pass,
            patch_diff=orig_patch,
            repo_path=repo_path,
            use_offline_bundle=config.use_offline_bundle,
        )
        import shutil as _shutil

        cand_nop_dir = task_logs / "_harden_nop"
        cand_oracle_dir = task_logs / "_harden_oracle"
        nop_res = run_harbor(task_dir, "nop", cand_nop_dir, harbor_bin=config.harbor_bin, no_delete=False)
        oracle_res = run_harbor(task_dir, "oracle", cand_oracle_dir, harbor_bin=config.harbor_bin, no_delete=False)
        if nop_res.reward != 0.0 or oracle_res.reward != 1.0:
            print(
                f"     Hardened tests failed Harbor re-check (nop={nop_res.reward}, oracle={oracle_res.reward}); reverting cleanly.",
                flush=True,
            )
            _shutil.rmtree(cand_nop_dir, ignore_errors=True)
            _shutil.rmtree(cand_oracle_dir, ignore_errors=True)
            import json as _json

            package_harbor_task(
                task_dir=task_dir,
                proposal=proposal,
                base_commit=base_commit,
                instruction_md=orig_instruction,
                test_feature_py=orig_tests,
                fail_to_pass=_json.loads(orig_f2p_text),
                pass_to_pass=pass_to_pass,
                patch_diff=orig_patch,
                repo_path=repo_path,
                use_offline_bundle=config.use_offline_bundle,
            )
            return telemetry

        # Promote verified hardened logs to canonical nop/ and oracle/ directories
        for canonical, src in ((task_logs / "nop", cand_nop_dir), (task_logs / "oracle", cand_oracle_dir)):
            if canonical.exists():
                _shutil.rmtree(canonical)
            _shutil.move(str(src), str(canonical))

        # Re-run mutation suite on hardened task
        new_muts = run_mutation_suite_for_task(
            task_id=task_id,
            task_dir=task_dir,
            logs_dir=task_logs / "mutants",
            repo_path=repo_path,
            base_commit=base_commit,
            num_mutants=config.mutants_per_task,
            harbor_bin=config.harbor_bin,
            llm=llm,
        )
        new_killed = sum(1 for m in new_muts if m.status == "KILLED")
        old_killed = sum(1 for m in telemetry.mutants if m.status == "KILLED")
        print(f"     Hardened mutations killed: {new_killed}/{len(new_muts)} (was {old_killed}/{len(telemetry.mutants)})", flush=True)
        if new_killed >= old_killed:
            return telemetry.model_copy(
                update={
                    "f2p_count": len(new_f2p),
                    "audit": new_audit,
                    "mutants": new_muts,
                }
            )
        return telemetry
    except Exception as exc:
        print(f"     Mutation test hardening skipped due to error: {exc}", flush=True)
        return telemetry


def run_factory_pipeline(
    config: FactoryConfig,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> FactoryRunSummary:
    """Execute the full automated pipeline from clean repo -> verified & mutated Harbor tasks -> report."""
    def _emit(payload: dict[str, Any]) -> None:
        if on_event is not None:
            try:
                on_event(payload)
            except Exception:
                pass

    t_start = time.perf_counter()
    config.cache_dir.mkdir(parents=True, exist_ok=True)
    config.state_dir.mkdir(parents=True, exist_ok=True)
    config.output_dir.mkdir(parents=True, exist_ok=True)
    config.logs_dir.mkdir(parents=True, exist_ok=True)

    # Fail fast if base repo is dirty or API key env var is missing
    resolved_commit = verify_clean_commit(config.repo_path, config.base_commit)
    config.resolve_api_key()

    counter = TokenCounter()
    llm = LLMClient(config=config, token_counter=counter, enable_cache=True)

    _emit({"type": "stage", "message": f"[1/6] Indexing AST for {config.repo_path.name} @ {resolved_commit[:12]}"})
    print(f"[1/6] Analyzing repository {config.repo_path} @ {resolved_commit[:12]}...", flush=True)
    repo_map = analyze_repository(
        repo_path=config.repo_path,
        base_commit=resolved_commit,
        package_root=config.package_root,
        cache_db_path=config.cache_dir / "ast_index.sqlite",
        token_counter=counter,
    )
    (config.state_dir / "repo_map.json").write_text(repo_map.model_dump_json(indent=2), encoding="utf-8")
    context_engine = ContextEngine(repo_map, token_counter=counter)
    print(
        f"      Indexed {repo_map.total_files} files ({repo_map.total_lines:,} lines, "
        f"{repo_map.total_raw_tokens:,} raw tokens, Merkle={repo_map.merkle_root[:12]}).",
        flush=True,
    )

    _emit({"type": "stage", "message": "[2/6] Harvesting Docker baseline pass_to_pass pytest suite"})
    print("[2/6] Harvesting Docker-verified baseline pass_to_pass pytest suite...", flush=True)
    pass_to_pass = harvest_pass_to_pass_in_docker(
        base_commit=resolved_commit,
        cache_dir=config.cache_dir,
        image_tag=config.docker_image_tag,
        repo_path=config.repo_path,
        use_offline_bundle=config.use_offline_bundle,
    )
    print(f"      Harvested {len(pass_to_pass)} verified baseline passing tests.", flush=True)

    # Fetch extra backup disjoint subsystems so a tough module can cleanly fall back without losing 5/5 diversity
    all_subsystems = select_subsystems(repo_map, num_tasks=config.num_tasks + 3)
    primary_subsystems = all_subsystems[: config.num_tasks]
    backup_subsystems = list(all_subsystems[config.num_tasks :])

    _emit({"type": "stage", "message": f"[3/6] Partitioned {config.num_tasks} disjoint subsystems (+{len(backup_subsystems)} backup)"})
    print(
        f"[3/6] Partitioning into {config.num_tasks} disjoint subsystems "
        f"(+{len(backup_subsystems)} backup slots) and ideating novel features...",
        flush=True,
    )
    if len(primary_subsystems) < config.num_tasks:
        raise RuntimeError(f"Only {len(primary_subsystems)} disjoint subsystems available, need {config.num_tasks}")

    accepted_proposals: list[FeatureProposal] = []
    task_telemetries: list[TaskTelemetry] = []
    diversity_entries: list[TaskDiversityEntry] = []

    _emit({"type": "stage", "message": "[4/6] Generating specs, tests, worktree patches & verifying in Harbor"})
    print("[4/6] Generating specs, tests, worktree patches, and verifying via Harbor self-healing loop...", flush=True)
    for idx, primary_sub in enumerate(primary_subsystems, start=1):
        task_id = f"task_{idx:02d}"
        task_dir = config.output_dir / task_id
        task_logs = config.logs_dir / task_id

        # Optional --resume: reuse already-accepted & mutated tasks cleanly
        if config.resume:
            resumed = _try_load_resumable_task(
                task_id=task_id,
                task_dir=task_dir,
                task_logs=task_logs,
                repo_path=config.repo_path,
                base_commit=resolved_commit,
                mutants_per_task=config.mutants_per_task,
            )
            if resumed is not None:
                res_tel, res_prop = resumed
                # If any mutant survived on a resumed task and hardening is enabled, harden it cleanly!
                if config.enable_test_hardening and any(m.status == "SURVIVED" for m in res_tel.mutants):
                    res_tel = _harden_task_if_survivors(
                        task_id=task_id,
                        task_dir=task_dir,
                        task_logs=task_logs,
                        telemetry=res_tel,
                        proposal=res_prop,
                        pass_to_pass=pass_to_pass,
                        repo_path=config.repo_path,
                        base_commit=resolved_commit,
                        context_engine=context_engine,
                        llm=llm,
                        config=config,
                    )
                    (task_logs / "telemetry.json").write_text(res_tel.model_dump_json(indent=2), encoding="utf-8")
                print(
                    f"  -> [{task_id}] RESUMED already-accepted task: '{res_tel.title}' "
                    f"(nop={res_tel.final_nop_reward}, oracle={res_tel.final_oracle_reward}, "
                    f"mutants={sum(1 for m in res_tel.mutants if m.status == 'KILLED')}/{len(res_tel.mutants)})",
                    flush=True,
                )
                accepted_proposals.append(res_prop)
                task_telemetries.append(res_tel)
                diversity_entries.append(
                    TaskDiversityEntry(
                        task_id=task_id,
                        subsystem_name=res_tel.subsystem_name,
                        title=res_tel.title,
                        modified_files=res_tel.modified_files,
                        modified_symbols=res_tel.modified_symbols,
                    )
                )
                continue

        # Try primary subsystem first (up to 3 rounds), then seamlessly try unused disjoint backup subsystems
        candidate_subsystems: list[SubsystemSpec] = [primary_sub]
        if config.allow_proposal_fallback and backup_subsystems:
            candidate_subsystems.extend(backup_subsystems)

        final_telemetry: TaskTelemetry | None = None
        final_proposal: FeatureProposal | None = None
        chosen_subsystem: SubsystemSpec = primary_sub

        for sub_idx, subsystem in enumerate(candidate_subsystems):
            if sub_idx > 0:
                _emit({"type": "task_update", "task_id": task_id, "subsystem": subsystem.slug, "stage": "Backup Fallback", "status": "RETRY", "note": f"Falling back to {subsystem.display_name}"})
                print(
                    f"  -> [{task_id}] Falling back to disjoint backup subsystem '{subsystem.display_name}'...",
                    flush=True,
                )
            max_rounds = 3 if config.allow_proposal_fallback else 1
            for prop_round in range(1, max_rounds + 1):
                _emit({"type": "task_update", "task_id": task_id, "subsystem": subsystem.slug, "stage": f"Ideate (r{prop_round})", "status": "RUNNING"})
                print(
                    f"  -> [{task_id}] Ideating for subsystem '{subsystem.display_name}' (round {prop_round})...",
                    flush=True,
                )
                try:
                    proposal, _ = ideate_for_subsystem(
                        task_id=task_id,
                        subsystem=subsystem,
                        repo_map=repo_map,
                        context_engine=context_engine,
                        llm=llm,
                        repo_path=config.repo_path,
                        existing_proposals=accepted_proposals,
                        max_prompt_tokens=min(4200, config.max_prompt_tokens),
                        round_salt=f"{subsystem.slug}_r{prop_round}",
                    )
                    print(
                        f"     Proposed: {proposal.title} | files={proposal.target_files} | new={proposal.proposed_new_names}",
                        flush=True,
                    )

                    _emit({"type": "task_update", "task_id": task_id, "stage": "Spec + Tests + Patch", "note": proposal.title})
                    print(
                        f"  -> [{task_id}] Generating instruction.md, test_feature.py, audit, and worktree patch...",
                        flush=True,
                    )
                    artifacts = generate_task_artifacts(
                        proposal=proposal,
                        repo_path=config.repo_path,
                        base_commit=resolved_commit,
                        context_engine=context_engine,
                        llm=llm,
                        max_prompt_tokens=config.max_prompt_tokens,
                    )

                    _emit({"type": "task_update", "task_id": task_id, "stage": "Harbor nop + oracle"})
                    print(
                        f"  -> [{task_id}] Running Harbor nop + oracle verification (max {config.max_retries} retries)...",
                        flush=True,
                    )
                    healed_artifacts, telemetry = verify_and_heal_task(
                        artifacts=artifacts,
                        task_dir=task_dir,
                        logs_dir=task_logs,
                        pass_to_pass=pass_to_pass,
                        repo_path=config.repo_path,
                        base_commit=resolved_commit,
                        context_engine=context_engine,
                        llm=llm,
                        max_retries=config.max_retries,
                        harbor_bin=config.harbor_bin,
                        use_offline_bundle=config.use_offline_bundle,
                        max_prompt_tokens=config.max_prompt_tokens,
                    )
                    final_telemetry = telemetry
                    final_proposal = healed_artifacts.proposal
                    chosen_subsystem = subsystem
                except Exception as round_exc:
                    _emit({"type": "task_update", "task_id": task_id, "stage": f"Retry (r{prop_round})", "status": "RETRY", "note": str(round_exc)[:90]})
                    print(f"     ERROR in {task_id} ({subsystem.slug} round {prop_round}): {round_exc}", flush=True)
                    continue

                if telemetry.accepted:
                    _emit({
                        "type": "task_update",
                        "task_id": task_id,
                        "stage": "Verified",
                        "nop": f"{telemetry.final_nop_reward:.1f}" if telemetry.final_nop_reward is not None else "null",
                        "oracle": f"{telemetry.final_oracle_reward:.1f}" if telemetry.final_oracle_reward is not None else "null",
                        "status": "ACCEPTED",
                    })
                    print(
                        f"     ACCEPTED {task_id}: nop={telemetry.final_nop_reward}, "
                        f"oracle={telemetry.final_oracle_reward}, retries={telemetry.retries_used}",
                        flush=True,
                    )
                    if sub_idx > 0:
                        backup_subsystems = [b for b in backup_subsystems if b.slug != subsystem.slug]
                    break
                else:
                    _emit({"type": "task_update", "task_id": task_id, "stage": f"Verify Failed (r{prop_round})", "status": "RETRY"})
                    print(
                        f"     FAILED {task_id} ({subsystem.slug} round {prop_round}): "
                        f"nop={telemetry.final_nop_reward}, oracle={telemetry.final_oracle_reward}",
                        flush=True,
                    )

            if final_telemetry is not None and final_telemetry.accepted:
                break

        if final_telemetry is None or final_proposal is None or not final_telemetry.accepted:
            # Record failed task telemetry cleanly without polluting accepted_proposals / used_files
            if final_telemetry is None:
                final_telemetry = TaskTelemetry(
                    task_id=task_id,
                    task_dir=str(task_dir),
                    subsystem_slug=primary_sub.slug,
                    subsystem_name=primary_sub.display_name,
                    title=f"Failed to generate {primary_sub.display_name}",
                    accepted=False,
                    p2p_count=len(pass_to_pass),
                )
            task_logs.mkdir(parents=True, exist_ok=True)
            (task_logs / "telemetry.json").write_text(final_telemetry.model_dump_json(indent=2), encoding="utf-8")
            task_telemetries.append(final_telemetry)
            continue

        accepted_proposals.append(final_proposal)

        # Extract modified files and AST symbols from finalized solution/patch.diff
        patch_text = (task_dir / "solution" / "patch.diff").read_text(encoding="utf-8")
        mod_files, mod_syms = extract_modified_symbols_from_patch(
            repo_path=config.repo_path,
            base_commit=resolved_commit,
            patch_diff=patch_text,
        )
        final_telemetry = final_telemetry.model_copy(
            update={"modified_files": mod_files, "modified_symbols": mod_syms}
        )
        diversity_entries.append(
            TaskDiversityEntry(
                task_id=task_id,
                subsystem_name=chosen_subsystem.display_name,
                title=final_proposal.title,
                modified_files=mod_files,
                modified_symbols=mod_syms,
            )
        )

        # Step 5: Automated Mutation Testing on accepted tasks
        if final_telemetry.accepted and config.mutants_per_task > 0:
            _emit({"type": "task_update", "task_id": task_id, "stage": f"Mutating ({config.mutants_per_task})"})
            print(f"  -> [{task_id}] Running automated mutation suite ({config.mutants_per_task} mutants)...", flush=True)
            mut_results = run_mutation_suite_for_task(
                task_id=task_id,
                task_dir=task_dir,
                logs_dir=task_logs / "mutants",
                repo_path=config.repo_path,
                base_commit=resolved_commit,
                num_mutants=config.mutants_per_task,
                harbor_bin=config.harbor_bin,
                llm=llm,
            )
            killed = sum(1 for m in mut_results if m.status == "KILLED")
            print(f"     Mutations killed: {killed}/{len(mut_results)}", flush=True)
            final_telemetry = final_telemetry.model_copy(update={"mutants": mut_results})
            if killed < len(mut_results) and config.enable_test_hardening:
                _emit({"type": "task_update", "task_id": task_id, "stage": "Hardening tests"})
                final_telemetry = _harden_task_if_survivors(
                    task_id=task_id,
                    task_dir=task_dir,
                    task_logs=task_logs,
                    telemetry=final_telemetry,
                    proposal=final_proposal,
                    pass_to_pass=pass_to_pass,
                    repo_path=config.repo_path,
                    base_commit=resolved_commit,
                    context_engine=context_engine,
                    llm=llm,
                    config=config,
                )
            final_k = sum(1 for m in final_telemetry.mutants if m.status == "KILLED")
            _emit({"type": "task_update", "task_id": task_id, "stage": "Done", "mutants": f"{final_k}/{len(final_telemetry.mutants)}", "status": "ACCEPTED"})

        (task_logs / "telemetry.json").write_text(final_telemetry.model_dump_json(indent=2), encoding="utf-8")
        task_telemetries.append(final_telemetry)

    print("[5/6] Auditing cross-task file/symbol diversity & computing aggregate metrics...", flush=True)
    file_overlaps, symbol_overlaps = audit_cross_task_diversity(diversity_entries)
    all_mutants = [m for t in task_telemetries for m in t.mutants]
    mutants_total = len(all_mutants)
    mutants_killed = sum(1 for m in all_mutants if m.status == "KILLED")
    kill_rate = (mutants_killed / mutants_total * 100.0) if mutants_total > 0 else 0.0

    all_accepted = (
        len(task_telemetries) == config.num_tasks
        and all(t.accepted for t in task_telemetries)
        and all(t.final_nop_reward == 0.0 for t in task_telemetries)
        and all(t.final_oracle_reward == 1.0 for t in task_telemetries)
        and len(symbol_overlaps) == 0
        and (mutants_total == 0 or kill_rate >= 90.0)
    )

    # Confirm base git repository remained 100% clean
    verify_clean_commit(config.repo_path, resolved_commit)

    summary = FactoryRunSummary(
        timestamp_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        repo_path=str(config.repo_path),
        base_commit=resolved_commit,
        harbor_version=get_harbor_version(config.harbor_bin),
        llm_provider=config.llm_provider,
        llm_model=config.llm_model,
        total_duration_sec=round(time.perf_counter() - t_start, 2),
        total_prompt_tokens=llm.total_prompt_tokens,
        total_completion_tokens=llm.total_completion_tokens,
        llm_cache_hits=llm.cache_hits,
        p2p_baseline_count=len(pass_to_pass),
        tasks=task_telemetries,
        file_overlaps=file_overlaps,
        symbol_overlaps=symbol_overlaps,
        mutants_total=mutants_total,
        mutants_killed=mutants_killed,
        mutation_kill_rate=round(kill_rate, 2),
        all_acceptance_criteria_passed=all_accepted,
    )

    print(f"[6/6] Writing {config.report_path} and telemetry summary...", flush=True)
    (config.logs_dir / "factory_summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    write_validation_report(summary, config.report_path)

    print(
        f"DONE in {summary.total_duration_sec:.1f}s | "
        f"Accepted={sum(1 for t in task_telemetries if t.accepted)}/{config.num_tasks} | "
        f"Mutation Kill Rate={mutants_killed}/{mutants_total} ({kill_rate:.1f}%) | "
        f"Overlaps: files={len(file_overlaps)}, symbols={len(symbol_overlaps)}",
        flush=True,
    )
    return summary
