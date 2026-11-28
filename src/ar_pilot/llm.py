"""Configurable LLM adapter (httpx-based, provider-agnostic)."""

from __future__ import annotations

import hashlib
import math
import os
import random
import time
import uuid
from dataclasses import dataclass, asdict, field, replace
from threading import Lock
from typing import Any, Protocol

import httpx
from dotenv import load_dotenv

from .recovery import next_daily_reset, retry_information, utc_timestamp


@dataclass
class LLMConfig:
    provider: str = "openai"  # openai | anthropic | openai_compatible
    model: str = "gpt-4o-mini"
    api_key: str | None = field(default=None, repr=False)
    base_url: str | None = None
    temperature: float | None = 0.2
    max_tokens: int | None = 2000
    timeout: int = 120
    seed: int | None = None
    retries: int = 5
    request_interval: float = 30.0
    retry_base_delay: float = 15.0
    retry_jitter: float = 0.20
    reasoning_effort: str | None = None

    def validate(self) -> None:
        if not isinstance(self.timeout, (int, float)) or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("LLM timeout must be positive and finite")
        if self.provider == "codex":
            if not self.model or self.reasoning_effort not in {"minimal", "low", "medium", "high", "xhigh"}:
                raise ValueError("Codex needs a model and reasoning_effort (minimal, low, medium, high or xhigh)")
            if self.api_key or self.base_url or self.retries:
                raise ValueError("Codex uses the existing ChatGPT login and checkpoint retries")
            if any(value is not None for value in (self.temperature, self.max_tokens, self.seed)):
                raise ValueError("Codex CLI does not expose temperature, max_tokens or seed")
        if type(self.retries) is not int or not 0 <= self.retries <= 5:
            raise ValueError("LLM retries must be an integer from 0 through 5")
        for name in ("request_interval", "retry_base_delay", "retry_jitter"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite, nonnegative number")

    @classmethod
    def from_env(cls) -> "LLMConfig":
        load_dotenv()
        seed_raw = os.getenv("LLM_SEED", "").strip()
        return cls(
            provider=os.getenv("LLM_PROVIDER", "openai"),
            model=os.getenv("LLM_MODEL", "gpt-4o-mini"),
            api_key=os.getenv("LLM_API_KEY") or None,
            base_url=os.getenv("LLM_BASE_URL") or None,
            temperature=float(os.getenv("LLM_TEMPERATURE", "0.2")),
            max_tokens=int(os.getenv("LLM_MAX_TOKENS", "2000")),
            timeout=int(os.getenv("LLM_TIMEOUT", "120")),
            seed=int(seed_raw) if seed_raw else None,
            retries=int(os.getenv("LLM_RETRIES", "5")),
            request_interval=float(os.getenv("LLM_REQUEST_INTERVAL", "30")),
            retry_base_delay=float(os.getenv("LLM_RETRY_BASE_DELAY", "15")),
            retry_jitter=float(os.getenv("LLM_RETRY_JITTER", "0.2")),
        )

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "LLMConfig":
        if d.get("provider") == "codex":
            if not d.get("model"):
                raise ValueError("Specify the Codex model in the experiment config")
            cfg = cls(provider="codex", temperature=None, max_tokens=None, retries=0,
                      request_interval=0, reasoning_effort="low")
        else:
            cfg = cls.from_env()
        for k, v in d.items():
            if hasattr(cfg, k) and v is not None:
                setattr(cfg, k, v)
        # allow api_key from env if missing
        if not cfg.api_key and cfg.provider != "codex":
            cfg.api_key = os.getenv("LLM_API_KEY")
        if cfg.seed == "":
            cfg.seed = None
        cfg.validate()
        return cfg


@dataclass
class LLMResponse:
    text: str
    raw: dict[str, Any]
    prompt_tokens: int | None
    completion_tokens: int | None
    elapsed_seconds: float
    error: str | None = None
    failure_kind: str | None = None
    http_status: int | None = None
    retry_at: str | None = None
    request_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class GenerationProvider(Protocol):
    def complete(self, prompt: str) -> LLMResponse: ...

    def config_dict(self) -> dict[str, Any]: ...


class LLMClient:
    def __init__(self, config: LLMConfig, *, on_attempt=None, last_request_finished: float = 0.0,
                 retry_not_before: float = 0.0):
        config.validate()
        self.config = config
        self.on_attempt = on_attempt or (lambda event: None)
        self.last_request_finished = last_request_finished
        self.retry_not_before = retry_not_before
        self._lock = Lock()
        self._quota_until = 0.0

    def complete(self, prompt: str, system: str | None = None) -> LLMResponse:
        with self._lock:
            return self._complete(prompt, system)

    def _complete(self, prompt: str, system: str | None) -> LLMResponse:
        config = self.config
        if self._quota_until > time.time():
            return LLMResponse("", {}, None, None, 0.0, "Gemini daily quota exhausted",
                               "daily_quota", 429, utc_timestamp(self._quota_until))
        request_id = uuid.uuid4().hex
        prompt_sha = hashlib.sha256(prompt.encode()).hexdigest()
        started = time.time()
        retry_not_before = self.retry_not_before
        for attempt in range(1, config.retries + 2):
            wait = max(0.0, self.last_request_finished + config.request_interval - time.time(),
                       retry_not_before - time.time())
            event = {
                "request_id": request_id, "prompt_sha256": prompt_sha, "attempt": attempt,
                "wait_seconds": round(wait, 3),
            }
            if wait:
                time.sleep(wait)
            sent_at = time.time()
            self.on_attempt({**event, "event": "started", "timestamp_utc": utc_timestamp(sent_at)})
            http_status, hint, kind, error, quotas = None, 0.0, None, None, []
            response = None
            quota_limits = {}
            try:
                response = self._call(prompt, system)
                http_status = response.http_status
                kind, error = response.failure_kind, response.error
            except httpx.HTTPStatusError as exc:
                http_status = exc.response.status_code
                hint, daily, quotas, quota_limits = retry_information(exc.response, time.time())
                if http_status == 429:
                    kind = "daily_quota" if daily else "rate_limit"
                elif http_status == 503:
                    kind = "service_unavailable"
                else:
                    kind = "http_error"
                if config.api_key:
                    quotas = [quota for quota in quotas if config.api_key not in quota]
                    quota_limits = {name: value for name, value in quota_limits.items() if name in quotas}
                error = f"HTTP {http_status} ({kind})"
            except httpx.TransportError as exc:
                kind, error = "transport_error", type(exc).__name__
            self.last_request_finished = finished = time.time()
            retry_at, scheduled_wait = None, 0.0
            can_retry = attempt <= config.retries and kind in {"rate_limit", "service_unavailable", "transport_error"}
            if kind == "daily_quota":
                self._quota_until = max(next_daily_reset(finished), finished + hint)
                retry_at = utc_timestamp(self._quota_until)
            elif kind in {"rate_limit", "service_unavailable", "transport_error"}:
                if can_retry:
                    base = config.retry_base_delay * 2 ** (attempt - 1)
                    jitter = random.uniform(0, base * config.retry_jitter)
                    scheduled_wait = max(config.request_interval, base + jitter, hint)
                    retry_not_before = finished + scheduled_wait
                elif hint > 0 or kind == "rate_limit":
                    retry_at = utc_timestamp(finished + max(config.request_interval, hint))
            self.on_attempt({
                **event, "event": "finished", "timestamp_utc": utc_timestamp(finished),
                "elapsed_seconds": round(finished - sent_at, 3), "http_status": http_status,
                "failure_kind": kind, "error": error, "quota_ids": quotas, "quota_limits": quota_limits,
                "server_wait_seconds": hint or None, "next_wait_seconds": round(scheduled_wait, 3),
                "retry_at": retry_at,
            })
            if response is not None:
                return replace(response, request_id=request_id)
            if not can_retry:
                return LLMResponse("", {}, None, None, finished - started, error,
                                   kind, http_status, retry_at, request_id)
        raise RuntimeError("Retry loop exhausted without a result")

    def _call(self, prompt: str, system: str | None) -> LLMResponse:
        c = self.config
        start = time.time()
        if c.provider in ("openai", "openai_compatible"):
            base = c.base_url or "https://api.openai.com/v1"
            url = base.rstrip("/") + "/chat/completions"
            headers = {"Authorization": f"Bearer {c.api_key}", "Content-Type": "application/json"}
            messages = []
            if system:
                messages.append({"role": "system", "content": system})
            messages.append({"role": "user", "content": prompt})
            body: dict[str, Any] = {
                "model": c.model,
                "messages": messages,
                "temperature": c.temperature,
                "max_tokens": c.max_tokens,
            }
            if c.seed is not None:
                body["seed"] = c.seed
            with httpx.Client(timeout=c.timeout) as client:
                r = client.post(url, headers=headers, json=body)
                r.raise_for_status()
                try:
                    data = r.json()
                except ValueError:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
            choices = data.get("choices")
            first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
            message = first.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            text = content if isinstance(content, str) else ""
            usage = data.get("usage") or {}
            if not isinstance(usage, dict):
                usage = {}
            return LLMResponse(
                text=text,
                raw=data,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                elapsed_seconds=time.time() - start,
                http_status=r.status_code,
            )
        if c.provider == "anthropic":
            base = c.base_url or "https://api.anthropic.com"
            url = base.rstrip("/") + "/v1/messages"
            headers = {
                "x-api-key": c.api_key or "",
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            body = {
                "model": c.model,
                "max_tokens": c.max_tokens,
                "temperature": c.temperature,
                "messages": [{"role": "user", "content": prompt}],
            }
            if system:
                body["system"] = system
            with httpx.Client(timeout=c.timeout) as client:
                r = client.post(url, headers=headers, json=body)
                r.raise_for_status()
                try:
                    data = r.json()
                except ValueError:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
            text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            usage = data.get("usage", {})
            return LLMResponse(
                text=text,
                raw=data,
                prompt_tokens=usage.get("input_tokens"),
                completion_tokens=usage.get("output_tokens"),
                elapsed_seconds=time.time() - start,
                http_status=r.status_code,
            )
        raise ValueError(f"Unknown provider: {c.provider}")

    def config_dict(self) -> dict[str, Any]:
        d = asdict(self.config)
        d.pop("api_key", None)
        d.pop("reasoning_effort", None)
        return d
