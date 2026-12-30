
import json

from sqlalchemy import text
from sqlalchemy.orm import Session

# Checks the order ID first, then verifies the phone digits.
# It only returns customer/order information after both match
def get_order_details(
    db: Session,
    order_id: str,
    phone_last4: str,
) -> dict:
    """
    Retrieve order details only after verifying
    the order ID and customer's last four phone digits.
    """

    order_id = order_id.strip().upper() if order_id else ""
    phone_last4 = phone_last4.strip() if phone_last4 else ""

    if not order_id:
        return {
            "success": False,
            "message": "Please provide your order ID.",
            "verified": False,
        }

    if len(phone_last4) != 4 or not phone_last4.isdigit():
        return {
            "success": False,
            "message": "Please provide the last four digits of your registered phone number.",
            "verified": False,
        }

    query = text("""
        SELECT
            order_id,
            customer_name,
            phone_last4,
            item,
            order_value,
            payment_method,
            status,
            courier,
            tracking_number,
            expected_delivery_note,
            delivered_at
        FROM orders
        WHERE order_id = :order_id
    """)

    order = db.execute(
        query,
        {"order_id": order_id},
    ).mappings().first()

    if not order:
        return {
            "success": False,
            "message": "I could not find that order. Please check the order ID and try again.",
            "verified": False,
        }

    # Do not reveal any order information before this check.
    if order["phone_last4"] != phone_last4:
        return {
            "success": False,
            "message": "Those phone digits do not match our records. Please check and try again.",
            "verified": False,
        }

    return {
        "success": True,
        "verified": True,
        "message": "Customer verified successfully.",
        "order": {
            "order_id": order["order_id"],
            "customer_name": order["customer_name"],
            "item": order["item"],
            "order_value": float(order["order_value"]),
            "payment_method": order["payment_method"],
            "status": order["status"],
            "courier": order["courier"],
            "tracking_number": order["tracking_number"],
            "expected_delivery_note": order["expected_delivery_note"],
            "delivered_at": (
                order["delivered_at"].isoformat()
                if order["delivered_at"]
                else None
            ),
        },
    }

# Checks confirmation, locks the database row, verifies the phone number
# Checks the current status before updating it.
def cancel_order(
    db: Session,
    order_id: str,
    phone_last4: str,
    confirmed: bool,
    commit: bool = True,
) -> dict:
    """
    Cancel an order only when:
    1. The order exists.
    2. The customer is verified.
    3. The customer explicitly confirmed cancellation.
    4. The order is still Processing.
    """

    order_id = order_id.strip().upper() if order_id else ""
    phone_last4 = phone_last4.strip() if phone_last4 else ""

    if not order_id:
        return {
            "success": False,
            "message": "Please provide your order ID.",
        }

    if len(phone_last4) != 4 or not phone_last4.isdigit():
        return {
            "success": False,
            "message": "Please provide the last four digits of your registered phone number.",
        }

    if confirmed is not True:
        return {
            "success": False,
            "confirmation_required": True,
            "message": "Cancellation has not been confirmed. Please ask the customer for a clear yes.",
        }

    try:
        # Lock the order row so two simultaneous cancellation
        # requests cannot both act on the same order.
        order = db.execute(
            text("""
                SELECT
                    order_id,
                    customer_name,
                    phone_last4,
                    item,
                    status
                FROM orders
                WHERE order_id = :order_id
                FOR UPDATE
            """),
            {"order_id": order_id},
        ).mappings().first()

        if not order:
            if commit:
                db.rollback()
            return {
                "success": False,
                "message": "I could not find that order. Please check the order ID.",
            }

        # Verify identity before revealing or changing order information.
        if order["phone_last4"] != phone_last4:
            if commit:
                db.rollback()
            return {
                "success": False,
                "verified": False,
                "message": "Those phone digits do not match our records.",
            }

        if order["status"] != "Processing":
            if commit:
                db.rollback()
            return {
                "success": False,
                "verified": True,
                "current_status": order["status"],
                "message": (
                    f"This order cannot be cancelled because its current "
                    f"status is {order['status']}. Cancellation is only "
                    "available while an order is Processing."
                ),
            }

        db.execute(
            text("""
                UPDATE orders
                SET
                    status = 'Cancelled',
                    updated_at = NOW()
                WHERE order_id = :order_id
                  AND status = 'Processing'
            """),
            {"order_id": order_id},
        )

        if commit:
            db.commit()

        return {
            "success": True,
            "verified": True,
            "order_id": order_id,
            "customer_name": order["customer_name"],
            "item": order["item"],
            "status": "Cancelled",
            "message": f"Order {order_id} has been successfully cancelled.",
        }

    except Exception:
        if commit:
            db.rollback()
        raise

# records the handoff reason and summary in the call record and tool history

def transfer_to_human(
    db: Session,
    call_id: str,
    reason: str,
    summary: str,
    order_id: str | None = None,
    known_order_id: str | None = None,
    call_verified_exists: bool = False,
) -> dict:
    """
    Simulate a human handoff and save the context
    so the support person knows why the customer needs help.
    """

    reason = reason.strip() if reason else ""
    summary = summary.strip() if summary else ""
    cleaned_order_id = (
        order_id.strip().upper()
        if order_id and order_id.strip()
        else None
    )

    if call_verified_exists:
        existing_order_id = known_order_id
    else:
        call = db.execute(
            text("""
                SELECT call_id, order_id
                FROM calls
                WHERE call_id = :call_id
            """),
            {"call_id": call_id},
        ).mappings().first()

        if not call:
            return {
                "success": False,
                "message": "Call record not found.",
            }
        existing_order_id = call["order_id"]

    def reject_handoff(message: str, audit_order_id: str | None) -> dict:
        result = {
            "success": False,
            "message": message,
        }
        try:
            db.execute(
                text("""
                    INSERT INTO tool_executions (
                        call_id,
                        tool_name,
                        arguments,
                        result,
                        execution_status
                    )
                    VALUES (
                        :call_id,
                        'transfer_to_human',
                        CAST(:arguments AS jsonb),
                        CAST(:result AS jsonb),
                        'REJECTED'
                    )
                """),
                {
                    "call_id": call_id,
                    "arguments": json.dumps({
                        "reason": reason,
                        "order_id": audit_order_id,
                    }),
                    "result": json.dumps(result),
                },
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        return result

    if not reason:
        return reject_handoff(
            "A handoff reason is required.",
            cleaned_order_id or existing_order_id,
        )

    if not summary:
        return reject_handoff(
            "A short handoff summary is required.",
            cleaned_order_id or existing_order_id,
        )

    if cleaned_order_id is not None:
        order_exists = db.execute(
            text("SELECT 1 FROM orders WHERE order_id = :order_id"),
            {"order_id": cleaned_order_id},
        ).scalar()
        if not order_exists:
            return reject_handoff(
                "I could not find that order. Please check the order ID.",
                cleaned_order_id,
            )

    final_order_id = cleaned_order_id or existing_order_id

    try:
        db.execute(
            text("""
                UPDATE calls
                SET
                    handed_off_to_human = TRUE,
                    resolution_status = 'HANDED_OFF',
                    order_id = COALESCE(:order_id, order_id),
                    call_summary = :call_summary
                WHERE call_id = :call_id
            """),
            {
                "call_id": call_id,
                "order_id": final_order_id,
                "call_summary": summary,
            },
        )

        db.execute(
            text("""
                INSERT INTO tool_executions (
                    call_id,
                    tool_name,
                    arguments,
                    result,
                    execution_status
                )
                VALUES (
                    :call_id,
                    'transfer_to_human',
                    CAST(:arguments AS jsonb),
                    CAST(:result AS jsonb),
                    'SUCCESS'
                )
            """),
            {
                "call_id": call_id,
                "arguments": json.dumps({
                    "reason": reason,
                    "order_id": final_order_id,
                }),
                "result": json.dumps({
                    "success": True,
                    "handoff_reason": reason,
                    "summary": summary,
                }),
            },
        )

        db.commit()

        return {
            "success": True,
            "handed_off": True,
            "customer": "See the call record for customer context.",
            "order_id": final_order_id,
            "reason": reason,
            "summary": summary,
            "message": "The customer is being connected to a human support representative.",
        }

    except Exception:
        db.rollback()
        raise
