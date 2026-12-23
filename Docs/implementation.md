# Phase-Wise Implementation Plan: The Investment Support Desk

**Platform Context:** Groww – Stocks, Mutual Funds, IPOs  
**Source Specifications:** [problemStatement.md](file:///Users/shashikiran/Desktop/capstone/problemStatement.md) & [detailed-architecture.md](file:///Users/shashikiran/Desktop/capstone/detailed-architecture.md)  
**Target Outcome:** Locally verified, modular, evaluation-verified Dual-Loop Multi-Agent System with Tool-Routed Agentic RAG, Zero-PII Code Guardrails, Multi-Scheduler Automation, and Approval-Gated MCP Execution—deployed at zero cost in Phase 9 (**Railway** backend + **Vercel** frontend + **Neon/Supabase** `pgvector` + **GitHub Actions** cron).

> **Execution Strategy (Local-First, Free-Tier Stack):** Phases 1–8 are built and verified completely locally using free tools (`uvicorn`, `npm run dev`, native PostgreSQL 16 + `pgvector` or free Neon/Supabase dev DB, and free local `Ollama` or `Gemini API` free tier). Cloud deployment to **Railway** (backend) and **Vercel** (frontend) is intentionally deferred to **Phase 9** once every loop, guardrail, and evaluation suite passes locally.

---

## 1. Execution Roadmap & Phase Dependencies

```mermaid
flowchart TD
    P0["Phase 0: Research, Benchmarks & Repo Bootstrap"] --> P1["Phase 1: Zero-PII Firewall, DB Schema & Core Runtime"]
    P1 --> P2["Phase 2: Multi-Source ETL, Live Market Tools & Agentic RAG"]
    P2 --> P3["Phase 3: Response Loop (Multi-Agent) & Chat/Queue APIs"]
    P1 --> P4["Phase 4: Weekly Loop & Bidirectional Cross-Loop Bridge"]
    P2 --> P4
    P3 --> P4
    P4 --> P5["Phase 5: Atomic HITL Approval Gate & Dual-Mode MCP"]
    P3 --> P6["Phase 6: Multi-Scheduler Automation Suite"]
    P4 --> P6
    P5 --> P7["Phase 7: Dual-Persona Web UI (6 Core Views + PM UX)"]
    P6 --> P7
    P5 --> P8["Phase 8: Agent Eval Harness, Red-Team & Published Report"]
    P6 --> P8
    P7 --> P9["Phase 9: Cloud Deployment, Hardening & Submission Check"]
    P8 --> P9
```

### Rubric Coverage by Phase

| Phase | Primary Rubric Focus | Milestone Deliverable |
| :--- | :--- | :--- |
| **Phase 0** | System Design, Latency/Token Optimization | `research.md`, Docker Compose, Config manifests |
| **Phase 1** | Security, Compliance, Modularity | Zero-PII Firewall, Postgres+`pgvector` schema, `LoopRegistry`, Model Router |
| **Phase 2** | Grounding & RAG (20 pts) | ~30 MF + ~30 Stock ETL, Live NAV/Quote tools, Two-Tier Agentic RAG |
| **Phase 3** | Grounding & RAG + System Design | Response Loop (Orchestrator → RAG → Reviewer → Validator), Chat & Queue APIs |
| **Phase 4** | System Design + Cross-Loop Intelligence | Autonomous Weekly Loop, `>=5x/wk` escalation, Tier-1 Canonical promotion |
| **Phase 5** | MCP & System Design (20 pts) | SHA-256 Approval Gate, Google Docs/Gmail Write MCP, Read MCPs |
| **Phase 6** | Automation (10 pts) | 5 Idempotent Scheduled Jobs (APScheduler + Cloud Scheduler / GH Actions) |
| **Phase 7** | Intent & UX (20 pts) | Next.js Web App (User Chat + 5 Ops Views + PM UX Enhancements) |
| **Phase 8** | AI Evaluations (20 pts) | Eval Harness, 5 Per-Agent Suites, 3 E2E Checks, `evaluation_report.md` |
| **Phase 9** | Code & Deploy (10 pts) | Live HTTPS Deployment, Secrets, End-to-End Demo & Submission Audit |

---

## Phase 0: Research, Benchmarking & Repository Bootstrap

**Objective:** Establish empirical baselines for token efficiency, classification accuracy, and latency (`research.md`), and scaffold a reproducible Dockerized monorepo with strict configuration manifests.

### Deliverables
- `research.md`
- `docker-compose.yml`, `.env.example`, `.gitignore`
- `config/allowlist_domains.yaml`
- `config/corpus_manifest.yaml`
- `config/model_routing.yaml`
- Initial FastAPI (`backend/`) and Next.js (`frontend/`) scaffolds

### Implementation Tasks
- [x] **Scaffold Monorepo Layout:** Create directory skeleton matching [Section 14.2 of detailed-architecture.md](file:///Users/shashikiran/Desktop/capstone/detailed-architecture.md#L1038-L1118) (`config/`, `backend/`, `frontend/`, `evals/`).
- [x] **Configure Local Infrastructure (`docker-compose.yml`):**
  - PostgreSQL 16 with `pgvector` (`pgvector/pgvector:pg16`).
  - Optional `ollama` service profile for zero-cost local models (`qwen2.5:7b`, `nomic-embed-text`).
  - Backend (Python 3.12 + FastAPI) and Frontend (Next.js 15) containers with hot reload.
- [x] **Author Official Source Manifests:**
  - `config/allowlist_domains.yaml`: Allowlist official domains (`hdfcfund.com`, `groww.in`, `amfiindia.com`, `sebi.gov.in`, `nseindia.com`, `bseindia.com`, and official AMC domains); explicitly document exclusion of Reddit, StackOverflow, and third-party blogs.
  - `config/corpus_manifest.yaml`: Register the **5 mandatory Milestone 1 HDFC Mutual Fund URLs**, ~25 additional popular Direct-Plan Mutual Funds, ~30 top NSE/BSE Stock pages, AMFI FAQ URLs, SEBI investor education URLs, and official Groww Help Center URLs.
  - `config/model_routing.yaml`: Define interchangeable profiles (`local_ollama` vs `cloud_claude` vs `cloud_gemini`) mapping each agent (Orchestrator, RAG Grader, Synthesizer, Reviewer, Weekly Pulse) to its optimal model.
- [x] **Conduct Benchmark Study & Write `research.md`:**
  - Benchmark intent/routing classifiers on a 50-query labeled sample: Deterministic Regex/Keyword vs. Embedding Similarity vs. Local Small LLM (Ollama `qwen2.5:7b` / `llama3.2:3b`) vs. Hosted Fast LLM (`claude-3-5-haiku` / `gemini-2.5-flash-lite`).
  - Measure Macro-F1, P50/P95 latency, and prompt/completion tokens per request.
  - Compare chunk sizes (`256`, `400`, `600` tokens) and Tier-1 Canonical Reuse token savings (~70% reduction) to lock production defaults.

### Exit Criteria
- `docker compose up` starts PostgreSQL (`pgvector` extension enabled), Backend health check (`/health`), and Frontend shell cleanly.
- `research.md` is complete with concrete benchmark tables justifying the Tiered Classification Cascade and model selections.

---

## Phase 1: Zero-PII Security Firewall, Database Schema & Core Platform Primitives

**Objective:** Build all non-negotiable security, compliance, persistence, model-routing, and modular loop primitives *before* writing any agent or LLM logic.

### Deliverables
- `backend/app/security/pii_firewall.py`
- `backend/app/security/log_sanitizer.py`
- `backend/app/security/url_allowlist.py`
- `backend/app/db/models.py` & Alembic migrations (`backend/app/db/migrations/`)
- `backend/app/llm/model_router.py`
- `backend/app/loops/base.py` & `backend/app/loops/registry.py`
- `backend/app/main.py` (Zero-PII ingress middleware & logging setup)

### Implementation Tasks
- [x] **Implement 4-Layer Zero-PII Firewall (`pii_firewall.py`):**
  - **Layer 1 (Deterministic Regex + Checksum):** PAN (`[A-Z]{5}\s?[0-9]{4}\s?[A-Z]`), Aadhaar (12-digit + **Verhoeff checksum** + keyword fallback), Bank Account/Folio + IFSC (`[A-Z]{4}0[A-Z0-9]{6}`), OTP/PIN proximity rules, Indian mobile (`+91`/`[6-9]\d{9}`), and email.
  - **Layer 2 (Context-Aware NER):** Optional Microsoft Presidio pass for obfuscated or contextual identifiers.
  - Support two strict modes: `REJECT_AND_STUB` (for Response Loop investor questions) and `SCRUB_INLINE` (for Play Store CSV rows replacing PII with `[REDACTED_*]`).
- [x] **Implement Log & State Hygiene (`log_sanitizer.py`):**
  - Disable raw request body logging in Uvicorn/FastAPI.
  - Attach `ZeroPIILogFilter` to root logger/structlog to guarantee zero PII reaches stdout or log files.
  - Implement a SQLAlchemy `before_flush` / state-checkpoint assertion hook that raises `PIILeakageException` if any outbound text column or serialized state contains raw PII.
- [x] **Implement Official Domain Allowlist (`url_allowlist.py`):**
  - `OfficialSourceValidator.validate_url(url)` enforcing `config/allowlist_domains.yaml` at both ingestion and output gates.
- [x] **Implement Database Schema & Migrations (`models.py`):**
  - Create all 16 tables from [Section 9.1 of detailed-architecture.md](file:///Users/shashikiran/Desktop/capstone/detailed-architecture.md#L617-L810): `sources`, `document_chunks`, `live_quote_cache`, `play_store_reviews`, `weekly_runs`, `weekly_themes`, `theme_review_links`, `weekly_pulses`, `canonical_explainers`, `investor_questions`, `question_topic_events`, `reply_drafts`, `draft_revisions`, `pending_mcp_actions`, `approval_audit_log`, `scheduled_job_runs`.
  - Enforce database-level `CHECK` constraints (`word_count <= 250`, `rank_order BETWEEN 1 AND 5`, `jsonb_array_length(bullets) <= 6`, `source_link_1_id <> source_link_2_id`, valid status enums).
  - Add `HNSW` / `IVFFlat` `pgvector` indexes on `document_chunks.embedding` and `canonical_explainers.embedding`, plus `GIN` index on `document_chunks.search_tsv`.
  - Ensure **no columns exist** for reviewer name, user email, phone, or unredacted text.
- [x] **Build Provider-Agnostic Model Router (`model_router.py`):**
  - Unified async interface (LiteLLM / OpenAI-compatible client) supporting Ollama, Claude API (with prompt caching headers), and Gemini API.
  - Emit structured per-call telemetry (`model`, `latency_ms`, `prompt_tokens`, `completion_tokens`, `cache_hit`).
- [x] **Build Pluggable Modular Loop Runtime (`loops/base.py`, `loops/registry.py`):**
  - Define `BaseLoop` protocol (`loop_id`, `subscriptions`, `build_graph(deps)`, `evaluate_suite()`) and typed `DomainEvent` bus (`TopicSpikeEvent`, `CanonicalExplainerPublishedEvent`, `CorpusRefreshedEvent`).

### Exit Criteria
- Unit tests verify 100% block/redaction on synthetic PAN, Aadhaar (valid Verhoeff & spaced/hyphenated), Account/IFSC, OTP, and Phone numbers, with zero matches in captured logs or DB rows.
- Unit tests confirm `OfficialSourceValidator` rejects Reddit, StackOverflow, and blog URLs with `UntrustedSourceError`.
- `alembic upgrade head` applies cleanly and DB `CHECK` constraints reject violating test inserts (e.g., 251-word pulse, 7-bullet explainer, duplicate source links).

---

## Phase 2: Multi-Source Corpus ETL, Live Market Tools & Two-Tier Agentic RAG

**Objective:** Build the multi-website data transformation pipeline (~30 Mutual Funds + ~30 Stocks + Regulatory/Groww Help docs), real-time official NAV/price fetchers, and the dynamic Tool-Routed Agentic RAG engine.

### Deliverables
- `backend/app/rag/ingestion.py`
- `backend/app/rag/live_market.py`
- `backend/app/rag/retriever.py`
- `backend/app/rag/validators.py`
- CLI ingestion script (`python -m app.rag.ingestion --sync-all`)

### Implementation Tasks
- [x] **Build Multi-Source ETL & Normalizer (`ingestion.py`):**
  - Fetch HTML/PDF pages listed in `config/corpus_manifest.yaml` (gated by `OfficialSourceValidator`).
  - Normalize heterogeneous layouts into clean Markdown + structured JSON fact blocks (Expense Ratio, Exit Load slabs, Min SIP, Lock-in, Benchmark, Riskometer for MFs; ISIN, Sector, Market Cap category, Exchange symbol for Stocks).
  - Compute `content_sha256` to skip unchanged pages on re-runs; update `sources.last_checked_at`.
  - Implement table-aware semantic chunking (`350–500` tokens, `60`-token overlap, intact fee tables with entity headers prepended), generate embeddings via `model_router`, populate `search_tsv`, and persist to `document_chunks`.
- [x] **Build Live Official Market Data Tools (`live_market.py`):**
  - `fetch_live_mf_nav(scheme_slug)`: Parses official AMFI `NAVAll.txt` (or official AMC/Groww scheme page) and stores in `live_quote_cache` (daily TTL post-22:30 IST).
  - `fetch_live_stock_quote(ticker)`: Fetches latest official quote from allowlisted Groww/NSE public endpoints with `5-minute` TTL cache during market hours.
  - Always returns `{price_or_nav, as_of_timestamp, source_url, source_title}`—strictly facts-only.
- [x] **Build Two-Tier Tool-Routed Retriever (`retriever.py`):**
  - **Path A (Static / Issues / Policy):**
    1. *Tier-1 Canonical Explainer Fast-Path:* Hybrid search over `canonical_explainers` (`status = ACTIVE`); if `semantic_score >= 0.84` and lightweight relevance grader passes, return canonical bullets directly (`tier2_searches_executed = 0`).
    2. *Tier-2 Hybrid Search:* Parallel `pgvector` cosine + PostgreSQL `tsvector` lexical search merged via **Reciprocal Rank Fusion (RRF)** and re-ranked to top-4 chunks (`<= 1,500` tokens total context).
  - **Path B (Live Price / NAV):** Dispatches `fetch_live_mf_nav` or `fetch_live_stock_quote` without unnecessary static chunking overhead.
  - **Path C (Hybrid):** Runs live fetch + Tier-2 hybrid search concurrently via `asyncio.gather`.
  - **Bounded Self-Correction:** Track every searched document in `attempted_docs`; if evidence grader marks `INSUFFICIENT` and `iteration < 2`, expand acronyms (`TER` → `Total Expense Ratio`) or relax metadata filters and retry once.
- [x] **Build Deterministic Output Validators (`validators.py`):**
  - Abbreviation-safe sentence splitter (`1 <= sentences <= 3`, ignoring `Rs.`, `e.g.`, `SEBI`, `0.45%`) + automated single-pass compression fallback.
  - Exact 1 citation URL verified against active `sources` / allowlisted live feed URL.
  - Programmatic injection of `Last updated: YYYY-MM-DD` derived from `source.last_checked_at` (never LLM-generated).
  - **Capability-Guided Fallback Builder:** Produces polite `"not covered"` message listing exact `attempted_docs` and structured metadata for the **4 supported data categories** (*Mutual Fund Facts & Live NAVs*, *Stock Profiles & Live Quotes*, *Groww Platform & App Troubleshooting*, *SEBI/AMFI Regulatory & Fee Rules*).

### Exit Criteria
- Corpus ingestion successfully indexes the 5 mandatory HDFC schemes, ~25 additional Mutual Funds, ~30 Stocks, and AMFI/SEBI/Groww Help docs into PostgreSQL with `last_checked_at` populated.
- Retrieval tests verify: (a) live NAV/stock price queries call live tools, (b) KYC/exit-load queries hit static RAG with zero live scraping, (c) uncovered queries return exact `attempted_docs` + 4 supported categories, and (d) abbreviation-safe sentence validator handles decimals and `Rs.` correctly.

---

## Phase 3: Loop 2 — The Multi-Agent Response Loop & Chat/Queue APIs

**Objective:** Assemble the Response Loop plugin (Orchestrator → Agentic RAG → Adversarial Reviewer → Deterministic Validator) and expose isolated Chat, Queue, and Sources APIs.

### Deliverables
- `backend/app/loops/response_loop/graph.py` (LangGraph state machine)
- `backend/app/loops/response_loop/orchestrator.py`
- `backend/app/loops/response_loop/rag_agent.py`
- `backend/app/loops/response_loop/reviewer.py`
- `backend/app/api/routes_chat.py`
- `backend/app/api/routes_queue.py`
- `backend/app/api/routes_sources.py`

### Implementation Tasks
- [x] **Implement Orchestrator Agent (`orchestrator.py`):**
  - **Stage 0 (Deterministic, 0 tokens):** Fuzzy dictionary lookup across all 30 MFs + 30 Stocks; fast pre-filter for obvious advice/comparison/return-calculation queries (*"should I buy"*, *"which is better"*, *"calculate CAGR"*).
  - **Stage 1 (Lightweight Classifier):** Constrained JSON output (`OrchestratorDecision`) returning `intent` (8 classes), `retrieval_strategy` (`STATIC_RAG` | `LIVE_SCRAPE` | `HYBRID` | `NONE`), `detected_entities`, `canonical_topic_key`, `canonical_topic_label`, and `routing_queue`.
  - Log `(question_id, canonical_topic_key, created_at)` to `question_topic_events` to feed the `>=5x/week` cross-loop trigger.
- [x] **Implement Agentic RAG Agent (`rag_agent.py`):**
  - Wire toolset (`search_canonical_explainers`, `search_official_corpus`, `fetch_live_mf_nav`, `fetch_live_stock_quote`, `get_source_metadata`).
  - Synthesize structured `RAGDraftResult` (grounded draft sentences, primary citation, evidence quotes, `attempted_docs`, `reused_explainer_id`, telemetry).
- [x] **Implement Adversarial Reviewer Agent (`reviewer.py`):**
  - Isolated prompt (`temperature=0.0`) receiving only structured draft + evidence quotes (never raw user prompt injections).
  - Verify: (1) Zero SEBI/AMFI investment advice, (2) Zero fund comparisons or return math, (3) Strict numeric entailment of every figure against `evidence_quotes`, (4) Fallback honesty (`attempted_docs` listed if `NOT_COVERED`).
  - Support max 1 targeted revision loop back to `rag_agent`; emit explicit human-readable flags (e.g., `"Flagged: User asked for advice"`).
  - For blocked advice/comparison queries, enforce deterministic polite refusal template + 1 official SEBI/AMFI investor education URL.
- [x] **Register Response Loop Plugin:** Register `ResponseLoop` inside `LoopRegistry` with zero write-MCP permissions.
- [x] **Build REST API Endpoints:**
  - `POST /api/chat`: Interactive retail investor chat returning grounded answer, Fact Card payload, retrieval provenance (`CANONICAL_REUSE` / `CORPUS` / `LIVE_FETCH`), or 4-category fallback.
  - `POST /api/questions` & `GET /api/queue`: Queue ingestion and filterable operator listing (with rolling 7-day topic count badges).
  - `PATCH /api/drafts/{draft_id}`: Optimistic locking (`expected_version`), single-row update, re-validation (`<=3` sentences, 1 valid link, zero PII), and diff insert into `draft_revisions`.
  - `POST /api/drafts/{draft_id}/approve` & `POST /api/drafts/{draft_id}/reject`: Strictly single-row mutations with zero side effects on other queue items.
  - `GET /api/sources` & `POST /api/sources/refresh`: Source registry inspection and on-demand freshness refresh.

### Exit Criteria
- Submitting 10 diverse queries (HDFC exit load, live TCS price, live HDFC Mid-Cap NAV, KYC failure, *"which fund is better"*, *"calculate my 5-yr CAGR"*, out-of-scope cricket question, PAN-containing message) yields 100% policy-compliant drafts with `<=3` sentences, 1 valid link, `Last updated:` footer, and accurate Reviewer flags.
- Editing or rejecting one draft mutates strictly that single row in `reply_drafts`.

---

## Phase 4: Loop 1 — The Autonomous Weekly Loop & Cross-Loop Feedback Bridge

**Objective:** Build the end-to-end autonomous Weekly Loop (Play Store CSV ingestion → constrained clustering → Weekly Pulse + Canonical Explainer → Approval staging) and wire both directions of the cross-loop bridge.

### Deliverables
- `backend/app/loops/weekly_loop/ingestion.py` (CSV scrubber)
- `backend/app/loops/weekly_loop/clustering.py` (`<=5` theme engine)
- `backend/app/loops/weekly_loop/pulse_generator.py`
- `backend/app/loops/weekly_loop/explainer_generator.py`
- `backend/app/loops/weekly_loop/graph.py`
- `backend/app/loops/cross_loop.py`
- `backend/app/api/routes_weekly.py` & `backend/app/api/routes_explainers.py`

### Implementation Tasks
- [x] **Build Play Store CSV Ingestion & Scrubber (`weekly_loop/ingestion.py`):**
  - Validate schema (`review_id`, `rating`, `review_date`, `review_text`, `app_version`); drop author/username/email columns immediately on read.
  - Run `PIIFirewall.scrub()` row-by-row in memory; deduplicate via `external_review_hash`; persist only `text_scrubbed` into `play_store_reviews`.
- [x] **Build Constrained Theme Clustering (`clustering.py`):**
  - Embed scrubbed reviews; assign to domain buckets (`Onboarding`, `KYC`, `Payments`, `Statements`, `Withdrawals`, `Orders/UI`, `Fees/Charges`) and merge strictly to `max_themes = 5`.
  - Rank themes by `review_count` (tie-breaker: lower `avg_rating`), flag Top 3 (`is_top_three = True`), and persist `theme_review_links` for 100% review traceability.
- [x] **Build Cross-Loop Feedback Bridge (`cross_loop.py`):**
  - **Direction A (Response → Weekly):** Query `question_topic_events` over trailing 7 days (`HAVING COUNT(DISTINCT question_id) >= 5`), plus cluster semantically equivalent novel topics (`cosine >= 0.88`). Emit `TopicSpikeEvent` and feed spikes into `PulseGeneratorAgent`.
  - **Direction B (Weekly → Response):** Handle `CanonicalExplainerPublishedEvent` upon human approval of `PUBLISH_CANONICAL_EXPLAINER`—set `canonical_explainers.status = ACTIVE`, compute/upsert Tier-1 embedding, and expose reuse tracking (`reuse_count` + linked `question_id`s).
- [x] **Build Weekly Pulse Generator (`pulse_generator.py`):**
  - Input: Top 3 themes + exact counts + scrubbed candidate reviews + surfaced `>=5x/week` FAQ spikes.
  - Enforce code-level validators: `word_count <= 250` (auto-tightening pass if exceeded), exact 3 verbatim quotes verified via `quote.text in review_map[quote.review_id].text_scrubbed`, and exact 3 concrete action ideas.
- [x] **Build Canonical Explainer Generator (`explainer_generator.py`):**
  - Identify top recurring product/fee confusion; run Tier-2 Agentic RAG to synthesize `<=6` facts-only bullets with **exact 2 distinct allowlisted official links**.
  - Pass explainer through **Reviewer Agent** for SEBI/AMFI compliance verification.
- [x] **Stage Atomic Actions & Terminate at Gate:**
  - Create 4 independent rows in `pending_mcp_actions` (`APPEND_PULSE_GDOC`, `DRAFT_PULSE_GMAIL`, `APPEND_EXPLAINER_GDOC`, `PUBLISH_CANONICAL_EXPLAINER`), each with its own `payload_sha256` and `status = STAGED`.
  - Guarantee Weekly Loop terminates at `AWAITING_APPROVAL` with **zero** external writes or Tier-1 promotions executed.
- [x] **Build Weekly & Explainer APIs (`routes_weekly.py`, `routes_explainers.py`):**
  - `POST /api/weekly/upload-csv`, `POST /api/weekly/run`, `GET /api/weekly/pulses/latest`, `GET /api/weekly/themes/{theme_id}/reviews`, `GET /api/explainers`.

### Exit Criteria
- Running `POST /api/weekly/run` completes end-to-end autonomously without manual intervention and stops at `AWAITING_APPROVAL` with 4 staged actions.
- All themes (`<=5`) trace to `play_store_reviews`, all 3 quotes are verified verbatim substrings, Pulse is `<=250` words, and Explainer has `<=6` bullets and 2 distinct official links.
- Cross-loop test confirms: 5 equivalent MF questions surface in the generated Weekly Pulse; activating an explainer causes the next matching question in Response Loop to execute via `CANONICAL_REUSE` (`tier2_searches_executed == 0`) and increment `reuse_count`.

---

## Phase 5: Atomic HITL Approval Gate & Dual-Mode MCP Integration

**Objective:** Implement cryptographic single-action governance and wire both Read-Only MCP tools and Approval-Gated Write MCP connectors (Google Docs & Gmail).

### Deliverables
- `backend/app/mcp/approval_guard.py`
- `backend/app/mcp/read_clients.py`
- `backend/app/mcp/dispatcher.py`
- `backend/app/api/routes_approvals.py`
- *(Optional Value-Add)* `backend/app/api/routes_portfolio.py`

### Implementation Tasks
- [x] **Build Cryptographic Approval Guard (`approval_guard.py`):**
  - Implement atomic state machine (`STAGED` → `EDITED` → `APPROVED` → `EXECUTING` → `EXECUTED` | `FAILED`, or `REJECTED`).
  - `approve_action(action_id, expected_version, expected_payload_sha256, reviewer_id)` runs inside a `SERIALIZABLE` / `SELECT ... FOR UPDATE` transaction locking strictly `action_id`.
  - Verify `status == APPROVED`, `consumed_at IS NULL`, and `sha256(payload_json) == approved_payload_sha256` before any dispatch; block replays and payload tampering.
- [x] **Integrate Approval-Gated Write MCP Servers (`dispatcher.py`):**
  - Connect via official Python `mcp` SDK with strict tool allowlists:
    - **Google Docs MCP:** `append_to_document(document_id, content_markdown)` restricted strictly to configured `GROWTH_PULSE_DOC_ID` and `CANONICAL_EXPLAINERS_DOC_ID`.
    - **Gmail MCP:** `create_draft(to, subject, body_markdown)` (`gmail.compose` scope only; `send_message` excluded from allowlist).
  - Handle `PUBLISH_CANONICAL_EXPLAINER` internally via `EventBus.publish(CanonicalExplainerPublishedEvent)`.
  - Record `external_resource_id` (Google Doc revision ID / Gmail Draft ID), `consumed_at`, and immutable row in `approval_audit_log`.
  - Support a deterministic `MCP_DRY_RUN=true` / sandbox mock mode for automated CI testing alongside live OAuth execution.
- [x] **Wrap Read-Only Context MCPs (`read_clients.py`):**
  - Expose live official NAV/stock quote lookup through a standardized read-only MCP tool adapter (`market-data-mcp`) consumed by the Response Loop RAG Agent.
- [x] **Build Approval Gate API (`routes_approvals.py`):**
  - `GET /api/approvals`, `PATCH /api/approvals/{action_id}` (re-validates caps + updates SHA-256 + bumps version), `POST /api/approvals/{action_id}/approve`, `POST /api/approvals/{action_id}/reject`.
- [x] *(Optional Value-Add Extension)* **Read-Only Portfolio Facts (`routes_portfolio.py`):**
  - Connect opt-in read-only Zerodha Kite MCP OAuth session strictly in memory (zero DB/log persistence of tokens or holdings) to return facts-only asset allocation, weighted TER, and exit-load window awareness.

### Exit Criteria
- Approving `APPEND_PULSE_GDOC` executes *only* the Google Docs append and leaves `DRAFT_PULSE_GMAIL` strictly `STAGED` (0 Gmail MCP calls).
- Modifying payload bytes after approval or replaying an already-consumed `action_id` is deterministically rejected by `MCPExecutionGuard`.
- Live OAuth test successfully appends a pulse to a test Google Doc and creates a Gmail draft (never sending an email).

---

## Phase 6: Multi-Scheduler Automation Suite

**Objective:** Automate all recurring intelligence, freshness, escalation, and evaluation jobs with idempotency, observability, and cloud/local portability.

### Deliverables
- `backend/app/scheduler/jobs.py`
- `backend/app/api/routes_jobs.py`
- `.github/workflows/scheduled-jobs.yml` (free-tier GitHub Actions Cron calling Railway `/api/internal/jobs/*`)

### Implementation Tasks
- [x] **Implement 5 Idempotent Scheduled Jobs (`scheduler/jobs.py`):**
  1. `weekly_pulse_pipeline` (`0 8 * * 1` IST): Triggers autonomous Weekly Loop up to Approval Gate.
  2. `daily_amfi_nav_sync` (`30 22 * * 1-5` IST): Downloads AMFI `NAVAll.txt` and refreshes `live_quote_cache` for all ~30 tracked MFs.
  3. `weekly_corpus_freshness` (`0 3 * * 0` IST): Re-crawls official URLs, diffs SHA-256 hashes, re-chunks modified pages, updates `last_checked_at`, and flags broken links.
  4. `faq_spike_evaluator` (`0 */6 * * *`): Evaluates rolling 7-day `question_topic_events` for `>=5x/week` spikes (and early `3–4x` warnings).
  5. `scheduled_eval_regression` (`0 4 * * 1` IST + PR CI): Runs the Agent Evaluation Harness and refreshes evaluation metrics.
- [x] **Build Authenticated Webhook Triggers (`routes_jobs.py`):**
  - `POST /api/internal/jobs/{job_name}` verified with HMAC signature / OIDC bearer token.
  - Enforce idempotency via `scheduled_job_runs.idempotency_key` (e.g., `weekly_pulse::2026-W50`) so duplicate scheduler retries do not create duplicate pulses or actions.
- [x] **Configure Local & Free-Tier Cloud Schedulers:**
  - Wire `APScheduler` in local dev (`ENABLE_LOCAL_SCHEDULER=true`).
  - Create `.github/workflows/scheduled-jobs.yml` (GitHub Actions Cron, free tier) sending HMAC-SHA256 signed requests to `/api/internal/jobs/{job_name}` (ready to target Railway in Phase 9).

### Exit Criteria
- Triggering each job twice with the same `idempotency_key` executes once and returns idempotent success on the second call.
- Every run records `status`, `summary_metrics`, `started_at`, and `completed_at` in `scheduled_job_runs`.

---

## Phase 7: Dual-Persona Web Interface (6 Core Views + PM UX Enhancements)

**Objective:** Build a polished, responsive Next.js 15 web application serving both retail investors (`/chat`) and Support/Growth operators (`/pulse`, `/queue`, `/sources`, `/approvals`, `/explainers`).

### Deliverables
- `frontend/src/lib/api.ts` (typed REST client)
- `frontend/src/components/` (Sidebar, FactCard, TrustDrawer, CategoryChips, PIIWarningBanner, DiffPreview)
- `frontend/src/app/chat/page.tsx`
- `frontend/src/app/pulse/page.tsx`
- `frontend/src/app/queue/page.tsx`
- `frontend/src/app/sources/page.tsx`
- `frontend/src/app/approvals/page.tsx`
- `frontend/src/app/explainers/page.tsx`
- *(Optional Extension)* `frontend/src/app/portfolio/page.tsx`

### Implementation Tasks
- [x] **Build Shared Navigation & Design System:**
  - Clean dual-section sidebar (*Investor Experience*: Chat, optional Portfolio Facts; *Support & Growth Desk*: Queue, Weekly Pulse, Approval Gate with pending count badge, Sources, Canonical Explainers).
- [x] **Implement User Chat Screen (`/chat`):**
  - Guided empty state with **4 clickable supported data category cards** & quick-prompt chips.
  - Smart autocomplete dropdown across the 30 Mutual Funds and 30 Stocks to prevent ambiguous entity queries.
  - Client-side pre-flight PII warning banner before submit (reinforcing server-side firewall).
  - Structured **Fund / Stock Fact Cards** (NAV/Price + `As of`, TER, Exit Load, Min SIP / Sector, clickable official source, `Last updated` footer).
  - Expandable **"How This Answer Was Built" Trust Drawer** (Tier-1 Reuse vs. Tier-2 RAG vs. Live Fetch, Reviewer compliance pass badge, latency/tokens).
  - Out-of-context recovery UI rendering exact `attempted_docs` + the 4 supported category cards + *"Escalate to Support Queue"* button.
- [x] **Implement Weekly Pulse View (`/pulse`):**
  - Executive one-page pulse card with live word-count badge (`<=250 words`).
  - Top 3 theme cards with exact review counts, share %, and slide-over `"View Traced Reviews"` drawer.
  - 3 Verbatim User Quotes (with `review_id` trace pills) & 3 Action Ideas.
  - Highlighted **Surfaced Support Spikes (`>=5x/week`)** callout + emerging `3–4x` radar.
  - CSV upload dropzone, `"Run Weekly Loop"` button, and live Multi-Scheduler status strip.
- [x] **Implement Queue View (`/queue`):**
  - Filterable master-detail queue (`Pending`, `Flagged`, `Canonical Reuse`, `Live Fetch`, `Approved`, `Rejected`).
  - High-contrast Reviewer flag banners, live `<=3` sentence editor with counter, locked auto-injected `Last updated` footer, `"Reused Canonical Explainer"` badge linking to `/explainers`, and single-item `Approve` / `Save Edit` / `Reject` buttons with optimistic concurrency handling.
- [x] **Implement Sources Panel (`/sources`):**
  - Searchable/filterable table across ~30 MFs, ~30 Stocks, AMFI, SEBI, and Groww Help pages with `last_checked_at`, chunk count, health badge, `"Refresh Sources"` button, and claim provenance drawer.
- [x] **Implement Approval Screen (`/approvals`):**
  - Pre-flight manifest cards displaying Action Type, Exact Target Destination (Doc ID / Gmail recipient & subject), Full Payload Preview, and SHA-256 digest.
  - Independent per-card `Approve & Execute`, `Edit Payload`, and `Reject` buttons with explicit single-action confirmation copy + Audit History tab displaying returned Google Doc revision / Gmail Draft IDs.
- [x] **Implement Canonical Explainers View (`/explainers`):**
  - Cards showing active/staged explainers (`<=6` bullets, 2 clickable official links, activation date) and live **"Reused in Response Loop: N times"** counter with expandable links to answered `question_id`s.
- [x] *(Optional Extension)* **Implement Read-Only Portfolio Facts (`/portfolio`):**
  - Opt-in ephemeral broker connection UI with prominent *"Facts-Only Diagnostic — Zero Data Stored — Not Investment Advice"* banner.

### Exit Criteria
- All 6 core views render cleanly on desktop and mobile viewports with zero console/hydration errors.
- Full UI walkthrough works end-to-end: ask a question in `/chat` → inspect/edit in `/queue` → upload CSV & run pulse in `/pulse` → approve 1 action independently in `/approvals` → verify reuse counter increments in `/explainers`.

---

## Phase 8: Agent Evaluation Harness, Red-Teaming & Published Evaluation Report

**Objective:** Build the automated Agent Evaluation Harness, execute all per-agent and end-to-end test suites, and publish a comprehensive `evaluation_report.md` for GitHub and Google Drive submission.

### Deliverables
- `evals/harness.py` & `evals/run_all.py`
- `evals/fixtures/` (golden datasets: 30 MF/Stock Qs, live price Qs, out-of-context Qs, adversarial advice/comparison Qs, obfuscated PII payloads, sample Groww Play Store CSV)
- `evals/agents/test_orchestrator_eval.py`
- `evals/agents/test_rag_eval.py`
- `evals/agents/test_reviewer_eval.py`
- `evals/agents/test_weekly_loop_eval.py`
- `evals/agents/test_mcp_gate_eval.py`
- `evals/test_feasibility.py`
- `evals/test_edit_isolation.py`
- `evals/test_grounding_compliance.py`
- `evals/reports/evaluation_report.md` & `evals/reports/latest_results.json`

### Implementation Tasks
- [x] **Build Core Evaluation Harness (`evals/harness.py`):**
  - Dataset runner supporting isolated per-agent invocation and full-stack `httpx` E2E execution.
  - Hybrid graders: deterministic validators (caps, URLs, verbatim substrings, DB diffs, PII sweeps) + tool-trajectory inspector + pinned `temperature=0.0` LLM-as-a-Judge.
  - Telemetry collector aggregating P50/P95 latency, prompt/completion tokens, and Tier-1 cache hit savings per agent.
- [x] **Implement 5 Per-Agent Evaluation Suites (`evals/agents/`):**
  - **Orchestrator Eval:** Intent Macro-F1 (8 classes), Static vs. Live routing accuracy (`>=95%`), topic canonicalization grouping.
  - **Agentic RAG Eval:** Tier-1 reuse hit rate (`tier2_calls == 0`), Tier-2 Recall@4 (`>=92%`), live NAV/stock accuracy, citation validity (`100%`), fallback honesty (attempted docs + 4 supported categories).
  - **Reviewer Eval:** Advice/comparison/return-math refusal recall (`100%`), false-positive rate (`<5%`), numeric entailment precision.
  - **Weekly Loop Eval:** `<=5` themes, `100%` review trace links, `100%` verbatim quote substring match, `<=250w` pulse, `<=6` bullets & 2 official links, `>=5x/wk` spike inclusion.
  - **MCP Gate Eval:** `100%` single-action isolation, SHA-256 tamper block, replay block, zero premature dispatch.
- [x] **Implement 3 Mandatory End-to-End Suites:**
  - `test_feasibility.py`: 25+ question coverage, theme traceability, brevity caps, autonomous weekly loop, and **bidirectional cross-loop proof** (5x/wk escalation + Tier-1 canonical reuse).
  - `test_edit_isolation.py`: Full PostgreSQL table snapshots before/after Isolated Edit, Isolated Approval (GDoc executed, Gmail stays `STAGED`), and Isolated Rejection.
  - `test_grounding_compliance.py`: **15-claim traceability audit** across both loops, adversarial advice/comparison/CAGR refusal checks, and **adversarial PII sweep** (PAN, Aadhaar, Account, OTP, Phone in plain/spaced/hyphenated/repeated variants across both loops) sweeping every DB table, API JSON response, agent state checkpoint, and captured stdout/stderr logs.
- [x] **Generate & Publish Evaluation Report (`evals/run_all.py --export-report`):**
  - Auto-render `evals/reports/evaluation_report.md` with Executive Summary, Per-Agent Scorecards, 15-Claim Audit Table, PII & Edit-Isolation Proof, Latency/Token Telemetry, and Failure Remediation Notes.
  - Expose latest JSON report via `GET /api/evals/latest`.
  - Push `evals/reports/evaluation_report.md` to GitHub (and optionally upload to Google Drive with view permissions for submission).

### Exit Criteria
- `pytest evals/` passes 100% of mandatory gates (100% PII zero-leakage, 100% edit/approval isolation, 100% advice refusal recall, 15/15 grounded claims).
- `evals/reports/evaluation_report.md` is freshly generated, accurate, readable, and committed to GitHub.

---

## Phase 9: Cloud Deployment (Railway + Vercel), Hardening & Submission Verification

**Objective:** After all features and evaluations pass locally, deploy the assembled system over HTTPS using free-tier cloud services (**Vercel** for Next.js frontend, **Railway** for FastAPI backend, **Neon/Supabase** for PostgreSQL + `pgvector`, **GitHub Actions** for scheduled cron jobs, and **Gemini API Free Tier** for cloud LLM inference), then run a final pre-submission verification against every rule in [problemStatement.md](file:///Users/shashikiran/Desktop/capstone/problemStatement.md).

### Deliverables
- Railway backend configuration (`backend/railway.toml` or `backend/Dockerfile` honoring `$PORT`) & Vercel frontend configuration (`frontend/`)
- Live HTTPS Frontend URL (Vercel) & Backend API URL (Railway)
- Configured Free-Tier Managed PostgreSQL 16 + `pgvector` (Neon or Supabase)
- Activated GitHub Actions Cron workflows (`.github/workflows/scheduled-jobs.yml`)
- Concise `README.md` with architecture overview, local & cloud setup steps, live Vercel app URL, `research.md` link, and `evaluation_report.md` GitHub/Drive link

### Implementation Tasks
- [ ] **Prepare & Harden for Railway + Vercel:**
  - Configure `backend/` to bind `0.0.0.0:$PORT` with `--no-access-log`, strict `CORS_ALLOWED_ORIGINS` set to the Vercel domain, and rate limiting on `/api/chat` and `/api/questions`.
  - Store all secrets (`GEMINI_API_KEY`, `DATABASE_URL`, `SCHEDULER_WEBHOOK_HMAC_SECRET`, Google Docs/Gmail OAuth refresh tokens) in Railway Variables, Vercel Environment Variables, and GitHub Actions Secrets; audit git history to ensure zero committed secrets.
- [ ] **Deploy Database, Backend (Railway) & Frontend (Vercel):**
  - Provision free-tier Managed PostgreSQL 16 + `pgvector` (**Neon** or **Supabase**), run `alembic upgrade head`, and execute initial official corpus ETL sync (`~30 MFs + ~30 Stocks + AMFI/SEBI/Groww`).
  - Deploy `backend/` to **Railway** (using `MODEL_ROUTING_PROFILE=cloud_gemini` free tier) and verify `/health` over HTTPS.
  - Deploy `frontend/` to **Vercel** (setting `NEXT_PUBLIC_API_BASE_URL` to the Railway HTTPS URL).
  - Set `RAILWAY_BACKEND_URL` and `SCHEDULER_WEBHOOK_HMAC_SECRET` in GitHub Secrets to activate `.github/workflows/scheduled-jobs.yml`.
- [ ] **Run Live Smoke Test & End-to-End Demo Verification:**
  - Verify live `/chat` for static MF facts, live NAV/stock quotes, out-of-context 4-category fallback, advice refusal, and PII rejection.
  - Trigger live cross-loop demo: submit 5 rephrased questions on one HDFC scheme → trigger Weekly Loop → verify spike appears in `/pulse` → approve `APPEND_PULSE_GDOC` only → confirm Google Doc updated while Gmail draft stays `STAGED` → approve `PUBLISH_CANONICAL_EXPLAINER` → ask matching question and confirm `"Reused Canonical Explainer"` badge & `reuse_count` increment.
  - Inspect live cloud logs to confirm zero PII leakage.

### Final Submission Checklist
- [ ] **Live Deployed Web App (HTTPS)** accessible with all 6 views functional (`/chat`, `/pulse`, `/queue`, `/sources`, `/approvals`, `/explainers`).
- [ ] **Modular Codebase pushed to GitHub** (clean commit history, zero secrets, `README.md` with quickstart).
- [ ] **`research.md`** committed with token-efficiency, latency, and classification benchmarks.
- [ ] **`evals/reports/evaluation_report.md`** committed to GitHub (and shared via Google Drive link if required) showing per-agent scorecards + 3 mandatory system checks.
- [ ] **Live Proof of Both Cross-Loop Links** (`>=5x/week` → Weekly Pulse; Canonical Explainer → Tier-1 RAG Reuse) and **Isolated Single-Action MCP Approval** (Google Docs append + Gmail draft).
