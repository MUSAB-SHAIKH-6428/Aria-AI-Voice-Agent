import asyncio
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/testdb")

from ai_talking_agent.main import ALLOWED_ORIGINS, app  # noqa: E402

PROD_ORIGIN = "https://aria-ai-voice-agent-xi.vercel.app"
LOCAL_ORIGIN = "http://localhost:5173"


def call_asgi(method: str, path: str, headers: list[tuple[bytes, bytes]]) -> tuple[int, dict[str, str]]:
    async def run():
        status_code = 0
        response_headers: dict[str, str] = {}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            nonlocal status_code, response_headers
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in message.get("headers", [])
                }

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        await app(scope, receive, send)
        return status_code, response_headers

    return asyncio.run(run())


class CorsTests(unittest.TestCase):
    def test_allowed_origins_include_production_and_localhost(self):
        self.assertIn(PROD_ORIGIN, ALLOWED_ORIGINS)
        self.assertIn(LOCAL_ORIGIN, ALLOWED_ORIGINS)
        self.assertIn("http://127.0.0.1:5173", ALLOWED_ORIGINS)

    def test_preflight_options_allows_production_origin_and_auth_headers(self):
        status, headers = call_asgi(
            "OPTIONS",
            "/manager-settings",
            [
                (b"host", b"testserver"),
                (b"origin", PROD_ORIGIN.encode("ascii")),
                (b"access-control-request-method", b"PUT"),
                (b"access-control-request-headers", b"authorization, content-type"),
            ],
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), PROD_ORIGIN)
        self.assertIsNone(headers.get("access-control-allow-credentials"))
        allow_methods = headers.get("access-control-allow-methods", "")
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            self.assertIn(method, allow_methods)
        allow_headers = headers.get("access-control-allow-headers", "").lower()
        self.assertIn("authorization", allow_headers)
        self.assertIn("content-type", allow_headers)

    def test_preflight_options_allows_localhost_and_call_token_header(self):
        status, headers = call_asgi(
            "OPTIONS",
            "/calls/00000000-0000-0000-0000-000000000000/end",
            [
                (b"host", b"testserver"),
                (b"origin", LOCAL_ORIGIN.encode("ascii")),
                (b"access-control-request-method", b"PATCH"),
                (b"access-control-request-headers", b"x-aria-call-token, content-type"),
            ],
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), LOCAL_ORIGIN)
        allow_headers = headers.get("access-control-allow-headers", "").lower()
        self.assertIn("x-aria-call-token", allow_headers)

    def test_error_response_includes_cors_headers(self):
        prev_key = os.environ.get("MANAGER_API_KEY")
        os.environ["MANAGER_API_KEY"] = "test-secret"
        try:
            status, headers = call_asgi(
                "GET",
                "/orders",
                [
                    (b"host", b"testserver"),
                    (b"origin", PROD_ORIGIN.encode("ascii")),
                ],
            )
            self.assertEqual(status, 401)
            self.assertEqual(headers.get("access-control-allow-origin"), PROD_ORIGIN)
        finally:
            if prev_key is None:
                os.environ.pop("MANAGER_API_KEY", None)
            else:
                os.environ["MANAGER_API_KEY"] = prev_key


if __name__ == "__main__":
    unittest.main()
