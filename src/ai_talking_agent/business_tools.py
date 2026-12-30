
import json

from sqlalchemy import text
from sqlalchemy.orm import Session

MAX_FAILED_VERIFICATION_ATTEMPTS = 3
LOCKOUT_MINUTES = 15
VERIFICATION_FAILURE_MESSAGE = (
    "I could not verify that order with the details provided. "
    "Please check the order ID and last four digits of your phone number and try again."
)
VERIFICATION_LOCKOUT_MESSAGE = (
    "Too many failed verification attempts. Please wait 15 minutes before trying again "
    "or ask to have a human support request logged."
)


def acquire_verification_locks(
    db: Session,
    call_id: str | None,
    order_id: str | None,
) -> None:
    """Acquire deterministic transaction-scoped Postgres advisory locks for atomic lockout."""
    bind = getattr(db, "bind", None)
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect_name != "postgresql":
        return

    lock_keys: list[str] = []
    if call_id:
        lock_keys.append(f"verify_call:{call_id}")
    if order_id:
        lock_keys.append(f"verify_order:{order_id}")

    for key in sorted(lock_keys):
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": key},
        )


def is_verification_locked(
    db: Session,
    call_id: str | None,
    order_id: str | None,
) -> bool:
    """Return True if call_id or order_id has reached the failed-verification threshold."""
    normalized_order_id = order_id.strip().upper() if order_id else ""
    acquire_verification_locks(db, call_id, normalized_order_id or None)

    if call_id:
        call_failures = db.execute(
            text("""
                SELECT COUNT(*)
                FROM tool_executions
                WHERE call_id = :call_id
                  AND tool_name IN ('get_order_details', 'cancel_order')
                  AND COALESCE(result->>'verification_failed', 'false') = 'true'
                  AND executed_at >= NOW() - INTERVAL '15 minutes'
            """),
            {"call_id": call_id},
        ).scalar() or 0
        if call_failures >= MAX_FAILED_VERIFICATION_ATTEMPTS:
            return True

    if normalized_order_id:
        order_failures = db.execute(
            text("""
                SELECT COUNT(*)
                FROM tool_executions
                WHERE UPPER(TRIM(COALESCE(arguments->>'order_id', ''))) = :order_id
                  AND tool_name IN ('get_order_details', 'cancel_order')
                  AND COALESCE(result->>'verification_failed', 'false') = 'true'
                  AND executed_at >= NOW() - INTERVAL '15 minutes'
            """),
            {"order_id": normalized_order_id},
        ).scalar() or 0
        if order_failures >= MAX_FAILED_VERIFICATION_ATTEMPTS:
            return True

    return False


# Checks the order ID first, then verifies the phone digits.
# It only returns customer/order information after both match
def get_order_details(
    db: Session,
    order_id: str,
    phone_last4: str,
    call_id: str | None = None,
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

    if is_verification_locked(db, call_id, order_id):
        return {
            "success": False,
            "verified": False,
            "locked": True,
            "message": VERIFICATION_LOCKOUT_MESSAGE,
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

    # Return identical message for unknown order and mismatched phone digits.
    if not order or order["phone_last4"] != phone_last4:
        return {
            "success": False,
            "verified": False,
            "verification_failed": True,
            "message": VERIFICATION_FAILURE_MESSAGE,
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
    call_id: str | None = None,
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

    if is_verification_locked(db, call_id, order_id):
        return {
            "success": False,
            "verified": False,
            "locked": True,
            "message": VERIFICATION_LOCKOUT_MESSAGE,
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

        # Return identical message for unknown order and mismatched phone digits.
        if not order or order["phone_last4"] != phone_last4:
            if commit:
                db.rollback()
            return {
                "success": False,
                "verified": False,
                "verification_failed": True,
                "message": VERIFICATION_FAILURE_MESSAGE,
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
    customer_verified: bool = False,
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
        is_verified = customer_verified
    else:
        call = db.execute(
            text("""
                SELECT call_id, order_id, customer_verified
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
        is_verified = bool(call["customer_verified"])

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

    # Never probe or attach unverified order_id values during handoff.
    final_order_id = existing_order_id if is_verified else None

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
            "message": (
                "A human support handoff request has been logged with your conversation summary. "
                "A support representative will follow up with you."
            ),
        }

    except Exception:
        db.rollback()
        raise
