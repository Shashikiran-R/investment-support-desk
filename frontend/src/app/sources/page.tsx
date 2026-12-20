"use client";

import Link from "next/link";
import React, { useMemo, useState } from "react";

import {
  Badge,
  CopyButton,
  Drawer,
  ErrorBanner,
  PageHeader,
  SkeletonCard,
} from "@/components/ui";
import {
  api,
  ApiError,
  CanonicalExplainer,
  OfficialSource,
  QueueItem,
  SourcesRefreshResponse,
} from "@/lib/api";
import { cx, formatDate, hostnameOf, shortId } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const ASSET_FILTERS = [
  { key: "ALL", label: "All Official Sources" },
  { key: "MUTUAL_FUND", label: "Mutual Funds (30)" },
  { key: "STOCK", label: "NSE/BSE Stocks (30)" },
  { key: "REGULATORY", label: "SEBI / AMFI Regulatory" },
  { key: "PLATFORM_SUPPORT", label: "Groww Help Center" },
];

const AUTHORITY_FILTERS = ["ALL", "AMC", "GROWW_OFFICIAL", "AMFI", "SEBI"];

export default function SourcesPage() {
  const [assetFilter, setAssetFilter] = useState("ALL");
  const [authorityFilter, setAuthorityFilter] = useState("ALL");
  const [search, setSearch] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [refreshSummary, setRefreshSummary] = useState<SourcesRefreshResponse | null>(null);
  const [error, setError] = useState<ApiError | string | null>(null);

  const [selectedSource, setSelectedSource] = useState<OfficialSource | null>(null);
  const [citingDrafts, setCitingDrafts] = useState<QueueItem[]>([]);
  const [citingExplainers, setCitingExplainers] = useState<CanonicalExplainer[]>([]);
  const [provenanceLoading, setProvenanceLoading] = useState(false);

  const sourcesState = useApi(() => api.sources(), []);

  const filteredSources = useMemo(() => {
    const all = sourcesState.data?.sources ?? [];
    const needle = search.trim().toLowerCase();
    return all.filter((s) => {
      if (assetFilter !== "ALL" && s.asset_type !== assetFilter) return false;
      if (authorityFilter !== "ALL" && s.authority_type !== authorityFilter) return false;
      if (needle) {
        const hay = `${s.title} ${s.entity_slug ?? ""} ${s.url} ${s.authority_type}`.toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });
  }, [sourcesState.data, assetFilter, authorityFilter, search]);

  const handleRefreshSources = async (forceReindex = false) => {
    if (refreshing) return;
    setRefreshing(true);
    setError(null);
    try {
      const res = await api.refreshSources(forceReindex);
      setRefreshSummary(res);
      await sourcesState.reload();
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setRefreshing(false);
    }
  };

  const openProvenanceDrawer = async (src: OfficialSource) => {
    setSelectedSource(src);
    setCitingDrafts([]);
    setCitingExplainers([]);
    setProvenanceLoading(true);
    try {
      const [qRes, eRes] = await Promise.all([api.queue("all", 200), api.explainers()]);
      setCitingDrafts(
        qRes.items.filter(
          (d) => d.citation_url === src.url || d.citation_source_id === src.source_id,
        ),
      );
      setCitingExplainers(
        eRes.items.filter((ex) =>
          ex.source_links.some((link) => link.url === src.url || link.source_id === src.source_id),
        ),
      );
    } catch {
      // ignore optional drawer enrichment error
    } finally {
      setProvenanceLoading(false);
    }
  };

  const healthTone = (h: string) =>
    h === "HEALTHY" ? "emerald" : h === "AGING" ? "amber" : "rose";

  const assetTone = (a: string) =>
    a === "MUTUAL_FUND"
      ? "emerald"
      : a === "STOCK"
        ? "sky"
        : a === "REGULATORY"
          ? "amber"
          : "violet";

  const data = sourcesState.data;

  return (
    <div className="mx-auto max-w-7xl space-y-6 pb-10">
      <PageHeader
        eyebrow="Corpus Provenance & Official Allowlist • Phase 2 & 3"
        title="Official Sources Registry"
        subtitle="Allowlisted official corpus spanning 30 Direct-Plan Mutual Funds (anchored by the 5 mandatory HDFC schemes), 30 NSE/BSE Equities, AMFI/SEBI investor education pages, and Groww Help Center documentation. Third-party blogs, Reddit, and forums are strictly blocked."
        actions={
          <button
            type="button"
            disabled={refreshing}
            onClick={() => void handleRefreshSources(false)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-primary-container px-4 py-2 font-label-md text-label-md font-semibold text-on-primary-container transition hover:opacity-95 disabled:opacity-50"
          >
            <span className="material-symbols-outlined text-[16px]">refresh</span>
            <span>{refreshing ? "Refreshing Corpus…" : "Refresh Sources"}</span>
          </button>
        }
      />

      <ErrorBanner
        error={error || sourcesState.error}
        onRetry={() => void sourcesState.reload()}
        onDismiss={() => setError(null)}
      />

      {refreshSummary ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-primary/40 bg-primary-container/15 px-4 py-2.5 font-body-sm text-body-sm text-primary">
          <span>
            ✓ Verified {refreshSummary.total_manifest_sources} official URLs • Updated:{" "}
            {refreshSummary.updated_sources} • Unchanged (SHA-256 match):{" "}
            {refreshSummary.unchanged_sources} • Last checked:{" "}
            <strong>{formatDate(refreshSummary.last_checked_at)}</strong>
          </span>
          <button
            type="button"
            onClick={() => setRefreshSummary(null)}
            className="font-label-sm text-label-sm opacity-75 hover:opacity-100"
          >
            Dismiss
          </button>
        </div>
      ) : null}

      {/* Summary Metric Cards */}
      <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Verified Official URLs
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-on-surface">
            {data?.total_sources ?? "—"}
          </p>
          <p className="mt-0.5 font-label-sm text-label-sm text-primary">100% Allowlist Enforced</p>
        </div>

        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Semantic Table-Aware Chunks
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-on-surface">
            {data?.total_chunks ?? "—"}
          </p>
          <p className="mt-0.5 font-body-sm text-body-sm text-on-surface-variant">
            350–500 tok • Intact Fee Tables
          </p>
        </div>

        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Mutual Funds &amp; Equities
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-on-surface">
            {data?.by_asset_type?.MUTUAL_FUND ?? 30} MF + {data?.by_asset_type?.STOCK ?? 30} Stocks
          </p>
          <p className="mt-0.5 font-body-sm text-body-sm text-on-surface-variant">
            Includes 5 Mandatory HDFC Funds
          </p>
        </div>

        <div className="rounded-xl border border-outline-variant bg-surface-container p-4">
          <p className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
            Regulatory &amp; Groww Docs
          </p>
          <p className="mt-1 font-headline-md text-headline-md tabular-nums text-on-surface">
            {data?.by_asset_type?.REGULATORY ?? 7} SEBI/AMFI +{" "}
            {data?.by_asset_type?.PLATFORM_SUPPORT ?? 7} Help
          </p>
          <p className="mt-0.5 font-mono-sm text-mono-sm text-on-surface-variant">
            Mode: {data?.storage_mode ?? "loading"}
          </p>
        </div>
      </section>

      {/* Search & Filter Controls */}
      <section className="space-y-3 rounded-xl border border-outline-variant bg-surface-container p-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-wrap gap-1.5">
            {ASSET_FILTERS.map((f) => (
              <button
                key={f.key}
                type="button"
                onClick={() => setAssetFilter(f.key)}
                className={cx(
                  "rounded-lg border px-3 py-1.5 font-label-md text-label-md transition",
                  assetFilter === f.key
                    ? "border-primary/40 bg-primary-container/15 text-primary"
                    : "border-outline-variant bg-surface-container-lowest text-on-surface-variant hover:text-on-surface",
                )}
              >
                {f.label}
              </button>
            ))}
          </div>

          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search scheme, stock ticker, domain, or slug…"
            className="w-full rounded-lg border border-outline-variant bg-surface-container-lowest px-3.5 py-2 font-body-sm text-body-sm text-on-surface placeholder-outline focus:border-primary focus:outline-none sm:w-72"
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-label-sm text-label-sm text-outline">Authority:</span>
            {AUTHORITY_FILTERS.map((auth) => (
              <button
                key={auth}
                type="button"
                onClick={() => setAuthorityFilter(auth)}
                className={cx(
                  "rounded border px-2 py-0.5 font-mono-sm text-mono-sm",
                  authorityFilter === auth
                    ? "border-secondary/40 bg-secondary-container/15 text-secondary"
                    : "border-outline-variant bg-surface-container-lowest text-on-surface-variant hover:text-on-surface",
                )}
              >
                {auth}
              </button>
            ))}
          </div>
          <span className="font-mono-sm text-mono-sm tabular-nums text-outline">
            Showing {filteredSources.length} of {data?.total_sources ?? 0} official sources
          </span>
        </div>
      </section>

      {/* Sources Registry Table */}
      {sourcesState.loading && !data ? (
        <div className="space-y-3">
          <SkeletonCard lines={4} />
          <SkeletonCard lines={4} />
        </div>
      ) : (
        <section className="overflow-hidden rounded-xl border border-outline-variant bg-surface-container">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-outline-variant bg-surface-container-lowest text-[10px] font-semibold uppercase tracking-wider text-outline">
                <tr>
                  <th className="px-4 py-3">Official Title &amp; URL</th>
                  <th className="px-4 py-3">Asset / Authority</th>
                  <th className="px-4 py-3">Freshness (last_checked_at)</th>
                  <th className="px-4 py-3 text-right">Chunks</th>
                  <th className="px-4 py-3 text-right">Cited Drafts</th>
                  <th className="px-4 py-3 text-right">Provenance</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-outline-variant/60">
                {filteredSources.map((src) => (
                  <tr key={src.source_id} className="hover:bg-surface-container-high/50">
                    <td className="max-w-md px-4 py-3">
                      <p className="font-label-md text-label-md font-semibold text-on-surface">
                        {src.title}
                      </p>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px]">
                        <a
                          href={src.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="truncate text-primary hover:underline"
                        >
                          {hostnameOf(src.url)} ↗
                        </a>
                        {src.entity_slug ? (
                          <code className="rounded border border-outline-variant bg-surface-container-lowest px-1.5 py-0.5 font-mono-sm text-[10px] text-on-surface-variant">
                            {src.entity_slug}
                          </code>
                        ) : null}
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-4 py-3">
                      <div className="flex flex-wrap gap-1">
                        <Badge tone={assetTone(src.asset_type)}>{src.asset_type}</Badge>
                        <Badge tone="slate">{src.authority_type}</Badge>
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-4 py-3">
                      <div className="flex items-center gap-2">
                        <Badge tone={healthTone(src.health_status)}>{src.health_status}</Badge>
                        <span className="font-mono-sm text-mono-sm tabular-nums text-on-surface-variant">
                          {formatDate(src.last_checked_at)}
                        </span>
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right font-mono-md text-mono-md tabular-nums text-on-surface">
                      {src.chunk_count}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right font-mono-md text-mono-md tabular-nums text-on-surface">
                      {src.cited_draft_count}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-right">
                      <button
                        type="button"
                        onClick={() => void openProvenanceDrawer(src)}
                        className="rounded-lg border border-outline-variant bg-surface-container-lowest px-2.5 py-1 font-label-sm text-label-sm font-medium text-primary hover:border-primary/40 hover:bg-surface-container-high"
                      >
                        Inspect Claims →
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Slide-Over Claim Provenance Drawer */}
      <Drawer
        open={selectedSource !== null}
        onClose={() => setSelectedSource(null)}
        title={selectedSource ? selectedSource.title : "Claim Provenance"}
        subtitle={selectedSource ? selectedSource.url : undefined}
      >
        {selectedSource ? (
          <div className="space-y-4 text-xs">
            <div className="space-y-2 rounded-xl border border-outline-variant bg-surface-container p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <Badge tone={assetTone(selectedSource.asset_type)}>
                    {selectedSource.asset_type}
                  </Badge>
                  <Badge tone="slate">{selectedSource.authority_type}</Badge>
                  <Badge tone={healthTone(selectedSource.health_status)}>
                    {selectedSource.health_status}
                  </Badge>
                </div>
                <a
                  href={selectedSource.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-label-md text-label-md font-semibold text-primary hover:underline"
                >
                  Open Official Page ↗
                </a>
              </div>

              <div className="grid grid-cols-2 gap-2 pt-1 font-body-sm text-[11px] text-on-surface-variant">
                <div>
                  <span className="text-outline">Last Checked:</span>{" "}
                  <code className="font-mono-sm text-on-surface">
                    {formatDate(selectedSource.last_checked_at)}
                  </code>
                </div>
                <div>
                  <span className="text-outline">Indexed Chunks:</span>{" "}
                  <code className="font-mono-sm tabular-nums text-on-surface">
                    {selectedSource.chunk_count}
                  </code>
                </div>
              </div>

              {selectedSource.content_sha256 ? (
                <div className="flex items-center justify-between gap-2 border-t border-outline-variant pt-2">
                  <div className="min-w-0 flex-1">
                    <p className="font-label-sm text-[10px] uppercase tracking-wider text-outline">
                      Content SHA-256 Fingerprint
                    </p>
                    <p className="truncate font-mono-sm text-[11px] text-amber-200/90">
                      {selectedSource.content_sha256}
                    </p>
                  </div>
                  <CopyButton text={selectedSource.content_sha256} label="Copy" />
                </div>
              ) : null}
            </div>

            {provenanceLoading ? (
              <SkeletonCard lines={3} />
            ) : (
              <>
                <div className="space-y-2">
                  <h3 className="font-label-sm text-label-sm font-semibold uppercase tracking-wider text-outline">
                    Support Queue Replies Citing This Source ({citingDrafts.length})
                  </h3>
                  {citingDrafts.length === 0 ? (
                    <p className="rounded-xl border border-outline-variant bg-surface-container p-3 font-body-sm text-body-sm text-on-surface-variant">
                      No queue drafts in the current session cite this URL yet. Ask about{" "}
                      <strong className="text-on-surface">{selectedSource.title}</strong> in{" "}
                      <Link href="/chat" className="text-primary underline">
                        /chat
                      </Link>{" "}
                      to generate a live cited claim.
                    </p>
                  ) : (
                    citingDrafts.map((d) => (
                      <div
                        key={d.draft_id}
                        className="space-y-1.5 rounded-xl border border-outline-variant bg-surface-container p-3"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <Badge tone="emerald">{d.status}</Badge>
                          <Link
                            href={`/queue?draft=${d.draft_id}`}
                            className="font-mono-sm text-[11px] font-semibold text-secondary hover:underline"
                          >
                            Draft {shortId(d.draft_id)} →
                          </Link>
                        </div>
                        <p className="font-label-md text-label-md font-medium text-on-surface">
                          Q: {d.sanitized_question}
                        </p>
                        <p className="font-body-sm text-body-sm text-on-surface-variant">
                          {d.draft_text}
                        </p>
                      </div>
                    ))
                  )}
                </div>

                <div className="space-y-2">
                  <h3 className="font-label-sm text-label-sm font-semibold uppercase tracking-wider text-outline">
                    Canonical Explainers Grounded in This Source ({citingExplainers.length})
                  </h3>
                  {citingExplainers.length === 0 ? (
                    <p className="rounded-xl border border-outline-variant bg-surface-container p-3 font-body-sm text-body-sm text-on-surface-variant">
                      No Canonical Explainers currently link to this document.
                    </p>
                  ) : (
                    citingExplainers.map((ex) => (
                      <div
                        key={ex.explainer_id}
                        className="space-y-1 rounded-xl border border-tertiary/30 bg-tertiary-container/10 p-3"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-title-md text-title-md text-on-surface">
                            {ex.topic_title}
                          </span>
                          <Badge tone={ex.status === "ACTIVE" ? "emerald" : "amber"}>
                            {ex.status}
                          </Badge>
                        </div>
                        <Link
                          href={`/explainers?highlight=${ex.explainer_id}`}
                          className="inline-block font-label-sm text-[11px] font-semibold text-tertiary hover:underline"
                        >
                          View Explainer ({ex.reuse_count} reuses) →
                        </Link>
                      </div>
                    ))
                  )}
                </div>
              </>
            )}
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
