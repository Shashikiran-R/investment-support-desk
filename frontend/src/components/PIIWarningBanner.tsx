"use client";

import React from "react";

import { ClientPIIScan } from "@/lib/pii";

export function PIIWarningBanner({
  scan,
  onScrub,
  context = "question",
}: {
  scan: ClientPIIScan;
  onScrub?: () => void;
  context?: "question" | "edit";
}) {
  if (!scan.hasPII) return null;

  return (
    <div
      role="alert"
      className="flex flex-col gap-2.5 rounded-xl border border-amber-500/50 bg-amber-950/40 p-3.5 font-body-sm text-body-sm text-amber-100 sm:flex-row sm:items-center sm:justify-between"
    >
      <div className="space-y-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="inline-flex items-center gap-1 rounded bg-amber-500/20 px-2 py-0.5 font-label-sm text-[10px] font-bold uppercase tracking-wider text-amber-300">
            <span className="material-symbols-outlined text-[14px]">shield</span>
            Pre-Flight Zero-PII Guard
          </span>
          {scan.categories.map((c) => (
            <span
              key={c.category}
              className="rounded border border-amber-400/40 bg-amber-500/15 px-2 py-0.5 font-label-sm text-label-sm font-medium text-amber-200"
            >
              {c.label} ({c.count})
            </span>
          ))}
        </div>
        <p className="leading-relaxed text-amber-200/95">
          {context === "question"
            ? "Personal identifiers detected in your draft. Please remove PAN, Aadhaar, folio/account numbers, OTPs, phone numbers, or emails before submitting — our server-side Zero-PII Firewall automatically rejects and stubs PII payloads."
            : "Personal identifiers detected in operator draft edit. Zero-PII policy prohibits persisting PII in support replies or MCP payloads."}
        </p>
      </div>

      {onScrub ? (
        <button
          type="button"
          onClick={onScrub}
          className="shrink-0 rounded-lg border border-amber-400/50 bg-amber-500/20 px-3 py-1.5 font-label-md text-label-md font-semibold text-amber-100 transition hover:bg-amber-500/30"
        >
          Scrub Identifiers
        </button>
      ) : null}
    </div>
  );
}
