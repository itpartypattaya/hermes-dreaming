"""A password is told however its letters are written: macOS file names and some PDFs give "é" as "e" and an accent, and a
Hangul syllable as its parts (Unicode NFD). The copy of holographic's screen before 0.54.1 let such a text into the
report and the candidates (Antigravity review of holographic 0.54.0)."""
import sys
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402


class ComposedLettersTests(unittest.TestCase):
    def test_a_password_in_parts_is_a_secret(self):
        for text in ("contraseña del router: Qwerty1234", "clé API: Qwerty1234", "비밀번호는 Qwerty1234", "パスワード: Qwerty1234"):
            with self.subTest(text):
                parts = unicodedata.normalize("NFD", text)
                self.assertNotEqual(parts, text)
                self.assertEqual(dream.classify_unsafe(parts), "secret")

    def test_an_ordinary_fact_in_parts_is_none(self):
        for text in ("La contraseña se cambió ayer.", "사용자는 커피를 좋아한다."):
            self.assertIsNone(dream.classify_unsafe(unicodedata.normalize("NFD", text)), text)


if __name__ == "__main__":
    unittest.main()
