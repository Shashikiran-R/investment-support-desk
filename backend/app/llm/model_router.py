from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import lru_cache
import json
import logging
import os
import re
import time
from typing import Any, TypeVar
import uuid

import httpx
from pydantic import BaseModel

from app.config import Settings, get_settings, load_model_routing_manifest
from app.security.log_sanitizer import PIILeakageException
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

logger = logging.getLogger("isd.llm.telemetry")

TModel = TypeVar("TModel", bound=BaseModel)


class ModelRouterError(RuntimeError):
    """Raised when LLM or embedding dispatch fails across primary and fallback profiles."""


@dataclass(frozen=True, slots=True)
class AgentModelSpec:
    profile_name: str
    provider: str
    model: str
    temperature: float
    max_tokens: int
    timeout_ms: int
    response_format: str | None
    prompt_caching: bool


@dataclass(frozen=True, slots=True)
class EmbeddingModelSpec:
    profile_name: str
    provider: str
    model: str
    dimensions: int
    batch_size: int


@dataclass(frozen=True, slots=True)
class LLMCallTelemetry:
    call_id: str
    operation: str  # "chat" | "embedding"
    agent_name: str
    profile: str
    provider: str
    model: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cache_hit: bool
    cached_tokens: int = 0
    fallback_used: bool = False
    timestamp_utc: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class LLMResponse:
    content: str
    telemetry: LLMCallTelemetry
    parsed_json: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class EmbeddingResponse:
    embeddings: list[list[float]]
    dimensions: int
    telemetry: LLMCallTelemetry


_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    fence_match = _JSON_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    loaded = json.loads(cleaned)
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected top-level JSON object from model, received {type(loaded).__name__}")
    return loaded


def _split_provider_and_model(raw_model: str, default_provider: str) -> tuple[str, str]:
    if "/" in raw_model:
        prefix, model_id = raw_model.split("/", 1)
        return prefix.lower().strip(), model_id.strip()
    return default_provider.lower().strip(), raw_model.strip()


class ModelRouter:
    """
    Unified Provider-Agnostic Async Model Router (detailed-architecture.md Section 4.4).
      - Supports Ollama (local free models), Anthropic Claude (with prompt caching headers),
        Google Gemini (with JSON schema mode & batch embeddings), and OpenAI-compatible endpoints.
      - Enforces Zero-PII outbound check prior to every network request.
      - Emits structured per-call telemetry (`model`, `latency_ms`, `prompt_tokens`,
        `completion_tokens`, `cache_hit`).
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        routing_manifest: dict[str, Any] | None = None,
        active_profile: str | None = None,
        pii_firewall: PIIFirewall | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        max_telemetry_records: int = 1000,
    ) -> None:
        self._settings = settings or get_settings()
        self._manifest = routing_manifest or load_model_routing_manifest()
        self._profiles: dict[str, dict[str, Any]] = self._manifest.get("profiles", {})
        self._active_profile = (
            active_profile
            or self._settings.model_routing_profile
            or self._manifest.get("default_profile", "cloud_gemini")
        )
        if self._active_profile not in self._profiles:
            raise ValueError(
                f"Unknown routing profile '{self._active_profile}'. "
                f"Available profiles: {sorted(self._profiles.keys())}"
            )
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._http_transport = http_transport
        self._emit_metrics = bool(
            self._manifest.get("telemetry", {}).get("emit_structured_metrics", True)
        )
        self._telemetry_buffer: deque[LLMCallTelemetry] = deque(maxlen=max_telemetry_records)

    @property
    def active_profile(self) -> str:
        return self._active_profile

    @property
    def telemetry_history(self) -> list[LLMCallTelemetry]:
        return list(self._telemetry_buffer)

    def clear_telemetry(self) -> None:
        self._telemetry_buffer.clear()

    def get_telemetry_summary(self) -> dict[str, Any]:
        records = list(self._telemetry_buffer)
        if not records:
            return {
                "total_calls": 0,
                "total_prompt_tokens": 0,
                "total_completion_tokens": 0,
                "cache_hits": 0,
                "avg_latency_ms": 0.0,
            }
        latencies = [r.latency_ms for r in records]
        return {
            "total_calls": len(records),
            "total_prompt_tokens": sum(r.prompt_tokens for r in records),
            "total_completion_tokens": sum(r.completion_tokens for r in records),
            "cache_hits": sum(1 for r in records if r.cache_hit),
            "avg_latency_ms": round(sum(latencies) / len(latencies), 2),
        }

    def resolve_agent_spec(
        self,
        agent_name: str,
        *,
        profile_override: str | None = None,
    ) -> AgentModelSpec:
        profile_key = profile_override or self._active_profile
        profile_cfg = self._profiles.get(profile_key)
        if not profile_cfg:
            raise ValueError(f"Routing profile '{profile_key}' is not configured.")
        agents_cfg = profile_cfg.get("agents", {})
        if agent_name not in agents_cfg:
            raise KeyError(
                f"Agent '{agent_name}' not configured in profile '{profile_key}' "
                f"(available: {sorted(agents_cfg.keys())})"
            )
        agent_cfg = agents_cfg[agent_name]
        provider, model_id = _split_provider_and_model(
            str(agent_cfg["model"]),
            str(profile_cfg.get("provider", "ollama")),
        )
        return AgentModelSpec(
            profile_name=profile_key,
            provider=provider,
            model=model_id,
            temperature=float(agent_cfg.get("temperature", 0.0)),
            max_tokens=int(agent_cfg.get("max_tokens", 384)),
            timeout_ms=int(agent_cfg.get("timeout_ms", 5000)),
            response_format=agent_cfg.get("response_format"),
            prompt_caching=bool(agent_cfg.get("prompt_caching", False)),
        )

    def resolve_embedding_spec(self, *, profile_override: str | None = None) -> EmbeddingModelSpec:
        profile_key = profile_override or self._active_profile
        profile_cfg = self._profiles.get(profile_key)
        if not profile_cfg or "embeddings" not in profile_cfg:
            raise ValueError(f"Profile '{profile_key}' lacks an 'embeddings' section.")
        emb_cfg = profile_cfg["embeddings"]
        provider, model_id = _split_provider_and_model(
            str(emb_cfg["model"]),
            str(profile_cfg.get("provider", "ollama")),
        )
        return EmbeddingModelSpec(
            profile_name=profile_key,
            provider=provider,
            model=model_id,
            dimensions=int(emb_cfg.get("dimensions", 768)),
            batch_size=int(emb_cfg.get("batch_size", 32)),
        )

    async def complete(
        self,
        agent_name: str,
        messages: list[dict[str, str]],
        *,
        system_prompt: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool | None = None,
        profile_override: str | None = None,
        allow_fallback: bool = True,
    ) -> LLMResponse:
        """Executes a Zero-PII verified async chat completion for `agent_name`."""
        self._assert_messages_pii_clean(agent_name=agent_name, system_prompt=system_prompt, messages=messages)

        primary_profile = profile_override or self._active_profile
        fallback_profile = self._profiles.get(primary_profile, {}).get("fallback_profile")

        try:
            return await self._dispatch_chat(
                agent_name=agent_name,
                profile_name=primary_profile,
                messages=messages,
                system_prompt=system_prompt,
                temperature_override=temperature,
                max_tokens_override=max_tokens,
                expect_json_override=expect_json,
                fallback_used=False,
            )
        except PIILeakageException:
            raise
        except Exception as primary_exc:
            if allow_fallback and fallback_profile and fallback_profile in self._profiles:
                logger.warning(
                    "Primary profile '%s' failed for agent '%s' (%s); falling back to '%s'",
                    primary_profile,
                    agent_name,
                    primary_exc.__class__.__name__,
                    fallback_profile,
                )
                return await self._dispatch_chat(
                    agent_name=agent_name,
                    profile_name=str(fallback_profile),
                    messages=messages,
                    system_prompt=system_prompt,
                    temperature_override=temperature,
                    max_tokens_override=max_tokens,
                    expect_json_override=expect_json,
                    fallback_used=True,
                )
            raise ModelRouterError(
                f"LLM completion failed for agent '{agent_name}' on profile '{primary_profile}': "
                f"{primary_exc.__class__.__name__}: {primary_exc}"
            ) from primary_exc

    async def complete_structured(
        self,
        agent_name: str,
        messages: list[dict[str, str]],
        response_model: type[TModel],
        *,
        system_prompt: str | None = None,
        temperature: float | None = None,
        profile_override: str | None = None,
        allow_fallback: bool = True,
    ) -> tuple[TModel, LLMCallTelemetry]:
        """Executes a JSON-constrained completion and validates against a Pydantic schema."""
        resp = await self.complete(
            agent_name=agent_name,
            messages=messages,
            system_prompt=system_prompt,
            temperature=temperature,
            expect_json=True,
            profile_override=profile_override,
            allow_fallback=allow_fallback,
        )
        payload = resp.parsed_json if resp.parsed_json is not None else _extract_json_object(resp.content)
        return response_model.model_validate(payload), resp.telemetry

    async def embed(
        self,
        texts: list[str],
        *,
        profile_override: str | None = None,
        allow_fallback: bool = True,
    ) -> EmbeddingResponse:
        """Generates fixed-dimension (768-d) embeddings after Zero-PII outbound verification."""
        for idx, item in enumerate(texts):
            scan = self._firewall.scan(item)
            if scan.contains_pii:
                raise PIILeakageException(
                    boundary="llm_outbound_embeddings",
                    field_name=f"texts[{idx}]",
                    categories=scan.detected_categories,
                )

        if not texts:
            spec = self.resolve_embedding_spec(profile_override=profile_override)
            empty_telemetry = self._record_telemetry(
                operation="embedding",
                agent_name="embeddings",
                profile=spec.profile_name,
                provider=spec.provider,
                model=spec.model,
                latency_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
                cache_hit=False,
                cached_tokens=0,
                fallback_used=False,
            )
            return EmbeddingResponse(embeddings=[], dimensions=spec.dimensions, telemetry=empty_telemetry)

        primary_profile = profile_override or self._active_profile
        fallback_profile = self._profiles.get(primary_profile, {}).get("fallback_profile")

        try:
            return await self._dispatch_embeddings(
                texts=texts,
                profile_name=primary_profile,
                fallback_used=False,
            )
        except PIILeakageException:
            raise
        except Exception as primary_exc:
            if allow_fallback and fallback_profile and fallback_profile in self._profiles:
                return await self._dispatch_embeddings(
                    texts=texts,
                    profile_name=str(fallback_profile),
                    fallback_used=True,
                )
            raise ModelRouterError(
                f"Embedding generation failed on profile '{primary_profile}': "
                f"{primary_exc.__class__.__name__}: {primary_exc}"
            ) from primary_exc

    # --------------------------------------------------------------------------
    # Internal Outbound Guard & Provider Dispatchers
    # --------------------------------------------------------------------------
    def _assert_messages_pii_clean(
        self,
        *,
        agent_name: str,
        system_prompt: str | None,
        messages: list[dict[str, str]],
    ) -> None:
        if system_prompt:
            res = self._firewall.scan(system_prompt)
            if res.contains_pii:
                raise PIILeakageException(
                    boundary="llm_outbound_router",
                    field_name=f"{agent_name}.system_prompt",
                    categories=res.detected_categories,
                )
        for idx, msg in enumerate(messages):
            content = str(msg.get("content", ""))
            res = self._firewall.scan(content)
            if res.contains_pii:
                raise PIILeakageException(
                    boundary="llm_outbound_router",
                    field_name=f"{agent_name}.messages[{idx}]",
                    categories=res.detected_categories,
                )

    def _resolve_api_key(self, profile_name: str, provider: str) -> str:
        profile_cfg = self._profiles.get(profile_name, {})
        env_var = profile_cfg.get("api_key_env")
        if env_var:
            from_env = os.getenv(str(env_var), "").strip()
            if from_env:
                return from_env
        if provider == "anthropic" and self._settings.anthropic_api_key:
            return self._settings.anthropic_api_key.strip()
        if provider == "gemini" and self._settings.gemini_api_key:
            return self._settings.gemini_api_key.strip()
        return ""

    def _resolve_ollama_base_url(self, profile_name: str) -> str:
        profile_cfg = self._profiles.get(profile_name, {})
        base_env = profile_cfg.get("base_url_env")
        if base_env and os.getenv(str(base_env)):
            return os.getenv(str(base_env), "").rstrip("/")
        return self._settings.ollama_base_url.rstrip("/")

    async def _dispatch_chat(
        self,
        *,
        agent_name: str,
        profile_name: str,
        messages: list[dict[str, str]],
        system_prompt: str | None,
        temperature_override: float | None,
        max_tokens_override: int | None,
        expect_json_override: bool | None,
        fallback_used: bool,
    ) -> LLMResponse:
        spec = self.resolve_agent_spec(agent_name, profile_override=profile_name)
        temperature = spec.temperature if temperature_override is None else temperature_override
        max_tokens = spec.max_tokens if max_tokens_override is None else max_tokens_override
        json_mode = (
            expect_json_override
            if expect_json_override is not None
            else (spec.response_format == "json_object")
        )
        timeout_sec = max(spec.timeout_ms / 1000.0, 1.0)

        start = time.perf_counter()
        async with httpx.AsyncClient(timeout=timeout_sec, transport=self._http_transport) as client:
            if spec.provider == "ollama":
                content, p_tok, c_tok, cache_hit, cached_tok = await self._call_ollama_chat(
                    client=client,
                    base_url=self._resolve_ollama_base_url(profile_name),
                    model=spec.model,
                    system_prompt=system_prompt,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            elif spec.provider == "anthropic":
                api_key = self._resolve_api_key(profile_name, "anthropic")
                if not api_key:
                    raise ModelRouterError("Missing ANTHROPIC_API_KEY for cloud_claude profile.")
                content, p_tok, c_tok, cache_hit, cached_tok = await self._call_anthropic_chat(
                    client=client,
                    api_key=api_key,
                    model=spec.model,
                    system_prompt=system_prompt,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    prompt_caching=spec.prompt_caching,
                )
            elif spec.provider == "gemini":
                api_key = self._resolve_api_key(profile_name, "gemini")
                if not api_key:
                    raise ModelRouterError("Missing GEMINI_API_KEY for cloud_gemini profile.")
                content, p_tok, c_tok, cache_hit, cached_tok = await self._call_gemini_chat(
                    client=client,
                    api_key=api_key,
                    model=spec.model,
                    system_prompt=system_prompt,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            else:
                raise ModelRouterError(f"Unsupported LLM provider '{spec.provider}'.")

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        telemetry = self._record_telemetry(
            operation="chat",
            agent_name=agent_name,
            profile=profile_name,
            provider=spec.provider,
            model=f"{spec.provider}/{spec.model}",
            latency_ms=latency_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            cache_hit=cache_hit,
            cached_tokens=cached_tok,
            fallback_used=fallback_used,
        )

        parsed_json = _extract_json_object(content) if json_mode else None
        return LLMResponse(content=content, telemetry=telemetry, parsed_json=parsed_json)

    async def _call_ollama_chat(
        self,
        *,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        system_prompt: str | None,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> tuple[str, int, int, bool, int]:
        ollama_messages: list[dict[str, str]] = []
        if system_prompt:
            ollama_messages.append({"role": "system", "content": system_prompt})
        for msg in messages:
            if msg.get("role") == "system" and system_prompt:
                continue
            ollama_messages.append({"role": msg.get("role", "user"), "content": msg.get("content", "")})

        payload: dict[str, Any] = {
            "model": model,
            "messages": ollama_messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        if json_mode:
            payload["format"] = "json"

        response = await client.post(f"{base_url}/api/chat", json=payload)
        response.raise_for_status()
        data = response.json()
        content = str(data.get("message", {}).get("content", ""))
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        return content, prompt_tokens, completion_tokens, False, 0

    async def _call_anthropic_chat(
        self,
        *,
        client: httpx.AsyncClient,
        api_key: str,
        model: str,
        system_prompt: str | None,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        prompt_caching: bool,
    ) -> tuple[str, int, int, bool, int]:
        extracted_systems: list[str] = []
        if system_prompt:
            extracted_systems.append(system_prompt)
        user_assistant_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "system":
                extracted_systems.append(msg.get("content", ""))
            else:
                user_assistant_messages.append({"role": role, "content": msg.get("content", "")})

        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        if prompt_caching:
            headers["anthropic-beta"] = "prompt-caching-2024-07-31"

        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": user_assistant_messages,
        }
        if extracted_systems:
            merged_system = "\n\n".join(s for s in extracted_systems if s)
            if prompt_caching:
                payload["system"] = [
                    {
                        "type": "text",
                        "text": merged_system,
                        "cache_control": {"type": "ephemeral"},
                    }
                ]
            else:
                payload["system"] = merged_system

        response = await client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

        blocks = data.get("content", [])
        text_parts = [str(b.get("text", "")) for b in blocks if b.get("type") == "text"]
        content = "".join(text_parts)

        usage = data.get("usage", {})
        cache_read = int(usage.get("cache_read_input_tokens") or 0)
        cache_create = int(usage.get("cache_creation_input_tokens") or 0)
        raw_input = int(usage.get("input_tokens") or 0)
        prompt_tokens = raw_input + cache_read + cache_create
        completion_tokens = int(usage.get("output_tokens") or 0)
        return content, prompt_tokens, completion_tokens, cache_read > 0, cache_read

    async def _call_gemini_chat(
        self,
        *,
        client: httpx.AsyncClient,
        api_key: str,
        model: str,
        system_prompt: str | None,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        json_mode: bool,
    ) -> tuple[str, int, int, bool, int]:
        system_parts: list[str] = []
        if system_prompt:
            system_parts.append(system_prompt)

        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "system":
                system_parts.append(msg.get("content", ""))
                continue
            gemini_role = "model" if role == "assistant" else "user"
            contents.append({"role": gemini_role, "parts": [{"text": msg.get("content", "")}]})

        generation_config: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        }
        if json_mode:
            generation_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation_config,
        }
        if system_parts:
            payload["systemInstruction"] = {
                "parts": [{"text": "\n\n".join(s for s in system_parts if s)}]
            }

        # Pass API key strictly via header (never query param) to uphold Zero-Secret URL logging hygiene
        headers = {
            "x-goog-api-key": api_key,
            "content-type": "application/json",
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()

        candidates = data.get("candidates", [])
        if not candidates:
            raise ModelRouterError(f"Gemini returned zero candidates for model '{model}'.")
        parts = candidates[0].get("content", {}).get("parts", [])
        content = "".join(str(p.get("text", "")) for p in parts)

        usage = data.get("usageMetadata", {})
        prompt_tokens = int(usage.get("promptTokenCount") or 0)
        completion_tokens = int(usage.get("candidatesTokenCount") or 0)
        cached_tokens = int(usage.get("cachedContentTokenCount") or 0)
        return content, prompt_tokens, completion_tokens, cached_tokens > 0, cached_tokens

    async def _dispatch_embeddings(
        self,
        *,
        texts: list[str],
        profile_name: str,
        fallback_used: bool,
    ) -> EmbeddingResponse:
        spec = self.resolve_embedding_spec(profile_override=profile_name)
        all_vectors: list[list[float]] = []
        total_prompt_tokens = 0
        start = time.perf_counter()

        async with httpx.AsyncClient(timeout=15.0, transport=self._http_transport) as client:
            for offset in range(0, len(texts), spec.batch_size):
                batch = texts[offset : offset + spec.batch_size]
                if spec.provider == "ollama":
                    vecs, tok = await self._call_ollama_embeddings(
                        client=client,
                        base_url=self._resolve_ollama_base_url(profile_name),
                        model=spec.model,
                        texts=batch,
                    )
                elif spec.provider == "gemini":
                    api_key = self._resolve_api_key(profile_name, "gemini")
                    if not api_key:
                        raise ModelRouterError("Missing GEMINI_API_KEY for Gemini embeddings.")
                    vecs, tok = await self._call_gemini_embeddings(
                        client=client,
                        api_key=api_key,
                        model=spec.model,
                        texts=batch,
                        dimensions=spec.dimensions,
                    )
                else:
                    raise ModelRouterError(f"Unsupported embedding provider '{spec.provider}'.")

                for vec in vecs:
                    if len(vec) != spec.dimensions:
                        raise ModelRouterError(
                            f"Expected {spec.dimensions}-d embedding from '{spec.provider}/{spec.model}', "
                            f"got {len(vec)}-d."
                        )
                all_vectors.extend(vecs)
                total_prompt_tokens += tok

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
        telemetry = self._record_telemetry(
            operation="embedding",
            agent_name="embeddings",
            profile=profile_name,
            provider=spec.provider,
            model=f"{spec.provider}/{spec.model}",
            latency_ms=latency_ms,
            prompt_tokens=total_prompt_tokens,
            completion_tokens=0,
            cache_hit=False,
            cached_tokens=0,
            fallback_used=fallback_used,
        )
        return EmbeddingResponse(
            embeddings=all_vectors,
            dimensions=spec.dimensions,
            telemetry=telemetry,
        )

    async def _call_ollama_embeddings(
        self,
        *,
        client: httpx.AsyncClient,
        base_url: str,
        model: str,
        texts: list[str],
    ) -> tuple[list[list[float]], int]:
        response = await client.post(
            f"{base_url}/api/embed",
            json={"model": model, "input": texts},
        )
        response.raise_for_status()
        data = response.json()
        vectors = [[float(x) for x in vec] for vec in data.get("embeddings", [])]
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        return vectors, prompt_tokens

    async def _call_gemini_embeddings(
        self,
        *,
        client: httpx.AsyncClient,
        api_key: str,
        model: str,
        texts: list[str],
        dimensions: int,
    ) -> tuple[list[list[float]], int]:
        headers = {
            "x-goog-api-key": api_key,
            "content-type": "application/json",
        }
        requests_payload = [
            {
                "model": f"models/{model}",
                "content": {"parts": [{"text": txt}]},
                "outputDimensionality": dimensions,
            }
            for txt in texts
        ]
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
        response = await client.post(url, headers=headers, json={"requests": requests_payload})
        response.raise_for_status()
        data = response.json()
        vectors = [
            [float(x) for x in item.get("values", [])]
            for item in data.get("embeddings", [])
        ]
        approx_tokens = sum(max(1, len(t.split())) for t in texts)
        return vectors, approx_tokens

    def _record_telemetry(
        self,
        *,
        operation: str,
        agent_name: str,
        profile: str,
        provider: str,
        model: str,
        latency_ms: float,
        prompt_tokens: int,
        completion_tokens: int,
        cache_hit: bool,
        cached_tokens: int,
        fallback_used: bool,
    ) -> LLMCallTelemetry:
        record = LLMCallTelemetry(
            call_id=str(uuid.uuid4()),
            operation=operation,
            agent_name=agent_name,
            profile=profile,
            provider=provider,
            model=model,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            cache_hit=cache_hit,
            cached_tokens=cached_tokens,
            fallback_used=fallback_used,
            timestamp_utc=datetime.now(UTC).isoformat(),
        )
        self._telemetry_buffer.append(record)
        if self._emit_metrics:
            logger.info(
                "llm_telemetry op=%s agent=%s profile=%s model=%s latency_ms=%.2f "
                "prompt_tokens=%d completion_tokens=%d cache_hit=%s cached_tokens=%d fallback=%s",
                record.operation,
                record.agent_name,
                record.profile,
                record.model,
                record.latency_ms,
                record.prompt_tokens,
                record.completion_tokens,
                record.cache_hit,
                record.cached_tokens,
                record.fallback_used,
            )
        return record


@lru_cache(maxsize=1)
def get_default_model_router() -> ModelRouter:
    return ModelRouter()
