"""Code review after 3.9.4 (covering 3.9.1..3.9.4):

1. `_scrub_copies` judged the `keep` and `copy` sides of `duplicate_pairs` by their 85-character preview hashes
   (`_carries_forgotten`) instead of their full fingerprint (`_is_forgotten_item`), so two live facts sharing their
   first 85 characters with an earlier forgotten fact lost their "merge?" question every night.
2. A previously forgotten text stored again under a new `fact_id` (no tombstone on the new row) was paired and numbered
   by `duplicate_pairs_night` before `scrub_result` dropped it; `_sweep_proposals` then deleted the proposal and the
   next night reopened the cooldown (`_revert_unacked` or `_reopen_unnamed_proposals`), burning a new `D-N` number
   every night and starving `duplicates.per_night = 1`.
3. `chat_stores_overview` counted `facts` without excluding rows that carry a tombstone in `forgotten` (#54).
4. `install_cron.py` (`DREAM_PROMPT`, `EXTRACT_PROMPT`) and the two example cron job files missed the 3.9.1
   `accept_loss` rules of `SKILL.md` (offering «D-17: merge, I know» for `extra_words`, and never passing
   `accept_loss` in the extraction run even when the provider's `DetailsLost` error mentions it); plus the real
   `DetailsLost` / `accept_loss` / `dropped` contract against `holographic >= 0.34.0`.
5. `.github/workflows/tests.yml`: when `scan_plugin` returns a non-`safe` verdict without `high`/`critical` findings,
   the CI step still prints the findings that caused it instead of failing silently.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from test_chat_stores import ChatStoreBase, KEY_A
from test_dream import ROOT
from test_duplicate_night_340 import BRIDGE, COFFEE, NightBase, dream
from test_duplicate_review_340 import ProviderMergeTests
from test_install import install_cron

# Stock prompt digests shipped in 3.9.0..3.9.4: an upgrade must recognise both as stale-stock.
DREAM_PROMPT_390_SHA256 = "91082836c58d96314e9f1c6079c01987c675fb9bc8bff47f6bbfbd2a80f56d86"
EXTRACT_PROMPT_390_SHA256 = "1d01d86a1b62a172e31840b39a77f2cb8224a48e1787c348fead701aed3b48ac"

SHARED_85_PREFIX = (
    "Виктор всегда просит присылать еженедельные сводные отчёты по рекламным кампаниям клиентов "
)


class DuplicateScrubAndEligibilityTests(NightBase):
    def real_night(self, days=0, answer=None):
        """One night as `main()` runs it, with the agent's answer written ONLY for what survived `scrub_result`."""
        dream.forget_sweep()
        result = self.night(days=days, answer=None)
        dream.scrub_result(result)
        if answer is not None:
            text = answer
            if answer == "names":
                text = "\n".join(
                    f"{p['proposal']}: «{p['keep']['content']}» и «{p['copy']['content']}» — склеить?"
                    for p in result.get("duplicate_pairs", [])
                ) or "Сохранил новый факт в память."
            self.answer(result, text, self.clock + dream.timedelta(days=days))
        dream.forget_sweep()
        return result

    def test_a_live_pair_sharing_its_first_85_characters_with_a_forgotten_fact_stays(self):
        self.assertGreaterEqual(len(SHARED_85_PREFIX), 85)
        gone = self.fact(SHARED_85_PREFIX + "в личный Telegram по пятницам.")
        dream.forget_sweep()
        self.forget(gone)
        dream.forget_sweep()

        first = self.fact(SHARED_85_PREFIX + "на рабочую электронную почту по понедельникам.")
        second = self.fact(SHARED_85_PREFIX + "на рабочую почту по понедельникам.")
        result = self.real_night(days=0, answer="names")

        self.assertEqual(result["stats"]["duplicate_pairs_published"], 1)
        (pair,) = result["duplicate_pairs"]
        self.assertEqual({pair["keep"]["fact_id"], pair["copy"]["fact_id"]}, {first, second})
        self.assertEqual(pair["proposal"], "D-1")

    def forgotten_before_2_4(self, text):
        """*text* forgotten and swept by a version that kept no fingerprint of it, then stored again: the sweep cannot
        tell it is the same whole text, so the scrub still takes it out. (Where it can, the text is the new fact's and
        its pair is asked about: test_review_2026_12b; until the review of 2026-12-22 these tests wanted it gone.)"""
        old = self.fact(text)
        dream.forget_sweep()
        self.forget(old)
        dream.forget_sweep()
        path = Path(dream._state_default("DREAM_FORGET_STATE", "forget_sweep"))
        state = json.loads(path.read_text(encoding="utf-8"))
        state["swept"][str(old)].pop("fingerprints")
        path.write_text(json.dumps(state), encoding="utf-8")
        return self.fact(text)  # said again under a new id, no tombstone on this row

    def test_a_forgotten_text_the_scrub_removes_spends_no_number_in_quiet_or_awake_nights(self):
        for answer in (None, "Сохранил новый факт в память."):
            with self.subTest(answer=answer):
                self.tearDown()
                self.setUp()
                self.forgotten_before_2_4(BRIDGE[0])
                self.fact(BRIDGE[1])

                for days in (0, 1, 2):
                    result = self.real_night(days=days, answer=answer)
                    self.assertEqual(result.get("duplicate_pairs", []), [])
                    self.assertEqual(result["stats"]["duplicate_pairs_published"], 0)
                self.assertEqual(dream.load_proposals(str(self.proposals))["next_proposal"], 1,
                                 "no proposal number was spent on a pair the dream will not ask")

    def test_a_forgotten_text_the_scrub_removes_does_not_starve_another_live_pair(self):
        # COFFEE[0]/COFFEE[1] share every word (containment 1.0), so they rank ahead of BRIDGE (< 1.0) for the single
        # `duplicates.per_night = 1` slot.
        self.forgotten_before_2_4(COFFEE[0])
        self.fact(COFFEE[1])
        bridge_a = self.fact(BRIDGE[0])
        bridge_b = self.fact(BRIDGE[1])

        result = self.real_night(days=0, answer="names")
        self.assertEqual(result["stats"]["duplicate_pairs_published"], 1)
        (pair,) = result["duplicate_pairs"]
        self.assertEqual({pair["keep"]["fact_id"], pair["copy"]["fact_id"]}, {bridge_a, bridge_b})
        self.assertEqual(pair["proposal"], "D-1")


class ChatStoresOverviewTombstoneTests(ChatStoreBase):
    def test_chat_stores_overview_leaves_out_rows_with_a_tombstone(self):
        self.chat_db(KEY_A, ["Первый факт с надгробием", "Второй живой факт"], forgotten=(1,))
        self.assertEqual(len(dream.load_chat_facts()), 1)
        overview = dream.chat_stores_overview(14)
        self.assertEqual([(r["store"], r["facts"], r["new"]) for r in overview["stores"]], [(KEY_A, 1, 1)])


class AcceptLossCronPromptTests(unittest.TestCase):
    def test_night_and_extract_prompts_carry_the_accept_loss_contract(self):
        night = " ".join(install_cron.DREAM_PROMPT.split())
        extract = " ".join(install_cron.EXTRACT_PROMPT.split())
        self.assertIn("«D-17: merge, I know» merges them even so", night)
        self.assertIn("accept_loss", extract)
        self.assertIn("Never pass accept_loss in this run", extract)

        night_ex = json.loads((ROOT / "examples" / "cron-job.example.json").read_text(encoding="utf-8"))
        extract_ex = json.loads((ROOT / "examples" / "cron-job-extract.example.json").read_text(encoding="utf-8"))
        self.assertEqual(install_cron.DREAM_PROMPT.strip(), night_ex["prompt"].strip())
        self.assertEqual(install_cron.EXTRACT_PROMPT.strip(), extract_ex["prompt"].strip())

        history = json.loads(
            Path(install_cron.__file__).with_name("cron-prompt-history.json").read_text(encoding="utf-8")
        )
        self.assertIn(DREAM_PROMPT_390_SHA256, history["DREAM_PROMPT"])
        self.assertIn(EXTRACT_PROMPT_390_SHA256, history["EXTRACT_PROMPT"])
        self.assertNotEqual(hashlib.sha256(install_cron.DREAM_PROMPT.encode("utf-8")).hexdigest(),
                            DREAM_PROMPT_390_SHA256)
        self.assertNotEqual(hashlib.sha256(install_cron.EXTRACT_PROMPT.encode("utf-8")).hexdigest(),
                            EXTRACT_PROMPT_390_SHA256)


class InstallScanWorkflowStepTests(unittest.TestCase):
    def test_validate_scan_step_reports_findings_even_without_high_or_critical(self):
        workflow = (ROOT.parent.parent / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        step = workflow.split("- name: install scan verdict is safe", 1)[1].split("\n  core-contract:", 1)[0]
        # Extract the embedded heredoc script and run it against a synthetic medium-only `caution` result.
        script = step.split("<<'EOF'\n", 1)[1].split("\n          EOF", 1)[0]
        lines = [line[10:] if line.startswith("          ") else line for line in script.splitlines()]
        code = "\n".join(lines)

        import io
        import types
        from contextlib import redirect_stdout
        from unittest import mock

        finding = types.SimpleNamespace(
            file="skills/dreaming/SKILL.md", line=10, severity="medium",
            pattern_id="med_rule", description="medium finding contributing to caution"
        )
        fake_scan = types.ModuleType("hermes_cli.plugins_install_scan")
        fake_scan.scan_plugin = lambda path, source="community": types.SimpleNamespace(
            verdict="caution", findings=[finding]
        )
        fake_pkg = types.ModuleType("hermes_cli")
        fake_pkg.plugins_install_scan = fake_scan

        buf = io.StringIO()
        with mock.patch.dict("sys.modules", {"hermes_cli": fake_pkg, "hermes_cli.plugins_install_scan": fake_scan}), \
                mock.patch("sys.argv", ["scan", "plugin"]), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                exec(compile(code, "tests.yml:install-scan", "exec"), {})
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("med_rule", buf.getvalue(), "a non-safe verdict never fails without naming its findings")


class ProviderAcceptLossTests(ProviderMergeTests):
    """Step 7e and 3a against holographic >= 0.34.0's own `DetailsLost`, `accept_loss` and `dropped`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not hasattr(cls.history, "DetailsLost"):
            cls.tearDownClass()
            raise unittest.SkipTest("holographic < 0.34.0 (no DetailsLost merge guard)")

    def test_detail_loss_refusal_keeps_proposal_open_and_accept_loss_reports_dropped(self):
        copy = self.store.add_fact("Виктор складывает ночные резервные архивы семейных фотографий в /srv/backups.")
        keep = self.store.add_fact(
            "Виктор каждую неделю складывает ночные резервные архивы семейных фотографий и видео на домашний диск."
        )
        result = self.night()
        (shown,) = result["duplicate_pairs"]
        self.assertEqual((shown["keep"]["fact_id"], shown["copy"]["fact_id"]), (keep, copy))
        self.assertFalse(shown["copy"]["covered"])

        proposal = self.stored()["D-1"]
        with self.assertRaises(self.history.DetailsLost):
            self.merge_as_step_7e(proposal)
        self.assertEqual(self.sql("select count(*) from fact_merges")[0][0], 0)

        # Next night: the texts did not change, so the proposal stays `open` (not `stale`).
        self.night(days=1)
        self.assertEqual(self.stored()["D-1"]["status"], "open")

        expect = {str(proposal["keep"]["fact_id"]): proposal["keep"]["version_id"],
                  str(proposal["copy"]["fact_id"]): proposal["copy"]["version_id"]}
        done = self.store.merge_facts(keep, [copy], expect=expect, accept_loss=True)
        self.assertEqual(done["merged"], [copy])
        self.assertTrue(any("/srv/backups" in d for item in done.get("dropped", []) for d in item.get("details", [])),
                        done)
        self.night(days=2)
        self.assertEqual(self.stored()["D-1"]["status"], "done")


if __name__ == "__main__":
    unittest.main()
