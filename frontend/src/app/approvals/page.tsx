"use client";

import Link from "next/link";
import React, { useMemo, useState } from "react";

import { DiffPreview } from "@/components/DiffPreview";
import { PIIWarningBanner } from "@/components/PIIWarningBanner";
import { Badge, CopyButton, ErrorBanner, PageHeader, SkeletonCard } from "@/components/ui";
import {
  ActionType,
  api,
  ApiError,
  ApprovalAction,
  notifyCountsChanged,
} from "@/lib/api";
import { countWords, cx, formatDateTime, shortId } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { redactPII, scanForPII } from "@/lib/pii";

const ACTION_META: Record<
  ActionType,
  { badge: string; tone: "emerald" | "sky" | "violet" | "amber"; impactCopy: string }
> = {
  APPEND_PULSE_GDOC: {
    badge: "Google Docs MCP • append_to_document",
    tone: "emerald",
    impactCopy:
      "Executes ONLY append_to_document on the allowlisted Weekly Growth Pulse Google Doc. Leaves the Gmail draft and Canonical Explainer actions untouched.",
  },
  DRAFT_PULSE_GMAIL: {
    badge: "Gmail MCP • create_draft (Never Sends)",
    tone: "sky",
    impactCopy:
      "Executes ONLY create_draft (gmail.compose scope; send_message excluded from allowlist). Never auto-sends an email and leaves all Google Docs actions untouched.",
  },
  APPEND_EXPLAINER_GDOC: {
    badge: "Google Docs MCP • append_to_document",
    tone: "emerald",
    impactCopy:
      "Appends ONLY the Canonical Explainer markdown to the Support Canonical Explainers Google Doc. Does NOT activate Tier-1 RAG reuse unless PUBLISH_CANONICAL_EXPLAINER is approved separately.",
  },
  PUBLISH_CANONICAL_EXPLAINER: {
    badge: "Internal EventBus • Tier-1 RAG Promotion",
    tone: "violet",
    impactCopy:
      "Publishes CanonicalExplainerPublishedEvent to activate ONLY this explainer in Tier-1 RAG (status = ACTIVE) for future /chat reuse. Zero external Google Docs or Gmail calls.",
  },
};

type ViewTab = "manifests" | "audit";
type StatusFilter = "all" | "pending" | "EXECUTED" | "REJECTED";

export default function ApprovalsPage() {
  const [tab, setTab] = useState<ViewTab>("manifests");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [editingAction, setEditingAction] = useState<ApprovalAction | null>(null);

  const [editBodyText, setEditBodyText] = useState("");
  const [editTitleOrSubject, setEditTitleOrSubject] = useState("");

  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const approvalsState = useApi(
    () => api.approvals(statusFilter === "all" ? undefined : statusFilter),
    [statusFilter],
  );
  const mcpState = useApi(() => api.mcpStatus(), []);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(null), 4000);
  };

  const beginEditing = (action: ApprovalAction) => {
    setConfirmingId(null);
    setEditingAction(action);
    const p = action.payload_json;
    if (action.action_type === "APPEND_PULSE_GDOC") {
      setEditTitleOrSubject(String(p.document_label ?? ""));
      setEditBodyText(String(p.content_markdown ?? ""));
    } else if (action.action_type === "DRAFT_PULSE_GMAIL") {
      setEditTitleOrSubject(String(p.subject ?? ""));
      setEditBodyText(String(p.body_markdown ?? ""));
    } else {
      setEditTitleOrSubject(String(p.topic_title ?? ""));
      const bullets = Array.isArray(p.bullets) ? (p.bullets as string[]) : [];
      setEditBodyText(bullets.join("\n"));
    }
  };

  const piiScan = useMemo(
    () => scanForPII(`${editTitleOrSubject}\n${editBodyText}`),
    [editTitleOrSubject, editBodyText],
  );

  const editCapStatus = useMemo(() => {
    if (!editingAction) return { valid: true, label: "" };
    if (
      editingAction.action_type === "APPEND_PULSE_GDOC" ||
      editingAction.action_type === "DRAFT_PULSE_GMAIL"
    ) {
      const words = countWords(editBodyText);
      return {
        valid: words >= 1 && words <= 250,
        label: `${words} / 250 words`,
      };
    }
    const bullets = editBodyText
      .split("\n")
      .map((line) => line.replace(/^[-*•]\s*/, "").trim())
      .filter(Boolean);
    return {
      valid: bullets.length >= 1 && bullets.length <= 6,
      label: `${bullets.length} / 6 bullets`,
    };
  }, [editingAction, editBodyText]);

  const handleSavePayloadEdit = async () => {
    if (!editingAction || busyId) return;
    setBusyId(editingAction.action_id);
    setError(null);

    const nextPayload: Record<string, unknown> = { ...editingAction.payload_json };
    if (editingAction.action_type === "APPEND_PULSE_GDOC") {
      nextPayload.content_markdown = editBodyText.trim();
      nextPayload.word_count = countWords(editBodyText);
    } else if (editingAction.action_type === "DRAFT_PULSE_GMAIL") {
      nextPayload.subject = editTitleOrSubject.trim();
      nextPayload.body_markdown = editBodyText.trim();
    } else {
      const bullets = editBodyText
        .split("\n")
        .map((line) => line.replace(/^[-*•]\s*/, "").trim())
        .filter(Boolean);
      nextPayload.topic_title = editTitleOrSubject.trim();
      nextPayload.bullets = bullets;
    }

    try {
      const updated = await api.editApproval(
        editingAction.action_id,
        nextPayload,
        editingAction.version,
      );
      setEditingAction(null);
      await approvalsState.reload();
      notifyCountsChanged();
      showToast(
        `Updated payload for ${updated.action_type} (v${updated.version} • new SHA-256 ${updated.payload_sha256.slice(0, 12)}…). Sibling actions untouched.`,
      );
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleApproveSingle = async (action: ApprovalAction) => {
    if (busyId) return;
    setBusyId(action.action_id);
    setError(null);
    try {
      const executed = await api.approveAction(
        action.action_id,
        action.version,
        action.payload_sha256,
      );
      setConfirmingId(null);
      await approvalsState.reload();
      notifyCountsChanged();
      showToast(
        `Executed ONLY ${executed.action_type} → ${executed.external_resource_id ?? "OK"}. All sibling actions remain in their prior state.`,
      );
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const handleRejectSingle = async (action: ApprovalAction) => {
    if (busyId) return;
    setBusyId(action.action_id);
    setError(null);
    try {
      const rejected = await api.rejectAction(action.action_id, action.version);
      setConfirmingId(null);
      await approvalsState.reload();
      notifyCountsChanged();
      showToast(
        `Rejected ONLY ${rejected.action_type} (${shortId(rejected.action_id)}). Zero external MCP calls dispatched.`,
      );
    } catch (err) {
      setError(err instanceof ApiError ? err : String(err));
    } finally {
      setBusyId(null);
    }
  };

  const data = approvalsState.data;
  const counts = data?.counts;
  const items = data?.items ?? [];
  const auditHistory = data?.audit_history ?? [];

  const statusBadgeTone = (st: string) =>
    st === "EXECUTED"
      ? "emerald"
      : st === "REJECTED" || st === "FAILED"
        ? "rose"
        : st === "EDITED"
          ? "sky"
          : "amber";

  return (
    <div className="mx-auto max-w-7xl space-y-6 pb-10">
      <PageHeader
        eyebrow="Governance & Write-MCP Security • Phase 5 Cryptographic HITL Gate"
        title="Atomic MCP Approval Gate"
        subtitle="Every Google Docs append, Gmail draft, and Tier-1 Canonical Explainer promotion is staged independently with a SHA-256 payload digest. Approving one card locks and executes strictly that single action — sibling actions never cascade."
        actions={
          <div className="flex items-center gap-2">
            {mcpState.data ? (
              <Badge tone={mcpState.data.mcp_dry_run ? "amber" : "emerald"}>
                {mcpState.data.mcp_dry_run ? "MCP Sandbox / Dry-Run Mode" : "Live OAuth MCP"}
              </Badge>
            ) : null}
            <button
              type="button"
              onClick={() => void approvalsState.reload()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface transition hover:bg-surface-container-high"
            >
              <span className="material-symbols-outlined text-[16px]">refresh</span>
              <span>Refresh Manifests</span>
            </button>
          </div>
        }
      />

      {/* Connector Allowlist Summary Strip */}
      {mcpState.data ? (
        <div className="grid gap-3 rounded-xl border border-outline-variant bg-surface-container p-4 text-xs sm:grid-cols-2">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-outline-variant bg-surface-container-lowest/80 px-3.5 py-2.5">
            <div>
              <p className="font-label-md text-label-md font-semibold text-primary">
                Google Docs Write-MCP Allowlist
              </p>
              <p className="mt-0.5 font-mono-sm text-mono-sm text-on-surface-variant">
                Tools: {mcpState.data.google_docs_mcp.allowlisted_tools.join(", ")} • Docs:{" "}
                {mcpState.data.google_docs_mcp.allowed_document_ids.join(", ")}
              </p>
            </div>
            <Badge tone="emerald">Allowlisted</Badge>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-outline-variant bg-surface-container-lowest/80 px-3.5 py-2.5">
            <div>
              <p className="font-label-md text-label-md font-semibold text-secondary">
                Gmail Write-MCP Allowlist (Draft-Only)
              </p>
              <p className="mt-0.5 font-mono-sm text-mono-sm text-on-surface-variant">
                Allowed: {mcpState.data.gmail_mcp.allowlisted_tools.join(", ")} • Blocked:{" "}
                {mcpState.data.gmail_mcp.excluded_tools.slice(0, 3).join(", ")}
              </p>
            </div>
            <Badge tone="sky">send_* Blocked</Badge>
          </div>
        </div>
      ) : null}

      {toast ? (
        <div className="rounded-xl border border-primary/40 bg-primary-container/15 px-4 py-2.5 font-label-md text-label-md font-medium text-primary">
          ✓ {toast}
        </div>
      ) : null}

      <ErrorBanner
        error={error || approvalsState.error}
        onRetry={() => void approvalsState.reload()}
        onDismiss={() => setError(null)}
      />

      {/* Primary View Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-outline-variant pb-3">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setTab("manifests")}
            className={cx(
              "rounded-lg border px-3.5 py-1.5 font-label-md text-label-md font-semibold transition",
              tab === "manifests"
                ? "border-primary/40 bg-primary-container/15 text-primary"
                : "border-outline-variant bg-surface-container text-on-surface-variant hover:text-on-surface",
            )}
          >
            Pre-Flight Action Manifests ({counts?.total ?? 0})
          </button>
          <button
            type="button"
            onClick={() => setTab("audit")}
            className={cx(
              "rounded-lg border px-3.5 py-1.5 font-label-md text-label-md font-semibold transition",
              tab === "audit"
                ? "border-primary/40 bg-primary-container/15 text-primary"
                : "border-outline-variant bg-surface-container text-on-surface-variant hover:text-on-surface",
            )}
          >
            Immutable Audit History &amp; Resource IDs ({auditHistory.length})
          </button>
        </div>

        {tab === "manifests" ? (
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { key: "all", label: `All (${counts?.total ?? 0})` },
                { key: "pending", label: `Pending (${counts?.pending ?? 0})` },
                { key: "EXECUTED", label: `Executed (${counts?.executed ?? 0})` },
                { key: "REJECTED", label: `Rejected (${counts?.rejected ?? 0})` },
              ] as Array<{ key: StatusFilter; label: string }>
            ).map((f) => (
              <button
                key={f.key}
                type="button"
                onClick={() => setStatusFilter(f.key)}
                className={cx(
                  "rounded-lg border px-2.5 py-1 font-label-sm text-label-sm font-medium",
                  statusFilter === f.key
                    ? "border-amber-500/40 bg-amber-500/15 text-amber-200"
                    : "border-outline-variant bg-surface-container text-on-surface-variant hover:text-on-surface",
                )}
              >
                {f.label}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {tab === "manifests" ? (
        approvalsState.loading && items.length === 0 ? (
          <div className="grid gap-4 lg:grid-cols-2">
            <SkeletonCard lines={5} />
            <SkeletonCard lines={5} />
          </div>
        ) : items.length === 0 ? (
          <div className="rounded-xl border border-outline-variant bg-surface-container p-8 text-center font-body-sm text-body-sm text-on-surface-variant">
            <p className="font-title-md text-title-md text-on-surface">
              No MCP Actions in This View
            </p>
            <p className="mt-1">
              Trigger the autonomous Weekly Loop in{" "}
              <Link href="/pulse" className="text-primary underline">
                /pulse
              </Link>{" "}
              to stage 4 independent SHA-256 locked pre-flight manifests.
            </p>
          </div>
        ) : (
          <div className="grid gap-5 lg:grid-cols-2">
            {items.map((action) => {
              const meta = ACTION_META[action.action_type] ?? {
                badge: action.action_type,
                tone: "amber" as const,
                impactCopy: "Executes strictly this single action ID.",
              };
              const isEditing = editingAction?.action_id === action.action_id;
              const isConfirming = confirmingId === action.action_id;
              const isBusy = busyId === action.action_id;

              const currentComparableBody =
                action.action_type === "APPEND_PULSE_GDOC"
                  ? String(action.payload_json.content_markdown ?? "")
                  : action.action_type === "DRAFT_PULSE_GMAIL"
                    ? String(action.payload_json.body_markdown ?? "")
                    : Array.isArray(action.payload_json.bullets)
                      ? (action.payload_json.bullets as string[]).join("\n")
                      : "";

              return (
                <div
                  key={action.action_id}
                  className={cx(
                    "flex flex-col justify-between rounded-xl border p-5 transition",
                    action.status === "EXECUTED"
                      ? "border-primary/35 bg-primary-container/5"
                      : action.status === "REJECTED"
                        ? "border-outline-variant/60 bg-surface-container-low opacity-80"
                        : "border-outline-variant bg-surface-container",
                  )}
                >
                  <div className="space-y-3.5">
                    <div className="flex flex-wrap items-start justify-between gap-2 border-b border-outline-variant pb-3">
                      <div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge tone={statusBadgeTone(action.status)}>{action.status}</Badge>
                          <Badge tone={meta.tone}>{meta.badge}</Badge>
                          <Badge tone="slate">v{action.version}</Badge>
                        </div>
                        <h3 className="mt-2 font-headline-sm text-headline-sm text-on-surface">
                          {action.action_label}
                        </h3>
                        <p className="font-mono-sm text-mono-sm text-outline">
                          {action.action_type} • action_id: {shortId(action.action_id)}
                        </p>
                      </div>
                    </div>

                    <div className="space-y-2 rounded-lg border border-outline-variant bg-surface-container-lowest/80 p-3 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                          Exact Target Destination
                        </span>
                        <code className="font-mono-sm text-primary">
                          {action.target_destination}
                        </code>
                      </div>

                      {action.action_type === "DRAFT_PULSE_GMAIL" ? (
                        <div className="font-body-sm text-[11px] text-on-surface-variant">
                          To:{" "}
                          <code className="font-mono-sm text-secondary">
                            {String(action.payload_json.to ?? "")}
                          </code>{" "}
                          • Subject:{" "}
                          <span className="font-medium text-on-surface">
                            {String(action.payload_json.subject ?? "")}
                          </span>
                        </div>
                      ) : null}

                      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-outline-variant pt-2">
                        <div className="min-w-0 flex-1">
                          <span className="font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                            Locked Payload SHA-256 Digest
                          </span>
                          <p className="truncate font-mono-sm text-[11px] text-amber-200/90">
                            {action.payload_sha256}
                          </p>
                        </div>
                        <CopyButton text={action.payload_sha256} label="Copy SHA" />
                      </div>

                      {action.external_resource_id ? (
                        <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-primary/30 bg-primary-container/10 px-2.5 py-1.5 font-mono-sm text-[11px] text-primary">
                          <span>Returned External Resource / Revision ID:</span>
                          <code className="font-semibold">{action.external_resource_id}</code>
                        </div>
                      ) : null}
                    </div>

                    {isEditing ? (
                      <div className="space-y-2.5 rounded-xl border border-secondary/40 bg-surface-container-lowest p-3.5 text-xs">
                        <div className="flex items-center justify-between">
                          <span className="font-label-md text-label-md font-semibold text-secondary">
                            Edit Staged Payload (Recomputes SHA-256 &amp; Bumps Version)
                          </span>
                          <Badge tone={editCapStatus.valid ? "emerald" : "rose"}>
                            {editCapStatus.label}
                          </Badge>
                        </div>

                        <PIIWarningBanner
                          scan={piiScan}
                          onScrub={() => {
                            setEditTitleOrSubject((s) => redactPII(s));
                            setEditBodyText((s) => redactPII(s));
                          }}
                          context="edit"
                        />

                        {action.action_type !== "APPEND_PULSE_GDOC" ? (
                          <div>
                            <label className="block font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                              {action.action_type === "DRAFT_PULSE_GMAIL"
                                ? "Gmail Draft Subject"
                                : "Canonical Explainer Topic Title"}
                            </label>
                            <input
                              type="text"
                              value={editTitleOrSubject}
                              onChange={(e) => setEditTitleOrSubject(e.target.value)}
                              className="mt-1 w-full rounded-lg border border-outline-variant bg-surface-container px-2.5 py-1.5 font-body-sm text-body-sm text-on-surface focus:border-secondary focus:outline-none"
                            />
                          </div>
                        ) : null}

                        <div>
                          <label className="block font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                            {action.action_type === "APPEND_PULSE_GDOC" ||
                            action.action_type === "DRAFT_PULSE_GMAIL"
                              ? "Pulse Markdown Body (<=250 words)"
                              : "Facts-Only Bullets (1 per line, <=6 bullets)"}
                          </label>
                          <textarea
                            rows={7}
                            value={editBodyText}
                            onChange={(e) => setEditBodyText(e.target.value)}
                            className="mt-1 w-full rounded-lg border border-outline-variant bg-surface-container p-2.5 font-mono-md text-mono-md leading-relaxed text-on-surface focus:border-secondary focus:outline-none"
                          />
                        </div>

                        <DiffPreview beforeText={currentComparableBody} afterText={editBodyText} />

                        <div className="flex justify-end gap-2 pt-1">
                          <button
                            type="button"
                            onClick={() => setEditingAction(null)}
                            className="rounded-lg border border-outline-variant px-3 py-1.5 font-label-md text-label-md text-on-surface-variant hover:text-on-surface"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            disabled={!editCapStatus.valid || piiScan.hasPII || isBusy}
                            onClick={() => void handleSavePayloadEdit()}
                            className="rounded-lg bg-secondary-container px-3.5 py-1.5 font-label-md text-label-md font-semibold text-on-secondary-container hover:opacity-95 disabled:opacity-45"
                          >
                            {isBusy ? "Re-Hashing…" : "Save Payload & Recompute SHA-256"}
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div>
                        <p className="mb-1 font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
                          Full Payload Preview
                        </p>
                        <pre className="max-h-56 overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-outline-variant bg-surface-container-lowest p-3 font-body-sm text-body-sm leading-relaxed text-on-surface">
                          {action.payload_preview}
                        </pre>
                      </div>
                    )}

                    {isConfirming ? (
                      <div className="space-y-2.5 rounded-xl border border-amber-500/50 bg-amber-950/45 p-3.5 text-xs text-amber-100">
                        <p className="font-label-md text-label-md font-semibold text-amber-300">
                          Confirm Isolated Single-Action Execution
                        </p>
                        <p className="leading-relaxed">{meta.impactCopy}</p>
                        <p className="font-mono-sm text-[11px] text-amber-200/80">
                          expected_version={action.version} • expected_sha256=
                          {action.payload_sha256.slice(0, 16)}…
                        </p>
                        <div className="flex justify-end gap-2 pt-1">
                          <button
                            type="button"
                            onClick={() => setConfirmingId(null)}
                            className="rounded-lg border border-outline-variant bg-surface-container px-3 py-1.5 font-label-md text-label-md text-on-surface"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handleApproveSingle(action)}
                            className="rounded-lg bg-primary-container px-4 py-1.5 font-label-md text-label-md font-bold text-on-primary-container hover:opacity-95 disabled:opacity-50"
                          >
                            {isBusy ? "Dispatching MCP…" : "Confirm & Dispatch This 1 Action"}
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </div>

                  <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-outline-variant pt-3.5">
                    <span className="font-mono-sm text-[11px] text-outline">
                      {action.consumed_at
                        ? `Consumed ${formatDateTime(action.consumed_at)}`
                        : `Staged ${formatDateTime(action.created_at)}`}
                    </span>

                    <div className="flex flex-wrap items-center gap-2">
                      {action.can_edit && !isEditing ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => beginEditing(action)}
                          className="rounded-lg border border-outline-variant bg-surface-container-lowest px-3 py-1.5 font-label-md text-label-md text-on-surface hover:border-secondary/40 hover:text-secondary disabled:opacity-45"
                        >
                          Edit Payload
                        </button>
                      ) : null}

                      {action.can_reject && !isEditing ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleRejectSingle(action)}
                          className="rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 font-label-md text-label-md font-semibold text-error hover:bg-rose-500/25 disabled:opacity-45"
                        >
                          {isBusy ? "Working…" : "Reject"}
                        </button>
                      ) : null}

                      {action.can_approve && !isEditing && !isConfirming ? (
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => setConfirmingId(action.action_id)}
                          className="rounded-lg bg-primary-container px-3.5 py-1.5 font-label-md text-label-md font-semibold text-on-primary-container hover:opacity-95 disabled:opacity-45"
                        >
                          Approve &amp; Execute
                        </button>
                      ) : null}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )
      ) : (
        <section className="overflow-hidden rounded-xl border border-outline-variant bg-surface-container">
          {auditHistory.length === 0 ? (
            <div className="p-8 text-center font-body-sm text-body-sm text-on-surface-variant">
              No audit log entries recorded yet.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-outline-variant bg-surface-container-lowest text-[10px] font-semibold uppercase tracking-wider text-outline">
                  <tr>
                    <th className="px-4 py-3">Timestamp (IST)</th>
                    <th className="px-4 py-3">Event</th>
                    <th className="px-4 py-3">Action Type &amp; Target</th>
                    <th className="px-4 py-3">Actor</th>
                    <th className="px-4 py-3">Payload SHA-256</th>
                    <th className="px-4 py-3">External Resource / Revision ID</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-outline-variant/60">
                  {auditHistory.map((entry) => (
                    <tr key={entry.audit_id} className="hover:bg-surface-container-high/50">
                      <td className="whitespace-nowrap px-4 py-3 font-mono-sm text-on-surface-variant">
                        {formatDateTime(entry.created_at)}
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={statusBadgeTone(entry.event_type)}>{entry.event_type}</Badge>
                      </td>
                      <td className="px-4 py-3">
                        <p className="font-label-md text-label-md font-semibold text-on-surface">
                          {entry.action_type ?? shortId(entry.action_id)}
                        </p>
                        {entry.target_destination ? (
                          <p className="font-mono-sm text-[11px] text-outline">
                            {entry.target_destination}
                          </p>
                        ) : null}
                      </td>
                      <td className="px-4 py-3 font-mono-sm text-on-surface-variant">
                        {entry.actor_id}
                      </td>
                      <td className="px-4 py-3 font-mono-sm text-[11px] text-amber-200/90">
                        {entry.payload_sha256 ? `${entry.payload_sha256.slice(0, 14)}…` : "—"}
                      </td>
                      <td className="px-4 py-3 font-mono-sm text-[11px] text-primary">
                        {entry.external_ref ?? "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
