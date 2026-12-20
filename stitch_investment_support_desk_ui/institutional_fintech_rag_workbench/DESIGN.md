---
name: Institutional Fintech RAG Workbench
colors:
  surface: '#0b1326'
  surface-dim: '#0b1326'
  surface-bright: '#31394d'
  surface-container-lowest: '#060e20'
  surface-container-low: '#131b2e'
  surface-container: '#171f33'
  surface-container-high: '#222a3d'
  surface-container-highest: '#2d3449'
  on-surface: '#dae2fd'
  on-surface-variant: '#bbcabf'
  inverse-surface: '#dae2fd'
  inverse-on-surface: '#283044'
  outline: '#86948a'
  outline-variant: '#3c4a42'
  surface-tint: '#4edea3'
  primary: '#4edea3'
  on-primary: '#003824'
  primary-container: '#10b981'
  on-primary-container: '#00422b'
  inverse-primary: '#006c49'
  secondary: '#89ceff'
  on-secondary: '#00344d'
  secondary-container: '#00a2e6'
  on-secondary-container: '#00344e'
  tertiary: '#d0bcff'
  on-tertiary: '#3c0091'
  tertiary-container: '#b090ff'
  on-tertiary-container: '#4600a7'
  error: '#ffb4ab'
  on-error: '#690005'
  error-container: '#93000a'
  on-error-container: '#ffdad6'
  primary-fixed: '#6ffbbe'
  primary-fixed-dim: '#4edea3'
  on-primary-fixed: '#002113'
  on-primary-fixed-variant: '#005236'
  secondary-fixed: '#c9e6ff'
  secondary-fixed-dim: '#89ceff'
  on-secondary-fixed: '#001e2f'
  on-secondary-fixed-variant: '#004c6e'
  tertiary-fixed: '#e9ddff'
  tertiary-fixed-dim: '#d0bcff'
  on-tertiary-fixed: '#23005c'
  on-tertiary-fixed-variant: '#5516be'
  background: '#0b1326'
  on-background: '#dae2fd'
  surface-variant: '#2d3449'
typography:
  headline-lg:
    fontFamily: Geist
    fontSize: 28px
    fontWeight: '600'
    lineHeight: 36px
    letterSpacing: -0.02em
  headline-md:
    fontFamily: Geist
    fontSize: 22px
    fontWeight: '600'
    lineHeight: 28px
    letterSpacing: -0.015em
  headline-sm:
    fontFamily: Geist
    fontSize: 18px
    fontWeight: '600'
    lineHeight: 24px
    letterSpacing: -0.01em
  title-md:
    fontFamily: Geist
    fontSize: 15px
    fontWeight: '600'
    lineHeight: 20px
    letterSpacing: -0.005em
  body-lg:
    fontFamily: IBM Plex Sans
    fontSize: 15px
    fontWeight: '400'
    lineHeight: 22px
  body-md:
    fontFamily: IBM Plex Sans
    fontSize: 13px
    fontWeight: '400'
    lineHeight: 20px
  body-sm:
    fontFamily: IBM Plex Sans
    fontSize: 12px
    fontWeight: '400'
    lineHeight: 18px
  label-md:
    fontFamily: Geist
    fontSize: 12px
    fontWeight: '500'
    lineHeight: 16px
    letterSpacing: 0.01em
  label-sm:
    fontFamily: Geist
    fontSize: 11px
    fontWeight: '500'
    lineHeight: 14px
    letterSpacing: 0.02em
  mono-md:
    fontFamily: JetBrains Mono
    fontSize: 12px
    fontWeight: '400'
    lineHeight: 18px
  mono-sm:
    fontFamily: JetBrains Mono
    fontSize: 11px
    fontWeight: '500'
    lineHeight: 16px
rounded:
  sm: 0.125rem
  DEFAULT: 0.25rem
  md: 0.375rem
  lg: 0.5rem
  xl: 0.75rem
  full: 9999px
spacing:
  gutter: 0.75rem
  margin: 1rem
  space-xs: 0.25rem
  space-sm: 0.5rem
  space-md: 0.75rem
  space-lg: 1rem
  space-xl: 1.5rem
---

## Brand & Style

This design system establishes an institutional-grade, high-density precision aesthetic tailored for an enterprise fintech and dual-loop agentic RAG support desk. Designed for operations analysts, compliance reviewers, and support engineers, the interface balances rapid data scanning with calm, authoritative clarity.

The visual language blends **Minimalism** with **Corporate / Modern** structural rigor:
- **Precision & Restraint:** Every pixel serves a functional purpose. Visual noise is eliminated in favor of crisp 1px structural dividers, tabular numeric alignment, and disciplined typographic hierarchy.
- **Emotional Tone:** Calm, trustworthy, and analytical. Deep slate surfaces reduce eye strain during extended triage sessions, while high-contrast emerald accents signal verified actions and system health without overwhelming the workspace.
- **Information Density:** Optimized for multi-pane workbench layouts where live agent traces, canonical knowledge diffs, and PII guardrails must be legible simultaneously.

## Colors

The palette is strictly **dark-mode only**, built on deep slate-navy surfaces that maximize contrast for extended analytical work and isolate semantic status indicators.

### Surface & Text Hierarchy
- **Canvas Background:** `#0b0f19` (deepest slate) anchors the application shell and workspace backdrop.
- **Elevated Cards & Panels:** `#0f172a` (slate-900) defines primary content containers, agent trace cards, and sidebars.
- **Interactive & Nested Surfaces:** `#1e293b` (slate-800) is used for hover states, active table rows, and 1px structural borders.
- **Primary Text:** `#f1f5f9` (slate-100) ensures crisp legibility for primary headings, ticket subjects, and active values.
- **Secondary Text:** `#94a3b8` (slate-400) supports metadata, timestamps, labels, and inactive navigation items.

### Semantic & Status Palette
- **Primary Accent (Emerald `#10b981`):** Reserved for primary CTAs, active session indicators, verified RAG responses, and passing guardrail checks.
- **Secondary Accent (Sky `#0ea5e9`):** Represents live data fetches, equity/instrument lookups, and active queue states.
- **Tertiary Accent (Violet `#8b5cf6`):** Denotes canonical knowledge reuse, Tier-1 RAG cache hits, and automated synthesis.
- **Warning (Amber `#f59e0b`):** Highlights pending human-in-the-loop approvals, PII redaction triggers, and latency thresholds.
- **Error / Critical (Rose `#f43f5e`):** Signals rejected outputs, API spikes, failed verifications, and critical exceptions.

## Typography

This design system pairs **Geist** for technical, geometric headlines and UI labels with **IBM Plex Sans** for institutional-grade body copy and dense analytical prose. **JetBrains Mono** is strictly designated for technical identifiers, financial codes, and telemetry.

### Usage Rules
- **Headlines & Titles (`Geist`):** Use tight negative tracking (`-0.01em` to `-0.02em`) to maintain a compact, engineered feel. Headlines remain under `28px` to preserve vertical screen real estate for data tables and agent traces.
- **Body Copy (`IBM Plex Sans`):** Optimized at `13px` (`body-md`) for primary ticket descriptions, RAG synthesis outputs, and policy citations.
- **Monospace (`JetBrains Mono`):** Mandatory for ISINs, ticker symbols, commit/document hashes, token counts, latency metrics (e.g., `142ms`), and diff views. Always enable `tabular-nums` on numeric columns and financial figures so values align vertically.

## Layout & Spacing

The workbench utilizes a **12-column fluid grid** engineered for high-density multi-pane layouts (e.g., Queue Sidebar, Active Ticket & Agent Trace, and Canonical Knowledge Inspector).

### Grid & Breakpoints
- **Desktop (`>= 1280px`):** Full 3-pane split view with `0.75rem` (`12px`) gutters and `1rem` (`16px`) outer canvas margins.
- **Tablet (`768px - 1279px`):** Collapses into a 2-pane layout; the knowledge inspector slides into a dismissible drawer.
- **Mobile (`< 768px`):** Single-column stacked flow with `0.75rem` margins, prioritizing the active ticket summary and approval actions.

### Spacing Rhythm
- Use `space-xs` (`4px`) and `space-sm` (`8px`) for tight internal component padding, badge groups, and inline telemetry rows.
- Use `space-md` (`12px`) and `space-lg` (`16px`) for card padding and panel separation.
- Use `space-xl` (`24px`) sparingly for major section breaks.

## Elevation & Depth

Elevation in this design system is conveyed through **Tonal Layers** paired with **Low-Contrast Outlines** rather than heavy drop shadows, which lose effectiveness on dark-mode surfaces.

- **Layer 0 (Canvas):** `#0b0f19` forms the base application background.
- **Layer 1 (Panels & Cards):** `#0f172a` sits above the canvas, separated by a crisp `1px solid #1e293b` border.
- **Layer 2 (Interactive & Popovers):** `#1e293b` elevates dropdowns, command palettes, and hover states, framed by a subtle `#334155` border.
- **Shadows:** Avoid ambient drop shadows on static cards. Reserve subtle, dark-tinted shadows (`0 8px 24px rgba(0, 0, 0, 0.45)`) exclusively for floating modals, tooltips, and context menus.

## Shapes

The design system uses a **Soft (`1`)** roundedness scale, balancing technical precision with modern approachability.

- **Standard Controls (`0.25rem` / `4px`):** Applied to buttons, input fields, checkboxes, and compact status badges.
- **Containers (`0.5rem` / `8px`):** Applied to elevated cards, agent trace blocks, and modal dialogs (`rounded-lg`).
- **Large Panels (`0.75rem` / `12px`):** Reserved for primary workspace shells or floating command palettes (`rounded-xl`).

## Components

All components adhere to the `1px solid #1e293b` structural border language, `Geist` / `IBM Plex Sans` typography, and `0.25rem`–`0.5rem` corner radii.

- **Buttons:**
  - *Primary:* Solid `#10b981` background with `#0b0f19` dark text (`600` weight) for high-contrast CTAs (e.g., "Approve & Send").
  - *Secondary:* `#0f172a` background with `1px solid #1e293b` border and `#f1f5f9` text; shifts to `#1e293b` on hover.
  - *Ghost / Icon:* Transparent background with `#94a3b8` icon/text, revealing `#1e293b` on hover.
- **Chips & Status Badges:**
  - Compact height (`20px`–`24px`), `0.25rem` radius, `label-sm` typography.
  - Use 10% opacity semantic backgrounds (e.g., `rgba(16, 185, 129, 0.1)`) paired with `1px` 25% opacity borders and full-saturation semantic text (Emerald, Sky, Violet, Amber, Rose).
- **Lists & Data Tables:**
  - High-density `36px`–`40px` row heights with `1px solid #1e293b` bottom dividers.
  - Monospace (`JetBrains Mono`) for IDs, tickers, latency, and token counts; `tabular-nums` enabled.
- **Checkboxes & Radio Buttons:**
  - `16px x 16px` (`0.25rem` radius for checkboxes, full circle for radios), `#0b0f19` fill with `1px solid #334155` border. Checked state fills with `#10b981` and a `#0b0f19` checkmark.
- **Input Fields:**
  - `#0b0f19` background, `1px solid #1e293b` border, `0.25rem` radius, `32px`–`36px` height. Focus state applies a `1px solid #10b981` border with a subtle `0 0 0 2px rgba(16, 185, 129, 0.15)` ring.
- **Cards:**
  - `#0f172a` background, `1px solid #1e293b` border, `0.5rem` radius, `1rem` internal padding.
- **Workbench-Specific Components:**
  - *Agent Trace Timeline:* Vertical `1px solid #1e293b` connector line with semantic status nodes (Violet for Tier-1 RAG, Sky for Live Fetch, Amber for PII Guard).
  - *Diff Viewer:* `#0b0f19` container using `JetBrains Mono` (`mono-md`), with subtle Emerald (`rgba(16, 185, 129, 0.12)`) and Rose (`rgba(244, 63, 94, 0.12)`) line highlights.