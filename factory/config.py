"""Configuration and strict environment-variable API key loading."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import BaseModel, Field

DEFAULT_BASE_COMMIT = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"

PROVIDER_API_KEY_ENV = {
    "groq": "GROQ_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "custom": "FACTORY_LLM_API_KEY",
}

PROVIDER_DEFAULT_MODELS = {
    "groq": "qwen/qwen3.8-27b",
    "gemini": "gemini-3.1-flash-lite",
    "openai": "gpt-4.1",
    "anthropic": "claude-sonnet-4-20250514",
    "openrouter": "anthropic/claude-sonnet-4",
    "custom": "qwen2.5-coder:7b",
}


def load_dotenv_file(dotenv_path: Path | str = ".env") -> None:
    """Load simple KEY=VALUE lines from .env into os.environ without overwriting existing vars."""
    path = Path(dotenv_path)
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ and val:
            os.environ[key] = val


def detect_provider_from_env() -> str:
    """Auto-detect configured LLM provider from FACTORY_LLM_PROVIDER or available API keys."""
    explicit = os.environ.get("FACTORY_LLM_PROVIDER", "").strip().lower()
    if explicit:
        return explicit
    for provider in ("groq", "gemini", "openai", "anthropic", "openrouter"):
        env_var = PROVIDER_API_KEY_ENV[provider]
        if os.environ.get(env_var, "").strip():
            return provider
    return "groq"


class FactoryConfig(BaseModel):
    """Runtime settings for the Automated Coding Task Factory."""

    repo_path: Path
    base_commit: str = DEFAULT_BASE_COMMIT
    package_root: str = "src/click"
    num_tasks: int = 5
    output_dir: Path = Path("tasks")
    logs_dir: Path = Path("validation_logs")
    report_path: Path = Path("VALIDATION_REPORT.md")
    cache_dir: Path = Path(".factory_cache")
    state_dir: Path = Path(".factory_state")
    tmp_dir: Path = Path(".factory_tmp")

    # LLM settings (keys strictly resolved from environment variables)
    llm_provider: str = Field(default_factory=detect_provider_from_env)
    llm_model: str = ""
    llm_base_url: str = ""
    max_prompt_tokens: int = 4200
    tpm_limit: int = 7500
    rpm_limit: int = 25

    # Verification & mutation settings
    max_retries: int = 3
    mutants_per_task: int = 3
    harbor_bin: str = "harbor"
    docker_image_tag: str = "coding-factory-click-base:8.5.1"
    use_offline_bundle: bool = False
    allow_proposal_fallback: bool = True
    enable_test_hardening: bool = True
    resume: bool = False

    @classmethod
    def from_env(cls, **overrides) -> FactoryConfig:
        load_dotenv_file()
        provider = (
            overrides.get("llm_provider")
            or detect_provider_from_env()
        ).lower()
        model = (
            overrides.get("llm_model")
            or os.environ.get("FACTORY_LLM_MODEL", "").strip()
            or PROVIDER_DEFAULT_MODELS.get(provider, "openai/gpt-oss-120b")
        )
        base_url = overrides.get("llm_base_url") or os.environ.get("FACTORY_LLM_BASE_URL", "").strip()

        def _env_int(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            return int(raw) if raw.isdigit() else default

        merged = {
            "llm_provider": provider,
            "llm_model": model,
            "llm_base_url": base_url,
            "max_prompt_tokens": _env_int("FACTORY_MAX_PROMPT_TOKENS", 4200),
            "tpm_limit": _env_int("FACTORY_TPM_LIMIT", 7500),
            "rpm_limit": _env_int("FACTORY_RPM_LIMIT", 25),
            "max_retries": _env_int("FACTORY_MAX_RETRIES", 3),
            "mutants_per_task": _env_int("FACTORY_MUTANTS_PER_TASK", 3),
        }
        merged.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**merged)

    def resolve_api_key(self) -> str:
        """Read the API key strictly from environment variables."""
        env_var = PROVIDER_API_KEY_ENV.get(self.llm_provider, "FACTORY_LLM_API_KEY")
        key = os.environ.get(env_var, "").strip()
        if not key and self.llm_provider != "custom":
            raise RuntimeError(
                f"Missing API key environment variable '{env_var}' for provider '{self.llm_provider}'. "
                f"Export {env_var} or configure .env (see .env.example)."
            )
        return key
