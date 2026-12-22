"""The review of the week to 3.11.0 (Fable, 2026-12-09) and what holographic 0.43.0 made possible (3.12.0).

Requirements:
- a person's late "yes" to `confirm_ask` confirms the text they were asked about, not one written since: the item
  carries the version id of the text it shows and its `call_on_yes` passes it as `expect` (holographic >= 0.43.0
  refuses a rating of a fact that changed since); the same for the calls the agent makes on its own the same night
  (`confirm`, `trust_feedback`, `keywords_needed`);
- the version id is published only when the store's current version holds exactly the text the item shows: a version
  read apart from the text must never be paired with another text; an older store (versions without text, or none)
  gets the calls as before, without `expect`;
- step 7 shows `expect` in every call it spells out, says what a `changed_since` for a fact that is gone means (the
  forget went through: remove the memory entry, do not ask again) and what to do with a version that has no
  `version_id`; 7a, 7b and 7d say to pass the item's `expect` and to skip, or ask again, on `changed_since`;
- a jsonl source saved with a byte-order mark keeps its first fact;
- a time value nobody can read is not quoted into the cron log (it may be a slice of fact text);
- the installer names the real reason an extra source entry is ignored.
"""

import contextlib
import io
import json
import sqlite3
import unittest

import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
from test_dream import ROOT, dream  # noqa: E402
from test_extra_fact_sources import ExtraFixture  # noqa: E402
from test_promote_confirmed import USED, _Holographic  # noqa: E402


def _flat(part):
    return " ".join(part.split())


class _Versions(_Holographic):
    def versions(self, rows, confirmations=True):
        """fact_versions as holographic >= 0.15.0 keeps it, text included: rows of (version_id, fact_id, status,
        content, origin)."""
        con = sqlite3.connect(self.home / "memory_store.db")
        con.execute("CREATE TABLE fact_versions (version_id INTEGER PRIMARY KEY, fact_id INTEGER, status TEXT, "
                    "content TEXT, src_origin TEXT)")
        if confirmations:
            con.execute("CREATE TABLE fact_confirmations (fact_id INTEGER, confirmed_at TEXT, session_id TEXT, "
                        "user_id TEXT, via TEXT)")
        con.executemany("INSERT INTO fact_versions VALUES (?, ?, ?, ?, ?)", rows)
        con.commit()
        con.close()

    def said_again(self, origin, current_text=USED):
        self.add_fact(USED, trust=0.5, days_old=10)
        for d in (1, 3, 5):
            self.add_message(f"Марина снова ходила на утренние тренировки по вторникам, день {d}", days_ago=d)
        self.versions([(3, 1, "changed", "Марина любит вечерние тренировки", origin),
                       (7, 1, "current", current_text, origin)])


class ALateYesConfirmsTheTextItAsked(_Versions):
    def test_the_question_carries_its_version_and_the_yes_passes_it(self):
        self.said_again("inferred")
        item = self.run_dream()["confirm_ask"][0]
        self.assertEqual(item["version_id"], 7)
        self.assertEqual(item["call_on_yes"], {"tool": "fact_feedback", "action": "confirmed", "fact_id": 1,
                                               "expect": {"1": 7}})

    def test_a_confirmation_the_agent_makes_itself_passes_it_too(self):
        self.said_again("said")
        item = self.run_dream()["confirm"][0]
        self.assertEqual(item["call"]["expect"], {"1": 7})

    def test_a_version_that_holds_another_text_is_not_published(self):
        """The text and the version are read apart: when they disagree (a write between the two reads, or a row
        another program changed), no version goes out with the text — the call goes as before."""
        self.said_again("inferred", current_text="Марина бросила тренировки")
        item = self.run_dream()["confirm_ask"][0]
        self.assertNotIn("version_id", item)
        self.assertEqual(item["call_on_yes"], {"tool": "fact_feedback", "action": "confirmed", "fact_id": 1})

    def test_an_older_store_without_texts_in_its_versions_gets_no_expect(self):
        self.add_fact(USED, trust=0.5, days_old=10)
        for d in (1, 3, 5):
            self.add_message(f"Марина снова ходила на утренние тренировки по вторникам, день {d}", days_ago=d)
        self.history({1: "inferred"})  # 0.15.0-style tables of the older fixture: no content column
        item = self.run_dream()["confirm_ask"][0]
        self.assertEqual(item["call_on_yes"], {"tool": "fact_feedback", "action": "confirmed", "fact_id": 1})


class TheSameNightCallsCarryItToo(unittest.TestCase):
    def test_trust_feedback(self):
        fact = {"fact_id": 4, "content": "Виктор любит зелёный чай", "trust_score": 0.9, "version_id": 11}
        key = dream._fact_fingerprint(fact["content"])
        item = dream.trust_feedback_items([fact], {key: {"fingerprint": key, "wrong": True}}, "holographic", floor=0.3)[0]
        self.assertEqual(item["call"], {"tool": "fact_feedback", "action": "unhelpful", "fact_id": 4,
                                        "expect": {"4": 11}})

    def test_trust_feedback_without_a_version(self):
        fact = {"fact_id": 4, "content": "Виктор любит зелёный чай", "trust_score": 0.9}
        key = dream._fact_fingerprint(fact["content"])
        item = dream.trust_feedback_items([fact], {key: {"fingerprint": key, "wrong": True}}, "holographic", floor=0.3)[0]
        self.assertNotIn("expect", item["call"])

    def test_keywords(self):
        saved = dream.SETTINGS.CONFIG
        dream.configure(dict(saved, keywords={"enabled": True}))
        try:
            fact = {"fact_id": 4, "content": "Виктор любит зелёный чай", "meta": {"rc": 2}, "version_id": 11}
            item = dream.keywords_needed_items([fact], "holographic")[0]
        finally:
            dream.configure(saved)
        self.assertEqual(item["call"]["expect"], {"4": 11})


class StepSevenSaysIt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        cls.step7 = _flat(text.split("\n7. ", 1)[1].split("\n7a. ", 1)[0])
        cls.s7a = _flat(text.split("\n7a. ", 1)[1].split("\n7b. ", 1)[0])
        cls.s7b = _flat(text.split("\n7b. ", 1)[1].split("\n7c. ", 1)[0])
        cls.s7d = _flat(text.split("\n7d. ", 1)[1].split("\n7e. ", 1)[0])

    def test_every_call_spelled_out_carries_expect(self):
        for call in ('`fact_store end {fact_id, expect: {"<fact_id>": <version_id>}}`',
                     '`fact_store change {fact_id, content, expect: {"<fact_id>": <version_id>}}`',
                     '`fact_store correct {fact_id, content, expect: {"<fact_id>": <version_id>}}`',
                     '`fact_store forget {fact_id, expect: {"<fact_id>": <version_id>}}`'):
            self.assertIn(call, self.step7)

    def test_a_forget_that_went_through_is_not_asked_again(self):
        self.assertIn("names the fact with `null`", self.step7)
        self.assertIn("the forget went through", self.step7)

    def test_a_version_without_an_id(self):
        self.assertIn("no `version_id`", self.step7)

    def test_the_feedback_sections_pass_the_items_expect(self):
        for section in (self.s7a, self.s7b, self.s7d):
            self.assertIn("`expect`", section)
            self.assertIn("`changed_since`", section)


class AByteOrderMark(ExtraFixture):
    def test_the_first_fact_of_a_jsonl_with_a_bom_is_read(self):
        path = self.home / "bom.jsonl"
        rows = [{"id": "a", "content": "Фикус поливают по субботам"}, {"id": "b", "content": "Гортензия любит тень"}]
        path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8-sig")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = dream._read_generic_facts(str(path), "jsonl", dict(dream.DEFAULT_FACT_COLUMNS), None)
        self.assertEqual(sorted(f["content"] for f in got), sorted(r["content"] for r in rows))
        self.assertNotIn("not JSON", err.getvalue())


class AnUnreadableTimeIsNotQuoted(ExtraFixture):
    def test_the_value_stays_out_of_the_log(self):
        path = self._jsonl("odd.jsonl", [{"id": "a", "content": "Фикус поливают по субботам",
                                          "created_at": "Марина хранит ключ под ковриком"}])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dream._read_generic_facts(str(path), "jsonl", dict(dream.DEFAULT_FACT_COLUMNS), None)
        self.assertIn("cannot be read", err.getvalue())
        self.assertNotIn("коврик", err.getvalue())


class TheInstallerNamesTheRealReason(ExtraFixture):
    def test_an_entry_without_a_path_before_a_valid_one_with_its_label(self):
        from test_install import install  # noqa: E402

        class Recorder(install.Report):
            def __init__(self):
                super().__init__()
                self.bad_lines = []

            def ok(self, msg):
                pass

            def warn(self, msg):
                pass

            def bad(self, msg):
                self.bad_lines.append(msg)

        self._jsonl("cards.jsonl", [{"id": "x", "content": "Кактус на окне любит редкий полив"}])
        self.use(extra_fact_sources=[{"label": "a", "fact_source": "jsonl"},
                                     {"label": "a", "fact_source": "jsonl", "fact_store_path": "cards.jsonl"}])
        report = Recorder()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            install.check_extra_fact_sources(dream, report)
        self.assertEqual(len(report.bad_lines), 1, report.bad_lines)
        self.assertIn("entry 1", report.bad_lines[0])
        self.assertIn("fact_store_path is missing", report.bad_lines[0])


if __name__ == "__main__":
    unittest.main()
