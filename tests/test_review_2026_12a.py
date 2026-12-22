"""The full review of 2026-12-22 (Codex, Fable, Opus), the first part: answers and leaks.

Requirements:
- what the agent calls at night carries the version of the text it was shown: the gate passes the item's own call on,
  so a person's late "yes" never confirms a text they did not see (3.12.0 promised it, the gate dropped it);
- a rejection says "not in memory", not "false": only one marked `--wrong` lowers the fact's trust in the store;
- a message with a secret does not reach the extraction prompt, not even the part of the secret before the cut;
- a password said in a chat becomes no "theme" of the day;
- the file of asked questions holds no words of memory entries, those written by an older version included;
- a secret in the reason of a rejection is stored nowhere and shown to nobody, a reason stored before included;
- a message that repeats a forgotten fact is not sent to the cloud judge as evidence for another one, and does not
  stay in its journal;
- a cron log that holds a forgotten fact is removed however short the fact is.
"""

import contextlib
import io
import json
import sqlite3
import unittest
from pathlib import Path

import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
from test_dream import DreamFixture, dream, precheck, reject  # noqa: E402
from test_extract_precheck import ExtractPrecheckTests, extract  # noqa: E402
from test_feedback_expect_312 import _Versions  # noqa: E402
from test_forget_sweep import ForgetSweep, dream as sweeper  # noqa: E402
from test_golden_330 import PROMOTED  # noqa: E402
from test_install import install_cron  # noqa: E402
from test_judge_330 import JudgeHome  # noqa: E402

CARD = "4111 1111 1111 1111"
PASSWORD = "Lavenderstone7"


class TheGateKeepsTheCall(_Versions):
    """From the store to the prompt: what the agent gets is the gate's output, not dream.py's."""

    def night(self, origin):
        self.said_again(origin)
        result = self.run_dream()
        result["stats"]["promotions"] = 1  # awake for something else: these sections open no gate
        return precheck.compact_payload(result)

    def test_a_late_yes_names_the_version_it_was_asked_about(self):
        item = self.night("inferred")["confirm_ask"][0]
        self.assertEqual(item["call_on_yes"], {"tool": "fact_feedback", "action": "confirmed", "fact_id": 1,
                                               "expect": {"1": 7}})
        self.assertNotIn("call", item, "nothing to call before the person answers")

    def test_a_confirmation_of_the_same_night(self):
        self.assertEqual(self.night("said")["confirm"][0]["call"]["expect"], {"1": 7})

    def test_keywords(self):
        saved = dream.SETTINGS.KEYWORDS_ENABLED
        dream.SETTINGS.KEYWORDS_ENABLED = True
        try:
            self.assertEqual(self.night("said")["keywords_needed"][0]["call"]["expect"], {"1": 7})
        finally:
            dream.SETTINGS.KEYWORDS_ENABLED = saved


# The sha256 of 3.15.4's DREAM_PROMPT, the stock prompt every install had before this change.
PREVIOUS_DIGEST = "abd753eb77e988b2a89c46dc58420066e69f882c808eb48829156ee90943f025"


class ThePromptNamesTheExpect(unittest.TestCase):
    def test_each_rating_passes_it(self):
        prompt = " ".join(install_cron.DREAM_PROMPT.split())
        for start, end in (("trust_feedback: each item", "confirm: each item"),
                           ("confirm: each item", "confirm_ask: each item"),
                           ("confirm_ask: each item", "With stats.fact_history")):
            with self.subTest(start):
                self.assertIn("expect", prompt.split(start, 1)[1].split(end, 1)[0])

    def test_an_install_on_the_previous_stock_prompt_gets_the_new_one(self):
        history = json.loads(Path(install_cron.__file__).with_name("cron-prompt-history.json")
                             .read_text(encoding="utf-8"))
        self.assertIn(PREVIOUS_DIGEST, history["DREAM_PROMPT"])


class ARejectionIsNotAVerdict(DreamFixture):
    FACT = "Марина ходит на утренние тренировки по вторникам в зале у дома"

    def setUp(self):
        super().setUp()
        self.state = str(self.home / "cache" / "dream-rejected.json")
        self.add_fact(self.FACT, trust=0.6)

    def reject(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(reject.main([*args, "--state", self.state]), 0)
        return out.getvalue()

    def votes(self):
        return self.run_dream(rejected_state=self.state)["trust_feedback"]

    def test_too_long_for_memory_leaves_the_trust_alone(self):
        self.reject("--content", self.FACT, "--reason", "too long for memory")
        self.assertEqual(self.votes(), [])

    def test_wrong_lowers_it(self):
        self.reject("--content", self.FACT, "--reason", "she never did", "--wrong")
        self.assertEqual([i["call"]["action"] for i in self.votes()], ["unhelpful"])

    def test_wrong_reaches_a_rewording_of_the_rejected_text(self):
        self.reject("--content", "Марина по вторникам ходит на утренние тренировки в зале у дома", "--wrong")
        self.assertEqual(len(self.votes()), 1)

    def test_the_list_tells_them_apart(self):
        self.reject("--content", self.FACT, "--reason", "she never did", "--wrong")
        self.assertIn("wrong", self.reject("--list"))


class ASecretIsReadBeforeTheCut(ExtractPrecheckTests):
    def payload(self, text):
        for i in range(3):
            self.add_message(f"Сообщение номер {i} про утренний кофе", days_ago=4 - i)
        self.add_message(text, days_ago=0.5)
        return extract.build_payload(dream, self.cfg, {}, self._now())[0]

    def test_a_card_across_the_cut(self):
        payload = self.payload("слово " * 64 + f"карта {CARD} вот")
        self.assertNotIn("4111", json.dumps(payload))
        self.assertEqual(payload["window"]["skipped_unsafe"], 1)

    def test_a_card_across_the_cut_of_a_reply_quote(self):
        payload = self.payload(f'[Replying to: "{"слово " * 11}карта {CARD} вот"]\n\nда, так и есть')
        self.assertNotIn("4111", json.dumps(payload))

    def test_a_long_message_without_a_secret_still_goes_cut(self):
        payload = self.payload("Гоша тренирует юниоров клуба по средам. " * 20)
        self.assertEqual(payload["window"]["skipped_unsafe"], 0)
        self.assertTrue(payload["messages"][-1]["text"].endswith("…"))


class APasswordIsNoTheme(DreamFixture):
    def test_neither_the_payload_nor_the_diary_names_it(self):
        for d in range(1, 7):
            self.add_message(f"пароль: {PASSWORD}", days_ago=d)
            self.add_message("Велопрогулка вдоль набережной", days_ago=d)
        result = self.run_dream()
        self.assertIn("велопрогулка", [t["theme"] for t in result["emerging_themes"]], "ordinary themes stay")
        self.assertNotIn(PASSWORD.lower(), json.dumps(result, ensure_ascii=False).lower())


class TheAskedFileHoldsNoWords(DreamFixture):
    ENTRY = "Henry keeps bees behind the greenhouse near Willow Lake"

    def setUp(self):
        super().setUp()
        self.asked = self.home / "cache" / "dream-asked.json"
        self.asked.parent.mkdir(exist_ok=True)

    def ask(self, entry):
        self.mem_md.write_text(f"§\n{entry}\n", encoding="utf-8")
        return self.run_dream(asked_state=str(self.asked))["md_decays"]

    def words_left(self, *words):
        text = self.asked.read_text(encoding="utf-8").lower()
        return [w for w in words if w in text]

    def test_an_entry(self):
        self.assertEqual(len(self.ask(self.ENTRY)), 1)
        self.assertEqual(self.words_left("henry", "bees", "willo"), [])

    def test_a_password(self):
        self.assertEqual(len(self.ask("The gate password: plum7")), 1)
        rec = next(iter(json.loads(self.asked.read_text(encoding="utf-8")).values()))
        self.assertFalse(rec.get("stems"), "a short word is guessed back from its hash")

    def test_words_an_older_version_wrote(self):
        """The record of an entry that is gone, as 3.15.4 left it: nothing else rewrites it."""
        self.asked.write_text(json.dumps({"0123456789abcdef": {
            "at": dream._now().isoformat(), "stems": ["bees", "green", "henry", "willo"]}}), encoding="utf-8")
        self.ask("The boat club meets at the old pier every spring")
        self.assertEqual(self.words_left("henry", "bees", "willo"), [])

    def test_a_rewritten_entry_is_still_recognised(self):
        """... by a record of the older version too."""
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                self.asked.unlink(missing_ok=True)
                self.assertEqual(len(self.ask(self.ENTRY)), 1)
                if legacy:
                    data = json.loads(self.asked.read_text(encoding="utf-8"))
                    for rec in data.values():
                        rec["stems"] = sorted(dream._stems(dream.sig_tokens(self.ENTRY)))
                    self.asked.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(self.ask("As of today, " + self.ENTRY), [])


class ASecretInAReason(DreamFixture):
    FACT = "Марина ходит на утренние тренировки по вторникам в зале у дома"
    REASON = f"не нужно, пароль: {PASSWORD}"

    def setUp(self):
        super().setUp()
        self.state = self.home / "cache" / "dream-rejected.json"

    def reject(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(reject.main([*args, "--state", str(self.state)]), 0)
        return out.getvalue()

    def test_is_not_stored(self):
        self.reject("--content", self.FACT, "--reason", self.REASON)
        self.assertNotIn(PASSWORD, self.state.read_text(encoding="utf-8"))

    def test_is_not_stored_from_a_report(self):
        report = self.home / "report.json"
        report.write_text(json.dumps({"promotions": [{"fact_id": 1, "content": self.FACT}]}), encoding="utf-8")
        self.reject("--from-report", str(report), "--reason", self.REASON)
        self.assertNotIn(PASSWORD, self.state.read_text(encoding="utf-8"))

    def test_an_ordinary_reason_stays(self):
        self.reject("--content", self.FACT, "--reason", "too long")
        self.assertIn("too long", self.reject("--list"))

    def test_one_stored_before_is_not_shown(self):
        self.state.parent.mkdir(exist_ok=True)
        key = dream._fact_fingerprint(self.FACT)
        self.state.write_text(json.dumps({key: {"fingerprint": key, "content": self.FACT, "reason": self.REASON,
                                                "at": "2026-01-01T00:00:00+00:00"}}), encoding="utf-8")
        self.assertNotIn(PASSWORD, self.reject("--list"))
        self.add_fact(self.FACT, trust=0.9, days_old=3)
        for d in (1, 2, 3):
            self.add_message("Марина снова ходила на утренние тренировки по вторникам в зале", days_ago=d)
        result = self.run_dream(rejected_state=str(self.state))
        self.assertIn("previously_rejected", json.dumps(result), "said again after half a year: asked about")
        self.assertNotIn(PASSWORD, json.dumps(result, ensure_ascii=False))


class TheJudgeDoesNotHearAForgottenFact(JudgeHome):
    FORGOTTEN = "Запасной ключ лежит под синим ковриком"

    def setUp(self):
        super().setUp()
        con = sqlite3.connect(self.home / "memory_store.db")
        self.fid = con.execute("insert into facts (content, trust_score, created_at, updated_at) values (?, 0.5, "
                               "'2026-01-01 00:00:00', '2026-01-01 00:00:00')", (self.FORGOTTEN,)).lastrowid
        con.commit()
        con.close()
        self.msg(f"Гоша тренирует юниоров клуба по средам в малом зале. {self.FORGOTTEN}.", 3)

    def sent_words(self):
        return " ".join(words for _p, fact, words in self.server.sent() if fact == PROMOTED)

    def test_a_message_that_repeats_it_is_not_sent(self):
        dream.forget_sweep()  # the gate, while the fact was there: its hashes are known
        self.forget(self.fid)
        dream.forget_sweep()
        result = self.judged_night()
        self.assertTrue(self.sent_words(), "the other messages still go")
        self.assertNotIn("ковриком", self.sent_words())
        self.assertTrue(result["stats"]["judge"]["blocked"].get("forgotten"), "counted, not dropped in silence")

    def test_what_was_sent_before_leaves_the_journal(self):
        self.judged_night()
        self.assertIn("ковриком", self.sent_words())
        others = [line for line in self.pair_lines() if "ковриком" not in line["words"]]
        dream.forget_sweep()
        self.forget(self.fid)
        self.assertGreater(dream.forget_sweep()["judge"], 0)
        self.assertNotIn("ковриком", Path(self.files.journal).read_text(encoding="utf-8"))
        self.assertEqual(self.pair_lines(), others, "only the pairs of that message")


class AShortForgottenFact(ForgetSweep):
    def swept(self, line, fact="Lira eats figs"):
        con = sqlite3.connect(self.db)
        fid = con.execute("insert into facts (content) values (?)", (fact,)).lastrowid
        con.commit()
        con.close()
        log = self.path("cron/output/job-dream/2026-10-03_02-30.md")
        log.write_text(line + "\n", encoding="utf-8")
        sweeper.forget_sweep(db=str(self.db))
        self.assertTrue(log.exists())
        self.forget(fid)
        sweeper.forget_sweep(db=str(self.db))
        return not log.exists()

    def test_leaves_the_log_of_the_extraction(self):
        self.assertTrue(self.swept('{"messages": [{"t": "2026-10-03 01:00", "text": "Lira eats figs"}]}'))

    def test_after_a_stray_quote_on_the_line(self):
        self.assertTrue(self.swept('a 5" screen: {"text": "Lira eats figs"}'))

    def test_a_longer_one_after_a_stray_quote(self):
        self.assertTrue(self.swept('a 5" screen: {"text": "Lira eats figs with honey"}', "Lira eats figs with honey"))

    def test_another_text_keeps_the_log(self):
        self.assertFalse(self.swept('{"text": "Lira eats plums"}'))


# The base classes carry their own tests: run here only what this file adds.
def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case in (TheGateKeepsTheCall, ThePromptNamesTheExpect, ARejectionIsNotAVerdict, ASecretIsReadBeforeTheCut, APasswordIsNoTheme,
                 TheAskedFileHoldsNoWords, ASecretInAReason, TheJudgeDoesNotHearAForgottenFact, AShortForgottenFact):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


if __name__ == "__main__":
    unittest.main()
