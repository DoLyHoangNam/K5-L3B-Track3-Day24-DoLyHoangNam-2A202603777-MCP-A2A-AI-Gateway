"""Tests for Bonus 2 (AG-UI SSE event ordering, state patching, follow-up chat, error handling)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from advanced.ag_ui.app import create_agui_app
from student_agent.resilience import ResilientGateway


class _FakeEvidenceSource:
    """In-memory mock EvidenceSource for offline AG-UI protocol tests."""

    async def list_tools(self) -> list[str]:
        return ["get_order", "get_payments", "get_policy"]

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        if tool_name == "get_order":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_1111111111111111111111111111",
                "domain": "order",
                "data": {
                    "order_id": arguments["order_id"],
                    "order_status": "canceled",
                    "found": True,
                },
            }
        if tool_name == "get_payments":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_2222222222222222222222222222",
                "domain": "payment",
                "data": {
                    "order_id": arguments["order_id"],
                    "found": True,
                    "payments": [
                        {
                            "payment_reference": "pay_abc123",
                            "authorization_id": "auth_xyz",
                            "payment_value": 187.67,
                            "status": "captured",
                        }
                    ],
                },
            }
        if tool_name == "get_policy":
            return {
                "schema_version": "day24-mcp-evidence-v1",
                "evidence_ref": "ev_MOCK_3333333333333333333333333333",
                "domain": "policy",
                "data": {
                    "topic": arguments["topic"],
                    "canceled_or_unavailable_after_payment": "Refund full captured amount.",
                },
            }
        raise ValueError(f"Unexpected tool: {tool_name}")


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _seed_input(tmp_path: Path) -> Path:
    in_dir = tmp_path / "inputs"
    in_dir.mkdir()
    case = {
        "case_id": "L3A_MOCK_003",
        "channel": "web_form",
        "received_at": "2017-04-20T11:23:01Z",
        "customer_id": "cust_001",
        "referenced_order_ids": ["2c8740f9df6d253c15dc035eba80ebed"],
        "customer_message": "My order 2c8740f9df6d253c15dc035eba80ebed was canceled but I was still charged R$ 187.67. Please refund me.",
    }
    (in_dir / "L3A_MOCK_003.json").write_text(json.dumps(case), encoding="utf-8")
    return in_dir


def _apply_json_patch(state: dict[str, Any], ops: list[dict[str, Any]]) -> None:
    for op in ops:
        if op["op"] == "add" and op["path"] == "/timeline/-":
            state["timeline"].append(op["value"])
        elif op["op"] == "replace" and op["path"] == "/output":
            state["output"] = op["value"]
        elif op["op"] == "replace" and op["path"] == "/status":
            state["status"] = op["value"]


def test_agui_event_ordering_state_patch_and_followup_chat(tmp_path: Path) -> None:
    in_dir = _seed_input(tmp_path)
    app = create_agui_app(
        inputs_dir=in_dir,
        agui_trace_path=tmp_path / "traces" / "agui-trace.jsonl",
        gateway_factory=lambda: ResilientGateway(_FakeEvidenceSource()),
    )
    client = TestClient(app)

    # 1. Run investigation
    resp = client.post(
        "/agui",
        json={
            "threadId": "thr_test_1",
            "runId": "run_1",
            "state": {},
            "messages": [{"id": "u1", "role": "user", "content": "Điều tra L3A_MOCK_003"}],
            "tools": [],
            "context": [],
            "forwardedProps": {"case_id": "L3A_MOCK_003", "investigate": True},
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)

    # Ordering: RUN_STARTED first, RUN_FINISHED last, no RUN_ERROR
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    assert all(e["type"] != "RUN_ERROR" for e in events)

    # Tool call lifecycle: every toolCallId has START -> ARGS -> END -> RESULT
    tc_seq: dict[str, list[str]] = {}
    for e in events:
        if e["type"].startswith("TOOL_CALL_"):
            tc_seq.setdefault(e["toolCallId"], []).append(e["type"])
    assert len(tc_seq) == 3
    for seq in tc_seq.values():
        assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]

    # Step lifecycle: every STEP_STARTED matches a STEP_FINISHED
    started_steps = [e["stepName"] for e in events if e["type"] == "STEP_STARTED"]
    finished_steps = [e["stepName"] for e in events if e["type"] == "STEP_FINISHED"]
    assert started_steps == finished_steps
    assert len(started_steps) == 3

    # Text message lifecycle: START -> CONTENT+ -> END with same messageId
    msg_seq: dict[str, list[str]] = {}
    for e in events:
        if e["type"].startswith("TEXT_MESSAGE_"):
            msg_seq.setdefault(e["messageId"], []).append(e["type"])
    assert len(msg_seq) == 1
    for seq in msg_seq.values():
        assert seq[0] == "TEXT_MESSAGE_START"
        assert seq[-1] == "TEXT_MESSAGE_END"
        assert all(t == "TEXT_MESSAGE_CONTENT" for t in seq[1:-1])

    # State snapshot + JSON Patch deltas
    state: dict[str, Any] = {}
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = dict(e["snapshot"])
            state["timeline"] = list(state["timeline"])
        elif e["type"] == "STATE_DELTA":
            _apply_json_patch(state, e["delta"])

    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_003"
    timeline_types = {item["event_type"] for item in state["timeline"]}
    assert {
        "case_received",
        "task_assigned",
        "handoff",
        "verification_completed",
        "case_finalized",
    }.issubset(timeline_types)

    # 2. Follow-up chat in same threadId
    chat_resp = client.post(
        "/agui",
        json={
            "threadId": "thr_test_1",
            "runId": "run_2",
            "state": {},
            "messages": [{"id": "u2", "role": "user", "content": "Hoàn bao nhiêu tiền?"}],
            "tools": [],
            "context": [],
            "forwardedProps": {},
        },
    )
    assert chat_resp.status_code == 200
    chat_events = _parse_sse(chat_resp.text)
    assert chat_events[0]["type"] == "RUN_STARTED"
    assert chat_events[-1]["type"] == "RUN_FINISHED"
    text = "".join(e["delta"] for e in chat_events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "187.67" in text


def test_agui_solver_error_emits_run_error_and_stops(tmp_path: Path) -> None:
    in_dir = _seed_input(tmp_path)

    async def _failing_solver(case: Any, gateway: Any, trace: Any) -> dict[str, Any]:
        del case, gateway, trace
        raise NotImplementedError("solver not ready")

    app = create_agui_app(
        inputs_dir=in_dir,
        agui_trace_path=tmp_path / "traces" / "agui-trace.jsonl",
        solver=_failing_solver,
        gateway_factory=lambda: ResilientGateway(_FakeEvidenceSource()),
    )
    client = TestClient(app)

    resp = client.post(
        "/agui",
        json={
            "threadId": "thr_err",
            "runId": "run_err",
            "state": {},
            "messages": [{"id": "u1", "role": "user", "content": "Điều tra L3A_MOCK_003"}],
            "tools": [],
            "context": [],
            "forwardedProps": {"case_id": "L3A_MOCK_003", "investigate": True},
        },
    )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_ERROR"
    assert "NotImplementedError" in events[-1]["message"]
    assert all(e["type"] != "RUN_FINISHED" for e in events)
