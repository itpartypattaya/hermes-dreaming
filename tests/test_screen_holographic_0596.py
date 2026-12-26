"""The screen of holographic 0.59.6 in the dream's own check (classify_unsafe): the number of a ticket or a request, named as
such in a text about a password that was reset, is no password (Codex review of #92). With the copy of 0.59.5 the night
left such a fact out and the report hid it. The number that is the password stays a secret. Every value here is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402
import holo_screen  # noqa: E402

TRACKED = ["For password resets, the request ID is AbC123xyz789.", "The API key was rotated, request ID: AbC123xyz789"]
# The copy lets these through too; a rule of the dream's own, older and stricter (dream._unseparated_secret and
# _password_marker_unsafe), holds them back from durable memory still
TRACKED_IN_THE_COPY = [
    "The password was reset by Vera, ticket number: INC0045321.", "Vera reset the PIN, ticket number: 482190",
    "Пароль сбросила Вера, ID заявки: AbC123xyz789",
]
SECRETS = [
    "The PIN is the ticket number: 482190", "Пин-код — номер заявки: 482190", "I changed the door PIN, order number: 482190",
    "The password was reset by Vera, ticket number: Zx9abcd77 is the new password",
    "The password was reset by Vera, ticket number INC0045321, it is Zx9abcd77",
]


class ProviderScreen0596Tests(unittest.TestCase):
    def test_the_number_of_a_request_is_no_secret(self):
        for text in TRACKED + TRACKED_IN_THE_COPY:
            with self.subTest(text):
                self.assertIsNone(holo_screen._recall_problem(text))

    def test_the_night_may_offer_it(self):
        for text in TRACKED:
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))

    def test_the_number_that_is_the_password_is_held_back(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertTrue(holo_screen._recall_problem(text))
                self.assertEqual(dream.classify_unsafe(text), "secret")


if __name__ == "__main__":
    unittest.main()
