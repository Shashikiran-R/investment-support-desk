from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
import hashlib
import io
import logging
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import PlayStoreReview
from app.security.log_sanitizer import PIILeakageException, assert_orm_instance_clean
from app.security.pii_firewall import PIIFirewall, get_default_pii_firewall

logger = logging.getLogger("isd.loops.weekly.ingestion")

REQUIRED_CSV_COLUMNS: tuple[str, ...] = (
    "review_id",
    "rating",
    "review_date",
    "review_text",
    "app_version",
)
_ALLOWED_CSV_COLUMNS_SET: frozenset[str] = frozenset(REQUIRED_CSV_COLUMNS)


class CSVSchemaValidationError(ValueError):
    """Raised when an uploaded Play Store CSV is missing required columns or contains invalid row values."""


@dataclass(slots=True)
class ScrubbedPlayStoreReview:
    """Zero-PII in-memory representation of a scrubbed Play Store review row."""

    id: uuid.UUID
    external_review_hash: str
    rating: int
    review_date: date
    app_version: str | None
    text_scrubbed: str
    pii_was_redacted: bool
    ingested_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_dict(self) -> dict[str, Any]:
        return {
            "review_id": str(self.id),
            "external_review_hash": self.external_review_hash,
            "rating": self.rating,
            "review_date": self.review_date.isoformat(),
            "app_version": self.app_version,
            "text_scrubbed": self.text_scrubbed,
            "pii_was_redacted": self.pii_was_redacted,
            "ingested_at": self.ingested_at.isoformat(),
        }


@dataclass(slots=True)
class CSVIngestionSummary:
    """Audit summary returned by `ReviewIngestionService` containing zero raw PII."""

    total_rows_read: int
    inserted_count: int
    duplicate_skipped_count: int
    empty_skipped_count: int
    pii_redacted_rows: int
    redacted_categories_count: dict[str, int]
    dropped_columns: list[str]
    min_review_date: str | None
    max_review_date: str | None
    storage_mode: str = "postgresql"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_review_date(raw_value: str, *, row_number: int) -> date:
    cleaned = raw_value.strip()
    if not cleaned:
        raise CSVSchemaValidationError(f"Row {row_number}: 'review_date' cannot be empty.")

    # Fast-path ISO date YYYY-MM-DD or ISO datetime YYYY-MM-DDTHH:MM:SS...
    try:
        return date.fromisoformat(cleaned[:10])
    except ValueError:
        pass

    for fmt in ("%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue

    raise CSVSchemaValidationError(
        f"Row {row_number}: invalid 'review_date' format '{cleaned[:24]}' (expected YYYY-MM-DD)."
    )


def _parse_rating(raw_value: str, *, row_number: int) -> int:
    cleaned = raw_value.strip()
    if not cleaned:
        raise CSVSchemaValidationError(f"Row {row_number}: 'rating' cannot be empty.")
    try:
        val = int(float(cleaned))
    except ValueError as exc:
        raise CSVSchemaValidationError(
            f"Row {row_number}: invalid numeric 'rating'."
        ) from exc
    if not (1 <= val <= 5):
        raise CSVSchemaValidationError(
            f"Row {row_number}: 'rating' must be between 1 and 5 (got {val})."
        )
    return val


def compute_external_review_hash(raw_review_id: str, *, fallback_material: str = "") -> str:
    """
    Computes a deterministic 64-char SHA-256 hex digest from `review_id` so raw identifiers
    (or any PII accidentally placed inside a CSV `review_id` column) never touch storage or logs.
    """
    seed = raw_review_id.strip() or fallback_material.strip()
    return hashlib.sha256(f"groww_play_store_review::{seed}".encode("utf-8")).hexdigest()


def build_default_sample_play_store_csv(reference_date: date | None = None) -> str:
    """
    Generates a realistic 24-row Groww Play Store review CSV spanning trailing 7 days
    across key support themes (Fees/Charges, KYC, Payments, Withdrawals, Statements, Orders/UI, Onboarding).
    """
    anchor = reference_date or date.today()
    rows: list[tuple[str, int, str, str, str]] = [
        (
            "gp_rev_101",
            2,
            (anchor - timedelta(days=1)).isoformat(),
            "Exit load deduction on partial mutual fund redemption is confusing; please show exact 1 year free-unit date before selling.",
            "18.4.2",
        ),
        (
            "gp_rev_102",
            2,
            (anchor - timedelta(days=1)).isoformat(),
            "Charged 1% exit load when switching units within 365 days on my direct mutual fund plan without a clear pre-order breakdown.",
            "18.4.2",
        ),
        (
            "gp_rev_103",
            3,
            (anchor - timedelta(days=2)).isoformat(),
            "Where can I see stamp duty of 0.005% and total expense ratio TER deductions separately on my mutual fund purchase order?",
            "18.4.1",
        ),
        (
            "gp_rev_104",
            2,
            (anchor - timedelta(days=2)).isoformat(),
            "DP charges on selling delivery stocks caught me by surprise; show CDSL depository fee clearly on the sell confirmation screen.",
            "18.4.1",
        ),
        (
            "gp_rev_105",
            3,
            (anchor - timedelta(days=3)).isoformat(),
            "Expense ratio changed on my direct growth mutual fund scheme and exit load slab rules are hard to locate on mobile.",
            "18.4.0",
        ),
        (
            "gp_rev_106",
            1,
            (anchor - timedelta(days=3)).isoformat(),
            "Exit load calculation on multiple SIP installments needs a FIFO tax and exit-load free unit counter.",
            "18.4.2",
        ),
        (
            "gp_rev_107",
            1,
            (anchor - timedelta(days=1)).isoformat(),
            "Re-KYC verification has been stuck at KRA validation for 3 days and my monthly SIP purchase got paused.",
            "18.4.2",
        ),
        (
            "gp_rev_108",
            2,
            (anchor - timedelta(days=2)).isoformat(),
            "CKYC status shows pending modification even after uploading fresh address proof in the KYC section.",
            "18.4.1",
        ),
        (
            "gp_rev_109",
            2,
            (anchor - timedelta(days=4)).isoformat(),
            "KYC re-verification prompt keeps appearing when opening mutual fund SIP tab despite KRA verified status.",
            "18.3.9",
        ),
        (
            "gp_rev_110",
            3,
            (anchor - timedelta(days=5)).isoformat(),
            "Signature mismatch during KYC update took two retries; clearer image guidelines would save time.",
            "18.3.9",
        ),
        (
            "gp_rev_111",
            1,
            (anchor - timedelta(days=1)).isoformat(),
            "UPI autopay mandate debited money from bank for monthly SIP, but mutual fund order still says payment pending.",
            "18.4.2",
        ),
        (
            "gp_rev_112",
            2,
            (anchor - timedelta(days=2)).isoformat(),
            "SIP installment missed because NACH mandate limit confirmation link timed out on payment screen.",
            "18.4.2",
        ),
        (
            "gp_rev_113",
            2,
            (anchor - timedelta(days=3)).isoformat(),
            "Netbanking lump-sum payment succeeded before 2:30 PM cut-off, yet same-day NAV allotment shows delayed.",
            "18.4.1",
        ),
        (
            "gp_rev_114",
            3,
            (anchor - timedelta(days=4)).isoformat(),
            "Switching primary bank for UPI autopay SIPs requires setting up a new mandate from scratch.",
            "18.4.0",
        ),
        (
            "gp_rev_115",
            2,
            (anchor - timedelta(days=5)).isoformat(),
            "IPO UPI mandate block remained active two days after non-allotment; faster revoke status sync needed.",
            "18.4.0",
        ),
        (
            "gp_rev_116",
            2,
            (anchor - timedelta(days=2)).isoformat(),
            "Mutual fund redemption placed on Tuesday still awaiting T+2 bank credit without NEFT UTR tracking number.",
            "18.4.2",
        ),
        (
            "gp_rev_117",
            2,
            (anchor - timedelta(days=3)).isoformat(),
            "Groww wallet balance withdrawal after equity T+1 settlement took until next evening to hit my bank.",
            "18.4.1",
        ),
        (
            "gp_rev_118",
            3,
            (anchor - timedelta(days=6)).isoformat(),
            "Liquid fund redemption showed T+1 payout timeline clearly, please add real-time settlement stage tracker.",
            "18.3.8",
        ),
        (
            "gp_rev_119",
            3,
            (anchor - timedelta(days=2)).isoformat(),
            "Capital gains tax statement PDF for FY filing did not group STCG and LTCG grandfathering columns cleanly.",
            "18.4.2",
        ),
        (
            "gp_rev_120",
            3,
            (anchor - timedelta(days=4)).isoformat(),
            "ELSS Section 80C tax proof download button failed on first tap under reports and statements.",
            "18.4.0",
        ),
        (
            "gp_rev_121",
            4,
            (anchor - timedelta(days=5)).isoformat(),
            "CAS consolidated portfolio statement import worked well, just needs faster email export.",
            "18.3.9",
        ),
        (
            "gp_rev_122",
            2,
            (anchor - timedelta(days=1)).isoformat(),
            "NSE stock order book froze briefly at 9:15 AM market open while modifying a limit order.",
            "18.4.2",
        ),
        (
            "gp_rev_123",
            4,
            (anchor - timedelta(days=4)).isoformat(),
            "Clean mutual fund dashboard UI, though watchlist chart refresh lags during peak afternoon hours.",
            "18.4.1",
        ),
        (
            "gp_rev_124",
            3,
            (anchor - timedelta(days=6)).isoformat(),
            "New demat account opening and video onboarding finished in one day, nominee e-sign step lagged once.",
            "18.3.8",
        ),
    ]

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(list(REQUIRED_CSV_COLUMNS))
    for row in rows:
        writer.writerow(list(row))
    return buf.getvalue()


class ReviewIngestionService:
    """
    Play Store CSV Ingestion & Zero-PII Scrubber (`backend/app/loops/weekly_loop/ingestion.py`):
      1. Validates required CSV schema (`review_id`, `rating`, `review_date`, `review_text`, `app_version`).
      2. Drops author, username, email, phone, and any other unapproved columns immediately upon read.
      3. Scrubs PII inline (`PIIMode.SCRUB_INLINE`) row-by-row in memory and asserts 100% Zero-PII output.
      4. Deduplicates via SHA-256 `external_review_hash` and persists only `text_scrubbed` into
         `play_store_reviews` (with automatic offline in-memory fallback when PostgreSQL is offline).
    """

    def __init__(
        self,
        *,
        pii_firewall: PIIFirewall | None = None,
        session_factory: async_sessionmaker[AsyncSession] | Any | None = None,
    ) -> None:
        self._firewall = pii_firewall or get_default_pii_firewall()
        self._session_factory = session_factory

    def parse_and_scrub_csv(
        self,
        csv_content: str | bytes,
    ) -> tuple[list[ScrubbedPlayStoreReview], CSVIngestionSummary]:
        """
        Parses and scrubs Play Store CSV content strictly in memory without persisting raw values.
        Returns deduplicated `ScrubbedPlayStoreReview` records and pre-persistence scan metrics.
        """
        if isinstance(csv_content, bytes):
            decoded = csv_content.decode("utf-8-sig", errors="replace")
        else:
            decoded = csv_content.lstrip("\ufeff")

        if not decoded.strip():
            raise CSVSchemaValidationError("Uploaded Play Store CSV content is empty.")

        reader = csv.DictReader(io.StringIO(decoded))
        if not reader.fieldnames:
            raise CSVSchemaValidationError("Uploaded Play Store CSV has no header row.")

        # Map normalized column names -> raw CSV header key
        raw_headers = [h for h in reader.fieldnames if h is not None]
        normalized_to_raw: dict[str, str] = {}
        dropped_columns: list[str] = []

        for raw_col in raw_headers:
            norm = raw_col.strip().lower().lstrip("\ufeff")
            if norm in _ALLOWED_CSV_COLUMNS_SET and norm not in normalized_to_raw:
                normalized_to_raw[norm] = raw_col
            else:
                # Scrub header name itself before recording in audit summary
                safe_header = self._firewall.scrub(norm or "unnamed_column").sanitized_text
                dropped_columns.append(safe_header)

        missing_cols = [col for col in REQUIRED_CSV_COLUMNS if col not in normalized_to_raw]
        if missing_cols:
            raise CSVSchemaValidationError(
                f"Play Store CSV missing required column(s): {', '.join(missing_cols)}. "
                f"Required schema: {', '.join(REQUIRED_CSV_COLUMNS)}."
            )

        scrubbed_reviews: list[ScrubbedPlayStoreReview] = []
        seen_hashes: set[str] = set()
        total_rows_read = 0
        duplicate_skipped = 0
        empty_skipped = 0
        pii_redacted_rows = 0
        redacted_categories_count: dict[str, int] = {}
        min_dt: date | None = None
        max_dt: date | None = None

        col_id = normalized_to_raw["review_id"]
        col_rating = normalized_to_raw["rating"]
        col_date = normalized_to_raw["review_date"]
        col_text = normalized_to_raw["review_text"]
        col_ver = normalized_to_raw["app_version"]

        for idx, raw_row in enumerate(reader, start=2):
            # Extract ONLY the 5 allowlisted fields; all extra columns (author/username/email) are dropped immediately
            raw_id = str(raw_row.get(col_id) or "")
            raw_rating = str(raw_row.get(col_rating) or "")
            raw_date = str(raw_row.get(col_date) or "")
            raw_text = str(raw_row.get(col_text) or "")
            raw_ver = str(raw_row.get(col_ver) or "")
            raw_row.clear()

            if not any((raw_id.strip(), raw_rating.strip(), raw_date.strip(), raw_text.strip())):
                continue

            total_rows_read += 1

            if not raw_text.strip():
                empty_skipped += 1
                continue

            rating = _parse_rating(raw_rating, row_number=idx)
            review_dt = _parse_review_date(raw_date, row_number=idx)

            # Inline Zero-PII scrubbing on review_text and app_version
            text_scan = self._firewall.scrub(raw_text.strip())
            scrubbed_text = text_scan.sanitized_text

            # Defense-in-depth second verification pass (ensures zero residual PII survives overlapping patterns)
            residual_scan = self._firewall.scan(scrubbed_text)
            if residual_scan.contains_pii:
                second_pass = self._firewall.scrub(scrubbed_text)
                scrubbed_text = second_pass.sanitized_text
                final_verify = self._firewall.scan(scrubbed_text)
                if final_verify.contains_pii:
                    raise PIILeakageException(
                        boundary="play_store_csv_scrubber",
                        field_name="text_scrubbed",
                        categories=final_verify.detected_categories,
                    )

            ver_cleaned = raw_ver.strip()
            app_version: str | None = None
            if ver_cleaned:
                ver_scan = self._firewall.scrub(ver_cleaned)
                app_version = ver_scan.sanitized_text[:64]

            was_redacted = bool(text_scan.contains_pii)
            if was_redacted:
                pii_redacted_rows += 1
                for cat in text_scan.detected_categories:
                    redacted_categories_count[cat.value] = redacted_categories_count.get(cat.value, 0) + 1

            ext_hash = compute_external_review_hash(
                raw_id,
                fallback_material=f"{review_dt.isoformat()}::{rating}::{scrubbed_text}",
            )
            if ext_hash in seen_hashes:
                duplicate_skipped += 1
                continue
            seen_hashes.add(ext_hash)

            if min_dt is None or review_dt < min_dt:
                min_dt = review_dt
            if max_dt is None or review_dt > max_dt:
                max_dt = review_dt

            det_uuid = uuid.uuid5(uuid.NAMESPACE_URL, f"isd:play_store_review:{ext_hash}")
            scrubbed_reviews.append(
                ScrubbedPlayStoreReview(
                    id=det_uuid,
                    external_review_hash=ext_hash,
                    rating=rating,
                    review_date=review_dt,
                    app_version=app_version,
                    text_scrubbed=scrubbed_text,
                    pii_was_redacted=was_redacted,
                    ingested_at=datetime.now(UTC),
                )
            )

        summary = CSVIngestionSummary(
            total_rows_read=total_rows_read,
            inserted_count=len(scrubbed_reviews),
            duplicate_skipped_count=duplicate_skipped,
            empty_skipped_count=empty_skipped,
            pii_redacted_rows=pii_redacted_rows,
            redacted_categories_count=redacted_categories_count,
            dropped_columns=dropped_columns,
            min_review_date=min_dt.isoformat() if min_dt else None,
            max_review_date=max_dt.isoformat() if max_dt else None,
            storage_mode="memory_preview",
        )
        return scrubbed_reviews, summary

    async def ingest_csv(
        self,
        csv_content: str | bytes,
        *,
        session: AsyncSession | None = None,
        memory_reviews: dict[uuid.UUID, ScrubbedPlayStoreReview] | None = None,
    ) -> tuple[list[ScrubbedPlayStoreReview], CSVIngestionSummary]:
        """
        Parses, scrubs, deduplicates via `external_review_hash`, and persists scrubbed Play Store
        reviews into PostgreSQL `play_store_reviews` (or `memory_reviews` when DB is offline).
        """
        parsed_rows, base_summary = self.parse_and_scrub_csv(csv_content)
        if not parsed_rows:
            base_summary.inserted_count = 0
            return [], base_summary

        active_session, owns_session = self._acquire_db_session(session)
        if active_session is not None:
            try:
                candidate_hashes = [r.external_review_hash for r in parsed_rows]
                existing_rows = (
                    await active_session.execute(
                        select(PlayStoreReview).where(
                            PlayStoreReview.external_review_hash.in_(candidate_hashes)
                        )
                    )
                ).scalars().all()
                existing_by_hash = {row.external_review_hash: row for row in existing_rows}

                persisted: list[ScrubbedPlayStoreReview] = []
                inserted_count = 0
                db_dup_skipped = base_summary.duplicate_skipped_count

                for item in parsed_rows:
                    existing = existing_by_hash.get(item.external_review_hash)
                    if existing is not None:
                        db_dup_skipped += 1
                        persisted.append(
                            ScrubbedPlayStoreReview(
                                id=existing.id,
                                external_review_hash=existing.external_review_hash,
                                rating=int(existing.rating),
                                review_date=existing.review_date,
                                app_version=existing.app_version,
                                text_scrubbed=existing.text_scrubbed,
                                pii_was_redacted=bool(existing.pii_was_redacted),
                                ingested_at=existing.ingested_at,
                            )
                        )
                        continue

                    orm_row = PlayStoreReview(
                        id=item.id,
                        external_review_hash=item.external_review_hash,
                        rating=item.rating,
                        review_date=item.review_date,
                        app_version=item.app_version,
                        text_scrubbed=item.text_scrubbed,
                        pii_was_redacted=item.pii_was_redacted,
                        ingested_at=item.ingested_at,
                    )
                    assert_orm_instance_clean(orm_row, firewall=self._firewall)
                    active_session.add(orm_row)
                    persisted.append(item)
                    inserted_count += 1

                if owns_session:
                    await active_session.commit()
                else:
                    await active_session.flush()

                # Mirror into optional memory cache if provided so dual-access reads stay consistent
                if memory_reviews is not None:
                    by_hash = {r.external_review_hash: r.id for r in memory_reviews.values()}
                    for p in persisted:
                        if p.external_review_hash not in by_hash:
                            memory_reviews[p.id] = p

                base_summary.inserted_count = inserted_count
                base_summary.duplicate_skipped_count = db_dup_skipped
                base_summary.storage_mode = "postgresql"
                return persisted, base_summary
            except PIILeakageException:
                if owns_session:
                    await active_session.rollback()
                raise
            except Exception as exc:
                if owns_session:
                    try:
                        await active_session.rollback()
                    except Exception:
                        pass
                logger.info(
                    "PostgreSQL play_store_reviews unavailable (%s); falling back to isolated in-memory review store.",
                    exc.__class__.__name__,
                )
            finally:
                if owns_session:
                    await active_session.close()

        # Offline In-Memory Persistence
        inserted_mem = 0
        mem_dup_skipped = base_summary.duplicate_skipped_count
        final_rows: list[ScrubbedPlayStoreReview] = []
        target_store = memory_reviews if memory_reviews is not None else {}
        existing_hash_map = {r.external_review_hash: r for r in target_store.values()}

        for item in parsed_rows:
            if item.external_review_hash in existing_hash_map:
                mem_dup_skipped += 1
                final_rows.append(existing_hash_map[item.external_review_hash])
            else:
                target_store[item.id] = item
                existing_hash_map[item.external_review_hash] = item
                final_rows.append(item)
                inserted_mem += 1

        base_summary.inserted_count = inserted_mem
        base_summary.duplicate_skipped_count = mem_dup_skipped
        base_summary.storage_mode = "in_memory"
        return final_rows, base_summary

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
            factory = sf() if callable(sf) and not isinstance(sf, async_sessionmaker) else sf
            if callable(factory):
                return factory(), True
        except Exception:
            return None, False
        return None, False


def fetch_live_play_store_csv(
    app_id: str = "com.nextbillion.groww",
    days: int = 28,
    max_reviews: int = 200,
    lang: str = "en",
    country: str = "in",
) -> tuple[str, int]:
    """
    Scrape recent Google Play Store reviews for `app_id` (default: Groww India)
    over the last `days` (default: 28 days / 4 weeks) and serialize them into
    the canonical Zero-PII CSV format (`review_id,date,rating,app_version,text`).
    Author/userName fields are intentionally discarded before CSV serialization.
    """
    from google_play_scraper import Sort, reviews  # type: ignore[import-untyped]

    cutoff = date.today() - timedelta(days=max(1, days))
    result, _ = reviews(
        app_id,
        lang=lang,
        country=country,
        sort=Sort.NEWEST,
        count=max_reviews,
    )

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["review_id", "review_date", "rating", "app_version", "review_text"])
    writer.writeheader()

    kept = 0
    for item in result:
        at_dt = item.get("at")
        if isinstance(at_dt, datetime):
            rev_date = at_dt.date()
        elif isinstance(at_dt, date):
            rev_date = at_dt
        else:
            rev_date = date.today()

        if rev_date < cutoff:
            continue

        content = (item.get("content") or "").strip()
        if not content:
            continue

        rating = item.get("score") or 3
        try:
            rating = max(1, min(5, int(rating)))
        except (TypeError, ValueError):
            rating = 3

        writer.writerow(
            {
                "review_id": str(item.get("reviewId") or ""),
                "review_date": rev_date.isoformat(),
                "rating": str(rating),
                "app_version": str(item.get("reviewCreatedVersion") or item.get("appVersion") or "unknown"),
                "review_text": content,
            }
        )
        kept += 1

    return buf.getvalue(), kept
