"""Tests of the forget sweep (holographic >= 0.8.0): `dream.py --forget-sweep`, the gate
dream-forget-sweep.py, [#id] tags in the diary and the `fact_history` flag.

The store follows the 0.8.0 schema as far as the dream reads it: `facts`, `fact_versions` (only
that it exists) and `forgotten` (tombstones: id and time, no text). Fixtures are Russian on purpose.

Run:  python -m unittest discover -s tests   (from the skill directory)
"""

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
from pathlib import Path


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


_HERE = Path(__file__).resolve().parents[1]
ROOT = _HERE / "skills" / "dreaming" if (_HERE / "skills" / "dreaming" / "SKILL.md").is_file() else _HERE
dream = _load("dream", ROOT / "scripts/dream.py")

KEPT = "Ольга ходит на плавание по вторникам и четвергам после работы"
FORGOTTEN_OLD = ("Виктор хранит запасной ключ от велосипеда у соседа Игоря на третьем этаже "
                 "дома у старого парка")
FORGOTTEN_NEW = "Ольга не любит острую еду и всегда просит без перца в кафе"


class SweepFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        for d in ("memories", "cache", "cron/output/job-dream", "cron/output/job-other"):
            (self.home / d).mkdir(parents=True)
        self.db = self.home / "memory_store.db"
        con = sqlite3.connect(self.db)
        con.executescript(
            "create table facts (fact_id integer primary key autoincrement, content text unique,"
            " category text default 'general', tags text default '', trust_score real default 0.5,"
            " retrieval_count integer default 0, helpful_count integer default 0,"
            " created_at timestamp default current_timestamp, updated_at timestamp default current_timestamp);"
            "create table fact_versions (version_id integer primary key, fact_id integer, seq integer,"
            " content text, status text);"
            "create table forgotten (fact_id integer primary key, forgotten_at text, digests text);"
            "create table meta (key text primary key, value text);"
            "insert into meta values ('history_schema', '1');")
        for text in (KEPT, FORGOTTEN_OLD, FORGOTTEN_NEW):
            con.execute("insert into facts (content) values (?)", (text,))
        con.commit()
        con.close()
        self._old = (dream.HOME, dream.SETTINGS.CONFIG)
        dream.HOME = str(self.home)
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
            {"id": "job-dream", "script": "dream-precheck.py"},
            {"id": "job-other", "script": "kid-reminder.py"}]}), encoding="utf-8")

    def tearDown(self):
        dream.HOME, dream.SETTINGS.CONFIG = self._old
        self.tmp.cleanup()

    def path(self, rel):
        return self.home / rel

    def forget(self, *ids):
        con = sqlite3.connect(self.db)
        for i in ids:
            con.execute("delete from facts where fact_id = ?", (i,))
            con.execute("insert into forgotten values (?, '2026-10-12 12:00:00', '[]')", (i,))
        con.commit()
        con.close()

    def seed_copies(self):
        """What the dream copied while facts 2 and 3 still existed: the diary (old untagged lines and new
        tagged ones), its archive, the payload, the reject list, the cooldowns, the cron logs."""
        fp = dream._fact_fingerprint
        diary = "\n".join([
            "## Сон 2026-09-01",
            f"- (0.71, mentions 4/3d) {FORGOTTEN_OLD[:85]}",  # before 2.4.0: no tag
            f"- {KEPT[:85]}",
            f"**Facts never used (2):** {FORGOTTEN_OLD[:45]}; {KEPT[:45]}",
            "",
            "## Сон 2026-10-01",
            f"- {FORGOTTEN_NEW[:85]} [#3]",
            f"**Possible updates of existing entries (2):** {KEPT[:45]} [#1]; {FORGOTTEN_NEW[:45]} [#3]",
            f"**Facts never used (1):** {FORGOTTEN_NEW[:45]} [#3]",
            "",
        ])
        self.path("memories/DREAMS.md").write_text(diary, encoding="utf-8")
        self.path("memories/DREAMS.md.archive.md").write_text(
            f"## Сон 2026-07-01\n- {FORGOTTEN_OLD[:85]}\n- {KEPT[:85]}\n", encoding="utf-8")
        payload = {"promotions": [{"fact_id": 2, "content": FORGOTTEN_OLD,
                                   "duplicates": [{"fact_id": 3, "content": FORGOTTEN_NEW}]},
                                  {"fact_id": 1, "content": KEPT}],
                   "fact_decays": [{"fact_id": "3", "content": FORGOTTEN_NEW}], "stats": {"facts": 3}}
        self.path("cache/dream.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        rejected = {fp(FORGOTTEN_OLD): {"fact_id": "2", "content": FORGOTTEN_OLD, "fingerprint": fp(FORGOTTEN_OLD)},
                    fp(FORGOTTEN_NEW): {"fact_id": None, "content": None, "fingerprint": fp(FORGOTTEN_NEW)},
                    fp(KEPT): {"fact_id": "1", "content": KEPT, "fingerprint": fp(KEPT)}}
        self.path("cache/dream-rejected.json").write_text(json.dumps(rejected, ensure_ascii=False), encoding="utf-8")
        seen = {"new_facts": {fp(FORGOTTEN_OLD): {"at": "2026-10-01T00:00:00+00:00", "fact_id": 2},
                              fp(KEPT): {"at": "2026-10-01T00:00:00+00:00", "fact_id": 1}},
                "conflicts": {fp(FORGOTTEN_NEW): {"at": "2026-10-01T00:00:00+00:00", "fact_id": None}},
                "_pending": {"generated_at": "x", "seen": {"new_facts": [fp(FORGOTTEN_OLD), fp(KEPT)]}}}
        self.path("cache/dream-seen.json").write_text(json.dumps(seen), encoding="utf-8")
        self.path("cron/output/job-dream/2026-10-01_03-00.md").write_text(
            'prompt {"promotions":[{"fact_id":2,"content":"…"}]}', encoding="utf-8")
        self.path("cron/output/job-dream/2026-10-02_03-00.md").write_text(
            'prompt {"promotions":[{"fact_id":1,"content":"…"}]}', encoding="utf-8")
        self.path("cron/output/job-other/2026-10-01.md").write_text('{"fact_id": 2}', encoding="utf-8")

    def _no_trace_of(self, text):
        """No file left under the home holds any 20-character piece of `text`."""
        pieces = {text[i:i + 20] for i in range(0, len(text) - 20, 5)}
        for p in self.home.rglob("*"):
            if p.is_file() and p.suffix != ".db":
                body = p.read_text(encoding="utf-8", errors="replace")
                found = [piece for piece in pieces if piece in body]
                self.assertEqual(found, [], f"{p.relative_to(self.home)} still holds the forgotten fact")


class ForgetSweep(SweepFixture):
    def test_a_jobs_file_that_cannot_be_read_is_an_error_not_a_clean_sweep(self):
        """3.3.2 (A3): a broken `cron/jobs.json` read as "no dream jobs" — the logs were never looked at, a forgotten
        fact stayed in them, and the sweep reported success. It is an error now; the next sweep after the file is
        whole again cleans the log."""
        log = self.path("cron/output/job-dream/2026-10-01_03-00.md")
        log.write_text('prompt {"promotions":[{"fact_id":2,"content":"…"}]}', encoding="utf-8")
        jobs = self.path("cron/jobs.json")
        good = jobs.read_text(encoding="utf-8")
        self.forget(2)
        for broken in (good[: len(good) // 2], '{"jobs": {"job-dream": {}}}', "[]"):
            with self.subTest(broken=broken[:30]):
                jobs.write_text(broken, encoding="utf-8")
                summary = dream.forget_sweep(db=str(self.db))
                self.assertTrue(any("jobs.json" in e for e in summary["errors"]), summary["errors"])
                self.assertTrue(log.exists())
                self.assertEqual(jobs.read_text(encoding="utf-8"), broken, "Hermes' file is never touched")
        jobs.write_text(good, encoding="utf-8")
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["errors"], [])
        self.assertFalse(log.exists())

    def test_no_jobs_file_at_all_is_a_home_without_cron(self):
        self.path("cron/jobs.json").unlink()
        self.forget(2)
        self.assertEqual(dream.forget_sweep(db=str(self.db))["errors"], [])

    def test_set_aside_copies_lose_a_forgotten_fact_even_cut_mid_text(self):
        """Codex review of the 2.9.9 changes: a broken state file is moved aside whole to `<file>.corrupt-<time>`,
        and the sweep cleaned only the live names — a forgotten fact stayed there for good while the sweep reported
        success. A file broken by a write cut short is cut anywhere, the fact's text included: the copy below holds a
        fragment of it with no id, no closing quote and no fingerprint."""
        dream.forget_sweep(db=str(self.db))  # the diary index, while the facts exist
        cache = self.home / "cache"
        cut = json.dumps({"k": {"fact_id": None, "content": FORGOTTEN_OLD}}, ensure_ascii=False)
        cut = cut[:cut.index(FORGOTTEN_OLD) + 50]                      # cut in the middle of the fact's text
        (cache / "dream-rejected.json").write_text(cut, encoding="utf-8")   # broken live: the sweep sets it aside
        (cache / "dream.json.corrupt-20261001T030000Z").write_text(cut, encoding="utf-8")
        (cache / "dream-seen.json.corrupt-20261002T030000Z").write_text(
            '{"new_facts": {"x": {"fact_id": 2, "at": "2026-10-0', encoding="utf-8")
        self.forget(2)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["errors"], [])
        self._no_trace_of(FORGOTTEN_OLD)
        self.assertEqual(sorted(p.name for p in cache.iterdir() if ".corrupt-" in p.name), [])

    def test_later_runs_delete_a_copy_that_mentions_a_forgotten_fact(self):
        """After the first sweep of a tombstone, a copy set aside later is judged by what it holds: one that names
        the forgotten fact goes, one of the kept facts stays as evidence of what broke."""
        dream.forget_sweep(db=str(self.db))
        self.forget(2)
        dream.forget_sweep(db=str(self.db))                            # the tombstone is swept
        cache = self.home / "cache"
        by_id = cache / "dream.json.corrupt-20261020T030000Z"
        by_id.write_text('{"promotions": [{"fact_id": 2, "content": "', encoding="utf-8")
        by_text = cache / "dream-seen.json.corrupt-20261020T030000Z"
        by_text.write_text(json.dumps({"x": FORGOTTEN_OLD}, ensure_ascii=False)[:-1], encoding="utf-8")
        kept = cache / "dream-rejected.json.corrupt-20261020T030000Z"
        kept.write_text(json.dumps({"k": {"fact_id": "1", "content": KEPT}}, ensure_ascii=False)[:-1],
                        encoding="utf-8")
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["errors"], [])
        self.assertFalse(by_id.exists())
        self.assertFalse(by_text.exists())
        self.assertTrue(kept.exists())

    def test_a_copy_that_cannot_be_deleted_fails_the_sweep_and_is_deleted_next_time(self):
        """What could not be cleaned must not read as success: the gate fails and runs again, and the next run still
        deletes the copy — although it holds only a fragment of the fact, with no id, and the tombstone itself was
        recorded as swept on the failed run."""
        dream.forget_sweep(db=str(self.db))
        copy = self.home / "cache" / "dream.json.corrupt-20261001T030000Z"
        copy.write_text('{"promotions": [{"content": "' + FORGOTTEN_OLD[:40], encoding="utf-8")
        self.forget(2)
        from unittest import mock
        real_remove = os.remove

        def refuse(path, *a, **kw):
            if ".corrupt-" in str(path):
                raise PermissionError(13, "Permission denied", str(path))
            return real_remove(path, *a, **kw)
        with mock.patch("os.remove", side_effect=refuse):
            summary = dream.forget_sweep(db=str(self.db))
        self.assertTrue(any(".corrupt-" in e for e in summary["errors"]), summary["errors"])
        self.assertTrue(copy.exists())
        summary = dream.forget_sweep(db=str(self.db))   # the gate's next tick
        self.assertEqual(summary["errors"], [])
        self.assertFalse(copy.exists())
        self._no_trace_of(FORGOTTEN_OLD)

    def test_sweep_removes_every_copy_and_keeps_the_rest(self):
        dream.forget_sweep(db=str(self.db))  # while the facts exist: the diary index
        index = json.loads(self.path("cache/dream-diary-index.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(index), ["1", "2", "3"])
        self.seed_copies()
        self.forget(2, 3)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["swept"], 2)

        diary = self.path("memories/DREAMS.md").read_text(encoding="utf-8")
        archive = self.path("memories/DREAMS.md.archive.md").read_text(encoding="utf-8")
        for text in (diary, archive):
            self.assertNotIn(FORGOTTEN_OLD[:30], text)
            self.assertNotIn(FORGOTTEN_NEW[:30], text)
            self.assertIn(KEPT[:30], text)
        self.assertIn(f"**Possible updates of existing entries (2):** {KEPT[:45]} [#1]", diary)
        self.assertIn(f"**Facts never used (2):** {KEPT[:45]}", diary)
        self.assertNotIn("**Facts never used (1):**", diary)  # the list is empty: no line

        payload = json.loads(self.path("cache/dream.json").read_text(encoding="utf-8"))
        self.assertEqual([p["fact_id"] for p in payload["promotions"]], [1])
        self.assertEqual(payload["fact_decays"], [])
        rejected = json.loads(self.path("cache/dream-rejected.json").read_text(encoding="utf-8"))
        self.assertEqual(list(rejected), [dream._fact_fingerprint(KEPT)])
        seen = json.loads(self.path("cache/dream-seen.json").read_text(encoding="utf-8"))
        self.assertEqual(list(seen["new_facts"]), [dream._fact_fingerprint(KEPT)])
        self.assertEqual(seen["conflicts"], {})
        self.assertEqual(seen["_pending"]["seen"]["new_facts"], [dream._fact_fingerprint(KEPT)])

        self.assertEqual(sorted(os.listdir(self.path("cron/output/job-dream"))), ["2026-10-02_03-00.md"])
        self.assertEqual(os.listdir(self.path("cron/output/job-other")), ["2026-10-01.md"])  # other jobs' logs are left alone
        index = json.loads(self.path("cache/dream-diary-index.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(index), ["1"])
        # the hashes moved to the sweep state: the owner of a diary backup cleans it with them
        moved = dream.forgotten_diary_index([2, 3])
        self.assertEqual(moved["2"]["previews"], dream._preview_hashes(FORGOTTEN_OLD))
        backup = "\n".join([f"- {FORGOTTEN_OLD[:85]}", f"- {KEPT[:85]}"])
        self.assertEqual(dream.scrub_diary_text(backup, ["2"], moved)[0], f"- {KEPT[:85]}")

        before = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file() and p.suffix in (".md", ".json")}
        again = dream.forget_sweep(db=str(self.db))
        self.assertEqual(again["swept"], 0)
        after = {p: p.read_bytes() for p in self.home.rglob("*") if p.is_file() and p.suffix in (".md", ".json")}
        self.assertEqual(before, after)

    def test_review_cases_payload_diary_formats_retries(self):
        """Review findings: diary text inside the payload, an untagged one-item list, "; " inside a fact,
        a log that could not be deleted (retried), a copy written back after the sweep."""
        dream.forget_sweep(db=str(self.db))
        semi = "Игорь любит чай; кофе не пьёт совсем после обеда"
        con = sqlite3.connect(self.db)
        con.execute("insert into facts (content) values (?)", (semi,))  # fact 4
        con.commit()
        con.close()
        dream.forget_sweep(db=str(self.db))
        legacy = "\n".join([
            "## Сон 2026-09-01",
            f"**Facts never used (1):** {FORGOTTEN_OLD[:45]}",  # one item, no tag, no "; "
            f"**Facts never used (2):** {semi[:45]}; {KEPT[:45]}",  # "; " inside the fact itself
            f"- {FORGOTTEN_NEW[:85]}",
            ""])
        self.path("memories/DREAMS.md").write_text(legacy, encoding="utf-8")
        payload = {"diary": legacy, "stats": {"facts": 4}}
        self.path("cache/dream.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        log = self.path("cron/output/job-dream/locked.md")
        log.write_text('{"fact_id": 2}', encoding="utf-8")
        self.forget(2, 3, 4)
        real_remove = os.remove

        def refuse(path):
            if str(path).endswith("locked.md"):
                raise PermissionError("busy")
            return real_remove(path)

        dream.os.remove = refuse
        try:
            first = dream.forget_sweep(db=str(self.db))
        finally:
            dream.os.remove = real_remove
        self.assertTrue(first["errors"])
        diary = self.path("memories/DREAMS.md").read_text(encoding="utf-8")
        payload = json.loads(self.path("cache/dream.json").read_text(encoding="utf-8"))
        for text in (diary, payload["diary"]):
            for gone in (FORGOTTEN_OLD[:30], FORGOTTEN_NEW[:30], "Игорь любит чай", "кофе не пьёт"):
                self.assertNotIn(gone, text)
            self.assertIn(KEPT[:30], text)
        second = dream.forget_sweep(db=str(self.db))  # the retry deletes the log now
        self.assertEqual((second["errors"], second["cron_logs"]), ([], 1))
        self.assertFalse(log.exists())
        # a pass that loaded the fact before the forget wrote the line back: the next run finds it
        with open(self.path("memories/DREAMS.md"), "a", encoding="utf-8") as f:
            f.write(f"- {FORGOTTEN_NEW[:85]} [#3]\n")
        self.assertEqual(dream.forget_sweep(db=str(self.db))["diary_lines"], 1)

    def test_result_is_scrubbed_before_it_is_published(self):
        """A fact forgotten while the pass ran never reaches its output."""
        self.forget(3)
        old = os.environ.get("DREAM_FACT_STORE")
        os.environ["DREAM_FACT_STORE"] = str(self.db)
        try:
            result = {"promotions": [{"fact_id": 3, "content": FORGOTTEN_NEW}, {"fact_id": 1, "content": KEPT}],
                       "diary": f"- {FORGOTTEN_NEW[:85]} [#3]\n- {KEPT[:85]} [#1]"}
            self.assertEqual(dream.scrub_result(result), 2)
        finally:
            if old is None:
                os.environ.pop("DREAM_FACT_STORE")
            else:
                os.environ["DREAM_FACT_STORE"] = old
        self.assertEqual([p["fact_id"] for p in result["promotions"]], [1])
        self.assertNotIn(FORGOTTEN_NEW[:30], result["diary"])

    def test_new_items_keep_one_line_and_unambiguous_lists(self):
        diary = dream.build_diary(14, 1, 0, [], [{"fact_id": 5, "content": "Чай; кофе\nи сок"}], [], [])
        self.assertIn("Чай, кофе и сок [#5]", diary)

    def test_new_diary_lines_carry_the_fact_id(self):
        diary = dream.build_diary(14, 2, 0, [{"fact_id": 7, "content": "Факт", "score": 0.7,
                                               "meta": {"mentions": 3, "ref_days": 2}}],
                                  [{"fact_id": 8, "content": "Другой факт"}], [], [],
                                  conflicts=[{"fact_id": 9, "content": "Третий"}])
        self.assertIn("Факт [#7]", diary)
        self.assertIn("Другой факт [#8]", diary)
        self.assertIn("Третий [#9]", diary)

    def test_fact_history_flag_and_old_stores(self):
        self.assertTrue(dream.fact_history_supported(str(self.db)))
        con = sqlite3.connect(self.db)
        con.execute("delete from meta")  # tables exist, the migration has not finished
        con.commit()
        con.close()
        self.assertFalse(dream.fact_history_supported(str(self.db)))
        old = self.home / "old.db"
        con = sqlite3.connect(old)
        con.execute("create table facts (fact_id integer primary key, content text)")
        con.commit()
        con.close()
        self.assertFalse(dream.fact_history_supported(str(old)))
        self.assertEqual(dream.load_forgotten(str(old)), {})

    def test_cli_and_the_no_agent_gate(self):
        env = dict(os.environ, HERMES_HOME=str(self.home), DREAM_SCRIPT=str(ROOT / "scripts" / "dream.py"),
                   DREAM_FACT_STORE=str(self.db), DREAM_FACT_SOURCE="holographic")
        (self.home / "dreaming.json").write_text(json.dumps({"fact_source": "holographic",
                                                             "fact_store_path": str(self.db)}), encoding="utf-8")
        gate = [sys.executable, str(ROOT / "scripts" / "dream-forget-sweep.py")]
        quiet = subprocess.run(gate, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual((quiet.returncode, quiet.stdout), (0, ""), quiet.stderr)
        self.seed_copies()
        self.forget(2)
        loud = subprocess.run(gate, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(loud.returncode, 0, loud.stderr)
        self.assertIn("Forgotten facts cleaned", loud.stdout)
        self.assertNotIn(FORGOTTEN_OLD[:20], loud.stdout)
        cli = subprocess.run([sys.executable, str(ROOT / "scripts" / "dream.py"), "--hermes-home", str(self.home),
                              "--forget-sweep"], env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(json.loads(cli.stdout)["swept"], 0)

    def test_gate_does_not_wait_for_a_running_pass(self):
        env = dict(os.environ, HERMES_HOME=str(self.home), DREAM_SCRIPT=str(ROOT / "scripts" / "dream.py"),
                   DREAM_FACT_STORE=str(self.db), DREAM_FACT_SOURCE="holographic")
        self.seed_copies()
        self.forget(2)
        with dream._sweep_lock(str(self.home)) as held:
            self.assertTrue(held)
            gate = subprocess.run([sys.executable, str(ROOT / "scripts" / "dream-forget-sweep.py")], env=env,
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
            cli = subprocess.run([sys.executable, str(ROOT / "scripts" / "dream.py"), "--hermes-home",
                                  str(self.home), "--forget-sweep"], env=env, capture_output=True, text=True,
                                 encoding="utf-8", timeout=60)
        self.assertEqual((gate.returncode, gate.stdout), (0, ""), gate.stderr)
        self.assertIn("skipped", json.loads(cli.stdout))
        self.assertIn(FORGOTTEN_OLD[:20], (self.home / "cache" / "dream.json").read_text(encoding="utf-8"))
        later = subprocess.run([sys.executable, str(ROOT / "scripts" / "dream-forget-sweep.py")], env=env,
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertIn("Forgotten facts cleaned", later.stdout)

    def test_a_rejection_given_while_the_pass_works_is_not_lost(self):
        """Review of 2027-01-01: Windows had no state lock. An answer recorded between a pass's read of a state file
        and its write was said to be saved, and the pass wrote the old file over it."""
        fp = dream._fact_fingerprint
        path = self.path("cache/dream-rejected.json")
        path.write_text(json.dumps({fp(KEPT): {"fact_id": "1", "content": KEPT}}, ensure_ascii=False), encoding="utf-8")
        with dream._sweep_lock(str(self.home)):
            read_by_the_pass = dream._load_state_file(str(path))
            answer = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "dream-reject.py"), "--hermes-home",
                                       str(self.home), "--content", FORGOTTEN_NEW], env=dict(os.environ, PYTHONUTF8="1"),
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(answer.wait)
            self.addCleanup(answer.kill)
            try:
                answer.wait(timeout=4)  # without a lock it is done in half a second
            except subprocess.TimeoutExpired:
                pass
            dream._write_private(str(path), json.dumps(read_by_the_pass, ensure_ascii=False))
        self.assertEqual(answer.wait(timeout=60), 0)
        self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))), {fp(KEPT), fp(FORGOTTEN_NEW)})

    # Full Codex review of 2.7.2 (2026-10-14) -----------------------------------------------------
    def test_copies_without_their_own_id_are_found(self):
        """#4: the sweep knew facts by `fact_id` only. A memory entry written from the fact rode on — as
        another candidate's nearest entry and as a "still relevant?" question."""
        dream.forget_sweep(db=str(self.db))  # the index, while the facts exist
        payload = {"promotions": [{"fact_id": 1, "content": KEPT,
                                   "nearest_entry": {"entry": FORGOTTEN_NEW[:160], "full_entry": FORGOTTEN_NEW,
                                                     "old_text": FORGOTTEN_NEW}}],
                   "md_decays": [{"index": 3, "entry": FORGOTTEN_NEW}],
                   "conflicts": [{"fact_id": 1, "content": KEPT,
                                  "conflicts": [{"entry": f"Старое. {FORGOTTEN_NEW}"}]}]}
        self.path("cache/dream.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.forget(3)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["payload"], 3)
        text = self.path("cache/dream.json").read_text(encoding="utf-8")
        self.assertNotIn(FORGOTTEN_NEW[:30], text)
        payload = json.loads(text)
        self.assertEqual(payload["promotions"][0]["content"], KEPT, "the candidate itself stays")
        self.assertEqual(payload["promotions"][0]["nearest_entry"],
                         {"entry": dream.FORGOTTEN_COPY, "replace_unsafe": True}, "an anchor without its text is a blind replace")

    def test_an_item_carrying_a_forgotten_text_leaves_the_list(self):
        """Review of 2.7.4: a candidate whose own text is a forgotten fact stayed in `promotions` with a
        placeholder for its text, kept the gate open and offered "[removed: …]" for memory."""
        dream.forget_sweep(db=str(self.db))
        payload = {"promotions": [{"fact_id": 99, "content": FORGOTTEN_NEW}, {"fact_id": 1, "content": KEPT}],
                   "stats": {"promotions": 2}}
        self.path("cache/dream.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.forget(3)
        dream.forget_sweep(db=str(self.db))
        payload = json.loads(self.path("cache/dream.json").read_text(encoding="utf-8"))
        self.assertEqual([p["fact_id"] for p in payload["promotions"]], [1])

    def test_a_shared_beginning_does_not_take_a_kept_fact(self):
        """Codex review of 2.7.5: a forgotten and a kept fact sharing their first 85 characters took the kept
        one out of `promotions`, its own fact_id and a different ending notwithstanding. The full text's
        fingerprint decides now."""
        head = "Еженедельный отчёт команды по продажам и маркетингу отправлять каждую пятницу вечером "
        forgotten, kept = head + "в Telegram", head + "по email"
        hashes, prints = set(dream._preview_hashes(forgotten)), {dream._fact_fingerprint(forgotten)}
        node = {"promotions": [{"fact_id": 2, "content": kept}, {"fact_id": 7, "content": forgotten}],
                "trust_feedback": [{"fact_id": 8, "content": forgotten[:50],
                                    "fingerprint": dream._fact_fingerprint(forgotten)}],
                "md_decays": [{"entry": forgotten}]}
        self.assertEqual(dream._scrub_copies(node, hashes, prints), 3)
        self.assertEqual(node["promotions"], [{"fact_id": 2, "content": kept}])
        self.assertEqual(node["trust_feedback"], [])
        self.assertEqual(node["md_decays"], [{"entry": dream.FORGOTTEN_COPY}])

    def test_extraction_logs_are_found_old_and_new(self):
        """#5: `existing_facts` were bare strings, so an extraction log was never found by id."""
        dream.forget_sweep(db=str(self.db))
        (self.home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
            {"id": "job-dream", "script": "dream-precheck.py"},
            {"id": "job-extract", "script": "dream-extract-precheck.py"}]}), encoding="utf-8")
        folder = self.path("cron/output/job-extract")
        folder.mkdir(parents=True)
        legacy = {"existing_facts": [KEPT[:120], FORGOTTEN_NEW[:120]], "messages": [{"t": "x", "text": "y"}]}
        current = {"existing_facts": [{"fact_id": 1, "text": KEPT}, {"fact_id": 3, "text": FORGOTTEN_NEW}]}
        untouched = {"existing_facts": [KEPT[:120]]}
        for name, body in (("legacy.md", legacy), ("current.md", current), ("untouched.md", untouched)):
            (folder / name).write_text("prompt " + json.dumps(body, ensure_ascii=False), encoding="utf-8")
        self.forget(3)
        self.assertEqual(dream.forget_sweep(db=str(self.db))["cron_logs"], 2)
        self.assertEqual(os.listdir(folder), ["untouched.md"])

    def test_an_unreadable_store_is_an_error_not_a_clean_sweep(self):
        """#13: an unreadable shared store read as "nothing was forgotten" — the gate stayed silent."""
        self.db.write_bytes(b"not a database at all " * 20)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertTrue(summary["errors"])
        self.assertIn(str(self.db), summary["errors"][0])


class LossAlertsLoseAForgottenFact(unittest.TestCase):
    """3.8.7 keeps a memory-loss alert in the seen state (`_pending.loss_alerts`) until an agent turn answers it, and
    the alert names the lost entries by a preview — in `entries` and inside `message`. When the lost entry was a fact
    the human then asked to forget, the sweep left its text there (Codex review of PR #34), and in the payload's
    `alerts` too."""

    # The store, the home and the helpers of ForgetSweep, without running its tests a second time.
    setUp, tearDown = ForgetSweep.setUp, ForgetSweep.tearDown
    path, forget, _no_trace_of = ForgetSweep.path, ForgetSweep.forget, ForgetSweep._no_trace_of

    OTHERS = ["Лео живёт в Лиссабоне с весны", "Нина работает в школе учителем",
              "Ветка 30 для рабочих задач Лео", "Абонемент в зал стоит 1500 в месяц", "Кошку зовут Мурка"]

    def _loss_alert(self):
        mem = self.path("memories/MEMORY.md")
        snap = str(self.path("cache/dream-snapshot.json"))
        mem.write_text("\n§\n".join([FORGOTTEN_OLD] + self.OTHERS) + "\n", encoding="utf-8")
        self.assertEqual(dream.check_memory_loss(str(mem), snap), [])
        mem.write_text("\n§\n".join(self.OTHERS[:2]) + "\n", encoding="utf-8")  # the entry went with three others
        alerts = [a for a in dream.check_memory_loss(str(mem), snap) if a["kind"] == "memory_loss"]
        self.assertTrue(alerts)
        self.assertIn(FORGOTTEN_OLD[:40], json.dumps(alerts, ensure_ascii=False))  # the alert does name it
        return alerts

    def test_the_sweep_scrubs_carried_and_published_loss_alerts(self):
        dream.forget_sweep(db=str(self.db))  # the diary index, while the fact exists
        alerts = self._loss_alert()
        seen = {"_pending": {"generated_at": "2026-11-17T17:30:00+00:00", "seen": {}, "loss_alerts": alerts}}
        self.path("cache/dream-seen.json").write_text(json.dumps(seen, ensure_ascii=False), encoding="utf-8")
        self.path("cache/dream.json").write_text(json.dumps({"alerts": alerts}, ensure_ascii=False), encoding="utf-8")
        self.forget(2)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["errors"], [])
        self._no_trace_of(FORGOTTEN_OLD)
        kept = json.loads(self.path("cache/dream-seen.json").read_text(encoding="utf-8"))["_pending"]["loss_alerts"]
        self.assertEqual(len(kept), 1, "the loss itself is still news")
        self.assertIn(dream.FORGOTTEN_COPY, kept[0]["message"])
        self.assertIn(self.OTHERS[2][:30], json.dumps(kept, ensure_ascii=False), "other entries keep their names")


class LeftoversOfAKilledRun(SweepFixture):
    """Review of 2027-01-01: a state file is written as `<file>.<pid>.tmp` and renamed. A process killed in between
    (the gate's timeout, no memory, power) left that file for good, with the facts' text in it, and a sweep that
    reported success never looked there. The files here are made by a real process that is then killed."""

    CHILD = """
import importlib.util, os, sys
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
scripts, home, text = sys.argv[1:4]
dream = load("dream", os.path.join(scripts, "dream.py"))
reject = load("dream_reject", os.path.join(scripts, "dream-reject.py"))
os.replace = lambda src, dst: None      # the process never gets as far as the rename
dream._write_private(os.path.join(home, "cache", "dream.json"), text)
dream._write_private(os.path.join(home, "cache", "dream-judge-health.json"), text)
dream._write_private(os.path.join(home, "memories", "DREAMS.md"), text)
dream._write_private(os.path.join(home, "memories", "DREAMS.md.archive.md"), text)
reject.save_state(os.path.join(home, "cache", "dream-rejected.json"), {"k": {"content": text}})
print("written", flush=True)
sys.stdin.read()
"""

    def _child(self, code, *args, **env):
        proc = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, encoding="utf-8",
                                env=dict(os.environ, PYTHONUTF8="1", **env))
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stdin.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertEqual(proc.stdout.readline().strip(), "written")
        return proc

    def _kill(self, proc):
        proc.kill()
        proc.wait()

    def _tmp_files(self):
        return sorted(p.name for p in self.home.rglob("*.tmp"))

    def test_a_forgotten_fact_does_not_stay_in_an_unfinished_write(self):
        dream.forget_sweep(db=str(self.db))
        writer = self._child(self.CHILD, ROOT / "scripts", self.home, FORGOTTEN_OLD)
        written = self._tmp_files()
        self.assertEqual(len(written), 5)
        self.forget(2)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(self._tmp_files(), written, "the process is alive: these are its files, not leftovers")
        self.assertEqual(summary["errors"], [])
        self._kill(writer)
        summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(self._tmp_files(), [])
        self._no_trace_of(FORGOTTEN_OLD)
        self.assertEqual((summary["leftovers"], summary["errors"]), (5, []))

    def test_an_old_leftover_goes_though_its_process_number_is_in_use_again(self):
        """Process numbers come round again, in a container within minutes: "the number is alive" alone would keep
        the file for good. No write takes an hour."""
        alive = self._child('print("written", flush=True); import sys; sys.stdin.read()')
        fresh = self.path(f"cache/dream-seen.json.{alive.pid}.tmp")
        old = self.path(f"cache/dream.json.{alive.pid}.tmp")
        for path in (fresh, old):
            path.write_text(FORGOTTEN_OLD, encoding="utf-8")
        then = old.stat().st_mtime - 2 * 3600
        os.utime(old, (then, then))
        dream.forget_sweep(db=str(self.db))
        self.assertEqual(self._tmp_files(), [fresh.name])

    def test_files_of_others_are_not_touched(self):
        gone = self._child('print("written", flush=True); import sys; sys.stdin.read()')
        self._kill(gone)
        others = [self.path(f"memories/MEMORY.md.{gone.pid}.tmp"), self.path(f"cache/other.json.{gone.pid}.tmp"),
                  self.path("cache/dream.json.copy.tmp"), self.path("cache/dream.json.tmp")]
        for path in others:
            path.write_text("не сна", encoding="utf-8")
        dream.forget_sweep(db=str(self.db))
        self.assertTrue(all(path.exists() for path in others))

    def test_a_leftover_beside_the_real_file_of_a_linked_diary_goes(self):
        """A linked file is written through the link, so the leftover lies beside the real one."""
        real = self.home / "vault"
        real.mkdir()
        (real / "diary.md").write_text("", encoding="utf-8")
        try:
            os.symlink(real / "diary.md", self.path("memories/DREAMS.md"))
        except OSError as exc:
            self.skipTest(f"no symlinks here: {exc}")
        gone = self._child('print("written", flush=True); import sys; sys.stdin.read()')
        self._kill(gone)
        (real / f"diary.md.{gone.pid}.tmp").write_text(FORGOTTEN_OLD, encoding="utf-8")
        dream.forget_sweep(db=str(self.db))
        self.assertEqual(self._tmp_files(), [])

    def test_a_leftover_that_cannot_be_deleted_fails_the_sweep(self):
        gone = self._child('print("written", flush=True); import sys; sys.stdin.read()')
        self._kill(gone)
        left = self.path(f"cache/dream.json.{gone.pid}.tmp")
        left.write_text(FORGOTTEN_OLD, encoding="utf-8")
        from unittest import mock
        with mock.patch("os.remove", side_effect=PermissionError(13, "Permission denied")):
            summary = dream.forget_sweep(db=str(self.db))
        self.assertTrue(any(left.name in e for e in summary["errors"]), summary["errors"])
        self.assertEqual(dream.forget_sweep(db=str(self.db))["errors"], [])
        self.assertFalse(left.exists())

    def test_the_copies_of_a_killed_dry_run_go(self):
        """`--dry-run` works on copies of the state files (the reject list and the merge questions hold facts' text)
        in a temporary folder; a terminal closed on it left the folder behind."""
        self.seed_copies()
        temp = self.home / "temp"
        temp.mkdir()
        code = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("dream", sys.argv[1])
dream = importlib.util.module_from_spec(spec)
sys.modules["dream"] = dream
spec.loader.exec_module(dream)
def run(*args, **kwargs):
    print("written", flush=True)
    sys.stdin.read()
dream.run = run
dream.main(["--dry-run", "--hermes-home", sys.argv[2]])
"""
        dry = self._child(code, ROOT / "scripts" / "dream.py", self.home,
                          TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
        foreign = temp / "dream-dry-notes.txt"
        foreign.write_text("мои заметки", encoding="utf-8")
        from unittest import mock
        with mock.patch.object(tempfile, "tempdir", str(temp)):
            dream.forget_sweep(db=str(self.db))
            self.assertEqual(len([p for p in temp.iterdir() if p.is_dir()]), 1, "the dry run is still going")
            self._kill(dry)
            self.forget(2, 3)
            summary = dream.forget_sweep(db=str(self.db))
        self.assertEqual(summary["errors"], [])
        self.assertEqual([p.name for p in temp.iterdir()], [foreign.name])
        self._no_trace_of(FORGOTTEN_OLD)

    def test_the_gate_says_what_it_removed(self):
        env = dict(os.environ, HERMES_HOME=str(self.home), DREAM_SCRIPT=str(ROOT / "scripts" / "dream.py"),
                   DREAM_FACT_STORE=str(self.db), DREAM_FACT_SOURCE="holographic")
        gone = self._child('print("written", flush=True); import sys; sys.stdin.read()')
        self._kill(gone)
        self.path(f"cache/dream.json.{gone.pid}.tmp").write_text(FORGOTTEN_OLD, encoding="utf-8")
        gate = subprocess.run([sys.executable, str(ROOT / "scripts" / "dream-forget-sweep.py")], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(gate.returncode, 0, gate.stderr)
        self.assertEqual(self._tmp_files(), [])
        self.assertIn("interrupted", gate.stdout)
        self.assertNotIn("Forgotten facts cleaned", gate.stdout, "nothing was forgotten")


class SweepGateFindsDream(unittest.TestCase):
    """The third gate keeps its own copy of the lookup (gates are copied into `scripts/` one by one and cannot share
    a module); the other two have this test, now this one does too (review of 2.9.8)."""

    def test_gate_prefers_the_plugin_copy_of_dream(self):
        gate = _load("dream_forget_sweep_gate", ROOT / "scripts/dream-forget-sweep.py")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            plugin = home / "plugins" / "hermes-dreaming" / "skills" / "dreaming" / "scripts"
            regular = home / "skills" / "dreaming" / "scripts"
            other = home / "skills" / "memory" / "dreaming" / "scripts"
            for d in (plugin, regular, other):
                d.mkdir(parents=True)
                (d / "dream.py").write_text("# copy", encoding="utf-8")
            self.assertEqual(gate.find_dream(home), plugin / "dream.py")
            (plugin / "dream.py").unlink()
            self.assertEqual(gate.find_dream(home), regular / "dream.py")
            (regular / "dream.py").unlink()
            self.assertEqual(gate.find_dream(home), other / "dream.py")
            old = os.environ.get("DREAM_SCRIPT")
            os.environ["DREAM_SCRIPT"] = str(home / "elsewhere.py")
            try:
                self.assertEqual(gate.find_dream(home), home / "elsewhere.py")
            finally:
                if old is None:
                    del os.environ["DREAM_SCRIPT"]
                else:
                    os.environ["DREAM_SCRIPT"] = old


if __name__ == "__main__":
    unittest.main()
