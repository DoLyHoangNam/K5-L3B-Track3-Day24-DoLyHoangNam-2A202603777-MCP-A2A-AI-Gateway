"""In-process tests for Bonus 1 (MCP Apps `case-review` server)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from mcp import Client

from advanced.mcp_apps.server import REVIEW_UI_URI, create_case_review_server


def _seed_case(tmp_path: Path) -> tuple[Path, Path, Path]:
    outputs_dir = tmp_path / "outputs"
    outputs_dir.mkdir()
    traces_path = tmp_path / "traces" / "trace.jsonl"
    traces_path.parent.mkdir()
    flags_path = tmp_path / "review" / "flags.jsonl"

    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": "L3A_MOCK_021",
        "assessment": {
            "primary_issue": "late_delivery_logistics",
            "case_status": "action_required",
            "confidence": 0.96,
        },
        "affected_entities": {
            "order_ids": ["be8e82214fcaada34c6b645f54e20737"],
            "item_ids": ["be8e82214fcaada34c6b645f54e20737#1"],
            "seller_ids": ["f214d28e8d8e3ef068748498ccc2f813"],
            "payment_references": [],
            "shipment_ids": ["shp_e7b02ba14ca27a5b"],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CARRIER_TRANSIT_DELAY", "rank": 1}],
            "responsible_parties": [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}],
        },
        "evidence_refs": [
            "ev_MOCK_1111111111111111111111111111",
            "ev_MOCK_2222222222222222222222222222",
        ],
        "data_conflicts": [
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            }
        ],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 14.1,
            "refund_lines": [
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": 14.1,
                    "entity_id": "be8e82214fcaada34c6b645f54e20737",
                }
            ],
        },
        "resolution_actions": ["REFUND_FREIGHT"],
    }
    (outputs_dir / "L3A_MOCK_021.json").write_text(json.dumps(output), encoding="utf-8")

    # Only the first evidence_ref has a matching tool_result_consumed event
    trace_events = [
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_1111111111111111",
            "case_id": "L3A_MOCK_021",
            "event_type": "task_assigned",
            "occurred_at": "2026-12-10T09:00:00Z",
            "actor": "coordinator",
            "target": "order-agent",
            "decision_code": "LOOKUP_ORDER",
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_2222222222222222",
            "case_id": "L3A_MOCK_021",
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T09:00:01Z",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": ["ev_MOCK_1111111111111111111111111111"],
        },
    ]
    traces_path.write_text(
        "\n".join(json.dumps(e) for e in trace_events) + "\n", encoding="utf-8"
    )
    return outputs_dir, traces_path, flags_path


def test_mcp_apps_tools_and_html_resource(tmp_path: Path) -> None:
    out_dir, tr_path, fl_path = _seed_case(tmp_path)
    server = create_case_review_server(
        outputs_dir=out_dir, traces_path=tr_path, flags_path=fl_path
    )

    async def _run() -> None:
        async with Client(server) as client:
            tools_res = await client.list_tools()
            tools = {t.name: t for t in tools_res.tools}
            assert "review_case" in tools
            assert "flag_case" in tools
            assert "list_cases" in tools
            assert "list_flagged" in tools

            review_meta = (tools["review_case"].meta or {}).get("ui", {})
            assert review_meta.get("resourceUri") == REVIEW_UI_URI

            flag_meta = (tools["flag_case"].meta or {}).get("ui", {})
            assert flag_meta.get("visibility") == ["app"]

            res = await client.read_resource(REVIEW_UI_URI)
            assert len(res.contents) == 1
            item = res.contents[0]
            assert item.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in item.text
            assert "innerHTML" not in item.text

    asyncio.run(_run())


def test_review_case_detects_unlinked_evidence_and_rejects_traversal(tmp_path: Path) -> None:
    out_dir, tr_path, fl_path = _seed_case(tmp_path)
    server = create_case_review_server(
        outputs_dir=out_dir, traces_path=tr_path, flags_path=fl_path
    )

    async def _run() -> None:
        async with Client(server) as client:
            res = await client.call_tool("review_case", {"case_id": "L3A_MOCK_021"})
            assert not res.is_error
            sc = res.structured_content
            assert sc is not None
            assert sc["case_id"] == "L3A_MOCK_021"
            assert sc["unlinked_evidence_count"] == 1

            by_ref = {r["evidence_ref"]: r for r in sc["evidence_refs"]}
            assert by_ref["ev_MOCK_1111111111111111111111111111"]["linked"] is True
            assert by_ref["ev_MOCK_1111111111111111111111111111"]["consumed_by"] == "order-agent"
            assert by_ref["ev_MOCK_2222222222222222222222222222"]["linked"] is False
            assert by_ref["ev_MOCK_2222222222222222222222222222"]["consumed_by"] == "không liên kết"

            # Path traversal must be rejected
            bad = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error

    asyncio.run(_run())


def test_flag_case_is_idempotent_and_validates_inputs(tmp_path: Path) -> None:
    out_dir, tr_path, fl_path = _seed_case(tmp_path)
    server = create_case_review_server(
        outputs_dir=out_dir, traces_path=tr_path, flags_path=fl_path
    )

    async def _run() -> None:
        async with Client(server) as client:
            first = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_021", "reason_code": "DATA_CONFLICT_REVIEW"}
            )
            assert not first.is_error
            assert first.structured_content["already_flagged"] is False

            second = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_021", "reason_code": "DATA_CONFLICT_REVIEW"}
            )
            assert not second.is_error
            assert second.structured_content["already_flagged"] is True

            lines = fl_path.read_text(encoding="utf-8").strip().splitlines()
            assert len(lines) == 1

            bad_reason = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_021", "reason_code": "bad lowercase"}
            )
            assert bad_reason.is_error

            flagged = await client.call_tool("list_flagged", {})
            assert not flagged.is_error
            assert "L3A_MOCK_021" in flagged.content[0].text

    asyncio.run(_run())
