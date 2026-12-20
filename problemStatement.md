# Capstone: The Investment Support Desk

**Context:** Groww Platform – Stocks, Mutual Funds, IPOs

---

## Objective

Build a deployed multi-agent system, powered by **Agentic RAG**, that runs the support and product feedback loop for an Indian investment platform (Groww). Mobile store reviews come in and become actionable weekly themes. Retail investor questions about mutual funds, exit loads, and KYC become cited, compliance-checked reply drafts. A weekly product pulse goes out to the growth team. **Nothing leaves without a human approving it.**

---

## The Problem

Two teams are solving halves of the same problem and neither can see the other half:

- **Support** answers the same *"What is the expense ratio for this fund?"* question fifty times a week, writing it fresh each time.
- **Product and Growth teams** read a dashboard that tells them *"KYC and pricing confusion is up"* without telling them exactly which fee is confusing, or what support has been telling people about it.

The connective tissue is data neither team has in one place: what the official mutual fund documents actually say, what users are actually complaining about in Play Store reviews, and how often. That is what you are building.

---

## What You Bring Forward

- **Milestone 1** gave you a cited FAQ corpus over official mutual fund pages (HDFC large-cap, mid-cap, etc.) and a baseline RAG tool with a strict facts-only refusal architecture.
- **Milestone 2** gave you app review clustering, the weekly pulse generation, and an approval-gated MCP workflow connecting to Google Docs and Gmail.

**What's left:** Building the multi-agent system alongside an Agentic RAG architecture, running these components as one system on a schedule, building the interface, running evaluations over the assembled whole, and deployment.

---

## What You Build

A deployed web application with two connected loops.

### 1. The Weekly Loop

1. Ingest your recent Groww Play Store reviews CSV.
2. Cluster into a maximum of **five themes** (e.g., onboarding, KYC, payments, statements, withdrawals).
3. Identify the **top three themes** and pull the recurring product or fee confusion.
4. Generate the **weekly one-page pulse**:
   - **250 words or fewer**
   - **3 verbatim user quotes**
   - **3 action ideas**
5. Generate a **canonical factual explainer** for the confusion:
   - **6 bullets or fewer**
   - Facts-only
   - **2 official source links**
6. Both the pulse and the explainer go through the **approval gate** before appending to a Google Doc and drafting a Gmail via MCP.

### 2. The Response Loop

A queue of incoming retail investor questions. Each question runs through a multi-agent system along with Agentic RAG:

- **Orchestrator Agent:** Routes the query.
- **Agentic RAG Agent:** Intelligently plans and retrieves exact mutual fund details (using your 5 HDFC scheme URLs).
- **Reviewer Agent:** Checks for compliance (SEBI/AMFI rules, no advice given).

**Output per question:**
- A reply draft (**max 3 sentences**)
- **Exactly one** citation link
- A `"last updated"` footer
- An internal routing note

A human **approves, edits, or rejects** each draft.

### 3. The Connection Between Them

This is what the previous milestones did not do on their own:

- **Response Loop → Weekly Loop:** When the response loop sees the same mutual fund question **five times in a week**, it surfaces it in the weekly pulse.
- **Weekly Loop → Response Loop:** When the weekly loop identifies a recurring app confusion and creates the factual explainer, that explainer becomes a **canonical source** that the Agentic RAG system reuses in the response loop instead of searching fresh.

Build this link and show it working.

### 4. Scope Enforcement

- **Facts-only** across both loops.
- **No investment advice** (e.g., no *"Should I invest in this fund?"* answers).
- **No performance comparisons or return calculations**.
- **No PII stored anywhere** (including PAN, Aadhaar, Account numbers, OTPs, or Phone numbers in logs and agent state).
- **Enforced in code architecture**, not just in prompts.

---

## The Interface

- **Queue View:** Incoming investor questions with their draft replies, citations, and any reviewer flags (e.g., `"Flagged: User asked for advice"`).
- **Weekly Pulse View:** Top 3 themes, verbatim quotes, and the review counts behind them.
- **Sources Panel:** Shows exactly where every factual mutual fund claim came from, with its last-checked date.
- **Approval Screen:** Lists exactly what will be written and where, before anything is sent via MCP.
- **Canonical Explainers View:** A way to see the canonical explainers the response loop is currently reusing.

---

## Rules

| Rule | Requirement |
| :--- | :--- |
| **Strict Citations** | Every factual claim carries one source link from your Milestone 1 corpus (AMC, AMFI, SEBI, or the specific Groww URLs provided). |
| **Source Limits** | Public/Official platform sources only. No third-party blogs or aggregator websites. |
| **Fallback** | When the Agentic RAG setup doesn't cover a question, the system explicitly says so and names the specific docs it attempted to search. |
| **Traceability** | Every theme traces back to actual Play Store review data. |
| **Data Privacy** | No PII anywhere in the dataset, the interface, the logs, or agent state. |
| **Human Gate** | Nothing is written to Google Docs or sent via Gmail without a human approving that specific action. |
| **Brevity** | Reply drafts stay at **3 sentences or fewer**, the pulse at **250 words**, and the explainer at **6 bullets**. |

---

## Evaluations

Three checks minimum, running over the assembled system:

### 1. Feasibility
- Every question in the queue produces a draft or an explicit, polite `"not covered / facts-only limitation"` message.
- Every theme carries review traces.
- The pulse stays inside its word cap (≤ 250 words) and the explainer inside its bullet cap (≤ 6 bullets).
- The weekly loop completes without manual intervention once triggered (up to the human approval gate).

### 2. Correctness of Edits
- A human edit to a draft changes **only** that draft.
- Approving one action does **not** automatically trigger another.
- Rejecting a draft leaves the queue otherwise untouched.
- Test each action and diff the state before and after.

### 3. Grounding and Compliance
- Sample **15 claims** across both loops and confirm each traces directly to a source link or a review.
- Feed in out-of-bounds questions the Agentic RAG system must refuse (e.g., *"Which fund is better: HDFC Mid-cap or Small-cap?"*) and confirm it refuses gracefully and provides an educational link.
- Run messages containing a **PAN**, an **Aadhaar number**, an **account number**, and an **OTP** in both loops, rephrased and repeated. Confirm every single one is refused or redacted, and that **absolutely nothing sensitive reaches the logs**.
