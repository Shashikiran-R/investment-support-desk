"use client";

import React from "react";

interface DiffLine {
  kind: "same" | "removed" | "added";
  text: string;
}

function computeLineDiff(beforeText: string, afterText: string): DiffLine[] {
  const a = beforeText.split("\n");
  const b = afterText.split("\n");

  const m = a.length;
  const n = b.length;
  const dp: number[][] = Array.from({ length: m + 1 }, () => Array(n + 1).fill(0));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      out.push({ kind: "same", text: a[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ kind: "removed", text: a[i++] });
    } else {
      out.push({ kind: "added", text: b[j++] });
    }
  }
  while (i < m) out.push({ kind: "removed", text: a[i++] });
  while (j < n) out.push({ kind: "added", text: b[j++] });
  return out;
}

export function DiffPreview({
  beforeText,
  afterText,
  title = "Live Edit Diff Preview",
}: {
  beforeText: string;
  afterText: string;
  title?: string;
}) {
  if (beforeText.trim() === afterText.trim()) return null;
  const lines = computeLineDiff(beforeText, afterText);

  return (
    <div className="rounded-xl border border-outline-variant bg-surface-container-lowest p-3 text-xs">
      <p className="mb-2 font-label-sm text-[10px] font-semibold uppercase tracking-wider text-outline">
        {title}
      </p>
      <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words font-mono-md text-mono-md leading-relaxed">
        {lines.map((line, idx) => (
          <div
            key={idx}
            className={
              line.kind === "added"
                ? "bg-primary-container/15 px-2 py-0.5 text-primary"
                : line.kind === "removed"
                  ? "bg-rose-500/15 px-2 py-0.5 text-error line-through opacity-85"
                  : "px-2 py-0.5 text-on-surface-variant"
            }
          >
            <span className="mr-2 select-none opacity-70">
              {line.kind === "added" ? "+" : line.kind === "removed" ? "−" : " "}
            </span>
            {line.text || " "}
          </div>
        ))}
      </pre>
    </div>
  );
}
