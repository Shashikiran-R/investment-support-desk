from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
import hashlib
import json
import logging
import time
from typing import Any, TypedDict
import uuid

from app.loops.base import (
    CompiledStateGraph,
    DomainEvent,
    EvalSuiteSpec,
    SharedServices,
    TopicSpikeEvent,
)
from app.loops.cross_loop import CrossLoopBridge, FAQSpikeSignal
from app.loops.response_loop.graph import END, AsyncStateGraph
from app.loops.weekly_loop.clustering import (
    ClusteredTheme,
    RecurringConfusionSignal,
    ThemeClusteringEngine,
)
from app.loops.weekly_loop.explainer_generator import (
    CanonicalExplainerDraftResult,
    ExplainerGeneratorAgent,
)
from app.loops.weekly_loop.ingestion import ScrubbedPlayStoreReview
from app.loops.weekly_loop.pulse_generator import (
    PulseGeneratorAgent,
    WeeklyPulseResult,
)

logger = logging.getLogger("isd.loops.weekly.graph")

STAGED_ACTION_TYPES: tuple[str, ...] = (
    "APPEND_PULSE_GDOC",
    "DRAFT_PULSE_GMAIL",
    "APPEND_EXPLAINER_GDOC",
    "PUBLISH_CANONICAL_EXPLAINER",
)


def compute_payload_sha256(payload_json: dict[str, Any]) -> str:
    """
    Computes deterministic canonical JSON SHA-256 hex digest for atomic HITL Approval Gate
    integrity verification (`pending_mcp_actions.payload_sha256`).
    """
    canonical_bytes = json.dumps(
        payload_json,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


def render_explainer_markdown(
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


@dataclass(slots=True)
class StagedMCPActionManifest:
    """In-memory representation of a single atomic `STAGED` row in `pending_mcp_actions`."""

    action_id: uuid.UUID
    weekly_run_id: uuid.UUID
    action_type: str
    target_destination: str
    payload_json: dict[str, Any]
    payload_sha256: str
    status: str = "STAGED"
    version: int = 1
    approved_payload_sha256: str | None = None
    external_resource_id: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    approved_at: datetime | None = None
    consumed_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": str(self.action_id),
            "weekly_run_id": str(self.weekly_run_id),
            "action_type": self.action_type,
            "target_destination": self.target_destination,
            "payload_json": dict(self.payload_json),
            "payload_sha256": self.payload_sha256,
            "approved_payload_sha256": self.approved_payload_sha256,
            "status": self.status,
            "version": self.version,
            "external_resource_id": self.external_resource_id,
            "created_at": self.created_at.isoformat(),
            "approved_at": self.approved_at.isoformat() if self.approved_at else None,
            "consumed_at": self.consumed_at.isoformat() if self.consumed_at else None,
        }


class WeeklyLoopState(TypedDict, total=False):
    """JSON-serializable state dictionary passed through the autonomous Weekly Loop state machine."""

    weekly_run_id: str
    week_start: str
    week_end: str
    trigger_type: str
    reviews_in_window: list[dict[str, Any]]
    total_reviews: int

    # Intermediate & terminal artifacts (100% JSON-serializable & Zero-PII)
    themes: list[dict[str, Any]]
    top_themes: list[dict[str, Any]]
    top_confusion: dict[str, Any]
    surfaced_faq_spikes: list[dict[str, Any]]
    emerging_faq_spikes: list[dict[str, Any]]
    pulse: dict[str, Any]
    staged_explainer: dict[str, Any]
    staged_actions: list[dict[str, Any]]
    status: str
    telemetry: dict[str, Any]


def build_weekly_loop_graph(
    deps: SharedServices,
    *,
    clustering_engine: ThemeClusteringEngine | None = None,
    pulse_generator: PulseGeneratorAgent | None = None,
    explainer_generator: ExplainerGeneratorAgent | None = None,
    cross_loop_bridge: CrossLoopBridge | None = None,
) -> CompiledStateGraph:
    """
    Compiles the Autonomous Weekly Loop StateGraph (`detailed-architecture.md` Section 6):
      `validate_window` -> `cluster_themes` -> `pull_cross_loop_signals`
                        -> `synthesize_pulse` -> `synthesize_explainer`
                        -> `stage_atomic_actions` -> `END` (`status = AWAITING_APPROVAL`)
    """
    # Allow configured internal team email destination in checkpoint firewall without allowing arbitrary user emails
    if deps.settings.growth_team_gmail_recipient:
        deps.pii_firewall._allowed_emails.add(
            deps.settings.growth_team_gmail_recipient.strip().lower()
        )

    clusterer = clustering_engine or ThemeClusteringEngine(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
    )
    pulse_gen = pulse_generator or PulseGeneratorAgent(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
    )
    explainer_gen = explainer_generator or ExplainerGeneratorAgent(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
        url_validator=deps.url_validator,
        session_factory=deps.session_factory,
    )
    bridge = cross_loop_bridge or CrossLoopBridge(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
        url_validator=deps.url_validator,
        event_bus=deps.event_bus,
        session_factory=deps.session_factory,
        subscribe_events=False,
    )

    # Ephemeral per-run typed object cache so graph state remains pure JSON-serializable
    run_context_cache: dict[str, dict[str, Any]] = {}

    def _ctx(config: dict[str, Any] | None) -> dict[str, Any]:
        return (config or {}).get("configurable", {})

    async def validate_window_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        start_perf = time.perf_counter()
        run_id = str(state.get("weekly_run_id") or uuid.uuid4())
        raw_revs = state.get("reviews_in_window") or []
        if not raw_revs:
            raise ValueError("Weekly Loop requires >= 1 scrubbed Play Store review in target window.")

        typed_reviews: list[ScrubbedPlayStoreReview] = []
        review_map: dict[uuid.UUID, ScrubbedPlayStoreReview] = {}
        for item in raw_revs:
            rev_id = uuid.UUID(str(item["review_id"]))
            sr = ScrubbedPlayStoreReview(
                id=rev_id,
                external_review_hash=str(item["external_review_hash"]),
                rating=int(item["rating"]),
                review_date=date.fromisoformat(str(item["review_date"])[:10]),
                app_version=item.get("app_version"),
                text_scrubbed=str(item["text_scrubbed"]),
                pii_was_redacted=bool(item.get("pii_was_redacted", False)),
            )
            typed_reviews.append(sr)
            review_map[rev_id] = sr

        run_context_cache[run_id] = {
            "started_perf": start_perf,
            "reviews": typed_reviews,
            "review_map": review_map,
        }
        return {
            "weekly_run_id": run_id,
            "total_reviews": len(typed_reviews),
            "status": "RUNNING",
        }

    async def cluster_themes_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = str(state["weekly_run_id"])
        cache = run_context_cache[run_id]
        clustering_res = await clusterer.cluster_reviews(
            cache["reviews"],
            max_themes=deps.settings.max_weekly_themes,
            top_themes_count=deps.settings.top_weekly_themes,
        )
        cache["themes"] = clustering_res.themes
        cache["top_confusion"] = clustering_res.top_confusion
        cache["clustering_telemetry"] = clustering_res.telemetry
        return {
            "themes": [t.to_dict() for t in clustering_res.themes],
            "top_themes": [t.to_dict() for t in clustering_res.top_three_themes],
            "top_confusion": clustering_res.top_confusion.to_dict(),
        }

    async def pull_cross_loop_signals_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = _ctx(config)
        run_id = str(state["weekly_run_id"])
        cache = run_context_cache[run_id]

        active_bridge: CrossLoopBridge = ctx.get("cross_loop_bridge") or bridge
        spike_report = await active_bridge.evaluate_faq_spikes(
            reference_time=ctx.get("reference_time"),
            window_days=int(ctx.get("spike_window_days") or 7),
            emit_events=True,
            session=ctx.get("session"),
        )
        cache["surfaced_spikes"] = spike_report.surfaced_spikes
        cache["emerging_spikes"] = spike_report.emerging_spikes
        return {
            "surfaced_faq_spikes": [s.to_dict() for s in spike_report.surfaced_spikes],
            "emerging_faq_spikes": [s.to_dict() for s in spike_report.emerging_spikes],
        }

    async def synthesize_pulse_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = str(state["weekly_run_id"])
        cache = run_context_cache[run_id]
        themes: list[ClusteredTheme] = cache["themes"]
        review_map: dict[uuid.UUID, ScrubbedPlayStoreReview] = cache["review_map"]
        surfaced_spikes: list[FAQSpikeSignal] = cache["surfaced_spikes"]
        emerging_spikes: list[FAQSpikeSignal] = cache["emerging_spikes"]

        pulse_res: WeeklyPulseResult = await pulse_gen.generate_pulse(
            week_start=date.fromisoformat(str(state["week_start"])),
            week_end=date.fromisoformat(str(state["week_end"])),
            themes=themes,
            review_map=review_map,
            surfaced_faq_spikes=surfaced_spikes,
            emerging_faq_spikes=emerging_spikes,
            max_words=deps.settings.max_weekly_pulse_words,
        )
        cache["pulse_result"] = pulse_res
        return {
            "pulse": pulse_res.to_dict(),
        }

    async def synthesize_explainer_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = _ctx(config)
        run_id = str(state["weekly_run_id"])
        cache = run_context_cache[run_id]
        confusion: RecurringConfusionSignal = cache["top_confusion"]
        surfaced_spikes: list[FAQSpikeSignal] = cache["surfaced_spikes"]

        explainer_res: CanonicalExplainerDraftResult = await explainer_gen.generate_explainer(
            confusion=confusion,
            weekly_run_id=uuid.UUID(run_id),
            surfaced_faq_spikes=surfaced_spikes,
            session=ctx.get("session"),
        )
        cache["explainer_result"] = explainer_res
        return {
            "staged_explainer": explainer_res.to_dict(),
        }

    async def stage_atomic_actions_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = str(state["weekly_run_id"])
        run_uuid = uuid.UUID(run_id)
        cache = run_context_cache.pop(run_id)

        pulse_res: WeeklyPulseResult = cache["pulse_result"]
        explainer_res: CanonicalExplainerDraftResult = cache["explainer_result"]
        exp_rec = explainer_res.explainer_record
        week_start_str = str(state["week_start"])
        week_end_str = str(state["week_end"])

        pulse_doc_id = deps.settings.growth_pulse_doc_id or "growth-weekly-pulse-doc"
        explainer_doc_id = deps.settings.canonical_explainers_doc_id or "support-canonical-explainers-doc"
        gmail_recipient = deps.settings.growth_team_gmail_recipient or "growth-team@example.com"

        source_links_dicts = [
            exp_rec.source_link_1.to_dict(),
            exp_rec.source_link_2.to_dict(),
        ]
        explainer_md = render_explainer_markdown(
            topic_title=exp_rec.topic_title,
            topic_key=exp_rec.topic_key,
            bullets=exp_rec.bullets,
            source_links=source_links_dicts,
        )
        gmail_body_md = (
            f"{pulse_res.pulse_markdown}\n\n---\n\n"
            f"{explainer_md}\n\n"
            "_Staged by Autonomous Weekly Loop — facts-only, pending human approval._"
        )

        # 1. APPEND_PULSE_GDOC
        p1_payload: dict[str, Any] = {
            "document_id": pulse_doc_id,
            "document_label": "Groww Weekly Growth Pulse",
            "weekly_run_id": run_id,
            "week_start": week_start_str,
            "week_end": week_end_str,
            "content_markdown": pulse_res.pulse_markdown,
            "word_count": pulse_res.word_count,
            "surfaced_faq_spikes": pulse_res.surfaced_faq_spikes,
        }

        # 2. DRAFT_PULSE_GMAIL
        p2_payload: dict[str, Any] = {
            "to": gmail_recipient,
            "subject": f"Groww Weekly Product & Support Pulse ({week_start_str} to {week_end_str})",
            "body_markdown": gmail_body_md,
            "weekly_run_id": run_id,
            "delivery_mode": "DRAFT_ONLY",
        }

        # 3. APPEND_EXPLAINER_GDOC
        p3_payload: dict[str, Any] = {
            "document_id": explainer_doc_id,
            "document_label": "Groww Support Canonical Explainers Knowledge Base",
            "weekly_run_id": run_id,
            "explainer_id": str(exp_rec.explainer_id),
            "topic_key": exp_rec.topic_key,
            "topic_title": exp_rec.topic_title,
            "bullets": list(exp_rec.bullets),
            "source_links": source_links_dicts,
            "content_markdown": explainer_md,
        }

        # 4. PUBLISH_CANONICAL_EXPLAINER
        p4_payload: dict[str, Any] = {
            "explainer_id": str(exp_rec.explainer_id),
            "weekly_run_id": run_id,
            "topic_key": exp_rec.topic_key,
            "topic_title": exp_rec.topic_title,
            "bullets": list(exp_rec.bullets),
            "source_links": source_links_dicts,
            "target_status": "ACTIVE",
        }

        action_specs: list[tuple[str, str, dict[str, Any]]] = [
            ("APPEND_PULSE_GDOC", f"google_doc://{pulse_doc_id}", p1_payload),
            ("DRAFT_PULSE_GMAIL", f"gmail_draft://{gmail_recipient}", p2_payload),
            ("APPEND_EXPLAINER_GDOC", f"google_doc://{explainer_doc_id}", p3_payload),
            (
                "PUBLISH_CANONICAL_EXPLAINER",
                f"tier1_rag://canonical_explainers/{exp_rec.explainer_id}",
                p4_payload,
            ),
        ]

        manifests: list[StagedMCPActionManifest] = []
        now_utc = datetime.now(UTC)
        for act_type, destination, payload_obj in action_specs:
            digest = compute_payload_sha256(payload_obj)
            manifests.append(
                StagedMCPActionManifest(
                    action_id=uuid.uuid4(),
                    weekly_run_id=run_uuid,
                    action_type=act_type,
                    target_destination=destination,
                    payload_json=payload_obj,
                    payload_sha256=digest,
                    status="STAGED",
                    version=1,
                    approved_payload_sha256=None,
                    external_resource_id=None,
                    created_at=now_utc,
                    approved_at=None,
                    consumed_at=None,
                )
            )

        started_perf = float(cache.get("started_perf") or time.perf_counter())
        total_ms = round((time.perf_counter() - started_perf) * 1000.0, 2)
        c_tel = cache.get("clustering_telemetry") or {}
        p_tel = pulse_res.telemetry or {}
        e_tel = explainer_res.telemetry or {}

        telemetry = {
            "total_latency_ms": total_ms,
            "total_prompt_tokens": (
                int(c_tel.get("prompt_tokens", 0))
                + int(p_tel.get("prompt_tokens", 0))
                + int(e_tel.get("prompt_tokens", 0))
            ),
            "total_completion_tokens": (
                int(c_tel.get("completion_tokens", 0))
                + int(p_tel.get("completion_tokens", 0))
                + int(e_tel.get("completion_tokens", 0))
            ),
            "clustering": c_tel,
            "pulse_generator": p_tel,
            "explainer_generator": e_tel,
            "external_writes_executed": 0,
            "tier1_promotions_executed": 0,
        }

        # Terminate strictly at AWAITING_APPROVAL with zero external writes or Tier-1 promotions
        return {
            "staged_actions": [m.to_dict() for m in manifests],
            "status": "AWAITING_APPROVAL",
            "telemetry": telemetry,
        }

    workflow = AsyncStateGraph(WeeklyLoopState)
    workflow.add_node("validate_window", validate_window_node)
    workflow.add_node("cluster_themes", cluster_themes_node)
    workflow.add_node("pull_cross_loop_signals", pull_cross_loop_signals_node)
    workflow.add_node("synthesize_pulse", synthesize_pulse_node)
    workflow.add_node("synthesize_explainer", synthesize_explainer_node)
    workflow.add_node("stage_atomic_actions", stage_atomic_actions_node)

    workflow.set_entry_point("validate_window")
    workflow.add_edge("validate_window", "cluster_themes")
    workflow.add_edge("cluster_themes", "pull_cross_loop_signals")
    workflow.add_edge("pull_cross_loop_signals", "synthesize_pulse")
    workflow.add_edge("synthesize_pulse", "synthesize_explainer")
    workflow.add_edge("synthesize_explainer", "stage_atomic_actions")
    workflow.add_edge("stage_atomic_actions", END)

    return workflow.compile()


class WeeklyLoop:
    """
    Loop 1 — Autonomous Weekly Product & Growth Intelligence Loop Plugin (`BaseLoop` protocol).
    Registered inside `LoopRegistry` with `allow_write_mcp=True` (stages atomic `STAGED` actions
    at the HITL Approval Gate without ever auto-executing external writes).
    """

    loop_id: str = "weekly_loop"
    subscriptions: list[type[DomainEvent]] = [TopicSpikeEvent]

    def __init__(
        self,
        *,
        clustering_engine: ThemeClusteringEngine | None = None,
        pulse_generator: PulseGeneratorAgent | None = None,
        explainer_generator: ExplainerGeneratorAgent | None = None,
        cross_loop_bridge: CrossLoopBridge | None = None,
    ) -> None:
        self._clustering_engine = clustering_engine
        self._pulse_generator = pulse_generator
        self._explainer_generator = explainer_generator
        self._cross_loop_bridge = cross_loop_bridge
        self._received_spikes: list[TopicSpikeEvent] = []

    @property
    def received_spikes(self) -> list[TopicSpikeEvent]:
        return list(self._received_spikes)

    def build_graph(self, deps: SharedServices) -> CompiledStateGraph:
        return build_weekly_loop_graph(
            deps,
            clustering_engine=self._clustering_engine,
            pulse_generator=self._pulse_generator,
            explainer_generator=self._explainer_generator,
            cross_loop_bridge=self._cross_loop_bridge,
        )

    def evaluate_suite(self) -> EvalSuiteSpec:
        return EvalSuiteSpec(
            loop_id=self.loop_id,
            suite_name="weekly_loop_autonomous_pipeline_eval",
            module_path="evals/agents/test_weekly_loop_eval.py",
            target_gates={
                "max_themes_compliance": 1.0,
                "review_trace_coverage": 1.0,
                "verbatim_quote_match": 1.0,
                "pulse_word_cap_compliance": 1.0,
                "explainer_caps_and_links": 1.0,
                "faq_spike_inclusion": 1.0,
            },
        )

    async def on_event(self, event: DomainEvent, deps: SharedServices) -> None:
        if isinstance(event, TopicSpikeEvent):
            self._received_spikes.append(event)
            logger.info(
                "weekly_loop_observed_topic_spike key=%s count_7d=%d emerging=%s",
                event.canonical_topic_key,
                event.question_count_7d,
                event.is_emerging_warning,
            )
