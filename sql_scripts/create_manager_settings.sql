
CREATE TABLE IF NOT EXISTS manager_settings (
    id INTEGER PRIMARY KEY DEFAULT 1
        CHECK (id = 1),

    speed NUMERIC(3, 1) NOT NULL DEFAULT 1.0
        CHECK (speed >= 0.7 AND speed <= 1.3),

    tone VARCHAR(32) NOT NULL DEFAULT 'Friendly'
        CHECK (
            tone IN ('Friendly', 'Formal', 'Empathetic')
        ),

    voice VARCHAR(64) NOT NULL DEFAULT 'nova'
        CHECK (
            voice IN ('nova', 'shimmer', 'alloy')
        ),

    language VARCHAR(32) NOT NULL DEFAULT 'Auto-detect'
        CHECK (
            language IN (
                'Auto-detect',
                'English',
                'Hindi',
                'Hinglish'
            )
        ),

    reply_length VARCHAR(32) NOT NULL DEFAULT 'Short'
        CHECK (
            reply_length IN ('Short', 'Detailed')
        ),

    custom_instructions TEXT NOT NULL DEFAULT '',

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO manager_settings (id, speed, tone, voice, language, reply_length, custom_instructions)
VALUES (1, 1.0, 'Friendly', 'nova', 'Auto-detect', 'Short', '')
ON CONFLICT (id) DO NOTHING;
