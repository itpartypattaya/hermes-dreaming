"""SKILL step 7e with holographic 0.34.0: a merge that would drop a detail only the copy says is refused by the
provider, and "merge, I know" (accept_loss) lets it through.

Requirements, in the owner's words (02.12.2026, "сливай, я знаю и отчёт после сновидения"):
- the night report keeps asking only; for a pair whose second text has words the first lacks it also says that
  "D-17: merge, I know" merges them even so, the extra words then living only in the copy's history;
- a plain "yes" that the provider refuses because the copy carries a detail (its answer names `accept_loss`) is
  not "the texts changed": the proposal is not marked stale; the human is told in one line what would be lost and
  that "merge, I know" merges anyway;
- "merge, I know" (or "merge anyway") naming the number is the same call with `accept_loss: true` and the same
  `expect`; after it one line tells the human what `dropped` holds — the report after the dream;
- the extraction run (step 9) never passes `accept_loss`: only a human's words do."""

from __future__ import annotations

import unittest

from test_dream import ROOT


def _flat(part: str) -> str:
    return " ".join(part.split())


class AcceptLossSkillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        cls.step7e = _flat(text.split("\n7e. ", 1)[1].split("\n8. ", 1)[0])
        cls.step9 = _flat(text.split("\n9. ", 1)[1].split("\n10. ", 1)[0])
        cls.prerequisites = _flat(text.split("## Prerequisites", 1)[1].split("\n## ", 1)[0])

    def test_the_night_line_offers_merge_i_know_for_extra_words(self):
        self.assertIn("«D-17: merge, I know» merges them even so", self.step7e)

    def test_a_refusal_for_a_detail_is_not_stale(self):
        self.assertIn("names `accept_loss`", self.step7e)
        self.assertIn("do not run `--stale`", self.step7e)
        self.assertIn("what the copy would lose", self.step7e)

    def test_merge_i_know_is_the_same_call_with_accept_loss(self):
        self.assertIn("the same call with `accept_loss: true` and the same `expect`", self.step7e)
        self.assertIn("one line naming what `dropped` holds", self.step7e)

    def test_only_a_humans_words_let_a_detail_go(self):
        self.assertIn("Never pass `accept_loss` in this run", self.step9)
        self.assertIn("never on your own judgment", self.step7e)

    def test_the_prerequisite_is_named(self):
        self.assertIn("holographic ≥ 0.34.0 refuses a merge that would drop a detail", self.prerequisites)


if __name__ == "__main__":
    unittest.main()
