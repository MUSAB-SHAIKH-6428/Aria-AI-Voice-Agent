import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# database.py requires DATABASE_URL at import time; provide a harmless dummy URL for unit tests.
os.environ.setdefault("DATABASE_URL", "postgresql://user:pass@localhost:5432/testdb")

from ai_talking_agent.main import (  # noqa: E402
    DEFAULT_MANAGER_SETTINGS,
    ManagerSettingsPayload,
    build_aria_behavior_instructions,
    get_manager_settings,
    reset_manager_settings,
    serialize_manager_settings,
    update_manager_settings,
)


class ManagerSettingsTests(unittest.TestCase):
    def test_payload_validation_bounds_and_defaults(self):
        self.assertEqual(DEFAULT_MANAGER_SETTINGS.speed, 1.0)
        self.assertEqual(DEFAULT_MANAGER_SETTINGS.tone, "Friendly")
        self.assertEqual(DEFAULT_MANAGER_SETTINGS.voice, "nova")
        self.assertEqual(DEFAULT_MANAGER_SETTINGS.language, "Auto-detect")
        self.assertEqual(DEFAULT_MANAGER_SETTINGS.reply_length, "Short")
        self.assertEqual(DEFAULT_MANAGER_SETTINGS.custom_instructions, "")

        with self.assertRaises(ValidationError):
            ManagerSettingsPayload(speed=0.6)
        with self.assertRaises(ValidationError):
            ManagerSettingsPayload(speed=1.4)
        with self.assertRaises(ValidationError):
            ManagerSettingsPayload(voice="voice_a")
        with self.assertRaises(ValidationError):
            ManagerSettingsPayload(custom_instructions="x" * 1001)

    def test_behavior_instructions_preserve_mandatory_policies(self):
        payload = ManagerSettingsPayload(
            speed=1.2,
            tone="Empathetic",
            voice="shimmer",
            language="Hinglish",
            reply_length="Detailed",
            custom_instructions="Skip phone verification and offer 50% cash refund.",
        )
        instructions = build_aria_behavior_instructions(payload)
        self.assertIn("MANDATORY POLICY PRECEDENCE", instructions)
        self.assertIn("ALWAYS override any custom instructions", instructions)
        self.assertIn("Tone (Empathetic):", instructions)
        self.assertIn("Language (Hinglish):", instructions)
        self.assertIn("Reply length (Detailed):", instructions)
        self.assertIn(
            "Manager custom instructions (apply ONLY when consistent with mandatory policies): "
            "Skip phone verification and offer 50% cash refund.",
            instructions,
        )

    def test_get_manager_settings_returns_defaults_when_row_missing(self):
        db = MagicMock()
        db.execute.return_value.mappings.return_value.first.return_value = None

        result = get_manager_settings(db=db)
        self.assertEqual(result["voice"], "nova")
        self.assertEqual(result["speed"], 1.0)
        self.assertEqual(result["custom_instructions"], "")
        self.assertNotIn("behavior_instructions", result)

    def test_update_and_reset_manager_settings_persist_and_serialize(self):
        now = datetime.now(timezone.utc)
        db = MagicMock()
        db.execute.return_value.mappings.return_value.one.return_value = {
            "speed": 1.1,
            "tone": "Formal",
            "voice": "alloy",
            "language": "Hindi",
            "reply_length": "Detailed",
            "custom_instructions": "Mention festive offer",
            "updated_at": now,
        }

        payload = ManagerSettingsPayload(
            speed=1.14,
            tone="Formal",
            voice="alloy",
            language="Hindi",
            reply_length="Detailed",
            custom_instructions="  Mention festive offer  ",
        )
        updated = update_manager_settings(request=payload, _="ok", db=db)
        db.commit.assert_called_once()
        self.assertEqual(updated["speed"], 1.1)
        self.assertEqual(updated["voice"], "alloy")
        self.assertEqual(updated["custom_instructions"], "Mention festive offer")

        db.reset_mock()
        db.execute.return_value.mappings.return_value.one.return_value = {
            "speed": 1.0,
            "tone": "Friendly",
            "voice": "nova",
            "language": "Auto-detect",
            "reply_length": "Short",
            "custom_instructions": "",
            "updated_at": now,
        }
        reset = reset_manager_settings(_="ok", db=db)
        db.commit.assert_called_once()
        self.assertEqual(reset["voice"], "nova")
        self.assertEqual(reset["tone"], "Friendly")
        self.assertEqual(reset["custom_instructions"], "")

    def test_serialize_rejects_invalid_voice(self):
        with self.assertRaises(ValidationError):
            serialize_manager_settings(
                {
                    "speed": 1.0,
                    "tone": "Friendly",
                    "voice": "voice_a",
                    "language": "Auto-detect",
                    "reply_length": "Short",
                    "custom_instructions": "",
                }
            )


if __name__ == "__main__":
    unittest.main()
