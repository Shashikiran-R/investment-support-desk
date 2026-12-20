"use client";

import React from "react";

import { Badge } from "@/components/ui";
import { FactCardData } from "@/lib/api";
import { formatDate, formatDateTime, formatINR, hostnameOf } from "@/lib/format";

function FactCell({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-outline-variant bg-surface-container-lowest/80 px-3 py-2">
      <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
        {label}
      </p>
      <p className="mt-0.5 break-words font-mono-md text-mono-md font-medium tabular-nums text-on-surface">
        {value ?? "—"}
      </p>
    </div>
  );
}

export function FactCard({ card }: { card: FactCardData }) {
  const isMF = card.asset_type === "MUTUAL_FUND";

  return (
    <div className="rounded-xl border border-primary/30 bg-surface-container p-4">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-outline-variant pb-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone={isMF ? "emerald" : "sky"}>
              {isMF ? "Mutual Fund Fact Card" : "NSE / BSE Equity Fact Card"}
            </Badge>
            {isMF && card.category ? <Badge tone="slate">{card.category}</Badge> : null}
            {!isMF && card.sector ? <Badge tone="slate">{card.sector}</Badge> : null}
            {isMF && card.amfi_scheme_code ? (
              <Badge tone="slate">AMFI #{card.amfi_scheme_code}</Badge>
            ) : null}
            {!isMF && card.ticker_nse ? <Badge tone="slate">NSE: {card.ticker_nse}</Badge> : null}
          </div>
          <h4 className="font-title-md text-title-md text-on-surface">{card.title}</h4>
          {isMF && card.amc_name ? (
            <p className="font-body-sm text-body-sm text-on-surface-variant">{card.amc_name}</p>
          ) : null}
        </div>

        {/* Live NAV / Share Price highlight when present */}
        {isMF && card.latest_nav !== null && card.latest_nav !== undefined ? (
          <div className="rounded-lg border border-primary-container/35 bg-primary-container/10 px-3 py-1.5 text-right">
            <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-primary">
              Official AMFI NAV
            </p>
            <p className="font-mono-md text-base font-bold tabular-nums text-on-surface">
              {formatINR(card.latest_nav, 4)}
            </p>
            {card.as_of ? (
              <p className="font-mono-sm text-[10px] text-primary/80">
                As of {formatDateTime(card.as_of)}
              </p>
            ) : null}
          </div>
        ) : null}

        {!isMF && card.latest_price !== null && card.latest_price !== undefined ? (
          <div className="rounded-lg border border-secondary/35 bg-secondary-container/10 px-3 py-1.5 text-right">
            <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-secondary">
              Official Exchange Quote
            </p>
            <p className="font-mono-md text-base font-bold tabular-nums text-on-surface">
              {formatINR(card.latest_price, 2)}
            </p>
            {card.as_of ? (
              <p className="font-mono-sm text-[10px] text-secondary/80">
                As of {formatDateTime(card.as_of)}
              </p>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Structured Key Facts Grid */}
      {isMF ? (
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          <FactCell label="Direct Plan TER" value={card.expense_ratio_direct || "—"} />
          <FactCell
            label="Minimum SIP"
            value={card.min_sip_inr ? formatINR(card.min_sip_inr, 0) : "—"}
          />
          <FactCell label="Lock-In Period" value={card.lock_in_period || "None"} />
          <FactCell label="Riskometer" value={card.riskometer || "—"} />
          <FactCell label="Benchmark" value={card.benchmark_index || "—"} />
          <FactCell
            label="Latest NAV"
            value={
              card.latest_nav !== null && card.latest_nav !== undefined
                ? `${formatINR(card.latest_nav, 4)}${card.as_of ? ` (${formatDate(card.as_of)})` : ""}`
                : "Ask for live NAV"
            }
          />
          {card.exit_load ? (
            <div className="sm:col-span-3">
              <FactCell label="Official Exit Load Slab" value={card.exit_load} />
            </div>
          ) : null}
        </div>
      ) : (
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          <FactCell label="NSE Symbol" value={card.ticker_nse || "—"} />
          <FactCell label="BSE Code" value={card.bse_code || "—"} />
          <FactCell label="ISIN" value={card.isin || "—"} />
          <FactCell label="Sector" value={card.sector || "—"} />
          <FactCell label="Market Cap Tier" value={card.market_cap_category || "—"} />
          <FactCell label="Settlement" value={card.settlement_cycle || "T+1 Rolling"} />
        </div>
      )}

      {/* Official Source & Programmatic Last Updated Footer */}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-outline-variant pt-2.5 font-body-sm text-[11px] text-on-surface-variant">
        <a
          href={card.citation_url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1.5 font-medium text-primary hover:underline"
        >
          <span>Official Source: {card.citation_title}</span>
          <span className="rounded border border-outline-variant bg-surface-container-high px-1.5 py-0.5 font-mono-sm text-[10px] text-on-surface-variant">
            {hostnameOf(card.citation_url)} ↗
          </span>
        </a>
        <span className="font-mono-sm text-mono-sm text-outline">
          Last updated: {formatDate(card.last_updated)}
        </span>
      </div>
    </div>
  );
}
