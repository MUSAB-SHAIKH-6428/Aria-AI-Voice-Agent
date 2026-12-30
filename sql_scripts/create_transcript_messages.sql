
CREATE TABLE transcript_messages (
    message_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    call_id UUID NOT NULL
        REFERENCES calls(call_id)
        ON DELETE CASCADE,

    speaker VARCHAR(20) NOT NULL
        CHECK (
            speaker IN ('CUSTOMER', 'ARIA', 'SYSTEM')
        ),

    message_text TEXT NOT NULL,

    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    response_time_ms INTEGER
        CHECK (
            response_time_ms IS NULL
            OR response_time_ms >= 0
        )
);

CREATE INDEX idx_transcript_call_timestamp
ON transcript_messages(call_id, timestamp);
