"use client";

import React, { useState } from "react";

import { PIIWarningBanner } from "@/components/PIIWarningBanner";
import { Badge, ErrorBanner, PageHeader } from "@/components/ui";
import { api, ApiError, PortfolioFactsResponse } from "@/lib/api";
import { cx, formatINR, hostnameOf } from "@/lib/format";
import { redactPII, scanForPII } from "@/lib/pii";

export default function PortfolioPage() {
  const [mode, setMode] = useState<"demo" | "kite">("demo");
  const [apiKey, setApiKey] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [question, setQuestion] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | string | null>(null);
  const [report, setReport] = useState<PortfolioFactsResponse | null>(null);

  const piiScan = scanForPII(question);

  const runDiagnostic = async (overrideQuestion?: string) => {
    if (loading) return;
    setLoading(true);
    setError(null);
    const q = (overrideQuestion ?? question).trim();
    try {
      const res = await api.portfolioFacts({
        demo_mode: mode === "demo",
        access_token: mode === "kite" && accessToken.trim() ? accessToken.trim() : undefined,
        api_key: mode === "kite" && apiKey.trim() ? apiKey.trim() : undefined,
        question: q || undefined,
      });
      setReport(res);
      if (mode === "kite") {
        setAccessToken("");
      }
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 pb-10">
      <PageHeader
        eyebrow="Opt-In Value-Add Extension • Ephemeral Read-Only Broker MCP"
        title="Read-Only Portfolio Facts Diagnostic"
        subtitle="Connect an opt-in ephemeral Zerodha Kite MCP session (or launch the zero-credential sandbox) strictly in request memory to inspect factual asset allocation, sector weights, weighted Mutual Fund TER, and exit-load windows."
      />

      {/* Mandatory Prominent Disclaimer Banner */}
      <div className="rounded-xl border border-amber-500/45 bg-amber-950/30 px-5 py-3.5 text-center">
        <p className="inline-flex items-center gap-2 font-label-md text-label-md font-bold uppercase tracking-widest text-amber-300">
          <span className="material-symbols-outlined text-[18px]">warning</span>
          <span>Facts-Only Diagnostic — Zero Data Stored — Not Investment Advice</span>
        </p>
        <p className="mt-1 font-body-sm text-body-sm text-amber-100/90">
          Tokens and holdings are processed strictly in ephemeral request memory, never written to
          PostgreSQL or logs, and wiped immediately after response serialization. Any rebalance or
          buy/sell recommendation prompt is deterministically refused under SEBI/AMFI rules.
        </p>
      </div>

      <ErrorBanner error={error} onDismiss={() => setError(null)} />

      {/* Connection & Optional Question Form */}
      <section className="space-y-4 rounded-xl border border-outline-variant bg-surface-container p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setMode("demo")}
              className={cx(
                "rounded-lg border px-3.5 py-1.5 font-label-md text-label-md font-semibold transition",
                mode === "demo"
                  ? "border-primary/45 bg-primary-container/15 text-primary"
                  : "border-outline-variant bg-surface-container-lowest text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface",
              )}
            >
              Sandbox Demo Portfolio (Zero Credentials)
            </button>
            <button
              type="button"
              onClick={() => setMode("kite")}
              className={cx(
                "rounded-lg border px-3.5 py-1.5 font-label-md text-label-md font-semibold transition",
                mode === "kite"
                  ? "border-secondary/45 bg-secondary-container/15 text-secondary"
                  : "border-outline-variant bg-surface-container-lowest text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface",
              )}
            >
              Ephemeral Zerodha Kite OAuth Token
            </button>
          </div>
          <Badge tone="emerald">0 DB / Log Persistence</Badge>
        </div>

        {mode === "kite" ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="block font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                Kite Connect API Key (Ephemeral)
              </label>
              <input
                type="password"
                autoComplete="off"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder="Wiped immediately after request"
                className="mt-1 w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2 font-mono-md text-mono-md text-on-surface placeholder-outline focus:border-secondary focus:outline-none"
              />
            </div>
            <div>
              <label className="block font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                Read-Only OAuth Access Token (Ephemeral)
              </label>
              <input
                type="password"
                autoComplete="off"
                value={accessToken}
                onChange={(e) => setAccessToken(e.target.value)}
                placeholder="Sent in memory only • never stored"
                className="mt-1 w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-2 font-mono-md text-mono-md text-on-surface placeholder-outline focus:border-secondary focus:outline-none"
              />
            </div>
          </div>
        ) : null}

        <PIIWarningBanner
          scan={piiScan}
          onScrub={() => setQuestion((q) => redactPII(q))}
          context="question"
        />

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <input
            type="text"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="Optional portfolio question (try 'Should I rebalance or sell any fund?' to test SEBI/AMFI refusal)…"
            className="flex-1 rounded-lg border border-outline-variant bg-surface-container-lowest px-3.5 py-2 font-body-md text-body-md text-on-surface placeholder-outline focus:border-primary focus:outline-none"
          />
          <button
            type="button"
            disabled={loading || piiScan.hasPII}
            onClick={() => void runDiagnostic()}
            className="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-lg bg-primary-container px-4 py-2 font-label-md text-label-md font-semibold text-on-primary-container transition hover:opacity-95 disabled:opacity-50"
          >
            <span className="material-symbols-outlined text-[16px]">pie_chart</span>
            <span>{loading ? "Computing Ephemeral Facts…" : "Compute Portfolio Facts"}</span>
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => {
              const q = "Should I rebalance my portfolio and sell HDFC Mid-Cap?";
              setQuestion(q);
              void runDiagnostic(q);
            }}
            className="shrink-0 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-2 font-label-md text-label-md font-medium text-amber-200 transition hover:bg-amber-500/20"
          >
            Test Advice Refusal
          </button>
        </div>
      </section>

      {/* Diagnostic Output */}
      {report ? (
        report.advice_refused ? (
          <section className="space-y-3 rounded-xl border border-amber-500/45 bg-amber-950/25 p-5 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Badge tone="amber">SEBI / AMFI Rebalance &amp; Advice Refusal Triggered</Badge>
              <Badge tone="emerald">Zero Persistence Verified</Badge>
            </div>
            <p className="font-body-lg text-body-lg leading-relaxed text-on-surface">
              {report.refusal_message}
            </p>
            {report.reviewer_flags?.length ? (
              <div className="flex flex-wrap gap-1.5">
                {report.reviewer_flags.map((f) => (
                  <Badge key={f} tone="amber">
                    {f}
                  </Badge>
                ))}
              </div>
            ) : null}
            {report.official_educational_reference ? (
              <a
                href={report.official_educational_reference.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-block font-label-md text-label-md font-semibold text-primary hover:underline"
              >
                Official Educational Guide: {report.official_educational_reference.title} ↗
              </a>
            ) : null}
          </section>
        ) : (
          <div className="space-y-5">
            {/* Headline Metrics */}
            <section className="grid gap-3 sm:grid-cols-3">
              <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
                <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                  Total Portfolio Value (Ephemeral)
                </p>
                <p className="mt-1 font-headline-md text-headline-md tabular-nums text-on-surface">
                  {formatINR(report.total_portfolio_value_inr)}
                </p>
                <p className="mt-0.5 font-mono-sm text-mono-sm text-primary">
                  Mode: {report.session_mode ?? "ephemeral"}
                </p>
              </div>

              <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
                <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                  Weighted Mutual Fund TER
                </p>
                <p className="mt-1 font-headline-md text-headline-md tabular-nums text-primary">
                  {report.mutual_fund_ter_summary
                    ? `${report.mutual_fund_ter_summary.weighted_average_ter_pct.toFixed(2)}%`
                    : "—"}
                </p>
                <p className="mt-0.5 font-body-sm text-body-sm tabular-nums text-on-surface-variant">
                  Est. annual TER:{" "}
                  {formatINR(report.mutual_fund_ter_summary?.estimated_annual_ter_cost_inr)} (
                  {report.mutual_fund_ter_summary?.direct_plan_share_pct ?? 0}% Direct)
                </p>
              </div>

              <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
                <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                  Asset Class Split
                </p>
                <div className="mt-1.5 space-y-1 font-body-sm text-body-sm">
                  {Object.entries(report.asset_allocation ?? {}).map(([cls, info]) => (
                    <div key={cls} className="flex items-center justify-between">
                      <span className="text-on-surface-variant">{cls}</span>
                      <span className="font-mono-md text-mono-md font-semibold tabular-nums text-on-surface">
                        {info.weight_pct.toFixed(1)}% ({formatINR(info.value_inr, 0)})
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </section>

            {/* Direct Equity Sector Concentration */}
            {report.equity_sector_concentration?.length ? (
              <section className="rounded-xl border border-outline-variant bg-surface-container p-5">
                <h2 className="font-title-md text-title-md text-on-surface">
                  Direct Equity Sector Concentration (Descriptive Only)
                </h2>
                <div className="mt-3 grid gap-2.5 sm:grid-cols-3">
                  {report.equity_sector_concentration.map((sec) => (
                    <div
                      key={sec.sector}
                      className="rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-3 text-xs"
                    >
                      <p className="font-label-md text-label-md font-semibold text-on-surface">
                        {sec.sector}
                      </p>
                      <p className="mt-1 font-headline-sm text-headline-sm tabular-nums text-secondary">
                        {sec.share_of_direct_equity_pct.toFixed(1)}% of equity
                      </p>
                      <p className="font-mono-sm text-mono-sm tabular-nums text-on-surface-variant">
                        {formatINR(sec.value_inr, 0)} ({sec.share_of_total_portfolio_pct.toFixed(1)}%
                        of total)
                      </p>
                    </div>
                  ))}
                </div>
              </section>
            ) : null}

            {/* Mutual Fund Exit-Load Window Awareness */}
            {report.exit_load_windows?.length ? (
              <section className="space-y-3 rounded-xl border border-outline-variant bg-surface-container p-5">
                <h2 className="font-title-md text-title-md text-on-surface">
                  Official Mutual Fund Exit-Load Window Status
                </h2>
                <div className="grid gap-3 md:grid-cols-2">
                  {report.exit_load_windows.map((w) => (
                    <div
                      key={w.scheme_slug}
                      className="space-y-2 rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-4 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <Badge
                          tone={w.window_status === "EXIT_LOAD_FREE" ? "emerald" : "amber"}
                        >
                          {w.window_status === "EXIT_LOAD_FREE"
                            ? "Exit-Load Free Window Reached"
                            : `${w.days_remaining_to_free_exit}d Remaining in Exit-Load Window`}
                        </Badge>
                        <span className="font-mono-sm text-mono-sm tabular-nums text-on-surface-variant">
                          TER {w.expense_ratio_pct}% • {w.plan_type}
                        </span>
                      </div>
                      <h3 className="font-title-md text-title-md text-on-surface">
                        {w.scheme_title}
                      </h3>
                      <p className="font-body-sm text-body-sm text-on-surface-variant">
                        {w.official_exit_load_rule}
                      </p>
                      <div className="flex items-center justify-between border-t border-outline-variant pt-2 font-mono-sm text-mono-sm text-outline">
                        <span className="tabular-nums">
                          Held {w.holding_days}d / {w.required_window_days}d •{" "}
                          {formatINR(w.current_value_inr, 0)}
                        </span>
                        <a
                          href={w.official_source_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="font-sans text-primary hover:underline"
                        >
                          {hostnameOf(w.official_source_url)} ↗
                        </a>
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            ) : null}
          </div>
        )
      ) : null}
    </div>
  );
}
