from __future__ import annotations

from . import OUTPUT_SCHEMA_VERSION

from datetime import datetime
from decimal import Decimal, InvalidOperation
import math
import re
from typing import Any

from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter


# CP3.6: Compare evidence timestamps without treating missing values as conflicts.
def _delivery_source(policy: dict[str, Any]) -> str | None:
    # Accept only explicit preferences for the actual delivery timestamp.
    # Unknown policy language is not a license to choose a source.
    choices = set()
    for key, value in policy.items():
        key = str(key).lower().replace("_", " ")
        if not isinstance(value, str):
            continue
        text = value.lower().replace("_", " ")
        scoped = any(word in key + " " + text for word in (
            "delivered", "delivery date", "delivery timestamp", "actual delivery",
        ))
        if not scoped:
            continue
        if text.strip() in ("shipment", "get shipment"):
            choices.add("shipment")
        elif text.strip() in ("order", "get order"):
            choices.add("order")
        else:
            for first, second in (("shipment", "order"), ("order", "shipment")):
                if re.search(
                    rf"(?:prefer|trust|use|prioriti[sz]e)\s+(?:the\s+)?(?:get\s+)?{first}\b.*(?:over|rather than|instead of)\s+(?:the\s+)?(?:get\s+)?{second}\b",
                    text,
                ) or re.search(
                    rf"\b{first}\b.*(?:takes precedence over|is authoritative over|wins over)\s+(?:the\s+)?{second}\b",
                    text,
                ):
                    choices.add(first)
    return next(iter(choices)) if len(choices) == 1 else None


async def _solve_case_candidate(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter,
    registry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Implement the L3A coordinator and specialist-agent workflow here.

    The starter kit intentionally does not generate a fallback answer: submitting an
    invented answer or evidence reference would violate the evidence contract.

    ``gateway`` is idempotent and retries transient failures (see resilience.py):
    - ``await gateway.call(...)`` raises ``GatewayError`` when a source stays unreachable;
      the CLI then writes an ``insufficient_evidence`` fallback for the case.
    - ``await gateway.try_call(...)`` returns a ``ToolOutcome`` instead, so an agent can
      degrade (e.g. ``needs_investigation``) while keeping the evidence it did receive.
    An optional LLM goes through ``llm_gateway.build_llm_gateway_from_env()`` and must always
    be given a rule-based ``fallback``.
    """

    case_id = case["case_id"]
    order_ids = case.get("referenced_order_ids", [])
    evidence_refs: list[str] = []

    # CP2: Coordinator trace helpers
    def assign(agent: str, code: str) -> None:
        trace.emit(
            case_id=case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=agent,
            decision_code=code,
        )

    def consumed(
        agent: str, tool: str, evidence: dict[str, Any]
    ) -> None:
        ref = evidence["evidence_ref"]
        registry[ref] = evidence

        if ref not in evidence_refs:
            evidence_refs.append(ref)

        trace.emit(
            case_id=case_id,
            event_type="tool_result_consumed",
            actor=agent,
            tool_name=tool,
            evidence_refs=[ref],
        )

    def handoff(agent: str, code: str) -> None:
        trace.emit(
            case_id=case_id,
            event_type="handoff",
            actor=agent,
            target="coordinator",
            decision_code=code,
        )

    # Validate the referenced order.
    if not order_ids:
        return insufficient_evidence_output(
            case_id,
            reason="NO_ORDER_REFERENCE",
        )

    order_id = order_ids[0]

    # Order Agent
    assign("order-agent", "LOOKUP_ORDER")

    order_evidence = await gateway.call(
        "get_order",
        case_id=case_id,
        order_id=order_id,
    )

    consumed("order-agent", "get_order", order_evidence)

    order = order_evidence["data"]

    if not order.get("found", True):
        handoff("order-agent", "ORDER_NOT_FOUND")

        return insufficient_evidence_output(
            case_id,
            reason="ORDER_NOT_FOUND",
            evidence_refs=evidence_refs,
        )

    handoff("order-agent", "ORDER_FOUND")
    # Temporary output until specialist agents are implemented.
    # TODO: Implement Payment Agent.
    # TODO: Implement Shipment Agent.
    # TODO: Implement Refund Agent.
    # TODO: Implement Policy Agent.
    # TODO: Implement Verifier Agent.

    # CP2: Payment Agent
    assign("payment-agent", "CHECK_PAYMENTS")

    payment_evidence = await gateway.call(
        "get_payments",
        case_id=case_id,
        order_id=order_id,
    )

    consumed(
        "payment-agent",
        "get_payments",
        payment_evidence,
    )

    item_evidence = await gateway.call(
        "get_order_items",
        case_id=case_id,
        order_id=order_id,
    )

    consumed(
        "payment-agent",
        "get_order_items",
        item_evidence,
    )

    payments = payment_evidence["data"].get("payments", [])
    items = item_evidence["data"].get("items", [])

    expected_total = round(
        sum(
            float(item["price"])
            + float(item["freight_value"])
            for item in items
        ),
        2,
    )

    handoff("payment-agent", "PAYMENT_EVIDENCE_COLLECTED")

    # CP2.3: Payment Policy Agent
    assign("policy-agent", "LOOKUP_PAYMENT_POLICY")

    policy_evidence = await gateway.call(
        "get_policy",
        case_id=case_id,
        topic="payments",
    )

    consumed(
        "policy-agent",
        "get_policy",
        policy_evidence,
    )

    payment_policy = policy_evidence["data"]

    handoff("policy-agent", "PAYMENT_POLICY_COLLECTED")

    # CP2.4: Payment Classification Logic
    captured_payments = [
        payment
        for payment in payments
        if payment.get("status") == "captured"
    ]

    captured_total = round(
        sum(
            float(payment["payment_value"])
            for payment in captured_payments
        ),
        2,
    )

    # Detect duplicate captures.
    seen_captures = set()
    duplicate_payments = []

    for payment in captured_payments:
        authorization = payment.get("authorization_id")
        amount = round(float(payment["payment_value"]), 2)

        if not authorization:
            continue

        capture_key = (authorization, amount)

        if capture_key in seen_captures:
            duplicate_payments.append(payment)
        else:
            seen_captures.add(capture_key)

    payment_issue = None
    refund_amount = 0.0

    # Priority 1: Duplicate charge.
    if duplicate_payments and payment_policy.get("duplicate_capture"):
        payment_issue = "duplicate_charge"

        refund_amount = round(
            sum(
                float(payment["payment_value"])
                for payment in duplicate_payments
            ),
            2,
        )

    # Priority 2: Payment mismatch.
    elif items and captured_total > expected_total and payment_policy.get("overcharge"):
        payment_issue = "payment_mismatch"
        refund_amount = round(
            captured_total - expected_total,
            2,
        )

    # Priority 3: Valid split payment.
    elif (
        items
        and len(captured_payments) > 1
        and captured_total == expected_total
        and payment_policy.get("split_payment")
    ):
        payment_issue = "valid_split_payment"
        refund_amount = 0.0

    # Temporary debug: inspect payment decisions.


    # CP3.1: Refund Agent
    assign("refund-agent", "CHECK_REFUNDS")

    refund_evidence = await gateway.call(
        "get_refunds",
        case_id=case_id,
        order_id=order_id,
    )

    consumed(
        "refund-agent",
        "get_refunds",
        refund_evidence,
    )

    refunds = refund_evidence["data"].get("refunds", [])

    handoff("refund-agent", "REFUND_EVIDENCE_COLLECTED")

    # Refund Policy
    assign("policy-agent", "LOOKUP_REFUND_POLICY")

    refund_policy_evidence = await gateway.call(
        "get_policy",
        case_id=case_id,
        topic="refund",
    )

    consumed(
        "policy-agent",
        "get_policy",
        refund_policy_evidence,
    )

    refund_policy = refund_policy_evidence["data"]

    # Refund SLA Policy
    refund_sla_evidence = await gateway.call(
        "get_policy",
        case_id=case_id,
        topic="refund_sla",
    )

    consumed(
        "policy-agent",
        "get_policy",
        refund_sla_evidence,
    )

    refund_sla = refund_sla_evidence["data"]

    handoff("policy-agent", "REFUND_POLICY_COLLECTED")


    # CP3.2: Refund Classification and Decision
    message = case.get("customer_message", "").lower()

    refund_issue = None
    refund_case_status = None
    refund_cause = None
    refund_actions = []
    refund_decision_lines = []
    refund_party = "unknown"
    refund_decision_amount = 0.0

    # Only handle refund-related complaints.
    if refunds and "refund" in message:

        failed_refunds = [
            refund
            for refund in refunds
            if refund.get("status") == "failed"
        ]

        pending_refunds = [
            refund
            for refund in refunds
            if refund.get("status") == "pending"
        ]

        # Priority 1: Failed refund.
        if failed_refunds and refund_sla.get("failed_refund"):

            refund_issue = "refund_failed"
            refund_case_status = "action_required"
            refund_cause = "REFUND_FAILED"
            refund_party = "payment_provider"
            refund_actions = ["REISSUE_REFUND"]

            for refund in failed_refunds:
                refund_decision_lines.append({
                    "reason_code": "REFUND_FAILED",
                    "amount_brl": round(float(refund["amount"]), 2),
                    "entity_id": refund["refund_id"],
                })

            refund_decision_amount = round(
                sum(
                    line["amount_brl"]
                    for line in refund_decision_lines
                ),
                2,
            )

        # Priority 2: Pending refund within SLA.
        elif (
            pending_refunds
            and refund_sla.get("pending_within_sla")
        ):

            try:
                received_at = datetime.fromisoformat(
                    case["received_at"].replace("Z", "+00:00")
                )

                within_sla = all(
                    received_at.date()
                    <= datetime.fromisoformat(
                        refund["expected_by"]
                    ).date()
                    for refund in pending_refunds
                )

            except (KeyError, ValueError, TypeError):
                within_sla = False

            if within_sla:
                refund_issue = "refund_pending"
                refund_case_status = "no_action"
                refund_cause = "REFUND_WITHIN_SLA"
                refund_actions = [
                    "INFORM_CUSTOMER_EXPECTED_REFUND_DATE"
                ]

        # Build refund decision output.
        if refund_issue is not None:

            output = {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "case_id": case_id,

                "assessment": {
                    "primary_issue": refund_issue,
                    "case_status": refund_case_status,
                    "confidence": 0.8,
                },

                "affected_entities": {
                    "order_ids": [order_id],
                    "item_ids": [],
                    "seller_ids": [],
                    "payment_references": list(dict.fromkeys(
                        refund["payment_reference"]
                        for refund in refunds
                        if refund.get("payment_reference")
                    )),
                    "shipment_ids": [],
                },

                "root_cause_analysis": {
                    "ranked_causes": [{
                        "cause_code": refund_cause,
                        "rank": 1,
                    }],
                    "responsible_parties": [{
                        "party_type": refund_party,
                        "party_id": None,
                    }],
                },

                "evidence_refs": evidence_refs,
                "data_conflicts": [],

                "financial_resolution": {
                    "currency": "BRL",
                    "recommended_refund_brl": refund_decision_amount,
                    "refund_lines": refund_decision_lines,
                },

                "resolution_actions": refund_actions,
            }

            return output



    # CP3.3: Canceled and Unavailable Orders
    order_status = str(order.get("order_status", "")).lower()

    if (
        order_status in ("canceled", "unavailable")
        and captured_total > 0
        and refund_policy.get(
            "canceled_or_unavailable_after_payment"
        )
    ):

        # Avoid issuing another refund when one already exists.
        if refunds:
            return insufficient_evidence_output(
                case_id,
                reason="EXISTING_REFUND_REQUIRES_REVIEW",
                evidence_refs=evidence_refs,
            )

        seller_ids = list(dict.fromkeys(
            item["seller_id"]
            for item in items
            if item.get("seller_id")
        ))

        item_ids = list(dict.fromkeys(
            str(item["item_id"])
            for item in items
            if item.get("item_id") is not None
        ))

        responsible_parties = [{
            "party_type": "unknown",
            "party_id": None,
        }]

        # Collect seller evidence for unavailable orders.
        if order_status == "unavailable":

            assign("seller-agent", "CHECK_SELLERS")

            for seller_id in seller_ids:

                seller_evidence = await gateway.call(
                    "get_seller",
                    case_id=case_id,
                    seller_id=seller_id,
                )

                consumed(
                    "seller-agent",
                    "get_seller",
                    seller_evidence,
                )

            handoff(
                "seller-agent",
                (
                    "SELLER_EVIDENCE_COLLECTED"
                    if seller_ids
                    else "NO_SELLER_EVIDENCE"
                ),
            )

            order_issue = "unavailable_order_paid"
            order_cause = "UNAVAILABLE_AFTER_PAYMENT"

        else:
            order_issue = "canceled_order_paid"
            order_cause = "CANCELED_AFTER_PAYMENT"

        # Apply full-refund policy.
        order_refund_amount = captured_total

        output = {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": case_id,

            "assessment": {
                "primary_issue": order_issue,
                "case_status": "action_required",
                "confidence": 0.8,
            },

            "affected_entities": {
                "order_ids": [order_id],
                "item_ids": item_ids,
                "seller_ids": seller_ids,
                "payment_references": list(dict.fromkeys(
                    payment["payment_reference"]
                    for payment in captured_payments
                    if payment.get("payment_reference")
                )),
                "shipment_ids": [],
            },

            "root_cause_analysis": {
                "ranked_causes": [{
                    "cause_code": order_cause,
                    "rank": 1,
                }],
                "responsible_parties": responsible_parties,
            },

            "evidence_refs": evidence_refs,
            "data_conflicts": [],

            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": order_refund_amount,
                "refund_lines": [{
                    "reason_code": order_cause,
                    "amount_brl": order_refund_amount,
                    "entity_id": order_id,
                }],
            },

            "resolution_actions": [
                "REFUND_FULL_CAPTURED_AMOUNT"
            ],
        }

        return output


    # CP2.5: Payment Decision Output
    if payment_issue is not None:

        # Only resolve payment-related complaints at this stage.
        message = case.get("customer_message", "").lower()

        payment_keywords = (
            "charged",
            "charge",
            "payment",
            "paid",
            "debited",
            "installment",
            "overcharged",
            "amount taken",
            "does not match",
            "wrong amount",
            "incorrect amount",
        )

        other_issue_keywords = (
            "canceled",
            "cancelled",
            "unavailable",
            "out of stock",
            "late",
            "delivery",
            "refund pending",
            "refund failed",
        )

        is_payment_claim = any(
            keyword in message
            for keyword in payment_keywords
        )

        has_other_issue = any(
            keyword in message
            for keyword in other_issue_keywords
        )

        if is_payment_claim and not has_other_issue:

            refund_lines = []

            if payment_issue == "duplicate_charge":
                cause_code = "DUPLICATE_CAPTURE"
                actions = ["REFUND_DUPLICATE_CAPTURE"]

                for payment in duplicate_payments:
                    refund_lines.append({
                        "reason_code": cause_code,
                        "amount_brl": round(
                            float(payment["payment_value"]), 2
                        ),
                        "entity_id": payment["payment_reference"],
                    })

            elif payment_issue == "payment_mismatch":
                cause_code = "PAYMENT_OVERCHARGE"
                actions = ["REFUND_OVERCHARGE"]

                refund_lines.append({
                    "reason_code": cause_code,
                    "amount_brl": refund_amount,
                    "entity_id": order_id,
                })

            else:
                cause_code = "VALID_SPLIT_PAYMENT"
                actions = ["EXPLAIN_SPLIT_PAYMENT"]

            output = {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "case_id": case_id,

                "assessment": {
                    "primary_issue": payment_issue,
                    "case_status": (
                        "action_required"
                        if refund_amount > 0
                        else "no_action"
                    ),
                    "confidence": 0.8,
                },

                "affected_entities": {
                    "order_ids": [order_id],
                    "item_ids": [],
                    "seller_ids": [],
                    "payment_references": list(dict.fromkeys(
                        payment["payment_reference"]
                        for payment in captured_payments
                        if payment.get("payment_reference")
                    )),
                    "shipment_ids": [],
                },

                "root_cause_analysis": {
                    "ranked_causes": [
                        {
                            "cause_code": cause_code,
                            "rank": 1,
                        }
                    ],
                    "responsible_parties": [
                        {
                            "party_type": "unknown",
                            "party_id": None,
                        }
                    ],
                },

                "evidence_refs": evidence_refs,
                "data_conflicts": [],

                "financial_resolution": {
                    "currency": "BRL",
                    "recommended_refund_brl": refund_amount,
                    "refund_lines": refund_lines,
                },

                "resolution_actions": actions,
            }

            return output



    # CP3.4: Shipment Agent
    assign("shipment-agent", "CHECK_SHIPMENT")

    shipment_evidence = await gateway.call(
        "get_shipment",
        case_id=case_id,
        order_id=order_id,
    )

    consumed(
        "shipment-agent",
        "get_shipment",
        shipment_evidence,
    )

    shipment = shipment_evidence["data"]

    handoff(
        "shipment-agent",
        "SHIPMENT_EVIDENCE_COLLECTED",
    )

    # CP3.4: Delivery Policy
    assign("policy-agent", "LOOKUP_DELIVERY_POLICY")

    delivery_policy_evidence = await gateway.call(
        "get_policy",
        case_id=case_id,
        topic="late_delivery",
    )

    consumed(
        "policy-agent",
        "get_policy",
        delivery_policy_evidence,
    )

    delivery_policy = delivery_policy_evidence["data"]

    handoff(
        "policy-agent",
        "DELIVERY_POLICY_COLLECTED",
    )


    # CP3.6: Compare actual delivery timestamps before classification.
    data_conflicts: list[dict[str, Any]] = []
    order_delivered = order.get("delivered_at") or order.get("order_delivered_customer_date")
    shipment_delivered = shipment.get("delivered_at")
    selected_delivered = shipment_delivered
    if order_delivered and shipment_delivered:
        try:
            order_time = datetime.fromisoformat(order_delivered)
            shipment_time = datetime.fromisoformat(shipment_delivered)
        except (ValueError, TypeError):
            return insufficient_evidence_output(
                case_id, reason="INVALID_DELIVERY_SOURCE_TIMESTAMP", evidence_refs=evidence_refs
            )
        if order_time != shipment_time:
            assign("policy-agent", "RESOLVE_DELIVERY_SOURCE_CONFLICT")
            source_evidence = await gateway.call(
                "get_policy", case_id=case_id, topic="data_sources"
            )
            consumed("policy-agent", "get_policy", source_evidence)
            source_policy = source_evidence["data"]
            selected = _delivery_source(source_policy)
            conflict = {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": selected,
                "resolution_code": (
                    "PREFER_" + selected.upper() if selected else "UNRESOLVED_SOURCE_POLICY"
                ),
            }
            data_conflicts.append(conflict)
            handoff("policy-agent", conflict["resolution_code"])
            print(case_id, "DATA_SOURCE_POLICY:", source_policy,
                  "SELECTED:", selected)
            if selected is None:
                fallback = insufficient_evidence_output(
                    case_id, reason="UNRESOLVED_SOURCE_POLICY", evidence_refs=evidence_refs
                )
                fallback["data_conflicts"] = data_conflicts
                return fallback
            selected_delivered = order_delivered if selected == "order" else shipment_delivered

    # CP3.5: Shipment Classification and Decision

    message = case.get("customer_message", "").lower()

    delivery_keywords = (
        "late",
        "delay",
        "delayed",
        "delivery",
        "delivered",
        "arrived",
        "shipping",
        "package",
        "promised date",
        "after the promised date",
        "came way after",
        "never received",
        "not received",
        "did not receive",
        "haven't received",
    )

    is_delivery_claim = any(
        keyword in message
        for keyword in delivery_keywords
    )

    shipment_issue = None
    shipment_cause = None
    shipment_case_status = None
    shipment_actions = []
    shipment_refund_lines = []
    shipment_refund_amount = 0.0
    shipment_parties = []

    shipment_item_ids = list(dict.fromkeys(
        str(item["item_id"])
        for item in items
        if item.get("item_id") is not None
    ))

    shipment_seller_ids = list(dict.fromkeys(
        item["seller_id"]
        for item in items
        if item.get("seller_id")
    ))

    if is_delivery_claim and shipment.get("status") == "delivered":

        try:
            delivered_at = datetime.fromisoformat(
                selected_delivered
            )

            estimated_at = datetime.fromisoformat(
                order.get("order_estimated_delivery_date")
                or shipment["estimated_delivery_date"]
            )

            handed_at = datetime.fromisoformat(
                shipment["handed_to_carrier_at"]
            )

            item_limits = [
                datetime.fromisoformat(item["shipping_limit_date"])
                for item in items
                if item.get("shipping_limit_date")
            ]

            shipping_limit = (
                max(item_limits)
                if item_limits
                else None
            )

            late_days = max(
                0,
                (delivered_at.date() - estimated_at.date()).days,
            )

        except (KeyError, ValueError, TypeError):
            return insufficient_evidence_output(
                case_id,
                reason="INVALID_SHIPMENT_TIMESTAMPS",
                evidence_refs=evidence_refs,
            )

        # Delivery delay: determine responsible party.
        if (
            late_days > 0
            and shipping_limit is not None
            and items
            and delivery_policy.get("responsibility")
            and delivery_policy.get("compensation")
        ):

            shipment_refund_amount = round(
                sum(
                    float(item["freight_value"])
                    for item in items
                ),
                2,
            )

            shipment_case_status = "action_required"
            shipment_actions = ["REFUND_FREIGHT_VALUE"]

            # Seller handed the order over late.
            if handed_at > shipping_limit:

                shipment_issue = "late_delivery_seller"
                shipment_cause = "LATE_SELLER_HANDOFF"

                shipment_parties = [
                    {
                        "party_type": "seller",
                        "party_id": seller_id,
                    }
                    for seller_id in shipment_seller_ids
                ]

                if not shipment_parties:
                    shipment_parties = [{
                        "party_type": "seller",
                        "party_id": None,
                    }]

            # Seller handed the order over on time.
            else:

                shipment_issue = "late_delivery_logistics"
                shipment_cause = "LOGISTICS_DELIVERY_DELAY"

                shipment_parties = [{
                    "party_type": "logistics_provider",
                    "party_id": shipment.get("carrier_id"),
                }]

            shipment_refund_lines = [{
                "reason_code": shipment_cause,
                "amount_brl": shipment_refund_amount,
                "entity_id": order_id,
            }]

        # Customer claims late delivery, but evidence
        # shows that the order arrived on time.
        elif (
            late_days == 0
            and delivery_policy.get("definition")
            and any(
                keyword in message
                for keyword in (
                    "late",
                    "delay",
                    "delayed",
                    "after the promised date",
                    "came way after",
                    "never received",
                    "not received",
                    "did not receive",
                    "haven't received",
                )
            )
        ):

            shipment_issue = "unsupported_claim"
            shipment_cause = "DELIVERY_NOT_LATE"
            shipment_case_status = "no_action"
            shipment_refund_amount = 0.0
            shipment_actions = ["EXPLAIN_ON_TIME_DELIVERY"]

            shipment_parties = [{
                "party_type": "unknown",
                "party_id": None,
            }]

        # Build shipment decision output.
        if shipment_issue is not None:

            output = {
                "schema_version": OUTPUT_SCHEMA_VERSION,
                "case_id": case_id,

                "assessment": {
                    "primary_issue": shipment_issue,
                    "case_status": shipment_case_status,
                    "confidence": 0.8,
                },

                "affected_entities": {
                    "order_ids": [order_id],
                    "item_ids": shipment_item_ids,
                    "seller_ids": shipment_seller_ids,
                    "payment_references": [],
                    "shipment_ids": (
                        [shipment["shipment_id"]]
                        if shipment.get("shipment_id")
                        else []
                    ),
                },

                "root_cause_analysis": {
                    "ranked_causes": [{
                        "cause_code": shipment_cause,
                        "rank": 1,
                    }],
                    "responsible_parties": shipment_parties,
                },

                "evidence_refs": evidence_refs,
                "data_conflicts": data_conflicts,

                "financial_resolution": {
                    "currency": "BRL",
                    "recommended_refund_brl": shipment_refund_amount,
                    "refund_lines": shipment_refund_lines,
                },

                "resolution_actions": shipment_actions,
            }

            return output



    fallback = insufficient_evidence_output(
        case_id,
        reason="WORKFLOW_INCOMPLETE",
        evidence_refs=evidence_refs,
    )
    fallback["data_conflicts"] = data_conflicts
    return fallback

# CP3.7: Central verifier — checks every normally returned candidate.
def _verify_candidate(
    output: dict[str, Any],
    case: dict[str, Any],
    registry: dict[str, dict[str, Any]],
) -> list[str]:
    errors: list[str] = []
    if output.get("case_id") != case["case_id"]:
        errors.append("CASE_ID_MISMATCH")

    assessment = output["assessment"]
    financial = output["financial_resolution"]
    status = assessment["case_status"]
    issue = assessment["primary_issue"]

    try:
        confidence = float(assessment["confidence"])
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            errors.append("INVALID_CONFIDENCE")
        if issue == "insufficient_evidence" and confidence > 0.3:
            errors.append("INSUFFICIENT_EVIDENCE_CONFIDENCE")
    except (ValueError, TypeError):
        errors.append("INVALID_CONFIDENCE")

    try:
        total = Decimal(str(financial["recommended_refund_brl"]))
        amounts = [
            Decimal(str(line["amount_brl"]))
            for line in financial["refund_lines"]
        ]
        if not all(x.is_finite() and x >= 0 for x in [total, *amounts]):
            errors.append("INVALID_REFUND_AMOUNT")
        elif total.quantize(Decimal("0.01")) != sum(
            amounts, Decimal("0")
        ).quantize(Decimal("0.01")):
            errors.append("REFUND_TOTAL_MISMATCH")
        if (status == "no_action" or issue == "insufficient_evidence") and (
            total != 0 or any(x != 0 for x in amounts)
        ):
            errors.append("REFUND_NOT_ALLOWED")
    except (InvalidOperation, ValueError, TypeError):
        errors.append("INVALID_REFUND_AMOUNT")

    if status == "action_required" and not output["resolution_actions"]:
        errors.append("MISSING_ACTION")

    refs = output["evidence_refs"]
    if set(refs) - registry.keys():
        errors.append("UNKNOWN_EVIDENCE_REF")
    if issue != "insufficient_evidence" and not refs:
        errors.append("MISSING_EVIDENCE")

    # Build entity sets exclusively from cited, case-local evidence.
    field_map = {
        "order_id": "order_ids",
        "item_id": "item_ids",
        "seller_id": "seller_ids",
        "payment_reference": "payment_references",
        "shipment_id": "shipment_ids",
        "refund_id": "refund_ids",
    }
    allowed = {name: set() for name in field_map.values()}

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key in field_map and isinstance(item, (str, int)):
                    allowed[field_map[key]].add(str(item))
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    for ref in refs:
        if ref in registry:
            collect(registry[ref].get("data", {}))

    referenced = set(case.get("referenced_order_ids", []))
    for name, ids in output["affected_entities"].items():
        if name not in allowed or set(ids) - allowed[name]:
            errors.append("ENTITY_NOT_IN_EVIDENCE")
        if name == "order_ids" and set(ids) - referenced:
            errors.append("ORDER_OUTSIDE_CASE")

    refund_entities = (
        allowed["order_ids"] | allowed["payment_references"] |
        allowed["refund_ids"]
    )
    for line in financial["refund_lines"]:
        if line["entity_id"] not in refund_entities:
            errors.append("REFUND_ENTITY_NOT_IN_EVIDENCE")

    return list(dict.fromkeys(errors))


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Run the existing coordinator and verify its candidate before finalizing."""
    registry: dict[str, dict[str, Any]] = {}
    candidate = await _solve_case_candidate(case, gateway, trace, registry)
    cid = case["case_id"]

    trace.emit(
        case_id=cid, event_type="task_assigned", actor="coordinator",
        target="verifier-agent", decision_code="VERIFY_CANDIDATE",
    )

    try:
        errors = _verify_candidate(candidate, case, registry)
    except (KeyError, TypeError, ValueError, AttributeError):
        errors = ["INVALID_CANDIDATE_STRUCTURE"]

    if errors:
        # Never invent evidence or silently repair a failed financial decision.
        valid_refs = [
            ref for ref in candidate.get("evidence_refs", [])
            if isinstance(ref, str) and ref in registry
        ]
        candidate = insufficient_evidence_output(
            cid, reason="VERIFIER_" + errors[0],
            evidence_refs=list(dict.fromkeys(valid_refs)),
        )

    trace.emit(
        case_id=cid, event_type="verification_completed",
        actor="verifier-agent",
        decision_code=errors[0] if errors else "PASS",
        evidence_refs=candidate["evidence_refs"],
    )
    return candidate
