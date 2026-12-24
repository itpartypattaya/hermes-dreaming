"""The screen of holographic 0.59.10 in the dream's own check (classify_unsafe): a password given after the place it is kept in, in the
forms the copy of 0.59.7 let through: the night could offer it for durable memory, and the report showed it. Every value is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402
import holo_screen  # noqa: E402

SECRETS = [
    "Die Kennwörter liegen im Tresor: Zx9abcd77", "Das Passwort liegt im Tresor, es ist Büro2026",
    "Die Passwörter liegen im Tresor, sie sind kotik2019", "Het wachtwoord ligt in de kluis en is kotik2019",
    "admin_passwort = MySecretPassword", "Пароль сменили, номер заявки: Summer2026, это новый пароль",
    "Пин-код сменили, номер заявки: 482190, им и входить", "The gate PIN — the order: 482190",
]
KEPT_IN_THE_COPY = [
    "The password was reset by Vera, ticket number: INC0045321. The new password is in Bitwarden.",
    "The password is stored with KeePassXC2, rotated on May 12, 2026", "The password is stored with KeePassXC2, it is backed up daily",
    "The password is stored with KeePassXC2 and synced to Synology2NAS", "Das Passwort liegt im Ordner Müller2024",
]


class ProviderScreen05910Tests(unittest.TestCase):
    def test_a_password_after_its_place_is_held_back(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertTrue(holo_screen._recall_problem(text))
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_an_ordinary_sentence_after_it_is_no_secret_to_the_copy(self):
        """A rule of the dream's own is older and stricter: it still holds the first one back from durable memory."""
        for text in KEPT_IN_THE_COPY:
            with self.subTest(text):
                self.assertIsNone(holo_screen._recall_problem(text))


if __name__ == "__main__":
    unittest.main()
