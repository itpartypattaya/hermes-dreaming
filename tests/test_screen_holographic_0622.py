"""The screen of holographic 0.62.2 in the dream's own check (classify_unsafe): a login with its password in a list, and after the words
for an access and an account in other languages. The copy of 0.62.1 read the first item of a list only and knew the words in English and
Russian: the night could offer such a text for durable memory, and the report showed it. Every value is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402
import holo_screen  # noqa: E402

LISTS = [
    "Доступы:\n- сервер: vera / Kitty2019", "Доступы:\n- почта: example.com\n- сервер: vera/Kitty2019", "- сервер: vera / Kitty7Cat",
    "Credentials:\n- site: example.com\n- panel: vera / Kitty2019", "- роутер: admin / Summer2024", "- 服务器: vera / Kitty2019",
]
ABROAD = [
    "Zugang zum Server: vera/Kitty7Cat", "Acceso al servidor: vera/Kitty2019", "Accès au serveur: vera/Kitty2019", "Conta: vera/Kitty2019",
    "Dostęp do serwera: vera/Kitty2019", "Sunucu erişimi: vera/Kitty2019", "Обліковий запис: vera/Kitty2019", "账号: vera/Kitty2019",
    "アカウント: vera/Kitty2019", "계정: vera/Kitty2019", "บัญชี: vera/Kitty2019", "खाता: vera/Kitty2019", "حساب: vera/Kitty2019",
]
FACTS = [
    "- сервер: backups/Photos2024", "- роутер: tp-link / ArcherC80", "- VPN: kz/Almaty2024", "- сервер: acme/Stage2Prod", "- CRM: Bitrix24 / amoCRM",
    "Доступ к репозиториям:\n- сайт: acme/Shop2025\n- бот: acme/Helper2025", "- книга: vera / Kitty2019", "Acceso al repositorio: acme/Tienda2025",
    "Zugang zum Ordner: team/Fotos2024", "Konto: 10:00/20:00", "登录: 微信/QQ",
]


class ProviderScreen0622Tests(unittest.TestCase):
    def test_a_login_with_its_password_is_held_back(self):
        for text in LISTS + ABROAD:
            with self.subTest(text):
                self.assertTrue(holo_screen._recall_problem(text))
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_a_list_of_something_else_and_a_place_are_facts(self):
        for text in FACTS:
            with self.subTest(text):
                self.assertIsNone(holo_screen._recall_problem(text))
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
