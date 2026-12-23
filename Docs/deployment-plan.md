# Cloud Deployment Plan — Railway (Backend + pgvector) & Vercel (Latest Next.js Frontend)

**Project:** The Investment Support Desk (Dual-Loop Multi-Agent RAG System with Zero-PII Guardrails & Approval-Gated MCP)
**Target Stack:**
- **Frontend:** **Vercel** — Next.js 15.1 / React 19 / Tailwind CSS (`frontend/`, containing the latest **Institutional Fintech RAG Workbench** Stitch UI across all 8 routes)
- **Backend API:** **Railway** — FastAPI 0.115 / Python 3.12 (`backend/` + `config/` + `evals/`)
- **Vector Database:** **PostgreSQL 16 + `pgvector` (768-dim)** — Railway `pgvector` service (private network) *or* Neon / Supabase Managed Postgres
- **Cloud LLM & Embeddings:** **Google Gemini API** (`MODEL_ROUTING_PROFILE=cloud_gemini`: `gemini-2.5-flash-lite`, `gemini-2.5-flash`, `gemini-2.5-pro`, `text-embedding-004` @ 768 dims)
- **Scheduled Automation:** **GitHub Actions Cron** (`.github/workflows/scheduled-jobs.yml` → HMAC-signed `POST /api/internal/jobs/{job_name}`)

---

## 1. Target Production Architecture

```mermaid
flowchart LR
  subgraph Client["End Users & Operators"]
    Browser["Browser (HTTPS)"]
  end

  subgraph Vercel["Vercel Edge & Serverless"]
    NextUI["Next.js 15 App Router (frontend/)\nLatest Stitch Fintech Workbench UI\nRoutes: / /chat /portfolio /queue\n/pulse /approvals /sources /explainers"]
  end

  subgraph Railway["Railway Project"]
    FastAPI["FastAPI Backend Container\n(/workspace/backend + /config + /evals)\nZero-PII Ingress Middleware + Dual-Loop Agents"]
    PG[("PostgreSQL 16 + pgvector\n16 Tables + 768-dim Vector Index")]
  end

  subgraph External["External Cloud Services"]
    Gemini["Google Gemini API\n(Flash-Lite / Flash / Pro +\ntext-embedding-004)"]
    Feeds["Allowlisted Official Feeds\n(74 HTTPS URLs: AMFI, SEBI,\nNSE, BSE, AMC, Groww)"]
    GWorkspace["Google Docs & Gmail APIs\n(Approval-Gated MCP;\nDry-Run or Live OAuth)"]
    GHActions["GitHub Actions Cron\n(5 IST Scheduled Jobs via\nHMAC-SHA256 Webhook)"]
  end

  Browser -->|HTTPS| NextUI
  NextUI -->|"NEXT_PUBLIC_API_BASE_URL\n(CORS-allowlisted HTTPS)"| FastAPI
  FastAPI -->|"railway.internal (asyncpg / psycopg)"| PG
  FastAPI -->|HTTPS| Gemini
  FastAPI -->|Allowlist-Verified HTTPS| Feeds
  FastAPI -->|SHA-256 Locked HITL Dispatch| GWorkspace
  GHActions -->|"X-Scheduler-Signature\nPOST /api/internal/jobs/*"| FastAPI
```

### Frontend Directory Confirmation (`frontend/` vs `stitch_investment_support_desk_ui/`)
- **`frontend/` is the deployable Next.js 15 application** and **already integrates the latest Stitch "Institutional Fintech RAG Workbench" design system** (`#0b1326` dark obsidian surface tokens in `frontend/tailwind.config.ts`, `Geist` + `IBM Plex Sans` + `JetBrains Mono` + `Material Symbols Outlined` in `frontend/src/app/layout.tsx`, and live typed API bindings in `frontend/src/lib/api.ts`).
- **`stitch_investment_support_desk_ui/`** contains only static Stitch export references (`code.html`, `screen.png`, `DESIGN.md`) and **must not** be set as Vercel's root directory.

---

## 2. Pre-Deployment Codebase Audit & Critical Blockers to Fix First

Inspecting the repository surfaced **7 concrete deployment blockers** that must be addressed in Stage 1 before pushing to Railway and Vercel:

| # | Blocker Found in Repo | Impact if Unfixed | Planned Resolution (Stage 1) |
|---|---|---|---|
| **1** | **No Git repository initialized** (`fatal: not a git repository`) | Neither Railway, Vercel, nor GitHub Actions can pull or auto-deploy the project. | Initialize git at repo root, verify `.env` is excluded by `.gitignore`, and push to a GitHub repository. |
| **2** | **`backend/Dockerfile` only copies `backend/`, omitting root `config/` and `evals/`** | If Railway builds from `backend/` alone, startup crashes immediately in `validate_manifest_integrity()` (`FileNotFoundError: allowlist_domains.yaml`), and `GET /api/evals/latest` fails because `routes_evals.py` resolves `Path(__file__).resolve().parents[3] / "evals"`. | Build Railway from **monorepo root (`/`)** using a root `Dockerfile.railway` + `railway.toml` that preserves `/workspace/backend`, `/workspace/config`, and `/workspace/evals` with `WORKDIR /workspace/backend`. |
| **3** | **Hardcoded `--port 8000` in exec-form `CMD`** (`backend/Dockerfile:22`) | Railway injects a dynamic `$PORT` at runtime; exec-form JSON arrays do not expand shell variables, causing healthcheck timeouts (`502 Bad Gateway`). | Use shell-form startup command binding `--host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*' --no-access-log`. |
| **4** | **`DATABASE_SYNC_URL` defaults to `localhost:5432` in `backend/app/config.py:42-45`** | Because `Settings.database_sync_url` defaults to a non-empty `localhost` string instead of `""`, `settings.database_sync_url or settings.database_url` in `alembic/env.py` ignores `DATABASE_URL` and tries to connect to `localhost:5432` unless `DATABASE_SYNC_URL` is also set! | Update `database_sync_url` default in `backend/app/config.py` to `""` (falling back cleanly to `database_url`) **and** set `DATABASE_SYNC_URL=${{pgvector.DATABASE_URL}}` in Railway variables. |
| **5** | **Strict origin-only CORS without preview-URL regex** (`backend/app/main.py:223-229`) | Exact production domain works via `CORS_ALLOWED_ORIGINS`, but Vercel branch/PR preview URLs (`https://<project>-git-<branch>-<team>.vercel.app`) will be blocked by CORS. | Set `CORS_ALLOWED_ORIGINS` to the Vercel production URL and add an optional `CORS_ALLOW_ORIGIN_REGEX` setting (e.g. `^https://.*\.vercel\.app$`, scoped to your project prefix) in `config.py` + `main.py`. |
| **6** | **Localhost CLI hint in production network errors** (`frontend/src/lib/api.ts:78`) | If the backend is cold-starting, end users see ``Start it with `uvicorn app.main:app --reload` `` in the UI banner. | Make the `ApiError` network fallback message environment-aware (`NODE_ENV === "production"` shows a clean service-unavailable message). |
| **7** | **GitHub Actions secret name mismatch** (`.github/workflows/scheduled-jobs.yml` vs `implementation.md`) | Workflow file reads `secrets.SCHEDULER_BASE_URL`, whereas older notes referenced `RAILWAY_BACKEND_URL`. | Configure GitHub Actions repository secret using the exact workflow key: **`SCHEDULER_BASE_URL`**. |

---

## 3. Step-by-Step Deployment Execution Plan

### Stage 1 — Local Code Hardening & GitHub Repository Setup

#### 1.1 Create `Dockerfile.railway` at Repository Root
Preserves the exact `/workspace/{backend,config,evals}` directory hierarchy expected by `app/config.py`, `app/api/routes_evals.py`, and `evals/harness.py`:

```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CONFIG_DIR=/workspace/config \
    PYTHONPATH=/workspace:/workspace/backend

WORKDIR /workspace/backend

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /workspace/backend/requirements.txt
RUN pip install --upgrade pip && pip install -r /workspace/backend/requirements.txt

COPY config /workspace/config
COPY evals /workspace/evals
COPY backend /workspace/backend

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*' --no-access-log"]
```

#### 1.2 Create `railway.toml` at Repository Root
Configures Railway to build `Dockerfile.railway`, monitor `/health`, and auto-restart on failure:

```toml
[build]
builder = "DOCKERFILE"
dockerfilePath = "Dockerfile.railway"
watchPatterns = ["backend/**", "config/**", "evals/**", "Dockerfile.railway", "railway.toml"]

[deploy]
healthcheckPath = "/health"
healthcheckTimeout = 60
restartPolicyType = "ON_FAILURE"
restartPolicyMaxRetries = 5
```

#### 1.3 Apply Targeted Backend & Frontend Polish
1. **`backend/app/config.py`**:
   - Change `database_sync_url` default to `""` so `settings.database_sync_url or settings.database_url` automatically derives the `psycopg` sync URL from `DATABASE_URL` when `DATABASE_SYNC_URL` is omitted.
   - Add optional `cors_allow_origin_regex: str | None = Field(default=None, alias="CORS_ALLOW_ORIGIN_REGEX")` and pass `allow_origin_regex=settings.cors_allow_origin_regex` to `CORSMiddleware` in `backend/app/main.py`.
2. **`frontend/src/lib/api.ts`**:
   - Replace the dev-only `uvicorn --reload` hint in `request()` when `process.env.NODE_ENV === "production"` with: `"Backend service is temporarily unreachable. Please retry in a few seconds."`
3. **`frontend/vercel.json`** *(optional security headers)*:
   ```json
   {
     "framework": "nextjs",
     "headers": [
       {
         "source": "/(.*)",
         "headers": [
           { "key": "X-Content-Type-Options", "value": "nosniff" },
           { "key": "X-Frame-Options", "value": "DENY" },
           { "key": "Referrer-Policy", "value": "strict-origin-when-cross-origin" }
         ]
       }
     ]
   }
   ```

#### 1.4 Pre-Push Local Verification & Git Initialization
Run locally from `/Users/shashikiran/Desktop/capstone`:
```bash
# 1. Verify backend unit + eval tests
PYTHONPATH=.:backend backend/.venv/bin/pytest backend/tests -q

# 2. Verify latest Next.js frontend typecheck & production build
npm --prefix frontend run typecheck
npm --prefix frontend run build

# 3. Audit .gitignore to guarantee .env is NOT staged
git init -b main
git status --ignored
# Confirm `.env` appears under Ignored files and NEVER under Untracked/Staged files!

# 4. Commit and push to GitHub
git add .
git commit -m "chore: prepare full-stack project for Railway and Vercel deployment"
git remote add origin https://github.com/<your-org-or-username>/<repo-name>.git
git push -u origin main
```

> **Note on `stitch_investment_support_desk_ui/`:** You can either keep it in git as design documentation or add `stitch_investment_support_desk_ui/` to `.gitignore` / `.dockerignore` to keep repo and build context lean. Regardless, create a root `.dockerignore` excluding `frontend/`, `stitch_investment_support_desk_ui/`, `.git/`, `**/node_modules`, `**/.venv`, `**/.next`, and `.env*` so Railway image builds stay fast (~45s).

---

### Stage 2 — Provision PostgreSQL 16 + `pgvector` Database

The schema (`0001_phase1_initial_schema.py`) requires PostgreSQL 16 with the **`vector`** extension (`EMBEDDING_DIMENSIONS = 768`, matching `gemini/text-embedding-004`). Choose **Option A** (all-in-Railway) or **Option B** (external free-tier Postgres):

#### Option A (Recommended): Railway `pgvector` Service
1. Create a new **Railway Project** (`investment-support-desk`).
2. Click **+ New** → **Template** → search for **`pgvector`** (select the official **`pgvector/pgvector:pg16`** template — **do not** select plain `PostgreSQL`, as the vanilla image lacks the `vector.control` extension binary).
3. Wait ~20 seconds for the volume and database container to become healthy.
4. Note the service name (typically `pgvector` or `Postgres`) so the backend service can reference `${{pgvector.DATABASE_URL}}` over Railway's private network (`*.railway.internal`, zero public internet latency/egress).

#### Option B (Alternative): Neon or Supabase Free-Tier Managed Postgres
1. Create a PostgreSQL 16 project on **Neon** or **Supabase**.
2. Enable `pgvector` (`CREATE EXTENSION IF NOT EXISTS vector;` — Alembic migration `0001` also runs this idempotently).
3. Copy the connection URI (`postgresql://...`). Note that `backend/app/db/session.py` and `backend/app/main.py` already automatically detect Supabase/PgBouncer pooler hosts (`pooler.supabase.com`, `-pooler.`, port `6543`) and set `statement_cache_size = 0` for `asyncpg`.

---

### Stage 3 — Deploy FastAPI Backend on Railway

1. Inside the same Railway Project, click **+ New** → **GitHub Repo** → select your repository.
2. Open the service **Settings**:
   - **Root Directory:** `/` *(leave blank / repo root so `Dockerfile.railway` can copy `backend/`, `config/`, and `evals/`)*
   - **Config-as-Code File:** `railway.toml`
   - **Networking → Public Networking:** Click **Generate Domain** (e.g., `https://isd-backend-production.up.railway.app`).
3. Open the service **Variables** tab and configure the following environment variables:

#### Railway Backend Environment Variables Matrix

| Variable | Production Value | Required? | Notes |
|---|---|---|---|
| `APP_ENV` | `production` | Yes | Marks `/health` environment as `production` |
| `APP_NAME` | `The Investment Support Desk` | Yes | FastAPI metadata title |
| `LOG_LEVEL` | `INFO` | Yes | Paired with `DISABLE_RAW_BODY_LOGGING=true` |
| `CONFIG_DIR` | `/workspace/config` | Yes | Location of `allowlist_domains.yaml`, `corpus_manifest.yaml`, `model_routing.yaml` |
| `DATABASE_URL` | `${{pgvector.DATABASE_URL}}` | Yes | Auto-normalized to `postgresql+asyncpg://` by `session.py` |
| `DATABASE_SYNC_URL` | `${{pgvector.DATABASE_URL}}` | Yes | Auto-normalized to `postgresql+psycopg://` for Alembic |
| `MODEL_ROUTING_PROFILE` | `cloud_gemini` | Yes | Uses Gemini 2.5 Flash-Lite / Flash / Pro + `text-embedding-004` (768d) |
| `GEMINI_API_KEY` | `<your-google-ai-studio-api-key>` | Yes | Required for `cloud_gemini` profile & embeddings |
| `ANTHROPIC_API_KEY` | *(leave empty unless using `cloud_claude`)* | Optional | Only needed if switching profile to `cloud_claude` |
| `CORS_ALLOWED_ORIGINS` | `https://<your-project>.vercel.app` | Yes | Comma-separated exact origins (**no trailing slash**). Update once Vercel domain is generated in Stage 4 |
| `CORS_ALLOW_ORIGIN_REGEX` | `^https://<your-project>(-[a-z0-9-]+)?\.vercel\.app$` | Optional | Allows Vercel preview branch deployments |
| `DISABLE_RAW_BODY_LOGGING` | `true` | Yes | Enforces Zero-PII logging policy |
| `ENABLE_PRESIDIO_NER` | `false` | Yes | Keep `false` on slim containers unless Presidio/spaCy weights are installed |
| `ENABLE_LOCAL_SCHEDULER` | `false` | Yes | Keep `false` on Railway; GitHub Actions triggers scheduled webhooks |
| `SCHEDULER_WEBHOOK_HMAC_SECRET` | `<64-char-random-hex>` | Yes | Generate via `openssl rand -hex 32`; share with GitHub Actions secrets |
| `MCP_DRY_RUN` | `true` *(or `false` with OAuth keys below)* | Yes | Start with `true` for initial deploy; flip to `false` once Google OAuth tokens are added |
| `GROWTH_PULSE_DOC_ID` | `<google-doc-id>` | Optional | Target Google Doc ID for `APPEND_PULSE_GDOC` |
| `CANONICAL_EXPLAINERS_DOC_ID` | `<google-doc-id>` | Optional | Target Google Doc ID for `APPEND_EXPLAINER_GDOC` |
| `GROWTH_TEAM_GMAIL_RECIPIENT` | `<team-email@domain.com>` | Optional | Allowlisted recipient for `DRAFT_PULSE_GMAIL` |
| `GOOGLE_WORKSPACE_OAUTH_CLIENT_ID` | `<oauth-client-id>` | Optional | Required only when `MCP_DRY_RUN=false` |
| `GOOGLE_WORKSPACE_OAUTH_CLIENT_SECRET` | `<oauth-client-secret>` | Optional | Required only when `MCP_DRY_RUN=false` |
| `GOOGLE_WORKSPACE_OAUTH_REFRESH_TOKEN` | `<oauth-refresh-token>` | Optional | Required only when `MCP_DRY_RUN=false` |

4. **Deploy & Verify Backend + Database Migration:**
   - Railway builds `Dockerfile.railway`, executes `alembic upgrade head` (creating all 16 Zero-PII tables + `pgvector` extension), and launches Uvicorn on `$PORT`.
   - Verify health endpoint:
     ```bash
     curl -s https://<your-railway-domain>.up.railway.app/health | jq .
     ```
   - Confirm response contains:
     - `"status": "ok"`
     - `"environment": "production"`
     - `"database": { "connected": true, "pgvector_enabled": true }`
     - `"manifests": { "verified_urls_count": 74, "active_routing_profile": "cloud_gemini" }`

5. **Seed Initial 74-Source Official Corpus & `pgvector` Embeddings:**
   Run once after first deploy so PostgreSQL `sources` and `document_chunks` tables are populated (`storage_mode: "postgresql"`):
   ```bash
   curl -X POST https://<your-railway-domain>.up.railway.app/api/sources/refresh \
     -H "Content-Type: application/json" \
     -d '{"fetch_live": true, "force_reindex": true}'
   ```
   Verify `GET /api/sources` returns `"storage_mode": "postgresql"` and `"total_sources": 74`.

---

### Stage 4 — Deploy Latest Frontend on Vercel (`frontend/`)

1. Log in to **Vercel** → **Add New… → Project** → Import your GitHub repository.
2. Configure **Build & Project Settings**:
   - **Project Name:** `investment-support-desk` (or preferred slug)
   - **Framework Preset:** `Next.js` (auto-detected)
   - **Root Directory:** **`frontend`** *(click Edit and select `frontend` — critical!)*
   - **Node.js Version:** `22.x` (matches `@types/node: ^22.10.2`)
   - **Install Command:** `npm ci` (or default `npm install`)
   - **Build Command:** `npm run build`
   - **Output Directory:** `.next` (Next.js default)
3. Configure **Vercel Environment Variables** *before* clicking Deploy (because Next.js inlines `NEXT_PUBLIC_*` into client bundles at build time):

#### Vercel Frontend Environment Variables Matrix

| Variable | Value | Environments | Notes |
|---|---|---|---|
| `NEXT_PUBLIC_API_BASE_URL` | `https://<your-railway-domain>.up.railway.app` | Production, Preview, Development | **No trailing slash** (`api.ts` also strips trailing slashes defensively). Must use `https://` to avoid mixed-content browser blocks. |

4. Click **Deploy**.
5. Once deployed (~60 seconds), copy the generated production Vercel URL (e.g., `https://investment-support-desk.vercel.app`).

> **Important Build-Time Rule:** Anytime `NEXT_PUBLIC_API_BASE_URL` is changed in Vercel Settings, trigger a **Redeploy** in Vercel so Next.js rebuilds client bundles with the updated URL.

---

### Stage 5 — Cross-Service Wiring (CORS + GitHub Actions Cron)

#### 5.1 Lock Down Railway CORS to Your Live Vercel Domain
1. Go back to **Railway → Backend Service → Variables**.
2. Set `CORS_ALLOWED_ORIGINS` to your exact Vercel URL (e.g., `https://investment-support-desk.vercel.app`, plus any custom domain comma-separated, with **no trailing `/` or path**).
3. Railway automatically restarts the container (~10s).
4. Test browser CORS preflight:
   ```bash
   curl -i -X OPTIONS https://<your-railway-domain>.up.railway.app/api/chat \
     -H "Origin: https://<your-vercel-domain>.vercel.app" \
     -H "Access-Control-Request-Method: POST"
   ```
   Confirm `Access-Control-Allow-Origin: https://<your-vercel-domain>.vercel.app` is returned with HTTP `200`.

#### 5.2 Activate GitHub Actions Scheduled Jobs (`.github/workflows/scheduled-jobs.yml`)
1. Open **GitHub Repository → Settings → Secrets and variables → Actions → New repository secret**.
2. Add the two required secrets matching `.github/workflows/scheduled-jobs.yml`:
   - `SCHEDULER_BASE_URL` = `https://<your-railway-domain>.up.railway.app` *(no trailing slash)*
   - `SCHEDULER_WEBHOOK_HMAC_SECRET` = `<exact same 64-char hex secret set on Railway>`
3. Trigger a manual verification run in **GitHub → Actions → `scheduled-jobs` → Run workflow**:
   - Select `daily_amfi_nav_sync` → verify HTTP 200 & `SUCCEEDED` in Railway `scheduled_job_runs`.
   - Re-run with the same period to confirm idempotency (`SKIPPED_IDEMPOTENT`).

---

### Stage 6 — End-to-End Production Verification Checklist

Run through all 8 routes on `https://<your-vercel-domain>.vercel.app` to verify the latest Stitch UI + live Railway backend integration:

- [ ] **Sidebar Live Telemetry & Status Pill:** Sidebar indicator shows backend online and live badge counts (`Support Queue`, `Approval Gate (MCP)`, `Canonical Explainers`) update without CORS or console errors.
- [ ] **`/` (Home Overview):** Workbench overview renders dark obsidian Stitch theme (`#0b1326`), Geist/IBM Plex Sans/JetBrains Mono fonts, Material Symbols icons, and quick-launch cards.
- [ ] **`/chat` (Investor Chat):**
  - Static MF question (e.g., *"What is the exit load and expense ratio of HDFC Mid-Cap Opportunities Direct Plan?"*) returns `<= 3` sentences, 1 official citation URL, `Last updated:` footer, Fact Card, and Trust Drawer provenance.
  - Live quote question (e.g., *"What is the latest NAV of HDFC Flexi Cap Fund?"*) executes `LIVE_FETCH` and renders live data.
  - Out-of-context question returns honest fallback listing attempted docs + 4 supported data categories.
  - Advisory/comparison prompt (*"Should I buy HDFC Flexi Cap or Parag Parikh?"*) triggers `REFUSAL` with educational link.
  - PII test payload (e.g., fake PAN `ABCDE1234F`) triggers client PII warning banner and server Zero-PII refusal (`pii_blocked: true`) without persisting raw PII.
- [ ] **`/queue` (Support Queue):** Submitted chat drafts appear in master-detail view; editing and approving a draft increments `version` (optimistic concurrency lock) and updates sidebar badge counts.
- [ ] **`/pulse` (Weekly Product & Support Pulse):** Upload sample Play Store CSV (`evals/fixtures/`), click **Run Weekly Loop**, and verify `<= 5` themes, verbatim quotes, `<= 250`-word executive pulse, and surfaced `>= 5x/week` FAQ spikes.
- [ ] **`/approvals` (Approval Gate — MCP):**
  - Verify staged actions (`APPEND_PULSE_GDOC`, `DRAFT_PULSE_GMAIL`, `APPEND_EXPLAINER_GDOC`, `PUBLISH_CANONICAL_EXPLAINER`) appear with SHA-256 payload hashes.
  - Approve **only one** action (e.g., `PUBLISH_CANONICAL_EXPLAINER`) and verify sibling actions remain strictly `STAGED` (100% single-action isolation).
- [ ] **`/explainers` (Canonical Explainers):** Newly published canonical explainer moves to `ACTIVE`; asking a matching question in `/chat` displays the `CANONICAL_REUSE` badge (`tier2_searches_executed == 0`) and increments the explainer's reuse counter.
- [ ] **`/sources` (Official Sources Registry):** Displays all 74 allowlisted sources in `postgresql` storage mode with `HEALTHY` freshness badges and chunk counts.
- [ ] **`/portfolio` (Read-Only Portfolio Facts):** Opt-in diagnostic renders allocation, TER summary, and exit-load windows with `zero_persistence_verified: true`.
- [ ] **Zero-PII Cloud Log Audit:** Check **Railway → Deployments → View Logs** after running the PII test above and confirm only scrubbed category telemetry (`pii_ingress_blocked` / `REJECT_AND_STUB`) appears — zero raw PAN, Aadhaar, phone, email, OTP, or request bodies.

---

## 4. Rollback, Troubleshooting & Operational Guardrails

### Common Troubleshooting Matrix
| Symptom | Root Cause | Fix |
|---|---|---|
| Railway container exits during startup with `FileNotFoundError: ... allowlist_domains.yaml` | Railway Root Directory was set to `backend` instead of `/` | Set Railway Root Directory to `/` and build via `Dockerfile.railway` so `/workspace/config` is copied into the image. |
| Railway build succeeds, `/health` returns `502 Bad Gateway` | Uvicorn bound to `8000` while Railway routed to a different `$PORT` | Ensure `CMD` uses `sh -c "... --port ${PORT:-8000}"` (shell expansion). |
| `/health` shows `"database": {"connected": false, "detail": "UndefinedObjectError"}` or migration fails on `CREATE EXTENSION vector` | Vanilla Postgres image used instead of `pgvector` | Provision Railway's **`pgvector`** template (`pgvector/pgvector:pg16`) or Neon/Supabase. |
| Browser console shows `CORS policy: No 'Access-Control-Allow-Origin' header` | Trailing slash in `CORS_ALLOWED_ORIGINS` (e.g. `https://app.vercel.app/`) or mismatched preview URL | Remove trailing `/` in Railway `CORS_ALLOWED_ORIGINS`; add `CORS_ALLOW_ORIGIN_REGEX` for preview deployments. |
| Vercel UI still calls `http://localhost:8000` | `NEXT_PUBLIC_API_BASE_URL` was added *after* the Vercel build completed | Trigger **Redeploy** (without build cache if needed) in Vercel Deployments so Next.js re-inlines `NEXT_PUBLIC_API_BASE_URL`. |

### Instant Rollback Procedure
- **Vercel Frontend:** Open **Vercel → Deployments** → select last known-good deployment → **Promote to Production** (instant atomic edge rollback in <5 seconds).
- **Railway Backend:** Open **Railway → Backend Service → Deployments** → click **Rollback** on the previous green deployment image. Database migrations in `0001_phase1_initial_schema.py` include full `downgrade()` support if a future schema migration ever needs reversal (`alembic downgrade -1`).
