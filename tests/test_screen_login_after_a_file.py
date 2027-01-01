"""The credential screen in the dream's own check (classify_unsafe): a file or a folder named shortly before a login does not make the
login and its password a path. With the copy of holographic 0.62.2 the night could offer such a text for durable memory, and the report
showed it. Every value is made up."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402
import holo_screen  # noqa: E402

LOGINS = [
    "Die Datei enthält Login: vera/Kitty2019", "Datei hochgeladen – Login: vera/Kitty2019", "Shared folder login: vera/Kitty2019",
    "In folder backups — Login: vera/Kitty2019", "Shared folder access: vera / Kitty2019", "Fichier joint – compte: vera/Kitty2019",
    "Dosya yüklendi – hesap: vera/Kitty2019", "文件已上传 账号: vera/Kitty2019", "Login zum Ordner: vera/Kitty2019",
]
FACTS = ["Ordnerzugang: team/Fotos2024", "Klasöre erişim: team/Foto2024", "文件夹的账号: team/Photos2024", "フォルダへのアクセス: team/Photos2024", "저장소 계정: acme/Shop2025",
         "Zugang zum Ordner: team/Fotos2024", "Akses folder: team/Foto2024"]


class LoginAfterAFileTests(unittest.TestCase):
    def test_a_login_with_its_password_is_held_back(self):
        for text in LOGINS:
            with self.subTest(text):
                self.assertTrue(holo_screen._recall_problem(text))
                self.assertEqual(dream.classify_unsafe(text), "secret")

    def test_what_a_folder_is_opened_with_is_a_fact(self):
        for text in FACTS:
            with self.subTest(text):
                self.assertIsNone(holo_screen._recall_problem(text))
                self.assertIsNone(dream.classify_unsafe(text))


if __name__ == "__main__":
    unittest.main()
