"use client";

import Link from "next/link";
import React, { useEffect, useMemo, useState } from "react";

import { DiffPreview } from "@/components/DiffPreview";
import { PIIWarningBanner } from "@/components/PIIWarningBanner";
import { Badge, CopyButton, ErrorBanner, PageHeader, SkeletonCard } from "@/components/ui";
import {
  api,
  ApiError,
  DraftDetail,
  notifyCountsChanged,
  QueueItem,
  QueuePreset,
} from "@/lib/api";
import {
  countSentences,
  cx,
  formatDate,
  formatDateTime,
  hostnameOf,
  RETRIEVAL_MODE_META,
  shortId,
  timeAgo,
} from "@/lib/format";
import { useApi, useQueryParam } from "@/lib/hooks";
import { redactPII, scanForPII } from "@/lib/pii";

const PRESET_TABS: Array<{ key: QueuePreset; label: string; countKey: string }> = [
  { key: "pending", label: "Pending", countKey: "pending" },
  { key: "flagged", label: "Flagged", countKey: "flagged" },
  { key: "canonical_reuse", label: "Canonical Reuse", countKey: "canonical_reuse" },
  { key: "live_fetch", label: "Live Fetch", countKey: "live_fetch" },
  { key: "approved", label: "Approved", countKey: "approved" },
  { key: "rejected", label: "Rejected", countKey: "rejected" },
  { key: "all", label: "All Items", countKey: "total" },
];

export default function QueuePage() {
  const deepLinkedDraftId = useQueryParam("draft");
  const deepLinkedQuestionId = useQueryParam("question");

  const [preset, setPreset] = useState<QueuePreset>("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<DraftDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const [draftText, setDraftText] = useState("");
  const [citationUrl, setCitationUrl] = useState("");
  const [newQuestionInput, setNewQuestionInput] = useState("");
  const [actionBusy, setActionBusy] = useState<"save" | "approve" | "reject" | "ingest" | null>(
    null,
  );
  const [actionError, setActionError] = useState<ApiError | string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const queueState = useApi(() => api.queue(preset, 200), [preset]);
  const items = useMemo(() => queueState.data?.items ?? [], [queueState.data]);

  useEffect(() => {
    if (items.length === 0) {
      setSelectedId(null);
      setDetail(null);
      return;
    }
    if (deepLinkedDraftId) {
      const match = items.find((i) => i.draft_id === deepLinkedDraftId);
      if (match && selectedId !== match.draft_id) {
        setSelectedId(match.draft_id);
        return;
      }
    }
    if (deepLinkedQuestionId) {
      const match = items.find((i) => i.question_id === deepLinkedQuestionId);
      if (match && selectedId !== match.draft_id) {
        setSelectedId(match.draft_id);
        return;
      }
    }
    if (!selectedId || !items.some((i) => i.draft_id === selectedId)) {
      setSelectedId(items[0].draft_id);
    }
  }, [items, deepLinkedDraftId, deepLinkedQuestionId, selectedId]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    let active = true;
    setDetailLoading(true);
    api
      .draft(selectedId)
      .then((d) => {
        if (!active) return;
        setDetail(d);
        setDraftText(d.draft_text);
        setCitationUrl(d.citation_url);
        setActionError(null);
      })
      .catch((err) => {
        if (!active) return;
        setActionError(err instanceof ApiError ? err : String(err));
      })
      .finally(() => {
        if (active) setDetailLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedId]);

  const liveSentences = useMemo(() => countSentences(draftText), [draftText]);
  const piiScan = useMemo(() => scanForPII(draftText), [draftText]);
  const isDirty = Boolean(
    detail &&
      (draftText.trim() !== detail.draft_text.trim() ||
        citationUrl.trim() !== detail.citation_url.trim()),
  );
  const sentenceValid = liveSentences >= 1 && liveSentences <= 3;

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 3500);
  };

  const applySingleItemUpdate = async (updatedItem: QueueItem, toastMessage: string) => {
    const fullDetail = await api.draft(updatedItem.draft_id);
    setDetail(fullDetail);
    setDraftText(fullDetail.draft_text);
    setCitationUrl(fullDetail.citation_url);
    void queueState.reload();
    notifyCountsChanged();
    showToast(toastMessage);
  };

  const handleSaveEdit = async () => {
    if (!detail || actionBusy) return;
    setActionBusy("save");
    setActionError(null);
    try {
      const updated = await api.editDraft(detail.draft_id, {
        draft_text: draftText.trim(),
        expected_version: detail.version,
        citation_url: citationUrl.trim() || detail.citation_url,
      });
      await applySingleItemUpdate(
        updated,
        `Saved isolated edit on draft ${shortId(updated.draft_id)} (v${updated.version}). Sibling items untouched.`,
      );
    } catch (err) {
      setActionError(err instanceof ApiError ? err : String(err));
    } finally {
      setActionBusy(null);
    }
  };

  const handleStatusChange = async (mode: "approve" | "reject") => {
    if (!detail || actionBusy) return;
    setActionBusy(mode);
    setActionError(null);
    try {
      const updated =
        mode === "approve"
          ? await api.approveDraft(detail.draft_id, detail.version)
          : await api.rejectDraft(detail.draft_id, detail.version);
      await applySingleItemUpdate(
        updated,
        `${mode === "approve" ? "Approved" : "Rejected"} strictly draft ${shortId(updated.draft_id)} (v${updated.version}).`,
      );
    } catch (err) {
      setActionError(err instanceof ApiError ? err : String(err));
    } finally {
      setActionBusy(null);
    }
  };

  const handleIngestQuestion = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = newQuestionInput.trim();
    if (!q || actionBusy) return;
    setActionBusy("ingest");
    setActionError(null);
    try {
      const created = await api.submitQuestion(q);
      setNewQuestionInput("");
      setPreset("all");
      await queueState.reload();
      setSelectedId(created.draft_id);
      notifyCountsChanged();
      showToast(`Ingested question & drafted reply ${shortId(created.draft_id)}.`);
    } catch (err) {
      setActionError(err instanceof ApiError ? err : String(err));
    } finally {
      setActionBusy(null);
    }
  };

  const reloadCurrentDraft = async () => {
    if (!selectedId) return;
    await queueState.reload();
    const fresh = await api.draft(selectedId);
    setDetail(fresh);
    setDraftText(fresh.draft_text);
    setCitationUrl(fresh.citation_url);
    setActionError(null);
  };

  const counts = queueState.data?.counts;

  const statusTone = (status: string) =>
    status === "APPROVED" ? "emerald" : status === "REJECTED" ? "rose" : "sky";

  return (
    <div className="mx-auto max-w-7xl space-y-5 pb-8">
      <PageHeader
        eyebrow="Support Operations • Loop 2 Triage & Isolated Draft Governance"
        title="Support Operator Queue"
        subtitle="Inspect cited <=3-sentence drafts, review Adversarial Reviewer flags, track rolling 7-day FAQ frequency spikes, and edit/approve/reject strictly individual rows with optimistic version locking."
        actions={
          <button
            type="button"
            onClick={() => void queueState.reload()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface transition hover:bg-surface-container-high"
          >
            <span className="material-symbols-outlined text-[16px]">refresh</span>
            <span>Refresh Queue</span>
          </button>
        }
      />

      {/* Quick Queue Ingestion Bar */}
      <form
        onSubmit={handleIngestQuestion}
        className="flex flex-col gap-2 rounded-xl border border-outline-variant bg-surface-container p-3 sm:flex-row sm:items-center"
      >
        <input
          type="text"
          value={newQuestionInput}
          onChange={(e) => setNewQuestionInput(e.target.value)}
          placeholder="Simulate incoming ticket (POST /api/questions): e.g. What is the exit load of HDFC Flexi Cap Fund?"
          className="flex-1 rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2 font-body-md text-body-md text-on-surface placeholder-outline focus:border-primary focus:outline-none"
        />
        <button
          type="submit"
          disabled={actionBusy === "ingest" || !newQuestionInput.trim()}
          className="shrink-0 rounded-lg bg-primary-container px-3.5 py-2 font-label-md text-label-md font-semibold text-on-primary-container transition hover:opacity-95 disabled:opacity-50"
        >
          {actionBusy === "ingest" ? "Drafting…" : "+ Add Question to Queue"}
        </button>
      </form>

      {toast ? (
        <div className="rounded-xl border border-primary/40 bg-primary-container/15 px-4 py-2.5 font-label-md text-label-md font-medium text-primary">
          ✓ {toast}
        </div>
      ) : null}

      <ErrorBanner
        error={actionError || queueState.error}
        onRetry={() => void reloadCurrentDraft()}
        onDismiss={() => setActionError(null)}
      />

      {/* Filter Tabs */}
      <div className="flex flex-wrap gap-1.5 border-b border-outline-variant pb-3">
        {PRESET_TABS.map((tab) => {
          const active = preset === tab.key;
          const cnt = counts ? (counts as unknown as Record<string, number>)[tab.countKey] ?? 0 : 0;
          return (
            <button
              key={tab.key}
              type="button"
              onClick={() => setPreset(tab.key)}
              className={cx(
                "inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 font-label-md text-label-md transition",
                active
                  ? "border-primary/40 bg-primary-container/15 text-primary"
                  : "border-outline-variant bg-surface-container text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface",
              )}
            >
              <span>{tab.label}</span>
              <span
                className={cx(
                  "rounded-full px-1.5 py-0.5 font-mono-sm text-[10px] tabular-nums",
                  active
                    ? "bg-primary-container/25 text-primary"
                    : "bg-surface-container-high text-outline",
                )}
              >
                {cnt}
              </span>
            </button>
          );
        })}
      </div>

      {/* Master-Detail Split Layout */}
      <div className="grid gap-5 lg:grid-cols-12">
        {/* Left List Column */}
        <div className="space-y-2.5 lg:col-span-5">
          {queueState.loading && items.length === 0 ? (
            <div className="space-y-2.5">
              <SkeletonCard lines={2} />
              <SkeletonCard lines={2} />
              <SkeletonCard lines={2} />
            </div>
          ) : items.length === 0 ? (
            <div className="rounded-xl border border-outline-variant bg-surface-container p-6 text-center font-body-sm text-body-sm text-on-surface-variant">
              <p className="font-title-md text-title-md text-on-surface">
                No queue items in this filter
              </p>
              <p className="mt-1">
                Submit a question above or ask in{" "}
                <Link href="/chat" className="text-primary underline">
                  Investor Chat
                </Link>{" "}
                to populate the Support Queue.
              </p>
            </div>
          ) : (
            <div className="max-h-[72vh] space-y-2 overflow-y-auto pr-1">
              {items.map((item: QueueItem) => {
                const selected = item.draft_id === selectedId;
                const modeMeta = RETRIEVAL_MODE_META[item.retrieval_mode] ?? {
                  short: item.retrieval_mode,
                  tone: "slate" as const,
                };
                return (
                  <button
                    key={item.draft_id}
                    type="button"
                    onClick={() => setSelectedId(item.draft_id)}
                    className={cx(
                      "w-full rounded-xl border p-3.5 text-left transition-all duration-150",
                      selected
                        ? "border-primary/50 bg-surface-container-high"
                        : "border-outline-variant bg-surface-container hover:bg-surface-container-high/70",
                    )}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                      <div className="flex flex-wrap items-center gap-1">
                        <Badge tone={statusTone(item.status)}>{item.status}</Badge>
                        <Badge tone={modeMeta.tone}>{modeMeta.short}</Badge>
                        {item.reviewer_flags.length > 0 ? (
                          <Badge tone="amber">Flagged ({item.reviewer_flags.length})</Badge>
                        ) : null}
                      </div>
                      <span className="font-mono-sm text-[10px] tabular-nums text-outline">
                        v{item.version} • {timeAgo(item.updated_at)}
                      </span>
                    </div>

                    <p className="mt-2 line-clamp-2 font-label-md text-label-md font-semibold text-on-surface">
                      {item.sanitized_question}
                    </p>
                    <p className="mt-1 line-clamp-2 font-body-sm text-[11px] text-on-surface-variant">
                      {item.draft_text}
                    </p>

                    <div className="mt-2 flex flex-wrap items-center justify-between gap-1.5 font-mono-sm text-[10px] text-outline">
                      <span className="truncate" title={item.canonical_topic_key}>
                        {item.canonical_topic_key}
                      </span>
                      {item.is_faq_spike ? (
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 font-semibold text-error">
                          Spike {item.topic_question_count_7d}x/7d
                        </span>
                      ) : item.is_emerging_spike ? (
                        <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-semibold text-amber-300">
                          Emerging {item.topic_question_count_7d}x/7d
                        </span>
                      ) : item.topic_question_count_7d > 0 ? (
                        <span className="rounded bg-surface-container-lowest px-1.5 py-0.5 text-on-surface-variant">
                          {item.topic_question_count_7d}x/7d
                        </span>
                      ) : null}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Right Detail & Isolated Single-Item Editor Column */}
        <div className="lg:col-span-7">
          {detailLoading && !detail ? (
            <SkeletonCard lines={6} />
          ) : !detail ? (
            <div className="rounded-xl border border-outline-variant bg-surface-container p-8 text-center font-body-sm text-body-sm text-on-surface-variant">
              Select a queue item on the left to inspect its provenance, Reviewer flags, and edit or
              approve its reply draft.
            </div>
          ) : (
            <div className="space-y-4 rounded-xl border border-outline-variant bg-surface-container p-5">
              {/* Top Metadata Bar */}
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-outline-variant pb-3.5">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone={statusTone(detail.status)}>{detail.status}</Badge>
                    <Badge tone={RETRIEVAL_MODE_META[detail.retrieval_mode]?.tone ?? "slate"}>
                      {RETRIEVAL_MODE_META[detail.retrieval_mode]?.label ?? detail.retrieval_mode}
                    </Badge>
                    <Badge tone="slate">Version v{detail.version}</Badge>
                    {detail.is_faq_spike ? (
                      <Badge tone="rose">
                        FAQ Spike: {detail.topic_question_count_7d}x in 7d (&ge;5x escalates to Pulse)
                      </Badge>
                    ) : detail.topic_question_count_7d > 0 ? (
                      <Badge tone="slate">{detail.topic_question_count_7d}x in 7d</Badge>
                    ) : null}
                  </div>
                  <p className="font-body-sm text-[11px] text-on-surface-variant">
                    Draft <code className="font-mono-sm text-on-surface">{shortId(detail.draft_id)}</code> •
                    Question{" "}
                    <code className="font-mono-sm text-on-surface">{shortId(detail.question_id)}</code> •{" "}
                    {detail.canonical_topic_label}
                  </p>
                </div>

                <CopyButton text={detail.formatted_reply} label="Copy Full Reply" />
              </div>

              {/* High-Contrast Adversarial Reviewer Flag Banner */}
              {detail.reviewer_flags.length > 0 ? (
                <div className="rounded-xl border border-amber-500/50 bg-amber-950/45 p-3.5 text-xs text-amber-100">
                  <p className="font-label-sm text-[11px] font-bold uppercase tracking-wider text-amber-300">
                    Adversarial Reviewer Compliance Flags
                  </p>
                  <ul className="mt-1.5 list-inside list-disc space-y-0.5 font-medium text-amber-100">
                    {detail.reviewer_flags.map((flag) => (
                      <li key={flag}>{flag}</li>
                    ))}
                  </ul>
                  <p className="mt-1.5 text-[11px] text-amber-200/80">
                    {detail.internal_routing_note}
                  </p>
                </div>
              ) : (
                <div className="flex items-center justify-between rounded-xl border border-primary/30 bg-primary-container/10 px-3.5 py-2 font-body-sm text-body-sm text-primary">
                  <span>
                    ✓ Adversarial Reviewer Passed — Zero advice, zero comparisons, 100% numeric
                    entailment.
                  </span>
                  <span className="font-mono-sm text-[11px] opacity-80">{detail.intent}</span>
                </div>
              )}

              {/* Reused Canonical Explainer Cross-Loop Badge */}
              {detail.reused_explainer_id ? (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-tertiary/40 bg-tertiary-container/10 px-3.5 py-2.5 text-xs text-on-surface">
                  <div>
                    <span className="font-semibold text-tertiary">
                      Reused Canonical Explainer (Tier-1 Fast-Path • 0 Tier-2 Searches):
                    </span>{" "}
                    <span>{detail.reused_explainer_title ?? detail.reused_explainer_id}</span>
                  </div>
                  <Link
                    href={`/explainers?highlight=${detail.reused_explainer_id}`}
                    className="rounded-lg border border-tertiary/40 bg-tertiary-container/15 px-2.5 py-1 font-label-sm text-label-sm font-semibold text-tertiary hover:bg-tertiary-container/25"
                  >
                    Open in /explainers →
                  </Link>
                </div>
              ) : null}

              {/* Sanitized Investor Question */}
              <div className="rounded-xl border border-outline-variant bg-surface-container-lowest/80 p-3.5">
                <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                  Investor Question (Zero-PII Sanitized)
                </p>
                <p className="mt-1 font-body-lg text-body-lg font-medium text-on-surface">
                  {detail.sanitized_question}
                </p>
              </div>

              {/* Live <=3 Sentence Editor */}
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label
                    htmlFor="queue-draft-editor"
                    className="font-label-md text-label-md font-semibold text-on-surface"
                  >
                    Operator Draft Body (Strictly 1–3 Sentences, Facts-Only)
                  </label>
                  <span
                    className={cx(
                      "rounded-full border px-2.5 py-0.5 font-mono-sm text-mono-sm font-semibold tabular-nums",
                      sentenceValid
                        ? "border-primary/40 bg-primary-container/15 text-primary"
                        : "border-rose-500/50 bg-rose-500/15 text-error",
                    )}
                  >
                    {liveSentences} / 3 sentences (abbreviation-safe)
                  </span>
                </div>

                <PIIWarningBanner
                  scan={piiScan}
                  onScrub={() => setDraftText((t) => redactPII(t))}
                  context="edit"
                />

                <textarea
                  id="queue-draft-editor"
                  rows={4}
                  value={draftText}
                  onChange={(e) => setDraftText(e.target.value)}
                  className={cx(
                    "w-full rounded-lg border bg-surface-container-lowest p-3 font-body-md text-body-md leading-relaxed text-on-surface focus:outline-none",
                    sentenceValid && !piiScan.hasPII
                      ? "border-outline-variant focus:border-primary"
                      : "border-rose-500/60 focus:border-rose-500",
                  )}
                />

                {/* Official Citation URL input + Locked Programmatic Last Updated Footer */}
                <div className="grid gap-2 sm:grid-cols-3">
                  <div className="sm:col-span-2">
                    <label
                      htmlFor="queue-citation-url"
                      className="block font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline"
                    >
                      Verified Allowlisted Official Citation URL (Exact 1 Link)
                    </label>
                    <div className="mt-1 flex items-center gap-2">
                      <input
                        id="queue-citation-url"
                        type="url"
                        value={citationUrl}
                        onChange={(e) => setCitationUrl(e.target.value)}
                        className="w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 font-mono-md text-mono-md text-on-surface focus:border-primary focus:outline-none"
                      />
                      <a
                        href={detail.citation_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="shrink-0 rounded-lg border border-outline-variant bg-surface-container-high px-2.5 py-1.5 font-mono-sm text-mono-sm text-primary hover:border-primary/40"
                      >
                        {hostnameOf(detail.citation_url)} ↗
                      </a>
                    </div>
                  </div>

                  <div>
                    <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                      Locked Auto-Injected Footer
                    </p>
                    <div
                      title="Programmatically derived from source.last_checked_at — never editable by LLMs or free-text"
                      className="mt-1 flex items-center justify-between rounded-lg border border-outline-variant bg-surface-container-lowest px-2.5 py-1.5 font-mono-md text-mono-md text-on-surface-variant"
                    >
                      <span className="truncate">
                        {detail.last_updated_footer || `Last updated: ${formatDate(detail.last_updated)}`}
                      </span>
                      <span className="ml-1 font-mono-sm text-[10px] text-outline">LOCKED</span>
                    </div>
                  </div>
                </div>

                <DiffPreview beforeText={detail.draft_text} afterText={draftText} />
              </div>

              {/* Single-Item Action Buttons */}
              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-outline-variant pt-4">
                <p className="font-body-sm text-[11px] text-on-surface-variant">
                  Single-row isolation: mutates strictly{" "}
                  <code className="font-mono-sm text-on-surface">{shortId(detail.draft_id)}</code> with
                  optimistic lock{" "}
                  <code className="font-mono-sm text-on-surface">
                    expected_version={detail.version}
                  </code>
                  .
                </p>

                <div className="flex flex-wrap items-center gap-2">
                  {isDirty ? (
                    <button
                      type="button"
                      onClick={() => {
                        setDraftText(detail.draft_text);
                        setCitationUrl(detail.citation_url);
                      }}
                      className="rounded-lg border border-outline-variant bg-surface-container-high px-3 py-1.5 font-label-md text-label-md text-on-surface-variant hover:text-on-surface"
                    >
                      Reset
                    </button>
                  ) : null}

                  <button
                    type="button"
                    disabled={
                      !isDirty || !sentenceValid || piiScan.hasPII || actionBusy !== null
                    }
                    onClick={() => void handleSaveEdit()}
                    className="rounded-lg border border-secondary/50 bg-secondary-container/20 px-3.5 py-1.5 font-label-md text-label-md font-semibold text-secondary hover:bg-secondary-container/30 disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    {actionBusy === "save" ? "Saving…" : "Save Edit"}
                  </button>

                  <button
                    type="button"
                    disabled={actionBusy !== null || detail.status === "REJECTED"}
                    onClick={() => void handleStatusChange("reject")}
                    className="rounded-lg border border-rose-500/45 bg-rose-500/15 px-3.5 py-1.5 font-label-md text-label-md font-semibold text-error hover:bg-rose-500/25 disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    {actionBusy === "reject" ? "Rejecting…" : "Reject Draft"}
                  </button>

                  <button
                    type="button"
                    disabled={actionBusy !== null || isDirty || detail.status === "APPROVED"}
                    title={isDirty ? "Save or reset your pending edit before approving" : undefined}
                    onClick={() => void handleStatusChange("approve")}
                    className="rounded-lg bg-primary-container px-4 py-1.5 font-label-md text-label-md font-semibold text-on-primary-container hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    {actionBusy === "approve" ? "Approving…" : "Approve Draft"}
                  </button>
                </div>
              </div>

              {/* Immutable Revision Audit Trail */}
              {detail.revisions && detail.revisions.length > 0 ? (
                <div className="space-y-2 border-t border-outline-variant pt-3.5">
                  <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                    Immutable Draft Revision History ({detail.revisions.length})
                  </p>
                  <div className="space-y-2">
                    {detail.revisions.map((rev) => (
                      <div
                        key={rev.revision_id}
                        className="rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-2.5 text-xs"
                      >
                        <div className="flex items-center justify-between font-body-sm text-[11px] text-on-surface-variant">
                          <span>
                            v{rev.version} by{" "}
                            <strong className="text-on-surface">{rev.editor_id}</strong>
                          </span>
                          <span className="font-mono-sm text-mono-sm">
                            {formatDateTime(rev.edited_at)}
                          </span>
                        </div>
                        <DiffPreview
                          beforeText={rev.previous_text}
                          afterText={rev.new_text}
                          title={`Diff → v${rev.version}`}
                        />
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
