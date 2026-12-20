/**
 * Typed REST client for The Investment Support Desk backend (FastAPI).
 *
 * Every shape here mirrors the JSON actually returned by `backend/app/api/routes_*.py`.
 * All calls go through `request()` which normalizes FastAPI error payloads
 * (`detail` may be a string or a `{ message, pii_blocked, ... }` object) into `ApiError`.
 */

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

/* -------------------------------------------------------------------------- */
/* Errors                                                                     */
/* -------------------------------------------------------------------------- */

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  readonly piiBlocked: boolean;

  constructor(status: number, message: string, detail: unknown, piiBlocked = false) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.piiBlocked = piiBlocked;
  }

  get isConflict(): boolean {
    return this.status === 409;
  }

  get isNotFound(): boolean {
    return this.status === 404;
  }

  get isNetwork(): boolean {
    return this.status === 0;
  }
}

function extractErrorMessage(body: unknown, fallback: string): { message: string; pii: boolean } {
  if (!body || typeof body !== "object") return { message: fallback, pii: false };
  const record = body as Record<string, unknown>;
  const pii = record.pii_blocked === true;
  const detail = record.detail;
  if (typeof detail === "string") return { message: detail, pii };
  if (Array.isArray(detail)) {
    // FastAPI / Pydantic validation errors
    const msgs = detail
      .map((d) => (d && typeof d === "object" ? String((d as Record<string, unknown>).msg ?? "") : ""))
      .filter(Boolean);
    return { message: msgs.join("; ") || fallback, pii };
  }
  if (detail && typeof detail === "object") {
    const d = detail as Record<string, unknown>;
    const msg = typeof d.message === "string" ? d.message : fallback;
    const reason = typeof d.reason === "string" ? ` (${d.reason})` : "";
    return { message: `${msg}${reason}`, pii: pii || d.pii_blocked === true };
  }
  return { message: fallback, pii };
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  headers.set("Accept", "application/json");

  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${path}`, { ...init, headers, cache: "no-store" });
  } catch {
    const message =
      process.env.NODE_ENV === "production"
        ? "Backend service is temporarily unreachable. Please retry in a few seconds."
        : `Cannot reach the backend at ${API_BASE_URL}. Start it with \`uvicorn app.main:app --reload\`.`;
    throw new ApiError(0, message, null);
  }

  const text = await res.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }

  if (!res.ok) {
    const { message, pii } = extractErrorMessage(body, `${res.status} ${res.statusText}`);
    throw new ApiError(res.status, message, body, pii);
  }
  return body as T;
}

function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** Broadcasts that server-side counts changed (sidebar badge, etc. listen for it). */
export const COUNTS_CHANGED_EVENT = "isd:counts-changed";
export function notifyCountsChanged(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(COUNTS_CHANGED_EVENT));
}

/* -------------------------------------------------------------------------- */
/* Shared                                                                     */
/* -------------------------------------------------------------------------- */

export interface SupportedCategory {
  category_id: string;
  label: string;
  description: string;
  example_prompts: string[];
}

export interface BackendHealth {
  status: string;
  service: string;
  version: string;
  environment: string;
  database: { connected: boolean; pgvector_enabled: boolean; detail?: string };
  manifests: {
    allowed_hosts_count: number;
    verified_urls_count: number;
    mutual_funds_count: number;
    milestone_1_hdfc_count: number;
    stocks_count: number;
    regulatory_docs_count: number;
    platform_support_docs_count: number;
    supported_categories_count: number;
    active_routing_profile: string;
    available_routing_profiles: string[];
  };
  governance_caps: {
    max_reply_sentences: number;
    max_weekly_pulse_words: number;
    max_explainer_bullets: number;
    max_weekly_themes: number;
    faq_spike_weekly_threshold: number;
  };
}

/* -------------------------------------------------------------------------- */
/* Investor Chat                                                              */
/* -------------------------------------------------------------------------- */

export type RetrievalMode =
  | "CANONICAL_REUSE"
  | "CORPUS"
  | "LIVE_FETCH"
  | "HYBRID"
  | "REFUSAL"
  | "FALLBACK"
  | "PII_BLOCKED";

export type CoverageStatus =
  | "COVERED_CORPUS"
  | "COVERED_LIVE_FETCH"
  | "COVERED_CANONICAL"
  | "NOT_COVERED"
  | string;

export interface Citation {
  source_id: string | null;
  title: string;
  url: string;
  last_updated: string;
  last_updated_footer: string;
}

export interface MutualFundFactCard {
  asset_type: "MUTUAL_FUND";
  entity_slug: string;
  title: string;
  amc_name?: string | null;
  category?: string | null;
  amfi_scheme_code?: string | null;
  latest_nav?: number | null;
  as_of?: string | null;
  expense_ratio_direct?: string | null;
  exit_load?: string | null;
  min_sip_inr?: number | null;
  lock_in_period?: string | null;
  benchmark_index?: string | null;
  riskometer?: string | null;
  citation_url: string;
  citation_title: string;
  last_updated: string;
}

export interface StockFactCard {
  asset_type: "STOCK";
  entity_slug: string;
  title: string;
  ticker_nse?: string | null;
  bse_code?: string | null;
  isin?: string | null;
  sector?: string | null;
  market_cap_category?: string | null;
  latest_price?: number | null;
  as_of?: string | null;
  settlement_cycle?: string | null;
  citation_url: string;
  citation_title: string;
  last_updated: string;
}

export type FactCardData = MutualFundFactCard | StockFactCard;

export interface ToolCall {
  tool_name: string;
  arguments: Record<string, unknown>;
  status: string;
  result_summary?: string | null;
}

export interface AgentTelemetry {
  stage?: string;
  latency_ms?: number;
  retrieval_latency_ms?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  cache_hit?: boolean;
  backend?: string;
  synthesis_backend?: string;
  total_context_tokens?: number;
}

export interface RetrievalProvenance {
  retrieval_mode: RetrievalMode;
  coverage_status: CoverageStatus;
  intent: string;
  classification_stage: string;
  retrieval_strategy: string;
  canonical_topic_key: string;
  canonical_topic_label: string;
  topic_question_count_7d: number;
  is_faq_spike: boolean;
  is_emerging_spike: boolean;
  reused_explainer_id: string | null;
  reused_explainer_title: string | null;
  tier2_searches_executed: number;
  live_calls_executed: number;
  retrieval_iterations: number;
  routing_queue: string;
  internal_routing_note: string;
  reviewer_verdict: string;
  reviewer_passed: boolean;
  reviewer_flags: string[];
  tool_calls: ToolCall[];
  telemetry: {
    total_latency_ms: number;
    total_prompt_tokens: number;
    total_completion_tokens: number;
    revision_loops_executed: number;
    orchestrator: AgentTelemetry;
    rag_agent: AgentTelemetry;
    reviewer: AgentTelemetry;
  };
}

export interface ChatResponse {
  question_id: string | null;
  draft_id: string | null;
  sanitized_question: string;
  pii_blocked: boolean;
  detected_pii_categories: string[];
  answer: string;
  formatted_reply: string;
  sentences: string[];
  sentence_count: number;
  citation: Citation | null;
  fact_card: FactCardData | null;
  attempted_docs: string[];
  supported_categories: SupportedCategory[];
  retrieval_provenance: RetrievalProvenance;
  status?: string;
  version?: number;
  created_at?: string;
}

export interface TrackedEntity {
  asset_type: "MUTUAL_FUND" | "STOCK";
  entity_slug: string;
  title: string;
  aliases: string[];
  category?: string | null;
  amc_name?: string | null;
  amfi_scheme_code?: string | null;
  milestone_1_mandatory?: boolean;
  ticker_nse?: string | null;
  bse_code?: string | null;
  isin?: string | null;
  sector?: string | null;
}

export interface EntitiesResponse {
  entities: TrackedEntity[];
  total_matched: number;
  supported_data_categories: SupportedCategory[];
}

/* -------------------------------------------------------------------------- */
/* Support Queue                                                              */
/* -------------------------------------------------------------------------- */

export type QueuePreset =
  | "all"
  | "pending"
  | "flagged"
  | "canonical_reuse"
  | "live_fetch"
  | "approved"
  | "rejected";

export interface QueueItem {
  draft_id: string;
  question_id: string;
  sanitized_question: string;
  pii_blocked: boolean;
  intent: string;
  canonical_topic_key: string;
  canonical_topic_label: string;
  topic_question_count_7d: number;
  is_faq_spike: boolean;
  is_emerging_spike: boolean;
  draft_text: string;
  formatted_reply: string;
  sentence_count: number;
  citation_source_id: string | null;
  citation_url: string;
  citation_title: string;
  last_updated: string;
  last_updated_footer: string;
  internal_routing_note: string;
  retrieval_mode: RetrievalMode;
  reused_explainer_id: string | null;
  reused_explainer_title: string | null;
  tier2_searches_executed: number;
  reviewer_flags: string[];
  attempted_docs: string[];
  status: "PENDING_REVIEW" | "APPROVED" | "REJECTED" | string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface DraftRevision {
  revision_id: string;
  version: number;
  previous_text: string;
  new_text: string;
  editor_id: string;
  edited_at: string;
}

export interface DraftDetail extends QueueItem {
  revisions: DraftRevision[];
}

export interface QueueCounts {
  total: number;
  pending: number;
  flagged: number;
  canonical_reuse: number;
  live_fetch: number;
  approved: number;
  rejected: number;
}

export interface QueueListResponse {
  items: QueueItem[];
  total_filtered: number;
  counts: QueueCounts;
  limit: number;
  offset: number;
}

/* -------------------------------------------------------------------------- */
/* Weekly Loop                                                                */
/* -------------------------------------------------------------------------- */

export interface WeeklyTheme {
  theme_id: string;
  theme_name: string;
  domain_buckets: string[];
  review_count: number;
  pct_of_total: number;
  avg_rating: number;
  rank_order: number;
  is_top_three: boolean;
  summary: string;
  linked_review_ids: string[];
}

export interface VerbatimQuote {
  review_id: string;
  text: string;
  theme_name: string;
  rating: number;
  review_date: string;
}

export interface ActionIdea {
  title: string;
  action: string;
  owner: string;
  theme_name: string;
}

export interface FAQSpike {
  canonical_topic_key: string;
  canonical_topic_label: string;
  question_count_7d: number;
  sample_question_ids: string[];
  sample_questions: string[];
  merged_topic_keys: string[];
  is_emerging_warning: boolean;
  window_days: number;
}

export interface WeeklyPulse {
  pulse_markdown: string;
  word_count: number;
  max_words: number;
  top_themes: WeeklyTheme[];
  verbatim_quotes: VerbatimQuote[];
  action_ideas: ActionIdea[];
  surfaced_faq_spikes: FAQSpike[];
  emerging_faq_spikes: FAQSpike[];
  tightening_applied: boolean;
  telemetry: AgentTelemetry;
}

export interface ExplainerSourceLink {
  source_id: string;
  title: string;
  url: string;
  last_checked_at: string;
  authority_type: string;
}

export interface CanonicalExplainer {
  explainer_id: string;
  weekly_run_id: string | null;
  topic_key: string;
  topic_title: string;
  bullets: string[];
  bullet_count: number;
  source_links: ExplainerSourceLink[];
  status: "ACTIVE" | "STAGED" | "REJECTED" | "ARCHIVED" | string;
  reuse_count: number;
  linked_question_ids: string[];
  created_at: string;
  activated_at: string | null;
  compliance_notes?: string | null;
}

export type ActionType =
  | "APPEND_PULSE_GDOC"
  | "DRAFT_PULSE_GMAIL"
  | "APPEND_EXPLAINER_GDOC"
  | "PUBLISH_CANONICAL_EXPLAINER";

export interface StagedActionManifest {
  action_id: string;
  weekly_run_id: string | null;
  action_type: ActionType;
  target_destination: string;
  payload_json: Record<string, unknown>;
  payload_sha256: string;
  approved_payload_sha256: string | null;
  status: string;
  version: number;
  external_resource_id: string | null;
  created_at: string;
  approved_at: string | null;
  consumed_at: string | null;
}

export interface WeeklyRunResult {
  weekly_run_id: string;
  storage_mode: string;
  week_start: string;
  week_end: string;
  status: string;
  trigger_type: string;
  started_at: string;
  completed_at: string | null;
  total_reviews_analyzed: number;
  themes: WeeklyTheme[];
  top_themes: WeeklyTheme[];
  pulse: WeeklyPulse | null;
  staged_explainer: CanonicalExplainer | null;
  staged_actions: StagedActionManifest[];
  telemetry?: Record<string, unknown>;
}

export interface CsvUploadResult {
  total_rows_read: number;
  inserted_count: number;
  duplicate_skipped_count: number;
  empty_skipped_count: number;
  pii_redacted_rows: number;
  redacted_categories_count: Record<string, number>;
  dropped_columns: string[];
  min_review_date: string | null;
  max_review_date: string | null;
  storage_mode: string;
}

export interface TracedReview {
  review_id: string;
  external_review_hash: string;
  rating: number;
  review_date: string;
  app_version: string | null;
  text_scrubbed: string;
  pii_was_redacted: boolean;
  ingested_at: string;
}

export interface ThemeReviewsResponse {
  theme: Omit<WeeklyTheme, "domain_buckets" | "linked_review_ids"> & { weekly_run_id: string };
  total_reviews: number;
  limit: number;
  offset: number;
  reviews: TracedReview[];
}

/* -------------------------------------------------------------------------- */
/* Approvals                                                                  */
/* -------------------------------------------------------------------------- */

export interface AuditEntry {
  audit_id: string;
  action_id: string;
  event_type: string;
  actor_id: string;
  payload_sha256: string | null;
  external_ref: string | null;
  created_at: string;
  action_type?: ActionType;
  target_destination?: string;
}

export interface ApprovalAction extends StagedActionManifest {
  action_label: string;
  payload_preview: string;
  is_terminal: boolean;
  can_edit: boolean;
  can_approve: boolean;
  can_reject: boolean;
  audit_trail: AuditEntry[];
}

export interface ApprovalCounts {
  total: number;
  pending: number;
  staged: number;
  edited: number;
  approved: number;
  executing: number;
  executed: number;
  failed: number;
  rejected: number;
}

export interface ApprovalsListResponse {
  storage_mode: string;
  mcp_dry_run: boolean;
  items: ApprovalAction[];
  total_filtered: number;
  counts: ApprovalCounts;
  audit_history: AuditEntry[];
  limit: number;
  offset: number;
}

export interface McpStatus {
  mcp_dry_run: boolean;
  google_docs_mcp: {
    allowlisted_tools: string[];
    discovered_tools: string[];
    allowed_document_ids: string[];
  };
  gmail_mcp: {
    allowlisted_tools: string[];
    excluded_tools: string[];
    discovered_tools: string[];
    allowed_recipients: string[];
  };
}

/* -------------------------------------------------------------------------- */
/* Explainers, Sources, Jobs, Portfolio                                       */
/* -------------------------------------------------------------------------- */

export interface ExplainersListResponse {
  storage_mode: string;
  items: CanonicalExplainer[];
  total_filtered: number;
  counts: {
    total: number;
    active: number;
    staged: number;
    rejected: number;
    archived: number;
    total_reuses: number;
  };
  limit: number;
  offset: number;
}

export type SourceHealth = "HEALTHY" | "AGING" | "STALE" | "INACTIVE";

export interface OfficialSource {
  source_id: string;
  manifest_source_id?: string;
  title: string;
  url: string;
  authority_type: string;
  asset_type: "MUTUAL_FUND" | "STOCK" | "REGULATORY" | "PLATFORM_SUPPORT" | string;
  entity_slug: string | null;
  last_checked_at: string;
  is_active: boolean;
  health_status: SourceHealth;
  chunk_count: number;
  cited_draft_count: number;
  content_sha256: string | null;
}

export interface SourcesListResponse {
  storage_mode: string;
  total_sources: number;
  total_filtered: number;
  total_chunks: number;
  by_asset_type: Record<string, number>;
  by_authority_type: Record<string, number>;
  sources: OfficialSource[];
}

export interface SourcesRefreshResponse {
  storage_mode: string;
  total_manifest_sources: number;
  inserted_sources: number;
  updated_sources: number;
  unchanged_sources: number;
  total_chunks_written: number;
  last_checked_at: string;
  updated_source_ids: string[];
  failed_urls?: string[];
}

export interface JobSpec {
  job_name: string;
  cron: string;
  timezone: string;
  description: string;
  current_idempotency_key: string;
}

export interface JobRun {
  run_id: string;
  job_name: string;
  idempotency_key: string;
  status: "RUNNING" | "SUCCEEDED" | "FAILED" | "SKIPPED_IDEMPOTENT" | string;
  summary_metrics: Record<string, unknown> | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface PortfolioFactsResponse {
  disclaimer: string;
  zero_persistence_verified: boolean;
  advice_refused: boolean;
  session_mode?: string;
  total_portfolio_value_inr?: number;
  asset_allocation?: Record<string, { value_inr: number; weight_pct: number }>;
  equity_sector_concentration?: Array<{
    sector: string;
    value_inr: number;
    share_of_direct_equity_pct: number;
    share_of_total_portfolio_pct: number;
  }>;
  mutual_fund_ter_summary?: {
    total_mf_value_inr: number;
    weighted_average_ter_pct: number;
    estimated_annual_ter_cost_inr: number;
    direct_plan_share_pct: number;
    regular_plan_share_pct: number;
    schemes_analyzed: number;
  };
  exit_load_windows?: Array<{
    scheme_slug: string;
    scheme_title: string;
    plan_type: string;
    current_value_inr: number;
    expense_ratio_pct: number;
    official_exit_load_rule: string;
    holding_days: number;
    required_window_days: number;
    days_remaining_to_free_exit: number;
    window_status: string;
    official_source_url: string;
  }>;
  official_educational_reference?: { title: string; url: string };
  refusal_message?: string;
  reviewer_flags?: string[];
}

/* -------------------------------------------------------------------------- */
/* Endpoint functions                                                         */
/* -------------------------------------------------------------------------- */

export const api = {
  // System
  health: () => request<BackendHealth>("/health"),

  // Investor chat
  chat: (question: string, recordInQueue = true) =>
    request<ChatResponse>("/api/chat", {
      method: "POST",
      body: JSON.stringify({ question, record_in_queue: recordInQueue }),
    }),
  entities: (q = "", limit = 100) =>
    request<EntitiesResponse>(`/api/chat/entities${qs({ q, limit })}`),

  // Queue & drafts
  submitQuestion: (question: string) =>
    request<DraftDetail>("/api/questions", {
      method: "POST",
      body: JSON.stringify({ question }),
    }),
  queue: (preset: QueuePreset = "all", limit = 200) =>
    request<QueueListResponse>(`/api/queue${qs({ filter: preset === "all" ? undefined : preset, limit })}`),
  draft: (draftId: string) => request<DraftDetail>(`/api/drafts/${draftId}`),
  editDraft: (
    draftId: string,
    body: { draft_text: string; expected_version: number; citation_url?: string | null; editor_id?: string },
  ) =>
    request<QueueItem>(`/api/drafts/${draftId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  approveDraft: (draftId: string, expectedVersion: number) =>
    request<QueueItem>(`/api/drafts/${draftId}/approve`, {
      method: "POST",
      body: JSON.stringify({ expected_version: expectedVersion }),
    }),
  rejectDraft: (draftId: string, expectedVersion: number) =>
    request<QueueItem>(`/api/drafts/${draftId}/reject`, {
      method: "POST",
      body: JSON.stringify({ expected_version: expectedVersion }),
    }),

  // Weekly loop
  uploadCsv: (csvContent: string, filename?: string) =>
    request<CsvUploadResult>("/api/weekly/upload-csv", {
      method: "POST",
      body: JSON.stringify({ csv_content: csvContent, filename: filename ?? null }),
    }),
  scrapePlayStore: (opts: { app_id?: string; days?: number; max_reviews?: number } = {}) =>
    request<CsvUploadResult & { app_id?: string; days?: number; scraped_count?: number }>(
      "/api/weekly/scrape-play-store",
      {
        method: "POST",
        body: JSON.stringify({ app_id: "com.nextbillion.groww", days: 28, ...opts }),
      },
    ),
  runWeekly: (opts: { window_days?: number; allow_sample_fallback?: boolean } = {}) =>
    request<WeeklyRunResult>("/api/weekly/run", {
      method: "POST",
      body: JSON.stringify({ trigger_type: "MANUAL", ...opts }),
    }),
  latestPulse: () => request<WeeklyRunResult>("/api/weekly/pulses/latest"),
  themeReviews: (themeId: string, limit = 100) =>
    request<ThemeReviewsResponse>(`/api/weekly/themes/${themeId}/reviews${qs({ limit })}`),

  // Approvals
  approvals: (status?: string) =>
    request<ApprovalsListResponse>(`/api/approvals${qs({ status, limit: 200 })}`),
  mcpStatus: () => request<McpStatus>("/api/approvals/mcp-status"),
  editApproval: (actionId: string, payloadJson: Record<string, unknown>, expectedVersion: number) =>
    request<ApprovalAction>(`/api/approvals/${actionId}`, {
      method: "PATCH",
      body: JSON.stringify({ payload_json: payloadJson, expected_version: expectedVersion }),
    }),
  approveAction: (actionId: string, expectedVersion: number, expectedSha256: string) =>
    request<ApprovalAction>(`/api/approvals/${actionId}/approve`, {
      method: "POST",
      body: JSON.stringify({
        expected_version: expectedVersion,
        expected_payload_sha256: expectedSha256,
      }),
    }),
  rejectAction: (actionId: string, expectedVersion: number) =>
    request<ApprovalAction>(`/api/approvals/${actionId}/reject`, {
      method: "POST",
      body: JSON.stringify({ expected_version: expectedVersion }),
    }),

  // Explainers
  explainers: (status?: string) =>
    request<ExplainersListResponse>(`/api/explainers${qs({ status, limit: 200 })}`),

  // Sources
  sources: () => request<SourcesListResponse>("/api/sources"),
  refreshSources: (forceReindex = false) =>
    request<SourcesRefreshResponse>("/api/sources/refresh", {
      method: "POST",
      body: JSON.stringify({ fetch_live: false, force_reindex: forceReindex }),
    }),

  // Scheduler observability
  jobs: () => request<{ jobs: JobSpec[] }>("/api/jobs"),
  jobRuns: (limit = 50) => request<{ items: JobRun[] }>(`/api/jobs/runs${qs({ limit })}`),

  // AI Evaluations telemetry
  latestEvals: (refresh = false) =>
    request<Record<string, unknown>>(`/api/evals/latest${qs({ refresh: refresh || undefined })}`),

  // Optional portfolio
  portfolioFacts: (body: { demo_mode?: boolean; question?: string; access_token?: string; api_key?: string }) =>
    request<PortfolioFactsResponse>("/api/portfolio/facts", {
      method: "POST",
      body: JSON.stringify(body),
    }),
};

/** Back-compat helper used by the landing page. */
export async function fetchBackendHealth(): Promise<BackendHealth | null> {
  try {
    return await api.health();
  } catch {
    return null;
  }
}
