"""The screen of holographic 0.59.5 in the dream's own check (classify_unsafe): a text it calls unsafe is not offered for
durable memory, and the report hides it. 0.59.2 stopped at the place a password is kept in, so the password after it went
through; the dream's own rule caught some of them, not all. Every password here is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402
import holo_screen  # noqa: E402

SECRETS = [
    "The password is stored in KeePassXC2, it is Zx9abcd77", "The password is kept in Bitwarden. It is Zx9abcd77",
    "Пароль хранится в KeePassXC2, он Zx9abcd77", "Пароль лежит в сейфе: kotik2019", "Vera knows the PIN, it is 4821",
    "Das Passwort ist in KeePassXC2 gespeichert, es lautet Zx9abcd77", "La contraseña está guardada en KeePassXC2, es Zx9abcd77",
]
EVERYDAY = ["You are now working in Bangkok", "The router is a Keenetic4G", "Anna moved to Lisbon", "The safe is in room 1204"]


class ProviderScreen0595Tests(unittest.TestCase):
    def test_a_password_after_its_place_is_held_back(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_the_copy_itself_sees_it(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertTrue(holo_screen._recall_problem(text))

    def test_an_everyday_fact_is_not(self):
        for text in EVERYDAY:
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
