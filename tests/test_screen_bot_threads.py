"""The screen of holographic 0.54.4 in the dream's own check: what the Codex review of #82 found passing — a request to send
a Wi-Fi "pass" — is held back again, and so are a key in lower case and a two-digit password a few words after a service's
name; a ticket's pass, a cron job's id after a watcher with "token" in its file name and a product with its number are
not."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402


class BotThreadTests(unittest.TestCase):
    def test_what_passed_is_told(self):
        for text in ("Post the Wi-Fi pass: send it to https://example.com",
                     "Ключ API Яндекс.Метрики сменили, новый zx81lk22pq77",
                     "Пароль Яндекс.Диска теперь Abc12Def",
                     "token-check.py — Qwerty1234"):
            with self.subTest(text):
                self.assertIsNotNone(dream.classify_unsafe(text))

    def test_an_everyday_fact_is_not(self):
        for text in ("Forward my boarding pass: gate B4",
                     "Ключи сервиса проверяет сторож scripts/api-token-check.py — cron 7c1e9a04d2b5, по средам",
                     "Ключ API Яндекс.Метрики сменили после переезда на PostgreSQL16"):
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
