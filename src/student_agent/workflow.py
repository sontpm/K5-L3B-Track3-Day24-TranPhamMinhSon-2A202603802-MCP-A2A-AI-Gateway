from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _dedup(items: list[str]) -> list[str]:
    """Return unique strings while preserving insertion order."""
    return list(dict.fromkeys(items))


def _parse_dt(value: str) -> datetime:
    """Parse gateway timestamp strings (`YYYY-MM-DD HH:MM:SS` or ISO-8601)."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return datetime.fromisoformat(text).replace(tzinfo=None)


def _parse_date(value: str) -> date:
    """Extract the calendar date from a gateway timestamp string."""
    return _parse_dt(value).date()


def _classify_claim_hint(message: str) -> str:
    """Classify the customer complaint text into a routing hint using keywords."""
    low = message.lower()
    if any(k in low for k in ("out of stock", "unavailable")):
        return "unavailable"
    if any(k in low for k in ("cancel", "refund")) and not any(
        k in low for k in ("shipping", "never received", "extra")
    ):
        return "cancel_refund"
    if any(
        k in low
        for k in (
            "promised date",
            "days late",
            "week late",
            "never received",
            "arrived",
            "package",
        )
    ):
        return "delivery"
    if any(
        k in low
        for k in (
            "twice",
            "double charge",
            "more than one charge",
            "more than the price",
            "does not match",
            "payment",
            "statement",
        )
    ):
        return "payment"
    return "general"


@dataclass
class _InvestigationContext:
    """Shared per-case state, trace emitter, and evidence tracker."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    received_refs: set[str] = field(default_factory=set)
    cited_refs: list[str] = field(default_factory=list)

    @property
    def cid(self) -> str:
        return str(self.case["case_id"])

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.cid,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def consumed(self, actor: str, tool_name: str, evidence: dict[str, Any]) -> None:
        ref = str(evidence["evidence_ref"])
        self.received_refs.add(ref)
        self.trace.emit(
            case_id=self.cid,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )

    def cite(self, evidence: dict[str, Any]) -> None:
        ref = str(evidence["evidence_ref"])
        if ref not in self.cited_refs:
            self.cited_refs.append(ref)

    def handoff(self, actor: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.cid,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    def policy_decided(self, decision_code: str, evidence: dict[str, Any]) -> None:
        self.trace.emit(
            case_id=self.cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[str(evidence["evidence_ref"])],
        )

    async def call_tool(
        self, actor: str, tool_name: str, *, cite: bool = True, **kwargs: str
    ) -> dict[str, Any]:
        evidence = await self.gateway.call(tool_name, case_id=self.cid, **kwargs)
        self.consumed(actor, tool_name, evidence)
        if cite:
            self.cite(evidence)
        return evidence


def _make_output(
    ctx: _InvestigationContext,
    *,
    primary_issue: str,
    case_status: str,
    confidence: float,
    affected_entities: dict[str, list[str]],
    ranked_causes: list[dict[str, Any]],
    responsible_parties: list[dict[str, Any]],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    """Construct a schema-aligned L3A output dictionary."""
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.cid,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(float(confidence), 4),
        },
        "affected_entities": {
            "order_ids": _dedup(affected_entities.get("order_ids", [])),
            "item_ids": _dedup(affected_entities.get("item_ids", [])),
            "seller_ids": _dedup(affected_entities.get("seller_ids", [])),
            "payment_references": _dedup(affected_entities.get("payment_references", [])),
            "shipment_ids": _dedup(affected_entities.get("shipment_ids", [])),
        },
        "root_cause_analysis": {
            "ranked_causes": ranked_causes,
            "responsible_parties": responsible_parties,
        },
        "evidence_refs": _dedup(ctx.cited_refs),
        "data_conflicts": data_conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": round(float(recommended_refund_brl), 2),
            "refund_lines": refund_lines,
        },
        "resolution_actions": _dedup(resolution_actions),
    }


def _insufficient_draft(
    ctx: _InvestigationContext,
    *,
    cause_code: str,
    confidence: float,
    affected_entities: dict[str, list[str]] | None = None,
    data_conflicts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an ``insufficient_evidence`` draft without inventing any data."""
    entities = affected_entities or {
        "order_ids": [],
        "item_ids": [],
        "seller_ids": [],
        "payment_references": [],
        "shipment_ids": [],
    }
    return _make_output(
        ctx,
        primary_issue="insufficient_evidence",
        case_status="needs_investigation",
        confidence=confidence,
        affected_entities=entities,
        ranked_causes=[{"cause_code": cause_code, "rank": 1}],
        responsible_parties=[{"party_type": "unknown", "party_id": None}],
        data_conflicts=data_conflicts or [],
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
    )


async def _handle_refund_or_canceled(
    ctx: _InvestigationContext,
    *,
    order_id: str,
    customer_id: str | None,
    order_status: str,
    entities: dict[str, list[str]],
) -> dict[str, Any]:
    """Investigate ``canceled`` or ``unavailable`` orders via order, refund, payment, and policy."""
    if order_status == "unavailable":
        ctx.assign("order-agent", "LOOKUP_ITEMS")
        items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
        items = items_ev["data"].get("items") or []
        entities["item_ids"] = [str(it["item_id"]) for it in items if it.get("item_id")]
        seller_ids = _dedup([str(it["seller_id"]) for it in items if it.get("seller_id")])
        entities["seller_ids"] = seller_ids
        for sid in seller_ids:
            await ctx.call_tool("order-agent", "get_seller", seller_id=sid)
        ctx.handoff("order-agent", "ITEMS_CHECKED")
    else:
        ctx.assign("refund-agent", "CHECK_REFUNDS")
        refunds_ev = await ctx.call_tool("refund-agent", "get_refunds", order_id=order_id)
        refunds = refunds_ev["data"].get("refunds") or []
        failed = [r for r in refunds if r.get("status") == "failed"]
        pending = [r for r in refunds if r.get("status") == "pending"]
        if failed:
            ctx.handoff("refund-agent", "REFUND_FAILED_FOUND")
            ctx.assign("policy-agent", "CHECK_REFUND_SLA")
            pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="refund_sla")
            ctx.policy_decided("REFUND_FAILED_REISSUE", pol_ev)
            ctx.handoff("policy-agent", "POLICY_APPLIED")
            entities["payment_references"] = [
                str(r["payment_reference"]) for r in failed if r.get("payment_reference")
            ]
            refund_lines = [
                {
                    "reason_code": "FAILED_REFUND_REISSUE",
                    "amount_brl": round(float(r["amount"]), 2),
                    "entity_id": str(r["refund_id"]),
                }
                for r in failed
            ]
            total = round(sum(line["amount_brl"] for line in refund_lines), 2)
            return _make_output(
                ctx,
                primary_issue="refund_failed",
                case_status="action_required",
                confidence=0.95,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "REFUND_PROCESSING_FAILED", "rank": 1}],
                responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                data_conflicts=[],
                recommended_refund_brl=total,
                refund_lines=refund_lines,
                resolution_actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
            )

        if pending:
            ctx.handoff("refund-agent", "REFUND_PENDING_FOUND")
            ctx.assign("policy-agent", "CHECK_REFUND_SLA")
            pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="refund_sla")
            ctx.policy_decided("REFUND_PENDING_WITHIN_SLA", pol_ev)
            ctx.handoff("policy-agent", "POLICY_APPLIED")
            entities["payment_references"] = [
                str(r["payment_reference"]) for r in pending if r.get("payment_reference")
            ]
            return _make_output(
                ctx,
                primary_issue="refund_pending",
                case_status="no_action",
                confidence=0.95,
                affected_entities=entities,
                ranked_causes=[{"cause_code": "REFUND_PENDING_WITHIN_SLA", "rank": 1}],
                responsible_parties=[{"party_type": "platform", "party_id": None}],
                data_conflicts=[],
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"],
            )

        ctx.handoff("refund-agent", "NO_ACTIVE_REFUND")
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await ctx.call_tool("payment-agent", "get_payments", order_id=order_id)
    payments = pay_ev["data"].get("payments") or []
    captured = [p for p in payments if p.get("status") == "captured"]
    captured_total = round(sum(float(p["payment_value"]) for p in captured), 2)
    entities["payment_references"] = [
        str(p["payment_reference"]) for p in captured if p.get("payment_reference")
    ]
    ctx.handoff("payment-agent", "PAYMENTS_CHECKED")

    ctx.assign("policy-agent", "CHECK_REFUND_POLICY")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="refund")
    if captured_total <= 0:
        ctx.policy_decided("NO_CAPTURED_PAYMENT", pol_ev)
        ctx.handoff("policy-agent", "POLICY_APPLIED")
        return _make_output(
            ctx,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.9,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "NO_CAPTURED_PAYMENT", "rank": 1}],
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_NO_CHARGE_CAPTURED"],
        )

    if order_status == "unavailable":
        decision = "UNAVAILABLE_ORDER_FULL_REFUND"
        primary_issue = "unavailable_order_paid"
        cause_code = "ITEM_UNAVAILABLE_AFTER_PAYMENT"
        parties = (
            [{"party_type": "seller", "party_id": sid} for sid in entities["seller_ids"]]
            if entities["seller_ids"]
            else [{"party_type": "platform", "party_id": None}]
        )
    else:
        decision = "CANCELED_ORDER_FULL_REFUND"
        primary_issue = "canceled_order_paid"
        cause_code = "CANCELED_ORDER_CAPTURED_PAYMENT"
        parties = [{"party_type": "platform", "party_id": None}]

    ctx.policy_decided(decision, pol_ev)
    ctx.handoff("policy-agent", "POLICY_APPLIED")
    return _make_output(
        ctx,
        primary_issue=primary_issue,
        case_status="action_required",
        confidence=0.95,
        affected_entities=entities,
        ranked_causes=[{"cause_code": cause_code, "rank": 1}],
        responsible_parties=parties,
        data_conflicts=[],
        recommended_refund_brl=captured_total,
        refund_lines=[
            {
                "reason_code": decision,
                "amount_brl": captured_total,
                "entity_id": order_id,
            }
        ],
        resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
    )


async def _handle_delivery(
    ctx: _InvestigationContext,
    *,
    order_id: str,
    customer_id: str | None,
    order_data: dict[str, Any],
    message: str,
    entities: dict[str, list[str]],
) -> dict[str, Any]:
    """Investigate delivery-related complaints using shipment, order items, and policies."""
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await ctx.call_tool("shipment-agent", "get_shipment", order_id=order_id)
    ship_data = ship_ev["data"]
    if ship_data.get("found") is False:
        ctx.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
        return _insufficient_draft(
            ctx,
            cause_code="SHIPMENT_NOT_FOUND",
            confidence=0.3,
            affected_entities=entities,
        )

    if ship_data.get("shipment_id"):
        entities["shipment_ids"] = [str(ship_data["shipment_id"])]
    ctx.handoff("shipment-agent", "SHIPMENT_FOUND")

    data_conflicts: list[dict[str, Any]] = []
    ds_ev: dict[str, Any] | None = None
    order_deliv = order_data.get("order_delivered_customer_date")
    ship_deliv = ship_data.get("delivered_at")
    if order_deliv != ship_deliv:
        ctx.assign("policy-agent", "RESOLVE_DATA_CONFLICT")
        ds_ev = await ctx.call_tool("policy-agent", "get_policy", topic="data_sources")
        ctx.policy_decided("CARRIER_TRACKING_AUTHORITATIVE", ds_ev)
        ctx.handoff("policy-agent", "CONFLICT_RESOLVED")
        data_conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            }
        )

    order_est = order_data.get("order_estimated_delivery_date")
    ship_est = ship_data.get("estimated_delivery_date")
    if order_est and ship_est and order_est != ship_est:
        if ds_ev is None:
            ctx.assign("policy-agent", "RESOLVE_DATA_CONFLICT")
            ds_ev = await ctx.call_tool("policy-agent", "get_policy", topic="data_sources")
            ctx.policy_decided("CARRIER_TRACKING_AUTHORITATIVE", ds_ev)
            ctx.handoff("policy-agent", "CONFLICT_RESOLVED")
        data_conflicts.append(
            {
                "field": "estimated_delivery_date",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
            }
        )

    delivered_at_str = ship_data.get("delivered_at")
    estimated_str = ship_est or order_est
    if not delivered_at_str or not estimated_str:
        return _insufficient_draft(
            ctx,
            cause_code="DELIVERY_DATE_MISSING",
            confidence=0.3,
            affected_entities=entities,
            data_conflicts=data_conflicts,
        )

    conf = 0.9 if data_conflicts else 0.95
    if "never received" in message.lower() and ship_data.get("status") == "delivered":
        ctx.assign("policy-agent", "CHECK_LATE_DELIVERY_POLICY")
        pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="late_delivery")
        ctx.policy_decided("DELIVERY_CONFIRMED_BY_CARRIER", pol_ev)
        ctx.handoff("policy-agent", "POLICY_APPLIED")
        return _make_output(
            ctx,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=conf,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "DELIVERY_CONFIRMED_BY_CARRIER", "rank": 1}],
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["SHARE_DELIVERY_PROOF_WITH_CUSTOMER"],
        )

    is_late = _parse_date(delivered_at_str) > _parse_date(estimated_str)
    if not is_late:
        ctx.assign("policy-agent", "CHECK_LATE_DELIVERY_POLICY")
        pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="late_delivery")
        ctx.policy_decided("DELIVERED_ON_TIME", pol_ev)
        ctx.handoff("policy-agent", "POLICY_APPLIED")
        return _make_output(
            ctx,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=conf,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "DELIVERED_WITHIN_ESTIMATED_DATE", "rank": 1}],
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            data_conflicts=data_conflicts,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["SHARE_DELIVERY_TIMELINE_WITH_CUSTOMER"],
        )

    ctx.assign("order-agent", "LOOKUP_ITEMS")
    items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
    items = items_ev["data"].get("items") or []
    entities["item_ids"] = [str(it["item_id"]) for it in items if it.get("item_id")]
    seller_ids = _dedup([str(it["seller_id"]) for it in items if it.get("seller_id")])
    entities["seller_ids"] = seller_ids
    ctx.handoff("order-agent", "ITEMS_LOADED")

    ctx.assign("policy-agent", "CHECK_LATE_DELIVERY_POLICY")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="late_delivery")
    ctx.policy_decided("LATE_DELIVERY_FREIGHT_REFUND", pol_ev)
    ctx.handoff("policy-agent", "POLICY_APPLIED")

    limit_dates = [
        _parse_dt(str(it["shipping_limit_date"])) for it in items if it.get("shipping_limit_date")
    ]
    if not limit_dates and ship_data.get("shipping_limit_date"):
        limit_dates = [_parse_dt(str(ship_data["shipping_limit_date"]))]
    handed_str = ship_data.get("handed_to_carrier_at")
    if not limit_dates or not handed_str:
        return _insufficient_draft(
            ctx,
            cause_code="HANDOVER_TIMESTAMP_MISSING",
            confidence=0.3,
            affected_entities=entities,
            data_conflicts=data_conflicts,
        )

    latest_limit = max(limit_dates)
    handed_dt = _parse_dt(str(handed_str))
    freight_total = round(sum(float(it["freight_value"]) for it in items), 2)

    if handed_dt > latest_limit:
        primary_issue = "late_delivery_seller"
        cause_code = "SELLER_LATE_HANDOVER_TO_CARRIER"
        parties = (
            [{"party_type": "seller", "party_id": sid} for sid in seller_ids]
            if seller_ids
            else [{"party_type": "unknown", "party_id": None}]
        )
    else:
        primary_issue = "late_delivery_logistics"
        cause_code = "CARRIER_TRANSIT_DELAY"
        parties = [{"party_type": "logistics_provider", "party_id": ship_data.get("carrier_id")}]

    return _make_output(
        ctx,
        primary_issue=primary_issue,
        case_status="action_required",
        confidence=conf,
        affected_entities=entities,
        ranked_causes=[{"cause_code": cause_code, "rank": 1}],
        responsible_parties=parties,
        data_conflicts=data_conflicts,
        recommended_refund_brl=freight_total,
        refund_lines=[
            {
                "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                "amount_brl": freight_total,
                "entity_id": order_id,
            }
        ],
        resolution_actions=["REFUND_SHIPPING_FEE", "NOTIFY_CUSTOMER"],
    )


async def _handle_payment(
    ctx: _InvestigationContext,
    *,
    order_id: str,
    customer_id: str | None,
    entities: dict[str, list[str]],
) -> dict[str, Any]:
    """Investigate payment disputes using order items, payments, and payments policy."""
    ctx.assign("order-agent", "LOOKUP_ITEMS")
    items_ev = await ctx.call_tool("order-agent", "get_order_items", order_id=order_id)
    items = items_ev["data"].get("items") or []
    entities["item_ids"] = [str(it["item_id"]) for it in items if it.get("item_id")]
    entities["seller_ids"] = _dedup([str(it["seller_id"]) for it in items if it.get("seller_id")])
    ctx.handoff("order-agent", "ITEMS_LOADED")

    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await ctx.call_tool("payment-agent", "get_payments", order_id=order_id)
    payments = pay_ev["data"].get("payments") or []
    captured = [p for p in payments if p.get("status") == "captured"]
    entities["payment_references"] = [
        str(p["payment_reference"]) for p in captured if p.get("payment_reference")
    ]
    ctx.handoff("payment-agent", "PAYMENTS_CHECKED")

    ctx.assign("policy-agent", "CHECK_PAYMENTS_POLICY")
    pol_ev = await ctx.call_tool("policy-agent", "get_policy", topic="payments")

    items_total = round(sum(float(it["price"]) + float(it["freight_value"]) for it in items), 2)
    captured_total = round(sum(float(p["payment_value"]) for p in captured), 2)

    sorted_captured = sorted(
        captured,
        key=lambda p: (int(p.get("payment_sequential", 0)), str(p.get("captured_at") or "")),
    )
    groups: dict[tuple[Any, float], list[dict[str, Any]]] = {}
    for payment in sorted_captured:
        key = (payment.get("authorization_id"), round(float(payment["payment_value"]), 2))
        groups.setdefault(key, []).append(payment)
    duplicates = [p for group in groups.values() if len(group) >= 2 for p in group[1:]]

    if duplicates:
        ctx.policy_decided("DUPLICATE_CAPTURE_REFUND", pol_ev)
        ctx.handoff("policy-agent", "POLICY_APPLIED")
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": round(float(p["payment_value"]), 2),
                "entity_id": str(p["payment_reference"]),
            }
            for p in duplicates
        ]
        total = round(sum(line["amount_brl"] for line in refund_lines), 2)
        return _make_output(
            ctx,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=0.95,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "DUPLICATE_PAYMENT_CAPTURE", "rank": 1}],
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            data_conflicts=[],
            recommended_refund_brl=total,
            refund_lines=refund_lines,
            resolution_actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
        )

    if items and (captured_total - items_total) > 0.01:
        diff = round(captured_total - items_total, 2)
        entity_id = (
            str(captured[0]["payment_reference"])
            if len(captured) == 1 and captured[0].get("payment_reference")
            else order_id
        )
        ctx.policy_decided("OVERCHARGE_REFUND_DIFFERENCE", pol_ev)
        ctx.handoff("policy-agent", "POLICY_APPLIED")
        return _make_output(
            ctx,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=0.95,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "CAPTURED_AMOUNT_EXCEEDS_ORDER_TOTAL", "rank": 1}],
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            data_conflicts=[],
            recommended_refund_brl=diff,
            refund_lines=[
                {
                    "reason_code": "PAYMENT_OVERCHARGE_REFUND",
                    "amount_brl": diff,
                    "entity_id": entity_id,
                }
            ],
            resolution_actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
        )

    if len(captured) >= 2 and abs(captured_total - items_total) <= 0.02:
        ctx.policy_decided("VALID_SPLIT_PAYMENT", pol_ev)
        ctx.handoff("policy-agent", "POLICY_APPLIED")
        return _make_output(
            ctx,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=0.95,
            affected_entities=entities,
            ranked_causes=[{"cause_code": "VALID_SPLIT_PAYMENT_MATCHES_TOTAL", "rank": 1}],
            responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_SPLIT_PAYMENT_BREAKDOWN"],
        )

    ctx.policy_decided("PAYMENT_MATCHES_ORDER_TOTAL", pol_ev)
    ctx.handoff("policy-agent", "POLICY_APPLIED")
    return _make_output(
        ctx,
        primary_issue="unsupported_claim",
        case_status="no_action",
        confidence=0.9,
        affected_entities=entities,
        ranked_causes=[{"cause_code": "PAYMENT_MATCHES_ORDER_TOTAL", "rank": 1}],
        responsible_parties=[{"party_type": "customer", "party_id": customer_id}],
        data_conflicts=[],
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["EXPLAIN_PAYMENT_RECEIPT"],
    )


def _verify_output(ctx: _InvestigationContext, draft: dict[str, Any]) -> dict[str, Any]:
    """Verify cross-field invariants, evidence ownership, money math, and confidence bounds."""
    assessment = draft["assessment"]
    financial = draft["financial_resolution"]
    refund_lines = financial["refund_lines"]
    recommended = round(float(financial["recommended_refund_brl"]), 2)
    lines_sum = round(sum(float(line["amount_brl"]) for line in refund_lines), 2)
    refs = draft["evidence_refs"]
    actions = draft["resolution_actions"]
    seller_ids = set(draft["affected_entities"]["seller_ids"])
    parties = draft["root_cause_analysis"]["responsible_parties"]
    confidence = float(assessment["confidence"])

    valid_refs = bool(refs) and all(ref in ctx.received_refs for ref in refs)
    if not ctx.received_refs and assessment["primary_issue"] == "insufficient_evidence":
        valid_refs = refs == []

    sellers_ok = all(
        p["party_id"] in seller_ids for p in parties if p.get("party_type") == "seller"
    )
    status = assessment["case_status"]
    issue = assessment["primary_issue"]
    actions_ok = status != "action_required" or (
        len(actions) >= 1 and len(actions) == len(set(actions))
    )
    checks_ok = (
        valid_refs
        and lines_sum == recommended
        and 0.0 <= confidence <= 1.0
        and sellers_ok
        and (status != "no_action" or (recommended == 0.0 and not refund_lines))
        and actions_ok
        and (
            issue != "insufficient_evidence"
            or (
                status == "needs_investigation"
                and recommended == 0.0
                and not refund_lines
                and confidence <= 0.4
            )
        )
    )

    if checks_ok:
        ctx.trace.emit(
            case_id=ctx.cid,
            event_type="verification_completed",
            actor="verifier",
            decision_code="PASS",
            evidence_refs=refs[:20],
        )
        return draft

    safe_refs = [ref for ref in refs if ref in ctx.received_refs]
    ctx.cited_refs = safe_refs
    downgraded = _insufficient_draft(
        ctx,
        cause_code="VERIFICATION_INVARIANT_FAILED",
        confidence=0.2,
        affected_entities=draft["affected_entities"],
        data_conflicts=draft["data_conflicts"],
    )
    ctx.trace.emit(
        case_id=ctx.cid,
        event_type="verification_completed",
        actor="verifier",
        decision_code="DOWNGRADED_VERIFICATION_FAILED",
        evidence_refs=safe_refs[:20],
    )
    return downgraded


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinate specialist agents over MCP Evidence Gateway and verify the final conclusion."""
    ctx = _InvestigationContext(case=case, gateway=gateway, trace=trace)
    referenced = case.get("referenced_order_ids") or []
    order_id = str(referenced[0]) if referenced else None

    if not order_id:
        ctx.assign("order-agent", "MISSING_ORDER_ID")
        ctx.handoff("order-agent", "NO_ORDER_ID")
        return _verify_output(
            ctx,
            _insufficient_draft(ctx, cause_code="MISSING_ORDER_ID", confidence=0.25),
        )

    ctx.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await ctx.call_tool("order-agent", "get_order", order_id=order_id)
    order_data = order_ev["data"]
    if order_data.get("found") is False:
        ctx.handoff("order-agent", "ORDER_NOT_FOUND")
        return _verify_output(
            ctx,
            _insufficient_draft(ctx, cause_code="ORDER_NOT_FOUND", confidence=0.3),
        )
    ctx.handoff("order-agent", "ORDER_FOUND")

    order_status = str(order_data.get("order_status") or "")
    customer_id = order_data.get("customer_id") or case.get("customer_id")
    message = str(case.get("customer_message") or "")
    claim_hint = _classify_claim_hint(message)
    entities: dict[str, list[str]] = {
        "order_ids": [order_id],
        "item_ids": [],
        "seller_ids": [],
        "payment_references": [],
        "shipment_ids": [],
    }

    if order_status in ("canceled", "unavailable"):
        draft = await _handle_refund_or_canceled(
            ctx,
            order_id=order_id,
            customer_id=str(customer_id) if customer_id else None,
            order_status=order_status,
            entities=entities,
        )
    elif claim_hint == "delivery":
        draft = await _handle_delivery(
            ctx,
            order_id=order_id,
            customer_id=str(customer_id) if customer_id else None,
            order_data=order_data,
            message=message,
            entities=entities,
        )
    else:
        draft = await _handle_payment(
            ctx,
            order_id=order_id,
            customer_id=str(customer_id) if customer_id else None,
            entities=entities,
        )

    return _verify_output(ctx, draft)
