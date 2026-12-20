from __future__ import annotations

from typing import Any


# ==============================================================================
# 1. Official Mutual Fund Structured Fact Specifications (30 Direct-Plan Schemes)
#    Anchored by the 5 Mandatory Milestone 1 HDFC Mutual Fund Schemes
# ==============================================================================
MUTUAL_FUND_FACTS: dict[str, dict[str, Any]] = {
    # --- 5 Mandatory Milestone 1 HDFC Schemes ---
    "hdfc-top-100": {
        "expense_ratio_direct": "0.98%",
        "expense_ratio_regular": "1.61%",
        "exit_load_summary": "1.00% if units are redeemed or switched out within 1 year (365 days) from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year (up to 365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 100 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days via NEFT/RTGS to registered bank mandate",
        "reference_nav": "1142.6800",
    },
    "hdfc-mid-cap": {
        "expense_ratio_direct": "0.76%",
        "expense_ratio_regular": "1.41%",
        "exit_load_summary": "1.00% if units are redeemed or switched out within 1 year (365 days) from the date of allotment; Nil after completing 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year (up to 365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY Midcap 150 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days via NEFT/RTGS to registered bank mandate",
        "reference_nav": "198.4520",
    },
    "hdfc-small-cap": {
        "expense_ratio_direct": "0.71%",
        "expense_ratio_regular": "1.58%",
        "exit_load_summary": "1.00% if units are redeemed or switched out within 1 year (365 days) from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year (up to 365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "BSE 250 SmallCap Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days via NEFT/RTGS to registered bank mandate",
        "reference_nav": "148.9200",
    },
    "hdfc-flexi-cap": {
        "expense_ratio_direct": "0.79%",
        "expense_ratio_regular": "1.46%",
        "exit_load_summary": "1.00% if units are redeemed or switched out within 1 year (365 days) from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year (up to 365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days via NEFT/RTGS to registered bank mandate",
        "reference_nav": "2015.3400",
    },
    "hdfc-balanced-advantage": {
        "expense_ratio_direct": "0.78%",
        "expense_ratio_regular": "1.39%",
        "exit_load_summary": "Up to 15% of units redeemed within 1 year: Nil; excess over 15% redeemed within 1 year: 1.00%; after 1 year from allotment: Nil.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year - up to 15% of allotted units", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Within 1 year - units in excess of 15% limit", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 50 Hybrid Composite Debt 50:50 Index",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days via NEFT/RTGS to registered bank mandate",
        "reference_nav": "532.1800",
    },
    # --- 25 Expanded Direct-Plan Mutual Funds ---
    "hdfc-elss-tax-saver": {
        "expense_ratio_direct": "1.08%",
        "expense_ratio_regular": "1.73%",
        "exit_load_summary": "Nil exit load (subject to mandatory 3-year statutory ELSS lock-in period from each installment allotment date).",
        "exit_load_slabs": [
            {"holding_period": "0 to 3 years from allotment", "exit_load": "Locked-in under Section 80C (Redemption not permitted)"},
            {"holding_period": "After 3 years statutory lock-in", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 500,
        "lock_in_period": "3 years statutory lock-in per installment (Section 80C ELSS)",
        "benchmark_index": "NIFTY 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days post 3-year lock-in completion",
        "reference_nav": "1389.5500",
    },
    "hdfc-liquid-fund": {
        "expense_ratio_direct": "0.20%",
        "expense_ratio_regular": "0.30%",
        "exit_load_summary": "SEBI 7-day graded exit load: Day 1 (0.0070%), Day 2 (0.0065%), Day 3 (0.0060%), Day 4 (0.0055%), Day 5 (0.0050%), Day 6 (0.0045%), Day 7 onwards (Nil / 0.0000%).",
        "exit_load_slabs": [
            {"holding_period": "Investor exits on Day 1", "exit_load": "0.0070%"},
            {"holding_period": "Investor exits on Day 2", "exit_load": "0.0065%"},
            {"holding_period": "Investor exits on Day 3", "exit_load": "0.0060%"},
            {"holding_period": "Investor exits on Day 4", "exit_load": "0.0055%"},
            {"holding_period": "Investor exits on Day 5", "exit_load": "0.0050%"},
            {"holding_period": "Investor exits on Day 6", "exit_load": "0.0045%"},
            {"holding_period": "Investor exits from Day 7 onwards", "exit_load": "Nil (0.0000%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 500,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "CRISIL Liquid Debt A-I Index",
        "riskometer": "Low to Moderate",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+1 working day (Insta-Redemption up to Rs. 50,000 per day per scheme)",
        "reference_nav": "4982.6412",
    },
    "sbi-bluechip": {
        "expense_ratio_direct": "0.82%",
        "expense_ratio_regular": "1.52%",
        "exit_load_summary": "1.00% for exit within 1 year from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "BSE 100 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "96.8400",
    },
    "sbi-small-cap": {
        "expense_ratio_direct": "0.69%",
        "expense_ratio_regular": "1.59%",
        "exit_load_summary": "1.00% for exit within 1 year from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period; lump sum subject to AMC inflow rules)",
        "benchmark_index": "BSE 250 SmallCap Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "194.2100",
    },
    "sbi-contra": {
        "expense_ratio_direct": "0.62%",
        "expense_ratio_regular": "1.53%",
        "exit_load_summary": "1.00% for exit within 1 year from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "BSE 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "412.6700",
    },
    "sbi-equity-hybrid": {
        "expense_ratio_direct": "0.75%",
        "expense_ratio_regular": "1.43%",
        "exit_load_summary": "Within 12 months: Nil up to 10% of investment, 1.00% for remaining units above 10%; Nil after 12 months.",
        "exit_load_slabs": [
            {"holding_period": "Within 12 months - up to 10% of units", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Within 12 months - above 10% of units", "exit_load": "1.00%"},
            {"holding_period": "After 12 months from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 1000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "CRISIL Hybrid 35+65 - Aggressive Index",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "308.4500",
    },
    "icici-pru-bluechip": {
        "expense_ratio_direct": "0.87%",
        "expense_ratio_regular": "1.46%",
        "exit_load_summary": "1.00% if units are redeemed or switched out within 1 year of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 100 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "116.7300",
    },
    "icici-pru-equity-debt": {
        "expense_ratio_direct": "0.99%",
        "expense_ratio_regular": "1.61%",
        "exit_load_summary": "Within 1 year: Nil up to 30% of units, 1.00% in excess of 30% of units; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year - up to 30% of units", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Within 1 year - above 30% of units", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "CRISIL Hybrid 35+65 - Aggressive Index",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "406.1200",
    },
    "icici-pru-value-discovery": {
        "expense_ratio_direct": "1.02%",
        "expense_ratio_regular": "1.56%",
        "exit_load_summary": "1.00% if redeemed within 12 months of allotment; Nil after 12 months.",
        "exit_load_slabs": [
            {"holding_period": "Within 12 months from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 12 months from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 1000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "489.3600",
    },
    "parag-parikh-flexi-cap": {
        "expense_ratio_direct": "0.63%",
        "expense_ratio_regular": "1.33%",
        "exit_load_summary": "Up to 10% of units: Nil; excess above 10% of units: 2.00% within 365 days, 1.00% between 366 and 730 days, and Nil after 730 days (2 years).",
        "exit_load_slabs": [
            {"holding_period": "Up to 10% of allotted units at any time", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Above 10% units - within 365 days (1 year)", "exit_load": "2.00%"},
            {"holding_period": "Above 10% units - 366 to 730 days (1 to 2 years)", "exit_load": "1.00%"},
            {"holding_period": "After 730 days (more than 2 years)", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 1000,
        "min_lumpsum_inr": 1000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days (T+3 if overseas equity settlement applies)",
        "reference_nav": "89.7450",
    },
    "parag-parikh-elss": {
        "expense_ratio_direct": "0.62%",
        "expense_ratio_regular": "1.72%",
        "exit_load_summary": "Nil exit load; subject to mandatory 3-year statutory lock-in period from the date of allotment of each SIP or lump sum installment.",
        "exit_load_slabs": [
            {"holding_period": "0 to 3 years from each installment allotment", "exit_load": "3-year statutory lock-in under Section 80C"},
            {"holding_period": "After 3 years from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 1000,
        "min_lumpsum_inr": 500,
        "lock_in_period": "3 years statutory lock-in per installment (Section 80C ELSS)",
        "benchmark_index": "NIFTY 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days post 3-year lock-in completion",
        "reference_nav": "32.4810",
    },
    "nippon-india-small-cap": {
        "expense_ratio_direct": "0.68%",
        "expense_ratio_regular": "1.45%",
        "exit_load_summary": "1.00% if redeemed or switched out within 1 year from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period; SIP/STP inflow limits apply per AMC notice)",
        "benchmark_index": "NIFTY Smallcap 250 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "188.6300",
    },
    "nippon-india-growth": {
        "expense_ratio_direct": "0.78%",
        "expense_ratio_regular": "1.56%",
        "exit_load_summary": "1.00% if units are redeemed or switched out within 1 month (30 days) of allotment; Nil after 1 month.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 month (30 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 month (more than 30 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY Midcap 150 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "4215.9000",
    },
    "nippon-india-large-cap": {
        "expense_ratio_direct": "0.67%",
        "expense_ratio_regular": "1.54%",
        "exit_load_summary": "1.00% if redeemed or switched out within 7 days of allotment; Nil after 7 days.",
        "exit_load_slabs": [
            {"holding_period": "Within 7 days from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 7 days from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "BSE 100 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "97.4200",
    },
    "axis-bluechip": {
        "expense_ratio_direct": "0.66%",
        "expense_ratio_regular": "1.55%",
        "exit_load_summary": "Within 12 months: Nil for up to 10% of investment, 1.00% for remaining investment; Nil after 12 months.",
        "exit_load_slabs": [
            {"holding_period": "Within 12 months - up to 10% of investment", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Within 12 months - above 10% of investment", "exit_load": "1.00%"},
            {"holding_period": "After 12 months from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "BSE 100 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "68.5400",
    },
    "axis-midcap": {
        "expense_ratio_direct": "0.53%",
        "expense_ratio_regular": "1.56%",
        "exit_load_summary": "Within 12 months: Nil for up to 10% of investment, 1.00% for remaining investment; Nil after 12 months.",
        "exit_load_slabs": [
            {"holding_period": "Within 12 months - up to 10% of investment", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Within 12 months - above 10% of investment", "exit_load": "1.00%"},
            {"holding_period": "After 12 months from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "BSE 150 MidCap Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "118.3900",
    },
    "axis-elss-tax-saver": {
        "expense_ratio_direct": "0.89%",
        "expense_ratio_regular": "1.57%",
        "exit_load_summary": "Nil exit load; mandatory 3-year statutory lock-in period under Section 80C from each allotment date.",
        "exit_load_slabs": [
            {"holding_period": "0 to 3 years from allotment", "exit_load": "3-year statutory lock-in under Section 80C"},
            {"holding_period": "After 3 years from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 500,
        "lock_in_period": "3 years statutory lock-in per installment (Section 80C ELSS)",
        "benchmark_index": "NIFTY 500 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days post 3-year lock-in completion",
        "reference_nav": "106.8200",
    },
    "mirae-asset-large-cap": {
        "expense_ratio_direct": "0.53%",
        "expense_ratio_regular": "1.52%",
        "exit_load_summary": "1.00% if redeemed or switched out within 1 year (365 days) from allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year (365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 100 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "121.4700",
    },
    "mirae-asset-large-midcap": {
        "expense_ratio_direct": "0.58%",
        "expense_ratio_regular": "1.55%",
        "exit_load_summary": "1.00% if redeemed within 1 year (365 days) from allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year (365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY LargeMidcap 250 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "162.8800",
    },
    "uti-nifty-50-index": {
        "expense_ratio_direct": "0.18%",
        "expense_ratio_regular": "0.28%",
        "exit_load_summary": "Nil (0.00% exit load regardless of holding period).",
        "exit_load_slabs": [
            {"holding_period": "Any holding period from Day 1 onwards", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY 50 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "173.9200",
    },
    "kotak-emerging-equity": {
        "expense_ratio_direct": "0.39%",
        "expense_ratio_regular": "1.43%",
        "exit_load_summary": "Within 1 year: Nil up to 10% of initial investment, 1.00% above 10%; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "Within 1 year - up to 10% of units", "exit_load": "Nil (0.00%)"},
            {"holding_period": "Within 1 year - above 10% of units", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY Midcap 150 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "139.6100",
    },
    "dsp-midcap": {
        "expense_ratio_direct": "0.74%",
        "expense_ratio_regular": "1.69%",
        "exit_load_summary": "1.00% for holding period less than 12 months; Nil for holding period of 12 months or more.",
        "exit_load_slabs": [
            {"holding_period": "Less than 12 months from allotment", "exit_load": "1.00%"},
            {"holding_period": "12 months or more from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 100,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY Midcap 150 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "154.2700",
    },
    "tata-digital-india": {
        "expense_ratio_direct": "0.34%",
        "expense_ratio_regular": "1.68%",
        "exit_load_summary": "0.25% of NAV if redeemed or switched out on or before 30 days from the date of allotment; Nil after 30 days.",
        "exit_load_slabs": [
            {"holding_period": "On or before 30 days from allotment", "exit_load": "0.25%"},
            {"holding_period": "After 30 days from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 100,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY IT Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "58.9400",
    },
    "motilal-oswal-midcap": {
        "expense_ratio_direct": "0.57%",
        "expense_ratio_regular": "1.58%",
        "exit_load_summary": "1.00% if redeemed on or before 1 year (365 days) from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "On or before 1 year (365 days) from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year (more than 365 days) from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 500,
        "min_lumpsum_inr": 500,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY Midcap 150 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "112.7600",
    },
    "quant-small-cap": {
        "expense_ratio_direct": "0.64%",
        "expense_ratio_regular": "1.62%",
        "exit_load_summary": "1.00% if redeemed or switched out on or before 1 year from the date of allotment; Nil after 1 year.",
        "exit_load_slabs": [
            {"holding_period": "On or before 1 year from allotment", "exit_load": "1.00%"},
            {"holding_period": "After 1 year from allotment", "exit_load": "Nil (0.00%)"},
        ],
        "min_sip_inr": 1000,
        "min_lumpsum_inr": 5000,
        "lock_in_period": "None (No lock-in period)",
        "benchmark_index": "NIFTY Smallcap 250 Total Return Index (TRI)",
        "riskometer": "Very High",
        "plan_type": "Direct Plan - Growth Option",
        "redemption_settlement": "T+2 working days",
        "reference_nav": "276.4300",
    },
}


# ==============================================================================
# 2. Official Equity / Stock Reference Attributes & Market Snapshots (30 Stocks)
# ==============================================================================
STOCK_EXTRA_FACTS: dict[str, dict[str, Any]] = {
    "reliance-industries": {"face_value_inr": 10, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "1294.50", "business_summary": "Integrated energy, petrochemicals, oil-to-chemicals, organized retail, and digital telecom services conglomerate."},
    "tcs": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY IT", "reference_price": "4185.25", "business_summary": "Global information technology services, consulting, enterprise software, and business solutions provider."},
    "hdfc-bank": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY BANK", "reference_price": "1812.40", "business_summary": "Scheduled commercial private-sector bank offering retail banking, wholesale banking, and treasury operations."},
    "infosys": {"face_value_inr": 5, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY IT", "reference_price": "1924.80", "business_summary": "Digital services, cloud engineering, AI automation, and global IT consulting enterprise."},
    "icici-bank": {"face_value_inr": 2, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY BANK", "reference_price": "1318.65", "business_summary": "Private-sector commercial bank delivering retail, SME, and corporate financial services across India."},
    "bharti-airtel": {"face_value_inr": 5, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "1642.10", "business_summary": "Telecommunications operator providing mobile wireless 4G/5G, home broadband, DTH, and enterprise connectivity."},
    "sbi-stock": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY BANK", "reference_price": "846.30", "business_summary": "Public-sector banking and financial services statutory corporation operating across retail, corporate, and treasury banking."},
    "itc": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY FMCG", "reference_price": "472.90", "business_summary": "Diversified Indian enterprise with operations in FMCG packaged foods, personal care, paperboards, and agri-business."},
    "larsen-toubro": {"face_value_inr": 2, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "3784.55", "business_summary": "Multinational EPC infrastructure, heavy engineering, defense manufacturing, and technology conglomerate."},
    "bajaj-finance": {"face_value_inr": 2, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "7140.00", "business_summary": "Deposit-taking non-banking financial company (NBFC) specializing in consumer, SME, and commercial lending."},
    "hindustan-unilever": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY FMCG", "reference_price": "2468.75", "business_summary": "Fast-moving consumer goods manufacturer across home care, beauty and personal care, and foods & refreshment."},
    "sun-pharma": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY PHARMA", "reference_price": "1826.20", "business_summary": "Specialty pharmaceuticals, branded generics, and active pharmaceutical ingredients (API) manufacturer."},
    "maruti-suzuki": {"face_value_inr": 5, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY AUTO", "reference_price": "11290.40", "business_summary": "Passenger vehicle manufacturer producing hatchbacks, sedans, SUVs, and hybrid mobility vehicles in India."},
    "mahindra-mahindra": {"face_value_inr": 5, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY AUTO", "reference_price": "3045.80", "business_summary": "Utility vehicle, electric SUV, and farm equipment tractor manufacturer with financial and tech subsidiaries."},
    "kotak-mahindra-bank": {"face_value_inr": 5, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY BANK", "reference_price": "1788.15", "business_summary": "Private-sector banking group offering commercial banking, wealth management, asset management, and insurance."},
    "axis-bank": {"face_value_inr": 2, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY BANK", "reference_price": "1164.50", "business_summary": "Private-sector bank serving retail, corporate, MSME, and institutional treasury segments."},
    "ultratech-cement": {"face_value_inr": 10, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "11680.00", "business_summary": "Manufacturer of grey cement, ready-mix concrete (RMC), and white cement across India."},
    "ntpc": {"face_value_inr": 10, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "368.45", "business_summary": "Public-sector power generation utility operating thermal, hydro, solar, and wind energy stations."},
    "titan-company": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "3452.90", "business_summary": "Lifestyle consumer company operating across jewelry, watches & wearables, and eyewear divisions."},
    "tata-motors": {"face_value_inr": 2, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY AUTO", "reference_price": "798.60", "business_summary": "Global automobile manufacturer producing commercial vehicles, passenger cars, electric vehicles, and luxury SUVs."},
    "asian-paints": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "2418.35", "business_summary": "Decorative and industrial coatings, waterproofing, and home decor manufacturer in the Consumer Durables / Paints vertical."},
    "power-grid": {"face_value_inr": 10, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "331.20", "business_summary": "Central transmission utility managing interstate high-voltage electric power transmission networks across India."},
    "bajaj-finserv": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX", "reference_price": "1675.40", "business_summary": "Financial services holding company spanning lending, life insurance, general insurance, and asset management."},
    "hcl-tech": {"face_value_inr": 2, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY IT", "reference_price": "1894.10", "business_summary": "Global IT services, engineering R&D, digital infrastructure, and enterprise software company."},
    "wipro": {"face_value_inr": 2, "index_membership": "NIFTY 50, NIFTY IT", "reference_price": "304.75", "business_summary": "Information technology, cloud transformation, cybersecurity, and business process services company."},
    "nestle-india": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY FMCG", "reference_price": "2246.50", "business_summary": "Food and beverage FMCG company producing milk products, nutrition, prepared dishes, and confectionery."},
    "tata-steel": {"face_value_inr": 1, "index_membership": "NIFTY 50, BSE SENSEX, NIFTY METAL", "reference_price": "149.85", "business_summary": "Integrated steel producer with mining, flat and long steel manufacturing, and downstream processing."},
    "jsw-steel": {"face_value_inr": 1, "index_membership": "NIFTY 50, NIFTY METAL", "reference_price": "992.30", "business_summary": "Integrated steel manufacturer producing flat and long steel products across Indian manufacturing complexes."},
    "coal-india": {"face_value_inr": 10, "index_membership": "NIFTY 50", "reference_price": "416.70", "business_summary": "Public-sector coal mining and production enterprise supplying thermal and coking coal to power and steel sectors."},
    "adani-ports": {"face_value_inr": 2, "index_membership": "NIFTY 50", "reference_price": "1264.80", "business_summary": "Commercial port operator and integrated logistics infrastructure company managing terminals across Indian coastlines."},
}


# ==============================================================================
# 3. Official Regulatory & Groww Platform Support Reference Documents (14 Docs)
# ==============================================================================
REGULATORY_AND_SUPPORT_DOCS: dict[str, dict[str, Any]] = {
    "src_reg_amfi_expense_ratio": {
        "structured_facts": {
            "direct_vs_regular": "Direct Plans carry a lower Total Expense Ratio (TER) because zero distributor commission or trail fee is charged.",
            "ter_deduction_mechanism": "TER is accrued on a daily basis before publishing the daily Net Asset Value (NAV).",
            "sebi_equity_ter_max_slab": "2.25% maximum base TER on the first Rs. 500 crore of daily net assets for open-ended equity schemes.",
        },
        "sections": [
            (
                "Total Expense Ratio (TER) Definition & Direct vs Regular Plans",
                (
                    "Under SEBI (Mutual Funds) Regulations and AMFI guidelines, the Total Expense Ratio (TER) represents "
                    "the annual recurring operating expenses charged by an Asset Management Company (AMC) to manage a mutual fund scheme. "
                    "Operating expenses include investment management fees, registrar and transfer agent (RTA) fees, custodian fees, trustee fees, "
                    "audit fees, and statutory investor education charges (2 basis points / 0.02% per annum). "
                    "TER is deducted proportionately on a daily basis from scheme assets, meaning the daily published AMFI NAV is always reported net of TER.\n\n"
                    "| Plan Category | Distributor Commission | Relative TER | NAV Series |\n"
                    "| :--- | :--- | :--- | :--- |\n"
                    "| Direct Plan | Nil (0.00% commission or trail fee) | Lower TER | Separate higher Direct Plan NAV |\n"
                    "| Regular Plan | Includes distributor commission & trail fees | Higher TER | Separate Regular Plan NAV |"
                ),
            ),
            (
                "SEBI Maximum Base TER AUM Slabs",
                (
                    "SEBI caps the maximum permissible base Total Expense Ratio based on daily net assets (AUM) of open-ended schemes:\n\n"
                    "| Daily Net Assets (AUM Slab) | Max Equity Oriented TER | Max Other Than Equity (Debt) TER |\n"
                    "| :--- | :--- | :--- |\n"
                    "| First Rs. 500 Crore | 2.25% | 2.00% |\n"
                    "| Next Rs. 250 Crore | 2.00% | 1.75% |\n"
                    "| Next Rs. 1,250 Crore | 1.75% | 1.50% |\n"
                    "| Next Rs. 3,000 Crore | 1.60% | 1.35% |\n"
                    "| Index Funds & ETFs (Flat Cap) | 1.00% | 1.00% |"
                ),
            ),
        ],
    },
    "src_reg_amfi_exit_load": {
        "structured_facts": {
            "stamp_duty_rate": "0.005% on all mutual fund purchases (lump sum, SIP, STP-in, dividend reinvestment) effective July 1, 2020; Nil on redemptions.",
            "equity_hybrid_cutoff": "3:00 PM IST (funds must be credited and realized in clearing house bank account before 3:00 PM IST for same-day closing NAV).",
            "liquid_overnight_purchase_cutoff": "1:30 PM IST (funds realized before 1:30 PM IST receive previous calendar day closing NAV).",
            "liquid_redemption_cutoff": "3:00 PM IST.",
            "fifo_rule": "Exit load and holding periods are calculated strictly on a First-In, First-Out (FIFO) basis per allotment date.",
        },
        "sections": [
            (
                "Mutual Fund Stamp Duty (0.005%) & Exit Load FIFO Rules",
                (
                    "As mandated by the Government of India, SEBI, and AMFI effective July 1, 2020, a statutory stamp duty of **0.005%** "
                    "of the net investment amount is deducted on all mutual fund unit purchases—including lump sum investments, Systematic Investment Plan (SIP) "
                    "installments, Systematic Transfer Plan (STP) inflows, and IDCW reinvestments. No stamp duty is charged on mutual fund redemptions or switches-out. "
                    "Exit load is a scheme-specific fee charged by AMCs when units are redeemed or switched out within the specified exit-load holding window. "
                    "For partial redemptions or multiple SIP installments, AMCs apply the **First-In, First-Out (FIFO)** rule so the earliest allotted units are redeemed first."
                ),
            ),
            (
                "AMFI NAV Cut-Off Timings & Realization of Funds",
                (
                    "Under SEBI/AMFI uniform NAV applicability rules, same-day closing NAV allotment depends on both order placement before the afternoon cut-off deadline "
                    "and actual credit/realization of funds in the clearing corporation (ICCL / NCL) or scheme bank account before the cut-off time:\n\n"
                    "| Transaction Type | AMFI Cut-Off Deadline (IST) | Applicable NAV Rule |\n"
                    "| :--- | :--- | :--- |\n"
                    "| Equity, Hybrid & Debt Fund Purchase / Switch-In | 3:00 PM IST | Same-day closing NAV if order placed and funds reach clearing house before 3:00 PM IST; otherwise next business day NAV |\n"
                    "| Liquid & Overnight Fund Purchase | 1:30 PM IST | Previous day closing NAV if funds are realized before 1:30 PM IST |\n"
                    "| Equity, Hybrid, Debt & Liquid Redemption / Switch-Out | 3:00 PM IST | Same-day closing NAV if valid redemption request is received before 3:00 PM IST |"
                ),
            ),
        ],
    },
    "src_reg_amfi_kyc": {
        "structured_facts": {
            "kyc_statuses": ["KYC Validated", "KYC Registered", "KYC On-Hold / Rejected"],
            "mandatory_requirement": "SEBI-compliant KRA / Central KYC (CKYC) verification is mandatory before investing in mutual funds.",
            "kyc_validated_benefit": "Investors with KYC Validated status (Aadhaar DigiLocker / XML verified with KRA) can invest seamlessly across all SEBI-registered AMCs.",
        },
        "sections": [
            (
                "Know Your Customer (KYC), KRA Statuses & Central KYC (CKYC) Norms",
                (
                    "Under SEBI and Prevention of Money Laundering (PMLA) regulations administered through AMFI and SEBI-registered KYC Registration Agencies "
                    "(CVL, CAMS KRA, Karvy/KFintech KRA, NDML, DotEx), every retail investor must complete one-time KYC verification using an officially valid document (OVD) "
                    "and verified Permanent Account Number linked with Aadhaar.\n\n"
                    "| KRA Status | Permitted Mutual Fund Transactions | Required Investor Action |\n"
                    "| :--- | :--- | :--- |\n"
                    "| KYC Validated | Unrestricted lump sum, SIP, and new AMC folio investments across all mutual funds | None (Fully verified via Aadhaar OVD + mobile/email validation) |\n"
                    "| KYC Registered | Allowed in existing folios; new AMC onboarding may require OVD re-confirmation | Upgrade to KYC Validated via Aadhaar DigiLocker e-KYC |\n"
                    "| KYC On-Hold / Deficient | Fresh purchases and upcoming SIP installments are blocked by RTAs/KRAs | Complete Re-KYC mobile/email/Aadhaar validation on KRA or platform portal |"
                ),
            ),
        ],
    },
    "src_reg_amfi_faqs": {
        "structured_facts": {
            "equity_ltcg_holding": "More than 12 months for equity-oriented mutual funds (>=65% domestic equity).",
            "elss_80c_lockin": "3 years statutory lock-in per installment for Equity Linked Savings Schemes (ELSS).",
            "sip_flexibility": "SIP installments can be paused, stopped, or modified; skipping an AMC SIP itself carries no AMC penalty, though bank NACH bounce charges may apply if unfunded.",
        },
        "sections": [
            (
                "AMFI Frequently Asked Questions: SIPs, ELSS Lock-In & Mutual Fund Taxation Rules",
                (
                    "A Systematic Investment Plan (SIP) allows investors to invest a fixed rupee amount at regular intervals (monthly, weekly, or quarterly) "
                    "into a mutual fund scheme, with each SIP installment treated as a distinct unit allotment for exit load, lock-in, and capital gains holding period purposes. "
                    "In Equity Linked Savings Schemes (ELSS) under Section 80C of the Income Tax Act, each SIP or lump sum allotment carries a mandatory **3-year (36-month) statutory lock-in period** "
                    "from its specific allotment date. For capital gains classification on equity-oriented mutual funds (schemes holding >=65% domestic equity), units held for **more than 12 months** "
                    "qualify as Long-Term Capital Gains (LTCG), whereas units redeemed within 12 months are classified as Short-Term Capital Gains (STCG)."
                ),
            ),
        ],
    },
    "src_reg_amfi_riskometer": {
        "structured_facts": {
            "riskometer_levels": ["Low", "Low to Moderate", "Moderate", "Moderately High", "High", "Very High"],
            "evaluation_frequency": "Evaluated monthly by AMCs based on portfolio credit risk, interest-rate duration, volatility, and liquidity.",
            "investor_education_note": "Mutual fund investments are subject to market risks; investors must review the Scheme Information Document (SID) and Key Information Memorandum (KIM).",
        },
        "sections": [
            (
                "AMFI Mutual Funds Sahi Hai: 6-Level SEBI Riskometer & Scheme Categorization",
                (
                    "SEBI mandates a standardized **6-level Product Labeling Riskometer** on every mutual fund scheme: "
                    "**Low**, **Low to Moderate**, **Moderate**, **Moderately High**, **High**, and **Very High**. "
                    "AMCs recalculate each scheme's Riskometer monthly based on underlying portfolio market capitalization, volatility, liquidity, modified duration, and credit quality. "
                    "Per SEBI scheme categorization rules, Large Cap funds invest at least 80% in top 1–100 stocks by full market cap, Mid Cap funds invest at least 65% in stocks ranked 101–250, "
                    "Small Cap funds invest at least 65% in stocks ranked 251st and beyond, and Flexi Cap funds invest at least 65% in equities dynamically across large, mid, and small caps. "
                    "Official AMFI investor education does not recommend specific funds; investors should match objective scheme facts in the SID/KIM to their independent financial horizon."
                ),
            ),
        ],
    },
    "src_reg_sebi_investor_education": {
        "structured_facts": {
            "charter_scope": "SEBI Mutual Fund Investor Charter defines investor rights, disclosure timelines, grievance redressal via SCORES, and facts-only intermediary conduct.",
            "unregistered_advice_prohibition": "Only SEBI-Registered Investment Advisers (RIAs) may provide personalized investment advice or buy/sell recommendations.",
        },
        "sections": [
            (
                "SEBI Mutual Fund Investor Charter & Prohibition on Unregistered Investment Advice",
                (
                    "The Securities and Exchange Board of India (SEBI) Mutual Fund Investor Charter establishes transparent disclosure standards for Net Asset Values (published daily by 11:00 PM IST "
                    "for standard schemes), monthly portfolio disclosures within 10 days of month-end, and standardized grievance resolution through SEBI SCORES 2.0 and SMART ODR. "
                    "Under SEBI (Investment Advisers) Regulations, execution-only platforms and customer support desks are strictly prohibited from offering buy/sell/hold recommendations, "
                    "comparing scheme performance to declare a winner, or projecting guaranteed/expected future returns. Investors should consult official Scheme Information Documents (SID), "
                    "Key Information Memoranda (KIM), or a SEBI-Registered Investment Adviser (RIA) before making investment decisions."
                ),
            ),
        ],
    },
    "src_reg_sebi_settlement_t1": {
        "structured_facts": {
            "equity_settlement_cycle": "T+1 rolling settlement across NSE and BSE equity cash segments.",
            "monday_purchase_credit": "Delivery shares bought on Monday (T) are credited to the investor's CDSL/NSDL demat depository account by Tuesday evening (T+1 working day).",
            "ipo_asba_rule": "IPO retail applications use ASBA / UPI mandate fund blocking; funds remain in the investor's bank account until allotment.",
        },
        "sections": [
            (
                "SEBI Secondary Market T+1 Rolling Settlement & IPO ASBA Guidelines",
                (
                    "All equity cash-market delivery trades on NSE and BSE settle under SEBI's mandatory **T+1 rolling settlement cycle** (Trade Date plus 1 working day, excluding Saturdays, Sundays, "
                    "and exchange clearing holidays). When an investor buys delivery shares on Monday (`T`), clearing corporations settle obligations and credit the shares directly into the investor's "
                    "CDSL or NSDL demat account on **Tuesday (`T+1` working day)**. Similarly, sale proceeds from equity delivery sells settle on `T+1` working day. "
                    "For Initial Public Offerings (IPOs), SEBI mandates **Application Supported by Blocked Amount (ASBA)** via bank netbanking or UPI 2.0/3.0 mandates (up to Rs. 5 lakh for retail investors), "
                    "where application money remains blocked in the investor's bank account and is debited only upon confirmed share allotment, with automatic mandate release on non-allotment."
                ),
            ),
        ],
    },
    "src_groww_help_kyc": {
        "structured_facts": {
            "rekyc_resolution_path": "Groww App -> Profile -> Account Details -> KYC Status -> Complete Re-KYC via DigiLocker Aadhaar e-Sign & OTP verification.",
            "kra_sync_timeline": "2 to 5 working days for KRA/CAMS/KFintech status update from On-Hold to KYC Validated.",
            "sip_impact": "While KRA status is On-Hold, exchanges and RTAs reject fresh lump sum and SIP orders until Re-KYC validation completes.",
        },
        "sections": [
            (
                "Groww Help Center: Fixing Stuck KYC, KRA On-Hold Status & Blocked SIPs",
                (
                    "If your KYC verification or Re-KYC is stuck on Groww and blocking SIP installments, check your KRA status under **Profile -> Account Details -> KYC Verification**. "
                    "Under SEBI KRA rules, if mobile, email, or Aadhaar OVD validation is marked `On-Hold` at CVL, CAMS, KFintech, or NDML KRA, mutual fund RTAs automatically block SIP and lump sum orders. "
                    "To resolve a stuck KYC or Re-KYC on Groww: (1) open the **Complete Re-KYC** banner in the Groww app, (2) fetch your Aadhaar XML seamlessly via **DigiLocker**, "
                    "(3) verify your registered mobile and email on the KRA link sent via SMS, and (4) complete Aadhaar e-Sign. "
                    "Once submitted, KRAs update the status to **KYC Validated within 2 to 5 working days**, after which upcoming SIP installments resume automatically."
                ),
            ),
        ],
    },
    "src_groww_help_onboarding": {
        "structured_facts": {
            "activation_timeline": "24 to 48 working hours after completing paperless Video KYC / Aadhaar e-Sign verification.",
            "account_opening_fee": "Rs. 0 account opening fee and Rs. 0 Annual Maintenance Charge (AMC) on Groww Demat & Mutual Fund accounts.",
            "depository": "Groww is a SEBI-registered stockbroker and Depository Participant (DP) affiliated with CDSL.",
        },
        "sections": [
            (
                "Groww Help Center: Demat & Mutual Fund Account Opening & Activation Timeline",
                (
                    "Opening a Direct Mutual Fund and CDSL Demat trading account on Groww is 100% paperless and carries **Rs. 0 account opening fee** and **Rs. 0 Annual Maintenance Charges (AMC)**. "
                    "Onboarding steps include mobile/email verification, Permanent Account Number validation, DigiLocker Aadhaar fetch, bank penny-drop verification, in-app selfie/Video KYC, "
                    "and Aadhaar e-Sign of the CDSL account opening form. After completing Video KYC and e-Sign, exchange (NSE/BSE), CDSL depository, and KRA verification typically takes "
                    "**24 to 48 working hours** (excluding weekends and market holidays) before the Demat account becomes active for stock and IPO orders."
                ),
            ),
        ],
    },
    "src_groww_help_payments_sip": {
        "structured_facts": {
            "upi_autopay_setup": "Groww App -> Profile -> Bank & Autopay -> Setup Autopay via UPI Autopay (instant up to Rs. 1,00,000) or Netbanking/Debit Card e-Mandate.",
            "order_in_progress_timeline": "After bank debit before 3:00 PM IST cut-off, ICCL/RTA unit allotment updates on the Groww dashboard within T+1 to T+2 working days.",
            "cutoff_note": "Funds must reach the clearing corporation (ICCL) before the AMFI cut-off time (3:00 PM IST for equity/hybrid) for same-day NAV.",
        },
        "sections": [
            (
                "Groww Help Center: UPI Autopay Mandate Setup & Order-in-Progress After Bank Debit",
                (
                    "To set up a monthly SIP Autopay mandate on Groww, navigate to **Profile -> Bank & Autopay -> Add Autopay** and authorize either **UPI Autopay** "
                    "(activated instantly via your UPI app PIN for SIP mandates up to Rs. 1,00,000) or **Netbanking / Debit Card e-NACH Autopay** (activated within 2 to 4 working days). "
                    "If your bank account was debited for a mutual fund order yet the Groww dashboard still shows **Order in Progress**, no action is required: "
                    "after bank debit, funds are settled through the Indian Clearing Corporation Limited (ICCL) to the AMC, and the Registrar (CAMS/KFintech) generates unit allotment "
                    "on **T+1 to T+2 working days** using the applicable NAV based on when ICCL realized the funds relative to the 3:00 PM IST cut-off."
                ),
            ),
        ],
    },
    "src_groww_help_withdrawals": {
        "structured_facts": {
            "liquid_payout": "T+1 working day",
            "debt_payout": "T+1 to T+2 working days",
            "equity_hybrid_payout": "T+2 working days (up to T+3 working days if holiday intervenes)",
            "international_fof_payout": "T+3 to T+5 working days",
            "payout_destination": "Credited directly by the AMC/RTA via NEFT/RTGS to the investor's primary verified bank account.",
        },
        "sections": [
            (
                "Groww Help Center: Mutual Fund Redemption Settlement Timelines (T+1 / T+2) & Wallet Withdrawals",
                (
                    "Mutual fund redemption payouts on Groww are transferred directly by the Asset Management Company (AMC) to your registered primary bank account according to SEBI/AMFI "
                    "standard settlement timelines (counted in business working days excluding Saturdays, Sundays, and bank/market holidays):\n\n"
                    "| Mutual Fund Scheme Category | Redemption Cut-Off (IST) | Standard Bank Credit Timeline |\n"
                    "| :--- | :--- | :--- |\n"
                    "| Liquid & Overnight Funds | 3:00 PM IST | T+1 working day |\n"
                    "| Domestic Equity, Hybrid & Index Funds | 3:00 PM IST | T+2 working days |\n"
                    "| Debt Mutual Funds | 3:00 PM IST | T+1 to T+2 working days |\n"
                    "| International / Overseas FoF Schemes | 3:00 PM IST | T+3 to T+5 working days |\n\n"
                    "If a redemption is placed after 3:00 PM IST or on a weekend, `T` shifts to the next market working day. Groww Stocks Wallet balance withdrawals placed before evening cut-off "
                    "credit to your linked bank account within 1 working day once unsettled `T+1` sale proceeds have cleared."
                ),
            ),
        ],
    },
    "src_groww_help_statements": {
        "structured_facts": {
            "navigation_path": "Groww App / Web -> Profile (top-right) -> Reports -> Mutual Funds / Stocks -> Capital Gains Statement or ELSS Tax Proof.",
            "available_reports": [
                "Mutual Fund Capital Gains Statement (STCG & LTCG by Financial Year)",
                "Stocks & F&O Tax P&L Report",
                "ELSS Section 80C Investment Proof Statement",
                "Holding Statement & CDSL Consolidated Account Statement (CAS)",
            ],
        },
        "sections": [
            (
                "Groww Help Center: Downloading Capital Gains Tax Statements, ELSS Proofs & CAS",
                (
                    "Investors can download official tax-filing and portfolio statements anytime inside the Groww app or web portal by navigating to "
                    "**Profile -> Reports** and selecting the relevant financial year (e.g., FY 2025-26 or custom date range). "
                    "Available instant downloads (in Excel `.xlsx` and PDF formats) include: (1) **Mutual Fund Capital Gains Statement** detailing Short-Term (STCG) and Long-Term (LTCG) gains "
                    "with grandfathering and FIFO allotment dates, (2) **Stocks Profit & Loss / Tax Report**, (3) **ELSS Tax Saving Investment Proof** for Section 80C declarations, "
                    "and (4) **Portfolio Holdings & Transaction Statements**. Investors can also request an across-platform **Consolidated Account Statement (CAS)** from CAMS/KFintech or CDSL."
                ),
            ),
        ],
    },
    "src_groww_help_pricing": {
        "structured_facts": {
            "direct_mf_commission": "Rs. 0 (0% commission; Direct Plans only on Groww)",
            "account_amc": "Rs. 0 account opening and Rs. 0 Demat AMC",
            "equity_delivery_brokerage": "Rs. 20 or 0.1% per executed order (whichever is lower), minimum Rs. 5",
            "dp_charge_delivery_sell": "CDSL Depository Participant (DP) charge of Rs. 20 (Rs. 16.50 Groww + Rs. 3.50 CDSL depository fee) + 18% GST per scrip per day on delivery sell orders only (Rs. 0 on buy orders and Rs. 0 if sell value < Rs. 100).",
        },
        "sections": [
            (
                "Groww Official Pricing: Zero-Commission Direct Mutual Funds, Equity Brokerage & CDSL DP Charges",
                (
                    "Groww offers **100% Direct-Plan Mutual Funds with Rs. 0 platform fee and 0% distributor commission**, along with **Rs. 0 Demat account opening and Rs. 0 Annual Maintenance Charge (AMC)**.\n\n"
                    "| Segment / Charge Head | Official Groww Fee Schedule |\n"
                    "| :--- | :--- |\n"
                    "| Direct Mutual Fund Purchase / SIP / Redemption | Rs. 0 (Zero commission; only statutory 0.005% stamp duty & scheme TER/exit load apply) |\n"
                    "| Demat Account Opening & Annual Maintenance (AMC) | Rs. 0 |\n"
                    "| Equity Delivery & Intraday Brokerage | Lower of Rs. 20 or 0.1% per executed order (minimum Rs. 5) + statutory STT/GST |\n"
                    "| Depository Participant (DP) Charge on Equity Delivery Sell | Rs. 20 per company (ISIN) per day (Rs. 16.50 Groww DP + Rs. 3.50 CDSL) + 18% GST; waived if sell value is under Rs. 100; Nil on buy or intraday trades |"
                ),
            ),
        ],
    },
    "src_groww_help_stocks_ipo": {
        "structured_facts": {
            "delivery_credit": "T+1 working day to CDSL Demat account",
            "ipo_upi_limit": "Up to Rs. 5,00,000 for Retail Individual Investors via UPI ASBA mandate",
            "market_hours": "9:15 AM IST to 3:30 PM IST (Monday to Friday, excluding NSE/BSE holidays)",
        },
        "sections": [
            (
                "Groww Help Center: Equity Order Execution, T+1 Delivery Credit & IPO UPI Mandates",
                (
                    "Equity trading on Groww executes directly on NSE and BSE during standard cash market hours (**9:15 AM IST to 3:30 PM IST**, Monday to Friday, excluding exchange holidays). "
                    "Delivery buy orders settle on **T+1 working day**, crediting shares to your CDSL Demat account by the next business evening. "
                    "To sell delivery holdings from your CDSL Demat account without POA, verify your one-time daily **CDSL TPIN and OTP authorization** before placing the sell order. "
                    "For Mainboard and SME IPO applications on Groww, enter your bid lots and approve the **UPI ASBA mandate request** inside your UPI app before **5:00 PM IST on the IPO closing date**; "
                    "funds remain blocked in your bank account until allotment and release automatically if shares are not allotted."
                ),
            ),
        ],
    },
}
