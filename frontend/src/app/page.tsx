import Link from "next/link";

const WORKSPACE_MODULES = [
  {
    href: "/chat",
    route: "/chat",
    icon: "chat",
    tone: "primary" as const,
    title: "Investor Chat — Facts & Live Quotes",
    summary:
      "Grounded investor Q&A with real-time market quote lookups, 60-entity smart autocomplete, SEBI/AMFI citations, and zero-PII redaction.",
  },
  {
    href: "/queue",
    route: "/queue",
    icon: "inbox",
    tone: "secondary" as const,
    title: "Support Queue — Master-Detail Draft Review",
    summary:
      "Triage incoming investor tickets with agent trace timelines, reviewer compliance flags, and side-by-side <=3-sentence draft editing.",
  },
  {
    href: "/pulse",
    route: "/pulse",
    icon: "analytics",
    tone: "tertiary" as const,
    title: "Weekly Pulse — Play Store + Spikes",
    summary:
      "Automated clustering of Play Store reviews, <=250-word executive pulse, emerging friction spikes (>=5x/wk), and weekly product telemetry.",
  },
  {
    href: "/approvals",
    route: "/approvals",
    icon: "verified_user",
    tone: "primary" as const,
    title: "Approval Gate (MCP) — Atomic Action Manifests",
    summary:
      "SHA-256 payload-locked human-in-the-loop sign-off for Google Docs appends, Gmail drafts, and Tier-1 canonical knowledge updates.",
  },
  {
    href: "/sources",
    route: "/sources",
    icon: "fact_check",
    tone: "secondary" as const,
    title: "Official Sources — 74 Verified URLs",
    summary:
      "Allowlisted SEBI, AMFI, NSE, BSE, and Groww Help Center endpoints monitored for freshness, entity coverage, and provenance.",
  },
  {
    href: "/explainers",
    route: "/explainers",
    icon: "menu_book",
    tone: "tertiary" as const,
    title: "Canonical Explainers — Tier-1 RAG Gallery",
    summary:
      "Curated, compliance-reviewed <=6-bullet financial explainers powering deterministic Tier-1 retrieval and cross-loop reuse counters.",
  },
];

const ICON_TONE_CLASSES = {
  primary: "bg-primary-container/10 border-primary-container/30 text-primary",
  secondary: "bg-secondary-container/10 border-secondary/30 text-secondary",
  tertiary: "bg-tertiary-container/10 border-tertiary/30 text-tertiary",
};

export default function HomePage() {
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6 pb-8">
      <section className="rounded-xl border border-outline-variant bg-surface-container p-6 lg:p-8">
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-lg border border-primary-container/30 bg-primary-container/10 px-2.5 py-1 font-label-sm text-label-sm text-primary">
            <span className="h-1.5 w-1.5 rounded-full bg-primary" />
            Dual-Loop Agentic RAG
          </span>
          <span className="inline-flex items-center gap-1.5 rounded-lg border border-secondary/30 bg-secondary-container/10 px-2.5 py-1 font-label-sm text-label-sm text-secondary">
            Zero-PII Guardrail
          </span>
          <span className="inline-flex items-center gap-1.5 rounded-lg border border-tertiary/30 bg-tertiary-container/10 px-2.5 py-1 font-label-sm text-label-sm text-tertiary">
            SEBI / AMFI Grounded
          </span>
        </div>

        <h1 className="mb-3 font-headline-lg text-headline-lg text-on-surface">
          The Investment Support Desk
        </h1>
        <p className="mb-6 max-w-3xl font-body-lg text-body-lg text-on-surface-variant">
          Institutional-grade dual-loop grounded investor support and weekly product pulse
          workbench. Combines Tier-1 canonical RAG explainers, live market quote verification,
          human-in-the-loop MCP approval manifests, and automated Play Store sentiment spike
          detection.
        </p>

        <div className="flex flex-wrap items-center gap-3">
          <Link
            href="/chat"
            className="inline-flex items-center gap-2 rounded-lg bg-primary-container px-4 py-2.5 font-label-md text-label-md font-semibold text-on-primary-container transition-all duration-150 hover:opacity-95"
          >
            <span className="material-symbols-outlined">chat</span>
            <span>Launch Investor Chat</span>
          </Link>
          <Link
            href="/pulse"
            className="inline-flex items-center gap-2 rounded-lg border border-outline-variant bg-surface-container-high px-4 py-2.5 font-label-md text-label-md text-on-surface transition-all duration-150 hover:bg-surface-bright"
          >
            <span className="material-symbols-outlined text-secondary">analytics</span>
            <span>Open Weekly Product Pulse</span>
          </Link>
          <Link
            href="/approvals"
            className="inline-flex items-center gap-2 rounded-lg border border-outline-variant bg-surface-container-high px-4 py-2.5 font-label-md text-label-md text-on-surface transition-all duration-150 hover:bg-surface-bright"
          >
            <span className="material-symbols-outlined text-tertiary">verified_user</span>
            <span>Review MCP Approval Gate</span>
          </Link>
        </div>
      </section>

      <section aria-label="Workspace Modules">
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {WORKSPACE_MODULES.map((mod) => (
            <Link
              key={mod.href}
              href={mod.href}
              className="group flex flex-col justify-between gap-4 rounded-xl border border-outline-variant bg-surface-container p-5 transition-all duration-150 hover:border-primary/40 hover:bg-surface-container-high"
            >
              <div className="flex items-start justify-between gap-3">
                <div
                  className={`flex h-9 w-9 items-center justify-center rounded-lg border ${ICON_TONE_CLASSES[mod.tone]}`}
                >
                  <span className="material-symbols-outlined">{mod.icon}</span>
                </div>
                <span className="font-mono-sm text-mono-sm text-on-surface-variant transition-colors group-hover:text-primary">
                  {mod.route}
                </span>
              </div>
              <div>
                <h2 className="mb-1 font-title-md text-title-md text-on-surface">
                  {mod.title}
                </h2>
                <p className="font-body-md text-body-md text-on-surface-variant">
                  {mod.summary}
                </p>
              </div>
            </Link>
          ))}
        </div>
      </section>

      <section>
        <Link
          href="/portfolio"
          className="group flex flex-col justify-between gap-4 rounded-xl border border-outline-variant bg-surface-container-low p-5 transition-all duration-150 hover:border-primary/40 hover:bg-surface-container sm:flex-row sm:items-center"
        >
          <div className="flex items-center gap-4">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-outline-variant bg-surface-container-high text-primary">
              <span className="material-symbols-outlined">pie_chart</span>
            </div>
            <div>
              <div className="font-title-md text-title-md text-on-surface">
                Read-Only Portfolio Facts Diagnostic — Zero Data Stored — Not Investment Advice
              </div>
              <div className="mt-0.5 font-body-sm text-body-sm text-on-surface-variant">
                Opt-in session diagnostic for holdings breakdown, weighted MF TER, and exit-load
                windows via Zerodha Kite MCP / sandbox.
              </div>
            </div>
          </div>
          <div className="inline-flex shrink-0 items-center gap-1.5 font-label-md text-label-md text-primary">
            <span>Open Diagnostic</span>
            <span className="font-mono-sm text-mono-sm text-on-surface-variant transition-colors group-hover:text-primary">
              /portfolio
            </span>
          </div>
        </Link>
      </section>
    </div>
  );
}
