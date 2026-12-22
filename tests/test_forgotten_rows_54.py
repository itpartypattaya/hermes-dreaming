"""Issue #54: a fact with a tombstone whose row is still in the store, and a fact forgotten while the pass ran.

Requirements, each with its tests:
- a fact the store holds a tombstone for is forgotten for the dream even when its row is still in `facts` (the
  provider's forget deletes the row; another writer, an import or a restore can bring it back): no section asks about
  it or gives it a place, and no proposal number is spent on it, night after night;
- after a fact is forgotten while the pass ran, the counts the wake gate reads say what the payload still carries —
  in the pass's result (`scrub_result`) and in the cached payload the forget sweep cleans (`cache/dream.json`);
- a "merge?" pair one of whose texts the scrub had to remove goes whole: half a pair is no question.

Run:  python -m unittest discover -s tests   (from the skill directory)
"""
import json
import unittest

from test_duplicate_night_340 import BRIDGE, NightBase, dream


class ForgottenRowTests(NightBase):
    def tombstone(self, fid):
        """A tombstone for *fid* while its row and current version stay — the state the reporter's store held."""
        self.sql("insert into forgotten values (?, '2026-10-26', '[]')", (fid,))

    def full_pass(self, days=0):
        """One night as `main()` runs it: the forget sweep, the pass, the scrub of its result, the sweep again."""
        dream.forget_sweep()
        result = self.night(days=days)
        dream.scrub_result(result)
        dream.forget_sweep()
        return result

    def test_a_tombstoned_row_is_not_asked_about_night_after_night(self):
        gone = self.fact(BRIDGE[0])
        self.fact(BRIDGE[1])
        self.tombstone(gone)
        for days in (0, 1, 2):
            result = self.full_pass(days)
            self.assertNotIn("duplicate_pairs", result)
            self.assertEqual(result["stats"]["duplicate_pairs_found"], 0)
            self.assertEqual(result["stats"]["duplicate_pairs_published"], 0)
        self.assertEqual(dream.load_proposals(str(self.proposals))["next_proposal"], 1, "no number was spent")

    def test_a_tombstoned_row_takes_no_place_in_any_section(self):
        gone = self.fact("Лена занимается балетом по вторникам и четвергам в студии у дома.")
        kept = self.fact("Ольга работает рекрутером в кадровом агентстве.")
        self.tombstone(gone)
        self.assertEqual({f["fact_id"] for f in dream.load_facts()}, {kept})
        result = self.night()
        self.assertEqual([s["fact_id"] for s in result["new_facts"]], [kept])
        self.assertEqual(result["stats"]["new_facts_reviewed"], 1)
        self.assertEqual(result["stats"]["facts"], 1)

    def test_a_fact_forgotten_while_the_pass_ran_leaves_counts_that_match_the_result(self):
        copy = self.fact(BRIDGE[0])
        self.fact(BRIDGE[1])
        result = self.night()
        self.assertEqual(result["stats"]["duplicate_pairs_published"], 1)
        self.assertEqual(result["stats"]["new_facts_reviewed"], 2)
        self.forget(copy)
        dream.scrub_result(result)
        self.assertEqual(result.get("duplicate_pairs", []), [])
        self.assertEqual(result["stats"]["duplicate_pairs_published"], 0)
        self.assertEqual(result["stats"]["new_facts_reviewed"], len(result["new_facts"]))
        self.assertEqual(result["stats"]["new_facts_reviewed"], 1)

    def test_a_fact_forgotten_after_the_night_leaves_counts_that_match_the_cached_payload(self):
        copy = self.fact(BRIDGE[0])
        self.fact(BRIDGE[1])
        result = self.night()
        cached = self.home / "cache" / "dream.json"
        cached.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        self.forget(copy)
        dream.forget_sweep()
        payload = json.loads(cached.read_text(encoding="utf-8"))
        self.assertEqual(payload.get("duplicate_pairs", []), [])
        self.assertEqual(payload["stats"]["duplicate_pairs_published"], 0)
        self.assertEqual(payload["stats"]["new_facts_reviewed"], len(payload["new_facts"]))

    def test_a_pair_with_a_forgotten_text_that_is_nobodys_goes_whole(self):
        """The text said again is its new fact's while that fact holds it (review of 2026-12-22: until then this test
        wanted the pair gone, and the fact with it); ended before the scrub, it is only the forgotten one's."""
        # Forgotten after the pass paired the facts, before `scrub_result`: a text already forgotten before the pass is
        # left out of `duplicate_pairs` up front (or it would spend a number every night), so only a forget while the
        # pass ran reaches `_scrub_copies`.
        old = self.fact(BRIDGE[0])
        dream.forget_sweep()  # the diary index learns the text under `old`
        self.change(old, "Лена ходит в бассейн по субботам утром.")
        again = self.fact(BRIDGE[0])  # said again: a new id, no tombstone of its own
        self.fact(BRIDGE[1])
        result = self.night(answer=None)
        self.assertTrue(any(again in (p["keep"]["fact_id"], p["copy"]["fact_id"])
                            for p in result.get("duplicate_pairs", [])),
                        "the precondition: tonight pairs the text said again")
        self.forget(old)
        kept = json.loads(json.dumps(result))
        dream.scrub_result(kept)
        self.assertEqual(kept["duplicate_pairs"], result["duplicate_pairs"], "a live fact, asked about whole")
        self.sql("delete from facts where fact_id = ?", (again,))
        dream.scrub_result(result)
        self.assertEqual(result.get("duplicate_pairs", []), [], "no question with one text removed")
        self.assertEqual(result["stats"]["duplicate_pairs_published"], 0)


if __name__ == "__main__":
    unittest.main()
