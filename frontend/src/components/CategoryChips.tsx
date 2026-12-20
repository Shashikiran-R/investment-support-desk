"use client";

import React from "react";

import { SupportedCategory } from "@/lib/api";
import { cx } from "@/lib/format";

export const DEFAULT_SUPPORTED_CATEGORIES: SupportedCategory[] = [
  {
    category_id: "mutual_fund_facts_and_nav",
    label: "Mutual Fund Facts & Live NAVs",
    description:
      "Official expense ratios (TER), exit loads, minimum SIPs, lock-in periods, benchmarks, riskometers, and daily AMFI NAVs across 30 Direct-Plan schemes (anchored by the 5 HDFC funds).",
    example_prompts: [
      "What is the exit load and expense ratio of HDFC Mid-Cap Opportunities Fund Direct Plan?",
      "What is the current NAV of HDFC Flexi Cap Fund?",
    ],
  },
  {
    category_id: "stock_profiles_and_quotes",
    label: "Stock Profiles & Live Quotes",
    description:
      "Official NSE/BSE company profiles, ISINs, sectors, exchange symbols, and live market quotes for 30 tracked Indian blue-chip equities.",
    example_prompts: [
      "What is the live share price and ISIN of Tata Consultancy Services (TCS)?",
      "Which sector and NSE symbol does HDFC Bank trade under?",
    ],
  },
  {
    category_id: "groww_platform_and_troubleshooting",
    label: "Groww Platform & App Troubleshooting",
    description:
      "Official Groww Help Center procedures for KYC/Re-KYC, UPI Autopay & SIP mandates, statement exports, T+1 equity settlement, and withdrawal timelines.",
    example_prompts: [
      "My KYC verification is stuck on Groww and blocking SIP orders — what should I check?",
      "How long does T+1 equity settlement and wallet withdrawal take on Groww?",
    ],
  },
  {
    category_id: "sebi_amfi_regulatory_and_fee_rules",
    label: "SEBI / AMFI Regulatory & Fee Rules",
    description:
      "Official SEBI & AMFI investor education rules covering mutual fund NAV cut-off timings, stamp duty (0.005%), riskometer tiers, and Direct vs Regular plan disclosures.",
    example_prompts: [
      "What are the SEBI mutual fund NAV cut-off timings for liquid and equity schemes?",
      "How much stamp duty is charged on mutual fund purchases and SIP installments?",
    ],
  },
];

const ACCENT_BY_INDEX = [
  "border-primary/30 hover:border-primary/60",
  "border-secondary/30 hover:border-secondary/60",
  "border-tertiary/30 hover:border-tertiary/60",
  "border-amber-500/30 hover:border-amber-400/60",
];

const PILL_BY_INDEX = [
  "bg-primary-container/15 text-primary border-primary-container/30",
  "bg-secondary-container/15 text-secondary border-secondary/30",
  "bg-tertiary-container/15 text-tertiary border-tertiary/30",
  "bg-amber-500/15 text-amber-300 border-amber-500/30",
];

export function CategoryChips({
  categories,
  onSelectPrompt,
  compact = false,
}: {
  categories?: SupportedCategory[];
  onSelectPrompt: (prompt: string) => void;
  compact?: boolean;
}) {
  const list =
    categories && categories.length > 0 ? categories : DEFAULT_SUPPORTED_CATEGORIES;

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {list.map((cat, idx) => {
        const firstPrompt = cat.example_prompts?.[0] ?? `Tell me about ${cat.label}`;
        return (
          <div
            key={cat.category_id}
            onClick={() => onSelectPrompt(firstPrompt)}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                onSelectPrompt(firstPrompt);
              }
            }}
            className={cx(
              "group flex cursor-pointer flex-col justify-between rounded-xl border bg-surface-container p-4 text-left transition-all duration-150 hover:bg-surface-container-high",
              ACCENT_BY_INDEX[idx % ACCENT_BY_INDEX.length],
            )}
          >
            <div>
              <div className="flex items-center justify-between gap-2">
                <span
                  className={cx(
                    "rounded border px-2 py-0.5 font-label-sm text-[10px] font-semibold uppercase tracking-wider",
                    PILL_BY_INDEX[idx % PILL_BY_INDEX.length],
                  )}
                >
                  Supported Category {idx + 1}
                </span>
                <span className="font-label-sm text-label-sm text-outline group-hover:text-primary">
                  Try prompt →
                </span>
              </div>
              <h3 className="mt-2 font-title-md text-title-md text-on-surface group-hover:text-primary">
                {cat.label}
              </h3>
              {!compact ? (
                <p className="mt-1 font-body-sm text-body-sm leading-relaxed text-on-surface-variant">
                  {cat.description}
                </p>
              ) : null}
            </div>

            {cat.example_prompts && cat.example_prompts.length > 0 ? (
              <div className="mt-3 flex flex-wrap gap-1.5">
                {cat.example_prompts.slice(0, compact ? 1 : 2).map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onSelectPrompt(prompt);
                    }}
                    className="max-w-full truncate rounded-lg border border-outline-variant bg-surface-container-lowest/80 px-2.5 py-1 font-body-sm text-[11px] text-on-surface-variant transition hover:border-primary/40 hover:text-primary"
                    title={prompt}
                  >
                    “{prompt}”
                  </button>
                ))}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
