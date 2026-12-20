from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
import logging
from typing import Any

from app.loops.base import (
    BaseLoop,
    CompiledStateGraph,
    DomainEvent,
    EvalSuiteSpec,
    SharedServices,
)
from app.security.log_sanitizer import assert_state_checkpoint_clean
from app.security.pii_firewall import PIIFirewall

logger = logging.getLogger("isd.loops")

EventHandler = Callable[[DomainEvent], Awaitable[None]]


class _ZeroPIIGuardedGraph:
    """
    Wraps any loop's CompiledStateGraph so both input state and output checkpoint state
    are verified clean of PII at runtime (Layer 4 State Checkpoint Scrubber).
    """

    def __init__(
        self,
        *,
        loop_id: str,
        inner: CompiledStateGraph,
        firewall: PIIFirewall,
    ) -> None:
        self._loop_id = loop_id
        self._inner = inner
        self._firewall = firewall

    async def ainvoke(
        self,
        input: dict[str, Any],  # noqa: A002
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        assert_state_checkpoint_clean(
            input,
            checkpoint_name=f"{self._loop_id}.input_state",
            firewall=self._firewall,
        )
        result = await self._inner.ainvoke(input, config=config)
        assert_state_checkpoint_clean(
            result,
            checkpoint_name=f"{self._loop_id}.output_state",
            firewall=self._firewall,
        )
        return result


class EventBus:
    """
    In-process async typed EventBus connecting decoupled loops via immutable DomainEvents.
    Asserts Zero-PII payload hygiene before publishing any event.
    """

    def __init__(
        self,
        *,
        pii_firewall: PIIFirewall | None = None,
        max_history: int = 500,
    ) -> None:
        self._subscribers: dict[type[DomainEvent], list[EventHandler]] = defaultdict(list)
        self._firewall = pii_firewall
        self._history: deque[DomainEvent] = deque(maxlen=max_history)

    @property
    def recent_events(self) -> list[DomainEvent]:
        return list(self._history)

    def clear_history(self) -> None:
        self._history.clear()

    def subscribe(
        self,
        event_type: type[DomainEvent],
        handler: EventHandler,
    ) -> None:
        if not isinstance(event_type, type) or not issubclass(event_type, DomainEvent):
            raise TypeError(f"Expected DomainEvent subclass, got {event_type!r}")
        handlers = self._subscribers[event_type]
        if handler not in handlers:
            handlers.append(handler)

    def unsubscribe(
        self,
        event_type: type[DomainEvent],
        handler: EventHandler,
    ) -> None:
        handlers = self._subscribers.get(event_type, [])
        if handler in handlers:
            handlers.remove(handler)

    async def publish(self, event: DomainEvent) -> int:
        """
        Verifies Zero-PII cleanliness on the serialized event, records it in audit history,
        and dispatches to all subscribers of `type(event)` (and base `DomainEvent` listeners).
        Returns the count of invoked handlers.
        """
        if not isinstance(event, DomainEvent):
            raise TypeError(f"EventBus only accepts DomainEvent instances, got {type(event).__name__}")

        assert_state_checkpoint_clean(
            event.model_dump(mode="json"),
            checkpoint_name=f"event_bus.{event.event_type_name}",
            firewall=self._firewall,
        )

        self._history.append(event)

        matching_handlers: list[EventHandler] = []
        for subscribed_type, handlers in self._subscribers.items():
            if isinstance(event, subscribed_type):
                for h in handlers:
                    if h not in matching_handlers:
                        matching_handlers.append(h)

        for handler in matching_handlers:
            await handler(event)

        logger.info(
            "event_published type=%s event_id=%s source_loop=%s subscribers_notified=%d",
            event.event_type_name,
            event.event_id,
            event.source_loop_id or "system",
            len(matching_handlers),
        )
        return len(matching_handlers)


class LoopRegistry:
    """
    Central plugin registry for modular business loops (`response_loop`, `weekly_loop`,
    and future loops) enforcing blast-radius isolation and automatic EventBus wiring.
    """

    def __init__(self, deps: SharedServices) -> None:
        self._deps = deps
        self._loops: dict[str, BaseLoop] = {}
        self._write_mcp_permissions: dict[str, bool] = {}
        self._wired_handlers: dict[str, list[tuple[type[DomainEvent], EventHandler]]] = {}

    @property
    def services(self) -> SharedServices:
        return self._deps

    def register(
        self,
        loop: BaseLoop,
        *,
        allow_write_mcp: bool = False,
    ) -> None:
        if not isinstance(loop, BaseLoop):
            raise TypeError(
                f"Plugin '{loop!r}' does not satisfy BaseLoop protocol "
                "(requires loop_id, subscriptions, build_graph, evaluate_suite)."
            )
        loop_id = str(loop.loop_id).strip()
        if not loop_id:
            raise ValueError("Loop plugin must define a non-empty `loop_id`.")
        if loop_id in self._loops:
            raise ValueError(f"Duplicate loop_id '{loop_id}' is already registered.")

        self._loops[loop_id] = loop
        self._write_mcp_permissions[loop_id] = bool(allow_write_mcp)
        self._wired_handlers[loop_id] = []

        on_event_fn = getattr(loop, "on_event", None)
        for ev_type in loop.subscriptions:
            if not isinstance(ev_type, type) or not issubclass(ev_type, DomainEvent):
                raise TypeError(
                    f"Loop '{loop_id}' declared invalid subscription {ev_type!r}; "
                    "must subclass DomainEvent."
                )
            if callable(on_event_fn):
                handler = self._make_loop_event_handler(loop_id, on_event_fn)
                self._deps.event_bus.subscribe(ev_type, handler)
                self._wired_handlers[loop_id].append((ev_type, handler))

        logger.info(
            "loop_registered loop_id=%s subscriptions=%s allow_write_mcp=%s",
            loop_id,
            [e.event_type_name for e in loop.subscriptions],
            allow_write_mcp,
        )

    def _make_loop_event_handler(
        self,
        _loop_id: str,
        on_event_fn: Callable[[DomainEvent, SharedServices], Awaitable[None]],
    ) -> EventHandler:
        async def _handler(event: DomainEvent) -> None:
            await on_event_fn(event, self._deps)

        return _handler

    def unregister(self, loop_id: str) -> None:
        if loop_id not in self._loops:
            raise KeyError(f"Loop '{loop_id}' is not registered.")
        for ev_type, handler in self._wired_handlers.pop(loop_id, []):
            self._deps.event_bus.unsubscribe(ev_type, handler)
        self._loops.pop(loop_id)
        self._write_mcp_permissions.pop(loop_id, None)

    def get(self, loop_id: str) -> BaseLoop:
        if loop_id not in self._loops:
            raise KeyError(
                f"Loop '{loop_id}' not found in LoopRegistry "
                f"(registered: {sorted(self._loops.keys())})"
            )
        return self._loops[loop_id]

    def can_stage_write_mcp(self, loop_id: str) -> bool:
        return bool(self._write_mcp_permissions.get(loop_id, False))

    def build_graph(self, loop_id: str) -> CompiledStateGraph:
        """Compiles the loop's state graph wrapped in the Layer 4 Zero-PII checkpoint guard."""
        loop = self.get(loop_id)
        compiled = loop.build_graph(self._deps)
        return _ZeroPIIGuardedGraph(
            loop_id=loop_id,
            inner=compiled,
            firewall=self._deps.pii_firewall,
        )

    def list_eval_suites(self) -> list[EvalSuiteSpec]:
        return [loop.evaluate_suite() for loop in self._loops.values()]

    def describe_loops(self) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for loop_id, loop in self._loops.items():
            suite = loop.evaluate_suite()
            summaries.append(
                {
                    "loop_id": loop_id,
                    "subscriptions": [ev.event_type_name for ev in loop.subscriptions],
                    "allow_write_mcp": self._write_mcp_permissions.get(loop_id, False),
                    "eval_suite": suite.suite_name,
                }
            )
        return summaries
