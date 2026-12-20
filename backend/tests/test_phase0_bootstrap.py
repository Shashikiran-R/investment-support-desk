from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import (
    get_allowed_hosts,
    load_allowlist_manifest,
    load_corpus_manifest,
    load_model_routing_manifest,
    validate_manifest_integrity,
)
from app.main import app


def test_allowlist_excludes_forums_and_blogs() -> None:
    allowlist = load_allowlist_manifest()
    allowed_hosts = get_allowed_hosts()

    assert "groww.in" in allowed_hosts
    assert "www.hdfcfund.com" in allowed_hosts
    assert "www.amfiindia.com" in allowed_hosts
    assert "investor.sebi.gov.in" in allowed_hosts
    assert "www.nseindia.com" in allowed_hosts
    assert "www.bseindia.com" in allowed_hosts

    excluded = allowlist["explicitly_excluded_domains"]
    blocked_forums = set(excluded["community_forums"]["blocked_hosts"])
    blocked_blogs = set(excluded["third_party_blogs_and_aggregators"]["blocked_hosts"])

    assert {"reddit.com", "www.reddit.com", "stackoverflow.com"}.issubset(blocked_forums)
    assert {"moneycontrol.com", "valueresearchonline.com", "medium.com"}.issubset(blocked_blogs)
    assert allowed_hosts.isdisjoint(blocked_forums)
    assert allowed_hosts.isdisjoint(blocked_blogs)


def test_corpus_manifest_coverage_and_url_safety() -> None:
    summary = validate_manifest_integrity()
    corpus = load_corpus_manifest()

    assert summary["mutual_funds_count"] == 30
    assert summary["milestone_1_hdfc_count"] == 5
    assert summary["stocks_count"] == 30
    assert summary["supported_categories_count"] == 4
    assert summary["regulatory_docs_count"] >= 5
    assert summary["platform_support_docs_count"] >= 5

    # Verify unique source_ids and entity_slugs across all corpus items
    all_items = (
        corpus["mutual_funds"]
        + corpus["stocks"]
        + corpus["regulatory_docs"]
        + corpus["platform_support_docs"]
    )
    source_ids = [item["source_id"] for item in all_items]
    slugs = [item["entity_slug"] for item in all_items]
    assert len(source_ids) == len(set(source_ids))
    assert len(slugs) == len(set(slugs))


def test_model_routing_profiles_complete() -> None:
    routing = load_model_routing_manifest()
    profiles = routing["profiles"]
    assert {"local_ollama", "cloud_claude", "cloud_gemini"}.issubset(profiles.keys())

    required_agents = {
        "orchestrator",
        "rag_grader",
        "rag_synthesizer",
        "reviewer",
        "weekly_clustering",
        "weekly_pulse",
        "explainer_generator",
        "eval_judge",
    }
    for profile_name, profile_cfg in profiles.items():
        assert "embeddings" in profile_cfg, f"Missing embeddings in {profile_name}"
        assert required_agents.issubset(profile_cfg["agents"].keys()), f"Missing agents in {profile_name}"


def test_health_and_capabilities_endpoints() -> None:
    with TestClient(app) as client:
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        payload = health_resp.json()
        assert payload["status"] == "ok"
        assert payload["manifests"]["mutual_funds_count"] == 30
        assert payload["manifests"]["milestone_1_hdfc_count"] == 5
        assert payload["manifests"]["stocks_count"] == 30
        assert payload["governance_caps"]["max_reply_sentences"] == 3
        assert payload["governance_caps"]["max_weekly_pulse_words"] == 250
        assert payload["governance_caps"]["max_explainer_bullets"] == 6

        cap_resp = client.get("/api/meta/capabilities")
        assert cap_resp.status_code == 200
        cap_payload = cap_resp.json()
        assert len(cap_payload["supported_data_categories"]) == 4


def test_deployment_database_sync_fallback_and_cors_regex(monkeypatch) -> None:
    from app.config import Settings, get_settings
    from app.db.session import normalize_sync_db_url
    from app.main import create_app

    monkeypatch.delenv("DATABASE_SYNC_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://railway_user:pw@pgvector.railway.internal:5432/railway")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://investment-support-desk.vercel.app")
    monkeypatch.setenv(
        "CORS_ALLOW_ORIGIN_REGEX",
        r"^https://investment-support-desk(-[a-z0-9-]+)?\.vercel\.app$",
    )
    get_settings.cache_clear()
    try:
        isolated_settings = Settings(_env_file=None)
        assert isolated_settings.database_sync_url == ""
        derived_sync = normalize_sync_db_url(
            isolated_settings.database_sync_url or isolated_settings.database_url
        )
        assert derived_sync == "postgresql+psycopg://railway_user:pw@pgvector.railway.internal:5432/railway"

        test_app = create_app()
        with TestClient(test_app) as client:
            preview_origin = "https://investment-support-desk-git-main-team.vercel.app"
            ok_preflight = client.options(
                "/api/chat",
                headers={
                    "Origin": preview_origin,
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert ok_preflight.status_code == 200
            assert ok_preflight.headers.get("access-control-allow-origin") == preview_origin

            blocked_preflight = client.options(
                "/api/chat",
                headers={
                    "Origin": "https://untrusted-other-app.vercel.app",
                    "Access-Control-Request-Method": "POST",
                },
            )
            assert "access-control-allow-origin" not in blocked_preflight.headers
    finally:
        get_settings.cache_clear()


def test_resilient_startup_migration_and_sslmode_handling(monkeypatch) -> None:
    from app.config import get_settings
    from app.db.session import (
        _strip_asyncpg_incompatible_query_params,
        set_active_database_url_override,
    )
    from app.main import create_app

    cleaned, cargs = _strip_asyncpg_incompatible_query_params(
        "postgresql+asyncpg://u:p@host.neon.tech:5432/db?sslmode=require"
    )
    assert "sslmode" not in cleaned
    assert cargs.get("ssl") == "require"

    # Simulate Railway container starting while pgvector port refuses TCP connections
    monkeypatch.setenv("AUTO_MIGRATE_ON_STARTUP", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@127.0.0.1:59999/unreachable_db")
    monkeypatch.setenv("DATABASE_PUBLIC_URL", "postgresql://u:p@127.0.0.1:59998/unreachable_public_db")
    monkeypatch.delenv("DATABASE_SYNC_URL", raising=False)
    get_settings.cache_clear()
    try:
        resilient_app = create_app()
        with TestClient(resilient_app) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "ok"
            assert body["database"]["connected"] is False
            assert body["database"]["migration"]["state"] == "retrying"
            assert "primary" in body["database"]["migration"]["last_error"]
            assert "public_fallback" in body["database"]["migration"]["last_error"]
    finally:
        set_active_database_url_override(None)
        get_settings.cache_clear()
