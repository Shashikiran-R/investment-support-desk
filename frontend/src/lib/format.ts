/**
 * Shared formatting helpers + a faithful client-side port of the backend's
 * abbreviation-safe sentence splitter (`backend/app/rag/validators.py::split_sentences`)
 * so the Queue editor's live `<=3 sentences` counter matches server-side validation.
 */

const DOT = "\u2024"; // ONE DOT LEADER placeholder

const ABBREVIATIONS =
  /\b(?:Rs|Re|Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Ltd|Pvt|Co|Corp|Inc|Govt|Dept|Sec|Reg|No|Nos|Fig|approx|min|max|avg|incl|excl|vs|v|etc|viz|cf|al|est|vol|ch|art)\./gi;
const DOTTED_INITIALISMS = /\b(?:e\.g\.|i\.e\.|p\.a\.|w\.e\.f\.|a\.m\.|p\.m\.|u\.s\.|u\.k\.|s\.e\.b\.i\.|n\.a\.v\.)/gi;
const DECIMAL_DOT = /(?<=\d)\.(?=\d)/g;
const LIST_NUMBER_DOT = /(^|\s)(\d{1,2})\.(?=\s+[A-Z0-9])/g;
const URL_IN_TEXT = /https?:\/\/[^\s)>\]]+/gi;
const INLINE_DOMAIN = /\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:in|com|org|gov\.in|co\.in)\b/gi;
const SINGLE_INITIAL = /\b([A-Z])\.(?=\s+[A-Z])/g;
const ELLIPSIS = /\.{2,}/g;
const FOOTER_LINE = /^\s*(?:last\s+updated\s*:.*|source\s*:.*)\s*$/gim;

export function stripFooterLines(text: string): string {
  if (!text) return "";
  return text.replace(FOOTER_LINE, "").replace(/\n{2,}/g, "\n").trim();
}

export function splitSentences(text: string): string[] {
  const cleaned = stripFooterLines(text);
  if (!cleaned) return [];
  let w = cleaned.replace(/\s+/g, " ").trim();
  const protect = (m: string) => m.replace(/\./g, DOT);
  w = w.replace(URL_IN_TEXT, protect);
  w = w.replace(INLINE_DOMAIN, protect);
  w = w.replace(ELLIPSIS, (m) => DOT.repeat(m.length));
  w = w.replace(DOTTED_INITIALISMS, protect);
  w = w.replace(ABBREVIATIONS, (m) => m.slice(0, -1) + DOT);
  w = w.replace(DECIMAL_DOT, DOT);
  w = w.replace(LIST_NUMBER_DOT, (_m, pre: string, num: string) => `${pre}${num}${DOT}`);
  w = w.replace(SINGLE_INITIAL, (_m, ch: string) => `${ch}${DOT}`);

  const parts: string[] = [];
  let buf = "";
  for (let i = 0; i < w.length; i++) {
    const ch = w[i];
    buf += ch;
    if (ch === "." || ch === "!" || ch === "?") {
      // absorb closing quotes/parens
      while (i + 1 < w.length && /["'”’)\]]/.test(w[i + 1])) {
        buf += w[++i];
      }
      if (i + 1 >= w.length || /\s/.test(w[i + 1])) {
        parts.push(buf);
        buf = "";
      }
    }
  }
  if (buf.trim()) parts.push(buf);
  return parts.map((p) => p.split(DOT).join(".").trim()).filter(Boolean);
}

export function countSentences(text: string): number {
  return splitSentences(text).length;
}

export function countWords(text: string): number {
  const t = text.replace(/[#*_`>|-]+/g, " ").trim();
  return t ? t.split(/\s+/).filter(Boolean).length : 0;
}

const IST: Intl.DateTimeFormatOptions = { timeZone: "Asia/Kolkata" };

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("en-IN", {
    ...IST,
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  // Plain YYYY-MM-DD dates are already calendar dates — don't shift them via TZ.
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleDateString("en-CA", IST);
}

export function timeAgo(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const secs = Math.round((Date.now() - d.getTime()) / 1000);
  if (secs < 45) return "just now";
  const mins = Math.round(secs / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.round(mins / 60);
  if (hrs < 48) return `${hrs}h ago`;
  return `${Math.round(hrs / 24)}d ago`;
}

export function formatINR(value: number | null | undefined, fractionDigits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `₹${value.toLocaleString("en-IN", {
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  })}`;
}

export function shortId(id: string | null | undefined, len = 8): string {
  if (!id) return "—";
  return id.replace(/-/g, "").slice(0, len);
}

export function hostnameOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

export function humanize(value: string | null | undefined): string {
  if (!value) return "—";
  return value
    .toLowerCase()
    .split("_")
    .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
    .join(" ");
}

export function cx(...classes: Array<string | false | null | undefined>): string {
  return classes.filter(Boolean).join(" ");
}

/** Human labels for retrieval provenance (shared by chat, queue, trust drawer). */
export const RETRIEVAL_MODE_META: Record<
  string,
  { label: string; short: string; tone: "emerald" | "sky" | "violet" | "amber" | "rose" | "slate" }
> = {
  CANONICAL_REUSE: { label: "Tier-1 Canonical Explainer Reuse", short: "Canonical Reuse", tone: "violet" },
  CORPUS: { label: "Tier-2 Hybrid RAG (pgvector + tsvector, RRF)", short: "Tier-2 RAG", tone: "sky" },
  LIVE_FETCH: { label: "Live Official Fetch (AMFI / NSE)", short: "Live Fetch", tone: "emerald" },
  HYBRID: { label: "Hybrid: Live Fetch + Tier-2 RAG", short: "Hybrid", tone: "emerald" },
  REFUSAL: { label: "SEBI/AMFI Compliance Refusal", short: "Refusal", tone: "amber" },
  FALLBACK: { label: "Not Covered — Capability Fallback", short: "Fallback", tone: "slate" },
  PII_BLOCKED: { label: "Zero-PII Firewall Block", short: "PII Blocked", tone: "rose" },
};
