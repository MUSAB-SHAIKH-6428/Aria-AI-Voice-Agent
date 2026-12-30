-- Stage 1 additive migration: per-call ownership token hash + transcript idempotency
-- Non-destructive and safe to run multiple times. Existing rows remain unchanged (NULL).

ALTER TABLE calls
ADD COLUMN IF NOT EXISTS session_token_hash VARCHAR(64);

ALTER TABLE transcript_messages
ADD COLUMN IF NOT EXISTS client_message_id VARCHAR(64);

CREATE UNIQUE INDEX IF NOT EXISTS uq_transcript_messages_call_client_id
ON transcript_messages (call_id, client_message_id)
WHERE client_message_id IS NOT NULL;
