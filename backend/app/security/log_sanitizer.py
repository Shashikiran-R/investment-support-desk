from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.security.pii_firewall import PIICategory, PIIFirewall, get_default_pii_firewall


class PIILeakageException(RuntimeError):
    """
    Raised whenever Layer 4 (DB before_flush / Agent state checkpoint / Outbound LLM guard)
    detects unredacted PII attempting to cross a persistence or external boundary.
    Never embeds the raw PII value in the exception message.
    """

    def __init__(
        self,
        *,
        boundary: str,
        field_name: str,
        categories: tuple[PIICategory, ...] | list[PIICategory],
    ) -> None:
        cat_tuple = tuple(categories)
        cat_names = ", ".join(c.value for c in cat_tuple)
        super().__init__(
            f"Zero-PII policy violation at boundary '{boundary}' on field '{field_name}' "
            f"(detected categories: {cat_names}). Operation aborted."
        )
        self.boundary = boundary
        self.field_name = field_name
        self.categories = cat_tuple


def _scrub_arbitrary_value(value: Any, firewall: PIIFirewall) -> Any:
    """Recursively scrubs strings, dicts, lists, and tuples without mutating caller inputs."""
    if isinstance(value, str):
        scrubbed, _, _ = firewall.scrub_inline(value)
        return scrubbed
    if isinstance(value, dict):
        return {
            _scrub_arbitrary_value(k, firewall): _scrub_arbitrary_value(v, firewall)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_arbitrary_value(item, firewall) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_arbitrary_value(item, firewall) for item in value)
    return value


class ZeroPIILogFilter(logging.Filter):
    """
    Layer 3 Logging Hygiene: intercepts every Python LogRecord before formatting/emission
    and scrubs `msg`, `args`, and exception text so raw PII can never reach stdout or files.
    """

    def __init__(self, firewall: PIIFirewall | None = None, name: str = "") -> None:
        super().__init__(name=name)
        self._firewall = firewall

    @property
    def firewall(self) -> PIIFirewall:
        return self._firewall or get_default_pii_firewall()

    def filter(self, record: logging.LogRecord) -> bool:
        fw = self.firewall
        # Render message safely first so split format args (e.g., "%s", pan_value) are scanned together
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)

        scrubbed_msg, had_pii, _ = fw.scrub_inline(rendered)
        if had_pii or record.args:
            record.msg = scrubbed_msg
            record.args = None

        if record.exc_text:
            record.exc_text, _, _ = fw.scrub_inline(record.exc_text)

        return True


def structlog_zero_pii_processor(
    _logger: Any,
    _method_name: str,
    event_dict: dict[str, Any],
    *,
    firewall: PIIFirewall | None = None,
) -> dict[str, Any]:
    """Structlog-compatible processor guaranteeing zero PII across structured JSON log fields."""
    fw = firewall or get_default_pii_firewall()
    return _scrub_arbitrary_value(event_dict, fw)


def configure_zero_pii_logging(
    level: str = "INFO",
    *,
    disable_raw_body_logging: bool = True,
    firewall: PIIFirewall | None = None,
) -> ZeroPIILogFilter:
    """
    Configures root & server loggers with ZeroPIILogFilter and disables raw HTTP access/body logs.
    Idempotent across multiple calls.
    """
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=numeric_level,
            format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        )
    else:
        root_logger.setLevel(numeric_level)

    log_filter = ZeroPIILogFilter(firewall=firewall)

    def _ensure_filter(target: logging.Logger | logging.Handler) -> None:
        if not any(isinstance(f, ZeroPIILogFilter) for f in target.filters):
            target.addFilter(log_filter)

    _ensure_filter(root_logger)
    for handler in root_logger.handlers:
        _ensure_filter(handler)

    for logger_name in ("isd", "isd.app", "uvicorn", "uvicorn.error", "fastapi", "httpx", "sqlalchemy"):
        named_logger = logging.getLogger(logger_name)
        _ensure_filter(named_logger)
        for handler in named_logger.handlers:
            _ensure_filter(handler)

    if disable_raw_body_logging:
        # Disable uvicorn.access (which logs raw query strings) and httpx wire-level debug dumps
        uvicorn_access = logging.getLogger("uvicorn.access")
        uvicorn_access.disabled = True
        uvicorn_access.propagate = False
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        logging.getLogger("httpx").setLevel(logging.WARNING)

    return log_filter


# Columns holding deterministic cryptographic hashes or allowlisted URLs skipped during text scan
_HASH_AND_URL_COLUMNS: frozenset[str] = frozenset(
    {
        "url",
        "source_url",
        "citation_url",
        "content_sha256",
        "external_review_hash",
        "payload_sha256",
        "approved_payload_sha256",
    }
)


def _scan_column_payload(
    value: Any,
    *,
    boundary: str,
    field_name: str,
    firewall: PIIFirewall,
) -> None:
    if value is None:
        return
    if isinstance(value, str):
        res = firewall.scan(value)
        if res.contains_pii:
            raise PIILeakageException(
                boundary=boundary,
                field_name=field_name,
                categories=res.detected_categories,
            )
    elif isinstance(value, (dict, list, tuple)):
        serialized = json.dumps(value, ensure_ascii=False, default=str)
        res = firewall.scan(serialized)
        if res.contains_pii:
            raise PIILeakageException(
                boundary=boundary,
                field_name=field_name,
                categories=res.detected_categories,
            )


def assert_orm_instance_clean(instance: Any, *, firewall: PIIFirewall | None = None) -> None:
    """Inspects an ORM model instance's mapped columns for any unredacted PII."""
    fw = firewall
    if fw is None:
        from app.config import get_settings

        settings = get_settings()
        allowed = (
            {settings.growth_team_gmail_recipient}
            if settings.growth_team_gmail_recipient
            else set()
        )
        fw = PIIFirewall(enable_presidio=settings.enable_presidio_ner, allowed_emails=allowed)

    mapper = inspect(instance).mapper
    model_name = instance.__class__.__name__
    for attr in mapper.column_attrs:
        col_key = attr.key
        if col_key in _HASH_AND_URL_COLUMNS:
            continue
        val = getattr(instance, col_key, None)
        _scan_column_payload(
            val,
            boundary="sqlalchemy_before_flush",
            field_name=f"{model_name}.{col_key}",
            firewall=fw,
        )


def _before_flush_pii_guard(session: Session, _flush_context: Any, _instances: Any) -> None:
    """Layer 4 SQLAlchemy pre-flush assertion hook preventing any raw PII persistence."""
    from app.config import get_settings

    settings = get_settings()
    allowed = (
        {settings.growth_team_gmail_recipient}
        if settings.growth_team_gmail_recipient
        else set()
    )
    fw = PIIFirewall(enable_presidio=settings.enable_presidio_ner, allowed_emails=allowed)

    for obj in list(session.new) + list(session.dirty):
        assert_orm_instance_clean(obj, firewall=fw)


_GUARD_REGISTERED_TARGETS: set[int] = set()


def register_sqlalchemy_pii_guard(target: Any = Session) -> None:
    """Registers the Layer 4 Zero-PII `before_flush` hook on SQLAlchemy `Session` (or factory)."""
    sync_target = getattr(target, "sync_session_class", target)
    target_id = id(sync_target)
    if target_id in _GUARD_REGISTERED_TARGETS:
        return
    if not event.contains(sync_target, "before_flush", _before_flush_pii_guard):
        event.listen(sync_target, "before_flush", _before_flush_pii_guard)
    _GUARD_REGISTERED_TARGETS.add(target_id)


def assert_state_checkpoint_clean(
    state: Any,
    *,
    checkpoint_name: str = "agent_state",
    firewall: PIIFirewall | None = None,
) -> None:
    """
    Layer 4 Agent State Checkpoint Scrubber: verifies serialized LangGraph / loop state
    contains zero PII before state persistence or transition.
    """
    fw = firewall or get_default_pii_firewall()
    if isinstance(state, dict):
        for key, value in state.items():
            _scan_column_payload(
                value,
                boundary="agent_state_checkpoint",
                field_name=f"{checkpoint_name}.{key}",
                firewall=fw,
            )
        return

    serialized = json.dumps(state, ensure_ascii=False, default=str)
    res = fw.scan(serialized)
    if res.contains_pii:
        raise PIILeakageException(
            boundary="agent_state_checkpoint",
            field_name=checkpoint_name,
            categories=res.detected_categories,
        )
