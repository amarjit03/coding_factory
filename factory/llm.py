"""Provider-agnostic LLM client with TPM/RPM pacing, SQLite response cache, and strict Pydantic JSON parsing.

Supports:
- Groq (OpenAI-compatible REST)
- OpenAI (OpenAI-compatible REST)
- OpenRouter (OpenAI-compatible REST)
- Google Gemini (native REST generateContent)
- Anthropic Claude (native REST /v1/messages)
- Custom OpenAI-compatible endpoints (e.g., vLLM/Ollama)

All API keys are read strictly from environment variables via FactoryConfig.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections import deque
from pathlib import Path
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from factory.config import FactoryConfig
from factory.context_engine import TokenCounter

T = TypeVar("T", bound=BaseModel)

OPENAI_COMPAT_URLS = {
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
}

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _is_reasoning_model(model: str) -> bool:
    m = model.lower()
    return any(tag in m for tag in ("gpt-oss", "qwen3", "deepseek-r1", "qwq", "/o1", "/o3", "/o4"))


class LLMError(RuntimeError):
    """Raised when an LLM request fails after retries or returns unparseable output."""


class _RateLimiter:
    """Sliding-window RPM and TPM pacer tuned for free-tier limits (e.g. Groq 8k TPM)."""

    def __init__(self, rpm_limit: int, tpm_limit: int) -> None:
        self.rpm_limit = max(1, rpm_limit)
        self.tpm_limit = max(1000, tpm_limit)
        self._req_times: deque[float] = deque()
        self._tok_events: deque[tuple[float, int]] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - 62.0
        while self._req_times and self._req_times[0] < cutoff:
            self._req_times.popleft()
        while self._tok_events and self._tok_events[0][0] < cutoff:
            self._tok_events.popleft()

    def wait_for_budget(self, estimated_tokens: int) -> None:
        while True:
            now = time.monotonic()
            self._prune(now)

            sleep_for = 0.0
            if len(self._req_times) >= self.rpm_limit:
                sleep_for = max(sleep_for, (self._req_times[0] + 62.0) - now)

            used_toks = sum(t for _, t in self._tok_events)
            # Only block if current window already has tokens and adding this call exceeds TPM
            if used_toks > 0 and (used_toks + estimated_tokens) > self.tpm_limit:
                sleep_for = max(sleep_for, (self._tok_events[0][0] + 62.0) - now)

            if sleep_for <= 0.0:
                self._req_times.append(now)
                self._tok_events.append((now, estimated_tokens))
                return
            time.sleep(min(sleep_for, 65.0))

    def record_actual_tokens(self, actual_tokens: int) -> None:
        if self._tok_events:
            ts, _ = self._tok_events[-1]
            self._tok_events[-1] = (ts, actual_tokens)


class _LLMCache:
    """Content-addressed SQLite cache for LLM responses."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS llm_responses (
                    cache_key TEXT PRIMARY KEY,
                    response_text TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL,
                    completion_tokens INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def get(self, key: str) -> tuple[str, int, int] | None:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT response_text, prompt_tokens, completion_tokens FROM llm_responses WHERE cache_key = ?",
                (key,),
            ).fetchone()
        return (row[0], int(row[1]), int(row[2])) if row else None

    def put(self, key: str, text: str, prompt_tokens: int, completion_tokens: int) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_responses (cache_key, response_text, prompt_tokens, completion_tokens)
                VALUES (?, ?, ?, ?)
                """,
                (key, text, prompt_tokens, completion_tokens),
            )
            conn.commit()


def extract_json_object(raw_text: str) -> str:
    """Extract a JSON object or array cleanly from markdown fences, <think> blocks, or prose."""
    text = _THINK_RE.sub("", raw_text).strip()
    if not text:
        raise ValueError("Empty LLM response")

    # 1) Direct parse
    if (text.startswith("{") and text.endswith("}")) or (text.startswith("[") and text.endswith("]")):
        try:
            json.loads(text)
            return text
        except json.JSONDecodeError:
            pass

    # 2) Fenced ```json ... ``` blocks
    for match in _FENCE_RE.finditer(text):
        candidate = match.group(1).strip()
        try:
            json.loads(candidate)
            return candidate
        except json.JSONDecodeError:
            continue

    # 3) Balanced brace scan
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        json.loads(candidate)
        return candidate

    raise ValueError(f"Could not locate valid JSON in LLM response: {text[:300]}")


class LLMClient:
    """Unified, rate-limit-aware, cached LLM client for all factory stages."""

    def __init__(
        self,
        config: FactoryConfig,
        token_counter: TokenCounter | None = None,
        enable_cache: bool = True,
    ) -> None:
        self.config = config
        self.counter = token_counter or TokenCounter()
        self.limiter = _RateLimiter(rpm_limit=config.rpm_limit, tpm_limit=config.tpm_limit)
        self.cache = _LLMCache(config.cache_dir / "llm_cache.sqlite") if enable_cache else None
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.cache_hits = 0

    def _cache_key(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        json_mode: bool,
        salt: str = "",
    ) -> str:
        payload = json.dumps(
            {
                "provider": self.config.llm_provider,
                "model": self.config.llm_model,
                "system": system_prompt,
                "user": user_prompt,
                "temperature": temperature,
                "json_mode": json_mode,
                "salt": salt,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 3000,
        json_mode: bool = False,
        cache_salt: str = "",
        bypass_cache: bool = False,
    ) -> str:
        """Send a single chat completion request with caching, pacing, and 429 retry backoff."""
        key = self._cache_key(system_prompt, user_prompt, temperature, json_mode, salt=cache_salt)
        if self.cache is not None and not bypass_cache:
            hit = self.cache.get(key)
            if hit is not None:
                text, _, _ = hit
                self.cache_hits += 1
                return text

        est_in = self.counter.count(system_prompt) + self.counter.count(user_prompt) + 64
        api_key = self.config.resolve_api_key()

        last_err: Exception | None = None
        for attempt in range(1, 7):
            self.limiter.wait_for_budget(est_in + min(max_tokens, 1500))
            try:
                text, p_toks, c_toks = self._dispatch_http(
                    api_key=api_key,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
                if not text.strip():
                    # Reasoning model may have exhausted token budget on hidden thinking; retry with higher cap
                    max_tokens = min(8192, max(max_tokens * 2, 4096))
                    time.sleep(1.0)
                    continue
                self.limiter.record_actual_tokens(p_toks + c_toks)
                self.total_prompt_tokens += p_toks
                self.total_completion_tokens += c_toks
                if self.cache is not None:
                    self.cache.put(key, text, p_toks, c_toks)
                return text
            except httpx.HTTPStatusError as exc:
                last_err = exc
                status = exc.response.status_code
                body_preview = exc.response.text[:400]
                if status in (429, 500, 502, 503, 504):
                    low_body = body_preview.lower()
                    # Fail fast on daily quota exhaustion (TPD / RPD) instead of sleeping silently
                    if status == 429 and (
                        "tokens per day" in low_body
                        or "requests per day" in low_body
                        or "requestsperday" in low_body
                        or "per day" in low_body
                        or "(tpd)" in low_body
                        or "(rpd)" in low_body
                    ):
                        raise LLMError(
                            f"Daily quota (TPD/RPD) exhausted for {self.config.llm_provider}/{self.config.llm_model}. "
                            f"Switch FACTORY_LLM_MODEL or provider in .env. Details: {body_preview}"
                        ) from exc
                    retry_after = exc.response.headers.get("retry-after")
                    wait_sec = float(retry_after) if (retry_after and retry_after.replace(".", "", 1).isdigit()) else min(60.0, 2.5 * (2 ** (attempt - 1)))
                    sleep_s = max(1.0, min(wait_sec + 1.0, 65.0))
                    print(
                        f"     [LLM] HTTP {status} from {self.config.llm_provider}/{self.config.llm_model}, "
                        f"retrying in {sleep_s:.0f}s (attempt {attempt}/6)...",
                        flush=True,
                    )
                    time.sleep(sleep_s)
                    continue
                raise LLMError(
                    f"LLM HTTP {status} from {self.config.llm_provider}/{self.config.llm_model}: {body_preview}"
                ) from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_err = exc
                time.sleep(min(30.0, 2.0 * attempt))

        sanitized_err = re.sub(r"([?&]key=)[^&\s'\"]+", r"\1***REDACTED***", str(last_err))
        raise LLMError(f"LLM request failed after retries: {sanitized_err}")

    def complete_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        temperature: float = 0.2,
        max_tokens: int = 3000,
        cache_salt: str = "",
        bypass_cache: bool = False,
    ) -> T:
        """Request strict JSON validated against a Pydantic v2 schema, with automatic repair retry."""
        schema_json = json.dumps(schema.model_json_schema(), indent=2)
        strict_system = (
            f"{system_prompt.strip()}\n\n"
            "OUTPUT CONTRACT:\n"
            "Return ONLY a single valid JSON object matching this exact JSON Schema. "
            "Do not include markdown prose outside the JSON object.\n"
            f"JSON Schema:\n{schema_json}"
        )

        raw = self.complete(
            strict_system,
            user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
            cache_salt=cache_salt,
            bypass_cache=bypass_cache,
        )

        try:
            extracted = extract_json_object(raw)
            return schema.model_validate_json(extracted)
        except (ValueError, ValidationError, json.JSONDecodeError) as first_err:
            repair_prompt = (
                f"Your previous JSON output failed validation with this error:\n{first_err}\n\n"
                f"Previous output:\n{raw[:2000]}\n\n"
                "Return ONLY the corrected, valid JSON object conforming strictly to the JSON Schema."
            )
            repaired = self.complete(
                strict_system,
                repair_prompt,
                temperature=0.0,
                max_tokens=max_tokens,
                json_mode=True,
                cache_salt=f"{cache_salt}:repair",
                bypass_cache=True,
            )
            try:
                extracted = extract_json_object(repaired)
                return schema.model_validate_json(extracted)
            except (ValueError, ValidationError, json.JSONDecodeError) as second_err:
                raise LLMError(
                    f"Structured output failed schema {schema.__name__} after repair: {second_err}"
                ) from second_err

    def _dispatch_http(
        self,
        *,
        api_key: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> tuple[str, int, int]:
        provider = self.config.llm_provider
        if provider == "gemini":
            return self._call_gemini(api_key, system_prompt, user_prompt, temperature, max_tokens, json_mode)
        if provider == "anthropic":
            return self._call_anthropic(api_key, system_prompt, user_prompt, temperature, max_tokens)
        return self._call_openai_compat(api_key, system_prompt, user_prompt, temperature, max_tokens, json_mode)

    def _call_openai_compat(
        self,
        api_key: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> tuple[str, int, int]:
        url = self.config.llm_base_url or OPENAI_COMPAT_URLS.get(self.config.llm_provider)
        if not url:
            raise LLMError(f"No endpoint URL configured for provider '{self.config.llm_provider}'")

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        is_reasoning = _is_reasoning_model(self.config.llm_model)
        est_prompt_tokens = self.counter.count(system_prompt) + self.counter.count(user_prompt) + 120
        effective_max_tokens = max(max_tokens, 4096) if is_reasoning else max_tokens
        # Groq enforces (prompt_tokens + max_tokens) <= TPM limit (HTTP 413 if exceeded).
        # Dynamically clamp max_tokens so every single request stays safely below tpm_limit!
        if self.config.llm_provider == "groq":
            headroom = max(1200, self.config.tpm_limit - est_prompt_tokens - 150)
            effective_max_tokens = min(effective_max_tokens, headroom)

        body: dict = {
            "model": self.config.llm_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": effective_max_tokens,
        }
        if self.config.llm_provider == "groq" and "gpt-oss" in self.config.llm_model.lower():
            # Keep reasoning concise so hidden CoT stays well within Groq's 8k TPM & never starves content
            body["reasoning_effort"] = "low"

        # Avoid Groq's brittle server-side json_validate_failed on reasoning models; rely on local Pydantic repair
        use_server_json = json_mode and not (self.config.llm_provider == "groq" and is_reasoning)
        if use_server_json:
            body["response_format"] = {"type": "json_object"}

        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, headers=headers, json=body)
            if resp.status_code == 413:
                # Automatically trim max_tokens if provider's tokenizer counted slightly higher
                body["max_tokens"] = max(1024, int(body["max_tokens"] * 0.7))
                resp = client.post(url, headers=headers, json=body)
            if resp.status_code == 400:
                err_txt = resp.text
                retried = False
                if "response_format" in err_txt or "json_validate_failed" in err_txt:
                    body.pop("response_format", None)
                    body["max_tokens"] = min(max(effective_max_tokens, 4096), max(1200, self.config.tpm_limit - est_prompt_tokens - 100)) if self.config.llm_provider == "groq" else max(effective_max_tokens, 6000)
                    retried = True
                if "reasoning_effort" in err_txt:
                    body.pop("reasoning_effort", None)
                    retried = True
                if retried:
                    resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()

        msg = data["choices"][0]["message"]
        text = _THINK_RE.sub("", (msg.get("content") or "")).strip()
        usage = data.get("usage") or {}
        p_toks = int(usage.get("prompt_tokens") or self.counter.count(system_prompt + user_prompt))
        c_toks = int(usage.get("completion_tokens") or self.counter.count(text))
        return text, p_toks, c_toks

    def _call_gemini(
        self,
        api_key: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> tuple[str, int, int]:
        model = self.config.llm_model
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        gen_cfg: dict = {
            "temperature": temperature,
            "maxOutputTokens": max(max_tokens, 4096),
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_cfg,
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()

        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError(f"Gemini returned no candidates: {data}")
        parts = candidates[0].get("content", {}).get("parts", [])
        # Skip internal thinking parts (`thought: true`) so only final output text is extracted
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if not text:
            text = "".join(p.get("text", "") for p in parts)
        usage = data.get("usageMetadata") or {}
        p_toks = int(usage.get("promptTokenCount") or self.counter.count(system_prompt + user_prompt))
        c_toks = int(usage.get("candidatesTokenCount") or self.counter.count(text))
        return text, p_toks, c_toks

    def _call_anthropic(
        self,
        api_key: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, int, int]:
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.config.llm_model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()

        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = data.get("usage") or {}
        p_toks = int(usage.get("input_tokens") or self.counter.count(system_prompt + user_prompt))
        c_toks = int(usage.get("output_tokens") or self.counter.count(text))
        return text, p_toks, c_toks
