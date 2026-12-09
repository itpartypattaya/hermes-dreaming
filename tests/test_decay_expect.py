"""Step 7 (decay questions) on holographic >= 0.42.0: the answer closes the fact the human was shown, not a later text.

Requirements:
- a conflict (step 6) answered later is checked the same way before its `change`;
- before `end` / `change` / `correct` the agent reads `fact_store history`, and when the current text is the one the
  human was shown it passes that version's `version_id` as `expect`, so a change that lands between the check and
  the write is refused (`changed_since`) instead of being overwritten; on `changed_since` it reads `history` again
  and asks again with the new text;
- providers before 0.42.0 ignore `expect` on these writes, so the `history` check stays;
- a `forget` on the human's "forget it" carries the same `expect` (holographic >= 0.43.0), so a fact changed after
  `history` is not deleted with its new text;
- the call the step describes works against holographic's own code when it is at hand: the version `history`
  showed lets the write through, a change after it stops the write and nothing is written.

Run:  python -m unittest discover -s tests   (from the skill directory)
"""

import importlib
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

from test_dream import ROOT
from test_duplicate_review_340 import _provider_dir, _read


def _flat(part):
    return " ".join(part.split())


class StepSevenTextTests(unittest.TestCase):
    """What the agent is told in step 7, compared with the spaces folded (a re-wrapped line must not fail)."""

    @classmethod
    def setUpClass(cls):
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        cls.step7 = _flat(text.split("\n7. ", 1)[1].split("\n7a. ", 1)[0])
        cls.step6 = _flat(text.split("\n6. ", 1)[1].split("\n7. ", 1)[0])

    def test_a_conflict_answered_later_is_checked_the_same_way(self):
        self.assertIn("A `change` that follows a human's answer reads `history` and passes `expect` as in step 7",
                      self.step6)

    def test_the_version_history_showed_goes_with_the_write(self):
        self.assertIn("call `fact_store history {fact_id}`", self.step7)
        self.assertIn('`expect: {"<fact_id>": <version_id>}`', self.step7)
        self.assertIn("with `end` / `change` / `correct`", self.step7)

    def test_a_refusal_means_read_again_and_ask_again(self):
        self.assertIn("`changed_since`", self.step7)
        self.assertIn("read `history` again and ask again with the new text", self.step7)

    def test_older_providers_keep_the_history_check(self):
        self.assertIn("holographic ≥ 0.42.0", self.step7)
        self.assertIn("Older providers ignore it, so the `history` check stays", self.step7)
        self.assertNotIn("only a merge checks versions", self.step7)

    def test_forget_carries_the_version_too(self):
        self.assertIn("and with `forget` (holographic ≥ 0.43.0)", self.step7)
        self.assertNotIn("`forget` takes no `expect`", self.step7)
        self.assertIn('`fact_store forget {fact_id, expect: {"<fact_id>": <version_id>}}`', self.step7)
        self.assertIn("after a `changed_since` remove nothing and ask again", self.step7)


class ProviderExpectTests(unittest.TestCase):
    """Step 7's `expect` against holographic's own code: `expecting` around `change_fact` / `end_fact`, as
    `fact_store change` / `end` run them. The store module is loaded without the plugin's `__init__` (which needs
    Hermes core); the core's WAL helper, which only sets the journal mode, is stood in for."""

    @classmethod
    def setUpClass(cls):
        where = _provider_dir()
        if where is None or "def expecting" not in _read(Path(where) / "history.py"):
            raise unittest.SkipTest("no holographic >= 0.42.0 at hand (expect on change / correct / end): set "
                                    "HOLOGRAPHIC_PROVIDER to its directory")
        cls._saved = {k: sys.modules.get(k) for k in ("hermes_state_wal", "_holo_expect")}
        wal = types.ModuleType("hermes_state_wal")
        wal.apply_wal_with_fallback = lambda conn, db_label=None: conn.execute("PRAGMA journal_mode=WAL")
        sys.modules.setdefault("hermes_state_wal", wal)
        pkg = types.ModuleType("_holo_expect")
        pkg.__path__ = [str(where)]
        sys.modules["_holo_expect"] = pkg
        cls.store_mod = importlib.import_module("_holo_expect.store")
        cls.history = importlib.import_module("_holo_expect.history")

    @classmethod
    def tearDownClass(cls):
        for name in [m for m in sys.modules if m.startswith("_holo_expect")]:
            del sys.modules[name]
        for name, mod in cls._saved.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "memory_store.db"
        self.store = self.store_mod.MemoryStore(db_path=str(self.db), hrr_dim=64)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def shown(self, fact_id):
        """What step 7 reads: the current version in `history`."""
        current = [v for v in self.store.history(fact_id)["versions"] if v["status"] == "current"]
        return current[0]["version_id"], current[0]["content"]

    def texts(self, fact_id):
        con = sqlite3.connect(self.db)
        try:
            return [r[0] for r in con.execute("select content from fact_versions where fact_id = ? order by seq",
                                              (fact_id,))]
        finally:
            con.close()

    def test_the_version_shown_lets_the_answer_through(self):
        fact = self.store.add_fact("Виктор служит на мосту через Неву")
        version, text = self.shown(fact)
        with self.store.expecting({str(fact): version}):
            self.store.change_fact(fact, "Виктор работает в порту")
        self.assertEqual(self.texts(fact), [text, "Виктор работает в порту"])

    def test_a_change_after_history_stops_the_answer_and_nothing_is_written(self):
        fact = self.store.add_fact("Виктор служит на мосту через Неву")
        version, _ = self.shown(fact)
        self.store.change_fact(fact, "Виктор служит на мосту через Фонтанку")  # another session, after `history`
        before = self.texts(fact)
        with self.assertRaises(self.history.ChangedSince) as refused:
            with self.store.expecting({str(fact): version}):
                self.store.end_fact(fact)
        self.assertNotEqual(refused.exception.current[fact], version)
        self.assertEqual(self.texts(fact), before, "nothing written")
        self.assertEqual(self.shown(fact)[1], "Виктор служит на мосту через Фонтанку", "the fact did not end")


if __name__ == "__main__":
    unittest.main()
