"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { api, COUNTS_CHANGED_EVENT } from "@/lib/api";
import { cx } from "@/lib/format";

interface NavItem {
  href: string;
  label: string;
  icon: string;
  sublabel?: string;
  staticBadge?: string;
  countKey?: "queuePending" | "approvalsPending" | "explainersActive";
}

const INVESTOR_NAV: NavItem[] = [
  { href: "/chat", label: "Investor Chat", icon: "chat", sublabel: "Facts & Live Quotes" },
  {
    href: "/portfolio",
    label: "Portfolio Facts",
    icon: "pie_chart",
    staticBadge: "Opt-In",
  },
];

const OPS_NAV: NavItem[] = [
  { href: "/queue", label: "Support Queue", icon: "inbox", countKey: "queuePending" },
  { href: "/pulse", label: "Weekly Pulse", icon: "analytics", sublabel: "Play Store + Spikes" },
  {
    href: "/approvals",
    label: "Approval Gate (MCP)",
    icon: "verified_user",
    countKey: "approvalsPending",
  },
  { href: "/sources", label: "Official Sources", icon: "fact_check", sublabel: "74 Verified URLs" },
  {
    href: "/explainers",
    label: "Canonical Explainers",
    icon: "menu_book",
    countKey: "explainersActive",
  },
];

interface LiveCounts {
  queuePending: number;
  approvalsPending: number;
  explainersActive: number;
  backendOnline: boolean | null;
}

export function Sidebar() {
  const pathname = usePathname();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [counts, setCounts] = useState<LiveCounts>({
    queuePending: 0,
    approvalsPending: 0,
    explainersActive: 0,
    backendOnline: null,
  });

  const refreshCounts = useCallback(async () => {
    try {
      const [qRes, aRes, eRes] = await Promise.all([
        api.queue("pending", 1),
        api.approvals("pending"),
        api.explainers(),
      ]);
      setCounts({
        queuePending: qRes.counts.pending,
        approvalsPending: aRes.counts.pending,
        explainersActive: eRes.counts.active,
        backendOnline: true,
      });
    } catch {
      setCounts((prev) => ({ ...prev, backendOnline: false }));
    }
  }, []);

  useEffect(() => {
    void refreshCounts();
    const onChanged = () => void refreshCounts();
    window.addEventListener(COUNTS_CHANGED_EVENT, onChanged);
    const interval = setInterval(() => {
      if (typeof document === "undefined" || document.visibilityState === "visible") {
        void refreshCounts();
      }
    }, 15000);
    return () => {
      window.removeEventListener(COUNTS_CHANGED_EVENT, onChanged);
      clearInterval(interval);
    };
  }, [refreshCounts]);

  useEffect(() => {
    setMobileOpen(false);
  }, [pathname]);

  const renderLink = (item: NavItem) => {
    const active = pathname === item.href || pathname?.startsWith(`${item.href}/`);
    const countVal = item.countKey ? counts[item.countKey] : 0;

    return (
      <Link
        key={item.href}
        href={item.href}
        className={cx(
          "group flex items-center justify-between rounded-lg border px-3 py-2 font-label-md text-label-md transition-all duration-150",
          active
            ? "border-primary/30 bg-primary-container/15 text-primary"
            : "border-transparent text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface",
        )}
      >
        <div className="flex min-w-0 items-center gap-2.5">
          <span
            className={cx(
              "material-symbols-outlined shrink-0 transition-colors",
              active ? "text-primary" : "text-on-surface-variant group-hover:text-on-surface",
            )}
          >
            {item.icon}
          </span>
          <div className="min-w-0">
            <p className="truncate font-medium">{item.label}</p>
            {item.sublabel ? (
              <p className="truncate font-body-sm text-[10px] text-outline group-hover:text-on-surface-variant">
                {item.sublabel}
              </p>
            ) : null}
          </div>
        </div>

        {item.countKey && countVal > 0 ? (
          <span
            className={cx(
              "ml-2 shrink-0 rounded-full border px-2 py-0.5 font-mono-sm text-mono-sm tabular-nums",
              item.countKey === "approvalsPending"
                ? "border-amber-500/40 bg-amber-500/15 text-amber-300"
                : item.countKey === "queuePending"
                  ? "border-secondary/40 bg-secondary-container/15 text-secondary"
                  : "border-tertiary/40 bg-tertiary-container/15 text-tertiary",
            )}
          >
            {countVal}
          </span>
        ) : item.staticBadge ? (
          <span className="ml-2 shrink-0 rounded border border-outline-variant bg-surface-container-high px-1.5 py-0.5 font-mono-sm text-[10px] uppercase tracking-wider text-on-surface-variant">
            {item.staticBadge}
          </span>
        ) : null}
      </Link>
    );
  };

  const navContent = (
    <div className="flex h-full flex-col justify-between">
      <div className="flex flex-col gap-6 overflow-y-auto">
        <div className="flex items-center justify-between">
          <Link
            href="/"
            className="flex min-w-0 items-center gap-3 rounded-lg px-1.5 py-1 transition-all duration-150 hover:bg-surface-container-high"
          >
            <div
              aria-label="Emerald G icon badge"
              className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-primary/30 bg-primary-container"
            >
              <span className="font-headline-sm text-headline-sm font-bold text-on-primary-container">
                G
              </span>
            </div>
            <div className="min-w-0">
              <p className="truncate font-title-md text-title-md text-on-surface">
                Investment Support Desk
              </p>
              <p className="truncate font-label-sm text-label-sm text-on-surface-variant">
                Groww Dual-Loop Agentic RAG
              </p>
            </div>
          </Link>
          <button
            type="button"
            onClick={() => setMobileOpen(false)}
            className="rounded-lg border border-outline-variant bg-surface-container px-2 py-1 font-label-sm text-label-sm text-on-surface-variant md:hidden"
          >
            Close
          </button>
        </div>

        <nav aria-label="Primary Navigation" className="flex flex-col gap-5">
          <div>
            <p className="mb-2 px-3 font-label-sm text-label-sm uppercase tracking-wider text-outline">
              Investor Experience
            </p>
            <div className="space-y-1">{INVESTOR_NAV.map(renderLink)}</div>
          </div>

          <div>
            <p className="mb-2 px-3 font-label-sm text-label-sm uppercase tracking-wider text-outline">
              Support &amp; Growth Desk
            </p>
            <div className="space-y-1">{OPS_NAV.map(renderLink)}</div>
          </div>
        </nav>
      </div>

      <div className="mt-auto space-y-2.5 border-t border-outline-variant pt-4">
        <div className="flex items-center justify-between rounded-lg border border-outline-variant bg-surface-container px-3 py-2">
          <div className="flex items-center gap-2">
            <span className="material-symbols-outlined text-on-surface-variant">dns</span>
            <span className="font-label-md text-label-md text-on-surface">FastAPI Runtime</span>
          </div>
          <div className="flex items-center gap-1.5">
            <span
              className={cx(
                "h-2 w-2 rounded-full",
                counts.backendOnline === true
                  ? "bg-primary-container"
                  : counts.backendOnline === false
                    ? "bg-rose-400"
                    : "bg-outline",
              )}
            />
            <span
              className={cx(
                "font-mono-sm text-mono-sm",
                counts.backendOnline === true
                  ? "text-primary"
                  : counts.backendOnline === false
                    ? "text-error"
                    : "text-on-surface-variant",
              )}
            >
              {counts.backendOnline === true
                ? "Connected"
                : counts.backendOnline === false
                  ? "Offline"
                  : "Checking"}
            </span>
          </div>
        </div>

        <div className="rounded-lg border border-outline-variant bg-surface-container/60 p-3">
          <p className="font-label-md text-label-md font-semibold text-primary">
            Zero-PII &amp; HITL Enforced
          </p>
          <p className="mt-1 font-body-sm text-body-sm leading-relaxed text-on-surface-variant">
            Facts-only SEBI/AMFI scope. No external MCP writes without SHA-256 human approval.
          </p>
        </div>
      </div>
    </div>
  );

  return (
    <>
      {/* Mobile top bar */}
      <div className="sticky top-0 z-30 flex items-center justify-between border-b border-outline-variant bg-surface-container-low/95 px-4 py-3 backdrop-blur md:hidden">
        <Link href="/" className="flex items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-md border border-primary/30 bg-primary-container font-headline-sm text-xs font-bold text-on-primary-container">
            G
          </span>
          <span className="font-title-md text-title-md text-on-surface">
            Investment Support Desk
          </span>
        </Link>
        <div className="flex items-center gap-2">
          {counts.approvalsPending > 0 ? (
            <Link
              href="/approvals"
              className="rounded-full border border-amber-500/40 bg-amber-500/15 px-2.5 py-0.5 font-mono-sm text-mono-sm text-amber-300"
            >
              {counts.approvalsPending} MCP Pending
            </Link>
          ) : null}
          <button
            type="button"
            onClick={() => setMobileOpen(true)}
            aria-label="Open navigation menu"
            className="inline-flex items-center gap-1 rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface"
          >
            <span className="material-symbols-outlined">menu</span>
            <span>Menu</span>
          </button>
        </div>
      </div>

      {/* Mobile slide-over menu */}
      {mobileOpen ? (
        <div className="fixed inset-0 z-50 flex md:hidden">
          <div
            className="fixed inset-0 bg-surface-container-lowest/80"
            onClick={() => setMobileOpen(false)}
            aria-hidden="true"
          />
          <aside className="relative z-10 w-72 max-w-[85vw] border-r border-outline-variant bg-surface-container-low p-4 text-on-surface">
            {navContent}
          </aside>
        </div>
      ) : null}

      {/* Desktop persistent sidebar */}
      <aside className="hidden w-64 shrink-0 border-r border-outline-variant bg-surface-container-low p-4 text-on-surface md:sticky md:top-0 md:flex md:h-screen md:flex-col">
        {navContent}
      </aside>
    </>
  );
}
