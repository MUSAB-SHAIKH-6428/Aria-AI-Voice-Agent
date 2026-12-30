import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from fastapi import HTTPException
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/testdb")

from ai_talking_agent.business_tools import (  # noqa: E402
    VERIFICATION_FAILURE_MESSAGE,
    VERIFICATION_LOCKOUT_MESSAGE,
    cancel_order,
    get_order_details,
    transfer_to_human,
)
from ai_talking_agent.main import (  # noqa: E402
    EndCallRequest,
    _call_rate_limit_buckets,
    end_call,
    enforce_call_rate_limit,
    get_client_ip,
    get_manager_settings,
)


def make_request(client_host: str = "10.0.0.1", headers: list[tuple[bytes, bytes]] | None = None) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/calls",
        "headers": headers or [],
        "client": (client_host, 12345),
    }
    return Request(scope)


class Phase1SecurityTests(unittest.TestCase):
    def setUp(self):
        _call_rate_limit_buckets.clear()

    def test_get_client_ip_uses_rightmost_proxy_hop_not_spoofed_leftmost(self):
        req = make_request(
            client_host="10.0.0.2",
            headers=[(b"x-forwarded-for", b"1.2.3.4, 203.0.113.99")],
        )
        self.assertEqual(get_client_ip(req), "203.0.113.99")

    def test_rate_limit_blocks_excess_calls_per_ip(self):
        prev_max = os.environ.get("CALL_RATE_LIMIT_MAX")
        os.environ["CALL_RATE_LIMIT_MAX"] = "2"
        try:
            req = make_request(headers=[(b"x-forwarded-for", b"198.51.100.10")])
            enforce_call_rate_limit(req)
            enforce_call_rate_limit(req)
            with self.assertRaises(HTTPException) as ctx:
                enforce_call_rate_limit(req)
            self.assertEqual(ctx.exception.status_code, 429)
        finally:
            if prev_max is None:
                os.environ.pop("CALL_RATE_LIMIT_MAX", None)
            else:
                os.environ["CALL_RATE_LIMIT_MAX"] = prev_max

    def test_unknown_order_and_wrong_digits_return_identical_message(self):
        db = MagicMock()
        # Lockout count queries return 0, then order lookup returns None
        db.execute.return_value.scalar.return_value = 0
        db.execute.return_value.mappings.return_value.first.return_value = None
        unknown_lookup = get_order_details(db, "ORD-999", "1234", call_id="call-1")
        unknown_cancel = cancel_order(db, "ORD-999", "1234", confirmed=True, commit=False, call_id="call-1")

        # Now order exists with different phone_last4
        db.execute.return_value.mappings.return_value.first.return_value = {
            "order_id": "ORD-101",
            "customer_name": "Priya",
            "phone_last4": "9999",
            "item": "Serum",
            "order_value": 500,
            "payment_method": "COD",
            "status": "Processing",
            "courier": None,
            "tracking_number": None,
            "expected_delivery_note": None,
            "delivered_at": None,
        }
        wrong_lookup = get_order_details(db, "ORD-101", "1234", call_id="call-1")
        wrong_cancel = cancel_order(db, "ORD-101", "1234", confirmed=True, commit=False, call_id="call-1")

        self.assertEqual(unknown_lookup["message"], VERIFICATION_FAILURE_MESSAGE)
        self.assertEqual(wrong_lookup["message"], VERIFICATION_FAILURE_MESSAGE)
        self.assertEqual(unknown_cancel["message"], VERIFICATION_FAILURE_MESSAGE)
        self.assertEqual(wrong_cancel["message"], VERIFICATION_FAILURE_MESSAGE)
        self.assertTrue(unknown_lookup["verification_failed"])
        self.assertTrue(wrong_cancel["verification_failed"])

    def test_verification_lockout_blocks_after_three_failures(self):
        db = MagicMock()
        db.execute.return_value.scalar.return_value = 3
        res_lookup = get_order_details(db, "ORD-101", "1234", call_id="call-1")
        res_cancel = cancel_order(db, "ORD-101", "1234", confirmed=True, commit=False, call_id="call-1")
        self.assertTrue(res_lookup["locked"])
        self.assertTrue(res_cancel["locked"])
        self.assertEqual(res_lookup["message"], VERIFICATION_LOCKOUT_MESSAGE)
        self.assertEqual(res_cancel["message"], VERIFICATION_LOCKOUT_MESSAGE)

    def test_transfer_to_human_does_not_probe_orders_or_attach_unverified_order(self):
        db = MagicMock()
        res = transfer_to_human(
            db=db,
            call_id="call-1",
            reason="Damaged item",
            summary="Customer reported damaged serum.",
            order_id="ORD-999",
            known_order_id=None,
            call_verified_exists=True,
            customer_verified=False,
        )
        self.assertTrue(res["success"])
        self.assertIsNone(res["order_id"])
        self.assertIn("logged", res["message"].lower())
        self.assertNotIn("connected", res["message"].lower())

        # Ensure no SELECT against orders table was executed
        executed_sql = " ".join(str(call.args[0]) for call in db.execute.call_args_list)
        self.assertNotIn("FROM orders", executed_sql)

    def test_get_manager_settings_hides_custom_instructions_when_unauthenticated(self):
        db = MagicMock()
        db.execute.return_value.mappings.return_value.first.return_value = {
            "speed": 1.0,
            "tone": "Friendly",
            "voice": "nova",
            "language": "Auto-detect",
            "reply_length": "Short",
            "custom_instructions": "Secret promo code",
            "updated_at": None,
        }
        prev_key = os.environ.get("MANAGER_API_KEY")
        os.environ["MANAGER_API_KEY"] = "mgr-secret"
        try:
            public_res = get_manager_settings(authorization=None, x_aria_manager_key=None, db=db)
            self.assertEqual(public_res["custom_instructions"], "")
            self.assertNotIn("behavior_instructions", public_res)

            auth_res = get_manager_settings(authorization="Bearer mgr-secret", x_aria_manager_key=None, db=db)
            self.assertEqual(auth_res["custom_instructions"], "Secret promo code")
            self.assertIn("behavior_instructions", auth_res)
        finally:
            if prev_key is None:
                os.environ.pop("MANAGER_API_KEY", None)
            else:
                os.environ["MANAGER_API_KEY"] = prev_key

    def test_end_call_derives_status_server_side_ignoring_client_flags(self):
        db = MagicMock()
        db.execute.return_value.mappings.return_value.first.return_value = {
            "call_id": "00000000-0000-0000-0000-000000000001",
            "ended_at": "2026-12-30T00:00:00Z",
        }
        prev_key = os.environ.get("MANAGER_API_KEY")
        os.environ["MANAGER_API_KEY"] = "mgr-secret"
        try:
            req = EndCallRequest(
                customer_verified=True,
                resolution_status="RESOLVED",
                handed_off_to_human=True,
                order_id="ORD-101",
            )
            end_call(
                call_id="00000000-0000-0000-0000-000000000001",
                request=req,
                x_aria_call_token=None,
                authorization="Bearer mgr-secret",
                x_aria_manager_key=None,
                db=db,
            )
            sql_text = str(db.execute.call_args.args[0])
            params = db.execute.call_args.args[1]
            self.assertIn("WITH tool_state AS", sql_text)
            self.assertNotIn("customer_verified", params)
            self.assertNotIn("resolution_status", params)
            self.assertNotIn("handed_off_to_human", params)
            self.assertNotIn("order_id", params)
        finally:
            if prev_key is None:
                os.environ.pop("MANAGER_API_KEY", None)
            else:
                os.environ["MANAGER_API_KEY"] = prev_key


if __name__ == "__main__":
    unittest.main()
