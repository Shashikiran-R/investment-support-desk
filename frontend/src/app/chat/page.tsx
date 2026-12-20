"use client";

import Link from "next/link";
import React, { useEffect, useMemo, useRef, useState } from "react";

import { CategoryChips, DEFAULT_SUPPORTED_CATEGORIES } from "@/components/CategoryChips";
import { FactCard } from "@/components/FactCard";
import { PIIWarningBanner } from "@/components/PIIWarningBanner";
import { TrustDrawer } from "@/components/TrustDrawer";
import { Badge, ErrorBanner, PageHeader } from "@/components/ui";
import {
  api,
  ApiError,
  ChatResponse,
  COUNTS_CHANGED_EVENT,
  notifyCountsChanged,
  SupportedCategory,
  TrackedEntity,
} from "@/lib/api";
import { cx, formatDate, hostnameOf } from "@/lib/format";
import { redactPII, scanForPII } from "@/lib/pii";

interface ChatTurn {
  id: string;
  userPrompt: string;
  response: ChatResponse;
  escalatedDraftId: string | null;
  escalating: boolean;
}

const QUICK_PROMPT_CHIPS = [
  "What is the exit load and TER of HDFC Mid-Cap Opportunities Fund?",
  "What is the current NAV of HDFC Flexi Cap Fund?",
  "What is the live share price and ISIN of TCS?",
  "My KYC verification is stuck on Groww — what should I check?",
  "Which fund is better: HDFC Mid-Cap or SBI Small Cap?",
  "Who won the Cricket World Cup?",
];

export default function ChatPage() {
  const [entities, setEntities] = useState<TrackedEntity[]>([]);
  const [categories, setCategories] = useState<SupportedCategory[]>(DEFAULT_SUPPORTED_CATEGORIES);
  const [query, setQuery] = useState("");
  const [recordInQueue, setRecordInQueue] = useState(true);
  const [autocompleteOpen, setAutocompleteOpen] = useState(false);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<ApiError | string | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let active = true;
    api
      .entities("", 100)
      .then((res) => {
        if (!active) return;
        setEntities(res.entities);
        if (res.supported_data_categories?.length) {
          setCategories(res.supported_data_categories);
        }
      })
      .catch(() => {
        // Fallback categories remain rendered cleanly if backend isn't booted yet
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (turns.length > 0) {
      endRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [turns.length]);

  const piiScan = useMemo(() => scanForPII(query), [query]);

  const matchedEntities = useMemo(() => {
    const trimmed = query.trim().toLowerCase();
    if (trimmed.length < 2 || entities.length === 0) return [];
    const tokens = trimmed.split(/\s+/).filter((t) => t.length >= 2);
    const lastToken = tokens[tokens.length - 1] ?? trimmed;

    return entities
      .filter((ent) => {
        const hay = [
          ent.entity_slug,
          ent.title,
          ent.ticker_nse ?? "",
          ent.amc_name ?? "",
          ...(ent.aliases ?? []),
        ]
          .join(" ")
          .toLowerCase();
        return hay.includes(trimmed) || (lastToken.length >= 2 && hay.includes(lastToken));
      })
      .slice(0, 6);
  }, [query, entities]);

  const insertEntityTemplate = (ent: TrackedEntity, mode: "facts" | "live") => {
    const prompt =
      ent.asset_type === "MUTUAL_FUND"
        ? mode === "live"
          ? `What is the current NAV of ${ent.title}?`
          : `What is the exit load, expense ratio (TER), and minimum SIP of ${ent.title}?`
        : mode === "live"
          ? `What is the live share price of ${ent.title}?`
          : `What is the ISIN, NSE symbol, and sector of ${ent.title}?`;
    setQuery(prompt);
    setAutocompleteOpen(false);
  };

  const sendQuestion = async (rawText: string) => {
    const text = rawText.trim();
    if (!text || submitting) return;
    setSubmitting(true);
    setError(null);
    setAutocompleteOpen(false);

    try {
      const res = await api.chat(text, recordInQueue);
      setTurns((prev) => [
        ...prev,
        {
          id: res.question_id ?? res.draft_id ?? `${Date.now()}`,
          userPrompt:
            piiScan.hasPII || res.pii_blocked
              ? "[Submitted message — scrubbed by Zero-PII guard]"
              : text,
          response: res,
          escalatedDraftId: res.draft_id,
          escalating: false,
        },
      ]);
      setQuery("");
      notifyCountsChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleEscalate = async (turnId: string, questionText: string) => {
    setTurns((prev) =>
      prev.map((t) => (t.id === turnId ? { ...t, escalating: true } : t)),
    );
    try {
      const draft = await api.submitQuestion(questionText);
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId
            ? { ...t, escalating: false, escalatedDraftId: draft.draft_id }
            : t,
        ),
      );
      window.dispatchEvent(new Event(COUNTS_CHANGED_EVENT));
    } catch (err) {
      setTurns((prev) =>
        prev.map((t) => (t.id === turnId ? { ...t, escalating: false } : t)),
      );
      setError(err instanceof ApiError ? err : String(err));
    }
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6 pb-8">
      <PageHeader
        eyebrow="Investor Experience • Loop 2 (Response Loop)"
        title="Retail Investor Support Chat"
        subtitle="Facts-only answers across 30 Direct-Plan Mutual Funds (anchored by 5 mandatory HDFC schemes), 30 NSE/BSE Equities, Groww Help Center workflows, and SEBI/AMFI rules — max 3 sentences with 1 verified official link."
        actions={
          <div className="flex items-center gap-3">
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface">
              <input
                type="checkbox"
                checked={recordInQueue}
                onChange={(e) => setRecordInQueue(e.target.checked)}
                className="h-4 w-4 rounded border-outline-variant bg-surface-container-lowest text-primary-container accent-emerald-500"
              />
              <span>Log to Support Queue</span>
            </label>
            {turns.length > 0 ? (
              <button
                type="button"
                onClick={() => setTurns([])}
                className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface transition hover:bg-surface-container-high"
              >
                <span className="material-symbols-outlined text-[16px]">add</span>
                <span>New Session</span>
              </button>
            ) : null}
          </div>
        }
      />

      <ErrorBanner error={error} onDismiss={() => setError(null)} />

      {turns.length === 0 ? (
        <section className="space-y-5">
          <div className="rounded-xl border border-outline-variant bg-surface-container-low p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="font-title-md text-title-md text-on-surface">
                  Explore Our 4 Verified Data Categories
                </h2>
                <p className="font-body-sm text-body-sm text-on-surface-variant">
                  Click any category card or sample question below to run a live grounded query.
                </p>
              </div>
              <Badge tone="emerald">
                {entities.length > 0
                  ? `${entities.length} Tracked Entities Loaded`
                  : "60 MF + Stock Corpus"}
              </Badge>
            </div>
            <CategoryChips
              categories={categories}
              onSelectPrompt={(prompt) => void sendQuestion(prompt)}
            />
          </div>

          <div className="space-y-2">
            <p className="font-label-sm text-label-sm font-semibold uppercase tracking-wider text-outline">
              Quick Evaluation Prompts (Facts, Live Quotes, Policy Refusal &amp; Fallback)
            </p>
            <div className="flex flex-wrap gap-2">
              {QUICK_PROMPT_CHIPS.map((chip) => (
                <button
                  key={chip}
                  type="button"
                  onClick={() => void sendQuestion(chip)}
                  disabled={submitting}
                  className="rounded-full border border-outline-variant bg-surface-container px-3 py-1.5 font-body-sm text-body-sm text-on-surface-variant transition hover:border-primary/40 hover:bg-surface-container-high hover:text-primary disabled:opacity-50"
                >
                  {chip}
                </button>
              ))}
            </div>
          </div>
        </section>
      ) : (
        <section className="space-y-5">
          {turns.map((turn) => {
            const { response } = turn;
            const prov = response.retrieval_provenance;
            const isFallback =
              prov.retrieval_mode === "FALLBACK" || prov.coverage_status === "NOT_COVERED";
            const isRefusal = prov.retrieval_mode === "REFUSAL";
            const isPiiBlocked = response.pii_blocked || prov.retrieval_mode === "PII_BLOCKED";

            return (
              <div key={turn.id} className="space-y-3">
                <div className="flex justify-end">
                  <div className="max-w-2xl rounded-xl rounded-tr-sm border border-primary/30 bg-primary-container/10 px-4 py-2.5 font-body-md text-body-md text-on-surface">
                    {response.pii_blocked ? response.sanitized_question : turn.userPrompt}
                  </div>
                </div>

                <div
                  className={cx(
                    "space-y-3.5 rounded-xl border p-5",
                    isPiiBlocked
                      ? "border-rose-500/40 bg-error-container/20"
                      : isRefusal
                        ? "border-amber-500/35 bg-amber-950/15"
                        : "border-outline-variant bg-surface-container",
                  )}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge
                        tone={
                          isPiiBlocked
                            ? "rose"
                            : isRefusal
                              ? "amber"
                              : prov.retrieval_mode === "CANONICAL_REUSE"
                                ? "violet"
                                : "emerald"
                        }
                      >
                        {isPiiBlocked
                          ? "Zero-PII Firewall Blocked"
                          : isRefusal
                            ? "SEBI/AMFI Facts-Only Refusal"
                            : isFallback
                              ? "Out-of-Context Capability Fallback"
                              : "Verified Official Facts"}
                      </Badge>
                      <Badge tone="slate">
                        <span className="tabular-nums">{response.sentence_count} / 3 sentences</span>
                      </Badge>
                      {prov.reused_explainer_id ? (
                        <Link href={`/explainers?highlight=${prov.reused_explainer_id}`}>
                          <Badge tone="violet" className="hover:border-tertiary">
                            Reused Canonical Explainer ↗
                          </Badge>
                        </Link>
                      ) : null}
                    </div>

                    {turn.escalatedDraftId ? (
                      <Link
                        href={`/queue?draft=${turn.escalatedDraftId}`}
                        className="font-label-sm text-label-sm font-medium text-secondary hover:underline"
                      >
                        Logged in Queue ↗
                      </Link>
                    ) : null}
                  </div>

                  <p className="whitespace-pre-line font-body-lg text-body-lg leading-relaxed text-on-surface">
                    {response.answer}
                  </p>

                  {response.citation ? (
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-outline-variant bg-surface-container-lowest/80 px-3.5 py-2 font-body-sm text-body-sm">
                      <a
                        href={response.citation.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-2 font-medium text-primary hover:underline"
                      >
                        <span>Source: {response.citation.title}</span>
                        <span className="rounded border border-outline-variant bg-surface-container-high px-1.5 py-0.5 font-mono-sm text-[10px] text-on-surface-variant">
                          {hostnameOf(response.citation.url)} ↗
                        </span>
                      </a>
                      <span className="font-mono-sm text-mono-sm text-outline">
                        {response.citation.last_updated_footer ||
                          `Last updated: ${formatDate(response.citation.last_updated)}`}
                      </span>
                    </div>
                  ) : null}

                  {response.fact_card ? <FactCard card={response.fact_card} /> : null}

                  {isFallback ? (
                    <div className="space-y-3 rounded-xl border border-outline-variant bg-surface-container-lowest/80 p-4">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                          <p className="font-label-md text-label-md font-semibold text-amber-300">
                            Not Covered in Verified Corpus — Transparent Search Log
                          </p>
                          <p className="mt-0.5 font-body-sm text-body-sm text-on-surface-variant">
                            Official documents searched before abstaining:{" "}
                            {response.attempted_docs.length > 0 ? (
                              <span className="text-on-surface">
                                {response.attempted_docs.join(" • ")}
                              </span>
                            ) : (
                              <span>Stage-0 domain pre-filter (0 matching corpus documents)</span>
                            )}
                          </p>
                        </div>

                        {turn.escalatedDraftId ? (
                          <Link
                            href={`/queue?draft=${turn.escalatedDraftId}`}
                            className="shrink-0 rounded-lg border border-secondary/40 bg-secondary-container/15 px-3 py-1.5 font-label-md text-label-md font-semibold text-secondary hover:bg-secondary-container/25"
                          >
                            Escalated to Support Queue →
                          </Link>
                        ) : (
                          <button
                            type="button"
                            disabled={turn.escalating}
                            onClick={() =>
                              void handleEscalate(turn.id, response.sanitized_question)
                            }
                            className="shrink-0 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 font-label-md text-label-md font-semibold text-amber-200 hover:bg-amber-500/25 disabled:opacity-50"
                          >
                            {turn.escalating ? "Escalating…" : "Escalate to Support Queue"}
                          </button>
                        )}
                      </div>

                      <div>
                        <p className="mb-2 font-label-sm text-label-sm font-semibold uppercase tracking-wider text-outline">
                          Try One of Our 4 Supported Data Categories Instead
                        </p>
                        <CategoryChips
                          categories={
                            response.supported_categories?.length
                              ? response.supported_categories
                              : categories
                          }
                          onSelectPrompt={(prompt) => void sendQuestion(prompt)}
                          compact
                        />
                      </div>
                    </div>
                  ) : null}

                  <TrustDrawer
                    provenance={prov}
                    citation={response.citation}
                    attemptedDocs={response.attempted_docs}
                    draftId={turn.escalatedDraftId}
                  />
                </div>
              </div>
            );
          })}
          <div ref={endRef} />
        </section>
      )}

      <section className="sticky bottom-3 z-20 space-y-2 rounded-xl border border-outline-variant bg-surface-container-low/95 p-3.5 shadow-2xl backdrop-blur">
        <PIIWarningBanner
          scan={piiScan}
          onScrub={() => setQuery((q) => redactPII(q))}
          context="question"
        />

        {autocompleteOpen && matchedEntities.length > 0 ? (
          <div className="rounded-xl border border-outline-variant bg-surface-container p-2 shadow-lg">
            <div className="mb-1.5 flex items-center justify-between px-2 font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
              <span>Smart Entity Autocomplete (30 Mutual Funds + 30 Stocks)</span>
              <button
                type="button"
                onClick={() => setAutocompleteOpen(false)}
                className="text-on-surface-variant hover:text-on-surface"
              >
                Hide
              </button>
            </div>
            <div className="divide-y divide-outline-variant/60">
              {matchedEntities.map((ent) => (
                <div
                  key={ent.entity_slug}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-xs hover:bg-surface-container-high"
                >
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <Badge tone={ent.asset_type === "MUTUAL_FUND" ? "emerald" : "sky"}>
                        {ent.asset_type === "MUTUAL_FUND" ? "MF" : ent.ticker_nse ?? "STOCK"}
                      </Badge>
                      {ent.milestone_1_mandatory ? (
                        <Badge tone="amber">HDFC Core</Badge>
                      ) : null}
                      <span className="truncate font-medium text-on-surface">{ent.title}</span>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => insertEntityTemplate(ent, "facts")}
                      className="rounded border border-outline-variant bg-surface-container-lowest px-2 py-1 font-label-sm text-label-sm text-on-surface-variant hover:border-primary/40 hover:text-primary"
                    >
                      Key Facts
                    </button>
                    <button
                      type="button"
                      onClick={() => insertEntityTemplate(ent, "live")}
                      className="rounded border border-primary/35 bg-primary-container/10 px-2 py-1 font-label-sm text-label-sm text-primary hover:bg-primary-container/20"
                    >
                      {ent.asset_type === "MUTUAL_FUND" ? "Live NAV" : "Live Price"}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : null}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void sendQuestion(query);
          }}
          className="flex flex-col gap-2 sm:flex-row sm:items-end"
        >
          <div className="relative flex-1">
            <label htmlFor="investor-chat-input" className="sr-only">
              Ask a factual mutual fund, stock, or Groww platform question
            </label>
            <textarea
              id="investor-chat-input"
              rows={2}
              value={query}
              onFocus={() => setAutocompleteOpen(true)}
              onChange={(e) => {
                setQuery(e.target.value);
                setAutocompleteOpen(true);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void sendQuestion(query);
                }
              }}
              placeholder="Ask about HDFC Mid-Cap exit load, live TCS share price, KYC verification, or SEBI cut-off rules… (no PAN/Aadhaar/OTP)"
              className="w-full resize-none rounded-lg border border-outline-variant bg-surface-container-lowest px-3.5 py-2.5 font-body-md text-body-md text-on-surface placeholder-outline focus:border-primary focus:outline-none"
            />
          </div>

          <button
            type="submit"
            disabled={submitting || !query.trim()}
            className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-primary-container px-5 py-2.5 font-label-md text-label-md font-semibold text-on-primary-container transition hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <span className="material-symbols-outlined text-[18px]">send</span>
            <span>{submitting ? "Verifying…" : "Ask Support Desk"}</span>
          </button>
        </form>

        <div className="flex flex-wrap items-center justify-between gap-2 px-1 font-label-sm text-label-sm text-outline">
          <span>
            Facts-only SEBI/AMFI scope • No investment advice, fund comparisons, or return
            projections.
          </span>
          <span>Zero-PII enforced client &amp; server-side</span>
        </div>
      </section>
    </div>
  );
}
