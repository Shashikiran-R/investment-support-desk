"use client";

import Link from "next/link";
import React, { useRef, useState } from "react";

import { Badge, CopyButton, Drawer, ErrorBanner, PageHeader, SkeletonCard } from "@/components/ui";
import {
  api,
  ApiError,
  CsvUploadResult,
  notifyCountsChanged,
  ThemeReviewsResponse,
  WeeklyRunResult,
  WeeklyTheme,
} from "@/lib/api";
import { cx, formatDate, formatDateTime, shortId } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const SAMPLE_PLAY_STORE_CSV = `review_id,rating,review_date,review_text,app_version
rev_101,1,2026-12-16,"KYC verification stuck on KRA on-hold for 4 days, SIP blocked. Call me at 9876543210",16.4.2
rev_102,2,2026-12-16,"Re-KYC selfie upload keeps failing during onboarding verification",16.4.2
rev_103,1,2026-12-17,"UPI autopay mandate debited Rs. 5000 but SIP installment NAV not allotted yet",16.4.3
rev_104,2,2026-12-17,"SIP payment via UPI mandate stuck in processing for 2 working days",16.4.3
rev_105,2,2026-12-18,"Exit load and stamp duty deduction on mutual fund redemption was confusing on checkout",16.4.3
rev_106,3,2026-12-18,"Capital gains tax statement PDF download failed for FY 25-26",16.4.1
rev_107,1,2026-12-18,"Wallet withdrawal after T+1 stock sale still pending settlement",16.4.3
rev_108,2,2026-12-19,"KYC status shows pending validation even after Aadhaar OVD update, PAN ABCDE1234F",16.4.3`;

export default function PulsePage() {
  const [runData, setRunData] = useState<WeeklyRunResult | null>(null);
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [error, setError] = useState<ApiError | string | null>(null);
  const [uploadSummary, setUploadSummary] = useState<CsvUploadResult | null>(null);
  const [uploading, setUploading] = useState(false);
  const [runningLoop, setRunningLoop] = useState(false);
  const [dragActive, setDragActive] = useState(false);

  const [drawerTheme, setDrawerTheme] = useState<WeeklyTheme | null>(null);
  const [themeReviews, setThemeReviews] = useState<ThemeReviewsResponse | null>(null);
  const [drawerLoading, setDrawerLoading] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);

  React.useEffect(() => {
    let active = true;
    api
      .latestPulse()
      .then((res) => {
        if (active) setRunData(res);
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.isNotFound) {
          setRunData(null);
        } else {
          setError(err instanceof ApiError ? err : String(err));
        }
      })
      .finally(() => {
        if (active) setLoadingInitial(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const jobsState = useApi(() => api.jobs(), []);
  const jobRunsState = useApi(() => api.jobRuns(25), [], { pollMs: 20000 });

  const uploadCsvText = async (csvText: string, filename: string) => {
    setUploading(true);
    setError(null);
    try {
      const res = await api.uploadCsv(csvText, filename);
      setUploadSummary(res);
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setUploading(false);
    }
  };

  const handleFilePicked = async (file: File) => {
    const text = await file.text();
    await uploadCsvText(text, file.name);
  };

  const [scraping, setScraping] = useState(false);

  const handleScrapePlayStore = async () => {
    if (scraping) return;
    setScraping(true);
    setError(null);
    try {
      const res = await api.scrapePlayStore({ app_id: "com.nextbillion.groww", days: 28 });
      setUploadSummary(res);
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setScraping(false);
    }
  };

  const handleRunWeeklyLoop = async () => {
    if (runningLoop) return;
    setRunningLoop(true);
    setError(null);
    try {
      const res = await api.runWeekly({ window_days: 7, allow_sample_fallback: true });
      setRunData(res);
      notifyCountsChanged();
      void jobRunsState.reload();
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setRunningLoop(false);
    }
  };

  const openTracedReviewsDrawer = async (theme: WeeklyTheme) => {
    setDrawerTheme(theme);
    setThemeReviews(null);
    setDrawerLoading(true);
    try {
      const res = await api.themeReviews(theme.theme_id, 100);
      setThemeReviews(res);
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setDrawerLoading(false);
    }
  };

  const pulse = runData?.pulse;
  const wordCount = pulse?.word_count ?? 0;
  const maxWords = pulse?.max_words ?? 250;
  const surfacedSpikes = pulse?.surfaced_faq_spikes ?? [];
  const emergingSpikes = pulse?.emerging_faq_spikes ?? [];

  const latestRunByJob = React.useMemo(() => {
    const map: Record<string, { status: string; started_at: string | null }> = {};
    for (const r of jobRunsState.data?.items ?? []) {
      if (!map[r.job_name]) {
        map[r.job_name] = { status: r.status, started_at: r.started_at };
      }
    }
    return map;
  }, [jobRunsState.data]);

  return (
    <div className="mx-auto max-w-7xl space-y-6 pb-10">
      <PageHeader
        eyebrow="Product & Growth Intelligence • Loop 1 (Autonomous Weekly Loop)"
        title="Weekly Product & Support Pulse"
        subtitle="Ingests Play Store reviews with inline Zero-PII scrubbing, clusters strictly <=5 themes (Top 3 ranked), merges >=5x/week Response Loop FAQ spikes, drafts a <=250-word pulse + Canonical Explainer, and halts at the SHA-256 Approval Gate."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={uploading}
              onClick={() => void uploadCsvText(SAMPLE_PLAY_STORE_CSV, "sample_groww_play_store.csv")}
              className="rounded-lg border border-outline-variant bg-surface-container px-3.5 py-2 font-label-md text-label-md text-on-surface transition hover:bg-surface-container-high disabled:opacity-50"
            >
              {uploading ? "Scrubbing CSV…" : "Load Sample CSV (with PII test)"}
            </button>
            <button
              type="button"
              disabled={runningLoop}
              onClick={() => void handleRunWeeklyLoop()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-primary-container px-4 py-2 font-label-md text-label-md font-semibold text-on-primary-container transition hover:opacity-95 disabled:opacity-50"
            >
              <span className="material-symbols-outlined text-[16px]">play_arrow</span>
              <span>{runningLoop ? "Running Autonomous Loop…" : "Run Weekly Loop"}</span>
            </button>
          </div>
        }
      />

      <ErrorBanner error={error} onDismiss={() => setError(null)} />

      {/* Multi-Scheduler Automation Status Strip */}
      <section className="rounded-xl border border-outline-variant bg-surface-container p-4">
        <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="h-2 w-2 rounded-full bg-primary-container" />
            <h2 className="font-label-md text-label-md font-semibold uppercase tracking-wider text-on-surface">
              Multi-Scheduler Automation Suite (5 Idempotent Jobs • IST)
            </h2>
          </div>
          <span className="font-mono-sm text-mono-sm text-outline">
            APScheduler + HMAC Webhook (/api/internal/jobs/*)
          </span>
        </div>

        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
          {(jobsState.data?.jobs ?? []).map((job) => {
            const last = latestRunByJob[job.job_name];
            return (
              <div
                key={job.job_name}
                title={job.description}
                className="rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-2.5 text-xs"
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="truncate font-mono-sm text-mono-sm font-semibold text-on-surface">
                    {job.job_name}
                  </span>
                  <Badge
                    tone={
                      last?.status === "SUCCEEDED"
                        ? "emerald"
                        : last?.status === "FAILED"
                          ? "rose"
                          : "slate"
                    }
                  >
                    {last?.status ?? "READY"}
                  </Badge>
                </div>
                <p className="mt-1 font-mono-sm text-[10px] text-primary">cron: {job.cron}</p>
                <p className="mt-0.5 truncate font-mono-sm text-[10px] text-outline">
                  key: {job.current_idempotency_key}
                </p>
              </div>
            );
          })}
        </div>
      </section>

      {/* Play Store CSV Upload Dropzone */}
      <section
        onDragOver={(e) => {
          e.preventDefault();
          setDragActive(true);
        }}
        onDragLeave={() => setDragActive(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragActive(false);
          const f = e.dataTransfer.files?.[0];
          if (f) void handleFilePicked(f);
        }}
        className={cx(
          "flex flex-col items-start justify-between gap-4 rounded-xl border border-dashed p-4 transition sm:flex-row sm:items-center",
          dragActive
            ? "border-primary bg-primary-container/10"
            : "border-outline-variant bg-surface-container-low hover:border-outline",
        )}
      >
        <div className="space-y-1">
          <p className="font-label-md text-label-md font-semibold text-on-surface">
            Play Store Reviews CSV Scrubber (POST /api/weekly/upload-csv)
          </p>
          <p className="font-body-sm text-body-sm text-on-surface-variant">
            Drop a CSV (review_id, rating, review_date, review_text, app_version) or browse.
            Author/email columns are dropped on read and inline PII is scrubbed to{" "}
            <code className="font-mono-sm text-on-surface">[REDACTED_*]</code>.
          </p>
          {uploadSummary ? (
            <div className="flex flex-wrap items-center gap-1.5 pt-1">
              <Badge tone="emerald">
                Inserted {uploadSummary.inserted_count} / {uploadSummary.total_rows_read} rows
              </Badge>
              <Badge tone="amber">PII Redacted Rows: {uploadSummary.pii_redacted_rows}</Badge>
              {uploadSummary.duplicate_skipped_count > 0 ? (
                <Badge tone="slate">Deduped: {uploadSummary.duplicate_skipped_count}</Badge>
              ) : null}
              {uploadSummary.dropped_columns.length > 0 ? (
                <Badge tone="rose">
                  Dropped PII cols: {uploadSummary.dropped_columns.join(", ")}
                </Badge>
              ) : null}
            </div>
          ) : null}
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={scraping || uploading}
            onClick={() => void handleScrapePlayStore()}
            className="rounded-lg border border-primary/40 bg-primary-container/20 px-3.5 py-2 font-label-md text-label-md text-on-surface transition hover:bg-primary-container/35 disabled:opacity-60"
          >
            {scraping ? "Scraping 4w…" : "Scrape Play Store (4w)"}
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".csv,text/csv"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void handleFilePicked(f);
              e.target.value = "";
            }}
          />
          <button
            type="button"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
            className="rounded-lg border border-outline-variant bg-surface-container px-3.5 py-2 font-label-md text-label-md text-on-surface transition hover:border-primary/40 hover:bg-surface-container-high"
          >
            {uploading ? "Uploading…" : "Upload Play Store CSV"}
          </button>
        </div>
      </section>

      {/* Main Pulse Output */}
      {loadingInitial ? (
        <div className="space-y-4">
          <SkeletonCard lines={4} />
          <SkeletonCard lines={4} />
        </div>
      ) : !runData || !pulse ? (
        <div className="rounded-xl border border-outline-variant bg-surface-container p-8 text-center">
          <h3 className="font-headline-sm text-headline-sm text-on-surface">
            No Weekly Product Pulse Generated Yet
          </h3>
          <p className="mx-auto mt-1.5 max-w-xl font-body-sm text-body-sm leading-relaxed text-on-surface-variant">
            Upload a Play Store CSV (or click <strong>Load Sample CSV</strong>) and press{" "}
            <strong>Run Weekly Loop</strong> to cluster reviews, surface &ge;5x/week support FAQ
            spikes, and stage 4 SHA-256 locked actions at the Approval Gate.
          </p>
          <button
            type="button"
            disabled={runningLoop}
            onClick={() => void handleRunWeeklyLoop()}
            className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-primary-container px-5 py-2.5 font-label-md text-label-md font-semibold text-on-primary-container transition hover:opacity-95 disabled:opacity-50"
          >
            <span className="material-symbols-outlined text-[16px]">play_arrow</span>
            <span>{runningLoop ? "Running Weekly Loop…" : "Run Autonomous Weekly Loop Now"}</span>
          </button>
        </div>
      ) : (
        <div className="space-y-6">
          {/* Governance Gate Banner */}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/40 bg-amber-950/30 px-4 py-3 font-body-sm text-body-sm text-amber-100">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="amber">Run Status: {runData.status}</Badge>
              <span>
                Terminated cleanly at HITL Gate • <strong>0</strong> premature external writes •{" "}
                <strong className="tabular-nums">{runData.staged_actions.length}</strong> atomic MCP
                actions staged with SHA-256 digests.
              </span>
            </div>
            <Link
              href="/approvals"
              className="rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-1.5 font-label-md text-label-md font-semibold text-amber-100 hover:bg-amber-500/30"
            >
              Review {runData.staged_actions.length} Staged Actions in /approvals →
            </Link>
          </div>

          {/* Surfaced Support Spikes (>=5x/week) + Emerging 3-4x Radar */}
          <section className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-rose-500/35 bg-error-container/15 p-4">
              <div className="flex items-center justify-between gap-2">
                <h3 className="font-label-md text-label-md font-bold uppercase tracking-wider text-error">
                  Surfaced Support FAQ Spikes (&ge;5x / Week Cross-Loop Escalation)
                </h3>
                <Badge tone="rose">{surfacedSpikes.length} Surfaced</Badge>
              </div>
              {surfacedSpikes.length === 0 ? (
                <p className="mt-2 font-body-sm text-body-sm text-on-surface-variant">
                  No support topic crossed the &ge;5 distinct questions / 7-day threshold in this
                  window. Ask 5 questions on the same topic in{" "}
                  <Link href="/chat" className="text-primary underline">
                    /chat
                  </Link>{" "}
                  and re-run the loop to observe live cross-loop escalation.
                </p>
              ) : (
                <div className="mt-3 space-y-2">
                  {surfacedSpikes.map((sp) => (
                    <div
                      key={sp.canonical_topic_key}
                      className="rounded-lg border border-rose-500/30 bg-surface-container-lowest/80 p-3 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-title-md text-title-md text-on-surface">
                          {sp.canonical_topic_label}
                        </span>
                        <Badge tone="rose">{sp.question_count_7d} questions / 7d</Badge>
                      </div>
                      <p className="mt-0.5 font-mono-sm text-mono-sm text-outline">
                        {sp.canonical_topic_key}
                      </p>
                      {sp.sample_questions?.length > 0 ? (
                        <p className="mt-1.5 font-body-sm text-[11px] text-on-surface-variant">
                          Sample: “{sp.sample_questions[0]}”
                        </p>
                      ) : null}
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="rounded-xl border border-amber-500/30 bg-amber-950/15 p-4">
              <div className="flex items-center justify-between gap-2">
                <h3 className="font-label-md text-label-md font-bold uppercase tracking-wider text-amber-300">
                  Emerging Support Radar (3–4x / Week Early Warning)
                </h3>
                <Badge tone="amber">{emergingSpikes.length} Emerging</Badge>
              </div>
              {emergingSpikes.length === 0 ? (
                <p className="mt-2 font-body-sm text-body-sm text-on-surface-variant">
                  No topics currently sitting in the 3–4x/week early-warning band.
                </p>
              ) : (
                <div className="mt-3 space-y-2">
                  {emergingSpikes.map((sp) => (
                    <div
                      key={sp.canonical_topic_key}
                      className="rounded-lg border border-amber-500/30 bg-surface-container-lowest/80 p-3 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-title-md text-title-md text-on-surface">
                          {sp.canonical_topic_label}
                        </span>
                        <Badge tone="amber">{sp.question_count_7d}x / 7d</Badge>
                      </div>
                      <p className="mt-0.5 font-mono-sm text-mono-sm text-outline">
                        {sp.canonical_topic_key}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>

          {/* Top 3 Theme Cards */}
          <section className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-title-md text-title-md text-on-surface">
                Top {runData.top_themes.length} Ranked Product Friction Themes (of{" "}
                {runData.themes.length} &le; 5 Max Themes • {runData.total_reviews_analyzed} Scrubbed
                Reviews)
              </h2>
              <span className="font-mono-sm text-mono-sm text-outline">
                Window: {formatDate(runData.week_start)} → {formatDate(runData.week_end)}
              </span>
            </div>

            <div className="grid gap-4 md:grid-cols-3">
              {runData.top_themes.map((theme) => (
                <div
                  key={theme.theme_id}
                  className="flex flex-col justify-between rounded-xl border border-outline-variant bg-surface-container p-4"
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <Badge tone="emerald">Rank #{theme.rank_order}</Badge>
                      <span className="font-mono-md text-mono-md tabular-nums text-amber-300">
                        ★ {theme.avg_rating.toFixed(2)} / 5
                      </span>
                    </div>
                    <h3 className="mt-2.5 font-headline-sm text-headline-sm text-on-surface">
                      {theme.theme_name}
                    </h3>

                    <div className="mt-2 flex items-baseline gap-2">
                      <span className="font-headline-md text-headline-md tabular-nums text-primary">
                        {theme.review_count}
                      </span>
                      <span className="font-body-sm text-body-sm tabular-nums text-on-surface-variant">
                        reviews ({theme.pct_of_total.toFixed(1)}% share)
                      </span>
                    </div>

                    <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-surface-container-lowest">
                      <div
                        className="h-full rounded-full bg-primary-container"
                        style={{ width: `${Math.min(100, Math.max(6, theme.pct_of_total))}%` }}
                      />
                    </div>

                    <p className="mt-2.5 font-body-sm text-body-sm leading-relaxed text-on-surface-variant">
                      {theme.summary}
                    </p>
                  </div>

                  <button
                    type="button"
                    onClick={() => void openTracedReviewsDrawer(theme)}
                    className="mt-4 w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2 font-label-md text-label-md font-semibold text-primary transition hover:border-primary/50 hover:bg-surface-container-high"
                  >
                    View Traced Reviews ({theme.review_count}) →
                  </button>
                </div>
              ))}
            </div>
          </section>

          {/* 3 Verbatim User Quotes & 3 Concrete Action Ideas */}
          <section className="grid gap-5 lg:grid-cols-2">
            <div className="space-y-3 rounded-xl border border-outline-variant bg-surface-container p-5">
              <div className="flex items-center justify-between">
                <h3 className="font-title-md text-title-md text-on-surface">
                  3 Verified Verbatim User Quotes
                </h3>
                <Badge tone="sky">100% Substring Verified</Badge>
              </div>
              <div className="space-y-2.5">
                {pulse.verbatim_quotes.map((q, idx) => (
                  <blockquote
                    key={`${q.review_id}-${idx}`}
                    className="rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-3.5 text-xs"
                  >
                    <p className="font-body-md text-body-md italic leading-relaxed text-on-surface">
                      “{q.text}”
                    </p>
                    <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-on-surface-variant">
                      <div className="flex items-center gap-1.5">
                        <Badge tone="slate">{q.theme_name}</Badge>
                        <span className="font-mono-sm text-amber-300">★ {q.rating}/5</span>
                        <span>• {formatDate(q.review_date)}</span>
                      </div>
                      <span
                        title={`Traced to play_store_reviews.id = ${q.review_id}`}
                        className="rounded border border-primary/30 bg-primary-container/10 px-2 py-0.5 font-mono-sm text-[10px] text-primary"
                      >
                        review_id: {shortId(q.review_id)}
                      </span>
                    </div>
                  </blockquote>
                ))}
              </div>
            </div>

            <div className="space-y-3 rounded-xl border border-outline-variant bg-surface-container p-5">
              <div className="flex items-center justify-between">
                <h3 className="font-title-md text-title-md text-on-surface">
                  3 Concrete PM Action Ideas
                </h3>
                <Badge tone="emerald">Next Sprint Ready</Badge>
              </div>
              <div className="space-y-2.5">
                {pulse.action_ideas.map((idea, idx) => (
                  <div
                    key={`${idea.title}-${idx}`}
                    className="rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-3.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-title-md text-title-md text-on-surface">
                        {idx + 1}. {idea.title}
                      </span>
                      <Badge tone="violet">{idea.theme_name}</Badge>
                    </div>
                    <p className="mt-1.5 font-body-sm text-body-sm leading-relaxed text-on-surface-variant">
                      {idea.action}
                    </p>
                    <p className="mt-1.5 font-mono-sm text-[11px] text-outline">
                      Owner: {idea.owner}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          </section>

          {/* Executive One-Page Pulse Card + Staged Canonical Explainer */}
          <section className="grid gap-5 lg:grid-cols-12">
            <div className="space-y-3 rounded-xl border border-outline-variant bg-surface-container p-5 lg:col-span-7">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-outline-variant pb-3">
                <div>
                  <h3 className="font-title-md text-title-md text-on-surface">
                    Executive One-Page Weekly Pulse Note
                  </h3>
                  <p className="font-body-sm text-[11px] text-on-surface-variant">
                    Staged for Google Docs append &amp; Gmail Growth Team draft
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <Badge tone={wordCount <= maxWords ? "emerald" : "rose"}>
                    <span className="tabular-nums">
                      {wordCount} / {maxWords} words
                    </span>
                  </Badge>
                  <CopyButton text={pulse.pulse_markdown} label="Copy Markdown" />
                </div>
              </div>

              <pre className="whitespace-pre-wrap break-words rounded-lg border border-outline-variant bg-surface-container-lowest p-4 font-body-md text-body-md leading-relaxed text-on-surface">
                {pulse.pulse_markdown}
              </pre>
            </div>

            {runData.staged_explainer ? (
              <div className="space-y-3 rounded-xl border border-tertiary/35 bg-tertiary-container/10 p-5 lg:col-span-5">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-outline-variant pb-3">
                  <div>
                    <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-tertiary">
                      Cross-Loop Direction B (Staged Tier-1 Explainer)
                    </p>
                    <h3 className="mt-0.5 font-title-md text-title-md text-on-surface">
                      {runData.staged_explainer.topic_title}
                    </h3>
                  </div>
                  <Badge tone="amber">{runData.staged_explainer.status}</Badge>
                </div>

                <ul className="list-inside list-disc space-y-1.5 font-body-sm text-body-sm leading-relaxed text-on-surface">
                  {runData.staged_explainer.bullets.map((b, idx) => (
                    <li key={idx}>{b}</li>
                  ))}
                </ul>

                <div className="space-y-1 border-t border-outline-variant pt-2.5 text-[11px]">
                  <p className="font-label-sm font-semibold text-on-surface-variant">
                    2 Distinct Allowlisted Official Sources:
                  </p>
                  {runData.staged_explainer.source_links.map((s) => (
                    <a
                      key={s.source_id}
                      href={s.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="block truncate text-primary hover:underline"
                    >
                      • {s.title} ↗
                    </a>
                  ))}
                </div>

                <div className="flex items-center justify-between pt-1">
                  <span className="font-mono-sm text-[11px] tabular-nums text-outline">
                    {runData.staged_explainer.bullet_count} / 6 bullets
                  </span>
                  <Link
                    href="/approvals"
                    className="font-label-md text-label-md font-semibold text-tertiary hover:underline"
                  >
                    Approve Promotion in /approvals →
                  </Link>
                </div>
              </div>
            ) : null}
          </section>
        </div>
      )}

      {/* Slide-Over Traced Reviews Drawer */}
      <Drawer
        open={drawerTheme !== null}
        onClose={() => setDrawerTheme(null)}
        title={drawerTheme ? `Traced Scrubbed Reviews — ${drawerTheme.theme_name}` : "Traced Reviews"}
        subtitle={
          drawerTheme
            ? `${drawerTheme.review_count} PII-scrubbed Play Store reviews linked via theme_review_links`
            : undefined
        }
      >
        {drawerLoading ? (
          <div className="space-y-2.5">
            <SkeletonCard lines={2} />
            <SkeletonCard lines={2} />
          </div>
        ) : !themeReviews ? (
          <p className="font-body-sm text-body-sm text-on-surface-variant">
            No traced reviews loaded.
          </p>
        ) : (
          <div className="space-y-3">
            {themeReviews.reviews.map((rev) => (
              <div
                key={rev.review_id}
                className="rounded-xl border border-outline-variant bg-surface-container p-3.5 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono-sm font-semibold text-amber-300">
                      ★ {rev.rating}/5
                    </span>
                    <span className="text-outline">• {formatDate(rev.review_date)}</span>
                    {rev.app_version ? <Badge tone="slate">v{rev.app_version}</Badge> : null}
                    {rev.pii_was_redacted ? <Badge tone="amber">PII Scrubbed Inline</Badge> : null}
                  </div>
                  <code className="font-mono-sm text-[10px] text-primary">
                    {shortId(rev.review_id)}
                  </code>
                </div>
                <p className="mt-2 font-body-sm text-body-sm leading-relaxed text-on-surface">
                  {rev.text_scrubbed}
                </p>
                <p className="mt-1.5 font-mono-sm text-[10px] text-outline">
                  Ingested: {formatDateTime(rev.ingested_at)}
                </p>
              </div>
            ))}
          </div>
        )}
      </Drawer>
    </div>
  );
}
