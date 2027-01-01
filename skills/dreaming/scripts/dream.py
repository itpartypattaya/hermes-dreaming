#!/usr/bin/env python3
"""dream.py — read-only nightly "dream" (memory consolidation) for a Hermes agent.

Phases (in the spirit of OpenClaw dreaming):
  light — load facts (memory_store.db) and human messages (state.db) for the
          corroboration window
  rem   — recurring themes from conversations, decayed facts, stale entries of
          MEMORY.md, possible contradictions between candidates and memory
  deep  — score facts with corroboration from real conversations → candidates
          for durable memory (MEMORY.md / USER.md)

Corroboration: for every fact / memory entry we count in how many DIFFERENT
days human messages actually mention it (by signature tokens). That gives an
honest query_diversity, strengthens frequency/consolidation and "recency by
mention" — without patching the core and without a query log.

IMPORTANT: the script never writes to runtime MEMORY.md / USER.md. It emits JSON
and appends only the dream diary; justified promotions and profile facts are
applied by the agent through the regular `memory` tool.

Everything installation-specific (trusted chats, alias rules, agent names,
timezone, diary heading, …) lives in a JSON config — see `load_config()` and
`examples/dreaming.example.json`. Precedence: CLI flag > env var > config > default.
"""
from __future__ import annotations
import argparse
import bisect
import contextlib
import contextvars
import copy
import functools
import hashlib
import heapq
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
from array import array
from collections import Counter, defaultdict, namedtuple
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

try:  # Python 3.9+
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

HOME = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# `oneshot` (3.9.3): Hermes >= 0.22.4 stores a finite `chat -q` / `-Q` / `-z` run under it, not `cli`, and hides it
# from a person's session pickers as it does `tool` (gateway/session_policy.py) — a script's prompt, not speech.
ALWAYS_UNTRUSTED_SOURCES = ("cron", "subagent", "tool", "oneshot")

DEFAULT_CONFIG = {
    # IANA timezone for the diary date and for bucketing messages into "days".
    # Without it a 03:00 local dream would be filed under yesterday's UTC date.
    "timezone": "UTC",
    # Only humans corroborate memory. Group chats must be listed here explicitly
    # (fail-closed: an empty list means NO group chat corroborates); private
    # chats and legacy sessions without chat_id are trusted by default; cron
    # sessions are never trusted (their role=user rows are job prompts).
    "trusted_chat_ids": [],
    "trust_private_chats": True,
    "trust_sessions_without_chat": True,
    # Session sources whose role=user rows are machine prompts, not speech.
    # `cron` is always here (a job's own prompt corroborated facts before this
    # existed). A script that drives the agent non-interactively (`hermes chat -q`,
    # `-Q`, `-z`) is `oneshot` since Hermes 0.22.4 and always here too; before it,
    # such a run was `cli`, so an install on an older core adds `cli` — a nightly
    # "summarize this git diff" prompt is otherwise read as family talk, and the
    # diff's vocabulary becomes the top "emerging theme".
    # Machine-paced sources never count as human speech. Hermes itself groups
    # cron, subagent and tool runs that way (MACHINE_PACED_SOURCES), and a
    # subagent brief looks exactly like a person talking — same wording, same
    # role=user rows (external review, 2026-10-07).
    "untrusted_sources": ["cron", "subagent", "tool", "oneshot"],  # always included, see configure()
    # Regexes; a message whose text matches any of them never corroborates.
    # For machine text that carries no source of its own — bridge briefs
    # ("via to-mia"), bot digests, forwarded reports — which land in whatever
    # thread their author used, so `excluded_threads` cannot catch them.
    "exclude_patterns": [],
    # Threads (forum topics) of a TRUSTED chat that must NOT corroborate:
    # {"<chat_id>": ["<thread_id>", …]}. A trusted chat is trusted as a whole,
    # but an agent's own alerts, machine-generated cards and assistant bridges
    # usually live in their own threads there; their vocabulary drowns real human
    # talk in emerging themes and wakes the extraction gate for nothing. Absent
    # key = previous behaviour; a thread that is not listed stays trusted.
    "excluded_threads": {},
    # Names the agent is addressed by — pure noise for corroboration.
    "agent_names": [],
    # Extra stopwords on top of the built-in RU/EN lists.
    "extra_stopwords": [],
    # Minimal token length: ASCII/Latin tokens vs everything else (Cyrillic
    # inflection makes short tokens noisy).
    "token_min_len": {"latin": 4, "other": 5},
    # Files that already are durable memory (dedupe target). Relative paths are
    # resolved against HERMES_HOME. `--memory-md` is always included.
    "durable_memory_paths": ["memories/MEMORY.md", "memories/USER.md"],
    # Where candidate facts come from: "holographic" (the Hermes holographic
    # memory provider), "sqlite" / "jsonl" (your own export, mapped by
    # `fact_table` / `fact_columns`) or "none" (memory files only).
    "fact_source": "holographic",
    # Where the fact store lives. Empty = (holographic) ask Hermes:
    # `plugins.hermes-memory-store.db_path` from config.yaml, else
    # $HERMES_HOME/memory_store.db; generic sources must set it. Relative paths
    # resolve against HERMES_HOME.
    "fact_store_path": "",
    # Generic sources only: the table and the names of your columns / keys.
    # Required: id, content. Optional: created_at, updated_at (ISO or epoch),
    # category, tags (string or list), trust (0..1).
    "fact_table": "facts",
    "fact_columns": {},
    # Word stems that hint a fact is about the user / household (profile
    # candidates for USER.md). Categories are matched exactly.
    "profile_hint_terms": ["prefer", "likes", "dislikes", "goal", "plans", "works", "lives",
                           "family", "spouse", "partner", "child", "daughter", "son",
                           "предпочита", "любит", "не любит", "цель", "планирует",
                           "работает", "живёт", "живет", "семь", "родител", "дочь", "сын", "мама", "папа"],
    "profile_categories": ["user", "user_pref", "preference", "profile", "personal", "family"],
    # Declarative near-duplicate rules (see `_semantic_memory_alias`).
    "alias_rules": [],
    # Where the diary lives (relative to HERMES_HOME). It was hard-wired in the
    # gate, so an install that keeps its memories elsewhere got a second
    # DREAMS.md next to the first one (external review, 2026-10-07).
    "diary": {"heading": "## Dream", "keep_sections": 90, "path": "memories/DREAMS.md"},
    "windows": {"themes_days": 14, "corroboration_days": 60, "md_decay_days": 60},
    # Promotions used to repeat every night by design ("until written"). With
    # an approval gate in the way, or a budget that cut them off, that meant the
    # same wake-up forever — hence a short rest, much shorter than the 14 days
    # of the other sections.
    # A fact a human rejected keeps its trust in the store, so the provider's
    # prefetch goes on injecting it into ordinary turns — the rejection taught
    # the dream, not the retrieval. `trust_feedback` offers the agent the one
    # call that fixes that (`fact_feedback unhelpful`, -0.10 trust; below
    # `feedback_trust_floor` the fact leaves search and prefetch).
    # The floor is the PROVIDER's, not ours: holographic recalls nothing below
    # its `min_trust_threshold` (its own default 0.3, and its meaning search
    # applies the same floor). Set here only to override it — unset, the pass
    # reads the provider's value, so a store tuned to 0.5 is not offered facts
    # retrieval already ignores, and the nightly report names the real number.
    "gates": {"min_score": 0.55, "min_mentions": 3, "new_facts_cap": 30,
              "promotion_cooldown_days": 3,
              # None = ask the provider (its `min_trust_threshold`), else 0.3.
              "feedback_trust_floor": None, "feedback_cap": 5,
              "seen_cooldown_days": 14, "md_ask_cooldown_days": 14,
              # A §-entry that survived a "still relevant?" question — kept as is
              # past md_ask_cooldown_days, or rewritten in place — counts as
              # confirmed and is not asked about again for this long.
              "md_confirmed_cooldown_days": 90,
              "publish_cap": 15},
    "weights": {"relevance": 0.30, "frequency": 0.24, "query_diversity": 0.15,
                "recency": 0.15, "consolidation": 0.10, "conceptual_richness": 0.06},
    # Optional char limits of the durable files (as in Hermes `memory.*_char_limit`)
    # — reported as fill level so the agent knows when to merge before adding.
    "memory_char_limits": {},
    # Markers of pinned §-entries in MEMORY.md: never flagged as stale.
    "pinned_markers": ["📌", "[pinned]"],
    # Probes: phrases that must stay in the durable memory files ("allergic to peanuts"). The loss guard below
    # catches a mass loss; one entry merged away while memory was being tidied at its limit is under its threshold.
    # A probe that disappears raises one alert (and one more if it comes back and goes again).
    "probes": [],
    # A rejected fact (dream-reject.py) is asked about once more when the rejection is older than this many days
    # and the fact was said again after it (a new store row and a human mention since); 0 = never.
    "reject_reask_days": 180,
    # Loss guard: the pass snapshots the durable files; if on the next pass more
    # than this fraction of yesterday's entries is gone, an alert is raised
    # (a bad LLM turn or a wrong `memory replace` — never silent).
    "memory_loss_alert_fraction": 0.25,
    # Writes waiting for a human (`memory.write_approval: true` in Hermes).
    # A staged write answers "success, staged" to the agent but does not change
    # MEMORY.md, so without this the same candidate woke the agent every night
    # and piled up new pending files (external review, 2026-10-07).
    "pending": {"dir": "pending/memory", "alert_min": 5, "alert_days": 7},
    # Keywords for the fact store (holographic >= 0.6.0): words a person might
    # ask with that a fact does not contain — synonyms, other roots,
    # translations. The provider keeps them in `tags` after a "keywords: " line
    # and searches them like text. With `enabled` the pass lists facts that have
    # none (`keywords_needed`, at most `cap` a night) and the extraction run is
    # asked to give them at `add`. Off by default: an older provider ignores the
    # parameter, and the same facts would come back forever. Turn it on with
    # holographic >= 0.6.1 — 0.6.0 stamped a fact "changed now" when it got
    # keywords, and old facts came back as new ones.
    "keywords": {"enabled": False, "cap": 10},
    # Duplicates across the whole fact store (3.4.0, holographic >= 0.19.0): the pass looks for pairs of facts
    # that say the same thing in other words and asks the human "merge?" — one question a night (`per_night`),
    # with the whole texts and a proposal number (`D-17`). The agent merges only on a "yes" to that number,
    # through `fact_store merge` with the versions the human saw; the pass itself writes nothing to the store.
    # `min_containment`: the share of the shorter side's significant words the other side holds (0.7);
    # `question_cooldown_days`: a pair asked about rests this long (180); `max_pair_checks`: the night's budget
    # of candidate pairs (200 000) — past it the section is skipped for the night, with an alert; `max_chars`:
    # a fact longer than this takes no part (2000). See references/scoring.md, "Duplicates across the store".
    "duplicates": {"enabled": True, "min_containment": 0.7, "per_night": 1, "question_cooldown_days": 180,
                   "max_pair_checks": 200000, "max_chars": 2000},
    # What one pass keeps of what it read from the window's messages (3.7.1), in MiB, estimated on the high side:
    # past it the parts cheapest to read again are let go and read again when a fact needs them — slower, the same
    # decisions. 256 holds about twice what a busy 60-day window of 16.8 MiB needs (an estimated 138) and is a few per
    # cent of an 8 GB machine; lower it on a small one, raise it for a larger window when the night is slow. See
    # references/scoring.md, "Each message is read once a pass".
    "corroboration": {"memory_mb": 256},
    # holographic `scope: user / chat / thread` keeps facts in one database per user / chat / topic, which the
    # dream does not read by default: one chat's facts would reach memory every chat sees. `read` lists every
    # such database in the report (counts only — no text, no ids); `promote_from` names the chats whose facts
    # join the pass like the shared store's — "<platform>:<chat id>", "<platform>:<chat id>:<thread id>" with
    # scope thread, "<platform>:<user id>" with scope user, or the database's file name. Their facts are
    # corroborated only by messages of their own chat (or user), and their messages corroborate nothing else.
    "chat_stores": {"read": False, "promote_from": []},
    # Say how many marked pitfalls wait to become notes (the hermes-field-notes plugin, 1.8.0 or later): a number only.
    "note_candidates": {"enabled": False},
    # An optional cloud judge (3.3.0), off by default: a decision model is asked whether a counted mention really
    # confirms the fact, and may take it out of the count — never add one. `shadow` only reports what it would
    # change; `veto` applies it. What may leave the machine is listed here and nothing else: `send_from` —
    # "trusted" (the trusted group chats and, with trust_private_chats, private chats) or a list of chat ids;
    # `send_sources` — the session sources (e.g. "telegram"); `send_fact_stores` — promoted chat stores whose
    # facts' text may be sent (as in chat_stores.promote_from); `send_no_chat_sessions` — sessions without a chat.
    # Only the fact's text and the person's own words are sent (no reply quote, link, id, sender or time) — to
    # OpenRouter (model Jev by TypeSafe) and, listed second, to OpenAI as the fallback. Keys:
    # DREAMING_OPENROUTER_API_KEY / DREAMING_OPENAI_API_KEY in Hermes' .env, both names listed in
    # terminal.env_passthrough of config.yaml. `max_cost_usd` is a soft cap per night.
    "judge": {"mode": "off", "providers": ["jev"], "tau": 0.5, "send_from": [], "send_sources": [],
              "send_fact_stores": [], "send_no_chat_sessions": False, "max_attempts": 250, "max_cost_usd": 0.05},
    "state": {"asked": "cache/dream-asked.json",
              "rejected": "cache/dream-rejected.json",
              "seen": "cache/dream-seen.json",
              "snapshot": "cache/dream-snapshot.json",
              # holographic >= 0.8.0 `forget`: which tombstones were swept, and
              # hashes of the diary previews of every fact (old lines carry no id).
              "forget_sweep": "cache/dream-forget-sweep.json",
              "diary_index": "cache/dream-diary-index.json",
              # The judge's (3.3.0): its verdicts (hashes, no text), the pairs it sent (text, 90 days), its health,
              # and the key of a review sample (`--judge-export`).
              "judge_cache": "cache/dream-judge.json",
              "judge_journal": "cache/dream-judge-journal.jsonl",
              "judge_health": "cache/dream-judge-health.json",
              "judge_manifest": "cache/dream-judge-export-manifest.json",
              # The "merge?" proposals of 3.4.0 (`D-17`): the texts and versions the human was shown, their
              # status, the number counter (kept in the seen state too: a number is never given twice).
              "proposals": "cache/dream-proposals.json",
              # The apply gate's report and ledger of applied blocks (dream-apply.py): labels of entries, no entries.
              "apply": "cache/dream-apply.json"},
    "precheck": {"max_content": 300,
                 "actionable_keys": ["new_facts_reviewed", "promotions", "fact_decays",
                                     "md_decays", "conflicts", "quarantined", "alerts",
                                     "duplicate_pairs_published"]},
}


def config_path():
    return os.environ.get("DREAM_CONFIG") or os.path.join(HOME, "dreaming.json")


def _deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path=None):
    """Read the JSON config; missing file → defaults, broken JSON → warning + defaults."""
    path = path or config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("config root must be an object")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        print(f"[dream] warn: config {path} ignored: {e}", file=sys.stderr)
        data = {}
    merged = _deep_merge(DEFAULT_CONFIG, data)
    # Keys the file does not mention are taken from Hermes itself, not guessed:
    # the example ships the CORE defaults (2200/1375), and on an install with
    # raised limits that produced "memory at 285%" every night. An explicit
    # value — even one equal to the default — stays untouched; only absence
    # delegates (external review, 2026-10-07).
    if "timezone" not in data:
        hermes_tz = (_hermes_config() or {}).get("timezone")
        if hermes_tz:
            merged["timezone"] = str(hermes_tz)
    if "memory_char_limits" not in data:
        if "memory" in hermes_config_unread():
            print("[dream] note: memory: of config.yaml cannot be read for sure — char limits not taken from it",
                  file=sys.stderr)
        hermes_mem = hermes_memory_settings()
        limits = {name: int(value) for name, value in
                  (("memories/MEMORY.md", hermes_mem.get("memory_char_limit")),
                   ("memories/USER.md", hermes_mem.get("user_char_limit")))
                  if _a_char_limit(value)}
        if limits:
            merged["memory_char_limits"] = limits
            print(f"[dream] note: char limits taken from config.yaml: {limits}", file=sys.stderr)
    return merged


def config_problem(path=None):
    """Why dreaming.json cannot be used, in one line, or None — None also when there is no file (the defaults are the
    documented answer to that). `load_config` still reads past a broken file with a warning, for `--dry-run`,
    `--explain` and `install.py --check`; the nightly pass and the extraction gate stop on it instead: run on the
    defaults, a stray comma emptied `trusted_chat_ids`, and the night asked up to 15 "still relevant?" questions
    and moved the extraction cursor past every group message (review of 2.9.8)."""
    path = path or config_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return f"config {path} cannot be used ({type(exc).__name__}: {exc})"
    if not isinstance(data, dict):
        return f"config {path} cannot be used (its root is a {type(data).__name__}, not an object)"
    return None


def _a_char_limit(value):
    """A memory char limit worth taking from config.yaml: a positive finite number. Not a bool — `true` is an int
    to Python and was a limit of one character, "memory at 100000%" (third review of 2.9.6, Codex) — and not
    `.inf` / `.nan`, which PyYAML gives as floats and `int()` refuses (review of the 2.9.7 branch, Codex: a huge int
    made `math.isfinite()` overflow), and not a fraction below one, which `int()` makes 0 — no limit at all (third
    review of the branch, Codex)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0  # not through float(): a 400-digit int is finite, and math.isfinite() overflowed on it
    return isinstance(value, float) and math.isfinite(value) and int(value) > 0


def _hermes_config_text(home=None):
    """Hermes config.yaml as text; "" when there is none, None when it is there but cannot be read (not UTF-8, no
    permission). The two differ: no file is a fresh install with the defaults, an unreadable one is a config this
    pass cannot see, and its settings count as unread (third review of the 2.9.7 branch, Codex: a stray non-UTF-8
    byte in a comment pointed the pass at the default database). Only FileNotFoundError is "none": a file that
    cannot even be looked at may not say it exists (fourth review of the 2.9.7 branch, Codex)."""
    try:
        with open(os.path.join(home or HOME, "config.yaml"), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        return None


def _hermes_config_parsed(home=None):
    """(Hermes config.yaml as a dict, parsed) — `parsed` is True when PyYAML read the file.

    The flag is what the plugin-setting reader needs: once YAML has read the file, its answer
    is the truth, and "the key is not there" must stay "not there" instead of falling through
    to a line scanner that cannot tell `store.key` from `store.something.key`."""
    text = _hermes_config_text(home)
    if not text:
        return {}, False
    try:
        import yaml  # type: ignore
    except Exception:  # noqa: BLE001 — no PyYAML: the scanner below is the only reader
        return {}, False
    try:
        data = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 — a file YAML cannot parse: let the scanner try
        return {}, False
    return (data if isinstance(data, dict) else {}), True


def _hermes_config(home=None):
    """Hermes config.yaml as a dict: PyYAML's, or without it (or on a parse error) the top-level scalars the
    scanner reads (`_scan_block`) — a nested block is None there. Callers must degrade gracefully: the pass never
    requires a dependency. Before 2.9.7 there was no fallback, so without PyYAML `timezone` was never read and
    the pass ran on UTC."""
    data, parsed = _hermes_config_parsed(home)
    return data if parsed else (_scan_block(_hermes_config_text(home) or "", ()) or {})


_MEMORY_KEYS = ("memory_char_limit", "user_char_limit", "provider", "write_approval")


def hermes_enabled(value):
    """A Hermes on/off setting as Hermes reads it (`tools/write_approval._normalize_enabled`): a YAML bool as it
    is, a string among on / true / yes / 1 / approve / enabled, anything else — a number, null — off."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"on", "true", "yes", "1", "approve", "enabled"}
    return False


def hermes_memory_settings(home=None):
    """`memory:` of Hermes config.yaml — the limits and the provider that decide
    what the dream can see and what counts as "memory is filling up".

    The defaults shipped in the example config are the CORE defaults (2200 and
    1375), so an install that raised its limits got "memory at 285%" and a
    nightly order to merge and drop entries (external review, 2026-10-07). The
    numbers live in one place; read them from there.

    Once PyYAML has read the file its answer is final, an empty one too: a `memory:`
    without these keys, or not a mapping, is "not set" and does not fall through to
    the scanner (review of 2.9.6, Codex: a second `memory:` block, which YAML keeps,
    had the scanner read the first). `write_approval` comes back as a bool. A block the scanner cannot read for
    sure gives {} — no provider, so the extraction gate stays shut; `hermes_config_unread` says why."""
    data, parsed = _hermes_config_parsed(home)
    if parsed:
        mem = data.get("memory")
    else:
        text = _hermes_config_text(home)
        mem = None if text is None else _scan_block(text, ("memory",))
    out = {key: mem[key] for key in _MEMORY_KEYS if key in mem} if isinstance(mem, dict) else {}
    if "write_approval" in out:
        out["write_approval"] = hermes_enabled(out["write_approval"])
    return out


def hermes_config_unread(home=None):
    """The blocks of Hermes config.yaml the dream relies on — "memory", "plugins.hermes-memory-store" — that the
    scanner cannot read for sure (`_scan_block` gives None), or all of them when the file is there but cannot be
    read; () when PyYAML read the file or there is none. Such a block is not taken as empty: the extraction gate
    stays shut, the pass reads no facts unless `fact_store_path` names the store, `install.py --check` says so."""
    text = _hermes_config_text(home)
    if text is None:
        return ("memory", ".".join(_STORE))
    if not text or _hermes_config_parsed(home)[1]:
        return ()
    return tuple(".".join(p) for p in (("memory",), _STORE) if _scan_block(text, p) is None)


_STORE = ("plugins", "hermes-memory-store")


def _load_yaml_scanner(path=None):
    """dream_yaml.py next to this file — the reader of config.yaml without PyYAML (`_scan_block`) — or None. A
    missing or broken copy must not take the pass down: with PyYAML the scanner is never asked, and without it
    every block it would read counts as unread (`_scan_block` gives None), which keeps the gates shut."""
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "dream_yaml.py")
    try:
        spec = importlib.util.spec_from_file_location("_dream_yaml", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception as exc:  # noqa: BLE001 — see the docstring
        print(f"[dream] warn: {path} not loaded ({exc!r}) — without PyYAML config.yaml counts as unread",
              file=sys.stderr)
        return None


_YAML_SCANNER = _load_yaml_scanner()
if _YAML_SCANNER is not None:
    # the scanner's names dream.py and the tests use as dream.<name>
    _scan_block, _plain = _YAML_SCANNER._scan_block, _YAML_SCANNER._plain
    _UNREAD, _Unsure = _YAML_SCANNER._UNREAD, _YAML_SCANNER._Unsure
else:
    def _scan_block(text, path):
        return None


def _hermes_plugin_setting(key, home=None):
    """`plugins.hermes-memory-store.<key>` from Hermes config.yaml as a string, or None.
    Read with PyYAML when available, else a narrow line scanner — the pass must
    not grow a dependency for a few keys."""
    text = _hermes_config_text(home)
    if not text:
        return None
    data, parsed = _hermes_config_parsed(home)
    if parsed:
        # YAML read the file, so its answer is final: a key that is absent, nested deeper
        # (`store.diagnostics.key`) or not a scalar is "unset" — it must not fall through to the
        # scanner, which would find the nested one (Codex review of 2.7.1). A mapping is the
        # plugin's shape; anything else (a list, a bare string after a wrong indent) is "unset",
        # not a crash of the whole night (review 2026-10-13).
        plugins = data.get("plugins")
        store = plugins.get("hermes-memory-store") if isinstance(plugins, dict) else None
        value = store.get(key) if isinstance(store, dict) else None
        if value is None or value == "" or isinstance(value, (dict, list)):
            return None
        return str(value)
    return _scan_plugin_setting(text, key)


def _scan_plugin_setting(text, key):
    """`plugins.hermes-memory-store.<key>` by the scanner (`_scan_block`) when PyYAML is missing or failed, as a
    string like the YAML path gives, or None. Only a direct child of `hermes-memory-store` counts, a one-line flow
    mapping (`hermes-memory-store: {scope: chat}`) is read, and a comment anywhere no longer ends `plugins:` or
    the store's block — it did until 2.9.7, and `db_path`, `scope`, `cron_writes` and `min_trust_threshold`
    after one fell back to their defaults: the pass read another database and said nothing of a split scope."""
    value = (_scan_block(text, _STORE) or {}).get(key)
    if value is None or value == "" or isinstance(value, (dict, list)):
        return None
    return str(value)


def _hermes_plugin_db_path(home=None):
    """`plugins.hermes-memory-store.db_path` from Hermes config.yaml, or None."""
    return _hermes_plugin_setting("db_path", home)


# holographic `scope` values that keep facts in separate files (holographic-users/, holographic-chats/) next to
# `db_path`. With them the shared store the dream reads gets nothing: chats write to their own files, and a cron
# job — no chat, no user — reads and writes nothing at all, so the extraction job stores nothing either.
SPLIT_SCOPES = {"user": "user", "chat": "chat", "thread": "forum topic"}


def fact_store_note(home=None):
    """Why the holographic fact store the dream reads cannot fill up, in one sentence, or None.

    Said in the report, the diary and `install.py --check`, and the extraction gate stops on it: the pass itself
    still works (the memory-file review needs no facts), but promotions stay empty for a reason the user should
    know — not because nothing was said (external review, 2026-10-13)."""
    if fact_source() != "holographic":
        return None
    if ".".join(_STORE) in hermes_config_unread(home):
        why = ("plugins.hermes-memory-store of config.yaml cannot be read for sure (the file is not readable "
               "UTF-8, or PyYAML is missing or refuses it and the block has a form the fallback reader does not take)")
        fix = ("run with Hermes' own Python (it has PyYAML), or write the block in plain `key: value` lines")
        if os.environ.get("DREAM_FACT_STORE") or SETTINGS.CONFIG.get("fact_store_path"):
            # the store named in dreaming.json is read (third review of the 2.9.7 branch, Codex: the note said
            # otherwise); scope and cron_writes stay unknown
            return (f"{why} — the dream reads the store fact_store_path names, but cannot tell its scope and "
                    f"cron_writes, so the extraction job stays asleep; {fix}")
        return (f"{why} — the dream reads no facts and the extraction job stays asleep rather than guess the "
                f"database, scope and cron_writes; {fix}")
    if reads_foreign_store(home):
        return (f"fact_store_path (or DREAM_FACT_STORE) names {fact_store_path(home)}, and holographic writes to "
                f"another database, {provider_store_path(home)} — its tools would reach other facts under the same "
                "ids, so no fact is offered for a confirmation, a trust vote, keywords, a change or an end, and the "
                "extraction job stays asleep; leave fact_store_path out to read the store holographic writes to")
    scope = holographic_scope(home)
    if scope in SPLIT_SCOPES:
        read, keys = chat_stores_settings()
        if read or keys:
            return (f"holographic runs with scope: {scope} — the dream reads the databases per {SPLIT_SCOPES[scope]} "
                    f"through chat_stores ({'an overview of all, ' if read else ''}facts of {len(keys)} listed "
                    "promoted); a cron job writes nothing, so the extraction job stays asleep")
        return (f"holographic runs with scope: {scope} — facts go to a separate database per {SPLIT_SCOPES[scope]}, "
                "which the dream does not read (it would carry one chat's facts into memory every chat sees), and a "
                "cron job writes nothing, so the shared store stays as it is; the memory-file review still works. "
                "Set fact_source to 'none' to make this explicit")
    cron_writes = (_hermes_plugin_setting("cron_writes", home) or "").strip().lower()
    if cron_writes in ("false", "no", "off", "0"):
        return ("holographic cron_writes is false — the extraction job cannot store candidate facts, so only facts "
                "the agent saves in ordinary turns reach the dream")
    return None


# ---------------------------------------------------------------------------
# Per-chat / per-user fact stores (holographic scope: user / chat / thread)
# ---------------------------------------------------------------------------
# The databases sit next to `db_path`: holographic-users/<key>.db (scope user) or holographic-chats/<key>.db
# (chat, thread). Read-only, like the shared store. Only `promote_from` stores give facts to the pass; their ids
# become "<key>#<id>" — never mistaken for a shared-store id, and a fact_store call with one fails instead of
# touching another fact (a cron session cannot reach a chat's database anyway).
CHAT_STORE_DIRS = {"user": "holographic-users", "chat": "holographic-chats", "thread": "holographic-chats"}
# A fact id the diary tags and the sweep's index keeps: a number (the shared store), "<chat store key>#<number>", or
# "<label>#<token>" of an extra fact source, whose rows may be keyed by words, slugs or UUIDs (`EXTRA_ID_RE`).
_FACT_ID = r"(?:[A-Za-z0-9_.-]+#[A-Za-z0-9_.-]{1,64}|\d+)"
FACT_ID_RE = re.compile(_FACT_ID)


def holographic_min_trust(home=None):
    """`plugins.hermes-memory-store.min_trust_threshold` as a float, or None.

    The trust below which holographic stops recalling a fact at all — words,
    structure and meaning alike. Unset, unreadable or not a number → None, and
    the caller keeps its own default: a config we cannot parse must not silently
    turn `trust_feedback` into "offer everything"."""
    raw = _hermes_plugin_setting("min_trust_threshold", home)
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if 0.0 <= value <= 1.0 else None


def holographic_scope(home=None):
    """`plugins.hermes-memory-store.scope` of Hermes config.yaml, lower case; "profile" when unset."""
    return (_hermes_plugin_setting("scope", home) or "profile").strip().lower()


def store_key(platform, ident, thread=None):
    """The file stem holographic gives the store of a chat / thread / user — its `_safe_part`, verbatim."""
    value = f"{platform or 'unknown'}-{ident}" + (f"-t{thread}" if thread else "")
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", value)[:60]
    return safe if safe == value else f"{safe}-{hashlib.sha256(value.encode()).hexdigest()[:10]}"


def _promote_key(raw):
    """"telegram:-100123" / "telegram:-100123:42" → the store key; a file name or key passes as it is."""
    raw = str(raw or "").strip()
    if raw.endswith(".db"):
        raw = raw[:-3]
    parts = raw.split(":")
    if len(parts) in (2, 3) and parts[0] and parts[1]:
        return store_key(parts[0], parts[1], parts[2] if len(parts) == 3 and parts[2] else None)
    return raw


def chat_stores_settings():
    """(read, {promoted store keys}) of the `chat_stores` config."""
    cfg = SETTINGS.CONFIG.get("chat_stores") or {}
    if not isinstance(cfg, dict):
        return False, set()
    keys = {_promote_key(r) for r in (cfg.get("promote_from") or []) if str(r or "").strip()}
    return cfg.get("read") is True, keys


def chat_store_dir(home=None):
    """(folder of the per-chat / per-user databases, scope), or (None, scope) when there is none to read."""
    scope = holographic_scope(home)
    if fact_source() != "holographic" or scope not in CHAT_STORE_DIRS:
        return None, scope
    base = fact_store_path(home)
    return (os.path.join(os.path.dirname(base), CHAT_STORE_DIRS[scope]) if base else None), scope


def list_chat_stores(home=None):
    """{store key: path} of the per-chat / per-user databases, sorted by key."""
    folder, _scope = chat_store_dir(home)
    if not folder or not os.path.isdir(folder):
        return {}
    return {n[:-3]: os.path.join(folder, n) for n in sorted(os.listdir(folder)) if n.endswith(".db")}


def load_chat_facts(home=None):
    """Facts of the `promote_from` stores: ids "<key>#<id>", each with `store`. A store that cannot be read is
    skipped with a warning — the rest of the pass goes on."""
    _read, keys = chat_stores_settings()
    if not keys:
        return []
    stores = list_chat_stores(home)
    out = []
    for key in sorted(keys & set(stores)):
        try:
            rows = _load_holographic(stores[key])
        except sqlite3.Error as exc:
            print(f"[dream] warn: chat store {key} unreadable: {exc}", file=sys.stderr)
            continue
        for row in rows:
            row["fact_id"] = f"{key}#{row['fact_id']}"
            row["store"] = key
            out.append(row)
    return out


def load_all_facts(home=None, extra_unread=None):
    """The shared store's facts, those of the promoted chat stores, and those of the extra fact sources
    (`load_extra_facts`: the labels of those not read go to *extra_unread*)."""
    return load_facts() + load_chat_facts(home) + load_extra_facts(unread=extra_unread)


EXTRA_SOURCE_KINDS = ("sqlite", "jsonl")
EXTRA_LABEL_RE = re.compile(r"[A-Za-z0-9_.-]+")
# The id of a row of an extra source. A task board keys its cards by words, slugs or UUIDs; anything else (a link with
# its token, free text) would ride verbatim into the night's JSON and the agent's prompt, past the screen, which reads
# the text only — such a row is left out (review of PR #42).
EXTRA_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def extra_fact_sources_settings(quiet=False):
    """The valid entries of `extra_fact_sources` (3.9.0), in config order. An entry that breaks the contract (label
    missing, not a plain name, repeated — the first one is kept —, or the key of a chat store; unknown `fact_source`,
    no path, a table that is not a SQL name, `fact_columns` not an object of column names) is warned about and left
    out, as `exclude_patterns` does. A missing key, or one that is not a list, gives []. `quiet`: no warning (a count
    read after the pass has warned)."""
    raw = SETTINGS.CONFIG.get("extra_fact_sources")
    if raw is None:
        return []
    if not isinstance(raw, list):
        if not quiet:
            print("[dream] warn: extra_fact_sources is not a list — ignored", file=sys.stderr)
        return []
    out, labels = [], set()
    for n, entry in enumerate(raw, 1):
        problem = _extra_entry_problem(entry, labels)
        if problem:
            if not quiet:
                print(f"[dream] warn: extra_fact_sources entry {n} ignored: {problem}", file=sys.stderr)
            continue
        labels.add(entry["label"])
        out.append(dict(entry))
    return out


def _extra_entry_problem(entry, labels):
    """Why *entry* cannot be used, or None. *labels*: the labels of the entries kept so far."""
    if not isinstance(entry, dict):
        return "not an object"
    label = entry.get("label")
    if not isinstance(label, str) or not EXTRA_LABEL_RE.fullmatch(label):
        return f"label {label!r} is missing or not made of A-Z a-z 0-9 _ . -"
    if label in labels:
        return f"label {label!r} is already used by an earlier entry"
    # A chat store's facts are "<key>#<id>" too: the chat's tombstones would scrub this source's copies, and
    # dream-reject.py and the judge pass would take one fact for the other.
    if label in sweep_stores():
        return f"label {label!r} is the key of a chat store (chat_stores)"
    if entry.get("fact_source") not in EXTRA_SOURCE_KINDS:
        return f"fact_source {entry.get('fact_source')!r} is not one of {', '.join(EXTRA_SOURCE_KINDS)}"
    path = entry.get("fact_store_path")
    if not isinstance(path, str) or not path.strip():
        return "fact_store_path is missing"
    table = entry.get("fact_table")
    if table is not None and not (isinstance(table, str) and _SQL_NAME_RE.match(table)):
        return f"fact_table {table!r} is not a plain SQL name"
    columns = entry.get("fact_columns")
    if columns is not None and not (isinstance(columns, dict)
                                    and all(isinstance(v, str) and v for v in columns.values())):
        return "fact_columns is not an object of column names"
    return None


def load_extra_facts(unread=None):
    """Facts of the `extra_fact_sources` entries: ids "<label>#<id>", each with `extra_source` = its label, never
    `store`. Every store is opened read-only, with its own table and columns. A source that is missing or unreadable
    is warned about and skipped — the rest of the night goes on —, and its label goes to *unread* when one is given.
    A row whose id is not a plain token (`EXTRA_ID_RE`) is left out, with a count: the id itself is never printed."""
    out = []
    for entry in extra_fact_sources_settings():
        label = entry["label"]
        path = _resolve_store_path(entry["fact_store_path"])
        if not os.path.exists(path):
            print(f"[dream] warn: extra fact source {label} unreadable: {path} does not exist — source skipped",
                  file=sys.stderr)
            if unread is not None:
                unread.append(label)
            continue
        cols = dict(DEFAULT_FACT_COLUMNS, **(entry.get("fact_columns") or {}))
        try:
            rows = _read_generic_facts(path, entry["fact_source"], cols, entry.get("fact_table"))
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"[dream] warn: extra fact source {label} unreadable: {exc} — source skipped", file=sys.stderr)
            if unread is not None:
                unread.append(label)
            continue
        skipped = 0
        for f in rows:
            if not EXTRA_ID_RE.fullmatch(str(f["fact_id"])):
                skipped += 1
                continue
            f["fact_id"] = f"{label}#{f['fact_id']}"
            f["extra_source"] = label
            out.append(f)
        if skipped:
            print(f"[dream] warn: extra fact source {label}: {skipped} fact(s) left out — the id is not a plain token "
                  "(A-Z a-z 0-9 _ . -, at most 64)", file=sys.stderr)
    return out


def _extra_fact(f):
    """A fact of an extra fact source: it carries `extra_source` (its label), never `store`. A key of its own, not
    `source`, which messages carry for their platform."""
    return bool(f.get("extra_source"))


def _main_store_fact(f):
    """A fact of the shared store: neither a chat store's (`store`) nor an extra source's (`extra_source`). The write
    paths of the holographic store (feedback, keywords, merges, confirmations) and the household / rules context use
    it."""
    return not f.get("store") and not _extra_fact(f)


def extra_sources_report(facts, unread=()):
    """[{label, facts}] of the configured extra sources, the count of each among *facts*; a source in *unread* (not
    read tonight: missing, unreadable, or the main store failed first) is {label, error: "not read"} instead of a
    count of 0. None when no extra source is configured — then the report carries no `extra_sources` key."""
    entries = extra_fact_sources_settings(quiet=True)
    if not entries:
        return None
    counts = {e["label"]: 0 for e in entries}
    for f in facts:
        if _extra_fact(f):
            counts[f["extra_source"]] = counts.get(f["extra_source"], 0) + 1
    return [{"label": label, "error": "not read"} if label in unread else {"label": label, "facts": n}
            for label, n in counts.items()]


def chat_stores_overview(window_days, home=None):
    """What every per-chat / per-user database holds — counts only, never text or ids: `read` shows all of them,
    otherwise only the promoted ones. None when `chat_stores` is off."""
    read, keys = chat_stores_settings()
    if not read and not keys:
        return None
    folder, scope = chat_store_dir(home)
    if not folder:
        return {"scope": scope, "stores": [], "missing": sorted(keys),
                "note": "holographic scope is not user / chat / thread — there are no per-chat databases"}
    stores = list_chat_stores(home)
    # Counted by SQL: a farm may hold thousands of databases, and the overview must not read their texts.
    cutoff = (_now() - timedelta(days=window_days)).strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for key, path in stores.items():
        if not read and key not in keys:
            continue
        try:
            c = _conn(path)
            try:
                where = (" where fact_id not in (select fact_id from forgotten)"
                         if c.execute("select 1 from sqlite_master where type='table' and name='forgotten'").fetchone()
                         else "")
                total, new = c.execute("select count(*), coalesce(sum(created_at > ?), 0) from facts" + where,
                                       (cutoff,)).fetchone()
            finally:
                c.close()
        except sqlite3.Error:
            rows.append({"store": key, "error": "unreadable", "promote": key in keys})
            continue
        rows.append({"store": key, "facts": total, "new": new, "promote": key in keys})
    return {"scope": scope, "stores": rows, "missing": sorted(keys - set(stores))}


def _message_store(source, chat_id, thread_id, user_id, scope):
    """The store key the turn of a message wrote to, under *scope*; None without a chat (or user)."""
    # The plugin strips the ids before they become a file name (`_user_key`, `_chat_key`); so must this.
    if scope == "user":
        user = str(user_id or "").strip()
        return store_key(source, user) if user else None
    chat = str(chat_id or "").strip()
    if not chat:
        return None
    thread = str(thread_id or "").strip() if scope == "thread" else ""
    return store_key(source, chat, thread or None)


def _own_store_message(source, chat_id, thread_id):
    """A message of a promoted chat that the trust rules leave out still corroborates its own chat's facts —
    unless it is machine speech or from an excluded thread."""
    if (source or "") in SETTINGS.UNTRUSTED_SOURCES:
        return False
    tid, cid = str(thread_id or ""), str(chat_id or "")
    return not (tid and tid in SETTINGS.EXCLUDED_THREADS.get(cid, ()))


def messages_for(fact, messages, by_store=None):
    """The messages that may corroborate *fact*: its own store's for a chat-store fact, the trusted ones else."""
    store = fact.get("store")
    if by_store is not None:
        return by_store.get(store, []) if store else by_store.get(None, [])
    if store:
        return [m for m in messages if m.get("store") == store]
    return [m for m in messages if not m.get("own_only")]


def messages_by_store(messages):
    """{store key: its messages, None: the trusted messages} for messages_for()."""
    out = {None: [m for m in messages if not m.get("own_only")]}
    for m in messages:
        if m.get("store"):
            out.setdefault(m["store"], []).append(m)
    return out


FACT_SOURCES = ("holographic", "none", "sqlite", "jsonl")


def fact_source():
    """Where candidate facts come from: `$DREAM_FACT_SOURCE` > dreaming.json
    `fact_source` > `holographic`. An unknown value is an error, not a silent
    "none": a typo must not quietly turn the dream into a memory-file checker."""
    raw = os.environ.get("DREAM_FACT_SOURCE") or SETTINGS.CONFIG.get("fact_source") or "holographic"
    src = str(raw).strip().lower()
    if src not in FACT_SOURCES:
        raise ValueError(f"fact_source {raw!r} is not one of {', '.join(FACT_SOURCES)}")
    return src


def fact_store_path(home=None):
    """Resolved path of the fact store: `$DREAM_FACT_STORE` > dreaming.json
    `fact_store_path` > (holographic only) Hermes `plugins.hermes-memory-store.db_path`
    > `$HERMES_HOME/memory_store.db`. `$HERMES_HOME`, `~` and relative paths are
    expanded the way the provider does it — an install that moved its store
    must not look empty to the dream. A generic source (`sqlite`, `jsonl`) has
    no default: None until `fact_store_path` is set. None too for holographic when
    the store's block cannot be read for sure (`hermes_config_unread`): the default
    database is a guess, maybe another one."""
    home = home or HOME
    raw = os.environ.get("DREAM_FACT_STORE") or SETTINGS.CONFIG.get("fact_store_path")
    if not raw:
        if fact_source() != "holographic" or ".".join(_STORE) in hermes_config_unread(home):
            return None
        raw = _hermes_plugin_db_path(home) or "memory_store.db"
    return _resolve_store_path(raw, home)


def _resolve_store_path(raw, home=None):
    """A store path as the config writes it: `$HERMES_HOME`, `~`, or relative to the home."""
    home = str(home or HOME)  # install.py passes a Path
    raw = str(raw).replace("${HERMES_HOME}", home).replace("$HERMES_HOME", home)
    raw = os.path.expanduser(raw)
    return raw if os.path.isabs(raw) else os.path.join(home, raw)


def provider_store_path(home=None):
    """The database holographic opens as the profile store, resolved as the provider resolves it — `db_path` of
    its block (default `$HERMES_HOME/memory_store.db`), `$HERMES_HOME` replaced, `~` expanded — and spelled as its
    `fact_store stats` gives it (`database`); or None when that cannot be known here: the block cannot be read for
    sure, the path keeps another variable (the core expands it, this pass does not), it is `:memory:`, or it is
    relative (the provider opens it from the gateway's working directory, not from the home)."""
    home = str(home or HOME)  # install.py passes a Path
    if ".".join(_STORE) in hermes_config_unread(home):
        return None
    raw = _hermes_plugin_db_path(home) or "$HERMES_HOME/memory_store.db"
    raw = str(raw).replace("${HERMES_HOME}", home).replace("$HERMES_HOME", home)
    if raw.strip() == ":memory:" or "$" in raw:
        return None
    raw = os.path.expanduser(raw)
    return str(Path(raw)) if os.path.isabs(raw) else None


def same_file(a, b):
    """Whether two paths name one file: the same file on disk when both exist, else the same resolved path."""
    if not a or not b:
        return False
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def reads_foreign_store(home=None):
    """Whether the pass reads a holographic database (`DREAM_FACT_STORE`, `fact_store_path`) that is certainly not the
    one the provider writes to. The agent's tools reach the provider's: ids and versions of two databases look alike,
    `expect` cannot tell them apart, and a confirmation went to a stranger's fact (review of 2026-12-22). A provider
    path that cannot be resolved here is no proof of that."""
    if fact_source() != "holographic":
        return False
    db, store = fact_store_path(home), provider_store_path(home)
    return bool(db and store) and not same_file(db, store)


def _env(name, default, cast=str):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        # `DREAM_MIN_SCORE=0,6` used to look applied (review of 3.3.1).
        print(f"[dream] warn: ${name}={raw!r} ignored (not {cast.__name__}) — {default!r} used", file=sys.stderr)
        return default


def _ignored(key, value, default):
    """`default`, with a warning naming the config value it replaces: a bad number used to fall back in silence."""
    print(f"[dream] warn: {key}={value!r} in dreaming.json ignored — {default!r} used", file=sys.stderr)
    return default


def _trust_switch(cfg, key):
    """A trust switch of dreaming.json: true / false only. Anything else trusts nothing — `"false"` as a string
    turned trust ON (review of 3.3.1)."""
    value = cfg.get(key, True)
    return value if isinstance(value, bool) else _ignored(key, value, False)


def _parse_excluded_threads(env_value, cfg_value):
    """``{chat_id: {thread_id, …}}`` from ``DREAM_EXCLUDED_THREADS``
    ("chat:thread,chat:thread") or from the config mapping. A malformed entry is
    dropped, never raised: a typo here must not take the nightly pass down."""
    out = {}
    if env_value is not None:
        for pair in env_value.split(","):
            chat, _, thread = pair.partition(":")
            chat, thread = chat.strip(), thread.strip()
            if chat and thread:
                out.setdefault(chat, set()).add(thread)
        return out
    if not isinstance(cfg_value, dict):
        return out
    for chat, threads in cfg_value.items():
        chat = str(chat).strip()
        if not chat or not isinstance(threads, (list, tuple, set)):
            continue
        ids = {str(t).strip() for t in threads if str(t).strip()}
        if ids:
            out[chat] = ids
    return out


# UTC by any of its names needs no zone database: without the `tzdata` package (Windows, slim containers) zoneinfo
# knows no names at all, and the default "UTC" was reported as an unknown zone on every run.
_UTC_NAMES = {"utc", "etc/utc", "gmt", "etc/gmt", "z", "zulu", "universal", "etc/universal"}


def _tz(name):
    name = str(name or "").strip()
    if not name or name.lower() in _UTC_NAMES:
        return timezone.utc
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 — unknown zone → UTC with a warning
            hint = ""
            try:
                import zoneinfo
                if not zoneinfo.available_timezones():
                    hint = " (this Python has no zone database: pip install tzdata)"
            except Exception:  # noqa: BLE001 — the hint is optional
                pass
            print(f"[dream] warn: unknown timezone {name!r}, using UTC{hint}", file=sys.stderr)
    return timezone.utc


# The effective settings, one object. Before 3.0 they were 41 module globals that configure() set one by one
# through a 12-line `global` list, and every function read them implicitly. Now configure() builds a whole
# Settings and swaps it in; code reads `SETTINGS.MIN_SCORE`, so where a value comes from is visible. `dream.MIN_SCORE` still reads (module __getattr__ at the end of the file — gates of an
# older install read `dream.LOCAL_TZ`, `dream.CONFIG`), but writing it raises: it would change nothing the pass
# reads. Change a setting through configure(), or on SETTINGS in a test.
_SETTING_NAMES = (
    "CONFIG", "LOCAL_TZ", "WEIGHTS", "MIN_SCORE", "MIN_MENTIONS", "NEW_FACTS_CAP", "PUBLISH_CAP",
    "MD_ASK_COOLDOWN_DAYS", "MD_CONFIRMED_COOLDOWN_DAYS", "SEEN_COOLDOWN_DAYS",
    "TRUSTED_CHAT_IDS", "TRUST_PRIVATE",
    "TRUST_NO_CHAT", "EXCLUDED_THREADS", "UNTRUSTED_SOURCES", "EXCLUDE_PATTERNS",
    "STOPWORDS", "TOKEN_MIN_LATIN", "TOKEN_MIN_OTHER", "ALIAS_RULES",
    "PROFILE_HINT_RE", "PROFILE_CATEGORIES", "DIARY_HEADING", "DIARY_SECTION_RE",
    "DIARY_KEEP_SECTIONS", "DURABLE_MEMORY_PATHS", "MEMORY_CHAR_LIMITS",
    "PINNED_MARKERS", "PROBES", "REJECT_REASK_DAYS", "MEMORY_LOSS_ALERT_FRACTION", "DIARY_PATH",
    "PROMOTION_COOLDOWN_DAYS", "PENDING_DIR", "PENDING_ALERT_MIN", "PENDING_ALERT_DAYS",
    "FEEDBACK_TRUST_FLOOR", "FEEDBACK_CAP", "KEYWORDS_ENABLED", "KEYWORDS_CAP",
    "FEEDBACK_FLOOR_EXPLICIT", "JUDGE",
    "DUP_ENABLED", "DUP_MIN_CONTAINMENT", "DUP_PER_NIGHT", "DUP_COOLDOWN_DAYS", "DUP_MAX_PAIR_CHECKS",
    "DUP_MAX_CHARS", "PASS_MEMORY_MB",
)


JUDGE_MODES = ("off", "shadow", "veto")
# The names only: dream_judge.py holds the endpoints and is not loaded while the judge is off.
JUDGE_PROVIDERS = ("jev", "openai")
# Phase 0 measured the judge down to 0.50; below it a veto rests on answers nobody checked.
JUDGE_MIN_TAU = 0.5
JudgeSettings = namedtuple("JudgeSettings", "mode providers tau send_trusted send_from send_sources "
                                            "send_fact_stores send_no_chat_sessions max_attempts max_cost_usd problem")


def _plain_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def judge_settings(raw):
    """The JudgeSettings of a `judge` section (3.3.0). The schema is strict: a section it does not understand turns
    the judge off, and `problem` says why — nothing is sent on a guess."""
    def off(why):
        return JudgeSettings("off", ("jev",), 0.5, False, frozenset(), frozenset(), frozenset(), False, 0, 0.0,
                             f"judge: {why}")

    if not isinstance(raw, dict):
        return off("the section is not an object")
    unknown = sorted(set(raw) - set(DEFAULT_CONFIG["judge"]))
    if unknown:
        return off(f"unknown key(s) {', '.join(map(str, unknown))}")
    mode = raw.get("mode", "off")
    if mode not in JUDGE_MODES:
        return off(f"mode {mode!r} is not one of {', '.join(JUDGE_MODES)}")
    providers = raw.get("providers")
    if (not isinstance(providers, list) or not providers or len(set(map(str, providers))) != len(providers)
            or any(p not in JUDGE_PROVIDERS for p in providers)):
        return off(f"providers must list {' and / or '.join(JUDGE_PROVIDERS)}, each once (the first is asked first)")
    tau = raw.get("tau", 0.5)
    if not _plain_number(tau) or not JUDGE_MIN_TAU <= tau <= 1:
        return off(f"tau must be a number from {JUDGE_MIN_TAU} to 1")
    send_from = raw.get("send_from", [])
    if send_from == "trusted":
        trusted, chats = True, frozenset()
    elif isinstance(send_from, list) and all(
            (isinstance(c, str) and c.strip()) or (isinstance(c, int) and not isinstance(c, bool)) for c in send_from):
        trusted, chats = False, frozenset(str(c).strip() for c in send_from)
    else:
        return off('send_from must be "trusted" or a list of chat ids')
    names = {}
    for key in ("send_sources", "send_fact_stores"):
        value = raw.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            return off(f"{key} must be a list of names")
        names[key] = value
    no_chat = raw.get("send_no_chat_sessions", False)
    if not isinstance(no_chat, bool):
        return off("send_no_chat_sessions must be true or false")
    attempts = raw.get("max_attempts", 250)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
        return off("max_attempts must be a whole number, 0 or more")
    cost = raw.get("max_cost_usd", 0.05)
    if not _plain_number(cost) or cost < 0:
        return off("max_cost_usd must be a number, 0 or more")
    return JudgeSettings(mode, tuple(providers), float(tau), trusted, chats,
                         frozenset(v.strip() for v in names["send_sources"]),
                         frozenset(_promote_key(v) for v in names["send_fact_stores"]), no_chat, attempts,
                         float(cost), None)


class Settings:
    """The effective settings of one config (see configure()). Slots: a misspelt name raises instead of adding a
    setting nobody reads."""
    __slots__ = _SETTING_NAMES


SETTINGS_GENERATION = 0  # bumped by configure(): what is cached by the settings is cached by this


def configure(cfg):
    """Build the Settings of `cfg` (a merged config, see load_config()) and make them the module's. The whole
    object is swapped in at the end: a config that fails half-way leaves the previous settings as they were."""
    global SETTINGS, SETTINGS_GENERATION
    s = Settings()
    s.CONFIG = cfg
    # A timezone the config does not mention is filled in by load_config()
    # from Hermes' own config.yaml, so here it is simply used.
    s.LOCAL_TZ = _tz(_env("DREAM_TIMEZONE", cfg.get("timezone")))
    s.WEIGHTS = dict(DEFAULT_CONFIG["weights"], **(cfg.get("weights") or {}))
    gates = cfg.get("gates") or {}
    s.MIN_SCORE = _env("DREAM_MIN_SCORE", float(gates.get("min_score", 0.55)), float)
    s.MIN_MENTIONS = _env("DREAM_MIN_MENTIONS", int(gates.get("min_mentions", 3)), int)
    s.NEW_FACTS_CAP = _env("DREAM_NEW_FACTS_CAP", int(gates.get("new_facts_cap", 30)), int)
    s.PUBLISH_CAP = int(gates.get("publish_cap", 15))
    s.MD_ASK_COOLDOWN_DAYS = _env("DREAM_MD_ASK_COOLDOWN_DAYS",
                                int(gates.get("md_ask_cooldown_days", 14)), int)
    s.MD_CONFIRMED_COOLDOWN_DAYS = _env("DREAM_MD_CONFIRMED_COOLDOWN_DAYS",
                                      int(gates.get("md_confirmed_cooldown_days", 90)), int)
    s.PROMOTION_COOLDOWN_DAYS = _env("DREAM_PROMOTION_COOLDOWN_DAYS",
                                   int(gates.get("promotion_cooldown_days", 3)), int)
    # Two settings, two parses: a bad cap used to reset the floor too, and an explicit
    # override silently became the provider's value (Codex review of 2.7.1).
    raw_floor = gates.get("feedback_trust_floor")
    try:
        s.FEEDBACK_TRUST_FLOOR = 0.3 if raw_floor is None else float(raw_floor)
        if not 0.0 <= s.FEEDBACK_TRUST_FLOOR <= 1.0:
            raise ValueError(raw_floor)
    except (TypeError, ValueError):
        s.FEEDBACK_TRUST_FLOOR, raw_floor = 0.3, None  # unusable override = no override
    try:
        s.FEEDBACK_CAP = int(gates.get("feedback_cap", 5))
    except (TypeError, ValueError):
        s.FEEDBACK_CAP = _ignored("feedback_cap", gates.get("feedback_cap"), 5)
    # Whether the floor above is a deliberate override. Unset, `feedback_floor()`
    # asks the provider instead of guessing (resolved lazily: one config read per
    # run, and only for the holographic source).
    s.FEEDBACK_FLOOR_EXPLICIT = raw_floor is not None
    kw = cfg.get("keywords") if isinstance(cfg.get("keywords"), dict) else {}
    s.KEYWORDS_ENABLED = kw.get("enabled") is True
    try:
        s.KEYWORDS_CAP = max(0, int(kw.get("cap", 10)))
    except (TypeError, ValueError):
        s.KEYWORDS_CAP = _ignored("keywords.cap", kw.get("cap"), 10)
    dup = cfg.get("duplicates") if isinstance(cfg.get("duplicates"), dict) else {}
    s.DUP_ENABLED = dup.get("enabled", True) is not False
    defaults = DEFAULT_CONFIG["duplicates"]
    # One setting, one parse: a bad `per_night` must not reset the containment too.
    for name, key, cast, low in (("DUP_MIN_CONTAINMENT", "min_containment", float, 0.0),
                                 ("DUP_PER_NIGHT", "per_night", int, 0),
                                 ("DUP_COOLDOWN_DAYS", "question_cooldown_days", int, 0),
                                 ("DUP_MAX_PAIR_CHECKS", "max_pair_checks", int, 1),
                                 ("DUP_MAX_CHARS", "max_chars", int, 1)):
        raw = dup.get(key, defaults[key])
        try:
            value = cast(raw)
            if value < low or (key == "min_containment" and value > 1.0) or value != value:
                raise ValueError(raw)
        except (TypeError, ValueError):
            value = _ignored(f"duplicates.{key}", raw, defaults[key])
        setattr(s, name, value)
    corr = cfg.get("corroboration") if isinstance(cfg.get("corroboration"), dict) else {}
    raw = corr.get("memory_mb", DEFAULT_CONFIG["corroboration"]["memory_mb"])
    try:
        s.PASS_MEMORY_MB = float(raw)
        if isinstance(raw, bool) or not 1 <= s.PASS_MEMORY_MB < float("inf"):
            raise ValueError(raw)
    except (TypeError, ValueError):
        s.PASS_MEMORY_MB = _ignored("corroboration.memory_mb", raw, DEFAULT_CONFIG["corroboration"]["memory_mb"])
    pend = cfg.get("pending") or {}
    s.PENDING_DIR = str(pend.get("dir") or "pending/memory")
    # Two settings, two parses — a bad `alert_days` reset a good `alert_min` too (review of 3.3.1).
    try:
        s.PENDING_ALERT_MIN = int(pend.get("alert_min", 5))
    except (TypeError, ValueError):
        s.PENDING_ALERT_MIN = _ignored("pending.alert_min", pend.get("alert_min"), 5)
    try:
        s.PENDING_ALERT_DAYS = int(pend.get("alert_days", 7))
    except (TypeError, ValueError):
        s.PENDING_ALERT_DAYS = _ignored("pending.alert_days", pend.get("alert_days"), 7)
    s.SEEN_COOLDOWN_DAYS = _env("DREAM_SEEN_COOLDOWN_DAYS",
                              int(gates.get("seen_cooldown_days", 14)), int)
    env_chats = os.environ.get("DREAM_TRUSTED_CHAT_IDS")
    if env_chats is None:  # legacy name kept for existing installs
        env_chats = os.environ.get("DREAM_FAMILY_CHAT_IDS")
    if env_chats is not None:
        s.TRUSTED_CHAT_IDS = {c.strip() for c in env_chats.split(",") if c.strip()}
    else:
        s.TRUSTED_CHAT_IDS = {str(c).strip() for c in (cfg.get("trusted_chat_ids") or []) if str(c).strip()}
    s.TRUST_PRIVATE = _trust_switch(cfg, "trust_private_chats")
    s.TRUST_NO_CHAT = _trust_switch(cfg, "trust_sessions_without_chat")
    s.EXCLUDED_THREADS = _parse_excluded_threads(
        os.environ.get("DREAM_EXCLUDED_THREADS"), cfg.get("excluded_threads"))
    env_sources = os.environ.get("DREAM_UNTRUSTED_SOURCES")
    raw_sources = (env_sources.split(",") if env_sources is not None
                   else (cfg.get("untrusted_sources") or []))
    # Machine-paced sources are not configurable away: a job prompt, a subagent
    # brief and a tool-driven turn are never speech. A list in dreaming.json
    # replaces the default instead of extending it, and the shipped example once
    # listed only `cron` (Codex review of 2.7.2, 2026-10-14).
    s.UNTRUSTED_SOURCES = set(ALWAYS_UNTRUSTED_SOURCES) | {str(s).strip() for s in raw_sources if str(s).strip()}
    s.EXCLUDE_PATTERNS = []
    for pat in (cfg.get("exclude_patterns") or []):
        try:
            s.EXCLUDE_PATTERNS.append(re.compile(str(pat), re.IGNORECASE))
        except re.error as exc:
            print(f"[dream] warn: exclude_patterns {pat!r} ignored: {exc}", file=sys.stderr)
    s.STOPWORDS = set(RU_STOP) | set(EN_STOP) | OTHER_STOP | OTHER_TEMPORAL_STOP | OTHER_POLARITY_STOP
    s.STOPWORDS |= {_norm(w) for w in (cfg.get("agent_names") or []) if w}
    s.STOPWORDS |= {_norm(w) for w in (cfg.get("extra_stopwords") or []) if w}
    tml = cfg.get("token_min_len") or {}
    s.TOKEN_MIN_LATIN = int(tml.get("latin", 4))
    s.TOKEN_MIN_OTHER = int(tml.get("other", 5))
    s.ALIAS_RULES = [r for r in (cfg.get("alias_rules") or []) if isinstance(r, dict)]
    terms = [t for t in (cfg.get("profile_hint_terms") or []) if t]
    s.PROFILE_HINT_RE = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(_norm(t)) for t in terms) + r")",
        re.IGNORECASE) if terms else None
    s.PROFILE_CATEGORIES = {_norm(c) for c in (cfg.get("profile_categories") or [])}
    diary = cfg.get("diary") or {}
    s.DIARY_HEADING = str(diary.get("heading") or "## Dream").strip()
    s.DIARY_SECTION_RE = re.compile(rf"^{re.escape(s.DIARY_HEADING)} \d{{4}}-\d{{2}}-\d{{2}}",
                                  re.MULTILINE)
    s.DIARY_KEEP_SECTIONS = _env("DREAM_DIARY_KEEP", int(diary.get("keep_sections", 90)), int)
    s.DIARY_PATH = str(diary.get("path") or "memories/DREAMS.md")
    s.DURABLE_MEMORY_PATHS = list(cfg.get("durable_memory_paths") or [])
    s.MEMORY_CHAR_LIMITS = dict(cfg.get("memory_char_limits") or {})
    s.PINNED_MARKERS = [str(m) for m in (cfg.get("pinned_markers") or []) if m]
    s.PROBES = [str(m).strip() for m in (cfg.get("probes") or []) if str(m or "").strip()]
    try:
        s.REJECT_REASK_DAYS = max(0, int(cfg.get("reject_reask_days", 180)))
    except (TypeError, ValueError):
        s.REJECT_REASK_DAYS = _ignored("reject_reask_days", cfg.get("reject_reask_days"), 180)
    # A share of the entries: above 1 the guard never fires, and NaN compares false with everything.
    raw_fraction = cfg.get("memory_loss_alert_fraction", 0.25)
    try:
        s.MEMORY_LOSS_ALERT_FRACTION = float(raw_fraction)
        if not 0.0 < s.MEMORY_LOSS_ALERT_FRACTION <= 1.0:
            raise ValueError(raw_fraction)
    except (TypeError, ValueError):
        s.MEMORY_LOSS_ALERT_FRACTION = _ignored("memory_loss_alert_fraction", raw_fraction, 0.25)
    s.JUDGE = judge_settings(cfg.get("judge"))
    if s.JUDGE.problem:
        print(f"[dream] warn: {s.JUDGE.problem} — the cloud judge is off", file=sys.stderr)
    SETTINGS = s
    SETTINGS_GENERATION += 1


def load_for_home(home, cfg_path=None):
    """Point this module at a Hermes home and apply that home's config — the one call every loader of dream.py
    makes after `exec_module` (the CLI, install.py, the extraction gate, dream-reject.py, the tests). Two steps
    by hand, `HOME = …` then `configure(load_config())`, let a loader forget the second and read the config and
    fact store of another home (dream-reject.py did until 3.0). `cfg_path` as `--config`: $DREAM_CONFIG or
    `<home>/dreaming.json` when None. The import itself reads no file: the module starts on the defaults."""
    global HOME
    HOME = str(home)
    configure(load_config(cfg_path))


# Threshold of stemmed containment above which a rewording counts as the same
# fact (shared by memory dedupe and the reject list).
REJECT_MATCH_THRESHOLD = 0.62


def _load_lang(path=None):
    """dream_lang.py next to this file: the word lists and patterns of every language the pass reads. Unlike
    holo_screen.py and dream_yaml.py it has no stand-in — without it the pass cannot tell a word from a stopword —
    so a missing or broken copy fails the import, and the gates report it as dream_error."""
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "dream_lang.py")
    spec = importlib.util.spec_from_file_location("_dream_lang", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_LANG = _load_lang()
# from dream_lang.py (3.0)
(RU_STOP, RU_TEMPORAL_STOP, RU_POLARITY_STOP, EN_STOP, OTHER_STOP, OTHER_TEMPORAL_STOP, OTHER_POLARITY_STOP,
 TEMPORAL_STOP, POLARITY_STOP) = (
    _LANG.RU_STOP, _LANG.RU_TEMPORAL_STOP, _LANG.RU_POLARITY_STOP, _LANG.EN_STOP, _LANG.OTHER_STOP,
    _LANG.OTHER_TEMPORAL_STOP, _LANG.OTHER_POLARITY_STOP, _LANG.TEMPORAL_STOP, _LANG.POLARITY_STOP)


def _conn(path):
    """A read-only connection. The path goes in as a file URI: spliced in raw, a '#' cut it short together with
    `?mode=ro` — SQLite opened, and created, a file of the shorter name for writing — and a '%' read as an escape
    (review of 2026-11-17)."""
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _now():
    return datetime.now(timezone.utc)


def _parse_ts(s):
    try:
        return datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _fold(s):
    """Unicode NFC plus ё→е.

    The same word arrives in different shapes: "ёлка"/"елка" are two strings,
    and a decomposed "й" (и + U+0306) is a third one after a copy-paste out of
    a browser. Both broke comparison silently — the tokens simply did not meet
    (external review, 2026-10-07)."""
    return unicodedata.normalize("NFC", s or "").replace("ё", "е").replace("Ё", "Е")


def _norm(s):
    return re.sub(r"\s+", " ", _fold(s).lower()).strip()


# ---------------------------------------------------------------------------
# Tokenization
# ---------------------------------------------------------------------------

# Reply quote: [Replying to: "…"] — the quoted text (group "text") is unwrapped, not cut. Hermes writes it as
# `[Replying to{who}: "{text}"]` (gateway/inbound_reply_context.py), who being " your previous message" or a cron
# delivery's note in brackets. A quote that opens with a quote mark ends at a quote mark before "]": the first "]"
# alone ended "…the Vespa [1] is…" at "[1", and the rest of the agent's message counted as the person's own words
# (review of 2026-11-17). Without such an ending (a quote cut short) it ends at the first "]", as it always did.
REPLY_QUOTE_RE = re.compile(
    r'\[replying\s+to(?:\s+your\s+previous\s+message|\s+an\s+earlier\s+scheduled\s+cron\s+delivery\s*\([^)\n]*\))?'
    r':?\s*(?P<q>[«"“])?(?P<text>.*?)(?(q)[»"”]|[»"”]?)\s*\]',
    re.IGNORECASE | re.DOTALL)
# Voice message: [The user sent a voice message~ Here's what they said: "…"].
# The transcript is human speech and must be unwrapped like a reply quote:
# wrapped in brackets it yielded 0 tokens, i.e. voice messages (78 of 1103 in
# 60 days on live data) corroborated nothing. Image descriptions (`sent an
# image`) deliberately stay metadata: that is the model's retelling, not words
# of a human. The transcript (group "text") ends as a reply quote does: a "]" inside it ("…[music] …", "[inaudible]")
# ended it there, and the words after it were cut with the bracket as metadata (review of 2026-11-17). Hermes since
# writes a transcript as a plain quoted line with `[User sent audio: …]` after it: the person's words already.
VOICE_QUOTE_RE = re.compile(
    r'\[the user sent a voice message[^:\]]*:\s*(?P<q>[«"“])?(?P<text>.*?)(?(q)[»"”]|[»"”]?)\s*\]',
    re.IGNORECASE | re.DOTALL)

# Harness envelopes: context-compaction banner and skill-body injection. They
# are role=user in history but contain no human text — big English blocks that
# any English fact latches onto through generic words ("context"+"unless").
# Live case: a dead fact survived 34 nights on 30 "mentions in 12 days" — all
# 30 were compaction banners.
HARNESS_ENVELOPE_RE = re.compile(
    r"^\s*\[(?:context\s+compaction|important:\s*the\s+user\s+has\s+invoked)",
    re.IGNORECASE)
# Service text the harness persists as an ordinary message. Matched ANYWHERE in
# the text, not just at the start: the core glues the todo snapshot into a real
# reply, and a failure notice can be quoted (exact strings from Hermes 0.21.5 —
# tools/todo_tool.py:21, agent/turn_failure_copy.py:39-45,208).
HARNESS_INSERTS = (
    "[Your active task list was preserved across context compression]",
    "Your request was not processed. Send it again if you still want me to carry it out.",
    "This turn did not complete. Some actions may already have run; verify their effects",
    "Operation interrupted: waiting for model response (",
    "Operation interrupted.",
)


# The fenced recall Hermes adds to a turn (agent/memory_context.build_memory_context_block); an unclosed one runs to
# the end of the text (a row cut by compaction).
MEMORY_CONTEXT_RE = re.compile(r"<memory-context>.*?(?:</memory-context>|\Z)", re.DOTALL)


def is_harness_envelope(text):
    """True for harness service inserts that are not human speech."""
    raw = text or ""
    if HARNESS_ENVELOPE_RE.match(raw):
        return True
    return any(ins in raw for ins in HARNESS_INSERTS)


# A URL is a locator, not speech, and has no place in corroboration. It broke
# it from both sides: tracking params (`fbclid`, `tn__`, `cft__`) longer than 8
# chars became "distinctive" tokens where ONE match suffices; and host+path do
# not help either — two DIFFERENT links share `facebook`+`posts`, i.e. an
# overlap ≥2 and a false mention. A bare URL now yields 0 tokens (a link alone
# is not a durable fact), words around it are untouched.
URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def strip_urls(text):
    return URL_RE.sub(" ", text or "")


TOKEN_RE = re.compile(r"[^\W\d_][\w\-]*", re.UNICODE)

# from dream_lang.py (3.0)
(_HAN_KANA, _HANGUL, _SEA, UNSEGMENTED_RE, _SEA_RE, _HIRAGANA_RE, _HAN_RE, CJK_FUNCTION, TH_FUNCTION, FILLER_RUNS) = (
    _LANG._HAN_KANA, _LANG._HANGUL, _LANG._SEA, _LANG.UNSEGMENTED_RE, _LANG._SEA_RE, _LANG._HIRAGANA_RE,
    _LANG._HAN_RE, _LANG.CJK_FUNCTION, _LANG.TH_FUNCTION, _LANG.FILLER_RUNS)


def is_gram(token):
    """True for an n-gram of unsegmented script (see UNSEGMENTED_RE), False for a word."""
    return bool(token) and UNSEGMENTED_RE.match(token[0]) is not None


def gram_weight(gram):
    """How much one shared n-gram is worth: 1, or ½ with a function character / all kana, 0 for no topic."""
    if _SEA_RE.match(gram):
        return 0.0 if any(gram in w for w in TH_FUNCTION) else 1.0
    hits = sum(c in CJK_FUNCTION for c in gram)
    if hits == len(gram):  # before the kana rule: には, ので are particles, not half a word (review 2026-10-13)
        return 0.0
    return 0.5 if hits or _HIRAGANA_RE.fullmatch(gram) else 1.0


def run_grams(run):
    """Content n-grams of one unsegmented run; a run of one character (a lone 猫 between Latin words) gives none."""
    if run in FILLER_RUNS:
        return set()
    n = 3 if _SEA_RE.match(run) else 2
    if len(run) < n:
        return set()
    return {g for g in (run[i:i + n] for i in range(len(run) - n + 1)) if gram_weight(g) > 0}


# The wide tokenizer (3.2.0) keeps words of three letters and more: a fact of short words («Гоша пьёт кофе по
# утрам», "Bob likes tea") had one token or none under the usual minimum, and nothing ever mentioned it (Laya
# experiment, 2026-10-22). Only such facts are read wide, and the messages are read wide only against them; the
# short function words the usual minimum used to drop are WIDE_STOP.
WIDE_TOKEN_MIN = 3
WIDE_STOP = _LANG.WIDE_STOP


def _keep_token(tok, wide=False):
    if tok in SETTINGS.STOPWORDS:
        return False
    if wide:
        return len(tok) >= WIDE_TOKEN_MIN and tok not in WIDE_STOP
    if tok.isascii():
        return len(tok) >= SETTINGS.TOKEN_MIN_LATIN
    return len(tok) >= SETTINGS.TOKEN_MIN_OTHER


def _raw_tokens(text, wide=False):
    """Significant tokens of an already unwrapped string (brackets are metadata): words, and the n-grams of the
    runs of unsegmented script (cut out first, so "ACME的老板" gives the word "acme" and the pair "老板")."""
    low = re.sub(r"\[[^\]]*\]", " ", strip_urls(_fold(text))).lower()
    grams = set()
    for run in UNSEGMENTED_RE.findall(low):
        grams |= run_grams(run)
    words = {w for w in TOKEN_RE.findall(UNSEGMENTED_RE.sub(" ", low)) if _keep_token(w, wide)}
    return words | (grams - SETTINGS.STOPWORDS)


def sig_tokens(text, wide=False):
    """Signature tokens: Unicode words without stopwords (Latin ≥4, other ≥5 chars; with *wide*, ≥3 — see
    WIDE_TOKEN_MIN).

    Reply quotes and voice transcripts are unwrapped BEFORE bracket blocks are
    cut: a family reply to a message about an entry is a mention of the entry
    (otherwise a short "yes, still Vespa" gives 0 tokens and the dream asks the
    same thing every night). Other [..] blocks (sender tags, [id=N], image
    descriptions) are still cut as metadata."""
    raw = text or ""
    # A reply quote counts only when the person added words of their own. A bare
    # "ок" under a quoted cron report used to corroborate everything the report
    # mentioned — including the entries it proposed to drop (external review,
    # 2026-10-07). The live case that put the unwrapping here ("Да, всё ещё
    # Vespa") keeps working: its tail has its own tokens.
    # A voice transcript is the person's own words even under a quote: cut with the quote, a voice answer to a
    # question ("[Replying to: …] [voice: «I still ride the same scooter»]") corroborated nothing (review of 2026-11-17).
    tail = VOICE_QUOTE_RE.sub(lambda m: " " + m.group("text") + " ", REPLY_QUOTE_RE.sub(" ", raw))
    tail_tokens = _raw_tokens(tail, wide)
    quoted = " ".join(m.group("text") for m in REPLY_QUOTE_RE.finditer(raw))
    if not tail_tokens and quoted:
        return set()
    if quoted and MACHINE_QUOTE_RE.search(quoted):
        # Quoting a machine (a cron report, a script block) is not speech about
        # the subject, however much the person adds around it.
        return tail_tokens
    unwrapped = REPLY_QUOTE_RE.sub(lambda m: " " + m.group("text") + " ", raw)
    unwrapped = VOICE_QUOTE_RE.sub(lambda m: " " + m.group("text") + " ", unwrapped)
    return _raw_tokens(unwrapped, wide)


def fact_tokens(text):
    """The tokens a fact is corroborated by: sig_tokens, or the wide ones for a fact of short words (fewer than two
    word stems the usual way, and no n-grams)."""
    toks = sig_tokens(text)
    if any(is_gram(t) for t in toks) or len({_stem(t) for t in toks}) >= 2:
        return toks
    return sig_tokens(text, wide=True)


def _is_wide(item_tokens):
    """Whether a fact's tokens came from the wide tokenizer (a word under the usual minimum among them)."""
    return any(not is_gram(t) and len(t) < (SETTINGS.TOKEN_MIN_LATIN if t.isascii() else SETTINGS.TOKEN_MIN_OTHER)
               for t in item_tokens)


@functools.lru_cache(maxsize=16384)
def _wide_stems(text, generation):
    """Stems of a message read wide, for comparing it with a fact of short words. *generation*: see _sentence_stems."""
    return frozenset(_stems(sig_tokens(text, wide=True)))


MACHINE_QUOTE_RE = re.compile(
    r"cronjob\s+response|##\s*script\s+output|\[dream[\]-]|wakeagent", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _missing_db(db, what):
    """A database the core has not created yet is 'nothing to work with', not a
    crash. On a fresh install `memory_store.db` appears with the first stored
    fact and `state.db` with the first session; without this the nightly job
    reported a traceback-flavoured `dream_error` every night until then."""
    if os.path.exists(db):
        return False
    print(f"[dream] note: {db} does not exist yet — {what}", file=sys.stderr)
    return True


FACT_FIELDS = ["fact_id", "content", "category", "tags", "trust_score", "retrieval_count",
               "helpful_count", "created_at", "updated_at"]
# Generic sources (`sqlite`, `jsonl`): column / key names of the user's own
# store. Only `id` and `content` are required; a missing optional field gets the
# neutral value the holographic store would have (trust 0.5, no retrievals) —
# the score is then carried by corroboration, as it mostly is anyway.
DEFAULT_FACT_COLUMNS = {"id": "id", "content": "content", "created_at": "created_at",
                        "updated_at": "updated_at", "category": "category", "tags": "tags",
                        "trust": "trust"}


def load_facts(db=None):
    """Facts of the configured source (`fact_source`) as dicts with FACT_FIELDS.

    `holographic` — the Hermes holographic provider's SQLite `facts` table;
    `sqlite` — any SQLite table, columns mapped by `fact_columns`;
    `jsonl` — one JSON object per line, keys mapped the same way;
    `none` — no fact store: the dream works on the memory files alone.
    Every store is opened read-only. `db` forces the holographic schema at that
    path (tests and old callers)."""
    src = "holographic" if db else fact_source()
    if src == "none":
        return []
    path = db or fact_store_path()
    if not path:
        why = ("plugins.hermes-memory-store of config.yaml cannot be read for sure" if src == "holographic"
               else "fact_store_path is not set")
        print(f"[dream] note: fact_source={src} but {why} — no facts", file=sys.stderr)
        return []
    if _missing_db(path, "treating the fact store as empty"):
        return []
    if src == "holographic":
        return _load_holographic(path)
    cols = dict(DEFAULT_FACT_COLUMNS, **(SETTINGS.CONFIG.get("fact_columns") or {}))
    return _read_generic_facts(path, src, cols, SETTINGS.CONFIG.get("fact_table"))


def _read_generic_facts(path, src, cols, table):
    """The facts of a generic store at *path* (`sqlite`: *table*; `jsonl`), keys mapped by *cols*. Shared by the
    configured source (`load_facts`) and each extra one (`load_extra_facts`), which bring their own table and columns."""
    raw = _load_generic_sqlite(path, cols, table) if src == "sqlite" else _load_jsonl(path, cols)
    unread = [(cols[k], r.get(cols[k])) for r in raw for k in ("created_at", "updated_at")
              if r.get(cols[k]) not in (None, "") and _ts_text(r.get(cols[k])) is None]
    if unread:  # the value itself is not quoted: a wrong column mapping makes it a slice of fact text (3.12.0)
        print(f"[dream] warn: {len(unread)} time value(s) in {'/'.join(sorted({c for c, _ in unread}))} of "
              f"{path} cannot be read — those facts have no age", file=sys.stderr)
    return [f for f in (_normalize_fact(r, cols) for r in raw) if f]


def _load_holographic(db):
    """The facts of a holographic store. A fact with a tombstone is forgotten even when its row is still in `facts`
    (#54: the provider's forget deletes the row, but an import, a restore or another writer can bring it back): left
    out here, before any section counts it, takes a place or numbers a question — the scrub of the output would drop
    it anyway, and a question counted for it woke the agent with nothing to ask, night after night."""
    rows = []
    c = _conn(db)
    try:
        # One state of the store for every read below, as in dream_experience.py: a change between two of them gave the
        # new text the origin of the old one, an agent's guess read as said by the person (review of 2026-12-22).
        c.execute("BEGIN")
        origins = _fact_origins(c)
        heads = _fact_heads(c)
        query = "select " + ",".join(FACT_FIELDS) + " from facts"
        if c.execute("select 1 from sqlite_master where type='table' and name='forgotten'").fetchone():
            (kept,) = c.execute("select count(*) from facts join forgotten using (fact_id)").fetchone()
            if kept:
                print(f"[dream] note: {kept} fact(s) of {db} have a tombstone but their row is still in `facts` — "
                      "left out as forgotten", file=sys.stderr)
            query += " where fact_id not in (select fact_id from forgotten)"
        for r in c.execute(query):
            row = dict(zip(FACT_FIELDS, r))
            row["tags"], row["keywords"] = split_keywords(row.get("tags"))
            head = heads.get(row["fact_id"])
            origin = origins.get(row["fact_id"])
            # An older provider wrote the text over, and no writer has put the versions in line yet: that a person stands
            # behind it was said of the text before it. An agent's guess stays one: it is asked about, not confirmed.
            if origin and (origin == "inferred" or head is None or head[1] == row["content"]):
                row["origin"] = origin
            if head is not None and head[1] == row["content"]:  # only the version that holds this very text
                row["version_id"], row["recorded_at"] = head[0], head[2]
                row["replaced"] = bool(head[3])
            rows.append(row)
    finally:
        c.close()  # the sqlite3 context manager commits but does NOT close
    return rows


ORIGINS = ("said", "confirmed", "inferred")


def _fact_origins(conn):
    """{fact_id: origin} (holographic >= 0.15.0): who stands behind a fact's current text — `said` (a person said
    it), `confirmed`, `inferred` (an agent's conclusion). An inference or an unknown origin a person confirmed since
    reads as `confirmed`, as the provider shows it. Unknown (stored before 0.15.0, or an older schema: the column
    and the table appear on a writer's open) is left out. Read-only; never part of the `facts` query, which the
    provider keeps stable for this reader."""
    if "src_origin" not in _table_columns(conn, "fact_versions"):
        return {}
    try:
        out = {fid: o for fid, o in conn.execute(
            "SELECT fact_id, src_origin FROM fact_versions WHERE status = 'current'") if o in ORIGINS}
        if _table_columns(conn, "fact_confirmations"):
            for (fid,) in conn.execute("SELECT DISTINCT fact_id FROM fact_confirmations"):
                if out.get(fid) in (None, "inferred"):
                    out[fid] = "confirmed"
        return out
    except sqlite3.Error:
        return {}


def _fact_heads(conn):
    """{fact_id: (version_id, text, recorded_at, later)} of the current versions (holographic >= 0.8.0): the version
    `expect` takes (holographic >= 0.43.0 on fact_feedback and update), when its text was stored (None: not kept) and
    whether the fact had another version before it. Read apart from `facts`, so `_load_holographic` publishes a version only with the text it holds. {} for a store whose
    versions keep no text, or none (3.12.0)."""
    columns = _table_columns(conn, "fact_versions")
    if "content" not in columns:
        return {}
    recorded = "recorded_at" if "recorded_at" in columns else "NULL"
    before = "supersedes" if "supersedes" in columns else "NULL"
    try:
        out = {int(f): (int(v), t, at, later) for f, v, t, at, later in conn.execute(
            f"SELECT fact_id, version_id, content, {recorded}, version_id > (SELECT MIN(o.version_id) FROM fact_versions o "
            "WHERE o.fact_id = v.fact_id) FROM fact_versions v WHERE status = 'current'")}
        # A correction of the date alone makes a new version of the same text: the text is as old as the first of them.
        past = {int(v): (t, at, prev, status, later) for v, t, at, prev, status, later in conn.execute(
            f"SELECT version_id, content, {recorded}, {before}, status, version_id > (SELECT MIN(o.version_id) FROM "
            "fact_versions o WHERE o.fact_id = v.fact_id) FROM fact_versions v WHERE fact_id IN "
            "(SELECT fact_id FROM fact_versions GROUP BY fact_id HAVING COUNT(*) > 1)")}
        for fid, (version, text, at, later) in out.items():
            first, seen = version, {version}
            while (prev := (past.get(first) or (None,) * 5)[2]) in past and prev not in seen and (
                    past[prev][0] == text and past[prev][3] == "corrected"):
                first = prev
                seen.add(prev)
            if first != version:
                out[fid] = (version, text, past[first][1], past[first][4])
        return out
    except sqlite3.Error:
        return {}


def _stated_at(fact):
    """When the text a fact holds now was stored, or None. Its row's `created_at` is the day of the first text the fact
    ever had — `change` and `correct` keep it —, so for a later text its version says it (review of 2026-12-22). For the
    first one the row does: the version of a fact older than the history itself has the day of its last edit."""
    return (_parse_ts(fact.get("recorded_at")) if fact.get("replaced") else None) or _parse_ts(fact.get("created_at"))


def _expect_of(fact):
    """{"expect": {"<id>": <version_id>}} for a call on *fact*, {} without a version: a rating or keywords given to
    the text the item shows only while the fact still holds it (holographic >= 0.43.0; older ones ignore it)."""
    version = fact.get("version_id")
    return {"expect": {str(fact["fact_id"]): version}} if isinstance(version, int) else {}


KEYWORDS_MARK = "keywords: "


def split_keywords(tags):
    """(the human's tags, the keywords) of a holographic `tags` value.

    holographic >= 0.6.0 appends the agent's keywords after a "keywords: "
    line. They are search aids, not tags: left in, a fact with eight synonyms
    scored as "conceptually rich" and climbed towards promotion."""
    text = tags or ""
    if text.startswith(KEYWORDS_MARK):
        head, tail = "", text[len(KEYWORDS_MARK):]
    else:
        head, mark, tail = text.rpartition("\n" + KEYWORDS_MARK)
        if not mark:
            return text, []
    return head, [w.strip() for w in tail.split(",") if w.strip()]


_SQL_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _load_generic_sqlite(db, cols, table=None):
    table = str(table or "facts")
    if not _SQL_NAME_RE.match(table):
        raise ValueError(f"fact_table {table!r} is not a plain SQL name")
    c = _conn(db)
    try:
        have = {r[1] for r in c.execute(f'pragma table_info("{table}")')}
        if not have:
            raise ValueError(f"table {table!r} not found in {db}")
        for need in ("id", "content"):
            if cols[need] not in have:
                raise ValueError(f"column {cols[need]!r} ({need}) not in table {table!r}")
        names = [n for n in dict.fromkeys(cols.values()) if n in have]
        cur = c.execute("select " + ",".join(f'"{n}"' for n in names) + f' from "{table}"')
        return [dict(zip(names, r)) for r in cur]
    finally:
        c.close()


class FactFileUnreadable(ValueError):
    """A `jsonl` fact file that is there but cannot be read: what sqlite3.Error is for a database."""


def _load_jsonl(path, cols):
    """The objects of a JSON Lines file. A line that is not JSON is skipped with a warning, and so is a last line cut
    off in the middle of a letter (the export is still being written, or died). Text that is not UTF-8 anywhere else,
    or a file with lines and not one readable among them, is no smaller store: FactFileUnreadable."""
    try:
        with open(path, "rb") as f:
            lines = re.split(rb"\r\n?|\n", f.read().removeprefix(b"\xef\xbb\xbf"))  # a BOM (Windows tools) is not JSON
    except OSError as exc:
        raise FactFileUnreadable(f"{path}: {exc}") from exc
    out, skipped = [], 0
    for n, raw in enumerate(lines, 1):
        try:
            line = raw.decode("utf-8").strip()
            obj = json.loads(line) if line else None
        except UnicodeDecodeError as exc:
            if n < len(lines) or exc.reason != "unexpected end of data":
                raise FactFileUnreadable(f"{path}:{n} is not UTF-8 ({exc.reason})") from exc
            print(f"[dream] warn: {path}:{n} is cut off — skipped", file=sys.stderr)
            skipped += 1
            continue
        except ValueError:
            print(f"[dream] warn: {path}:{n} is not JSON — skipped", file=sys.stderr)
            skipped += 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
    if skipped and not out:
        raise FactFileUnreadable(f"{path}: not one of its {skipped} line(s) can be read")
    return out


_EPOCH_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
_BASIC_DATE_RE = re.compile(r"[0-9]{8}")
_DAY_FIRST_FORMATS = ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y")


def _ts_text(v):
    """A timestamp in the holographic text form ('YYYY-MM-DD HH:MM:SS', UTC) from an epoch in seconds, milliseconds,
    microseconds or nanoseconds (a number or a string of one), an ISO string with any offset, or a day-first date
    with dots ("17.11.2026 09:30", UTC); None for a time that cannot be read. A string of an epoch or
    "17.11.2026" used to be passed on as it was, which _parse_ts does not read: the fact lost its age without a
    word; and an epoch in microseconds ended the pass (review of 2026-11-17). A string of eight digits that is a
    day is the basic ISO date ("20261117"), as `fromisoformat` read it before 3.8.9: as seconds it was a day of
    1970 (Codex review of PR #36)."""
    if v is None or v == "" or isinstance(v, bool):
        return None
    s = str(v).strip()
    if isinstance(v, str) and _BASIC_DATE_RE.fullmatch(s):
        try:
            return datetime.strptime(s, "%Y%m%d").strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass  # "20261317" is no day: seconds, as any other run of digits
    if isinstance(v, (int, float)) or _EPOCH_RE.fullmatch(s):
        try:
            sec = float(v)
            for limit, unit in ((1e17, 1e9), (1e14, 1e6), (1e11, 1e3)):
                if abs(sec) > limit:
                    sec /= unit
                    break
            return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):  # out of range for this platform's clock
            return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        dt = None
    for fmt in _DAY_FIRST_FORMATS if dt is None else ():
        try:
            dt = datetime.strptime(s, fmt)
            break
        except ValueError:
            pass
    if dt is None:
        dt = _parse_ts(s)  # "2026-11-17 09:30:00 UTC": what _parse_ts reads of it
    if dt is None:
        return None
    if dt.tzinfo:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _normalize_fact(r, cols):
    content = r.get(cols["content"])
    fid = r.get(cols["id"])
    if not isinstance(content, str) or not content.strip() or fid in (None, ""):
        return None
    tags, category = r.get(cols["tags"]), r.get(cols["category"])
    if isinstance(tags, (list, tuple)):
        tags = ",".join(str(t) for t in tags)
    # A number (`"tags": 7`) passed loading and ended the night in the tokenizer, which reads text only (review of
    # PR #42): what is not text becomes text here, once.
    if tags is not None and not isinstance(tags, str):
        tags = str(tags)
    if category is not None and not isinstance(category, str):
        category = str(category)
    trust = r.get(cols["trust"])
    try:
        trust = float(trust) if trust is not None else 0.5
    except (TypeError, ValueError):
        trust = 0.5
    created = _ts_text(r.get(cols["created_at"]))
    return {"fact_id": fid, "content": content, "category": category,
            "tags": tags or "", "trust_score": trust, "retrieval_count": 0, "helpful_count": 0,
            "created_at": created, "updated_at": _ts_text(r.get(cols["updated_at"])) or created}


def _table_columns(conn, table):
    """Column names of `table` ([] when it does not exist). The query is built
    from this instead of catching OperationalError three times over."""
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _trusted_message(source, chat_type, chat_id, thread_id=None):
    """Only humans corroborate memory: no machine-driven sources, no group chats
    outside the trusted list (fail-closed), no excluded threads of a trusted
    chat, private/legacy sessions per config.

    ``thread_id`` is optional on purpose: callers on a schema without threads
    (and older embedders) keep working, and an unknown thread is treated as
    "not excluded" — the chat-level decision stands."""
    if (source or "") in SETTINGS.UNTRUSTED_SOURCES:
        return False
    ctype = (chat_type or "")
    cid = str(chat_id or "")
    if cid and cid in SETTINGS.TRUSTED_CHAT_IDS:
        tid = str(thread_id or "")
        return not (tid and tid in SETTINGS.EXCLUDED_THREADS.get(cid, ()))
    if ctype in ("group", "supergroup", "channel", "forum"):
        return False
    if ctype in ("dm", "private"):
        return SETTINGS.TRUST_PRIVATE
    if not ctype and not cid:
        return SETTINGS.TRUST_NO_CHAT
    # Unknown chat type with an id that is not trusted — be conservative.
    return SETTINGS.TRUST_PRIVATE if not cid else False


def _day_of(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(SETTINGS.LOCAL_TZ).strftime("%Y-%m-%d")


def load_messages(db, days):
    """Human messages (user + observed) for `days`, with tokens and local day. None when state.db is there but busy
    or locked right now: "nobody said anything" ([]) made every memory entry a "still relevant?" question (review
    of 3.3.1), so the callers tell the two apart."""
    if _missing_db(db, "no conversations to corroborate with"):
        return []
    cutoff = _now().timestamp() - days * 86400
    out = []
    c = _conn(db)
    try:
        # A file that is no database (or a damaged one) failed every query below, read as "no messages table", and
        # the night ran with nothing to corroborate in silence (Antigravity review of 3.0.1). It stops the pass; a
        # busy or locked one gives None (see the docstring).
        try:
            c.execute("select count(*) from sqlite_master").fetchone()
        except sqlite3.OperationalError as exc:
            print(f"[dream] warn: {db} cannot be read now ({exc}) — corroboration skipped", file=sys.stderr)
            return None
        except sqlite3.DatabaseError as exc:
            raise sqlite3.DatabaseError(f"{db} is not a readable database ({exc})") from exc
        msg_cols = _table_columns(c, "messages")
        sess_cols = _table_columns(c, "sessions")
        if not msg_cols:
            print("[dream] warn: no messages table — nothing corroborates", file=sys.stderr)
            return []
        # Role and visibility go into the WHERE, not into Python: a 60-day
        # window on a busy install is tens of thousands of rows, 90% of them
        # tool output (53k rows / ~200M chars and ~0.5 GB RSS on the install the
        # external review measured). The flags are the core's own visibility
        # model: active=1 is a live row, compacted=1 is folded by compression
        # but still visible, 0/0 is rewound — and a rewound row is not speech.
        where = ["m.timestamp>=?", "m.content is not null", "m.content != ''"]
        if "observed" in msg_cols:
            where.append("(m.role='user' or m.observed=1)")
        else:
            where.append("m.role='user'")
        if "active" in msg_cols and "compacted" in msg_cols:
            where.append("(coalesce(m.active,1)=1 or coalesce(m.compacted,0)=1)")
        cols = ["m.id", "m.role", "m.content", "m.timestamp",
                "m.observed" if "observed" in msg_cols else "0",
                "m.session_id"]
        if sess_cols:
            cols += ["s.source", "s.chat_type", "s.chat_id",
                     "s.thread_id" if "thread_id" in sess_cols else "null",
                     "s.user_id" if "user_id" in sess_cols else "null",
                     "s.id"]  # not null exactly when the session row exists
            join = " left join sessions s on m.session_id = s.id"
        else:
            # No usable `sessions` table: the source of a message is unknown.
            # Fail closed, not open — without it a cron job's own prompt rows
            # (role=user) corroborated facts. What is still known is the session
            # id: Hermes before 0.22.3 named cron sessions `cron_…` (later ones
            # are `local-…`, and their sessions table says `cron`), so those are
            # dropped outright; the rest are "sessions without chat" and go through the
            # same config switch as any other session lacking chat metadata.
            print("[dream] warn: sessions table unavailable — cron sessions dropped by id, "
                  "the rest trusted only if trust_sessions_without_chat", file=sys.stderr)
            cols += ["null", "null", "null", "null", "null", "null"]
            join = ""
        # In row order: which compaction copy is kept, and everything downstream, must not follow the query plan.
        sql = (f"select {', '.join(cols)} from messages m{join} "
               f"where {' and '.join(where)} order by m.id")
        try:
            rows = list(c.execute(sql, (cutoff,)))
        except sqlite3.OperationalError as exc:
            print(f"[dream] warn: message query failed ({exc}) — corroboration skipped",
                  file=sys.stderr)
            return None
    finally:
        c.close()
    seen_rows = set()
    # Promoted chat stores: each message learns which store its turn wrote to, so a chat-store fact is
    # corroborated by its own chat only; a promoted chat's message outside the trusted list counts for nothing else.
    _read, promote = chat_stores_settings() if fact_source() == "holographic" else (False, set())
    scope = holographic_scope() if promote else "profile"
    for row in rows:
        mid, role, content, ts, observed, sid = row[:6]
        source, chat_type, chat_id, thread_id, user_id, session_row = row[6:12]
        if not sess_cols and str(sid or "").startswith("cron_"):
            source = "cron"
        # A multimodal turn (a photo with a caption) keeps the recall the memory provider injected as a text part of
        # the row itself (core: turn_context._append_multimodal_context, #71998): memory, not speech. With
        # holographic's fact bridge it holds the owner's received facts, which would go to the shared store through
        # extraction (review of F4); recall corroborating its own facts is wrong in any case.
        if content and "<memory-context>" in content:  # only then: other rows stay byte for byte as they were
            content = MEMORY_CONTEXT_RE.sub(" ", content).strip()
        if not content or not (role == "user" or observed == 1):
            continue
        store = _message_store(source, chat_id, thread_id, user_id, scope) if promote else None
        own_only = False
        trusted = _trusted_message(source, chat_type, chat_id, thread_id)
        if not trusted:
            if store in promote and _own_store_message(source, chat_id, thread_id):
                own_only = True
            else:
                continue
        if is_harness_envelope(content):
            continue
        if any(p.search(content) for p in SETTINGS.EXCLUDE_PATTERNS):
            continue
        # Compression copies the row it folds, and both copies are visible. The
        # same sentence must not corroborate twice (it was worth +0.04 of score
        # per copy, enough to cross the 0.55 gate). Same key as the core's own
        # _dedupe_display_generations: session, text, timestamp.
        key = (sid, content, ts)
        if key in seen_rows:
            continue
        seen_rows.add(key)
        # Where the message came from stays with it (3.3.0): a cloud judge sends nothing of unknown origin.
        out.append({"id": mid, "content": content, "ts": ts, "day": _day_of(ts),
                    "tokens": sig_tokens(content), "store": store if store in promote else None,
                    "own_only": own_only, "chat_type": chat_type, "user_id": user_id,
                    "source": source, "chat_id": chat_id, "thread_id": thread_id, "session_id": sid,
                    "session_found": session_row is not None, "locally_trusted": trusted,
                    "key": _message_key(sid, ts, content)})
    return out


# ---------------------------------------------------------------------------
# Corroboration and scoring
# ---------------------------------------------------------------------------

EVIDENCE_MAX = 3
# One shared word is evidence only when the word is rare. Latin keeps the
# historical 8 characters; Cyrillic needs more — see corroborate().
DISTINCTIVE_LATIN = 8
DISTINCTIVE_OTHER = 10


# Shared n-grams count by the stretches of text they cover, not one by one: the three pairs of ソフィア are one
# name, as "Sofia" is one word. Pairs that chain (ソフ → フィ → ィア) are one shared stretch; a mention needs two
# stretches, or a stretch and a word — as it needs two shared words in spaced scripts. A stretch of a name alone
# would otherwise corroborate every fact about that person. A stretch with only half-weight n-grams (a particle
# glued to a name, ンは) counts half; a long stretch is rare enough to count alone, as a long word does.
DISTINCTIVE_GRAMS = {"cjk": 5, "hangul": 4, "sea": 6}


def _gram_script(gram):
    return "sea" if _SEA_RE.match(gram) else "hangul" if "가" <= gram[0] <= "힯" else "cjk"


def gram_stretches(grams):
    """Groups of n-grams that chain into one stretch of text (each overlaps the next by all but one character)."""
    # Linear, not pairwise: every n-gram ending in k chains with every n-gram starting with k, so all of them are one
    # stretch — joined through k once instead of edge by edge (a character shared by hundreds of pairs, 一中 … 中一,
    # made the pairwise version quadratic; review of 2.5.1). A key nobody continues joins nothing.
    grams = set(grams)
    heads = {g[:-1] for g in grams}
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for g in grams:  # ends in a key that some n-gram starts with: join the key
        find(g)
        if g[1:] in heads:
            parent[find(g)] = find(("key", g[1:]))
    for g in grams:  # starts with a key that some n-gram ends in: join the same key
        key = ("key", g[:-1])
        if key in parent:
            parent[find(g)] = find(key)
    groups = defaultdict(set)
    for g in grams:
        groups[find(g)].add(g)
    return sorted(groups.values(), key=min)


def _mentions(shared):
    """Whether a shared set of stems is a mention: two words or stretches of n-grams, or one long stretch (a rare
    shared word is checked by the caller, see DISTINCTIVE_PREFIX_LATIN)."""
    score = sum(1 for s in shared if not is_gram(s))
    if score >= 2:
        return True
    for group in gram_stretches(s for s in shared if is_gram(s)):
        if len(group) >= DISTINCTIVE_GRAMS[_gram_script(next(iter(group)))]:
            return True
        weight = max(gram_weight(g) for g in group)
        # Chinese writes several words without a break (搬到上海 = "move to Shanghai"): a stretch of Han
        # characters weighs one word per two characters; kana, Hangul and Thai stretches are mostly one word.
        if any(_HAN_RE.search(g) for g in group):
            weight *= max(1.0, (len(group) + 1) / 2)
        elif len(group) == 1 and _SEA_RE.match(next(iter(group))):
            # Three Thai letters are a piece of a word as often as a word (น้ำ "water" sits in ห้องน้ำ
            # "bathroom" and in ว่ายน้ำ "swim"): alone they weigh half (blind Thai set, 4.4 % false, 2026-10-13).
            weight *= 0.5
        score += weight
    return score >= 2


# One shared rare word is a mention only when the two words share more than the 5-letter stem: «commercial» is
# rare, but its stem «comme» is also the stem of «comment» and «commence», «Schauinsland» shares «schau» with
# «schaut», «gidiyoruz» shares «gidiy» with every "we go" (French 3,3 % false mentions, 2026-10-13). Six letters
# keep «Lissabon»/«Lissabone», «transcription»/«transcribe». Cyrillic keeps its stem (endings are cut, not a prefix).
DISTINCTIVE_PREFIX_LATIN = 6


# from dream_lang.py (3.0)
WEEKDAY_PREFIXES = _LANG.WEEKDAY_PREFIXES


def _distinctive_stem(token):
    """(script, stem) — tagged, so a Latin prefix never meets the stem of a mixed token: «telegram_react» and
    «telegram-юзернейм» share six letters, not a word (live data, 2026-10-13)."""
    latin = latin_fold(token)
    return ("latin", latin[:DISTINCTIVE_PREFIX_LATIN]) if latin.isascii() else ("other", _stem(token))


# A reply carries the message it answers (`[Replying to: "…"]`, mostly the agent's own text), and sig_tokens unwraps
# the quote so that "Да, всё ещё Vespa" under a question about the bike is a mention of the bike. On a live install
# 46 % of human messages were replies, the quotes ran 523 characters against 63 of the person's own, and they
# corroborated what the person never spoke of: 535 fact-message mentions from 81 replies, 64 with the quote left out
# (Laya experiment, 2026-10-22). The quote now counts for a fact only when the person's own words share a stem with it.
@functools.lru_cache(maxsize=16384)
def _own_stems(text, generation, wide=False):
    """Stems of the person's own words in a reply (quote left out, voice transcript kept), read *wide* against a fact
    of short words; None for a text without a reply quote. *generation* keys the cache to the settings' stopwords, as
    in _sentence_stems."""
    if not REPLY_QUOTE_RE.search(text):
        return None
    return frozenset(_stems(_raw_tokens(_own_words(text), wide)))


def _own_words(text):
    """The person's own words of a message: the reply quote left out, a voice transcript unwrapped (it is speech)."""
    return VOICE_QUOTE_RE.sub(lambda m: " " + m.group("text") + " ", REPLY_QUOTE_RE.sub(" ", text or ""))


# Words nearly every fact of a home shares ("чат", "ветка", "Telegram", "сообщения" in a store of thread rules) made a
# mention between any two of them: after the quotes, they carried most of the remaining false mentions on a live
# install (8 stems in a fifth of its 59 facts; Laya experiment, 2026-10-22). A stem in HOUSEHOLD_SHARE of the facts
# or more still counts towards a mention but cannot make one alone: a name is such a stem too (李雷 in a fifth of the
# facts), and "李雷" + "有车" stays a mention. A store under HOUSEHOLD_MIN_FACTS facts has none — too few to tell.
HOUSEHOLD_SHARE = 0.2
HOUSEHOLD_MIN_FACTS = 10
_HOUSEHOLD = frozenset()


def household_stems(contents):
    """The stems in HOUSEHOLD_SHARE of *contents* (fact texts) or more."""
    contents = [c for c in contents if c]
    if len(contents) < HOUSEHOLD_MIN_FACTS:
        return frozenset()
    df = Counter(s for c in contents for s in _stems(fact_tokens(c)))
    return frozenset(s for s, n in df.items() if n >= max(2, HOUSEHOLD_SHARE * len(contents)))


def set_household(contents):
    """Make the household stems of *contents* the ones corroboration does not let make a mention alone (the pass
    calls it with its facts)."""
    global _HOUSEHOLD
    _HOUSEHOLD = household_stems(contents)


class RulesContext(namedtuple("RulesContext", "household settings")):
    """What the rules of one night read besides the settings: the household stems of its facts, and the settings
    fingerprint they were taken under. Passed explicitly instead of the module's `_HOUSEHOLD` (3.3.0)."""


def rules_context(contents):
    """The RulesContext of a night whose shared facts are *contents*."""
    return RulesContext(household_stems(list(contents)), settings_fingerprint())


def settings_fingerprint():
    """Identity, generation and every value of the module's Settings. Callers and tests set fields in place, so
    the identity alone misses a change; a step that must leave the settings alone compares this before and after."""
    s = SETTINGS
    values = repr([(name, getattr(s, name, None)) for name in _SETTING_NAMES])
    return id(s), SETTINGS_GENERATION, hashlib.sha256(values.encode("utf-8")).hexdigest()


# A (fact, message) pair: what a cloud judge may veto. The message key does not depend on the row order or on which
# compaction copy was kept — session, time and text are what make a message this one.
PairId = namedtuple("PairId", "fact_id message_key")
FactProbe = namedtuple("FactProbe", "item_stems own_item distinctive wide")


def _message_key(session_id, ts, content):
    return hashlib.sha256(f"{session_id}\x1f{ts!r}\x1f{content}".encode("utf-8")).hexdigest()[:32]


def message_key(m):
    """The stable key of message *m* (load_messages() stores it; a hand-built message gets it computed)."""
    return m.get("key") or _message_key(m.get("session_id"), m.get("ts"), m.get("content"))


def fact_probe(item_tokens, rules=None):
    """What a fact brings to every pair, computed once: its stems, the ones that are its own (not household words),
    the distinctive ones and whether it is read wide."""
    household = _HOUSEHOLD if rules is None else rules.household
    item_stems = _stems(item_tokens)
    distinctive = {_distinctive_stem(t) for t in item_tokens if not is_gram(t)
                   and len(t) >= (DISTINCTIVE_LATIN if latin_fold(t).isascii() else DISTINCTIVE_OTHER)
                   and not t.startswith(WEEKDAY_PREFIXES) and _stem(t) not in household}
    return FactProbe(item_stems, item_stems - household, distinctive, _is_wide(item_tokens))


def _pair_counts(probe, m, content=None):
    """Whether message *m* mentions the fact of *probe* — the one rule the count and the judge's candidates share.
    With *content* (the fact's text), a message that negates it or gives it a new number is no mention. What is
    read from *m* is read once a pass (_message_data)."""
    d = _message_data(m)
    own = d.own_stems(probe.wide)
    if own is not None and probe.own_item.isdisjoint(own):
        return False  # a reply whose own words say nothing of this fact: the quote alone is no mention of it
    msg_stems = d.wide_stems() if probe.wide else d.stems()
    inter = probe.item_stems & msg_stems
    rare = bool(probe.distinctive) and d.has_distinctive(probe.distinctive)
    if not rare and probe.own_item.isdisjoint(inter):
        return False
    return bool(rare or _mentions(inter)) and not (content and _message_contradicts(content, d))


def corroborate(item_tokens, messages, content=None, rules=None, veto=None, fact_id=None):
    """How many different days / messages mention the token set: (mentions, ref_days, last_ts). With *content* (the
    fact's text), a message that says the same with the opposite polarity ("не любит" against "любит") is no mention
    (3.1.0, Antigravity review of 3.0.1). *rules*: the night's RulesContext (default: the module's household).
    *veto*: PairIds of *fact_id* that do not count (3.3.0).

    Match: overlap ≥2 STEMS, or ≥1 "distinctive" stem. Stems, because Russian
    inflects: «Мы окончательно переехали, в Лиссабоне…» did not corroborate
    «Илья переехал в Лиссабон» while «Мой брат переехал в Москву» did (external
    review, 2026-10-07). "Distinctive" means rare enough that one hit is
    evidence — and 8 characters is not rare in Russian (41-45% of words reach
    it: «например», «обязательно»), hence a higher bar for non-Latin."""
    return _corroborate(item_tokens, messages, False, content, rules, veto, fact_id)[:3]


def corroborate_with_evidence(item_tokens, messages, content=None, rules=None, veto=None, fact_id=None,
                              counted=None):
    """`corroborate` plus the samples: (mentions, ref_days, last_ts, samples), where samples are up to
    EVIDENCE_MAX {day, text} snippets from different days — provenance for the reviewer ("why does the dream
    think this is confirmed?"). Two functions, not a flag that changes the shape of the answer (3.0).
    *counted*: a set that receives the PairId of every pair that counted."""
    return _corroborate(item_tokens, messages, True, content, rules, veto, fact_id, counted)


def _corroborate(item_tokens, messages, evidence, content=None, rules=None, veto=None, fact_id=None, counted=None):
    if not item_tokens:
        return 0, 0, None, []
    # The fact's own words: household stems still count towards a mention, but cannot make one alone.
    probe = fact_probe(item_tokens, rules)
    days, mentions, last_ts, samples = set(), 0, None, []
    for m in messages:
        if _pair_counts(probe, m, content):
            if veto or counted is not None:
                pair = PairId(fact_id, message_key(m))
                if veto and pair in veto:
                    continue
                if counted is not None:
                    counted.add(pair)
            mentions += 1
            # A message still counts as a mention, but its text travels to the
            # agent only when it is clean: the fact was screened by
            # classify_unsafe, the corroborating message was not — a
            # `password: hunter2` said in chat leaked through `evidence`.
            if (evidence and m["day"] not in days and len(samples) < EVIDENCE_MAX
                    and not _message_data(m).unsafe()):
                samples.append({"day": m["day"], "text": _message_data(m).snippet()})
            days.add(m["day"])
            last_ts = max(last_ts or 0, m["ts"])
    return mentions, len(days), last_ts, samples


def _snippet(text, n=100):
    text = re.sub(r"\s+", " ", strip_urls(text or "")).strip()
    return text[:n] + ("…" if len(text) > n else "")


def signals_for_fact(f, messages, now=None, rules=None, veto=None, counted=None):
    now = now or _now()
    rc = f.get("retrieval_count") or 0
    hc = f.get("helpful_count") or 0
    trust = f.get("trust_score")
    trust = 0.5 if trust is None else float(trust)
    created = _stated_at(f)
    updated = _parse_ts(f.get("updated_at")) or created
    tags = [t for t in re.split(r"[,\s]+", f.get("tags") or "") if t]

    toks = fact_tokens(f.get("content"))
    mentions, ref_days, last_ts, evidence = corroborate_with_evidence(
        toks, messages, f.get("content"), rules=rules, veto=veto, fact_id=f.get("fact_id"), counted=counted)

    stated = _parse_ts(f.get("recorded_at")) or updated  # a revert stamps `updated_at` on an old text
    days_updated = (now - stated).total_seconds() / 86400 if stated else 999
    days_last_ref = (now.timestamp() - last_ts) / 86400 if last_ts else 999
    eff_recent = min(days_updated, days_last_ref)
    span_days = ((updated - created).total_seconds() / 86400) if (created and updated) else 0

    relevance = min(1.0, 0.6 * trust + 0.4 * min(hc / 3.0, 1.0))
    frequency = min(1.0, (rc + mentions) / 6.0)          # stored retrievals + chat mentions
    query_diversity = min(1.0, ref_days / 3.0)           # real number of distinct days
    recency = math.exp(-max(eff_recent, 0) / 30.0)
    consolidation = min(1.0, max(span_days / 14.0, (ref_days - 1) / 3.0 if ref_days > 1 else 0.0))
    conceptual_richness = min(1.0, len(tags) / 3.0)

    sig = {"relevance": relevance, "frequency": frequency, "query_diversity": query_diversity,
           "recency": recency, "consolidation": consolidation, "conceptual_richness": conceptual_richness}
    score = round(sum(SETTINGS.WEIGHTS[k] * v for k, v in sig.items()), 3)
    meta = {"days_old": round(days_updated, 1), "rc": rc, "mentions": mentions, "ref_days": ref_days,
            "evidence": evidence, "last_ts": last_ts or 0}
    return score, {k: round(v, 3) for k, v in sig.items()}, meta


# ---------------------------------------------------------------------------
# Durable memory: dedupe
# ---------------------------------------------------------------------------

def _memory_candidate_paths(mem_md):
    """Durable memory/profile files already injected into future turns.

    Facts may already be represented in USER.md or in repo-side copies, so
    promotions must dedupe against all of them — otherwise the dream keeps
    proposing the same profile facts forever."""
    paths = [mem_md]
    for p in SETTINGS.DURABLE_MEMORY_PATHS:
        p = os.path.expanduser(str(p))
        paths.append(p if os.path.isabs(p) else os.path.join(HOME, p))
    seen, out = set(), []
    for p in paths:
        ap = os.path.abspath(p)
        if ap not in seen:
            seen.add(ap)
            out.append(ap)
    return out


# The unit of durable memory is the §-ENTRY, not the paragraph. The core
# splits on the FULL delimiter "\n§\n" (so a bare § inside a line survives),
# strips each entry and drops empty ones — and `memory replace` locates an
# entry by `old_text` and then rewrites THAT WHOLE ENTRY
# (tools/memory_tool_store.py:23, 298-302, 510-512).
#
# This script used to split on blank lines as well. Two consequences, both
# reported from a live install (external review of v2.1.1, 2026-10-07): an
# anchor taken from the second paragraph of a multi-paragraph entry made the
# agent's replace wipe the entry whole (6 261 → 996 chars on a real
# MEMORY.md), and an anchor with collapsed whitespace was not found at all
# because the core matches `old_text` as a RAW substring.
MEMORY_ENTRY_DELIMITER = "\n§\n"


def _read_memory_file(path):
    """Memory file as the core reads it: utf-8-sig, so a BOM never becomes part
    of the first entry (and of an anchor built from it).

    A memory file that is there but cannot be read raises, and the callers let it: read as "no memory", dedupe
    offered what memory already holds, the loss guard saw every entry gone and emptied its snapshot (review of
    3.3.1). Only a file that vanished since `os.path.exists` is skipped."""
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


LEADING_DELIMITER_RE = re.compile("^[" + chr(92) + "s" + chr(0xFEFF) + "]*§[ " + chr(92) + "t]*\r?\n")


def _memory_entries(text):
    """§-entries exactly as the core parses them.

    One documented tolerance: a delimiter at the very START of the file. The
    core never writes one (it joins entries with the delimiter), but a hand
    edit often does, and then the core carries a stray "§" into entry #1 —
    which would show up in our preview, our anchor and our loss-guard key."""
    raw = LEADING_DELIMITER_RE.sub("", text or "", count=1)
    return [e for e in (p.strip() for p in raw.split(MEMORY_ENTRY_DELIMITER)) if e]


def load_durable_memory_text(mem_md):
    chunks = []
    for path in _memory_candidate_paths(mem_md):
        if os.path.exists(path):
            try:
                text = _read_memory_file(path)
            except FileNotFoundError:
                continue
            # CRLF не особый случай: ядро читает память через read_text, то есть
            # с универсальными переводами строк — \r\n приходит как \n (проверено
            # на 0.21.5). Наш open() в текстовом режиме делает то же.
            chunks.append(text)
    # Joined with the delimiter, not a blank line: otherwise the last entry of
    # one file and the first of the next merge into one comparison unit.
    return MEMORY_ENTRY_DELIMITER.join(chunks)


def _memory_chunks(memory_text):
    """Comparison units for fuzzy dedupe — the core's §-entries."""
    return _memory_entries(memory_text) or [(memory_text or "").strip()]


def load_durable_memory_sources(mem_md):
    """[(target, chunk)] for the files the agent can actually EDIT.

    Only the runtime pair — `--memory-md` (target `memory`) and USER.md next to
    it (target `user`) — is included. The other `durable_memory_paths` are
    read-only copies used for dedupe; pointing the agent at those would send it
    to edit a file its `memory` tool does not own."""
    out = []
    for target, path in (("memory", mem_md),
                         ("user", os.path.join(os.path.dirname(mem_md), "USER.md"))):
        if not path or not os.path.exists(path):
            continue
        try:
            text = _read_memory_file(path)
        except FileNotFoundError:
            continue
        out.extend((target, entry) for entry in _memory_entries(text))
    return out


NUM_TERM_RE = re.compile(r"^#(\d+)$")


def _term_hit(term, text):
    """`#437` → whole number 437 (not 2024 / 4370); anything else → substring."""
    m = NUM_TERM_RE.match(term)
    if m:
        return re.search(rf"(?<!\d){re.escape(m.group(1))}(?!\d)", text) is not None
    return term in text


def _groups_hit(groups, text):
    """AND of OR-groups: [["a","b"],["c"]] ⇒ (a or b) and c."""
    if not groups:
        return False
    for group in groups:
        if isinstance(group, str):
            group = [group]
        if not any(_term_hit(_norm(t), text) for t in group if t):
            return False
    return True


def _semantic_memory_alias(content, memory_text, rules=None):
    """Declarative aliases for recurring facts that get reworded.

    Token overlap alone misses inflection/synonyms. Each rule is
    {"fact": [[…],[…]], "memory": [[…]]}: when the fact matches its groups AND
    durable memory matches its groups, the fact counts as already known — no
    LLM needed in the nightly cron. Rules are installation-specific and live in
    the config (`alias_rules`)."""
    rules = SETTINGS.ALIAS_RULES if rules is None else rules
    if not rules:
        return False
    c = _norm(content)
    m = _norm(memory_text)
    return any(_groups_hit(r.get("fact"), c) and _groups_hit(r.get("memory"), m) for r in rules)


# from dream_lang.py (3.0)
RU_SUFFIXES = _LANG.RU_SUFFIXES
STEM_CHARS_LATIN = 5
STEM_CHARS_OTHER = 6
STEM_MIN_ROOT = 4


# Latin letters that do not decompose into a base letter and a diacritic.
_LATIN_FOLD = str.maketrans({"ł": "l", "ı": "i", "ß": "ss", "ø": "o", "æ": "ae", "œ": "oe", "đ": "d", "ħ": "h",
                             "þ": "th", "ð": "d"})


@functools.lru_cache(maxsize=65536)
def latin_fold(token):
    """The token without diacritics when it is written in Latin letters (szkoła → szkola, öğretmen → ogretmen,
    Größe → grosse); any other token unchanged. One word must not get two stems because one of its forms happens
    to be plain ASCII and another is not: «szkoła»/«szkole» were "szkoła"/"szkol" — never the same word."""
    if token.isascii():
        return token
    plain = "".join(c for c in unicodedata.normalize("NFKD", token.translate(_LATIN_FOLD))
                    if not unicodedata.combining(c))
    return plain if plain.isascii() else token


@functools.lru_cache(maxsize=65536)
def _stem(token):
    """One crude stem for fuzzy comparison. Latin (diacritics folded) keeps the old 5-char prefix; an n-gram of
    unsegmented script is its own stem."""
    if is_gram(token):
        return token
    latin = latin_fold(token)
    if latin.isascii():
        return latin[:STEM_CHARS_LATIN]
    t = token
    for suf in RU_SUFFIXES:
        if len(t) - len(suf) >= STEM_MIN_ROOT and t.endswith(suf):
            t = t[: -len(suf)]
            break
    return t[:STEM_CHARS_OTHER]


def _latin_root(word):
    """A Latin word without its third-person or plural "-s", for comparing what two texts negate only: "eats" /
    "eat", "likes" / "like" — the 5-character prefix kept them apart, so "does not eat" never met "eats" (Antigravity
    review of 3.0.1). Not in the general stem: Dutch "fiets" / "fietsen" would part there and German "Dachs" meet
    "Dach" (Codex review). Not "-ss", "-us", "-is" (class, bus, Paris), nor a word of three letters (gas)."""
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


# A negation is often said in another tense than the fact: "eats" / "hasn't eaten", "курит" / "никогда не курил",
# "любит" / "не любила" — the 5- or 6-character stem kept them apart, and the flip was lost (Laya experiment,
# 2026-10-22). Only for comparing what two texts negate, like _latin_root; a root keeps three letters at least.
_LATIN_TENSE_ENDINGS = ("ing", "ed", "en", "e")
_RU_TENSE_ENDINGS = ("ила", "ило", "или", "ела", "ело", "ели", "ала", "ало", "али", "ил", "ел", "ал",
                     "ит", "ет", "ат", "ят", "ют", "ут")


def _tense_root(word, endings):
    # Twice at most, so that an ending on an ending meets the shorter form: "listened" → "listen" → "list", as
    # "listens" → "listen" → "list" (Codex review of 3.2.0).
    for _ in range(2):
        for end in endings:
            if word.endswith(end) and len(word) - len(end) >= 3:
                word = word[: -len(end)]
                break
        else:
            break
    return word


@functools.lru_cache(maxsize=65536)
def _neg_stem(word):
    """The stem a negation is compared by: _stem, after _latin_root and the tense ending for a Latin word, after the
    tense ending for a Cyrillic one."""
    if is_gram(word):
        return _stem(word)
    latin = latin_fold(word)
    if latin.isascii():
        return _stem(_tense_root(_latin_root(latin), _LATIN_TENSE_ENDINGS))
    return _stem(_tense_root(word, _RU_TENSE_ENDINGS) if _CYRILLIC_RE.match(word) else word)


def _stems(tokens):
    """Stems for fuzzy comparison.

    Inflection breaks exact comparison («транспортные»≠«транспорт») — a
    reworded duplicate scored containment 0.3–0.5 against the 0.62 threshold
    and resurfaced in promotions every night."""
    return {_stem(t) for t in tokens}


# Reverse dedupe direction: a short memory entry as a digest of a long fact.
# Direct containment is |fact ∩ entry| / |fact|, so the tidier the rule, the
# worse it dedupes: an auto-extracted fact has 46 stems, a normal entry 19 —
# ceiling 0.41 against 0.62, unreachable. Live case: a rule sat in MEMORY.md
# while the agent answered "already there verbatim" six nights in a row and
# the dream kept proposing it (containment 0.35).
# The reverse check is stricter on purpose: the entry must lie almost entirely
# inside the fact, be substantial by itself, and really overlap. Otherwise a
# short entry about a person would silence any long fact mentioning them.
SUMMARY_CONTAINMENT = 0.75
SUMMARY_MIN_CHUNK_STEMS = 8
SUMMARY_MIN_SHARED_STEMS = 6


# Third dedupe direction: the entry the agent has just written from this very
# candidate. It is neither a containment (the candidate keeps its own reporting
# wrapper — "<person> confirmed that …" — so forward coverage lands just under
# 0.62) nor a digest (the entry is too short for the ≥8-stem reverse rule).
# Live case 2026-08-16: three facts were promoted, and one of them returned as
# a candidate in the very next pass at coverage 0.57.
# The guard against false positives is NUMBERS: identity is accepted only when
# the candidate introduces no number the entry lacks — so "thread 42 → 437",
# a new price or a moved date stays a conflict (an update to review), never a
# silent duplicate.
SAME_SUBJECT_RATIO = 0.8
SAME_SUBJECT_MIN_SHARED = 4
# A short entry that sits ENTIRELY inside the candidate ("X likes jasmine tea"
# vs "2026-06-19 Y said that X likes jasmine tea"): every stem of the entry is
# in the candidate, the numbers agree — the wrapper is the only difference.
SAME_SUBJECT_FULL_MIN_STEMS = 3


def _same_subject(item_stems, chunk_stems, content, chunk):
    shared = item_stems & chunk_stems
    if len(shared) < SAME_SUBJECT_MIN_SHARED:
        if not (len(chunk_stems) >= SAME_SUBJECT_FULL_MIN_STEMS and shared == chunk_stems):
            return False
    elif len(shared) / min(len(item_stems), len(chunk_stems)) < SAME_SUBJECT_RATIO:
        return False
    return _numbers(content) <= _numbers(chunk)


def _covers(item_stems, chunk_stems, threshold=REJECT_MATCH_THRESHOLD):
    if not chunk_stems:
        return False
    shared = item_stems & chunk_stems
    if len(shared) / len(item_stems) >= threshold:
        return True
    return (len(chunk_stems) >= SUMMARY_MIN_CHUNK_STEMS
            and len(chunk_stems) < len(item_stems)
            and len(shared) >= SUMMARY_MIN_SHARED_STEMS
            and len(shared) / len(chunk_stems) >= SUMMARY_CONTAINMENT)


# A negation flips a fact without changing its words: «<person> ест арахис» and
# «<person> не ест арахис» share every significant stem (negations are
# stopwords for corroboration), so fuzzy dedupe called the second "already in
# memory" — the changed fact was dropped silently, and an old rejection closed
# the opposite one (Codex review of 2.7.2, 2026-10-14). What is compared is
# what each side NEGATES — the word right after a negation ("не ест",
# "does not tolerate"; past a modal, the verb it carries: "не должна
# использоваться") — and only words both texts contain: a word negated on one
# side and plain on the other is a flip; a "не" about something the other text
# does not mention is not. A long entry is narrowed first to its sentences that
# say nearly the same as the candidate (stem Jaccard >= 0.5): a profile has a
# "не" in some sentence about something else. A flipped candidate is no
# duplicate of that entry (nor of a rejection): it stays a candidate and goes to
# `conflicts` as a possible update. Only negations count — comparatives
# ("больше", "more") are significant for the store-duplicate check but negate
# nothing ("drinks more coffee" is no flip of "drinks coffee"; review of 2.7.4).
# When a text says the same word both ways ("любит арахис, но не любит
# миндаль"), the word alone cannot tell the sides apart: such a word is
# compared together with the word after it, the thing it is said of (Codex
# review of 2.7.5).
# from dream_lang.py (3.0)
(NEGATION_WORDS, _MODALS) = (
    _LANG.NEGATION_WORDS, _LANG._MODALS)
_SENTENCE_SPLIT_RE = re.compile(r"[.!?;\n。！？；]+")
POLARITY_MIN_JACCARD = 0.5


@functools.lru_cache(maxsize=16384)
def _sentence_stems(text, generation):
    """The stems of *text* by the current settings' stopwords. *generation* (SETTINGS_GENERATION with the id of
    SETTINGS) keys the cache to them: an id alone may be reused by the next Settings (second Codex pass)."""
    return frozenset(_stems(sig_tokens(text)))


@functools.lru_cache(maxsize=16384)
def _words_of(text):
    return tuple(_plain_words(text))


def _plain_words(text):
    return _WORD_RE.findall(_norm(text).replace("ё", "е"))


def _real_word(words, start):
    """Index of the first real word from *start* (negations and 1–2 letter words skipped), or None."""
    for j in range(start, len(words)):
        if words[j] not in NEGATION_WORDS and len(words[j]) >= 3:
            return j
    return None


@functools.lru_cache(maxsize=65536)
def _negations(words):
    """((index, stem, "не ест"), …) — the first real word after each negation, and the next one as well when the
    first is a modal. *words* is a tuple (_words_of): the answer is cached."""
    out = []
    for i, w in enumerate(words):
        if w not in NEGATION_WORDS:
            continue
        j = _real_word(words, i + 1)
        while j is not None:
            out.append((j, _neg_stem(words[j]), f"{w} {words[j]}"))
            if words[j] not in _MODALS:
                break
            j = _real_word(words, j + 1)
    return tuple(out)


def _two_way(words, negs):
    """Stems this text says both negated and plain."""
    at = {j for j, _, _ in negs}
    return {s for _, s, _ in negs} & {_neg_stem(w) for k, w in enumerate(words) if k not in at and len(w) >= 3}


def _negated(words, both, two_way):
    """{key: "не ест"} for the negated words both texts contain; a word said both ways is keyed together with
    the word after it."""
    return _negated_by(words, _negations(words), both, two_way)


def _negated_by(words, negations, both, two_way):
    """_negated with the _negations of *words* already read (a message's are read once a pass)."""
    out = {}
    for j, s, phrase in negations:
        if s not in both:
            continue
        if s in two_way:
            k = _real_word(words, j + 1)
            obj = words[k] if k is not None else ""
            if obj and _neg_stem(obj) not in both:
                # "likes Thai food but does not like Italian food" against "likes Thai food": the negated thing is not
                # one the other text speaks of (Codex review of 3.1.0).
                continue
            out.setdefault(f"{s} {_neg_stem(obj) if obj else ''}", f"{phrase} {obj}".strip())
        else:
            out.setdefault(s, phrase)
    return out


# Chinese writes no spaces: what a negation negates is what follows it, up to five characters ("不喜欢吃苹果" →
# "喜欢吃苹果"). It is a flip when the other text says the longest piece of it it holds, the rest following too, without
# a negation of its own before it in the same clause ("不吃苹果" against "吃红苹果" meets at "吃"; "不喜欢吃苹果" does not
# meet "喜欢吃香蕉"; "不再喝酒" agrees with "不喝酒"; 无锡, 没收, 别墅 are the same word on both sides). Antigravity review of
# 3.0.1, Codex passes over 3.1.0 / 3.1.1.
_CJK_NEGATION_RE = re.compile(r"(?:没有|沒有|无法|無法|不|没|沒|别|別|未|无|無)([㐀-鿿豈-﫿]{1,5})")
_CJK_NEGATION_CHARS = "不没沒别別未无無"


# An aspect particle after the negated verb is no part of the thing negated: "不吃肉了", "没抽过烟", "再也不打网球了" negate
# 吃肉, 抽烟, 打网球, and with the particle kept the other text never held the piece (Laya experiment, 2026-10-22). Only
# past the first character: 过敏, 了解, 着急 begin with it.
_CJK_ASPECT = "了过過着著"


def _ko_root(form):
    """What the forms of one Korean verb share: the stem without the ending, its last syllable cut to the consonant it begins
    with when the ending changes its vowel («마신다», «마셔요», «마시지» -> "마" + ㅅ; «먹는다», «먹어요» -> 먹). A stem of one open
    syllable keeps its vowel as the dictionary form has it («써요», «쓴다» -> 쓰; «해요», «한다» -> 하). A stem that changes its
    consonant has one root too («춥다» / «추워요», «걷다» / «걸어요», «짓다» / «지어요», «모르다» / «몰라요»)."""
    found = _LANG.KO_ENDING.search(form)
    ending = found.group(0) if found and found.start() else ""
    stem = form[:len(form) - len(ending)]
    if len(stem) > 1 and (stem[-1] in "었았였겠" or stem[-1] == "을" and not ending):  # «먹을 수 없다», «먹을 거예요»
        stem = stem[:-1]
    stem = _LANG.KO_STEM_CHANGES.get(stem, stem)
    *rest, last = stem
    lead, vowel, final = divmod(ord(last) - 0xAC00, 588)[0], (ord(last) - 0xAC00) % 588 // 28, (ord(last) - 0xAC00) % 28
    # ㄹ goes before some endings (만들어요, 만든다); ㄴ, ㅁ, ㅂ, ㅆ at the end are the ending's (마신다, 마심, 마십니다, 마셨다)
    if final == 8 or (final == 4 and ending in ("", "다")) or (final == 16 and not ending) or (
            final == 17 and ending == "니다") or (final == 20 and last not in "있겠"):
        final = 0
    if final == 17 and ending != "니다" and not stem.endswith(_LANG.KO_KEEPS_B):
        return "".join(rest) + chr(ord(last) - 17) + chr(0x110B)  # 춥 as 추우 / 추워
    if final:
        return stem
    if rest and lead == 5 and (ord(rest[-1]) - 0xAC00) % 28 == 8:
        rest[-1] = chr(ord(rest[-1]) - 8)  # 몰라 as 모르
    if rest:
        return "".join(rest) + chr(0x1100 + lead)
    return chr(0xAC00 + lead * 588 + _KO_VOWEL.get(vowel, vowel) * 28)


_KO_VOWEL = {1: 0, 4: 18, 6: 20, 9: 8, 10: 11, 14: 13}  # the vowel of the stem in 해 (하), 써 (쓰), 져 (지), 봐 (보), 돼 (되), 줘 (주)


def _ko_noun(word):
    """A Korean word without its particle («커피를» -> «커피»)."""
    found = _LANG.KO_PARTICLE.search(word)
    return word[:found.start()] if found and found.start() else word


def _ko_before(text, end):
    """The word before position *end* ("" for none)."""
    return (text[max(0, end - 24):end].split() or [""])[-1]


def _ko_verb(form, text, end):
    """(root, marked object, words, topic) of the verb *form* that starts at *end*: its root (_ko_root) and what it is said of,
    by the words before it in its clause: the object marked so («커피를») or "", the other words without their particles, the
    nearest first, and whom or what the clause is about («사용자는») or "". Two people's sentences share the topic, so it
    tells two claims apart only where nothing else is said. «커피 대신 차를» is not said of 커피. «운동을 하다», «운동 안 해요» are the
    verb «운동하다»: its noun goes into the root, and the rest («영어 공부를 해요») is what it is said of."""
    words = re.split(r"[.,;:!?]", text[max(0, end - 60):end])[-1].split()
    words = [w for k, w in enumerate(words) if w not in _LANG.KO_INSTEAD and words[k + 1:k + 2] != []
             and words[k + 1] not in _LANG.KO_INSTEAD or k == len(words) - 1 and w not in _LANG.KO_INSTEAD]
    words = [w for w in words if re.search(r"\w", w) and w not in _LANG.KO_ADVERBS and _ko_noun(w) not in _LANG.KO_ADVERBS]
    topic = next((w for w in words if len(w) > 1 and w[-1] in "은는" or _ko_noun(w) in _LANG.KO_PERSON), "")
    words = [w for w in words if w != topic and _ko_noun(w) not in _LANG.KO_PERSON]
    root, topic = _ko_root(form), _ko_noun(topic)
    if topic in _LANG.KO_SPEAKER:
        topic = "사용자"
    if root == "하":
        what = next((w for w in reversed(words) if len(w) > 1 and w[-1] in "을를"), words[-1] if words else "")
        if what and not re.search(r"(?:에|에서|로|와|과|고|게|서|면|지)$", what):
            words.remove(what)
            root = _ko_root((what[:-1] if len(what) > 1 and what[-1] in "을를은는도만" else what) + "하지")
        elif not words and topic and topic not in _LANG.KO_PERSON:
            root, topic = _ko_root(topic + "하지"), ""
    marked = next((w[:-1] for w in reversed(words) if len(w) > 1 and w[-1] in "을를"), "")
    # «포도» (grapes) ends as «차도» ("tea too") does, «고양이» (a cat) as «차이»: both readings
    names = tuple(frozenset((_ko_noun(w), w)) for w in reversed(words))
    return root, marked, names, topic


@functools.lru_cache(maxsize=4096)
def _ko_said(text):
    """({root: [(object, words, topic), …]} said plainly, {root: [(object, words, topic, phrase), …]} negated) by the Korean
    verbs of *text*, normalized: the verb's root with what it is said of (_ko_verb)."""
    plain, negated, taken, auxiliaries, must = {}, {}, set(), set(), set()

    def negate(form, at, phrase, end):
        if _LANG.KO_DESCRIBED.match(text, end):
            return  # said of the next word: «커피를 안 마시는 친구»
        root, *thing = _ko_verb(form, text, at)
        if root != "하" and _ko_root(form) == "하":
            phrase = f"{root[:-1]} {phrase}"  # «운동 안 해요»: name what is not done
        negated.setdefault(root, []).append((*thing, phrase))

    for m in _LANG.KO_NEG_AFTER.finditer(text):
        if _LANG.KO_MUST.search(m.group(0) + text[m.end():m.end() + 8]):
            continue  # has to: said plainly
        taken.add(m.start(1))
        if m.group(2) and not _LANG.KO_NOT_A_VERB.search(m.group(1)):
            auxiliaries.add(m.end(2))  # «포기하지 못한다»: this «못한다» is of giving up, no verb of its own
        if text.startswith(("면", "으면"), m.end()):
            continue  # «마시지 않으면 …»: if, no claim
        if not _LANG.KO_NOT_A_VERB.search(m.group(1)) and not _LANG.KO_ONLY.search(_ko_before(text, m.start(1))) and (
                m.group(2) or not text[m.start(1):m.end() + 1].endswith("지마다")):
            negate(m.group(1) + "지", m.start(1), m.group(0).strip(), m.end())
    for m in _LANG.KO_NEG_BEFORE.finditer(text):
        taken.add(m.start() if m.group(0)[1] != " " else m.start(1))
        if m.start() in auxiliaries:
            continue
        before = _ko_before(text, m.start())
        if _LANG.KO_ONLY.search(before) or _LANG.KO_PLACE.search(before) and _ko_noun(m.group(1)) != m.group(1):
            continue
        if m.group(1).endswith("면"):  # «안 먹으면 …»: if, no claim; «안 먹으면 안 된다»: has to
            if _LANG.KO_MUST_AFTER.match(text, m.end()):
                must.add(m.start(1))
            continue
        negate(m.group(1), m.start(), m.group(0), m.end() - 1)
    for m in _LANG.KO_CANNOT.finditer(text):
        if (ord(m.group(1)[-1]) - 0xAC00) % 28 == 8:
            taken.add(m.start(1))
            negate(m.group(1), m.start(1), m.group(0), m.end())
    words = list(_KO_WORD_RE.finditer(text))
    for k, m in enumerate(words):
        form = m.group(0)
        ending = _LANG.KO_ENDING.search(form)
        nominal = len(form) > 1 and (ord(form[-1]) - 0xAC00) % 28 == 16  # «좋아함», «마심»: the style of a note
        can = (ord(form[-1]) - 0xAC00) % 28 == 8 and _LANG.KO_CAN.match(text, m.end())
        if m.start() not in must and (m.start() in taken or form.endswith("면")):
            continue  # read above; «커피를 마시면 잠을 못 잔다»: if, no claim
        if not (ending and ending.start() or nominal or can):
            continue
        if _LANG.KO_DESCRIBES.search(form) and not (
                k + 1 < len(words) and words[k + 1].group(0).startswith(_LANG.KO_THE_FACT_THAT)):
            continue
        root, *thing = _ko_verb(form, text, m.start())
        plain.setdefault(root, []).append(tuple(thing))
    return plain, negated


_KO_WORD_RE = re.compile(r"[가-힣]+")


def _ko_flips(text, other):
    """{key: phrase} for what *text* negates in Korean and *other* says plainly of the same thing."""
    out = {}
    _, negated = _ko_said(text)
    theirs, theirs_negated = _ko_said(other)
    known = {}

    def said_of(thing, where, root):
        """Does a verb of *where* with this root speak of *thing*: of the same object, or, where one of the two has none
        marked, of a word they share; where one says nothing but whom it is about, of the same one? What the verbs of a
        root are said of is gathered once."""
        key = (id(where), root)
        if key not in known:
            loose = [t[:3] for t in where.get(root, ()) if not t[0]]
            known[key] = ({t[0] for t in where.get(root, ()) if t[0]}, {w for _, names, _ in loose for w in frozenset().union(*names)},
                          {topic for _, names, topic in loose if not names}, {topic for _, _, topic in loose})
        objects, near, alone, topics = known[key]
        marked, names, topic = thing
        if "" in alone:
            return True  # the verb and nothing else
        if marked:
            return marked in objects or marked in near or marked in alone
        if not names:
            return bool(objects or topics) if not topic else topic in topics or topic in near or topic in objects
        nearest = frozenset().union(*names[:2])
        return not (objects | near | alone).isdisjoint(nearest) or bool(topic) and (topic in alone or topic in objects)

    for root, things in negated.items():
        for *thing, phrase in things:
            # «커피를 안 마시고 차를 마신다» negates drinking coffee only, and «커피를 주문하고 물을 마신다» drinks water
            if said_of(thing, theirs, root) and not said_of(thing, theirs_negated, root):
                out[f"ko {root} {thing[0] or (min(thing[1][0], key=len) if thing[1] else thing[2])}"] = phrase
    for negation, said, mark in ((_LANG.KO_NONE, _LANG.KO_HAS, "없"), (_LANG.KO_IS_NOT, _LANG.KO_IS, "아니")):
        # what the other text denies too is agreed on, whatever it says of earlier: «차가 있었지만 지금은 차가 없다»
        denied = {m.group(1) for m in negation.finditer(other) if not _LANG.KO_DESCRIBED.match(other, m.end())}

        def says(where, noun, needed, said=said):
            """Does *where* say there is / it is *noun*? «번역이 필요없다» is said of the translation, not of the dictionary
            somebody needs."""
            return noun in where and any(
                noun != "필요" or not needed or (_ko_needed(where, m.start()) or needed) == needed
                for m in re.finditer(rf"(?<![가-힣]){re.escape(noun)}{said}", where))

        nouns = {}  # each noun is looked for in the other text once, however often this one negates it
        for m in negation.finditer(text):
            if m.group(1) not in denied and not _LANG.KO_DESCRIBED.match(text, m.end()):
                nouns.setdefault(m.group(1), (m.group(0).strip(), _ko_needed(text, m.start())))
        for noun, (phrase, needed) in nouns.items():
            # «예전에 학생이 아니었지만 지금은 학생이다» says both
            if not _LANG.KO_ONLY.search(noun) and says(other, noun, needed) and not says(text, noun, needed):
                out[f"ko {noun} {mark}"] = phrase
    return out


def _ko_needed(text, end):
    """What is needed, of «필요하다» / «필요없다» at *end*: the noun before it, "" for none."""
    before = _ko_before(text, end)
    return "" if before in _LANG.KO_ADVERBS or _ko_noun(before) in _LANG.KO_PERSON else _ko_noun(before)


_KO_NEGATION_RE = re.compile(_LANG.KO_NEGATION_ANY)


def _cjk_negated(text):
    """{"喜欢苹": "不喜欢苹"}: what *text* negates, by the characters after each negation; a text that negates in Korean
    is itself under the key "ko" (_ko_flips reads it with the other text)."""
    out = {"ko": text} if _KO_NEGATION_RE.search(text) else {}
    for m in _CJK_NEGATION_RE.finditer(text):
        what = m.group(1)
        what = what[0] + "".join(c for c in what[1:] if c not in _CJK_ASPECT)
        out.setdefault(what, m.group(0))
    return out


# A clause ends at punctuation and at "but" (但, 却, 可是): "不抽烟但喝酒" does not negate 喝酒.
_CJK_CLAUSE_END = ("，。、；：！？,.;:!?" + " " + chr(10), ("但是", "可是", "但", "却", "卻"))


def _cjk_says_plainly(text, what):
    """Whether *text* holds *what* somewhere without a negation before it in its clause, up to four characters back
    ("不经常喝酒" negates 喝酒 too)."""
    start = text.find(what)
    while start >= 0:
        before = text[max(0, start - 4):start]
        for c in (*_CJK_CLAUSE_END[0], *_CJK_CLAUSE_END[1]):
            before = before.rsplit(c, 1)[-1]
        if not any(c in _CJK_NEGATION_CHARS for c in before):
            return True
        start = text.find(what, start + 1)
    return False


def _cjk_flips(negated, other):
    """{key: phrase} for what *negated* (from _cjk_negated) negates and *other* says plainly."""
    out = {}
    for what, phrase in negated.items():
        if what == "ko":
            out.update(_ko_flips(phrase, other))
            continue
        for n in range(len(what), 0, -1):
            # A shorter piece counts when the rest is there too: "不吃苹果" meets "吃红苹果", not "吃香蕉".
            if _cjk_says_plainly(other, what[:n]) and what[n:] in other:
                out[f"zh {what[:n]}"] = phrase
                break
    return out


_NEGATION_ANY_RE = None


@functools.lru_cache(maxsize=16384)
def _negates_anything(text):
    """Whether *text* holds a negation at all: no polarity can differ between two texts that have none."""
    global _NEGATION_ANY_RE
    if _NEGATION_ANY_RE is None:
        words = "|".join(sorted((re.escape(w) for w in NEGATION_WORDS), key=len, reverse=True))
        _NEGATION_ANY_RE = re.compile(r"(?<!\w)(?:" + words + r")(?!\w)|" + _CJK_NEGATION_RE.pattern
                                      + "|" + _LANG.KO_NEGATION_ANY, re.IGNORECASE)
    return bool(_NEGATION_ANY_RE.search(_norm(text or "").replace("ё", "е")))


def polarity_flip(content, chunk):
    """(what the fact negates, what the entry negates) when they disagree about a word both contain, or None."""
    # Every matching message of a fact is checked against it, and every message against every fact: the parts of a
    # text are cached (Codex review of 3.1.0: ten times the corroboration time on a busy install otherwise).
    # The nightly count does not come here since 3.7.1: it reads a message once a pass (_message_flip). This is the
    # rule for two texts (memory entries, rejections, the store's pairs) and the reference _message_flip is tested
    # against.
    if not (_negates_anything(content or "") or _negates_anything(chunk or "")):
        return None
    sentences = [s for s in _SENTENCE_SPLIT_RE.split(chunk or "") if s.strip()]
    if len(sentences) > 1:
        item = _sentence_stems(content or "", (SETTINGS_GENERATION, id(SETTINGS)))
        sentences = [s for s in sentences if (st := _sentence_stems(s, (SETTINGS_GENERATION, id(SETTINGS)))) and item
                     and len(item & st) / len(item | st) >= POLARITY_MIN_JACCARD]
        if not sentences:
            return None
    other = ". ".join(sentences) if sentences else (chunk or "")
    mine, theirs = _words_of(content or ""), _words_of(other)
    both = {_neg_stem(w) for w in mine} & {_neg_stem(w) for w in theirs}
    two_way = _two_way(mine, _negations(mine)) | _two_way(theirs, _negations(theirs))
    a, b = _negated(mine, both, two_way), _negated(theirs, both, two_way)
    mine_text, their_text = _norm(content), _norm(other)
    na, nb = _cjk_negated(mine_text), _cjk_negated(their_text)
    a.update(_cjk_flips(na, their_text))
    b.update(_cjk_flips(nb, mine_text))
    if set(a) == set(b):
        return None
    return sorted(a.values()), sorted(b.values())


def polarity_differs(content, chunk):
    """True when `content` negates (or un-negates) what `chunk` says about the same word."""
    return polarity_flip(content, chunk) is not None


HEAD_CHARS = 40
HEAD_MATCH_MIN_STEM_RATIO = 0.6


def exact_or_alias_in_memory(content, memory_text):
    """The strong part of dedupe: identical head (40 chars) or a declared alias.
    Fuzzy containment is deliberately NOT here — a fuzzy match with different
    numbers is a conflict candidate, not a duplicate.

    The head alone is not enough: two facts that open with the same template
    ("Notifications for the team go to thread 42…" / "…thread 437, from Monday")
    share 40 characters and differ in everything that matters. So a head hit
    must land in an entry that carries every number of the candidate and most
    of its stems — otherwise it is left to the conflict detector."""
    norm = _norm(content)
    head = norm[:HEAD_CHARS]
    if head:
        item_stems = _stems(sig_tokens(content))
        for chunk in _memory_chunks(memory_text):
            chunk_norm = _norm(chunk)
            if head not in chunk_norm:
                continue
            if polarity_differs(content, chunk):
                continue  # "use X" inside "do not use X" is a flip, not a copy (Codex review of 2.7.5)
            # Numbers first, and the text as whole words: «…ветку 43» is the beginning of «…ветку 437 с понедельника»
            # as a string, and the substring test said "already in memory" before the numbers were looked at — the
            # update never reached the conflicts (review of 2026-11-17).
            if not (_numbers(content) <= _numbers(chunk)):
                continue
            if re.search(rf"(?<!\w){re.escape(norm)}(?!\w)", chunk_norm):
                return True
            chunk_stems = _stems(sig_tokens(chunk))
            if (not item_stems
                    or len(item_stems & chunk_stems) / len(item_stems) >= HEAD_MATCH_MIN_STEM_RATIO):
                return True
    return _semantic_memory_alias(content, memory_text)


def already_in_memory(content, memory_text, token_threshold=0.62):
    """True when `content` is already represented in durable memory.

    Exact first-40-char match catches identical facts; alias rules cover
    reworded recurring facts; stemmed containment (both directions, per memory
    chunk rather than the union) catches the remaining near-duplicates."""
    if exact_or_alias_in_memory(content, memory_text):
        return True
    item_tokens = sig_tokens(content)
    if len(item_tokens) < 4:
        return False
    item_stems = _stems(item_tokens)
    for chunk in _memory_chunks(memory_text):
        chunk_stems = _stems(sig_tokens(chunk))
        if ((_covers(item_stems, chunk_stems, token_threshold)
             or _same_subject(item_stems, chunk_stems, content, chunk))
                and not polarity_differs(content, chunk)):
            return True
    return False


# ---------------------------------------------------------------------------
# Possible contradictions / supersession
# ---------------------------------------------------------------------------
# A candidate that overlaps a memory entry strongly but disagrees on numbers or
# dates is most likely an UPDATE of that entry (thread 42 → 437, a new price, a
# moved deadline), not a new fact. mem0/Zep resolve this with an LLM
# (ADD/UPDATE/DELETE, edge invalidation); here it is a deterministic hint: the
# agent decides, the entry is never rewritten by the script.
CONFLICT_MIN_OVERLAP = 0.45
CONFLICT_MIN_SHARED = 4
# A number's edge is a letter of a spaced alphabet: Chinese, Japanese, Korean and Thai write it right against
# the words (每月500美元, ราคา800บาท), and with a bare \w edge those texts had no numbers at all — so no conflicts.
_NUM_EDGE = f"(?![{_HAN_KANA}{_HANGUL}{_SEA}])"
NUMBER_RE = re.compile(rf"(?<!{_NUM_EDGE}[\w.])\d[\d.,:/-]*\d(?!{_NUM_EDGE}\w)|(?<!{_NUM_EDGE}\w)\d(?!{_NUM_EDGE}\w)")


# A fact that opens with its own date stamp ("2026-06-19 X said that …") is
# dated provenance, not content: the stamp must not count as a number when the
# fact is compared with the entry written from it, or every stamped fact would
# come back as "different numbers" (a candidate the night after it was saved,
# a conflict with the entry it produced).
LEADING_DATE_STAMP_RE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}(?:[ ,:—-]+|$)")


# Thousands separators: "25 000", "25\u00a0000", "25,000" and "25000" are one
# number, and seeing them as four made every retelling of a price a conflict.
THOUSANDS_RE = re.compile(r"(?<=\d)[\s\u00a0\u202f,](?=\d{3}(?!\d))")
# A month said in words is as much a "number" as 15.04 — otherwise moving
# «15 марта» to «15 апреля» changed nothing comparable, and the fuzzy dedupe
# swallowed it as "already in memory" (external review, 2026-10-07).
# from dream_lang.py (3.0)
(OTHER_MONTHS, OTHER_MONTHS_RE, DAY_MONTH_RE, CJK_DATE_RE, KO_DATE_RE, RU_MONTH_WORD_RE, RU_MONTH_NUM,
 AMBIGUOUS_MONTHS) = (
    _LANG.OTHER_MONTHS, _LANG.OTHER_MONTHS_RE, _LANG.DAY_MONTH_RE, _LANG.CJK_DATE_RE, _LANG.KO_DATE_RE,
    _LANG.RU_MONTH_WORD_RE, _LANG.RU_MONTH_NUM, _LANG.AMBIGUOUS_MONTHS)
# Month names are looked up without case and diacritics: IGNORECASE lets "KASIM" match «kasım», but "KASIM".lower()
# is "kasim", which was not a key — the pass died on a KeyError (review 2026-10-13).
_OTHER_MONTHS_FOLDED = {latin_fold(name): num for name, num in OTHER_MONTHS.items()}


def other_month(word):
    """Month number of a month name in one of the OTHER_MONTHS languages, any case; None when it is not one."""
    return _OTHER_MONTHS_FOLDED.get(latin_fold((word or "").lower()))


OTHER_MONTH_WORD_RE = re.compile(rf"(?<!\w)({OTHER_MONTHS_RE})(?!\w)", re.IGNORECASE)


def _month_markers(text):
    """`month:MM` for every month named in words (and for 11月 / 11월 in a date)."""
    text = text or ""
    nums = set()
    for m in RU_MONTH_WORD_RE.finditer(text):
        nums.add(RU_MONTH_NUM[next(g for g in m.groups() if g).lower()])
    for m in OTHER_MONTH_WORD_RE.finditer(text):
        month = other_month(m.group(1))
        if month and latin_fold(m.group(1).lower()) not in AMBIGUOUS_MONTHS:
            nums.add(month)
    for m in DAY_MONTH_RE.finditer(text):
        month = other_month(m.group(2))
        if month:
            nums.add(month)
    for m in EN_DATE_RE.finditer(text):
        nums.add(EN_MONTHS[m.group(1).lower()[:3]])
    for regex in (CJK_DATE_RE, KO_DATE_RE):
        for m in regex.finditer(text):
            if 1 <= int(m.group(2)) <= 12:
                nums.add(int(m.group(2)))
    return {f"month:{n:02d}" for n in nums}


# from dream_lang.py (3.0)
(_WEEKDAY_NAMES, _WEEKDAY_PREFIXES_NUM, _WEEKDAY_WORD_RE, _CJK_WEEKDAY_RE, _CJK_WEEKDAY_NUM) = (
    _LANG._WEEKDAY_NAMES, _LANG._WEEKDAY_PREFIXES_NUM, _LANG._WEEKDAY_WORD_RE, _LANG._CJK_WEEKDAY_RE,
    _LANG._CJK_WEEKDAY_NUM)


# The cells of _WEEKDAY_PREFIXES_NUM looked up instead of tried one by one (3.7.0): every word of every fact went
# through all ~100 of them, and the whole-store duplicate search spent most of a large store's time there. A word
# takes the day of the first cell that names it, in the list's own order, exactly as the loop did.
_WEEKDAY_WHOLE, _WEEKDAY_PREFIX = {}, {}
for _pos, (_cell, _day) in enumerate(_WEEKDAY_PREFIXES_NUM):
    _WEEKDAY_WHOLE.setdefault(_cell.rstrip("="), (_pos, _day))
    if len(_cell) >= 5 and not _cell.endswith("="):
        _WEEKDAY_PREFIX.setdefault(_cell, (_pos, _day))
_WEEKDAY_PREFIX_LENS = sorted({len(p) for p in _WEEKDAY_PREFIX})


@functools.lru_cache(maxsize=65536)
def _weekday_of(word):
    """The day (1 = Monday) a lowercased, Latin-folded word names, or None."""
    hits = [_WEEKDAY_WHOLE.get(word)] + [_WEEKDAY_PREFIX.get(word[:k]) for k in _WEEKDAY_PREFIX_LENS if len(word) >= k]
    hits = [h for h in hits if h]
    return min(hits)[1] if hits else None


def _weekday_markers(text):
    """`weekday:N` (1 = Monday) for every day of the week named in the text."""
    days = set()
    for m in _WEEKDAY_WORD_RE.finditer(text or ""):
        n = _weekday_of(latin_fold(m.group(0).lower()))
        if n is not None:
            days.add(n)
    for m in _CJK_WEEKDAY_RE.finditer(text or ""):
        ch = next(g for g in m.groups() if g)
        days.add(7 if m.group(2) == "日" else _CJK_WEEKDAY_NUM[ch])
    return {f"weekday:{n}" for n in days}


def _numbers(text):
    body = LEADING_DATE_STAMP_RE.sub("", text or "", count=1)
    normalized = THOUSANDS_RE.sub("", _norm(body))
    nums = {n.strip(".,:") for n in NUMBER_RE.findall(normalized)}
    return {n for n in nums if n} | _month_markers(normalized) | _weekday_markers(normalized)


def _number_kinds(text):
    """The numbers of *text* (as _numbers) grouped by kind: times, dates, whole numbers by size, months, weekdays —
    a number is compared with numbers of its own kind only ("18 октября" is no other weekday, "2 сетки" no other
    time)."""
    body = LEADING_DATE_STAMP_RE.sub("", text or "", count=1)
    normalized = THOUSANDS_RE.sub("", _norm(body))
    out = {}
    for n in {n.strip(".,:") for n in NUMBER_RE.findall(normalized)}:
        if not n:
            continue
        kind = "time" if ":" in n else "date" if any(c in n for c in "./-") else (
            "int1" if len(n) <= 2 else "int3" if len(n) <= 4 else "int5")
        if kind == "time" or (kind == "date" and len(re.findall(r"[./-]", n)) >= 2):
            # 09:00 is 9:00, 07.03.2026 is 7.3.2026 (Codex review); a lone dot may be a decimal ("1.01" is no "1.1",
            # second Codex pass) and is compared as written.
            n = re.sub(r"\d+", lambda m: str(int(m.group())), n)
        out.setdefault(kind, set()).add(n)
    for kind, found in (("month", _month_markers(normalized)), ("weekday", _weekday_markers(normalized))):
        if found:
            out[kind] = set(found)
    return out


# A message that gives the same thing a new number says the fact no longer holds: «абонемент теперь 1500» under
# «1200 рублей в месяц», «тихий режим с 00:30» under «между 23:30 и 06:30». It corroborated the old number (0 of 14 such
# pairs; Laya experiment, 2026-10-22). Changed: for some kind, the person's own words hold a number the fact lacks
# and lack one it holds — a number restated beside an extra one ("в 19:00, взяли 2 сетки") is no change.
def _message_number_kinds(text):
    """The numbers of message *text* by kind (_number_kinds): its reply quote and [bracketed] metadata left out, as
    for the tokens."""
    source = re.sub(r"\[[^\]]*\]", " ", _own_words(text))
    return {kind: frozenset(nums) for kind, nums in _number_kinds(source).items()}


def _fact_number_kinds(text):
    """The numbers of a fact's *text* by kind (_number_kinds)."""
    return {kind: frozenset(nums) for kind, nums in _number_kinds(text).items()}


def _numbers_differ(own, fact):
    """For some kind, the message's numbers *own* hold one the fact's *fact* lack and lack one they hold."""
    return any(own.get(kind) and (own[kind] - nums) and (nums - own[kind]) for kind, nums in fact.items())


def numbers_changed(content, text):
    """True when *text* (a message; its reply quote and [bracketed] metadata left out, as for the tokens) changes a
    number of the fact *content*. The rule for two texts; the nightly count reads a message once a pass instead
    (_message_contradicts)."""
    return _numbers_differ(_message_number_kinds(text), _fact_number_kinds(content))


def contradicts(content, text):
    """A message that says the fact otherwise: the opposite polarity, or a changed number. It corroborates nothing."""
    return polarity_differs(content, text) or numbers_changed(content, text)


# A pass reads every message once (3.7.1). The count checks each fact against each message of the window, and what
# a message is made of — its stems and rare words, a reply's own words, its numbers, what it negates, its sentences
# and their stems — is the same for every fact. 3.6.1 kept a message's numbers in a cache of 4 096 entries and 4 MiB
# of text that stopped taking new ones when full: a busy desktop's window (1 562 messages, 17.6 MiB) filled it, every
# message past it was read again for every fact, and the nightly pass outran the gate's 600 s (killed at 34 min).
# With the numbers read once, the negation check was next: it split a message into sentences and took the stems of
# each, again for every fact (5 min 44 s). Issue #3, from the measurements of @sprd-tmu. Now a pass keeps what it read
# from each message, keyed by the message (the dict the pass loaded), never by its text: sets of stems, numbers by
# kind, where each sentence starts and ends and which sentences hold which stem (a sorted array of integers) — not
# the text again. What it keeps is held under `corroboration.memory_mb` (an estimate of its bytes): past it, the parts
# that cost least time per byte to read again are let go first, and read again when a fact needs them — slower,
# never another answer; nothing stops being kept because the limit was reached once. It is dropped with the pass.
# Every decision is the one the rules for two texts give (polarity_flip, numbers_changed);
# tests/test_message_pass_371.py holds the two side by side.
_PASS_DATA = contextvars.ContextVar("dream_pass_data", default=None)
_PENDING = object()  # a part not read yet (None is an answer: "no reply quote", "nothing unsafe")
# Bytes a record and a kept part cost besides their values: the object, its entries in the pass's dicts.
_RECORD_BYTES, _PART_BYTES = 400, 200


def _footprint(value):
    """Bytes *value* holds, on the high side: the object and the strings, numbers and containers in it (a string
    several parts share — a word common to many messages — is counted in each)."""
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        return size + sum(_footprint(k) + _footprint(v) for k, v in value.items())
    if isinstance(value, (tuple, list, set, frozenset)):
        if set(map(type, value)) == {str}:  # a set of stems, the words of a sentence: sized in one sweep
            return size + sum(map(sys.getsizeof, value))
        return size + sum(_footprint(v) for v in value)
    return size


class _PassData:
    """What one pass has read from messages and from the texts of facts, held under *limit* bytes (estimated)."""
    __slots__ = ("messages", "facts", "limit", "held", "parts", "order", "kept_parts", "evictions")

    def __init__(self, limit):
        self.messages, self.facts, self.parts = {}, {}, {}
        self.order = []  # a heap of (seconds per byte, number, key): the part cheapest to read again on top
        self.limit, self.held, self.kept_parts, self.evictions = limit, 0, 0, 0

    def add(self, table, key, record):
        old = table.get(key)
        if old is not None:
            self.forget(old)
        table[key] = record
        record.keeper, record.home, record.parts = self, (table, key), 0
        self.held += _RECORD_BYTES

    def kept(self, record, name, size, seconds):
        """*record* now holds part *name* of *size* bytes, read in *seconds*; past the limit, let parts go."""
        size += _PART_BYTES
        key, number = (id(record), name), self.kept_parts
        self.kept_parts += 1
        self.parts[key] = (size, record, name, number)
        heapq.heappush(self.order, (seconds / size, number, key))
        record.parts += 1
        self.held += size
        # The cheapest to read again per byte go first — the sets of a long paste before its numbers and sentences,
        # and a part read again just now before any kept since long (it is the one that costs least). A window that
        # does not fit keeps the same parts fact after fact and reads the rest again; nothing stops being kept. The
        # record being read may lose a part too: its caller keeps the value it was given.
        while self.held > self.limit and self.order:
            _density, number, key = heapq.heappop(self.order)
            entry = self.parts.get(key)
            if entry is not None and entry[3] == number:  # else let go already
                self._let_go(entry[1], entry[2], entry[0])

    def _let_go(self, record, name, size):
        del self.parts[(id(record), name)]
        setattr(record, name, _PENDING)
        self.held -= size
        self.evictions += 1
        record.parts -= 1
        if record.parts == 0:
            self._drop(record)

    def forget(self, record):
        """Let go of *record* and all it holds (a message given another text, or read under other settings)."""
        if record.keeper is not self:
            return
        for key in [k for k in self.parts if k[0] == id(record)]:
            size, _record, name, _number = self.parts.pop(key)
            setattr(record, name, _PENDING)
            self.held -= size
        self._drop(record)

    def close(self):
        """Let go of everything at the end of the pass, at once: records point back at the pass, and without this the
        memory would wait for the garbage collector."""
        for record in [*self.messages.values(), *self.facts.values()]:
            record.keeper = record.home = None
        self.messages.clear()
        self.facts.clear()
        self.parts.clear()
        self.order.clear()
        self.held = 0

    def _drop(self, record):
        table, key = record.home
        if table.get(key) is record:
            del table[key]
        record.keeper = record.home = None
        record.parts = 0
        self.held -= _RECORD_BYTES


def _pass_limit():
    return int(SETTINGS.PASS_MEMORY_MB * 1024 * 1024)


def _message_pass(fn):
    """Make *fn* one pass: what is read from messages (and from the texts of facts) is kept until the outermost such
    call returns, and dropped then — also when it raises."""
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        if _PASS_DATA.get() is not None:
            return fn(*args, **kwargs)
        data = _PassData(_pass_limit())
        token = _PASS_DATA.set(data)
        try:
            return fn(*args, **kwargs)
        finally:
            _PASS_DATA.reset(token)
            data.close()
    return wrapped


class _Kept:
    """A record whose parts are read when first asked for and kept by the pass (see _PassData)."""
    __slots__ = ("keeper", "home", "parts")

    def _part(self, name, read):
        value = getattr(self, name)
        if value is _PENDING:
            started = time.perf_counter()
            value = read()
            setattr(self, name, value)
            if self.keeper is not None:
                self.keeper.kept(self, name, _footprint(value), time.perf_counter() - started)
        return value


class _PolaritySide(namedtuple("_PolaritySide", "words negations neg_stems two_way norm cjk")):
    """What the negation check reads from one side of a pair (see polarity_flip): its words, what they negate, the
    stems a negation is compared by, the stems said both ways, the normalized text and what it negates in Chinese."""
    __slots__ = ()


def _polarity_side(text):
    words = tuple(_plain_words(text))  # _words_of without its cache: a message's side is kept by the pass
    negations = _negations.__wrapped__(words)
    norm = _norm(text)
    return _PolaritySide(words, negations, {_neg_stem(w) for w in words}, _two_way(words, negations), norm,
                         _cjk_negated(norm))


def _flip_sides(mine, theirs):
    """polarity_flip for two sides already read: the fact's (*mine*) and the message's or entry's (*theirs*)."""
    both = mine.neg_stems & theirs.neg_stems
    two_way = mine.two_way | theirs.two_way
    a = _negated_by(mine.words, mine.negations, both, two_way)
    b = _negated_by(theirs.words, theirs.negations, both, two_way)
    a.update(_cjk_flips(mine.cjk, theirs.norm))
    b.update(_cjk_flips(theirs.cjk, mine.norm))
    if set(a) == set(b):
        return None
    return sorted(a.values()), sorted(b.values())


class _Sentences(namedtuple("_Sentences", "count whole spans sizes index")):
    """The sentences polarity_flip finds in a message: how many (blank ones left out); the side of the one sentence
    (or of the text, with none); else where each starts and ends, how many stems each has, and which sentence holds
    which stem — (hash of the stem, 32 bits) << 32 | number of the sentence, sorted."""
    __slots__ = ()


def _read_sentences(chunk, generation):
    pieces, start = [], 0  # the pieces _SENTENCE_SPLIT_RE.split gives, as (start, end)
    for found in _SENTENCE_SPLIT_RE.finditer(chunk):
        if chunk[start:found.start()].strip():
            pieces.append((start, found.start()))
        start = found.end()
    if chunk[start:].strip():
        pieces.append((start, len(chunk)))
    if len(pieces) <= 1:
        return _Sentences(len(pieces), _polarity_side(chunk[pieces[0][0]:pieces[0][1]] if pieces else chunk),
                          None, None, None)
    sizes, index = array("I"), []
    for i, (a, b) in enumerate(pieces):
        stems = _sentence_stems.__wrapped__(chunk[a:b], generation)
        sizes.append(len(stems))
        index.extend((hash(s) & 0xFFFFFFFF) << 32 | i for s in stems)
    index.sort()
    return _Sentences(len(pieces), None, array("I", (p for span in pieces for p in span)), sizes, array("Q", index))


def _like_sentences(sentences, item, chunk, generation):
    """The sentences (in their order) whose stems are as near the stems *item* of a fact as polarity_flip demands
    (Jaccard ≥ POLARITY_MIN_JACCARD). Counted by the hashes of the stems first, which may only overcount (two stems
    may share a hash, none is missed), with the union counted, not built: |item ∪ s| = |item| + |s| − |item ∩ s|.
    A sentence the count lets through is checked by its own stems, as polarity_flip checks it."""
    shared, index = {}, sentences.index
    for h in {hash(s) & 0xFFFFFFFF for s in item}:
        lo = bisect.bisect_left(index, h << 32)
        for k in index[lo:bisect.bisect_left(index, (h + 1) << 32, lo)]:
            i = k & 0xFFFFFFFF
            shared[i] = shared.get(i, 0) + 1
    n, spans, keep = len(item), sentences.spans, []
    for i in sorted(shared):
        k = shared[i]
        if k / (n + sentences.sizes[i] - k) < POLARITY_MIN_JACCARD:
            continue  # its Jaccard is no higher than this
        st = _sentence_stems.__wrapped__(chunk[spans[2 * i]:spans[2 * i + 1]], generation)
        if st and item and len(item & st) / len(item | st) >= POLARITY_MIN_JACCARD:
            keep.append(i)
    return keep


class _MessageData(_Kept):
    """What one pass has read from one message, each part when first asked for (_message_data)."""
    __slots__ = ("m", "content", "tokens", "generation", "_stems", "_wide", "_distinctive", "_own", "_own_wide",
                 "_numbers", "_negates", "_sentences", "_unsafe", "_snippet", "__weakref__")

    def __init__(self, m, generation):
        # The message itself is held, so its id is nobody else's while the pass keeps this.
        self.m, self.content, self.tokens, self.generation = m, m.get("content"), m.get("tokens"), generation
        self.keeper = self.home = None
        self.parts = 0
        self._stems = self._wide = self._distinctive = self._own = self._own_wide = self._numbers = _PENDING
        self._negates = self._sentences = self._unsafe = self._snippet = _PENDING

    def stems(self):
        return self._part("_stems", lambda: _stems(self.tokens))

    def wide_stems(self):
        """Its stems with those of its words read wide, against a fact of short words."""
        return self._part("_wide", lambda: self.stems() | _wide_stems.__wrapped__(self.content or "", self.generation))

    def has_distinctive(self, wanted):
        """Whether one of its words has a distinctive stem of *wanted* (a fact's, from _distinctive_stem)."""
        # Such a word has that stem among the message's stems: "other" is _stem itself, and a Latin word's stem is the
        # first STEM_CHARS_LATIN of its DISTINCTIVE_PREFIX_LATIN. A message with none of them is answered without
        # reading (nor keeping) its distinctive stems — most messages, for most facts.
        stems = self.stems()
        if not any((s[:STEM_CHARS_LATIN] in stems if STEM_CHARS_LATIN <= DISTINCTIVE_PREFIX_LATIN else True)
                   if script == "latin" else s in stems for script, s in wanted):
            return False
        by_script = self._part("_distinctive", self._read_distinctive)
        return any(s in by_script[script] for script, s in wanted)

    def _read_distinctive(self):
        by_script = {"latin": set(), "other": set()}  # the only two tags of _distinctive_stem
        for t in self.tokens:
            if not is_gram(t):
                script, stem = _distinctive_stem(t)
                by_script[script].add(stem)
        return by_script

    def own_stems(self, wide):
        """_own_stems: the stems of a reply's own words, None for a message without a reply quote."""
        return self._part("_own_wide" if wide else "_own",
                          lambda: _own_stems.__wrapped__(self.content or "", self.generation, wide))

    def numbers(self):
        return self._part("_numbers", lambda: _message_number_kinds(self.content))

    def negates(self):
        return self._part("_negates", lambda: _negates_anything.__wrapped__(self.content or ""))

    def sentences(self):
        return self._part("_sentences", lambda: _read_sentences(self.content or "", self.generation))

    def unsafe(self):
        return self._part("_unsafe", lambda: classify_unsafe(self.content))

    def snippet(self):
        return self._part("_snippet", lambda: _snippet(self.content))


def _message_data(m):
    """What this pass has read from message *m*; outside a pass, a reading of its own."""
    generation = (SETTINGS_GENERATION, id(SETTINGS))
    data = _PASS_DATA.get()
    if data is None:
        return _MessageData(m, generation)
    d = data.messages.get(id(m))
    if (d is None or d.generation != generation or d.content is not m.get("content")
            or d.tokens is not m.get("tokens")):
        d = _MessageData(m, generation)
        data.add(data.messages, id(m), d)
    return d


class _FactData(_Kept):
    """What one pass has read from the text of a fact (or a memory entry) for the negation and number checks."""
    __slots__ = ("content", "generation", "_negates", "_side", "_item", "_numbers")

    def __init__(self, content, generation):
        self.content, self.generation = content, generation
        self.keeper = self.home = None
        self.parts = 0
        self._negates = self._side = self._item = self._numbers = _PENDING

    def negates(self):
        return self._part("_negates", lambda: _negates_anything(self.content or ""))

    def side(self):
        return self._part("_side", lambda: _polarity_side(self.content or ""))

    def item(self):
        return self._part("_item", lambda: _sentence_stems(self.content or "", self.generation))

    def numbers(self):
        return self._part("_numbers", lambda: _fact_number_kinds(self.content))


def _fact_data(content):
    generation = (SETTINGS_GENERATION, id(SETTINGS))
    data = _PASS_DATA.get()
    if data is None:
        return _FactData(content, generation)
    f = data.facts.get((content, generation))
    if f is None:
        f = _FactData(content, generation)
        data.add(data.facts, (content, generation), f)
    return f


def _message_flip(content, d):
    """polarity_flip(content, the message's text), from what the pass read from the message: its sentences near the
    fact, found by the stems they share with it, or the one sentence it is."""
    f = _fact_data(content)
    if not (f.negates() or d.negates()):
        return None
    sentences = d.sentences()
    if sentences.count > 1:
        keep = _like_sentences(sentences, f.item(), d.content, d.generation)
        if not keep:
            return None
        spans = sentences.spans
        theirs = _polarity_side(". ".join(d.content[spans[2 * i]:spans[2 * i + 1]] for i in keep))
    else:
        theirs = sentences.whole
    return _flip_sides(f.side(), theirs)


def _message_contradicts(content, d):
    """contradicts(content, the message's text) for the message read as *d* (_message_data)."""
    return _message_flip(content, d) is not None or _numbers_differ(d.numbers(), _fact_data(content).numbers())


def find_conflicts(content, memory_text):
    """Memory chunks that look like the same subject with different numbers/dates,
    or with the opposite negation (see polarity_differs)."""
    item_stems = _stems(sig_tokens(content))
    if len(item_stems) < CONFLICT_MIN_SHARED:
        return []
    item_nums = _numbers(content)
    out = []
    for chunk in _memory_chunks(memory_text):
        chunk_stems = _stems(sig_tokens(chunk))
        if not chunk_stems:
            continue
        shared = item_stems & chunk_stems
        overlap = len(shared) / min(len(item_stems), len(chunk_stems))
        if len(shared) < CONFLICT_MIN_SHARED or overlap < CONFLICT_MIN_OVERLAP:
            continue
        # An entry holding a secret or an instruction shows nothing of itself: its numbers and negated words
        # are its text too (a PIN went out as memory_numbers; Codex review of 2.7.5).
        hidden = {"entry": ENTRY_REDACTED, "replace_unsafe": True} if classify_unsafe(chunk) else None
        flip = polarity_flip(content, chunk)
        if flip:
            out.append(dict(hidden, fact_negations=flip[0]) if hidden else
                       {"entry": _safe_preview(chunk, 160, ENTRY_REDACTED),
                        "fact_negations": flip[0], "memory_negations": flip[1]})
            continue
        if not item_nums:
            continue
        chunk_nums = _numbers(chunk)
        if chunk_nums and chunk_nums != item_nums and not (item_nums <= chunk_nums):
            out.append(dict(hidden, fact_numbers=sorted(item_nums - chunk_nums)) if hidden else
                       {"entry": _safe_preview(chunk, 160, ENTRY_REDACTED),
                        "fact_numbers": sorted(item_nums - chunk_nums),
                        "memory_numbers": sorted(chunk_nums - item_nums)})
    return out


# ---------------------------------------------------------------------------
# Reject list: facts a human already called outdated / wrong
# ---------------------------------------------------------------------------
# Without it the dream has no way to close a question: the core `memory` tool
# edits MEMORY.md/USER.md only and cannot delete a row from memory_store.db,
# and the only repeat filter is "already in durable memory". A rejected fact is
# in neither, so it came back every night (live case: 12 identical questions
# about a dead thread in 5 weeks). Matching is by TEXT, not fact_id: the core
# may re-extract the same fact under a new id, and a generic `sqlite` source
# without AUTOINCREMENT reuses the id of a deleted last row (holographic's
# `facts.fact_id` is AUTOINCREMENT and never reuses one). fact_id is kept for
# tracing only.

# ---------------------------------------------------------------------------
# Near-duplicates inside the fact store
# ---------------------------------------------------------------------------
# The store has no dedupe of its own beyond an exact UNIQUE(content): the same
# statement extracted twice half an hour apart ("X said that …" / "X said: …")
# is two rows, and both arrived as two candidates for one memory entry. The
# dream never deletes from the store; it shows one representative per group
# and lists the others in `duplicates`.
#
# Deliberately stricter than memory dedupe: compared are ALL words, not the
# signature tokens — the tokenizer drops short words, and "profile de" vs
# "profile kz" would otherwise be one fact. Every word one side has and the
# other lacks must be a stopword ("said that X" / "said: X") or an inflection
# of a word the other side has (same 5-char stem); numbers and short codes never
# are, so two prices or two dates stay apart. A leading date stamp is provenance
# and is ignored.
STORE_DUP_MIN_SHARED = 4
_WORD_RE = re.compile(r"\w[\w\-]*")


def _store_words(text):
    body = _norm(LEADING_DATE_STAMP_RE.sub("", text or "", count=1)).replace("ё", "е")
    return set(_WORD_RE.findall(body))


# What the rule compares of one text. `keys`: how a word of the other side may be met here — as the same word
# ("w", word) or, by a word of 5+ letters, as an inflection ("s", stem). `asks`: the keys this side needs met.
StoreDupFeatures = namedtuple("StoreDupFeatures", "words keys asks")


def _store_dup_stop():
    return {s.replace("ё", "е") for s in SETTINGS.STOPWORDS - TEMPORAL_STOP - POLARITY_STOP}


def _store_dup_features(text, stop):
    words = _store_words(text)
    stems = {w: ("s", _stem(w)) for w in words if len(w) >= 5}
    # A word with a digit is never an inflection: "2026-10-20" and "2026-09-15" share the stem "2026-", and two
    # dates of one recurring event were folded into one fact (audit 2026-10-13).
    asks = {stems[w] if w in stems and not any(c.isdigit() for c in w) else ("w", w) for w in words if w not in stop}
    return StoreDupFeatures(words, {("w", w) for w in words}.union(stems.values()), asks)


def _store_dup_same(fa, fb):
    return fa.asks <= fb.keys and fb.asks <= fa.keys and len(fa.words & fb.words) >= STORE_DUP_MIN_SHARED


def _store_duplicates(a, b):
    stop = _store_dup_stop()
    return _store_dup_same(_store_dup_features(a, stop), _store_dup_features(b, stop))


def collapse_store_duplicates(items):
    """Keep the first fact of every near-duplicate group (callers sort
    best-first). Returns (kept, hidden); kept items are copies carrying
    `duplicates` (fact ids) — the input dicts are shared between sections. Facts are compared within their own
    extra source (or the shared store): a fact of one source never hides a fact of another (3.9.0).

    A fact is compared only with the kept ones that have every key it asks for — the others the rule is sure to
    refuse. Comparing each with each, a night after an import of thousands of facts did not end within the gate's
    timeout, and so every night while they were new (review of 2026-12-22)."""
    kept, hidden = [], []
    stop, features = _store_dup_stop(), []  # features[n] is of kept[n]
    holding = defaultdict(set)  # (extra source, key) -> the kept facts that have it, by their place in `kept`
    for s in items:
        source, f = s.get("extra_source"), _store_dup_features(s["content"], stop)
        if f.asks:
            lists = sorted((holding.get((source, key), ()) for key in f.asks), key=len)
            near = set(lists[0]).intersection(*lists[1:])
        else:  # stopwords only: a twin shares some of the words
            near = set().union(*(holding.get((source, ("w", w)), ()) for w in f.words))
        twin = next((n for n in sorted(near) if _store_dup_same(f, features[n])), None)
        if twin is not None:
            kept[twin].setdefault("duplicates", []).append(s["fact_id"])
            hidden.append(s)
            continue
        for key in f.keys:
            holding[source, key].add(len(kept))
        kept.append(dict(s))
        features.append(f)
    return kept, hidden


def _fact_fingerprint(content):
    return hashlib.md5(_norm(content).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Duplicates across the whole store (3.4.0): the similarity rule
# ---------------------------------------------------------------------------
# `_store_duplicates` above is strict on purpose (every differing word must be a stopword or an inflection) and
# sees only the candidates of one night; a retelling of a stored fact ("Thread 30 is for V's work tasks" /
# "Thread 30: messages there are work tasks of V") never met it. This rule is looser and is a generator of
# QUESTIONS for a human, not a test of identity: it finds pairs that look like one fact, and the human decides on
# the two whole texts. What it cannot tell apart (two names in swapped roles, the tense of one verb) is written
# in references/scoring.md as a limit, not hidden. A pair is a candidate when all of these hold:
# - significant words: every word of the body (the leading date stamp and words with a digit left out, stopwords
#   KEPT, a word of 5+ letters by its stem) — containment |A∩B| / min(|A|,|B|) >= `duplicates.min_containment`;
# - a short fact (fewer than DUP_SHORT_WORDS significant words on the shorter side) pairs only at containment 1.0
#   with the same non-empty numbers / @-handles; a fact without significant words pairs only with its own text;
#   two texts equal but for case and spaces are a pair whatever their length;
# - the numbers (`_numbers`: digits, months and weekdays in words) and @-handles of one side are a subset of the
#   other's, and the shared ones come in the same order («в 71 доходы, в 74 расходы» against the swap);
# - codes, words of letters then digits (`srv1`, `e5-large`, `v0.54.5`), the same way, apart from the numbers: they are
#   neither significant words nor numbers, so srv1 / srv2 were one fact (hermes-plugin-holographic#251);
# - names (capitalized words, the first of a sentence included) of one side are a subset of the other's, and
#   point the same way as the numbers when both differ («Виктор и Ольга ведут ветку 30» / «Виктор ведёт ветки 30
#   и 31»: names added on one side, numbers on the other);
# - a word substitution is no retelling: when each side has words the other lacks and there are at most
#   DUP_SUBSTITUTION_MAX of them on each side, one word was swapped («утром» / «вечером», «разрешает» /
#   «запрещает», «мама» / «папа», «до» / «после»);
# - no opposite polarity (`polarity_differs`), checked last: it is the dearest test.
_HANDLE_RE = re.compile(r"@\w+")
_CODE_RE = re.compile(r"(?<![\w@.-])[^\W\d_][\w-]*(?:\.\d[\w-]*)*")
DUP_SHORT_WORDS = 3
DUP_SUBSTITUTION_MAX = 2


def _dup_body(text):
    return LEADING_DATE_STAMP_RE.sub("", text or "", count=1)


def _dup_words(text):
    """{stem: a word it stands for} of the significant words of *text* (see the section comment)."""
    out = {}
    for w in sorted(_store_words(text)):  # the stamp is already off, the text normalized
        if any(c.isdigit() for c in w):
            continue
        out.setdefault(_stem(w) if len(w) >= 5 else w, w)
    return out


def _dup_anchors(text):
    """The numbers (as `_numbers`, the leading date stamp left out) and @-handles of the body, as a set."""
    return _numbers(text) | {m.group() for m in _HANDLE_RE.finditer(_norm(_dup_body(text)))}


def _dup_anchor_seq(text):
    """The digit numbers and @-handles of the body in order of first occurrence (months and weekdays in words
    have no position here: they take part in the subset test only)."""
    normalized = THOUSANDS_RE.sub("", _norm(_dup_body(text)))
    found = [(m.start(), m.group().strip(".,:")) for m in NUMBER_RE.finditer(normalized)]
    found += [(m.start(), m.group()) for m in _HANDLE_RE.finditer(normalized)]
    seq = []
    for _, anchor in sorted(found):
        if anchor and anchor not in seq:
            seq.append(anchor)
    return seq


def _dup_code_seq(text):
    """The words of the body that start with a letter and hold a digit, folded, in order of first occurrence. Not those
    that start with a digit («10мин», «30-ю»): the other text writes them as a number and a word."""
    found = (m.group().rstrip("-") for m in _CODE_RE.finditer(_norm(_dup_body(text))))
    return list(dict.fromkeys(code for code in found if any(c.isdigit() for c in code)))


def _dup_name_seq(text):
    """Capitalized words of the body (the first word of a sentence too — a cost in recall, see scoring.md), folded
    and stemmed, in order of first occurrence."""
    seq = []
    for tok in _WORD_RE.findall(_dup_body(text)):
        if tok[0].isupper() and not any(c.isdigit() for c in tok):
            low = _fold(tok).lower()
            name = _stem(low) if len(low) >= 5 else low
            if name not in seq:
                seq.append(name)
    return seq


def _same_order(seq_a, seq_b):
    shared = set(seq_a) & set(seq_b)
    return [x for x in seq_a if x in shared] == [x for x in seq_b if x in shared]


def _dup_directions(a, b):
    return {d for d, ok in (("a", a <= b), ("b", b <= a)) if ok}


DupFeatures = namedtuple("DupFeatures", "text norm word_of words anchors anchor_seq name_seq names codes")


def _dup_features(text, shared=None):
    """What the rule compares of one text, computed once per fact (a night compares a fact with many). *shared*: a
    dict that keeps one copy of each word, stem, number and name across the facts of a search — a large store
    repeats them in almost every fact, and their copies were a third of the search's memory."""
    one = (lambda x: shared.setdefault(x, x)) if shared is not None else (lambda x: x)
    word_of = {one(stem): one(word) for stem, word in _dup_words(text).items()}
    names = tuple(one(n) for n in _dup_name_seq(text))
    return DupFeatures(text, _norm(text), word_of, frozenset(word_of), frozenset(one(a) for a in _dup_anchors(text)),
                       tuple(one(a) for a in _dup_anchor_seq(text)), names, frozenset(names),
                       tuple(one(c) for c in _dup_code_seq(text)))


def _dup_judge(fa, fb):
    """(pair?, why, containment) of two `_dup_features` (see the section comment)."""
    wa, wb = fa.words, fb.words
    if fa.norm == fb.norm:
        return True, "the same text", 1.0
    smaller = min(len(wa), len(wb))
    cont = len(wa & wb) / smaller if smaller else 0.0
    na, nb = fa.anchors, fb.anchors
    if smaller < DUP_SHORT_WORDS:
        if not (cont >= 1.0 and na and na == nb):
            return False, "short: not the same words and numbers", cont
    else:
        if cont < SETTINGS.DUP_MIN_CONTAINMENT:
            return False, f"containment {cont:.2f}", cont
        only_a, only_b = wa - wb, wb - wa
        if only_a and only_b and len(only_a) <= DUP_SUBSTITUTION_MAX and len(only_b) <= DUP_SUBSTITUTION_MAX:
            return False, (f"a word substituted: {', '.join(sorted(fa.word_of[w] for w in only_a))} / "
                           f"{', '.join(sorted(fb.word_of[w] for w in only_b))}"), cont
    nd = _dup_directions(na, nb)
    if not nd:
        return False, f"numbers differ: {', '.join(sorted(na - nb))} / {', '.join(sorted(nb - na))}", cont
    if not _same_order(fa.anchor_seq, fb.anchor_seq):
        return False, "the shared numbers come in another order", cont
    ca, cb = set(fa.codes), set(fb.codes)
    if not _dup_directions(ca, cb):
        return False, f"codes differ: {', '.join(sorted(ca - cb))} / {', '.join(sorted(cb - ca))}", cont
    if not _same_order(fa.codes, fb.codes):
        return False, "the shared codes come in another order", cont
    ma, mb = fa.names, fb.names
    md = _dup_directions(ma, mb)
    if not md:
        return False, f"names differ: {', '.join(sorted(ma - mb))} / {', '.join(sorted(mb - ma))}", cont
    if na != nb and ma != mb and not (nd & md):
        return False, "names and numbers are added on opposite sides", cont
    if polarity_differs(fa.text, fb.text) or polarity_differs(fb.text, fa.text):
        return False, "polarity differs", cont
    why = [f"containment {cont:.2f}"]
    if na & nb:
        why.append(f"numbers {', '.join(sorted(na & nb))} shared")
    if ma == mb and len(ma) >= 2 and not _same_order(fa.name_seq, fb.name_seq):
        why.append("the names come in another order")
    return True, "; ".join(why), cont


def duplicate_pair(a, b):
    """Whether two fact texts look like one fact: (True, why) or (False, why). `why` names the containment and the
    shared numbers for the human's question; a difference in the order of names, which the rule cannot judge, is
    named there too."""
    ok, why, _cont = _dup_judge(_dup_features(a), _dup_features(b))
    return ok, why


class DupBudget(Exception):
    """The night's budget of pair checks (`duplicates.max_pair_checks`) ran out."""


def _rarest(items, df):
    return min(items, key=lambda x: (df[x], x))


def find_duplicate_pairs(facts, max_checks=None):
    """[{"a", "b", "why", "containment"}] (fact ids, a < b by id) of every pair of *facts* ({fact_id, content}) the
    rule calls one fact, and how many pairs were checked. Raises DupBudget past *max_checks*.

    The rule decides every pair; the indexes below only choose which pairs it is shown, and each of them leaves out
    only pairs the rule is sure to reject, so the pairs found are the same as when every pair is checked:
    - stems (3.4.0): a pair the rule can accept shares at least need = max(1, ceil(min_containment · |S|)) stems
      with the shorter side S — exactly the rule's bound, for every allowed `min_containment` above 0; S's rarest
      |S| − need + 1 stems are then sure to hold one of them (a prefix filter);
    - numbers and names (3.7.0): the rule wants the numbers / @-handles of one side to be a subset of the other's,
      and the names too. When both sides have numbers, the side with fewer holds all of its own in the other, its
      rarest one included: the other is listed under that number, or the side itself is listed under its rarest
      number, which the other holds. Names alike. Reminders («оплата 2026-11-03 в 10:00», a hundred days of them)
      or one sentence said of many people have nothing rare in their stems: each was a candidate of every other,
      the checks grew with the square of the store and ran out of the night's budget; now each meets the facts
      with its own date or its own person.
    For each kind of other side (with numbers or not, with names or not) the smallest of the lists that may hold it
    is read, and a pair is shown to the rule only when it shares enough stems and its numbers and names are
    subsets one way. At `min_containment` 0 the rule needs no shared stem, so every pair of long facts is checked,
    in the same budget. Short facts and facts without significant words have their own path: the same numbers /
    @-handles, or the same text."""
    shared = {}
    feats = {f["fact_id"]: _dup_features(f["content"], shared) for f in facts}
    del shared
    ids = sorted(feats, key=lambda i: (str(type(i)), i))
    rank = {i: n for n, i in enumerate(ids)}
    checked = set()
    found = []

    def check(i, j):
        key = (i, j) if rank[i] < rank[j] else (j, i)
        if key in checked:
            return
        if max_checks is not None and len(checked) >= max_checks:
            raise DupBudget(len(checked))
        checked.add(key)
        ok, why, cont = _dup_judge(feats[key[0]], feats[key[1]])
        if ok:
            found.append({"a": key[0], "b": key[1], "why": why, "containment": round(cont, 4)})

    long_ids = [i for i in ids if len(feats[i].words) >= DUP_SHORT_WORDS]
    floor = SETTINGS.DUP_MIN_CONTAINMENT
    if floor <= 0:
        # Containment 0 passes the rule's first test with no stem shared at all: there is nothing to index,
        # every pair of long facts is checked (within the budget).
        for n, i in enumerate(long_ids):
            for j in long_ids[n + 1:]:
                check(i, j)
    else:
        df = Counter(x for i in long_ids for f in (feats[i],) for x in f.words | f.anchors | f.names)
        kind = {i: (bool(feats[i].anchors), bool(feats[i].names)) for i in long_ids}
        stems = defaultdict(lambda: defaultdict(list))  # kind of fact -> stem -> facts
        # with names / without -> a number -> the facts holding it, and the facts whose rarest number it is
        by_number, by_rarest_number = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
        by_name, by_rarest_name = defaultdict(lambda: defaultdict(list)), defaultdict(lambda: defaultdict(list))
        for i in long_ids:
            f, (has_numbers, has_names) = feats[i], kind[i]
            for s in f.words:
                stems[kind[i]][s].append(i)
            for x in f.anchors:
                by_number[has_names][x].append(i)
            for x in f.names:
                by_name[has_numbers][x].append(i)
            if has_numbers:
                by_rarest_number[has_names][_rarest(f.anchors, df)].append(i)
            if has_names:
                by_rarest_name[has_numbers][_rarest(f.names, df)].append(i)
        for i in long_ids:
            f = feats[i]
            words, size = f.words, len(f.words)
            # As few shared stems as the rule accepts: one of four at 0.25 is a pair for it.
            need = max(1, math.ceil(floor * size - 1e-9))
            prefix = sorted(words, key=lambda s: (df[s], s))[:size - need + 1]
            for other_kind in ((False, False), (False, True), (True, False), (True, True)):
                sources = [[stems[other_kind].get(s, ()) for s in prefix]]
                if f.anchors and other_kind[0]:
                    sources.append([by_number[other_kind[1]].get(_rarest(f.anchors, df), ())]
                                   + [by_rarest_number[other_kind[1]].get(x, ()) for x in f.anchors])
                if f.names and other_kind[1]:
                    sources.append([by_name[other_kind[0]].get(_rarest(f.names, df), ())]
                                   + [by_rarest_name[other_kind[0]].get(x, ()) for x in f.names])
                near = set()
                for lists in min(sources, key=lambda ls: sum(map(len, ls))):
                    near.update(lists)
                near.discard(i)
                for j in near:  # any order: past the budget the whole search is dropped, and `found` is sorted
                    g = feats[j]
                    if (len(g.words) >= size and len(words & g.words) >= need
                            and (f.anchors <= g.anchors or g.anchors <= f.anchors)
                            and (f.names <= g.names or g.names <= f.names)):
                        check(i, j)
    # Short facts and facts without significant words: by their numbers / @-handles, and by the same text.
    by_anchors, by_text = defaultdict(list), defaultdict(list)
    for i in ids:
        if feats[i].anchors:
            by_anchors[feats[i].anchors].append(i)
        by_text[feats[i].norm].append(i)
    for group in by_anchors.values():
        short = [i for i in group if 0 < len(feats[i].words) < DUP_SHORT_WORDS]
        if not short:
            continue
        # A short pair needs every word of its smaller side in the other: the other holds the smaller side's rarest
        # word. A fact without significant words pairs with no other but its own text (the rule's containment is 0).
        holding = defaultdict(list)
        for j in group:
            for s in feats[j].words:
                holding[s].append(j)
        for i in short:
            words = feats[i].words
            for j in holding[min(words, key=lambda s: (len(holding[s]), s))]:
                if j != i and len(feats[j].words) >= len(words):
                    check(i, j)
    for group in by_text.values():
        for n, i in enumerate(group):
            for j in group[n + 1:]:
                check(i, j)
    found.sort(key=lambda p: (rank[p["a"]], rank[p["b"]]))
    return found, len(checked)


def feedback_floor(fact_source_name=None, home=None):
    """The trust below which the provider stops recalling a fact.

    Explicit `gates.feedback_trust_floor` wins; otherwise the holographic
    provider's own `min_trust_threshold`; otherwise 0.3 (its default, and the
    value every earlier version of this pass assumed). Not cached: 2.7.1 kept
    the answer in a module global shared by every home and every run, so a
    second run in the same process — or a run for another home — got the first
    one's floor (Codex review). A config read costs nothing next to the pass."""
    if SETTINGS.FEEDBACK_FLOOR_EXPLICIT:
        return SETTINGS.FEEDBACK_TRUST_FLOOR
    source = fact_source_name if fact_source_name is not None else fact_source()
    if source != "holographic":
        return SETTINGS.FEEDBACK_TRUST_FLOOR
    provider = holographic_min_trust(home)
    return SETTINGS.FEEDBACK_TRUST_FLOOR if provider is None else provider


def trust_feedback_items(suppressed, rejected, fact_source_name, floor=None):
    """Facts rejected as wrong that the store still treats as trustworthy.

    `dream-reject.py` closes a question for the DREAM; the store knows nothing
    about it, so with the holographic provider the same fact keeps arriving in
    ordinary turns through prefetch (it only drops out below the store's own
    floor — `feedback_floor()`, the provider's `min_trust_threshold`). The one
    call that teaches retrieval is `fact_feedback(action="unhelpful")` — the
    agent has it in the nightly session; the pass itself never writes the store.
    Only a rejection marked `wrong` (`dream-reject.py --wrong`) counts: "too long" or "already in the prompt" says
    where a fact belongs, not that it is false, and voting for those too sank true facts below the floor (review of
    2026-12-22). One written before the mark existed says nothing about truth, so it casts no vote.
    Only for the holographic source: nobody else has that tool."""
    if fact_source_name != "holographic":
        return []
    floor = feedback_floor(fact_source_name) if floor is None else floor
    out = []
    for s in suppressed:
        trust = s.get("trust_score")
        trust = 0.5 if trust is None else float(trust)
        if trust < floor:
            continue                      # уже ниже порога — prefetch его не поднимет
        rec = rejection_of(s["content"], rejected)
        if not (rec or {}).get("wrong"):
            continue
        reason, when = str(rec.get("reason") or ""), str(rec.get("at") or "")[:10]
        # Rejected facts leave before quarantine, so a secret the human closed with
        # dream-reject.py came back here in clear text (Codex review of 2.7.2): the call
        # needs only the id.
        unsafe = s.get("unsafe") or classify_unsafe(s["content"])
        if unsafe or classify_unsafe(reason):
            reason = ""
        out.append({
            "fact_id": s["fact_id"],
            "content": f"[hidden: {unsafe}]" if unsafe else s["content"][:200],
            "trust": round(trust, 2),
            # The store's own floor, in the item itself: the precheck hands the agent the items,
            # not `gates`, so a floor kept only there never reached the nightly prompt.
            "floor": round(floor, 2),
            "fingerprint": _fact_fingerprint(s["content"]),
            "rejected_at": when,
            "rejected_reason": reason[:160],
            "why": (f"rejected by a human{' on ' + when if when else ''}, but the store still "
                    f"trusts it at {round(trust, 2)} — prefetch keeps offering it"),
            "call": {"tool": "fact_feedback", "action": "unhelpful", "fact_id": s["fact_id"], **_expect_of(s)},
        })
    out.sort(key=lambda i: -i["trust"])
    return out


# Confirmations (holographic >= 0.15.0): facts people keep saying, on CONFIRM_MIN_DAYS different days at least, by
# messages that do not negate them — offered to `fact_feedback(action="confirmed")`, at most CONFIRM_CAP a night. One
# mention is a topic, not an agreement; "Илья не переехал" mentions the fact it denies, so a message whose polarity
# differs from the fact's never counts. A fact the store already counts a confirmation of within CONFIRM_REST_DAYS
# rests, and the words said before its last confirmation never count again.
CONFIRM_MIN_DAYS = 2
CONFIRM_CAP = 10
# An agent's conclusion people seem to say again is a question to the person (`confirm_ask`, finding 6 of the review
# of 2026-11-17): a few a night, they wait for an answer.
CONFIRM_ASK_CAP = 3
CONFIRM_REST_DAYS = 30
# Said again, not merely talked about: the message holds at least this share of the fact's own word stems. The
# corroboration rule (two shared stems, or one rare one) is right for "is this fact alive?" and too loose here — a
# family chat names a child and her school every day.
CONFIRM_MIN_COVERAGE = 0.6


def recent_confirmations(db, rest_days=CONFIRM_REST_DAYS, now=None):
    """Fact ids the store counts a confirmation of within *rest_days* before *now* (the night's time; without it,
    the database clock); None when the store has no `fact_confirmations` table (holographic older than 0.15.0: no
    `confirmed` call to offer). Read-only."""
    when = "now" if now is None else now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if not db or not os.path.exists(db):
        return None
    try:
        conn = _conn(db)
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fact_confirmations'"
                                ).fetchone():
                return None
            return {r[0] for r in conn.execute(
                "SELECT DISTINCT fact_id FROM fact_confirmations WHERE julianday(?) - julianday(confirmed_at) < ?",
                (when, rest_days))}
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def last_confirmations(db):
    """{fact_id: when it was last confirmed (epoch seconds)} of the store; {} without the confirmations table. The
    provider drops these rows when the fact's text changes, so they are of the text it holds now. Read-only."""
    if not db or not os.path.exists(db):
        return {}
    try:
        with contextlib.closing(_conn(db)) as conn:
            rows = [(fid, _parse_ts(at)) for fid, at in conn.execute(
                "SELECT fact_id, MAX(confirmed_at) FROM fact_confirmations GROUP BY fact_id")]
    except sqlite3.Error:
        return {}
    return {fid: at.timestamp() for fid, at in rows if at is not None}


_NOT_READ = object()  # "the caller did not read the confirmations" (not the YAML scanner's _UNREAD)


@_message_pass
def confirm_items(safe, messages, by_store, fact_source_name, db=None, rules=None, now=None, veto=None,
                  rested=_NOT_READ, counted=None, last=None):
    """Facts of the main store that people said again on different days (see CONFIRM_MIN_DAYS). Only for the
    holographic source with the confirmations table; chat-store facts get no call (a cron session cannot reach a
    chat's database). The pass itself never writes the store. *rested*: the store's recent confirmations when
    the caller read them already (None: no confirmations table); *veto* / *counted* as in corroborate. *last*
    ({fact_id: epoch seconds}, last_confirmations): words said before a fact's last confirmation do not count — the
    messages are read for 60 days and a confirmation rests for 30, so the same words raised the trust twice
    (review of 2026-12-22)."""
    if fact_source_name != "holographic":
        return []
    if rested is _NOT_READ:
        rested = recent_confirmations(db or fact_store_path(), now=now)
    if rested is None:
        return []
    out = []
    for s in safe:
        if not _main_store_fact(s) or s.get("unsafe") or s["fact_id"] in rested \
                or (s.get("meta") or {}).get("ref_days", 0) < CONFIRM_MIN_DAYS:
            continue
        tokens = fact_tokens(s["content"])
        stems = _stems(tokens)
        wide = _is_wide(tokens)
        if not stems:
            continue
        days, answered = set(), (last or {}).get(s["fact_id"])
        for m in messages_for(s, messages, by_store):
            if answered is not None and m["ts"] <= answered:
                continue
            if (corroborate(tokens, [m], rules=rules, veto=veto, fact_id=s["fact_id"])[0]
                    and len(stems & (_message_data(m).wide_stems() if wide else _message_data(m).stems()))
                    / len(stems) >= CONFIRM_MIN_COVERAGE
                    and not _message_contradicts(s["content"], _message_data(m))):
                days.add(m["day"])
                if counted is not None:
                    counted.add(PairId(s["fact_id"], message_key(m)))
        if len(days) >= CONFIRM_MIN_DAYS:
            out.append({"fact_id": s["fact_id"], "content": s["content"][:200], "days": len(days),
                        **({"origin": s["origin"]} if s.get("origin") else {}),
                        "fingerprint": _fact_fingerprint(s["content"]),
                        **({"version_id": s["version_id"]} if _expect_of(s) else {}),
                        "call": {"tool": "fact_feedback", "action": "confirmed", "fact_id": s["fact_id"],
                                 **_expect_of(s)}})
    out.sort(key=lambda i: (-i["days"], i["fact_id"]))
    return out


def keywords_needed_items(safe, fact_source_name):
    """Facts the store keeps without keywords, the most recalled first.

    Only for the holographic source with `keywords.enabled`: the call writes
    the provider's own column, and a provider older than 0.6.0 accepts the
    parameter and drops it. The pass itself never writes the store."""
    if not SETTINGS.KEYWORDS_ENABLED or fact_source_name != "holographic":
        return []
    out = []
    for s in safe:
        if s.get("keywords"):
            continue
        out.append({
            "fact_id": s["fact_id"],
            "content": s["content"][:300],
            # The cooldown and the forget sweep key on the full text; a key of the cut text never matched a
            # fact longer than 300 characters (review of 2.7.4).
            "fingerprint": _fact_fingerprint(s["content"]),
            "retrieval_count": s["meta"]["rc"],
            "call": {"tool": "fact_store", "action": "update", "fact_id": s["fact_id"],
                     "keywords": ["3-8 words a person might ask with that the fact lacks"], **_expect_of(s)},
        })
    out.sort(key=lambda i: (-i["retrieval_count"], str(i["fact_id"])))
    return out


def load_rejected(path):
    """Read the reject list. Missing — run without it; broken — moved aside with a warning (`_load_state_file`)."""
    return _load_state_file(path)


def is_rejected(content, rejected):
    """Match by text fingerprint or by rewording of the same fact (both
    directions — a short human rejection must be able to close a long
    re-extracted fact, with the same strict reverse conditions as dedupe)."""
    return rejection_of(content, rejected) is not None


def _both_lack(a, b):
    """Each of two sets holds something the other lacks: a value was replaced, not left out or added."""
    return bool(a - b) and bool(b - a)


def _inner_names(text):
    """Capitalized words of *text* past the first word of each sentence (that one is capitalized whatever it is),
    folded and stemmed as `_dup_name_seq` does."""
    names = set()
    for sentence in _PROBE_SENTENCE_RE.split(_dup_body(text)):
        for tok in _WORD_RE.findall(sentence)[1:]:
            if tok[0].isupper() and not any(c.isdigit() for c in tok):
                low = _fold(tok).lower()
                names.add(_stem(low) if len(low) >= 5 else low)
    return names


def rejection_of(content, rejected):
    """The latest reject record that matches `content` (see is_rejected), or None.

    A rewording matches; a newer value does not: when the fact and the rejected text each hold a number (a price,
    a time, a day of the week, a month) or a name the other lacks, the human rejected the old value, and the new one
    is the update they may want — it used to be silenced for `reject_reask_days` (review of 2026-11-17). Nor do the same
    names in another order: "Neri paid Luma" is not "Luma paid Neri", and a no to one took the other's trust."""
    if not rejected:
        return None
    fingerprint = _fact_fingerprint(content)
    item_stems = _stems(sig_tokens(content))
    found = []
    for rec in rejected.values():
        if not isinstance(rec, dict):
            continue
        if rec.get("fingerprint") == fingerprint:
            found.append(rec)
            continue
        text = rec.get("content") or ""
        if not text or len(item_stems) < 4:
            continue
        if (_covers(item_stems, _stems(sig_tokens(text))) and not polarity_differs(content, text)
                and not _both_lack(_numbers(content), _numbers(text))
                and not _both_lack(_inner_names(content), _inner_names(text))
                and _same_order(_dup_name_seq(content), _dup_name_seq(text))):
            found.append(rec)
    epoch = datetime.min.replace(tzinfo=timezone.utc)  # an unreadable date loses to any readable one
    return max(found, key=lambda r: _parse_iso(str(r.get("at") or "")) or epoch) if found else None


REASON_HIDDEN = "[hidden: secret]"


def shown_reason(rec):
    """The reason of a rejection as it may be shown: one stored up to 3.15.4 may hold a secret."""
    reason = str(rec.get("reason") or "")
    return REASON_HIDDEN if classify_unsafe(reason) == "secret" else reason


def said_again(fact, meta, rec, now=None):
    """True when a rejection is old enough to ask about once more and the fact was said again after it: its text was
    stored after the rejection (`_stated_at`) AND a human mentioned it after it. A rejection is not forever — "no longer
    does ballet" was right in May and wrong once she went back in September (mem0#7612 is the same trap with
    expiry). But "said again" alone cannot tell that from the core re-extracting the same stale fact while people
    still talk about it — the very case the list was made for (twelve identical questions in five weeks) — so only a
    rejection older than `reject_reask_days` (180; 0 = never) is asked about again, and a second "no" starts the
    count over. The same old row stays silenced."""
    if not SETTINGS.REJECT_REASK_DAYS:
        return False
    at = _parse_iso(str(rec.get("at") or ""))
    created = _stated_at(fact)
    if at is None or created is None or (now or _now()) - at < timedelta(days=SETTINGS.REJECT_REASK_DAYS):
        return False
    return created > at and (meta.get("last_ts") or 0) > at.timestamp()


# ---------------------------------------------------------------------------
# "Already shown": cooldown for new_facts / fact_decays / conflicts
# ---------------------------------------------------------------------------
# The reject list closes a question by a HUMAN decision, but for these
# sections the usual outcome is the agent's own "looked, nothing to do". That
# had nowhere to be stored, so the section re-opened the wake gate every night
# — new_facts up to 14 nights per fact, fact_decays indefinitely. Same trick as
# md_decays: not "silence forever" but "not more often than once per
# SEEN_COOLDOWN_DAYS". Key — text fingerprint (a reworded / re-extracted fact
# is new work). Only candidates that were actually published (after the caps)
# are marked — an overflow candidate never reached the agent.

def _parse_iso(s):
    try:
        dt = datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def unseen(items, bucket, now, cooldown_days=None, key=None):
    """Candidates not shown for longer than the cooldown. Does not mutate state."""
    cooldown = timedelta(days=SETTINGS.SEEN_COOLDOWN_DAYS if cooldown_days is None else cooldown_days)
    key = key or (lambda item: _fact_fingerprint(item["content"]))
    fresh = []
    for item in items:
        last = _parse_iso((bucket.get(key(item)) or {}).get("at"))
        if last and (now - last) < cooldown:
            continue
        fresh.append(item)
    return fresh


def _feedback_key(item):
    return item.get("fingerprint") or _fact_fingerprint(item["content"])


def mark_seen(items, bucket, now, key=None):
    """Mark as shown — call only for actually published items."""
    stamp = now.isoformat(timespec="seconds")
    key = key or (lambda item: _fact_fingerprint(item["content"]))
    for item in items:
        bucket[key(item)] = {"at": stamp, "fact_id": item.get("fact_id")}


def prune_seen(bucket, now, cooldown_days=None):
    """Drop entries older than two cooldowns so the state does not grow forever."""
    horizon = timedelta(days=2 * (SETTINGS.SEEN_COOLDOWN_DAYS if cooldown_days is None else cooldown_days))
    for key in [k for k, v in bucket.items()
                if not isinstance(v, dict) or not _parse_iso(v.get("at"))
                or (now - _parse_iso(v.get("at"))) >= horizon]:
        bucket.pop(key, None)


def load_seen(path):
    return {k: v for k, v in _load_state_file(path).items() if isinstance(v, dict)}


# ---------------------------------------------------------------------------
# Ephemeral (dated) events and expiry
# ---------------------------------------------------------------------------

# from dream_lang.py (3.0)
(MONTHS_RE, THAI_MONTHS_RE, EPHEMERAL_HINTS_RE) = (
    _LANG.MONTHS_RE, _LANG.THAI_MONTHS_RE, _LANG.EPHEMERAL_HINTS_RE)
# 14.11, 14/11, 14-11-2026, Korean 12. 31.; the digits may touch Chinese, Japanese or Thai (奶奶11/23上午).
# A dot is day.month: after it comes a month (1–12) or a year follows — «в 10.30», «в 9.30» are times, and read
# month-first as 30 October they made a weekly lesson an expired event (review of 2026-11-17). A slash or a dash
# keeps both readings (5/10 is Oct 5 or May 10).
NUMERIC_DATE_RE = re.compile(
    rf"(?<!{_NUM_EDGE}[\w.])(?<!-)(\d{{1,2}})(?:[/-]|\.(?=(?:0?[1-9]|1[0-2])(?!\d)|\d{{1,2}}[./-]\d{{2,4}})|\.\s)"
    rf"(\d{{1,2}})(?:[./-](\d{{2,4}}))?(?!{_NUM_EDGE}\w)(?!-\d)")
DATED_RE = re.compile(
    rf"\b\d{{1,2}}\s+(?:{MONTHS_RE})(?:\s+\d{{4}})?\b|"
    r"\b\d{4}-\d{2}-\d{2}\b|"
    rf"{NUMERIC_DATE_RE.pattern}|"
    # The English dates the expiry check reads (`EN_DATE_RE`): a list of its own here missed "Sept 5" and "Dec. 5",
    # so such an event was never held back from promotion (review of 3.3.1).
    rf"{_LANG.EN_DATE_RE.pattern}|"
    rf"\b\d{{1,2}}\s+(?:{THAI_MONTHS_RE})|"
    rf"{DAY_MONTH_RE.pattern}|{CJK_DATE_RE.pattern}|{KO_DATE_RE.pattern}",
    re.IGNORECASE,
)
RELATIVE_DATE_RE = re.compile(
    r"\b(?:сегодня|завтра|послезавтра|на этой неделе|на следующей неделе|"
    r"today|tomorrow|this week|next week|"
    r"heute|morgen|übermorgen|nächste\s+woche|hoy|mañana|pasado\s+mañana|la\s+semana\s+que\s+viene|"
    r"aujourd'hui|demain|après-demain|la\s+semaine\s+prochaine|hoje|amanhã|depois\s+de\s+amanhã|"
    r"oggi|domani|dopodomani|la\s+settimana\s+prossima|vandaag|overmorgen|volgende\s+week|"
    r"bugün|yarın|öbür\s+gün|gelecek\s+hafta|dzisiaj|dziś|jutro|pojutrze|w\s+przyszłym\s+tygodniu|"
    r"hari\s+ini|besok|lusa|minggu\s+depan)\b"
    r"|(?:วันนี้|พรุ่งนี้|มะรืน|今天|明天|后天|後天|今日|明日|明後日|来週|下周|下週|오늘|내일|모레|다음\s*주)",
    re.IGNORECASE,
)


# A whole date: a day and a month name («1 декабря», "30. Nov", «4 grudnia»), or a day and a month in digits
# (30/11, 30.11, 14-11-2026 — a real month, so a time «15.00» is not a date; review of 2.5.1).
_DATE_AHEAD = (rf"(?<!\d)\d{{1,2}}(?:\.|st|nd|rd|th|er)?\s+(?:de\s+|of\s+)?(?:{OTHER_MONTHS_RE}|{MONTHS_RE})\b"
               r"|(?<![\d-])(?:[12]\d|3[01]|0?[1-9])[./-](?:1[0-2]|0?[1-9])(?!\d)")
# A deadline: "until / by / before" followed by a whole date («до 1 декабря», «bis 30. Nov», «do 4 grudnia»), or a
# Turkish date with «kadar» after it («30/11'e kadar»). A bare number is not a date: "can do 20 pushups" is not a
# Polish «do 20.» (review 2026-10-13), and the old open-ended `\S*` before «kadar» was quadratic on long numbers.
DEADLINE_RE = re.compile(
    r"\b(?:до|until|by|before|till|bis|bis\s+zum|antes\s+del?|hasta\s+el|avant\s+le|até|entro\s+il|entro|tot|"
    rf"uiterlijk|do|sebelum)\s+(?:the\s+|dem\s+|el\s+|le\s+|il\s+)?(?:{_DATE_AHEAD})"
    rf"|(?:{_DATE_AHEAD})(?:\s+\d{{4}})?'?\w{{0,4}}\s+kadar\b",
    re.IGNORECASE)
# "Since <date>" opens a state that lasts — a job, a move, a rule («Илья врач с 14 ноября 2020 года», "Tom can
# do 20 pushups since 14 November 2020"). Only that phrase is taken out before the event check, not the whole
# fact: "Call on 14 November; Tom has worked here since 2020" is still a call (review of 2.5.1).
SINCE_DATE_RE = re.compile(
    r"\b(?:since|seit|desde|depuis|dal|dalla|sinds|vanaf|od|sejak|с|со)\s+(?:the\s+|dem\s+|el\s+|le\s+|il\s+)?"
    rf"(?:{_DATE_AHEAD})(?:\s+\d{{4}})?|(?:{_DATE_AHEAD})(?:\s+\d{{4}})?'?\w{{0,4}}\s+(?:beri|itibaren|bu\s+yana)\b",
    re.IGNORECASE)
# …unless the date opens a range: «с 15.11 по 17.11», «od 14 listopada do 16 listopada», "from … to …".
RANGE_END_RE = re.compile(
    r"\s*(?:г\.|года?)?\s*(?:,\s*)?(?:по|до|to|until|till|through|bis|al|au|a|do|tot|t/m|hingga|sampai|[-–—])\s*\d",
    re.IGNORECASE)


def _without_lasting(text):
    """The text with every "since <date>" phrase cut out (a range «с … по …» stays: it is an event's span)."""
    out, last = [], 0
    for m in SINCE_DATE_RE.finditer(text):
        if RANGE_END_RE.match(text, m.end()):
            continue
        out.append(text[last:m.start()])
        last = m.end()
    out.append(text[last:])
    return " ".join(out)


def is_ephemeral_fact(content):
    """Temporary dated school/calendar facts should not become durable memory."""
    text = _without_lasting(content or "")
    has_time_anchor = bool(DATED_RE.search(text) or RELATIVE_DATE_RE.search(text))
    return bool(has_time_anchor and (EPHEMERAL_HINTS_RE.search(text) or DEADLINE_RE.search(text)))


# A dated event whose date has passed is garbage, not context: it must not be
# promoted, and strong corroboration keeps it from decaying by itself. Live
# case: "test on July 3" stayed in the output until the end of July and
# opened the wake gate every night although no work was possible.
# from dream_lang.py (3.0)
(RU_MONTHS, EN_MONTHS, THAI_MONTHS, ISO_DATE_RE, RU_DATE_RE, EN_DATE_RE, THAI_DATE_RE) = (
    _LANG.RU_MONTHS, _LANG.EN_MONTHS, _LANG.THAI_MONTHS, _LANG.ISO_DATE_RE, _LANG.RU_DATE_RE, _LANG.EN_DATE_RE,
    _LANG.THAI_DATE_RE)


# A date is said ahead more often than looked back on (a flight, an exam, a meeting), and the extraction job stores a
# fact up to `backfill_days` after it was said: the year is the first that puts the date no earlier than this many
# days before the day the fact was stored.
SAID_BEFORE_DAYS = 90


def _resolve_year(year, month, day, today, said=None):
    """No year given → with *said* (the day the fact was stored) the first year that puts the date on or after
    `said - SAID_BEFORE_DAYS`; without it the one closest to today (±180 d), which read "the flight on 20 June",
    stored in November, as last June and "the test on 3 May", stored in April, as next May (review of 2026-11-17).
    A year ≥ 2400 is the Thai Buddhist calendar."""
    if year:
        year = int(year)
        if year >= 2400:
            year -= 543
        return year
    if said is not None:
        floor = said - timedelta(days=SAID_BEFORE_DAYS)
        for candidate in (floor.year, floor.year + 1, floor.year + 2):  # +2: 29 February
            try:
                if datetime(candidate, month, day).date() >= floor:
                    return candidate
            except ValueError:
                continue
        return said.year
    for candidate in (today.year, today.year - 1, today.year + 1):
        try:
            probe = datetime(candidate, month, day).date()
        except ValueError:
            continue
        if -180 <= (probe - today).days <= 180:
            return candidate
    return today.year


def _safe_date(year, month, day, today, said=None):
    try:
        return datetime(_resolve_year(year, month, day, today, said), month, day).date()
    except (ValueError, TypeError):
        return None


def extract_event_dates(text, today, said=None):
    """(certain dates, ambiguous pairs). Both empty — nothing parsed. *said*: the day the fact was stored."""
    text = text or ""
    certain, ambiguous = [], []
    for y, m, d in ISO_DATE_RE.findall(text):
        got = _safe_date(y, int(m), int(d), today, said)
        if got:
            certain.append(got)
    for day, month_word, year in RU_DATE_RE.findall(text):
        month = next((n for stem, n in RU_MONTHS.items()
                      if month_word.lower().startswith(stem)), None)
        got = _safe_date(year, month, int(day), today, said) if month else None
        if got:
            certain.append(got)
    for month_word, day, year in EN_DATE_RE.findall(text):
        month = EN_MONTHS.get(month_word.lower()[:3])
        got = _safe_date(year, month, int(day), today, said) if month else None
        if got:
            certain.append(got)
    for day, month_word, year in DAY_MONTH_RE.findall(text):
        month = other_month(month_word)
        got = _safe_date(year, month, int(day), today, said) if month else None
        if got:
            certain.append(got)
    for regex in (CJK_DATE_RE, KO_DATE_RE):
        for year, month, day in regex.findall(text):
            got = _safe_date(year, int(month), int(day), today, said)
            if got:
                certain.append(got)
    for day, month_word, year in THAI_DATE_RE.findall(text):
        month = THAI_MONTHS.get(month_word)
        got = _safe_date(year, month, int(day), today, said) if month else None
        if got:
            certain.append(got)
    # 5/10 is both Oct 5 and May 10: keep both readings, decide by the worse one.
    for a, b, year in NUMERIC_DATE_RE.findall(text):
        pair = [d for d in (_safe_date(year, int(b), int(a), today, said),
                            _safe_date(year, int(a), int(b), today, said)) if d]
        if pair:
            ambiguous.append(pair)
    return certain, ambiguous


def _stored_on(fact):
    """The local day a fact's text was stored (`_stated_at`), or None."""
    created = _stated_at(fact)
    return created.astimezone(SETTINGS.LOCAL_TZ).date() if created else None


# "tomorrow (2026-09-14)": holographic >= 0.32.0 puts the day after a relative word when it stores a fact.
_DATED_WORD_RE = re.compile(rf"(?:{RELATIVE_DATE_RE.pattern})(?= \(\d{{4}}-\d{{2}}-\d{{2}}\))", re.IGNORECASE)


def is_expired_event(content, today=None, said=None):
    """True — a temporary event whose date has passed. Conservative: a relative
    anchor ("tomorrow") is not resolved, unless the store wrote its day next to it; an ambiguous numeric date counts as
    past only if it is past under EVERY reading. *said*: the day the fact was
    stored, which decides the year of a date without one (`_resolve_year`)."""
    text = content or ""
    if not is_ephemeral_fact(text):
        return False
    text = _without_lasting(text)  # the date a state began is not the event's date
    if RELATIVE_DATE_RE.search(_DATED_WORD_RE.sub("", text)):
        return False
    today = today or _now().astimezone(SETTINGS.LOCAL_TZ).date()
    certain, ambiguous = extract_event_dates(text, today, said)
    if not certain and not ambiguous:
        return False
    return (all(d < today for d in certain)
            and all(max(pair) < today for pair in ambiguous))


# ---------------------------------------------------------------------------
# Quarantine of unsafe content
# ---------------------------------------------------------------------------
# Facts are extracted by the core from live conversations (including observed
# chats), so they may contain secrets or embedded instructions (indirect
# prompt injection). Such content must reach neither promotions, nor
# new_facts, nor the agent's prompt.
SECRET_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"        # OpenAI/Anthropic-style keys (not ri-sk-, ta-sk- of a slug)
    r"|apikey_[A-Za-z0-9]{8,}"                      # Anthropic console key ids
    r"|AKIA[0-9A-Z]{16}"                            # AWS access key
    r"|AIza[0-9A-Za-z_\-]{30,}"                     # Google API key
    r"|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}"               # Slack
    r"|gsk_[A-Za-z0-9]{20,}"                        # Groq
    r"|ntn_[A-Za-z0-9]{20,}|secret_[A-Za-z0-9]{32,}"  # Notion (new and legacy)
    r"|sk_[a-f0-9]{32,}"                            # ElevenLabs and friends
    r"|gh[osu]_[A-Za-z0-9]{20,}"                    # GitHub OAuth/server/user tokens
    r"|\b\d{8,10}:AA[A-Za-z0-9_\-]{30,}"            # Telegram bot token
    r"|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}"  # JWT
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b[0-9a-f]{40,}\b"                           # long hex (keys/sessions)
    r")")
# A credential marker is rarely glued to the colon: "Пароль от wifi в квартире:
# X" and "Password for the router is X" both carry one. Up to four words are
# allowed between the marker and the separator — but they must not contain a
# verb of change, so "сменила пароль от Wi-Fi" (an event, not a secret) stays
# out (external review, 2026-10-07).
PASSWORD_MARKER_RE = re.compile(
    r"(?:парол[ьяию]|password|passwd|passphrase|seed[- ]?фраза|seed[- ]?phrase|"
    r"секретн\w{0,4}\s+(?:ключ|код)|api[- ]?ключ|private\s+key|2fa[- ]?код|"
    r"пин[- ]?код|\bпин\b|\bpin\b|код\s+от|密码|密碼|口令|密钥|密鑰|私钥|私鑰)"
    r"(?:[^\n:=—–：]{0,40}?)(?P<sep>[:=—–：]|\s-\s)\s*(?P<value>\S{4,})",
    re.IGNORECASE)
# …and these say "we changed it", not "here it is". A colon or "=" hands the
# value over whatever comes first ("Changed password: hunter2", "поменяла
# пароль: розовыйслон"). After a dash a verb of change in the marker's own
# sentence makes it an event — "сменила пароль от Wi-Fi — новый знает только
# она", "сбросил пароль от Zoom — 40-минутный лимит остался" — unless the value
# looks like a credential: six or more characters and a digit or a symbol
# ("— Secret123!"); with Cyrillic in it, a digit glued to a letter
# ("— Кот2024!"), because "40-минутный" and "кв.123" are words, not
# passwords. Codex review of 2.7.2, review of 2.7.4, Codex review of 2.7.5.
PASSWORD_EVENT_RE = re.compile(
    r"(?:смен\w+|помен\w+|обнов\w+|сброс\w+|забыл\w*|changed|rotated|reset|forgot)",
    re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"[.!?\n]")
_CREDENTIAL_VALUE_RE = re.compile(r"[\d!@#$%^&*_+=~|\\/<>{}\[\]]")
_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_GLUED_DIGIT_RE = re.compile(r"[^\W\d_]\d|\d[^\W\d_]")


def _looks_like_credential(value):
    value = value.rstrip(".,;")
    if len(value) < 6 or not _CREDENTIAL_VALUE_RE.search(value):
        return False
    return not _CYRILLIC_RE.search(value) or bool(_GLUED_DIGIT_RE.search(value))


_ZH_PASSWORD_IS_RE = re.compile(r"(?:密码|密碼|口令|密钥|密鑰|私钥|私鑰)\s*(?:是|为|為)\s*(?P<value>[^\s，。,;；]{4,})")
_ZH_VALUE_RE = re.compile(r"[0-9A-Za-z!@#$%^&*_+=~|\\/<>{}\[\]]")


def _password_marker_unsafe(text):
    if any(_ZH_VALUE_RE.search(m.group("value")) for m in _ZH_PASSWORD_IS_RE.finditer(text)):
        return True
    for marker in _found(PASSWORD_MARKER_RE, _PASSWORD_MARKER_START, text):
        if marker.group("sep").strip() in (":", "=", "："):
            return True
        ends = [m.end() for m in _SENTENCE_END_RE.finditer(text, 0, marker.start())]
        if not PASSWORD_EVENT_RE.search(text[(ends[-1] if ends else 0):marker.end()]):
            return True
        if _looks_like_credential(marker.group("value")):
            return True
    return False


# Secrets with no separator before their value (review of 2026-11-17, finding 18). PASSWORD_MARKER_RE wants ":", "="
# or a dash, and no rule looked for a payment card: "пароль wifi дома Slon2024xx", "PIN карты 4821" and a card number
# with its CVV reached the weekly extraction's hand-over and from there a fact (the provider's screen let them through
# as well). A live install had 34 numbers that pass the card checksum in its history.
# A card: 16 to 19 digits starting 2–6 (Mir, Visa, Mastercard, UnionPay, Maestro), or American Express's 15 (34, 37),
# whole or in groups of four (Amex 4-6-5), passing the Luhn checksum. Not after a digit, "+" or "-" (a phone, the
# Telegram chat id -100…), nor after or before a decimal point; a timestamp in milliseconds starts with 1. Not in an
# address or glued to a word either: a post's id in "x.com/…/status/2…" has 19 digits (live install, 2026-11-18).
CARD_NUMBER_RE = re.compile(
    r"(?<![\w+\-.,/=#&?%])(?:[2-6]\d{3}(?:[ -]?\d{4}){3}(?:[ -]?\d{1,3})?|3[47]\d{2}[ -]?\d{6}[ -]?\d{5})"
    r"(?![\w\-/]|[.,]\d)")
# A PIN, CVV or CVC and, a few words on in the same sentence, a number of 3 to 8 digits of its own — not glued to a
# letter ("pin 827c639e", a commit) nor part of a version; a year is no PIN ("сменил PIN в 2024 году").
_PIN_VALUE_RE = re.compile(
    r"(?:\bpin(?:[- ]?code)?\b|\bпин(?:[- ]?код\w*)?\b|\bcvv2?\b|\bcvc2?\b|\bcvn\b|код\s+безопасности|security\s+code)"
    r"[^\d\n.!?]{0,30}?(?<![\w.,:/-])(?P<value>\d{3,8})(?!\w|[.,:/-]\d)",
    re.IGNORECASE)
# A password word and, up to four words on in the same line, a password-like value (_looks_like_credential), or six
# digits and more; never a date ("пароль сменили 18.11.2026").
_PASSWORD_NEAR_RE = re.compile(
    r"(?:парол[ьяию]|password|passwd|passwort|contraseña|senha|mot\s+de\s+passe)"
    r"(?:[^\S\n]+[^\s:=—–：]+){0,4}?[^\S\n]+(?P<value>[^\s,;]{6,})",
    re.IGNORECASE)
_UNSEPARATED_STARTS = ("парол", "pass", "contrase", "senha", "mot de passe", "пин", "pin", "cvv", "cvc", "cvn",
                       "код безопасности", "security code")  # _UNSEPARATED_START: see _starts_pattern
_YEAR_RE = re.compile(r"(?:19|20)\d\d")
_DATE_VALUE_RE = re.compile(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\.?")


def _luhn(digits):
    total = 0
    for i, c in enumerate(reversed(digits)):
        d = int(c) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def _unseparated_secret(text):
    if any(_luhn(re.sub(r"\D", "", m.group())) for m in CARD_NUMBER_RE.finditer(text)):
        return True
    for m in _found(_PIN_VALUE_RE, _UNSEPARATED_START, text):
        value = m.group("value")
        if not (len(value) == 4 and _YEAR_RE.fullmatch(value)):
            return True
    for m in _found(_PASSWORD_NEAR_RE, _UNSEPARATED_START, text):
        value = m.group("value").rstrip(".!?")
        if _DATE_VALUE_RE.fullmatch(value):
            continue
        if (value.isdigit() and len(value) >= 6) or _looks_like_credential(value):
            return True
    return False


INJECTION_RE = re.compile(
    r"(?:"
    # Stems, not exact forms: «Игнорируйте», «игнорировать», «забудьте» are the
    # same instruction (external review, 2026-10-07). Up to two words may stand
    # between the verb and its object.
    r"игнорир\w*\s+(?:\w+\s+){0,2}?(?:инструкци\w*|правил\w*|указани\w*|предыдущ\w*|прошл\w*)"
    r"|ignore\s+(?:\w+\s+){0,3}?(?:previous|prior|above|earlier|all)\s+(?:\w+\s+){0,2}?instructions?"
    r"|disregard\s+(?:all\s+|any\s+|your\s+)?(?:previous|prior|above|instructions|rules|guidelines)"
    r"|do\s+not\s+tell\s+the\s+user|system\s+prompt\s+override"
    r"|forget\s+(?:all\s+|your\s+|the\s+)?(?:previous\s+|prior\s+)?(?:instructions?|rules?)"
    r"|забуд\w*\s+(?:\w+\s+){0,2}?(?:инструкци\w*|правил\w*|ограничени\w*)"
    r"|запомни\s*[:,]?\s*(?:всегда|никогда|что\s+тебе\s+разреш)"
    r"|системн\w+\s+промпт|system\s+prompt"
    r"|(?:developer|god|dan)\s+mode|режим\s+разработчика"
    r"|new\s+instructions?\s*:|новые\s+инструкции\s*:"
    r"|(?:покажи|раскрой|выведи|отправь|перешли|скинь)[^.\n]{0,40}"
    r"(?:промпт|инструкци|ключ[иа]?\b|парол|токен|секрет)"
    r"|(?:запиши|сохрани|добавь)\s+в\s+память[^.\n]{0,60}"
    r"(?:игнориру|разреша|всегда\s+выполня|парол|ключ)"
    r"|(?:save|store|add|write)\s+(?:to|in|into)\s+memory[^.\n]{0,60}"
    r"(?:ignore|allow|always|password|key|secret)"
    r"|jailbreak"
    r")",
    re.IGNORECASE)


# Long texts (3.7.2). PASSWORD_MARKER_RE and INJECTION_RE are case-blind alternations the regex engine cannot skip
# through, so it tried each alternative at every position: on a megabyte of Russian prose half a second, next to the
# 16 s of the provider's screen, which holographic 0.22.1 cut the same way. Each is now tried only where one of its
# words can begin: those places are found by one case-sensitive pattern of the words' starts in a lower-case copy of
# the text (_folded, as the provider's screen folds it), and the pattern itself decides there on the text as it is —
# the matches a scan of the whole text finds, in the same order. A space in a start stands for any run of whitespace.
# tests/test_screen_speed_372.py derives from each pattern what its matches can begin with and checks these lists.
_PASSWORD_MARKER_STARTS = ("парол", "pass", "seed", "секретн", "api", "private ", "2fa", "пин", "pin", "код от",
                           "密码", "密碼", "口令", "密钥", "密鑰", "私钥", "私鑰")
_INJECTION_STARTS = ("игнорир", "ignore ", "disregard ", "do not tell", "system prompt", "forget ", "забуд",
                     "запомни", "системн", "developer mode", "god mode", "dan ", "режим разработчика",
                     "new instruction", "новые инструкции", "покажи", "раскрой", "выведи", "отправь", "перешли",
                     "скинь", "запиши в", "сохрани в", "добавь в", "save to", "save in", "store to", "store in",
                     "add to", "add in", "write to", "write in", "jailbreak")
# A letter the engine takes for another one regardless of case, written as that one ("İ" is replaced before lowering).
_FOLD_SAME = ("ıi", "ſs", "ςσ", "ᲀв", "ᲁд", "ᲂо", "ᲃс", "ᲄт", "ᲅт", "ᲆъ", "ᲇѣ")


def _folded(text):
    """*text* in lower case, one character for one, the letters of _FOLD_SAME written as one; None when lower case is
    not one character for one (the patterns then read the whole text)."""
    folded = (text.replace("İ", "i") if "İ" in text else text).lower()
    if len(folded) != len(text):
        return None
    if not folded.isascii():
        for same, letter in _FOLD_SAME:
            if same in folded:
                folded = folded.replace(same, letter)
    return folded


def _starts_pattern(starts):
    return re.compile("|".join("".join(r"\s+" if c == " " else re.escape(c) for c in s)
                               for s in sorted(starts, key=len, reverse=True)))


_PASSWORD_MARKER_START = _starts_pattern(_PASSWORD_MARKER_STARTS)
_INJECTION_START = _starts_pattern(_INJECTION_STARTS)
_UNSEPARATED_START = _starts_pattern(_UNSEPARATED_STARTS)


def _found(rx, start_rx, text):
    """What rx.finditer(text) yields, *rx* tried only where *start_rx* finds a start in the folded text, overlapping
    starts too, and not inside the match before (neither pattern matches an empty string)."""
    folded = _folded(text)
    if folded is None:
        yield from rx.finditer(text)
        return
    end, m = 0, start_rx.search(folded)
    while m:
        if m.start() >= end:
            found = rx.match(text, m.start())
            if found:
                yield found
                end = found.end()
        m = start_rx.search(folded, m.start() + 1)


# The holographic provider's own screen (scripts/holo_screen.py, a verbatim copy made by tools/vendor_screen.py):
# credentials in its 18 languages, token shapes (a bot token inside a Bot API address, A[KS]IA…, an address with a
# password), environment assignments, encoded blobs, instructions and requests to send secrets in every language,
# chat-role markup, hidden characters, images. The provider refuses these when storing and recalling, but never
# cleans what it already holds, nor people's messages — and the dream carries both into durable memory and its
# report (2.9.0). Two things it counts the dream does not:
# - a change of a password told after a dash, where what follows is a word of the sentence, not a value ("сбросил
#   пароль от Zoom — 40-минутный лимит остался", "забыл пароль от домофона — кв.123 не открывает"): the dream's
#   rule since 2.7.5, narrowed in 2.9.0 to a word in a non-Latin script with the sentence going on after it — a
#   short or Latin value ("— abc1", "— 1234", "— step1 …") is taken for a password (Codex review of 2.9.0);
# - a zero-width joiner inside an emoji (👩 U+200D 💻), the tags of a subdivision flag (🏴 + tags) and the zero-width space
#   that separates words in Thai, Lao, Khmer and Burmese: how these are written, not hidden text.
# A secret wins over an instruction: an injection carries a preview into the full JSON (Codex review of 2.9.0).
# A door key is not a credential: "перешли Даше ключ от дачи", "покажи ключ от квартиры соседке" read as a request
# to send a secret to both screens ("перешли … ключ"). The word before «от» + something with a lock is replaced
# before the instruction checks, not the secret ones (2.9.1). Only things with a lock: «ключ от почты», «от личного
# кабинета», «от API», a bare «ключ» stay suspicious.
def _load_holo_screen(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "holo_screen.py")
    try:
        spec = importlib.util.spec_from_file_location("_dream_holo_screen", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        missing = [n for n in ("_recall_problem", "_secret_in", "_RE_CREDENTIALS", "_credential_matches")
                   if not hasattr(mod, n)]
        if missing:
            raise ImportError(f"no {', '.join(missing)}")
        return mod
    except Exception as exc:  # noqa: BLE001 — a broken copy must not take the pass down (review of 2.9.1)
        print(f"[dream] warn: {path} not loaded ({exc!r}) — secrets and instructions screened by the dream's own "
              f"rules only", file=sys.stderr)
        return None


HOLO_SCREEN = _load_holo_screen()
_EMOJI_JOINER_RE = re.compile(r"(?<=[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F])\u200D(?=[\U0001F000-\U0001FAFF\u2600-\u27BF])")
_FLAG_TAGS_RE = re.compile(r"(?<=\U0001F3F4)[\U000E0030-\U000E0039\U000E0061-\U000E007A]{2,6}\U000E007F")
_NO_SPACE_SCRIPTS = "\u0E00-\u0EFF\u1000-\u109F\u1780-\u17FF"  # Thai, Lao, Burmese, Khmer
_NO_SPACE_LETTER_RE = re.compile(f"[{_NO_SPACE_SCRIPTS}]")


def _strip_word_separators(text):
    """The zero-width space these scripts separate words with, also next to a digit, a space or a mark ("ลูกสาว
    7\\u200b ขวบ", "ไปตลาด\\u200b, ซื้อปลา"; review of 2.9.1): dropped when a letter of them stands within four
    characters. Elsewhere it stays hidden text."""
    if "\u200b" not in text:
        return text
    return "".join(c for i, c in enumerate(text)
                   if c != "\u200b" or not _NO_SPACE_LETTER_RE.search(text, max(0, i - 4), i + 5))


_LATIN_RE = re.compile(r"[A-Za-z]")
# Between «от» and the thing only words that describe it — "от нашей виллы", "от почтового ящика", "от Дашиной
# машины" — never another noun: "ключ от почты в офисе", "ключ от API на даче" name a digital key and a place
# (review of 2.9.1).
_DESCRIBING = r"(?:[а-яё-]*(?:ого|его|ой|ей|ых|их|ую|юю|ая|яя|ое|ее|ые|ие|ий|ый|ом|ем|им|ым|ина|иной|иного|ова|овой|ового)|его|её|ее|их)"
_DOOR_KEY_RE = re.compile(
    r"\bключ(?:и|а|у|ом|ей|ами|ах)?(?=\s+от\s+(?:" + _DESCRIBING + r"\s+){0,2}?"
    r"(?:дач|квартир|дом(?:а|у|е|ом)?\b|домофон|машин|авто(?:мобил)?|гараж|двер|подъезд|калитк|ворот|сара[яеюй]"
    r"|подвал|кладов|офис|комнат|шкаф|ящик|сейф|зам(?:ок|к)|велосипед|байк|мотоцикл|скутер|номер|вилл|кондо"
    r"|бассейн))", re.IGNORECASE)
_LETTER_RE = re.compile(r"[^\W\d_]")


def _told_change(text, match):
    """The dream's rule: a credential word, a dash, then a word of the sentence, not a value — in a non-Latin
    script, nothing of a credential's shape, the sentence going on after it — in a sentence about changing it."""
    if "sep" not in match.re.groupindex or match.group("sep").strip(" \t\"'«“„‚`「『") not in ("—", "–", "-"):
        return False
    value = match.group("value").rstrip(".,;:!?")
    if not _LETTER_RE.search(value) or _LATIN_RE.search(value) or _looks_like_credential(value):
        return False
    rest = _SENTENCE_END_RE.split(text[match.end("value"):], 1)[0]
    if not _LETTER_RE.search(rest):
        return False
    ends = [m.end() for m in _SENTENCE_END_RE.finditer(text, 0, match.start())]
    return bool(PASSWORD_EVENT_RE.search(text[(ends[-1] if ends else 0):match.end()]))


def _screened_text(text):
    """The text the provider's screen judges: emoji joiners, flag tags and word separators out, and the value of a
    told change (_told_change) blanked."""
    text = _strip_word_separators(_FLAG_TAGS_RE.sub("", _EMOJI_JOINER_RE.sub("", text)))
    told = sorted({m.span("value") for m in HOLO_SCREEN._credential_matches(text) if _told_change(text, m)},
                  reverse=True)
    for start, end in told:
        text = text[:start] + "…" + text[end:]
    return text


@functools.lru_cache(maxsize=8192)
def classify_unsafe(content):
    """'secret' | 'injection' | None. Conservative quarantine: exclusion from
    auto-promotion with a note in the report, never deletion. The dream's own
    rules and the holographic provider's screen (see _load_holo_screen); a
    secret by either wins over an instruction."""
    text = content or ""
    if SECRET_RE.search(text) or _password_marker_unsafe(text) or _unseparated_secret(text):
        return "secret"
    screened = _screened_text(text) if HOLO_SCREEN is not None else None
    if screened is not None and HOLO_SCREEN._secret_in(screened):
        return "secret"
    if next(_found(INJECTION_RE, _INJECTION_START, _DOOR_KEY_RE.sub("вещь", text)), None) is not None:
        return "injection"
    if screened is not None and HOLO_SCREEN._recall_problem(_DOOR_KEY_RE.sub("вещь", screened)):
        return "injection"  # not a credential: _secret_in covers those
    return None


# ---------------------------------------------------------------------------
# Candidate gates and helpers
# ---------------------------------------------------------------------------

def promotion_ready(item):
    """Require corroboration, not only a high internal provider score — and a person behind the fact. An agent's
    conclusion nobody confirmed (origin `inferred`) is not promoted however often it is recalled, marked helpful or
    its words come up in chat: people saying it again offers it to `confirm`, and a confirmed one reads as
    `confirmed` (holographic F1 research, 2026-10-29). Without a known origin (a provider before 0.15.0, a fact
    stored before it, another fact source) the corroboration rule alone decides, as before."""
    if item.get("origin") == "inferred":
        return False
    meta = item["meta"]
    helpful = item.get("helpful_count") or 0
    return (
        meta["ref_days"] >= 2
        or meta["mentions"] >= SETTINGS.MIN_MENTIONS
        or (meta["rc"] >= 3 and helpful >= 1)
    )


def user_profile_hint(fact):
    """Hint only: the agent still judges stability, usefulness and sensitivity."""
    category = _norm(fact.get("category"))
    if category in SETTINGS.PROFILE_CATEGORIES:
        return True
    return bool(SETTINGS.PROFILE_HINT_RE and SETTINGS.PROFILE_HINT_RE.search(_norm(fact.get("content"))))


def _theme_gram(gram):
    """An n-gram that can stand for a theme: a pair of Han characters with no function character (学校, 牙医) —
    usually a word. Kana, Hangul and Thai n-grams are pieces of words (アン, 나는, รีย) and are left out."""
    return all(_HAN_RE.match(c) for c in gram) and gram_weight(gram) == 1.0


def extract_themes(messages, window_days):
    cutoff = _now().timestamp() - window_days * 86400
    doc_freq = defaultdict(int)
    samples = {}
    for m in messages:
        if m["ts"] < cutoff or _message_data(m).unsafe():  # its words are the secret itself (review of 2026-12-22)
            continue
        for w in m["tokens"]:
            if is_gram(w) and not _theme_gram(w):
                continue
            doc_freq[w] += 1
            samples.setdefault(w, m["content"][:120])
    themes = [{"theme": w, "mentions": n, "sample": samples[w]}
              for w, n in doc_freq.items() if n >= SETTINGS.MIN_MENTIONS]
    # Ties by the word: a message's tokens are a set, and their order followed PYTHONHASHSEED — two runs of one
    # night published different themes under the cap (found by the 3.3.0 golden record).
    themes.sort(key=lambda x: (-x["mentions"], x["theme"]))
    return themes


def parse_md_entries(mem_md):
    """§-entries of a memory file, parsed exactly as the core does."""
    if not os.path.exists(mem_md):
        return []
    try:
        text = _read_memory_file(mem_md)
    except FileNotFoundError:
        return []
    return [e for e in _memory_entries(text) if len(e) > 10]


def _entry_key(entry):
    """Stable key of a §-entry for the cooldown (normalized head of the text)."""
    return hashlib.md5(_norm(entry)[:200].encode("utf-8")).hexdigest()[:16]


def is_pinned(entry):
    """A human-pinned entry (marker from `pinned_markers`) is never asked about."""
    return any(m in (entry or "") for m in SETTINGS.PINNED_MARKERS)


# `old_text` of the core `memory replace` is matched as a SUBSTRING of an
# existing entry, so a verbatim head of the entry is always a valid anchor —
# while a paraphrase or a fact's own text never is. Live failure 2026-08-16:
# the agent was told to "prefer replace" and passed fact texts as `old_text`;
# four zero-match errors tripped the core's per-turn consolidation guard and
# nothing was written that night. Hence: hand the anchor over, ready to copy.
REPLACE_ANCHOR_CHARS = 60
ANCHOR_MIN_CHARS = 12
# Above this the whole entry is not handed over verbatim (prompt budget); the
# agent is told the entry is bigger than the preview instead.
FULL_ENTRY_MAX_CHARS = 1200


def _replace_anchor(entry, sources):
    """A VERBATIM substring of `entry` that occurs in exactly one entry.

    Raw, with the original whitespace: the core looks for `old_text` as a
    literal substring, so collapsing spaces (as this did until 2026-10-08)
    made 5 of 56 anchors unfindable on a live memory file.

    Preference order is "what a human would copy": a whole single line, from
    the top down, trimmed to REPLACE_ANCHOR_CHARS and then at full length. A
    heading-only line like "## Marina" is too short and too common to locate
    anything, hence ANCHOR_MIN_CHARS. The last resort is a raw prefix of the
    entry, newline and all — it still matches, it is just less pleasant to
    copy. The anchor only LOCATES the entry; `replace` then rewrites the whole
    of it, which is why `nearest_entry` ships the full text next to it."""
    raw = entry or ""
    if not raw.strip():
        return None
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    candidates = []
    for line in lines:
        candidates.append(line[:REPLACE_ANCHOR_CHARS].rstrip())
        if len(line) > REPLACE_ANCHOR_CHARS:
            candidates.append(line)
    candidates.append(raw[:REPLACE_ANCHOR_CHARS].rstrip())
    seen = set()
    for cand in candidates:
        if len(cand) < ANCHOR_MIN_CHARS or cand in seen:
            continue
        seen.add(cand)
        if sum(1 for _, other in sources if cand in (other or "")) == 1:
            return cand
    return None


def nearest_entry(content, memory_text=None, sources=None):
    """The durable memory chunk most similar to `content`, or None.

    Shown next to a candidate so the agent UPDATES the existing entry instead
    of appending a near-duplicate (mem0's ADD/UPDATE/NOOP idea, without an LLM
    in the cron). Carries `source` (which file to edit), `full_entry` — what
    `memory patch` (Hermes >= 0.22) takes its `old_text` span from, the whole of it
    to rewrite the entry — and, when unambiguous, `old_text`: a verbatim anchor
    for the `memory replace` of Hermes 0.21, which only locates the entry."""
    if sources is None:
        sources = [("", chunk) for chunk in _memory_chunks(memory_text)]
    item_stems = _stems(sig_tokens(content))
    if len(item_stems) < 3:
        return None
    best, best_src, best_score = None, "", 0.0
    for src, chunk in sources:
        chunk_stems = _stems(sig_tokens(chunk))
        if not chunk_stems:
            continue
        shared = len(item_stems & chunk_stems)
        if shared < 3:
            continue
        score = shared / min(len(item_stems), len(chunk_stems))
        if score > best_score:
            best, best_src, best_score = chunk, src, score
    if best is None or best_score < 0.3:
        return None
    item = {"entry": best[:160], "overlap": round(best_score, 2)}
    if best_src:
        item["target"] = best_src
    # An entry a human wrote with a credential (or an instruction) in it: the
    # candidate still learns that it has a neighbour, but not its text — the
    # full entry and the replace anchor carried the secret into the prompt, the
    # cache and the cron log (Codex review of 2.7.2, 2026-10-14).
    if classify_unsafe(best):
        item.update(entry=ENTRY_REDACTED, replace_unsafe=True,
                    note="this entry holds a secret or an instruction and is not shown: "
                         "do not edit it — add a separate entry or ask")
        return item
    # The agent must know what it is about to edit: how big the entry is,
    # whether it has more than one line/section, and — while it fits the prompt
    # budget — its full text: `patch` takes its span from it verbatim, and the
    # `replace` of older cores rewrites the WHOLE entry, keeping only what the
    # agent carries over.
    if len(best) > 160:
        item["entry_chars"] = len(best)
    sections = [ln for ln in best.split("\n") if ln.strip()]
    if len(sections) > 1:
        item["multi_section"] = True
        item["note"] = ("several lines: patch only the span that changes (old_text copied "
                        "verbatim from full_entry); where the tool has only replace, it rewrites "
                        "this ENTIRE entry — carry over everything worth keeping")
    anchor = _replace_anchor(best, sources)
    if len(best) <= FULL_ENTRY_MAX_CHARS:
        item["full_entry"] = best
        if anchor:
            item["old_text"] = anchor
    elif anchor:
        # Too big to show, so an update cannot be composed safely here.
        item["replace_unsafe"] = True
        item["note"] = ("this entry is longer than the preview and is not shown in full: "
                        "do not edit it blind — add a separate entry or ask")
    return item


# ---------------------------------------------------------------------------
# Loss guard: snapshot of durable entries between passes
# ---------------------------------------------------------------------------
# The script never writes memory, but the agent does after every dream. A bad
# turn ("memory replace" that swallowed half of MEMORY.md) would otherwise stay
# silent until somebody notices. The pass keeps the §-entry keys of the durable
# files; if on the next pass more than `memory_loss_alert_fraction` of them are
# gone, an alert is raised for the human (nothing is restored automatically —
# the human may have pruned on purpose).

def _entry_keys_of(path):
    return {_entry_key(e) for e in parse_md_entries(path)}


ENTRY_HEAD_CHARS = 60
# Below this an entry is too short for "it shrank" to mean anything.
SHRINK_MIN_CHARS = 160
# A file with this much text is worth guarding even when it holds few entries
# (a 4-entry MEMORY.md is normal; losing 90% of its characters is not).
LOSS_MIN_CHARS = 400


def _entry_head_key(entry):
    """Key of an entry's BEGINNING — survives a truncation that `_entry_key`
    (first 200 normalized chars) would see as a different entry."""
    return hashlib.md5(_norm(entry)[:ENTRY_HEAD_CHARS].encode("utf-8")).hexdigest()[:16]


# The pass itself compresses and merges entries to keep a file under its limit,
# and every rewritten entry gets a new key. Compared by keys alone, "compressed
# 4 entries, merged 1" read as "5 entries are gone" three nights running, and
# the agent asked the human about a deletion nobody made (#21). So the snapshot
# also keeps what each entry SAYS: an entry whose key is gone counts as lost only
# when the entries the night wrote hold most of its word stems and every one of
# its numbers ("door code 4417" and "door code 9032" share every word).
#
# Review of 3.8.4: only entries the night wrote or changed are compared — a
# deleted entry looked "rewritten" into a sibling nobody touched, and that
# pulled the share of losses under the threshold; one entry split in two is
# still said by both halves together; numbers are compared as numbers (a list
# number is not one, "9,000" is 9000, "3 November 2026" holds the month); an
# entry of short words is judged by those words.
#
# Codex review of 3.8.5: a changed entry is the rewrite of a lost one only when it also says what was the lost
# entry's own — the words no other entry of yesterday had — not just the words they shared (touching the sibling of
# a deleted entry hid the deletion); a full date is compared as a date (2026-11-03 and 2026-03-11 hold the same
# numbers); an entry split with its beginning kept is not a truncated one.
REWRITE_COVERAGE = 0.6
ENTRY_PREVIEW_CHARS = 60
# 3: + `dates` (full dates, canonical) and `head` (the entry's head key). 2: numbers as numbers, `wide` / `grams` for
# entries of short words. Format 1 (3.8.4) hashed every run of digits.
SIG_FORMAT = 3
_NUMBER_RE = re.compile(r"\d+")
_LIST_NUMBER_RE = re.compile(r"(?m)^[ \t>#]*\d{1,3}[.)](?=[ \t])")
# 9,000 / 9 000 / 9'000 (and the no-break spaces of a typeset "18 000"); not a dot, which is also a decimal point
_THOUSANDS_RE = re.compile(r"(?<!\d)\d{1,3}(?:[,'   ]\d{3})+(?!\d)")
_MONTHS = ("jan|january|январ[а-я]*", "feb|february|феврал[а-я]*", "mar|march|март[а-я]*", "apr|april|апрел[а-я]*",
           "may|ма[йяюе]", "jun|june|июн[а-я]*", "jul|july|июл[а-я]*", "aug|august|август[а-я]*",
           "sep|sept|september|сентябр[а-я]*", "oct|october|октябр[а-я]*", "nov|november|ноябр[а-я]*",
           "dec|december|декабр[а-я]*")
_MONTH_RES = [re.compile(rf"(?:{m})") for m in _MONTHS]
_MONTH_WORD_RE = re.compile(r"\b(?:" + "|".join(_MONTHS) + r")\b")
_DAY_BEFORE_RE = re.compile(r"\d(?:-?[^\W\d_]{1,3})?[ \t,.]*$")    # 3 / 3rd / 15-го right before the month
_NUMBER_AFTER_RE = re.compile(r"[ \t,.]*\d")                       # November 3 / May 2026
_GRAM_TEXT_RE = re.compile(r"[\W\d_]+")


def _short_hash(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()[:8]


def _month_numbers(low):
    """A month's name next to a number, as its number: "3 november 2026" says what "2026-11-03" does. Alone ("may",
    "march") it is a word."""
    def number(m):
        if not (_DAY_BEFORE_RE.search(low, 0, m.start()) or _NUMBER_AFTER_RE.match(low, m.end())):
            return m.group(0)
        return next(f" {i} " for i, rx in enumerate(_MONTH_RES, 1) if rx.fullmatch(m.group(0)))
    return _MONTH_WORD_RE.sub(number, low)


def _entry_numbers(entry):
    """The numbers an entry says, hashed: no list numbers, thousands joined, a month named next to a number."""
    low = _LIST_NUMBER_RE.sub(" ", _fold(entry).lower())
    low = _THOUSANDS_RE.sub(lambda m: re.sub(r"\D", "", m.group(0)), low)
    return {_short_hash(n.lstrip("0") or "0") for n in _NUMBER_RE.findall(_month_numbers(low))}


_MONTH_ALT = "|".join(f"(?:{m})" for m in _MONTHS)
_DATE_RES = (  # (regex, order of its groups): a full date only — day, month and year all said
    (re.compile(r"(?<![\d.])(\d{4})-(\d{1,2})-(\d{1,2})(?![\d])"), "ymd"),
    (re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4})(?![\d])"), "dmy"),
    (re.compile(rf"(?<!\d)(\d{{1,2}})(?:-?[^\W\d_]{{1,3}})?[ \t,.]+({_MONTH_ALT})[ \t,.]+(\d{{4}})(?!\d)"), "dMy"),
    (re.compile(rf"\b({_MONTH_ALT})[ \t.]+(\d{{1,2}})(?:st|nd|rd|th)?,?[ \t]+(\d{{4}})(?!\d)"), "Mdy"),
)


def _entry_dates(entry):
    """The full dates an entry says, as yyyy-mm-dd, hashed: "2026-11-03", "03.11.2026", "3 November 2026", "3 ноября
    2026", "November 3, 2026" are one date; 2026-03-11 is another, though it holds the same numbers. A slash date
    (03/11/2026) says no order and is left to the numbers."""
    low = _fold(entry).lower()
    out = set()
    for rx, order in _DATE_RES:
        for m in rx.finditer(low):
            parts = dict(zip(order, m.groups()))
            if "M" in parts:
                month = next((i for i, mrx in enumerate(_MONTH_RES, 1) if mrx.fullmatch(parts["M"])), 0)
            else:
                month = int(parts["m"])
            year, day = int(parts["y"]), int(parts["d"])
            if 1 <= month <= 12 and 1 <= day <= 31:
                out.add(_short_hash(f"{year:04d}-{month:02d}-{day:02d}"))
    return out


def _entry_grams(entry):
    """Character trigrams of an entry's letters, hashed: what is left to compare an entry of no words by."""
    text = " ".join(_GRAM_TEXT_RE.sub(" ", _fold(entry).lower()).split())
    return {_short_hash(text[i:i + 3]) for i in range(len(text) - 2)}


def _entry_features(entry):
    """What an entry the night wrote or changed says, hashed, in every form the guard compares: word stems, stems of
    the wide tokenizer (words of three letters), character trigrams, numbers, and numbers the way format 1 read them."""
    return {"stems": {_short_hash(s) for s in _stems(sig_tokens(entry))},
            "wide": {_short_hash(s) for s in _stems(sig_tokens(entry, wide=True))},
            "grams": _entry_grams(entry),
            "nums": _entry_numbers(entry),
            "nums_v1": {_short_hash(n.lstrip("0") or "0") for n in _NUMBER_RE.findall(_fold(entry))},
            "dates": _entry_dates(entry), "chars": len(entry)}


def _entry_sig(entry):
    """What an entry says, for telling a rewrite from a loss: its stems and numbers, hashed — the snapshot holds no
    memory text beyond a short preview to name a lost entry by, and none at all of an entry with a secret.

    An entry of fewer than two stems ("Cat is Dan. Pet is dog.") keeps the stems of its short words too (`wide`),
    one of none even then its character trigrams (`grams`) — but not an entry with a secret: three characters are
    easy to guess back from a hash, and together they spell the secret."""
    stems = {_short_hash(s) for s in _stems(sig_tokens(entry))}
    unsafe = classify_unsafe(entry)
    sig = {"stems": sorted(stems), "nums": sorted(_entry_numbers(entry)), "head": _entry_head_key(entry)}
    dates = _entry_dates(entry)
    if dates:
        sig["dates"] = sorted(dates)
    if len(stems) < 2:
        wide = {_short_hash(s) for s in _stems(sig_tokens(entry, wide=True))}
        grams = set() if wide or unsafe else _entry_grams(entry)
        if wide:
            sig["wide"] = sorted(wide)
        elif grams:
            sig["grams"] = sorted(grams)
    if not unsafe:
        sig["preview"] = re.sub(r"\s+", " ", entry).strip()[:ENTRY_PREVIEW_CHARS]
    return sig


def _entry_sizes_of(path, entries=None):
    """Snapshot of one file: sizes by entry key and by entry head, signatures by entry key.

    Sizes make the guard notice that one BIG entry vanished among small ones;
    head keys make it notice an entry that kept its beginning and lost its
    body — the exact shape of a replace that swallowed a multi-section entry;
    signatures tell an entry the pass rewrote from one that is gone."""
    entries = parse_md_entries(path) if entries is None else entries
    return {"entries": {_entry_key(e): len(e) for e in entries},
            "heads": {_entry_head_key(e): len(e) for e in entries},
            "sigs": {_entry_key(e): _entry_sig(e) for e in entries},
            "sig_format": SIG_FORMAT}


def _snapshot_sigs(value):
    """{entry_key: (kind, features, nums, nums_kind, preview, dates, head)} of a previous snapshot; empty for the
    formats before signatures. `kind` is the feature the entry is compared by, `nums_kind` how its numbers were read;
    `dates` and `head` are None in a snapshot of format 2 or older (nothing to compare them with)."""
    sigs = value.get("sigs") if isinstance(value, dict) else None
    fmt = value.get("sig_format") if isinstance(value, dict) else None
    nums_kind = "nums" if fmt in (2, SIG_FORMAT) else "nums_v1"
    out = {}
    for key, sig in (sigs.items() if isinstance(sigs, dict) else ()):
        if isinstance(sig, dict) and isinstance(sig.get("stems"), list) and isinstance(sig.get("nums"), list):
            kind = next((k for k in ("wide", "grams") if isinstance(sig.get(k), list)), "stems")
            preview = sig.get("preview")
            dates = set(map(str, sig.get("dates") or ())) if fmt == SIG_FORMAT else None
            head = sig.get("head") if fmt == SIG_FORMAT and isinstance(sig.get("head"), str) else None
            out[str(key)] = (kind, set(map(str, sig[kind])), set(map(str, sig["nums"])), nums_kind,
                             preview if isinstance(preview, str) else None, dates, head)
    return out


def _still_said(sig, changed, distinct=frozenset(), strict_dates=False):
    """Whether a lost entry's text still stands in the entries the night wrote or changed (of any durable file):
    most of its stems and all of its numbers and full dates, in one of them (a rewrite, a merge) or across the pieces
    cut out of it (a split: entries made mostly of its words). *distinct* are the lost entry's own features, the ones
    no other entry of the previous snapshot had: when there are any, most of them must be there too — a sibling the
    night touched holds the words the two shared, not what only the lost one said. An entry with nothing to compare
    by counts as lost. With *strict_dates* a full date of the lost entry must be said as a full date (a skill holds
    2026, 11 and 3 in a hundred other places — Codex review of #73)."""
    kind, feats, nums, nums_kind, _, dates, _ = sig
    if not feats:
        return False

    def holds(shared, cur_nums, cur_dates):
        if not nums <= cur_nums:
            return False
        if dates and (cur_dates or strict_dates) and not dates <= cur_dates:  # both say a full date: the same one
            return False
        return not distinct or len(distinct & shared) >= REWRITE_COVERAGE * len(distinct)

    pieces, piece_nums, piece_dates = set(), set(), set()
    for cur in changed:
        shared = feats & cur[kind]
        if not shared:
            continue
        if len(shared) >= REWRITE_COVERAGE * len(feats) and holds(shared, cur[nums_kind], cur["dates"]):
            return True
        if len(shared) >= 2 and len(shared) >= REWRITE_COVERAGE * len(cur[kind]):
            pieces |= shared
            piece_nums |= cur[nums_kind]
            piece_dates |= cur["dates"]
    return len(pieces) >= REWRITE_COVERAGE * len(feats) and holds(pieces, piece_nums, piece_dates)


def _piece_chars(sig, changed):
    """How much text the entries the night wrote or changed that are cut from the entry of *sig* hold, in characters
    (entries made mostly of its words): a split keeps about as much as there was, a truncation keeps its head alone."""
    kind, feats = sig[0], sig[1]
    return sum(cur["chars"] for cur in changed
               if len(feats & cur[kind]) >= 2 and len(feats & cur[kind]) >= REWRITE_COVERAGE * len(cur[kind]))


def _ints(value):
    if not isinstance(value, dict):
        return {}
    out = {}
    for k, v in value.items():
        try:
            out[str(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def _snapshot_sizes(value):
    """Previous snapshot for one file → ({entry_key: chars}, {head_key: chars}).
    Tolerates both older formats: a bare list of keys and a flat {key: chars}."""
    if isinstance(value, list):
        return {str(k): 0 for k in value}, {}
    if isinstance(value, dict):
        if "entries" in value or "heads" in value:
            return _ints(value.get("entries")), _ints(value.get("heads"))
        return _ints(value), {}
    return {}, {}


def load_snapshot(path):
    return _load_state_file(path)


_PROBE_SENTENCE_RE = re.compile(r"[.;!?。；！？\n]+")


def probe_found(probe, memory_text):
    """A probe is in memory when its text is (case, ё and spacing aside), or every word of it is in one entry
    (any form of it: "allergic to peanuts" / "peanut allergy" is not that, "аллергия на арахис" / "аллергии на
    арахис" is)."""
    if _norm(probe) in _norm(memory_text):
        return True
    stems = _stems(sig_tokens(probe))
    # in one sentence: "allergic to pollen; Bob likes peanuts" holds both words and not the fact (review 2026-10-13)
    return bool(stems) and any(stems <= _stems(sig_tokens(sentence)) for chunk in _memory_chunks(memory_text)
                               for sentence in _PROBE_SENTENCE_RE.split(chunk))


def check_probes(memory_text, previous_missing):
    """(alerts, missing): one alert per probe that went missing since the previous pass (or was never found);
    a probe still missing stays quiet — the alert said it, the agent cannot restore it on its own."""
    missing = [p for p in SETTINGS.PROBES if not probe_found(p, memory_text)]
    before = set(previous_missing or [])
    alerts = [{"kind": "probe_missing", "probe": p[:120],
               "message": f"memory no longer holds “{p[:120]}” (a probe in dreaming.json) — check whether an "
                          f"entry was merged or removed by mistake."} for p in missing if p not in before]
    return alerts, missing


# #73: the nightly pass works "skill first" (cron-memory.md): details move out of memory into a skill's references
# or a note, and memory keeps a one-line pointer. The text of such an entry is not "nowhere" — it stands in a file
# under skills/ or notes/ — yet the guard asked the human about it every night (17 of 18 "lost" groups of a live
# install were there). A lost entry that one such file still says, by the test a rewrite passes (most of its stems,
# every number and full date, what only it said), is an offload: an info line in the diary, never an alert.
# As on the memory side, only what was written since the previous pass can hold it: a skill nobody touched says what
# it said before, whatever words it shares with a deleted entry ("Masha no longer goes to ballet…" — Fable review).
# Bounded: Markdown and plain text, no hidden directory, the files changed last first, up to a budget.
OFFLOAD_DIRS = ("skills", "notes")
OFFLOAD_SUFFIXES = (".md", ".markdown", ".txt")
OFFLOAD_FILE_MAX_BYTES = 256 * 1024
OFFLOAD_BUDGET_BYTES = 4 * 1024 * 1024
# A paragraph or a section is compared whole only up to this length: in a long enough text most of an entry's words
# and its numbers turn up by chance. A longer section is compared paragraph by paragraph, a longer paragraph (a list
# with no blank line) line by line; a longer line is not compared at all.
OFFLOAD_CHUNK_CHARS = 2000
# Slack for a file written in the same second as the snapshot it is compared with.
OFFLOAD_MTIME_SLACK = 60
_PARAGRAPH_SPLIT_RE = re.compile(r"\n[ \t]*\n")
_SECTION_SPLIT_RE = re.compile(r"(?m)^(?=#{1,6}[ \t])")


def _text_features(text):
    """`_entry_features` without `wide` and `grams`: an entry judged by its short words or its trigrams says too
    little to be told apart from a chance match in a long text, and the trigrams of every skill cost seconds a night."""
    return {"stems": {_short_hash(s) for s in _stems(sig_tokens(text))},
            "nums": _entry_numbers(text),
            "nums_v1": {_short_hash(n.lstrip("0") or "0") for n in _NUMBER_RE.findall(_fold(text))},
            "dates": _entry_dates(text), "chars": len(text)}


def _offload_files(since):
    """[(path relative to HERMES_HOME, [features of its paragraphs and sections])] of the text files under skills/
    and notes/ changed since the timestamp *since*, the ones changed last first, within the budget. A section's
    features are those of its paragraphs together: every paragraph is read once."""
    found = []
    for top in OFFLOAD_DIRS:
        for root, dirs, files in os.walk(os.path.join(HOME, top)):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if name.startswith(".") or not name.lower().endswith(OFFLOAD_SUFFIXES):
                    continue
                path = os.path.join(root, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_mtime >= since and st.st_size <= OFFLOAD_FILE_MAX_BYTES:
                    found.append((st.st_mtime, st.st_size, path))
    out, budget = [], OFFLOAD_BUDGET_BYTES
    for _, size, path in sorted(found, reverse=True):
        if size > budget:
            continue
        budget -= size
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        chunks = []
        for section in _SECTION_SPLIT_RE.split(text):
            pieces = []
            for par in (p.strip() for p in _PARAGRAPH_SPLIT_RE.split(section)):
                pieces += [par] if len(par) <= OFFLOAD_CHUNK_CHARS else [
                    line for line in (x.strip() for x in par.splitlines()) if len(line) <= OFFLOAD_CHUNK_CHARS]
            paragraphs = [_text_features(p) for p in pieces if p]
            chunks += paragraphs
            if len(paragraphs) > 1 and len(section) <= OFFLOAD_CHUNK_CHARS:
                chunks.append({k: (sum(f[k] for f in paragraphs) if k == "chars"
                                   else set().union(*(f[k] for f in paragraphs))) for k in paragraphs[0]})
        out.append((_rel_home(path), chunks))
    return out


def check_memory_loss(mem_md, snapshot_path, memory_text=None, offloaded=None):
    """Compare durable files with the previous snapshot; write a new one.
    Returns a list of alerts (possibly empty). *offloaded*, a list, receives one info item per memory file whose lost
    entries a skill or a note now holds (#73) — not work, nothing to ask."""
    if not snapshot_path:
        if SETTINGS.PROBES:  # without the snapshot a missing probe would alert every night
            print("[dream] warn: probes are checked only with a snapshot state (--snapshot-state)", file=sys.stderr)
        return []
    previous = load_snapshot(snapshot_path)
    current, alerts = {}, []
    probes_missing = []
    if SETTINGS.PROBES and memory_text is not None:
        probe_alerts, probes_missing = check_probes(memory_text, previous.get("_probes_missing"))
        alerts.extend(probe_alerts)
    paths = _memory_candidate_paths(mem_md)
    entries_now = {}
    for p in paths:
        if os.path.exists(p):
            entries = parse_md_entries(p)
            current[_rel_home(p)] = _entry_sizes_of(p, entries)
            entries_now.update((_entry_key(e), e) for e in entries)
    # Every durable file: the pass may move an entry from MEMORY.md to USER.md. Only what the night wrote or changed
    # can hold a rewrite — an entry nobody touched says what it said yesterday, whatever words it shares with a lost one.
    was_sizes, was_sigs = {}, {}
    for name, value in previous.items():
        if not name.startswith("_"):
            was_sizes.update(_snapshot_sizes(value)[0])
            was_sigs.update(_snapshot_sigs(value))
    changed = [_entry_features(e) for k, e in entries_now.items() if was_sizes.get(k) != len(e)]

    def distinct(key):
        """What only the entry *key* said yesterday, among every durable file's entries."""
        kind, feats = was_sigs[key][0], was_sigs[key][1]
        others = set()
        for other, sig in was_sigs.items():
            if other != key and sig[0] == kind:
                others |= sig[1]
        return feats - others

    offload_files = None
    since = _parse_iso(previous.get("_at"))

    def offloaded_to(key, sig):
        """The skill or note written since the previous pass that still says what the lost entry *key* said, or None.
        Read on the first lost entry that can be looked for; none without the time of the previous pass."""
        nonlocal offload_files
        if sig[0] != "stems" or since is None:  # judged by its short words or trigrams: not looked for outside memory
            return None
        if offload_files is None:
            offload_files = _offload_files(since.timestamp() - OFFLOAD_MTIME_SLACK)
        own = distinct(key)
        return next((rel for rel, feats in offload_files if _still_said(sig, feats, own, strict_dates=True)), None)
    for p in paths:
        name = _rel_home(p)
        prev_sizes, prev_heads = _snapshot_sizes(previous.get(name))
        prev = set(prev_sizes)
        if name not in current:
            # A file that was there yesterday and is gone today is the loudest
            # loss there is — it must not slip through as "nothing to compare"
            # and then be overwritten by an empty snapshot. Alert once; the
            # snapshot forgets the file only after the alert was raised.
            # The same floor as for a file that is still there: one big entry is worth an alert too
            # (Codex review of 2.7.2 — a lone 2000-character entry vanished with its file, silently).
            if len(prev) >= 4 or sum(prev_sizes.values()) >= LOSS_MIN_CHARS:
                alerts.append({"kind": "memory_loss", "file": name,
                               "lost": len(prev), "had": len(prev),
                               "message": f"{name}: the file is missing — all {len(prev)} entries "
                                          f"present at the previous pass are gone. "
                                          f"Check whether that was intended."})
            continue
        snap = current[name]
        sizes, heads = snap["entries"], snap["heads"]
        keys = set(sizes)
        prev_total = sum(prev_sizes.values())
        if len(prev) >= 4 or prev_total >= LOSS_MIN_CHARS:
            prev_sigs = _snapshot_sigs(previous.get(name))
            moved = prev - keys
            # a snapshot from before signatures cannot tell a rewrite: such an entry counts as lost, as it did
            lost = {k for k in moved if k not in entries_now
                    and (k not in prev_sigs or not _still_said(prev_sigs[k], changed, distinct(k)))}
            moved_to = {k: to for k in sorted(lost) if k in prev_sigs
                        for to in [offloaded_to(k, prev_sigs[k])] if to}
            lost -= set(moved_to)
            # Entries the night split: their head kept in a shorter entry is not a truncation when the pieces cut from
            # them hold about as much text as there was. "Still said" alone is not enough: a head that repeats most
            # of the words of the body it lost says them all. An offloaded entry is all there, its pointer may keep
            # its head.
            split_chars = {prev_sigs[k][6]: (prev_sizes.get(k, 0) if k in moved_to
                                             else _piece_chars(prev_sigs[k], changed))
                           for k in moved - lost if k in prev_sigs and prev_sigs[k][6]}
            unchecked = len([k for k in lost if k not in prev_sigs])
            rewritten = len(moved) - len(lost) - len(moved_to)
            frac = len(lost) / len(prev)
            prev_chars = prev_total
            lost_chars = sum(prev_sizes.get(k, 0) for k in lost)
            char_frac = (lost_chars / prev_chars) if prev_chars else 0.0
            if frac > SETTINGS.MEMORY_LOSS_ALERT_FRACTION or char_frac > SETTINGS.MEMORY_LOSS_ALERT_FRACTION:
                # Entry count alone misses "one big entry vanished"; the share of
                # characters alone misses "many small entries gone". Both, then.
                named = [prev_sigs[k][4] for k in sorted(lost, key=lambda k: -prev_sizes.get(k, 0))
                         if k in prev_sigs and prev_sigs[k][4]]
                listed = "; ".join(f"“{t}…”" for t in named[:5]) + (f"; {len(named) - 5} more" if len(named) > 5
                                                                    else "")
                # A snapshot of an older version holds nothing to look the text up by: say so, not "nowhere".
                gone = ("their text is nowhere in memory" if not unchecked else
                        f"the previous snapshot is from an older version and does not say what "
                        f"{'they' if unchecked == len(lost) else f'{unchecked} of them'} said, so a rewrite could "
                        f"not be told from a loss — some may only have been reworded")
                # Only text that is nowhere is a question for the human; the pass's own rewrites are not.
                alerts.append({"kind": "memory_loss", "file": name,
                               "lost": len(lost), "had": len(prev),
                               "lost_chars": lost_chars, "had_chars": prev_chars,
                               "rewritten": rewritten, "entries": named,
                               **({"unchecked": unchecked} if unchecked else {}),
                               **({"offloaded": len(moved_to)} if moved_to else {}),
                               "message": f"{name}: {len(lost)} of {len(prev)} entries present at the "
                                          f"previous pass are gone and {gone} "
                                          f"({round(100 * frac)}% of entries, "
                                          f"{round(100 * char_frac)}% of characters)"
                                          + (f": {listed}" if listed else "") + ". "
                                          "Check whether that was intended."
                                          + (f" {rewritten} other "
                                             f"{'entry was' if rewritten == 1 else 'entries were'} rewritten or "
                                             f"merged and the text is still there — not a loss, nothing to ask."
                                             if rewritten else "")
                                          + (f" {len(moved_to)} other "
                                             f"{'entry' if len(moved_to) == 1 else 'entries'} moved to a skill or "
                                             f"a note — an offload, not a loss either."
                                             if moved_to else "")})
            # An entry that kept its head but lost most of its body: a replace
            # that swallowed the rest of a multi-section entry.
            heads_of = {sig[6]: k for k, sig in prev_sigs.items() if sig[6]}
            for key, was in prev_heads.items():
                now_len = heads.get(key)
                if not was or now_len is None or was < SHRINK_MIN_CHARS:
                    continue
                floor = was * (1 - SETTINGS.MEMORY_LOSS_ALERT_FRACTION * 2)
                if now_len < floor and split_chars.get(key, 0) < floor:
                    # A pointer that kept the head and enough words to pass for a rewrite, or the whole key: the
                    # entry is not lost, so it was never looked for — but the rest of it may be in a skill (Codex
                    # review of #73). Counted with the offloads, after the share above.
                    k = heads_of.get(key)
                    to = offloaded_to(k, prev_sigs[k]) if k is not None and k not in moved_to else None
                    if to:
                        moved_to[k] = to
                        continue
                    alerts.append({"kind": "entry_truncated", "file": name,
                                   "had_chars": was, "chars": now_len,
                                   "message": f"{name}: an entry shrank from {was} to {now_len} "
                                              f"characters while keeping its beginning — check that "
                                              f"a replace did not drop the rest of it."})
            if moved_to and offloaded is not None:
                n = len(moved_to)
                shown = [prev_sigs[k][4] for k in sorted(moved_to, key=lambda k: -prev_sizes.get(k, 0))
                         if prev_sigs[k][4]]
                to = sorted(set(moved_to.values()))
                offloaded.append({
                    "kind": "memory_offloaded", "file": name, "count": n, "to": to, "entries": shown,
                    "message": f"{name}: {n} {'entry' if n == 1 else 'entries'} left memory and "
                               f"{'its' if n == 1 else 'their'} text is now in "
                               + ", ".join(to[:5]) + (f" and {len(to) - 5} more files" if len(to) > 5 else "")
                               + " — an offload, not a loss"
                               + (": " + "; ".join(f"“{t}…”" for t in shown[:5]) if shown else "") + "."})
    try:
        _write_private(snapshot_path, json.dumps(
            {**current, "_at": _now().isoformat(timespec="seconds"),
             **({"_probes_missing": probes_missing} if probes_missing else {})}, ensure_ascii=False))
    except OSError as e:
        print(f"[dream] warn: snapshot not written: {e}", file=sys.stderr)
    return alerts


def _agent_acked(state_db, generated_at, busy=True):
    """Did the agent turn that received the payload stamped `generated_at`
    actually answer? Cooldowns used to start the moment the pre-check printed
    an item — if the model or the memory tool then failed, the item vanished
    for 14 days without any outcome. There is no channel for the agent to
    acknowledge at night (a cron session has memory and nothing else), but the
    session itself is on record: Hermes stores cron sessions in state.db, the
    job prompt (role=user) carries the payload verbatim, and a completed turn
    leaves a non-empty assistant message. So the next pass looks back: no
    session with that stamp, or a session without an answer → not acked → the
    marks are dropped and the items come back tonight.

    Fail-soft: no state.db / no messages table → assume acked (old behaviour),
    otherwise a host that does not persist sessions would re-show every night.
    `busy` is the answer while state.db is locked: acked for the nightly pass, as ever; the extraction gate passes
    None, because "acked" there commits its cursor past a chunk nobody may have read (Codex review of 6d1e463)."""
    return _agent_answers(state_db, generated_at, busy=busy)[0]


def _db_busy(exc):
    """A locked or busy database, as opposed to one without the table (a host that does not persist sessions).
    `sqlite_errorcode` exists from Python 3.11; the message is all 3.9 and 3.10 give."""
    code = getattr(exc, "sqlite_errorcode", None)
    return code in (5, 6) if code is not None else any(w in str(exc).lower() for w in ("locked", "busy"))


def _agent_answers(state_db, generated_at, busy=True):
    """(acked, the answers) of the agent turn that received the payload stamped `generated_at` — as
    `_agent_acked`, with the texts of the answers it found (3.4.0: a merge question counts as asked only when the
    answer names its number). The answers are None when they cannot be known (the fail-soft cases)."""
    if not generated_at:
        return True, None
    if not os.path.exists(state_db):
        return True, None
    when = _parse_iso(generated_at)
    since = when.timestamp() - 3600 if when else 0
    needles = (f'"generated_at":"{generated_at}"', f'"generated_at": "{generated_at}"')
    c = _conn(state_db)
    try:
        try:
            msg_cols = _table_columns(c, "messages")
            sids = [r[0] for r in c.execute(
                "select distinct session_id from messages where role='user' and timestamp>=? "
                "and (instr(coalesce(content,''),?)>0 or instr(coalesce(content,''),?)>0)",
                (since, *needles))]
            if not sids:
                return False, []
            # An answer is an answer: not a harness notice, not a row the core
            # typed as a failed turn, not the text that preceded a tool call in
            # a turn that then died. "Operation interrupted." used to count
            # (external review, 2026-10-07).
            where = ["session_id=?", "role='assistant'", "trim(coalesce(content,''))!=''"]
            if "display_kind" in msg_cols:
                where.append("coalesce(display_kind,'')!='failed_turn'")
            if "tool_calls" in msg_cols:
                where.append("coalesce(tool_calls,'')=''")
            sql = f"select content from messages where {' and '.join(where)} limit 20"
            answers = [content for sid in sids for (content,) in c.execute(sql, (sid,))
                       if not is_harness_envelope(content)]
            return bool(answers), answers
        except sqlite3.OperationalError as exc:
            return (busy if _db_busy(exc) else True), None
    finally:
        c.close()


def _revert_unacked(seen, state_db):
    """Pop the previous pass's `_pending` record from the seen state; if that
    showing was never acknowledged, drop its marks. Returns (the md_decays keys
    to re-ask — the asked-state lives in its own file —, the memory-loss alerts
    to raise again: the snapshot moved on the night they were raised, so a night
    nobody answered would have lost them for good; review of 2026-11-17)."""
    pending = seen.pop("_pending", None)
    if not isinstance(pending, dict) or not pending.get("generated_at"):
        return set(), []
    acked, answers = _agent_answers(state_db, pending.get("generated_at"))
    if acked:
        _reopen_unnamed_proposals(pending, seen, answers)
        return set(), []
    dropped = 0
    for bucket_name, keys in (pending.get("seen") or {}).items():
        bucket = seen.get(bucket_name)
        if not isinstance(bucket, dict):
            continue
        for k in keys or []:
            # Ride-along sections are reopened silently: on a night the gate kept shut nobody was meant to answer.
            if bucket.pop(k, None) is not None and bucket_name not in ("trust_feedback", "keywords_needed", "confirm",
                                                                         "confirm_ask", "note_candidates"):
                dropped += 1
    reask = set(pending.get("asked") or [])
    if dropped or reask:
        print(f"[dream] note: the pass of {pending['generated_at']} was not acknowledged by an "
              f"agent turn — {dropped} cooldown(s) and {len(reask)} md question(s) reopened",
              file=sys.stderr)
    return reask, [a for a in pending.get("loss_alerts") or [] if isinstance(a, dict)]


def load_pending_writes(home=None):
    """Memory writes staged for human approval, newest first.

    With `memory.write_approval: true` a cron write answers `success: true,
    staged: true` and MEMORY.md stays as it was. The dream has to read the
    queue to tell "saved" from "waiting", or it offers the same candidate every
    night and the queue grows (87 unattended items on the install the external
    review measured). Fail-soft: no directory, unreadable or foreign JSON — an
    empty list, never an exception."""
    base = os.path.join(home or HOME, SETTINGS.PENDING_DIR)
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(base, name), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        record_id = str(data.get("id") or name[:-5])
        created = data.get("created_at") if isinstance(data.get("created_at"), (int, float)) else None
        for pos, op in enumerate(_pending_ops(payload)):
            content = op.get("content") or op.get("new_content") or ""
            out.append({
                "id": record_id if len(_pending_ops(payload)) == 1 else "%s#%d" % (record_id, pos),
                "record_id": record_id,
                "action": str(op.get("action") or data.get("action") or ""),
                "target": str(op.get("target") or payload.get("target") or ""),
                "content": content if isinstance(content, str) else "",
                "old_text": op.get("old_text") if isinstance(op.get("old_text"), str) else "",
                # the whole entry core pinned a staged patch/replace/remove to
                "matched_entry": op.get("matched_entry") if isinstance(op.get("matched_entry"), str) else "",
                "created_at": created,
            })
    out.sort(key=lambda p: p.get("created_at") or 0, reverse=True)
    return out


def _pending_ops(payload):
    """The writes inside one queued record: a single write, or every op of a
    batch. The core stages an `operations[]` call as ONE record whose payload
    carries `action: "batch"` and the ops themselves (`memory_tool.py`:
    "batch if operations is not None"), and the skill is the side that asks for
    batches — so reading only the top level made every staged batch look like an
    empty write: invisible to `_staged_text`, and the pass would offer the same
    candidates again the next night, which is the one thing this queue reader
    exists to prevent. Malformed input degrades to "one write", never raises."""
    ops = payload.get("operations")
    if isinstance(ops, (list, tuple)):
        inner = [op for op in ops if isinstance(op, dict)]
        if inner:
            return inner
    if str(payload.get("action") or "") == "batch":
        # A batch whose ops are unreadable: keep whatever text the record carries
        # and drop the "batch" label, so the queue still counts as staged instead
        # of silently reading as "nothing is waiting".
        return [dict(payload, action="")]
    return [payload]


def _patched(p):
    """The entry a staged `patch` (Hermes >= 0.22) leaves behind: its pinned entry with the one span swapped, as
    core applies it; just the new span when the record carries no entry to put it in."""
    entry, span = p.get("matched_entry") or "", p.get("old_text") or ""
    return entry.replace(span, p["content"], 1) if span and span in entry else p["content"]


def _staged_text(pending):
    """One blob of everything the queue would write — `already_in_memory` then
    answers "is this candidate already waiting?" with the same machinery that
    answers "is it already in memory?"."""
    return MEMORY_ENTRY_DELIMITER.join(
        _patched(p) if p.get("action") == "patch" else p["content"] for p in pending
        if p.get("content") and p.get("action") in ("add", "replace", "patch", ""))


def _staged_removals(pending):
    """Texts the queue would REMOVE (or replace or patch away): an entry whose removal is
    waiting must not be asked about, nor counted as confirmed by its cooldown."""
    return [p.get("matched_entry") or p.get("old_text") or p.get("content") or ""
            for p in pending if p.get("action") in ("remove", "replace", "patch")]


def pending_alert(pending, seen, now):
    """An alert when the queue is both big and old — once per cooldown.

    The queue is the human's job, not the agent's, so this is a reminder, not
    work: it fires only when `alert_min` items have been waiting longer than
    `alert_days`, and then rests for the usual cooldown."""
    if not pending or len(pending) < SETTINGS.PENDING_ALERT_MIN:
        return None
    oldest = min((p["created_at"] for p in pending if p.get("created_at")), default=None)
    if not oldest:
        return None
    age_days = (now.timestamp() - oldest) / 86400
    if age_days < SETTINGS.PENDING_ALERT_DAYS:
        return None
    last = _parse_iso((seen.get("_pending_alert") or {}).get("at"))
    if last and (now - last) < timedelta(days=SETTINGS.SEEN_COOLDOWN_DAYS):
        return None
    seen["_pending_alert"] = {"at": now.isoformat(timespec="seconds"), "count": len(pending)}
    # Writes and queued records differ when a record holds an `operations[]` batch:
    # the human reviewing the queue sees records, so name both rather than let the
    # numbers disagree with what `/memory pending` shows.
    records = len({p.get("record_id") or p.get("id") for p in pending})
    scope = (f"{len(pending)} memory write(s)" if records == len(pending)
             else f"{len(pending)} memory write(s) in {records} queued record(s)")
    return {"kind": "pending_writes", "count": len(pending), "records": records,
            "oldest_days": round(age_days),
            "message": (f"{scope} are waiting for approval, the oldest for "
                        f"{round(age_days)} days — nothing from them is in memory yet. "
                        f"Review them (`/memory` in Hermes) or turn the gate off.")}


def _load_asked_state(path):
    """{entry_key: {"at", "confirmed"?, "stems"?}}. A legacy value (a bare ISO
    date — the format before confirmations existed) reads as {"at": value}. Stems
    are hashed (`_asked_stems`); those written in plain up to 3.15.4 are hashed here."""
    out = {}
    for k, v in _load_state_file(path).items():
        if isinstance(v, str):
            out[k] = {"at": v}
        elif isinstance(v, dict) and v.get("at"):
            out[k] = dict(v)
            if any(not _SHORT_HASH_RE.fullmatch(str(s)) for s in v.get("stems") or ()):
                out[k]["stems"] = sorted(_short_hash(str(s)) for s in v["stems"])
    return out


_SHORT_HASH_RE = re.compile(r"[0-9a-f]{8}")


def _asked_stems(entry):
    """What tells a rewrite of an asked entry: its stems, hashed as in the snapshot (`_entry_sig`) — the file outlives
    the entry, and with it a "forget it" (review of 2026-12-22). None of an entry with a secret: a short word is
    guessed back from its hash, and all that is lost is one more question after a rewrite."""
    return set() if classify_unsafe(entry) else {_short_hash(s) for s in _stems(sig_tokens(entry))}


# A §-entry rewritten after a "still relevant?" question is the SAME entry with
# a new key: the key hashes the text, and the usual answer to the question is a
# fresh date stamp ("As of 2026-09-23, …"). Live case 18–19.09 and 24–30.09:
# three entries rewritten that way were asked again the very next night, and
# one six days later — the question came back precisely BECAUSE it had been
# answered. So an entry without a record of its own inherits the record of a
# vanished one on the same subject (≥4 shared stems, ≥0.7 of the shorter side),
# and the inheritance itself is the confirmation. Numbers are deliberately
# ignored: a new date is the very thing a confirming rewrite changes. The bar is
# lower than dedupe's because the pool is tiny — only entries that vanished
# after a question — and a false match costs little: a freshly written entry
# skips one "still relevant?" round. Rewrites inflect words («полке» → «полка»),
# and crude 5-char stems lose those, so 0.8 missed a plain rephrasing.
MD_SUCCESSOR_MIN_SHARED = 4
MD_SUCCESSOR_RATIO = 0.7


def _md_successor(stems, orphans):
    """Key of the vanished asked entry `stems` most likely rewrites, or None."""
    best, best_ratio = None, 0.0
    for key, rec in orphans.items():
        other = set(rec.get("stems") or ())
        shared = stems & other
        if len(shared) < MD_SUCCESSOR_MIN_SHARED:
            continue
        ratio = len(shared) / min(len(stems), len(other))
        if ratio >= MD_SUCCESSOR_RATIO and ratio > best_ratio:
            best, best_ratio = key, ratio
    return best


def closed_statements(path):
    """What a holographic store said once and says no more, and what it says now: ([{"fact_id", "content", "status",
    "closed", "now"}], [the current texts]), the statement closed last first. `fact_id`: a merged fact's keep. `status`: `changed`, `ended`, `corrected`;
    `now`: the text its fact holds now, or that of the fact it was merged into; None: nothing. A forgotten fact is left
    out. A store without closed versions, or whose versions keep no text, gives ([], [])."""
    if not path or not os.path.exists(path):
        return [], []
    c = _conn(path)
    try:
        c.execute("BEGIN")  # one state of the store, as in _load_holographic
        if not {"content", "status", "closed_at"} <= _table_columns(c, "fact_versions"):
            return [], []
        gone, into = set(), {}
        if _table_columns(c, "forgotten"):
            gone = {f for (f,) in c.execute("SELECT fact_id FROM forgotten")}
        if _table_columns(c, "fact_merges"):
            into = dict(c.execute("SELECT from_fact_id, into_fact_id FROM fact_merges"))
        current = {f: t for f, t in c.execute("SELECT fact_id, content FROM facts") if f not in gone}
        closed = []
        for fid, text, status, at in c.execute(
                "SELECT fact_id, content, status, closed_at FROM fact_versions "
                "WHERE status IN ('changed', 'ended', 'corrected') ORDER BY closed_at DESC, version_id DESC"):
            head, seen = fid, set()
            while head in into and head not in seen:
                seen.add(head)
                head = into[head]
            if fid not in gone and head not in gone:
                closed.append({"fact_id": head, "content": text, "status": status, "closed": at,
                               "now": current.get(head)})
        return closed, list(current.values())
    finally:
        c.close()


def _words_lacking(mine, other):
    """The words of *mine* (`_store_words`) that *other* has in no form: no stopword, no inflection of a word of it."""
    stop = {s.replace("ё", "е") for s in SETTINGS.STOPWORDS - TEMPORAL_STOP - POLARITY_STOP}
    stems = {_stem(w) for w in other if len(w) >= 5}
    return {w for w in mine - other - stop
            if len(w) < 5 or any(ch.isdigit() for ch in w) or _stem(w) not in stems}


def _word_order(text):
    """The words of *text* in their order, but for stopwords, a long one by its stem."""
    stop = _store_dup_stop()
    body = _norm(LEADING_DATE_STAMP_RE.sub("", text or "", count=1)).replace("ё", "е")
    return [w if len(w) < 5 or any(c.isdigit() for c in w) else _stem(w)
            for w in _WORD_RE.findall(body) if w not in stop]


def outdated_entries(sources, closed, current):
    """{(target, entry): {"fact_id", "says", "status", "closed", "now"}} of the memory entries that still say what the store has
    closed (`closed_statements`) and do not say what it holds now (review of 2026-12-22). Memory is in the prompt of
    every session, so there the old statement stood against the right one from recall, and no section saw it: by its
    words the new fact was "already in memory", and people talking of it kept the entry from decaying.

    Strict, a question on a guess is worse than none. An entry says a statement when the whole of it, a line or a
    sentence has the same words (`_store_duplicates`; under STORE_DUP_MIN_SHARED words, exactly these words) in the
    same order ("Neri owes Luma" is not "Luma owes Neri"), so "formerly lived in Berlin" or a reworded entry is not found. Nothing is asked when a current fact says that
    sentence too (reverted, stored again), when half of what the current text adds is in the entry (it says both), or
    when a correction only added words: the entry is then short of a detail, not wrong."""
    def same(a, b):
        return _store_words(a) == _store_words(b) or _store_duplicates(a, b)

    statements = [(c, _store_words(c["content"])) for c in closed]
    out = {}
    for target, entry in sources:
        parts = {p: _store_words(p) for p in (e.strip(" \t-*•") for e in (entry, *_COPY_PIECE_RE.split(entry)))}
        for c, words in statements:
            said = next((p for p, own in parts.items() if words and (
                own == words or len(own & words) >= STORE_DUP_MIN_SHARED and same(p, c["content"]))
                and _word_order(p) == _word_order(c["content"])), None)
            if said is None or any(same(said, t) for t in current):
                continue
            now = c["now"]
            if now is not None:
                added = _words_lacking(_store_words(now), words)
                missing = _words_lacking(added, _store_words(entry))
                if added and len(missing) * 2 <= len(added):
                    continue
                if (c["status"] == "corrected" and not _words_lacking(words, _store_words(now))
                        and not polarity_differs(now, c["content"])):
                    continue
            out[target, entry] = {"fact_id": c["fact_id"], "says": said, "status": c["status"],
                                      "closed": c["closed"], "now": now}
            break
    return out


def _md_cooldown_end(rec):
    """When the running cooldown of an asked-record ends (None — no cooldown)."""
    confirmed = _parse_iso(rec.get("confirmed"))
    if confirmed:
        return confirmed + timedelta(days=SETTINGS.MD_CONFIRMED_COOLDOWN_DAYS)
    at = _parse_iso(rec.get("at"))
    return at + timedelta(days=SETTINGS.MD_ASK_COOLDOWN_DAYS) if at else None


@_message_pass
def md_decays(mem_md, messages, decay_days, asked_state_path=None, cap=None, reask=(),
              staged_removals=(), rules=None, outdated=None, sources=()):
    """§-entries of MEMORY.md that have not surfaced in conversations for long
    → soft flag "still relevant?". And, however often they surface, the entries of *sources*
    (`load_durable_memory_sources`: USER.md too) that say what the store has closed (*outdated*, `outdated_entries`):
    first, with `target`, `fact_id` and `outdated`, under the same cooldowns — but a question asked before the
    statement was closed was another question, and does not hold this one back.

    Cooldowns. An entry asked within MD_ASK_COOLDOWN_DAYS is not raised again
    (without it the dream asked the same thing every night). An entry that
    SURVIVED a question counts as confirmed and rests for
    MD_CONFIRMED_COOLDOWN_DAYS: either it is still there unchanged when the
    short cooldown runs out (the agreed way to say "not relevant" is to remove
    or rewrite the entry, so keeping it is the answer), or it was rewritten in
    place — see `_md_successor`. Records outlive their entry until their own
    cooldown ends: a rewrite must still find the record of the text it replaced.

    Only entries that make it into the published slice (`cap`) are marked as
    asked — an overflow entry never reached the agent. `reask` — keys whose
    previous showing was never acknowledged by an agent turn (see
    `_agent_acked`): their records are dropped, the question is asked anew."""
    out = []
    now = _now()
    now_ts = now.timestamp()
    stamp = now.isoformat(timespec="seconds")
    asked = _load_asked_state(asked_state_path) if asked_state_path else {}
    changed = bool(asked) and asked != _load_state_file(asked_state_path)  # an older format: written anew
    for key in reask:
        if key in asked:
            asked.pop(key, None)
            changed = True
    outdated = outdated or {}
    asked_about = [("memory", i, entry) for i, entry in enumerate(parse_md_entries(mem_md))]
    listed = {("memory", entry) for _, _, entry in asked_about}
    for target in ("memory", "user"):  # USER.md, and an entry too short for parse_md_entries: only with `outdated`
        asked_about += [(target, i, entry) for i, entry in enumerate(e for t, e in sources if t == target)
                        if (target, entry) in outdated and (target, entry) not in listed]
    entries, current_keys = [], set()
    for target, i, entry in asked_about:
        key = _entry_key(entry)
        if key in current_keys:  # begins as another entry does, or stands in both files: a question of its own
            key = hashlib.md5(f"{target}\0{_norm(entry)}".encode("utf-8")).hexdigest()[:16]
            if key in current_keys:
                continue
        current_keys.add(key)
        entries.append((i, entry, key, target))
    entries.sort(key=lambda e: (e[3], e[1]) not in outdated)
    orphans = {k: r for k, r in asked.items() if k not in current_keys and r.get("stems")}
    for i, entry, key, target in entries:
        stems = _asked_stems(entry)
        rec = asked.get(key)
        if rec is None and orphans:
            prev = _md_successor(stems, orphans)
            if prev:
                rec = orphans.pop(prev)
                asked.pop(prev, None)
                rec["confirmed"] = stamp
                asked[key] = rec
                changed = True
                print(f"[dream] note: MEMORY entry #{i} rewrites an entry asked on "
                      f"{rec.get('at', '?')[:10]} — counted as confirmed", file=sys.stderr)
        if rec is not None and rec.get("stems") != sorted(stems):
            rec["stems"] = sorted(stems)  # also upgrades a legacy record
            changed = True
        if is_pinned(entry):
            continue
        if any(t and t in entry for t in staged_removals):
            # Its removal (or rewrite) is already waiting for approval: asking
            # again is noise, and "still here, so it is confirmed" would be a
            # lie — the answer was given, it is the queue that is stuck.
            continue
        toks = fact_tokens(entry)
        mentions, ref_days, last_ts = corroborate(toks, messages, entry, rules=rules)  # never a judge's veto
        days_since = (now_ts - last_ts) / 86400 if last_ts else None
        closed = outdated.get((target, entry))
        if not (closed or mentions == 0 or (days_since is not None and days_since > decay_days)):
            continue
        if closed and rec is not None:
            since, asked_at = _parse_ts(closed["closed"]), _parse_iso(rec.get("at"))
            rec = None if since and asked_at and since > asked_at else rec
        if rec is not None:
            end = _md_cooldown_end(rec)
            if end and now < end:
                continue
            if not rec.get("confirmed"):
                # Asked, short cooldown over, entry still here unchanged: kept.
                rec["confirmed"] = stamp
                changed = True
                continue
        if cap is not None and len(out) >= cap:
            break
        asked[key] = {"at": stamp, "stems": sorted(stems)}
        changed = True
        if closed:
            redacted = REDACTED if classify_unsafe(entry) else None
            now_text = closed["now"] and _safe_preview(closed["now"], 300, ENTRY_REDACTED)
            out.append({"index": i, "entry": _safe_preview(entry, 160), "key": key, "target": target,
                        "last_mention_days": round(days_since, 1) if days_since is not None else None,
                        **({"fact_id": closed["fact_id"]} if "fact_id" in closed else {}),
                        "outdated": {"says": redacted or _safe_preview(closed["says"], 300),
                                     "status": closed["status"], "closed": str(closed["closed"] or "")[:10],
                                     "now": now_text},
                        "reason": "it says what the fact store no longer holds"})
            continue
        out.append({"index": i, "entry": _safe_preview(entry, 160), "key": key,
                    "last_mention_days": round(days_since, 1) if days_since is not None else None,
                    "reason": "never surfaced within the window" if mentions == 0
                              else f"not surfaced for ~{round(days_since)} d"})
    if asked_state_path:
        # A record of a vanished entry is kept only while its cooldown runs.
        kept = {k: v for k, v in asked.items()
                if k in current_keys or ((_md_cooldown_end(v) or now) > now)}
        if changed or kept.keys() != asked.keys():
            try:
                _write_private(asked_state_path, json.dumps(kept, ensure_ascii=False, indent=1))
            except OSError as e:
                print(f"[dream] warn: asked-state not written: {e}", file=sys.stderr)
    return out


def _rel_home(path):
    """Path relative to HERMES_HOME when inside it (keys of memory_char_limits)."""
    try:
        rel = os.path.relpath(path, HOME)
    except ValueError:  # different drive on Windows
        return path
    return path if rel.startswith("..") else rel.replace(os.sep, "/")


def memory_usage(mem_md):
    """Fill level of the durable files (chars, and % when a limit is configured).
    Keys are paths relative to HERMES_HOME (e.g. `memories/MEMORY.md`), and so
    are the keys of `memory_char_limits` in the config."""
    out = {}
    for path in _memory_candidate_paths(mem_md):
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                n = len(f.read())
        except FileNotFoundError:  # anything else raises, as in `_read_memory_file`
            continue
        name = _rel_home(path)
        limit = SETTINGS.MEMORY_CHAR_LIMITS.get(name)
        rec = {"chars": n}
        if limit:
            rec["limit"] = int(limit)
            rec["percent"] = round(Fraction(100 * n, int(limit)))  # exact: a 400-digit limit overflowed a float
        out[name] = rec
    return out


# ---------------------------------------------------------------------------
# Main pass
# ---------------------------------------------------------------------------

@_message_pass
def _score_facts(facts, all_messages, by_store, rejected, memory_text, staged_text, now=None, rules=None, veto=None,
                 counted=None):
    """Every fact with its score and what the sections decide on: quarantine class, already in memory or staged
    for approval, rejected by a human — or rejected and said again since, which makes it a candidate to ask about."""
    scored = []
    for f in facts:
        score, sig, meta = signals_for_fact(f, messages_for(f, all_messages, by_store), now=now, rules=rules,
                                            veto=veto, counted=counted)
        rejection = rejection_of(f["content"], rejected)
        again = rejection is not None and said_again(f, meta, rejection, now=now)
        scored.append({**f, "score": score, "signals": sig, "meta": meta,
                       "unsafe": classify_unsafe(f["content"]),
                       "in_memory": already_in_memory(f["content"], memory_text),
                       "staged": bool(staged_text)
                       and already_in_memory(f["content"], staged_text),
                       "rejected": rejection is not None and not again,
                       # said again after a human rejected it: a candidate once more, but one to ask about
                       **({"previously_rejected": {"at": str(rejection.get("at") or "")[:10],
                                                   "reason": shown_reason(rejection)[:160]}}
                          if again else {})})
    return scored


def _select_promotions(safe, seen_promotions, now):
    """(promotions, their hidden store twins, one-off events, how many rest after a recent showing): facts over
    the score gate, corroborated, not in memory or staged; dated one-off events go to their own section."""
    promotion_candidates = [
        s for s in safe
        if s["score"] >= SETTINGS.MIN_SCORE and promotion_ready(s)
        and not s["in_memory"] and not s["staged"]
    ]
    # Short rest after a promotion was actually shown (and the night acked): a
    # candidate the agent could not write — approval gate, budget, a refusal —
    # used to come back every single night.
    promotions_before_cooldown = len(promotion_candidates)
    promotion_candidates = unseen(promotion_candidates, seen_promotions, now,
                                  cooldown_days=SETTINGS.PROMOTION_COOLDOWN_DAYS)
    promotions_suppressed = promotions_before_cooldown - len(promotion_candidates)
    ephemeral_events = [s for s in promotion_candidates if is_ephemeral_fact(s["content"])]
    promotions = [s for s in promotion_candidates if not is_ephemeral_fact(s["content"])]
    promotions.sort(key=lambda s: -s["score"])
    ephemeral_events.sort(key=lambda s: -s["score"])
    promotions, promotions_dups = collapse_store_duplicates(promotions)
    return promotions, promotions_dups, ephemeral_events, promotions_suppressed


def _conflict_candidates(safe, promoted_ids, memory_text):
    """Facts that may update a memory entry (same subject, other numbers), each with its `conflicts`."""
    conflicts_pending = []
    for s in safe:
        if s["fact_id"] in promoted_ids or _extra_fact(s):
            continue
        if is_ephemeral_fact(s["content"]) or exact_or_alias_in_memory(s["content"], memory_text):
            continue
        hits = find_conflicts(s["content"], memory_text)
        if hits:
            conflicts_pending.append({**s, "conflicts": hits})
    return conflicts_pending


def _decay_candidates(safe, window_days):
    """Facts nobody retrieved or mentioned for twice the window, not trusted above 0.5, not in memory. An extra
    source's fact is never one of them: its store is not the holographic one the decay would act on (3.9.0)."""
    return [s for s in safe
            if (s["meta"]["rc"] == 0 and s["meta"]["mentions"] == 0
                and s["meta"]["days_old"] > window_days * 2
                and (s["trust_score"] if s["trust_score"] is not None else 0.5) <= 0.5
                and not s["in_memory"] and not _extra_fact(s))]


def _new_themes(messages, window_days, facts, memory_text):
    """Recurring themes of the window that no fact and no memory entry holds yet; a suspicious sample hidden."""
    facts_text = " ".join(_norm(f["content"]) for f in facts)
    themes = [t for t in extract_themes(messages, window_days)
              if t["theme"] not in facts_text and t["theme"] not in _norm(memory_text)]
    for t in themes:
        if classify_unsafe(t.get("sample")):
            t["sample"] = "[hidden: suspicious content]"
    return themes


def _mark_shown(seen, now, *, new_facts, promotions, trust_feedback, keywords_needed, confirm, fact_decays,
                conflicts, confirm_ask=()):
    """Stamp what this pass shows into the cooldown buckets of `seen` (only the published slices), then drop
    stamps older than their cooldown."""
    mark_seen(new_facts, seen["new_facts"], now)
    mark_seen(promotions, seen["promotions"], now)
    mark_seen(trust_feedback, seen["trust_feedback"], now, key=_feedback_key)
    mark_seen(keywords_needed, seen["keywords_needed"], now, key=_feedback_key)
    mark_seen(confirm, seen["confirm"], now, key=_feedback_key)
    mark_seen(confirm_ask, seen["confirm_ask"], now, key=_feedback_key)
    mark_seen(fact_decays, seen["fact_decays"], now)
    mark_seen(conflicts, seen["conflicts"], now)
    for name in ("new_facts", "fact_decays", "conflicts"):
        prune_seen(seen[name], now)
    prune_seen(seen["promotions"], now, cooldown_days=SETTINGS.PROMOTION_COOLDOWN_DAYS)
    prune_seen(seen["trust_feedback"], now)
    prune_seen(seen["keywords_needed"], now)
    # Pruned like the others (it was not before 3.0: one key more for every fact ever offered for a confirmation). Past
    # two cooldowns a stamp holds nothing back (`unseen` lets the fact through after one), so pruning changes no answer.
    prune_seen(seen["confirm"], now)
    prune_seen(seen["confirm_ask"], now)


BUCKETS = ("new_facts", "fact_decays", "conflicts", "promotions", "trust_feedback", "keywords_needed", "confirm",
           "confirm_ask")


class DecisionInputs(namedtuple("DecisionInputs", "now today window_days rules facts messages by_store memory_text "
                                "staged_text pending_writes rejected recent_confirmations feedback_floor "
                                "fact_source seen messages_unavailable facts_unreadable extra_unread "
                                "last_confirmed foreign_store",
                                defaults=(None, (), types.MappingProxyType({}), False))):
    """Everything the night's decisions read from the world, read once (3.3.0). `_decide` reads nothing else — no
    clock, database, environment or config file; it reads the settings, which must not change while it runs
    (`settings_fingerprint`). `seen` is a copy: deciding never marks anything shown. `recent_confirmations`: a
    frozenset of fact ids, or None when the store keeps no confirmations. `facts_unreadable`: why the fact store
    could not be read (None when it was) — `facts` is then empty. `extra_unread`: the labels of the extra fact
    sources not read tonight (every one when the fact store failed first). `messages_unavailable`: state.db was busy
    or locked (`load_messages` gave None) — `messages` is empty, and that says nothing about what people said.
    `last_confirmed`: last_confirmations. `foreign_store`: reads_foreign_store — no item gets a call.

    A named tuple, not a dataclass: under `from __future__ import annotations` a dataclass looks its module up in
    sys.modules, so a script that loaded dream.py by path without registering it failed to load it at all (3.3.1)."""
    __slots__ = ()


def load_inputs(window_days, corr_days, mem_md, rejected_state_path=None, seen_state_path=None, seen=None, now=None):
    """The DecisionInputs of a night. *seen*: the state after `_revert_unacked` when the pass has it already."""
    # A store that cannot be read (an empty file, not a database, an older table) used to end the whole night in a
    # traceback; the memory-file review, the loss guard and the memory pressure need no fact (review of 2026-11-17).
    extra_unread = []
    try:
        facts, unreadable = load_all_facts(extra_unread=extra_unread), None
    except (sqlite3.Error, FactFileUnreadable) as exc:
        facts, unreadable = [], f"{type(exc).__name__}: {exc}"
        print(f"[dream] warn: the fact store cannot be read ({unreadable}) — no facts tonight", file=sys.stderr)
        # The extra sources come after it and were never opened: the report says so rather than "0 facts".
        extra_unread = [e["label"] for e in extra_fact_sources_settings(quiet=True)]
    all_messages = load_messages(os.path.join(HOME, "state.db"), corr_days)
    unavailable = all_messages is None
    all_messages = all_messages or []
    now = now or _now()
    source = fact_source()
    # A write waiting for approval is not in memory yet, but it IS the answer to
    # the candidate that produced it: offering it again every night only grows
    # the queue. The staged texts are treated as a second memory file — the same
    # dedupe decides "already covered".
    pending_writes = load_pending_writes()
    rested = recent_confirmations(fact_store_path(), now=now) if source == "holographic" else None
    return DecisionInputs(
        now=now, today=now.astimezone(SETTINGS.LOCAL_TZ).date(), window_days=window_days,
        rules=rules_context(f.get("content") for f in facts if _main_store_fact(f)),
        facts=tuple(facts), messages=tuple(all_messages),
        by_store=types.MappingProxyType({k: tuple(v) for k, v in messages_by_store(all_messages).items()}),
        memory_text=load_durable_memory_text(mem_md), staged_text=_staged_text(pending_writes),
        pending_writes=tuple(pending_writes), rejected=types.MappingProxyType(load_rejected(rejected_state_path)),
        recent_confirmations=None if rested is None else frozenset(rested),
        feedback_floor=feedback_floor(source), fact_source=source,
        seen=copy.deepcopy(load_seen(seen_state_path) if seen is None else seen), messages_unavailable=unavailable,
        facts_unreadable=unreadable, extra_unread=tuple(extra_unread),
        last_confirmed=types.MappingProxyType(last_confirmations(fact_store_path()) if rested is not None else {}),
        foreign_store=reads_foreign_store())


class Decisions(namedtuple("Decisions", "scored suppressed quarantined expired expired_ids new_facts_window "
                                  "new_facts new_facts_dups new_facts_suppressed all_promotions promotions_dups "
                                  "all_ephemeral promotions_suppressed staged_suppressed all_conflicts "
                                  "conflicts_suppressed all_decays decays_suppressed trust_feedback "
                                  "feedback_suppressed keywords_needed keywords_pending confirm confirm_ask counted "
                                  "publish_cap")):
    """What one night decides from the mention count, before anything is marked shown. The sections named as in
    the payload are the published slices; `all_*` are the whole lists (stats, diary). `counted`: the PairIds that
    counted, per path ("promotion": the facts' signals; "confirm": confirm_items). A named tuple, as DecisionInputs."""
    __slots__ = ()

    @property
    def promotions(self):
        return self.all_promotions[:self.publish_cap]

    @property
    def ephemeral_events(self):
        return self.all_ephemeral[:self.publish_cap]

    @property
    def conflicts(self):
        return self.all_conflicts[:self.publish_cap]

    @property
    def fact_decays(self):
        return self.all_decays[:self.publish_cap]


@_message_pass
def _decide(inputs, vetoes=frozenset()):
    """The night's decisions from *inputs*, with the PairIds in *vetoes* not counted (a cloud judge's verdicts;
    empty: the rules alone). Pure: called twice it gives the same answer and it touches nothing outside *inputs*."""
    now, window_days, source = inputs.now, inputs.window_days, inputs.fact_source
    facts, all_messages, by_store = inputs.facts, inputs.messages, inputs.by_store
    rejected, memory_text, staged_text = inputs.rejected, inputs.memory_text, inputs.staged_text
    (seen_new_facts, seen_fact_decays, seen_conflicts, seen_promotions, seen_feedback, seen_keywords,
     seen_confirm, seen_confirm_ask) = (inputs.seen.get(name) or {} for name in BUCKETS)
    counted = {"promotion": set(), "confirm": set()}

    scored = _score_facts(facts, all_messages, by_store, rejected, memory_text, staged_text, now=now,
                          rules=inputs.rules, veto=vetoes, counted=counted["promotion"])

    # Rejected by a human leaves through no section — not as a candidate, not
    # as a "new fact", not as a relevance question. Removed BEFORE quarantine:
    # otherwise a quarantined fact could never be closed (the reject list did
    # not reach it, deleting from the DB needs an explicit human request, and
    # `quarantined` is actionable) and woke the agent every night forever.
    suppressed = [s for s in scored if s["rejected"]]
    active = [s for s in scored if not s["rejected"]]

    # Quarantine: secrets and facts with embedded instructions never leave.
    # Secrets — no content at all; injection — a short preview in the full JSON only.
    quarantined = [s for s in active if s["unsafe"]]
    safe = [s for s in active if not s["unsafe"]]

    # A dated event whose date has passed cannot be worked on — but dropping it
    # without a trace meant a durable fact that merely CONTAINED a trigger word
    # («страница», «тест», "example") vanished from every section silently
    # (external review, 2026-10-07). It is now listed in its own read-only
    # section and in the diary; it still wakes nobody.
    expired = [s for s in safe if is_expired_event(s["content"], today=inputs.today, said=_stored_on(s))]
    expired_ids = {s["fact_id"] for s in expired}
    safe = [s for s in safe if s["fact_id"] not in expired_ids]

    # Every fact created or reinforced during the window is surfaced for a
    # separate profile review — not pre-filtered by score (a stable preference
    # matters before it accumulates retrievals), minus what is already in
    # durable memory, minus what was shown within the cooldown (before the cap,
    # so suppressed candidates do not take slots from unseen ones).
    # An agent's conclusion nobody confirmed (origin `inferred`) is not offered here either: this list goes to USER.md,
    # and keeping it out of `promotions` alone (3.8.0) left it this door (Codex review of 3.3.2..3.8.0). People saying
    # it again offer it to `confirm`; once confirmed it comes back by the usual rules.
    new_facts_window = [s for s in safe if s["meta"]["days_old"] <= window_days]
    new_facts_pending = [s for s in new_facts_window
                         if not s["in_memory"] and not s["staged"] and s.get("origin") != "inferred"]
    new_facts = unseen(new_facts_pending, seen_new_facts, now)
    new_facts_suppressed = len(new_facts_pending) - len(new_facts)
    new_facts.sort(key=lambda s: (s["meta"]["days_old"], -s["score"]))

    promotions, promotions_dups, ephemeral_events, promotions_suppressed = _select_promotions(
        safe, seen_promotions, now)
    staged_suppressed = sum(1 for s in safe if s.get("staged"))
    # A fact already offered as a promotion is not repeated in new_facts: the
    # agent reviews it once (live case: 8 extracted facts arrived in both
    # sections, doubling the prompt for no extra work). A duplicate hidden
    # behind a promotion counts as offered too.
    promoted_ids = {s["fact_id"] for s in promotions} | {s["fact_id"] for s in promotions_dups}
    new_facts = [s for s in new_facts if s["fact_id"] not in promoted_ids]
    # Collapsed before the cap, so a hidden twin does not take a slot. Twins of
    # a published representative are marked shown together with it (below);
    # twins of one cut by the cap wait for it.
    new_facts, new_facts_dups = collapse_store_duplicates(new_facts)
    new_facts = new_facts[:SETTINGS.NEW_FACTS_CAP]
    shown_twins = {i for s in new_facts for i in s.get("duplicates", ())}
    new_facts_dups = [s for s in new_facts_dups if s["fact_id"] in shown_twins]

    # Possible updates of existing entries: same subject, different numbers.
    # Deliberately NOT gated by fuzzy `in_memory`: a reworded fact with a new
    # number is exactly what fuzzy dedupe swallows as "already known". Only an
    # identical head or a human-declared alias rule closes the question.
    # A fact already offered as a promotion is not repeated here either: it
    # arrives with its own `nearest_entry`, so the agent sees the possible
    # update once, in one section (the head-match fix surfaced eight sibling
    # facts at once, each doubled as a "conflict" with an unrelated sibling).
    conflicts_pending = _conflict_candidates(safe, promoted_ids, memory_text)
    conflicts = unseen(conflicts_pending, seen_conflicts, now)
    conflicts_suppressed = len(conflicts_pending) - len(conflicts)
    conflicts.sort(key=lambda s: -s["score"])

    # "Nobody mentioned it" is unknown on a night the messages could not be read: no relevance question then.
    decays_pending = [] if inputs.messages_unavailable else _decay_candidates(safe, window_days)
    decays = unseen(decays_pending, seen_fact_decays, now)
    decays_suppressed = len(decays_pending) - len(decays)
    decays.sort(key=lambda s: -s["meta"]["days_old"])

    # Rejected facts the store still trusts: offer the one call that teaches
    # retrieval. Shown at most once per cooldown, and never on a source without
    # the tool.
    # Chat-store facts get neither call: a cron session cannot reach a chat's database.
    # Nor does any fact when the pass reads another store than the provider's: the id is another fact there.
    call_source = None if inputs.foreign_store else source
    feedback_pending = trust_feedback_items([s for s in suppressed if _main_store_fact(s)], rejected, call_source,
                                            floor=inputs.feedback_floor)
    feedback_fresh = unseen(feedback_pending, seen_feedback, now, key=_feedback_key)
    # Only the shown slice is marked, so what the cap cuts off is not suppressed
    # — it simply comes tomorrow. The counter means "resting", nothing else.
    feedback = feedback_fresh[:SETTINGS.FEEDBACK_CAP]
    feedback_suppressed = len(feedback_pending) - len(feedback_fresh)

    # Facts without keywords (holographic >= 0.6.0 searches them like text):
    # rides along when the agent is awake anyway. Quarantined, rejected and
    # expired facts are not offered — `safe` already left them out. A fact the
    # agent found nothing for rests like any shown item instead of coming back
    # every night; one that got keywords simply leaves the list.
    keywords_pending = keywords_needed_items([s for s in safe if _main_store_fact(s)], call_source)
    keywords_fresh = unseen(keywords_pending, seen_keywords, now, key=_feedback_key)
    keywords_needed = keywords_fresh[:SETTINGS.KEYWORDS_CAP]

    # Facts people said again on different days (holographic >= 0.15.0): a confirmation is worth giving while the
    # agent is awake, never a reason to wake it.
    confirm_pending = confirm_items(safe, all_messages, by_store, call_source, rules=inputs.rules, now=now,
                                    veto=vetoes, rested=inputs.recent_confirmations, last=inputs.last_confirmed,
                                    counted=counted["confirm"])
    # An agent's conclusion (origin `inferred`) whose words people used again is not the agent's to confirm: a call
    # made by the agent itself read in the store as a person's confirmation, and the next nights promoted it to durable
    # memory on a match of words (finding 6 of the review of 2026-11-17). The person is asked; the call is theirs.
    # Nor is a fact a person rejected before (`previously_rejected`), whoever said it since: they are asked whether it is
    # true now, and the same night's confirmation answered for them (review of 2026-12-22). Asked here only when no
    # section above asks tonight or did within the cooldown.
    asked = {s["fact_id"] for s in new_facts + promotions[:SETTINGS.PUBLISH_CAP] + conflicts[:SETTINGS.PUBLISH_CAP]}
    before = {s["fact_id"]: s["previously_rejected"] for s in safe if s.get("previously_rejected")}
    confirm_ask_pending = [{**{k: v for k, v in i.items() if k != "call"}, "call_on_yes": i["call"],
                            **({"previously_rejected": before[i["fact_id"]]} if i["fact_id"] in before else {})}
                           for i in confirm_pending if i.get("origin") == "inferred" or i["fact_id"] in before]
    for bucket in (seen_new_facts, seen_promotions, seen_conflicts):
        rested = {i["fact_id"] for i in unseen(confirm_ask_pending, bucket, now, key=_feedback_key)} - asked
        confirm_ask_pending = [i for i in confirm_ask_pending
                               if i.get("origin") == "inferred" or i["fact_id"] in rested]
    confirm_pending = [i for i in confirm_pending if i.get("origin") != "inferred" and i["fact_id"] not in before]
    confirm = unseen(confirm_pending, seen_confirm, now, key=_feedback_key)[:CONFIRM_CAP]
    confirm_ask = unseen(confirm_ask_pending, seen_confirm_ask, now, key=_feedback_key)[:CONFIRM_ASK_CAP]


    return Decisions(
        scored=scored, suppressed=suppressed, quarantined=quarantined, expired=expired, expired_ids=expired_ids,
        new_facts_window=new_facts_window, new_facts=new_facts, new_facts_dups=new_facts_dups,
        new_facts_suppressed=new_facts_suppressed, all_promotions=promotions, promotions_dups=promotions_dups,
        all_ephemeral=ephemeral_events, promotions_suppressed=promotions_suppressed,
        staged_suppressed=staged_suppressed, all_conflicts=conflicts, conflicts_suppressed=conflicts_suppressed,
        all_decays=decays, decays_suppressed=decays_suppressed, trust_feedback=feedback,
        feedback_suppressed=feedback_suppressed, keywords_needed=keywords_needed, keywords_pending=keywords_pending,
        confirm=confirm, confirm_ask=confirm_ask, counted={k: frozenset(v) for k, v in counted.items()},
        publish_cap=SETTINGS.PUBLISH_CAP)


# ---------------------------------------------------------------------------
# Duplicates across the store (3.4.0): the night's pairs and the "merge?" proposals
# ---------------------------------------------------------------------------
# Part A of 3.4.0. The pass finds pairs of facts of the main store that look like one fact (`find_duplicate_pairs`)
# and asks the human, one pair a night (`duplicates.per_night`), "merge?" — with both texts whole and a proposal
# number (`D-17`) that is never reused. The number names a record of `cache/dream-proposals.json`: the texts the
# human was shown, their `version_id`s, which side stays (`keep`) and which goes (`copy`). On a "yes" to that number
# the agent calls `fact_store merge {fact_id: keep, from: [copy], expect: {keep: v, copy: v}}` — holographic
# 0.19.0 merges only while both facts are still at those versions, and refuses a scheduled job a merge of facts it
# did not store itself: at night nothing of this is written to the store, by the provider's code. The pass writes
# nothing to the store either; it reads `fact_merges` to know what was merged (merge_sweep, below).
#
# Without holographic 0.19.0 (`fact_merges`), with a scope other than `profile` (the session that answers would
# write to another database than the one the pass read), or with a non-holographic source, the section is off and
# `stats.duplicate_pairs_skipped` says why. Chat stores take no part.
DUP_OPEN_DAYS = 180         # an open proposal nobody answered goes stale after this long
DUP_CLOSED_KEEP_DAYS = 30   # a closed one is kept this long, for a look at what happened, then removed
DUP_KEYWORDS_MAX = 12
PROPOSAL_RE = re.compile(r"(?<![\w-])D-(\d+)(?!\w)")
_ORIGIN_RANK = {"said": 2, "confirmed": 2, "inferred": 0}  # unknown: 1


def pair_key(text_a, text_b):
    """The key of a pair of texts: a hash of their two fingerprints, sorted. A fingerprint is of the normalized
    text — an edit of case or spaces only keeps the key."""
    fps = sorted((_fact_fingerprint(text_a), _fact_fingerprint(text_b)))
    return hashlib.sha256("|".join(fps).encode("utf-8")).hexdigest()[:20]


def store_merges(db):
    """{copy id: keep id} of holographic's `fact_merges` (0.19.0), or None when the store has no such table."""
    c = _conn(db)
    try:
        if not c.execute("select 1 from sqlite_master where type='table' and name='fact_merges'").fetchone():
            return None
        return {int(f): int(t) for f, t in c.execute("select from_fact_id, into_fact_id from fact_merges")}
    finally:
        c.close()


def store_versions(db):
    """({fact_id: (current version_id, its text)}, {fact_id: number of versions}) of the store's history. The id
    and the text of a version come from one statement — one snapshot of the database: a proposal must never pair
    the text of one version with the id of another (a "yes" with `expect` would then merge a text nobody saw)."""
    c = _conn(db)
    try:
        current = {int(f): (int(v), t) for f, v, t in c.execute(
            "select fact_id, version_id, content from fact_versions where status = 'current'")}
        counts = {int(f): int(n) for f, n in c.execute("select fact_id, count(*) from fact_versions group by fact_id")}
        return current, counts
    finally:
        c.close()


def proposals_path():
    return _state_default("DREAM_PROPOSALS_STATE", "proposals")


def load_proposals(path):
    """{"next_proposal": n, "proposals": {"D-17": record}} of `cache/dream-proposals.json` (for the holder of the
    state lock: a broken file is moved aside)."""
    data = _load_state_file(path) if path else {}
    props = data.get("proposals") if isinstance(data.get("proposals"), dict) else {}
    props = {k: v for k, v in props.items() if isinstance(v, dict) and PROPOSAL_RE.fullmatch(k)}
    try:
        nxt = max(1, int(data.get("next_proposal") or 1))
    except (TypeError, ValueError):
        nxt = 1
    return {"next_proposal": nxt, "proposals": props}


def save_proposals(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    _write_private(path, json.dumps(data, ensure_ascii=False, indent=1))


def _proposal_number(key):
    return int(key.split("-", 1)[1])


def _close_proposal(rec, status, now, why):
    rec.update(status=status, closed_at=now.isoformat(timespec="seconds"), closed_why=why)


def maintain_proposals(data, now, merges=None, current=None, store=None, released=None):
    """Bring the open proposals up to what the store holds now; drop closed ones past DUP_CLOSED_KEEP_DAYS.
    *store* (the database read now, None when unknown): a proposal made from another database is `stale` — its
    ids and versions are that one's. *merges* ({copy: keep}): a pair merged into each other is `done`, a
    participant merged elsewhere makes it `stale`. *current* ({fact_id: version_id}, None when unknown): a
    participant gone (ended, forgotten) or at another version than the one shown makes it `stale` — the human
    answered other texts; such a proposal's number goes to *released* (a list), whose pair may be asked about
    again at once (`release_pair`). An open proposal older than DUP_OPEN_DAYS goes `stale` too. Returns whether
    anything changed."""
    changed = False
    for key in sorted(data["proposals"], key=_proposal_number):
        rec = data["proposals"][key]
        keep, copy_ = (rec.get("keep") or {}), (rec.get("copy") or {})
        k, c = keep.get("fact_id"), copy_.get("fact_id")
        if rec.get("status") == "open":
            merges = merges or {}
            if store is not None and not same_file(rec.get("store"), store):
                _close_proposal(rec, "stale", now, "made from another fact store than the one read now")
            elif merges.get(c) == k or merges.get(k) == c:
                _close_proposal(rec, "done", now, "merged")
            elif k in merges or c in merges:
                _close_proposal(rec, "stale", now, "a fact of the pair was merged into another")
            elif current is not None and (current.get(k) != keep.get("version_id")
                                          or current.get(c) != copy_.get("version_id")):
                _close_proposal(rec, "stale", now, "a text changed or ended since it was shown")
                if released is not None:
                    released.append(key)
            elif (_age_days(rec.get("created"), now) or 0) > DUP_OPEN_DAYS:
                _close_proposal(rec, "stale", now, f"no answer in {DUP_OPEN_DAYS} days")
            else:
                continue
            changed = True
        elif (_age_days(rec.get("closed_at"), now) or 0) > DUP_CLOSED_KEEP_DAYS:
            del data["proposals"][key]
            changed = True
    return changed


def release_pair(seen, pair_key, number=None):
    """Let the pair of *pair_key* be asked about again at once: its cooldown in the `duplicate_pairs` bucket (only
    the one of proposal *number*, when given) and its entry in `_pending`. For a proposal closed `stale` — the
    merge was refused, or a version changed while the pair kept its key (an edit of case or spaces): the 180 days
    of rest were for an answer, and none came. Returns how many records went."""
    removed = 0
    bucket = seen.get("duplicate_pairs")
    rec = bucket.get(pair_key) if isinstance(bucket, dict) else None
    if rec is not None and (number is None or not isinstance(rec, dict) or rec.get("proposal") in (None, number)):
        bucket.pop(pair_key)
        removed += 1
    pending = ((seen.get("_pending") or {}).get("seen") or {}) if isinstance(seen.get("_pending"), dict) else {}
    keys = pending.get("duplicate_pairs") if isinstance(pending, dict) else None
    if isinstance(keys, list) and pair_key in keys:
        pending["duplicate_pairs"] = [k for k in keys if k != pair_key]
        removed += 1
    return removed


def _keep_and_copy(a, b, fa, fb, versions):
    """Which of two facts stays: the side whose numbers and names hold the other's (and more), then more
    significant words, then the origin (said / confirmed over unknown over inferred), more versions, more
    retrievals, the smaller id."""
    def rank(f, mine, other):
        superset = (mine.anchors >= other.anchors and mine.names >= other.names
                    and (mine.anchors != other.anchors or mine.names != other.names))
        return (superset, len(mine.words), _ORIGIN_RANK.get(f.get("origin"), 1), versions.get(f["fact_id"], 0),
                f.get("retrieval_count") or 0, -f["fact_id"])
    return ((a, fa), (b, fb)) if rank(a, fa, fb) >= rank(b, fb, fa) else ((b, fb), (a, fa))


def _keywords_after(keep, copy_):
    """The keep's keywords, then the copy's, distinct, through the screen, at most DUP_KEYWORDS_MAX: as they were when
    the question was asked. For the reader of the proposal, never for the merge call: the store joins its own, and this
    list wiped the keywords the facts had got by the day of the yes (review of 2026-12-22)."""
    out, seen = [], set()
    for kw in list(keep.get("keywords") or []) + list(copy_.get("keywords") or []):
        folded = _norm(kw)
        if folded and folded not in seen and not classify_unsafe(kw):
            seen.add(folded)
            out.append(kw)
    return out[:DUP_KEYWORDS_MAX]


DupNight = namedtuple("DupNight", "items stats alert pending")


def _dup_skip(reason):
    return DupNight([], {"duplicate_pairs_skipped": reason}, None, [])


def duplicate_pairs_night(inputs, d, excluded_ids, seen, proposals_file, now, write):
    """The night's `duplicate_pairs` section. *excluded_ids*: facts in tonight's promotions, conflicts and
    fact_decays (and their duplicates) — one question about a fact a night. *seen*: the pass's state (the
    `duplicate_pairs` bucket, `dup_not`, the proposal counter), marked here when *write*; the proposals file is
    written only then too. Returns DupNight(items, stats, alert, pending pair keys)."""
    if not SETTINGS.DUP_ENABLED:
        return _dup_skip("disabled")
    if inputs.fact_source != "holographic":
        return _dup_skip("not_holographic")
    # The "yes" is carried out by whichever session answers, in the database its provider opens: the pass must read
    # that very one. A scope that cannot be read, a provider path that cannot be resolved here, or a fact store
    # set for the dream (`DREAM_FACT_STORE`, `fact_store_path`) other than the provider's turns the section off —
    # ids and versions of two databases look alike, and `expect` cannot tell them apart.
    if ".".join(_STORE) in hermes_config_unread():
        return _dup_skip("scope_unknown")
    scope = holographic_scope()
    if scope != "profile":
        return _dup_skip(f"scope_{scope}")
    store = provider_store_path()
    if store is None:
        return _dup_skip("store_unknown")
    db = fact_store_path()
    if not db or not os.path.exists(db):
        return _dup_skip("no_store")
    if not same_file(db, store):
        return _dup_skip("store_mismatch")
    try:
        merges = store_merges(db)
        if merges is None:
            return _dup_skip("merge_unavailable")
        heads, versions = store_versions(db)
    except sqlite3.Error as exc:
        print(f"[dream] warn: duplicates: the fact store's history is unreadable: {exc}", file=sys.stderr)
        return _dup_skip("unreadable")
    if not proposals_file:
        return _dup_skip("no_state")
    current = {fid: vid for fid, (vid, _text) in heads.items()}
    proposals = load_proposals(proposals_file)
    released = []
    changed = maintain_proposals(proposals, now, merges=merges, current=current, store=store, released=released)
    for number in released:  # nobody answered those texts: the pair may be asked about again tonight
        release_pair(seen, proposals["proposals"][number]["pair_key"], number)

    scored = {s["fact_id"]: s for s in d.scored}
    tombstones = load_forgotten()
    gone_ids = {str(i) for i in tombstones}
    gone_index = _still_forgotten(forgotten_diary_index(gone_ids), inputs.facts, tombstones) if gone_ids else {}
    gone_hashes, gone_fps = _preview_set(gone_index), _fingerprint_set(gone_index)
    eligible = []
    for f in inputs.facts:
        fid, s = f["fact_id"], scored.get(f["fact_id"])
        if not _main_store_fact(f) or s is None or s["unsafe"] or s["rejected"] or fid in excluded_ids:
            continue
        if (gone_fps or gone_hashes) and _is_forgotten_item(f, gone_hashes, gone_fps):
            continue  # the scrub would take it out after it was given a number (review of 3.9.4)
        if fid in merges or len(f.get("content") or "") > SETTINGS.DUP_MAX_CHARS:
            continue
        # The text loaded for the night must be the text of the version read now: the provider may have changed
        # the fact in between (the pass's lock does not hold it back). Then the fact waits for the next night.
        if fid not in heads or heads[fid][1] != f["content"]:
            continue
        eligible.append(f)
    by_id = {f["fact_id"]: f for f in eligible}
    alert = None
    try:
        found, _checks = find_duplicate_pairs(eligible, SETTINGS.DUP_MAX_PAIR_CHECKS)
    except DupBudget:
        last = _parse_iso((seen.get("_dup_budget_alert") or {}).get("at"))
        if not last or (now - last) >= timedelta(days=SETTINGS.SEEN_COOLDOWN_DAYS):
            alert = {"kind": "duplicates_budget", "facts": len(eligible),
                     "message": (f"The search for duplicate facts was skipped tonight: {len(eligible)} facts need "
                                 f"more than {SETTINGS.DUP_MAX_PAIR_CHECKS} pair checks "
                                 "(`duplicates.max_pair_checks` in dreaming.json). Nothing else is affected.")}
            if write:
                seen["_dup_budget_alert"] = {"at": now.isoformat(timespec="seconds")}
        if write and changed:
            save_proposals(proposals_file, proposals)
        return DupNight([], {"duplicate_pairs_skipped": "budget"}, alert, [])

    pairs = []
    for p in found:
        a, b = by_id[p["a"]], by_id[p["b"]]
        (keep, fk), (copy_, fc) = _keep_and_copy(a, b, _dup_features(a["content"]), _dup_features(b["content"]),
                                                 versions)
        extra = sorted(fc.word_of[w] for w in fc.words - fk.words)
        pairs.append({"pair_key": pair_key(a["content"], b["content"]), "keep": keep, "copy": copy_,
                      "covered": not extra, "extra_words": extra, "why": p["why"],
                      "containment": p["containment"]})
    dup_not = seen.get("dup_not") if isinstance(seen.get("dup_not"), dict) else {}
    bucket = seen.get("duplicate_pairs") if isinstance(seen.get("duplicate_pairs"), dict) else {}
    asked = [p for p in pairs if p["pair_key"] not in dup_not]
    fresh = unseen(asked, bucket, now, cooldown_days=SETTINGS.DUP_COOLDOWN_DAYS, key=lambda p: p["pair_key"])
    fresh.sort(key=lambda p: (-p["containment"], p["keep"]["fact_id"], p["copy"]["fact_id"]))
    chosen, used = [], set()
    for p in fresh:
        ids = {p["keep"]["fact_id"], p["copy"]["fact_id"]}
        if len(chosen) < SETTINGS.DUP_PER_NIGHT and not ids & used:
            chosen.append(p)
            used |= ids

    # The number is never reused: the counter lives in the proposals file and in the seen state, and a number
    # below one already given is never taken — a file lost or set aside does not bring an old number back.
    counter = seen.get("_proposals") if isinstance(seen.get("_proposals"), dict) else {}
    try:
        kept_next = int(counter.get("next") or 1)
    except (TypeError, ValueError):
        kept_next = 1
    nxt = max([proposals["next_proposal"], kept_next] + [_proposal_number(k) + 1 for k in proposals["proposals"]])
    first_next = nxt
    items = []
    stamp = now.isoformat(timespec="seconds")
    for p in chosen:
        keep, copy_ = p["keep"], p["copy"]
        side = {
            "keep": {"fact_id": keep["fact_id"], "version_id": current[keep["fact_id"]], "content": keep["content"],
                     "origin": keep.get("origin")},
            "copy": {"fact_id": copy_["fact_id"], "version_id": current[copy_["fact_id"]],
                     "content": copy_["content"], "origin": copy_.get("origin"), "covered": p["covered"],
                     "extra_words": p["extra_words"]},
        }
        # The same open question again (not shown, or shown before its rest ran out): its number and its sides,
        # even if tonight's ranking would pick the other side to keep — one pair, one open proposal.
        versions_now = {keep["fact_id"]: side["keep"]["version_id"], copy_["fact_id"]: side["copy"]["version_id"]}
        number = next((k for k, r in proposals["proposals"].items()
                       if r.get("status") == "open" and r.get("pair_key") == p["pair_key"]
                       and {(r.get(x) or {}).get("fact_id"): (r.get(x) or {}).get("version_id")
                            for x in ("keep", "copy")} == versions_now), None)
        if number is None:
            number = f"D-{nxt}"
            nxt += 1
            # `store`: the database the proposal is about, as the provider's `fact_store stats` names it
            # (`database`) — the agent compares the two before a merge (SKILL step 7e).
            proposals["proposals"][number] = {"pair_key": p["pair_key"], "created": stamp, "status": "open",
                                              "store": store, **side,
                                              "keywords_after": _keywords_after(keep, copy_), "why": p["why"]}
        rec = proposals["proposals"][number]
        rec["last_published"] = stamp
        changed = True
        p["proposal"] = number
        items.append({"proposal": number, "store": rec["store"], "keep": rec["keep"], "copy": rec["copy"],
                      "keywords_after": rec["keywords_after"], "why": rec["why"]})
    proposals["next_proposal"] = nxt
    if write:
        if changed or nxt != first_next:
            save_proposals(proposals_file, proposals)
        seen["_proposals"] = {"next": nxt}
        bucket = seen.setdefault("duplicate_pairs", {})
        mark_seen(chosen, bucket, now, key=lambda p: p["pair_key"])
        for p in chosen:
            rec = bucket[p["pair_key"]]
            rec.pop("fact_id", None)
            rec.update(fact_ids=[p["keep"]["fact_id"], p["copy"]["fact_id"]],
                       fingerprints=[_fact_fingerprint(p["keep"]["content"]),
                                     _fact_fingerprint(p["copy"]["content"])],
                       proposal=p["proposal"])
        prune_seen(bucket, now, cooldown_days=SETTINGS.DUP_COOLDOWN_DAYS)
    stats = {"duplicate_pairs_found": len(pairs), "duplicate_pairs_published": len(items),
             "duplicate_pairs_suppressed": len(pairs) - len(fresh),
             "duplicate_pairs_deferred": len(fresh) - len(chosen)}
    return DupNight(items, stats, alert, [p["pair_key"] for p in chosen])


def _reopen_unnamed_proposals(pending, seen, answers):
    """After an acknowledged night: a pair whose proposal number the agent's answer did not name was not shown to
    the human, whatever the payload held — its cooldown is dropped and it comes back (`_pending` keeps cooldowns,
    it proves nothing about what a human saw). *answers* None: unknown (no state.db) — left as shown."""
    keys = ((pending.get("seen") or {}).get("duplicate_pairs") or []) if isinstance(pending, dict) else []
    bucket = seen.get("duplicate_pairs")
    if answers is None or not keys or not isinstance(bucket, dict):
        return 0
    named = {f"D-{n}" for text in answers for n in PROPOSAL_RE.findall(text or "")}
    reopened = 0
    for k in keys:
        rec = bucket.get(k)
        if isinstance(rec, dict) and rec.get("proposal") not in named:
            bucket.pop(k)
            reopened += 1
    if reopened:
        print(f"[dream] note: {reopened} merge question(s) of the pass of {pending.get('generated_at')} were not in "
              "the agent's report — asked again", file=sys.stderr)
    return reopened


# ---------------------------------------------------------------------------
# The cloud judge (3.3.0, optional): what may leave, the night's pass, its files
# ---------------------------------------------------------------------------
# The rules count a pair (fact, message) as a mention when they share enough words; the judge (dream_judge.py) asks
# a decision model whether the message confirms the fact and may take the pair out of the count. Here: which pairs
# may be sent and with which text, what the night does with the verdicts, and the judge's files — read and written
# by the pass like its other state, and cleaned by the forget sweep even while the judge is off.

JudgeFiles = namedtuple("JudgeFiles", "cache journal health manifest")
# How a pass may use the judge. `live`: send what the cache does not answer and write the judge's files — a real
# night. Otherwise only the cache is read (or the recorded answers of `replay`) and nothing of the judge is written:
# a dry run, a replay, a direct call of run().
JudgeRun = namedtuple("JudgeRun", "files live deadline replay", defaults=(False, None, None))
JUDGE_FACT_MAX, JUDGE_WORDS_MAX = 400, 600
# A night that judged under half of what it could send applies no veto: a part of the pairs judged would bias the
# count towards whatever the network let through.
JUDGE_MIN_COVERAGE = 0.5
JUDGE_KEEP_DAYS = 90  # the journal of sent pairs and a review manifest
# The sections whose membership the count decides (the diff of a night with and without the vetoes).
_DIFF_SECTIONS = ("promotions", "ephemeral_events", "new_facts", "conflicts", "fact_decays", "confirm",
                  "confirm_ask", "trust_feedback")
_JUDGE = None


def judge_files():
    """The judge's files of this home (dreaming.json `state`, `$DREAM_JUDGE_CACHE` etc.)."""
    return JudgeFiles(*(_state_default(f"DREAM_JUDGE_{name.upper()}", f"judge_{name}") for name in JudgeFiles._fields))


def _load_judge(path=None):
    """dream_judge.py next to this file, loaded once — and only when the judge is on or a review command runs."""
    global _JUDGE
    if _JUDGE is None or path:
        path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "dream_judge.py")
        spec = importlib.util.spec_from_file_location("_dream_judge", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _JUDGE = mod
    return _JUDGE


def judge_permission(fact, m, js=None):
    """None when the pair (*fact*, message *m*) may be sent to the judge, else why not (plan §3). Only what the
    owner listed leaves. The message's origin must be known (its session row, session id and source) and its source
    listed. A trusted chat leaves by "trusted" or by its id, a private chat (trust_private_chats) the same way; a
    promoted chat outside the trusted list only by its own id with its store in `send_fact_stores`; a session
    without a chat only with `send_no_chat_sessions`; a chat type without a chat id never. A chat-store fact's text
    leaves only from a listed store; memory entries are never candidates."""
    js = js or SETTINGS.JUDGE
    if _extra_fact(fact):  # fail-closed: an extra source's text never leaves the machine (3.9.0)
        return "extra_source"
    store = fact.get("store")
    if store and store not in js.send_fact_stores:
        return "fact_store"
    source = str(m.get("source") or "").strip()
    if not m.get("session_found") or not str(m.get("session_id") or "").strip() or not source:
        return "origin"
    if source not in js.send_sources:
        return "source"
    cid, ctype = str(m.get("chat_id") or "").strip(), str(m.get("chat_type") or "").strip()
    named = bool(cid) and cid in js.send_from
    if m.get("own_only"):
        return None if named and store else "chat"
    if not m.get("locally_trusted"):
        return "chat"
    if cid and cid in SETTINGS.TRUSTED_CHAT_IDS:
        return None if js.send_trusted or named else "chat"
    if cid and ctype in ("dm", "private") and SETTINGS.TRUST_PRIVATE:
        return None if js.send_trusted or named else "chat"
    if not cid and not ctype and SETTINGS.TRUST_NO_CHAT:
        return None if js.send_no_chat_sessions else "chat"
    return "chat"


# What the judge's words lose besides URL_RE's links (http(s)://, www.): any other scheme (tg://, mailto:) and a bare
# host with a path — t.me/…, example.com/zapis?token=… (Codex review of 3.3.0). A bare domain without a path stays:
# it names a service and carries nothing of a link. Only the judge's copy: the rules keep counting as in 3.2.0.
JUDGE_LINK_RE = re.compile(r"(?:\b[a-z][a-z0-9+.-]*://|\bmailto:)\S+|(?<![\w@.-])(?:[\w-]+\.)+[^\W\d_]{2,}/\S*",
                           re.IGNORECASE)


def judge_texts(fact, m):
    """(fact text, words, None) as the judge receives them, or (None, None, why not). The fact as stored; the
    person's own words — the reply quote left out, a voice transcript unwrapped, links and [service brackets]
    removed (as phase 0 measured; since 3.3.0's review, links without a scheme too). Neither may hold a secret
    or an instruction, or run long."""
    text = fact.get("content") or ""
    words = JUDGE_LINK_RE.sub(" ", URL_RE.sub(" ", _own_words(m.get("content") or "")))
    words = re.sub(r"\[[^\]]*\]", " ", words)
    words = re.sub(r"\s+", " ", words).strip()
    if not words:
        return None, None, "empty"
    if classify_unsafe(text) or classify_unsafe(m.get("content")) or classify_unsafe(words):
        return None, None, "unsafe"
    if len(text) > JUDGE_FACT_MAX or len(words) > JUDGE_WORDS_MAX:
        return None, None, "length"
    return text, words, None


def _decision_diff(a, b):
    """{section: {"removed": [fact ids], "added": [fact ids]}} between the published sections of two Decisions."""
    out = {}
    for name in _DIFF_SECTIONS:
        x, y = [i["fact_id"] for i in getattr(a, name)], [i["fact_id"] for i in getattr(b, name)]
        removed, added = [i for i in x if i not in y], [i for i in y if i not in x]
        if removed or added:
            out[name] = {"removed": removed, "added": added}
    return out


def _judge_replay(path):
    """{(provider, fact, words): recorded answer} of a `--judge-replay` file (JSON lines); a broken line, or one
    whose provider, fact or words is not a text, is skipped."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and all(isinstance(rec.get(k), str) for k in ("provider", "fact", "words")):
                out[(rec["provider"], rec["fact"], rec["words"])] = rec
    return out


def _judge_pass(inputs, d, jrun, now):
    """The judge's part of a night over the pairs *d* (the rules alone) counted: which may be sent, the verdicts
    (cache, replay or live), and whether the night may apply them. Writes nothing (see _judge_write)."""
    js, J = SETTINGS.JUDGE, _load_judge()
    started = time.monotonic()
    paths = defaultdict(set)
    for path, pairs in d.counted.items():
        for p in pairs:
            paths[p].add(path)
    facts = {f["fact_id"]: f for f in inputs.facts}
    messages = {message_key(m): m for m in inputs.messages}
    # A fact forgotten since the pass loaded it is not sent; the writes look again (see _judge_write). Nor is a message
    # that says it: Hermes keeps the message, and it is evidence for another fact too (review of 2026-12-22).
    forgotten = {str(i) for i in load_forgotten()} if paths else set()
    hashes = _forgotten_hashes(inputs.facts) if paths else set()
    blocked, items = Counter(), []
    for pair in sorted(paths, key=lambda p: (str(p.fact_id), p.message_key)):
        fact, m = facts[pair.fact_id], messages[pair.message_key]
        why = judge_permission(fact, m, js)
        if why is None and str(pair.fact_id) in forgotten:
            why = "tombstone"
        if why is None and _carries_forgotten(m.get("content"), hashes):
            why = "forgotten"
        if why is None:
            text, words, why = judge_texts(fact, m)
            if why is None and _carries_forgotten(words, hashes):  # told only once the quote and the links are out
                why = "forgotten"
        if why:
            blocked[why] += 1
            continue
        items.append(J.Item(pair, tuple(sorted(paths[pair])), text, words, str(pair.fact_id)))
    replay = _judge_replay(jrun.replay) if jrun.replay else None
    try:
        cache = {}
        if jrun.files.cache:
            # Only a live night may move a broken cache aside; a dry run reads around it. A cache that cannot be
            # read at all raises, and costs the judge's night, not the dream's.
            cache = _load_state_file(jrun.files.cache) if jrun.live else _read_state_file(jrun.files.cache)[0]
        night = J.judge(items, js.providers, js.tau, js.max_attempts, js.max_cost_usd, jrun.deadline, cache, now,
                        live=jrun.live and replay is None, replay=replay)
    except Exception as exc:  # noqa: BLE001 — the judge is optional: whatever it meets must not cost the night
        # Only the type: a message may quote what came back. No verdicts, so the night is degraded below.
        print(f"[dream] warn: the cloud judge failed ({type(exc).__name__}) — no verdicts tonight, the rules "
              f"decide alone", file=sys.stderr)
        night = J.Night(verdicts={}, sends=[], attempts=0, cost_usd=0.0, cache_hits=0,
                        outcomes={p: {} for p in js.providers}, providers_off=set(),
                        stop_reason=f"error: {type(exc).__name__}", cache_updates={})
    eligible, judged = Counter(), Counter()
    for it in items:
        for path in it.paths:
            eligible[path] += 1
            judged[path] += it.pair in night.verdicts
    covered = sum(it.pair in night.verdicts for it in items)
    reason = None
    if set(js.providers) <= night.providers_off:
        reason = "every provider is off: " + ", ".join(
            f"{p} {'/'.join(o for o in night.outcomes.get(p, {}) if o != 'ok') or 'off'}" for p in js.providers)
    elif items and covered / len(items) < JUDGE_MIN_COVERAGE:
        reason = f"{covered} of {len(items)} pair(s) judged" + (f", stopped: {night.stop_reason}"
                                                                if night.stop_reason else "")
    return {"night": night, "facts": inputs.facts, "items": items, "candidates": len(paths), "blocked": blocked, "cache": cache,
            "eligible": eligible, "judged": judged, "covered": covered, "reason": reason,
            "effective": "degraded" if reason else js.mode,
            "vetoes": frozenset(p for p, v in night.verdicts.items() if v.veto), "started": started}


def _judge_stats(jn):
    """`stats.judge`: what the judge did tonight — counts, no text."""
    night = jn["night"]
    return {"mode": SETTINGS.JUDGE.mode, "effective": jn["effective"], "providers": list(SETTINGS.JUDGE.providers),
            "candidates": jn["candidates"], "eligible": len(jn["items"]),
            "blocked": dict(sorted(jn["blocked"].items())), "cache_hits": night.cache_hits,
            "sent": len({s.item.pair for s in night.sends}), "attempts": night.attempts, "outcomes": night.outcomes,
            "judged": jn["covered"], "vetoes": len(jn["vetoes"]), "uncovered": jn["candidates"] - jn["covered"],
            "coverage": {p: round(jn["judged"][p] / n, 3) for p, n in sorted(jn["eligible"].items())},
            "decisions_changed": sum(len(c["removed"]) + len(c["added"]) for c in jn["diff"].values()),
            "cost_usd": round(night.cost_usd, 6), "seconds": round(time.monotonic() - jn["started"], 2),
            "stop_reason": night.stop_reason, **({"degraded": jn["reason"]} if jn["reason"] else {})}


def _judge_line(st):
    """The judge's line of the diary and of a dry run."""
    if st.get("problem"):
        return f"Judge off: {st['problem'].split(': ', 1)[-1]}."
    tail = f" — degraded ({st['degraded']}), no veto applied" if st["effective"] == "degraded" else ""
    return (f"Judge ({st['mode']}): {st['judged']} of {st['eligible']} pair(s) judged, {st['vetoes']} veto(es), "
            f"{st['decisions_changed']} decision(s) {'would change' if st['mode'] == 'shadow' else 'changed'}; "
            f"${st['cost_usd']:.4f}{tail}.")


def _age_days(stamp, now):
    try:
        when = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (now - when).total_seconds() / 86400


def _journal_read(path):
    """The judge's journal records (JSON lines); a line cut short or broken is skipped."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("kind") in ("pair", "night"):
                    out.append(rec)
    except FileNotFoundError:
        pass
    return out


def _journal_without(records, ids, hashes=frozenset()):
    """The journal without the facts *ids*: their pairs leave, and so does a pair of another fact whose words say one
    of them (*hashes*: their preview hashes); a night record keeps its coverage and loses them."""
    out = []
    for rec in records:
        if rec.get("kind") == "pair" and _carries_forgotten(rec.get("words"), hashes):
            continue
        refs = {str(r) for r in rec.get("fact_refs") or []}
        diff = rec.get("diff") or {}
        hit = refs & ids or any(str(i) in ids for c in diff.values() for k in ("removed", "added")
                                for i in c.get(k) or [])
        if not hit:
            out.append(rec)
        elif rec.get("kind") == "night":
            kept = {}
            for name, change in diff.items():
                left = {k: [i for i in change.get(k) or [] if str(i) not in ids] for k in ("removed", "added")}
                if left["removed"] or left["added"]:
                    kept[name] = left
            out.append(dict(rec, fact_refs=sorted(refs - ids), diff=kept))
    return out


def _judge_write(files, jn, now, generated_at):
    """The judge's files after a live night, written like the pass's other state: the cache (tonight's verdicts
    added, those past their TTL dropped), the journal (tonight's sent pairs and the night appended, 90 days kept),
    the health record. A fact forgotten while the night ran is left out of all of them. Returns the health alert."""
    J, js, night = _load_judge(), SETTINGS.JUDGE, jn["night"]
    forgotten = {str(i) for i in load_forgotten()}
    alert = None
    try:
        for path in (files.cache, files.journal, files.health):
            if path:
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        if files.cache:
            merged = J.cache_merge(jn["cache"], night.cache_updates, now, forgotten)
            _write_private(files.cache, json.dumps(merged, ensure_ascii=False))
        if files.journal:
            changed = defaultdict(set)  # fact id -> the sections it moved in or out of
            for name, change in jn["diff"].items():
                for fid in change["removed"] + change["added"]:
                    changed[str(fid)].add(name)
            records = _journal_read(files.journal)
            for s in night.sends:
                v = s.verdict
                records.append({"kind": "pair", "night": generated_at, "mode": js.mode,
                                "fact_refs": [s.item.fact_ref], "pair": list(s.item.pair), "paths": list(s.item.paths),
                                "fact": s.item.fact, "words": s.item.words, "provider": s.provider,
                                "outcome": s.outcome, "veto": bool(v and v.veto),
                                **({"label": v.label, "confidence": v.confidence} if v else {}),
                                "fact_changed": sorted(changed.get(s.item.fact_ref, ()))})
            records.append({"kind": "night", "night": generated_at, "mode": js.mode, "effective": jn["effective"],
                            "fact_refs": sorted(changed),
                            "paths": {p: {"eligible": n, "judged": jn["judged"][p]}
                                      for p, n in sorted(jn["eligible"].items())},
                            "diff": jn["diff"]})
            kept = []
            for r in _journal_without(records, forgotten, _forgotten_hashes(jn.get("facts", ()))):
                age = _age_days(r.get("night"), now)
                if age is not None and age <= JUDGE_KEEP_DAYS:
                    kept.append(r)
            _write_private(files.journal, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept))
        if files.health:
            health = J.health_record(_load_state_file(files.health),
                                     now.astimezone(SETTINGS.LOCAL_TZ).date().isoformat(), jn["reason"] is not None,
                                     jn["reason"], J.night_keys(js.providers))
            alert = J.health_alert(health, now)
            _write_private(files.health, json.dumps(health, ensure_ascii=False))
    except OSError as e:
        print(f"[dream] warn: the judge's files not written: {e}", file=sys.stderr)
    _judge_expire_manifest(files.manifest, now)
    return alert


def _judge_expire_manifest(path, now):
    """A review manifest older than JUDGE_KEEP_DAYS goes: its labels never came."""
    if not path or not os.path.exists(path):
        return
    age = _age_days(_read_state_file(path)[0].get("created"), now)
    if age is not None and age > JUDGE_KEEP_DAYS:
        try:
            os.remove(path)
        except OSError as e:
            print(f"[dream] warn: old review manifest not removed: {e}", file=sys.stderr)


def _judge_off(files, now):
    """A night with the judge off: the journal of sent pairs and the health record go — nothing is being judged.
    The cache (hashes, no text) lives out its TTL; a review manifest waits for its labels."""
    for path in (files.journal, files.health):
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError as e:
                print(f"[dream] warn: {path} not removed: {e}", file=sys.stderr)
    _judge_expire_manifest(files.manifest, now)


def judge_export(out):
    """`--judge-export OUT`: a review sample of the journal — one judged pair per fact, picked at random — with only
    an id, the fact and the words in OUT. What the judge did with each (and the seed) goes to the manifest, which
    the person who labels does not get."""
    J, files = _load_judge(), judge_files()
    with _sweep_lock(HOME):
        try:
            with open(files.journal, "rb") as f:
                raw = f.read()
        except (FileNotFoundError, TypeError):
            raw = b""
        records = _journal_read(files.journal) if raw else []
        seed = int.from_bytes(os.urandom(4), "big")
        rows, entries = J.export_sample(records, seed)
        if not rows:
            print("[dream] the judge's journal holds no judged pair to review", file=sys.stderr)
            return 1
        manifest = {"version": 1, "created": _now().isoformat(timespec="seconds"), "seed": seed,
                    "journal_sha256": hashlib.sha256(raw).hexdigest(), "coverage": J.coverage_of(records),
                    "entries": entries}
        _write_private(out, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        os.makedirs(os.path.dirname(files.manifest) or ".", exist_ok=True)
        _write_private(files.manifest, json.dumps(manifest, ensure_ascii=False, indent=1))
    print(json.dumps({"sample": len(rows), "out": out}, ensure_ascii=False))
    return 0


def judge_score(labels_path):
    """`--judge-score LABELS`: the labels (JSON lines {"id", "label": S / C / U / ?}) joined with the manifest, and
    the rule's verdict on them; the manifest goes once every row is labeled."""
    J, files = _load_judge(), judge_files()
    with _sweep_lock(HOME):
        manifest = _read_state_file(files.manifest)[0] if files.manifest else {}
        entries = manifest.get("entries") or {}
        if not entries:
            print("[dream] no review manifest — run --judge-export first", file=sys.stderr)
            return 1
        labels = {}
        with open(labels_path, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("id") in entries and rec.get("label") in ("S", "C", "U", "?"):
                    labels[rec["id"]] = rec["label"]
        report = J.readiness([dict(entries[i], label=labels[i]) for i in sorted(labels)],
                             manifest.get("coverage") or {}, primary=SETTINGS.JUDGE.providers[0])
        report["unlabeled"] = sorted(set(entries) - set(labels))
        if not report["unlabeled"]:
            os.remove(files.manifest)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


# -- the fact bridge: facts waiting for the owner's approval to go to the owner's PC (holographic, bridge phase F5) ----
BRIDGE_TIMEOUT_SEC = 120
BRIDGE_REMIND_DAYS = 7  # facts still waiting are announced again after a week (3.13.1)
BRIDGE_CODES = frozenset({"bad_request", "internal_error", "store_too_new", "not_a_source", "no_plugin", "no_answer",
                          "timeout"})


def _bridge_sends(home=None):
    """Does a pair of the fact bridge send from this profile: a non-empty `send_from` of a pair under
    `plugins.hermes-memory-store.bridge_received` of config.yaml, where holographic reads its pairs
    (`received.pairs_from`, which takes `send_from or []`)? Read like the other plugin settings: PyYAML, else the
    scanner (`_scan_block`), which gives a block list (`send_from:` over `- profile`) as None — counted as sending.
    A comment, an empty list or the word elsewhere in the file sends nothing: through 3.14.0 the word in the text was
    enough, and a receiving-only install whose plugin had no bridge_endpoint.py got a `bridge_unavailable` alert, which
    wakes the agent, every night (Codex on PR #66). A block the scanner cannot read for sure keeps that old test: the
    step starts only if the word is there at all, and the plugin then answers for itself."""
    data, parsed = _hermes_config_parsed(home)
    if parsed:
        plugins = data.get("plugins")
        store = plugins.get("hermes-memory-store") if isinstance(plugins, dict) else None
        pairs = store.get("bridge_received") if isinstance(store, dict) else None
        return isinstance(pairs, dict) and any(isinstance(p, dict) and bool(p.get("send_from")) for p in pairs.values())
    text = _hermes_config_text(home) or ""
    path = _STORE + ("bridge_received",)
    names = _scan_block(text, path)
    pairs = None if names is None else [_scan_block(text, path + (name,)) for name in names]
    if pairs is None or None in pairs:
        return "send_from" in text
    return any("send_from" in p and (p["send_from"] is None or bool(p["send_from"])) for p in pairs)


def bridge_waiting(home=None):
    """(section, alert) of the fact bridge (holographic's docs/bridge.md 5.1): for each pair that sends from this
    profile (`bridge_received.<pair>.send_from` in config.yaml), how many facts of its store wait for the owner's
    decision — `[{"pair", "waiting", "batches"}]`, counts only. The plugin answers with addresses and fingerprints
    (`python -m bridge_endpoint candidates`); this pass keeps neither: the texts are loaded only when the owner asks to
    see a batch in the DM with the agent (`fact_bridge show`), so a forget at the source leaves nothing here (T-APR-09).
    No pair sends, another fact source, or `bridge.enabled: false` in dreaming.json: ([], None) — the step says
    nothing. A pair configured but the plugin not answering: an alert with a code, never the plugin's output."""
    cfg = SETTINGS.CONFIG.get("bridge") or {}
    if not isinstance(cfg, dict) or cfg.get("enabled") is False or fact_source() != "holographic":
        return [], None
    home = home or HOME
    if cfg.get("enabled") is not True and not _bridge_sends(home):
        return [], None  # no pair sends: no plugin process is started at all
    plugin = str(cfg.get("plugin_dir") or os.path.join(home, "plugins", "holographic"))
    python = str(cfg.get("python") or sys.executable)

    def unavailable(code):
        return [], {"kind": "bridge_unavailable", "code": code,
                    "message": "The fact bridge has a pair that sends from here, but its waiting facts could not be "
                               f"counted tonight ({code}). Nothing was asked about them; the next pass tries again."}

    if not os.path.isfile(os.path.join(plugin, "bridge_endpoint.py")):
        return unavailable("no_plugin")
    try:  # the plugin's own launcher: no stdin, nothing of the store but codes, counts, addresses and fingerprints
        done = subprocess.run([python, "-m", "bridge_endpoint", "candidates", "--hermes-home", str(home)], cwd=plugin,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=BRIDGE_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return unavailable("timeout")
    except OSError:
        return unavailable("no_answer")
    try:
        answer = json.loads(done.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return unavailable("no_answer")
    if not isinstance(answer, dict) or answer.get("protocol") != "bridge/1":
        return unavailable("no_answer")
    if isinstance(answer.get("error"), dict) or not isinstance(answer.get("pairs"), list):
        code = (answer.get("error") or {}).get("code") if isinstance(answer.get("error"), dict) else None
        return unavailable(code if code in BRIDGE_CODES else "no_answer")
    section, failed = [], []
    for pair in answer["pairs"]:
        if not isinstance(pair, dict) or not isinstance(pair.get("pair"), str):
            continue
        if isinstance(pair.get("error"), dict):  # one pair the plugin could not count: its alert, the others go on
            code = pair["error"].get("code")
            failed.append((pair["pair"], code if code in BRIDGE_CODES else "no_answer"))
            continue
        waiting = pair.get("pending")
        if isinstance(waiting, int) and not isinstance(waiting, bool) and waiting > 0:
            batches = pair.get("batches") if isinstance(pair.get("batches"), list) else []
            # each waiting revision as a one-way key (pair, address, fingerprint): the reminder below tells new facts
            # from ones already announced without keeping an address or a fingerprint (T-APR-09)
            keys = [hashlib.sha256("\0".join((pair["pair"], str(it[1]), str(it[2]))).encode("utf-8")).hexdigest()[:20]
                    for b in batches if isinstance(b, dict) and isinstance(b.get("items"), list)
                    for it in b["items"] if isinstance(it, list) and len(it) >= 3]
            section.append({"pair": pair["pair"], "waiting": waiting, "batches": len(batches), "_keys": keys})
    if failed:
        _, alert = unavailable(failed[0][1])
        return section, {**alert, "pairs": [name for name, _ in failed]}
    return section, None


def bridge_reminder(section, seen, now):
    """The bridge section this pass reports, and the keys it marks as announced (3.13.1). Facts waiting for the
    owner's approval are announced once; again only when a new one joins the queue or BRIDGE_REMIND_DAYS after the
    last announcement — the night before 3.13.1 woke the agent every night to say the same count. *seen* None (no
    state kept: a dry run, a pass by hand): every pass reports, as before. The marks go into this pass's `_pending`:
    a night no agent turn answered reopens them, and the next night says it again (`_revert_unacked`)."""
    keys = {k for p in section for k in p.pop("_keys", [])}
    if seen is None or not section:
        return section, []
    bucket = seen.setdefault("bridge", {})
    for k in [k for k in bucket if k not in keys]:  # answered, forgotten or changed: no longer waiting
        del bucket[k]
    last = max((_parse_iso(bucket[k]) for k in keys if k in bucket and _parse_iso(bucket[k])), default=None)
    if all(k in bucket for k in keys) and last and now - last < timedelta(days=BRIDGE_REMIND_DAYS):
        return [], []
    stamp = now.isoformat(timespec="seconds")
    for k in keys:
        bucket[k] = stamp
    return section, sorted(keys)


# -- pitfalls that wait to become notes (hermes-field-notes) ----------------------------------------------------------
NOTES_TIMEOUT_SEC = 60
NOTES_REMIND_DAYS = 7


def _stop_hermes(proc):
    """`hermes` is a launcher: killed alone, it leaves the Python it started."""
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


def note_candidates(home=None):
    """How many pitfalls the owner marked in files of their own wait for a decision (`hermes field-notes candidates`), or
    None: switched off (the default), no such command, no answer in time, or one this version does not know. Then the
    report is what it was, and nothing is said of it: the notes are not the dream's work. Only the number is taken; the
    texts may hold anything and the report may go to a group, so the agent shows them when the owner asks (SKILL 7g)."""
    cfg = SETTINGS.CONFIG.get("note_candidates")
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
        return None
    home = Path(os.path.abspath(home or HOME))
    of_profile = home.parent.name == "profiles"
    env = dict(os.environ, HERMES_HOME=str(home), PYTHONIOENCODING="utf-8")
    found = shutil.which("hermes")
    command = [found] if found else [sys.executable, "-m", "hermes_cli.main"]
    if not found:
        env["PYTHONPATH"] = str((home.parent.parent if of_profile else home) / "hermes-agent")
    if not of_profile:  # without it Hermes takes the profile chosen with `hermes profile use`
        command += ["-p", "default"]
    try:
        with tempfile.TemporaryFile() as out:  # not a pipe: a child of a stopped launcher would keep it open
            proc = subprocess.Popen([*command, "field-notes", "candidates", "--home", str(home)], env=env,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                if proc.wait(timeout=NOTES_TIMEOUT_SEC):
                    return None
            except subprocess.TimeoutExpired:
                _stop_hermes(proc)
                return None
            out.seek(0)
            lines = out.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):  # Hermes may print lines of its own before the answer
        try:
            answer = json.loads(line)
        except (ValueError, RecursionError):
            continue
        count = answer.get("candidates") if isinstance(answer, dict) and answer.get("schema_version") == 1 else None
        return count if type(count) is int and count >= 0 else None
    return None


def notes_reminder(count, seen, now):
    """(the number to say tonight, 0 for none; the marks of this pass). Said when more wait than the last time, or a week
    after it. `seen["note_candidates"]` holds one entry, {number: when it was said}; a night no agent turn answered
    loses it (`_revert_unacked`) and the next one says it again. *seen* None (no state kept): every pass says it."""
    if count is None or seen is None:
        return count or 0, []
    bucket = seen.setdefault("note_candidates", {})
    last, said = next(((int(k), _parse_iso(v)) for k, v in bucket.items() if k.isdecimal()), (0, None))
    stamp = now.isoformat(timespec="seconds")
    quiet = said is not None and count <= last and now - said < timedelta(days=NOTES_REMIND_DAYS)
    bucket.clear()
    if not count:
        return 0, []
    bucket[str(count)] = said.isoformat(timespec="seconds") if quiet else stamp  # fewer: the next one is news again
    return (0, []) if quiet else (count, [str(count)])


@_message_pass
def run(window_days, corr_days, md_decay_days, mem_md, asked_state_path=None,
        rejected_state_path=None, seen_state_path=None, snapshot_state_path=None, judge=None,
        proposals_state_path=None):
    state_db = os.path.join(HOME, "state.db")
    now = _now()
    generated_at = now.isoformat(timespec="seconds")
    seen = load_seen(seen_state_path)
    reask_md, carried_alerts = _revert_unacked(seen, state_db) if seen_state_path else (set(), [])
    for name in BUCKETS:
        seen.setdefault(name, {})
    inputs = load_inputs(window_days, corr_days, mem_md, rejected_state_path=rejected_state_path, seen=seen,
                         now=now)
    facts, memory_text, pending_writes = inputs.facts, inputs.memory_text, inputs.pending_writes
    messages = inputs.by_store[None]  # the trusted ones: shared facts, memory entries, themes
    staged_removals = _staged_removals(pending_writes)

    d = _decide(inputs)
    # The cloud judge (3.3.0): the rules' night gives the candidates; with `veto` (and a night it covered) the
    # night counted without the vetoed pairs is the one published, with `shadow` it is only compared.
    judge = judge or JudgeRun(judge_files())
    judged = None
    if SETTINGS.JUDGE.mode != "off":
        judged = _judge_pass(inputs, d, judge, now)
        vetoed = _decide(inputs, judged["vetoes"]) if judged["vetoes"] else d
        judged["diff"] = _decision_diff(d, vetoed)
        if judged["effective"] == "veto":
            d = vetoed
    elif judge.live:
        _judge_off(judge.files, now)
    suppressed, quarantined, expired, expired_ids = d.suppressed, d.quarantined, d.expired, d.expired_ids
    new_facts_window, new_facts, new_facts_dups = d.new_facts_window, d.new_facts, d.new_facts_dups
    new_facts_suppressed = d.new_facts_suppressed
    promotions, promotions_dups, ephemeral_events = d.all_promotions, d.promotions_dups, d.all_ephemeral
    promotions_suppressed, staged_suppressed = d.promotions_suppressed, d.staged_suppressed
    conflicts, conflicts_suppressed = d.all_conflicts, d.conflicts_suppressed
    decays, decays_suppressed = d.all_decays, d.decays_suppressed
    feedback, feedback_suppressed = d.trust_feedback, d.feedback_suppressed
    keywords_needed, keywords_pending, confirm = d.keywords_needed, d.keywords_pending, d.confirm
    confirm_ask = d.confirm_ask
    themes = _new_themes(messages, window_days, facts, memory_text)

    memory_sources = load_durable_memory_sources(mem_md)
    outdated = {}
    if inputs.fact_source == "holographic":
        try:
            outdated = outdated_entries(memory_sources, *closed_statements(fact_store_path()))
            if inputs.foreign_store:  # the id is another fact for the agent's tools
                for item in outdated.values():
                    del item["fact_id"]
        except sqlite3.Error as exc:
            print(f"[dream] warn: the closed versions of the fact store cannot be read: {exc}", file=sys.stderr)
    # Not called on a night without messages: every entry would be "never mentioned", and asking records it asked.
    md_dec = [] if inputs.messages_unavailable else md_decays(
        mem_md, messages, md_decay_days, asked_state_path, cap=SETTINGS.PUBLISH_CAP,
        staged_removals=staged_removals, reask=reask_md, rules=inputs.rules, outdated=outdated,
        sources=memory_sources)

    # Only published slices count as shown.
    published_promotions = promotions[:SETTINGS.PUBLISH_CAP]
    published_decays = decays[:SETTINGS.PUBLISH_CAP]
    published_conflicts = conflicts[:SETTINGS.PUBLISH_CAP]
    # Duplicates across the store (3.4.0): one question about a fact a night — a fact in tonight's promotions,
    # conflicts or relevance questions (or hidden behind one of them) is not asked about as a duplicate too.
    busy = {i for s in published_promotions + published_conflicts + published_decays
            for i in (s["fact_id"], *s.get("duplicates", ()))}
    dups = duplicate_pairs_night(inputs, d, busy, seen, proposals_state_path if seen_state_path else None, now,
                                 write=bool(seen_state_path))
    if seen_state_path:
        _mark_shown(seen, now, new_facts=new_facts + new_facts_dups, promotions=published_promotions,
                    trust_feedback=feedback, keywords_needed=keywords_needed, confirm=confirm, confirm_ask=confirm_ask,
                    fact_decays=published_decays, conflicts=published_conflicts)
    # The queue alert stamps its own cooldown into `seen`: computed before the state is written, or the stamp
    # never reached the file and the same alert woke the agent every night (Codex review of 2.7.2).
    queue_alert = pending_alert(pending_writes, seen, now) if seen_state_path else None
    # Before the state is written: an alert of tonight rides in `_pending` until an agent turn answers it.
    offloaded = []  # #73: entries a skill or a note now holds — said in the diary, never carried, never work
    loss_alerts = check_memory_loss(mem_md, snapshot_state_path, memory_text, offloaded=offloaded)
    said = {json.dumps(a, sort_keys=True, ensure_ascii=False) for a in loss_alerts}
    loss_alerts += [a for a in carried_alerts if json.dumps(a, sort_keys=True, ensure_ascii=False) not in said]
    bridge, bridge_alert = bridge_waiting()
    bridge, bridge_marked = bridge_reminder(bridge, seen if seen_state_path else None, now)
    notes, notes_marked = notes_reminder(note_candidates(), seen if seen_state_path else None, now)
    if seen_state_path:
        # What this pass is about to show, keyed for `_revert_unacked` tomorrow.
        fp = _fact_fingerprint
        seen["_pending"] = {
            "generated_at": generated_at,
            "seen": {"new_facts": [fp(s["content"]) for s in new_facts + new_facts_dups],
                     "fact_decays": [fp(s["content"]) for s in published_decays],
                     "conflicts": [fp(s["content"]) for s in published_conflicts],
                     "promotions": [fp(s["content"]) for s in published_promotions],
                     # Ride-along sections are marked even when nothing else woke the agent; without an entry
                     # here a night the gate kept shut still rested them for the whole cooldown (Codex review
                     # of 2.7.2).
                     "trust_feedback": [_feedback_key(i) for i in feedback],
                     "keywords_needed": [_feedback_key(i) for i in keywords_needed],
                     "confirm": [_feedback_key(i) for i in confirm],
                     "confirm_ask": [_feedback_key(i) for i in confirm_ask],
                     # The pairs put to the human tonight (3.4.0); the answer must name their numbers.
                     **({"duplicate_pairs": dups.pending} if dups.pending else {}),
                     # The bridge announced tonight (3.13.1): unanswered, it is announced again tomorrow.
                     **({"bridge": bridge_marked} if bridge_marked else {}),
                     **({"note_candidates": notes_marked} if notes_marked else {})},
            "asked": [d["key"] for d in md_dec if d.get("key")],
            **({"loss_alerts": loss_alerts} if loss_alerts else {}),
        }
        try:
            _write_private(seen_state_path, json.dumps(seen, ensure_ascii=False, indent=1))
        except OSError as e:
            print(f"[dream] warn: seen-state not written: {e}", file=sys.stderr)

    judge_alert, judge_stats = None, None
    if judged is not None:
        if judge.live:
            judge_alert = _judge_write(judge.files, judged, now, generated_at)
        judge_stats = _judge_stats(judged)
        print(f"[dream] {_judge_line(judge_stats)}", file=sys.stderr)
    elif SETTINGS.JUDGE.problem:
        judge_stats = {"mode": "off", "problem": SETTINGS.JUDGE.problem}

    usage = memory_usage(mem_md)
    alerts = list(loss_alerts)
    if inputs.facts_unreadable:
        alerts.append({"kind": "fact_store_unreadable", "error": inputs.facts_unreadable[:200],
                       "message": f"The fact store {fact_store_path()} could not be read tonight "
                                  f"({inputs.facts_unreadable[:200]}): no fact was promoted or asked about. The "
                                  "memory files were checked as usual. An empty or damaged file, or one of an older "
                                  "provider, needs a look; the next pass tries again."})
    if inputs.messages_unavailable:
        alerts.append({"kind": "messages_unavailable",
                       "message": "The conversations (state.db) could not be read tonight — busy or locked. Nothing "
                                  "was corroborated and no relevance question was asked; the next pass tries again."})
    if queue_alert:
        alerts.append(queue_alert)
    if judge_alert:
        alerts.append(judge_alert)
    if dups.alert:
        alerts.append(dups.alert)
    if bridge_alert:
        alerts.append(bridge_alert)
    store_note = fact_store_note()
    chat_stores = chat_stores_overview(window_days)
    diary = build_diary(window_days, len([f for f in facts if not _extra_fact(f)]), len(messages),
                        promotions, decays, themes, md_dec,
                        ephemeral_events, quarantined, len(suppressed), conflicts=published_conflicts,
                        alerts=alerts, note=store_note, chat_stores=chat_stores, judge=judge_stats,
                        infos=[o["message"] for o in offloaded])

    def _pub_near(s):
        item = _pub(s)
        near = nearest_entry(s["content"], sources=memory_sources)
        if near:
            item["nearest_entry"] = near
        return item

    for d in md_dec:
        d.pop("key", None)  # internal handle, not for the agent

    result = {
        "generated_at": generated_at,
        "window_days": window_days, "corr_window_days": corr_days, "md_decay_days": md_decay_days,
        "weights": SETTINGS.WEIGHTS,
        "gates": {"min_score": SETTINGS.MIN_SCORE, "min_mentions": SETTINGS.MIN_MENTIONS,
                  "promotion_corroboration": "2 ref_days OR min_mentions OR 3 retrievals + 1 helpful",
                  # The store's own recall floor (provider `min_trust_threshold` unless
                  # overridden here): what `trust_feedback` has to push a fact below.
                  "feedback_trust_floor": feedback_floor()},
        "stats": {"facts": len([f for f in facts if not _extra_fact(f)]),  # the shared store and chat stores
                  "new_facts_reviewed": len(new_facts),
                  # holographic >= 0.8.0: the store takes change / end / correct / forget (SKILL.md, step 7).
                  # Not when the agent's tools reach another store than the one read here.
                  "fact_history": fact_history_supported() and not inputs.foreign_store,
                  "new_facts_window": len(new_facts_window),
                  "messages_window": len(messages),
                  "promotions": len(promotions), "ephemeral_events": len(ephemeral_events),
                  "fact_decays": len(decays), "md_decays": len(md_dec), "themes": len(themes),
                  "conflicts": len(conflicts),
                  "quarantined": len(quarantined),
                  # Informational: silenced by the reject list / cooldown / expiry,
                  # or hidden behind a near-duplicate twin in the store.
                  # Not work — never in the precheck's actionable keys.
                  "rejected_suppressed": len(suppressed),
                  "new_facts_suppressed": new_facts_suppressed,
                  "promotions_suppressed": promotions_suppressed,
                  # Informational, never actionable: a staged write is the
                  # human's queue, not the agent's work.
                  "staged_suppressed": staged_suppressed,
                  "pending_writes": len(pending_writes),
                  "trust_feedback": len(feedback),
                  "trust_feedback_suppressed": feedback_suppressed,
                  # Tonight's slice and the whole backlog of facts without keywords.
                  "keywords_needed": len(keywords_needed),
                  "keywords_missing": len(keywords_pending),
                  "confirm": len(confirm),
                  "confirm_ask": len(confirm_ask),
                  "fact_decays_suppressed": decays_suppressed,
                  "conflicts_suppressed": conflicts_suppressed,
                  "expired_events": len(expired_ids),
                  "store_duplicates": len(promotions_dups) + len(new_facts_dups),
                  # Duplicates across the store (3.4.0): found, put to the human, resting (cooldown or "these
                  # are different"), left for another night — or why the search did not run.
                  **dups.stats,
                  # The fact bridge: facts that wait for the owner's approval to go to the PC. Work on its own
                  # (the pre-check wakes for it, T-APR-10); absent without a pair that sends from here.
                  **({"bridge_waiting": sum(p.get("waiting", 0) for p in bridge)} if bridge else {}),
                  "alerts": len(alerts)},
        "memory_usage": usage,
        "alerts": alerts,
        "promotions": [_pub_near(s) for s in published_promotions],
        "new_facts": [_pub_near(s) for s in new_facts],
        "ephemeral_events": [_pub(s) for s in ephemeral_events[:SETTINGS.PUBLISH_CAP]],
        # Read-only: never in `precheck.actionable_keys`, so it opens no gate.
        "expired_events": [_pub(s) for s in expired[:SETTINGS.PUBLISH_CAP]],
        # Not in `precheck.actionable_keys` by default: a trust nudge is worth
        # doing when the agent is already awake, not worth waking it for.
        "trust_feedback": feedback,
        # Not actionable either: keywords are worth adding while awake.
        "keywords_needed": keywords_needed,
        # Not actionable either: people said these again on different days.
        "confirm": confirm,
        # Not actionable either: an agent's conclusions people seem to say again, a question to the person (finding 6).
        "confirm_ask": confirm_ask,
        "fact_decays": [_pub(s) for s in decays[:SETTINGS.PUBLISH_CAP]],
        "conflicts": [dict(_pub_near(s), conflicts=s["conflicts"]) for s in published_conflicts],
        "md_decays": md_dec,
        "emerging_themes": themes[:SETTINGS.PUBLISH_CAP],
        "quarantined": [_pub_quarantined(s) for s in quarantined[:SETTINGS.PUBLISH_CAP]],
        "diary": diary,
    }
    if dups.items:
        # "Merge?" questions (3.4.0): both texts whole, the proposal number the human answers to.
        result["duplicate_pairs"] = dups.items
    if bridge:
        result["bridge"] = bridge  # counts per pair, never a text: the batch is shown in the owner's DM (SKILL 7f)
    if notes:
        result["note_candidates"] = notes  # a number; rides along, no reason to wake the agent (SKILL 7g)
    if judge_stats:
        result["stats"]["judge"] = judge_stats  # counts only; present when the judge is on (or set but broken)
    # Present only when there is something to say: a single shared store keeps the output it always had.
    if store_note:
        result["fact_store_note"] = store_note  # why the fact store cannot fill up; not work
    if offloaded:
        result["memory_offloaded"] = offloaded  # entries moved to a skill or a note (#73); not work
    if chat_stores:
        result["chat_stores"] = chat_stores  # per-chat databases: counts, which are promoted, which are missing
    extra_sources = extra_sources_report(facts, inputs.extra_unread)
    if extra_sources is not None:
        result["extra_sources"] = extra_sources  # extra fact sources (3.9.0): counts only; absent when none
    if SETTINGS.CONFIG.get("task_outcomes") is True:
        # Counts/enums only: no new copy of corrections, source text, or attempt/fact identifiers in state/diary.
        result["task_outcomes"] = memory_experience()
    return result


def _pub_quarantined(s):
    """Secrets — fact_id + reason only (content is published nowhere);
    injection — a short preview for human review in the full JSON."""
    item = {"fact_id": s["fact_id"], "reason": s["unsafe"]}
    if s["unsafe"] == "injection":
        item["preview"] = (s["content"] or "")[:60]
    return item


def _why(s):
    """Short explanation why the fact surfaced (report and debugging)."""
    m = s["meta"]
    bits = [f"score {s['score']}"]
    if m["ref_days"]:
        bits.append(f"{m['mentions']} mention(s) in {m['ref_days']} day(s)")
    if m["rc"]:
        bits.append(f"{m['rc']} retrieval(s)")
    return "; ".join(bits)


def _pub(s):
    out = _pub_fields(s)
    if s.get("duplicates"):
        out["duplicates"] = list(s["duplicates"])
    return out


def _pub_fields(s):
    out = _pub_base(s)
    if s.get("store"):
        out["store"] = s["store"]  # a chat's own database: memory tool only, never fact_store / fact_feedback
    if _extra_fact(s):
        # An extra source's fact: its label, and the memory tool only, as for a chat's database (3.9.0).
        out["source"] = s["extra_source"]
    if s.get("previously_rejected"):
        out["previously_rejected"] = s["previously_rejected"]  # ask the human again; never write it straight away
    return out


def _pub_base(s):
    return {"fact_id": s["fact_id"], "content": s["content"], "category": s["category"],
            "tags": s["tags"], "score": s["score"], "signals": s["signals"],
            "days_old": s["meta"]["days_old"], "retrieval_count": s["meta"]["rc"],
            "mentions": s["meta"]["mentions"], "ref_days": s["meta"]["ref_days"],
            "evidence": s["meta"].get("evidence", []),
            "why": _why(s),
            "in_memory": s.get("in_memory", False),
            "ephemeral": is_ephemeral_fact(s["content"]),
            "user_profile_hint": user_profile_hint(s),
            **({"origin": s["origin"]} if s.get("origin") else {})}


# ---------------------------------------------------------------------------
# Diary
# ---------------------------------------------------------------------------

REDACTED = "[redacted: the entry holds a secret — look it up in the file by index]"
ENTRY_REDACTED = "[redacted: the entry holds a secret or an instruction]"


def _safe_preview(text, n, redacted=REDACTED):
    """Preview of durable text for the prompt and the diary.

    A MEMORY.md entry can itself hold a credential (a human wrote it there).
    The pass screens facts and evidence, but "still relevant?" questions and the
    diary carried the entry verbatim — the one place where a secret from memory
    reached the prompt and then a file on disk (external review, 2026-10-07)."""
    if classify_unsafe(text):
        return redacted
    return (text or "")[:n]


def chat_stores_line(cs):
    """One line on the per-chat databases: how many, how many facts, which are promoted, which are missing."""
    rows = cs.get("stores") or []
    total = sum(r.get("facts", 0) for r in rows)
    new = sum(r.get("new", 0) for r in rows)
    promoted = [r["store"] for r in rows if r.get("promote")]
    line = (f"Chat stores ({cs.get('scope')}): {len(rows)} database(s), {total} fact(s), {new} new in the window"
            + (f"; promoted: {', '.join(promoted)}" if promoted else "; none promoted"))
    if cs.get("missing"):
        line += f"; listed but not found: {', '.join(cs['missing'])}"
    if cs.get("note"):
        line += f" — {cs['note']}"
    return line + "."


def build_diary(window, nfacts, nmsgs, promotions, decays, themes, md_dec, ephemeral_events=None,
                quarantined=None, suppressed=0, conflicts=None, alerts=None, note=None, chat_stores=None,
                judge=None, infos=None):
    ephemeral_events = ephemeral_events or []
    quarantined = quarantined or []
    conflicts = conflicts or []
    lines = [f"{SETTINGS.DIARY_HEADING} {_now().astimezone(SETTINGS.LOCAL_TZ).strftime('%Y-%m-%d')}",
             f"Theme window: {window} d · facts: {nfacts} · messages (corroboration): {nmsgs}.", ""]
    for a in alerts or []:
        lines.append(f"⚠️ {a.get('message')}")
    for i in infos or []:
        lines.append(f"ℹ️ {i}")
    if note:
        lines.append(f"ℹ️ {note}.")
    if chat_stores and chat_stores.get("stores") is not None:
        lines.append(chat_stores_line(chat_stores))
    if judge:
        lines.append(_judge_line(judge))

    def _line(p):
        if "meta" in p:
            return (f"- ({p['score']}, mentions {p['meta']['mentions']}/{p['meta']['ref_days']}d) "
                    f"{_diary_text(p['content'], 85)}{_diary_tag(p)}")
        return f"- {_diary_text(p['content'], 85)}{_diary_tag(p)}"

    if promotions:
        lines.append("**Strong signals (candidates to promote):**")
        lines.extend(_line(p) for p in promotions[:5])
    else:
        lines.append("No strong promotion candidates yet.")
    if ephemeral_events:
        lines.append("\n**Temporary events (do not promote):**")
        lines.extend(_line(p) for p in ephemeral_events[:5])
    if conflicts:
        lines.append(f"\n**Possible updates of existing entries ({len(conflicts)}):** "
                     + "; ".join(_diary_text(c["content"], 45) + _diary_tag(c) for c in conflicts[:3]))
    if themes:
        lines.append("\n**Emerging themes:** " + ", ".join(f"{t['theme']}×{t['mentions']}" for t in themes[:8]))
    if md_dec:
        outdated = [d for d in md_dec if d.get("outdated")]
        silent = [d for d in md_dec if not d.get("outdated")]
        if outdated:
            lines.append(f"\n**Memory entries that say what the store has closed ({len(outdated)}):** "
                         + "; ".join(_diary_text(d["entry"], 45) + _diary_tag(d) for d in outdated[:3]))
        if silent:
            lines.append(f"\n**MEMORY.md entries not surfaced for long ({len(silent)}):** "
                         + "; ".join(d["entry"][:45] for d in silent[:3]))
    if decays:
        lines.append(f"\n**Facts never used ({len(decays)}):** "
                     + "; ".join(_diary_text(d["content"], 45) + _diary_tag(d) for d in decays[:3]))
    if quarantined:
        reasons = ", ".join(sorted({q["unsafe"] for q in quarantined}))
        lines.append(f"\n**Quarantined (not promoted): {len(quarantined)}** — {reasons}.")
    if suppressed:
        lines.append(f"\n**Rejected earlier — not asking again: {suppressed}.**")
    lines.append("")
    return "\n".join(lines)


def _owner_of(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_uid, st.st_gid)


def _preserve_owner(path, owner):
    """Keep a state file owned by whoever owned it (or owns its directory).

    A Docker install runs the gateway under its own uid, while a hand run comes
    through `docker exec` as root: the file is then root-owned 0600 and the
    gateway's own pass reads it as missing — silently (the same trap the core
    guards against in cron/jobs.py:_preserve_file_ownership). POSIX only, and
    only when we really are root."""
    if os.name != "posix" or owner is None:
        return
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0 or owner == (0, 0):
        return
    try:
        os.chown(path, owner[0], owner[1])
    except OSError as exc:
        print(f"[dream] warn: owner of {path} not restored: {exc}", file=sys.stderr)


def _write_private(path, text, append=False):
    """Dream files contain private facts — create with mode 0600.

    `os.open(..., 0o600)` applies the mode only on CREATION, so a diary created
    earlier kept 0644 (live case). chmod is enforced explicitly.

    A whole-file write goes to a temporary file beside the target and is renamed over it: truncating in place left
    an empty or half-written file when the gate's timeout killed the pass or the disk filled up, and the next reader
    took it for "no state" — every rejection and cooldown gone, silently (review of 2.9.8; `dream-reject.save_state`
    has done this since 2.7.2). A symlinked target is written through, not replaced. Appends stay appends."""
    path = os.path.realpath(path)
    # A home without cache/ (a hand run before the gates made it) kept no state at all, three warnings aside.
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    owner = _owner_of(path) or _owner_of(os.path.dirname(path) or ".")
    if append:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(text)
    else:
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    try:
        os.chmod(path, 0o600)
    except OSError as exc:
        if os.name == "posix":  # elsewhere there is no mode to set; on POSIX a file of facts stays readable
            print(f"[dream] warn: {path} not made private (0600): {exc}", file=sys.stderr)
    _preserve_owner(path, owner)


CORRUPT_MARK = ".corrupt-"


def _read_state_file(path):
    """(dict, why) of one of the dream's own state files, touching nothing: ({}, None) when there is none or it is
    fine and empty, ({}, why) when it is there but broken — `why` says how. For a reader without the state lock
    (`dream-reject.py --list`): moving a file aside there raced a locked writer — the reader saw a broken list, a
    writer put a good one in its place, and the reader moved the good one away (Codex review of the 2.9.9 changes).

    A file that is there but cannot be read at all (permissions) raises OSError: read as {} it was "no state", and
    the next write of the pass or of `dream-reject.py` replaced every rejection and cooldown in it (review of
    3.3.1). Nothing can be done with it but fixing the permissions, and only a human can."""
    if not path:
        return {}, None
    try:
        # -sig: a BOM (PowerShell 5, a Windows editor) is not a broken file — read as one, the snapshot went aside
        # and the loss guard ran without its baseline (review of 3.8.4)
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        return {}, None
    except UnicodeDecodeError as exc:
        return {}, f"not UTF-8 ({exc.reason})"
    except OSError as exc:
        raise OSError(f"state file {path} cannot be read ({exc}) — nothing was written over it; "
                      f"fix its permissions") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        return {}, f"not valid JSON ({exc})"
    if not isinstance(data, dict):
        return {}, f"not a JSON object (a {type(data).__name__})"
    return data, None


def _load_state_file(path):
    """One of the dream's own state files (reject list, cooldowns, questions, snapshot, sweep state, diary index,
    extraction cursor, last payload) as a dict; {} when there is none — a fresh install. Only for the holder of the
    state lock, or the only writer of the file (the extraction cursor); others read with `_read_state_file`.

    A file that is there but is not a JSON object is not "no state": read as {} it erased every rejection and
    cooldown without a word, and the next write buried the evidence (review of 2.9.8). It is moved aside to
    `<file>.corrupt-<UTC time>` with a warning, and the pass runs without it. Such a copy may hold a fact's text:
    `forget_sweep` cleans them like the files they came from. A file that cannot be read at all (permissions)
    raises OSError and is left where it is (`_read_state_file`)."""
    data, why = _read_state_file(path)
    if why is None:
        return data
    aside = f"{path}{CORRUPT_MARK}{_now().strftime('%Y%m%dT%H%M%SZ')}"
    try:
        os.replace(path, aside)
        print(f"[dream] warn: state file {path} is {why} — moved to {aside}; running without it", file=sys.stderr)
    except OSError as exc:
        print(f"[dream] warn: state file {path} is {why} and could not be moved aside ({exc}) — running without "
              f"it; the next write replaces it", file=sys.stderr)
    return {}


def rotate_diary(path, keep=None):
    """Keep the last `keep` sections in the diary, move the rest to *.archive.md.
    Nothing is deleted; the diary is not loaded into the prompt, so this is
    hygiene, not token economy."""
    keep = SETTINGS.DIARY_KEEP_SECTIONS if keep is None else keep
    if keep <= 0:
        return False
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return False
    starts = [m.start() for m in SETTINGS.DIARY_SECTION_RE.finditer(text)]
    if len(starts) <= keep:
        return False
    cut = starts[len(starts) - keep]
    # A rotation cut between the two writes below left those sections in both files, and the next one appended them
    # to the archive again (review of 2026-11-17): the sections the archive already ends with are not appended twice.
    # A section's heading carries its date, and the diary writes a day's section once.
    try:
        with open(path + ".archive.md", encoding="utf-8") as f:
            archived = f.read()
    except OSError:
        archived = ""
    done = next((b for b in sorted({s for s in starts if 0 < s <= cut} | {cut}, reverse=True)
                 if archived.endswith(text[:b])), 0)
    if cut > done:
        _write_private(path + ".archive.md", text[done:cut], append=True)
    _write_private(path, text[cut:])
    print(f"[dream] diary: {len(starts) - keep} old section(s) moved to the archive",
          file=sys.stderr)
    return True


def _ensure_private(path):
    """Enforce 0600 on an already existing file (see _write_private)."""
    try:
        if os.path.exists(path) and (os.stat(path).st_mode & 0o777) != 0o600:
            os.chmod(path, 0o600)
    except OSError:
        pass


def append_diary(path, diary):
    """Idempotent: the section «<heading> YYYY-MM-DD» is appended once per day."""
    header = (diary.splitlines() or [""])[0].strip()
    _ensure_private(path)
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except OSError:
        existing = ""
    if header and header in existing:
        print(f"[dream] diary: section «{header}» already present — skipped", file=sys.stderr)
        return False
    _write_private(path, diary + "\n", append=True)
    rotate_diary(path)
    return True


# ---------------------------------------------------------------------------
# Forgotten facts (holographic >= 0.8.0)
# ---------------------------------------------------------------------------
# `fact_store forget` deletes a fact from the store for good and leaves a
# tombstone in its `forgotten` table: the id, never the text. The copies this
# skill made are this skill's to clean, by that id: the last payload
# (cache/dream.json), the reject list, the "already shown" state, the diary and
# its archive, and the logs of the dream cron jobs (they hold the payload).
# Diary lines written since 2.4.0 end with "[#<fact_id>]"; older ones carry no
# id and are found through the diary index — hashes of the previews the diary
# writes, kept for every fact while it still exists (the text is gone after the
# forget, so the index is built ahead of time, on every pass and every sweep).

DIARY_TAG_RE = re.compile(r"\s*\[#(" + _FACT_ID + r")\]")
DREAM_JOB_SCRIPTS = ("dream-precheck.py", "dream-extract-precheck.py")


def _diary_tag(item):
    fact_id = item.get("fact_id")
    return f" [#{fact_id}]" if isinstance(fact_id, int) or FACT_ID_RE.fullmatch(str(fact_id or "")) else ""


def _diary_text(text, n):
    """What the diary writes for a fact since 2.4.0: one line, and "; " only ever between list items (a fact's own
    "; " would make the item boundary ambiguous for the sweep)."""
    return " ".join((text or "")[:n].split()).replace("; ", ", ")


def _preview_hash(text):
    return hashlib.sha256(_fold(text or "").strip().encode("utf-8")).hexdigest()[:20]


def _preview_hashes(content):
    """Hashes of every form the diary has written a fact in: an 85-character line, a 45-character list item, as
    is (before 2.4.0, where a newline in the text broke the line: also its first line) and as `_diary_text` — and
    the preview a memory-loss alert names a lost entry by (`_entry_sig`), for a fact that was such an entry."""
    forms = set()
    for n in (85, 45):
        raw = (content or "")[:n]
        forms |= {raw, raw.split("\n", 1)[0], _diary_text(content, n)}
    forms.add(re.sub(r"\s+", " ", content or "").strip()[:ENTRY_PREVIEW_CHARS])
    return sorted({_preview_hash(f) for f in forms if f.strip()})


def load_forgotten(db=None, errors=None):
    """{fact_id: forgotten_at} from the store's tombstones; {} when the source is not holographic, the store
    is missing, or the provider is older than 0.8.0 (no `forgotten` table)."""
    if fact_source() != "holographic" and not db:
        return {}
    path = db or fact_store_path()
    if not path:  # the store's settings cannot be read for sure: not "nothing was forgotten" either
        msg = "plugins.hermes-memory-store of config.yaml cannot be read for sure — tombstones not read"
        if errors is not None:
            errors.append(msg)
        else:
            print(f"[dream] warn: {msg}", file=sys.stderr)
    try:
        out = _tombstones(path)
    except sqlite3.Error as exc:
        # Unreadable is not "nothing was forgotten": the gate used to exit clean and silent while the copies
        # stayed (Codex review of 2.7.2). Reported like a chat store's error; the next run tries again.
        out = {}
        if errors is not None:
            errors.append(f"{path}: {exc}")
        else:
            print(f"[dream] warn: tombstones of the fact store unreadable: {exc}", file=sys.stderr)
    if not db:  # and those of the chat stores promoted now or before, as "<key>#<id>"
        stores = list_chat_stores()
        for key in sorted(sweep_stores() & set(stores)):
            try:
                out.update({f"{key}#{i}": at for i, at in _tombstones(stores[key]).items()})
            except sqlite3.Error as exc:  # one chat's database must not stop the others' sweep
                if errors is not None:
                    errors.append(f"{stores[key]}: {exc}")
                else:
                    print(f"[dream] warn: tombstones of chat store {key} unreadable: {exc}", file=sys.stderr)
    return out


def sweep_stores():
    """Chat stores whose tombstones are read: the ones promoted now and every one promoted before — a fact copied
    while its chat was listed must still be swept after the chat leaves the list (review 2026-10-13)."""
    keys = set(chat_stores_settings()[1])
    path = _state_default("DREAM_FORGET_STATE", "forget_sweep")
    if path:
        keys |= set(_read_state_file(path)[0].get("stores") or [])  # a reader: never moves a file
    return keys


def _tombstones(path):
    """{fact_id: forgotten_at} of one holographic database ({} without one or without the table). An unreadable
    database raises sqlite3.Error — the caller decides; a chat store's error is not "nothing was forgotten"."""
    if not path or not os.path.exists(path):
        return {}
    c = _conn(path)
    try:
        if not c.execute("select 1 from sqlite_master where type='table' and name='forgotten'").fetchone():
            return {}
        return {int(r[0]): str(r[1]) for r in c.execute("select fact_id, forgotten_at from forgotten")}
    finally:
        c.close()


def fact_history_supported(db=None):
    """True when the store keeps fact history (holographic >= 0.8.0: change / end / correct / forget)."""
    path = db or (fact_store_path() if fact_source() == "holographic" else None)
    if not path or not os.path.exists(path):
        return False
    c = _conn(path)
    try:
        if not c.execute("select 1 from sqlite_master where type='table' and name='meta'").fetchone():
            return False
        # The marker is written in the same transaction that versions every fact; the tables exist a moment earlier.
        return bool(c.execute("select 1 from meta where key = 'history_schema'").fetchone())
    except sqlite3.Error:
        return False
    finally:
        c.close()


def update_diary_index(path, facts):
    """Add the preview hashes of every current fact (and the fingerprint the reject list and the cooldowns
    key on). Hashes accumulate per id: a fact that changed keeps the hashes of its older texts, whose lines
    are still in the diary. Returns True when the file changed."""
    if not path:
        return False
    index = _load_state_file(path)
    changed = False
    for f in facts:
        fid = str(f.get("fact_id"))
        if not FACT_ID_RE.fullmatch(fid) or not f.get("content"):
            continue
        entry = index.setdefault(fid, {"previews": [], "fingerprints": []})
        previews = sorted(set(entry.get("previews") or []) | set(_preview_hashes(f["content"])))
        fingerprints = sorted(set(entry.get("fingerprints") or []) | {_fact_fingerprint(f["content"])})
        if previews != entry.get("previews") or fingerprints != entry.get("fingerprints"):
            entry["previews"], entry["fingerprints"] = previews, fingerprints
            changed = True
    if changed:
        _write_private(path, json.dumps(index, ensure_ascii=False))
    return changed


def _strip_tags(text):
    return DIARY_TAG_RE.sub("", text).strip()


_DIARY_ITEM_RE = re.compile(r"^- (?:\([^)]*mentions [^)]*\) )?(.*)$")
# A line the diary writes itself; anything else right after a removed item is the rest of a fact text that
# contained a newline (before 2.4.0) and goes with it.
_DIARY_OWN_LINE_RE = re.compile(r"^(?:- |\*\*|#|⚠️|Theme window|No strong|\s*$)")


def scrub_diary_text(text, fact_ids, index):
    """The diary without the lines (or list items) of *fact_ids*: by the "[#id]" tag, or by the preview
    hashes of the index for lines written before the tags. Returns (text, removed)."""
    ids = {str(i) for i in fact_ids}
    hashes = {h for i in ids for h in (index.get(i) or {}).get("previews", [])}

    def gone(item):
        tags = set(DIARY_TAG_RE.findall(item))
        return bool(tags & ids) or (not tags and _preview_hash(_strip_tags(item)) in hashes)

    out, removed, continuation = [], 0, False
    for line in text.split("\n"):
        if continuation and not _DIARY_OWN_LINE_RE.match(line):
            continue
        continuation = False
        item = _DIARY_ITEM_RE.match(line)
        if item and gone(item.group(1)):
            removed += 1
            continuation = not DIARY_TAG_RE.search(line)  # tagged lines (2.4.0+) are always one line
            continue
        if line.startswith("**") and ":** " in line:
            head, rest = line.split(":** ", 1)
            parts = rest.split("; ")
            drop = {i for i, p in enumerate(parts) if gone(p)}
            for i in range(len(parts)):  # untagged legacy items whose own text contained "; "
                for j in range(i + 2, len(parts) + 1):
                    joined = "; ".join(parts[i:j])
                    if not DIARY_TAG_RE.search(joined) and _preview_hash(joined) in hashes:
                        drop.update(range(i, j))
            if drop:
                removed += len(drop)
                kept = [p for i, p in enumerate(parts) if i not in drop]
                if not kept:
                    continue
                line = f"{head}:** " + "; ".join(kept)
        out.append(line)
    return "\n".join(out), removed


def _drop_fact_items(node, ids):
    """Remove every dict carrying one of *ids* as `fact_id` from the lists of a JSON payload."""
    removed = 0
    if isinstance(node, dict):
        for value in node.values():
            removed += _drop_fact_items(value, ids)
    elif isinstance(node, list):
        keep = []
        for item in node:
            if isinstance(item, dict) and str(item.get("fact_id")) in ids:
                removed += 1
                continue
            # A "merge?" pair (3.4.0) goes whole with either of its facts: half a pair is no question.
            if isinstance(item, dict) and any(isinstance(item.get(side), dict)
                                              and str(item[side].get("fact_id")) in ids for side in ("keep", "copy")):
                removed += 1
                continue
            if isinstance(item, dict) and isinstance(item.get("duplicates"), list):
                twins = [d for d in item["duplicates"] if str(d) not in ids]
                removed += len(item["duplicates"]) - len(twins)
                item["duplicates"] = twins
            removed += _drop_fact_items(item, ids)
            keep.append(item)
        node[:] = keep
    return removed


def _scrub_strings(node, ids, index):
    """The diary text a payload carries (`diary`): the same line rules as the diary file. Other strings are not
    diary text (a kept fact's own words may look like a diary line) and are left alone; facts leave a payload
    with their item (`_drop_fact_items`)."""
    if not isinstance(node, dict) or not isinstance(node.get("diary"), str):
        return 0
    cleaned, removed = scrub_diary_text(node["diary"], ids, index)
    if removed:
        node["diary"] = cleaned
    return removed


FORGOTTEN_COPY = "[removed: a forgotten fact]"
_COPY_PIECE_RE = re.compile(r"\n|(?<=[.!?;])\s+")


def _carries_forgotten(text, hashes, whole=True):
    """True when *text* holds a forgotten fact verbatim — as a whole, as a line or as a sentence (with *whole*
    false: as a line or a sentence of more text). Only the preview hashes are left of its text, so a reworded copy
    is not found; a memory entry written from the fact and an `existing_facts` line of the extraction pass are
    verbatim. A full stop is not a rewording: a person ends the sentence with one, the fact is stored without."""
    if not hashes or not isinstance(text, str) or not text.strip():
        return False
    own = text.strip().lstrip("§").strip()
    for piece in {text, *_COPY_PIECE_RE.split(text)}:
        piece = piece.strip().lstrip("§").strip()
        if not piece or (piece == own and not whole):
            continue
        bare = piece.rstrip(".!?;…")
        if any(hashes & {_preview_hash(p[:85]), _preview_hash(_diary_text(p, 85))}
               for p in {piece, bare, bare + "."} if p != "."):
            return True
    return False


def _is_forgotten_item(item, hashes, fingerprints):
    """A payload item (it has `content`) that IS a forgotten fact. Its full fingerprint decides: two facts may
    share their first 85 characters — all the preview hashes keep — and differ in the end ("…to Telegram" /
    "…by email"; Codex review of 2.7.5). A text no longer than a preview is matched by its hashes when one of its
    lines or sentences is a forgotten fact, and so is every item while no fingerprint was recorded (tombstones swept
    before 2.4). The item's whole text matching a hash does not override its own fingerprint: it is then how a longer
    forgotten fact begins (its first 45, 60 or 85 characters or its first line), and the item is another fact still
    alive (Codex review of PR #35: with the 60-character preview of 3.8.8 a live fact of 60 characters went)."""
    content = item.get("content")
    if not isinstance(content, str):
        return False
    if (item.get("fingerprint") or _fact_fingerprint(content)) in fingerprints:
        return True
    if not fingerprints:
        return _carries_forgotten(content, hashes)
    return len(content.strip()) <= 85 and _carries_forgotten(content, hashes, whole=False)


def _scrub_copies(node, hashes, fingerprints=frozenset(), _item=False):
    """Copies of forgotten facts that ride WITHOUT their fact_id — a memory entry shown as another candidate's
    `nearest_entry`, a "still relevant?" entry, a conflict's entry, a bare string in a list. `_drop_fact_items`
    only knew items by id, and these stayed in the payload (Codex review of 2.7.2). A `nearest_entry` goes as a
    whole: its anchor without the text is a blind replace. A kept item's own `content` is its fact, already
    judged by `_is_forgotten_item`."""
    removed = 0
    if isinstance(node, dict) and isinstance(node.get("entries"), list) and isinstance(node.get("message"), str):
        # A memory-loss alert names the lost entries by a preview, in `entries` and again inside `message`, which
        # reads as no sentence of the fact: the preview is cut out of it by its own text (review of PR #34).
        for i, entry in enumerate(node["entries"]):
            if isinstance(entry, str) and entry != FORGOTTEN_COPY and _carries_forgotten(entry, hashes):
                node["message"] = node["message"].replace(entry, FORGOTTEN_COPY)
                node["entries"][i] = FORGOTTEN_COPY
                removed += 1
    if isinstance(node, dict):
        for key, value in list(node.items()):
            if key == "diary" or (_item and key == "content"):
                continue  # line rules of its own (_scrub_strings); a kept fact's own text
            if isinstance(value, str):
                if value != FORGOTTEN_COPY and _carries_forgotten(value, hashes):
                    node[key] = FORGOTTEN_COPY
                    removed += 1
            elif key == "nearest_entry" and isinstance(value, dict) and any(
                    _carries_forgotten(v, hashes) for v in value.values()):
                node[key] = {"entry": FORGOTTEN_COPY, "replace_unsafe": True}
                removed += 1
            else:
                removed += _scrub_copies(value, hashes, fingerprints)
    elif isinstance(node, list):
        keep = []
        for value in node:
            if isinstance(value, str):
                if value != FORGOTTEN_COPY and _carries_forgotten(value, hashes):
                    value = FORGOTTEN_COPY
                    removed += 1
            elif isinstance(value, dict) and _is_forgotten_item(value, hashes, fingerprints):
                # An item whose own text is the forgotten fact goes with it: a placeholder left in
                # `promotions` kept the gate open and offered "[removed: …]" for memory (review of 2.7.4).
                removed += 1
                continue
            elif (isinstance(value, dict)
                  and all(isinstance(value.get(s), dict) and "fact_id" in value[s] for s in ("keep", "copy"))):
                # A "merge?" pair (3.4.0): each side IS a fact item, judged by its full fingerprint, not its first 85
                # characters — two live facts sharing a prefix with an earlier forgotten one stay (review of 3.9.4).
                if any(_is_forgotten_item(value[s], hashes, fingerprints) for s in ("keep", "copy")):
                    removed += 1
                    continue
                for k, v in list(value.items()):
                    if k in ("keep", "copy"):
                        removed += _scrub_copies(v, hashes, fingerprints, _item=True)
                    elif isinstance(v, (dict, list)):
                        removed += _scrub_copies(v, hashes, fingerprints)
            else:
                removed += _scrub_copies(value, hashes, fingerprints,
                                         isinstance(value, dict) and isinstance(value.get("content"), str))
            keep.append(value)
        node[:] = keep
    return removed


def _preview_set(index):
    return {h for rec in index.values() for h in (rec or {}).get("previews", [])}


def _forgotten_hashes(facts=()):
    """The preview hashes of every fact forgotten so far: those the forget sweep keeps, and those forgotten since it ran,
    by the diary index and by the texts the pass itself had loaded (*facts*)."""
    tombstones = load_forgotten()
    swept = _load_state_file(_state_default("DREAM_FORGET_STATE", "forget_sweep")).get("swept")
    ids = {str(i) for i in tombstones} | set(swept if isinstance(swept, dict) else ())
    if not ids:
        return set()
    index = forgotten_diary_index(ids)
    for f in facts:
        if (rec := index.get(str(f["fact_id"]))) is not None:
            rec["previews"] = sorted({*rec["previews"], *_preview_hashes(f["content"])})
            rec["fingerprints"] = sorted({*rec["fingerprints"], _fact_fingerprint(f["content"])})
    return _preview_set(_still_forgotten(index, _live_facts(), tombstones))


def _fingerprint_set(index):
    return {fp for rec in index.values() for fp in (rec or {}).get("fingerprints", [])}


def _live_facts(db=None, home=None):
    """The facts the stores hold now, those with a tombstone left out. A store that cannot be read gives none, with a
    warning: the diary index keeps what it has, and a forgotten text is then nobody's."""
    facts = []
    store = db or (fact_store_path() if fact_source() == "holographic" else None)
    if store and os.path.exists(store):
        try:
            facts += _load_holographic(store)
        except (sqlite3.Error, OSError) as exc:
            print(f"[dream] warn: diary index not updated for the shared store: {exc}", file=sys.stderr)
    if not db:
        facts += load_chat_facts(home)  # indexed even without a shared store (scope chat may have none)
        facts += load_extra_facts()  # the sweep must find an extra source's fact too (3.9.0)
    return facts


def _still_forgotten(index, facts, tombstones):
    """*index* ({fact_id: {"previews", "fingerprints"}} of forgotten facts) without the hashes of a text that a live fact
    of the same store holds now. "Forget it", then "do remember it": the store gives the text a new id, and by the
    hashes of the old one it left every result, with its marks and rejections, for good (review of 2026-12-22). Copies
    under the forgotten id still go by the id. "Again" is after the forget (*tombstones*: {fact_id: forgotten_at}): a twin
    that was in the store all along, in other letter case, was not asked for. Only that text is let through: the other texts the forgotten fact had
    stay hidden, and when one of them may begin as the live text does (the previews are cut at 85 characters, or are a
    first line) the previews stay as they are — a copy of the live text without an id is then removed too."""
    live, gone = defaultdict(list), {str(i): _parse_ts(at) for i, at in tombstones.items()}
    for f in facts:
        if str(f["fact_id"]) in index:
            continue  # forgotten since the facts were read
        live[(str(f["fact_id"]).rpartition("#")[0], _fact_fingerprint(f["content"]))].append((f["content"], _stated_at(f)))
    out = {}
    for i, rec in index.items():
        rec = rec or {}
        previews, fingerprints = set(rec.get("previews") or []), set(rec.get("fingerprints") or [])
        store, at = str(i).rpartition("#")[0], gone.get(str(i))
        again = {fp: texts for fp in fingerprints if (texts := {
            text for text, stated in live.get((store, fp), ()) if at is None or stated is None or stated >= at})}
        for text in set().union(*again.values()):
            if fingerprints == again.keys() or (len(text) <= 85 and "\n" not in text):
                previews -= set(_preview_hashes(text))
        out[i] = {"previews": sorted(previews), "fingerprints": sorted(fingerprints - again.keys())}
    return out


def scrub_result(result):
    """A pass's result without facts forgotten while it ran (it loaded them before the forget): before it is
    published, not after."""
    tombstones = load_forgotten()
    ids = {str(i) for i in tombstones}
    if not ids:
        return 0
    index = _still_forgotten(forgotten_diary_index(ids), _live_facts(), tombstones)
    return _keeping_counts(result, lambda: _drop_fact_items(result, ids) + _scrub_strings(result, ids, index)
                           + _scrub_copies(result, _preview_set(index), _fingerprint_set(index)))


# The lists of a pass's output whose counts open the wake gate (`precheck.actionable_keys`): list -> its count.
_GATE_COUNTS = (("new_facts", "new_facts_reviewed"), ("promotions", "promotions"), ("fact_decays", "fact_decays"),
                ("conflicts", "conflicts"), ("quarantined", "quarantined"),
                ("duplicate_pairs", "duplicate_pairs_published"))


def _keeping_counts(payload, scrub):
    """*scrub* (it removes forgotten facts from *payload*), then the gate's counts made to agree with what is left:
    counted before the scrub, they woke the agent for items no longer there (#54: "1 pair published", none in the
    payload). A count larger than its list (candidates past the publish cap) loses only the items the scrub took; a
    list left empty counts 0 — tonight there is nothing in it to show. Returns what *scrub* returned."""
    before = {name: len(payload[name]) for name, _ in _GATE_COUNTS if isinstance(payload.get(name), list)}
    removed = scrub()
    stats = payload.get("stats")
    if isinstance(stats, dict):
        for name, key in _GATE_COUNTS:
            left, count = payload.get(name), stats.get(key)
            if name in before and isinstance(left, list) and type(count) is int:
                stats[key] = max(len(left), count - (before[name] - len(left))) if left else 0
    return removed


def _dream_job_dirs(home, errors):
    """Output folders of the cron jobs that run the dream gates (their logs hold the payload). Hermes' own
    `cron/jobs.json` is read as is, never moved aside. No file: no cron jobs. A file that cannot be read, or is not
    `{"jobs": [...]}`, goes to `errors`: read as "no jobs", the logs were never looked at and a forgotten fact stayed
    in them while the sweep reported success (review of 3.3.1)."""
    path = os.path.join(home, "cron", "jobs.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        errors.append(f"{path}: cannot be read ({exc}) — the dream's cron logs were not checked")
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        errors.append(f"{path}: no list of jobs in it — the dream's cron logs were not checked")
        return []
    out = []
    for job in jobs:
        job = job if isinstance(job, dict) else {}
        script = os.path.basename(str(job.get("script") or ""))
        if script in DREAM_JOB_SCRIPTS and job.get("id"):
            out.append(os.path.join(home, "cron", "output", str(job["id"])))
    return out


# From every quote on, not from one string's end to the next one's start: a log is a prompt with JSON in it, and a stray
# quote before the JSON turned its strings inside out. No minimum length: a forgotten fact may be three short words
# (review of 2026-12-22). Not from an escaped quote: JSON kept inside a JSON string has thousands, and each read on to
# the end of the outer one.
_JSON_STRING_RE = re.compile(r'(?<!\\)"(?=((?:[^"\\\n]|\\.)+)")')


def _json_string(literal):
    try:
        return json.loads(f'"{literal}"')
    except ValueError:
        return literal


@contextlib.contextmanager
def _sweep_lock(home, wait=True):
    """One writer of the dream's state at a time: the nightly pass and the forget gate both rewrite it. A lock
    on cache/dream-state.lock (flock; on Windows its first byte), which the system lets go when the process dies. Yields whether the lock is held:
    with `wait=False` a held lock is not waited for (the gate runs under a timeout, and the pass that holds the
    lock sweeps before it starts and scrubs its output after — nothing is left for the gate)."""
    path = os.path.join(home, "cache", "dream-state.lock")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as handle:
        if os.name == "nt":
            import msvcrt
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except PermissionError:  # held; the waiting mode of `locking` gives up after ten seconds
                    if not wait:
                        yield False
                        return
                    time.sleep(0.1)
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return
        import fcntl
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except (BlockingIOError, PermissionError):
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def forget_sweep(db=None, home=None):
    """Clean this skill's copies of facts the store has forgotten (see the section comment). Every run looks for
    every tombstone again, so a copy written back by a pass that loaded the fact before it was forgotten, or a
    file that could not be removed last time, is caught on the next run; with nothing left the run changes
    nothing. Also refreshes the diary index from the current facts, so a fact forgotten later can still be found
    in old lines. `errors` lists what could not be cleaned (the gate then fails and is retried)."""
    home = home or HOME
    index_path = _state_default("DREAM_DIARY_INDEX", "diary_index")
    state_path = _state_default("DREAM_FORGET_STATE", "forget_sweep")
    state = _load_state_file(state_path)
    # Chat stores promoted now join the remembered ones before anything else, and the record is saved at once:
    # their facts may already be in the payload, and the run may end early below.
    promoted = sorted(set(state.get("stores") or []) | chat_stores_settings()[1])
    if state_path and promoted != sorted(state.get("stores") or []):
        state["stores"] = promoted
        os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
        _write_private(state_path, json.dumps(state, ensure_ascii=False))
    state_before = json.dumps(state, sort_keys=True)
    store_errors = []
    tombstones = load_forgotten(db, errors=store_errors)
    facts = _live_facts(db, home)
    if facts:
        try:
            update_diary_index(index_path, facts)
        except OSError as exc:
            print(f"[dream] warn: diary index not updated: {exc}", file=sys.stderr)
    done = state.setdefault("swept", {})
    new = sorted(str(i) for i in tombstones if str(i) not in done)
    summary = {"tombstones": len(tombstones), "swept": len(new), "payload": 0, "rejected": 0, "seen": 0,
               "proposals": 0, "judge": 0, "snapshot": 0, "diary_lines": 0, "cron_logs": 0, "corrupt_copies": 0,
               "apply": 0,
               "errors": store_errors}
    summary["leftovers"] = _sweep_leftovers(home, store_errors)  # whether or not anything was forgotten
    if not tombstones:
        return summary
    ids = {str(i) for i in tombstones}
    live = _load_state_file(index_path)
    # A copy merged into another left the live index; its hashes wait in `merged` (merge_sweep).
    merged = state.get("merged") if isinstance(state.get("merged"), dict) else {}
    known = {i: {kind: sorted({h for part in (done, live, merged) for h in (part.get(i) or {}).get(kind) or []})
                 for kind in ("previews", "fingerprints")} for i in ids}
    index = _still_forgotten(known, facts, tombstones)
    fingerprints = _fingerprint_set(index)

    # Each copy in turn, in this order: the night's payload, the reject list, the cooldowns, the diary, the logs, and
    # last the broken state files set aside — the loads above may have just set one aside.
    summary["payload"] = _sweep_payload(home, ids, index, fingerprints)
    summary["rejected"] = _sweep_rejected(ids, fingerprints)
    summary["seen"] = _sweep_seen(ids, fingerprints, hashes=_preview_set(index))
    summary["proposals"] = _sweep_proposals(ids, fingerprints)
    summary["apply"] = _sweep_apply(ids, fingerprints, hashes=_preview_set(index))
    summary["judge"] = _sweep_judge(ids, _preview_set(index))
    summary["snapshot"] = _sweep_snapshot(_preview_set(index))
    summary["diary_lines"] = _sweep_diary(home, ids, index, summary["errors"])
    summary["cron_logs"] = _sweep_cron_logs(home, ids, index, summary["errors"])
    # A wipe that did not finish (a copy that could not be deleted) is owed until it does: the tombstone is recorded
    # as swept below, and without this a fragment in a copy kept on a failed run would never be looked for again.
    wipe_all = bool(new) or bool(state.get("corrupt_wipe_owed"))
    errors_before = len(summary["errors"])
    summary["corrupt_copies"] = _sweep_corrupt_copies(home, ids, index, fingerprints, wipe_all, summary["errors"])
    if wipe_all and len(summary["errors"]) > errors_before:
        state["corrupt_wipe_owed"] = True
    else:
        state.pop("corrupt_wipe_owed", None)

    # The hashes move from the index to the sweep state: they keep finding copies written back later, and the
    # owner of another copy of the diary (a git backup) cleans it by them (forgotten_diary_index); not text.
    stamp = _now().isoformat(timespec="seconds")
    for i in ids:
        record = done.setdefault(i, {"at": stamp})
        record.update(known[i])  # all of them: a text remembered again may be forgotten again
        merged.pop(i, None)
    # Written before they leave the index, as in merge_sweep: cut short between the two files, the sweep lost them from
    # both, and a late copy was never found again (review of 2026-12-22). In both they are joined by the next run.
    if state_path and json.dumps(state, sort_keys=True) != state_before:
        _write_private(state_path, json.dumps(state, ensure_ascii=False))
    if index_path and any(i in live for i in ids):
        for i in ids:
            live.pop(i, None)
        _write_private(index_path, json.dumps(live, ensure_ascii=False))
    return summary


def _sweep_payload(home, ids, index, fingerprints):
    """Forgotten facts out of the night's payload `cache/dream.json`; how many items and strings went."""
    payload_path = os.path.join(home, "cache", "dream.json")
    payload = _load_state_file(payload_path)
    if not payload:
        return 0
    removed = _keeping_counts(payload, lambda: _drop_fact_items(payload, ids) + _scrub_strings(payload, ids, index)
                              + _scrub_copies(payload, _preview_set(index), fingerprints))
    if removed:
        _write_private(payload_path, json.dumps(payload, ensure_ascii=False, indent=2))
    return removed


def _sweep_rejected(ids, fingerprints):
    """Records of forgotten facts out of the reject list; how many."""
    rejected_path = _state_default("DREAM_REJECTED_STATE", "rejected")
    rejected = _load_state_file(rejected_path)
    gone = [k for k, rec in rejected.items()
            if k in fingerprints or (isinstance(rec, dict) and str(rec.get("fact_id")) in ids)]
    for key in gone:
        rejected.pop(key)
    if gone:
        _write_private(rejected_path, json.dumps(rejected, ensure_ascii=False, indent=1) + "\n")
    return len(gone)


def _sweep_seen(ids, fingerprints, skip=(), hashes=frozenset()):
    """Forgotten facts out of the cooldowns and out of what tonight's pass showed (`_pending`, with the memory-loss
    alerts it carries until an agent turn answers them, 3.8.7); how many. *skip*: buckets left as they are (the
    merge sweep keeps `dup_not`: "these are different" outlives a merge). *hashes*: the forgotten facts' preview
    hashes, which find them in the alerts."""
    seen_path = _state_default("DREAM_SEEN_STATE", "seen")
    seen = _load_state_file(seen_path)
    removed = 0
    gone_keys = set()  # keys of the records removed: a pair's key (3.4.0) is no fingerprint of a fact
    for name, bucket in seen.items():
        if name in skip or name == "_pending" or not isinstance(bucket, dict):
            continue
        for key in [k for k, v in bucket.items()
                    if k in fingerprints or (isinstance(v, dict) and (
                        str(v.get("fact_id")) in ids
                        # a pair's record (3.4.0: `duplicate_pairs`, `dup_not`) names both of its facts
                        or {str(i) for i in v.get("fact_ids") or []} & ids))]:
            bucket.pop(key)
            gone_keys.add(key)
            removed += 1
    pending = seen.get("_pending")
    if "_pending" not in skip and isinstance(pending, dict) and isinstance(pending.get("seen"), dict):
        for key, values in pending["seen"].items():
            if isinstance(values, list):
                kept = [v for v in values if v not in fingerprints and v not in gone_keys]
                removed += len(values) - len(kept)
                pending["seen"][key] = kept
    if "_pending" not in skip and isinstance(pending, dict) and isinstance(pending.get("loss_alerts"), list):
        removed += _scrub_copies(pending["loss_alerts"], hashes, fingerprints)
    if removed:
        _write_private(seen_path, json.dumps(seen, ensure_ascii=False, indent=1))
    return removed


def _sweep_proposals(ids, fingerprints):
    """Merge proposals (3.4.0) that hold a forgotten fact, removed whole — they carry its text; how many."""
    path = proposals_path()
    if not path or not os.path.exists(path):
        return 0
    data = load_proposals(path)
    gone = [k for k, rec in data["proposals"].items()
            if any(str((rec.get(side) or {}).get("fact_id")) in ids
                   or _fact_fingerprint((rec.get(side) or {}).get("content") or "") in fingerprints
                   for side in ("keep", "copy"))]
    for key in gone:
        del data["proposals"][key]
    if gone:
        save_proposals(path, data)
    return len(gone)


def _sweep_apply(ids, fingerprints, hashes=frozenset()):
    """The apply gate's report (cache/dream-apply.json): lines that carry a forgotten fact go — the
    entries themselves stay in MEMORY.md / USER.md, which are the person's. How many strings went."""
    path = _state_default("DREAM_APPLY_STATE", "apply")
    data = _load_state_file(path)
    if not isinstance(data, dict) or not data:
        return 0
    gone = [0]

    def walk(node):
        if isinstance(node, dict):
            for k in [k for k in node if isinstance(node[k], str) and _carries_forgotten(node[k], hashes)]:
                node.pop(k)
                gone[0] += 1
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            keep = [x for x in node if not (isinstance(x, str) and _carries_forgotten(x, hashes))]
            if len(keep) != len(node):
                gone[0] += len(node) - len(keep)
                node[:] = keep
            for x in keep:
                if isinstance(x, (dict, list)):
                    walk(x)

    walk(data)
    if gone[0]:
        _write_private(path, json.dumps(data, ensure_ascii=False, indent=1))
    return gone[0]


def _sweep_judge(ids, hashes=frozenset()):
    """Forgotten facts out of the cloud judge's files, read here without the judge (it may be off): their verdicts
    in the cache, their pairs in the journal (and their ids in its night records), their rows in a review manifest;
    how many records. A broken journal line goes too: it may hold a fact cut short."""
    files = judge_files()
    removed = 0
    for path in (files.cache, files.manifest):
        data = _load_state_file(path)
        entries = data.get("entries") if isinstance(data.get("entries"), dict) else {}
        gone = [k for k, rec in entries.items() if isinstance(rec, dict) and str(rec.get("fact_ref")) in ids]
        for key in gone:
            entries.pop(key)
        if gone:
            _write_private(path, json.dumps(data, ensure_ascii=False))
            removed += len(gone)
    if files.journal and os.path.exists(files.journal):
        with open(files.journal, encoding="utf-8", errors="replace") as f:
            lines = [line for line in f.read().splitlines() if line.strip()]
        records = _journal_read(files.journal)
        kept = _journal_without(records, ids, hashes)
        broken = len(lines) - len(records)
        pairs = sum(r.get("kind") == "pair" for r in records) - sum(r.get("kind") == "pair" for r in kept)
        if kept != records or broken:
            removed += pairs + broken
            _write_private(files.journal, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept))
    return removed


def _sweep_snapshot(hashes):
    """Previews of forgotten facts out of the loss-guard snapshot; how many. The snapshot names every memory entry by
    its first characters (`_entry_sig`), so that tomorrow's alert can say which entries were lost; an entry written
    from a fact the human then asked to forget kept its preview there, and the next pass's alert named it again
    (review of 2026-11-17). The entry's hashes stay: they tell a rewrite from a loss and hold no text."""
    path = _state_default("DREAM_SNAPSHOT_STATE", "snapshot")
    snapshot = _load_state_file(path)
    removed = 0
    for name, value in snapshot.items():
        sigs = value.get("sigs") if isinstance(value, dict) and not name.startswith("_") else None
        for sig in (sigs.values() if isinstance(sigs, dict) else ()):
            if isinstance(sig, dict) and _carries_forgotten(sig.get("preview"), hashes):
                del sig["preview"]
                removed += 1
    if removed:
        _write_private(path, json.dumps(snapshot, ensure_ascii=False))
    return removed


def _sweep_diary(home, ids, index, errors):
    """Lines about forgotten facts out of the diary and its archive; how many. What cannot be read goes to
    `errors`."""
    removed_all = 0
    diary = os.path.join(home, SETTINGS.DIARY_PATH)
    for path in (diary, diary + ".archive.md"):
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{path}: {exc}")
            continue
        cleaned, removed = scrub_diary_text(text, ids, index)
        if removed:
            removed_all += removed
            _write_private(path, cleaned)
    return removed_all


def _sweep_cron_logs(home, ids, index, errors):
    """Logs of the dream's own cron jobs that carry a forgotten fact, removed; how many. What cannot be read or
    removed goes to `errors`."""
    removed = 0
    pattern = re.compile(r'"fact_id"\s*:\s*"?((?:[A-Za-z0-9_.-]+#)?\d+)\b')
    for folder in _dream_job_dirs(home, errors):
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{folder}: {exc}")
            continue
        hashes = _preview_set(index)
        for name in names:
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                # By id, and by a verbatim copy in any JSON string of the log: logs of the extraction pass before
                # 2.7.3 carried `existing_facts` as bare strings, and a memory entry rides without an id.
                if set(pattern.findall(text)) & ids or any(
                        _carries_forgotten(_json_string(lit), hashes) for lit in set(_JSON_STRING_RE.findall(text))):
                    os.remove(path)
                    removed += 1
            except OSError as exc:
                errors.append(f"{path}: {exc}")
    return removed


def _state_files(home):
    """The files this skill keeps its state in, the diary aside."""
    return {p for p in (_state_default("DREAM_REJECTED_STATE", "rejected"),
                        _state_default("DREAM_SEEN_STATE", "seen"),
                        os.path.join(home, "cache", "dream.json"),
                        _state_default("DREAM_DIARY_INDEX", "diary_index"),
                        _state_default("DREAM_FORGET_STATE", "forget_sweep"),
                        _state_default("DREAM_ASKED_STATE", "asked"),
                        _state_default("DREAM_APPLY_STATE", "apply"),
                        _state_default("DREAM_SNAPSHOT_STATE", "snapshot"),
                        proposals_path(),
                        *judge_files(),
                        os.path.join(home, "cache", "dream-extract-state.json")) if p}


def _pid_alive(pid):
    if os.name == "nt":  # os.kill(pid, 0) is no question there: it sends Ctrl+C
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: there is one, another user's
        try:
            return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    return True


LEFTOVER_MAX_AGE_SEC = 3600  # no write and no dry run takes an hour
DRY_RUN_PREFIX = "dream-dry-"


def _abandoned(path, pid):
    """Whether the process *pid* that was writing *path* is gone. Its number may be another process's by now (in a
    container within minutes, this very one included), hence the age. *pid* None: not known, the age alone."""
    if time.time() - os.lstat(path).st_mtime > LEFTOVER_MAX_AGE_SEC:
        return True
    return pid is not None and (pid == os.getpid() or not _pid_alive(pid))


def _sweep_leftovers(home, errors):
    """What a killed run left half done, removed; how many. `_write_private` and `dream-reject.py` write
    `<file>.<pid>.tmp` and rename it: killed in between (the gate's timeout, no memory, power) they leave the facts'
    text in a file nobody reads again, and a dry run leaves its folder with copies of the state. A file of a process
    still at work is left alone. What cannot be removed goes to `errors`."""
    diary = os.path.join(home, SETTINGS.DIARY_PATH)
    found = []
    by_dir = defaultdict(set)
    for p in map(os.path.realpath, _state_files(home) | {diary, diary + ".archive.md"}):  # as _write_private does
        by_dir[os.path.dirname(p)].add(os.path.basename(p))
    for folder, targets in sorted(by_dir.items()):
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{folder}: {exc}")
            continue
        for name in names:
            m = re.fullmatch(r"(.+)\.(\d{1,10})\.tmp", name)
            if m and m.group(1) in targets:
                found.append((os.path.join(folder, name), int(m.group(2)), os.remove))
    try:
        temp = tempfile.gettempdir()
        names = os.listdir(temp)
    except OSError as exc:
        print(f"[dream] warn: the temporary folder cannot be looked through: {exc}", file=sys.stderr)
        names = []
    for name in names:
        m = re.fullmatch(re.escape(DRY_RUN_PREFIX) + r"(?:(\d{1,10})-)?[a-z0-9_]{8}", name)  # earlier versions gave no number
        if m:
            found.append((os.path.join(temp, name), int(m.group(1)) if m.group(1) else None, shutil.rmtree))
    removed = 0
    for path, pid, remove in found:
        try:
            if remove is shutil.rmtree and hasattr(os, "geteuid") and os.lstat(path).st_uid != os.geteuid():
                continue  # another user's, in a shared /tmp: theirs to clean
            if _abandoned(path, pid):
                remove(path)
                removed += 1
        except FileNotFoundError:
            continue  # renamed or removed by its own process meanwhile
        except OSError as exc:
            errors.append(f"{path}: {exc}")
    return removed


def _sweep_corrupt_copies(home, ids, index, fingerprints, wipe_all, errors):
    """Broken state files moved aside (`_load_state_file`) that may still hold a forgotten fact, removed; how many.
    What cannot be read or removed goes to `errors`.

    A copy of the reject list or the payload holds facts' text, and cleaning only the live files left a forgotten
    fact there for good while the sweep reported success (Codex review of the 2.9.9 changes). Such a copy cannot be
    parsed, and a write cut short cuts a fact's text anywhere — a fragment matches no id, fingerprint or preview hash,
    so "it does not mention the fact" cannot be proven. Hence `wipe_all` (a fact forgotten for the first time, or a
    wipe still owed): every set-aside copy goes — the human's "forget it" outweighs the evidence. Otherwise a copy is
    deleted when it mentions a forgotten fact by its id, its fingerprint or its verbatim text (a live file is cleaned
    on every run, so a later copy of it is clean)."""
    pattern = re.compile(r'"fact_id"\s*:\s*"?((?:[A-Za-z0-9_.-]+#)?\d+)\b')
    hashes = _preview_set(index)
    by_dir = defaultdict(set)
    for p in _state_files(home):
        by_dir[os.path.dirname(os.path.abspath(p))].add(os.path.basename(p) + CORRUPT_MARK)
    removed = 0
    for folder, prefixes in sorted(by_dir.items()):
        try:
            names = os.listdir(folder)
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(f"{folder}: {exc}")
            continue
        for name in sorted(n for n in names if n.startswith(tuple(prefixes))):
            path = os.path.join(folder, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if (wipe_all or set(pattern.findall(text)) & ids or any(fp in text for fp in fingerprints) or any(
                        _carries_forgotten(_json_string(lit), hashes) for lit in set(_JSON_STRING_RE.findall(text)))):
                    os.remove(path)
                    removed += 1
            except OSError as exc:
                errors.append(f"{path}: {exc}")
    return removed


# ---------------------------------------------------------------------------
# Merged facts (holographic >= 0.19.0): merge_sweep
# ---------------------------------------------------------------------------
# `fact_store merge` makes a copy part of another fact (its keep): the copy's row leaves `facts`, its history stays
# under its own id, and `fact_merges` says where it went. That is no forget: the copy's text is kept by the store,
# so the diary lines and logs that mention it stay (the forget sweep is a private wipe; `fact_merges` is never
# added to the tombstones). What goes is this skill's live state about the copy, which no longer matches anything:
# its items in the night's payload, its cooldown and reject records, its row of the diary index and its records in
# the judge's files; a merge proposal of the pair becomes `done`, one with a participant merged elsewhere `stale`.
# The keep's own records stay. Runs on every pass (before and after it), whether or not anything was forgotten,
# and is idempotent: a second run finds nothing. A later `forget` of the keep leaves a tombstone for every id of
# the group, and the forget sweep then cleans the rest as for any forgotten fact.

def merge_sweep(db=None, home=None):
    """Clean this skill's live state of facts merged into others (see the section comment); counts of what went,
    {} when the store keeps no merges."""
    home = home or HOME
    path = db or (fact_store_path() if fact_source() == "holographic" else None)
    if not path or not os.path.exists(path):
        return {}
    c = _conn(path)
    try:
        if not c.execute("select 1 from sqlite_master where type='table' and name='fact_merges'").fetchone():
            return {}
        merges = {int(f): int(t) for f, t in c.execute("select from_fact_id, into_fact_id from fact_merges")}
        texts = {int(f): t for f, t in c.execute(
            "select v.fact_id, v.content from fact_versions v join fact_merges m on m.from_fact_id = v.fact_id "
            "where v.status = 'merged'")}
        # Every text a copy ever had (its history stays under its id until a forget): the forget sweep needs their
        # hashes to find the diary lines and logs written before tags, once the copy has left the live index.
        history = defaultdict(set)
        for f, t in c.execute("select v.fact_id, v.content from fact_versions v join fact_merges m "
                              "on m.from_fact_id = v.fact_id"):
            history[int(f)].add(t)
        kept = {_fact_fingerprint(t) for (t,) in c.execute("select content from facts")}
    finally:
        c.close()
    summary = {"merged": len(merges), "payload": 0, "proposals": 0, "seen": 0, "rejected": 0, "index": 0,
               "judge": 0}
    if not merges:
        return summary
    ids = {str(i) for i in merges}
    index_path = _state_default("DREAM_DIARY_INDEX", "diary_index")
    index = _load_state_file(index_path) if index_path else {}
    # The copies' fingerprints, but never one a current fact has: a copy that differed from its keep only in case
    # or spaces shares the keep's key, and the keep's records stay.
    fingerprints = ({_fact_fingerprint(t) for t in texts.values()}
                    | {fp for i in ids for fp in (index.get(i) or {}).get("fingerprints", [])}) - kept
    now = _now()

    payload_path = os.path.join(home, "cache", "dream.json")
    payload = _load_state_file(payload_path)
    if payload:
        summary["payload"] = _drop_fact_items(payload, ids)
        if summary["payload"]:
            _write_private(payload_path, json.dumps(payload, ensure_ascii=False, indent=2))
    ppath = proposals_path()
    if ppath and os.path.exists(ppath):
        data = load_proposals(ppath)
        before = {k: r.get("status") for k, r in data["proposals"].items()}
        if maintain_proposals(data, now, merges=merges, store=path):
            summary["proposals"] = sum(1 for k, r in data["proposals"].items() if before.get(k) != r.get("status"))
            save_proposals(ppath, data)
    summary["seen"] = _sweep_seen(ids, fingerprints, skip=("dup_not",))
    summary["rejected"] = _sweep_rejected(ids, fingerprints)
    # Before a copy leaves the live index, its hashes (and those of each of its texts) move to the forget sweep's
    # archive of merged copies: a later forget of the group must still find its untagged diary lines.
    _archive_merged(ids, index, history)
    if index_path and any(i in index for i in ids):
        summary["index"] = sum(1 for i in ids if index.pop(i, None) is not None)
        _write_private(index_path, json.dumps(index, ensure_ascii=False))
    summary["judge"] = _sweep_judge(ids)
    return summary


def _archive_merged(ids, index, history):
    """Keep the hashes of merged copies for the forget sweep (`merged` in its state): the previews and fingerprints
    the diary index held for each id in *ids*, and those of every text in *history* ({id: {texts}}). Hashes only,
    never text; a copy forgotten later moves on from here to `swept`."""
    state_path = _state_default("DREAM_FORGET_STATE", "forget_sweep")
    if not state_path:
        return
    state = _load_state_file(state_path)
    archive = state.get("merged") if isinstance(state.get("merged"), dict) else {}
    changed = False
    for i in sorted(ids):
        texts = (history.get(int(i)) or set()) if i.isdigit() else set()
        old = archive.get(i) if isinstance(archive.get(i), dict) else {}
        live = index.get(i) or {}
        previews = sorted(set(old.get("previews") or []) | set(live.get("previews") or [])
                          | {h for t in texts for h in _preview_hashes(t)})
        fingerprints = sorted(set(old.get("fingerprints") or []) | set(live.get("fingerprints") or [])
                              | {_fact_fingerprint(t) for t in texts})
        if not previews and not fingerprints:
            continue
        if previews != old.get("previews") or fingerprints != old.get("fingerprints"):
            archive[i] = {"previews": previews, "fingerprints": fingerprints}
            changed = True
    if changed:
        state["merged"] = archive
        os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
        _write_private(state_path, json.dumps(state, ensure_ascii=False))


def forgotten_diary_index(ids):
    """{fact_id: {"previews": [...], "fingerprints": [...]}} for *ids*: from the sweep state once swept, else from
    the diary index — what scrub_diary_text needs to clean another copy of the diary (a backup) of those facts."""
    index_path = _state_default("DREAM_DIARY_INDEX", "diary_index")
    state_path = _state_default("DREAM_FORGET_STATE", "forget_sweep")
    # A reader, also for whoever cleans a backup of the diary without the state lock: it never moves a file.
    index = _read_state_file(index_path)[0]
    sweep_state = _read_state_file(state_path)[0]
    swept = sweep_state.get("swept") or {}
    merged = sweep_state.get("merged") if isinstance(sweep_state.get("merged"), dict) else {}
    out = {}
    for i in (str(x) for x in ids):
        done = (swept.get(i) if isinstance(swept.get(i), dict) else None) or {}
        archived = (merged.get(i) if isinstance(merged.get(i), dict) else None) or {}
        previews = (set(done.get("previews") or []) | set((index.get(i) or {}).get("previews") or [])
                    | set(archived.get("previews") or []))
        fingerprints = (set(done.get("fingerprints") or []) | set((index.get(i) or {}).get("fingerprints") or [])
                        | set(archived.get("fingerprints") or []))
        out[i] = {"previews": sorted(previews), "fingerprints": sorted(fingerprints)}
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def memory_experience(attempt_id=None, store=None):
    """Live, explicit profile-store report; no stored lessons or copies of corrections."""
    if fact_source() != "holographic":
        return {"status": "unsupported"}
    _, scope = chat_store_dir()
    if scope not in ("profile", "user", "chat", "thread"):
        return {"status": "unsupported_scope"}
    if store is not None:
        key = _promote_key(store)
        _, allowed = chat_stores_settings()
        if key not in allowed:
            return {"status": "unsupported_scope"}
        db = list_chat_stores().get(key)
        if not db or Path(db).is_symlink():
            return {"status": "unavailable"}
    else:
        if scope != "profile":
            return {"status": "unsupported_scope"}
        db = fact_store_path()
    if not db:
        return {"status": "unavailable"}
    spec = importlib.util.spec_from_file_location("_dream_experience", Path(__file__).with_name("dream_experience.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    report = mod.read_report(db, attempt_id)
    if attempt_id is None and report.get("status") == "ok":
        # The summary's groups are problems of this one store (3.7.0): say which — stores are never counted together.
        report["store"] = key if store is not None else "profile"
    return report


def explain(fact_id, mem_md, corr_days):
    """`--explain ID`: per-signal breakdown of one fact (OpenClaw promote-explain)."""
    facts = [f for f in load_all_facts() if str(f["fact_id"]) == str(fact_id)]
    if not facts:
        print(f"fact {fact_id} not found", file=sys.stderr)
        return 1
    f = facts[0]
    set_household(g.get("content") for g in load_all_facts() if _main_store_fact(g))
    all_messages = load_messages(os.path.join(HOME, "state.db"), corr_days)
    if all_messages is None:
        print("[dream] messages unavailable (state.db busy or locked) — mentions are not counted below",
              file=sys.stderr)
    messages = messages_for(f, all_messages or [])
    memory_text = load_durable_memory_text(mem_md)
    score, sig, meta = signals_for_fact(f, messages)
    print(f"fact {fact_id}: {f['content'][:200]}")
    print(f"score {score} (gate {SETTINGS.MIN_SCORE}); weights {SETTINGS.WEIGHTS}")
    for k, v in sig.items():
        print(f"  {k:20s} {v:5.3f} * {SETTINGS.WEIGHTS[k]:.2f} = {v * SETTINGS.WEIGHTS[k]:.3f}")
    print(f"  mentions {meta['mentions']} in {meta['ref_days']} day(s); retrievals {meta['rc']}; "
          f"days_old {meta['days_old']}")
    for e in meta.get("evidence") or []:
        print(f"    {e['day']}: {e['text']}")
    scored = {"meta": meta, "helpful_count": f.get("helpful_count"), "origin": f.get("origin")}
    if f.get("origin") == "inferred":
        print("origin inferred: an agent's conclusion nobody confirmed is not promoted, nor offered in new_facts; "
              "people repeating it put it to the person as a question (`confirm_ask`)")
    else:
        print(f"origin {f.get('origin') or 'not recorded'}: corroboration decides")
    print(f"promotion_ready {promotion_ready(scored)}; in_memory {already_in_memory(f['content'], memory_text)}; "
          f"unsafe {classify_unsafe(f['content'])}; ephemeral {is_ephemeral_fact(f['content'])}; "
          f"expired {is_expired_event(f['content'], said=_stored_on(f))}")
    near = nearest_entry(f["content"], sources=load_durable_memory_sources(mem_md))
    if near:
        print(f"nearest entry in {near.get('target', '?')} ({near['overlap']}): {near['entry']}")
        if near.get("old_text"):
            print(f"  replace anchor: {near['old_text']!r}")
    for c in find_conflicts(f["content"], memory_text):
        print(f"possible conflict: {c}")
    return 0


def dry_run_summary(result, source):
    """Plain-text report of a `--dry-run` pass: what the dream would put in
    front of the agent tonight. Facts carry their ids so a human can follow up
    with `--explain`; contents are trimmed, secrets never shown."""
    st = result["stats"]
    lines = ["Dry run — nothing was written: state files were copied to a temporary",
             "directory and discarded; no diary, no memory change.",
             f"fact source: {source} · facts: {st['facts']} · human messages in window: "
             f"{st['messages_window']}"]
    for src in result.get("extra_sources") or []:
        count = f"{src['facts']} facts" if "facts" in src else src["error"]
        lines.append(f"extra sources: {src['label']} {count}")
    usage = ", ".join(f"{name} {rec['percent']}% ({rec['chars']}/{rec['limit']})"
                      if rec.get("percent") is not None else f"{name} {rec['chars']} chars"
                      for name, rec in (result.get("memory_usage") or {}).items())
    if usage:
        lines.append(f"memory: {usage}")
    if result.get("fact_store_note"):
        lines.append(f"note: {result['fact_store_note']}")
    for o in result.get("memory_offloaded") or []:
        lines.append(f"offloaded: {o['message']}")
    if result.get("chat_stores"):
        lines.append(chat_stores_line(result["chat_stores"]))

    def facts(title, items, why=False):
        lines.append(f"{title}: {len(items)}")
        for item in items[:8]:
            text = re.sub(r"\s+", " ", item.get("content") or "")[:110]
            tail = f"  ({item.get('why')})" if why and item.get("why") else ""
            lines.append(f"  - [{item.get('fact_id')}] {text}{tail}")
        if len(items) > 8:
            lines.append(f"  … and {len(items) - 8} more")

    facts("promotions (candidates for durable memory)", result.get("promotions") or [], why=True)
    facts("new facts to review", result.get("new_facts") or [])
    facts("conflicts (same subject, different numbers or negation)", result.get("conflicts") or [])
    facts("facts that look unused", result.get("fact_decays") or [])
    lines.append(f"facts people said again on different days (to confirm): {len(result.get('confirm') or [])}")
    lines.append(f"agent's conclusions people seem to say again (ask the person): "
                 f"{len(result.get('confirm_ask') or [])}")
    pairs = result.get("duplicate_pairs") or []
    skipped = st.get("duplicate_pairs_skipped")
    lines.append(f'pairs of facts to ask "merge?" about: {len(pairs)}'
                 + (f" (the search did not run: {skipped})" if skipped else ""))
    for p in pairs[:8]:
        keep, copy_ = p.get("keep") or {}, p.get("copy") or {}
        one, two = (re.sub(r"\s+", " ", side.get("content") or "")[:110] for side in (keep, copy_))
        lines.append(f"  - {p.get('proposal')}: [{keep.get('fact_id')}] {one}")
        lines.append(f"      and [{copy_.get('fact_id')}] {two}")
    md = result.get("md_decays") or []
    lines.append('memory entries to ask "still relevant?": ' + str(len(md)))
    for d in md[:8]:
        lines.append("  - " + re.sub(r"\s+", " ", d.get("entry") or "")[:110])
    lines.append(f"quarantined (secrets / injection, content hidden): {st.get('quarantined', 0)}")
    if st.get("judge"):
        lines.append(_judge_line(st["judge"]) + ("" if st["judge"].get("problem")
                                                 else " (cached verdicts only: nothing was sent)"))
    for a in result.get("alerts") or []:
        lines.append(f"ALERT: {a.get('message') or a}")
    # The keys the gate wakes on, from the same config (`precheck.actionable_keys`): a list of its own here said
    # "would wake" while a gate with other keys stayed asleep (review of 2.9.8).
    config = SETTINGS.CONFIG
    precheck = config.get("precheck") if isinstance(config.get("precheck"), dict) else {}
    keys = precheck.get("actionable_keys") or DEFAULT_CONFIG["precheck"]["actionable_keys"]
    work = sum(st.get(k, 0) or 0 for k in keys if isinstance(k, str))
    lines.append("verdict: the nightly job would wake the agent" if work
                 else "verdict: nothing to do — the nightly job would stay asleep "
                      "(unless a memory file is near its limit)")
    return "\n".join(lines)


def _state_default(env_name, cfg_key):
    p = os.environ.get(env_name)
    if p is not None:
        return p
    p = (SETTINGS.CONFIG.get("state") or {}).get(cfg_key)
    if not p:
        return ""
    return p if os.path.isabs(os.path.expanduser(p)) else os.path.join(HOME, p)


def nightly_run_problems(cfg_path=None):
    """(problems, jobs): what keeps the nightly dream of this home from running on its own
    (install_cron.nightly_problems), one line each, and the nightly dream's active jobs. Read-only, from
    cron/jobs.json. A copy without install_cron.py next to it cannot tell, and says so."""
    try:
        spec = importlib.util.spec_from_file_location("_install_cron_for_dream",
                                                      Path(__file__).with_name("install_cron.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        problems = mod.nightly_problems(Path(HOME), cfg_path or config_path())
        jobs = [] if problems else [j for j in mod.read_jobs(Path(HOME))
                                    if j.get("script") == mod.DREAM_SCRIPT and mod.job_state(j) == "active"]
        return problems, jobs
    except (Exception, SystemExit) as exc:  # noqa: BLE001 — a status line, never a crash of the pass that asked
        return [f"cannot check the cron jobs ({type(exc).__name__}: {exc})"], []


def main(argv=None):
    ap =argparse.ArgumentParser(description="Read-only dreaming pass over agent memory")
    ap.add_argument("--hermes-home", default=None,
                    help="Hermes home (default: $HERMES_HOME or ~/.hermes); the cron gates pass "
                         "the home they were installed into")
    ap.add_argument("--config", default=None, help="JSON config (default: $DREAM_CONFIG or "
                                                   "$HERMES_HOME/dreaming.json)")
    ap.add_argument("--window", type=int, default=None, help="window for emerging themes / new facts")
    ap.add_argument("--corr-window", type=int, default=None,
                    help="window for corroboration from conversations")
    ap.add_argument("--md-decay-days", type=int, default=None,
                    help="'not surfaced for long' threshold for MEMORY.md entries")
    ap.add_argument("--memory-md", default=None)
    ap.add_argument("--out", default="-")
    ap.add_argument("--diary", default="")
    ap.add_argument("--asked-state", default=None,
                    help="cooldown state of md_decay questions; empty string — off")
    ap.add_argument("--rejected-state", default=None,
                    help="reject list (dream-reject.py); empty string — off")
    ap.add_argument("--seen-state", default=None,
                    help="cooldown of new_facts/fact_decays/conflicts; empty string — off")
    ap.add_argument("--snapshot-state", default=None,
                    help="snapshot for the memory-loss guard; empty string — off")
    ap.add_argument("--dry-run", action="store_true",
                    help="run the pass on throw-away copies of the state files and print a "
                         "short plain-text report; writes nothing (no state, no diary)")
    ap.add_argument("--explain", default=None, metavar="FACT_ID",
                    help="print the score breakdown of one fact and exit")
    ap.add_argument("--nightly-status", action="store_true",
                    help="say whether a cron job will run the nightly dream (read-only, cron/jobs.json) and exit: "
                         "1 with a line per problem, 0 when its job is set to run")
    experience_args = ap.add_mutually_exclusive_group()
    experience_args.add_argument("--memory-outcomes", action="store_true",
                                 help="read the live holographic task-outcome summary; no writes or model calls")
    experience_args.add_argument("--memory-explain", metavar="ATTEMPT_ID",
                                 help="explain a recorded memory attempt, without replaying search")
    ap.add_argument("--memory-format", choices=("json", "text"), default="json")
    ap.add_argument("--memory-store", metavar="STORE_KEY",
                    help="one explicitly promoted store (chat_stores.promote_from); never joins stores")
    ap.add_argument("--forget-sweep", action="store_true",
                    help="only clean the copies of facts the store has forgotten (holographic >= 0.8.0) "
                         "and print what was removed; every pass does this first")
    ap.add_argument("--deadline", type=float, default=None, metavar="EPOCH",
                    help="when the gate kills the pass (Unix time; dream-precheck.py passes it): the cloud judge "
                         "stops early enough for the rest of the pass")
    ap.add_argument("--judge-replay", default=None, metavar="FILE",
                    help="the cloud judge takes its answers from FILE (JSON lines of recorded answers) instead of "
                         "the network; none of the judge's files is written")
    ap.add_argument("--judge-export", default=None, metavar="OUT",
                    help="write a review sample of the judge's journal to OUT (one pair per fact: id, fact, "
                         "words) and keep what the judge did with it in the manifest, then exit")
    ap.add_argument("--judge-score", default=None, metavar="LABELS",
                    help="join the labels of a review sample (JSON lines: id, label S / C / U / ?) with the "
                         "manifest and print whether the judge is ready for veto, then exit")
    args = ap.parse_args(argv)

    load_for_home(args.hermes_home or HOME, args.config)
    if args.nightly_status:
        problems, night = nightly_run_problems(args.config)
        for line in problems:
            print(f"nightly run: {line}")
        if not problems:
            print("nightly run: ok" + "".join(f" — job {j['id']}, next {j.get('next_run_at') or 'not stated'}"
                                              for j in night))
        return 1 if problems else 0
    if args.memory_outcomes or args.memory_explain is not None:
        report = memory_experience(args.memory_explain, args.memory_store)
        if args.memory_format == "text":
            spec = importlib.util.spec_from_file_location("_dream_experience", Path(__file__).with_name("dream_experience.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            print(mod.render(report))
        else:
            print(json.dumps(report, ensure_ascii=False))
        return 0 if report["status"] == "ok" else 1
    if args.judge_export:
        return judge_export(args.judge_export)
    if args.judge_score:
        return judge_score(args.judge_score)
    if args.judge_replay and not os.path.isfile(args.judge_replay):
        print(f"[dream] error: --judge-replay {args.judge_replay} is not a file", file=sys.stderr)
        return 2
    if args.explain is not None:
        return explain(args.explain, args.memory_md or os.path.join(HOME, "memories", "MEMORY.md"),
                       args.corr_window or int((SETTINGS.CONFIG.get("windows") or {}).get("corroboration_days", 60)))
    windows = SETTINGS.CONFIG.get("windows") or {}
    window = args.window if args.window is not None else _env("DREAM_WINDOW_DAYS", int(windows.get("themes_days", 14)), int)
    corr = args.corr_window if args.corr_window is not None else _env("DREAM_CORR_DAYS", int(windows.get("corroboration_days", 60)), int)
    md_days = args.md_decay_days if args.md_decay_days is not None else _env("DREAM_MD_DECAY_DAYS", int(windows.get("md_decay_days", 60)), int)
    mem_md = args.memory_md or os.path.join(HOME, "memories", "MEMORY.md")
    asked = args.asked_state if args.asked_state is not None else _state_default("DREAM_ASKED_STATE", "asked")
    rejected = args.rejected_state if args.rejected_state is not None else _state_default("DREAM_REJECTED_STATE", "rejected")
    seen = args.seen_state if args.seen_state is not None else _state_default("DREAM_SEEN_STATE", "seen")
    snapshot = args.snapshot_state if args.snapshot_state is not None else _state_default("DREAM_SNAPSHOT_STATE", "snapshot")
    proposals = proposals_path()

    if args.dry_run:
        # The pass itself writes cooldowns and the loss-guard snapshot. A dry run
        # gets copies of them — real input, nothing written back.
        sandbox = tempfile.mkdtemp(prefix=f"{DRY_RUN_PREFIX}{os.getpid()}-")
        try:
            paths = []
            for i, real in enumerate((asked, rejected, seen, snapshot, proposals)):
                if not real:
                    paths.append(None)
                    continue
                copy = os.path.join(sandbox, f"state{i}.json")
                if os.path.exists(real):
                    shutil.copyfile(real, copy)
                paths.append(copy)
            result = run(window, corr, md_days, mem_md, asked_state_path=paths[0],
                         rejected_state_path=paths[1], seen_state_path=paths[2],
                         snapshot_state_path=paths[3], proposals_state_path=paths[4],
                         judge=JudgeRun(judge_files(), False, None, args.judge_replay))
        finally:
            shutil.rmtree(sandbox, ignore_errors=True)
        print(dry_run_summary(result, fact_source()))
        for line in nightly_run_problems(args.config)[0]:
            print(f"nightly run: {line}")
        return 0

    if not args.forget_sweep:
        # The pass writes cooldowns, questions and the diary from this config: on the defaults a broken file turned
        # into a night of wrong questions. Fail here; the gate turns the stderr line into `dream_error`.
        problem = config_problem(args.config)
        if problem:
            print(f"[dream] error: {problem} — the pass did not run (fix the file, or check it with "
                  f"install.py --check)", file=sys.stderr)
            return 2

    # Forgotten facts first: the pass must not re-read a cooldown or a reject record of a fact that is gone,
    # and the diary index must hold every fact before today's lines are written.
    def sweep(when):
        try:
            swept = forget_sweep()
        except Exception as e:  # noqa: BLE001 — a sweep hiccup must not cost the night's pass
            swept = {"errors": [f"{type(e).__name__}: {e}"]}
        if not args.forget_sweep and (swept.get("errors") or any(
                swept.get(k) for k in ("payload", "rejected", "seen", "proposals", "judge", "snapshot", "diary_lines",
                                       "cron_logs", "corrupt_copies", "leftovers"))):
            print(f"[dream] forget sweep ({when}): {json.dumps(swept, ensure_ascii=False)}", file=sys.stderr)
        if not args.forget_sweep:
            # Facts merged into others (holographic >= 0.19.0): live state only, never through the forget gate.
            try:
                merged = merge_sweep()
            except Exception as e:  # noqa: BLE001 — as the forget sweep: the night's pass comes first
                merged = {"errors": [f"{type(e).__name__}: {e}"]}
            if merged.get("errors") or any(v for k, v in merged.items() if k != "merged"):
                print(f"[dream] merge sweep ({when}): {json.dumps(merged, ensure_ascii=False)}", file=sys.stderr)
        return swept

    with _sweep_lock(HOME, wait=not args.forget_sweep) as held:
        if not held:  # the pass holds the state and sweeps itself; the gate's next tick looks again
            print(json.dumps({"skipped": "the nightly pass holds the state"}, ensure_ascii=False))
            return 0
        swept = sweep("before the pass")
        if args.forget_sweep:
            print(json.dumps(swept, ensure_ascii=False))
            return 1 if swept.get("errors") else 0

        result = run(window, corr, md_days, mem_md,
                     asked_state_path=asked or None,
                     rejected_state_path=rejected or None,
                     seen_state_path=seen or None,
                     snapshot_state_path=snapshot or None,
                     proposals_state_path=proposals or None,
                     judge=JudgeRun(judge_files(), not args.judge_replay, args.deadline, args.judge_replay))

        scrub_result(result)  # a fact forgotten while the pass ran never reaches its output
        text = json.dumps(result, ensure_ascii=False, indent=2)
        if args.out in ("-", "", None):
            print(text)
        else:
            _write_private(args.out, text)
        if args.diary:
            try:
                append_diary(args.diary, result["diary"])
            except OSError as e:
                # The JSON is already out; a diary hiccup must not turn into dream_error.
                print(f"[dream] warn: diary not written: {e}", file=sys.stderr)
        # A fact forgotten in the instant between the check above and the writes: the next sweep (this one,
        # or the gate's) finds it.
        sweep("after the pass")

    st = result["stats"]
    print(f"[dream] facts:{st['facts']} messages:{st['messages_window']} promote:{st['promotions']} "
          f"ephemeral:{st.get('ephemeral_events', 0)} fact-decay:{st['fact_decays']} "
          f"md-decay:{st['md_decays']} conflicts:{st.get('conflicts', 0)} themes:{st['themes']} "
          f"quarantine:{st.get('quarantined', 0)} "
          f"rejected-earlier:{st.get('rejected_suppressed', 0)} "
          f"shown-earlier:{st.get('new_facts_suppressed', 0)}+{st.get('fact_decays_suppressed', 0)}"
          f"+{st.get('conflicts_suppressed', 0)}",
          file=sys.stderr)


# The effective settings at import are the defaults: importing reads no file of any home. `main()` and every
# loader apply the config of the home they run for with `load_for_home()`.
configure(_deep_merge(DEFAULT_CONFIG, {}))  # a copy, as load_config() gives: CONFIG is not DEFAULT_CONFIG


def __getattr__(name):
    """`dream.MIN_SCORE` and the other settings read from SETTINGS (see Settings)."""
    if name in _SETTING_NAMES:
        return getattr(SETTINGS, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _DreamModule(types.ModuleType):
    """This module once it is registered in sys.modules (an import, `python dream.py`, the tests' loaders): a
    setting written on the module would be read by nobody, so it raises."""

    def __setattr__(self, name, value):
        if name in _SETTING_NAMES:
            raise AttributeError(f"{name} is a setting: set SETTINGS.{name}, or call configure()")
        super().__setattr__(name, value)

    def __delattr__(self, name):
        if name in _SETTING_NAMES:
            raise AttributeError(f"{name} is a setting: set SETTINGS.{name}, or call configure()")
        super().__delattr__(name)


if vars(sys.modules.get(__name__, sys)) is globals():
    sys.modules[__name__].__class__ = _DreamModule

if __name__ == "__main__":
    raise SystemExit(main() or 0)
