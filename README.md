# The Investment Support Desk

A deployed multi-agent **Agentic RAG** system for Indian retail investment support (Groww — Stocks, Mutual Funds, IPOs) featuring two connected loops:

1. **Response Loop:** Orchestrator Agent -> Two-Tier Agentic RAG (Canonical Explainer Reuse + Hybrid RRF Vector/BM25 + Live AMFI/NSE Feeds) -> Adversarial SEBI/AMFI Compliance Reviewer -> Human-in-the-Loop Draft Approval.
2. **Weekly Loop:** Play Store Review Ingestion (Zero-PII Scrubbed) -> Constrained Theme Clustering (`<= 5` themes) -> Weekly One-Page Pulse (`<= 250` words, 3 verbatim quotes, 3 action ideas) -> Canonical Factual Explainer (`<= 6` bullets, 2 official links) -> Cryptographic SHA-256 Human Approval Gate for Google Docs & Gmail MCP.

## Key Submission Artifacts

- **Evals Report (Golden Dataset, Adversarial Tests & Scores):** [`evals/reports/evaluation_report.md`](evals/reports/evaluation_report.md) (`8/8` suites passing — `100.0%`)
- **Source Manifest:** Listed in full below (`76` primary official sources / `137` unique official URLs from [`config/corpus_manifest.yaml`](config/corpus_manifest.yaml))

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
