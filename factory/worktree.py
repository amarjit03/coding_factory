"""Safe disposable Git worktree manager enforcing clean base repo isolation."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


class GitIsolationError(RuntimeError):
    """Raised when git verification or worktree isolation fails."""


def _run_git(repo_path: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        raise GitIsolationError(
            f"git {' '.join(args)} failed (rc={result.returncode}): {result.stderr.strip()}"
        )
    return result


def verify_clean_commit(repo_path: Path, base_commit: str) -> str:
    """Verify repo exists, base_commit resolves to a 40-char commit, and working tree is clean."""
    repo_path = repo_path.resolve()
    if not (repo_path / ".git").exists():
        raise GitIsolationError(f"Not a git repository: {repo_path}")

    resolved = _run_git(repo_path, "rev-parse", "--verify", f"{base_commit}^{{commit}}").stdout.strip()
    if len(resolved) != 40:
        raise GitIsolationError(f"Invalid commit SHA: {base_commit}")
    if len(base_commit) == 40 and resolved != base_commit:
        raise GitIsolationError(f"Resolved commit {resolved} != requested {base_commit}")

    status = _run_git(repo_path, "status", "--porcelain").stdout.strip()
    if status:
        raise GitIsolationError(
            f"Base repository {repo_path} is dirty. Clean it before running the factory:\n{status}"
        )
    return resolved


class DisposableWorktree:
    """Context manager creating a detached temporary git worktree at base_commit."""

    def __init__(
        self,
        repo_path: Path | str,
        base_commit: str,
        temp_root: Path | str | None = None,
        prefix: str = "factory_wt_",
    ) -> None:
        self.repo_path = Path(repo_path).resolve()
        self.base_commit = base_commit
        self.temp_root = Path(temp_root).resolve() if temp_root else None
        self.prefix = prefix
        self.worktree_path: Path | None = None
        self._resolved_commit: str | None = None

    def __enter__(self) -> DisposableWorktree:
        self._resolved_commit = verify_clean_commit(self.repo_path, self.base_commit)
        if self.temp_root is not None:
            self.temp_root.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(
            tempfile.mkdtemp(
                prefix=self.prefix,
                dir=str(self.temp_root) if self.temp_root else None,
            )
        )
        # Remove empty dir created by mkdtemp so `git worktree add` creates it cleanly
        tmp_dir.rmdir()
        _run_git(self.repo_path, "worktree", "add", "--detach", str(tmp_dir), self._resolved_commit)
        self.worktree_path = tmp_dir
        return self

    @property
    def path(self) -> Path:
        if self.worktree_path is None:
            raise GitIsolationError("Worktree has not been entered yet.")
        return self.worktree_path

    def export_patch(self) -> str:
        """Export a clean unified git diff (including newly added files) from the worktree."""
        wt = self.path
        # Mark untracked files with intent-to-add so `git diff HEAD` captures them cleanly
        untracked = _run_git(wt, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
        untracked = [p for p in untracked if p.strip()]
        if untracked:
            _run_git(wt, "add", "-N", "--", *untracked)
        try:
            diff_text = _run_git(wt, "diff", "--no-ext-diff", "HEAD").stdout
        finally:
            if untracked:
                _run_git(wt, "reset", "--", *untracked, check=False)
        return diff_text

    def check_patch(self, patch_text: str) -> tuple[bool, str]:
        """Verify patch_text applies cleanly against base_commit using `git apply --check`."""
        wt = self.path
        proc = subprocess.run(
            ["git", "-C", str(wt), "apply", "--check", "--whitespace=nowarn", "-"],
            input=patch_text,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0, proc.stderr.strip()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.worktree_path is not None:
            _run_git(self.repo_path, "worktree", "remove", "--force", str(self.worktree_path), check=False)
            if self.worktree_path.exists():
                shutil.rmtree(self.worktree_path, ignore_errors=True)
            _run_git(self.repo_path, "worktree", "prune", check=False)
            self.worktree_path = None
