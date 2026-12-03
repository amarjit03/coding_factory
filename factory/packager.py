"""Harbor 0.25.x task packager: emits task.toml, Dockerfile, solve.sh, test.sh, grade.py, tests, and solution."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

from factory.models import FeatureProposal

GRADE_PY_PATH = Path(__file__).parent / "templates" / "grade.py"


def render_dockerfile(
    base_commit: str,
    repo_url: str = "https://github.com/pallets/click.git",
    use_offline_bundle: bool = False,
) -> str:
    """Render a byte-for-byte deterministic Dockerfile maximizing BuildKit layer cache across all tasks."""
    if use_offline_bundle:
        clone_block = (
            "COPY repo.bundle /tmp/repo.bundle\n"
            f"RUN git clone /tmp/repo.bundle /app \\\n"
            f"    && rm -f /tmp/repo.bundle \\\n"
            f"    && git -C /app checkout --detach {base_commit}"
        )
    else:
        clone_block = (
            f"RUN git clone {repo_url} /app \\\n"
            f"    && git -C /app checkout --detach {base_commit}"
        )

    return (
        "FROM python:3.12-slim\n\n"
        "ENV DEBIAN_FRONTEND=noninteractive \\\n"
        "    PYTHONDONTWRITEBYTECODE=1 \\\n"
        "    PYTHONUNBUFFERED=1 \\\n"
        "    LC_ALL=C.UTF-8 \\\n"
        "    LANG=C.UTF-8\n\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends \\\n"
        "    git \\\n"
        "    patch \\\n"
        "    less \\\n"
        "    ca-certificates \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n\n"
        "WORKDIR /app\n\n"
        f"{clone_block}\n\n"
        "RUN pip install --no-cache-dir --upgrade pip pytest \"flit_core>=3.11,<4\" \\\n"
        "    && pip install --no-cache-dir --no-build-isolation --no-deps -e /app\n\n"
        "CMD [\"/bin/bash\"]\n"
    )


def _toml_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", " ")
        .replace("\r", " ")
        .strip()
    )


def _detect_repo_metadata(repo_path: Path | str | None) -> dict[str, str]:
    """Detect repository URL, name, release tag, language, and license from a local clone."""
    meta = {
        "repository": "https://github.com/pallets/click",
        "repo_name": "pallets/click",
        "release_tag": "8.5.1",
        "language": "python",
        "license_name": "BSD-3-Clause",
    }
    if repo_path is None:
        return meta
    rp = Path(repo_path)
    if not rp.exists():
        return meta
    try:
        url = subprocess.run(
            ["git", "-C", str(rp), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if url:
            clean_url = url[:-4] if url.endswith(".git") else url
            meta["repository"] = clean_url
            parts = [p for p in clean_url.rstrip("/").split("/") if p]
            if len(parts) >= 2:
                meta["repo_name"] = f"{parts[-2]}/{parts[-1]}"
    except Exception:
        pass
    try:
        tag = subprocess.run(
            ["git", "-C", str(rp), "describe", "--tags", "--exact-match"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if tag:
            meta["release_tag"] = tag
    except Exception:
        pass
    return meta


def render_task_toml(
    task_id: str,
    title: str,
    subsystem_slug: str,
    base_commit: str,
    difficulty: str = "medium",
    *,
    repository: str = "https://github.com/pallets/click",
    repo_name: str = "pallets/click",
    release_tag: str = "8.5.1",
    language: str = "python",
    license_name: str = "BSD-3-Clause",
) -> str:
    """Render Harbor 0.25.x schema_version='1.4' task.toml with full repo & license metadata."""
    safe_name = task_id.replace("_", "-").lower()
    safe_desc = _toml_escape(title)
    safe_sub = _toml_escape(subsystem_slug)
    safe_repo = _toml_escape(repository)
    safe_repo_name = _toml_escape(repo_name)
    safe_tag = _toml_escape(release_tag)
    safe_lang = _toml_escape(language)
    safe_lic = _toml_escape(license_name)
    return (
        'schema_version = "1.4"\n'
        "artifacts = []\n\n"
        "[task]\n"
        f'name = "factory/{safe_name}"\n'
        'version = "1.0.0"\n'
        f'description = "{safe_desc}"\n'
        'authors = [{ name = "BenchForge (Automated Coding Task Factory)" }]\n'
        f'keywords = ["{safe_lang}", "click", "feature-development", "{safe_sub}"]\n\n'
        "[metadata]\n"
        f'difficulty = "{difficulty}"\n'
        'category = "feature-development"\n'
        f'repository = "{safe_repo}"\n'
        f'repo_name = "{safe_repo_name}"\n'
        f'release_tag = "{safe_tag}"\n'
        f'language = "{safe_lang}"\n'
        f'license = "{safe_lic}"\n'
        f'base_commit = "{base_commit}"\n'
        f'subsystem = "{safe_sub}"\n\n'
        "[verifier]\n"
        "timeout_sec = 240.0\n"
        'environment_mode = "shared"\n'
        "collect = []\n\n"
        "[verifier.env]\n\n"
        "[agent]\n"
        "timeout_sec = 600.0\n\n"
        "[environment]\n"
        'network_mode = "public"\n'
        "build_timeout_sec = 600.0\n"
        'os = "linux"\n'
        "cpus = 2\n"
        "memory_mb = 2048\n"
        "storage_mb = 4096\n"
        "mcp_servers = []\n\n"
        "[environment.env]\n\n"
        "[solution.env]\n"
    )


def render_solve_sh() -> str:
    """Render Harbor solution/solve.sh applying patch.diff inside /app regardless of mount path."""
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        "cd /app\n\n"
        'git apply --whitespace=nowarn "${SCRIPT_DIR}/patch.diff"\n'
    )


def render_test_sh() -> str:
    """Render Harbor tests/test.sh enforcing zero-crash exit 0 and guaranteed reward.txt."""
    return (
        "#!/usr/bin/env bash\n"
        "set -u\n\n"
        'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
        "mkdir -p /logs/verifier\n\n"
        "# Pre-seed reward.txt so an unexpected crash never yields a null reward\n"
        'echo "0.0" > /logs/verifier/reward.txt\n\n'
        'python3 "${SCRIPT_DIR}/grade.py" \\\n'
        '  --test-dir "${SCRIPT_DIR}" \\\n'
        '  --repo-dir "/app" \\\n'
        '  --reward-file "/logs/verifier/reward.txt" \\\n'
        '  --details-file "/logs/verifier/details.json" \\\n'
        "  || true\n\n"
        "exit 0\n"
    )


def _write_lf(path: Path, content: str, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if normalized and not normalized.endswith("\n"):
        normalized += "\n"
    path.write_bytes(normalized.encode("utf-8"))
    if executable:
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def lint_task_package(task_dir: Path) -> list[str]:
    """Validate required Harbor 0.25.x files, TOML syntax, JSON lists, and bash script syntax."""
    errors: list[str] = []
    required = [
        "task.toml",
        "instruction.md",
        "environment/Dockerfile",
        "solution/patch.diff",
        "solution/solve.sh",
        "tests/test.sh",
        "tests/grade.py",
        "tests/test_feature.py",
        "tests/fail_to_pass.json",
        "tests/pass_to_pass.json",
    ]
    for rel in required:
        if not (task_dir / rel).is_file():
            errors.append(f"Missing required file: {rel}")

    if errors:
        return errors

    # Validate TOML + Harbor TaskConfig if available
    try:
        raw_toml = (task_dir / "task.toml").read_text(encoding="utf-8")
        parsed_toml = tomllib.loads(raw_toml)
        meta = parsed_toml.get("metadata", {}) if isinstance(parsed_toml, dict) else {}
        base_commit = str(meta.get("base_commit", "")).strip()
        if len(base_commit) != 40 or any(c not in "0123456789abcdefABCDEF" for c in base_commit):
            errors.append("task.toml [metadata].base_commit must be a 40-character commit hash")
        if not str(meta.get("repository", "")).strip():
            errors.append("task.toml [metadata].repository is required")
        if not str(meta.get("license", "")).strip():
            errors.append("task.toml [metadata].license is required")
        try:
            from harbor.models.task.config import TaskConfig  # type: ignore

            TaskConfig.model_validate_toml(raw_toml)
        except ImportError:
            pass
    except Exception as exc:
        errors.append(f"Invalid task.toml: {exc}")

    # Validate JSON test lists
    for jf in ("tests/fail_to_pass.json", "tests/pass_to_pass.json"):
        try:
            data = json.loads((task_dir / jf).read_text(encoding="utf-8"))
            if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
                errors.append(f"{jf} must be a JSON list of strings")
        except Exception as exc:
            errors.append(f"Invalid JSON in {jf}: {exc}")

    # Validate bash syntax and executable bits
    for sh in ("solution/solve.sh", "tests/test.sh"):
        sh_path = task_dir / sh
        if not os.access(sh_path, os.X_OK):
            errors.append(f"{sh} is not executable")
        proc = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            errors.append(f"bash -n failed on {sh}: {proc.stderr.strip()}")

    # Validate Python syntax on test_feature.py and grade.py
    for pyf in ("tests/test_feature.py", "tests/grade.py"):
        try:
            compile((task_dir / pyf).read_text(encoding="utf-8"), pyf, "exec")
        except SyntaxError as exc:
            errors.append(f"SyntaxError in {pyf}: {exc}")

    return errors


def package_harbor_task(
    task_dir: Path | str,
    proposal: FeatureProposal,
    base_commit: str,
    instruction_md: str,
    test_feature_py: str,
    fail_to_pass: list[str],
    pass_to_pass: list[str],
    patch_diff: str,
    *,
    repo_path: Path | str | None = None,
    use_offline_bundle: bool = False,
) -> Path:
    """Write a complete, lint-verified Harbor 0.25.x task folder."""
    task_path = Path(task_dir).resolve()
    if task_path.exists():
        shutil.rmtree(task_path)
    task_path.mkdir(parents=True, exist_ok=True)

    repo_meta = _detect_repo_metadata(repo_path)
    _write_lf(
        task_path / "task.toml",
        render_task_toml(
            task_id=proposal.task_id,
            title=proposal.title,
            subsystem_slug=proposal.subsystem_slug,
            base_commit=base_commit,
            repository=repo_meta["repository"],
            repo_name=repo_meta["repo_name"],
            release_tag=repo_meta["release_tag"],
            language=repo_meta["language"],
            license_name=repo_meta["license_name"],
        ),
    )
    _write_lf(task_path / "instruction.md", instruction_md)
    _write_lf(
        task_path / "environment" / "Dockerfile",
        render_dockerfile(base_commit=base_commit, use_offline_bundle=use_offline_bundle),
    )

    if use_offline_bundle and repo_path is not None:
        bundle_path = task_path / "environment" / "repo.bundle"
        subprocess.run(
            ["git", "-C", str(repo_path), "bundle", "create", str(bundle_path), base_commit],
            check=True,
            capture_output=True,
            text=True,
        )

    _write_lf(task_path / "solution" / "patch.diff", patch_diff)
    _write_lf(task_path / "solution" / "solve.sh", render_solve_sh(), executable=True)

    _write_lf(task_path / "tests" / "test.sh", render_test_sh(), executable=True)
    _write_lf(
        task_path / "tests" / "grade.py",
        GRADE_PY_PATH.read_text(encoding="utf-8"),
        executable=True,
    )
    _write_lf(task_path / "tests" / "test_feature.py", test_feature_py)
    _write_lf(task_path / "tests" / "fail_to_pass.json", json.dumps(fail_to_pass, indent=2))
    _write_lf(task_path / "tests" / "pass_to_pass.json", json.dumps(pass_to_pass, indent=2))

    lint_errors = lint_task_package(task_path)
    if lint_errors:
        raise RuntimeError(f"Task package lint failed for {task_path}: {lint_errors}")

    return task_path
