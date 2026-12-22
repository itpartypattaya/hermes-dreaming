"""The full review of 2026-12-22 (Codex, Fable, Opus), the third part: whose fact a call reaches, words counted once.

Requirements:
- with the dream pointed at another store than the one holographic writes to, no item carries a call on a fact id of it:
  the id means another fact there. The person is told why, and the extraction job does not run;
- "ready" for the judge's veto is never said over verdicts that came mostly from the fallback, unless each provider
  passes on its own;
- the words of a person confirm a fact once: a message already answered for by a confirmation is no ground for another;
- the search for twins among the night's candidates takes seconds on thousands of new facts and finds what comparing
  every pair finds;
- `install.py --check` creates no file, whatever characters the path of the store has.

All names and texts are made up.
"""

import contextlib
import io
import json
import os
import random
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
from test_dream import dream, precheck  # noqa: E402
from test_duplicate_scale_370 import SYLLABLES_EN, SYLLABLES_RU, made_up  # noqa: E402
from test_extract_precheck import extract  # noqa: E402
from test_install import install  # noqa: E402
from test_judge_330 import JudgeHome  # noqa: E402
from test_review_2026_12b import _Store, _at  # noqa: E402

LISBON = "Ilya moved to Lisbon with his family"
TEA = "Marta drinks green tea every morning before work"


class CallsReachTheProvidersStoreOnly(_Store):
    """Finding 41. The pass reads store B; holographic, whose tools the agent calls, writes to store A."""

    PROVIDER = "memory:\n  provider: holographic\nplugins:\n  hermes-memory-store:\n    db_path: {}\n"

    def setUp(self):
        super().setUp()
        self.config(self.home / "memory_store.db")
        self.sql("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        self.sql("INSERT INTO meta VALUES ('history_schema', '2')")
        dream.SETTINGS.KEYWORDS_ENABLED = True  # tearDown configures anew
        self.rejected = self.home / "rejected.json"
        # One fact for every section that names a call.
        self.said = self.fact(LISBON)
        self.inferred = self.fact(TEA, origin="inferred")
        self.wrong = self.fact("Boris sells honey at the northern market on Sundays")
        for d in (1, 3):
            self.add_message("since " + LISBON + " they are happier", days_ago=d)
            self.add_message(TEA + ", as always", days_ago=d)
        self.rejected.write_text(json.dumps({"k1": {
            "content": "Boris sells honey at the northern market on Sundays", "reason": "he never did", "wrong": True,
            "at": "2026-12-01T10:00:00+00:00"}}), encoding="utf-8")

    def config(self, db):
        (self.home / "config.yaml").write_text(self.PROVIDER.format(json.dumps(str(db))), encoding="utf-8")

    def provider_elsewhere(self):
        """The provider's own database: the same ids and versions, other facts."""
        other = self.home / "provider" / "memory_store.db"
        other.parent.mkdir()
        shutil.copy(self.home / "memory_store.db", other)
        self.config(other)
        dream.SETTINGS.CONFIG["fact_store_path"] = str(self.home / "memory_store.db")
        self.addCleanup(dream.SETTINGS.CONFIG.pop, "fact_store_path", None)

    def night(self):
        return self.run_dream(rejected_state=str(self.rejected))

    def calls(self, result):
        """The fact ids of every call the agent is handed, by section."""
        payload = precheck.compact_payload(dict(result, stats=dict(result["stats"], promotions=1)))
        return {name: sorted(i["fact_id"] for i in items if "call" in i or "call_on_yes" in i)
                for name, items in payload.items() if isinstance(items, list)
                and any(isinstance(i, dict) and ("call" in i or "call_on_yes" in i) for i in items)}

    def test_one_store_has_its_calls(self):
        result = self.night()
        self.assertEqual(self.calls(result), {"confirm": [self.said], "confirm_ask": [self.inferred],
                                              "trust_feedback": [self.wrong],
                                              "keywords_needed": [self.said, self.inferred]})
        self.assertTrue(result["stats"]["fact_history"])
        self.assertNotIn("fact_store_note", result)

    def test_another_store_gets_no_call(self):
        self.provider_elsewhere()
        result = self.night()
        self.assertEqual(self.calls(result), {})
        # `change` / `end` / `correct` of a conflict or a relevance question are told by this flag (SKILL.md, step 7).
        self.assertFalse(result["stats"]["fact_history"])
        self.assertEqual(result["stats"]["facts"], 3)  # it is still read and reviewed

    def test_the_person_is_told(self):
        self.provider_elsewhere()
        result = self.night()
        self.assertIn("another database", result.get("fact_store_note", ""))
        self.assertIn("another database", result["diary"])
        out = io.StringIO()
        report = install.Report()
        with contextlib.redirect_stdout(out):
            install.check_fact_source(self.home, dream, report)
        self.assertIn("another database", out.getvalue())
        self.assertEqual(report.warn_n, 1)

    def test_the_same_store_spelled_another_way_is_the_same(self):
        (self.home / "cache").mkdir()
        dream.SETTINGS.CONFIG["fact_store_path"] = str(self.home / "cache" / ".." / "memory_store.db")
        self.addCleanup(dream.SETTINGS.CONFIG.pop, "fact_store_path", None)
        self.assertEqual(self.calls(self.night())["confirm"], [self.said])

    def test_a_provider_path_that_cannot_be_resolved_here_is_no_proof_of_another_store(self):
        # The core expands other variables, the pass does not: naming the store in dreaming.json is the way out.
        self.config("$DATA_DIR/memory_store.db")
        dream.SETTINGS.CONFIG["fact_store_path"] = str(self.home / "memory_store.db")
        self.addCleanup(dream.SETTINGS.CONFIG.pop, "fact_store_path", None)
        self.assertEqual(self.calls(self.night())["confirm"], [self.said])

    def test_extraction_does_not_compare_with_one_store_and_write_to_another(self):
        self.provider_elsewhere()
        for n in range(12):
            self.add_message(f"Note {n} about the garden and the old mill", days_ago=1)
        state = self.home / "cache" / "dream-extract-state.json"
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(extract, "_dream", lambda: dream), mock.patch.object(extract, "STATE", state), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            extract.main()
        self.assertEqual(json.loads(out.getvalue().strip().splitlines()[-1]), {"wakeAgent": False})
        self.assertIn("another database", err.getvalue())
        self.assertFalse(state.exists(), "the cursor stays where it is")


class TheFallbackIsJudgedOnItsOwn(JudgeHome):
    """Finding 42."""

    COVERAGE = {"promotion": 1.0}

    def score(self, providers, **counts):
        """`--judge-score` over a labeled sample: *counts* right vetoes and as many kept true confirmations."""
        self.set_judge(providers=list(providers))
        entries, labels = {}, []
        for provider, (vetoes, kept) in counts.items():
            for n in range(vetoes + kept):
                rid = f"{provider}-{n}"
                entries[rid] = {"provider": provider, "veto": n < vetoes, "changed": False}
                labels.append({"id": rid, "label": "U" if n < vetoes else "S"})
        path = Path(self.files.manifest)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"version": 1, "coverage": self.COVERAGE, "entries": entries}), encoding="utf-8")
        answers = self.home / "labels.jsonl"
        answers.write_text("".join(json.dumps(r) + "\n" for r in labels), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(dream.judge_score(str(answers)), 0)
        return json.loads(printed.getvalue())

    def test_most_verdicts_from_the_fallback(self):
        report = self.score(("jev", "openai"), jev=(5, 5), openai=(35, 25))  # 86 % of them
        self.assertEqual({p: v["verdict"] for p, v in report["by_provider"].items()},
                         {"jev": "continue", "openai": "ready"})
        self.assertEqual(report["verdict"], "continue")

    def test_every_verdict_from_the_fallback(self):
        report = self.score(("jev", "openai"), openai=(40, 30))
        self.assertEqual(report["by_provider"]["jev"]["labeled"], 0)
        self.assertEqual(report["verdict"], "continue")

    def test_the_provider_asked_first_may_give_them_all(self):
        self.assertEqual(self.score(("openai", "jev"), jev=(5, 5), openai=(35, 25))["verdict"], "ready")
        self.assertEqual(self.score(("openai",), openai=(40, 30))["verdict"], "ready")

    def test_a_fifth_is_the_line_in_either_order(self):
        for first, second in (("jev", "openai"), ("openai", "jev")):
            for rest, checked in ((20, False), (21, True), (80, True), (90, True)):
                with self.subTest(first=first, rest=rest):
                    report = self.score((first, second), **{first: (60, 40 - rest) if rest < 40 else (100 - rest, 0),
                                                            second: (rest, 0)})
                    self.assertEqual("by_provider" in report, checked)


class WordsConfirmOnce(_Store):
    """Finding 43: a confirmation rests 30 days, the messages are read for 60."""

    def setUp(self):
        super().setUp()
        self.fid = self.fact(LISBON, days=90)

    def said(self, *days_ago):
        for d in days_ago:
            self.add_message("since " + LISBON + " they are happier", days_ago=d)

    def confirmed(self, days_ago, fid=None):
        self.sql("INSERT INTO fact_confirmations VALUES (?, ?, 's1', NULL, 'feedback')",
                 (fid or self.fid, _at(days_ago)))

    def offered(self):
        return [(i["fact_id"], i["days"]) for i in self.run_dream()["confirm"]]

    def test_the_words_a_confirmation_answered_for_are_not_offered_again(self):
        self.said(45, 42)
        self.assertEqual(self.offered(), [(self.fid, 2)])
        self.confirmed(41)
        self.assertEqual(self.offered(), [])

    def test_one_new_day_is_not_made_two_by_an_old_one(self):
        self.said(45, 42, 3)
        self.confirmed(41)
        self.assertEqual(self.offered(), [])

    def test_words_said_since_count(self):
        self.said(45, 42, 20, 3)
        self.confirmed(41)
        self.assertEqual(self.offered(), [(self.fid, 2)])

    def test_the_last_confirmation_counts(self):
        self.said(50, 45, 42)
        self.confirmed(41)
        self.confirmed(55)
        self.assertEqual(self.offered(), [])

    def test_a_question_to_the_person_is_not_asked_over_the_same_words(self):
        self.sql("UPDATE fact_versions SET src_origin = 'inferred'")
        self.said(45, 42)
        self.assertEqual([i["fact_id"] for i in self.run_dream()["confirm_ask"]], [self.fid])
        self.confirmed(41)
        result = self.run_dream()
        self.assertEqual((result["confirm"], result["confirm_ask"]), ([], []))

    def test_a_confirmation_of_one_fact_leaves_another_alone(self):
        other = self.fact(TEA, days=90)
        for d in (45, 42):
            self.add_message(TEA + ", as always", days_ago=d)
        self.said(45, 42)
        self.confirmed(41, other)
        self.assertEqual(self.offered(), [(self.fid, 2)])


def every_pair(items):
    """collapse_store_duplicates of 3.15.4, word for word: every candidate against every one kept before it."""
    def store_duplicates(a, b):
        wa, wb = dream._store_words(a), dream._store_words(b)
        if len(wa & wb) < dream.STORE_DUP_MIN_SHARED:
            return False
        stop = {s.replace("ё", "е")
                for s in dream.SETTINGS.STOPWORDS - dream.TEMPORAL_STOP - dream.POLARITY_STOP}
        for mine, other in ((wa - wb, wb), (wb - wa, wa)):
            other_stems = {dream._stem(w) for w in other if len(w) >= 5}
            for w in mine:
                if w in stop or (len(w) >= 5 and not any(c.isdigit() for c in w) and dream._stem(w) in other_stems):
                    continue
                return False
        return True

    kept, hidden = [], []
    for s in items:
        for k in kept:
            if k.get("extra_source") == s.get("extra_source") and store_duplicates(k["content"], s["content"]):
                k.setdefault("duplicates", []).append(s["fact_id"])
                hidden.append(s)
                break
        else:
            kept.append(dict(s))
    return kept, hidden


STATEMENTS = (
    "Marta said that the {adj} meeting about {noun} is on 2026-{m:02d}-{d:02d} at {h}:30",
    "Marta said: the {adj} meeting about {noun} is on 2026-{m:02d}-{d:02d} at {h}:30",
    "{noun} costs {h}{d} euros in the shop near the station",
    "{noun} cost {h}{d} euros in a shop near the stations",
    "Ilya keeps {noun} and {adj} tools in box {h}",
    "Ilya is not keeping {noun} and {adj} tools in box {h}",
    "[2026-{m:02d}-{d:02d}] The household prefers {adj} {noun} for breakfast",
    "The household prefers {adj} {noun} for breakfast",
    "it is what it was and that is all there is to it",
    "Виктор сказал, что {adj_ru} встреча по теме {noun_ru} будет {d}.{m:02d} в {h}:30",
    "Виктор сказал: {adj_ru} встреча по теме {noun_ru} будет {d}.{m:02d} в {h}:30",
    "Ольга хранит {noun_ru} и {adj_ru} инструменты в коробке {h}",
    "Ольга не хранит {noun_ru} и {adj_ru} инструменты в коробке {h}",
    "Ольга хранила {noun_ru} и {adj_ru} инструмент в коробке {h}",
    "Семья всё ещё любит {adj_ru} {noun_ru} на завтрак",
    "Семья все еще любит {adj_ru} {noun_ru} на завтраки",
    "profile {code} works in thread {h} of the family chat",
)


def candidates(seed, size, vocabulary):
    """Statements of a few forms over a small or a large vocabulary, many said twice in other words; some from extra
    sources."""
    rnd = random.Random(seed)
    words = {k: [made_up(rnd, s, 3) + e for _ in range(vocabulary) for e in ends[:1 + rnd.randrange(len(ends))]]
             for k, s, ends in (("noun", SYLLABLES_EN, ("", "s", "ing")), ("adj", SYLLABLES_EN, ("", "ed")),
                                ("noun_ru", SYLLABLES_RU, ("", "ми", "ов")), ("adj_ru", SYLLABLES_RU, ("ая", "ые")))}
    out = []
    while len(out) < size:
        if out and rnd.random() < 0.3:  # a near copy: a word dropped, added, repeated in another case, or none
            text = rnd.choice(out)["content"].split()
            n = rnd.randrange(len(text))
            text = rnd.choice((text, text[:n] + text[n + 1:], text[:n] + ["the"] + text[n:],
                               text[:n] + [text[n].upper()] + text[n + 1:], text[:n] + [text[n] + "s"] + text[n + 1:],
                               text[::-1]))
            text = " ".join(text)
        else:
            text = rnd.choice(STATEMENTS).format(m=rnd.randint(1, 12), d=rnd.randint(1, 28), h=rnd.randint(7, 22),
                                                 code=rnd.choice(("de", "kz", "ru")),
                                                 **{k: rnd.choice(v) for k, v in words.items()})
        out.append({"fact_id": len(out) + 1, "content": text,
                    **({"extra_source": rnd.choice("ab")} if rnd.random() < 0.1 else {})})
    return out


class TwinsAmongTheCandidates(unittest.TestCase):
    """Finding 44."""

    def test_the_same_twins_as_comparing_every_pair(self):
        hidden = 0
        for seed in range(12):
            for vocabulary in (3, 60):
                items = candidates(seed, 250, vocabulary)
                with self.subTest(seed=seed, vocabulary=vocabulary):
                    got, want = dream.collapse_store_duplicates(items), every_pair(items)
                    self.assertEqual(got, want)
                    hidden += len(want[1])
        self.assertGreater(hidden, 500)  # the texts do hold twins

    def test_random_short_texts(self):
        # Words short and long, with digits, stopwords, inflections: every branch of the rule, both ways round.
        words = ("a the that said is не что был уже ветка ветки ветку ветками 71 74 2026-10-20 2026-09-15 v2.1 de kz "
                 "thread threads threaded работа работы ёлка елка school schools preschool").split()
        rnd = random.Random(44)
        for _ in range(60):
            items = [{"fact_id": n, "content": " ".join(rnd.choices(words, k=rnd.randint(1, 8)))} for n in range(60)]
            self.assertEqual(dream.collapse_store_duplicates(items), every_pair(items), items)

    def test_thousands_of_new_facts_take_seconds(self):
        # After an import. The gate stops the pass after 600 s; 3000 facts alone took over a minute, 12 000 never ended.
        # Counted, not timed: each fact is compared with the few that can be its twin, not with every kept one.
        items = candidates(7, 3000, 400)
        with mock.patch.object(dream, "_store_dup_same", wraps=dream._store_dup_same) as compared:
            kept, hidden = dream.collapse_store_duplicates(items)
        self.assertEqual(len(kept) + len(hidden), 3000)
        self.assertLess(compared.call_count, 5 * len(items))


class TheCheckCreatesNoFile(unittest.TestCase):
    """Finding 45."""

    def check(self, path):
        report, out = install.Report(), io.StringIO()
        with contextlib.redirect_stdout(out):
            install._check_holographic_origins(str(path), report)
        return out.getvalue()

    def test_whatever_the_path_has(self):
        for name in ("fresh#blue.db", "50%25 off.db", "a%23b.db", "with space.db", "память.db"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / name
                con = sqlite3.connect(path)
                con.execute("CREATE TABLE fact_versions (version_id INTEGER, src_origin TEXT)")
                con.execute("CREATE TABLE fact_confirmations (fact_id INTEGER)")
                con.commit()
                con.close()
                said = self.check(path)
                self.assertEqual(os.listdir(tmp), [name])
                self.assertIn("keeps origins and confirmations", said)


if __name__ == "__main__":
    unittest.main()
