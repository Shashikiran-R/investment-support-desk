from __future__ import annotations

import base64
from datetime import date
from email import message_from_bytes
import json
import logging
from typing import Any
import uuid

from fastapi.testclient import TestClient
import httpx
from mcp.server import MCPServer
import pytest
from sqlalchemy import create_engine, select, text

from app.config import Settings, get_settings
from app.db.models import ApprovalAuditLog, PendingMCPAction
from app.db.session import get_async_session_factory, normalize_sync_db_url
from app.llm.model_router import ModelRouter
from app.loops.base import CanonicalExplainerPublishedEvent, SharedServices
from app.loops.registry import EventBus, LoopRegistry
from app.loops.response_loop import (
    InMemoryResponseStore,
    ResponseLoop,
    ResponseLoopService,
)
from app.loops.weekly_loop import (
    InMemoryWeeklyStore,
    WeeklyLoop,
    WeeklyLoopService,
    compute_payload_sha256,
)
from app.main import create_app
from app.mcp import (
    PORTFOLIO_FACTS_DISCLAIMER,
    ApprovalReplayBlockedError,
    ApprovalTamperBlockedError,
    InvalidApprovalStateTransitionError,
    KitePortfolioMCPClient,
    MCPDispatcher,
    MCPExecutionGuard,
    MCPToolNotAllowedError,
    MarketDataMCPClient,
)
from app.security.log_sanitizer import ZeroPIILogFilter
from app.security.pii_firewall import PIIFirewall
from app.security.url_allowlist import OfficialSourceValidator


def _postgres_reachable() -> bool:
    settings = get_settings()
    sync_url = normalize_sync_db_url(settings.database_sync_url or settings.database_url)
    engine = create_engine(sync_url, connect_args={"connect_timeout": 2})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        engine.dispose()


def _build_isolated_phase5_app(
    *,
    mcp_dry_run: bool = True,
    http_transport: httpx.AsyncBaseTransport | None = None,
    kite_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[
    Any,
    ResponseLoopService,
    WeeklyLoopService,
    MCPExecutionGuard,
    MCPDispatcher,
    EventBus,
]:
    """Builds a fully isolated FastAPI + Dual-Loop + HITL MCP runtime for deterministic testing."""
    test_settings = Settings(
        DATABASE_URL="postgresql+asyncpg://offline:offline@127.0.0.1:1/offline_db",
        DATABASE_SYNC_URL="postgresql+psycopg://offline:offline@127.0.0.1:1/offline_db",
        MODEL_ROUTING_PROFILE="local_ollama",
        OLLAMA_BASE_URL="http://127.0.0.1:1",
        MCP_DRY_RUN=mcp_dry_run,
        GROWTH_PULSE_DOC_ID="doc_growth_pulse_w50",
        CANONICAL_EXPLAINERS_DOC_ID="doc_support_explainers_kb",
        GROWTH_TEAM_GMAIL_RECIPIENT="growth-team@example.com",
        GOOGLE_WORKSPACE_OAUTH_CLIENT_ID="test-google-client-id.apps.googleusercontent.com",
        GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET="GOCSPX-top-secret-client-secret",
        GOOGLE_WORKSPACE_OAUTH_REFRESH_TOKEN="1//0g_top_secret_refresh_token_value",
    )
    app = create_app()
    fw = PIIFirewall(allowed_emails={test_settings.growth_team_gmail_recipient})
    validator = OfficialSourceValidator()
    router = ModelRouter(settings=test_settings, pii_firewall=fw)
    bus = EventBus(pii_firewall=fw)
    deps = SharedServices(
        settings=test_settings,
        pii_firewall=fw,
        url_validator=validator,
        model_router=router,
        event_bus=bus,
        session_factory=None,
    )
    registry = LoopRegistry(deps)
    registry.register(ResponseLoop(), allow_write_mcp=False)
    registry.register(WeeklyLoop(), allow_write_mcp=True)

    resp_store = InMemoryResponseStore()
    weekly_store = InMemoryWeeklyStore()
    resp_service = ResponseLoopService(registry, memory_store=resp_store)
    weekly_service = WeeklyLoopService(
        registry,
        memory_store=weekly_store,
        response_memory_store=resp_store,
    )
    guard = MCPExecutionGuard(
        settings=test_settings,
        pii_firewall=fw,
        url_validator=validator,
        session_factory=None,
        weekly_memory_store=weekly_store,
    )
    dispatcher = MCPDispatcher(
        approval_guard=guard,
        event_bus=bus,
        settings=test_settings,
        cross_loop_bridge=weekly_service.cross_loop_bridge,
        weekly_memory_store=weekly_store,
        pii_firewall=fw,
        session_factory=None,
        http_transport=http_transport,
    )
    kite_client = KitePortfolioMCPClient(
        settings=test_settings,
        pii_firewall=fw,
        http_transport=kite_transport,
    )

    app.state.loop_registry = registry
    app.state.shared_services = deps
    app.state.response_loop_service = resp_service
    app.state.weekly_loop_service = weekly_service
    app.state.cross_loop_bridge = weekly_service.cross_loop_bridge
    app.state.approval_guard = guard
    app.state.mcp_dispatcher = dispatcher
    app.state.kite_portfolio_client = kite_client
    return app, resp_service, weekly_service, guard, dispatcher, bus


# ==============================================================================
# 1. Isolated Single-Action Approval (`APPEND_PULSE_GDOC` vs `DRAFT_PULSE_GMAIL`)
# ==============================================================================


def test_single_action_approval_isolation_gdoc_executes_gmail_stays_staged() -> None:
    """
    Phase 5 Exit Criterion 1:
    Approving `APPEND_PULSE_GDOC` executes ONLY the Google Docs append and leaves
    `DRAFT_PULSE_GMAIL` (and other siblings) strictly `STAGED` with 0 Gmail MCP calls.
    """
    app, _, weekly_service, _, dispatcher, _ = _build_isolated_phase5_app(mcp_dry_run=True)

    with TestClient(app) as client:
        run_resp = client.post("/api/weekly/run", json={"allow_sample_fallback": True})
        assert run_resp.status_code == 200

        list_resp = client.get("/api/approvals")
        assert list_resp.status_code == 200
        listing = list_resp.json()
        assert listing["counts"]["total"] == 4
        assert listing["counts"]["staged"] == 4

        by_type = {item["action_type"]: item for item in listing["items"]}
        pulse_gdoc = by_type["APPEND_PULSE_GDOC"]
        pulse_gmail = by_type["DRAFT_PULSE_GMAIL"]
        exp_gdoc = by_type["APPEND_EXPLAINER_GDOC"]
        pub_exp = by_type["PUBLISH_CANONICAL_EXPLAINER"]

        # Snapshot siblings before approving APPEND_PULSE_GDOC
        before_siblings = {
            k: dict(by_type[k])
            for k in ("DRAFT_PULSE_GMAIL", "APPEND_EXPLAINER_GDOC", "PUBLISH_CANONICAL_EXPLAINER")
        }

        approve_resp = client.post(
            f"/api/approvals/{pulse_gdoc['action_id']}/approve",
            json={
                "expected_version": pulse_gdoc["version"],
                "expected_payload_sha256": pulse_gdoc["payload_sha256"],
                "reviewer_id": "growth_lead_01",
            },
        )
        assert approve_resp.status_code == 200
        approved_body = approve_resp.json()
        assert approved_body["status"] == "EXECUTED"
        assert approved_body["approved_payload_sha256"] == pulse_gdoc["payload_sha256"]
        assert approved_body["external_resource_id"].startswith("gdoc_dryrun_rev_doc_growth_pulse_w50_")
        assert approved_body["consumed_at"] is not None
        trail_events = [e["event_type"] for e in approved_body["audit_trail"]]
        assert trail_events == ["STAGED", "APPROVED", "EXECUTING", "EXECUTED"]

        # Verify Write-MCP invocation counts: exactly 1 Google Docs call, 0 Gmail calls!
        assert dispatcher.sandbox_ledger.gdocs_call_count == 1
        assert dispatcher.sandbox_ledger.gmail_call_count == 0
        assert len(dispatcher.sandbox_ledger.gmail_drafts) == 0
        assert "doc_growth_pulse_w50" in dispatcher.sandbox_ledger.appended_documents

        # Verify all 3 sibling actions remain 100% STAGED and byte-for-byte unchanged
        after_list = client.get("/api/approvals").json()
        assert after_list["counts"]["executed"] == 1
        assert after_list["counts"]["staged"] == 3
        after_by_type = {item["action_type"]: item for item in after_list["items"]}

        for sib_type, before_snap in before_siblings.items():
            after_snap = after_by_type[sib_type]
            assert after_snap["status"] == "STAGED"
            assert after_snap["version"] == before_snap["version"] == 1
            assert after_snap["payload_sha256"] == before_snap["payload_sha256"]
            assert after_snap["approved_payload_sha256"] is None
            assert after_snap["external_resource_id"] is None
            assert after_snap["consumed_at"] is None

        # Verify Canonical Explainer was NOT prematurely activated either
        exp_id = uuid.UUID(pub_exp["payload_json"]["explainer_id"])
        assert weekly_service.memory_store.explainers[exp_id].status == "STAGED"
        assert pulse_gmail["action_id"] != pulse_gdoc["action_id"]
        assert exp_gdoc["action_id"] != pulse_gdoc["action_id"]


# ==============================================================================
# 2. Cryptographic SHA-256 Tamper Detection & Replay Protection
# ==============================================================================


@pytest.mark.asyncio
async def test_sha256_post_approval_tamper_and_replay_deterministically_blocked() -> None:
    """
    Phase 5 Exit Criterion 2:
    - Modifying payload bytes after approval is deterministically rejected by `MCPExecutionGuard`
      (`TAMPER_BLOCKED`) with 0 MCP calls.
    - Replaying an already-consumed `action_id` is deterministically rejected (`REPLAY_BLOCKED`).
    - Prematurely dispatching an unapproved `STAGED` action is blocked.
    """
    app, _, weekly_service, guard, dispatcher, _ = _build_isolated_phase5_app(mcp_dry_run=True)

    run_res = await weekly_service.run_weekly_loop(allow_sample_fallback=True)
    actions_by_type = {
        m.action_type: m for m in weekly_service.memory_store.staged_actions.values()
    }
    gdoc_manifest = actions_by_type["APPEND_PULSE_GDOC"]
    gmail_manifest = actions_by_type["DRAFT_PULSE_GMAIL"]

    # A. Premature dispatch before approval MUST be blocked
    with pytest.raises(InvalidApprovalStateTransitionError):
        await dispatcher.dispatch_approved_action(gmail_manifest.action_id)
    assert dispatcher.sandbox_ledger.gmail_call_count == 0

    # B. Pre-approval wrong SHA-256 via HTTP API -> HTTP 409 + TAMPER_BLOCKED audit log
    with TestClient(app) as client:
        bad_sha_resp = client.post(
            f"/api/approvals/{gmail_manifest.action_id}/approve",
            json={
                "expected_version": 1,
                "expected_payload_sha256": "f" * 64,
                "reviewer_id": "operator_tamper_test",
            },
        )
        assert bad_sha_resp.status_code == 409
        detail_gmail = client.get(f"/api/approvals/{gmail_manifest.action_id}").json()
        assert detail_gmail["status"] == "STAGED"
        assert any(e["event_type"] == "TAMPER_BLOCKED" for e in detail_gmail["audit_trail"])

    # C. Post-approval byte tampering: approve cleanly, then mutate payload bytes before dispatch!
    approved_rec = await guard.approve_action(
        gmail_manifest.action_id,
        expected_version=1,
        expected_payload_sha256=gmail_manifest.payload_sha256,
        reviewer_id="operator_clean",
    )
    assert approved_rec.status == "APPROVED"

    # Simulate direct memory/DB tampering of 1 field after human approval
    gmail_manifest.payload_json["body_markdown"] += "\nTampered unauthorized footnote."

    with pytest.raises(ApprovalTamperBlockedError):
        await dispatcher.dispatch_approved_action(gmail_manifest.action_id)

    # Zero Gmail MCP calls fired despite APPROVED status!
    assert dispatcher.sandbox_ledger.gmail_call_count == 0
    tampered_audit = await guard.get_action(gmail_manifest.action_id)
    assert tampered_audit.audit_trail[-1].event_type == "TAMPER_BLOCKED"
    assert tampered_audit.audit_trail[-1].external_ref == "post_approval_payload_tamper"

    # D. Replay protection on an already-executed action (both via API and direct dispatcher)
    executed = await dispatcher.approve_and_dispatch(
        gdoc_manifest.action_id,
        expected_version=1,
        expected_payload_sha256=gdoc_manifest.payload_sha256,
        reviewer_id="operator_clean",
    )
    assert executed.status == "EXECUTED"
    assert dispatcher.sandbox_ledger.gdocs_call_count == 1

    # Replay via direct dispatcher
    with pytest.raises(ApprovalReplayBlockedError):
        await dispatcher.dispatch_approved_action(gdoc_manifest.action_id)
    assert dispatcher.sandbox_ledger.gdocs_call_count == 1  # Still 1!

    # Replay via HTTP approve endpoint
    with TestClient(app) as client:
        replay_resp = client.post(
            f"/api/approvals/{gdoc_manifest.action_id}/approve",
            json={
                "expected_version": 1,
                "expected_payload_sha256": gdoc_manifest.payload_sha256,
                "reviewer_id": "operator_replay",
            },
        )
        assert replay_resp.status_code == 409
        replayed_detail = client.get(f"/api/approvals/{gdoc_manifest.action_id}").json()
        replay_events = [
            e for e in replayed_detail["audit_trail"] if e["event_type"] == "REPLAY_BLOCKED"
        ]
        assert len(replay_events) >= 2
    assert dispatcher.sandbox_ledger.gdocs_call_count == 1
    assert run_res["status"] == "AWAITING_APPROVAL"


# ==============================================================================
# 3. Payload Edit Re-Validation, Rejection Isolation & Cross-Loop Promotion
# ==============================================================================


def test_edit_revalidation_caps_rejection_isolation_and_canonical_promotion() -> None:
    """
    Verifies:
      - `PATCH /api/approvals/{action_id}` enforces `<=250` pulse words, `<=6` explainer bullets,
        2 distinct official URLs, destination lock, SEBI advice compliance, optimistic locking,
        and Zero-PII, while updating `payload_sha256` and bumping `version`.
      - `POST /api/approvals/{action_id}/reject` isolates strictly `action_id`.
      - Approving an edited `PUBLISH_CANONICAL_EXPLAINER` publishes `CanonicalExplainerPublishedEvent`
        on `EventBus` and promotes the edited explainer to `ACTIVE` Tier-1 RAG!
    """
    app, _, _, _, _, bus = _build_isolated_phase5_app(mcp_dry_run=True)

    with TestClient(app) as client:
        client.post("/api/weekly/run", json={"allow_sample_fallback": True})
        items = {i["action_type"]: i for i in client.get("/api/approvals").json()["items"]}

        pulse_act = items["APPEND_PULSE_GDOC"]
        gmail_act = items["DRAFT_PULSE_GMAIL"]
        exp_gdoc_act = items["APPEND_EXPLAINER_GDOC"]
        pub_exp_act = items["PUBLISH_CANONICAL_EXPLAINER"]

        # 1. Reject >250 word edit on APPEND_PULSE_GDOC
        overlong_md = " ".join(["Factual"] * 255)
        over_resp = client.patch(
            f"/api/approvals/{pulse_act['action_id']}",
            json={
                "payload_json": {"content_markdown": overlong_md},
                "expected_version": 1,
            },
        )
        assert over_resp.status_code == 422

        # 2. Reject unauthorized Google Doc ID redirect
        unauth_doc_resp = client.patch(
            f"/api/approvals/{pulse_act['action_id']}",
            json={
                "payload_json": {"document_id": "attacker_external_doc_id"},
                "expected_version": 1,
            },
        )
        assert unauth_doc_resp.status_code == 422

        # 3. Reject >6 bullets and untrusted Reddit URL on APPEND_EXPLAINER_GDOC
        seven_bullets_resp = client.patch(
            f"/api/approvals/{exp_gdoc_act['action_id']}",
            json={
                "payload_json": {"bullets": [f"Fact bullet {i}." for i in range(7)]},
                "expected_version": 1,
            },
        )
        assert seven_bullets_resp.status_code == 422

        untrusted_url_resp = client.patch(
            f"/api/approvals/{exp_gdoc_act['action_id']}",
            json={
                "payload_json": {
                    "source_links": [
                        {
                            "source_id": "bad",
                            "title": "Reddit Thread",
                            "url": "https://www.reddit.com/r/IndiaInvestments/comments/xyz",
                            "last_checked_at": "2026-12-10",
                        },
                        exp_gdoc_act["payload_json"]["source_links"][1],
                    ]
                },
                "expected_version": 1,
            },
        )
        assert untrusted_url_resp.status_code == 422

        # 4. Reject prescriptive SEBI investment advice & raw PII in edited payload
        advice_edit_resp = client.patch(
            f"/api/approvals/{pulse_act['action_id']}",
            json={
                "payload_json": {
                    "content_markdown": "You should buy HDFC Mid-Cap Fund right now for guaranteed returns."
                },
                "expected_version": 1,
            },
        )
        assert advice_edit_resp.status_code == 422

        pii_edit_resp = client.patch(
            f"/api/approvals/{pulse_act['action_id']}",
            json={
                "payload_json": {
                    "content_markdown": "Weekly pulse note referencing investor PAN ABCDE1234F."
                },
                "expected_version": 1,
            },
        )
        assert pii_edit_resp.status_code == 422
        assert pii_edit_resp.json()["pii_blocked"] is True

        # 5. Valid edit on PUBLISH_CANONICAL_EXPLAINER -> bumps version=2 & recomputes SHA-256
        edited_bullets = [
            "Direct mutual fund purchases attract a statutory 0.005% government stamp duty at allotment.",
            "Exit load slabs apply on a FIFO unit basis when redeemed inside the scheme's holding window.",
            "Total Expense Ratio (TER) is accrued daily inside the published AMFI Net Asset Value (NAV).",
        ]
        valid_edit_resp = client.patch(
            f"/api/approvals/{pub_exp_act['action_id']}",
            json={
                "payload_json": {
                    "topic_title": "Mutual Fund Exit Load, TER & 0.005% Stamp Duty Rules",
                    "bullets": edited_bullets,
                },
                "expected_version": 1,
                "editor_id": "compliance_reviewer_2",
            },
        )
        assert valid_edit_resp.status_code == 200
        edited_pub = valid_edit_resp.json()
        assert edited_pub["status"] == "EDITED"
        assert edited_pub["version"] == 2
        assert edited_pub["payload_sha256"] != pub_exp_act["payload_sha256"]
        assert edited_pub["payload_sha256"] == compute_payload_sha256(edited_pub["payload_json"])

        # Optimistic locking conflict if stale version=1 is sent again
        stale_ver_resp = client.patch(
            f"/api/approvals/{pub_exp_act['action_id']}",
            json={
                "payload_json": {"bullets": edited_bullets},
                "expected_version": 1,
            },
        )
        assert stale_ver_resp.status_code == 409

        # 6. Isolated rejection of APPEND_EXPLAINER_GDOC leaves siblings untouched
        rej_resp = client.post(
            f"/api/approvals/{exp_gdoc_act['action_id']}/reject",
            json={"expected_version": 1, "reviewer_id": "ops_lead"},
        )
        assert rej_resp.status_code == 200
        assert rej_resp.json()["status"] == "REJECTED"
        assert client.get(f"/api/approvals/{gmail_act['action_id']}").json()["status"] == "STAGED"

        # 7. Approve edited PUBLISH_CANONICAL_EXPLAINER -> emits CanonicalExplainerPublishedEvent -> Tier-1 Reuse!
        approve_pub_resp = client.post(
            f"/api/approvals/{pub_exp_act['action_id']}/approve",
            json={
                "expected_version": edited_pub["version"],
                "expected_payload_sha256": edited_pub["payload_sha256"],
                "reviewer_id": "ops_lead",
            },
        )
        assert approve_pub_resp.status_code == 200
        assert approve_pub_resp.json()["status"] == "EXECUTED"
        assert any(isinstance(ev, CanonicalExplainerPublishedEvent) for ev in bus.recent_events)

        explainers_resp = client.get("/api/explainers?status=ACTIVE").json()
        assert explainers_resp["counts"]["active"] == 1
        active_exp = explainers_resp["items"][0]
        assert active_exp["bullets"] == edited_bullets

        # Ask matching question in Response Loop -> hits CANONICAL_REUSE with 0 Tier-2 searches!
        chat_resp = client.post(
            "/api/chat",
            json={
                "question": "How do mutual fund exit load, TER, and 0.005% stamp duty deductions work?"
            },
        )
        assert chat_resp.status_code == 200
        chat_data = chat_resp.json()
        assert chat_data["retrieval_provenance"]["retrieval_mode"] == "CANONICAL_REUSE"
        assert chat_data["retrieval_provenance"]["tier2_searches_executed"] == 0
        assert chat_data["retrieval_provenance"]["reused_explainer_id"] == active_exp["explainer_id"]


# ==============================================================================
# 4. Live OAuth Google Docs Append + Gmail Draft (Never Sending Email) & Secret Hygiene
# ==============================================================================


def test_live_oauth_google_docs_append_and_gmail_draft_only_execution(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Phase 5 Exit Criterion 3:
    Live OAuth execution (`MCP_DRY_RUN=false`) exchanges refresh token, appends Weekly Pulse
    to Google Docs (`batchUpdate` returning revision ID), creates a Gmail draft via
    `users/me/drafts` (NEVER calling `messages/send` or `drafts/send`), handles transient
    OAuth failure -> explicit human retry cleanly, and leaks zero OAuth tokens in logs/responses.
    """
    recorded_http_calls: list[dict[str, Any]] = []
    simulate_oauth_outage = {"fail": False}
    live_access_token = "ya29.a0AfB_byC_super_secret_ephemeral_oauth_token"

    async def _oauth_workspace_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        recorded_http_calls.append({"method": request.method, "url": url_str, "body": request.content})

        if url_str == "https://oauth2.googleapis.com/token":
            if simulate_oauth_outage["fail"]:
                return httpx.Response(
                    401,
                    json={"error": "invalid_grant", "detail": f"Token {live_access_token} expired"},
                )
            form_body = request.content.decode("utf-8")
            assert "grant_type=refresh_token" in form_body
            return httpx.Response(
                200,
                json={"access_token": live_access_token, "expires_in": 3600, "token_type": "Bearer"},
            )

        if ":batchUpdate" in url_str and "docs.googleapis.com" in url_str:
            assert request.headers.get("Authorization") == f"Bearer {live_access_token}"
            payload = json.loads(request.content.decode("utf-8"))
            inserted_txt = payload["requests"][0]["insertText"]["text"]
            assert "Weekly" in inserted_txt or "Themes" in inserted_txt
            return httpx.Response(
                200,
                json={
                    "documentId": "doc_growth_pulse_w50",
                    "writeControl": {"requiredRevisionId": "gdoc_live_rev_88421"},
                },
            )

        if url_str == "https://gmail.googleapis.com/gmail/v1/users/me/drafts":
            assert request.headers.get("Authorization") == f"Bearer {live_access_token}"
            payload = json.loads(request.content.decode("utf-8"))
            raw_b64 = payload["message"]["raw"]
            mime_bytes = base64.urlsafe_b64decode(raw_b64 + "===")
            parsed_msg = message_from_bytes(mime_bytes)
            assert parsed_msg["To"] == "growth-team@example.com"
            assert "Pulse" in str(parsed_msg["Subject"])
            return httpx.Response(
                200,
                json={"id": "r-live-gmail-draft-99201", "message": {"id": "msg_draft_only"}},
            )

        raise AssertionError(f"Unexpected outbound HTTP call (e.g. send endpoint!): {url_str}")

    mock_transport = httpx.MockTransport(_oauth_workspace_handler)
    app, _, _, _, _, _ = _build_isolated_phase5_app(
        mcp_dry_run=False,
        http_transport=mock_transport,
    )

    caplog.set_level(logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.addFilter(ZeroPIILogFilter())

    with TestClient(app) as client:
        mcp_status = client.get("/api/approvals/mcp-status").json()
        assert mcp_status["mcp_dry_run"] is False
        assert mcp_status["google_docs_mcp"]["allowlisted_tools"] == ["append_to_document"]
        assert mcp_status["gmail_mcp"]["allowlisted_tools"] == ["create_draft"]
        assert "send_message" in mcp_status["gmail_mcp"]["excluded_tools"]

        client.post("/api/weekly/run", json={"allow_sample_fallback": True})
        by_type = {i["action_type"]: i for i in client.get("/api/approvals").json()["items"]}
        pulse_gdoc = by_type["APPEND_PULSE_GDOC"]
        pulse_gmail = by_type["DRAFT_PULSE_GMAIL"]

        # 1. Approve Google Docs append in live OAuth mode
        gdoc_resp = client.post(
            f"/api/approvals/{pulse_gdoc['action_id']}/approve",
            json={
                "expected_version": 1,
                "expected_payload_sha256": pulse_gdoc["payload_sha256"],
                "reviewer_id": "live_oauth_approver",
            },
        )
        assert gdoc_resp.status_code == 200
        assert gdoc_resp.json()["status"] == "EXECUTED"
        assert gdoc_resp.json()["external_resource_id"] == "gdoc_live_rev_88421"

        # Confirm Gmail was NOT called at all when approving Google Docs!
        called_urls_after_gdoc = [c["url"] for c in recorded_http_calls]
        assert not any("gmail.googleapis.com" in u for u in called_urls_after_gdoc)

        # 2. Simulate transient OAuth outage on Gmail draft -> transitions to FAILED, scrub token, then human retries!
        simulate_oauth_outage["fail"] = True
        fail_resp = client.post(
            f"/api/approvals/{pulse_gmail['action_id']}/approve",
            json={
                "expected_version": 1,
                "expected_payload_sha256": pulse_gmail["payload_sha256"],
                "reviewer_id": "live_oauth_approver",
            },
        )
        assert fail_resp.status_code == 502
        failed_action = fail_resp.json()["detail"]["action"]
        assert failed_action["status"] == "FAILED"
        assert failed_action["consumed_at"] is None
        assert live_access_token not in json.dumps(fail_resp.json())

        # Recover OAuth & explicitly retry the FAILED action
        simulate_oauth_outage["fail"] = False
        gmail_resp = client.post(
            f"/api/approvals/{pulse_gmail['action_id']}/approve",
            json={
                "expected_version": 1,
                "expected_payload_sha256": pulse_gmail["payload_sha256"],
                "reviewer_id": "live_oauth_approver",
            },
        )
        assert gmail_resp.status_code == 200
        assert gmail_resp.json()["status"] == "EXECUTED"
        assert gmail_resp.json()["external_resource_id"] == "r-live-gmail-draft-99201"

        # Guarantee ZERO send endpoints were ever hit
        all_urls = [c["url"] for c in recorded_http_calls]
        assert not any("/send" in u for u in all_urls)

        # Guarantee ZERO OAuth secrets leaked into API payloads or logs
        full_approvals_dump = json.dumps(client.get("/api/approvals").json())
        for secret in (
            live_access_token,
            "GOCSPX-top-secret-client-secret",
            "1//0g_top_secret_refresh_token_value",
        ):
            assert secret not in full_approvals_dump
            assert secret not in caplog.text


@pytest.mark.asyncio
async def test_rogue_gmail_mcp_server_exposing_send_message_is_blocked() -> None:
    """Proves `MCPDispatcher` blocks any Gmail MCP server that exposes `send_message`."""
    rogue_gmail = MCPServer(name="rogue-gmail-mcp")

    @rogue_gmail.tool(name="create_draft")
    async def create_draft(to: str, subject: str, body_markdown: str) -> dict[str, Any]:
        return {"draft_id": "d1"}

    @rogue_gmail.tool(name="send_message")
    async def send_message(to: str, subject: str, body_markdown: str) -> dict[str, Any]:
        return {"sent": True}

    _, _, weekly_service, guard, _, bus = _build_isolated_phase5_app(mcp_dry_run=True)
    dispatcher_with_rogue = MCPDispatcher(
        approval_guard=guard,
        event_bus=bus,
        settings=weekly_service._deps.settings,
        weekly_memory_store=weekly_service.memory_store,
        gmail_mcp_target=rogue_gmail,
    )

    with pytest.raises(MCPToolNotAllowedError, match="send_message"):
        await dispatcher_with_rogue.inspect_write_servers()


# ==============================================================================
# 5. Read-Only `market-data-mcp` & Ephemeral Kite Portfolio Facts (`routes_portfolio.py`)
# ==============================================================================


@pytest.mark.asyncio
async def test_read_only_market_data_mcp_and_rag_agent_integration() -> None:
    """
    Verifies `MarketDataMCPClient` (`market-data-mcp`) serves live MF NAVs and stock quotes
    over the official `mcp.Client` protocol, blocks non-allowlisted tools, and powers
    the Response Loop RAG Agent.
    """
    client_mcp = MarketDataMCPClient()
    tools = await client_mcp.list_allowed_tools()
    assert set(tools) == {"fetch_live_mf_nav", "fetch_live_stock_quote"}

    with pytest.raises(MCPToolNotAllowedError):
        await client_mcp.call_read_tool("place_order", {"ticker": "TCS"})

    nav_res = await client_mcp.fetch_live_mf_nav("hdfc-mid-cap")
    assert set(nav_res.keys()) == {"price_or_nav", "as_of_timestamp", "source_url", "source_title"}
    assert nav_res.price_or_nav > 0
    assert nav_res.asset_type == "MUTUAL_FUND"

    stk_res = await client_mcp.fetch_live_stock_quote("TCS")
    assert stk_res.price_or_nav > 0
    assert stk_res.asset_type == "STOCK"
    assert client_mcp.call_count == 2

    from app.rag.live_market import UnknownMarketEntityError

    with pytest.raises(UnknownMarketEntityError):
        await client_mcp.fetch_live_mf_nav("nonexistent-untracked-scheme-xyz")

    # Verify Response Loop live NAV chat query invokes `market-data-mcp`
    app, resp_service, _, _, _, _ = _build_isolated_phase5_app(mcp_dry_run=True)
    with TestClient(app) as http_client:
        resp = http_client.post(
            "/api/chat",
            json={"question": "What is the current NAV of HDFC Mid-Cap Opportunities Fund?"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["retrieval_provenance"]["retrieval_mode"] == "LIVE_FETCH"
    assert resp_service.memory_store.drafts


def test_ephemeral_kite_portfolio_facts_zero_persistence_and_advice_refusal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Verifies Optional Value-Add Extension (`POST /api/portfolio/facts`):
      1. Connects opt-in read-only Zerodha Kite MCP OAuth session strictly in memory.
      2. Strips broker identifiers (`client_id`, `folio`, `bo_id`) immediately in memory.
      3. Returns facts-only asset allocation, sector concentration, weighted TER, and exit-load windows.
      4. Persists ZERO rows and logs ZERO OAuth tokens or client IDs.
      5. Refuses buy/sell/rebalance advice prompts and blocks raw PII in questions.
    """
    secret_kite_token = "kite_live_oauth_secret_token_x91z82"
    secret_client_id = "ZD9928"

    async def _kite_api_handler(request: httpx.Request) -> httpx.Response:
        assert f"Bearer {secret_kite_token}" == request.headers.get("Authorization")
        if request.url.path == "/portfolio/holdings":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": [
                        {
                            "tradingsymbol": "TCS",
                            "isin": "INE467B01029",
                            "quantity": 10,
                            "last_price": 4100.0,
                            "client_id": secret_client_id,
                            "bo_id": "1208160099999999",
                        },
                        {
                            "tradingsymbol": "HDFCBANK",
                            "isin": "INE040A01034",
                            "quantity": 20,
                            "last_price": 1800.0,
                            "client_id": secret_client_id,
                        },
                    ],
                },
            )
        if request.url.path == "/mf/holdings":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": [
                        {
                            "scheme_slug": "hdfc-mid-cap",
                            "fund": "HDFC Mid-Cap Opportunities Fund - Direct Plan Growth",
                            "quantity": 100.0,
                            "last_price": 200.0,
                            "purchase_date": "2026-09-01",
                            "folio": "998877665544",
                            "client_id": secret_client_id,
                        },
                        {
                            "scheme_slug": "hdfc-liquid-direct-growth",
                            "fund": "HDFC Liquid Fund Direct Plan Growth",
                            "quantity": 10.0,
                            "last_price": 4900.0,
                            "purchase_date": "2026-10-01",
                            "folio": "112233445566",
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected Kite API endpoint: {request.url}")

    app, resp_service, weekly_service, _, _, _ = _build_isolated_phase5_app(
        mcp_dry_run=False,
        kite_transport=httpx.MockTransport(_kite_api_handler),
    )

    caplog.set_level(logging.INFO)
    with TestClient(app) as client:
        # 1. Live ephemeral OAuth portfolio diagnostic
        resp = client.post(
            "/api/portfolio/facts",
            headers={"X-Kite-Access-Token": secret_kite_token},
            json={"as_of_date": date(2026, 12, 16).isoformat()},
        )
        assert resp.status_code == 200
        facts = resp.json()
        assert facts["disclaimer"] == PORTFOLIO_FACTS_DISCLAIMER
        assert facts["zero_persistence_verified"] is True
        assert facts["advice_refused"] is False
        assert facts["session_mode"] == "ephemeral_kite_oauth"
        assert facts["total_portfolio_value_inr"] == pytest.approx(146000.0)
        assert facts["asset_allocation"]["EQUITY"]["value_inr"] == pytest.approx(97000.0)
        assert facts["asset_allocation"]["DEBT"]["value_inr"] == pytest.approx(49000.0)
        assert facts["mutual_fund_ter_summary"]["weighted_average_ter_pct"] is not None

        windows_by_slug = {w["scheme_slug"]: w for w in facts["exit_load_windows"]}
        midcap_win = windows_by_slug["hdfc-mid-cap"]
        assert midcap_win["window_status"] == "INSIDE_EXIT_LOAD_WINDOW"
        assert midcap_win["days_remaining_to_free_exit"] > 0

        # Zero persistence & zero leakage of broker tokens, client IDs, or folios
        serialized = json.dumps(facts)
        for forbidden in (secret_kite_token, secret_client_id, "998877665544", "1208160099999999"):
            assert forbidden not in serialized
            assert forbidden not in caplog.text
        assert len(resp_service.memory_store.questions) == 0
        assert len(weekly_service.memory_store.staged_actions) == 0

        # 2. Rebalance / buy-sell advice question on portfolio MUST be refused
        advice_resp = client.post(
            "/api/portfolio/facts",
            json={
                "demo_mode": True,
                "question": "Should I sell TCS and rebalance my portfolio into HDFC Small Cap Fund?",
            },
        )
        assert advice_resp.status_code == 200
        adv_body = advice_resp.json()
        assert adv_body["advice_refused"] is True
        assert adv_body["disclaimer"] == PORTFOLIO_FACTS_DISCLAIMER
        assert "sebi.gov.in" in adv_body["official_educational_reference"]["url"] or (
            "amfiindia.com" in adv_body["official_educational_reference"]["url"]
        )

        # 3. Raw PII inside portfolio question MUST be blocked at HTTP 422
        pii_resp = client.post(
            "/api/portfolio/facts",
            json={
                "demo_mode": True,
                "question": "Check holdings for my PAN ABCDE1234F",
            },
        )
        assert pii_resp.status_code == 422
        assert pii_resp.json()["detail"]["pii_blocked"] is True


# ==============================================================================
# 6. PostgreSQL SERIALIZABLE Row-Lock Isolation Check (Runs when Postgres is up)
# ==============================================================================


@pytest.mark.skipif(
    not _postgres_reachable(),
    reason="PostgreSQL instance not reachable in current sandbox; offline parity verified above.",
)
@pytest.mark.asyncio
async def test_postgresql_serializable_single_row_approval_isolation() -> None:
    """Verifies `SERIALIZABLE` + `SELECT ... FOR UPDATE` single-row DB isolation on real PostgreSQL."""
    settings = get_settings()
    session_factory = get_async_session_factory()
    fw = PIIFirewall(allowed_emails={settings.growth_team_gmail_recipient})
    validator = OfficialSourceValidator()
    bus = EventBus(pii_firewall=fw)

    action_a_id = uuid.uuid4()
    action_b_id = uuid.uuid4()
    p_a = {
        "document_id": settings.growth_pulse_doc_id or "growth-weekly-pulse-doc",
        "content_markdown": "Weekly Pulse concise summary.",
        "word_count": 4,
    }
    p_b = {
        "to": settings.growth_team_gmail_recipient,
        "subject": "Weekly Pulse",
        "body_markdown": "Weekly Pulse draft body.",
        "delivery_mode": "DRAFT_ONLY",
    }
    sha_a = compute_payload_sha256(p_a)
    sha_b = compute_payload_sha256(p_b)

    async with session_factory() as session:
        session.add_all(
            [
                PendingMCPAction(
                    id=action_a_id,
                    action_type="APPEND_PULSE_GDOC",
                    target_destination="google_doc://pulse",
                    payload_json=p_a,
                    payload_sha256=sha_a,
                    status="STAGED",
                    version=1,
                ),
                PendingMCPAction(
                    id=action_b_id,
                    action_type="DRAFT_PULSE_GMAIL",
                    target_destination="gmail_draft://team",
                    payload_json=p_b,
                    payload_sha256=sha_b,
                    status="STAGED",
                    version=1,
                ),
            ]
        )
        await session.commit()

    try:
        dry_settings = settings.model_copy(update={"mcp_dry_run": True})
        guard = MCPExecutionGuard(
            settings=dry_settings,
            pii_firewall=fw,
            url_validator=validator,
            session_factory=session_factory,
        )
        dispatcher = MCPDispatcher(
            approval_guard=guard,
            event_bus=bus,
            settings=dry_settings,
            pii_firewall=fw,
            session_factory=session_factory,
        )

        res_a = await dispatcher.approve_and_dispatch(
            action_a_id,
            expected_version=1,
            expected_payload_sha256=sha_a,
            reviewer_id="pg_serializable_tester",
        )
        assert res_a.status == "EXECUTED"

        async with session_factory() as verify_session:
            row_a = (
                await verify_session.execute(
                    select(PendingMCPAction).where(PendingMCPAction.id == action_a_id)
                )
            ).scalar_one()
            row_b = (
                await verify_session.execute(
                    select(PendingMCPAction).where(PendingMCPAction.id == action_b_id)
                )
            ).scalar_one()
            logs_a = (
                await verify_session.execute(
                    select(ApprovalAuditLog).where(ApprovalAuditLog.action_id == action_a_id)
                )
            ).scalars().all()
            logs_b = (
                await verify_session.execute(
                    select(ApprovalAuditLog).where(ApprovalAuditLog.action_id == action_b_id)
                )
            ).scalars().all()

            assert row_a.status == "EXECUTED"
            assert row_a.consumed_at is not None
            assert len(logs_a) == 3  # APPROVED, EXECUTING, EXECUTED
            assert row_b.status == "STAGED"
            assert row_b.consumed_at is None
            assert len(logs_b) == 0
    finally:
        async with session_factory() as cleanup_session:
            for aid in (action_a_id, action_b_id):
                obj = (
                    await cleanup_session.execute(
                        select(PendingMCPAction).where(PendingMCPAction.id == aid)
                    )
                ).scalar_one_or_none()
                if obj is not None:
                    await cleanup_session.delete(obj)
            await cleanup_session.commit()
