"""The full review of 2026-12-22 (Codex, Fable, Opus), the second part: one state of the store, and what became of a text.

Requirements:
- a memory entry that still says what the store has closed (changed, ended, corrected) and does not say what holds now is
  a question about that entry; nothing is asked when the text holds again, when the entry says both, or on a guess;
- a late "yes" to a merge does not wipe the keywords the facts got since: the merge call names none, the store joins them;
- "tomorrow (2026-09-14)", the way holographic dates a relative word, is a date, and it passes;
- the age of a statement is the age of its text, not of the first text the fact ever had;
- a fact the person asked to remember again is seen again, while copies of the forgotten one still go, and a text still
  forgotten never comes back;
- a fact, its origin and its version are read as one state of the store;
- a fact a person rejected before is not confirmed by the pass on its own; their "yes" lifts every rejection of it;
- a forget sweep cut short between two files keeps the hashes it finds late copies by;
- the extraction dates "tomorrow" by the message, and holographic does not date it by the day of the run.
"""

import contextlib
import hashlib
import io
import json
import re
import sqlite3
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
from test_dream import ROOT, _ts, dream, precheck, reject  # noqa: E402
from test_duplicate_night_340 import BRIDGE, NightBase  # noqa: E402
from test_forget_sweep import FORGOTTEN_NEW, FORGOTTEN_OLD, KEPT, ForgetSweep, dream as sweeper  # noqa: E402
from test_install import install_cron  # noqa: E402
from test_judge_330 import JudgeHome  # noqa: E402
from test_promote_confirmed import _Holographic  # noqa: E402

SKILL = (ROOT / "SKILL.md").read_text(encoding="utf-8")


def _at(days_ago):
    return _ts(days_ago).strftime("%Y-%m-%d %H:%M:%S")


class _Store(_Holographic):
    """fact_versions as holographic >= 0.15.0 keeps it, with the columns this skill reads."""

    def setUp(self):
        super().setUp()
        self.sql("CREATE TABLE fact_versions (version_id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER, "
                 "content TEXT NOT NULL, status TEXT, recorded_at TEXT, closed_at TEXT, src_origin TEXT)")
        self.sql("CREATE TABLE fact_confirmations (fact_id INTEGER, confirmed_at TEXT, session_id TEXT, user_id TEXT, "
                 "via TEXT)")
        self.sql("CREATE TABLE forgotten (fact_id INTEGER PRIMARY KEY, forgotten_at TEXT, digests TEXT)")

    def sql(self, query, args=()):
        con = sqlite3.connect(self.home / "memory_store.db")
        try:
            got = con.execute(query, args)
            rows = got.fetchall()
            con.commit()
            return rows or got.lastrowid
        finally:
            con.close()

    def fact(self, content, days=30, origin="said"):
        fid = self.sql("INSERT INTO facts (content, created_at, updated_at) VALUES (?, ?, ?)",
                       (content, _at(days), _at(days)))
        self.version(fid, content, "current", days, origin=origin)
        return fid

    def version(self, fid, content, status, days, closed=None, origin="said"):
        self.sql("INSERT INTO fact_versions (fact_id, content, status, recorded_at, closed_at, src_origin) "
                 "VALUES (?, ?, ?, ?, ?, ?)",
                 (fid, content, status, _at(days), None if closed is None else _at(closed), origin))

    def close(self, fid, status, now=None, days=2.0):
        """The provider's end (*now* None), change or correct: the current version closed, its row rewritten or gone."""
        self.sql("UPDATE fact_versions SET status = ?, closed_at = ? WHERE fact_id = ? AND status = 'current'",
                 (status, _at(days), fid))
        if now is None:
            self.sql("DELETE FROM facts WHERE fact_id = ?", (fid,))
        else:
            self.sql("UPDATE facts SET content = ?, updated_at = ? WHERE fact_id = ?", (now, _at(days), fid))
            self.version(fid, now, "current", days)


BERLIN = "Alice Green lives in Berlin near the old mill with her sister Tina."
KAZAN = "Alice Green lives in Kazan near the old mill with her sister Tina."


class AnEntryTheStoreHasClosed(_Store):
    """Finding 11."""

    def setUp(self):
        super().setUp()
        self.user_md = self.home / "memories" / "USER.md"
        self.asked = str(self.home / "asked.json")
        # The entry's subject is talked about, so the ordinary "still relevant?" has nothing to say of it.
        for d in (1, 3):
            self.add_message("Alice Green lives near the old mill with her sister Tina", days_ago=d)

    def questions(self, *entries, user=(), **kw):
        self.mem_md.write_text("\n§\n".join(entries), encoding="utf-8")
        self.user_md.write_text("\n§\n".join(user), encoding="utf-8")
        self.result = self.run_dream(**kw)
        return [i for i in self.result["md_decays"] if i.get("outdated")]

    def test_a_changed_fact(self):
        fid = self.fact(BERLIN)
        self.close(fid, "changed", KAZAN)
        item, = self.questions(BERLIN)
        self.assertEqual((item["target"], item["fact_id"], item["entry"]), ("memory", fid, BERLIN))
        self.assertEqual((item["outdated"]["status"], item["outdated"]["now"]), ("changed", KAZAN))
        self.assertEqual(item["outdated"]["closed"], _at(2.0)[:10])

    def test_it_wakes_the_agent_and_reaches_the_prompt(self):
        self.close(self.fact(BERLIN), "changed", KAZAN)
        self.questions(BERLIN)
        payload = precheck.compact_payload(self.result)
        self.assertEqual(payload["md_decays"][0]["outdated"]["now"], KAZAN)

    def test_an_ended_fact(self):
        self.close(self.fact(BERLIN), "ended")
        item, = self.questions(BERLIN)
        self.assertEqual((item["outdated"]["status"], item["outdated"]["now"]), ("ended", None))

    def test_a_correction_and_an_older_version(self):
        fid = self.fact("Alice Green lives in Lisbon near the old mill with her sister Tina.")
        self.close(fid, "corrected", BERLIN, days=6)
        self.close(fid, "changed", KAZAN)
        item, = self.questions("Alice Green lives in Lisbon near the old mill with her sister Tina.")
        self.assertEqual((item["outdated"]["status"], item["outdated"]["now"]), ("corrected", KAZAN))

    def test_a_negation_that_was_corrected_in(self):
        self.close(self.fact("Boris Stone eats peanuts with his lunch"), "corrected",
                   "Boris Stone does not eat peanuts with his lunch")
        self.assertEqual(len(self.questions("Boris Stone eats peanuts with his lunch")), 1)

    def test_one_line_of_a_profile_entry(self):
        self.close(self.fact(BERLIN), "changed", KAZAN)
        item, = self.questions("Placeholder about the garden", user=(
            "The household\n- Boris repairs clocks on Sundays\n- 2026-06-19: " + BERLIN,))
        self.assertEqual(item["target"], "user")
        self.assertIn("Berlin", item["outdated"]["says"])
        self.assertNotIn("clocks", item["outdated"]["says"])

    def test_a_fact_merged_since_says_what_its_keep_says(self):
        self.sql("CREATE TABLE fact_merges (from_fact_id INTEGER PRIMARY KEY, into_fact_id INTEGER, "
                 "into_version_id INTEGER, merged_at TEXT)")
        copy = self.fact(BERLIN)
        self.close(copy, "changed", "Alice Green moved to Kazan")
        keep = self.fact(KAZAN)
        self.close(copy, "merged")
        self.sql("INSERT INTO fact_merges VALUES (?, ?, 1, ?)", (copy, keep, _at(1)))
        item, = self.questions(BERLIN)
        self.assertEqual((item["fact_id"], item["outdated"]["now"]), (keep, KAZAN))

    def quiet(self, *entries, **kw):
        self.assertEqual(self.questions(*entries, **kw), [])

    def test_quiet_once_the_entry_is_put_right(self):
        self.close(self.fact(BERLIN), "changed", KAZAN)
        self.quiet(KAZAN)

    def test_quiet_when_the_text_holds_again(self):
        fid = self.fact(BERLIN)
        self.version(fid, KAZAN, "corrected", 5, closed=2)  # changed to Kazan, then reverted
        self.version(fid, BERLIN, "changed", 50, closed=40)  # and closed once long ago, resumed with the same words
        self.quiet(BERLIN)

    def test_quiet_when_another_fact_says_it(self):
        self.close(self.fact(BERLIN), "ended")
        self.fact("Alice Green lives in Berlin, near the old mill, with her sister Tina")
        self.quiet(BERLIN)

    def test_quiet_when_the_entry_says_both(self):
        self.close(self.fact(BERLIN), "changed", KAZAN)
        self.quiet(BERLIN + " Since December she is in Kazan.")

    def test_quiet_when_the_entry_tells_it_as_past_or_denies_it(self):
        self.close(self.fact(BERLIN), "ended")
        self.quiet("Alice Green formerly lived in Berlin near the old mill with her sister Tina.",
                   "Alice Green no longer lives in Berlin near the old mill with her sister Tina.")

    def test_quiet_when_a_correction_only_added_a_detail(self):
        self.close(self.fact(BERLIN), "corrected", BERLIN[:-1] + " and a parrot")
        self.quiet(BERLIN)

    def test_quiet_about_a_pinned_entry_and_one_whose_removal_waits(self):
        self.close(self.fact(BERLIN), "changed", KAZAN)
        self.quiet("📌 " + BERLIN)
        queue = self.home / "pending" / "memory"
        queue.mkdir(parents=True)
        (queue / "p1.json").write_text(json.dumps({
            "id": "p1", "subsystem": "memory", "action": "replace", "created_at": _ts(0.1).timestamp(),
            "payload": {"action": "replace", "target": "memory", "old_text": "Alice Green lives in Berlin",
                        "content": KAZAN}}), encoding="utf-8")
        self.quiet(BERLIN)

    def test_quiet_about_a_forgotten_fact(self):
        fid = self.fact(BERLIN)
        self.close(fid, "changed", KAZAN)
        self.sql("INSERT INTO forgotten VALUES (?, ?, '[]')", (fid, _at(1)))
        self.quiet(BERLIN)

    def test_quiet_when_the_versions_keep_no_text(self):
        self.close(self.fact(BERLIN), "ended")
        self.sql("ALTER TABLE fact_versions RENAME COLUMN content TO body")
        self.quiet(BERLIN)

    def test_no_secret_goes_out(self):
        old, new = "The garden gate password: Lavenderstone7", "The garden gate password: Marigoldwell9"
        self.close(self.fact(old), "changed", new)
        self.assertEqual(len(self.questions(old)), 1)
        text = json.dumps(self.result, ensure_ascii=False)
        self.assertNotIn("Lavenderstone7", text)
        self.assertNotIn("Marigoldwell9", text)

    def test_asked_once_and_an_entry_that_stays_rests(self):
        self.close(self.fact(BERLIN), "changed", KAZAN)
        self.assertEqual(len(self.questions(BERLIN, asked_state=self.asked)), 1)
        self.quiet(BERLIN, asked_state=self.asked)

    def test_a_question_asked_before_the_change_does_not_hold_it_back(self):
        fid = self.fact(BERLIN)
        Path(self.asked).write_text(json.dumps({dream._entry_key(BERLIN): {
            "at": _ts(20).isoformat(), "confirmed": _ts(6).isoformat(), "stems": []}}), encoding="utf-8")
        self.quiet(BERLIN, asked_state=self.asked)
        self.close(fid, "changed", KAZAN)
        self.assertEqual(len(self.questions(BERLIN, asked_state=self.asked)), 1)

    def test_the_profile_is_still_not_asked_about_for_silence(self):
        self.questions("Placeholder about the garden", user=("Boris repairs clocks on Sundays in the shed",))
        self.assertEqual([i["entry"] for i in self.result["md_decays"]], ["Placeholder about the garden"])

    def test_step_7_mends_the_entry_too(self):
        step = " ".join(SKILL.split("7. **Decay questions.**", 1)[1].split("7a. **", 1)[0].split())
        self.assertRegex(step, r"after `end` / `change` / `correct`[^.]*memory entry")
        self.assertIn("outdated", step)


class AMergeKeepsTheKeywordsGivenSince(unittest.TestCase):
    """Finding 12: holographic joins the keywords of keep and copy itself when the call gives none; a list replaces them."""

    def test_no_instructed_merge_names_keywords(self):
        calls = re.findall(r"merge \{.*?\}", " ".join(
            (SKILL + install_cron.DREAM_PROMPT + install_cron.EXTRACT_PROMPT).split()))
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual([c for c in calls if "keywords" in c], [])


class ADateTheStoreWroteIsADate(unittest.TestCase):
    """Finding 13."""
    TODAY = date(2026, 12, 22)

    def expired(self, text):
        return dream.is_expired_event(text, today=self.TODAY)

    def test_a_dated_relative_word(self):
        for text in ("Контрольная по математике завтра (2026-09-14)", "The math test is tomorrow (2026-09-14).",
                     "The math test is the day after tomorrow (2026-09-14)", "Экзамен сегодня (2026-09-14) в 10:00"):
            with self.subTest(text):
                self.assertTrue(self.expired(text))

    def test_a_day_ahead_or_a_word_without_a_date_has_not_passed(self):
        for text in ("The math test is tomorrow (2026-12-28)", "The math test is tomorrow",
                     "The math test of 2026-09-14 is written again tomorrow",
                     "The math test is tomorrow (2026-09-14), the oral exam next week"):
            with self.subTest(text):
                self.assertFalse(self.expired(text))


class TheAgeOfAStatementIsTheAgeOfItsText(_Store):
    """Finding 14."""

    def test_the_year_of_a_date_comes_from_the_text_that_names_it(self):
        fid = self.fact("Контрольная 10 ноября", days=400)
        self.close(fid, "changed", "Контрольная по алгебре 28 декабря", days=30)
        self.sql("UPDATE facts SET created_at = '2025-11-10 08:00:00'")
        self.sql("UPDATE fact_versions SET recorded_at = '2026-11-20 08:00:00' WHERE status = 'current'")
        f, = dream._load_holographic(str(self.home / "memory_store.db"))
        self.assertFalse(dream.is_expired_event(f["content"], today=date(2026, 12, 22), said=dream._stored_on(f)))

    def test_an_old_text_a_revert_brought_back_is_not_new(self):
        fid = self.fact("Вера собирает фарфоровые чайники", days=200)
        self.sql("UPDATE facts SET updated_at = ? WHERE fact_id = ?", (_at(1), fid))  # the revert stamps the row
        self.assertEqual(self.run_dream()["new_facts"], [])

    def test_a_text_said_yesterday_has_not_stood_for_a_year(self):
        fid = self.fact("Вера собирает фарфоровые чайники", days=400)
        self.close(fid, "changed", "Вера собирает медные самовары", days=1)
        item, = self.run_dream()["new_facts"]
        self.assertEqual(item["signals"]["consolidation"], 0)

    def test_a_rejected_text_a_fact_changed_into_since_was_said_again(self):
        text = "Марина ходит на утренние тренировки по вторникам"
        fid = self.fact("Марина ходит в бассейн", days=500)
        rejected = self.home / "rejected.json"
        rejected.write_text(json.dumps({dream._fact_fingerprint(text): {
            "fingerprint": dream._fact_fingerprint(text), "content": text, "reason": "no longer",
            "at": _ts(200).isoformat()}}), encoding="utf-8")
        self.close(fid, "changed", text, days=5)
        for d in (1, 2, 3):
            self.add_message("Марина снова ходила на утренние тренировки по вторникам", days_ago=d)
        self.assertIn("previously_rejected", json.dumps(self.run_dream(rejected_state=str(rejected))))

    def test_a_first_text_keeps_the_day_of_its_row(self):
        """The version of a fact older than the history: holographic gave it the day of the row's last edit."""
        self.fact("Контрольная 3 мая", days=1)
        self.sql("UPDATE facts SET created_at = '2026-04-10 08:00:00'")
        f, = dream._load_holographic(str(self.home / "memory_store.db"))
        self.assertTrue(dream.is_expired_event(f["content"], today=date(2026, 12, 22), said=dream._stored_on(f)))

    def test_a_store_without_versions_keeps_the_day_of_its_row(self):
        self.sql("DROP TABLE fact_versions")
        self.add_fact("Контрольная 28 декабря", days_old=400)
        f, = dream._load_holographic(str(self.home / "memory_store.db"))
        self.assertEqual(dream._stored_on(f), _ts(400).astimezone(dream.SETTINGS.LOCAL_TZ).date())


class ATextRememberedAgain(ForgetSweep):
    """Finding 15, the sweep."""

    def setUp(self):
        super().setUp()
        self._source = sweeper.SETTINGS.CONFIG
        sweeper.SETTINGS.CONFIG = dict(self._source, fact_source="holographic",
                                       fact_store_path=str(self.db))
        self.addCleanup(lambda: setattr(sweeper.SETTINGS, "CONFIG", self._source))

    def add(self, text):
        con = sqlite3.connect(self.db)
        try:
            fid = con.execute("insert into facts (content) values (?)", (text,)).lastrowid
            con.commit()
            return fid
        finally:
            con.close()

    def change(self, fid, text):
        con = sqlite3.connect(self.db)
        con.execute("update facts set content = ? where fact_id = ?", (text, fid))
        con.commit()
        con.close()

    def sweep(self):
        return sweeper.forget_sweep(db=str(self.db))

    def again(self, text=FORGOTTEN_OLD):
        """Fact 2 forgotten and swept, then its text asked to be remembered: a new id, as holographic gives it."""
        self.sweep()
        self.forget(2)
        self.sweep()
        return self.add(text)

    def scrubbed(self, *facts):
        result = {"new_facts": [{"fact_id": i, "content": t} for i, t in facts]}
        sweeper.scrub_result(result)
        return [f["fact_id"] for f in result["new_facts"]]

    def test_is_in_the_result_while_the_forgotten_id_is_not(self):
        new = self.again()
        self.assertEqual(self.scrubbed((new, FORGOTTEN_OLD), (2, FORGOTTEN_OLD)), [new])

    def test_keeps_its_own_marks_and_rejection(self):
        new = self.again()
        fp = sweeper._fact_fingerprint
        seen, rejected = self.path("cache/dream-seen.json"), self.path("cache/dream-rejected.json")
        seen.write_text(json.dumps({"new_facts": {fp(FORGOTTEN_OLD): {"at": "2026-12-01T00:00:00+00:00", "fact_id": new}},
                                    "conflicts": {fp(FORGOTTEN_OLD): {"at": "2026-09-01T00:00:00+00:00", "fact_id": 2}}}),
                        encoding="utf-8")
        rejected.write_text(json.dumps({fp(FORGOTTEN_OLD): {"fact_id": str(new), "content": FORGOTTEN_OLD}}),
                            encoding="utf-8")
        self.sweep()
        left = json.loads(seen.read_text(encoding="utf-8"))
        self.assertEqual(list(left["new_facts"]), [fp(FORGOTTEN_OLD)])
        self.assertEqual(left["conflicts"], {}, "the mark of the forgotten id goes")
        self.assertEqual(len(json.loads(rejected.read_text(encoding="utf-8"))), 1)

    def test_keeps_its_log_and_the_first_one_goes(self):
        new = self.again()
        logs = self.path("cron/output/job-dream")
        (logs / "old.md").write_text(json.dumps({"fact_id": 2, "content": FORGOTTEN_OLD}), encoding="utf-8")
        (logs / "new.md").write_text(json.dumps({"fact_id": new, "content": FORGOTTEN_OLD}), encoding="utf-8")
        self.sweep()
        self.assertEqual([p.name for p in logs.iterdir()], ["new.md"])

    def test_forgotten_a_second_time_is_gone(self):
        new = self.again()
        self.sweep()
        self.forget(new)
        for _ in range(2):  # before the sweep of the second forget, and after it
            self.assertEqual(self.scrubbed((new, FORGOTTEN_OLD), (99, FORGOTTEN_OLD)), [])
            self.sweep()

    def test_ended_or_gone_it_owns_nothing(self):
        new = self.again()
        self.sweep()
        con = sqlite3.connect(self.db)
        con.execute("delete from facts where fact_id = ?", (new,))
        con.commit()
        con.close()
        self.assertEqual(self.scrubbed((99, FORGOTTEN_OLD)), [])

    def copies_left(self, *texts):
        """Which of *texts* stay in a payload that shows them as another candidate's memory entry, without an id."""
        payload = {"promotions": [{"fact_id": 1, "content": KEPT, "nearest_entry": {"entry": t}} for t in texts]}
        self.path("cache/dream.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.sweep()
        text = self.path("cache/dream.json").read_text(encoding="utf-8")
        return [t for t in texts if t in text]

    def test_another_forgotten_fact_stays_forgotten(self):
        self.again()
        self.forget(3)
        self.assertEqual(self.copies_left(FORGOTTEN_OLD, FORGOTTEN_NEW), [FORGOTTEN_OLD])

    def test_an_earlier_text_of_the_forgotten_fact_stays_forgotten(self):
        """Also one that begins as the remembered text does: the first 85 characters are all the sweep knows it by."""
        for first in ("Виктор держит запасной ключ у тёти Нины на даче за рекой", FORGOTTEN_OLD + ", код 4417"):
            with self.subTest(first):
                self.tearDown()
                self.setUp()
                self.change(2, first)
                self.sweep()
                self.change(2, FORGOTTEN_OLD)
                new = self.again()
                self.assertEqual(self.scrubbed((new, FORGOTTEN_OLD), (99, first)), [new])
                self.assertNotIn(first, self.copies_left(first))


class ATextRememberedAgainAtNight(JudgeHome):
    """Finding 15, the pass: the cloud judge's own check (part 1) follows the same rule."""
    TEXT = "Запасной ключ лежит под синим ковриком"

    def add(self):
        con = sqlite3.connect(self.home / "memory_store.db")
        try:
            fid = con.execute("insert into facts (content, trust_score, created_at, updated_at) values (?, 0.5, "
                              "'2026-01-01 00:00:00', '2026-01-01 00:00:00')", (self.TEXT,)).lastrowid
            con.commit()
            return fid
        finally:
            con.close()

    def test_a_message_that_says_it_is_evidence_again(self):
        fid = self.add()
        self.msg(f"Гоша тренирует юниоров клуба по средам в малом зале. {self.TEXT}.", 3)
        dream.forget_sweep()
        self.forget(fid)
        dream.forget_sweep()
        self.add()
        result = self.judged_night()
        self.assertFalse(result["stats"]["judge"]["blocked"].get("forgotten"))
        self.assertIn("ковриком", " ".join(words for _p, _f, words in self.server.sent()))


class APairWithATextRememberedAgain(NightBase):
    def test_is_asked_about(self):
        old = self.fact(BRIDGE[0])
        dream.forget_sweep()
        self.forget(old)
        dream.forget_sweep()
        again = self.fact(BRIDGE[0])
        self.fact(BRIDGE[1])
        result = self.night(answer=None)
        dream.scrub_result(result)
        pair, = result.get("duplicate_pairs", [])
        self.assertIn(again, (pair["keep"]["fact_id"], pair["copy"]["fact_id"]))


class OneStateOfTheStore(_Store):
    """Finding 16."""

    def test_a_change_between_the_reads_is_seen_whole_or_not_at_all(self):
        self.sql("PRAGMA journal_mode=WAL")
        old, new = "Lira collects glass owls", "Lira collects porcelain castles"
        fid = self.fact(old, origin="said")
        real = dream._fact_origins

        def then_a_change(conn):
            got = real(conn)
            self.close(fid, "changed", new, days=0)
            self.sql("UPDATE fact_versions SET src_origin = 'inferred' WHERE status = 'current'")
            return got
        with mock.patch.object(dream, "_fact_origins", then_a_change):
            row, = dream._load_holographic(str(self.home / "memory_store.db"))
        self.assertIn((row["content"], row["origin"], row.get("version_id")), [(old, "said", 1), (new, "inferred", 2)])


class ARejectedFactIsAskedNotConfirmed(_Store):
    """Finding 17."""
    FACT = "Марина ходит на утренние тренировки по вторникам"

    def setUp(self):
        super().setUp()
        self.state = str(self.home / "rejected.json")
        for d in (1, 3, 5):
            self.add_message("Марина снова ходила на утренние тренировки по вторникам", days_ago=d)

    def rejected(self, *texts):
        Path(self.state).write_text(json.dumps({dream._fact_fingerprint(t): {
            "fact_id": "77", "fingerprint": dream._fact_fingerprint(t), "content": t, "reason": "incorrect",
            "at": _ts(200 + n).isoformat()} for n, t in enumerate(texts)}), encoding="utf-8")

    def night(self, **kw):
        return self.run_dream(rejected_state=self.state, **kw)

    def undo(self, fid):
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(reject, "HOME", str(self.home)):
            return reject.main(["--undo", str(fid), "--state", self.state, "--hermes-home", str(self.home)])

    def test_a_new_one_is_a_question_and_no_confirmation(self):
        self.fact(self.FACT, days=8)
        self.rejected(self.FACT)
        result = self.night()
        item, = result["promotions"] + result["new_facts"]
        self.assertEqual(item["previously_rejected"]["reason"], "incorrect")
        self.assertEqual((result["confirm"], result["confirm_ask"]), ([], []), "one question a night")

    def test_the_next_night_does_not_ask_it_again(self):
        self.fact(self.FACT, days=8)
        self.rejected(self.FACT)
        seen = str(self.home / "seen.json")
        self.night(seen_state=seen)
        self.assertEqual(self.night(seen_state=seen)["confirm_ask"], [])

    def test_one_no_other_section_asks_about_is_in_confirm_ask(self):
        self.fact(self.FACT, days=40)
        self.mem_md.write_text(self.FACT, encoding="utf-8")  # in memory already: no candidate for it
        self.rejected(self.FACT)
        result = self.night()
        self.assertEqual((result["new_facts"], result["confirm"]), ([], []))
        result["stats"]["promotions"] = 1  # awake for something else
        item, = precheck.compact_payload(result)["confirm_ask"]
        self.assertEqual(item["call_on_yes"]["action"], "confirmed")
        self.assertEqual(item["previously_rejected"]["reason"], "incorrect")

    def test_a_yes_lifts_every_rejection_of_it_by_the_id_of_the_fact_shown(self):
        """The record names the id of the row rejected then; the fact said again has its own. A rewording may have been
        rejected too, and one record left would ask the question for ever."""
        fid = self.fact(self.FACT, days=8)
        self.rejected(self.FACT, "Марина по вторникам ходит на утренние тренировки", "Гоша тренирует юниоров клуба по средам")
        self.assertEqual(self.undo(fid), 0)
        self.assertEqual([r["content"] for r in json.loads(Path(self.state).read_text(encoding="utf-8")).values()],
                         ["Гоша тренирует юниоров клуба по средам"])
        result = self.night()
        self.assertNotIn("previously_rejected", json.dumps(result))
        self.assertEqual([i["fact_id"] for i in result["confirm"]], [fid])

    def test_the_skill_says_how_the_rejection_is_lifted(self):
        row = next(line for line in SKILL.splitlines() if line.startswith("| `previously_rejected`"))
        self.assertIn("--undo", row)


class ASweepCutShort(ForgetSweep):
    """Finding 18."""

    def test_keeps_the_hashes_it_finds_late_copies_by(self):
        sweeper.forget_sweep(db=str(self.db))
        self.forget(2)
        real = sweeper._write_private
        before = {f: self.path("cache/" + f).read_bytes() if self.path("cache/" + f).exists() else None
                  for f in ("dream-forget-sweep.json", "dream-diary-index.json")}
        for broken in before:
            with self.subTest(broken):
                for name, data in before.items():  # each from the state before the forget was swept
                    if data is None:
                        self.path("cache/" + name).unlink(missing_ok=True)
                    else:
                        self.path("cache/" + name).write_bytes(data)
                failed = []

                def full_disk(path, *args, **kw):
                    if str(path).endswith(broken):
                        failed.append(path)
                        raise OSError(28, "No space left on device")
                    return real(path, *args, **kw)
                with mock.patch.object(sweeper, "_write_private", full_disk), contextlib.suppress(OSError):
                    sweeper.forget_sweep(db=str(self.db))
                self.assertTrue(failed, "the write was cut short")
                late = self.path("cache/dream.json")
                late.write_text(json.dumps({"themes": [FORGOTTEN_OLD]}, ensure_ascii=False), encoding="utf-8")
                sweeper.forget_sweep(db=str(self.db))
                self.assertNotIn(FORGOTTEN_OLD, late.read_text(encoding="utf-8"))


# The sha256 of the EXTRACT_PROMPT of 3.15.4.
PREVIOUS_EXTRACT = "5cc1dc1bd257be738e07c6064eb8dadc91a232e521e297facf56a4cdb3114e33"


class TheExtractionDatesByTheMessage(unittest.TestCase):
    """Finding 27: holographic >= 0.32.0 writes the day after "tomorrow" by the day of the CALL unless dates is "keep"."""

    def test_the_prompt_and_the_skill_say_so(self):
        step9 = " ".join(SKILL.split("9. **Extraction run**", 1)[1].split("10. **Report**", 1)[0].split())
        for text in (" ".join(install_cron.EXTRACT_PROMPT.split()), step9):
            self.assertIn('dates: "keep"', text)
            self.assertIn("`t`", text)

    def test_the_example_job_and_the_installs_follow(self):
        example = json.loads((ROOT / "examples" / "cron-job-extract.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["prompt"].strip(), install_cron.EXTRACT_PROMPT.strip())
        self.assertNotEqual(hashlib.sha256(install_cron.EXTRACT_PROMPT.encode("utf-8")).hexdigest(), PREVIOUS_EXTRACT)
        history = json.loads(Path(install_cron.__file__).with_name("cron-prompt-history.json").read_text(encoding="utf-8"))
        self.assertIn(PREVIOUS_EXTRACT, history["EXTRACT_PROMPT"])


CASES = (AnEntryTheStoreHasClosed, AMergeKeepsTheKeywordsGivenSince, ADateTheStoreWroteIsADate,
         TheAgeOfAStatementIsTheAgeOfItsText, ATextRememberedAgain, ATextRememberedAgainAtNight,
         APairWithATextRememberedAgain, OneStateOfTheStore, ARejectedFactIsAskedNotConfirmed, ASweepCutShort,
         TheExtractionDatesByTheMessage)


# The base classes carry their own tests: run here only what this file adds.
def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case in CASES:
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


if __name__ == "__main__":
    unittest.main()
