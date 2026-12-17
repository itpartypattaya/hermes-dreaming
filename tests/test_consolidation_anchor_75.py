"""Issue #75: the consolidation instructions named a source of entry text the night never has.

Tidying a full memory file takes the exact text of its entries. The instructions sent the agent to the
`current_entries` of a tool answer, which a successful `memory` call does not carry and a failed batch leaves out
on purpose. The entries are in front of the agent all along: the core puts MEMORY.md and USER.md, whole, in the
system prompt of a cron session too (checked on v1.0.2 and by the reporter on v1.0.3).
"""
import hashlib
import json
import re
import unittest
from pathlib import Path

from test_install import install_cron

ROOT = Path(install_cron.__file__).resolve().parents[1]
# The sha256 of 3.14.3's DREAM_PROMPT, the stock prompt every install had before this change.
PREVIOUS_DIGEST = "f8a697d8669ddf54f29340d5173700d271c76dd42d00e16e25742a2a294b24ef"


def _between(text, start, end):
    text = " ".join(text.split())
    return text[text.index(start):text.index(end, text.index(start))]


class ConsolidationAnchorTests(unittest.TestCase):
    def _points_at_the_prompt(self, instruction):
        self.assertIn("memory block of your system prompt", instruction)
        self.assertNotIn("current_entries", instruction)

    def test_the_overflow_instruction_names_text_the_agent_can_see(self):
        self._points_at_the_prompt(_between(install_cron.DREAM_PROMPT, "If an entry does not fit the char limit",
                                            "never delete unique information"))

    def test_the_pressure_instruction_names_text_the_agent_can_see(self):
        self._points_at_the_prompt(_between(install_cron.DREAM_PROMPT, "MEMORY NEAR ITS CEILING", "REPORTING FAILURES"))

    def test_the_skill_step_names_text_the_agent_can_see(self):
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        step = re.search(r"^8\. \*\*Memory pressure\.\*\*.*?(?=^9\. )", skill, re.M | re.S).group(0)
        self._points_at_the_prompt(" ".join(step.split()))

    def test_the_block_is_a_snapshot_and_both_texts_say_so(self):
        # The core freezes the block when the session starts: an entry the night has already rewritten still reads
        # there in its old words, and a patch anchored on those finds nothing.
        pressure = _between(install_cron.DREAM_PROMPT, "MEMORY NEAR ITS CEILING", "REPORTING FAILURES")
        self.assertIn("as the run began", pressure)
        skill = " ".join((ROOT / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("as the run began", _between(skill, "8. **Memory pressure.**", "9. **Extraction run**"))

    def test_the_full_entry_rule_lets_the_consolidation_through(self):
        # On a night that only has a file near its limit there is no candidate, so no `full_entry`: read alone, the rule
        # forbids every change the consolidation asks for. The file is at 85% or more then, not yet full.
        rule = _between(install_cron.DREAM_PROMPT, "Change an existing entry ONLY", "old_text is the exact text")
        self.assertIn("making room in a file near its limit", rule)
        skill = " ".join((ROOT / "SKILL.md").read_text(encoding="utf-8").split())
        self.assertIn("making room in a file near its limit", _between(skill, "Change an entry only when", "If a single change"))

    def test_the_retry_after_a_failed_single_change_still_reads_the_error(self):
        # There `current_entries` is right: the error of a single change does carry it.
        self.assertIn("the tool response carries current_entries", " ".join(install_cron.DREAM_PROMPT.split()))

    def test_an_install_on_the_previous_stock_prompt_gets_the_new_one(self):
        history = json.loads(Path(install_cron.__file__).with_name("cron-prompt-history.json")
                             .read_text(encoding="utf-8"))
        self.assertIn(PREVIOUS_DIGEST, history["DREAM_PROMPT"])
        self.assertNotEqual(hashlib.sha256(install_cron.DREAM_PROMPT.encode("utf-8")).hexdigest(), PREVIOUS_DIGEST)


if __name__ == "__main__":
    unittest.main()
