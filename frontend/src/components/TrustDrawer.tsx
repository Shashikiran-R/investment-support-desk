"use client";

import Link from "next/link";
import React, { useState } from "react";

import { Badge } from "@/components/ui";
import { Citation, RetrievalProvenance } from "@/lib/api";
import { hostnameOf, RETRIEVAL_MODE_META } from "@/lib/format";

export function TrustDrawer({
  provenance,
  citation,
  attemptedDocs,
  draftId,
}: {
  provenance: RetrievalProvenance;
  citation?: Citation | null;
  attemptedDocs?: string[];
  draftId?: string | null;
}) {
  const [open, setOpen] = useState(false);
  const modeMeta = RETRIEVAL_MODE_META[provenance.retrieval_mode] ?? {
    label: provenance.retrieval_mode,
    short: provenance.retrieval_mode,
    tone: "slate" as const,
  };

  const totalTokens =
    (provenance.telemetry?.total_prompt_tokens ?? 0) +
    (provenance.telemetry?.total_completion_tokens ?? 0);
  const latencyMs = Math.round(provenance.telemetry?.total_latency_ms ?? 0);

  return (
    <div className="rounded-xl border border-outline-variant bg-surface-container-lowest/80 text-xs">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full flex-wrap items-center justify-between gap-2 rounded-xl px-3.5 py-2.5 text-left transition hover:bg-surface-container-high/50"
      >
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1 font-label-md text-label-md font-semibold text-on-surface">
            <span className="material-symbols-outlined text-[16px]">
              {open ? "expand_more" : "chevron_right"}
            </span>
            How This Answer Was Built
          </span>
          <Badge tone={modeMeta.tone}>{modeMeta.short}</Badge>
          <Badge tone={provenance.reviewer_passed ? "emerald" : "amber"}>
            {provenance.reviewer_passed
              ? "Reviewer: SEBI/AMFI Pass"
              : `Reviewer: ${provenance.reviewer_verdict}`}
          </Badge>
          {provenance.is_faq_spike ? (
            <Badge tone="rose">
              Spike &ge;5x/wk ({provenance.topic_question_count_7d})
            </Badge>
          ) : provenance.is_emerging_spike ? (
            <Badge tone="amber">
              Emerging {provenance.topic_question_count_7d}x/wk
            </Badge>
          ) : null}
        </div>

        <div className="flex items-center gap-2 font-mono-sm text-mono-sm tabular-nums text-outline">
          <span>{latencyMs} ms</span>
          <span>•</span>
          <span>{totalTokens} tok</span>
        </div>
      </button>

      {open ? (
        <div className="space-y-3 border-t border-outline-variant px-3.5 py-3 text-on-surface-variant">
          <div className="grid gap-2 sm:grid-cols-3">
            <div className="rounded-lg border border-outline-variant bg-surface-container p-2.5">
              <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                Retrieval Path
              </p>
              <p className="mt-0.5 font-label-md text-label-md font-medium text-on-surface">
                {modeMeta.label}
              </p>
              <p className="mt-0.5 font-mono-sm text-mono-sm text-on-surface-variant">
                Tier-2: {provenance.tier2_searches_executed} • Live:{" "}
                {provenance.live_calls_executed} • Iters: {provenance.retrieval_iterations}
              </p>
            </div>

            <div className="rounded-lg border border-outline-variant bg-surface-container p-2.5">
              <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                Orchestrator &amp; Topic
              </p>
              <p className="mt-0.5 font-label-md text-label-md font-medium text-on-surface">
                {provenance.intent} ({provenance.classification_stage})
              </p>
              <p
                className="mt-0.5 truncate font-body-sm text-[11px] text-on-surface-variant"
                title={provenance.canonical_topic_key}
              >
                Topic: <code className="font-mono-sm text-on-surface">{provenance.canonical_topic_key}</code>{" "}
                ({provenance.topic_question_count_7d} in 7d)
              </p>
            </div>

            <div className="rounded-lg border border-outline-variant bg-surface-container p-2.5">
              <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                Adversarial Reviewer
              </p>
              <p className="mt-0.5 font-label-md text-label-md font-medium text-on-surface">
                {provenance.reviewer_passed
                  ? "Zero Advice • Entailment Verified"
                  : provenance.reviewer_verdict}
              </p>
              <p className="mt-0.5 font-mono-sm text-mono-sm text-on-surface-variant">
                Queue: {provenance.routing_queue} • Revisions:{" "}
                {provenance.telemetry?.revision_loops_executed ?? 0}
              </p>
            </div>
          </div>

          {provenance.reused_explainer_id ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-tertiary/35 bg-tertiary-container/10 px-3 py-2 text-tertiary">
              <span>
                Served via <strong>Tier-1 Canonical Explainer Fast-Path</strong> (0 Tier-2 chunk
                searches):{" "}
                <span className="font-medium text-on-surface">
                  {provenance.reused_explainer_title ?? provenance.reused_explainer_id}
                </span>
              </span>
              <Link
                href={`/explainers?highlight=${provenance.reused_explainer_id}`}
                className="font-semibold text-tertiary underline hover:text-on-surface"
              >
                View Canonical Explainer →
              </Link>
            </div>
          ) : null}

          {provenance.reviewer_flags && provenance.reviewer_flags.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-label-sm text-label-sm font-medium text-amber-300">
                Reviewer Flags:
              </span>
              {provenance.reviewer_flags.map((flag) => (
                <Badge key={flag} tone="amber">
                  {flag}
                </Badge>
              ))}
            </div>
          ) : null}

          {provenance.tool_calls && provenance.tool_calls.length > 0 ? (
            <div>
              <p className="mb-1 font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                Agent Tool Trajectory
              </p>
              <div className="space-y-1">
                {provenance.tool_calls.map((tc, i) => (
                  <div
                    key={`${tc.tool_name}-${i}`}
                    className="flex flex-wrap items-center justify-between gap-2 rounded border border-outline-variant bg-surface-container px-2.5 py-1.5 font-mono-sm text-mono-sm"
                  >
                    <span className="text-primary">
                      {tc.tool_name}({JSON.stringify(tc.arguments)})
                    </span>
                    <span className="text-on-surface-variant">
                      [{tc.status}] {tc.result_summary ?? ""}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          ) : null}

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-outline-variant pt-2 font-mono-sm text-mono-sm text-outline">
            <div className="flex flex-wrap gap-3 tabular-nums">
              <span>Orch: {Math.round(provenance.telemetry?.orchestrator?.latency_ms ?? 0)}ms</span>
              <span>RAG: {Math.round(provenance.telemetry?.rag_agent?.latency_ms ?? 0)}ms</span>
              <span>Rev: {Math.round(provenance.telemetry?.reviewer?.latency_ms ?? 0)}ms</span>
              <span>
                Tokens: {provenance.telemetry?.total_prompt_tokens ?? 0}p /{" "}
                {provenance.telemetry?.total_completion_tokens ?? 0}c
              </span>
            </div>

            <div className="flex items-center gap-3 font-sans">
              {citation ? (
                <a
                  href={citation.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-primary hover:underline"
                >
                  {hostnameOf(citation.url)} ↗
                </a>
              ) : null}
              {draftId ? (
                <Link
                  href={`/queue?draft=${draftId}`}
                  className="text-secondary hover:underline"
                >
                  Inspect in Support Queue →
                </Link>
              ) : null}
            </div>
          </div>

          {attemptedDocs && attemptedDocs.length > 0 ? (
            <p className="font-body-sm text-[11px] text-outline">
              Searched official documents: {attemptedDocs.join(" • ")}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
