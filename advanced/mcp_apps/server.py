"""Bonus 1 · MCP Apps server (`case-review`) for human-in-the-loop case review.

Reads ONLY ``outputs/`` and ``traces/``. Never calls the Evidence Gateway and never edits
``outputs/``. Flags are appended idempotently to ``review/flags.jsonl``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

REVIEW_UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
HTML_PATH = Path(__file__).with_name("review.html")


def _validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"Invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ValueError(f"Invalid reason_code: {reason_code!r}")
    return reason_code


def _load_trace_events(traces_path: Path, case_id: str) -> list[dict[str, Any]]:
    if not traces_path.exists():
        return []
    events: list[dict[str, Any]] = []
    for line in traces_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        ev = json.loads(line)
        if ev.get("case_id") == case_id:
            events.append(ev)
    return events


def _read_flags(flags_path: Path) -> list[dict[str, Any]]:
    if not flags_path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in flags_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def create_case_review_server(
    *,
    outputs_dir: Path | None = None,
    traces_path: Path | None = None,
    flags_path: Path | None = None,
) -> MCPServer:
    """Create the `case-review` MCP Apps server."""
    root = Path.cwd()
    out_dir = (outputs_dir or (root / "outputs")).resolve()
    tr_path = (traces_path or (root / "traces" / "trace.jsonl")).resolve()
    fl_path = (flags_path or (root / "review" / "flags.jsonl")).resolve()

    apps = Apps()
    apps.add_html_resource(
        REVIEW_UI_URI,
        HTML_PATH.read_text(encoding="utf-8"),
        name="case_review_ui",
        title="Day 24 Case Review",
        description="Human-in-the-loop review screen for agent outputs and trace evidence.",
    )

    @apps.tool(resource_uri=REVIEW_UI_URI)
    def review_case(case_id: str) -> CallToolResult:
        """Inspect one case output, trace timeline, and evidence-to-trace linkage."""
        cid = _validate_case_id(case_id)
        output_file = (out_dir / f"{cid}.json").resolve()
        if output_file.parent != out_dir or not output_file.exists():
            raise ValueError(f"Case output not found: {cid}")

        output = json.loads(output_file.read_text(encoding="utf-8"))
        trace_events = _load_trace_events(tr_path, cid)

        consumed_map: dict[str, list[str]] = {}
        timeline: list[dict[str, Any]] = []
        for ev in trace_events:
            timeline.append(
                {
                    "occurred_at": ev.get("occurred_at"),
                    "actor": ev.get("actor"),
                    "event_type": ev.get("event_type"),
                    "decision_code": ev.get("decision_code"),
                    "tool_name": ev.get("tool_name"),
                }
            )
            if ev.get("event_type") == "tool_result_consumed":
                actor = str(ev.get("actor") or "unknown")
                for ref in ev.get("evidence_refs") or []:
                    consumed_map.setdefault(str(ref), [])
                    if actor not in consumed_map[str(ref)]:
                        consumed_map[str(ref)].append(actor)

        evidence_links: list[dict[str, Any]] = []
        unlinked_count = 0
        for ref in output.get("evidence_refs") or []:
            actors = consumed_map.get(str(ref), [])
            linked = len(actors) > 0
            if not linked:
                unlinked_count += 1
            evidence_links.append(
                {
                    "evidence_ref": str(ref),
                    "consumed_by": ", ".join(actors) if linked else "không liên kết",
                    "linked": linked,
                }
            )

        assessment = output.get("assessment", {})
        fin = output.get("financial_resolution", {})
        rca = output.get("root_cause_analysis", {})
        structured = {
            "case_id": cid,
            "assessment": assessment,
            "financial_resolution": fin,
            "responsible_parties": rca.get("responsible_parties", []),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence_refs": evidence_links,
            "unlinked_evidence_count": unlinked_count,
        }

        summary = (
            f"Case {cid}: issue={assessment.get('primary_issue')}, "
            f"status={assessment.get('case_status')}, "
            f"confidence={assessment.get('confidence')}, "
            f"refund={fin.get('recommended_refund_brl', 0.0)} BRL, "
            f"evidence={len(evidence_links)} (unlinked={unlinked_count}), "
            f"trace_events={len(timeline)}."
        )
        return CallToolResult(
            content=[TextContent(type="text", text=summary)],
            structuredContent=structured,
        )

    @apps.tool(resource_uri=REVIEW_UI_URI, visibility=["app"])
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        """Idempotently flag a case for manual follow-up (UI-only tool)."""
        cid = _validate_case_id(case_id)
        reason = _validate_reason_code(reason_code)

        existing = _read_flags(fl_path)
        for rec in existing:
            if rec.get("case_id") == cid and rec.get("reason_code") == reason:
                return CallToolResult(
                    content=[
                        TextContent(
                            type="text",
                            text=f"Case {cid} already flagged with {reason} (idempotent).",
                        )
                    ],
                    structuredContent={
                        "case_id": cid,
                        "reason_code": reason,
                        "already_flagged": True,
                        "flagged_at": rec.get("flagged_at"),
                    },
                )

        fl_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "case_id": cid,
            "reason_code": reason,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        with fl_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

        return CallToolResult(
            content=[TextContent(type="text", text=f"Flagged {cid} with {reason}.")],
            structuredContent={**record, "already_flagged": False},
        )

    server = MCPServer("case-review", extensions=[apps])

    @server.tool()
    def list_cases() -> list[dict[str, Any]]:
        """List available case outputs with their primary issue, status, and refund."""
        if not out_dir.exists():
            return []
        rows: list[dict[str, Any]] = []
        for path in sorted(out_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            assess = data.get("assessment", {})
            fin = data.get("financial_resolution", {})
            rows.append(
                {
                    "case_id": data.get("case_id", path.stem),
                    "primary_issue": assess.get("primary_issue"),
                    "case_status": assess.get("case_status"),
                    "confidence": assess.get("confidence"),
                    "recommended_refund_brl": fin.get("recommended_refund_brl", 0.0),
                    "has_conflicts": bool(data.get("data_conflicts")),
                }
            )
        return rows

    @server.tool()
    def list_flagged() -> list[dict[str, Any]]:
        """List all flagged cases recorded in review/flags.jsonl."""
        return _read_flags(fl_path)

    return server


def main() -> None:
    server = create_case_review_server()
    server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
