"""Issue #71: a core that comes through a stale editable-install module map.

A Hermes install made with `pip install -e .` on an older core keeps the
setuptools finder whose static map lists only the top-level modules of that
release. `hermes update` pulls new code but never refreshes the map, so
`hermes_constants` still imports while a module added later (`hermes_scope`,
core >= v0.23.2, imported lazily by `set_hermes_home_override`) does not.

Requirement: when the home given to home_environment holds no `hermes-agent`
checkout (a sandboxed or profile home) and the core arrives through such a map,
home_environment still sets the home override and restores it afterwards.
"""
import contextlib
import importlib.machinery
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import home_guard  # noqa: F401  (before any script is loaded: a throwaway HERMES_HOME)
import test_install as support

ic = support.install_cron

# Shaped after the core: the override lives in hermes_scope, imported lazily.
CONSTANTS = '''
import os

def get_hermes_home():
    from hermes_scope import current_scope
    return current_scope().get("home") or os.environ.get("HERMES_HOME", "")

def set_hermes_home_override(home):
    from hermes_scope import current_scope, push_state
    return push_state(dict(current_scope(), home=home))

def reset_hermes_home_override(token):
    from hermes_scope import pop_state
    pop_state(token)
'''

SCOPE = '''
import contextvars

_STATE = contextvars.ContextVar("hermes_scope_state", default={})

def current_scope():
    return _STATE.get()

def push_state(state):
    return _STATE.set(state)

def pop_state(token):
    _STATE.reset(token)
'''


def stale_editable_finder(mapping):
    """The finder `pip install -e .` writes (setuptools `_EditableFinder`): a
    static map from top-level name to file, appended to sys.meta_path."""
    class EditableFinder:
        @classmethod
        def find_spec(cls, fullname, path=None, target=None):
            if fullname in mapping:
                return importlib.util.spec_from_file_location(fullname, mapping[fullname])
            return None
    return EditableFinder


class StaleEditableCoreTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.core_dir = tmp / "hermes-agent"
        self.core_dir.mkdir()
        (self.core_dir / "hermes_constants.py").write_text(CONSTANTS, encoding="utf-8")
        (self.core_dir / "hermes_scope.py").write_text(SCOPE, encoding="utf-8")
        self.home = tmp / "sandbox-home"  # no hermes-agent inside: the core is not found by path
        self.home.mkdir()
        # The map predates hermes_scope: it knows hermes_constants only.
        finder = stale_editable_finder({"hermes_constants": str(self.core_dir / "hermes_constants.py")})
        # On an install with a real core, that core must not answer instead of the fixture: its own
        # editable finder and its directory (left on sys.path by an earlier home_environment) go away.
        names = ("hermes_constants", "hermes_scope")
        finders = [f for f in sys.meta_path if f is importlib.machinery.PathFinder
                   or not any(getattr(f, "find_spec", lambda *a: None)(n, None) for n in names)]
        paths = [p for p in sys.path
                 if not any((Path(p or ".") / stem).exists() for n in names for stem in (n, n + ".py"))]
        stack.enter_context(patch.object(sys, "meta_path", finders + [finder]))
        stack.enter_context(patch.object(sys, "path", paths))
        stack.enter_context(patch.dict(sys.modules))
        for name in names:
            sys.modules.pop(name, None)
        stack.enter_context(patch.dict("os.environ", {"HERMES_HOME": "previous-home"}))

    def test_fixture_reproduces_the_stale_map(self):
        core = importlib.import_module("hermes_constants")
        with self.assertRaises(ModuleNotFoundError) as caught:
            core.set_hermes_home_override(str(self.home))
        self.assertEqual(caught.exception.name, "hermes_scope")

    def test_home_override_is_set_and_restored(self):
        # home_environment also sets HERMES_HOME, so the getter alone would pass without the override:
        # the override itself is read from the scope state.
        with ic.home_environment(self.home):
            core = sys.modules["hermes_constants"]
            self.assertEqual(Path(core.__file__).parent, self.core_dir)  # the fixture, not a real core
            scope = sys.modules["hermes_scope"]
            self.assertEqual(scope.current_scope().get("home"), str(self.home))
        self.assertEqual(scope.current_scope(), {})
        self.assertEqual(core.get_hermes_home(), "previous-home")


if __name__ == "__main__":
    unittest.main()
