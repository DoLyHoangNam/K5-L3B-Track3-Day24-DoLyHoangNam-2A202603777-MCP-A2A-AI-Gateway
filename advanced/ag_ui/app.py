"""Bonus 2 · AG-UI backend streaming `solve_case` progress over SSE + follow-up chat.

Does NOT modify `solve_case`: wraps `ResilientGateway` and `TraceWriter` with
`ObservingGateway` and `ObservingTrace`, and writes demo traces to `traces/agui-trace.jsonl`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import uvicorn
from ag_ui.core import (
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

INDEX_HTML_PATH = Path(__file__).with_name("index.html")
_CASE_RE = re.compile(r"\bL3[AB]_MOCK_\d{3}\b")


class ObservingGateway:
    """Wraps ResilientGateway to emit AG-UI TOOL_CALL_* events with summary-only results."""

    def __init__(self, inner: ResilientGateway, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        tc_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=tc_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=tc_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=tc_id))

        retries_before = self._inner.stats.retries
        evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        retries_used = self._inner.stats.retries - retries_before

        # Summary only: NEVER stream full customer/order record to the frontend
        summary = {
            "evidence_ref": evidence.get("evidence_ref"),
            "domain": evidence.get("domain"),
            "found": evidence.get("data", {}).get("found", True),
            "retries": retries_used,
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{uuid.uuid4().hex[:12]}",
                tool_call_id=tc_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        return await self._inner.try_call(tool_name, case_id=case_id, **arguments)


class ObservingTrace:
    """Wraps TraceWriter to emit AG-UI STEP_* and STATE_DELTA (/timeline/-) events."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue
        self._open_steps: list[str] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        ev_type = event["event_type"]
        if ev_type == "task_assigned" and event.get("target"):
            step_name = str(event["target"])
            self._open_steps.append(step_name)
            self._queue.put_nowait(StepStartedEvent(step_name=step_name))
        elif ev_type == "handoff":
            step_name = str(event["actor"])
            if step_name in self._open_steps:
                self._open_steps.remove(step_name)
                self._queue.put_nowait(StepFinishedEvent(step_name=step_name))

        timeline_item = {
            "event_type": ev_type,
            "actor": event.get("actor"),
            "target": event.get("target"),
            "decision_code": event.get("decision_code"),
            "tool_name": event.get("tool_name"),
            "occurred_at": event.get("occurred_at"),
        }
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[{"op": "add", "path": "/timeline/-", "value": timeline_item}]
            )
        )
        return event


def answer_followup(question: str, output: dict[str, Any]) -> str:
    """Answer follow-up questions strictly from the stored investigation output."""
    q = question.lower()
    cid = output.get("case_id", "")
    assess = output.get("assessment", {})
    fin = output.get("financial_resolution", {})
    rca = output.get("root_cause_analysis", {})
    parties = rca.get("responsible_parties", [])
    conflicts = output.get("data_conflicts", [])
    refs = output.get("evidence_refs", [])
    actions = output.get("resolution_actions", [])

    if any(k in q for k in ("hoàn", "tiền", "bao nhiêu", "refund", "amount", "brl")):
        amount = fin.get("recommended_refund_brl", 0.0)
        lines = fin.get("refund_lines", [])
        detail = "; ".join(
            f"{ln['reason_code']}: {ln['amount_brl']} BRL ({ln['entity_id']})" for ln in lines
        )
        return (
            f"Case {cid}: số tiền hoàn đề xuất là {amount:.2f} BRL"
            + (f" ({detail})." if detail else " (không hoàn tiền).")
        )

    if any(k in q for k in ("ai", "chịu trách nhiệm", "responsible", "party", "lỗi của")):
        who = ", ".join(
            f"{p['party_type']}" + (f" ({p['party_id']})" if p.get("party_id") else "")
            for p in parties
        )
        return f"Case {cid}: bên chịu trách nhiệm theo evidence là {who or 'unknown'}."

    if any(k in q for k in ("bằng chứng", "evidence", "ref", "chứng minh")):
        return f"Case {cid}: sử dụng {len(refs)} evidence_ref: {', '.join(refs)}."

    if any(k in q for k in ("xung đột", "conflict", "lệch")):
        if not conflicts:
            return f"Case {cid}: không có xung đột dữ liệu giữa các nguồn."
        desc = "; ".join(
            f"{c['field']} ({'/'.join(c['sources'])} -> chọn {c['selected_source']}, {c['resolution_code']})"
            for c in conflicts
        )
        return f"Case {cid}: phát hiện xung đột dữ liệu: {desc}."

    if any(k in q for k in ("hành động", "action", "làm gì")):
        return f"Case {cid}: hành động đề xuất: {', '.join(actions) or 'không có'}."

    return (
        f"Case {cid}: vấn đề chính là {assess.get('primary_issue')} "
        f"(trạng thái: {assess.get('case_status')}, độ tin cậy: {assess.get('confidence')}), "
        f"hoàn tiền {fin.get('recommended_refund_brl', 0.0):.2f} BRL, "
        f"trích dẫn {len(refs)} evidence_ref."
    )


def _extract_case_id(run_input: RunAgentInput) -> str | None:
    fp = run_input.forwarded_props or {}
    if isinstance(fp, dict) and fp.get("case_id"):
        cid = str(fp["case_id"]).strip()
        if CASE_ID_PATTERN.fullmatch(cid):
            return cid
    if run_input.messages:
        last = run_input.messages[-1]
        content = getattr(last, "content", "") or ""
        if isinstance(content, str):
            m = _CASE_RE.search(content)
            if m:
                return m.group(0)
    return None


def _last_user_text(run_input: RunAgentInput) -> str:
    if not run_input.messages:
        return ""
    content = getattr(run_input.messages[-1], "content", "") or ""
    return content if isinstance(content, str) else ""


SolverFn = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
GatewayFactory = Callable[[], Any]


def create_agui_app(
    *,
    inputs_dir: Path | None = None,
    contracts_dir: Path | None = None,
    agui_trace_path: Path | None = None,
    solver: SolverFn = solve_case,
    gateway_factory: GatewayFactory | None = None,
) -> Starlette:
    """Build the Starlette ASGI app exposing `/` (UI), `/cases`, and `/agui` (SSE)."""
    root = Path.cwd()
    in_dir = (inputs_dir or (root / "inputs")).resolve()
    c_dir = (contracts_dir or (root / "contracts" / "schemas")).resolve()
    tr_path = (agui_trace_path or (root / "traces" / "agui-trace.jsonl")).resolve()
    contracts = Contracts(c_dir)
    thread_outputs: dict[str, dict[str, Any]] = {}

    async def index(_request: Request) -> HTMLResponse:
        return HTMLResponse(INDEX_HTML_PATH.read_text(encoding="utf-8"))

    async def list_cases(_request: Request) -> JSONResponse:
        if not in_dir.exists():
            return JSONResponse({"cases": []})
        cases = []
        for p in sorted(in_dir.glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            cases.append({"case_id": d["case_id"], "customer_message": d.get("customer_message", "")})
        return JSONResponse({"cases": cases})

    async def agui_endpoint(request: Request) -> StreamingResponse:
        body = await request.json()
        run_input = RunAgentInput.model_validate(body)
        encoder = EventEncoder()

        async def event_stream() -> AsyncIterator[str]:
            yield encoder.encode(
                RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
            )

            case_id = _extract_case_id(run_input)
            user_text = _last_user_text(run_input)

            # Follow-up chat mode if this thread already has a completed investigation output
            # and no new case_id was requested
            existing = thread_outputs.get(run_input.thread_id)
            if existing is not None and (
                not case_id or case_id == existing.get("case_id") and not (run_input.forwarded_props or {}).get("investigate")
            ):
                reply = answer_followup(user_text, existing)
                msg_id = f"msg_{uuid.uuid4().hex[:12]}"
                yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
                yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=reply))
                yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
                yield encoder.encode(
                    RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
                )
                return

            if not case_id:
                yield encoder.encode(
                    RunErrorEvent(
                        message="Vui lòng chọn hoặc nhập case_id hợp lệ (ví dụ L3A_MOCK_021).",
                        code="MISSING_CASE_ID",
                    )
                )
                return

            case_file = (in_dir / f"{case_id}.json").resolve()
            if case_file.parent != in_dir or not case_file.exists():
                yield encoder.encode(
                    RunErrorEvent(message=f"Không tìm thấy case: {case_id}", code="CASE_NOT_FOUND")
                )
                return

            case_data = json.loads(case_file.read_text(encoding="utf-8"))
            yield encoder.encode(
                StateSnapshotEvent(
                    snapshot={
                        "status": "running",
                        "case_id": case_id,
                        "timeline": [],
                        "output": None,
                    }
                )
            )

            queue: asyncio.Queue[Any] = asyncio.Queue()
            sentinel = object()
            trace_writer = TraceWriter(tr_path, contracts)
            obs_trace = ObservingTrace(trace_writer, queue)
            result_holder: dict[str, Any] = {}
            error_holder: list[BaseException] = []

            async def _run_solver() -> None:
                try:
                    obs_trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                    if gateway_factory is not None:
                        gw = gateway_factory()
                        obs_gw = ObservingGateway(gw, queue)
                        output = await solver(case_data, obs_gw, obs_trace)
                    else:
                        load_dotenv()
                        endpoint = os.environ.get("MCP_ENDPOINT", "http://127.0.0.1:8001/mcp")
                        api_key = os.environ["MCP_API_KEY"]
                        async with connect_gateway(endpoint, api_key, contracts) as raw_gw:
                            rgw = ResilientGateway(raw_gw)
                            obs_gw = ObservingGateway(rgw, queue)
                            output = await solver(case_data, obs_gw, obs_trace)
                    obs_trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                    result_holder["output"] = output
                except BaseException as exc:  # noqa: BLE001
                    error_holder.append(exc)
                finally:
                    queue.put_nowait(sentinel)

            task = asyncio.create_task(_run_solver())
            try:
                while True:
                    item = await queue.get()
                    if item is sentinel:
                        break
                    yield encoder.encode(item)
                await task
            except asyncio.CancelledError:
                task.cancel()
                raise

            if error_holder:
                exc = error_holder[0]
                yield encoder.encode(
                    RunErrorEvent(
                        message=f"{type(exc).__name__}: {exc}",
                        code="SOLVER_ERROR",
                    )
                )
                return

            output = result_holder["output"]
            thread_outputs[run_input.thread_id] = output

            yield encoder.encode(
                StateDeltaEvent(
                    delta=[
                        {"op": "replace", "path": "/output", "value": output},
                        {"op": "replace", "path": "/status", "value": "done"},
                    ]
                )
            )

            summary = answer_followup("tóm tắt", output)
            msg_id = f"msg_{uuid.uuid4().hex[:12]}"
            yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
            yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=summary))
            yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
            yield encoder.encode(
                RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
            )

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    return Starlette(
        routes=[
            Route("/", index),
            Route("/cases", list_cases),
            Route("/agui", agui_endpoint, methods=["POST"]),
        ]
    )


def main() -> None:
    app = create_agui_app()
    uvicorn.run(app, host="127.0.0.1", port=8002)


if __name__ == "__main__":
    main()
