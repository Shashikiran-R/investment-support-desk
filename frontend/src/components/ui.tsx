"use client";

import React, { useEffect, useState } from "react";

import { ApiError } from "@/lib/api";
import { cx } from "@/lib/format";

export type BadgeTone = "emerald" | "sky" | "violet" | "amber" | "rose" | "slate";

const TONE_STYLES: Record<BadgeTone, string> = {
  emerald: "bg-primary-container/10 text-primary border-primary-container/30",
  sky: "bg-secondary-container/10 text-secondary border-secondary/30",
  violet: "bg-tertiary-container/10 text-tertiary border-tertiary/30",
  amber: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  rose: "bg-rose-500/10 text-error border-rose-500/30",
  slate: "bg-surface-container-high text-on-surface-variant border-outline-variant",
};

export function Badge({
  tone = "slate",
  children,
  className,
  title,
}: {
  tone?: BadgeTone;
  children: React.ReactNode;
  className?: string;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center gap-1 rounded border px-2 py-0.5 font-label-sm text-label-sm leading-tight",
        TONE_STYLES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export function PageHeader({
  eyebrow,
  title,
  subtitle,
  actions,
}: {
  eyebrow?: string;
  title: string;
  subtitle?: string;
  actions?: React.ReactNode;
}) {
  return (
    <header className="flex flex-col gap-3 border-b border-outline-variant pb-5 sm:flex-row sm:items-start sm:justify-between">
      <div>
        {eyebrow ? (
          <p className="font-label-sm text-label-sm font-semibold uppercase tracking-wider text-primary">
            {eyebrow}
          </p>
        ) : null}
        <h1 className="mt-1 font-headline-md text-headline-md text-on-surface sm:font-headline-lg sm:text-headline-lg">
          {title}
        </h1>
        {subtitle ? (
          <p className="mt-1 max-w-3xl font-body-md text-body-md leading-relaxed text-on-surface-variant">
            {subtitle}
          </p>
        ) : null}
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function ErrorBanner({
  error,
  onRetry,
  onDismiss,
}: {
  error: ApiError | string | null;
  onRetry?: () => void;
  onDismiss?: () => void;
}) {
  if (!error) return null;
  const message = typeof error === "string" ? error : error.message;
  const isConflict = typeof error !== "string" && error.isConflict;
  const isPii = typeof error !== "string" && error.piiBlocked;

  return (
    <div
      role="alert"
      className={cx(
        "flex flex-wrap items-start justify-between gap-3 rounded-xl border p-3.5 font-body-sm text-body-sm",
        isPii || !isConflict
          ? "border-rose-500/40 bg-error-container/30 text-on-error-container"
          : "border-amber-500/40 bg-amber-950/40 text-amber-200",
      )}
    >
      <div className="space-y-0.5">
        <p className="font-label-md text-label-md font-semibold">
          {isPii
            ? "Zero-PII Firewall Blocked Request"
            : isConflict
              ? "Optimistic Concurrency / State Conflict (409)"
              : "Request Error"}
        </p>
        <p className="leading-relaxed opacity-95">{message}</p>
      </div>
      <div className="flex items-center gap-2">
        {onRetry ? (
          <button
            type="button"
            onClick={onRetry}
            className="rounded-lg border border-current/30 bg-white/10 px-2.5 py-1 font-label-sm text-label-sm font-medium hover:bg-white/15"
          >
            Reload Latest
          </button>
        ) : null}
        {onDismiss ? (
          <button
            type="button"
            onClick={onDismiss}
            className="rounded-lg px-2 py-1 font-label-sm text-label-sm opacity-75 hover:opacity-100"
          >
            Dismiss
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function Drawer({
  open,
  onClose,
  title,
  subtitle,
  children,
  widthClass = "max-w-xl",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: string;
  children: React.ReactNode;
  widthClass?: string;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div
        className="fixed inset-0 bg-surface-container-lowest/80 backdrop-blur-xs"
        onClick={onClose}
        aria-hidden="true"
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cx(
          "relative z-10 flex h-full w-full flex-col border-l border-outline-variant bg-surface-container-low shadow-2xl",
          widthClass,
        )}
      >
        <div className="flex items-start justify-between gap-4 border-b border-outline-variant px-5 py-4">
          <div>
            <h2 className="font-headline-sm text-headline-sm text-on-surface">{title}</h2>
            {subtitle ? (
              <p className="mt-0.5 font-body-sm text-body-sm text-on-surface-variant">{subtitle}</p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close drawer"
            className="rounded-lg border border-outline-variant bg-surface-container px-2.5 py-1 font-label-sm text-label-sm text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface"
          >
            Esc / Close
          </button>
        </div>
        <div className="flex-1 overflow-y-auto p-5">{children}</div>
      </aside>
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // ignore clipboard restriction
    }
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      className="inline-flex items-center gap-1 rounded border border-outline-variant bg-surface-container px-2 py-0.5 font-label-sm text-label-sm text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface"
    >
      {copied ? "Copied" : label}
    </button>
  );
}

export function SkeletonCard({ lines = 3 }: { lines?: number }) {
  return (
    <div className="animate-pulse space-y-2.5 rounded-xl border border-outline-variant bg-surface-container p-4">
      <div className="h-3.5 w-1/3 rounded bg-surface-container-high" />
      {Array.from({ length: lines }).map((_, idx) => (
        <div
          key={idx}
          className={cx(
            "h-2.5 rounded bg-surface-container-high/80",
            idx === lines - 1 ? "w-2/3" : "w-full",
          )}
        />
      ))}
    </div>
  );
}
