# The Investment Support Desk

![Evals](https://img.shields.io/badge/Evals-8%2F8%20Suites%20Passing-10b981) ![Zero-PII](https://img.shields.io/badge/Zero--PII%20Sweep-0%20Leaks-10b981) ![Backend](https://img.shields.io/badge/Backend-FastAPI%20%7C%20Python%203.12-0ea5e9) ![Frontend](https://img.shields.io/badge/Frontend-Next.js%2015%20%7C%20React%2019-111827) ![Database](https://img.shields.io/badge/Database-PostgreSQL%20%2B%20pgvector-336791)

A deployed multi-agent **Agentic RAG** system for Indian retail investment support (**Groww — Stocks, Mutual Funds, IPOs**) that connects customer support Q&A with weekly Play Store product feedback under strict SEBI/AMFI compliance, Zero-PII enforcement, and human-in-the-loop approval gates.

---

## Table of Contents

- [Key Submission Artifacts](#key-submission-artifacts)
- [Architecture & Bidirectional Loops](#architecture--bidirectional-loops)
- [Safety, Compliance & Governance](#safety-compliance--governance)
- [Tech Stack & Model Routing](#tech-stack--model-routing)
- [Repository Structure](#repository-structure)
- [Quickstart (Local Development)](#quickstart-local-development)
- [Evaluations & Tests](#evaluations--tests)
- [Deployment](#deployment)
- [Source Manifest (Official URLs)](#source-manifest-official-urls)

---

## Key Submission Artifacts

- **Evals Report (Golden Dataset, Adversarial Tests & Scores):** [`evals/reports/evaluation_report.md`](evals/reports/evaluation_report.md) (`8/8` suites passing — `100.0%`)
- **Source Manifest:** Listed in full below (`76` primary official sources / `137` unique official URLs from [`config/corpus_manifest.yaml`](config/corpus_manifest.yaml))
- **Architecture & Research Docs:** [`Docs/detailed-architecture.md`](Docs/detailed-architecture.md) · [`Docs/research.md`](Docs/research.md) · [`Docs/deployment-plan.md`](Docs/deployment-plan.md)

---

## Architecture & Bidirectional Loops

1. **Response Loop (Support Queue & Chat)**
   - **Orchestrator Agent:** Stage-0 deterministic pre-filter (`<1 ms`, `0` tokens) + Stage-1 intent/entity router (`FUND_FACT`, `STOCK_FACT`, `LIVE_PRICE`, `APP_CONFUSION`, `ADVICE_REQUEST`, `PERFORMANCE_COMPARISON`, `RETURN_CALCULATION`, `OUT_OF_SCOPE`).
   - **Two-Tier Agentic RAG Agent:** Checks Tier-1 approved Canonical Explainers first (`tier2_searches_executed == 0` on hit); otherwise executes Tier-2 Hybrid RRF (`pgvector` cosine + BM25) or live official AMFI NAV / NSE quote fetches.
   - **Adversarial Reviewer Agent:** Verifies SEBI/AMFI facts-only compliance, numeric entailment, `<= 3` sentence brevity, `1` allowlisted citation URL, and `"Last updated:"` footer.
   - **Human Gate:** Support operators approve, edit (isolated single-row mutation), or reject drafts.
2. **Weekly Loop (Product & Growth Pulse)**
   - **Ingestion & Scrubbing:** Ingests Play Store reviews via CSV upload (`POST /api/weekly/upload-csv`) or live 4-week scraper (`POST /api/weekly/scrape-play-store` for `com.nextbillion.groww`). Author/email columns are dropped and inline PII is scrubbed before persistence.
   - **Theme Clustering & Pulse:** Clusters into `<= 5` themes, selects Top 3, generates a `<= 250`-word Weekly Pulse with `3` verbatim review quotes and `3` action ideas, and drafts a `<= 6`-bullet Canonical Explainer with `2` official links.
   - **Cryptographic Approval Gate:** Stages 4 atomic actions (`APPEND_PULSE_GDOC`, `DRAFT_PULSE_GMAIL`, `APPEND_EXPLAINER_GDOC`, `PUBLISH_CANONICAL_EXPLAINER`) with SHA-256 payload digests. Nothing writes to Google Docs or Gmail without explicit per-action approval.
3. **Cross-Loop Connection**
   - **Response → Weekly:** When the same mutual fund topic is asked `>= 5` times in a rolling 7-day window, it automatically surfaces in `weekly_pulses.surfaced_faq_spikes`.
   - **Weekly → Response:** Approved Canonical Explainers are published to the Tier-1 store and reused directly by Agentic RAG on matching future questions.

---

## Safety, Compliance & Governance

- **Facts-Only Scope:** Blocks investment advice, performance comparisons, and CAGR/XIRR return calculations in both Stage-0 code filters and the Reviewer Agent, returning polite refusals with official SEBI/AMFI educational links.
- **Zero-PII Firewall:** Rejects/stubs PAN, Aadhaar (Verhoeff-checked), bank account/IFSC, OTP, mobile, and email in the Response Loop, scrubs them inline in the Weekly Loop, and enforces SQLAlchemy `before_flush` ORM guards + `ZeroPIILogFilter` on server logs.
- **Allowlisted Domains Only:** Every citation and ingestion URL is validated against [`config/allowlist_domains.yaml`](config/allowlist_domains.yaml) (`hdfcfund.com`, `amfiindia.com`, `sebi.gov.in`, `nseindia.com`, `groww.in`, and official AMC domains).
- **Single-Action MCP Isolation:** Gmail MCP restricts scope to `create_draft` (`send_message` excluded); approving one action never triggers sibling actions, and SHA-256 mismatch/replay returns HTTP `409`.

---

## Tech Stack & Model Routing

| Layer | Technology |
| :--- | :--- |
| **Frontend** | Next.js `15.1.6` (App Router), React `19.0.0`, TypeScript `5.7.2`, Tailwind CSS `3.4.17` |
| **Backend API** | Python `3.12`, FastAPI, Uvicorn, Pydantic v2, APScheduler |
| **Database & Search** | PostgreSQL + `pgvector` (768-d), SQLAlchemy (async), `asyncpg`, `psycopg`, Alembic |
| **LLM Profile (`cloud_gemini`)** | `gemini-2.5-flash-lite` (Router/Grader/Clustering), `gemini-2.5-flash` (RAG), `gemini-2.5-pro` (Reviewer/Pulse), `text-embedding-004` |
| **Fallback Profiles** | `cloud_claude` (Haiku 3.5 + Sonnet 3.7) and `local_ollama` (`qwen2.5:7b` + `nomic-embed-text`) via [`config/model_routing.yaml`](config/model_routing.yaml) |
| **Integrations** | Google Docs & Gmail via MCP, `google-play-scraper`, AMFI `NAVAll.txt`, NSE Equity Quotes |

---

## Repository Structure

```text
├── backend/
│   ├── app/
│   │   ├── api/            # FastAPI routes (chat, queue, weekly, approvals, explainers, sources, jobs)
│   │   ├── db/             # SQLAlchemy async models, Alembic migrations, startup migrator
│   │   ├── llm/            # Provider-agnostic ModelRouter (Gemini / Claude / Ollama)
│   │   ├── loops/          # Response Loop, Weekly Loop, and Cross-Loop event bus
│   │   ├── mcp/            # Read clients, SHA-256 approval guard, write MCP dispatcher
│   │   ├── rag/            # Official corpus ETL, hybrid RRF retriever, live AMFI/NSE tools, validators
│   │   ├── scheduler/      # APScheduler weekly/daily jobs
│   │   └── security/       # Zero-PII firewall, log sanitizer, URL allowlist
│   └── tests/              # Phase 0-6 unit and integration test suites
├── frontend/               # Next.js 15 UI (Queue, Chat, Weekly Pulse, Approvals, Explainers, Sources)
├── config/                 # corpus_manifest.yaml, allowlist_domains.yaml, model_routing.yaml
├── evals/                  # Evaluation harness, fixtures, per-agent & E2E suites, evaluation_report.md
├── docker/                 # Postgres + pgvector initialization SQL
└── Docs/                   # Architecture, research, and deployment documentation
```

---

## Quickstart (Local Development)

### 1. Configure Environment

```bash
cp .env.example .env
# Add GEMINI_API_KEY (or switch MODEL_ROUTING_PROFILE=local_ollama for zero-cost local inference)
```

### 2. Start PostgreSQL (`pgvector`) & Backend

```bash
docker compose up -d postgres
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

### 3. Start Frontend

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000` (API docs at `http://localhost:8000/docs`).

---

## Evaluations & Tests

Run the full evaluation harness and regenerate [`evals/reports/evaluation_report.md`](evals/reports/evaluation_report.md):

```bash
backend/.venv/bin/python -m evals.run_all --export-report
```

Run backend pytest suites and frontend type-checks:

```bash
backend/.venv/bin/pytest backend/tests/ evals/ -q
cd frontend && npm run typecheck
```

---

## Deployment

- **Backend + PostgreSQL (`pgvector`):** Deployed on **Railway** using [`Dockerfile.railway`](Dockerfile.railway) and [`railway.toml`](railway.toml).
- **Frontend:** Deployed on **Vercel** using [`frontend/vercel.json`](frontend/vercel.json) with `NEXT_PUBLIC_API_BASE_URL` pointing to the Railway backend.
- See [`Docs/deployment-plan.md`](Docs/deployment-plan.md) for full environment variable and rollout steps.

---

## Source Manifest (Official URLs)

All **137 unique official URLs** below belong to allowlisted official domains (`hdfcfund.com`, `amfiindia.com`, `sebi.gov.in`, `nseindia.com`, `groww.in`, and official AMC domains).

### 1. Live Official Market Feeds (2 Feeds)

| Feed ID | Title | Authority | Primary URL | Fallback URL |
| :--- | :--- | :--- | :--- | :--- |
| `feed_amfi_navall` | AMFI Official Daily Mutual Fund NAV Feed (NAVAll.txt) | `AMFI` | https://portal.amfiindia.com/spages/NAVAll.txt | https://www.amfiindia.com/spages/NAVAll.txt |
| `feed_nse_quote` | NSE India Official Equity Quote Page | `EXCHANGE` | https://www.nseindia.com/get-quotes/equity | — |

### 2. Mutual Fund Schemes (30 Direct-Plan Schemes; First 5 = Milestone 1 Mandatory HDFC URLs)

| # | Scheme | AMC | Category | AMFI Code | Primary Official URL | Secondary Official URL |
| :---: | :--- | :--- | :--- | :---: | :--- | :--- |
| 1 | HDFC Large Cap Fund (formerly HDFC Top 100 Fund) - Direct Plan Growth | HDFC Mutual Fund | Large Cap | `119062` | https://www.hdfcfund.com/product-solutions/overview/hdfc-large-cap-fund/direct | https://groww.in/mutual-funds/hdfc-top-100-fund-direct-plan-growth |
| 2 | HDFC Mid-Cap Opportunities Fund - Direct Plan Growth | HDFC Mutual Fund | Mid Cap | `118989` | https://www.hdfcfund.com/product-solutions/overview/hdfc-mid-cap-opportunities-fund/direct | https://groww.in/mutual-funds/hdfc-mid-cap-opportunities-fund-direct-growth |
| 3 | HDFC Small Cap Fund - Direct Plan Growth | HDFC Mutual Fund | Small Cap | `130503` | https://www.hdfcfund.com/product-solutions/overview/hdfc-small-cap-fund/direct | https://groww.in/mutual-funds/hdfc-small-cap-fund-direct-growth |
| 4 | HDFC Flexi Cap Fund - Direct Plan Growth | HDFC Mutual Fund | Flexi Cap | `118955` | https://www.hdfcfund.com/product-solutions/overview/hdfc-flexi-cap-fund/direct | https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth |
| 5 | HDFC Balanced Advantage Fund - Direct Plan Growth | HDFC Mutual Fund | Dynamic Asset Allocation / Balanced Advantage | `118968` | https://www.hdfcfund.com/product-solutions/overview/hdfc-balanced-advantage-fund/direct | https://groww.in/mutual-funds/hdfc-balanced-advantage-fund-direct-plan-growth |
| 6 | HDFC ELSS Tax Saver - Direct Plan Growth | HDFC Mutual Fund | ELSS | `119060` | https://www.hdfcfund.com/product-solutions/overview/hdfc-elss-tax-saver/direct | https://groww.in/mutual-funds/hdfc-taxsaver-direct-growth |
| 7 | HDFC Liquid Fund - Direct Plan Growth | HDFC Mutual Fund | Liquid / Debt | `119091` | https://www.hdfcfund.com/product-solutions/overview/hdfc-liquid-fund/direct | https://groww.in/mutual-funds/hdfc-liquid-fund-direct-growth |
| 8 | SBI Bluechip Fund - Direct Plan Growth | SBI Mutual Fund | Large Cap | `119598` | https://groww.in/mutual-funds/sbi-bluechip-fund-direct-growth | https://www.sbimf.com/sbimf-scheme-details/sbi-bluechip-fund-41 |
| 9 | SBI Small Cap Fund - Direct Plan Growth | SBI Mutual Fund | Small Cap | `125497` | https://groww.in/mutual-funds/sbi-small-midcap-fund-direct-growth | https://www.sbimf.com/sbimf-scheme-details/sbi-small-cap-fund-329 |
| 10 | SBI Contra Fund - Direct Plan Growth | SBI Mutual Fund | Contra | `119835` | https://groww.in/mutual-funds/sbi-contra-fund-direct-growth | https://www.sbimf.com/sbimf-scheme-details/sbi-contra-fund-15 |
| 11 | SBI Equity Hybrid Fund - Direct Plan Growth | SBI Mutual Fund | Aggressive Hybrid | `119609` | https://groww.in/mutual-funds/sbi-magnum-balanced-fund-direct-growth | https://www.sbimf.com/sbimf-scheme-details/sbi-equity-hybrid-fund-7 |
| 12 | ICICI Prudential Bluechip Fund - Direct Plan Growth | ICICI Prudential Mutual Fund | Large Cap | `120586` | https://groww.in/mutual-funds/icici-prudential-focused-bluechip-equity-fund-direct-growth | https://www.icicipruamc.com/mutual-fund/equity-funds/icici-prudential-bluechip-fund |
| 13 | ICICI Prudential Equity & Debt Fund - Direct Plan Growth | ICICI Prudential Mutual Fund | Aggressive Hybrid | `120251` | https://groww.in/mutual-funds/icici-prudential-balanced-fund-direct-growth | https://www.icicipruamc.com/mutual-fund/hybrid-funds/icici-prudential-equity-and-debt-fund |
| 14 | ICICI Prudential Value Discovery Fund - Direct Plan Growth | ICICI Prudential Mutual Fund | Value | `120323` | https://groww.in/mutual-funds/icici-prudential-value-discovery-fund-direct-growth | https://www.icicipruamc.com/mutual-fund/equity-funds/icici-prudential-value-discovery-fund |
| 15 | Parag Parikh Flexi Cap Fund - Direct Plan Growth | PPFAS Mutual Fund | Flexi Cap | `122639` | https://groww.in/mutual-funds/parag-parikh-long-term-value-fund-direct-growth | https://amc.ppfas.com/schemes/parag-parikh-flexi-cap-fund/ |
| 16 | Parag Parikh ELSS Tax Saver Fund - Direct Plan Growth | PPFAS Mutual Fund | ELSS | `147481` | https://groww.in/mutual-funds/parag-parikh-tax-saver-fund-direct-growth | https://amc.ppfas.com/schemes/parag-parikh-elss-tax-saver-fund/ |
| 17 | Nippon India Small Cap Fund - Direct Plan Growth | Nippon India Mutual Fund | Small Cap | `118778` | https://groww.in/mutual-funds/nippon-india-small-cap-fund-direct-growth | https://mf.nipponindiaim.com/FundsAndPerformance/Pages/NipponIndia-Small-Cap-Fund.aspx |
| 18 | Nippon India Growth Fund - Direct Plan Growth | Nippon India Mutual Fund | Mid Cap | `118668` | https://groww.in/mutual-funds/nippon-india-growth-fund-direct-growth | https://mf.nipponindiaim.com/FundsAndPerformance/Pages/NipponIndia-Growth-Fund.aspx |
| 19 | Nippon India Large Cap Fund - Direct Plan Growth | Nippon India Mutual Fund | Large Cap | `118632` | https://groww.in/mutual-funds/nippon-india-large-cap-fund-direct-growth | https://mf.nipponindiaim.com/FundsAndPerformance/Pages/NipponIndia-Large-Cap-Fund.aspx |
| 20 | Axis Bluechip Fund - Direct Plan Growth | Axis Mutual Fund | Large Cap | `120465` | https://groww.in/mutual-funds/axis-bluechip-fund-direct-plan-growth | https://www.axismf.com/mutual-funds/equity-funds/axis-bluechip-fund/ef-dg/direct |
| 21 | Axis Midcap Fund - Direct Plan Growth | Axis Mutual Fund | Mid Cap | `120505` | https://groww.in/mutual-funds/axis-midcap-fund-direct-growth | https://www.axismf.com/mutual-funds/equity-funds/axis-midcap-fund/mc-dg/direct |
| 22 | Axis ELSS Tax Saver Fund - Direct Plan Growth | Axis Mutual Fund | ELSS | `120503` | https://groww.in/mutual-funds/axis-long-term-equity-fund-direct-growth | https://www.axismf.com/mutual-funds/equity-funds/axis-elss-tax-saver-fund/ts-dg/direct |
| 23 | Mirae Asset Large Cap Fund - Direct Plan Growth | Mirae Asset Mutual Fund | Large Cap | `118825` | https://groww.in/mutual-funds/mirae-asset-india-equity-fund-direct-growth | https://www.miraeassetmf.co.in/mutual-fund-scheme/equity-fund/mirae-asset-large-cap-fund |
| 24 | Mirae Asset Large & Midcap Fund - Direct Plan Growth | Mirae Asset Mutual Fund | Large & Mid Cap | `118834` | https://groww.in/mutual-funds/mirae-asset-emerging-bluechip-fund-direct-growth | https://www.miraeassetmf.co.in/mutual-fund-scheme/equity-fund/mirae-asset-large-and-midcap-fund |
| 25 | UTI Nifty 50 Index Fund - Direct Plan Growth | UTI Mutual Fund | Index Fund | `120716` | https://groww.in/mutual-funds/uti-nifty-fund-direct-growth | https://www.utimf.com/mutual-funds/uti-nifty-50-index-fund |
| 26 | Kotak Emerging Equity Fund - Direct Plan Growth | Kotak Mahindra Mutual Fund | Mid Cap | `119775` | https://groww.in/mutual-funds/kotak-emerging-equity-scheme-direct-growth | https://www.kotakmf.com/Mutual-Funds/equity-funds/Kotak-Emerging-Equity-Fund |
| 27 | DSP Midcap Fund - Direct Plan Growth | DSP Mutual Fund | Mid Cap | `119071` | https://groww.in/mutual-funds/dsp-blackrock-midcap-fund-direct-growth | https://www.dspim.com/invest/our-funds/equity-funds/dsp-midcap-fund |
| 28 | Tata Digital India Fund - Direct Plan Growth | Tata Mutual Fund | Sectoral / Technology | `135800` | https://groww.in/mutual-funds/tata-digital-india-fund-direct-growth | https://www.tatamutualfund.com/mutual-funds/tata-digital-india-fund |
| 29 | Motilal Oswal Midcap Fund - Direct Plan Growth | Motilal Oswal Mutual Fund | Mid Cap | `127042` | https://groww.in/mutual-funds/motilal-oswal-most-focused-midcap-30-fund-direct-growth | https://www.motilaloswalmf.com/mutual-funds/motilal-oswal-midcap-fund |
| 30 | Quant Small Cap Fund - Direct Plan Growth | Quant Mutual Fund | Small Cap | `120828` | https://groww.in/mutual-funds/quant-small-cap-fund-direct-plan-growth | https://www.quantmutual.com/schemes/equity/quant-small-cap-fund |

### 3. Equity / Stock Profiles (30 NSE/BSE Blue-Chip Stocks)

| # | Company | NSE Ticker | ISIN | Sector | Primary Official URL | Exchange Quote URL |
| :---: | :--- | :---: | :---: | :--- | :--- | :--- |
| 1 | Reliance Industries Ltd (RELIANCE) | `RELIANCE` | `INE002A01018` | Oil, Gas & Consumable Fuels | https://groww.in/stocks/reliance-industries-ltd | https://www.nseindia.com/get-quotes/equity?symbol=RELIANCE |
| 2 | Tata Consultancy Services Ltd (TCS) | `TCS` | `INE467B01029` | Information Technology | https://groww.in/stocks/tata-consultancy-services-ltd | https://www.nseindia.com/get-quotes/equity?symbol=TCS |
| 3 | HDFC Bank Ltd (HDFCBANK) | `HDFCBANK` | `INE040A01034` | Financial Services / Banking | https://groww.in/stocks/hdfc-bank-ltd | https://www.nseindia.com/get-quotes/equity?symbol=HDFCBANK |
| 4 | Infosys Ltd (INFY) | `INFY` | `INE009A01021` | Information Technology | https://groww.in/stocks/infosys-ltd | https://www.nseindia.com/get-quotes/equity?symbol=INFY |
| 5 | ICICI Bank Ltd (ICICIBANK) | `ICICIBANK` | `INE090A01021` | Financial Services / Banking | https://groww.in/stocks/icici-bank-ltd | https://www.nseindia.com/get-quotes/equity?symbol=ICICIBANK |
| 6 | Bharti Airtel Ltd (BHARTIARTL) | `BHARTIARTL` | `INE397D01024` | Telecommunication | https://groww.in/stocks/bharti-airtel-ltd | https://www.nseindia.com/get-quotes/equity?symbol=BHARTIARTL |
| 7 | State Bank of India (SBIN) | `SBIN` | `INE062A01020` | Financial Services / PSU Banking | https://groww.in/stocks/state-bank-of-india | https://www.nseindia.com/get-quotes/equity?symbol=SBIN |
| 8 | ITC Ltd (ITC) | `ITC` | `INE154A01025` | Fast Moving Consumer Goods | https://groww.in/stocks/itc-ltd | https://www.nseindia.com/get-quotes/equity?symbol=ITC |
| 9 | Larsen & Toubro Ltd (LT) | `LT` | `INE018A01030` | Construction & Engineering | https://groww.in/stocks/larsen-toubro-ltd | https://www.nseindia.com/get-quotes/equity?symbol=LT |
| 10 | Bajaj Finance Ltd (BAJFINANCE) | `BAJFINANCE` | `INE296A01024` | Financial Services / NBFC | https://groww.in/stocks/bajaj-finance-ltd | https://www.nseindia.com/get-quotes/equity?symbol=BAJFINANCE |
| 11 | Hindustan Unilever Ltd (HINDUNILVR) | `HINDUNILVR` | `INE030A01027` | Fast Moving Consumer Goods | https://groww.in/stocks/hindustan-unilever-ltd | https://www.nseindia.com/get-quotes/equity?symbol=HINDUNILVR |
| 12 | Sun Pharmaceutical Industries Ltd (SUNPHARMA) | `SUNPHARMA` | `INE044A01036` | Healthcare / Pharmaceuticals | https://groww.in/stocks/sun-pharmaceutical-industries-ltd | https://www.nseindia.com/get-quotes/equity?symbol=SUNPHARMA |
| 13 | Maruti Suzuki India Ltd (MARUTI) | `MARUTI` | `INE585B01010` | Automobile and Auto Components | https://groww.in/stocks/maruti-suzuki-india-ltd | https://www.nseindia.com/get-quotes/equity?symbol=MARUTI |
| 14 | Mahindra & Mahindra Ltd (M&M) | `M&M` | `INE101A01026` | Automobile and Auto Components | https://groww.in/stocks/mahindra-mahindra-ltd | https://www.nseindia.com/get-quotes/equity?symbol=M%26M |
| 15 | Kotak Mahindra Bank Ltd (KOTAKBANK) | `KOTAKBANK` | `INE237A01028` | Financial Services / Banking | https://groww.in/stocks/kotak-mahindra-bank-ltd | https://www.nseindia.com/get-quotes/equity?symbol=KOTAKBANK |
| 16 | Axis Bank Ltd (AXISBANK) | `AXISBANK` | `INE238A01034` | Financial Services / Banking | https://groww.in/stocks/axis-bank-ltd | https://www.nseindia.com/get-quotes/equity?symbol=AXISBANK |
| 17 | UltraTech Cement Ltd (ULTRACEMCO) | `ULTRACEMCO` | `INE481G01011` | Construction Materials / Cement | https://groww.in/stocks/ultratech-cement-ltd | https://www.nseindia.com/get-quotes/equity?symbol=ULTRACEMCO |
| 18 | NTPC Ltd (NTPC) | `NTPC` | `INE733E01010` | Power / Utilities | https://groww.in/stocks/ntpc-ltd | https://www.nseindia.com/get-quotes/equity?symbol=NTPC |
| 19 | Titan Company Ltd (TITAN) | `TITAN` | `INE280A01028` | Consumer Durables | https://groww.in/stocks/titan-company-ltd | https://www.nseindia.com/get-quotes/equity?symbol=TITAN |
| 20 | Tata Motors Ltd (TATAMOTORS) | `TATAMOTORS` | `INE155A01022` | Automobile and Auto Components | https://groww.in/stocks/tata-motors-ltd | https://www.nseindia.com/get-quotes/equity?symbol=TATAMOTORS |
| 21 | Asian Paints Ltd (ASIANPAINT) | `ASIANPAINT` | `INE021A01026` | Consumer Durables / Paints | https://groww.in/stocks/asian-paints-ltd | https://www.nseindia.com/get-quotes/equity?symbol=ASIANPAINT |
| 22 | Power Grid Corporation of India Ltd (POWERGRID) | `POWERGRID` | `INE752E01010` | Power / Utilities | https://groww.in/stocks/power-grid-corporation-of-india-ltd | https://www.nseindia.com/get-quotes/equity?symbol=POWERGRID |
| 23 | Bajaj Finserv Ltd (BAJAJFINSV) | `BAJAJFINSV` | `INE918I01026` | Financial Services | https://groww.in/stocks/bajaj-finserv-ltd | https://www.nseindia.com/get-quotes/equity?symbol=BAJAJFINSV |
| 24 | HCL Technologies Ltd (HCLTECH) | `HCLTECH` | `INE860A01027` | Information Technology | https://groww.in/stocks/hcl-technologies-ltd | https://www.nseindia.com/get-quotes/equity?symbol=HCLTECH |
| 25 | Wipro Ltd (WIPRO) | `WIPRO` | `INE075A01022` | Information Technology | https://groww.in/stocks/wipro-ltd | https://www.nseindia.com/get-quotes/equity?symbol=WIPRO |
| 26 | Nestle India Ltd (NESTLEIND) | `NESTLEIND` | `INE239A01024` | Fast Moving Consumer Goods | https://groww.in/stocks/nestle-india-ltd | https://www.nseindia.com/get-quotes/equity?symbol=NESTLEIND |
| 27 | Tata Steel Ltd (TATASTEEL) | `TATASTEEL` | `INE081A01020` | Metals & Mining | https://groww.in/stocks/tata-steel-ltd | https://www.nseindia.com/get-quotes/equity?symbol=TATASTEEL |
| 28 | JSW Steel Ltd (JSWSTEEL) | `JSWSTEEL` | `INE019A01038` | Metals & Mining | https://groww.in/stocks/jsw-steel-ltd | https://www.nseindia.com/get-quotes/equity?symbol=JSWSTEEL |
| 29 | Coal India Ltd (COALINDIA) | `COALINDIA` | `INE522F01014` | Metals & Mining / Coal | https://groww.in/stocks/coal-india-ltd | https://www.nseindia.com/get-quotes/equity?symbol=COALINDIA |
| 30 | Adani Ports and Special Economic Zone Ltd (ADANIPORTS) | `ADANIPORTS` | `INE742F01042` | Services / Ports & Logistics | https://groww.in/stocks/adani-ports-and-special-economic-zone-ltd | https://www.nseindia.com/get-quotes/equity?symbol=ADANIPORTS |

### 4. Official Regulatory & Investor Education Pages (7 AMFI & SEBI Docs)

| # | Title | Authority | Fact Category | Official URL |
| :---: | :--- | :---: | :--- | :--- |
| 1 | AMFI Investor Corner - Total Expense Ratio (TER) & Direct vs Regular Plans | `AMFI` | `expense_ratio` | https://www.amfiindia.com/investor-corner/knowledge-center/expense-ratio.html |
| 2 | AMFI Investor Corner - Mutual Fund Exit Load, Stamp Duty & NAV Cut-off Timings | `AMFI` | `exit_load` | https://www.amfiindia.com/investor-corner/knowledge-center/cut-off-timings.html |
| 3 | AMFI Investor Corner - Know Your Customer (KYC) & Central KYC Requirements | `AMFI` | `kyc` | https://www.amfiindia.com/investor-corner/knowledge-center/kyc.html |
| 4 | AMFI Frequently Asked Questions on Mutual Funds, SIPs & Taxation | `AMFI` | `taxation` | https://www.amfiindia.com/investor-corner/knowledge-center/FAQs.html |
| 5 | AMFI Mutual Funds Sahi Hai - Riskometer & Scheme Categorization Guide | `AMFI` | `investor_education` | https://www.amfiindia.com/investor-corner/knowledge-center/what-are-mutual-funds-new.html |
| 6 | SEBI Investor Education & Mutual Fund Investor Charter | `SEBI` | `investor_education` | https://investor.sebi.gov.in/mutual_funds.html |
| 7 | SEBI Secondary Market T+1 Rolling Settlement & IPO ASBA Guidelines | `SEBI` | `redemption` | https://investor.sebi.gov.in/secondary_market.html |

### 5. Official Groww Help Center & Platform Support Pages (7 Docs)

| # | Title | Authority | Fact Category | Official URL |
| :---: | :--- | :---: | :--- | :--- |
| 1 | Groww Help Center - Account Onboarding, KYC Verification & Re-KYC | `GROWW_OFFICIAL` | `kyc` | https://groww.in/help/my-account/kyc |
| 2 | Groww Help Center - Demat & Mutual Fund Account Opening Guide | `GROWW_OFFICIAL` | `onboarding` | https://groww.in/help/my-account/account-opening |
| 3 | Groww Help Center - UPI Mandate, Autopay & SIP Payment Troubleshooting | `GROWW_OFFICIAL` | `payments` | https://groww.in/help/mutual-funds/mf-sip |
| 4 | Groww Help Center - Mutual Fund Redemption Settlement (T+1/T+2) & Wallet Withdrawals | `GROWW_OFFICIAL` | `redemption` | https://groww.in/help/payments-and-withdrawals/withdraw |
| 5 | Groww Help Center - Capital Gains Statements, CAS & Tax Proof Downloads | `GROWW_OFFICIAL` | `statements` | https://groww.in/help/my-account/reports-and-statements |
| 6 | Groww Official Pricing, Brokerage, DP Charges & Zero-Commission Direct MF Policy | `GROWW_OFFICIAL` | `expense_ratio` | https://groww.in/pricing |
| 7 | Groww Help Center - Equity Order Execution, T+1 Delivery & IPO UPI Mandates | `GROWW_OFFICIAL` | `troubleshooting` | https://groww.in/help/stocks |
