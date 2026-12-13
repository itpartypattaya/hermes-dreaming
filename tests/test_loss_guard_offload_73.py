"""#73: the loss guard took an intentional offload to a skill or a note for a loss.

The nightly memory pass is told "skill first": details move out of MEMORY.md into a skill's references or into
~/.hermes/notes, and memory keeps a one-line pointer. The guard compared a lost entry only with what the night wrote
in the memory files, so every such offload came back as "N of M entries are gone and their text is nowhere in
memory" — 12 alerts in 30 days on a live install, 17 of 18 lost groups in fact sitting in skills/notes.

Requirement: an entry whose text now stands in a skill or a note under HERMES_HOME is an offload, not a loss: no
`memory_loss` alert, nothing that wakes the agent, one info line in the diary that names it and says where it went.
An entry whose text is nowhere — not in memory, not in a skill, not in a note — is still a loss and is still asked
about; a skill that only talks about the same people or topic does not hold it.
"""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from test_dream import DreamFixture, dream  # noqa: E402
from test_loss_guard_rewrite_21 import MEMORY  # noqa: E402

POINTERS = {
    1: "hr-box server rules → skill server-ops.",
    5: "Vespa service schedule → notes/vehicles.md.",
    8: "Masha's doctor → skill health.",
    9: "Rent details → notes/home.md.",
}

# Where the details went: a skill reference (verbatim, with more around it), a note reworded into a list,
# a SKILL.md with front matter, a note rephrased.
OFFLOADS = {
    "skills/devops/server-ops/references/hr-box.md":
        "# hr-box\n\nhr-box runs Debian 12. Logs are in /var/log/nginx.\n\n## Deploy\n\n"
        "Before every deploy run nginx -t, and never restart the hermes-* units outside a session about Hermes "
        "itself.\nCheck `systemctl status nginx` after the reload.\n",
    "notes/vehicles.md":
        "# Vehicles\n\n## Vespa GTS\n- service every 6000 km\n- the last service was in October, at 18400 km\n\n"
        "## Bicycle\n- tyres pumped monthly\n",
    "skills/family/health/SKILL.md":
        "---\nname: health\ndescription: Family health contacts and how to book a visit.\n---\n\n# Health\n\n"
        "Masha's doctor is Dr. Costa at Riverside Hospital Lisbon; appointments are booked through WhatsApp. "
        "Bring the vaccination booklet.\n",
    "notes/home.md":
        "Rent for the Alfama condo is due on the 5th of each month, paid by transfer to the owner's Millennium "
        "account.\n",
}


class LossGuardOffloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "memories").mkdir()
        self.mem = self.home / "memories" / "MEMORY.md"
        self.snap = self.home / "cache" / "dream-snapshot.json"
        self.snap.parent.mkdir()
        self._old_home = dream.HOME
        dream.HOME = str(self.home)

    def tearDown(self):
        dream.HOME = self._old_home
        self.tmp.cleanup()

    def _write(self, entries):
        self.mem.write_text(dream.MEMORY_ENTRY_DELIMITER.join(entries), encoding="utf-8")

    def _put(self, files):
        for rel, text in files.items():
            path = self.home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def _check(self, offloaded=None):
        return [a for a in dream.check_memory_loss(str(self.mem), str(self.snap), offloaded=offloaded)
                if a["kind"] in ("memory_loss", "entry_truncated")]

    def _night(self, after, files=None):
        self._write(MEMORY)
        self.assertEqual(self._check(), [])
        self._put(files or {})
        self._write(after)
        offloaded = []
        return self._check(offloaded), offloaded

    @staticmethod
    def _offloaded_memory(drop=()):
        after = [POINTERS.get(i, e) for i, e in enumerate(MEMORY)]
        return [e for i, e in enumerate(after) if i not in drop]

    def test_entries_offloaded_to_skills_and_notes_are_not_a_loss(self):
        # 4 of 12 entries left memory (33 %, over the 25 % threshold); each one's text is in a skill or a note.
        alerts, offloaded = self._night(self._offloaded_memory(), OFFLOADS)
        self.assertEqual(alerts, [])
        self.assertEqual(len(offloaded), 1, offloaded)
        info = offloaded[0]
        self.assertEqual(info["kind"], "memory_offloaded")
        self.assertEqual(info["count"], 4)
        self.assertEqual(sorted(info["to"]), sorted(OFFLOADS))
        self.assertTrue(any(p.startswith("Vespa GTS needs a service") for p in info["entries"]), info["entries"])
        self.assertIn("notes/vehicles.md", info["message"])

    def test_a_pointer_that_keeps_the_entry_s_beginning_is_not_a_truncation(self):
        # The pointer starts the way the entry did: the head is kept, the body is in the skill. Not "a replace
        # dropped the rest of it" — the rest is in the reference.
        long_entry = ("AirCam on the porch: pfSense sends KOD RATE in NTP replies to it, so its clock drifts; "
                      "SSH ubnt/ubnt with the old ssh-rsa host key, enable it in the client with "
                      "HostKeyAlgorithms +ssh-rsa before connecting.")
        before = MEMORY[:8] + [long_entry]
        self._write(before)
        self.assertEqual(self._check(), [])
        self._put({"skills/homelab/aircam/references/aircam.md":
                   "# AirCam\n\n" + long_entry + "\n\nFirmware 4.2 is the last one for this model.\n"})
        self._write(MEMORY[:8] + ["AirCam on the porch: pfSense sends KOD RATE in NTP replies to it → skill aircam."])
        offloaded = []
        self.assertEqual(self._check(offloaded), [])
        self.assertEqual([o["to"] for o in offloaded], [["skills/homelab/aircam/references/aircam.md"]])

    def test_a_pointer_that_keeps_the_whole_key_is_not_a_truncation(self):
        # Codex review: the pointer keeps the first 200 characters, so the entry is not even "lost" and was never
        # looked for in the skills — yet it shrank to under half, with the rest of it in a reference.
        long_entry = ("Backups on hr-box: restic to the Hetzner storage box every night at 03:15, keep 7 daily, "
                      "4 weekly and 12 monthly snapshots; the repository password is in the password manager "
                      "under 'restic hr-box'. Restore test once a month: pick a random file from /srv/www, restore "
                      "it to /tmp/restore-check and compare checksums with sha256sum; write the result into the "
                      "ops log. If the prune step fails twice in a row, unlock the repository with restic unlock "
                      "and run restic check --read-data-subset=5% before the next prune.")
        pointer = long_entry[:200] + " → skill backups."
        before = MEMORY[:8] + [long_entry]
        self._write(before)
        self.assertEqual(self._check(), [])
        self._put({"skills/devops/backups/SKILL.md": "# Backups\n\n" + long_entry + "\n"})
        self._write(MEMORY[:8] + [pointer])
        offloaded = []
        self.assertEqual(self._check(offloaded), [])
        self.assertEqual([o["to"] for o in offloaded], [["skills/devops/backups/SKILL.md"]])

    def test_a_full_date_must_be_said_as_a_date(self):
        # Codex review: a note written tonight that holds the words of a deleted entry and, elsewhere, the numbers
        # 2026, 11 and 3 does not say "2026-11-03".
        dated = "Maintenance of the staging database started on 2026-11-03; Alice runs the backups on Sundays."
        before = MEMORY[:11] + [dated]
        self._write(before)
        self.assertEqual(self._check(), [])
        self._put({"notes/ops.md": "Staging database maintenance: Alice runs the backups on Sundays.\n"
                                   "Budget 2026: 11 cables, 3 adapters.\n"})
        self._write([e for i, e in enumerate(before) if i not in (2, 4, 6, 11)])
        offloaded = []
        alerts = self._check(offloaded)
        self.assertEqual([a["lost"] for a in alerts if a["kind"] == "memory_loss"], [4])
        self.assertEqual(offloaded, [])

    def test_without_the_skill_or_note_the_same_night_is_still_a_loss(self):
        # The pointers alone hold none of the details: with nowhere else to look, this is the loss it always was.
        alerts, offloaded = self._night(self._offloaded_memory())
        self.assertEqual([a["lost"] for a in alerts if a["kind"] == "memory_loss"], [4])
        self.assertEqual(offloaded, [])

    def test_a_real_loss_among_offloads_is_still_asked_about(self):
        # Two offloads, four entries deleted outright: the four are a loss, named; the two are only mentioned.
        files = {k: v for k, v in OFFLOADS.items() if k in ("notes/vehicles.md",
                                                            "skills/devops/server-ops/references/hr-box.md")}
        after = [POINTERS.get(i, e) if i in (1, 5) else e for i, e in enumerate(MEMORY) if i not in (2, 3, 6, 10)]
        alerts, offloaded = self._night(after, files)
        loss = [a for a in alerts if a["kind"] == "memory_loss"]
        self.assertEqual(len(loss), 1, alerts)
        self.assertEqual(loss[0]["lost"], 4)
        self.assertEqual(loss[0]["offloaded"], 2)
        self.assertFalse(any(p.startswith(("Vespa", "Server hr-box")) for p in loss[0]["entries"]), loss[0])
        self.assertTrue(any(p.startswith("Masha (daughter, 7)") for p in loss[0]["entries"]), loss[0])
        self.assertIn("2 other entries", loss[0]["message"])
        self.assertEqual(offloaded[0]["count"], 2)

    def test_a_skill_about_the_same_topic_does_not_hold_a_deleted_entry(self):
        # A skill that names the same people and topics but says something else: the entries are still lost.
        files = {
            "skills/family/masha.md": "# Masha\n\nMasha's ballet moved to Tuesdays and Fridays at 18:00; "
                                      "Nina picks her up.\n",
            "skills/writing/style/SKILL.md": "# Style\n\nWhen writing articles for Leo, use the house template: "
                                             "title, lead, body.\n",
        }
        after = [e for i, e in enumerate(MEMORY) if i not in (2, 4, 6, 10)]
        alerts, offloaded = self._night(after, files)
        loss = [a for a in alerts if a["kind"] == "memory_loss"]
        self.assertEqual([a["lost"] for a in loss], [4])
        self.assertEqual(offloaded, [])

    def test_a_skill_older_than_the_previous_pass_does_not_hold_a_deleted_entry(self):
        # Fable review: a skill nobody touched since the last pass says what it said before. This one even repeats
        # the words and numbers of two entries — to say they no longer hold. Deleting them is a loss.
        old = self.home / "skills/family/SKILL.md"
        self._put({"skills/family/SKILL.md":
                   "# Family\n\nMasha (daughter, 7) no longer goes to ballet on Mondays and Thursdays at 17:30; "
                   "Nina never picks her up afterwards.\n\nLeo no longer dislikes long bulleted lists in articles and "
                   "no longer prefers a narrative structure with a clear storyline.\n"})
        year_ago = (datetime.now() - timedelta(days=400)).timestamp()
        os.utime(old, (year_ago, year_ago))
        after = [e for i, e in enumerate(MEMORY) if i not in (2, 4, 6, 10)]
        alerts, offloaded = self._night(after)
        self.assertEqual([a["lost"] for a in alerts if a["kind"] == "memory_loss"], [4])
        self.assertEqual(offloaded, [])

    def test_a_long_list_is_not_compared_whole(self):
        # Fable review: a journal of 3000 bullets with no blank line is one paragraph; compared whole, it held most
        # words and every small number of any entry. Line by line, no bullet says what a deleted entry said.
        words = " ".join(MEMORY[i] for i in (2, 4, 6, 10)).replace(";", " ").replace(",", " ").split()
        lines = [f"- {words[i % len(words)]} {words[(i * 7) % len(words)]} item {i % 40 + 1}" for i in range(3000)]
        after = [e for i, e in enumerate(MEMORY) if i not in (2, 4, 6, 10)]
        alerts, offloaded = self._night(after, {"notes/journal.md": "# Journal\n" + "\n".join(lines) + "\n"})
        self.assertEqual([a["lost"] for a in alerts if a["kind"] == "memory_loss"], [4])
        self.assertEqual(offloaded, [])

    def test_only_text_files_under_skills_and_notes_are_searched(self):
        # The guard reads Markdown and plain text in skills/ and notes/, nothing else: a script, a hidden
        # directory or a file elsewhere in HERMES_HOME holding the text is not where memory was offloaded to.
        text = "\n\n".join(MEMORY[i] for i in (1, 5, 8, 9))
        files = {"skills/server-ops/scripts/dump.py": f'TEXT = """{text}"""\n',
                 "skills/.hub/cache.md": text,
                 "sessions/old.md": text}
        alerts, offloaded = self._night(self._offloaded_memory(), files)
        self.assertEqual([a["lost"] for a in alerts if a["kind"] == "memory_loss"], [4])
        self.assertEqual(offloaded, [])


class OffloadNightTests(DreamFixture):
    """The whole pass: an offload night raises no alert (nothing wakes the agent) and leaves an info line."""

    def _run(self, day):
        when = datetime.now(timezone.utc) - timedelta(days=5 - day)
        with mock.patch.object(dream, "_now", lambda: when):
            return dream.run(14, 60, 60, str(self.mem_md), snapshot_state_path=str(self.home / "snapshot.json"))

    def test_an_offload_night_wakes_nobody_and_is_in_the_diary(self):
        self.mem_md.write_text(dream.MEMORY_ENTRY_DELIMITER.join(MEMORY), encoding="utf-8")
        self._run(1)
        for rel, text in OFFLOADS.items():
            path = self.home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        after = [POINTERS.get(i, e) for i, e in enumerate(MEMORY)]
        self.mem_md.write_text(dream.MEMORY_ENTRY_DELIMITER.join(after), encoding="utf-8")
        result = self._run(2)
        self.assertEqual([a for a in result["alerts"] if a["kind"] == "memory_loss"], [])
        self.assertEqual(result["stats"]["alerts"], 0)
        self.assertEqual([o["count"] for o in result["memory_offloaded"]], [4])
        self.assertIn("ℹ️", result["diary"])
        self.assertIn("notes/vehicles.md", result["diary"])


if __name__ == "__main__":
    unittest.main()
