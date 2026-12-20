from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_config_dir() -> Path:
    env_dir = os.getenv("CONFIG_DIR")
    if env_dir:
        candidate = Path(env_dir).expanduser().resolve()
        if candidate.exists():
            return candidate
    # Repo root relative to backend/app/config.py -> ../../config
    repo_config = Path(__file__).resolve().parents[2] / "config"
    if repo_config.exists():
        return repo_config
    return Path.cwd() / "config"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="development", alias="APP_ENV")
    app_name: str = Field(default="The Investment Support Desk", alias="APP_NAME")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    database_url: str = Field(
        default="postgresql+asyncpg://isd_user:isd_local_dev_pw@localhost:5432/investment_support_desk",
        alias="DATABASE_URL",
    )
    database_sync_url: str = Field(
        default="",
        alias="DATABASE_SYNC_URL",
    )
    database_public_url: str = Field(
        default="",
        alias="DATABASE_PUBLIC_URL",
    )
    auto_migrate_on_startup: bool = Field(
        default=False,
        alias="AUTO_MIGRATE_ON_STARTUP",
    )

    cors_allowed_origins: str = Field(
        default="http://localhost:3000",
        alias="CORS_ALLOWED_ORIGINS",
    )
    cors_allow_origin_regex: str | None = Field(
        default=None,
        alias="CORS_ALLOW_ORIGIN_REGEX",
    )
    model_routing_profile: str = Field(
        default="cloud_gemini",
        alias="MODEL_ROUTING_PROFILE",
    )
    ollama_base_url: str = Field(
        default="http://localhost:11434",
        alias="OLLAMA_BASE_URL",
    )
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")

    # Code-enforced hard governance caps (problemStatement.md & detailed-architecture.md)
    max_reply_sentences: int = Field(default=3, alias="MAX_REPLY_SENTENCES")
    max_weekly_pulse_words: int = Field(default=250, alias="MAX_WEEKLY_PULSE_WORDS")
    max_explainer_bullets: int = Field(default=6, alias="MAX_EXPLAINER_BULLETS")
    max_weekly_themes: int = Field(default=5, alias="MAX_WEEKLY_THEMES")
    top_weekly_themes: int = Field(default=3, alias="TOP_WEEKLY_THEMES")
    faq_spike_weekly_threshold: int = Field(default=5, alias="FAQ_SPIKE_WEEKLY_THRESHOLD")
    tier1_canonical_similarity_threshold: float = Field(
        default=0.84,
        alias="TIER1_CANONICAL_SIMILARITY_THRESHOLD",
    )

    # Zero-PII security & MCP / scheduler governance settings
    enable_presidio_ner: bool = Field(default=False, alias="ENABLE_PRESIDIO_NER")
    disable_raw_body_logging: bool = Field(default=True, alias="DISABLE_RAW_BODY_LOGGING")
    mcp_dry_run: bool = Field(default=True, alias="MCP_DRY_RUN")
    growth_pulse_doc_id: str = Field(default="", alias="GROWTH_PULSE_DOC_ID")
    canonical_explainers_doc_id: str = Field(default="", alias="CANONICAL_EXPLAINERS_DOC_ID")
    growth_team_gmail_recipient: str = Field(
        default="growth-team@example.com",
        alias="GROWTH_TEAM_GMAIL_RECIPIENT",
    )
    google_workspace_oauth_client_id: str = Field(
        default="",
        alias="GOOGLE_WORKSPACE_OAUTH_CLIENT_ID",
    )
    google_workspace_oauth_client_secret: str = Field(
        default="",
        alias="GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET",
    )
    google_workspace_oauth_refresh_token: str = Field(
        default="",
        alias="GOOGLE_WORKSPACE_OAUTH_REFRESH_TOKEN",
    )
    gdocs_mcp_server_url: str = Field(default="", alias="GDOCS_MCP_SERVER_URL")
    gmail_mcp_server_url: str = Field(default="", alias="GMAIL_MCP_SERVER_URL")
    kite_mcp_server_url: str = Field(default="", alias="KITE_MCP_SERVER_URL")
    enable_local_scheduler: bool = Field(default=False, alias="ENABLE_LOCAL_SCHEDULER")
    scheduler_webhook_hmac_secret: str = Field(
        default="replace-with-32-byte-random-hex-secret",
        alias="SCHEDULER_WEBHOOK_HMAC_SECRET",
    )

    @property
    def config_dir(self) -> Path:
        return _default_config_dir()

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Required configuration manifest missing: {path}")
    with path.open("r", encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle)
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return loaded


@lru_cache(maxsize=1)
def load_allowlist_manifest() -> dict[str, Any]:
    return _read_yaml(get_settings().config_dir / "allowlist_domains.yaml")


@lru_cache(maxsize=1)
def load_corpus_manifest() -> dict[str, Any]:
    return _read_yaml(get_settings().config_dir / "corpus_manifest.yaml")


@lru_cache(maxsize=1)
def load_model_routing_manifest() -> dict[str, Any]:
    return _read_yaml(get_settings().config_dir / "model_routing.yaml")


def get_allowed_hosts() -> set[str]:
    manifest = load_allowlist_manifest()
    hosts: set[str] = set()
    for group in manifest.get("allowed_domains", {}).values():
        for host in group.get("hosts", []):
            hosts.add(str(host).lower().strip())
    return hosts


def validate_manifest_integrity() -> dict[str, Any]:
    """Deterministically verifies Phase 0 configuration manifests on startup."""
    allowed_hosts = get_allowed_hosts()
    corpus = load_corpus_manifest()
    routing = load_model_routing_manifest()
    settings = get_settings()

    url_fields = ("url", "secondary_url", "exchange_url", "fallback_url")
    checked_urls: list[str] = []

    for section in ("mutual_funds", "stocks", "regulatory_docs", "platform_support_docs"):
        for item in corpus.get(section, []):
            for field in url_fields:
                raw_url = item.get(field)
                if not raw_url:
                    continue
                parsed = urlparse(raw_url)
                host = (parsed.hostname or "").lower()
                if parsed.scheme != "https":
                    raise ValueError(f"Non-HTTPS URL rejected in {section}: {raw_url}")
                if host not in allowed_hosts:
                    raise ValueError(
                        f"Untrusted host '{host}' in {section} ({raw_url}); not in allowlist_domains.yaml"
                    )
                checked_urls.append(raw_url)

    for feed in corpus.get("live_feeds", {}).values():
        for field in url_fields:
            raw_url = feed.get(field)
            if not raw_url:
                continue
            parsed = urlparse(raw_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme != "https" or host not in allowed_hosts:
                raise ValueError(f"Untrusted live feed URL rejected: {raw_url}")
            checked_urls.append(raw_url)

    profiles = routing.get("profiles", {})
    active_profile = settings.model_routing_profile
    if active_profile not in profiles:
        raise ValueError(
            f"Active MODEL_ROUTING_PROFILE '{active_profile}' not found in model_routing.yaml "
            f"(available: {sorted(profiles.keys())})"
        )

    mfs = corpus.get("mutual_funds", [])
    mandatory_hdfc = [m for m in mfs if m.get("milestone_1_mandatory") is True]
    stocks = corpus.get("stocks", [])
    reg_docs = corpus.get("regulatory_docs", [])
    support_docs = corpus.get("platform_support_docs", [])
    categories = corpus.get("supported_data_categories", [])

    return {
        "allowed_hosts_count": len(allowed_hosts),
        "verified_urls_count": len(checked_urls),
        "mutual_funds_count": len(mfs),
        "milestone_1_hdfc_count": len(mandatory_hdfc),
        "stocks_count": len(stocks),
        "regulatory_docs_count": len(reg_docs),
        "platform_support_docs_count": len(support_docs),
        "supported_categories_count": len(categories),
        "active_routing_profile": active_profile,
        "available_routing_profiles": sorted(profiles.keys()),
    }
