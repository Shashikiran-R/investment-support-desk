/**
 * Client-side pre-flight PII detector.
 *
 * This is a UX convenience ONLY — it warns the investor before they hit "Send".
 * The authoritative Zero-PII firewall (Verhoeff Aadhaar checksum, Presidio NER, etc.)
 * runs server-side in `backend/app/security/pii_firewall.py`.
 */

export type ClientPIICategory =
  | "PAN"
  | "AADHAAR"
  | "IFSC"
  | "BANK_ACCOUNT_OR_FOLIO"
  | "OTP_PIN"
  | "PHONE"
  | "EMAIL";

interface Rule {
  category: ClientPIICategory;
  label: string;
  pattern: RegExp;
}

const RULES: Rule[] = [
  { category: "PAN", label: "PAN", pattern: /\b[A-Z]{5}\s?[0-9]{4}\s?[A-Z]\b/gi },
  {
    category: "AADHAAR",
    label: "Aadhaar number",
    pattern: /\b[2-9][0-9]{3}[\s-]?[0-9]{4}[\s-]?[0-9]{4}\b/g,
  },
  { category: "IFSC", label: "IFSC code", pattern: /\b[A-Z]{4}0[A-Z0-9]{6}\b/gi },
  {
    category: "BANK_ACCOUNT_OR_FOLIO",
    label: "Bank account / folio number",
    pattern: /\b(?:a\/c|acc(?:oun)?t|account|folio)(?:\s*(?:no|number|#))?\.?\s*[:\-]?\s*[0-9][0-9\s-]{5,20}[0-9]\b/gi,
  },
  {
    category: "OTP_PIN",
    label: "OTP / PIN",
    pattern: /\b(?:otp|pin|mpin|cvv|passcode)\b\D{0,15}\d{4,8}\b/gi,
  },
  {
    category: "PHONE",
    label: "Mobile number",
    pattern: /(?:\+91[\s-]?|\b0?)[6-9][0-9]{4}[\s-]?[0-9]{5}\b/g,
  },
  {
    category: "EMAIL",
    label: "Email address",
    pattern: /\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b/gi,
  },
];

export interface ClientPIIScan {
  hasPII: boolean;
  categories: { category: ClientPIICategory; label: string; count: number }[];
}

export function scanForPII(text: string): ClientPIIScan {
  const categories: ClientPIIScan["categories"] = [];
  if (!text.trim()) return { hasPII: false, categories };
  for (const rule of RULES) {
    const matches = text.match(rule.pattern);
    if (matches && matches.length) {
      categories.push({ category: rule.category, label: rule.label, count: matches.length });
    }
  }
  return { hasPII: categories.length > 0, categories };
}

/** Replaces every client-detected identifier with a `[REDACTED_*]` token. */
export function redactPII(text: string): string {
  let out = text;
  for (const rule of RULES) {
    out = out.replace(rule.pattern, `[REDACTED_${rule.category}]`);
  }
  return out;
}
