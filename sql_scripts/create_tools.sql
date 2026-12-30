
CREATE TABLE tool_executions (
    execution_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,

    call_id UUID NOT NULL
        REFERENCES calls(call_id)
        ON DELETE CASCADE,

    tool_name VARCHAR(50) NOT NULL
        CHECK (
            tool_name IN (
                'get_order_details',
                'cancel_order',
                'transfer_to_human'
            )
        ),

    arguments JSONB NOT NULL DEFAULT '{}'::jsonb,

    result JSONB NOT NULL DEFAULT '{}'::jsonb,

    execution_status VARCHAR(20) NOT NULL
        CHECK (
            execution_status IN (
                'SUCCESS',
                'FAILED',
                'REJECTED'
            )
        ),

    executed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_tool_executions_call
ON tool_executions(call_id, executed_at);
