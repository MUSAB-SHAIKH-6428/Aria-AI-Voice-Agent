from ai_talking_agent.business_tools import (
    get_order_details,
    cancel_order,
    transfer_to_human,
)
from sqlalchemy.exc import IntegrityError
from collections import defaultdict, deque
import hashlib
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Literal
from urllib import error as urllib_error, request as urllib_request
from uuid import UUID
import json

from fastapi import FastAPI, Depends, HTTPException, Header, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.orm import Session

from ai_talking_agent.database import get_db

# creates app instance 

app = FastAPI(
    title="Aria AI Voice Agent API",
    description="Backend API for Aura Skincare's AI voice assistant",
    version="1.0.0",
)

DEFAULT_CORS_ORIGINS = [
    "https://aria-ai-voice-agent-xi.vercel.app",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
_cors_origins_env = os.getenv("CORS_ORIGINS", "")
_env_cors_origins = [
    origin.strip().rstrip("/")
    for origin in _cors_origins_env.split(",")
    if origin.strip()
]
ALLOWED_ORIGINS = list(dict.fromkeys([*DEFAULT_CORS_ORIGINS, *_env_cors_origins]))

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https://aria-ai-voice-agent-[a-z0-9]+-musab-c1ac\.vercel\.app",
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Aria-Call-Token",
        "X-Aria-Manager-Key",
    ],
)
# auth functions

def hash_call_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def extract_manager_token(
    authorization: str | None,
    x_aria_manager_key: str | None,
) -> str | None:
    if isinstance(authorization, str) and authorization:
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
            if token:
                return token
    if isinstance(x_aria_manager_key, str) and x_aria_manager_key.strip():
        return x_aria_manager_key.strip()
    return None


def is_manager_authenticated(
    authorization: str | None,
    x_aria_manager_key: str | None,
) -> bool:
    expected_key = os.getenv("MANAGER_API_KEY")
    if not expected_key:
        return False
    provided = extract_manager_token(authorization, x_aria_manager_key)
    return bool(provided and secrets.compare_digest(provided, expected_key))


def verify_manager_access(
    authorization: str | None = Header(default=None),
    x_aria_manager_key: str | None = Header(
        default=None,
        alias="X-Aria-Manager-Key",
    ),
) -> str:
    expected_key = os.getenv("MANAGER_API_KEY")

    if not expected_key:
        raise HTTPException(
            status_code=503,
            detail="Manager authentication is not configured.",
        )

    provided = extract_manager_token(authorization, x_aria_manager_key)
    if not provided or not secrets.compare_digest(provided, expected_key):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized manager request.",
        )

    return "manager"


def verify_call_access(
    call_id: UUID,
    db: Session,
    x_aria_call_token: str | None,
    authorization: str | None,
    x_aria_manager_key: str | None,
) -> str:
    manager_token = extract_manager_token(authorization, x_aria_manager_key)
    expected_manager_key = os.getenv("MANAGER_API_KEY")

    if manager_token is not None:
        if not expected_manager_key:
            raise HTTPException(
                status_code=503,
                detail="Manager authentication is not configured.",
            )
        if secrets.compare_digest(manager_token, expected_manager_key):
            return "manager"
        if not x_aria_call_token:
            raise HTTPException(
                status_code=401,
                detail="Unauthorized manager request.",
            )

    if not x_aria_call_token or not x_aria_call_token.strip():
        raise HTTPException(
            status_code=401,
            detail="Authentication required.",
        )

    stored_hash = db.execute(
        text("""
            SELECT session_token_hash
            FROM calls
            WHERE call_id = :call_id
        """),
        {"call_id": call_id},
    ).scalar_one_or_none()

    provided_hash = hash_call_token(x_aria_call_token.strip())
    if not stored_hash or not secrets.compare_digest(provided_hash, stored_hash):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: invalid call access token.",
        )

    return "call_owner"


def verify_vapi_tool_secret(
    x_aria_tool_secret: str | None = Header(
        default=None,
        alias="X-Aria-Tool-Secret",
    ),
):
    expected_secret = os.getenv("VAPI_TOOL_SECRET")

    if not expected_secret:
        raise HTTPException(
            status_code=503,
            detail="Tool authentication is not configured.",
        )

    if (
        not x_aria_tool_secret
        or not secrets.compare_digest(
            x_aria_tool_secret,
            expected_secret,
        )
    ):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized tool request.",
        )

logger = logging.getLogger("aria.tools")

_call_rate_limit_lock = threading.Lock()
_call_rate_limit_buckets: dict[str, deque[float]] = defaultdict(deque)


def get_client_ip(request: Request) -> str:
    """Resolve client IP behind a reverse proxy without trusting spoofed leftmost hops."""
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for:
        parts = [part.strip() for part in forwarded_for.split(",") if part.strip()]
        if parts:
            try:
                trusted_hops = max(1, int(os.getenv("TRUSTED_PROXY_COUNT", "1")))
            except ValueError:
                trusted_hops = 1
            idx = max(0, len(parts) - trusted_hops)
            return parts[idx]
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def enforce_call_rate_limit(request: Request) -> None:
    """Enforce per-IP sliding-window rate limit on POST /calls."""
    try:
        max_requests = max(1, int(os.getenv("CALL_RATE_LIMIT_MAX", "10")))
    except ValueError:
        max_requests = 10
    try:
        window_seconds = max(1, int(os.getenv("CALL_RATE_LIMIT_WINDOW_SECONDS", "60")))
    except ValueError:
        window_seconds = 60

    client_ip = get_client_ip(request)
    now = time.monotonic()
    cutoff = now - window_seconds

    with _call_rate_limit_lock:
        bucket = _call_rate_limit_buckets[client_ip]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= max_requests:
            retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
            raise HTTPException(
                status_code=429,
                detail="Too many call creation requests. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        bucket.append(now)

# translating VAPI call ID to database call id

CALL_ID_RETRY_DELAYS = (0.15, 0.25, 0.4)


def get_internal_call_context(
    db: Session,
    vapi_call_id: str,
    retry_delays: tuple[float, ...] = CALL_ID_RETRY_DELAYS,
):
    cleaned = vapi_call_id.strip() if vapi_call_id else ""
    if not cleaned:
        raise HTTPException(
            status_code=404,
            detail="Call record not found. Start the call record before using tools.",
        )

    attempts = (0.0, *retry_delays)
    for idx, delay in enumerate(attempts):
        if delay > 0:
            time.sleep(delay)
        row = db.execute(
            text("""
                SELECT call_id, order_id, customer_verified
                FROM calls
                WHERE vapi_call_id = :vapi_call_id
            """),
            {"vapi_call_id": cleaned},
        ).mappings().first()
        if row is not None:
            return row
        if idx < len(attempts) - 1:
            # Clear read snapshot before retrying so newly committed PATCH /vapi-id is visible.
            db.rollback()

    raise HTTPException(
        status_code=404,
        detail="Call record not found. Start the call record before using tools.",
    )


def get_internal_call_id(
    db: Session,
    vapi_call_id: str,
    retry_delays: tuple[float, ...] = CALL_ID_RETRY_DELAYS,
):
    return get_internal_call_context(db, vapi_call_id, retry_delays=retry_delays)["call_id"]


def log_tool_timing(tool_name: str, outcome: str, total_ms: float, db_ms: float) -> None:
    logger.info(
        "tool=%s outcome=%s total_ms=%.1f db_ms=%.1f",
        tool_name,
        outcome,
        total_ms,
        db_ms,
    )


# Request models to validate json before the endpoint function even runs
WORDS = {"ZERO":"0","OH":"0","ONE":"1","TWO":"2","THREE":"3","FOUR":"4","FIVE":"5","SIX":"6","SEVEN":"7","EIGHT":"8","NINE":"9"}

def clean_order_id(v: str) -> str:
    s = v.strip().upper()
    for word, digit in WORDS.items():
        s = re.sub(rf"\b{word}\b", digit, s)
    digits = "".join(re.findall(r"\d", s))
    return f"ORD-{digits}" if len(digits) >= 3 else v.strip().upper()

class StartCallRequest(BaseModel):
    vapi_call_id: str | None = None
    voice_settings: dict = Field(default_factory=dict)


class TranscriptMessageRequest(BaseModel):
    speaker: Literal["CUSTOMER", "ARIA", "SYSTEM"]
    message_text: str = Field(min_length=1)
    response_time_ms: int | None = Field(default=None, ge=0)
    client_message_id: str | None = Field(default=None, min_length=1, max_length=64)


class ToolExecutionRequest(BaseModel):
    tool_name: Literal[
        "get_order_details",
        "cancel_order",
        "transfer_to_human",
    ]
    arguments: dict = Field(default_factory=dict)
    result: dict = Field(default_factory=dict)
    execution_status: Literal["SUCCESS", "FAILED", "REJECTED"]

class OrderLookupRequest(BaseModel):
    order_id: str
    phone_last4: str
    _clean = field_validator("order_id")(clean_order_id)
class AttachVapiCallRequest(BaseModel):
    vapi_call_id: str = Field(min_length=1)

class CancelOrderRequest(BaseModel):
    order_id: str
    phone_last4: str
    confirmed: bool
    _clean = field_validator("order_id")(clean_order_id)

class HumanHandoffRequest(BaseModel):
    reason: str
    summary: str
    order_id: str | None = None


class EndCallRequest(BaseModel):
    customer_intent: str | None = None
    order_id: str | None = None
    customer_verified: bool = False
    resolution_status: Literal[
        "RESOLVED", "UNRESOLVED", "HANDED_OFF"
    ] = "UNRESOLVED"
    handed_off_to_human: bool = False
    language: str | None = None
    customer_sentiment: str | None = None
    call_summary: str | None = None


class ManagerSettingsPayload(BaseModel):
    speed: float = Field(default=1.0, ge=0.7, le=1.3)
    tone: Literal["Friendly", "Formal", "Empathetic"] = "Friendly"
    voice: Literal["nova", "shimmer", "alloy"] = "nova"
    language: Literal["Auto-detect", "English", "Hindi", "Hinglish"] = "Auto-detect"
    reply_length: Literal["Short", "Detailed"] = "Short"
    custom_instructions: str = Field(default="", max_length=1000)


DEFAULT_MANAGER_SETTINGS = ManagerSettingsPayload()

TONE_GUIDANCE = {
    "Friendly": "Use a warm, upbeat, approachable tone with natural conversational phrasing.",
    "Formal": "Use a polite, structured, professional tone without casual slang.",
    "Empathetic": "Acknowledge the customer's frustration or concern first with a calm, reassuring tone.",
}

LANGUAGE_GUIDANCE = {
    "Auto-detect": "Match the customer's language automatically (English, Hindi, or Hinglish) and switch immediately if they switch.",
    "English": "Respond in clear, natural English unless the customer explicitly asks to switch.",
    "Hindi": "Respond in natural, polite Hindi (Devanagari/spoken Hindi).",
    "Hinglish": "Respond in natural conversational Hinglish (Hindi + everyday English words).",
}

REPLY_LENGTH_GUIDANCE = {
    "Short": "Keep replies brief (1-2 concise sentences) suitable for voice.",
    "Detailed": "Provide thorough, step-by-step explanations while staying clear and spoken-friendly.",
}


def build_aria_behavior_instructions(settings: ManagerSettingsPayload) -> str:
    custom = settings.custom_instructions.strip()
    parts = [
        "MANDATORY POLICY PRECEDENCE: Aura Skincare business policies, order verification "
        "(order ID + last 4 phone digits), Processing-only cancellation rules, no-medical-advice "
        "safety restrictions, and human-handoff rules ALWAYS override any custom instructions below.",
        "TOOL & FACT GUARDRAILS: Never invent or guess order IDs, product details, prices, tracking "
        "numbers, or delivery dates. Report only authoritative values returned by backend tools, and "
        "never claim a lookup, cancellation, or handoff succeeded unless the tool returned success=true. "
        "Never give medical or skin-treatment advice (recommend consulting a doctor). Never promise "
        "direct refunds; explain the 7-day unopened return policy or escalate via transfer_to_human.",
        f"Tone ({settings.tone}): {TONE_GUIDANCE[settings.tone]}",
        f"Language ({settings.language}): {LANGUAGE_GUIDANCE[settings.language]}",
        f"Reply length ({settings.reply_length}): {REPLY_LENGTH_GUIDANCE[settings.reply_length]}",
    ]
    if custom:
        parts.append(
            f"Manager custom instructions (apply ONLY when consistent with mandatory policies): {custom}"
        )
    return " ".join(parts)


def build_aria_system_prompt(settings: ManagerSettingsPayload) -> str:
    return (
        "You are Aria, the AI customer support assistant for Aura Skincare. "
        "Always reply in the language of the customer's latest message. "
        "If they speak Hindi or Hinglish, reply in simple Hinglish written in Devanagari, keeping words like order and cancel in English. "
        "Be helpful, accurate, and concise for voice conversations. "
        "Order IDs look like ORD-101. Always pass them to tools in that format. "
        "When speaking an order ID, never say dash or minus. Say ORD-103 as: O R D, one zero three. "
        "Store policy: shipping is Rs 50 below Rs 499, free from Rs 499. "
        "Delivery takes 3-5 business days. Returns within 7 days, only unopened, unused, in original packaging. "
        "Out for Delivery orders cannot be cancelled, but the customer may refuse the parcel at the door. "
        "For human support, call transfer_to_human immediately. An order ID is optional, do not wait for it. "
        "It only logs a request. In every language, never say you are connecting them now. "
        "Say the request is logged and the team will follow up. "
        + build_aria_behavior_instructions(settings)
    )

def sync_vapi_assistant_settings(settings: ManagerSettingsPayload) -> tuple[bool, str | None]:
    """Push server-controlled system prompt, guardrails, and custom instructions to Vapi."""
    vapi_api_key = (os.getenv("VAPI_API_KEY") or "").strip()
    assistant_id = (os.getenv("VAPI_ASSISTANT_ID") or os.getenv("VITE_VAPI_ASSISTANT_ID") or "").strip()
    if not vapi_api_key or not assistant_id:
        msg = "VAPI_API_KEY or VAPI_ASSISTANT_ID is not configured on the backend."
        logger.warning("Skipping Vapi assistant prompt sync: %s", msg)
        return False, msg

    url = f"https://api.vapi.ai/assistant/{assistant_id}"
    headers = {
        "Authorization": f"Bearer {vapi_api_key}",
        "Content-Type": "application/json",
        "User-Agent": "aria-backend/1.0",
    }
    try:
        get_req = urllib_request.Request(url, headers=headers, method="GET")
        with urllib_request.urlopen(get_req, timeout=5) as resp:
            assistant_data = json.loads(resp.read().decode("utf-8"))

        model_cfg = dict(assistant_data.get("model") or {})
        messages = list(model_cfg.get("messages") or [])
        system_content = build_aria_system_prompt(settings)
        updated_messages = []
        replaced = False
        for msg in messages:
            if isinstance(msg, dict) and msg.get("role") == "system" and not replaced:
                updated_messages.append({"role": "system", "content": system_content})
                replaced = True
            else:
                updated_messages.append(msg)
        if not replaced:
            updated_messages.insert(0, {"role": "system", "content": system_content})

        model_cfg["messages"] = updated_messages
        voice_cfg = dict(assistant_data.get("voice") or {})
        if voice_cfg.get("provider") != "openai":
            voice_cfg = {}
        voice_cfg.update(
            {"provider": "openai", "voiceId": settings.voice, "speed": settings.speed}
        )

        transcriber_cfg = dict(assistant_data.get("transcriber") or {})
        if transcriber_cfg.get("provider") != "deepgram":
            transcriber_cfg = {}
        transcriber_cfg.update(
            {
                "provider": "deepgram",
                "model": "nova-3",
                "language": {"English": "en", "Hindi": "hi"}.get(settings.language, "multi"),
            }
        )

        patch_body = json.dumps(
            {"model": model_cfg, "voice": voice_cfg, "transcriber": transcriber_cfg}
        ).encode("utf-8")
        patch_req = urllib_request.Request(url, data=patch_body, headers=headers, method="PATCH")
        with urllib_request.urlopen(patch_req, timeout=5):
            pass
        return True, None
    except urllib_error.HTTPError as exc:
        msg = f"Vapi assistant sync failed (HTTP {exc.code})."
        logger.warning(msg)
        return False, msg
    except (urllib_error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("Vapi said: %s", exc.read().decode(errors="replace")[:500])
        return False, msg


def serialize_manager_settings(row: dict, include_private: bool = True) -> dict:
    payload = ManagerSettingsPayload(
        speed=round(float(row["speed"]), 1),
        tone=row["tone"],
        voice=row["voice"],
        language=row["language"],
        reply_length=row["reply_length"],
        custom_instructions=row["custom_instructions"] or "",
    )
    data = {
        **payload.model_dump(),
        "updated_at": row.get("updated_at"),
    }
    if include_private:
        data["behavior_instructions"] = build_aria_behavior_instructions(payload)
    else:
        data["custom_instructions"] = ""
    return data


# Basic endpoints


@app.get("/")
def root():
    return {
        "message": "Aria AI Voice Agent API is running",
        "docs": "/docs",
    }


@app.get("/health")
def health_check(db: Session = Depends(get_db)):
    try:
        result = db.execute(text("SELECT 1")).scalar()

        return {
            "status": "healthy",
            "database": "connected",
            "database_test": result,
        }

    except Exception:
        logger.exception("Database health check failed")
        raise HTTPException(
            status_code=503,
            detail="Database connection unavailable",
        )


@app.get("/orders")
def get_orders(
    _: str = Depends(verify_manager_access),
    db: Session = Depends(get_db),
):
    query = text("""
        SELECT
            order_id,
            customer_name,
            item,
            order_value,
            payment_method,
            status,
            courier,
            tracking_number,
            expected_delivery_note,
            delivered_at
        FROM orders
        ORDER BY order_id
    """)

    try:
        result = db.execute(query)
        orders = [dict(row) for row in result.mappings().all()]

        return {
            "count": len(orders),
            "orders": orders,
        }

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve orders",
        )


@app.get("/manager-settings")
def get_manager_settings(
    authorization: str | None = Header(default=None),
    x_aria_manager_key: str | None = Header(default=None, alias="X-Aria-Manager-Key"),
    db: Session = Depends(get_db),
):
    include_private = is_manager_authenticated(authorization, x_aria_manager_key)
    try:
        row = db.execute(
            text("""
                SELECT speed, tone, voice, language, reply_length, custom_instructions, updated_at
                FROM manager_settings
                WHERE id = 1
            """)
        ).mappings().first()

        if not row:
            return serialize_manager_settings(
                DEFAULT_MANAGER_SETTINGS.model_dump(),
                include_private=include_private,
            )

        return serialize_manager_settings(dict(row), include_private=include_private)
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Unable to load manager settings",
        )


@app.put("/manager-settings")
def update_manager_settings(
    request: ManagerSettingsPayload,
    _: str = Depends(verify_manager_access),
    db: Session = Depends(get_db),
):
    cleaned_custom = request.custom_instructions.strip()
    rounded_speed = round(request.speed, 1)
    try:
        row = db.execute(
            text("""
                INSERT INTO manager_settings (
                    id, speed, tone, voice, language, reply_length, custom_instructions, updated_at
                )
                VALUES (
                    1, :speed, :tone, :voice, :language, :reply_length, :custom_instructions, NOW()
                )
                ON CONFLICT (id) DO UPDATE SET
                    speed = EXCLUDED.speed,
                    tone = EXCLUDED.tone,
                    voice = EXCLUDED.voice,
                    language = EXCLUDED.language,
                    reply_length = EXCLUDED.reply_length,
                    custom_instructions = EXCLUDED.custom_instructions,
                    updated_at = NOW()
                RETURNING speed, tone, voice, language, reply_length, custom_instructions, updated_at
            """),
            {
                "speed": rounded_speed,
                "tone": request.tone,
                "voice": request.voice,
                "language": request.language,
                "reply_length": request.reply_length,
                "custom_instructions": cleaned_custom,
            },
        ).mappings().one()
        db.commit()
        payload = ManagerSettingsPayload(
            speed=round(float(row["speed"]), 1),
            tone=row["tone"],
            voice=row["voice"],
            language=row["language"],
            reply_length=row["reply_length"],
            custom_instructions=row["custom_instructions"] or "",
        )
        vapi_synced, vapi_sync_error = sync_vapi_assistant_settings(payload)
        return {
            **serialize_manager_settings(dict(row), include_private=True),
            "vapi_synced": vapi_synced,
            "vapi_sync_error": vapi_sync_error,
        }
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to save manager settings",
        )


@app.post("/manager-settings/reset")
def reset_manager_settings(
    _: str = Depends(verify_manager_access),
    db: Session = Depends(get_db),
):
    try:
        row = db.execute(
            text("""
                INSERT INTO manager_settings (
                    id, speed, tone, voice, language, reply_length, custom_instructions, updated_at
                )
                VALUES (
                    1, :speed, :tone, :voice, :language, :reply_length, :custom_instructions, NOW()
                )
                ON CONFLICT (id) DO UPDATE SET
                    speed = EXCLUDED.speed,
                    tone = EXCLUDED.tone,
                    voice = EXCLUDED.voice,
                    language = EXCLUDED.language,
                    reply_length = EXCLUDED.reply_length,
                    custom_instructions = EXCLUDED.custom_instructions,
                    updated_at = NOW()
                RETURNING speed, tone, voice, language, reply_length, custom_instructions, updated_at
            """),
            DEFAULT_MANAGER_SETTINGS.model_dump(),
        ).mappings().one()
        db.commit()
        vapi_synced, vapi_sync_error = sync_vapi_assistant_settings(DEFAULT_MANAGER_SETTINGS)
        return {
            **serialize_manager_settings(dict(row), include_private=True),
            "vapi_synced": vapi_synced,
            "vapi_sync_error": vapi_sync_error,
        }
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to reset manager settings",
        )



# Call lifecycle

@app.patch("/calls/{call_id}/vapi-id")
def attach_vapi_call_id(
    call_id: UUID,
    payload: AttachVapiCallRequest,
    x_aria_call_token: str | None = Header(default=None, alias="X-Aria-Call-Token"),
    authorization: str | None = Header(default=None),
    x_aria_manager_key: str | None = Header(default=None, alias="X-Aria-Manager-Key"),
    db: Session = Depends(get_db),
):
    verify_call_access(
        call_id,
        db,
        x_aria_call_token,
        authorization,
        x_aria_manager_key,
    )

    vapi_call_id = payload.vapi_call_id.strip()

    if not vapi_call_id:
        raise HTTPException(
            status_code=422,
            detail="Vapi call ID cannot be empty.",
        )

    try:
        result = db.execute(
            text("""
                UPDATE calls
                SET vapi_call_id = :vapi_call_id
                WHERE call_id = :call_id
                  AND (
                      vapi_call_id IS NULL
                      OR vapi_call_id = :vapi_call_id
                  )
                RETURNING call_id, vapi_call_id
            """),
            {
                "call_id": str(call_id),
                "vapi_call_id": vapi_call_id,
            },
        ).mappings().first()

        if not result:
            existing_call = db.execute(
                text("""
                    SELECT call_id, vapi_call_id
                    FROM calls
                    WHERE call_id = :call_id
                """),
                {"call_id": str(call_id)},
            ).mappings().first()

            if not existing_call:
                raise HTTPException(
                    status_code=404,
                    detail="Call record not found.",
                )

            raise HTTPException(
                status_code=409,
                detail="A different Vapi call ID is already attached.",
            )

        db.commit()

        return {
            "message": "Vapi call ID attached successfully.",
            "call_id": result["call_id"],
            "vapi_call_id": result["vapi_call_id"],
        }

    except HTTPException:
        db.rollback()
        raise

    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="This Vapi call ID is already attached to another call.",
        )

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to attach Vapi call ID.",
        )

@app.post("/calls", status_code=201)
def start_call(
    request: StartCallRequest,
    http_request: Request,
    db: Session = Depends(get_db),
):
    enforce_call_rate_limit(http_request)
    try:
        call_token = secrets.token_urlsafe(32)
        session_token_hash = hash_call_token(call_token)

        query = text("""
            INSERT INTO calls (
                vapi_call_id,
                voice_settings,
                session_token_hash
            )
            VALUES (
                :vapi_call_id,
                CAST(:voice_settings AS jsonb),
                :session_token_hash
            )
            RETURNING call_id, started_at
        """)

        result = db.execute(
            query,
            {
                "vapi_call_id": request.vapi_call_id,
                "voice_settings": json.dumps(request.voice_settings),
                "session_token_hash": session_token_hash,
            },
        ).mappings().one()

        db.commit()

        return {
            "message": "Call started",
            "call_id": result["call_id"],
            "started_at": result["started_at"],
            "call_token": call_token,
        }

    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to start call",
        )


# Transcript messages

@app.post("/calls/{call_id}/messages", status_code=201)
def save_message(
    call_id: UUID,
    request: TranscriptMessageRequest,
    response: Response,
    x_aria_call_token: str | None = Header(default=None, alias="X-Aria-Call-Token"),
    authorization: str | None = Header(default=None),
    x_aria_manager_key: str | None = Header(default=None, alias="X-Aria-Manager-Key"),
    db: Session = Depends(get_db),
):
    verify_call_access(
        call_id,
        db,
        x_aria_call_token,
        authorization,
        x_aria_manager_key,
    )

    client_message_id = (
        request.client_message_id.strip()
        if request.client_message_id and request.client_message_id.strip()
        else None
    )

    try:
        call_exists = db.execute(
            text("SELECT 1 FROM calls WHERE call_id = :call_id"),
            {"call_id": call_id},
        ).scalar()

        if not call_exists:
            raise HTTPException(status_code=404, detail="Call not found")

        deduplicated = False
        if client_message_id is not None:
            result = db.execute(
                text("""
                    INSERT INTO transcript_messages (
                        call_id,
                        speaker,
                        message_text,
                        response_time_ms,
                        client_message_id
                    )
                    VALUES (
                        :call_id,
                        :speaker,
                        :message_text,
                        :response_time_ms,
                        :client_message_id
                    )
                    ON CONFLICT (call_id, client_message_id)
                    WHERE client_message_id IS NOT NULL
                    DO NOTHING
                    RETURNING message_id, timestamp
                """),
                {
                    "call_id": call_id,
                    "speaker": request.speaker,
                    "message_text": request.message_text,
                    "response_time_ms": request.response_time_ms,
                    "client_message_id": client_message_id,
                },
            ).mappings().first()

            if result is None:
                result = db.execute(
                    text("""
                        SELECT message_id, timestamp
                        FROM transcript_messages
                        WHERE call_id = :call_id
                          AND client_message_id = :client_message_id
                    """),
                    {
                        "call_id": call_id,
                        "client_message_id": client_message_id,
                    },
                ).mappings().one()
                deduplicated = True
                response.status_code = 200
        else:
            result = db.execute(
                text("""
                    INSERT INTO transcript_messages (
                        call_id,
                        speaker,
                        message_text,
                        response_time_ms
                    )
                    VALUES (
                        :call_id,
                        :speaker,
                        :message_text,
                        :response_time_ms
                    )
                    RETURNING message_id, timestamp
                """),
                {
                    "call_id": call_id,
                    "speaker": request.speaker,
                    "message_text": request.message_text,
                    "response_time_ms": request.response_time_ms,
                },
            ).mappings().one()

        db.commit()

        return {
            "message": (
                "Transcript message already saved"
                if deduplicated
                else "Transcript message saved"
            ),
            "message_id": result["message_id"],
            "timestamp": result["timestamp"],
            "deduplicated": deduplicated,
        }

    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to save transcript message",
        )


# Tool execution records

@app.post("/calls/{call_id}/tools", status_code=201)
def save_tool_execution(
    call_id: UUID,
    request: ToolExecutionRequest,
    _: None = Depends(verify_vapi_tool_secret),
    db: Session = Depends(get_db),
):
    try:
        call_exists = db.execute(
            text("SELECT 1 FROM calls WHERE call_id = :call_id"),
            {"call_id": call_id},
        ).scalar()

        if not call_exists:
            raise HTTPException(status_code=404, detail="Call not found")

        result = db.execute(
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
                    :tool_name,
                    CAST(:arguments AS jsonb),
                    CAST(:result AS jsonb),
                    :execution_status
                )
                RETURNING execution_id, executed_at
            """),
            {
                "call_id": call_id,
                "tool_name": request.tool_name,
                "arguments": json.dumps(request.arguments),
                "result": json.dumps(request.result),
                "execution_status": request.execution_status,
            },
        ).mappings().one()

        db.commit()

        return {
            "message": "Tool execution recorded",
            "execution_id": result["execution_id"],
            "executed_at": result["executed_at"],
        }

    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to record tool execution",
        )


# End call

@app.patch("/calls/{call_id}/end")
def end_call(
    call_id: UUID,
    request: EndCallRequest,
    x_aria_call_token: str | None = Header(default=None, alias="X-Aria-Call-Token"),
    authorization: str | None = Header(default=None),
    x_aria_manager_key: str | None = Header(default=None, alias="X-Aria-Manager-Key"),
    db: Session = Depends(get_db),
):
    verify_call_access(
        call_id,
        db,
        x_aria_call_token,
        authorization,
        x_aria_manager_key,
    )

    try:
        result = db.execute(
            text("""
                WITH tool_state AS (
                    SELECT
                        BOOL_OR(
                            tool_name = 'transfer_to_human'
                            AND execution_status = 'SUCCESS'
                        ) AS has_handoff,
                        BOOL_OR(
                            tool_name IN ('get_order_details', 'cancel_order')
                            AND execution_status = 'SUCCESS'
                        ) AS has_verified_tool
                    FROM tool_executions
                    WHERE call_id = :call_id
                )
                UPDATE calls
                SET
                    ended_at = COALESCE(ended_at, NOW()),

                    customer_intent = CASE
                        WHEN CAST(:customer_intent AS text) IS NULL
                            OR CAST(:customer_intent AS text) = 'unknown'
                            THEN customer_intent
                        ELSE CAST(:customer_intent AS text)
                    END,

                    customer_verified =
                        customer_verified OR COALESCE(tool_state.has_verified_tool, FALSE),

                    handed_off_to_human =
                        handed_off_to_human OR COALESCE(tool_state.has_handoff, FALSE),

                    resolution_status = CASE
                        WHEN handed_off_to_human
                            OR resolution_status = 'HANDED_OFF'
                            OR COALESCE(tool_state.has_handoff, FALSE)
                            THEN 'HANDED_OFF'
                        WHEN resolution_status = 'RESOLVED'
                            OR COALESCE(tool_state.has_verified_tool, FALSE)
                            THEN 'RESOLVED'
                        ELSE 'UNRESOLVED'
                    END,

                    language = COALESCE(:language, language),

                    customer_sentiment = COALESCE(
                        :customer_sentiment, customer_sentiment
                    ),

                    call_summary = COALESCE(
                        :call_summary, call_summary
                    )
                FROM tool_state
                WHERE calls.call_id = :call_id

                RETURNING calls.call_id, calls.ended_at
            """),
            {
                "call_id": call_id,
                "customer_intent": request.customer_intent,
                "language": request.language,
                "customer_sentiment": request.customer_sentiment,
                "call_summary": request.call_summary,
            },
        ).mappings().first()

        if not result:
            raise HTTPException(status_code=404, detail="Call not found")

        db.commit()

        return {
            "message": "Call ended and record updated",
            "call_id": result["call_id"],
            "ended_at": result["ended_at"],
        }

    except HTTPException:
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to end call",
        )

# Call history

@app.get("/calls")
def get_call_history(
    _: str = Depends(verify_manager_access),
    db: Session = Depends(get_db),
):
    try:
        result = db.execute(
            text("""
                SELECT
                    call_id,
                    customer_intent,
                    order_id,
                    customer_verified,
                    resolution_status,
                    handed_off_to_human,
                    language,
                    customer_sentiment,
                    call_summary,
                    started_at,
                    ended_at
                FROM calls
                ORDER BY started_at DESC
            """)
        )

        calls = [dict(row) for row in result.mappings().all()]

        return {
            "count": len(calls),
            "calls": calls,
        }

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve call history",
        )


# Individual call details

@app.get("/calls/{call_id}")
def get_call_details(
    call_id: UUID,
    x_aria_call_token: str | None = Header(default=None, alias="X-Aria-Call-Token"),
    authorization: str | None = Header(default=None),
    x_aria_manager_key: str | None = Header(default=None, alias="X-Aria-Manager-Key"),
    db: Session = Depends(get_db),
):
    verify_call_access(
        call_id,
        db,
        x_aria_call_token,
        authorization,
        x_aria_manager_key,
    )

    try:
        call = db.execute(
            text("""
                SELECT
                    call_id,
                    vapi_call_id,
                    customer_intent,
                    order_id,
                    customer_verified,
                    resolution_status,
                    handed_off_to_human,
                    language,
                    customer_sentiment,
                    voice_settings,
                    call_summary,
                    started_at,
                    ended_at,
                    created_at
                FROM calls
                WHERE call_id = :call_id
            """),
            {"call_id": call_id},
        ).mappings().first()

        if not call:
            raise HTTPException(status_code=404, detail="Call not found")

        messages = db.execute(
            text("""
                SELECT
                    message_id,
                    speaker,
                    message_text,
                    timestamp,
                    response_time_ms
                FROM transcript_messages
                WHERE call_id = :call_id
                ORDER BY timestamp ASC, message_id ASC
            """),
            {"call_id": call_id},
        ).mappings().all()

        tools = db.execute(
            text("""
                SELECT
                    execution_id,
                    tool_name,
                    arguments,
                    result,
                    execution_status,
                    executed_at
                FROM tool_executions
                WHERE call_id = :call_id
                ORDER BY executed_at ASC, execution_id ASC
            """),
            {"call_id": call_id},
        ).mappings().all()

        return {
            "call": dict(call),
            "transcript": [dict(row) for row in messages],
            "tool_executions": [dict(row) for row in tools],
        }

    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Unable to retrieve call details",
        )

# Business tool: get order details

@app.post("/tools/get-order-details")
def order_lookup(
    request: OrderLookupRequest,
    vapi_call_id: str,
    _: None = Depends(verify_vapi_tool_secret),
    db: Session = Depends(get_db),
):
    t_start = time.perf_counter()
    db_ms = 0.0
    outcome = "ERROR"
    try:
        t_db = time.perf_counter()
        internal_call_id = get_internal_call_id(db, vapi_call_id)

        normalized_order_id = request.order_id.strip().upper() if request.order_id else ""
        result = get_order_details(
            db=db,
            order_id=normalized_order_id,
            phone_last4=request.phone_last4,
            call_id=str(internal_call_id),
        )

        outcome = "SUCCESS" if result["success"] else "REJECTED"
        audit_params = {
            "call_id": internal_call_id,
            "arguments": json.dumps({"order_id": normalized_order_id}),
            "result": json.dumps(result),
            "execution_status": outcome,
        }

        if result.get("verified"):
            db.execute(
                text("""
                    WITH ins AS (
                        INSERT INTO tool_executions (
                            call_id,
                            tool_name,
                            arguments,
                            result,
                            execution_status
                        )
                        VALUES (
                            :call_id,
                            'get_order_details',
                            CAST(:arguments AS jsonb),
                            CAST(:result AS jsonb),
                            :execution_status
                        )
                    )
                    UPDATE calls
                    SET
                        order_id = :order_id,
                        customer_verified = TRUE
                    WHERE call_id = :call_id
                """),
                {
                    **audit_params,
                    "order_id": request.order_id.strip().upper(),
                },
            )
        else:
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
                        'get_order_details',
                        CAST(:arguments AS jsonb),
                        CAST(:result AS jsonb),
                        :execution_status
                    )
                """),
                audit_params,
            )

        db.commit()
        db_ms = (time.perf_counter() - t_db) * 1000.0
        return result

    except HTTPException as exc:
        db.rollback()
        outcome = "NOT_FOUND" if exc.status_code == 404 else "ERROR"
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Order lookup failed.",
        )
    finally:
        log_tool_timing(
            "get_order_details",
            outcome,
            (time.perf_counter() - t_start) * 1000.0,
            db_ms,
        )


# Business tool: cancel order

@app.post("/tools/cancel-order")
def order_cancellation(
    request: CancelOrderRequest,
    vapi_call_id: str,
    _: None = Depends(verify_vapi_tool_secret),
    db: Session = Depends(get_db),
):
    t_start = time.perf_counter()
    db_ms = 0.0
    outcome = "ERROR"
    try:
        t_db = time.perf_counter()
        internal_call_id = get_internal_call_id(db, vapi_call_id)

        normalized_order_id = request.order_id.strip().upper() if request.order_id else ""
        result = cancel_order(
            db=db,
            order_id=normalized_order_id,
            phone_last4=request.phone_last4,
            confirmed=request.confirmed,
            commit=False,
            call_id=str(internal_call_id),
        )

        outcome = "SUCCESS" if result["success"] else "REJECTED"
        audit_params = {
            "call_id": internal_call_id,
            "arguments": json.dumps({
                "order_id": normalized_order_id,
                "confirmed": request.confirmed,
            }),
            "result": json.dumps(result),
            "execution_status": outcome,
        }

        if result["success"]:
            db.execute(
                text("""
                    WITH ins AS (
                        INSERT INTO tool_executions (
                            call_id,
                            tool_name,
                            arguments,
                            result,
                            execution_status
                        )
                        VALUES (
                            :call_id,
                            'cancel_order',
                            CAST(:arguments AS jsonb),
                            CAST(:result AS jsonb),
                            :execution_status
                        )
                    )
                    UPDATE calls
                    SET
                        order_id = :order_id,
                        customer_verified = TRUE,
                        customer_intent = 'CANCEL_ORDER',
                        resolution_status = CASE
                            WHEN resolution_status = 'HANDED_OFF'
                                THEN resolution_status
                            ELSE 'RESOLVED'
                        END
                    WHERE call_id = :call_id
                """),
                {
                    **audit_params,
                    "order_id": request.order_id.strip().upper(),
                },
            )
        elif result.get("verified"):
            db.execute(
                text("""
                    WITH ins AS (
                        INSERT INTO tool_executions (
                            call_id,
                            tool_name,
                            arguments,
                            result,
                            execution_status
                        )
                        VALUES (
                            :call_id,
                            'cancel_order',
                            CAST(:arguments AS jsonb),
                            CAST(:result AS jsonb),
                            :execution_status
                        )
                    )
                    UPDATE calls
                    SET
                        order_id = :order_id,
                        customer_verified = TRUE
                    WHERE call_id = :call_id
                """),
                {
                    **audit_params,
                    "order_id": request.order_id.strip().upper(),
                },
            )
        else:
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
                        'cancel_order',
                        CAST(:arguments AS jsonb),
                        CAST(:result AS jsonb),
                        :execution_status
                    )
                """),
                audit_params,
            )

        db.commit()
        db_ms = (time.perf_counter() - t_db) * 1000.0
        return result

    except HTTPException as exc:
        db.rollback()
        outcome = "NOT_FOUND" if exc.status_code == 404 else "ERROR"
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Order cancellation failed.",
        )
    finally:
        log_tool_timing(
            "cancel_order",
            outcome,
            (time.perf_counter() - t_start) * 1000.0,
            db_ms,
        )


# Business tool: human handoff

@app.post("/tools/transfer-to-human")
def human_handoff(
    request: HumanHandoffRequest,
    vapi_call_id: str,
    _: None = Depends(verify_vapi_tool_secret),
    db: Session = Depends(get_db),
):
    t_start = time.perf_counter()
    db_ms = 0.0
    outcome = "ERROR"
    try:
        t_db = time.perf_counter()
        call_ctx = get_internal_call_context(db, vapi_call_id)

        result = transfer_to_human(
            db=db,
            call_id=str(call_ctx["call_id"]),
            reason=request.reason,
            summary=request.summary,
            order_id=request.order_id,
            known_order_id=call_ctx["order_id"],
            call_verified_exists=True,
            customer_verified=bool(call_ctx["customer_verified"]),
        )
        db_ms = (time.perf_counter() - t_db) * 1000.0
        outcome = "SUCCESS" if result.get("success") else "REJECTED"
        return result

    except HTTPException as exc:
        db.rollback()
        outcome = "NOT_FOUND" if exc.status_code == 404 else "ERROR"
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to initiate human handoff.",
        )
    finally:
        log_tool_timing(
            "transfer_to_human",
            outcome,
            (time.perf_counter() - t_start) * 1000.0,
            db_ms,
        )