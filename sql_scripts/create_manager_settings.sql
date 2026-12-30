
CREATE TABLE manager_settings (
    id SMALLINT PRIMARY KEY DEFAULT 1
        CHECK (id = 1),

    speed NUMERIC(2, 1) NOT NULL DEFAULT 1.0
        CHECK (speed BETWEEN 0.7 AND 1.3),

    tone VARCHAR(20) NOT NULL DEFAULT 'Friendly'
        CHECK (
            tone IN ('Friendly', 'Formal', 'Empathetic')
        ),

    voice VARCHAR(50) NOT NULL DEFAULT 'voice_a',

    language VARCHAR(20) NOT NULL DEFAULT 'Auto-detect'
        CHECK (
            language IN (
                'Auto-detect',
                'English',
                'Hindi',
                'Hinglish'
            )
        ),

    reply_length VARCHAR(20) NOT NULL DEFAULT 'Short'
        CHECK (
            reply_length IN ('Short', 'Detailed')
        ),

    custom_instructions TEXT NOT NULL DEFAULT '',

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO manager_settings (id)
VALUES (1)
ON CONFLICT (id) DO NOTHING;
