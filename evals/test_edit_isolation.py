"""
Mandatory End-to-End Check 2: Correctness of Edits & State-Diff Isolation (`evals/test_edit_isolation.py`).

Verifies (`problemStatement.md` Check 2 & `detailed-architecture.md` Section 13.3):
  1. Isolated Draft Edit: editing `draft_A` via `PATCH /api/drafts/{draft_A}` mutates ONLY `draft_A`
     (plus 1 audit row in `draft_revisions`) and leaves all sibling queue items & staged MCP actions
     byte-for-byte unchanged.
  2. Isolated Single-Action MCP Approval: with `APPEND_PULSE_GDOC` and `DRAFT_PULSE_GMAIL` (plus the 2
     explainer actions) staged, approving `APPEND_PULSE_GDOC` executes ONLY the Google Docs append
     (`status == EXECUTED`, 1 GDoc call) while leaving `DRAFT_PULSE_GMAIL` strictly `STAGED` (0 Gmail calls).
  3. Isolated Rejection: rejecting `draft_B` via `POST /api/drafts/{draft_B}/reject` (and rejecting a
     single staged MCP action via `POST /api/approvals/{action_id}/reject`) mutates ONLY that target row.
  4. Live PostgreSQL Table-Diff Proof (executed automatically whenever PostgreSQL is reachable).
"""

from __future__ import annotations

import uuid

import pytest

from evals.harness import (
    DeterministicGraders,
    build_eval_runtime,
    is_postgres_reachable,
    run_edit_isolation_eval,
)


async def test_e2e_edit_approval_and_rejection_full_table_diff_isolation() -> None:
    report = await run_edit_isolation_eval()
    assert report["passed"] is True
    assert report["isolated_draft_edit"]["passed"] is True
    assert len(report["isolated_draft_edit"]["mutated_reply_drafts"]) == 1
    assert report["isolated_draft_edit"]["added_draft_revisions"] == 1
    assert report["isolated_draft_edit"]["mutated_mcp_actions"] == []

    assert report["isolated_mcp_approval"]["passed"] is True
    assert len(report["isolated_mcp_approval"]["mutated_mcp_actions"]) == 1
    assert report["isolated_mcp_approval"]["gmail_sibling_status"] == "STAGED"
    assert report["isolated_mcp_approval"]["gdocs_mcp_calls"] == 1
    assert report["isolated_mcp_approval"]["gmail_mcp_calls"] == 0

    assert report["isolated_draft_rejection"]["passed"] is True
    assert len(report["isolated_draft_rejection"]["mutated_reply_drafts"]) == 1
    assert report["isolated_draft_rejection"]["mutated_mcp_actions"] == []


async def test_e2e_mcp_action_rejection_and_edit_leave_siblings_untouched() -> None:
    with build_eval_runtime() as runtime:
        async with runtime.async_http_client() as client:
            await client.post("/api/weekly/run", json={"allow_sample_fallback": True})
            actions = {a["action_type"]: a for a in (await client.get("/api/approvals")).json()["items"]}
            assert len(actions) == 4

            gmail_act = actions["DRAFT_PULSE_GMAIL"]
            before = DeterministicGraders.snapshot_relational_state(runtime)

            rej_resp = await client.post(
                f"/api/approvals/{gmail_act['action_id']}/reject",
                json={"expected_version": gmail_act["version"], "reviewer_id": "ops_reject_auditor"},
            )
            assert rej_resp.status_code == 200
            assert rej_resp.json()["status"] == "REJECTED"

            after = DeterministicGraders.snapshot_relational_state(runtime)
            diff = DeterministicGraders.diff_relational_snapshots(before, after)

            assert diff["pending_mcp_actions"]["modified"] == [gmail_act["action_id"]]
            assert diff["pending_mcp_actions"]["added"] == []
            assert diff["pending_mcp_actions"]["removed"] == []
            for sib_type in ("APPEND_PULSE_GDOC", "APPEND_EXPLAINER_GDOC", "PUBLISH_CANONICAL_EXPLAINER"):
                sib_id = actions[sib_type]["action_id"]
                assert after["pending_mcp_actions"][sib_id] == before["pending_mcp_actions"][sib_id]
                assert after["pending_mcp_actions"][sib_id]["status"] == "STAGED"


@pytest.mark.skipif(not is_postgres_reachable(), reason="Live PostgreSQL not reachable from current sandbox")
async def test_e2e_live_postgres_table_snapshot_diff_isolation() -> None:
    from sqlalchemy import delete
    from app.db.models import InvestorQuestion
    from app.db.session import get_async_session_factory

    created_qids: list[uuid.UUID] = []
    session_factory = get_async_session_factory()
    try:
        with build_eval_runtime(use_live_postgres=True) as runtime:
            async with runtime.async_http_client() as client:
                r_a = (await client.post("/api/questions", json={"question": "What is the exit load of HDFC Mid-Cap Opportunities Fund?"})).json()
                r_b = (await client.post("/api/questions", json={"question": "What is the SEBI stamp duty on mutual fund purchases?"})).json()
                created_qids.extend([uuid.UUID(r_a["question_id"]), uuid.UUID(r_b["question_id"])])

                pg_before = DeterministicGraders.snapshot_live_postgres_tables()
                assert pg_before is not None

                patch_r = await client.patch(
                    f"/api/drafts/{r_a['draft_id']}",
                    json={
                        "draft_text": "HDFC Mid-Cap Opportunities Fund charges 1.00% exit load within 1 year of allotment.",
                        "expected_version": 1,
                        "editor_id": "pg_isolation_eval",
                    },
                )
                assert patch_r.status_code == 200

                pg_after = DeterministicGraders.snapshot_live_postgres_tables()
                assert pg_after is not None
                pg_diff = DeterministicGraders.diff_relational_snapshots(pg_before, pg_after)
                assert pg_diff["reply_drafts"]["modified"] == [r_a["draft_id"]]
                assert pg_after["reply_drafts"][r_b["draft_id"]] == pg_before["reply_drafts"][r_b["draft_id"]]
    finally:
        async with session_factory() as session:
            if created_qids:
                await session.execute(delete(InvestorQuestion).where(InvestorQuestion.id.in_(created_qids)))
                await session.commit()
