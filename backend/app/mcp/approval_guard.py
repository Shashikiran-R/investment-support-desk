from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import logging
import re
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings, get_settings
from app.db.models import ApprovalAuditLog, PendingMCPAction
from app.security.log_sanitizer import (
    PIILeakageException,
    assert_orm_instance_clean,
    assert_state_checkpoint_clean,
)
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall
from app.security.url_allowlist import (
    OfficialSourceValidator,
    UntrustedSourceError,
    get_default_url_validator,
)

if TYPE_CHECKING:
    from app.loops.weekly_loop.graph import StagedMCPActionManifest
    from app.loops.weekly_loop.service import InMemoryWeeklyStore

logger = logging.getLogger("isd.mcp.approval_guard")

# ==============================================================================
# Exceptions
# ==============================================================================


class ApprovalError(RuntimeError):
    """Base exception for HITL Approval Gate state, concurrency, or cryptographic violations."""


class ApprovalActionNotFoundError(LookupError):
    """Raised when `action_id` does not exist in `pending_mcp_actions`."""


class ApprovalVersionConflictError(ApprovalError):
    """Raised when `expected_version` does not match the live `pending_mcp_actions.version`."""


class InvalidApprovalStateTransitionError(ApprovalError):
    """Raised when an operation violates the atomic HITL action state machine."""


class ApprovalTamperBlockedError(ApprovalError):
    """Raised when payload SHA-256 verification fails (pre-approval or pre-dispatch tampering)."""


class ApprovalReplayBlockedError(ApprovalError):
    """Raised when attempting to approve or dispatch an already-consumed (`consumed_at != NULL`) action."""


class ApprovalPayloadValidationError(ValueError):
    """Raised when an edited MCP payload violates word/bullet caps, allowlists, or compliance rules."""


# ==============================================================================
# State Machine & Labels (detailed-architecture.md Section 8.1)
# ==============================================================================

ALLOWED_STATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "STAGED": frozenset({"EDITED", "APPROVED", "REJECTED"}),
    "EDITED": frozenset({"EDITED", "APPROVED", "REJECTED"}),
    "APPROVED": frozenset({"EXECUTING"}),
    "EXECUTING": frozenset({"EXECUTED", "FAILED"}),
    "FAILED": frozenset({"APPROVED", "REJECTED"}),
    "EXECUTED": frozenset(),
    "REJECTED": frozenset(),
}

ACTION_TYPE_LABELS: dict[str, str] = {
    "APPEND_PULSE_GDOC": "Google Docs Append (Weekly Growth Pulse)",
    "DRAFT_PULSE_GMAIL": "Gmail Draft Only (Growth Team Pulse)",
    "APPEND_EXPLAINER_GDOC": "Google Docs Append (Canonical Explainer KB)",
    "PUBLISH_CANONICAL_EXPLAINER": "Activate Tier-1 Canonical Explainer (RAG Promotion)",
}

_OAUTH_SECRET_SCRUB_RE = re.compile(
    r"(?:ya29\.[A-Za-z0-9_\-\.]+|1//[A-Za-z0-9_\-\.]+|Bearer\s+[A-Za-z0-9_\-\.]+)",
    re.IGNORECASE,
)


import hashlib

STAGED_ACTION_TYPES_ORDER: tuple[str, ...] = (
    "APPEND_PULSE_GDOC",
    "DRAFT_PULSE_GMAIL",
    "APPEND_EXPLAINER_GDOC",
    "PUBLISH_CANONICAL_EXPLAINER",
)


def compute_payload_sha256(payload_json: dict[str, Any]) -> str:
    canonical_bytes = json.dumps(
        payload_json,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


def _count_words(text_str: str) -> int:
    return len(text_str.strip().split()) if text_str.strip() else 0


def _render_explainer_md(
    *,
    topic_title: str,
    topic_key: str | None,
    bullets: list[str],
    source_links: list[dict[str, Any]],
) -> str:
    lines: list[str] = [f"## Canonical Explainer: {topic_title}"]
    if topic_key:
        lines.append(f"**Topic Key:** `{topic_key}`")
    lines.append("")
    for b in bullets:
        lines.append(f"- {b}")
    lines.append("")
    lines.append("**Official Sources:**")
    for idx, link in enumerate(source_links, start=1):
        lines.append(
            f"{idx}. [{link['title']}]({link['url']}) (Last checked: {link['last_checked_at']})"
        )
    return "\n".join(lines)


def sanitize_mcp_error_message(raw_message: str, firewall: PIIFirewall) -> str:
    """Strips OAuth bearer/refresh tokens and any accidental PII from error summaries."""
    without_tokens = _OAUTH_SECRET_SCRUB_RE.sub("[REDACTED_TOKEN]", str(raw_message or ""))
    scrubbed = firewall.scrub(without_tokens).sanitized_text
    return scrubbed[:240]


def build_payload_preview(action_type: str, payload_json: dict[str, Any]) -> str:
    """Renders a human-readable pre-flight preview for the `/approvals` screen."""
    if action_type in ("APPEND_PULSE_GDOC", "APPEND_EXPLAINER_GDOC"):
        return str(payload_json.get("content_markdown") or "").strip()
    if action_type == "DRAFT_PULSE_GMAIL":
        to_addr = str(payload_json.get("to") or "")
        subj = str(payload_json.get("subject") or "")
        body = str(payload_json.get("body_markdown") or "").strip()
        return f"To: {to_addr}\nSubject: {subj}\nMode: DRAFT_ONLY (Never Auto-Sent)\n\n{body}"
    if action_type == "PUBLISH_CANONICAL_EXPLAINER":
        title = str(payload_json.get("topic_title") or "")
        bullets = payload_json.get("bullets") or []
        links = payload_json.get("source_links") or []
        if isinstance(bullets, list) and isinstance(links, list) and len(links) == 2:
            try:
                return _render_explainer_md(
                    topic_title=title,
                    topic_key=payload_json.get("topic_key"),
                    bullets=[str(b) for b in bullets],
                    source_links=[dict(lnk) for lnk in links],
                )
            except Exception:
                pass
        return json.dumps(payload_json, indent=2, ensure_ascii=False)
    return json.dumps(payload_json, indent=2, ensure_ascii=False)


@dataclass(slots=True)
class ApprovalAuditEntry:
    """Immutable audit log record mirroring `approval_audit_log`."""

    audit_id: str
    action_id: str
    event_type: str
    actor_id: str
    payload_sha256: str
    external_ref: str | None
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "action_id": self.action_id,
            "event_type": self.event_type,
            "actor_id": self.actor_id,
            "payload_sha256": self.payload_sha256,
            "external_ref": self.external_ref,
            "created_at": self.created_at,
        }


@dataclass(slots=True)
class ApprovalRecord:
    """
    Verified pre-flight & post-execution manifest for a single atomic `PendingMCPAction`.
    """

    action_id: uuid.UUID
    weekly_run_id: uuid.UUID | None
    action_type: str
    target_destination: str
    payload_json: dict[str, Any]
    payload_sha256: str
    approved_payload_sha256: str | None
    status: str
    version: int
    external_resource_id: str | None
    created_at: datetime
    approved_at: datetime | None
    consumed_at: datetime | None
    audit_trail: list[ApprovalAuditEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": str(self.action_id),
            "weekly_run_id": str(self.weekly_run_id) if self.weekly_run_id else None,
            "action_type": self.action_type,
            "action_label": ACTION_TYPE_LABELS.get(self.action_type, self.action_type),
            "target_destination": self.target_destination,
            "payload_json": dict(self.payload_json),
            "payload_preview": build_payload_preview(self.action_type, self.payload_json),
            "payload_sha256": self.payload_sha256,
            "approved_payload_sha256": self.approved_payload_sha256,
            "status": self.status,
            "version": self.version,
            "external_resource_id": self.external_resource_id,
            "created_at": self.created_at.isoformat(),
            "approved_at": self.approved_at.isoformat() if self.approved_at else None,
            "consumed_at": self.consumed_at.isoformat() if self.consumed_at else None,
            "is_terminal": self.status in ("EXECUTED", "REJECTED"),
            "can_edit": self.status in ("STAGED", "EDITED"),
            "can_approve": self.status in ("STAGED", "EDITED", "FAILED") and self.consumed_at is None,
            "can_reject": self.status in ("STAGED", "EDITED", "FAILED") and self.consumed_at is None,
            "audit_trail": [entry.to_dict() for entry in self.audit_trail],
        }


class MCPExecutionGuard:
    """
    Cryptographic Single-Action HITL Approval & Pre-Dispatch Guard (`approval_guard.py`):
      - Enforces the atomic state machine:
        `STAGED` -> `EDITED` -> `APPROVED` -> `EXECUTING` -> `EXECUTED` | `FAILED` (or `REJECTED`).
      - Runs `approve_action`, `edit_action`, `reject_action`, and `verify_and_acquire_for_dispatch`
        inside `SERIALIZABLE` / `SELECT ... FOR UPDATE` row-locked transactions touching strictly
        ONLY `action_id` (zero sibling cascades).
      - Deterministically blocks SHA-256 payload tampering (`TAMPER_BLOCKED`) and consumed-token
        replay (`REPLAY_BLOCKED`) before any external MCP tool call can fire.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        pii_firewall: PIIFirewall | None = None,
        url_validator: OfficialSourceValidator | None = None,
        session_factory: async_sessionmaker[AsyncSession] | Any | None = None,
        weekly_memory_store: InMemoryWeeklyStore | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        base_fw = pii_firewall or get_default_pii_firewall()
        allowed_emails = set(getattr(base_fw, "_allowed_emails", set()))
        if self._settings.growth_team_gmail_recipient:
            allowed_emails.add(self._settings.growth_team_gmail_recipient.strip().lower())
        self._firewall = PIIFirewall(
            enable_presidio=self._settings.enable_presidio_ner,
            allowed_emails=allowed_emails,
        )
        self._validator = url_validator or get_default_url_validator()
        self._session_factory = session_factory
        self._weekly_memory = weekly_memory_store
        self._mem_locks: dict[uuid.UUID, asyncio.Lock] = {}

    def bind_weekly_memory_store(self, store: InMemoryWeeklyStore) -> None:
        self._weekly_memory = store

    def _get_mem_lock(self, action_id: uuid.UUID) -> asyncio.Lock:
        lock = self._mem_locks.get(action_id)
        if lock is None:
            lock = asyncio.Lock()
            self._mem_locks[action_id] = lock
        return lock

    # --------------------------------------------------------------------------
    # Read / Manifest Inspection
    # --------------------------------------------------------------------------
    async def list_actions(
        self,
        *,
        status_filter: str | None = None,
        action_type_filter: str | None = None,
        weekly_run_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """Lists staged, edited, approved, executed, failed, or rejected MCP actions + audit history."""
        records_by_id: dict[uuid.UUID, ApprovalRecord] = {}
        storage_mode = "in_memory"

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(PendingMCPAction)
                    .options(selectinload(PendingMCPAction.audit_logs))
                    .order_by(PendingMCPAction.created_at.desc())
                )
                rows = (await active_session.execute(stmt)).scalars().all()
                if rows or not (self._weekly_memory and self._weekly_memory.staged_actions):
                    storage_mode = "postgresql"
                for row in rows:
                    rec = self._orm_to_record(row)
                    records_by_id[rec.action_id] = rec
            except Exception as exc:
                logger.debug(
                    "PostgreSQL pending_mcp_actions query unavailable (%s); falling back to InMemoryWeeklyStore.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        if storage_mode == "in_memory" and self._weekly_memory is not None:
            for act_id, manifest in self._weekly_memory.staged_actions.items():
                if act_id not in records_by_id:
                    records_by_id[act_id] = self._manifest_to_record(manifest)

        # Deterministic sort: actionable pending items first, then most recent
        status_priority = {
            "STAGED": 0,
            "EDITED": 0,
            "APPROVED": 1,
            "FAILED": 1,
            "EXECUTING": 2,
            "EXECUTED": 3,
            "REJECTED": 4,
        }
        all_records = sorted(
            records_by_id.values(),
            key=lambda r: (
                status_priority.get(r.status, 5),
                -r.created_at.timestamp(),
                STAGED_ACTION_TYPES_ORDER.index(r.action_type)
                if r.action_type in STAGED_ACTION_TYPES_ORDER
                else 99,
            ),
        )

        counts = {
            "total": len(all_records),
            "pending": sum(1 for r in all_records if r.status in ("STAGED", "EDITED")),
            "staged": sum(1 for r in all_records if r.status == "STAGED"),
            "edited": sum(1 for r in all_records if r.status == "EDITED"),
            "approved": sum(1 for r in all_records if r.status == "APPROVED"),
            "executing": sum(1 for r in all_records if r.status == "EXECUTING"),
            "executed": sum(1 for r in all_records if r.status == "EXECUTED"),
            "failed": sum(1 for r in all_records if r.status == "FAILED"),
            "rejected": sum(1 for r in all_records if r.status == "REJECTED"),
        }

        filtered = all_records
        if status_filter:
            norm_st = status_filter.strip().upper()
            if norm_st == "PENDING":
                filtered = [r for r in filtered if r.status in ("STAGED", "EDITED")]
            else:
                filtered = [r for r in filtered if r.status == norm_st]
        if action_type_filter:
            norm_type = action_type_filter.strip().upper()
            filtered = [r for r in filtered if r.action_type == norm_type]
        if weekly_run_id is not None:
            filtered = [r for r in filtered if r.weekly_run_id == weekly_run_id]

        audit_history: list[dict[str, Any]] = []
        for rec in all_records:
            for entry in rec.audit_trail:
                audit_history.append(
                    {
                        **entry.to_dict(),
                        "action_type": rec.action_type,
                        "target_destination": rec.target_destination,
                    }
                )
        audit_history.sort(key=lambda e: e["created_at"], reverse=True)

        sliced = [r.to_dict() for r in filtered[offset : offset + limit]]
        return {
            "storage_mode": storage_mode,
            "mcp_dry_run": bool(self._settings.mcp_dry_run),
            "items": sliced,
            "total_filtered": len(filtered),
            "counts": counts,
            "audit_history": audit_history[:100],
            "limit": limit,
            "offset": offset,
        }

    async def get_action(
        self,
        action_id: uuid.UUID,
        *,
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                stmt = (
                    select(PendingMCPAction)
                    .options(selectinload(PendingMCPAction.audit_logs))
                    .where(PendingMCPAction.id == action_id)
                )
                row = (await active_session.execute(stmt)).scalar_one_or_none()
                if row is not None:
                    return self._orm_to_record(row)
                if self._weekly_memory is None or action_id not in self._weekly_memory.staged_actions:
                    raise ApprovalActionNotFoundError(
                        f"Pending MCP action '{action_id}' not found."
                    )
            except ApprovalActionNotFoundError:
                raise
            except Exception as exc:
                logger.debug(
                    "PostgreSQL get_action unavailable (%s); checking InMemoryWeeklyStore.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
            return self._manifest_to_record(self._weekly_memory.staged_actions[action_id])

        raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

    # --------------------------------------------------------------------------
    # 1. Isolated Payload Edit (`STAGED` | `EDITED` -> `EDITED`)
    # --------------------------------------------------------------------------
    async def edit_action(
        self,
        action_id: uuid.UUID,
        *,
        new_payload_json: dict[str, Any],
        expected_version: int,
        editor_id: str = "support_operator",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """
        Re-validates word/bullet/link/compliance caps + Zero-PII on `new_payload_json`,
        recomputes `payload_sha256`, increments `version`, transitions strictly `action_id`
        to `EDITED`, and appends an immutable `EDITED` audit log row.
        """
        clean_editor = self._assert_clean_actor(editor_id, field_name="editor_id")
        if not isinstance(new_payload_json, dict) or not new_payload_json:
            raise ApprovalPayloadValidationError("Edited payload_json must be a non-empty JSON object.")

        assert_state_checkpoint_clean(
            new_payload_json,
            checkpoint_name="approval_guard.edit_payload",
            firewall=self._firewall,
        )

        now_utc = datetime.now(UTC)
        db_record, db_handled = await self._edit_in_db(
            action_id=action_id,
            new_payload_json=new_payload_json,
            expected_version=expected_version,
            editor_id=clean_editor,
            now_utc=now_utc,
            session=session,
        )
        if db_handled:
            assert db_record is not None
            self._mirror_record_to_memory(db_record)
            return db_record

        async with self._get_mem_lock(action_id):
            manifest = self._require_mem_manifest(action_id)
            self._assert_transition_allowed(manifest.status, "EDITED", action_id=action_id)
            if manifest.version != expected_version:
                raise ApprovalVersionConflictError(
                    f"Version conflict on action '{action_id}': expected {expected_version}, actual {manifest.version}."
                )

            normalized_payload = self.validate_and_normalize_payload(
                action_type=manifest.action_type,
                candidate_payload=new_payload_json,
                existing_payload=manifest.payload_json,
            )
            new_sha = compute_payload_sha256(normalized_payload)

            manifest.payload_json = normalized_payload
            manifest.payload_sha256 = new_sha
            manifest.approved_payload_sha256 = None
            manifest.approved_at = None
            manifest.status = "EDITED"
            manifest.version += 1

            self._append_mem_audit(
                action_id=action_id,
                event_type="EDITED",
                actor_id=clean_editor,
                payload_sha256=new_sha,
                external_ref=None,
                created_at=now_utc,
            )
            return self._manifest_to_record(manifest)

    # --------------------------------------------------------------------------
    # 2. Cryptographic Single-Action Approval (`STAGED` | `EDITED` | `FAILED` -> `APPROVED`)
    # --------------------------------------------------------------------------
    async def approve_action(
        self,
        action_id: uuid.UUID,
        *,
        expected_version: int,
        expected_payload_sha256: str,
        reviewer_id: str = "support_operator",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """
        Runs inside a `SERIALIZABLE` + `SELECT ... FOR UPDATE` transaction locking strictly `action_id`:
          - Blocks consumed-action replays (`REPLAY_BLOCKED`).
          - Verifies `expected_version == action.version`.
          - Verifies `compute_payload_sha256(payload_json) == action.payload_sha256 == expected_payload_sha256`
            (`TAMPER_BLOCKED` on mismatch).
          - Locks `approved_payload_sha256` and transitions ONLY `action_id` to `APPROVED`.
        """
        clean_reviewer = self._assert_clean_actor(reviewer_id, field_name="reviewer_id")
        expected_sha = str(expected_payload_sha256 or "").strip().lower()
        if len(expected_sha) != 64:
            raise ApprovalTamperBlockedError(
                "expected_payload_sha256 must be a valid 64-char hex SHA-256 digest."
            )

        now_utc = datetime.now(UTC)
        db_record, db_handled = await self._approve_in_db(
            action_id=action_id,
            expected_version=expected_version,
            expected_sha=expected_sha,
            reviewer_id=clean_reviewer,
            now_utc=now_utc,
            session=session,
        )
        if db_handled:
            assert db_record is not None
            self._mirror_record_to_memory(db_record)
            return db_record

        async with self._get_mem_lock(action_id):
            manifest = self._require_mem_manifest(action_id)
            live_sha = compute_payload_sha256(manifest.payload_json)

            if manifest.consumed_at is not None or manifest.status == "EXECUTED":
                self._append_mem_audit(
                    action_id=action_id,
                    event_type="REPLAY_BLOCKED",
                    actor_id=clean_reviewer,
                    payload_sha256=live_sha,
                    external_ref="approve_replay_attempt",
                    created_at=now_utc,
                )
                raise ApprovalReplayBlockedError(
                    f"Replay blocked: MCP action '{action_id}' was already consumed at {manifest.consumed_at}."
                )

            self._assert_transition_allowed(manifest.status, "APPROVED", action_id=action_id)

            if manifest.version != expected_version:
                raise ApprovalVersionConflictError(
                    f"Version conflict on action '{action_id}': expected {expected_version}, actual {manifest.version}."
                )

            if live_sha != manifest.payload_sha256 or live_sha != expected_sha:
                self._append_mem_audit(
                    action_id=action_id,
                    event_type="TAMPER_BLOCKED",
                    actor_id=clean_reviewer,
                    payload_sha256=live_sha,
                    external_ref="sha256_mismatch_on_approve",
                    created_at=now_utc,
                )
                raise ApprovalTamperBlockedError(
                    f"SHA-256 tamper detected on action '{action_id}': payload digest does not match expected digest."
                )

            assert_state_checkpoint_clean(
                manifest.payload_json,
                checkpoint_name="approval_guard.approve_payload",
                firewall=self._firewall,
            )

            manifest.status = "APPROVED"
            manifest.approved_payload_sha256 = live_sha
            manifest.approved_at = now_utc

            self._append_mem_audit(
                action_id=action_id,
                event_type="APPROVED",
                actor_id=clean_reviewer,
                payload_sha256=live_sha,
                external_ref=None,
                created_at=now_utc,
            )
            return self._manifest_to_record(manifest)

    # --------------------------------------------------------------------------
    # 3. Single-Action Rejection (`STAGED` | `EDITED` | `FAILED` -> `REJECTED`)
    # --------------------------------------------------------------------------
    async def reject_action(
        self,
        action_id: uuid.UUID,
        *,
        expected_version: int | None = None,
        reviewer_id: str = "support_operator",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """Rejects strictly `action_id` with zero side effects on sibling actions."""
        clean_reviewer = self._assert_clean_actor(reviewer_id, field_name="reviewer_id")
        now_utc = datetime.now(UTC)

        db_record, db_handled = await self._reject_in_db(
            action_id=action_id,
            expected_version=expected_version,
            reviewer_id=clean_reviewer,
            now_utc=now_utc,
            session=session,
        )
        if db_handled:
            assert db_record is not None
            self._mirror_record_to_memory(db_record)
            return db_record

        async with self._get_mem_lock(action_id):
            manifest = self._require_mem_manifest(action_id)
            live_sha = compute_payload_sha256(manifest.payload_json)

            if manifest.consumed_at is not None or manifest.status == "EXECUTED":
                self._append_mem_audit(
                    action_id=action_id,
                    event_type="REPLAY_BLOCKED",
                    actor_id=clean_reviewer,
                    payload_sha256=live_sha,
                    external_ref="reject_after_consumed",
                    created_at=now_utc,
                )
                raise ApprovalReplayBlockedError(
                    f"Cannot reject already-executed action '{action_id}'."
                )

            self._assert_transition_allowed(manifest.status, "REJECTED", action_id=action_id)
            if expected_version is not None and manifest.version != expected_version:
                raise ApprovalVersionConflictError(
                    f"Version conflict on action '{action_id}': expected {expected_version}, actual {manifest.version}."
                )

            manifest.status = "REJECTED"
            self._append_mem_audit(
                action_id=action_id,
                event_type="REJECTED",
                actor_id=clean_reviewer,
                payload_sha256=live_sha,
                external_ref=None,
                created_at=now_utc,
            )
            return self._manifest_to_record(manifest)

    # --------------------------------------------------------------------------
    # 4. Pre-Dispatch Verification Gate (`APPROVED` -> `EXECUTING` -> `EXECUTED` | `FAILED`)
    # --------------------------------------------------------------------------
    async def verify_and_acquire_for_dispatch(
        self,
        action_id: uuid.UUID,
        *,
        actor_id: str = "mcp_dispatcher",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """
        Mandatory pre-MCP dispatch cryptographic barrier (detailed-architecture.md Section 8.2.4):
          1. Verifies `consumed_at IS NULL` and `status != 'EXECUTED'` (else logs `REPLAY_BLOCKED`).
          2. Verifies `status == 'APPROVED'` (blocks `STAGED`, `EDITED`, `REJECTED`, `FAILED`, `EXECUTING`).
          3. Verifies `compute_payload_sha256(payload_json) == approved_payload_sha256 == payload_sha256`
             (if payload bytes were modified post-approval, logs `TAMPER_BLOCKED` and aborts!).
          4. Acquires execution lock by transitioning strictly `action_id` to `EXECUTING`.
        """
        clean_actor = self._assert_clean_actor(actor_id, field_name="actor_id")
        now_utc = datetime.now(UTC)

        db_record, db_handled = await self._acquire_dispatch_in_db(
            action_id=action_id,
            actor_id=clean_actor,
            now_utc=now_utc,
            session=session,
        )
        if db_handled:
            assert db_record is not None
            self._mirror_record_to_memory(db_record)
            return db_record

        async with self._get_mem_lock(action_id):
            manifest = self._require_mem_manifest(action_id)
            live_sha = compute_payload_sha256(manifest.payload_json)

            if manifest.consumed_at is not None or manifest.status == "EXECUTED":
                self._append_mem_audit(
                    action_id=action_id,
                    event_type="REPLAY_BLOCKED",
                    actor_id=clean_actor,
                    payload_sha256=live_sha,
                    external_ref="dispatch_replay_attempt",
                    created_at=now_utc,
                )
                raise ApprovalReplayBlockedError(
                    f"Replay blocked: MCP action '{action_id}' was already consumed at {manifest.consumed_at}."
                )

            if manifest.status != "APPROVED":
                raise InvalidApprovalStateTransitionError(
                    f"MCPExecutionGuard blocked dispatch for action '{action_id}': "
                    f"requires status='APPROVED', got '{manifest.status}'."
                )

            if (
                not manifest.approved_payload_sha256
                or live_sha != manifest.approved_payload_sha256
                or manifest.payload_sha256 != manifest.approved_payload_sha256
            ):
                self._append_mem_audit(
                    action_id=action_id,
                    event_type="TAMPER_BLOCKED",
                    actor_id=clean_actor,
                    payload_sha256=live_sha,
                    external_ref="post_approval_payload_tamper",
                    created_at=now_utc,
                )
                raise ApprovalTamperBlockedError(
                    f"Post-approval payload tampering blocked on action '{action_id}': "
                    "live payload SHA-256 does not match approved_payload_sha256."
                )

            assert_state_checkpoint_clean(
                manifest.payload_json,
                checkpoint_name="approval_guard.dispatch_payload",
                firewall=self._firewall,
            )

            manifest.status = "EXECUTING"
            self._append_mem_audit(
                action_id=action_id,
                event_type="EXECUTING",
                actor_id=clean_actor,
                payload_sha256=live_sha,
                external_ref=None,
                created_at=now_utc,
            )
            return self._manifest_to_record(manifest)

    async def finalize_dispatch_success(
        self,
        action_id: uuid.UUID,
        *,
        external_resource_id: str,
        actor_id: str = "mcp_dispatcher",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """Marks an `EXECUTING` action as `EXECUTED`, records `consumed_at` and `external_resource_id`."""
        clean_actor = self._assert_clean_actor(actor_id, field_name="actor_id")
        clean_ext_id = sanitize_mcp_error_message(external_resource_id, self._firewall).strip()
        if not clean_ext_id:
            raise ValueError("external_resource_id must be non-empty on successful MCP execution.")

        now_utc = datetime.now(UTC)
        db_record, db_handled = await self._finalize_success_in_db(
            action_id=action_id,
            external_resource_id=clean_ext_id,
            actor_id=clean_actor,
            now_utc=now_utc,
            session=session,
        )
        if db_handled:
            assert db_record is not None
            self._mirror_record_to_memory(db_record)
            return db_record

        async with self._get_mem_lock(action_id):
            manifest = self._require_mem_manifest(action_id)
            live_sha = compute_payload_sha256(manifest.payload_json)
            if manifest.consumed_at is not None or manifest.status == "EXECUTED":
                raise ApprovalReplayBlockedError(
                    f"Action '{action_id}' was already finalized as EXECUTED."
                )
            self._assert_transition_allowed(manifest.status, "EXECUTED", action_id=action_id)
            if live_sha != manifest.approved_payload_sha256:
                self._append_mem_audit(
                    action_id=action_id,
                    event_type="TAMPER_BLOCKED",
                    actor_id=clean_actor,
                    payload_sha256=live_sha,
                    external_ref="finalize_sha256_mismatch",
                    created_at=now_utc,
                )
                raise ApprovalTamperBlockedError(
                    f"Payload tamper detected while finalizing action '{action_id}'."
                )

            manifest.status = "EXECUTED"
            manifest.external_resource_id = clean_ext_id
            manifest.consumed_at = now_utc
            self._append_mem_audit(
                action_id=action_id,
                event_type="EXECUTED",
                actor_id=clean_actor,
                payload_sha256=live_sha,
                external_ref=clean_ext_id,
                created_at=now_utc,
            )
            return self._manifest_to_record(manifest)

    async def finalize_dispatch_failure(
        self,
        action_id: uuid.UUID,
        *,
        error_message: str,
        actor_id: str = "mcp_dispatcher",
        session: AsyncSession | None = None,
    ) -> ApprovalRecord:
        """
        Transitions an `EXECUTING` action to `FAILED` (keeping `consumed_at = None` so a human
        operator can inspect the sanitized error and explicitly retry).
        """
        clean_actor = self._assert_clean_actor(actor_id, field_name="actor_id")
        sanitized_err = sanitize_mcp_error_message(error_message, self._firewall)
        now_utc = datetime.now(UTC)

        db_record, db_handled = await self._finalize_failure_in_db(
            action_id=action_id,
            sanitized_error=sanitized_err,
            actor_id=clean_actor,
            now_utc=now_utc,
            session=session,
        )
        if db_handled:
            assert db_record is not None
            self._mirror_record_to_memory(db_record)
            return db_record

        async with self._get_mem_lock(action_id):
            manifest = self._require_mem_manifest(action_id)
            live_sha = compute_payload_sha256(manifest.payload_json)
            self._assert_transition_allowed(manifest.status, "FAILED", action_id=action_id)

            manifest.status = "FAILED"
            self._append_mem_audit(
                action_id=action_id,
                event_type="FAILED",
                actor_id=clean_actor,
                payload_sha256=live_sha,
                external_ref=sanitized_err,
                created_at=now_utc,
            )
            return self._manifest_to_record(manifest)

    # --------------------------------------------------------------------------
    # Deterministic Payload Cap, Allowlist & Compliance Validator
    # --------------------------------------------------------------------------
    def validate_and_normalize_payload(
        self,
        *,
        action_type: str,
        candidate_payload: dict[str, Any],
        existing_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Enforces action-specific brevity caps, destination allowlists, official source URL checks,
        and SEBI/AMFI advice/comparison compliance on human-edited MCP payloads.
        """
        merged: dict[str, Any] = {**existing_payload, **candidate_payload}

        if action_type == "APPEND_PULSE_GDOC":
            allowed_doc_ids = {
                str(existing_payload.get("document_id") or "").strip(),
                (self._settings.growth_pulse_doc_id or "growth-weekly-pulse-doc").strip(),
            } - {""}
            doc_id = str(merged.get("document_id") or "").strip()
            if doc_id not in allowed_doc_ids:
                raise ApprovalPayloadValidationError(
                    f"Unauthorized Google Doc destination '{doc_id}' for APPEND_PULSE_GDOC."
                )
            content_md = str(merged.get("content_markdown") or "").strip()
            if not content_md:
                raise ApprovalPayloadValidationError("APPEND_PULSE_GDOC content_markdown cannot be empty.")
            wc = _count_words(content_md)
            if wc > self._settings.max_weekly_pulse_words:
                raise ApprovalPayloadValidationError(
                    f"Weekly Pulse exceeds hard cap: {wc} words > {self._settings.max_weekly_pulse_words} max."
                )
            self._assert_sebi_compliance(content_md)
            merged["content_markdown"] = content_md
            merged["word_count"] = wc
            return merged

        if action_type == "DRAFT_PULSE_GMAIL":
            allowed_recipients = {
                str(existing_payload.get("to") or "").strip().lower(),
                (self._settings.growth_team_gmail_recipient or "growth-team@example.com").strip().lower(),
            } - {""}
            to_addr = str(merged.get("to") or "").strip()
            if to_addr.lower() not in allowed_recipients:
                raise ApprovalPayloadValidationError(
                    f"Unauthorized Gmail draft recipient '{to_addr}'; restricted to configured Growth Team address."
                )
            subject = str(merged.get("subject") or "").strip()
            body_md = str(merged.get("body_markdown") or "").strip()
            if not subject or not body_md:
                raise ApprovalPayloadValidationError(
                    "DRAFT_PULSE_GMAIL requires non-empty 'subject' and 'body_markdown'."
                )
            if merged.get("delivery_mode", "DRAFT_ONLY") != "DRAFT_ONLY":
                raise ApprovalPayloadValidationError(
                    "DRAFT_PULSE_GMAIL delivery_mode must remain 'DRAFT_ONLY' (sending is disallowed)."
                )
            pulse_part = body_md.split("\n\n---\n\n", 1)[0].strip()
            pulse_wc = _count_words(pulse_part)
            if pulse_wc > self._settings.max_weekly_pulse_words:
                raise ApprovalPayloadValidationError(
                    f"Gmail pulse section exceeds hard cap: {pulse_wc} words > {self._settings.max_weekly_pulse_words} max."
                )
            self._assert_sebi_compliance(body_md)
            merged["to"] = to_addr
            merged["subject"] = subject
            merged["body_markdown"] = body_md
            merged["delivery_mode"] = "DRAFT_ONLY"
            return merged

        if action_type in ("APPEND_EXPLAINER_GDOC", "PUBLISH_CANONICAL_EXPLAINER"):
            if action_type == "APPEND_EXPLAINER_GDOC":
                allowed_doc_ids = {
                    str(existing_payload.get("document_id") or "").strip(),
                    (self._settings.canonical_explainers_doc_id or "support-canonical-explainers-doc").strip(),
                } - {""}
                doc_id = str(merged.get("document_id") or "").strip()
                if doc_id not in allowed_doc_ids:
                    raise ApprovalPayloadValidationError(
                        f"Unauthorized Google Doc destination '{doc_id}' for APPEND_EXPLAINER_GDOC."
                    )

            if str(merged.get("explainer_id") or "") != str(existing_payload.get("explainer_id") or ""):
                raise ApprovalPayloadValidationError("explainer_id cannot be reassigned during payload edit.")

            topic_title = str(merged.get("topic_title") or "").strip()
            if not topic_title:
                raise ApprovalPayloadValidationError("Explainer topic_title cannot be empty.")

            raw_bullets = merged.get("bullets")
            if not isinstance(raw_bullets, list):
                raise ApprovalPayloadValidationError("Explainer 'bullets' must be a list of strings.")
            bullets = [str(b).strip() for b in raw_bullets if str(b).strip()]
            if not (1 <= len(bullets) <= self._settings.max_explainer_bullets):
                raise ApprovalPayloadValidationError(
                    f"Canonical Explainer requires 1..{self._settings.max_explainer_bullets} bullets; got {len(bullets)}."
                )

            raw_links = merged.get("source_links")
            if not isinstance(raw_links, list) or len(raw_links) != 2:
                raise ApprovalPayloadValidationError(
                    "Canonical Explainer requires exact 2 distinct official source_links."
                )
            normalized_links: list[dict[str, Any]] = []
            seen_urls: set[str] = set()
            for idx, lnk in enumerate(raw_links):
                if not isinstance(lnk, dict) or not lnk.get("url"):
                    raise ApprovalPayloadValidationError(f"source_links[{idx}] missing 'url'.")
                try:
                    checked = self._validator.validate_citation_url(str(lnk["url"]))
                except UntrustedSourceError as exc:
                    raise ApprovalPayloadValidationError(str(exc)) from exc
                if checked.normalized_url in seen_urls:
                    raise ApprovalPayloadValidationError(
                        "Canonical Explainer requires 2 distinct official source URLs."
                    )
                seen_urls.add(checked.normalized_url)
                normalized_links.append({**lnk, "url": checked.normalized_url})

            joined_text = f"{topic_title}\n" + "\n".join(bullets)
            self._assert_sebi_compliance(joined_text)

            merged["topic_title"] = topic_title
            merged["bullets"] = bullets
            merged["source_links"] = normalized_links
            if action_type == "APPEND_EXPLAINER_GDOC":
                if "content_markdown" not in candidate_payload:
                    merged["content_markdown"] = _render_explainer_md(
                        topic_title=topic_title,
                        topic_key=merged.get("topic_key"),
                        bullets=bullets,
                        source_links=normalized_links,
                    )
                else:
                    custom_md = str(candidate_payload["content_markdown"]).strip()
                    if not custom_md:
                        raise ApprovalPayloadValidationError("content_markdown cannot be empty.")
                    self._assert_sebi_compliance(custom_md)
                    merged["content_markdown"] = custom_md
            else:
                merged["target_status"] = "ACTIVE"
            return merged

        raise ApprovalPayloadValidationError(f"Unsupported MCP action_type '{action_type}'.")

    @staticmethod
    def _assert_sebi_compliance(text_content: str) -> None:
        from app.loops.response_loop.reviewer import (
            _ADVICE_LEAKAGE_PATTERNS,
            _COMPARISON_OR_MATH_LEAKAGE_PATTERNS,
        )

        for pat in _ADVICE_LEAKAGE_PATTERNS:
            if pat.search(text_content):
                raise ApprovalPayloadValidationError(
                    "SEBI/AMFI compliance guard blocked prescriptive investment advice in edited payload."
                )
        for pat in _COMPARISON_OR_MATH_LEAKAGE_PATTERNS:
            if pat.search(text_content):
                raise ApprovalPayloadValidationError(
                    "SEBI/AMFI compliance guard blocked comparative ranking or return projection in edited payload."
                )

    # --------------------------------------------------------------------------
    # PostgreSQL SERIALIZABLE + SELECT ... FOR UPDATE Implementations
    # --------------------------------------------------------------------------
    async def _begin_serializable_locked_lookup(
        self,
        active_session: AsyncSession,
        action_id: uuid.UUID,
        *,
        owns_session: bool,
    ) -> PendingMCPAction | None:
        if owns_session:
            await active_session.execute(
                text("SET LOCAL TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            )
        stmt = (
            select(PendingMCPAction)
            .options(selectinload(PendingMCPAction.audit_logs))
            .where(PendingMCPAction.id == action_id)
            .with_for_update()
        )
        return (await active_session.execute(stmt)).scalar_one_or_none()

    async def _edit_in_db(
        self,
        *,
        action_id: uuid.UUID,
        new_payload_json: dict[str, Any],
        expected_version: int,
        editor_id: str,
        now_utc: datetime,
        session: AsyncSession | None,
    ) -> tuple[ApprovalRecord | None, bool]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is None:
            return None, False

        try:
            row = await self._begin_serializable_locked_lookup(
                active_session,
                action_id,
                owns_session=owns_session,
            )
            if row is None:
                if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
                    return None, False
                raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

            self._assert_transition_allowed(row.status, "EDITED", action_id=action_id)
            if int(row.version) != expected_version:
                raise ApprovalVersionConflictError(
                    f"Version conflict on action '{action_id}': expected {expected_version}, actual {row.version}."
                )

            normalized_payload = self.validate_and_normalize_payload(
                action_type=row.action_type,
                candidate_payload=new_payload_json,
                existing_payload=dict(row.payload_json),
            )
            new_sha = compute_payload_sha256(normalized_payload)

            row.payload_json = normalized_payload
            row.payload_sha256 = new_sha
            row.approved_payload_sha256 = None
            row.approved_at = None
            row.status = "EDITED"
            row.version = int(row.version) + 1
            assert_orm_instance_clean(row, firewall=self._firewall)

            audit = ApprovalAuditLog(
                id=uuid.uuid4(),
                action_id=row.id,
                event_type="EDITED",
                actor_id=editor_id,
                payload_sha256=new_sha,
                external_ref=None,
                created_at=now_utc,
            )
            assert_orm_instance_clean(audit, firewall=self._firewall)
            active_session.add(audit)
            row.audit_logs.append(audit)

            await self._commit_or_flush(active_session, owns_session)
            return self._orm_to_record(row), True
        except (
            ApprovalActionNotFoundError,
            ApprovalError,
            ApprovalPayloadValidationError,
            PIILeakageException,
        ):
            if owns_session:
                await active_session.rollback()
            raise
        except Exception as exc:
            if owns_session:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
            logger.debug("PostgreSQL edit_action unavailable (%s); falling back to memory.", exc.__class__.__name__)
            return None, False
        finally:
            if owns_session:
                await active_session.close()

    async def _approve_in_db(
        self,
        *,
        action_id: uuid.UUID,
        expected_version: int,
        expected_sha: str,
        reviewer_id: str,
        now_utc: datetime,
        session: AsyncSession | None,
    ) -> tuple[ApprovalRecord | None, bool]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is None:
            return None, False

        try:
            row = await self._begin_serializable_locked_lookup(
                active_session,
                action_id,
                owns_session=owns_session,
            )
            if row is None:
                if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
                    return None, False
                raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

            live_sha = compute_payload_sha256(dict(row.payload_json))

            if row.consumed_at is not None or row.status == "EXECUTED":
                await self._record_db_security_audit(
                    active_session=active_session,
                    owns_session=owns_session,
                    row=row,
                    event_type="REPLAY_BLOCKED",
                    actor_id=reviewer_id,
                    payload_sha256=live_sha,
                    external_ref="approve_replay_attempt",
                    now_utc=now_utc,
                )
                raise ApprovalReplayBlockedError(
                    f"Replay blocked: MCP action '{action_id}' was already consumed at {row.consumed_at}."
                )

            self._assert_transition_allowed(row.status, "APPROVED", action_id=action_id)

            if int(row.version) != expected_version:
                raise ApprovalVersionConflictError(
                    f"Version conflict on action '{action_id}': expected {expected_version}, actual {row.version}."
                )

            if live_sha != row.payload_sha256 or live_sha != expected_sha:
                await self._record_db_security_audit(
                    active_session=active_session,
                    owns_session=owns_session,
                    row=row,
                    event_type="TAMPER_BLOCKED",
                    actor_id=reviewer_id,
                    payload_sha256=live_sha,
                    external_ref="sha256_mismatch_on_approve",
                    now_utc=now_utc,
                )
                raise ApprovalTamperBlockedError(
                    f"SHA-256 tamper detected on action '{action_id}': payload digest mismatch."
                )

            row.status = "APPROVED"
            row.approved_payload_sha256 = live_sha
            row.approved_at = now_utc
            assert_orm_instance_clean(row, firewall=self._firewall)

            audit = ApprovalAuditLog(
                id=uuid.uuid4(),
                action_id=row.id,
                event_type="APPROVED",
                actor_id=reviewer_id,
                payload_sha256=live_sha,
                external_ref=None,
                created_at=now_utc,
            )
            assert_orm_instance_clean(audit, firewall=self._firewall)
            active_session.add(audit)
            row.audit_logs.append(audit)

            await self._commit_or_flush(active_session, owns_session)
            return self._orm_to_record(row), True
        except (ApprovalReplayBlockedError, ApprovalTamperBlockedError):
            # Audit entry was already committed/flushed by _record_db_security_audit
            raise
        except (
            ApprovalActionNotFoundError,
            ApprovalError,
            PIILeakageException,
        ):
            if owns_session:
                await active_session.rollback()
            raise
        except Exception as exc:
            if owns_session:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
            logger.debug("PostgreSQL approve_action unavailable (%s); falling back to memory.", exc.__class__.__name__)
            return None, False
        finally:
            if owns_session:
                await active_session.close()

    async def _reject_in_db(
        self,
        *,
        action_id: uuid.UUID,
        expected_version: int | None,
        reviewer_id: str,
        now_utc: datetime,
        session: AsyncSession | None,
    ) -> tuple[ApprovalRecord | None, bool]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is None:
            return None, False

        try:
            row = await self._begin_serializable_locked_lookup(
                active_session,
                action_id,
                owns_session=owns_session,
            )
            if row is None:
                if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
                    return None, False
                raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

            live_sha = compute_payload_sha256(dict(row.payload_json))
            if row.consumed_at is not None or row.status == "EXECUTED":
                await self._record_db_security_audit(
                    active_session=active_session,
                    owns_session=owns_session,
                    row=row,
                    event_type="REPLAY_BLOCKED",
                    actor_id=reviewer_id,
                    payload_sha256=live_sha,
                    external_ref="reject_after_consumed",
                    now_utc=now_utc,
                )
                raise ApprovalReplayBlockedError(
                    f"Cannot reject already-executed action '{action_id}'."
                )

            self._assert_transition_allowed(row.status, "REJECTED", action_id=action_id)
            if expected_version is not None and int(row.version) != expected_version:
                raise ApprovalVersionConflictError(
                    f"Version conflict on action '{action_id}': expected {expected_version}, actual {row.version}."
                )

            row.status = "REJECTED"
            assert_orm_instance_clean(row, firewall=self._firewall)

            audit = ApprovalAuditLog(
                id=uuid.uuid4(),
                action_id=row.id,
                event_type="REJECTED",
                actor_id=reviewer_id,
                payload_sha256=live_sha,
                external_ref=None,
                created_at=now_utc,
            )
            assert_orm_instance_clean(audit, firewall=self._firewall)
            active_session.add(audit)
            row.audit_logs.append(audit)

            await self._commit_or_flush(active_session, owns_session)
            return self._orm_to_record(row), True
        except ApprovalReplayBlockedError:
            raise
        except (ApprovalActionNotFoundError, ApprovalError, PIILeakageException):
            if owns_session:
                await active_session.rollback()
            raise
        except Exception as exc:
            if owns_session:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
            logger.debug("PostgreSQL reject_action unavailable (%s); falling back to memory.", exc.__class__.__name__)
            return None, False
        finally:
            if owns_session:
                await active_session.close()

    async def _acquire_dispatch_in_db(
        self,
        *,
        action_id: uuid.UUID,
        actor_id: str,
        now_utc: datetime,
        session: AsyncSession | None,
    ) -> tuple[ApprovalRecord | None, bool]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is None:
            return None, False

        try:
            row = await self._begin_serializable_locked_lookup(
                active_session,
                action_id,
                owns_session=owns_session,
            )
            if row is None:
                if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
                    return None, False
                raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

            live_sha = compute_payload_sha256(dict(row.payload_json))

            if row.consumed_at is not None or row.status == "EXECUTED":
                await self._record_db_security_audit(
                    active_session=active_session,
                    owns_session=owns_session,
                    row=row,
                    event_type="REPLAY_BLOCKED",
                    actor_id=actor_id,
                    payload_sha256=live_sha,
                    external_ref="dispatch_replay_attempt",
                    now_utc=now_utc,
                )
                raise ApprovalReplayBlockedError(
                    f"Replay blocked: MCP action '{action_id}' was already consumed at {row.consumed_at}."
                )

            if row.status != "APPROVED":
                raise InvalidApprovalStateTransitionError(
                    f"MCPExecutionGuard blocked dispatch for action '{action_id}': "
                    f"requires status='APPROVED', got '{row.status}'."
                )

            if (
                not row.approved_payload_sha256
                or live_sha != row.approved_payload_sha256
                or row.payload_sha256 != row.approved_payload_sha256
            ):
                await self._record_db_security_audit(
                    active_session=active_session,
                    owns_session=owns_session,
                    row=row,
                    event_type="TAMPER_BLOCKED",
                    actor_id=actor_id,
                    payload_sha256=live_sha,
                    external_ref="post_approval_payload_tamper",
                    now_utc=now_utc,
                )
                raise ApprovalTamperBlockedError(
                    f"Post-approval payload tampering blocked on action '{action_id}': "
                    "live payload SHA-256 does not match approved_payload_sha256."
                )

            row.status = "EXECUTING"
            assert_orm_instance_clean(row, firewall=self._firewall)

            audit = ApprovalAuditLog(
                id=uuid.uuid4(),
                action_id=row.id,
                event_type="EXECUTING",
                actor_id=actor_id,
                payload_sha256=live_sha,
                external_ref=None,
                created_at=now_utc,
            )
            assert_orm_instance_clean(audit, firewall=self._firewall)
            active_session.add(audit)
            row.audit_logs.append(audit)

            await self._commit_or_flush(active_session, owns_session)
            return self._orm_to_record(row), True
        except (ApprovalReplayBlockedError, ApprovalTamperBlockedError):
            raise
        except (ApprovalActionNotFoundError, ApprovalError, PIILeakageException):
            if owns_session:
                await active_session.rollback()
            raise
        except Exception as exc:
            if owns_session:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
            logger.debug("PostgreSQL acquire_dispatch unavailable (%s); falling back to memory.", exc.__class__.__name__)
            return None, False
        finally:
            if owns_session:
                await active_session.close()

    async def _finalize_success_in_db(
        self,
        *,
        action_id: uuid.UUID,
        external_resource_id: str,
        actor_id: str,
        now_utc: datetime,
        session: AsyncSession | None,
    ) -> tuple[ApprovalRecord | None, bool]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is None:
            return None, False

        try:
            row = await self._begin_serializable_locked_lookup(
                active_session,
                action_id,
                owns_session=owns_session,
            )
            if row is None:
                if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
                    return None, False
                raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

            live_sha = compute_payload_sha256(dict(row.payload_json))
            if row.consumed_at is not None or row.status == "EXECUTED":
                raise ApprovalReplayBlockedError(
                    f"Action '{action_id}' was already finalized as EXECUTED."
                )
            self._assert_transition_allowed(row.status, "EXECUTED", action_id=action_id)
            if live_sha != row.approved_payload_sha256:
                await self._record_db_security_audit(
                    active_session=active_session,
                    owns_session=owns_session,
                    row=row,
                    event_type="TAMPER_BLOCKED",
                    actor_id=actor_id,
                    payload_sha256=live_sha,
                    external_ref="finalize_sha256_mismatch",
                    now_utc=now_utc,
                )
                raise ApprovalTamperBlockedError(
                    f"Payload tamper detected while finalizing action '{action_id}'."
                )

            row.status = "EXECUTED"
            row.external_resource_id = external_resource_id
            row.consumed_at = now_utc
            assert_orm_instance_clean(row, firewall=self._firewall)

            audit = ApprovalAuditLog(
                id=uuid.uuid4(),
                action_id=row.id,
                event_type="EXECUTED",
                actor_id=actor_id,
                payload_sha256=live_sha,
                external_ref=external_resource_id,
                created_at=now_utc,
            )
            assert_orm_instance_clean(audit, firewall=self._firewall)
            active_session.add(audit)
            row.audit_logs.append(audit)

            await self._commit_or_flush(active_session, owns_session)
            return self._orm_to_record(row), True
        except ApprovalTamperBlockedError:
            raise
        except (ApprovalActionNotFoundError, ApprovalError, PIILeakageException):
            if owns_session:
                await active_session.rollback()
            raise
        except Exception as exc:
            if owns_session:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
            logger.debug("PostgreSQL finalize_success unavailable (%s); falling back to memory.", exc.__class__.__name__)
            return None, False
        finally:
            if owns_session:
                await active_session.close()

    async def _finalize_failure_in_db(
        self,
        *,
        action_id: uuid.UUID,
        sanitized_error: str,
        actor_id: str,
        now_utc: datetime,
        session: AsyncSession | None,
    ) -> tuple[ApprovalRecord | None, bool]:
        active_session, owns_session = self._acquire_db_session(session)
        if active_session is None:
            return None, False

        try:
            row = await self._begin_serializable_locked_lookup(
                active_session,
                action_id,
                owns_session=owns_session,
            )
            if row is None:
                if self._weekly_memory is not None and action_id in self._weekly_memory.staged_actions:
                    return None, False
                raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")

            live_sha = compute_payload_sha256(dict(row.payload_json))
            self._assert_transition_allowed(row.status, "FAILED", action_id=action_id)

            row.status = "FAILED"
            assert_orm_instance_clean(row, firewall=self._firewall)

            audit = ApprovalAuditLog(
                id=uuid.uuid4(),
                action_id=row.id,
                event_type="FAILED",
                actor_id=actor_id,
                payload_sha256=live_sha,
                external_ref=sanitized_error,
                created_at=now_utc,
            )
            assert_orm_instance_clean(audit, firewall=self._firewall)
            active_session.add(audit)
            row.audit_logs.append(audit)

            await self._commit_or_flush(active_session, owns_session)
            return self._orm_to_record(row), True
        except (ApprovalActionNotFoundError, ApprovalError, PIILeakageException):
            if owns_session:
                await active_session.rollback()
            raise
        except Exception as exc:
            if owns_session:
                try:
                    await active_session.rollback()
                except Exception:
                    pass
            logger.debug("PostgreSQL finalize_failure unavailable (%s); falling back to memory.", exc.__class__.__name__)
            return None, False
        finally:
            if owns_session:
                await active_session.close()

    async def _record_db_security_audit(
        self,
        *,
        active_session: AsyncSession,
        owns_session: bool,
        row: PendingMCPAction,
        event_type: str,
        actor_id: str,
        payload_sha256: str,
        external_ref: str,
        now_utc: datetime,
    ) -> None:
        audit = ApprovalAuditLog(
            id=uuid.uuid4(),
            action_id=row.id,
            event_type=event_type,
            actor_id=actor_id,
            payload_sha256=payload_sha256,
            external_ref=external_ref,
            created_at=now_utc,
        )
        assert_orm_instance_clean(audit, firewall=self._firewall)
        active_session.add(audit)
        row.audit_logs.append(audit)
        await self._commit_or_flush(active_session, owns_session)
        self._append_mem_audit(
            action_id=row.id,
            event_type=event_type,
            actor_id=actor_id,
            payload_sha256=payload_sha256,
            external_ref=external_ref,
            created_at=now_utc,
        )

    # --------------------------------------------------------------------------
    # Internal Helpers
    # --------------------------------------------------------------------------
    @staticmethod
    def _assert_transition_allowed(
        current_status: str,
        target_status: str,
        *,
        action_id: uuid.UUID,
    ) -> None:
        allowed = ALLOWED_STATE_TRANSITIONS.get(current_status, frozenset())
        if target_status not in allowed:
            raise InvalidApprovalStateTransitionError(
                f"Invalid state transition on action '{action_id}': '{current_status}' -> '{target_status}' "
                f"(allowed from '{current_status}': {sorted(allowed)})."
            )

    def _assert_clean_actor(self, actor_id: str, *, field_name: str) -> str:
        cleaned = str(actor_id or "").strip()
        if not cleaned:
            raise ApprovalPayloadValidationError(f"{field_name} must not be empty.")
        scan = self._firewall.reject_or_pass(cleaned)
        if scan.contains_pii:
            raise PIILeakageException(
                boundary="approval_guard",
                field_name=field_name,
                categories=scan.detected_categories,
            )
        return cleaned

    def _require_mem_manifest(self, action_id: uuid.UUID) -> StagedMCPActionManifest:
        if self._weekly_memory is None or action_id not in self._weekly_memory.staged_actions:
            raise ApprovalActionNotFoundError(f"Pending MCP action '{action_id}' not found.")
        return self._weekly_memory.staged_actions[action_id]

    def _append_mem_audit(
        self,
        *,
        action_id: uuid.UUID,
        event_type: str,
        actor_id: str,
        payload_sha256: str,
        external_ref: str | None,
        created_at: datetime,
    ) -> None:
        if self._weekly_memory is None:
            return
        self._weekly_memory.audit_logs.append(
            {
                "audit_id": str(uuid.uuid4()),
                "action_id": str(action_id),
                "event_type": event_type,
                "actor_id": actor_id,
                "payload_sha256": payload_sha256,
                "external_ref": external_ref,
                "created_at": created_at.isoformat(),
            }
        )

    def _mirror_record_to_memory(self, record: ApprovalRecord) -> None:
        if self._weekly_memory is None:
            return
        manifest = self._weekly_memory.staged_actions.get(record.action_id)
        if manifest is not None:
            manifest.payload_json = dict(record.payload_json)
            manifest.payload_sha256 = record.payload_sha256
            manifest.approved_payload_sha256 = record.approved_payload_sha256
            manifest.status = record.status
            manifest.version = record.version
            manifest.external_resource_id = record.external_resource_id
            manifest.approved_at = record.approved_at
            manifest.consumed_at = record.consumed_at
        if record.audit_trail:
            latest = record.audit_trail[-1]
            existing_ids = {str(e.get("audit_id")) for e in self._weekly_memory.audit_logs}
            if latest.audit_id not in existing_ids:
                self._weekly_memory.audit_logs.append(latest.to_dict())

    @staticmethod
    def _orm_to_record(row: PendingMCPAction) -> ApprovalRecord:
        sorted_logs = sorted(row.audit_logs, key=lambda l: l.created_at)
        trail = [
            ApprovalAuditEntry(
                audit_id=str(l.id),
                action_id=str(l.action_id),
                event_type=l.event_type,
                actor_id=l.actor_id,
                payload_sha256=l.payload_sha256,
                external_ref=l.external_ref,
                created_at=l.created_at.isoformat(),
            )
            for l in sorted_logs
        ]
        return ApprovalRecord(
            action_id=row.id,
            weekly_run_id=row.weekly_run_id,
            action_type=row.action_type,
            target_destination=row.target_destination,
            payload_json=dict(row.payload_json),
            payload_sha256=row.payload_sha256,
            approved_payload_sha256=row.approved_payload_sha256,
            status=row.status,
            version=int(row.version),
            external_resource_id=row.external_resource_id,
            created_at=row.created_at,
            approved_at=row.approved_at,
            consumed_at=row.consumed_at,
            audit_trail=trail,
        )

    def _manifest_to_record(self, manifest: StagedMCPActionManifest) -> ApprovalRecord:
        trail: list[ApprovalAuditEntry] = []
        if self._weekly_memory is not None:
            act_str = str(manifest.action_id)
            matching = [
                e for e in self._weekly_memory.audit_logs if str(e.get("action_id")) == act_str
            ]
            matching.sort(key=lambda e: str(e.get("created_at") or ""))
            for e in matching:
                trail.append(
                    ApprovalAuditEntry(
                        audit_id=str(e.get("audit_id") or uuid.uuid4()),
                        action_id=act_str,
                        event_type=str(e["event_type"]),
                        actor_id=str(e["actor_id"]),
                        payload_sha256=str(e["payload_sha256"]),
                        external_ref=e.get("external_ref"),
                        created_at=str(e["created_at"]),
                    )
                )
        return ApprovalRecord(
            action_id=manifest.action_id,
            weekly_run_id=manifest.weekly_run_id,
            action_type=manifest.action_type,
            target_destination=manifest.target_destination,
            payload_json=dict(manifest.payload_json),
            payload_sha256=manifest.payload_sha256,
            approved_payload_sha256=manifest.approved_payload_sha256,
            status=manifest.status,
            version=int(manifest.version),
            external_resource_id=manifest.external_resource_id,
            created_at=manifest.created_at,
            approved_at=manifest.approved_at,
            consumed_at=manifest.consumed_at,
            audit_trail=trail,
        )

    @staticmethod
    async def _commit_or_flush(active_session: AsyncSession, owns_session: bool) -> None:
        if owns_session:
            await active_session.commit()
        else:
            await active_session.flush()

    def _acquire_db_session(
        self,
        explicit_session: AsyncSession | None,
    ) -> tuple[AsyncSession | None, bool]:
        if explicit_session is not None:
            return explicit_session, False
        sf = self._session_factory
        if sf is None:
            return None, False
        try:
            # Accept either an `async_sessionmaker` or a provider callable returning one
            # (e.g. `get_async_session_factory`), mirroring the other loop services.
            produced = sf()
            if isinstance(produced, async_sessionmaker):
                produced = produced()
            return produced, True
        except Exception:
            return None, False
