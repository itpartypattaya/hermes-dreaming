"""3.9.3: a finite `hermes chat -q` / `-Q` / `-z` run is a script's prompt, not a person.

Since Hermes v0.22.4 the core stores such runs under the session source `oneshot`, not `cli`
(`gateway/session_policy.py`: `tool` and `oneshot` keep their own stored label "so human pickers hide
them"). The README told an install whose scripts drive the agent to list `cli` in `untrusted_sources`;
an install that did (one nightly "summarize this git diff" prompt, no chat) had its emerging themes made
of that prompt's words every night from the day it updated the core: `diff, index, по-русски, маркерами…`
×17 by the end of a month, and the same rows corroborated facts and counted toward the extraction gate.

Requirements:
- A `oneshot` session's rows never reach the dream — whatever `untrusted_sources` lists, as `cron`,
  `subagent` and `tool` before it: not as corroboration, not in emerging themes, not in the extraction
  gate (all three read `load_messages`).
- A person's session without a chat (an interactive CLI, stored as `cli` or `local`) is still read as
  `trust_sessions_without_chat` says, and a person's chat as before: the change takes away one label only.
"""
import os
import sqlite3
import tempfile
import time
import unittest

from test_dream import dream  # noqa: E402

DAY = 86400
PROMPT = ("Briefly, in plain words: what was changed or created in these edits and why. 1-3 bullet points, "
          "no code. The edits (git diff):\n"
          "diff --git a/cron/jobs.json b/cron/jobs.json\nindex 3f2a1c0..9b7e4d2 100644\n"
          "--- a/cron/jobs.json\n+++ b/cron/jobs.json\n@@ -12,7 +12,7 @@\n"
          '-      "enabled": true,\n+      "enabled": false,\n       "context_from": null,\n')
PERSON = ["Mira moved her swimming lessons to Thursday, same pool",
          "The plumber comes on Friday morning, keep the gate open",
          "Swimming on Thursday is cancelled, the coach is ill"]


class OneshotSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "state.db")
        con = sqlite3.connect(self.db)
        con.execute("create table sessions (id text primary key, source text, user_id text,"
                    " chat_type text, chat_id text, thread_id text)")
        con.execute("create table messages (id integer primary key autoincrement, session_id text, role text,"
                    " content text, timestamp real, observed integer default 0, active integer default 1,"
                    " compacted integer default 0)")
        now = time.time()
        # One summary run a night for 16 nights, as a nightly sync script makes them: role=user, no chat.
        for n in range(16):
            self._say(con, f"local-sync-{n}", "oneshot", PROMPT, now - n * DAY - 600)
        # A person: a private chat, a trusted group, and a terminal session without a chat.
        self._say(con, "tg-dm", "telegram", PERSON[0], now - DAY, "dm", "1001")
        self._say(con, "tg-group", "telegram", PERSON[1], now - 2 * DAY, "group", "-100777")
        self._say(con, "local-repl", "local", PERSON[2], now - 3 * DAY)
        con.commit()
        con.close()
        self._cfg = dream.SETTINGS.CONFIG

    def tearDown(self):
        dream.configure(self._cfg)
        self.tmp.cleanup()

    @staticmethod
    def _say(con, sid, source, text, ts, chat_type=None, chat_id=None):
        con.execute("insert into sessions values (?,?,?,?,?,?)", (sid, source, "1001", chat_type, chat_id, None))
        con.execute("insert into messages (session_id, role, content, timestamp) values (?,?,?,?)",
                    (sid, "user", text, ts))
        con.execute("insert into messages (session_id, role, content, timestamp) values (?,?,?,?)",
                    (sid, "assistant", "• Turned off a job that already ran.", ts + 20))

    def _configure(self, **extra):
        dream.configure(dream._deep_merge(dream.DEFAULT_CONFIG,
                                          dict({"trusted_chat_ids": ["-100777"], "timezone": "UTC"}, **extra)))

    def test_a_oneshot_run_is_never_speech_whatever_the_list(self):
        for listed in (None, [], ["cron"], ["cli"]):
            with self.subTest(untrusted_sources=listed):
                self._configure(**({} if listed is None else {"untrusted_sources": listed}))
                messages = dream.load_messages(self.db, 60)
                self.assertEqual(sorted(m["content"] for m in messages), sorted(PERSON),
                                 "the dream reads as speech something else than the person")
                themes = {t["theme"] for t in dream.extract_themes(messages, 14)}
                self.assertFalse(themes & {"diff", "index", "enabled", "edits", "bullet", "context_from"}, themes)

    def test_a_person_without_a_chat_is_still_read_as_configured(self):
        self._configure(trust_sessions_without_chat=False)
        self.assertEqual(sorted(m["content"] for m in dream.load_messages(self.db, 60)), sorted(PERSON[:2]))
        self.assertTrue(dream._trusted_message("telegram", "dm", "1001"))


if __name__ == "__main__":
    unittest.main()
