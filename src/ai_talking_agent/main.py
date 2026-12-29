from ai_talking_agent.business_tools import (
    get_order_details,
    cancel_order,
    transfer_to_human,
)
import os
import secrets
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID
import json

from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from ai_talking_agent.database import get_db

# creates app instance 

app = FastAPI(
    title="Aria AI Voice Agent API",
    description="Backend API for Aura Skincare's AI voice assistant",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# auth function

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

# translating VAPI call ID to database call id

def get_internal_call_id(db: Session, vapi_call_id: str):
    result = db.execute(
        text("""
            SELECT call_id
            FROM calls
            WHERE vapi_call_id = :vapi_call_id
        """),
        {"vapi_call_id": vapi_call_id},
    ).scalar_one_or_none()

    if result is None:
        raise HTTPException(
            status_code=404,
            detail="Call record not found. Start the call record before using tools.",
        )

    return result


# Request models to validate json before the endpoint function even runs

class StartCallRequest(BaseModel):
    vapi_call_id: str | None = None
    voice_settings: dict = Field(default_factory=dict)


class TranscriptMessageRequest(BaseModel):
    speaker: Literal["CUSTOMER", "ARIA", "SYSTEM"]
    message_text: str = Field(min_length=1)
    response_time_ms: int | None = Field(default=None, ge=0)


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

class AttachVapiCallRequest(BaseModel):
    vapi_call_id: str = Field(min_length=1)

class CancelOrderRequest(BaseModel):
    order_id: str
    phone_last4: str
    confirmed: bool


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
        raise HTTPException(
            status_code=503,
            detail="Database connection unavailable",
        )


@app.get("/orders")
def get_orders(db: Session = Depends(get_db)):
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



# Call lifecycle

@app.patch("/calls/{call_id}/vapi-id")
def attach_vapi_call_id(
    call_id: UUID,
    payload: AttachVapiCallRequest,
    db: Session = Depends(get_db),
):
    result = db.execute(
        text("""
            UPDATE calls
            SET vapi_call_id = :vapi_call_id
            WHERE call_id = :call_id
            RETURNING call_id, vapi_call_id
        """),
        {
            "call_id": str(call_id),
            "vapi_call_id": payload.vapi_call_id,
        },
    ).mappings().first()

    if not result:
        raise HTTPException(status_code=404, detail="Call record not found")

    db.commit()

    return dict(result)

@app.post("/calls", status_code=201)
def start_call(
    request: StartCallRequest,
    db: Session = Depends(get_db),
):
    try:
        query = text("""
            INSERT INTO calls (
                vapi_call_id,
                voice_settings
            )
            VALUES (
                :vapi_call_id,
                CAST(:voice_settings AS jsonb)
            )
            RETURNING call_id, started_at
        """)

        result = db.execute(
            query,
            {
                "vapi_call_id": request.vapi_call_id,
                "voice_settings": json.dumps(request.voice_settings),
            },
        ).mappings().one()

        db.commit()

        return {
            "message": "Call started",
            "call_id": result["call_id"],
            "started_at": result["started_at"],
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
            "message": "Transcript message saved",
            "message_id": result["message_id"],
            "timestamp": result["timestamp"],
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
    db: Session = Depends(get_db),
):
    try:
        result = db.execute(
            text("""
                UPDATE calls
                SET
                    ended_at = COALESCE(ended_at, NOW()),
                    customer_intent = COALESCE(
                        :customer_intent, customer_intent
                    ),
                    order_id = COALESCE(:order_id, order_id),
                    customer_verified = customer_verified OR :customer_verified,
                    resolution_status = :resolution_status,
                    handed_off_to_human = :handed_off_to_human,
                    language = COALESCE(:language, language),
                    customer_sentiment = COALESCE(
                        :customer_sentiment, customer_sentiment
                    ),
                    call_summary = COALESCE(
                        :call_summary, call_summary
                    )
                WHERE call_id = :call_id
                RETURNING call_id, ended_at
            """),
            {
                "call_id": call_id,
                "customer_intent": request.customer_intent,
                "order_id": request.order_id,
                "customer_verified": request.customer_verified,
                "resolution_status": request.resolution_status,
                "handed_off_to_human": request.handed_off_to_human,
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
def get_call_history(db: Session = Depends(get_db)):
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
    db: Session = Depends(get_db),
):
    try:
        call = db.execute(
            text("""
                SELECT *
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
    try:
        internal_call_id = get_internal_call_id(db, vapi_call_id)

        result = get_order_details(
            db=db,
            order_id=request.order_id,
            phone_last4=request.phone_last4,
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
                    'get_order_details',
                    CAST(:arguments AS jsonb),
                    CAST(:result AS jsonb),
                    :execution_status
                )
            """),
            {
                "call_id": internal_call_id,
                "arguments": json.dumps({
                    "order_id": request.order_id,
                }),
                "result": json.dumps(result),
                "execution_status": (
                    "SUCCESS" if result["success"] else "REJECTED"
                ),
            },
        )

        if result.get("verified"):
            db.execute(
                text("""
                    UPDATE calls
                    SET
                        order_id = :order_id,
                        customer_verified = TRUE
                    WHERE call_id = :call_id
                """),
                {
                    "call_id": internal_call_id,
                    "order_id": request.order_id.strip().upper(),
                },
            )

        db.commit()
        return result

    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Order lookup failed.",
        )


# Business tool: cancel order

@app.post("/tools/cancel-order")
def order_cancellation(
    request: CancelOrderRequest,
    vapi_call_id: str,
    _: None = Depends(verify_vapi_tool_secret),
    db: Session = Depends(get_db),
):
    try:
        internal_call_id = get_internal_call_id(db, vapi_call_id)

        result = cancel_order(
            db=db,
            order_id=request.order_id,
            phone_last4=request.phone_last4,
            confirmed=request.confirmed,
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
                    'cancel_order',
                    CAST(:arguments AS jsonb),
                    CAST(:result AS jsonb),
                    :execution_status
                )
            """),
            {
                "call_id": internal_call_id,
                "arguments": json.dumps({
                    "order_id": request.order_id,
                    "confirmed": request.confirmed,
                }),
                "result": json.dumps(result),
                "execution_status": (
                    "SUCCESS" if result["success"] else "REJECTED"
                ),
            },
        )

        if result["success"]:
            db.execute(
                text("""
                    UPDATE calls
                    SET
                        order_id = :order_id,
                        customer_verified = TRUE,
                        customer_intent = 'CANCEL_ORDER',
                        resolution_status = 'RESOLVED'
                    WHERE call_id = :call_id
                """),
                {
                    "call_id": internal_call_id,
                    "order_id": request.order_id.strip().upper(),
                },
            )

        db.commit()
        return result

    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Order cancellation failed.",
        )


# Business tool: human handoff

@app.post("/tools/transfer-to-human")
def human_handoff(
    request: HumanHandoffRequest,
    vapi_call_id: str,
    _: None = Depends(verify_vapi_tool_secret),
    db: Session = Depends(get_db),
):
    try:
        internal_call_id = get_internal_call_id(db, vapi_call_id)

        return transfer_to_human(
            db=db,
            call_id=str(internal_call_id),
            reason=request.reason,
            summary=request.summary,
            order_id=request.order_id,
        )

    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to initiate human handoff.",
        )