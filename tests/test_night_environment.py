"""What the night sees, not what the installing terminal sees (found by comparing with agent-dreaming 0.8.2-0.8.3).

Requirements, each with its tests:
- no script of the plugin opens a .env file (rule 11 of the Hermes plugin catalog: credentials come through Hermes);
- so `install.py --check` cannot look the judge's key up: it goes by what the last judged night had. A key exported in
  the installing terminal is not reported as the night's, and before the first such night the check says that it does
  not know, with where the key goes: <home>/.env, under a name listed in `terminal.env_passthrough`;
- a DREAM_* setting exported in the installing terminal is named, with where the night takes its own from. It is a
  note, not a warning: the same value may be in .env, where the night sees it (the false warning agent-dreaming 0.8.3
  fixed);
- the "Next" command `install.py` prints runs as printed: Hermes' own interpreter as it is on this install (a
  Windows venv keeps it in Scripts\\python.exe, not bin/python), every path quoted for the shell it is pasted into,
  a home with a space or an apostrophe included.

Run:  python -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_dream import dream
from test_install import install

KEY = "sk-or-v1-" + "7f3a" * 12


def _clean_environment():
    """os.environ without the judge's keys and without any DREAM_* setting, restored afterwards."""
    patch = mock.patch.dict(os.environ)
    patch.start()
    for name in list(os.environ):
        if name.startswith(("DREAM_", "DREAMING_")) or name in ("OPENROUTER_API_KEY", "OPENAI_API_KEY"):
            del os.environ[name]
    return patch


_opened = None  # a list while a test watches which .env files are opened


def _audit(event, args):
    if _opened is not None and event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        if os.path.basename(os.fsdecode(args[0])) == ".env":
            _opened.append(os.fsdecode(args[0]))


sys.addaudithook(_audit)  # for good: a hook cannot be removed, so it only listens while _opened is a list


@contextlib.contextmanager
def env_files_opened():
    global _opened
    _opened = []
    try:
        yield _opened
    finally:
        _opened = None


class JudgeKeySeenAtNightTests(unittest.TestCase):
    ON = {"mode": "shadow", "providers": ["jev"], "send_from": "trusted", "send_sources": ["telegram"]}

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="judge-night-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.addCleanup(setattr, dream, "SETTINGS", dream.SETTINGS)
        self.addCleanup(_clean_environment().stop)

    def check(self):
        with contextlib.redirect_stderr(io.StringIO()):
            dream.configure(dream._deep_merge(dream.DEFAULT_CONFIG, {"judge": self.ON}))
        report = install.Report()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            install.check_judge(self.home, dream, report)
        return report, out.getvalue()

    def night(self, **night):
        health = self.home / "cache" / "dream-judge-health.json"
        health.parent.mkdir(exist_ok=True)
        health.write_text(json.dumps({"nights": [{"date": "2026-12-21", "degraded": False, "reason": None,
                                                  "keys": {"jev": True}},
                                                 {"date": "2026-12-22", "degraded": False, "reason": None, **night}]}),
                          encoding="utf-8")

    def test_a_key_only_in_this_terminal_is_not_a_key_the_night_has(self):
        for name in ("OPENROUTER_API_KEY", "DREAMING_OPENROUTER_API_KEY"):
            os.environ[name] = KEY
        self.night(degraded=True, reason="providers_off", keys={"jev": False})
        report, out = self.check()
        self.assertEqual(report.bad_n, 1, out)  # no provider the night could use
        self.assertIn("2026-12-22", out)
        for part in ("DREAMING_OPENROUTER_API_KEY", str(self.home / ".env"), "terminal.env_passthrough"):
            self.assertIn(part, out)
        self.assertNotIn(KEY, out)
        self.assertNotIn(KEY[-6:], out)

    def test_a_key_the_last_night_had_is_there(self):
        self.night(keys={"jev": True})
        report, out = self.check()
        self.assertEqual((report.bad_n, report.warn_n), (0, 0), out)

    def test_before_a_night_said_so_the_check_does_not_know(self):
        # No judged night yet; a file of 3.16 or older, which did not record keys; a night that asked another provider.
        for case, night in (("no file", None), ("3.16", {}), ("another provider", {"keys": {"openai": True}}),
                            ("broken", {"keys": 5})):
            with self.subTest(case=case):
                if night is not None:
                    self.night(**night)
                report, out = self.check()
                self.assertEqual((report.bad_n, report.warn_n), (0, 1), out)
                self.assertIn("DREAMING_OPENROUTER_API_KEY", out)
                self.assertIn("terminal.env_passthrough", out)

    def test_the_check_opens_no_env_file(self):
        (self.home / ".env").write_text(f"OPENROUTER_API_KEY={KEY}\nDREAM_MIN_SCORE=0.5\n", encoding="utf-8")
        with env_files_opened() as opened:
            (self.home / ".env").read_text(encoding="utf-8")
            self.assertTrue(opened)  # the watch works; Python 3.9 reports one read as two opens
            opened.clear()
            os.environ["DREAM_MIN_SCORE"] = "0.7"
            self.check()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                install.main(["--hermes-home", str(self.home)])
            self.assertEqual(opened, [])


class DreamSettingsSeenAtNightTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="dream-env-night-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.addCleanup(_clean_environment().stop)

    def run_install(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            install.main(["--hermes-home", str(self.home)])
        return out.getvalue()

    def lines_about(self, out, name):
        return [line.lstrip() for line in out.splitlines() if name in line]

    def test_a_setting_of_this_terminal_is_named_without_a_warning(self):
        os.environ["DREAM_MIN_SCORE"] = "0.7"
        os.environ["DREAM_CONFIG"] = str(self.home / "elsewhere.json")
        out = self.run_install()
        for name in ("DREAM_MIN_SCORE", "DREAM_CONFIG"):
            with self.subTest(name=name):
                lines = self.lines_about(out, name)
                self.assertEqual(len(lines), 1, out)
                self.assertFalse(lines[0].startswith("!"), out)
                self.assertIn(str(self.home / ".env"), lines[0])

    def test_no_setting_no_line(self):
        os.environ["DREAM_MIN_SCORE"] = " "
        self.assertEqual(self.lines_about(self.run_install(), "DREAM_MIN_SCORE"), [])


def _pwsh_words(line):
    """The single-quoted words of a PowerShell line, as PowerShell reads them ('' is one quote)."""
    return [w.replace("''", "'") for w in re.findall(r"'((?:[^']|'')*)'", line)]


class NextCommandTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="next-command-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(_clean_environment().stop)
        self.home = self.root / "Leo's hermes home"
        self.home.mkdir()

    def next_command(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = install.main(["--hermes-home", str(self.home)])
        self.assertEqual(rc, 0, out.getvalue())
        lines = [ln for ln in out.getvalue().splitlines() if "--deliver" in ln]
        self.assertEqual(len(lines), 1, out.getvalue())
        self.assertIn("install_cron.py", lines[0])  # the interpreter on the same line: no shell-specific continuation
        return lines[0].strip()

    def words(self, line):
        return _pwsh_words(line) if os.name == "nt" else shlex.split(line)

    def test_a_windows_venv_is_run_from_scripts(self):
        python = self.home / "hermes-agent" / "venv" / "Scripts" / "python.exe"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        line = self.next_command()
        self.assertNotIn("venv/bin/python", line)
        self.assertEqual(self.words(line)[0], str(python))

    def test_a_home_with_a_space_and_an_apostrophe_reaches_install_cron_whole(self):
        python = self.home / "hermes-agent" / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_bytes(b"")
        words = self.words(self.next_command())
        self.assertEqual(words[0], str(python))
        self.assertTrue(words[1].endswith("install_cron.py"), words)
        self.assertEqual(words[words.index("--hermes-home") + 1], str(self.home))


if __name__ == "__main__":
    unittest.main()
