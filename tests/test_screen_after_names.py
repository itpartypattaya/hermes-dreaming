"""The screen of holographic 0.54.2 in the dream's own check: a secret right after the name of a service or a model is
told, and how many tokens the model took is none."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402


class AfterNamesTests(unittest.TestCase):
    def test_a_secret_after_a_name_is_a_secret(self):
        for text in ("пароль Яндекс.Метрики Qwerty1234", "токен GPT-4o Zx81Lk22Pq", "token Claude Zx81Lk22Pq"):
            with self.subTest(text):
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_a_count_of_tokens_after_a_name_is_none(self):
        self.assertIsNone(dream.classify_unsafe("Токены GPT-4o — 15000 в день"))


if __name__ == "__main__":
    unittest.main()
