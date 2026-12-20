"use client";

import Link from "next/link";
import React, { useState } from "react";

import { Badge, ErrorBanner, PageHeader, SkeletonCard } from "@/components/ui";
import { api } from "@/lib/api";
import { cx, formatDateTime, hostnameOf, shortId } from "@/lib/format";
import { useApi, useQueryParam } from "@/lib/hooks";

type StatusFilter = "ALL" | "ACTIVE" | "STAGED" | "REJECTED";

export default function ExplainersPage() {
  const highlightedId = useQueryParam("highlight");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});

  const explainersState = useApi(
    () => api.explainers(statusFilter === "ALL" ? undefined : statusFilter),
    [statusFilter],
  );

  const toggleExpanded = (id: string) => {
    setExpandedIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const data = explainersState.data;
  const counts = data?.counts;
  const items = data?.items ?? [];

  return (
    <div className="mx-auto max-w-6xl space-y-6 pb-10">
      <PageHeader
        eyebrow="Cross-Loop Intelligence (Loop 1 → Loop 2) • Tier-1 RAG Fast-Path"
        title="Canonical Explainers Gallery"
        subtitle="Factual <=6-bullet explainers synthesized by the Weekly Loop with 2 distinct allowlisted official links. Once approved at the HITL MCP Gate (PUBLISH_CANONICAL_EXPLAINER), matching investor questions in /chat execute via Tier-1 Canonical Reuse (tier2_searches_executed == 0)."
        actions={
          <button
            type="button"
            onClick={() => void explainersState.reload()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface transition hover:bg-surface-container-high"
          >
            <span className="material-symbols-outlined text-[16px]">refresh</span>
            <span>Refresh Explainers</span>
          </button>
        }
      />

      <ErrorBanner
        error={explainersState.error}
        onRetry={() => void explainersState.reload()}
      />

      {/* Telemetry Summary Strip */}
      <section className="grid gap-3 sm:grid-cols-4">
        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Active Tier-1 Explainers
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-primary">
            {counts?.active ?? 0}
          </p>
        </div>
        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Staged Awaiting Approval
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-amber-300">
            {counts?.staged ?? 0}
          </p>
        </div>
        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Total Response Loop Reuses
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-tertiary">
            {counts?.total_reuses ?? 0}
          </p>
        </div>
        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Governance Caps
          </p>
          <p className="mt-1 font-title-md text-title-md text-on-surface">&le;6 Bullets • 2 Links</p>
          <p className="font-body-sm text-[11px] text-on-surface-variant">~70% Token Savings</p>
        </div>
      </section>

      {/* Filter Pills */}
      <div className="flex flex-wrap gap-1.5 border-b border-outline-variant pb-3">
        {(
          [
            { key: "ALL", label: `All (${counts?.total ?? 0})` },
            { key: "ACTIVE", label: `Active (${counts?.active ?? 0})` },
            { key: "STAGED", label: `Staged (${counts?.staged ?? 0})` },
            { key: "REJECTED", label: `Rejected (${counts?.rejected ?? 0})` },
          ] as Array<{ key: StatusFilter; label: string }>
        ).map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setStatusFilter(tab.key)}
            className={cx(
              "rounded-lg border px-3 py-1.5 font-label-md text-label-md transition",
              statusFilter === tab.key
                ? "border-tertiary/45 bg-tertiary-container/15 text-tertiary"
                : "border-outline-variant bg-surface-container text-on-surface-variant hover:text-on-surface",
            )}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Explainer Cards */}
      {explainersState.loading && items.length === 0 ? (
        <div className="grid gap-4 lg:grid-cols-2">
          <SkeletonCard lines={5} />
          <SkeletonCard lines={5} />
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-xl border border-outline-variant bg-surface-container p-8 text-center font-body-sm text-body-sm text-on-surface-variant">
          <p className="font-title-md text-title-md text-on-surface">
            No Canonical Explainers Yet
          </p>
          <p className="mt-1">
            Run the Weekly Loop in{" "}
            <Link href="/pulse" className="text-primary underline">
              /pulse
            </Link>{" "}
            and approve <code className="font-mono-sm">PUBLISH_CANONICAL_EXPLAINER</code> in{" "}
            <Link href="/approvals" className="text-amber-300 underline">
              /approvals
            </Link>{" "}
            to populate Tier-1 RAG.
          </p>
        </div>
      ) : (
        <div className="grid gap-5 lg:grid-cols-2">
          {items.map((ex) => {
            const isHighlighted = highlightedId === ex.explainer_id;
            const isExpanded = Boolean(expandedIds[ex.explainer_id] || isHighlighted);

            return (
              <article
                key={ex.explainer_id}
                className={cx(
                  "flex flex-col justify-between rounded-xl border p-5 transition",
                  isHighlighted
                    ? "border-tertiary bg-tertiary-container/15"
                    : ex.status === "ACTIVE"
                      ? "border-primary/30 bg-surface-container"
                      : "border-outline-variant bg-surface-container-low",
                )}
              >
                <div className="space-y-3.5">
                  <div className="flex flex-wrap items-start justify-between gap-2 border-b border-outline-variant pb-3">
                    <div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge
                          tone={
                            ex.status === "ACTIVE"
                              ? "emerald"
                              : ex.status === "STAGED"
                                ? "amber"
                                : "rose"
                          }
                        >
                          {ex.status}
                        </Badge>
                        <Badge tone="slate">{ex.bullet_count} / 6 bullets</Badge>
                        <code className="rounded border border-outline-variant bg-surface-container-lowest px-2 py-0.5 font-mono-sm text-[10px] text-on-surface-variant">
                          {ex.topic_key}
                        </code>
                      </div>
                      <h2 className="mt-2 font-headline-sm text-headline-sm text-on-surface">
                        {ex.topic_title}
                      </h2>
                    </div>
                  </div>

                  {/* Live Reuse Counter Banner */}
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-tertiary/35 bg-tertiary-container/10 px-3.5 py-2.5 text-xs">
                    <span className="font-label-md text-label-md font-semibold text-tertiary">
                      Reused in Response Loop:{" "}
                      <strong className="font-mono-md text-sm tabular-nums text-on-surface">
                        {ex.reuse_count}
                      </strong>{" "}
                      {ex.reuse_count === 1 ? "time" : "times"}
                    </span>

                    {ex.linked_question_ids.length > 0 ? (
                      <button
                        type="button"
                        onClick={() => toggleExpanded(ex.explainer_id)}
                        className="font-label-sm text-[11px] font-semibold text-tertiary underline hover:text-on-surface"
                      >
                        {isExpanded
                          ? "Hide Answered Questions"
                          : `View ${ex.linked_question_ids.length} Answered Question IDs`}
                      </button>
                    ) : ex.status === "STAGED" ? (
                      <Link
                        href="/approvals"
                        className="font-label-sm text-[11px] font-semibold text-amber-300 underline hover:text-on-surface"
                      >
                        Approve in /approvals to activate →
                      </Link>
                    ) : (
                      <span className="font-body-sm text-[11px] text-on-surface-variant">
                        Ready for Tier-1 match
                      </span>
                    )}
                  </div>

                  {/* Expandable Answered Question IDs */}
                  {isExpanded && ex.linked_question_ids.length > 0 ? (
                    <div className="rounded-lg border border-outline-variant bg-surface-container-lowest p-3 text-xs">
                      <p className="mb-1.5 font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                        Answered Investor Questions Served via Tier-1 Canonical Reuse
                      </p>
                      <div className="flex flex-wrap gap-1.5">
                        {ex.linked_question_ids.map((qid) => (
                          <Link
                            key={qid}
                            href={`/queue?question=${qid}`}
                            className="rounded border border-tertiary/35 bg-tertiary-container/10 px-2.5 py-1 font-mono-sm text-[11px] text-tertiary hover:bg-tertiary-container/25"
                          >
                            question_id: {shortId(qid)} ↗
                          </Link>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {/* <=6 Facts-Only Bullets */}
                  <ul className="list-inside list-disc space-y-1.5 font-body-sm text-body-sm leading-relaxed text-on-surface">
                    {ex.bullets.map((b, idx) => (
                      <li key={idx}>{b}</li>
                    ))}
                  </ul>

                  {/* 2 Distinct Clickable Official Source Links */}
                  <div className="space-y-1.5 rounded-lg border border-outline-variant bg-surface-container-lowest p-3 text-xs">
                    <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                      2 Distinct Verified Official Source Links
                    </p>
                    {ex.source_links.map((src, idx) => (
                      <a
                        key={`${src.source_id}-${idx}`}
                        href={src.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="flex items-center justify-between gap-2 rounded border border-outline-variant bg-surface-container px-2.5 py-1.5 text-primary hover:border-primary/40"
                      >
                        <span className="truncate font-label-md text-label-md font-medium">
                          {idx + 1}. {src.title}
                        </span>
                        <span className="shrink-0 font-mono-sm text-[10px] text-on-surface-variant">
                          {hostnameOf(src.url)} ↗
                        </span>
                      </a>
                    ))}
                  </div>
                </div>

                {/* Footer Metadata */}
                <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-outline-variant pt-3 font-mono-sm text-[11px] text-outline">
                  <span>
                    {ex.activated_at
                      ? `Activated: ${formatDateTime(ex.activated_at)}`
                      : `Created: ${formatDateTime(ex.created_at)}`}
                  </span>
                  <span>id: {shortId(ex.explainer_id)}</span>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
