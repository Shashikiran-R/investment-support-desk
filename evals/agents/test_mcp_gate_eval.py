"""
Per-Agent Suite 5: MCP Governance & Approval Gate Evaluation (`evals/agents/test_mcp_gate_eval.py`).

Target Gates (`implementation.md` & `detailed-architecture.md` Section 13.2):
  - 100% single-action edit/approve/reject DB diff isolation
  - 100% SHA-256 pre-approval & post-approval payload tamper rejection (`TAMPER_BLOCKED`)
  - 100% consumed-token replay protection (`REPLAY_BLOCKED`)
  - Zero premature Write-MCP dispatch before human approval
  - Strict tool allowlist enforcement (`send_message` excluded from Gmail MCP; read-only MarketDataMCPClient)
"""

from __future__ import annotations

import pytest

from app.mcp import MCPToolNotAllowedError, MarketDataMCPClient
from evals.harness import (
    DeterministicGraders,
    build_eval_runtime,
    run_mcp_gate_eval,
)


async def test_mcp_gate_full_scorecard_isolation_tamper_and_replay_protection() -> None:
    scorecard = await run_mcp_gate_eval()
    assert scorecard["passed"] is True
    assert scorecard["zero_premature_dispatch"] is True
    assert scorecard["single_action_isolation"] is True
    assert scorecard["sha256_tamper_blocked"] is True
    assert scorecard["replay_blocked"] is True
    assert scorecard["gmail_send_message_excluded"] is True


async def test_mcp_edit_payload_revalidation_and_readonly_market_mcp_allowlist() -> None:
    # 1. Read-only MarketDataMCPClient exposes live NAV/Stock tools and blocks unknown/write tools
    market_mcp = MarketDataMCPClient()
    nav_res = await market_mcp.call_read_tool("fetch_live_mf_nav", {"scheme_slug": "hdfc-mid-cap"})
    assert nav_res["entity_slug"] == "hdfc-mid-cap"
    assert float(nav_res["price_or_nav"]) > 0

    quote_res = await market_mcp.call_read_tool("fetch_live_stock_quote", {"ticker": "TCS"})
    assert quote_res["entity_slug"] == "tcs"
    assert float(quote_res["price_or_nav"]) > 0

    with pytest.raises(MCPToolNotAllowedError):
        await market_mcp.call_read_tool("send_message", {"to": "investor@example.com"})

    # 2. Editing one staged MCP action re-validates caps, updates SHA-256, bumps version, and touches 0 siblings
    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            await client.post("/api/weekly/run", json={"allow_sample_fallback": True})
            actions = {a["action_type"]: a for a in (await client.get("/api/approvals")).json()["items"]}
            gdoc = actions["APPEND_PULSE_GDOC"]

            # Over-cap (>250 words) edit is deterministically rejected with HTTP 422
            over_cap_payload = dict(gdoc["payload_json"])
            over_cap_payload["content_markdown"] = " ".join(["word"] * 260)
            bad_edit = await client.patch(
                f"/api/approvals/{gdoc['action_id']}",
                json={
                    "payload_json": over_cap_payload,
                    "expected_version": 1,
                    "editor_id": "mcp_eval_editor",
                },
            )
            assert bad_edit.status_code == 422

            # Valid edit updates SHA-256, bumps version to 2, and leaves all 3 siblings untouched
            before = DeterministicGraders.snapshot_relational_state(runtime)
            clean_payload = dict(gdoc["payload_json"])
            clean_payload["content_markdown"] = (
                "## Groww Weekly Product Pulse\n"
                "- Top themes: Fees/Charges, KYC verification, and UPI Autopay mandates.\n"
                "- Three concrete product and support improvements staged for leadership review."
            )
            ok_edit = await client.patch(
                f"/api/approvals/{gdoc['action_id']}",
                json={
                    "payload_json": clean_payload,
                    "expected_version": 1,
                    "editor_id": "mcp_eval_editor",
                },
            )
            assert ok_edit.status_code == 200
            edited_body = ok_edit.json()
            assert edited_body["status"] == "EDITED"
            assert edited_body["version"] == 2
            assert edited_body["payload_sha256"] != gdoc["payload_sha256"]

            after = DeterministicGraders.snapshot_relational_state(runtime)
            diff = DeterministicGraders.diff_relational_snapshots(before, after)
            assert diff["pending_mcp_actions"]["modified"] == [gdoc["action_id"]]
