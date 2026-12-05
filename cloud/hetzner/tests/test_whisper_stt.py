#!/usr/bin/env python3
"""Tests del módulo whisper_stt (detección de idioma + empaquetado ES)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
import whisper_stt as wstt  # noqa: E402


class TestParseLanguage(unittest.TestCase):
    def test_stderr_auto_detect(self):
        err = "whisper_full: auto-detected language: zh (p = 0.983)\n..."
        self.assertEqual(wstt.parse_detected_language(err), "zh")

    def test_stderr_english(self):
        err = "auto-detected language: en (p = 0.91)"
        self.assertEqual(wstt.parse_detected_language(err), "en")

    def test_json_result_language(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            p.write_text(json.dumps({"result": {"language": "zh"}, "transcription": [{"text": "你好"}]}))
            self.assertEqual(wstt.parse_detected_language("", p), "zh")

    def test_json_top_level_language(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "out.json"
            p.write_text(json.dumps({"language": "ja"}))
            self.assertEqual(wstt.parse_detected_language("", p), "ja")

    def test_missing(self):
        self.assertIsNone(wstt.parse_detected_language(""))
        self.assertIsNone(wstt.parse_detected_language("", Path("/no/existe.json")))


class TestFormat(unittest.TestCase):
    def test_spanish_passthrough(self):
        t = "Hola Polo, agenda la junta"
        self.assertEqual(wstt.format_for_llm(t, "es"), t)
        self.assertEqual(wstt.format_for_llm(t, None), t)
        self.assertEqual(wstt.format_for_user(t, "es"), t)

    def test_chinese_asks_spanish_translation(self):
        raw = "我们明天开会"
        out = wstt.format_for_llm(raw, "zh")
        self.assertIn("idioma detectado", out.lower())
        self.assertIn("chino", out.lower())
        self.assertIn(raw, out)
        self.assertIn("español", out.lower())
        shown = wstt.format_for_user(raw, "zh")
        self.assertIn("chino", shown.lower())
        self.assertIn(raw, shown)

    def test_english_label(self):
        out = wstt.format_for_llm("See you tomorrow", "en")
        self.assertIn("inglés", out.lower())

    def test_lang_label(self):
        self.assertEqual(wstt.lang_label("zh"), "chino")
        self.assertEqual(wstt.lang_label("xx"), "xx")

    def test_is_spanish(self):
        self.assertTrue(wstt.is_spanish("es"))
        self.assertTrue(wstt.is_spanish(None))
        self.assertFalse(wstt.is_spanish("zh"))


class TestPromptContract(unittest.TestCase):
    """El system prompt de louis_core debe anclar ES + traducción."""

    def test_identity_mentions_translation(self):
        core_path = Path(__file__).resolve().parents[1] / "services" / "louis_core.py"
        text = core_path.read_text(encoding="utf-8")
        self.assertIn("IDIOMA Y TRADUCCIÓN", text)
        self.assertIn("idioma PRINCIPAL", text)
        self.assertIn("Traduce o resume al ESPAÑOL", text)


if __name__ == "__main__":
    unittest.main()
