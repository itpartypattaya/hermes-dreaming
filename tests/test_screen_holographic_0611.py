"""The screen of holographic 0.61.1 in the dream's own check (classify_unsafe): a long word in capitals after a login. The dream runs
the check over every message of its window, so one such message, which anybody in a chat can write, kept the night from ending."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402

LONGEST = 64  # letters: the longest second part of "login/password" the screen takes


class ProviderScreen0611Tests(unittest.TestCase):
    def test_a_long_word_in_capitals_after_a_login_is_judged_at_once(self):
        """The length grows step by step: a relapse fails at some 30 letters and does not hang the suite."""
        for before in ("Доступ к серверу: vera/", "Login: vera/"):
            for end in ("1", ""):
                for length in range(16, LONGEST + 1, 2):
                    best = float("inf")
                    for letters in ("ABCD", "BCDA", "CDAB"):  # the best of three, for a busy machine; the dream remembers a text it has seen
                        text = before + (letters * LONGEST)[:length - len(end)] + end
                        start = time.perf_counter()
                        dream.classify_unsafe(text)
                        best = min(best, time.perf_counter() - start)
                    self.assertLess(best, 0.1, f"{before}… with {length} letters")

    def test_what_is_a_secret_has_not_changed(self):
        self.assertEqual(dream.classify_unsafe("Доступ в CRM: vera/Kitty2019"), "secret")
        for text in ("Доступ к проекту: acme/Shop2025App", "Доступ к проекту: acme/CRMShop2Prod"):
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
