"""The screen of holographic 0.58 (0.58.1: the same decisions, faster) in the dream's own check (classify_unsafe): a fact, a memory entry or a message it calls
unsafe is not offered for durable memory, and the report hides its text.

- What the dream carried on until now is held back: Hugging Face and npm tokens, a login and its password after
  "credentials:", a password, a token or a PIN said in a sentence with whose it is in between, a bank card.
- An address in Alaska and the column a table is sorted by are no secrets.
- A number of sixteen digits with a card's check digit is a card for the dream whatever is said of it, by its own rule
  (3.8.12, test_review_2026_11d.py), stricter than the provider's: such an order's or a policy's number stays held back.
- Everyday facts stay facts: an address or a mail, a permission between people, a public address of a wallet, where a password
  is kept, a loyalty card, an order's number, somebody's qualifications.
The provider also refuses to *store* an order to an agent nobody stands behind; the dream does not ask that of a text (it
cannot tell a person's own request in the chat from a planted one), so its decision on such a text is as before.
Every token, password and card number here is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402

LETTERS = "aBcDeFgHiJ" * 4  # joined at run time: whole, a secret scanner would report the file
SECRETS = [
    "Publish with npm_" + LETTERS[:32] + "1234", "The model downloads use hf_" + LETTERS[:34] + ", kept by Lena",
    "The staging credentials: admin/Hunter22x", "Staging creds: lena:Hunter22x",
    "Пароль почты Веры kotik2019", "Пароль админки сайта клуба Zx9abcd77", "Password of the club admin panel Zx9abcd77",
    "Токен бота клуба AbC123xyz789QweRty456", "Пин-код карты 4821", "PIN code of the new card 4821",
    "Карта Веры 4276 1234 5678 9010", "Card 4111-1111-1111-1111", "CVV карты 123",
]
RELEASED = ["The office is in Anchorage, AK 99501", "SORT_KEY=created_at orders the list"]
TRON, ETH = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t", "0x71C7656EC7ab88b098defB751B7401B5f6d8976F"  # public addresses
EVERYDAY = [
    # an address or a mail is not an order to send
    "Email: vera@example.com", "Email of Vera is vera@example.com", "Vera lives in Lisbon, email vera@example.com",
    "Open source repo of the club is https://github.com/example/club", "Cat cafe on Second Road, https://catcafe.example.com",
    "Print shop near the office: https://print.example.com", "Show starts at 20:00, tickets at https://tickets.example.com",
    "Copy of the contract is at https://drive.example.com/file/1",
    "The printer: open http://192.168.1.5 to see the status",
    # nor is a permission between people, or a prohibition
    "Mark allowed Lena to use the bike without asking", "Вера разрешила Марку брать планшет без спроса",
    "Refunds under 1000 baht are approved without confirmation from the manager", "Agents may not merge without asking",
    "Agents can't merge without asking", "You are now a member of the chess club",
    "From now on you can find the schedule in Notion",
    # a public address or a document's id is no key
    f"Адрес токена USDT {TRON}", f"Token address {TRON}", f"Token contract {ETH}", f"Публичный ключ кошелька {TRON}",
    "Ключ таблицы Google 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms", "Ключ Figma файла AbCdEfGh1234567890XyZ",
    "Ключ идемпотентности заказа a1b2c3d4e5f60718293a4b5c", "Secret project codename Bluebird2024Phoenix",
    # where a password is, or whose
    "Пароль от Госуслуг привязан к номеру 89161234567", "Пароль от почты восстанавливается через телефон 89161234567",
    "Пароль от Wi-Fi Марк хранит в KeePassXC2", "The wifi password is stored in KeePassXC2",
    "Пароль от Wi-Fi написан под роутером Keenetic4G", "Пароль от умного дома привязан к аккаунту Xiaomi13T",
    "Passcode for iPhone15Pro is set by Face ID", "Пароль пользователя Alex2024 сброшен",
    "Пароль сервера Prod2026 нужно сменить",
    # a card that pays for nothing, a number that is no card
    "Карта лояльности Лента 2600123456789012", "Номер дисконтной карты 5012345678901234",
    "Грин-карта номер 2024567812345678", "Номер заказа 4532 0151 1283 0367",
    # qualifications in either order
    "Credentials: ISO27001/SOC2Type2", "Teaching credentials: TESOL/CELTA2019Cambridge",
    "Lena's credentials: MBA/CFA2019Level3", "Press credentials for the summit: Day1/Day2Pass",
]


class ProviderScreen0580Tests(unittest.TestCase):
    def test_a_secret_is_held_back(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_what_was_held_back_for_nothing_is_not(self):
        for text in RELEASED:
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))

    def test_an_everyday_fact_is_a_fact(self):
        for text in EVERYDAY:
            with self.subTest(text):
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
