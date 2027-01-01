"""The screen of holographic 0.62.1 in the dream's own check (classify_unsafe): a login with a password of two words around one to three
digits. The copy of 0.61.1 took such a password for a thing's name, like Shop2App, whatever stood before it: the night could offer the
sentence for durable memory, and the report showed it. Every value is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402
import holo_screen  # noqa: E402

SECRETS = [
    "Доступ к серверу: vera/Kitty7Cat", "Логин: vera/Dragon12Fire", "Учётка в CRM: vera/Sunny3Day", "Доступ к роутеру Keenetic: vera/Kitty7Cat",
    "Доступ к серверу Hetzner: vera/Kitty7Cat", "Доступ к серверу проекта: vera/Horse123Battery", "Логин: dev/Kitty7Cat", "Логин: Vera/Kitty7Cat",
    "Login: vera/Winter9Storm", "Access to the project server: vera/Kitty7Cat", "Login zum Server: vera/Kitty7Cat",
    "Login al servidor del proyecto: vera/Summer7K",
]
NAMES = [  # a project, a repository and a service by its name are written with a slash themselves
    "Доступ к проекту: acme/Stage2Prod", "Доступ к проекту на сервере: acme/Stage2Prod", "Доступ к репозиторию: acme/Shop12App",
    "Логин в Notion: vera/Team2Hub", "Учётка GitHub acme/Shop12App", "Access to the repo: acme/Premium4K",
    "Login al proyecto en el servidor: acme/Stage2Prod", "Login zum Projekt: acme/CRMShop2Prod",
]


class ProviderScreen0621Tests(unittest.TestCase):
    def test_a_login_with_a_password_of_two_words_is_held_back(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertTrue(holo_screen._recall_problem(text))
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_a_thing_written_with_its_owner_is_a_fact(self):
        for text in NAMES:
            with self.subTest(text):
                self.assertIsNone(holo_screen._recall_problem(text))
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
