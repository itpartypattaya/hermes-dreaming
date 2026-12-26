"""ops_apply: the nightly dream hands its memory edits to dream-apply.py (no tool calls)."""
import contextlib
import importlib.util
import io
import json
import shutil
import unittest

import home_guard  # noqa: F401  (throwaway HERMES_HOME before any script is loaded)
import test_install as support

ic = support.install_cron
ROOT = support.ROOT
PLUGIN_SKILL = support.PLUGIN_SKILL


def _load_apply():
    spec = importlib.util.spec_from_file_location("dream_apply", ROOT / "scripts" / "dream-apply.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


da = _load_apply()


class OpsApplyInstallTests(unittest.TestCase):
    setUp = support.InstallCronTests.setUp
    tearDown = support.InstallCronTests.tearDown
    _run_main = support.InstallCronTests._run_main
    _install_plugin = support.InstallCronTests._install_plugin

    def ready(self):
        for script in (ic.DREAM_SCRIPT, ic.EXTRACT_SCRIPT, ic.SWEEP_SCRIPT, ic.APPLY_SCRIPT):
            shutil.copyfile(ROOT / "scripts" / script, self.home / "scripts" / script)
        (self.home / "skills/dreaming/SKILL.md").write_text("# skill", encoding="utf-8")

    def config(self, **ops):
        (self.home / "dreaming.json").write_text(json.dumps({"ops_apply": ops}), encoding="utf-8")

    def test_expected_roles_default_follows_ops_apply(self):
        self.assertEqual("apply" in ic.expected_roles(self.home), False)
        self.config(enabled=True)
        self.assertEqual("apply" in ic.expected_roles(self.home), True)
        self.config(enabled=False)
        self.assertEqual("apply" in ic.expected_roles(self.home), False)

    def test_apply_mode_creates_the_apply_job_and_suffixes_the_night_prompt(self):
        self.ready()
        self.config(enabled=True)
        fake = support.FakeJobs([])
        rc, out = self._run_main(fake)
        self.assertEqual(rc, 0, out)
        by_script = {c["script"]: c for c in fake.created}
        self.assertIn(ic.APPLY_SCRIPT, by_script)
        apply_job = by_script[ic.APPLY_SCRIPT]
        self.assertIs(apply_job.get("no_agent"), True)
        self.assertEqual(apply_job["schedule"], "15 3 * * *")
        self.assertTrue(by_script[ic.DREAM_SCRIPT]["prompt"].endswith(ic.OPS_APPLY_SUFFIX))
        self.assertEqual(by_script[ic.EXTRACT_SCRIPT]["prompt"], ic.EXTRACT_PROMPT)

    def test_apply_mode_off_leaves_the_night_prompt_plain(self):
        self.ready()
        self.config(enabled=False)
        fake = support.FakeJobs([])
        rc, out = self._run_main(fake, "--extract-schedule", "")
        self.assertEqual(rc, 0, out)
        by_script = {c["script"]: c for c in fake.created}
        self.assertNotIn(ic.APPLY_SCRIPT, by_script)
        self.assertEqual(by_script[ic.DREAM_SCRIPT]["prompt"], ic.DREAM_PROMPT)

    def test_running_apply_job_with_mode_off_is_flagged_not_adopted(self):
        self.ready()
        self.config(enabled=False)
        job = {"id": "a1", "script": ic.APPLY_SCRIPT, "prompt": "", "no_agent": True,
               "enabled": True, "state": "scheduled", "skills": [],
               "schedule": {"kind": "cron", "expr": "15 3 * * *"}}
        fake = support.FakeJobs([job])
        rc, out = self._run_main(fake, "--extract-schedule", "")
        self.assertIn("excluded from expected_roles but still running", out)
        self.assertNotIn(ic.APPLY_SCRIPT, [c["script"] for c in fake.created])

    def test_prompt_status_switches_between_the_two_stock_prompts(self):
        plain, ops = ic.DREAM_PROMPT, ic.DREAM_PROMPT + ic.OPS_APPLY_SUFFIX
        job = lambda p: {"script": ic.DREAM_SCRIPT, "prompt": p}
        self.config(enabled=False)
        self.assertEqual(ic.prompt_status(job(plain)), "current")
        self.assertEqual(ic.prompt_status(job(ops)), "stale-stock")
        self.config(enabled=True)
        self.assertEqual(ic.prompt_status(job(ops)), "current")
        self.assertEqual(ic.prompt_status(job(plain)), "stale-stock")

    def test_apply_mode_syncs_an_existing_plain_night_job(self):
        self.ready()
        self.config(enabled=True)
        old = {"id": "n1", "script": ic.DREAM_SCRIPT, "prompt": ic.DREAM_PROMPT, "enabled": True,
               "state": "scheduled", "skills": [], "model": None, "provider": None,
               "schedule": {"kind": "cron", "expr": "0 3 * * *"}}
        old["skills"] = [PLUGIN_SKILL]
        fake = support.FakeJobs([old])
        rc, out = self._run_main(fake, "--extract-schedule", "")
        self.assertEqual(rc, 0, out)
        updated = {jid: u for jid, u in fake.updated}
        self.assertEqual(updated["n1"]["prompt"], ic.DREAM_PROMPT + ic.OPS_APPLY_SUFFIX)


class DreamApplyParsingTests(unittest.TestCase):
    def test_parse_block_takes_the_last_fence_and_trims(self):
        text = ('report line\n```dream-ops\n{"ops": [{"action": "add", "content": "old"}]}\n```\n'
                '```dream-ops\n{"ops": [{"action": "add", "target": "user", "content": " new fact "},'
                ' {"action": "remove", "target": "memory", "anchor": "some words"}]}\n```\n')
        ops = da.parse_ops_block(text)
        self.assertEqual(len(ops), 2)
        self.assertEqual(ops[0], {"action": "add", "target": "user", "content": "new fact", "anchor": ""})
        self.assertEqual(ops[1]["action"], "remove")

    def test_parse_block_rejects_bad_input(self):
        for text in ("nothing", "```dream-ops\nnot json\n```", '```dream-ops\n{"ops": []}\n```',
                     '```dream-ops\n{"ops": [{"action": "zap", "content": "x"}]}\n```',
                     '```dream-ops\n{"ops": [{"action": "patch", "content": "x"}]}\n```'):
            with self.assertRaises(ValueError, msg=text):
                da.parse_ops_block(text)

    def test_resolve_anchor_three_passes_and_ambiguity(self):
        entries = ["The cat sleeps on the mat.",
                   "User prefers dark mode in every app.",
                   "OpenMW lags on the iGPU when shadows are on."]
        self.assertEqual(da.resolve_anchor(entries, entries[1])[0], 1)             # exact
        self.assertEqual(da.resolve_anchor(entries, "dark mode")[0], 1)            # substring
        self.assertEqual(da.resolve_anchor(entries, "OpenMW lags iGPU shadows")[0], 2)  # word overlap
        self.assertIsNone(da.resolve_anchor(entries, "nothing like this")[0])
        amb = ["Alpha beta gamma delta", "Alpha beta gamma epsilon"]
        self.assertIsNone(da.resolve_anchor(amb, "alpha beta gamma")[0])           # ambiguous

    def test_plan_target_applies_in_order_and_skips_bad_anchors(self):
        entries = ["alpha entry one", "beta entry two"]
        ops = [{"action": "patch", "target": "memory", "anchor": "alpha entry", "content": "alpha entry one v2"},
               {"action": "add", "target": "memory", "anchor": "", "content": "beta entry two"},
               {"action": "remove", "target": "memory", "anchor": "no such thing", "content": ""},
               {"action": "add", "target": "memory", "anchor": "", "content": "gamma new"}]
        planned, skipped = da.plan_target(entries, ops, char_limit=None)
        self.assertEqual([p["action"] for p in planned], ["patch", "add"])
        self.assertEqual(planned[0]["old_text"], "alpha entry one")
        self.assertEqual(len(skipped), 2)  # duplicate add + unresolved anchor

    def test_budget_drops_adds_then_patches_to_fit(self):
        entries = ["keep " + "x" * 10]
        ops = [{"action": "add", "target": "memory", "anchor": "", "content": "new " + "y" * 20}]
        planned, skipped = da.plan_target(entries, ops, char_limit=25)
        self.assertEqual(planned, [])
        self.assertTrue(any("char" in s for s in skipped))

    def test_run_with_injected_store_applies_and_reports(self):
        calls = []

        def fake_tool(**kw):
            calls.append(kw)
            return json.dumps({"success": True})

        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "memories").mkdir()
            (home / "memories" / "MEMORY.md").write_text("alpha entry one\n§\nbeta entry two\n", encoding="utf-8")
            text = ('done\n```dream-ops\n{"ops": [{"action": "remove", "target": "memory", '
                    '"anchor": "beta entry two"}, {"action": "add", "target": "memory", "content": "gamma"}]}\n```')
            report = da.run(home, from_text=text, memory_tool=fake_tool, store=object(),
                            char_limits={"memory": 2200, "user": 1375})
        self.assertEqual(len(calls), 1)
        self.assertEqual([o["action"] for o in calls[0]["operations"]], ["remove", "add"])
        self.assertEqual(calls[0]["target"], "memory")
        self.assertEqual(report["skipped"], [])
        self.assertEqual(len(report["applied"]), 2)


if __name__ == "__main__":
    unittest.main()
