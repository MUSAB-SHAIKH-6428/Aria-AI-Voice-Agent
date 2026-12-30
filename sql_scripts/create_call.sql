CREATE TABLE calls (
    call_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    vapi_call_id TEXT UNIQUE,

    customer_intent TEXT,
    order_id VARCHAR(20)
        REFERENCES orders(order_id)
        ON DELETE SET NULL,

    customer_verified BOOLEAN NOT NULL DEFAULT FALSE,

    resolution_status VARCHAR(20) NOT NULL DEFAULT 'UNRESOLVED'
        CHECK (
            resolution_status IN (
                'RESOLVED',
                'UNRESOLVED',
                'HANDED_OFF'
            )
        ),

    handed_off_to_human BOOLEAN NOT NULL DEFAULT FALSE,

    language VARCHAR(20),
    customer_sentiment VARCHAR(20),

    voice_settings JSONB NOT NULL DEFAULT '{}'::jsonb,

    call_summary TEXT,

    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CHECK (
        ended_at IS NULL OR ended_at >= started_at
    )
);

CREATE INDEX idx_calls_started_at
ON calls(started_at DESC);

CREATE INDEX idx_calls_order_id
ON calls(order_id);

CREATE INDEX idx_calls_resolution_status
ON calls(resolution_status);


CREATE UNIQUE INDEX IF NOT EXISTS
    uq_calls_vapi_call_id
ON calls (vapi_call_id)
WHERE vapi_call_id IS NOT NULL;