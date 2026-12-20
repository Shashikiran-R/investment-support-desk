from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol, runtime_checkable
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.llm.model_router import ModelRouter
from app.security.pii_firewall import PIIFirewall
from app.security.url_allowlist import OfficialSourceValidator


class DomainEvent(BaseModel):
    """Immutable base schema for typed cross-loop events on the internal EventBus."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_type_name: ClassVar[str] = "domain_event"

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source_loop_id: str | None = None


class TopicSpikeEvent(DomainEvent):
    """
    Direction A (Response Loop -> Weekly Loop):
    Emitted when a canonicalized MF/platform topic reaches >= 5 distinct questions
    within a rolling 7-day window (or 3-4x for emerging radar warnings).
    """

    event_type_name: ClassVar[str] = "topic_spike_detected"

    canonical_topic_key: str
    canonical_topic_label: str
    question_count_7d: int = Field(ge=1)
    sample_question_ids: tuple[uuid.UUID, ...] = ()
    is_emerging_warning: bool = False
    window_days: int = Field(default=7, ge=1)


class CanonicalExplainerPublishedEvent(DomainEvent):
    """
    Direction B (Weekly Loop / HITL Gate -> Response Loop):
    Emitted strictly after human approval of `PUBLISH_CANONICAL_EXPLAINER` to
    index the approved explainer into Tier-1 Canonical Priority RAG.
    """

    event_type_name: ClassVar[str] = "canonical_explainer_published"

    explainer_id: uuid.UUID
    topic_title: str
    topic_key: str | None = None
    weekly_run_id: uuid.UUID | None = None
    activated_by: str


class CorpusRefreshedEvent(DomainEvent):
    """
    Emitted after scheduled or on-demand official multi-source ETL freshness runs.
    """

    event_type_name: ClassVar[str] = "corpus_refreshed"

    updated_source_ids: tuple[uuid.UUID, ...] = ()
    unchanged_count: int = Field(default=0, ge=0)
    failed_urls: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EvalSuiteSpec:
    """Declarative evaluation contract exposed by every registered loop plugin."""

    loop_id: str
    suite_name: str
    module_path: str
    target_gates: dict[str, float] = field(default_factory=dict)


@runtime_checkable
class CompiledStateGraph(Protocol):
    """Minimal protocol compatible with compiled LangGraph `CompiledStateGraph` objects."""

    async def ainvoke(
        self,
        input: dict[str, Any],  # noqa: A002 - matches LangGraph CompiledStateGraph signature
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


@dataclass(slots=True)
class SharedServices:
    """Composable core platform primitives injected into modular loop plugins."""

    settings: Settings
    pii_firewall: PIIFirewall
    url_validator: OfficialSourceValidator
    model_router: ModelRouter
    event_bus: Any
    session_factory: Any = None


@runtime_checkable
class BaseLoop(Protocol):
    """
    Pluggable loop contract (detailed-architecture.md Section 2.3).
    Adding future Loop 3+ requires only implementing BaseLoop and registering in LoopRegistry.
    """

    loop_id: str
    subscriptions: list[type[DomainEvent]]

    def build_graph(self, deps: SharedServices) -> CompiledStateGraph: ...

    def evaluate_suite(self) -> EvalSuiteSpec: ...
