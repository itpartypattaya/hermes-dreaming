"""The fact bridge's step of the dream (holographic's docs/bridge.md 5.1, phase F5): «обмен».

The requirement, in the owner's words: when my memory plugin is set to send facts from here to my PC, the dream tells
me at night how many facts wait for my decision, even on a night with nothing else to say — otherwise nobody asks and
nothing is ever sent. It never carries the texts of those facts: it keeps counts, and the texts are shown only when I
ask for a batch in my DM with the agent. A fact I forget meanwhile leaves no copy in what the dream kept. Without a
pair that sends from here the dream says nothing about the bridge and starts no plugin process.

Run:  python -m unittest discover -s tests
"""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from test_dream import DreamFixture, dream, precheck  # noqa: E402

PAIR = "pc"
STORED = "Quillon keeps the amber ledger in the cedar vault"  # a fact of the store the plugin queues
LEAKED = "Ostrava marker 7c1e ledger text"  # a text a faulty plugin answer would carry: never kept
BASE = "0123456789abcdef0123456789abcdef"
SENDING = ("plugins:\n  hermes-memory-store:\n    bridge_received:\n      pc:\n        owner_platform: telegram\n"
           "        owner_user_id: '111'\n        send_from: [profile]\n")
RECEIVING = ("plugins:\n  hermes-memory-store:\n    bridge_received:\n      pc:\n        owner_platform: telegram\n"
             "        owner_user_id: '111'\n")


def candidates_answer(pending=3, **extra):
    """What the plugin's launcher prints for `candidates` (holographic bridge_wire.candidates): addresses and
    fingerprints; *extra* goes into each item's batch, as a faulty plugin might add."""
    items = [[n, f"{BASE}:{n}", "f1:" + f"{n:064x}"] for n in range(1, pending + 1)]
    return {"protocol": "bridge/1", "side": "hermes",
            "pairs": [{"pair": PAIR, "base_id": BASE, "pending": pending,
                       "batches": [{"topic": "category", "items": items, **extra}] if pending else []}]}


class BridgeNight(DreamFixture):
    def setUp(self):
        super().setUp()
        self.plugin = self.home / "plugins" / "holographic"
        self.plugin.mkdir(parents=True)
        self._old_config = dream.SETTINGS.CONFIG
        dream.SETTINGS.CONFIG = dict(self._old_config)

    def tearDown(self):
        dream.SETTINGS.CONFIG = self._old_config
        super().tearDown()

    def plugin_prints(self, answer):
        """A stand-in for the plugin's launcher: checks it was asked `candidates --hermes-home <home>` with nothing
        on stdin, and prints *answer*."""
        (self.plugin / "bridge_endpoint.py").write_text(
            "import json, sys\n"
            f"assert sys.argv[1:] == ['candidates', '--hermes-home', {str(self.home)!r}], sys.argv\n"
            "assert sys.stdin.read() == ''\n"
            f"sys.stdout.write(json.dumps({answer!r}))\n", encoding="utf-8")

    def config(self, text):
        (self.home / "config.yaml").write_text(text, encoding="utf-8")

    # -- T-APR-10: a night with only bridge candidates -----------------------------------------------------------------

    def test_apr10_a_night_with_only_waiting_bridge_facts_wakes_the_agent_and_asks(self):
        self.config(SENDING)
        self.plugin_prints(candidates_answer(3))
        result = self.run_dream()
        self.assertEqual(result["stats"]["bridge_waiting"], 3)
        self.assertEqual(result["bridge"], [{"pair": PAIR, "waiting": 3, "batches": 1}])
        quiet = {k: v for k, v in result["stats"].items() if k != "bridge_waiting"}
        self.assertFalse(any(quiet.get(k) for k in precheck.DEFAULT_ACTIONABLE_KEYS), "the night has nothing else")
        payload = precheck.compact_payload(result)
        self.assertIsNotNone(payload, "waiting bridge facts are work: the agent wakes and asks")
        self.assertEqual(payload["bridge"], [{"pair": PAIR, "waiting": 3, "batches": 1}])
        # a household that narrowed actionable_keys still gets the question
        self.assertIsNotNone(precheck.compact_payload(result, actionable_keys=("promotions",)))
        nothing = dict(result, stats=dict(result["stats"], bridge_waiting=0), bridge=[])
        self.assertIsNone(precheck.compact_payload(nothing))

    # -- T-APR-09 (the dream's half): the queue holds no text --------------------------------------------------------

    def test_apr09_the_dream_keeps_counts_never_a_text_even_when_the_plugin_answer_carries_one(self):
        self.add_fact(STORED)
        self.config(SENDING)
        self.plugin_prints(candidates_answer(2, text=LEAKED))
        seen = self.home / "cache" / "seen.json"
        seen.parent.mkdir()
        with mock.patch.object(dream.subprocess, "run", wraps=subprocess.run) as spawned:
            result = self.run_dream(seen_state=str(seen))
        self.assertEqual(spawned.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(result["bridge"], [{"pair": PAIR, "waiting": 2, "batches": 1}])
        kept = [json.dumps(result, ensure_ascii=False), json.dumps(precheck.compact_payload(result), ensure_ascii=False),
                seen.read_text(encoding="utf-8")]
        for blob in kept:
            self.assertNotIn("7c1e", blob)
            self.assertNotIn(BASE, blob)  # no address either: the texts are loaded only when the owner asks
        self.assertNotIn(STORED, json.dumps(result["bridge"], ensure_ascii=False))

    # -- without a sending pair, nothing ----------------------------------------------------------------------------

    def test_without_a_sending_pair_the_step_says_nothing_and_starts_no_process(self):
        for text in ("", RECEIVING):
            with self.subTest(config=text or "none"):
                self.config(text)
                self.plugin_prints(candidates_answer(3))
                with mock.patch.object(dream.subprocess, "run", side_effect=AssertionError("plugin started")):
                    result = self.run_dream()
                self.assertNotIn("bridge", result)
                self.assertNotIn("bridge_waiting", result["stats"])
                self.assertFalse([a for a in result["alerts"] if a["kind"] == "bridge_unavailable"])

    def test_a_pair_whose_plugin_cannot_answer_is_one_alert_with_a_code(self):
        self.config(SENDING)
        result = self.run_dream()  # no bridge_endpoint.py in the plugin directory
        (alert,) = [a for a in result["alerts"] if a["kind"] == "bridge_unavailable"]
        self.assertEqual(alert["code"], "no_plugin")
        self.plugin_prints({"protocol": "bridge/1", "error": {"code": "internal_error"}})
        (alert,) = [a for a in self.run_dream()["alerts"] if a["kind"] == "bridge_unavailable"]
        self.assertEqual(alert["code"], "internal_error")
        self.assertNotIn("bridge", result)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(unittest.main())
