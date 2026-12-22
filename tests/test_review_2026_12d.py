"""The review of the fixes of 2026-12-22 (Codex): what they left open.

Requirements:
- the question about an outdated entry names the file and the entry that say it, also when two entries begin alike or
  both files hold the same one, and also when the entry is very short;
- "Neri owes Luma" closed says nothing about "Luma owes Neri", and a no to one is no vote against the other;
- what the person asked to forget while the night runs does not go to the cloud judge inside a message about another fact;
- a text an older provider wrote over a fact is not "said by the person" because the text before it was;
- a correction of a fact's date alone does not make an old event a coming one.

All names and texts are made up.
"""

import json
import unittest
from unittest import mock

import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
from test_dream import dream  # noqa: E402
from test_review_2026_12b import _Store, _at  # noqa: E402

PAID = "Yesterday Neri paid Luma five silver coins for renting the boat"
SWAPPED = "Yesterday Luma paid Neri five silver coins for renting the boat"
KEYS = "Luma keeps the blue keys under the rug"


class TheQuestionNamesTheEntry(_Store):
    def questions(self, memory=(), user=(), **kw):
        self.mem_md.write_text("\n§\n".join(memory), encoding="utf-8")
        (self.home / "memories" / "USER.md").write_text("\n§\n".join(user), encoding="utf-8")
        found = [i for i in self.run_dream(**kw)["md_decays"] if i.get("outdated")]
        return sorted((i["target"], i["outdated"]["says"]) for i in found)

    def ended(self, text):
        self.close(self.fact(text), "ended")

    def test_two_entries_with_one_beginning(self):
        self.ended("Luma likes pears with honey.")
        head = "Notes about the household and its garden " * 6
        self.assertEqual(self.questions([head + "\nLuma likes apples with honey."],
                                        [head + "\nLuma likes pears with honey."]),
                         [("user", "Luma likes pears with honey.")])

    def test_the_same_entry_in_both_files(self):
        self.ended("Luma likes pears with honey.")
        same = ["Luma likes pears with honey."]
        asked = str(self.home / "asked.json")
        self.assertEqual([t for t, _ in self.questions(same, same, asked_state=asked)], ["memory", "user"])
        self.assertEqual(self.questions(same, same, asked_state=asked), [], "each rests after its question")

    def test_a_very_short_entry(self):
        self.ended("Luma runs")
        self.assertEqual(self.questions(["Luma runs"]), [("memory", "Luma runs")])

    def test_who_does_it_to_whom(self):
        self.ended("Neri owes Luma")
        self.ended(PAID)
        self.assertEqual(self.questions(["Luma owes Neri", SWAPPED]), [])
        self.assertEqual(len(self.questions(["Neri owes Luma", PAID])), 2)


class ANoIsAboutItsOwnStatement(unittest.TestCase):
    NO = {"k": {"content": PAID, "wrong": True, "at": "2026-05-01T00:00:00+00:00"}}

    def votes(self, text):
        return dream.trust_feedback_items([{"fact_id": 9, "content": text, "trust_score": 0.8}], self.NO,
                                          "holographic", floor=0.3)

    def test_the_roles_swapped_are_another_statement(self):
        self.assertIsNone(dream.rejection_of(SWAPPED, self.NO))
        self.assertEqual(self.votes(SWAPPED), [])

    def test_a_rewording_still_counts(self):
        reworded = "Neri paid Luma five silver coins yesterday for renting the boat"
        self.assertEqual(len(self.votes(PAID)), 1)
        self.assertEqual(len(self.votes(reworded)), 1)


class ForgottenWhileTheNightRuns(_Store):
    def hashes(self, facts=()):
        return dream._forgotten_hashes(facts)

    def test_before_the_sweep_has_seen_it(self):
        fid = self.fact(KEYS)
        facts = dream.load_facts()
        self.sql("DELETE FROM facts WHERE fact_id = ?", (fid,))
        self.sql("DELETE FROM fact_versions WHERE fact_id = ?", (fid,))
        self.sql("CREATE TABLE IF NOT EXISTS forgotten (fact_id INTEGER PRIMARY KEY, forgotten_at TEXT, digests TEXT)")
        self.sql("INSERT INTO forgotten VALUES (?, ?, '[]')", (fid, _at(1)))
        self.assertTrue(dream._carries_forgotten("Neri took the boat. " + KEYS + ".", self.hashes(facts)))
        self.assertFalse(dream._carries_forgotten("Neri took the boat.", self.hashes(facts)))
        self.fact(KEYS, days=0)  # remembered again: it may be spoken of
        self.assertFalse(dream._carries_forgotten(KEYS, self.hashes(facts)))


class ATwinThatWasThereAllAlong(_Store):
    """The store keeps "Bram is allergic to nuts" and "bram is allergic to  Nuts" as two facts. "Forget it" about one is
    no "do remember it" about the other: what was forgotten does not go on to memory by the twin."""

    def test_is_not_remembered_again(self):
        text = "Bram is allergic to peanuts and cashews"
        fid = self.fact(text, days=30)
        twin = self.fact("bram is allergic to  Peanuts and cashews", days=20)
        dream.forget_sweep()
        self.sql("DELETE FROM facts WHERE fact_id = ?", (fid,))
        self.sql("DELETE FROM fact_versions WHERE fact_id = ?", (fid,))
        self.sql("INSERT INTO forgotten VALUES (?, ?, '[]')", (fid, _at(1)))
        result = {"promotions": [{"fact_id": twin, "content": "bram is allergic to  Peanuts and cashews"}]}
        dream.scrub_result(result)
        self.assertEqual(result["promotions"], [])


class ALogWithJsonInsideJson(unittest.TestCase):
    def test_is_not_read_to_its_end_from_every_quote(self):
        inner = json.dumps([{"fact_id": n, "content": f"Fact number {n}"} for n in range(1500)])
        log = 'a stray " before\n' + json.dumps({"payload": inner, "said": "Luma likes pears"})
        found = dream._JSON_STRING_RE.findall(log)
        self.assertIn("Luma likes pears", found)
        self.assertLess(sum(map(len, found)), 4 * len(log))


class AnotherStoreThanTheProviders(_Store):
    def test_an_outdated_entry_names_no_fact_of_it(self):
        self.close(self.fact("Luma likes pears with honey."), "ended")
        self.mem_md.write_text("Luma likes pears with honey.", encoding="utf-8")
        with mock.patch.object(dream, "reads_foreign_store", lambda home=None: True):
            item, = [i for i in self.run_dream()["md_decays"] if i.get("outdated")]
        self.assertNotIn("fact_id", item)


class WhoseWordsAndSince(_Store):
    def loaded(self, fid):
        return next(f for f in dream.load_facts() if f["fact_id"] == fid)

    def test_a_text_written_over_by_an_older_provider(self):
        fid = self.fact("Luma likes pears", origin="said")
        self.assertEqual(self.loaded(fid).get("origin"), "said")
        self.sql("UPDATE facts SET content = ? WHERE fact_id = ?", (KEYS, fid))
        self.assertNotIn("origin", self.loaded(fid))
        guess = self.fact("Luma likes plums", origin="inferred")
        self.sql("UPDATE facts SET content = 'Luma likes figs' WHERE fact_id = ?", (guess,))
        self.assertEqual(self.loaded(guess).get("origin"), "inferred", "still a question to the person")

    def corrected(self, text, now):
        """The provider's correct: the version before is closed, the new one supersedes it."""
        if "supersedes" not in {r[1] for r in self.sql("PRAGMA table_info(fact_versions)")}:
            self.sql("ALTER TABLE fact_versions ADD COLUMN supersedes INTEGER")
        fid = self.fact("The first text of this fact", days=700)
        self.close(fid, "changed", text, days=400)
        for days, content in ((40, now),):
            before = self.sql("SELECT version_id FROM fact_versions WHERE fact_id = ? AND status = 'current'", (fid,))
            self.close(fid, "corrected", content, days=days)
            self.sql("UPDATE fact_versions SET supersedes = ? WHERE fact_id = ? AND status = 'current'",
                     (before[0][0], fid))
        return fid

    def stored(self, fid, content):
        """When the store first had *content* as the fact's text (read back: the clock goes on between two calls)."""
        (at,), = self.sql("SELECT MIN(recorded_at) FROM fact_versions WHERE fact_id = ? AND content = ?", (fid, content))
        return dream._parse_ts(at)

    def test_a_new_date_is_not_a_new_statement(self):
        text = "The math test is on December 28"
        fid = self.corrected(text, text)
        self.assertEqual(dream._stated_at(self.loaded(fid)), self.stored(fid, text))

    def test_a_new_date_of_the_first_text(self):
        text = "The math test is on December 28"
        self.sql("ALTER TABLE fact_versions ADD COLUMN supersedes INTEGER")
        fid = self.fact(text, days=400)
        self.close(fid, "corrected", text, days=40)
        self.sql("UPDATE fact_versions SET supersedes = 1 WHERE version_id = 2")
        (created,), = self.sql("SELECT created_at FROM facts WHERE fact_id = ?", (fid,))
        self.assertEqual(dream._stated_at(self.loaded(fid)), dream._parse_ts(created))
        self.assertLess(self.stored(fid, text), dream._parse_ts(_at(300)))

    def test_a_new_text_is(self):
        fid = self.corrected("The math test is on December 28", "The math test is on December 29")
        self.assertEqual(dream._stated_at(self.loaded(fid)), self.stored(fid, "The math test is on December 29"))
        self.assertGreater(dream._stated_at(self.loaded(fid)), dream._parse_ts(_at(50)))


if __name__ == "__main__":
    unittest.main()
