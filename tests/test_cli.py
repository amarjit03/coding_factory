"""End-to-end CLI tests for the `benchforge` / `python -m factory` application."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

from factory import __version__
from factory.cli import main

WORKSPACE = Path(__file__).resolve().parent.parent


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "factory", *args],
        cwd=str(WORKSPACE),
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_version_and_help() -> None:
    res = _run_cli("--version")
    assert res.returncode == 0
    assert __version__ in res.stdout

    h = _run_cli("--help")
    assert h.returncode == 0
    for cmd in ("init", "doctor", "run", "list", "inspect", "verify", "mutate", "audit", "bundle", "completion", "ui"):
        assert cmd in h.stdout


def test_cli_list_and_inspect_json(capsys) -> None:
    rc = main(["list", "--tasks-dir", str(WORKSPACE / "tasks"), "--logs-dir", str(WORKSPACE / "validation_logs"), "--json"])
    assert rc == 0
    items = json.loads(capsys.readouterr().out)
    assert len(items) == 5
    assert all(it["nop_reward"] == 0.0 and it["oracle_reward"] == 1.0 for it in items)

    rc2 = main(["inspect", "task_01", "--tasks-dir", str(WORKSPACE / "tasks"), "--logs-dir", str(WORKSPACE / "validation_logs"), "--json"])
    assert rc2 == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["task_id"] == "task_01"
    assert detail["metadata"]["license"] == "BSD-3-Clause"
    assert "RegexMatch" in detail["patch_diff"]


def test_cli_inspect_rich_and_missing_task_exit_code(capsys) -> None:
    rc = main(
        [
            "inspect",
            "task_01",
            "--tasks-dir",
            str(WORKSPACE / "tasks"),
            "--logs-dir",
            str(WORKSPACE / "validation_logs"),
            "--spec",
            "--diff",
            "--mutants",
            "--no-color",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "task_01" in out
    assert "RegexMatch" in out

    rc_missing = main(["inspect", "task_does_not_exist", "--tasks-dir", str(WORKSPACE / "tasks"), "--no-color"])
    assert rc_missing == 2


def test_cli_completion_scripts(capsys) -> None:
    for sh, marker in (("bash", "complete -F _benchforge_complete"), ("zsh", "compdef _benchforge"), ("fish", "complete -c benchforge")):
        rc = main(["completion", sh])
        assert rc == 0
        out = capsys.readouterr().out
        assert marker in out


def test_cli_init_non_interactive_creates_secure_env(tmp_path: Path) -> None:
    rc = main(["init", "--workspace", str(tmp_path), "--provider", "gemini", "--non-interactive", "--no-color"])
    assert rc in (0, 1)  # doctor may warn/pass depending on repo presence
    env_file = tmp_path / ".env"
    assert env_file.is_file()
    content = env_file.read_text(encoding="utf-8")
    assert "FACTORY_LLM_PROVIDER=gemini" in content
    mode = stat.S_IMODE(env_file.stat().st_mode)
    assert mode == 0o600


def test_cli_bundle_excludes_secrets_and_packs_deliverables(tmp_path: Path, capsys) -> None:
    out_tar = tmp_path / "judge_bundle.tar.gz"
    rc = main(
        [
            "bundle",
            "--workspace",
            str(WORKSPACE),
            "--out",
            str(out_tar),
            "--json",
        ]
    )
    assert rc == 0
    meta = json.loads(capsys.readouterr().out)
    assert meta["files"] > 50
    assert out_tar.is_file()

    with tarfile.open(out_tar, "r:gz") as tf:
        names = tf.getnames()
    assert "benchforge-submission/README.md" in names
    assert "benchforge-submission/ARCHITECTURE.md" in names
    assert "benchforge-submission/VALIDATION_REPORT.md" in names
    assert "benchforge-submission/tasks/task_01/task.toml" in names
    assert "benchforge-submission/docs/CODEBASE_CONTEXT_STORAGE.md" in names
    # Strictly no secrets, venv, git metadata, or caches!
    assert not any(n.endswith("/.env") for n in names)
    assert not any("/.venv/" in n or "/.git/" in n or "/.cache/" in n or "/.factory_cache/" in n for n in names)


def test_installed_benchforge_console_script_exists() -> None:
    bf_bin = Path(sys.executable).parent / "benchforge"
    if not bf_bin.is_file():
        return
    res = subprocess.run([str(bf_bin), "--version"], capture_output=True, text=True, check=False)
    assert res.returncode == 0
    assert f"benchforge {__version__}" in res.stdout
