from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any
import uuid

import httpx
import mcp
from mcp.server import MCPServer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db.models import CanonicalExplainer
from app.loops.base import CanonicalExplainerPublishedEvent
from app.loops.registry import EventBus
from app.mcp.approval_guard import (
    ApprovalRecord,
    MCPExecutionGuard,
    sanitize_mcp_error_message,
)
from app.mcp.read_clients import MCPClientError, MCPToolNotAllowedError
from app.security.log_sanitizer import PIILeakageException, assert_orm_instance_clean
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

if TYPE_CHECKING:
    from app.loops.cross_loop import CrossLoopBridge
    from app.loops.weekly_loop.service import InMemoryWeeklyStore

logger = logging.getLogger("isd.mcp.dispatcher")

# ==============================================================================
# Strict Write-MCP Tool Allowlists & Explicit Exclusions (Least Privilege)
# ==============================================================================

GDOCS_WRITE_TOOL_ALLOWLIST: frozenset[str] = frozenset({"append_to_document"})
GMAIL_WRITE_TOOL_ALLOWLIST: frozenset[str] = frozenset({"create_draft"})

# Explicitly forbidden Gmail transmission tools — system can NEVER send email unilaterally
FORBIDDEN_GMAIL_SEND_TOOLS: frozenset[str] = frozenset(
    {
        "send_message",
        "send_draft",
        "send_email",
        "users_messages_send",
        "users_drafts_send",
    }
)

GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_DOCS_API_BASE = "https://docs.googleapis.com/v1/documents"
GMAIL_DRAFTS_API_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"


class UnauthorizedMCPTargetError(PermissionError):
    """Raised when an MCP write targets a Google Doc ID or Gmail recipient outside configured allowlist."""


class MCPDispatchExecutionError(RuntimeError):
    """Raised when an external Write-MCP execution fails and transitions the action to `FAILED`."""

    def __init__(self, message: str, *, failed_record: ApprovalRecord) -> None:
        super().__init__(message)
        self.failed_record = failed_record


@dataclass(slots=True)
class MCPWriteSandboxLedger:
    """
    Deterministic in-memory inspection ledger for `MCP_DRY_RUN=true` CI & unit-test verification:
      - Records exact appended Google Docs segments per `document_id`.
      - Records exact created Gmail drafts (proving 0 emails ever sent and 0 calls on unapproved actions).
      - Tracks exact per-server tool invocation counts (`gdocs_calls`, `gmail_calls`, `tier1_promotions`).
    """

    appended_documents: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    gmail_drafts: list[dict[str, Any]] = field(default_factory=list)
    tool_invocations: list[dict[str, Any]] = field(default_factory=list)

    @property
    def gdocs_call_count(self) -> int:
        return sum(1 for c in self.tool_invocations if c["server"] == "google-docs-mcp")

    @property
    def gmail_call_count(self) -> int:
        return sum(1 for c in self.tool_invocations if c["server"] == "gmail-mcp")

    def clear(self) -> None:
        self.appended_documents.clear()
        self.gmail_drafts.clear()
        self.tool_invocations.clear()


async def exchange_google_oauth_refresh_token(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    http_transport: httpx.AsyncBaseTransport | None = None,
    timeout_sec: float = 8.0,
) -> str:
    """
    Exchanges configured Google Workspace OAuth refresh credentials for a short-lived
    in-memory bearer access token. Never logs or persists any credential or returned token.
    """
    cid = client_id.strip()
    csec = client_secret.strip()
    rtok = refresh_token.strip()
    if not (cid and csec and rtok):
        raise MCPClientError(
            "Live Google Workspace OAuth requires GOOGLE_WORKSPACE_OAUTH_CLIENT_ID, "
            "GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET, and GOOGLE_WORKSPACE_OAUTH_REFRESH_TOKEN "
            "(or set MCP_DRY_RUN=true for deterministic sandbox execution)."
        )

    async with httpx.AsyncClient(timeout=timeout_sec, transport=http_transport) as client:
        resp = await client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": rtok,
                "grant_type": "refresh_token",
            },
            headers={"Accept": "application/json"},
        )
        if resp.status_code != 200:
            raise MCPClientError(
                f"Google OAuth2 token refresh failed with HTTP {resp.status_code}."
            )
        payload = resp.json()
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise MCPClientError("Google OAuth2 token endpoint returned empty access_token.")
        return access_token


def build_google_docs_mcp_server(
    *,
    settings: Settings,
    allowed_document_ids: set[str],
    sandbox_ledger: MCPWriteSandboxLedger,
    http_transport: httpx.AsyncBaseTransport | None = None,
    timeout_sec: float = 10.0,
) -> MCPServer:
    """
    Official Python `mcp` SDK `MCPServer` for Google Docs (`google-docs-mcp`):
      - Exposes ONLY `append_to_document(document_id, content_markdown)` (no overwrite/delete tools).
      - Enforces strict document ID allowlist (`GROWTH_PULSE_DOC_ID`, `CANONICAL_EXPLAINERS_DOC_ID`).
      - Supports deterministic `MCP_DRY_RUN=true` sandbox mode and live Google Docs REST v1 `batchUpdate`.
    """
    server = MCPServer(
        name="google-docs-mcp",
        version="1.0.0",
        instructions="Approval-gated append-only Google Docs MCP connector.",
    )

    @server.tool(
        name="append_to_document",
        description="Append approved facts-only markdown section to an allowlisted Google Document.",
    )
    async def append_to_document(document_id: str, content_markdown: str) -> dict[str, Any]:
        doc_id = str(document_id or "").strip()
        if not doc_id or doc_id not in allowed_document_ids:
            raise UnauthorizedMCPTargetError(
                f"Document ID '{doc_id}' is not in the configured Google Docs allowlist."
            )
        body_md = str(content_markdown or "").strip()
        if not body_md:
            raise ValueError("content_markdown cannot be empty for append_to_document.")

        now_iso = datetime.now(UTC).isoformat()
        digest = hashlib.sha256(f"{doc_id}::{body_md}".encode("utf-8")).hexdigest()

        if settings.mcp_dry_run:
            seq = len(sandbox_ledger.appended_documents.get(doc_id, [])) + 1
            revision_id = f"gdoc_dryrun_rev_{doc_id}_{seq}_{digest[:10]}"
            entry = {
                "document_id": doc_id,
                "revision_id": revision_id,
                "content_markdown": body_md,
                "appended_at": now_iso,
                "mode": "dry_run",
            }
            sandbox_ledger.appended_documents.setdefault(doc_id, []).append(entry)
            sandbox_ledger.tool_invocations.append(
                {
                    "server": "google-docs-mcp",
                    "tool": "append_to_document",
                    "target": doc_id,
                    "external_resource_id": revision_id,
                    "mode": "dry_run",
                    "invoked_at": now_iso,
                }
            )
            return {
                "document_id": doc_id,
                "revision_id": revision_id,
                "mode": "dry_run",
            }

        # Live Google Workspace OAuth execution (Google Docs API v1 batchUpdate append-only)
        access_token = await exchange_google_oauth_refresh_token(
            client_id=settings.google_workspace_oauth_client_id,
            client_secret=settings.google_workspace_oauth_client_secret,
            refresh_token=settings.google_workspace_oauth_refresh_token,
            http_transport=http_transport,
            timeout_sec=timeout_sec,
        )
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        batch_url = f"{GOOGLE_DOCS_API_BASE}/{doc_id}:batchUpdate"
        batch_body = {
            "requests": [
                {
                    "insertText": {
                        "endOfSegmentLocation": {"segmentId": ""},
                        "text": f"\n\n{body_md}\n",
                    }
                }
            ]
        }
        try:
            async with httpx.AsyncClient(timeout=timeout_sec, transport=http_transport) as client:
                resp = await client.post(batch_url, json=batch_body, headers=headers)
                if resp.status_code not in (200, 201):
                    raise MCPClientError(
                        f"Google Docs batchUpdate failed with HTTP {resp.status_code}."
                    )
                resp_json = resp.json()
        finally:
            access_token = ""

        write_ctrl = resp_json.get("writeControl") or {}
        revision_id = str(
            write_ctrl.get("requiredRevisionId")
            or resp_json.get("revisionId")
            or f"gdoc_live_rev_{doc_id}_{digest[:10]}"
        )
        sandbox_ledger.tool_invocations.append(
            {
                "server": "google-docs-mcp",
                "tool": "append_to_document",
                "target": doc_id,
                "external_resource_id": revision_id,
                "mode": "live_oauth",
                "invoked_at": now_iso,
            }
        )
        return {
            "document_id": doc_id,
            "revision_id": revision_id,
            "mode": "live_oauth",
        }

    return server


def build_gmail_draft_mcp_server(
    *,
    settings: Settings,
    allowed_recipients: set[str],
    sandbox_ledger: MCPWriteSandboxLedger,
    http_transport: httpx.AsyncBaseTransport | None = None,
    timeout_sec: float = 10.0,
) -> MCPServer:
    """
    Official Python `mcp` SDK `MCPServer` for Gmail (`gmail-mcp`):
      - Exposes ONLY `create_draft(to, subject, body_markdown)` (`gmail.compose` draft creation).
      - `send_message` is deliberately excluded so emails can NEVER be sent automatically.
      - Supports deterministic `MCP_DRY_RUN=true` sandbox mode and live Gmail API v1 `users.drafts.create`.
    """
    server = MCPServer(
        name="gmail-mcp",
        version="1.0.0",
        instructions="Approval-gated draft-only Gmail MCP connector (send_message excluded).",
    )

    @server.tool(
        name="create_draft",
        description="Create an unsent Gmail draft addressed to an allowlisted internal team recipient.",
    )
    async def create_draft(to: str, subject: str, body_markdown: str) -> dict[str, Any]:
        recipient = str(to or "").strip()
        if not recipient or recipient.lower() not in allowed_recipients:
            raise UnauthorizedMCPTargetError(
                f"Recipient '{recipient}' is not in the configured Gmail draft allowlist."
            )
        clean_subject = str(subject or "").strip()
        clean_body = str(body_markdown or "").strip()
        if not clean_subject or not clean_body:
            raise ValueError("Gmail create_draft requires non-empty 'subject' and 'body_markdown'.")

        now_iso = datetime.now(UTC).isoformat()
        digest = hashlib.sha256(
            f"{recipient}::{clean_subject}::{clean_body}".encode("utf-8")
        ).hexdigest()

        if settings.mcp_dry_run:
            seq = len(sandbox_ledger.gmail_drafts) + 1
            draft_id = f"gmail_dryrun_draft_{seq}_{digest[:10]}"
            draft_entry = {
                "draft_id": draft_id,
                "to": recipient,
                "subject": clean_subject,
                "body_markdown": clean_body,
                "created_at": now_iso,
                "sent": False,
                "mode": "dry_run",
            }
            sandbox_ledger.gmail_drafts.append(draft_entry)
            sandbox_ledger.tool_invocations.append(
                {
                    "server": "gmail-mcp",
                    "tool": "create_draft",
                    "target": recipient,
                    "external_resource_id": draft_id,
                    "mode": "dry_run",
                    "invoked_at": now_iso,
                }
            )
            return {
                "draft_id": draft_id,
                "delivery_status": "DRAFT_CREATED_NOT_SENT",
                "mode": "dry_run",
            }

        # Live Google Workspace OAuth execution (`gmail.compose` -> `POST /gmail/v1/users/me/drafts` ONLY)
        access_token = await exchange_google_oauth_refresh_token(
            client_id=settings.google_workspace_oauth_client_id,
            client_secret=settings.google_workspace_oauth_client_secret,
            refresh_token=settings.google_workspace_oauth_refresh_token,
            http_transport=http_transport,
            timeout_sec=timeout_sec,
        )

        mime_msg = EmailMessage()
        mime_msg["To"] = recipient
        mime_msg["Subject"] = clean_subject
        mime_msg.set_content(clean_body)
        raw_b64url = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode("ascii")

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            async with httpx.AsyncClient(timeout=timeout_sec, transport=http_transport) as client:
                resp = await client.post(
                    GMAIL_DRAFTS_API_URL,
                    json={"message": {"raw": raw_b64url}},
                    headers=headers,
                )
                if resp.status_code not in (200, 201):
                    raise MCPClientError(
                        f"Gmail users.drafts.create failed with HTTP {resp.status_code}."
                    )
                resp_json = resp.json()
        finally:
            access_token = ""

        draft_id = str(resp_json.get("id") or f"gmail_live_draft_{digest[:10]}")
        sandbox_ledger.tool_invocations.append(
            {
                "server": "gmail-mcp",
                "tool": "create_draft",
                "target": recipient,
                "external_resource_id": draft_id,
                "mode": "live_oauth",
                "invoked_at": now_iso,
            }
        )
        return {
            "draft_id": draft_id,
            "delivery_status": "DRAFT_CREATED_NOT_SENT",
            "mode": "live_oauth",
        }

    return server


def _parse_write_mcp_result(call_result: Any, firewall: PIIFirewall) -> dict[str, Any]:
    is_error = bool(getattr(call_result, "is_error", False))
    texts: list[str] = []
    for block in getattr(call_result, "content", []) or []:
        txt = getattr(block, "text", None)
        if txt is not None:
            texts.append(str(txt))
    joined = "\n".join(texts).strip()

    if is_error:
        clean_err = sanitize_mcp_error_message(joined, firewall)
        if "not in the configured" in joined:
            raise UnauthorizedMCPTargetError(clean_err)
        raise MCPClientError(clean_err or "Write-MCP tool execution failed.")

    structured = getattr(call_result, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    if not joined:
        return {}
    parsed = json.loads(joined)
    if not isinstance(parsed, dict):
        raise MCPClientError("Expected JSON object from Write-MCP server.")
    return parsed


class MCPDispatcher:
    """
    Approval-Gated Write MCP Dispatcher (`backend/app/mcp/dispatcher.py`):
      - Refuses ANY external write or Tier-1 promotion unless `MCPExecutionGuard.verify_and_acquire_for_dispatch`
        confirms `status == 'APPROVED'`, `consumed_at IS NULL`, and `sha256(payload_json) == approved_payload_sha256`.
      - Connects via official Python `mcp.Client` with hard least-privilege tool allowlists:
          1. `google-docs-mcp`: `append_to_document` restricted strictly to `GROWTH_PULSE_DOC_ID`
             and `CANONICAL_EXPLAINERS_DOC_ID`.
          2. `gmail-mcp`: `create_draft` restricted strictly to `GROWTH_TEAM_GMAIL_RECIPIENT`;
             `send_message` is explicitly prohibited.
          3. `PUBLISH_CANONICAL_EXPLAINER`: publishes `CanonicalExplainerPublishedEvent` onto `EventBus`
             to activate the explainer in Tier-1 Canonical RAG.
      - Records `external_resource_id` (Google Doc revision ID / Gmail Draft ID / Tier-1 Explainer ref),
        `consumed_at`, and immutable row in `approval_audit_log`.
    """

    def __init__(
        self,
        *,
        approval_guard: MCPExecutionGuard,
        event_bus: EventBus,
        settings: Settings | None = None,
        cross_loop_bridge: CrossLoopBridge | None = None,
        weekly_memory_store: InMemoryWeeklyStore | None = None,
        pii_firewall: PIIFirewall | None = None,
        session_factory: async_sessionmaker[AsyncSession] | Any | None = None,
        gdocs_mcp_target: MCPServer | mcp.StdioServerParameters | str | None = None,
        gmail_mcp_target: MCPServer | mcp.StdioServerParameters | str | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        sandbox_ledger: MCPWriteSandboxLedger | None = None,
    ) -> None:
        self._guard = approval_guard
        self._event_bus = event_bus
        self._settings = settings or get_settings()
        self._cross_loop_bridge = cross_loop_bridge
        self._weekly_memory = weekly_memory_store
        base_fw = pii_firewall or get_default_pii_firewall()
        allowed_emails = set(getattr(base_fw, "_allowed_emails", set()))
        if self._settings.growth_team_gmail_recipient:
            allowed_emails.add(self._settings.growth_team_gmail_recipient.strip().lower())
        self._firewall = PIIFirewall(
            enable_presidio=self._settings.enable_presidio_ner,
            allowed_emails=allowed_emails,
        )
        self._session_factory = session_factory
        self._http_transport = http_transport
        self._sandbox_ledger = sandbox_ledger or MCPWriteSandboxLedger()

        self._pulse_doc_id = (
            self._settings.growth_pulse_doc_id.strip()
            or ("growth-weekly-pulse-doc" if self._settings.mcp_dry_run else "")
        )
        self._explainer_doc_id = (
            self._settings.canonical_explainers_doc_id.strip()
            or ("support-canonical-explainers-doc" if self._settings.mcp_dry_run else "")
        )
        self._allowed_doc_ids: set[str] = {
            d for d in (self._pulse_doc_id, self._explainer_doc_id) if d
        }
        self._allowed_gmail_recipients: set[str] = {
            (self._settings.growth_team_gmail_recipient or "growth-team@example.com")
            .strip()
            .lower()
        }

        self._gdocs_target: Any = (
            gdocs_mcp_target
            or (self._settings.gdocs_mcp_server_url.strip() or None)
            or build_google_docs_mcp_server(
                settings=self._settings,
                allowed_document_ids=self._allowed_doc_ids,
                sandbox_ledger=self._sandbox_ledger,
                http_transport=self._http_transport,
            )
        )
        self._gmail_target: Any = (
            gmail_mcp_target
            or (self._settings.gmail_mcp_server_url.strip() or None)
            or build_gmail_draft_mcp_server(
                settings=self._settings,
                allowed_recipients=self._allowed_gmail_recipients,
                sandbox_ledger=self._sandbox_ledger,
                http_transport=self._http_transport,
            )
        )

    @property
    def approval_guard(self) -> MCPExecutionGuard:
        return self._guard

    @property
    def sandbox_ledger(self) -> MCPWriteSandboxLedger:
        return self._sandbox_ledger

    async def inspect_write_servers(self) -> dict[str, Any]:
        """Lists verified allowlisted tools across Google Docs & Gmail Write-MCP servers."""
        async with mcp.Client(self._gdocs_target) as gdocs_client:
            gdocs_tools = [str(t.name) for t in (await gdocs_client.list_tools()).tools]
        async with mcp.Client(self._gmail_target) as gmail_client:
            gmail_tools = [str(t.name) for t in (await gmail_client.list_tools()).tools]

        # Enforce zero `send_message` capability on Gmail MCP connector
        forbidden_present = [t for t in gmail_tools if t in FORBIDDEN_GMAIL_SEND_TOOLS]
        if forbidden_present:
            raise MCPToolNotAllowedError(
                f"Gmail MCP server exposed forbidden email-sending tools: {forbidden_present}"
            )

        return {
            "mcp_dry_run": bool(self._settings.mcp_dry_run),
            "google_docs_mcp": {
                "allowlisted_tools": sorted(GDOCS_WRITE_TOOL_ALLOWLIST),
                "discovered_tools": [t for t in gdocs_tools if t in GDOCS_WRITE_TOOL_ALLOWLIST],
                "allowed_document_ids": sorted(self._allowed_doc_ids),
            },
            "gmail_mcp": {
                "allowlisted_tools": sorted(GMAIL_WRITE_TOOL_ALLOWLIST),
                "excluded_tools": sorted(FORBIDDEN_GMAIL_SEND_TOOLS),
                "discovered_tools": [t for t in gmail_tools if t in GMAIL_WRITE_TOOL_ALLOWLIST],
                "allowed_recipients": sorted(self._allowed_gmail_recipients),
            },
        }

    async def approve_and_dispatch(
        self,
        action_id: uuid.UUID,
        *,
        expected_version: int,
        expected_payload_sha256: str,
        reviewer_id: str = "support_operator",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """
        Atomic single-action HITL approval + execution (`POST /api/approvals/{action_id}/approve`):
          1. Locks and approves strictly `action_id` (verifying `expected_version` & `expected_payload_sha256`).
          2. Acquires cryptographic dispatch lock (`APPROVED` -> `EXECUTING`) and executes ONLY that single action.
          3. Leaves all sibling staged actions 100% untouched.
        """
        await self._guard.approve_action(
            action_id,
            expected_version=expected_version,
            expected_payload_sha256=expected_payload_sha256,
            reviewer_id=reviewer_id,
            session=session,
        )
        return await self.dispatch_approved_action(
            action_id,
            actor_id=reviewer_id,
            session=session,
        )

    async def dispatch_approved_action(
        self,
        action_id: uuid.UUID,
        *,
        actor_id: str = "mcp_dispatcher",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """
        Verifies cryptographic approval invariants via `MCPExecutionGuard.verify_and_acquire_for_dispatch`
        and dispatches strictly the single approved action.
        """
        verified_record = await self._guard.verify_and_acquire_for_dispatch(
            action_id,
            actor_id=actor_id,
            session=session,
        )

        try:
            external_resource_id = await self._execute_verified_payload(
                verified_record,
                actor_id=actor_id,
                session=session,
            )
        except PIILeakageException:
            await self._guard.finalize_dispatch_failure(
                action_id,
                error_message="Zero-PII guard blocked outbound MCP payload.",
                actor_id=actor_id,
                session=session,
            )
            raise
        except Exception as exc:
            failed_rec = await self._guard.finalize_dispatch_failure(
                action_id,
                error_message=str(exc),
                actor_id=actor_id,
                session=session,
            )
            logger.warning(
                "mcp_dispatch_failed action_id=%s action_type=%s reason=%s",
                action_id,
                verified_record.action_type,
                exc.__class__.__name__,
            )
            raise MCPDispatchExecutionError(
                sanitize_mcp_error_message(str(exc), self._firewall),
                failed_record=failed_rec,
            ) from exc

        executed_record = await self._guard.finalize_dispatch_success(
            action_id,
            external_resource_id=external_resource_id,
            actor_id=actor_id,
            session=session,
        )
        logger.info(
            "mcp_dispatch_succeeded action_id=%s action_type=%s external_ref=%s dry_run=%s",
            action_id,
            executed_record.action_type,
            external_resource_id,
            self._settings.mcp_dry_run,
        )
        return executed_record

    # --------------------------------------------------------------------------
    # Action-Specific Allowlisted MCP Tool Invocations
    # --------------------------------------------------------------------------
    async def _execute_verified_payload(
        self,
        record: ApprovalRecord,
        *,
        actor_id: str,
        session: AsyncSession | None,
    ) -> str:
        payload = record.payload_json
        act_type = record.action_type

        if act_type == "APPEND_PULSE_GDOC":
            doc_id = str(payload.get("document_id") or "").strip()
            if not self._pulse_doc_id or doc_id != self._pulse_doc_id:
                raise UnauthorizedMCPTargetError(
                    f"APPEND_PULSE_GDOC restricted strictly to GROWTH_PULSE_DOC_ID ('{self._pulse_doc_id}'); "
                    f"rejected '{doc_id}'."
                )
            content_md = str(payload.get("content_markdown") or "").strip()
            res = await self._call_allowlisted_write_tool(
                server_target=self._gdocs_target,
                allowlist=GDOCS_WRITE_TOOL_ALLOWLIST,
                forbidden=frozenset(),
                tool_name="append_to_document",
                arguments={"document_id": doc_id, "content_markdown": content_md},
            )
            return str(res["revision_id"])

        if act_type == "APPEND_EXPLAINER_GDOC":
            doc_id = str(payload.get("document_id") or "").strip()
            if not self._explainer_doc_id or doc_id != self._explainer_doc_id:
                raise UnauthorizedMCPTargetError(
                    f"APPEND_EXPLAINER_GDOC restricted strictly to CANONICAL_EXPLAINERS_DOC_ID "
                    f"('{self._explainer_doc_id}'); rejected '{doc_id}'."
                )
            content_md = str(payload.get("content_markdown") or "").strip()
            res = await self._call_allowlisted_write_tool(
                server_target=self._gdocs_target,
                allowlist=GDOCS_WRITE_TOOL_ALLOWLIST,
                forbidden=frozenset(),
                tool_name="append_to_document",
                arguments={"document_id": doc_id, "content_markdown": content_md},
            )
            return str(res["revision_id"])

        if act_type == "DRAFT_PULSE_GMAIL":
            to_addr = str(payload.get("to") or "").strip()
            if to_addr.lower() not in self._allowed_gmail_recipients:
                raise UnauthorizedMCPTargetError(
                    f"DRAFT_PULSE_GMAIL recipient '{to_addr}' is outside configured GROWTH_TEAM_GMAIL_RECIPIENT."
                )
            if payload.get("delivery_mode", "DRAFT_ONLY") != "DRAFT_ONLY":
                raise MCPToolNotAllowedError("Gmail MCP permits DRAFT_ONLY; direct sending is prohibited.")
            subject = str(payload.get("subject") or "").strip()
            body_md = str(payload.get("body_markdown") or "").strip()
            res = await self._call_allowlisted_write_tool(
                server_target=self._gmail_target,
                allowlist=GMAIL_WRITE_TOOL_ALLOWLIST,
                forbidden=FORBIDDEN_GMAIL_SEND_TOOLS,
                tool_name="create_draft",
                arguments={
                    "to": to_addr,
                    "subject": subject,
                    "body_markdown": body_md,
                },
            )
            return str(res["draft_id"])

        if act_type == "PUBLISH_CANONICAL_EXPLAINER":
            return await self._publish_canonical_explainer(
                record=record,
                actor_id=actor_id,
                session=session,
            )

        raise MCPToolNotAllowedError(f"Unsupported write action_type '{act_type}'.")

    async def _call_allowlisted_write_tool(
        self,
        *,
        server_target: Any,
        allowlist: frozenset[str],
        forbidden: frozenset[str],
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if tool_name in forbidden or tool_name not in allowlist:
            raise MCPToolNotAllowedError(
                f"Write-MCP tool '{tool_name}' is excluded from allowlist {sorted(allowlist)}."
            )

        async with mcp.Client(server_target) as client:
            tools_res = await client.list_tools()
            discovered = {str(t.name) for t in tools_res.tools}
            forbidden_exposed = discovered & forbidden
            raw_res = None
            if not forbidden_exposed and tool_name in discovered:
                raw_res = await client.call_tool(tool_name, arguments)

        if forbidden_exposed:
            raise MCPToolNotAllowedError(
                f"Write-MCP server exposed explicitly forbidden tools: {sorted(forbidden_exposed)}"
            )
        if tool_name not in discovered or raw_res is None:
            raise MCPClientError(
                f"Allowlisted tool '{tool_name}' not found on Write-MCP server (available: {sorted(discovered)})."
            )
        return _parse_write_mcp_result(raw_res, self._firewall)

    async def _publish_canonical_explainer(
        self,
        *,
        record: ApprovalRecord,
        actor_id: str,
        session: AsyncSession | None,
    ) -> str:
        payload = record.payload_json
        explainer_uuid = uuid.UUID(str(payload["explainer_id"]))
        topic_title = str(payload["topic_title"]).strip()
        topic_key = payload.get("topic_key")
        bullets = [str(b).strip() for b in payload.get("bullets", []) if str(b).strip()]

        # Synchronize any human-approved edits to topic_title/bullets onto the staged explainer before activation
        await self._sync_approved_explainer_edits(
            explainer_id=explainer_uuid,
            topic_title=topic_title,
            bullets=bullets,
            session=session,
        )

        published_event = CanonicalExplainerPublishedEvent(
            source_loop_id="mcp_dispatcher",
            explainer_id=explainer_uuid,
            topic_title=topic_title,
            topic_key=str(topic_key) if topic_key else None,
            weekly_run_id=record.weekly_run_id,
            activated_by=actor_id,
        )
        notified = await self._event_bus.publish(published_event)
        if notified == 0 and self._cross_loop_bridge is not None:
            await self._cross_loop_bridge.activate_canonical_explainer(
                explainer_uuid,
                activated_by=actor_id,
                emit_event=False,
                session=session,
            )

        self._sandbox_ledger.tool_invocations.append(
            {
                "server": "internal-event-bus",
                "tool": "EventBus.publish(CanonicalExplainerPublishedEvent)",
                "target": str(explainer_uuid),
                "external_resource_id": f"tier1_explainer::{explainer_uuid}",
                "mode": "event_bus",
                "invoked_at": datetime.now(UTC).isoformat(),
            }
        )
        return f"tier1_explainer::{explainer_uuid}"

    async def _sync_approved_explainer_edits(
        self,
        *,
        explainer_id: uuid.UUID,
        topic_title: str,
        bullets: list[str],
        session: AsyncSession | None,
    ) -> None:
        if not bullets:
            return
        if self._weekly_memory is not None and explainer_id in self._weekly_memory.explainers:
            mem_exp = self._weekly_memory.explainers[explainer_id]
            mem_exp.topic_title = topic_title
            mem_exp.bullets = list(bullets)

        active_session: AsyncSession | None = session
        owns_session = False
        if active_session is None and callable(self._session_factory):
            try:
                active_session = self._session_factory()
                if isinstance(active_session, async_sessionmaker):
                    active_session = active_session()
                owns_session = True
            except Exception:
                active_session = None

        if active_session is not None:
            try:
                row = (
                    await active_session.execute(
                        select(CanonicalExplainer).where(CanonicalExplainer.id == explainer_id)
                    )
                ).scalar_one_or_none()
                if row is not None and (row.topic_title != topic_title or list(row.bullets) != bullets):
                    row.topic_title = topic_title
                    row.bullets = list(bullets)
                    assert_orm_instance_clean(row, firewall=self._firewall)
                    if owns_session:
                        await active_session.commit()
                    else:
                        await active_session.flush()
            except PIILeakageException:
                if owns_session:
                    await active_session.rollback()
                raise
            except Exception:
                if owns_session:
                    try:
                        await active_session.rollback()
                    except Exception:
                        pass
            finally:
                if owns_session:
                    await active_session.close()
