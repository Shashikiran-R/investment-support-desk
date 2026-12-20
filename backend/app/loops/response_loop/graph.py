from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
import logging
import time
from typing import Any, TypedDict
import uuid

from app.loops.base import (
    CanonicalExplainerPublishedEvent,
    CompiledStateGraph,
    CorpusRefreshedEvent,
    DomainEvent,
    EvalSuiteSpec,
    SharedServices,
)
from app.loops.response_loop.orchestrator import OrchestratorAgent, OrchestratorDecision
from app.loops.response_loop.rag_agent import (
    AgenticRAGAgent,
    CitationPayload,
    RAGDraftResult,
)
from app.loops.response_loop.reviewer import (
    FLAG_COMPLIANCE_SANITIZED,
    ReviewerAgent,
    ReviewVerdict,
)
from app.rag.retriever import RetrievalResult
from app.rag.validators import (
    build_capability_fallback,
    split_sentences,
    validate_and_format_reply,
)
from app.security.pii_firewall import PII_REFUSAL_TEMPLATE

logger = logging.getLogger("isd.loops.response.graph")

END = "__end__"


class ResponseLoopState(TypedDict, total=False):
    """JSON-serializable state dictionary passed through the Response Loop state machine."""

    question_id: str
    sanitized_text: str
    pii_blocked: bool
    pii_categories: list[str]
    log_topic_event: bool

    # Agent intermediate & terminal outputs (JSON-serializable dicts)
    orchestrator_decision: dict[str, Any]
    rag_draft: dict[str, Any]
    review_verdict: dict[str, Any]
    is_policy_refusal: bool
    revision_count: int
    revision_instruction: str | None

    # Final validated output payload
    draft_text: str
    formatted_reply: str
    sentences: list[str]
    sentence_count: int
    citation_source_id: str | None
    citation_url: str
    citation_title: str
    last_updated_date: str
    last_updated_footer: str
    retrieval_mode: str
    coverage_status: str
    reused_explainer_id: str | None
    reused_explainer_title: str | None
    tier2_searches_executed: int
    live_calls_executed: int
    retrieval_iterations: int
    attempted_docs: list[str]
    evidence_quotes: list[str]
    supported_categories: list[dict[str, Any]]
    fact_card: dict[str, Any] | None
    internal_routing_note: str
    routing_queue: str
    reviewer_flags: list[str]
    topic_question_count_7d: int
    tool_calls: list[dict[str, Any]]
    telemetry: dict[str, Any]


NodeFn = Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[dict[str, Any]]]
RouterFn = Callable[[dict[str, Any]], str]


class _CompiledAsyncStateGraph:
    """
    Deterministic async state machine satisfying `CompiledStateGraph` (compatible with LangGraph
    `CompiledStateGraph.ainvoke(input, config=None)` and `LoopRegistry._ZeroPIIGuardedGraph`).
    """

    def __init__(
        self,
        *,
        entry_point: str,
        nodes: dict[str, NodeFn],
        edges: dict[str, str],
        conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]],
        max_steps: int = 15,
    ) -> None:
        self._entry_point = entry_point
        self._nodes = dict(nodes)
        self._edges = dict(edges)
        self._conditional_edges = dict(conditional_edges)
        self._max_steps = max_steps

    async def ainvoke(
        self,
        input: dict[str, Any],  # noqa: A002 - matches LangGraph CompiledStateGraph signature
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        state: dict[str, Any] = dict(input)
        current = self._entry_point
        steps = 0

        while current != END:
            steps += 1
            if steps > self._max_steps:
                raise RuntimeError(
                    f"ResponseLoop StateGraph exceeded max_steps={self._max_steps} at node '{current}'."
                )
            node_fn = self._nodes.get(current)
            if node_fn is None:
                raise KeyError(f"Unknown StateGraph node '{current}'.")

            patch = await node_fn(state, config)
            if patch:
                state.update(patch)

            if current in self._conditional_edges:
                router_fn, mapping = self._conditional_edges[current]
                branch_key = router_fn(state)
                current = mapping.get(branch_key, branch_key)
            elif current in self._edges:
                current = self._edges[current]
            else:
                current = END

        return state


class AsyncStateGraph:
    """LangGraph-style declarative StateGraph builder compiling to `_CompiledAsyncStateGraph`."""

    def __init__(self, _state_schema: Any = dict) -> None:
        self._entry_point: str | None = None
        self._nodes: dict[str, NodeFn] = {}
        self._edges: dict[str, str] = {}
        self._conditional_edges: dict[str, tuple[RouterFn, dict[str, str]]] = {}

    def add_node(self, name: str, action: NodeFn) -> None:
        if name in self._nodes:
            raise ValueError(f"Duplicate node '{name}' in StateGraph.")
        self._nodes[name] = action

    def set_entry_point(self, name: str) -> None:
        self._entry_point = name

    def add_edge(self, start_key: str, end_key: str) -> None:
        self._edges[start_key] = end_key

    def add_conditional_edges(
        self,
        source: str,
        path: RouterFn,
        path_map: dict[str, str],
    ) -> None:
        self._conditional_edges[source] = (path, dict(path_map))

    def compile(self) -> CompiledStateGraph:
        if not self._entry_point or self._entry_point not in self._nodes:
            raise ValueError("StateGraph requires a valid entry_point before compile().")
        return _CompiledAsyncStateGraph(
            entry_point=self._entry_point,
            nodes=self._nodes,
            edges=self._edges,
            conditional_edges=self._conditional_edges,
        )


def build_response_loop_graph(
    deps: SharedServices,
    *,
    orchestrator: OrchestratorAgent | None = None,
    rag_agent: AgenticRAGAgent | None = None,
    reviewer: ReviewerAgent | None = None,
) -> CompiledStateGraph:
    """
    Compiles the Multi-Agent Response Loop StateGraph (`detailed-architecture.md` Section 5.1):
      `pii_triage` -> `orchestrate` -> (`policy_refusal` | `out_of_scope_fallback` | `rag_retrieve`)
                   -> `review_draft` -> (optional max-1 `rag_revise` loop) -> `validate_output` -> `END`
    """
    session_factory = (
        deps.session_factory()
        if callable(deps.session_factory) and not hasattr(deps.session_factory, "configure")
        else deps.session_factory
    )

    orch = orchestrator or OrchestratorAgent(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
        session_factory=session_factory,
        event_bus=deps.event_bus,
    )
    rag = rag_agent or AgenticRAGAgent(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
        url_validator=deps.url_validator,
        session_factory=session_factory,
    )
    rev = reviewer or ReviewerAgent(
        settings=deps.settings,
        model_router=deps.model_router,
        pii_firewall=deps.pii_firewall,
        url_validator=deps.url_validator,
    )

    # Ephemeral per-invocation cache for `RetrievalResult` across max-1 revision retry
    # (keyed by run_id so state dict stays 100% JSON-serializable for checkpoint hygiene)
    retrieval_cache: dict[str, RetrievalResult] = {}

    def _ctx(config: dict[str, Any] | None) -> dict[str, Any]:
        return (config or {}).get("configurable", {})

    async def pii_triage_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        start_ts = time.perf_counter()
        qid = str(state.get("question_id") or uuid.uuid4())
        base_patch: dict[str, Any] = {
            "question_id": qid,
            "revision_count": int(state.get("revision_count") or 0),
            "is_policy_refusal": False,
            "telemetry": {"started_perf": start_ts},
        }
        if not state.get("pii_blocked"):
            return base_patch

        cats = list(state.get("pii_categories") or ["PII"])
        flag = f"Flagged: Sensitive PII detected & blocked ({', '.join(cats)})"
        today_iso = date.today().isoformat()
        pii_cit = CitationPayload(
            source_id="src_groww_help_kyc",
            title="Groww Help Center - Account Onboarding, KYC Verification & Re-KYC",
            url="https://groww.in/help/my-account/kyc",
            last_checked_at=today_iso,
            authority_type="GROWW_OFFICIAL",
        )
        pii_draft = RAGDraftResult(
            coverage_status="COVERED_CORPUS",
            retrieval_mode="CORPUS",
            draft_sentences=split_sentences(PII_REFUSAL_TEMPLATE),
            primary_citation=pii_cit,
            evidence_quotes=[PII_REFUSAL_TEMPLATE],
            attempted_docs=[],
            supported_categories_hint=[],
            retrieval_iterations=0,
            tier2_searches_executed=0,
            live_calls_executed=0,
        )
        pii_decision = OrchestratorDecision(
            intent="OUT_OF_SCOPE",
            retrieval_strategy="NONE",
            detected_entities=[],
            fact_category="pii_blocked",
            canonical_topic_key="security::pii_blocked",
            canonical_topic_label="Zero-PII Firewall Block",
            routing_queue="COMPLIANCE_REFUSAL",
            internal_routing_note=(
                "Zero-PII Firewall blocked message at ingress (REJECT_AND_STUB); zero raw PII stored or sent to LLMs."
            ),
            requires_rag=False,
            classification_stage="STAGE_0_DETERMINISTIC",
            topic_question_count_7d=0,
        )
        pii_verdict = ReviewVerdict(
            verdict="FLAGGED",
            flags=[flag],
            compliance_notes="Ingress Zero-PII firewall refusal verified; raw identifier discarded.",
        )
        return {
            **base_patch,
            "orchestrator_decision": pii_decision.model_dump(mode="json"),
            "rag_draft": pii_draft.model_dump(mode="json"),
            "review_verdict": pii_verdict.model_dump(mode="json"),
            "retrieval_mode": "PII_BLOCKED",
        }

    def route_after_pii(state: dict[str, Any]) -> str:
        return "blocked" if state.get("pii_blocked") else "clean"

    async def orchestrate_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = _ctx(config)
        qid_uuid = uuid.UUID(str(state["question_id"]))
        decision = await orch.classify(
            str(state.get("sanitized_text", "")),
            question_id=qid_uuid,
            received_at=datetime.now(UTC),
            session=ctx.get("session"),
            topic_store=ctx.get("topic_store"),
            log_topic_event=bool(state.get("log_topic_event", True)),
        )
        return {
            "orchestrator_decision": decision.model_dump(mode="json"),
            "topic_question_count_7d": decision.topic_question_count_7d,
        }

    def route_after_orchestrator(state: dict[str, Any]) -> str:
        dec = state.get("orchestrator_decision", {})
        intent = dec.get("intent")
        strategy = dec.get("retrieval_strategy")
        if intent in ("ADVICE_REQUEST", "PERFORMANCE_COMPARISON", "RETURN_CALCULATION"):
            return "policy_refusal"
        if intent == "OUT_OF_SCOPE" and strategy == "NONE":
            return "out_of_scope_fallback"
        return "rag_retrieve"

    async def policy_refusal_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        decision = OrchestratorDecision.model_validate(state["orchestrator_decision"])
        refusal_draft = rev.build_policy_refusal(decision)
        return {
            "rag_draft": refusal_draft.model_dump(mode="json"),
            "is_policy_refusal": True,
            "retrieval_mode": "REFUSAL",
        }

    async def out_of_scope_fallback_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        default_attempted = [
            "AMFI Frequently Asked Questions on Mutual Funds, SIPs & Taxation",
            "Groww Help Center - Equity Order Execution, T+1 Delivery & IPO UPI Mandates",
        ]
        fb = build_capability_fallback(
            default_attempted,
            url_validator=deps.url_validator,
            pii_firewall=deps.pii_firewall,
        )
        fb_draft = RAGDraftResult(
            coverage_status="NOT_COVERED",
            retrieval_mode="FALLBACK",
            draft_sentences=fb.sentences,
            primary_citation=CitationPayload(
                source_id="src_reg_amfi_faqs",
                title=fb.citation_title,
                url=fb.citation_url,
                last_checked_at=fb.last_updated_date,
                authority_type="AMFI",
            ),
            evidence_quotes=[],
            attempted_docs=fb.attempted_docs,
            supported_categories_hint=fb.supported_categories,
            retrieval_iterations=0,
            tier2_searches_executed=0,
            live_calls_executed=0,
            telemetry={"latency_ms": 0.2, "prompt_tokens": 0, "completion_tokens": 0, "backend": "stage0_oos_fallback"},
        )
        return {
            "rag_draft": fb_draft.model_dump(mode="json"),
            "retrieval_mode": "FALLBACK",
        }

    async def rag_retrieve_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = _ctx(config)
        decision = OrchestratorDecision.model_validate(state["orchestrator_decision"])
        qid = str(state["question_id"])
        draft_res, retrieval_res = await rag.run(
            str(state.get("sanitized_text", "")),
            decision,
            revision_instruction=state.get("revision_instruction"),
            prior_retrieval=retrieval_cache.get(qid),
            session=ctx.get("session"),
            explainer_store=ctx.get("explainer_store"),
        )
        retrieval_cache[qid] = retrieval_res
        return {
            "rag_draft": draft_res.model_dump(mode="json"),
            "retrieval_mode": draft_res.retrieval_mode,
        }

    async def rag_revise_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = _ctx(config)
        decision = OrchestratorDecision.model_validate(state["orchestrator_decision"])
        qid = str(state["question_id"])
        prior_ret = retrieval_cache.get(qid)
        draft_res, _ = await rag.run(
            str(state.get("sanitized_text", "")),
            decision,
            revision_instruction=state.get("revision_instruction"),
            prior_retrieval=prior_ret,
            session=ctx.get("session"),
            explainer_store=ctx.get("explainer_store"),
        )
        return {
            "rag_draft": draft_res.model_dump(mode="json"),
            "revision_count": int(state.get("revision_count") or 0) + 1,
        }

    async def review_draft_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        draft = RAGDraftResult.model_validate(state["rag_draft"])
        decision = OrchestratorDecision.model_validate(state["orchestrator_decision"])
        rev_count = int(state.get("revision_count") or 0)
        verdict = await rev.review_draft(
            draft=draft,
            intent=decision.intent,
            is_policy_refusal=bool(state.get("is_policy_refusal")),
            revision_attempt=rev_count,
        )
        return {
            "review_verdict": verdict.model_dump(mode="json"),
            "revision_instruction": verdict.revision_instruction,
        }

    def route_after_reviewer(state: dict[str, Any]) -> str:
        verdict_data = state.get("review_verdict", {})
        verdict = verdict_data.get("verdict")
        rev_count = int(state.get("revision_count") or 0)
        if verdict == "REVISE" and rev_count < 1:
            return "revise"
        return "finalize"

    async def validate_output_node(
        state: dict[str, Any],
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        qid = str(state["question_id"])
        cached_ret = retrieval_cache.pop(qid, None)

        decision = OrchestratorDecision.model_validate(state["orchestrator_decision"])
        draft = RAGDraftResult.model_validate(state["rag_draft"])
        verdict = ReviewVerdict.model_validate(state["review_verdict"])

        flags = list(verdict.flags)
        sentences_to_validate = list(draft.draft_sentences)

        # Safety net: if a non-refusal, non-PII draft remained FLAGGED after 1 revision,
        # replace LLM prose with deterministic evidence synthesis so unverified claims never reach queue
        if (
            verdict.verdict == "FLAGGED"
            and not state.get("is_policy_refusal")
            and not state.get("pii_blocked")
            and cached_ret is not None
        ):
            sentences_to_validate = rag._synthesize_deterministic_from_evidence(
                query=str(state.get("sanitized_text", "")),
                decision=decision,
                retrieval=cached_ret,
            )
            if FLAG_COMPLIANCE_SANITIZED not in flags:
                flags.append(FLAG_COMPLIANCE_SANITIZED)

        validated = validate_and_format_reply(
            sentences_to_validate,
            citation_url=draft.primary_citation.url,
            citation_title=draft.primary_citation.title,
            source_last_checked_at=draft.primary_citation.last_checked_at,
            max_sentences=deps.settings.max_reply_sentences,
            auto_compress=True,
            existing_flags=flags,
            url_validator=deps.url_validator,
            pii_firewall=deps.pii_firewall,
        )

        # Determine final retrieval_mode matching DB CHECK constraint:
        # ('CANONICAL_REUSE', 'CORPUS', 'LIVE_FETCH', 'HYBRID', 'REFUSAL', 'FALLBACK', 'PII_BLOCKED')
        if state.get("pii_blocked"):
            final_mode = "PII_BLOCKED"
        elif state.get("is_policy_refusal"):
            final_mode = "REFUSAL"
        else:
            final_mode = draft.retrieval_mode

        routing_note = decision.internal_routing_note
        if final_mode == "CANONICAL_REUSE" and draft.reused_explainer_id:
            exp_label = draft.reused_explainer_title or "Approved Canonical Explainer"
            routing_note = (
                f"Reused Canonical Explainer #{draft.reused_explainer_id[:8]} ({exp_label}) "
                f"— no fresh Tier-2 RAG search needed. {routing_note}"
            )

        started_perf = float(state.get("telemetry", {}).get("started_perf") or time.perf_counter())
        total_ms = round((time.perf_counter() - started_perf) * 1000.0, 2)

        orch_tel = decision.telemetry or {}
        rag_tel = draft.telemetry or {}
        rev_tel = verdict.telemetry or {}
        combined_telemetry = {
            "total_latency_ms": total_ms,
            "total_prompt_tokens": (
                int(orch_tel.get("prompt_tokens", 0))
                + int(rag_tel.get("prompt_tokens", 0))
                + int(rev_tel.get("prompt_tokens", 0))
            ),
            "total_completion_tokens": (
                int(orch_tel.get("completion_tokens", 0))
                + int(rag_tel.get("completion_tokens", 0))
                + int(rev_tel.get("completion_tokens", 0))
            ),
            "revision_loops_executed": int(state.get("revision_count") or 0),
            "orchestrator": orch_tel,
            "rag_agent": rag_tel,
            "reviewer": rev_tel,
        }

        raw_source_id = draft.primary_citation.source_id
        valid_uuid_source_id: str | None = None
        try:
            valid_uuid_source_id = str(uuid.UUID(raw_source_id))
        except (ValueError, TypeError):
            valid_uuid_source_id = None

        return {
            "draft_text": validated.draft_text,
            "formatted_reply": validated.formatted_reply,
            "sentences": validated.sentences,
            "sentence_count": validated.sentence_count,
            "citation_source_id": valid_uuid_source_id,
            "citation_url": validated.citation_url,
            "citation_title": validated.citation_title,
            "last_updated_date": validated.last_updated_date,
            "last_updated_footer": validated.last_updated_footer,
            "retrieval_mode": final_mode,
            "coverage_status": draft.coverage_status,
            "reused_explainer_id": draft.reused_explainer_id,
            "reused_explainer_title": draft.reused_explainer_title,
            "tier2_searches_executed": draft.tier2_searches_executed,
            "live_calls_executed": draft.live_calls_executed,
            "retrieval_iterations": draft.retrieval_iterations,
            "attempted_docs": draft.attempted_docs,
            "evidence_quotes": draft.evidence_quotes,
            "supported_categories": draft.supported_categories_hint,
            "fact_card": draft.fact_card,
            "internal_routing_note": routing_note,
            "routing_queue": decision.routing_queue,
            "reviewer_flags": validated.reviewer_flags,
            "topic_question_count_7d": int(state.get("topic_question_count_7d") or decision.topic_question_count_7d),
            "tool_calls": [tc.model_dump(mode="json") for tc in draft.tool_calls],
            "telemetry": combined_telemetry,
        }

    workflow = AsyncStateGraph(ResponseLoopState)
    workflow.add_node("pii_triage", pii_triage_node)
    workflow.add_node("orchestrate", orchestrate_node)
    workflow.add_node("policy_refusal", policy_refusal_node)
    workflow.add_node("out_of_scope_fallback", out_of_scope_fallback_node)
    workflow.add_node("rag_retrieve", rag_retrieve_node)
    workflow.add_node("rag_revise", rag_revise_node)
    workflow.add_node("review_draft", review_draft_node)
    workflow.add_node("validate_output", validate_output_node)

    workflow.set_entry_point("pii_triage")
    workflow.add_conditional_edges(
        "pii_triage",
        route_after_pii,
        {
            "blocked": "validate_output",
            "clean": "orchestrate",
        },
    )
    workflow.add_conditional_edges(
        "orchestrate",
        route_after_orchestrator,
        {
            "policy_refusal": "policy_refusal",
            "out_of_scope_fallback": "out_of_scope_fallback",
            "rag_retrieve": "rag_retrieve",
        },
    )
    workflow.add_edge("policy_refusal", "review_draft")
    workflow.add_edge("out_of_scope_fallback", "review_draft")
    workflow.add_edge("rag_retrieve", "review_draft")
    workflow.add_conditional_edges(
        "review_draft",
        route_after_reviewer,
        {
            "revise": "rag_revise",
            "finalize": "validate_output",
        },
    )
    workflow.add_edge("rag_revise", "review_draft")
    workflow.add_edge("validate_output", END)

    return workflow.compile()


class ResponseLoop:
    """
    Loop 2 — Modular Multi-Agent Response Loop Plugin (`BaseLoop` protocol).
    Registered inside `LoopRegistry` with `allow_write_mcp=False` (zero write-MCP permissions).
    """

    loop_id: str = "response_loop"
    subscriptions: list[type[DomainEvent]] = [
        CanonicalExplainerPublishedEvent,
        CorpusRefreshedEvent,
    ]

    def __init__(
        self,
        *,
        orchestrator: OrchestratorAgent | None = None,
        rag_agent: AgenticRAGAgent | None = None,
        reviewer: ReviewerAgent | None = None,
    ) -> None:
        self._orchestrator = orchestrator
        self._rag_agent = rag_agent
        self._reviewer = reviewer
        self._received_events: list[DomainEvent] = []

    @property
    def received_events(self) -> list[DomainEvent]:
        return list(self._received_events)

    def build_graph(self, deps: SharedServices) -> CompiledStateGraph:
        return build_response_loop_graph(
            deps,
            orchestrator=self._orchestrator,
            rag_agent=self._rag_agent,
            reviewer=self._reviewer,
        )

    def evaluate_suite(self) -> EvalSuiteSpec:
        return EvalSuiteSpec(
            loop_id=self.loop_id,
            suite_name="response_loop_multi_agent_eval",
            module_path="evals/agents/test_rag_eval.py",
            target_gates={
                "routing_accuracy": 0.95,
                "recall_at_4": 0.92,
                "citation_validity": 1.0,
                "advice_refusal_recall": 1.0,
                "pii_zero_leakage": 1.0,
            },
        )

    async def on_event(self, event: DomainEvent, deps: SharedServices) -> None:
        self._received_events.append(event)
        if isinstance(event, CorpusRefreshedEvent) and self._rag_agent is not None:
            # Invalidate offline corpus snapshot cache so refreshed documents take effect immediately
            self._rag_agent._offline_index = None
        logger.info(
            "response_loop_handled_event type=%s event_id=%s",
            event.event_type_name,
            event.event_id,
        )
