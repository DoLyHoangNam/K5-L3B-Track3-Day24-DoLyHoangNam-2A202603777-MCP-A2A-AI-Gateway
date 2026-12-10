from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .fallback import FALLBACK_CONFIDENCE, insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter

_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%d",
)


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1]
    for fmt in _DT_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _round_brl(amount: float) -> float:
    return round(float(amount) + 1e-9, 2)


def _classify_intent(message: str) -> str:
    """Rule-based triage of the customer's complaint (used only to route specialists)."""
    msg = message.lower()
    if any(k in msg for k in ("out of stock", "unavailable")):
        return "unavailable"
    if any(k in msg for k in ("refund", "haven't received my refund", "where is the refund")) and "shipping" not in msg and "extra" not in msg and "charged r$" not in msg and "never received order" not in msg:
        return "refund_status"
    if any(k in msg for k in ("canceled", "cancelled")):
        return "canceled"
    if any(k in msg for k in ("charged twice", "same charge twice", "double charge", "more than one charge", "several payments", "charged more", "does not match", "wrong with the payment")):
        return "payment"
    if any(k in msg for k in ("late", "promised date", "never received", "shipping")):
        return "delivery"
    return "general"


@dataclass
class CaseContext:
    """Tracks evidence collected for a single case so Verifier can check provenance."""

    case_id: str
    order_id: str | None
    received_refs: set[str] = field(default_factory=set)
    cited_refs: list[str] = field(default_factory=list)

    def record(self, evidence: dict[str, Any], *, cite: bool = True) -> str:
        ref = str(evidence["evidence_ref"])
        self.received_refs.add(ref)
        if cite and ref not in self.cited_refs:
            self.cited_refs.append(ref)
        return ref

    def cite(self, ref: str) -> None:
        if ref in self.received_refs and ref not in self.cited_refs:
            self.cited_refs.append(ref)


class _TraceHelper:
    def __init__(self, trace: TraceWriter, case_id: str) -> None:
        self._trace = trace
        self._case_id = case_id

    def assign(self, target: str, decision_code: str) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def consumed(self, actor: str, tool_name: str, evidence: dict[str, Any]) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[str(evidence["evidence_ref"])],
        )

    def handoff(self, actor: str, decision_code: str) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    def policy_decided(self, decision_code: str, evidence: dict[str, Any]) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[str(evidence["evidence_ref"])],
        )

    def verified(self, decision_code: str, refs: list[str], *, degraded: bool = False) -> None:
        self._trace.emit(
            case_id=self._case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=decision_code,
            evidence_refs=refs[:20],
            attributes={"degraded": degraded},
        )


# ---------------------------------------------------------------------------
# Specialist Agents (each agent only calls tools within its own domain)
# ---------------------------------------------------------------------------


async def _order_agent_fetch_order(
    ctx: CaseContext, gateway: ResilientGateway, tr: _TraceHelper
) -> tuple[dict[str, Any], str]:
    tr.assign("order-agent", "LOOKUP_ORDER")
    ev = await gateway.call("get_order", case_id=ctx.case_id, order_id=ctx.order_id or "")
    ref = ctx.record(ev, cite=True)
    tr.consumed("order-agent", "get_order", ev)
    found = ev["data"].get("found", True)
    tr.handoff("order-agent", "ORDER_FOUND" if found else "ORDER_NOT_FOUND")
    return ev["data"], ref


async def _order_agent_fetch_items(
    ctx: CaseContext, gateway: ResilientGateway, tr: _TraceHelper
) -> tuple[dict[str, Any], str]:
    tr.assign("order-agent", "LOOKUP_ORDER_ITEMS")
    ev = await gateway.call("get_order_items", case_id=ctx.case_id, order_id=ctx.order_id or "")
    ref = ctx.record(ev, cite=True)
    tr.consumed("order-agent", "get_order_items", ev)
    items = ev["data"].get("items") or []
    tr.handoff("order-agent", "ITEMS_FOUND" if items else "ITEMS_EMPTY")
    return ev["data"], ref


async def _payment_agent_fetch(
    ctx: CaseContext, gateway: ResilientGateway, tr: _TraceHelper
) -> tuple[dict[str, Any], str]:
    tr.assign("payment-agent", "CHECK_PAYMENTS")
    ev = await gateway.call("get_payments", case_id=ctx.case_id, order_id=ctx.order_id or "")
    ref = ctx.record(ev, cite=True)
    tr.consumed("payment-agent", "get_payments", ev)
    payments = ev["data"].get("payments") or []
    tr.handoff("payment-agent", "PAYMENTS_FOUND" if payments else "NO_PAYMENTS")
    return ev["data"], ref


async def _shipment_agent_fetch(
    ctx: CaseContext, gateway: ResilientGateway, tr: _TraceHelper
) -> tuple[dict[str, Any], str]:
    tr.assign("shipment-agent", "CHECK_SHIPMENT")
    ev = await gateway.call("get_shipment", case_id=ctx.case_id, order_id=ctx.order_id or "")
    ref = ctx.record(ev, cite=True)
    tr.consumed("shipment-agent", "get_shipment", ev)
    found = ev["data"].get("found", True)
    tr.handoff("shipment-agent", "SHIPMENT_FOUND" if found else "SHIPMENT_NOT_FOUND")
    return ev["data"], ref


async def _refund_agent_fetch(
    ctx: CaseContext, gateway: ResilientGateway, tr: _TraceHelper
) -> tuple[dict[str, Any], str]:
    tr.assign("refund-agent", "CHECK_REFUNDS")
    ev = await gateway.call("get_refunds", case_id=ctx.case_id, order_id=ctx.order_id or "")
    ref = ctx.record(ev, cite=True)
    tr.consumed("refund-agent", "get_refunds", ev)
    refunds = ev["data"].get("refunds") or []
    tr.handoff("refund-agent", "REFUNDS_FOUND" if refunds else "NO_REFUNDS")
    return ev["data"], ref


async def _policy_agent_fetch(
    ctx: CaseContext, gateway: ResilientGateway, tr: _TraceHelper, topic: str
) -> tuple[dict[str, Any], str]:
    tr.assign("policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
    ev = await gateway.call("get_policy", case_id=ctx.case_id, topic=topic)
    ref = ctx.record(ev, cite=True)
    tr.consumed("policy-agent", "get_policy", ev)
    tr.policy_decided(f"POLICY_{topic.upper()}_APPLIED", ev)
    tr.handoff("policy-agent", f"POLICY_{topic.upper()}_RETURNED")
    return ev["data"], ref


# ---------------------------------------------------------------------------
# Verifier (never calls tools; checks invariants and downgrades on failure)
# ---------------------------------------------------------------------------


def _verify_and_finalize(
    output: dict[str, Any], ctx: CaseContext, tr: _TraceHelper
) -> dict[str, Any]:
    issues: list[str] = []

    # 1. All cited evidence_refs must come from this case's MCP calls
    cited = output.get("evidence_refs", [])
    valid_refs = [r for r in dict.fromkeys(cited) if r in ctx.received_refs]
    if len(valid_refs) != len(cited) or not valid_refs:
        issues.append("INVALID_OR_MISSING_EVIDENCE_REF")
    output["evidence_refs"] = valid_refs[:30]

    # 2. Financial totals invariant
    fin = output["financial_resolution"]
    lines = fin["refund_lines"]
    line_sum = _round_brl(sum(float(line["amount_brl"]) for line in lines))
    rec_refund = _round_brl(float(fin["recommended_refund_brl"]))
    if abs(line_sum - rec_refund) > 0.01:
        issues.append("REFUND_TOTAL_MISMATCH")

    # 3. Status / refund / action consistency
    assessment = output["assessment"]
    status = assessment["case_status"]
    primary_issue = assessment["primary_issue"]
    actions = list(dict.fromkeys(output.get("resolution_actions", [])))
    output["resolution_actions"] = actions

    if status == "no_action" and rec_refund > 0:
        issues.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not actions:
        issues.append("ACTION_REQUIRED_WITHOUT_ACTIONS")
    if primary_issue == "insufficient_evidence" and (rec_refund > 0 or assessment["confidence"] > 0.5):
        issues.append("INSUFFICIENT_EVIDENCE_INCONSISTENT")

    # 4. Seller responsibility consistency
    seller_ids = set(output["affected_entities"].get("seller_ids", []))
    for party in output["root_cause_analysis"].get("responsible_parties", []):
        if party["party_type"] == "seller" and (not party["party_id"] or party["party_id"] not in seller_ids):
            issues.append("SELLER_PARTY_ID_MISMATCH")

    # 5. Confidence bounds
    conf = float(assessment["confidence"])
    if not (0.0 <= conf <= 1.0):
        issues.append("CONFIDENCE_OUT_OF_BOUNDS")

    if issues:
        degraded = insufficient_evidence_output(
            ctx.case_id,
            reason=issues[0],
            evidence_refs=valid_refs,
        )
        tr.verified(f"DOWNGRADED_{issues[0]}"[:80], valid_refs, degraded=True)
        return degraded

    tr.verified("PASS", valid_refs, degraded=False)
    return output


# ---------------------------------------------------------------------------
# Business logic helpers
# ---------------------------------------------------------------------------


def _extract_entities(
    order: dict[str, Any] | None = None,
    items_data: dict[str, Any] | None = None,
    payments_data: dict[str, Any] | None = None,
    shipment_data: dict[str, Any] | None = None,
    *,
    payment_refs_override: list[str] | None = None,
) -> dict[str, list[str]]:
    order_ids: list[str] = []
    if order and order.get("found", True) and order.get("order_id"):
        order_ids.append(str(order["order_id"]))

    item_ids: list[str] = []
    seller_ids: list[str] = []
    if items_data and items_data.get("found", True):
        for it in items_data.get("items") or []:
            if it.get("item_id"):
                item_ids.append(str(it["item_id"]))
            if it.get("seller_id"):
                seller_ids.append(str(it["seller_id"]))

    payment_refs: list[str] = []
    if payment_refs_override is not None:
        payment_refs = list(payment_refs_override)
    elif payments_data and payments_data.get("found", True):
        for p in payments_data.get("payments") or []:
            if p.get("payment_reference"):
                payment_refs.append(str(p["payment_reference"]))

    shipment_ids: list[str] = []
    if shipment_data and shipment_data.get("found", True) and shipment_data.get("shipment_id"):
        shipment_ids.append(str(shipment_data["shipment_id"]))

    return {
        "order_ids": list(dict.fromkeys(order_ids))[:20],
        "item_ids": list(dict.fromkeys(item_ids))[:20],
        "seller_ids": list(dict.fromkeys(seller_ids))[:20],
        "payment_references": list(dict.fromkeys(payment_refs))[:20],
        "shipment_ids": list(dict.fromkeys(shipment_ids))[:20],
    }


def _find_duplicate_captures(payments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return duplicate captured payments sharing (authorization_id, payment_value)."""
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for p in payments:
        if p.get("status", "captured") != "captured":
            continue
        auth_id = str(p.get("authorization_id") or "")
        val = _round_brl(float(p.get("payment_value") or 0.0))
        key = (auth_id, val)
        if auth_id and key in seen:
            duplicates.append(p)
        elif auth_id:
            seen[key] = p
    return duplicates


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    affected_entities: dict[str, list[str]],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(confidence, 4),
        },
        "affected_entities": affected_entities,
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": list(dict.fromkeys(evidence_refs)),
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round_brl(recommended_refund_brl),
            "refund_lines": refund_lines,
        },
        "resolution_actions": list(dict.fromkeys(resolution_actions)),
    }


# ---------------------------------------------------------------------------
# Coordinator entry point
# ---------------------------------------------------------------------------


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator + specialist-agent workflow for Day 24 L3A."""
    cid = str(case["case_id"])
    ref_orders = case.get("referenced_order_ids") or []
    order_id: str | None = str(ref_orders[0]) if ref_orders else None
    message = str(case.get("customer_message") or "")
    intent = _classify_intent(message)

    ctx = CaseContext(case_id=cid, order_id=order_id)
    tr = _TraceHelper(trace, cid)

    if not order_id:
        out = insufficient_evidence_output(cid, reason="NO_ORDER_ID_IN_CASE", evidence_refs=[])
        return _verify_and_finalize(out, ctx, tr)

    # Step 1: Order Agent always looks up the order first
    order, _ = await _order_agent_fetch_order(ctx, gateway, tr)
    if not order.get("found", True):
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=FALLBACK_CONFIDENCE,
            affected_entities=_extract_entities(),
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=ctx.cited_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["REQUEST_ORDER_CONFIRMATION", "ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(out, ctx, tr)

    order_status = str(order.get("order_status") or "").lower()

    # Step 2: Branch by authoritative order_status and complaint intent
    # ------------------------------------------------------------------
    # Branch A: Canceled or Unavailable orders
    # ------------------------------------------------------------------
    if order_status in ("canceled", "unavailable"):
        # Check refunds when customer asks about refund status
        if intent == "refund_status":
            refunds_data, _ = await _refund_agent_fetch(ctx, gateway, tr)
            refunds = refunds_data.get("refunds") or []
            if refunds:
                # Refund record exists -> classify pending vs failed via refund_sla policy
                await _policy_agent_fetch(ctx, gateway, tr, "refund_sla")
                rf = refunds[0]
                rf_status = str(rf.get("status") or "").lower()
                rf_amount = _round_brl(float(rf.get("amount") or 0.0))
                rf_id = str(rf.get("refund_id") or order_id)
                rf_pay_ref = rf.get("payment_reference")
                pay_refs = [str(rf_pay_ref)] if rf_pay_ref else []

                if rf_status == "failed":
                    out = _build_output(
                        case_id=cid,
                        primary_issue="refund_failed",
                        case_status="action_required",
                        confidence=0.95,
                        affected_entities=_extract_entities(
                            order=order, payment_refs_override=pay_refs
                        ),
                        cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                        responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                        evidence_refs=ctx.cited_refs,
                        data_conflicts=[],
                        recommended_refund_brl=rf_amount,
                        refund_lines=[
                            {
                                "reason_code": "FAILED_REFUND_REISSUE",
                                "amount_brl": rf_amount,
                                "entity_id": rf_id,
                            }
                        ],
                        resolution_actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                    )
                    return _verify_and_finalize(out, ctx, tr)

                if rf_status == "pending":
                    out = _build_output(
                        case_id=cid,
                        primary_issue="refund_pending",
                        case_status="no_action",
                        confidence=0.95,
                        affected_entities=_extract_entities(
                            order=order, payment_refs_override=pay_refs
                        ),
                        cause_code="REFUND_PENDING_WITHIN_SLA",
                        responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                        evidence_refs=ctx.cited_refs,
                        data_conflicts=[],
                        recommended_refund_brl=0.0,
                        refund_lines=[],
                        resolution_actions=["INFORM_CUSTOMER_REFUND_PENDING"],
                    )
                    return _verify_and_finalize(out, ctx, tr)

        # No active refund -> check payments (and items for unavailable orders)
        items_data: dict[str, Any] | None = None
        if order_status == "unavailable":
            items_data, _ = await _order_agent_fetch_items(ctx, gateway, tr)

        payments_data, _ = await _payment_agent_fetch(ctx, gateway, tr)
        await _policy_agent_fetch(ctx, gateway, tr, "refund")

        captured = [
            p for p in (payments_data.get("payments") or [])
            if p.get("status", "captured") == "captured"
        ]
        total_captured = _round_brl(sum(float(p.get("payment_value") or 0.0) for p in captured))
        entities = _extract_entities(
            order=order, items_data=items_data, payments_data=payments_data
        )

        if total_captured <= 0:
            out = _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.90,
                affected_entities=entities,
                cause_code="NO_CAPTURED_PAYMENT_FOUND",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=ctx.cited_refs,
                data_conflicts=[],
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["INFORM_CUSTOMER_NO_CHARGE"],
            )
            return _verify_and_finalize(out, ctx, tr)

        if order_status == "unavailable":
            resp_parties = (
                [{"party_type": "seller", "party_id": entities["seller_ids"][0]}]
                if entities["seller_ids"]
                else [{"party_type": "platform", "party_id": None}]
            )
            out = _build_output(
                case_id=cid,
                primary_issue="unavailable_order_paid",
                case_status="action_required",
                confidence=0.96,
                affected_entities=entities,
                cause_code="UNAVAILABLE_ORDER_CHARGED",
                responsible_parties=resp_parties,
                evidence_refs=ctx.cited_refs,
                data_conflicts=[],
                recommended_refund_brl=total_captured,
                refund_lines=[
                    {
                        "reason_code": "UNAVAILABLE_ORDER_FULL_REFUND",
                        "amount_brl": total_captured,
                        "entity_id": order_id,
                    }
                ],
                resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
            )
            return _verify_and_finalize(out, ctx, tr)

        # canceled_order_paid
        out = _build_output(
            case_id=cid,
            primary_issue="canceled_order_paid",
            case_status="action_required",
            confidence=0.96,
            affected_entities=entities,
            cause_code="CANCELED_ORDER_CHARGED",
            responsible_parties=[{"party_type": "platform", "party_id": None}],
            evidence_refs=ctx.cited_refs,
            data_conflicts=[],
            recommended_refund_brl=total_captured,
            refund_lines=[
                {
                    "reason_code": "CANCELED_ORDER_FULL_REFUND",
                    "amount_brl": total_captured,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
        )
        return _verify_and_finalize(out, ctx, tr)

    # ------------------------------------------------------------------
    # Branch B: Payment complaints (duplicate_charge, payment_mismatch, valid_split_payment)
    # ------------------------------------------------------------------
    if intent == "payment":
        payments_data, _ = await _payment_agent_fetch(ctx, gateway, tr)
        payments = payments_data.get("payments") or []
        captured = [p for p in payments if p.get("status", "captured") == "captured"]

        # 1. Check duplicate capture first (same authorization_id & payment_value)
        duplicates = _find_duplicate_captures(captured)
        if duplicates:
            await _policy_agent_fetch(ctx, gateway, tr, "payments")
            entities = _extract_entities(order=order, payments_data=payments_data)
            dup_total = _round_brl(sum(float(d.get("payment_value") or 0.0) for d in duplicates))
            refund_lines = [
                {
                    "reason_code": "DUPLICATE_CAPTURE_REFUND",
                    "amount_brl": _round_brl(float(d.get("payment_value") or 0.0)),
                    "entity_id": str(d.get("payment_reference") or order_id),
                }
                for d in duplicates
            ]
            out = _build_output(
                case_id=cid,
                primary_issue="duplicate_charge",
                case_status="action_required",
                confidence=0.97,
                affected_entities=entities,
                cause_code="DUPLICATE_PAYMENT_CAPTURE",
                responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                evidence_refs=ctx.cited_refs,
                data_conflicts=[],
                recommended_refund_brl=dup_total,
                refund_lines=refund_lines,
                resolution_actions=["REFUND_DUPLICATE_CHARGE", "NOTIFY_CUSTOMER"],
            )
            return _verify_and_finalize(out, ctx, tr)

        # Need order items to compare captured total against items price + freight
        items_data, _ = await _order_agent_fetch_items(ctx, gateway, tr)
        await _policy_agent_fetch(ctx, gateway, tr, "payments")

        items = items_data.get("items") or []
        items_total = _round_brl(
            sum(float(it.get("price") or 0.0) + float(it.get("freight_value") or 0.0) for it in items)
        )
        captured_total = _round_brl(sum(float(p.get("payment_value") or 0.0) for p in captured))
        entities = _extract_entities(
            order=order, items_data=items_data, payments_data=payments_data
        )

        # 2. Check payment_mismatch (overcharge above items price + freight)
        diff = _round_brl(captured_total - items_total)
        if items and diff > 0.02:
            target_entity = (
                str(captured[0].get("payment_reference"))
                if len(captured) == 1 and captured[0].get("payment_reference")
                else order_id
            )
            out = _build_output(
                case_id=cid,
                primary_issue="payment_mismatch",
                case_status="action_required",
                confidence=0.96,
                affected_entities=entities,
                cause_code="PAYMENT_OVERCHARGE",
                responsible_parties=[{"party_type": "platform", "party_id": None}],
                evidence_refs=ctx.cited_refs,
                data_conflicts=[],
                recommended_refund_brl=diff,
                refund_lines=[
                    {
                        "reason_code": "OVERCHARGE_DIFFERENCE_REFUND",
                        "amount_brl": diff,
                        "entity_id": target_entity,
                    }
                ],
                resolution_actions=["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"],
            )
            return _verify_and_finalize(out, ctx, tr)

        # 3. Check valid_split_payment (multiple captures summing to items total)
        if len(captured) >= 2 and abs(captured_total - items_total) <= 0.02:
            out = _build_output(
                case_id=cid,
                primary_issue="valid_split_payment",
                case_status="no_action",
                confidence=0.96,
                affected_entities=entities,
                cause_code="VALID_SPLIT_PAYMENT",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=ctx.cited_refs,
                data_conflicts=[],
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["EXPLAIN_VALID_SPLIT_PAYMENT"],
            )
            return _verify_and_finalize(out, ctx, tr)

        # 4. Payment matches order total with single capture -> unsupported_claim
        out = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.92,
            affected_entities=entities,
            cause_code="PAYMENT_MATCHES_ORDER_TOTAL",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=ctx.cited_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["REJECT_UNSUPPORTED_CLAIM"],
        )
        return _verify_and_finalize(out, ctx, tr)

    # ------------------------------------------------------------------
    # Branch C: Delivery / Shipment complaints (or general delivered orders)
    # ------------------------------------------------------------------
    shipment_data, _ = await _shipment_agent_fetch(ctx, gateway, tr)

    if not shipment_data.get("found", True):
        # Missing shipment record -> insufficient_evidence
        entities = _extract_entities(order=order)
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=FALLBACK_CONFIDENCE,
            affected_entities=entities,
            cause_code="SHIPMENT_RECORD_MISSING",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=ctx.cited_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(out, ctx, tr)

    # Check data conflict between order record and carrier shipment tracking
    data_conflicts: list[dict[str, Any]] = []
    order_deliv_str = order.get("order_delivered_customer_date")
    ship_deliv_str = shipment_data.get("delivered_at")
    if order_deliv_str != ship_deliv_str and (order_deliv_str or ship_deliv_str):
        await _policy_agent_fetch(ctx, gateway, tr, "data_sources")
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            }
        )

    await _policy_agent_fetch(ctx, gateway, tr, "late_delivery")

    delivered_dt = _parse_dt(ship_deliv_str)
    est_str = shipment_data.get("estimated_delivery_date") or order.get("order_estimated_delivery_date")
    estimated_dt = _parse_dt(est_str)

    if delivered_dt is None or estimated_dt is None:
        entities = _extract_entities(order=order, shipment_data=shipment_data)
        out = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=FALLBACK_CONFIDENCE,
            affected_entities=entities,
            cause_code="DELIVERY_DATES_MISSING",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=ctx.cited_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(out, ctx, tr)

    # Late delivery rule: calendar day of delivered_at > calendar day of estimated_delivery_date
    if delivered_dt.date() <= estimated_dt.date():
        entities = _extract_entities(order=order, shipment_data=shipment_data)
        out = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.95,
            affected_entities=entities,
            cause_code="DELIVERED_ON_OR_BEFORE_ESTIMATE",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=ctx.cited_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["INFORM_CUSTOMER_DELIVERED_ON_TIME"],
        )
        return _verify_and_finalize(out, ctx, tr)

    # Delivery IS late -> fetch order items for shipping_limit_date, freight_value, seller_id
    items_data, _ = await _order_agent_fetch_items(ctx, gateway, tr)
    entities = _extract_entities(
        order=order, items_data=items_data, shipment_data=shipment_data
    )

    # Delivery IS late -> determine seller vs logistics responsibility using exact datetime
    items = items_data.get("items") or []
    total_freight = _round_brl(sum(float(it.get("freight_value") or 0.0) for it in items))
    handed_dt = _parse_dt(
        shipment_data.get("handed_to_carrier_at") or order.get("order_delivered_carrier_date")
    )
    limit_dts = [
        dt for dt in (_parse_dt(it.get("shipping_limit_date")) for it in items) if dt is not None
    ]
    if not limit_dts:
        ship_lim = _parse_dt(shipment_data.get("shipping_limit_date"))
        if ship_lim is not None:
            limit_dts.append(ship_lim)
    latest_limit_dt = max(limit_dts) if limit_dts else None

    if handed_dt is not None and latest_limit_dt is not None and handed_dt > latest_limit_dt:
        seller_parties = [
            {"party_type": "seller", "party_id": sid} for sid in entities["seller_ids"][:5]
        ] or [{"party_type": "unknown", "party_id": None}]
        out = _build_output(
            case_id=cid,
            primary_issue="late_delivery_seller",
            case_status="action_required",
            confidence=0.96,
            affected_entities=entities,
            cause_code="SELLER_LATE_HANDOFF",
            responsible_parties=seller_parties,
            evidence_refs=ctx.cited_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=total_freight,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": total_freight,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_FREIGHT", "NOTIFY_SELLER_SLA_BREACH"],
        )
        return _verify_and_finalize(out, ctx, tr)

    carrier_id = shipment_data.get("carrier_id")
    out = _build_output(
        case_id=cid,
        primary_issue="late_delivery_logistics",
        case_status="action_required",
        confidence=0.96,
        affected_entities=entities,
        cause_code="CARRIER_TRANSIT_DELAY",
        responsible_parties=[
            {
                "party_type": "logistics_provider",
                "party_id": str(carrier_id) if carrier_id else None,
            }
        ],
        evidence_refs=ctx.cited_refs,
        data_conflicts=data_conflicts,
        recommended_refund_brl=total_freight,
        refund_lines=[
            {
                "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                "amount_brl": total_freight,
                "entity_id": order_id,
            }
        ],
        resolution_actions=["REFUND_FREIGHT", "NOTIFY_LOGISTICS_PARTNER"],
    )
    return _verify_and_finalize(out, ctx, tr)
