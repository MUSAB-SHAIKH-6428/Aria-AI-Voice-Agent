import json
import os
import sys
import threading
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from fastapi import HTTPException
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/testdb")

from ai_talking_agent.business_tools import (  # noqa: E402
    VERIFICATION_FAILURE_MESSAGE,
    VERIFICATION_LOCKOUT_MESSAGE,
    acquire_verification_locks,
    cancel_order,
    get_order_details,
    is_verification_locked,
    transfer_to_human,
)
from ai_talking_agent.main import (  # noqa: E402
    EndCallRequest,
    ManagerSettingsPayload,
    OrderLookupRequest,
    _call_rate_limit_buckets,
    end_call,
    enforce_call_rate_limit,
    get_client_ip,
    get_manager_settings,
    order_lookup,
    sync_vapi_assistant_settings,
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
            self.assertIn("THEN 'RESOLVED'", sql_text)
            self.assertIn("tool_name IN ('get_order_details', 'cancel_order')", sql_text)
            self.assertNotIn("customer_verified", params)
            self.assertNotIn("resolution_status", params)
            self.assertNotIn("handed_off_to_human", params)
            self.assertNotIn("order_id", params)
        finally:
            if prev_key is None:
                os.environ.pop("MANAGER_API_KEY", None)
            else:
                os.environ["MANAGER_API_KEY"] = prev_key

    def test_non_credential_failures_do_not_mark_verification_failed(self):
        db = MagicMock()
        bad_digits = get_order_details(db, "ORD-101", "12", call_id="call-1")
        unconfirmed = cancel_order(db, "ORD-101", "1234", confirmed=False, commit=False, call_id="call-1")
        self.assertFalse(bad_digits.get("verification_failed", False))
        self.assertFalse(unconfirmed.get("verification_failed", False))

    def test_order_lookup_normalizes_order_id_before_storing_and_counting(self):
        db = MagicMock()
        db.execute.return_value.mappings.return_value.first.side_effect = [
            {"call_id": "00000000-0000-0000-0000-000000000001", "order_id": None, "customer_verified": False},
            None,
        ]
        db.execute.return_value.scalar.return_value = 0

        prev_secret = os.environ.get("VAPI_TOOL_SECRET")
        os.environ["VAPI_TOOL_SECRET"] = "tool-sec"
        try:
            order_lookup(
                request=OrderLookupRequest(order_id="  ord-101 ", phone_last4="1234"),
                vapi_call_id="vapi-1",
                _=None,
                db=db,
            )
            insert_params = db.execute.call_args_list[-1].args[1]
            self.assertEqual(json.loads(insert_params["arguments"])["order_id"], "ORD-101")
        finally:
            if prev_secret is None:
                os.environ.pop("VAPI_TOOL_SECRET", None)
            else:
                os.environ["VAPI_TOOL_SECRET"] = prev_secret

    def test_sync_vapi_assistant_settings_preserves_model_fields_and_surfaces_errors(self):
        existing_assistant = {
            "id": "asst-1",
            "model": {
                "provider": "openai",
                "model": "gpt-4o-mini",
                "temperature": 0.4,
                "toolIds": ["tool-1", "tool-2"],
                "tools": [{"type": "function", "function": {"name": "get_order_details"}}],
                "messages": [
                    {"role": "system", "content": "Old prompt"},
                    {"role": "user", "content": "Example user message"},
                ],
            },
        }
        captured_requests = []

        def fake_urlopen(req, timeout=5):
            captured_requests.append((req.get_method(), req.full_url, req.data))
            resp = MagicMock()
            resp.__enter__.return_value = resp
            resp.__exit__.return_value = False
            resp.read.return_value = json.dumps(existing_assistant).encode("utf-8")
            return resp

        prev_key = os.environ.get("VAPI_API_KEY")
        prev_asst = os.environ.get("VAPI_ASSISTANT_ID")
        os.environ["VAPI_API_KEY"] = "vapi-secret"
        os.environ["VAPI_ASSISTANT_ID"] = "asst-1"
        try:
            settings = ManagerSettingsPayload(tone="Formal", custom_instructions="Mention free shipping")
            with patch("ai_talking_agent.main.urllib_request.urlopen", side_effect=fake_urlopen):
                synced, err = sync_vapi_assistant_settings(settings)

            self.assertTrue(synced)
            self.assertIsNone(err)
            self.assertEqual([r[0] for r in captured_requests], ["GET", "PATCH"])
            patch_payload = json.loads(captured_requests[1][2].decode("utf-8"))
            patched_model = patch_payload["model"]
            self.assertEqual(patched_model["provider"], "openai")
            self.assertEqual(patched_model["model"], "gpt-4o-mini")
            self.assertEqual(patched_model["temperature"], 0.4)
            self.assertEqual(patched_model["toolIds"], ["tool-1", "tool-2"])
            self.assertEqual(len(patched_model["tools"]), 1)
            self.assertEqual(patched_model["messages"][0]["role"], "system")
            self.assertIn("Mention free shipping", patched_model["messages"][0]["content"])
            self.assertEqual(patched_model["messages"][1], {"role": "user", "content": "Example user message"})

            http_err = HTTPError("https://api.vapi.ai/assistant/asst-1", 502, "Bad Gateway", {}, BytesIO(b""))
            with patch("ai_talking_agent.main.urllib_request.urlopen", side_effect=http_err):
                synced_fail, err_fail = sync_vapi_assistant_settings(settings)
            self.assertFalse(synced_fail)
            self.assertEqual(err_fail, "Vapi assistant sync failed (HTTP 502).")
        finally:
            if prev_key is None:
                os.environ.pop("VAPI_API_KEY", None)
            else:
                os.environ["VAPI_API_KEY"] = prev_key
            if prev_asst is None:
                os.environ.pop("VAPI_ASSISTANT_ID", None)
            else:
                os.environ["VAPI_ASSISTANT_ID"] = prev_asst

    def test_acquire_verification_locks_orders_keys_deterministically_for_postgres(self):
        db = MagicMock()
        db.bind.dialect.name = "postgresql"
        db.execute.return_value.scalar.return_value = 0

        is_verification_locked(db, call_id="call-1", order_id="  ord-101 ")
        lock_calls = [
            call.args[1]["lock_key"]
            for call in db.execute.call_args_list
            if "pg_advisory_xact_lock" in str(call.args[0])
        ]
        self.assertEqual(lock_calls, ["verify_call:call-1", "verify_order:ORD-101"])

    @unittest.skipUnless(
        os.getenv("TEST_DATABASE_URL"),
        "Set TEST_DATABASE_URL to run concurrency and casing verification against a separate Supabase test project.",
    )
    def test_real_postgres_concurrent_lockout_and_casing(self):
        test_url = os.environ["TEST_DATABASE_URL"].strip()
        prod_url = (os.getenv("DATABASE_URL") or "").strip()
        if prod_url and test_url == prod_url:
            self.fail("Refusing to run integration test: TEST_DATABASE_URL matches DATABASE_URL.")

        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker

        engine = create_engine(test_url)
        Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        with Session() as setup_db:
            call_id = setup_db.execute(
                text("INSERT INTO calls (vapi_call_id) VALUES ('pg-lockout-test') RETURNING call_id")
            ).scalar_one()
            setup_db.commit()

        results = []
        barrier = threading.Barrier(6)

        def attempt(raw_oid: str):
            with Session() as db:
                barrier.wait()
                res = get_order_details(db, raw_oid, "0000", call_id=str(call_id))
                if not res.get("locked"):
                    db.execute(
                        text("""
                            INSERT INTO tool_executions (call_id, tool_name, arguments, result, execution_status)
                            VALUES (:cid, 'get_order_details', CAST(:args AS jsonb), CAST(:res AS jsonb), 'REJECTED')
                        """),
                        {
                            "cid": str(call_id),
                            "args": json.dumps({"order_id": raw_oid.strip().upper()}),
                            "res": json.dumps(res),
                        },
                    )
                    db.commit()
                results.append(res)

        variants = ["ord-999", " ORD-999 ", "Ord-999", "oRd-999", "ORD-999", "ord-999"]
        threads = [threading.Thread(target=attempt, args=(v,)) for v in variants]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        unlocked_failures = [r for r in results if not r.get("locked")]
        locked_responses = [r for r in results if r.get("locked")]
        self.assertEqual(len(unlocked_failures), 3)
        self.assertEqual(len(locked_responses), 3)

        with Session() as cleanup_db:
            cleanup_db.execute(text("DELETE FROM calls WHERE call_id = :cid"), {"cid": str(call_id)})
            cleanup_db.commit()


if __name__ == "__main__":
    unittest.main()
