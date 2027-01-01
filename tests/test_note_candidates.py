"""The night says how many pitfalls wait to become notes (the hermes-field-notes plugin).

Requirements, in the words of the owner:
- I switched it on: when I am told of the night anyway, one line says how many pitfalls I marked wait for me. The same
  number is not repeated night after night: again when more wait, or after a week, or if nobody answered that night;
- a number and nothing else: the report may go to a group, and a pitfall may name a person or an address. Whatever the
  notes plugin prints, no word of it stays in the report, the diary or the dream's files;
- it is no work: a night with nothing else does not wake the agent for it;
- not switched on, no such plugin, an older one, one that hangs or answers nonsense: the night is as it always was;
- with a small local model (apply mode) I see the line too, once.

`hermes` is a stand-in in a process of its own (`<home>/hermes-agent/hermes_cli/main.py`).
"""

import contextlib
import io
import json
import os
import sqlite3
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from test_dream import DreamFixture, dream, precheck  # noqa: E402
import test_ops_apply as apply_mode  # noqa: E402

WORD = "Zanzibar"  # of a marked paragraph
GOOD = '{"schema_version": 1, "candidates": 3}'


class NotesNight(DreamFixture):
    def setUp(self):
        super().setUp()
        old = dream.SETTINGS.CONFIG
        self.addCleanup(setattr, dream.SETTINGS, "CONFIG", old)
        self.switch(True)
        # The stand-in is rewritten within one second and keeps its size: Python would run the cached old one.
        no_cache = mock.patch.dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        no_cache.start()
        self.addCleanup(no_cache.stop)
        path = os.environ["PATH"]  # a real `hermes` of this machine must not answer for the stand-in
        self.addCleanup(os.environ.__setitem__, "PATH", path)
        os.environ["PATH"] = os.pathsep.join(d for d in path.split(os.pathsep) if not any(
            os.path.exists(os.path.join(d, "hermes" + ext)) for ext in ("", ".exe", ".cmd", ".bat")))

    def switch(self, on):
        dream.SETTINGS.CONFIG = dict(dream.SETTINGS.CONFIG, note_candidates={"enabled": on})

    def hermes(self, out, code=0, sleep=0, core=None):
        """A `hermes` that checks how it was asked, prints *out* and something on stderr, and ends with *code*."""
        main = (core or self.home / "hermes-agent") / "hermes_cli" / "main.py"
        main.parent.mkdir(parents=True, exist_ok=True)
        (main.parent / "__init__.py").touch()
        main.write_text(
            "import os, subprocess, sys, time\n"
            "home = os.environ['HERMES_HOME']\n"
            "with open(os.path.join(home, 'asked.txt'), 'a') as f: f.write(' '.join(sys.argv[1:]).replace(home, 'HOME') + '\\n')\n"
            "assert sys.stdin.read() == ''\n"
            f"sys.stderr.write({f'error near {WORD}'!r})\n"
            f"sys.stdout.buffer.write({out!r}.encode('utf-8')); sys.stdout.flush()\n"
            f"if {sleep}: subprocess.call([sys.executable, '-c', 'import time; time.sleep({sleep})'])\n"
            f"sys.exit({code})\n", encoding="utf-8")

    def asked(self):
        path = self.home / "asked.txt"
        return path.read_text().splitlines() if path.is_file() else []

    def test_the_number_is_given_and_does_not_wake_the_agent(self):
        self.hermes("Hermes 9.9 is available\n" + GOOD + "\n")
        result = self.run_dream()
        self.assertEqual(result["note_candidates"], 3)
        self.assertEqual(self.asked(), ["-p default field-notes candidates --home HOME"])
        self.assertIsNone(precheck.compact_payload(result), "a night with nothing else stays silent")
        busy = dict(result, alerts=[{"kind": "x"}], stats=dict(result["stats"], alerts=1))
        self.assertEqual(precheck.compact_payload(busy)["note_candidates"], 3)

    def test_switched_off_nothing_is_asked_and_the_night_is_as_it_was(self):
        self.hermes(GOOD)
        for off in ({"enabled": False}, {}, None, {"enabled": "true"}):
            with self.subTest(off):
                dream.SETTINGS.CONFIG = dict(dream.SETTINGS.CONFIG, note_candidates=off)
                result = self.run_dream()
                self.assertNotIn("note_candidates", result)
                woken = dict(result, stats=dict(result["stats"], alerts=1))
                self.assertNotIn("note_candidates", precheck.compact_payload(woken))  # nor in the prompt
        self.assertEqual(self.asked(), [])
        self.assertEqual(dream.DEFAULT_CONFIG["note_candidates"], {"enabled": False})

    def test_no_answer_leaves_the_night_as_it_was(self):
        def whole():
            result = self.run_dream()
            return json.dumps({k: v for k, v in result.items() if k != "generated_at"}, ensure_ascii=False, sort_keys=True)
        self.switch(False)
        plain = whole()
        self.switch(True)
        self.assertEqual(whole(), plain, "no Hermes to ask")
        cases = {"an older plugin": ("usage: hermes field-notes", 2), "another profile": ("", 1), "nothing": ("", 0),
                 "a good answer of a failed command": (GOOD, 1), "words": (WORD, 0), "a list": ("[3]", 0),
                 "another version": (GOOD.replace("1", "2", 1), 0), "true": (GOOD.replace("3", "true"), 0),
                 "a text": (GOOD.replace("3", f'"{WORD}"'), 0), "below zero": (GOOD.replace("3", "-3"), 0),
                 "none wait": (GOOD.replace("3", "0"), 0)}
        for name, (out, code) in cases.items():
            with self.subTest(name):
                self.hermes(out, code)
                self.assertEqual(whole(), plain)

    def test_a_hermes_that_hangs(self):
        """As the launcher does it on Windows: the process that hangs is a child of the one that was started."""
        self.hermes(GOOD, sleep=40)
        started = time.monotonic()
        with mock.patch.object(dream, "NOTES_TIMEOUT_SEC", 3):
            self.assertNotIn("note_candidates", self.run_dream())
        self.assertLess(time.monotonic() - started, 25)
        self.assertEqual(len(self.asked()), 1)

    def test_a_profile_asks_for_itself(self):
        work = self.home / "profiles" / "work"
        work.mkdir(parents=True)
        self.hermes(GOOD)
        self.assertEqual(dream.note_candidates(str(work)), 3)
        self.assertEqual((work / "asked.txt").read_text().splitlines(), ["field-notes candidates --home HOME"])
        self.assertEqual(self.asked(), [])

    # -- how often --------------------------------------------------------------------------------------------------

    def night(self, day, waiting, ack=True):
        """What the pass of day *day* says while *waiting* pitfalls wait; with *ack* an agent turn answers it."""
        self.hermes(GOOD.replace("3", str(waiting)))
        moment = self.t0 + timedelta(days=day)
        with mock.patch.object(dream, "_now", lambda: moment):
            result = self.run_dream(seen_state=str(self.seen), ack=False)
        if ack:
            sid = f"cron_{result['generated_at']}"
            with contextlib.closing(sqlite3.connect(self.home / "state.db")) as con:
                con.execute("insert into sessions (id, source) values (?, 'cron')", (sid,))
                prompt = 'skill text… {"note":"…","generated_at":"' + result["generated_at"] + '","stats":{}}'
                for role, text, after in (("user", prompt, 0), ("assistant", "Done.", 30)):
                    con.execute("insert into messages (session_id, role, content, timestamp) values (?,?,?,?)",
                                (sid, role, text, moment.timestamp() + after))
                con.commit()
        return result.get("note_candidates")

    def nights(self, *nights):
        self.t0 = datetime.now(timezone.utc).replace(microsecond=0)
        self.seen = self.home / "cache" / "seen.json"
        self.seen.parent.mkdir(exist_ok=True)
        self.seen.unlink(missing_ok=True)
        return [self.night(*night) for night in nights]

    def test_said_again_when_more_wait_or_after_a_week(self):
        self.assertEqual(self.nights((0, 3), (1, 3), (2, 4), (8, 4), (9, 4), (10, 4)), [3, None, 4, None, 4, None])

    def test_answered_ones_are_no_news_but_the_next_one_is(self):
        self.assertEqual(self.nights((0, 3), (1, 1), (2, 2), (3, 0), (4, 1)), [3, None, 2, None, 1])

    def test_a_night_nobody_answered_is_said_again(self):
        self.assertEqual(self.nights((0, 3, False), (1, 3), (2, 3)), [3, 3, None])

    def test_a_failure_in_between_is_not_taken_for_none(self):
        self.nights((0, 3))
        self.hermes("", 1)
        with mock.patch.object(dream, "_now", lambda: self.t0 + timedelta(days=1)):
            self.run_dream(seen_state=str(self.seen))
        self.assertIsNone(self.night(2, 3))

    def test_no_word_of_it_stays(self):
        self.hermes(f'{WORD}\n{{"schema_version": 1, "candidates": 3, "text": "{WORD}"}}\n')
        self.seen = self.home / "cache" / "seen.json"
        self.seen.parent.mkdir()
        result = self.run_dream(seen_state=str(self.seen))
        self.assertEqual(result["note_candidates"], 3)
        self.assertNotIn(WORD, json.dumps(result, ensure_ascii=False))
        for path in Path(self.home).rglob("*"):
            if path.is_file() and path.name != "main.py" and path.suffix != ".pyc":
                self.assertNotIn(WORD.encode(), path.read_bytes(), path)


class ApplyNight(unittest.TestCase):
    """Apply mode: the night's short prompt knows nothing of the number, the gate prints it."""

    def setUp(self):
        self.nights = next(cls for cls in vars(apply_mode).values() if isinstance(cls, type) and hasattr(cls, "ready_calls"))()
        self.nights.setUp()
        self.addCleanup(self.nights.doCleanups)
        self.addCleanup(self.nights.tearDown)

    def test_said_once_a_night(self):
        self.nights.night(note_candidates=3)
        said = self.nights.apply()
        self.assertEqual(said.count("✍️"), 1)
        self.assertIn("✍️ 3 pitfall(s) wait to become notes: say «pitfalls» («грабли»)", said)
        self.assertNotIn("✍️", self.nights.apply())
        self.nights.night(session="the same prompt, run again", note_candidates=3)
        self.assertNotIn("✍️", self.nights.apply())

    def test_not_said(self):
        for name, kw in (("nothing waits", {}), ("nonsense", {"note_candidates": "3"}), ("true", {"note_candidates": True}),
                         ("the night did not answer: the next one says it", {"answer": None, "note_candidates": 3})):
            with self.subTest(name):
                self.nights.night(**kw)
                self.assertNotIn("✍️", self.nights.apply())

    def test_a_dry_run_says_it_and_leaves_it_to_be_said(self):
        self.nights.night(note_candidates=3)
        self.assertIn("✍️ 3", self.nights.apply(None, "--dry-run"))
        self.assertIn("✍️ 3", self.nights.apply())

    def test_a_ledger_that_cannot_be_written_is_no_line_every_quarter_of_an_hour(self):
        self.nights.night(note_candidates=3)
        with mock.patch.object(apply_mode.da, "_save_ledger", lambda *a: False), contextlib.redirect_stdout(io.StringIO()):
            self.assertNotIn("✍️", self.nights.apply())


if __name__ == "__main__":
    unittest.main()
