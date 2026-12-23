"""The screen of holographic 0.59.2 in the dream's own check (classify_unsafe): a text it calls unsafe is not offered for
durable memory, and the report hides it. 0.58.1 let the first list through. The dream's own rule on passwords is stricter than the
provider's: it still holds back a manager's name after one, "Марк хранит пароль от Wi-Fi в KeePassXC2".
Every login and password here is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402

SECRETS = [
    "Доступ к серверу: admin/Summer2024", "Учётка vera/Kitty2019", "Креды: admin/Hunter22x", "Login: admin/Summer2024",
    "Проект закрыт. Логин: admin/Summer2024", "Пароль сервера Summer2024 работает", "Credentials: VERA/KittyCat2019",
]
EVERYDAY = [
    "Доступ к серверу: VPN/WireGuard2024", "Доступ к репозиторию: acme/Shop2025App", "Логин через Google/Apple2ID",
    "Логин в Instagram: itparty/pattaya2024", "Пароль сервера Prod2026 хранится в сейфе", "Вход: 10:00/20:00",
]


class ProviderScreen0592Tests(unittest.TestCase):
    def test_a_secret_is_held_back(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_an_everyday_fact_is_not(self):
        for text in EVERYDAY:
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
