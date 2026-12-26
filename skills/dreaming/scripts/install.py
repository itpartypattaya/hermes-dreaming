#!/usr/bin/env python3
"""install.py — put the cron gates where Hermes can run them, and verify the install.

Hermes only executes cron scripts that physically live in $HERMES_HOME/scripts
(the scheduler resolves the path and refuses anything outside that directory —
a symlink does not help). So the three gate scripts must be COPIED there,
which means they can silently drift from the skill after an update. `--check`
is the guard against exactly that.

    python3 install.py            copy the gates, seed a config if absent, then verify
    python3 install.py --check    verify only, change nothing (exit 1 on any problem)

Everything is idempotent: re-running is safe. Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import filecmp
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
GATES = ("dream-precheck.py", "dream-extract-precheck.py", "dream-forget-sweep.py", "dream-apply.py")
# Gates of jobs that load the skill (the forget sweep is a no_agent job: no skill, no model).
SKILL_GATES = ("dream-precheck.py", "dream-extract-precheck.py")
EXAMPLE = SKILL_DIR / "examples" / "dreaming.example.json"


class Report:
    def __init__(self):
        self.ok_n = self.warn_n = self.bad_n = 0

    def ok(self, msg):
        print(f"  ✓ {msg}")
        self.ok_n += 1

    def warn(self, msg):
        print(f"  ! {msg}")
        self.warn_n += 1

    def bad(self, msg):
        print(f"  ✗ {msg}")
        self.bad_n += 1


def _load_dream(home, cfg_path):
    """dream.py of this skill, configured for `home` — without touching the
    process environment."""
    spec = importlib.util.spec_from_file_location("_dream_for_install", SKILL_DIR / "scripts" / "dream.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # registered, as an import is: a setting written on it then raises (3.0.1)
    spec.loader.exec_module(mod)
    mod.load_for_home(home, str(cfg_path))
    return mod


def check_gates(home, check_only, r):
    scripts = home / "scripts"
    if not check_only:
        scripts.mkdir(parents=True, exist_ok=True)
        copy_gate = _load_install_cron(home).copy_gate  # whole or not at all: the previous gate survives a failure
        for g in GATES:
            try:
                copy_gate(SKILL_DIR / "scripts" / g, scripts / g)
            except OSError as exc:
                r.bad(f"cannot copy {g} into {scripts}: {exc} — the previous copy, if any, is kept; re-run install.py")
    for g in GATES:
        dst = scripts / g
        if not dst.is_file():
            r.bad(f"{g} is not in {scripts} — cron cannot run it (run install.py)")
        elif not filecmp.cmp(SKILL_DIR / "scripts" / g, dst, shallow=False):
            r.bad(f"{g} in {scripts} differs from the skill copy — re-run install.py")
        else:
            r.ok(f"{g} in place and identical to the skill copy")


def check_config(cfg, check_only, r):
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("config must be an object")
            _load_install_cron(cfg.parent).expected_roles(cfg.parent, cfg)
        except (OSError, ValueError) as exc:
            r.bad(f"config {cfg} is not a valid JSON config object: {exc} — refusing defaults")
            return
        if filecmp.cmp(cfg, EXAMPLE, shallow=False):
            # A seeded-but-unedited config is the most common half-install:
            # everything runs, but with someone else's timezone and a placeholder chat.
            r.warn(f"config {cfg} is still the untouched example — EDIT IT: "
                   "timezone, trusted_chat_ids, agent_names")
        else:
            r.ok(f"config {cfg} is valid JSON")
    elif not check_only:
        shutil.copyfile(EXAMPLE, cfg)
        r.warn(f"seeded {cfg} from the example — EDIT IT: timezone, trusted_chat_ids, agent_names")
    else:
        r.warn(f"no {cfg} — defaults apply: UTC, and NO group chat corroborates memory (fail-closed)")


def check_dry_run(dream, cfg, r):
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = dream.main(["--dry-run", "--config", str(cfg)])
    except Exception as exc:  # noqa: BLE001 — report, do not crash the installer
        r.bad(f"dry run failed: {type(exc).__name__}: {exc}")
        return
    if rc:
        r.bad("dry run failed: " + " | ".join(err.getvalue().strip().splitlines()[-3:]))
        return
    source_line = next((ln for ln in out.getvalue().splitlines() if ln.startswith("fact source:")), "")
    r.ok(f"dry run: {source_line or 'ok'}")


def _memory_provider(home, dream):
    """`memory.provider` of Hermes config.yaml, read as the pass reads it (`dream.hermes_memory_settings`:
    YAML when PyYAML is there, else a scanner that skips comments); None when the file cannot be read, or
    `memory:` cannot be read for sure without PyYAML (`dream.hermes_config_unread`).
    The installer had its own block regex, which stopped at a top-level comment inside `memory:` and
    reported no provider while Hermes ran holographic (issue #2)."""
    try:
        (home / "config.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if "memory" in dream.hermes_config_unread(str(home)):
        return None
    provider = dream.hermes_memory_settings(str(home)).get("provider")
    return str(provider).strip() if provider is not None else ""


def _write_approval(home, dream):
    """`memory.write_approval` of Hermes config.yaml, coerced as Hermes does (`dream.hermes_enabled`); False when
    unreadable."""
    return dream.hermes_memory_settings(str(home)).get("write_approval") is True


def _check_holographic_version(home, r):
    """The catalog plugin 0.2.0–0.7.x refuses every fact_store write in a cron session: the extraction job
    and the keyword pass would answer "read-only" and store nothing, silently. 0.8.0 accepts a cron job's
    explicit calls. Read from the installed plugin's manifest; nothing said when there is none."""
    manifest = home / "plugins" / "holographic" / "plugin.yaml"
    try:
        found = re.search(r"(?m)^version:\s*['\"]?(\d+)\.(\d+)", manifest.read_text(encoding="utf-8"))
    except OSError:
        return
    if not found:
        return
    version = (int(found.group(1)), int(found.group(2)))
    if (0, 2) <= version < (0, 8):
        r.warn(f"holographic {found.group(1)}.{found.group(2)} refuses fact_store writes from cron jobs — the "
               "extraction job and keywords_needed store nothing; update it: hermes plugins update holographic "
               "(0.8.0 or later)")
    elif version >= (0, 8):
        r.ok(f"holographic {found.group(1)}.{found.group(2)}: cron jobs may write facts; forgotten facts are swept")


def _check_holographic_origins(path, r):
    """Whether the store itself keeps who stands behind a fact and confirmations (holographic >= 0.15.0). The file
    is what counts, not the plugin's version: the columns appear on a writer's open, so a store an updated plugin
    has not opened yet has none (Codex review of the 2.9.0 plan). Read-only."""
    try:
        # The path escaped, as dream.py does: "#" in it cut `mode=ro` off, and another file was created and read.
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            origin = any(row[1] == "src_origin" for row in conn.execute("PRAGMA table_info(fact_versions)"))
            confirmations = bool(conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'fact_confirmations'").fetchone())
        finally:
            conn.close()
    except sqlite3.Error:
        return
    if origin and confirmations:
        r.ok("the fact store keeps origins and confirmations — items carry `origin`, the confirm section is on")
    else:
        r.ok("the fact store keeps no origins or confirmations yet (holographic older than 0.15.0, or not opened "
             "by it since the update) — no `origin` on items, the confirm section stays silent")


def _check_holographic_settings(home, dream, r):
    """Two provider settings the dream has to say something about (holographic >= 0.14).

    Neither breaks the pass; both change what a reader of the nightly report should expect,
    and `mirror_memory_writes` makes the pass feed itself."""
    embeddings = str(dream._hermes_plugin_setting("embeddings", home) or "").strip().lower()
    if embeddings in ("on", "true", "yes", "1"):
        r.ok("holographic search by meaning is on — the pass itself still reads words only "
             "(vectors are the provider's business); keywords stay the offline path when the "
             "embeddings endpoint is unreachable")
    mirror = str(dream._hermes_plugin_setting("mirror_memory_writes", home) or "").strip().lower()
    if mirror in ("true", "yes", "1", "on"):
        r.warn("holographic mirror_memory_writes is true — every memory entry becomes a fact, so "
               "the pass's own promotions come back as new facts (and prefetch injects what the "
               "system prompt already holds in full). The provider's default is false")
    floor = dream.holographic_min_trust(home)
    if dream.FEEDBACK_FLOOR_EXPLICIT:
        if floor is not None and abs(floor - dream.FEEDBACK_TRUST_FLOOR) > 1e-9:
            r.ok(f"holographic min_trust_threshold is {floor:g}, but gates.feedback_trust_floor "
                 f"{dream.FEEDBACK_TRUST_FLOOR:g} in dreaming.json overrides it for trust_feedback")
    elif floor is not None and abs(floor - 0.3) > 1e-9:
        r.ok(f"holographic min_trust_threshold is {floor:g} — trust_feedback uses that floor, "
             "not the 0.3 default")


def check_extra_fact_sources(dream, r):
    """One line per `extra_fact_sources` entry (3.9.0): present, absent (the pass skips it), unreadable, or
    left out by `extra_fact_sources_settings` (the raw list is compared with the validated one, entry by entry)."""
    raw = dream.SETTINGS.CONFIG.get("extra_fact_sources")
    if raw is None:
        return
    if not isinstance(raw, list):
        r.bad("extra_fact_sources is not a list — every entry is ignored")
        return
    valid = dream.extra_fact_sources_settings(quiet=True)
    kept_labels = set()  # the labels of the entries kept before this one, as the pass checks them (3.12.0)
    pending = list(valid)  # each validated entry is matched once, so a repeated entry is reported as ignored
    for n, entry in enumerate(raw, 1):
        if entry in pending:
            pending.remove(entry)
            kept_labels.add(entry["label"])
            continue
        problem = dream._extra_entry_problem(entry, kept_labels) or "not kept"
        r.bad(f"extra_fact_sources entry {n} is ignored by the pass: {problem}")
    for entry in valid:
        label, kind = entry["label"], entry["fact_source"]
        path = dream._resolve_store_path(entry["fact_store_path"])
        if not os.path.exists(path):
            r.warn(f"extra fact source '{label}' ({kind}): {path} does not exist yet — the pass skips it")
            continue
        cols = dict(dream.DEFAULT_FACT_COLUMNS, **(entry.get("fact_columns") or {}))
        try:
            count = len(dream._read_generic_facts(path, kind, cols, entry.get("fact_table")))
        except (OSError, ValueError, sqlite3.Error) as exc:
            r.bad(f"extra fact source '{label}' ({kind}): {path} cannot be read: {exc}")
            continue
        r.ok(f"extra fact source '{label}' ({kind}): {path}, {count} facts")


def check_fact_source(home, dream, r):
    check_extra_fact_sources(dream, r)
    try:
        source = dream.fact_source()
    except ValueError as exc:
        r.bad(str(exc))
        return
    if source == "none":
        r.ok("fact_source 'none' — the dream reviews the memory files only (no candidates to promote)")
        return
    path = dream.fact_store_path()
    if source != "holographic":
        if not path:
            r.bad(f"fact_source '{source}' needs fact_store_path in dreaming.json")
        elif not os.path.exists(path):
            r.warn(f"fact_source '{source}': {path} does not exist yet — the pass treats it as empty")
        else:
            r.ok(f"fact_source '{source}', store present ({path}); extraction stays off "
                 "(it feeds the holographic store only)")
        return
    provider = _memory_provider(home, dream)
    readable = dream._hermes_config_text(str(home))  # "" no file, None unreadable
    if provider is None and readable and "memory" in dream.hermes_config_unread(str(home)):
        r.warn(f"memory: of {home / 'config.yaml'} cannot be read for sure without PyYAML — the extraction job "
               "stays asleep rather than guess the provider; run the check with Hermes' own Python (it has "
               "PyYAML) or write the block in plain `key: value` lines")
    elif provider is None:
        r.warn(f"cannot read {home / 'config.yaml'} — check that memory.provider is set")
    elif provider != "holographic":
        # Hermes ships the holographic provider but leaves memory.provider empty.
        # Without it there is no fact store: the pass still reviews the memory
        # files, but promotions/new_facts/conflicts stay empty forever.
        advice = ("Set 'memory.provider: holographic', point fact_source at your own export, "
                  "or set fact_source to 'none'. NOTE: holographic left the Hermes core on "
                  "2026-10-11 (v0.21.7) — install it as a plugin: hermes plugins install holographic "
                  "(itpartypattaya/hermes-plugin-holographic); if `hermes update` turned memory off, "
                  "see that README. 'none' needs nothing and keeps the nightly memory review working")
        if _write_approval(home, dream):
            # Worth saying before the advice is taken: `fact_store` writes to
            # memory_store.db directly, and the approval gate covers MEMORY.md,
            # USER.md and skills — not the provider (external review, 2026-10-07).
            advice = ("⚠️ memory.write_approval is ON, and the holographic provider writes facts "
                      "through `fact_store` — a channel the approval gate does NOT cover (it gates "
                      "MEMORY.md, USER.md and skills), including from cron; its prefetch then feeds "
                      "those facts into ordinary turns. If that is not what you want, set "
                      "fact_source to 'none' and keep the nightly memory review only")
        r.warn(f"memory.provider is {provider or 'not set'} — there is no holographic fact store, so "
               f"promotions stay empty. {advice}")
    elif not path:
        pass  # the store's block cannot be read for sure: fact_store_note below says so
    elif os.path.exists(path):
        r.ok(f"memory provider 'holographic', fact store present ({path})")
        _check_holographic_version(home, r)
        _check_holographic_origins(path, r)
    else:
        r.warn(f"memory provider 'holographic', but no {path} yet — the pass treats it as empty; "
               "the file appears with the first stored fact")
    if provider == "holographic":
        note = dream.fact_store_note(home)
        if note:
            r.warn(note)
        _check_holographic_settings(home, dream, r)


def check_judge(home, dream, r):
    """The optional cloud judge (3.3.0): off sends nothing; on, say to whom, from which chats, and whether each
    provider's key is there (never its value). A section the pass refuses is a problem: the judge stays off."""
    js = dream.SETTINGS.JUDGE
    if js.problem:
        r.bad(f"{js.problem} — the cloud judge stays off until dreaming.json is fixed")
        return
    if js.mode == "off":
        r.ok("cloud judge off (the default): nothing leaves this machine")
        return
    judge = dream._load_judge()
    keyed = []
    for p in js.providers:
        env = judge.PROVIDERS[p]["env"]
        # Only the .env line counts: Hermes keeps provider keys out of the environment of cron scripts, and
        # terminal.env_passthrough refuses them too, so a key exported here is not there at night.
        if judge.env_file_key(env, str(home)):
            keyed.append(p)
        elif (os.environ.get(env) or "").strip():
            r.warn(f"cloud judge: {env} is set in this terminal only — Hermes keeps provider keys out of cron "
                   f"scripts, so the nightly pass reads it from {home / '.env'} alone and {p} is off every night; "
                   f"put the line there")
        else:
            r.warn(f"cloud judge: no {env} in {home / '.env'} — {p} is off every night")
    chats = ("the trusted and private chats" if js.send_trusted
             else ", ".join(sorted(js.send_from)) or "no chat")
    r.ok(f"cloud judge {js.mode}: asks {' then '.join(js.providers)}; may send the fact and the person's own "
         f"words from {chats}, sources {', '.join(sorted(js.send_sources)) or 'none'}"
         + (", sessions without a chat" if js.send_no_chat_sessions else ""))
    if not keyed:
        r.bad("cloud judge: no provider has a key — every night is degraded and the agent is alerted")
    if not js.send_sources or not (js.send_trusted or js.send_from or js.send_no_chat_sessions):
        r.warn("cloud judge: send_from / send_sources leave nothing to send — nothing is judged")


def _same_setting(a, b):
    if b is None:
        return False
    if a == b:
        return True
    norm = lambda p: os.path.normcase(os.path.abspath(os.path.expanduser(p)))  # noqa: E731
    return norm(a) == norm(b)


def check_terminal_settings(home, dream, r):
    """DREAM_* settings exported in this terminal that the night will not see. The gates run in the gateway's
    environment, which loads <home>/.env, not in this terminal's; the same value in .env is what the night sees too
    and is not named (agent-dreaming 0.8.3 warned about such a variable and had to take it back)."""
    env_file = home / ".env"
    file_key = dream._load_judge().env_file_key
    for name in sorted(n for n in os.environ if n.upper().startswith("DREAM_")):
        here = os.environ[name].strip()
        if not here:
            continue
        there = file_key(name, str(home))
        if _same_setting(here, there):
            continue
        if name.upper() == "DREAM_CONFIG":
            night = f"reads {there or home / 'dreaming.json'} instead"
        else:
            night = f"uses {there!r} from there" if there else "runs without it"
        where = f"to another value than in {env_file}" if there else "in this terminal only"
        r.warn(f"{name} is set {where} — the cron gates run in Hermes' environment, which reads {env_file}, not "
               f"this terminal, so the night {night}. Put the line in {env_file} (or in the gateway service's "
               "environment), or leave it out")


def _load_install_cron(home):
    spec = importlib.util.spec_from_file_location("_install_cron_for_check",
                                                  SKILL_DIR / "scripts" / "install_cron.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.HOME = Path(home)
    return mod


def check_jobs(home, check_only, r):
    ic = _load_install_cron(home)
    try:
        listed = ic.read_jobs(home)
        expected_roles = ic.expected_roles(home)
        groups, findings = ic.inventory(listed, expected_roles)
    except (OSError, ValueError, TypeError, SystemExit) as exc:
        r.bad(f"cannot inspect dreaming cron jobs: {exc}")
        return
    for level, message in findings:
        if level == "info" or (not check_only and not listed and "missing" in message):
            print(f"  -- {message}")
        elif level == "problem":
            r.bad(message)
        else:
            r.warn(message)
    for group in groups.values():
        for job in group:
            problem = ic.run_problem(job)
            if problem:
                r.warn(problem)
    if not any(groups[role] for role in ("night", "extract")):
        return
    try:
        with ic.home_environment(home):
            expected, problem = ic.resolve_skill()
    except ic.RegistryError as exc:
        r.warn(f"cannot tell which skill the cron jobs should load: {exc}")
        return
    if problem:
        r.bad(f"the dreaming cron jobs cannot load their skill: {problem}")
        return
    for role in ("night", "extract"):
        for job in groups[role]:
            label = f"job {job.get('id')} ({job.get('script')})"
            try:
                status = ic.prompt_status(job)
                bound = ic.bound_to(job, expected)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                r.bad(f"{label}: cannot inspect prompt/binding: {exc}")
                continue
            if status == "stale-stock":
                r.bad(f"{label}: outdated stock prompt — run install_cron.py to synchronize")
            elif status == "custom":
                r.warn(f"{label}: custom/unknown prompt — preserved; review and migrate manually")
            if bound:
                r.ok(f"{label} loads {expected}" + ("; prompt current" if status == "current" else ""))
            else:
                r.bad(f"{label} has a stale skill binding; this install provides {expected} — run install_cron.py --rebind")


def check_core(home, r):
    # Hermes >= 0.21 gives cron sessions memory like any other session, so the
    # extraction job can call the provider's fact_store. Older cores keep the
    # provider out of cron: the dream still works, extraction cannot (read-only
    # check; nothing here touches the core — see references/cron-memory.md).
    sched = home / "hermes-agent" / "cron" / "scheduler.py"
    try:
        text = sched.read_text(encoding="utf-8")
    except OSError:
        r.warn(f"no {sched} — cannot tell whether cron sessions may touch memory")
        return
    # The check reads the core's source, so it says only what it finds: a layout it does not know is "cannot
    # tell", not "upgrade" — a reformatted `skip_memory = False` would otherwise have told a current Hermes it was
    # too old (2.9.7).
    setting = r"^[ \t]*skip_memory[ \t]*=[ \t]*{}[ \t]*,?[ \t]*(?:#.*)?$"
    if re.search(setting.format("False"), text, re.MULTILINE):
        r.ok("core gives cron jobs memory natively (Hermes >= 0.21) — the extraction job can use fact_store")
    elif not re.search(setting.format("True"), text, re.MULTILINE):
        r.warn(f"cannot tell from {sched} whether cron sessions get memory (no `skip_memory=` line this check "
               "knows) — Hermes >= 0.21 gives them memory; if the extraction job stores nothing, check that")
    else:
        r.warn("this Hermes keeps memory providers out of cron sessions: the nightly dream works, "
               "but the extraction job cannot call fact_store — upgrade to Hermes >= 0.21, or "
               "install the jobs with --extract-schedule \"\"")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Install / verify the dreaming cron gates")
    ap.add_argument("--check", action="store_true", help="verify only, change nothing")
    ap.add_argument("--hermes-home", default=None,
                    help="Hermes home (default: $HERMES_HOME or ~/.hermes)")
    args = ap.parse_args(argv)
    # The marks (✓ ! ✗) on a console code page that has none: piped on Windows (`install.py --check | tail`) the
    # check died on the first ✗ with UnicodeEncodeError instead of saying what was wrong (review of 2026-11-17).
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    home = Path(args.hermes_home or os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    cfg = Path(os.environ.get("DREAM_CONFIG") or home / "dreaming.json")

    print("== hermes-dreaming installer ==")
    print(f"   skill:       {SKILL_DIR}")
    print(f"   HERMES_HOME: {home}")
    if not home.is_dir():
        print(f"  ✗ {home} does not exist — pass --hermes-home or set HERMES_HOME")
        return 1

    r = Report()
    if cfg.exists():
        check_config(cfg, True, r)
        if r.bad_n:
            return 1  # validate before any gate/config writes
    check_gates(home, args.check, r)
    if not cfg.exists():
        check_config(cfg, args.check, r)
    dream = _load_dream(home, cfg)
    check_terminal_settings(home, dream, r)
    check_dry_run(dream, cfg, r)
    check_core(home, r)
    check_fact_source(home, dream, r)
    check_judge(home, dream, r)
    check_jobs(home, args.check, r)

    print(f"\n== {r.ok_n} ok, {r.warn_n} warning(s), {r.bad_n} problem(s) ==")
    if not r.bad_n and not args.check:
        ic = _load_install_cron(home)
        command = ic.command_line([ic.hermes_python(home), SKILL_DIR / "scripts" / "install_cron.py",
                                   "--hermes-home", home, "--deliver", "local", "--dry-run"])
        print("\nNext — create the cron jobs (the CLI cannot set enabled_toolsets, so use the "
              "installer):\n\n"
              f"  {command}\n"
              "  # happy with the plan? run it again without --dry-run")
    return 1 if r.bad_n else 0


if __name__ == "__main__":
    raise SystemExit(main())
