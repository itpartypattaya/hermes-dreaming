#!/usr/bin/env python3
"""dream-apply.py — apply the memory edits a dream night proposed, without the model calling the tool.

Why this exists: on a small local model the nightly dream spends most of its budget on failed or
malformed `memory` tool calls (no-match old_text, wrong tool names, budget refusals). With
`ops_apply` enabled the night runs without tools, on a short prompt of its own: the pre-check numbers
every durable entry in `memory_entries` ({n, target, text}), the model writes the changes into one fenced
```dream-ops JSON block at the end of its final answer (each patch/remove names an entry by its
number `n`; an add carries the new entry), and this script — a plain `no_agent` cron job that runs
after the night, every 15 minutes through the night so a slow night is not missed — applies an op
only while that numbered entry is still exactly the text the night was shown, fits the batch into
the char budget, and applies it through the core `memory_tool` batch path (one atomic call per
store, the same caller path a model's tool call takes, so scanning, write-approval and locking stay
in effect). The edits of one file go in one call: the core checks the size per call, so a merge fits
into a file that is nearly full. Only a remove whose patch or add is in the other file waits for it,
in a second call. Ops that share a `group` label apply together or not at all (a merge: patch one
entry, remove another), and a remove without a group is skipped when any add or patch of the block
was skipped. A skipped item does not stay on the night's cooldown: the keys the night recorded for
what it could have written (`seen._pending`) are cleared so the next night shows them again.

Only the NEWEST dream session is looked at, only once it has finished, and only its final answer; a block
is applied once, also when a run is cut off half way (it is then said, not repeated) —
the session id and the block's hash are kept in the report file's `ledger`, a block whose JSON could
not be read included (its error is then printed once, not every 15 minutes). With
`ops_apply.enabled` not true the script does nothing (exit 0). The report file holds no entry text:
action, number and result only (the text goes to stdout).

Two more things the night cannot do without tools. Its votes on facts (`trust_feedback`, `confirm` of
cache/dream.json, each with its ready call) are cast here, once a night, through the memory provider the
way a model's fact_feedback goes. And a night that ended without an answer, a reasoning model out of
output tokens for one, is said, once.

    python3 dream-apply.py                    apply the newest night's block and report what happened
    python3 dream-apply.py --dry-run          plan and report, change nothing
    python3 dream-apply.py --from-text FILE   take the night's answer from FILE instead of state.db
    python3 dream-apply.py --entries FILE     numbered entries (memory_entries JSON) for --from-text
    python3 dream-apply.py --config PATH      dreaming config (default $DREAM_CONFIG or
                                              $HERMES_HOME/dreaming.json)

Standard library only; the core memory store is imported from $HERMES_HOME/hermes-agent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Optional

SCRIPT_VERSION = "2.2.0"

MAX_CHANGES = 6          # ops in one night's block
MAX_ADDS = 3             # new entries in one night's block
WINDOW_HOURS = 36        # how far back the newest night may be
LEDGER_KEEP = 30         # applied blocks remembered (session + hash)
NIGHT_PROMPT_MARKER = "nightly dream JSON"   # the stock DREAM_PROMPT opens with this
# Both fences on lines of their own (the closing one may end the last line of JSON): a fact quoted in the report can hold
# a whole block, and there other text stands on one of these lines.
OPEN_RE = re.compile(r"^[ \t]*```dream-ops", re.M | re.I)
FENCE_RE = re.compile(OPEN_RE.pattern + r"[ \t]*\r?\n(.*?)```[ \t]*\r?$", re.S | re.M | re.I)
# An edit written outside the block: said, never applied. It may be a draft, or a text the answer quotes.
EDIT_RE = re.compile(r"""\{(?=[^{}]*["'](?:n|content)["']\s*:)[^{}]*["']action["']\s*:\s*["'](?:add|patch|replace|update|edit|remove|delete)["']""",
                     re.I)
ENTRY_DELIMITER = "\n§\n"
LEADING_DELIMITER_RE = re.compile("^[\\s\ufeff]*§[ \t]*\r?\n")
ACTIONS = ("add", "patch", "remove")
TARGETS = {"memory": "MEMORY.md", "user": "USER.md"}
STATE_FILES = {"seen": "cache/dream-seen.json", "asked": "cache/dream-asked.json", "apply": "cache/dream-apply.json"}
# The buckets of dream-seen.json whose items end in a memory edit: what a skipped edit gives back.
EDIT_BUCKETS = ("new_facts", "promotions", "conflicts")
# Items the night dealt with itself: a vote or keywords (fact_feedback, fact_store), a question in its report.
# Never given back here: shown again, the same fact would get a second vote.
# What Hermes itself writes into an assistant row (dream.py's HARNESS_INSERTS): dream.py counts a night with nothing
# else as unanswered and shows its items again, so it is no answer here either.
HARNESS_INSERTS = (
    "[Your active task list was preserved across context compression]",
    "Your request was not processed. Send it again if you still want me to carry it out.",
    "This turn did not complete. Some actions may already have run; verify their effects",
    "Operation interrupted: waiting for model response (",
    "Operation interrupted.",
)
VOTE_BUCKETS = ("trust_feedback", "confirm")     # of cache/dream.json: items with a ready fact_feedback call
KEPT_BUCKETS = ("trust_feedback", "confirm", "confirm_ask", "keywords_needed", "fact_decays")


def _hermes_home() -> Path:
    """$HERMES_HOME, else the home this gate was installed into (`<home>/scripts/`), else ~/.hermes."""
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env).expanduser()
    here = Path(__file__).resolve().parent
    if here.name == "scripts" and (here.parent / "config.yaml").is_file():
        return here.parent
    return (Path.home() / ".hermes").expanduser()


# ── config ────────────────────────────────────────────────────────────────────────────────

def config_file(home: Path, config_path: str | None = None) -> Path:
    """--config, else $DREAM_CONFIG (what dream.py and dream-precheck.py read), else <home>/dreaming.json."""
    if config_path:
        return Path(config_path)
    env = os.environ.get("DREAM_CONFIG")
    return Path(env) if env else home / "dreaming.json"


def load_ops_config(home: Path, config_path: str | None = None) -> dict[str, Any]:
    """Read the `ops_apply` section of dreaming.json (or a --config path). Never raises."""
    path = config_file(home, config_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    section = data.get("ops_apply")
    return section if isinstance(section, dict) else {}


def state_path(home: Path, key: str, config_path: str | None = None) -> Path:
    """Path of a state file as dream.py has it: $DREAM_<KEY>_STATE, else `state.<key>` from dreaming.json (default
    cache/dream-<key>.json, relative to home)."""
    env = os.environ.get(f"DREAM_{key.upper()}_STATE")
    if env:
        return Path(env)
    path = config_file(home, config_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    state = data.get("state") if isinstance(data, dict) else None
    rel = state.get(key) if isinstance(state, dict) else None
    p = Path(rel) if isinstance(rel, str) and rel else Path(STATE_FILES[key])
    return p if p.is_absolute() else home / p


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_private(path: Path, text: str) -> None:
    """Write `text` to `path`, readable by the owner only, whole or not at all (dream.py's writer): a file cut
    off half way would read as "no state" — no ledger, no cooldowns."""
    path = Path(os.path.realpath(path))         # a symlinked file is written through, not replaced
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"       # the name by which the forget sweep knows what a killed run left
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ── parsing the model's block ─────────────────────────────────────────────────────────────

def proposes_edits(text: str) -> bool:
    return bool(OPEN_RE.search(text or "") or EDIT_RE.search(text or ""))


def parse_ops_block(text: str) -> list[dict[str, Any]]:
    """Return the validated ops list from the LAST ```dream-ops fence in `text`; an empty list is "no edits", and so is an
    empty block or {}.

    Raises ValueError with a short reason when no block, bad JSON, or a malformed op is found.
    An op is {action, target, n, content, group}; patch/remove name the entry by its number `n`
    (from `memory_entries` the pre-check numbered), add carries `target` + `content`.
    """
    fences = FENCE_RE.findall(text or "")
    outside = "the model wrote its edits outside a ```dream-ops block: none was applied"
    if not OPEN_RE.search(text or "") and proposes_edits(text):
        raise ValueError(outside)
    if not fences or proposes_edits(FENCE_RE.split(text)[-1]):      # edits after the block: it is outdated
        raise ValueError("the final answer has no complete ```dream-ops block at its end")
    try:
        data = json.loads(fences[-1].strip() or "[]")
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"dream-ops block is not valid JSON: {exc}") from exc
    if isinstance(data, list) or data == {}:
        data = {"ops": data or []}
    if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
        raise ValueError('dream-ops block must be an object with an "ops" list')
    if not data["ops"] and EDIT_RE.search(text):
        raise ValueError(outside)
    ops: list[dict[str, Any]] = []
    for i, op in enumerate(data["ops"], 1):
        if not isinstance(op, dict):
            raise ValueError(f"op {i} is not an object")
        action = str(op.get("action") or "").strip().lower()
        target = str(op.get("target") or "").strip().lower()
        if action not in ACTIONS:
            raise ValueError(f"op {i}: unknown action (use add, patch or remove)")
        content = op.get("content")
        content = content.strip() if isinstance(content, str) else ""
        n_raw = op.get("n")
        n: Optional[int] = None         # a whole number, or its digits in quotes; 1.9 is not entry 1
        if isinstance(n_raw, int) and not isinstance(n_raw, bool):
            n = n_raw
        elif isinstance(n_raw, str) and re.fullmatch(r"\s*[0-9]+\s*", n_raw):
            n = int(n_raw)
        group = op.get("group")
        group = group.strip() if isinstance(group, str) and group.strip() else None
        if action == "add":
            target = target or "memory"
            if target not in TARGETS:
                raise ValueError(f"op {i}: unknown target (use memory or user)")
            if not content:
                raise ValueError(f"op {i} (add): content is required")
        else:
            if target and target not in TARGETS:
                raise ValueError(f"op {i}: unknown target (use memory or user)")
            if n is None or n < 1:
                raise ValueError(f"op {i} ({action}): n is required — the entry's number in memory_entries")
            if action == "patch" and not content:
                raise ValueError(f"op {i} (patch): content is required")
        ops.append({"action": action, "target": target, "n": n, "content": content, "group": group})
    return ops


# ── the pre-check's numbered entries ──────────────────────────────────────────────────────

def numbered_entries(entries: Any) -> dict[int, dict[str, str]]:
    """{n: {"target", "text"}} from the pre-check's `memory_entries` list."""
    out: dict[int, dict[str, str]] = {}
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict):
            continue
        n = item.get("n")
        text = item.get("text")
        target = item.get("target")
        if (isinstance(n, int) and not isinstance(n, bool) and n >= 1 and isinstance(text, str)
                and text.strip() and target in TARGETS):
            out[n] = {"target": target, "text": text.strip()}
    return out


def night_payload(prompt_text: str) -> dict[str, Any]:
    """The pre-check payload in the night's prompt, {} without one.

    A skill the person attached comes first, with code blocks of its own, so fences are not a reliable
    frame: walk every JSON object in the text and take the first one that has a `memory_entries` list.
    """
    text = prompt_text or ""
    decoder = json.JSONDecoder()
    i = text.find("{")
    while i != -1:
        try:
            data, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(data, dict) and isinstance(data.get("memory_entries"), list):
            return data
        i = text.find("{", end)
    return {}


def extract_memory_entries(prompt_text: str) -> dict[int, dict[str, str]]:
    """The numbered entries of the night's payload."""
    return numbered_entries(night_payload(prompt_text).get("memory_entries"))


# ── finding the night's answer ────────────────────────────────────────────────────────────

def find_night(state_db: Path, window_hours: float = WINDOW_HOURS) -> tuple[Optional[dict[str, Any]], str]:
    """(night, note): the NEWEST dream session, once it has finished.

    night = {"session", "text" (the FINAL answer, "" without one), "payload", "hash", "block", "cut_off"}.
    "block": some message proposes edits (`proposes_edits`). A block of an earlier message is not applied: the night
    may have dropped it since. Such a night, or one cut off inside the block, does not parse, so it is said
    once and its items come back. "cut_off": the answer ended at the output limit.
    A session still running (no `ended_at`), older than `window_hours` or without numbered entries gives
    (None, note): the earlier nights are never looked at.
    """
    if not state_db.is_file():
        return None, f"state.db not found at {state_db}"
    try:
        conn = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as exc:
        return None, f"cannot read state.db: {exc}"
    try:
        row = conn.execute(
            "select s.id, s.started_at, s.ended_at from sessions s where s.source = 'cron' "
            "  and exists (select 1 from messages m where m.session_id = s.id and m.role = 'user' "
            "              and m.content like ?) "
            "order by s.started_at desc limit 1",
            (f"%{NIGHT_PROMPT_MARKER}%",),
        ).fetchone()
        if not row:
            return None, "no dream session in state.db"
        session_id, started, ended = row[0], float(row[1] or 0), row[2]
        if ended is None:
            return None, f"newest dream session ({str(session_id)[:18]}) has not finished — nothing applied"
        if started < time.time() - window_hours * 3600:
            return None, (f"newest dream session ({str(session_id)[:18]}) is older than {window_hours:g}h "
                          "— nothing applied")
        prompt = conn.execute(
            "select content from messages where session_id = ? and role = 'user' and content like ? "
            "order by id limit 1", (session_id, f"%{NIGHT_PROMPT_MARKER}%")).fetchone()
        payload = night_payload(prompt[0] if prompt else "")
        if not payload:         # the mode was off then, or the pass failed: the night has no edits to hand over
            return None, f"newest dream session ({str(session_id)[:18]}) was not one of apply mode"
        # An answer as dream.py's `_agent_answers` counts one: not the text before a tool call, not a failed turn.
        columns = {r[1] for r in conn.execute("pragma table_info(messages)")}
        final = " and ".join(["trim(coalesce(content, '')) != ''"]
                             + (["coalesce(tool_calls, '') = ''"] if "tool_calls" in columns else [])
                             + (["coalesce(display_kind, '') != 'failed_turn'"] if "display_kind" in columns else []))
        rows = conn.execute(
            f"select content, {final}, {'finish_reason' if 'finish_reason' in columns else 'null'} from messages "
            "where session_id = ? and role = 'assistant' order by id desc", (session_id,)).fetchall()
        text, finish = next(((content, finish) for content, is_final, finish in rows
                             if is_final and not any(x in content for x in HARNESS_INSERTS)), ("", None))
        block = any(proposes_edits(content) for content, _, _ in rows)
        return ({"session": session_id, "text": text, "payload": payload, "block": block,
                 "cut_off": finish == "length", "hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]},
                f"session {str(session_id)[:18]}" if block else
                f"newest dream session ({str(session_id)[:18]}) has no dream-ops block")
    except sqlite3.Error as exc:
        return None, f"cannot read state.db: {exc}"
    finally:
        conn.close()


# ── the ledger of applied blocks ──────────────────────────────────────────────────────────

def _report_path(home: Path) -> Path:
    return state_path(home, "apply")


def _load_report(home: Path) -> dict[str, Any]:
    data = _read_json(_report_path(home))
    return data if isinstance(data, dict) else {}


def _load_ledger(home: Path) -> list[dict[str, Any]]:
    ledger = _load_report(home).get("ledger")
    return [r for r in ledger if isinstance(r, dict)] if isinstance(ledger, list) else []


def _handled_before(ledger: list[dict[str, Any]], session: Any, block_hash: str) -> Optional[dict[str, Any]]:
    return next((r for r in ledger if r.get("session") == session and r.get("hash") == block_hash), None)


def _remember(ledger: list[dict[str, Any]], session: Any, block_hash: str, result: str) -> dict[str, Any]:
    """Put the block into the ledger so no later run handles it again (a broken block too: its
    error is printed once, not every 15 minutes)."""
    row = {"session": session, "hash": block_hash, "at": int(time.time()), "result": result}
    ledger.append(row)
    del ledger[:-LEDGER_KEEP]
    return row


def _nothing_applied(report: dict[str, Any], display: list[str], reason: str) -> None:
    report["ops"] = -1
    report["skipped"] = [{"action": None, "target": None, "n": None, "result": "skipped", "reason": reason}]
    display.append(f"- {reason}")


# ── entries and planning (pure, unit-testable) ────────────────────────────────────────────

def read_entries(home: Path, target: str) -> list[str]:
    """Entries of MEMORY.md / USER.md, split the way the core store splits them."""
    path = home / "memories" / TARGETS[target]
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    raw = LEADING_DELIMITER_RE.sub("", raw, count=1)
    return [line.strip() for line in raw.split(ENTRY_DELIMITER) if line.strip()]


def plan_target(entries: list[str], recs: list[dict[str, Any]], shown: dict[int, dict[str, str]],
                char_limit: Optional[int]) -> None:
    """Fill `core` / `reason` of each record in `recs` (this target's ops) against a working copy.

    A patch/remove op (op["n"]) applies only while the entry is still exactly the text the pre-check
    numbered for that n — an entry edited, deleted or duplicated since is skipped. Reasons carry no
    entry text (the report file must not hold any); the skipped line printed to stdout does.
    """
    working = list(entries)
    for rec in recs:
        op = rec["op"]
        action = op["action"]
        if action == "add":
            content = op["content"]
            rec["text"] = content
            if content in working:
                rec["reason"] = "add skipped: an entry with this text is already present"
                rec["handled"] = content in entries      # not when it is there only as this block would make it
                continue
            working.append(content)
            rec["core"] = {"action": "add", "content": content}
            continue
        entry = shown.get(op["n"])
        if entry is None:
            rec["reason"] = f"{action} skipped: entry {op['n']} is not in the memory_entries the night was shown, or its text was hidden"
            continue
        rec["text"], rec["target"] = entry["text"], entry["target"]
        if op["target"] and op["target"] != entry["target"]:
            rec["reason"] = f"{action} skipped: entry {op['n']} is in {entry['target']}, not {op['target']}"
            continue
        hits = [i for i, e in enumerate(working) if e == entry["text"]]
        if not hits:
            rec["reason"] = (f"{action} skipped: entry {op['n']} is no longer the text the night was "
                             "shown (changed since the pre-check)")
            continue
        if len(hits) > 1:
            rec["reason"] = (f"{action} skipped: the text of entry {op['n']} appears "
                             f"{len(hits)} times in the file")
            continue
        idx = hits[0]
        old_text = working[idx]
        if action == "remove":
            working.pop(idx)
            rec["core"] = {"action": "remove", "old_text": old_text}
        elif op["content"] == old_text:
            rec["reason"] = "patch skipped: content equals the entry"
            rec["handled"] = True
        else:
            working[idx] = op["content"]
            # core has no batch "replace": a patch whose old_text is the whole entry swaps it
            rec["core"] = {"action": "patch", "old_text": old_text, "content": op["content"]}
    recheck_handled(recs, working)
    if char_limit:
        _fit_budget(entries, recs, char_limit)


def recheck_handled(recs: list[dict[str, Any]], entries: list[str]) -> None:
    """An op with nothing to change counts as applied only while its text is in the file: another op of the block,
    or the person, may take it out — and a remove that counts on it would take the last copy."""
    for rec in recs:
        if rec.get("handled") and rec["op"]["content"] not in entries:
            rec["handled"] = False
            rec["reason"] = f"{rec['op']['action']} skipped: its text was there already, but does not stay in the file"


def _final_size(entries: list[str], planned: list[dict[str, Any]]) -> int:
    working = list(entries)
    for op in planned:
        if op["action"] == "add":
            if op["content"] not in working:
                working.append(op["content"])
            continue
        if op["old_text"] not in working:
            continue
        idx = working.index(op["old_text"])
        if op["action"] == "remove":
            working.pop(idx)
        else:
            working[idx] = op["content"]
    return len(ENTRY_DELIMITER.join(working))


def _fit_budget(entries: list[str], recs: list[dict[str, Any]], char_limit: int) -> None:
    """Drop adds, then patches, from last to first until the store's char limit is met."""
    for action_kind in ("add", "patch"):
        while True:
            planned = [r for r in recs if r["core"] is not None]
            if not planned or _final_size(entries, [r["core"] for r in planned]) <= char_limit:
                return
            idx = next((i for i in range(len(planned) - 1, -1, -1)
                        if planned[i]["core"]["action"] == action_kind), None)
            if idx is None:
                break
            rec = planned[idx]
            rec["reason"] = f"{action_kind} skipped: store would exceed its {char_limit}-char limit"
            rec["core"] = None


def merge_label(rec: dict[str, Any], recs: list[dict[str, Any]]) -> Optional[str]:
    """The `group` of a remove, None when no add or patch of the block has it: the model labelled one half of
    the merge only, so the label does not say which text took the entry over."""
    group = rec["op"].get("group")
    return group if group and any(r["op"]["action"] != "remove" and r["op"].get("group") == group
                                  for r in recs) else None


def drop_failed_groups(recs: list[dict[str, Any]]) -> None:
    """Ops that share a `group` label apply together or not at all (a merge: patch + remove). An op with
    nothing to change is as good as applied: its text is in the file."""
    failed = {r["op"].get("group") for r in recs
              if r["core"] is None and not r.get("handled") and r["op"].get("group")}
    if not failed:
        return
    for r in recs:
        g = r["op"].get("group")
        if r["core"] is not None and not r.get("written") and g in failed:
            r["reason"] = (f"{r['op']['action']} skipped: another op of its group was skipped "
                           "— a group applies together or not at all")
            r["core"] = None


def drop_ungrouped_removes(recs: list[dict[str, Any]]) -> None:
    """A small model sometimes forgets the `group` label: when any add or patch of the block was
    skipped, a remove without a group may be half of a merge whose other half is gone — skip it too. So is any
    remove of a block without an add or a patch: nothing took the entry's text over."""
    changes = [r for r in recs if r["op"]["action"] in ("add", "patch")]
    if changes and not any(r["core"] is None for r in changes):      # one that changes nothing too: is this its merge?
        return
    for r in recs:
        if (r["core"] is not None and not r.get("written") and r["op"]["action"] == "remove"
                and not merge_label(r, recs)):
            r["reason"] = ("remove skipped: an add or patch of this block was skipped — a remove "
                           "without a group (or alone in it) is not applied then" if changes else
                           "remove skipped: no patch or add in the block takes the entry's text over")
            r["core"] = None


def waits_for_other_file(rec: dict[str, Any], recs: list[dict[str, Any]]) -> bool:
    """A remove whose patch or add is in the other file (without a label: may be in the other file) goes
    after that file is written — the core can still refuse it, and the entry would be lost."""
    if rec["op"]["action"] != "remove":
        return False
    group = merge_label(rec, recs)
    return any(r["core"] is not None and r["op"]["action"] != "remove" and r["target"] != rec["target"]
               and (not group or r["op"].get("group") == group) for r in recs)


def settle_plan(recs: list[dict[str, Any]], entries: dict[str, list[str]], limits: dict[str, int]) -> None:
    """Drop ops until the plan holds as it will be written. The room of a waiting remove is not there yet when
    its file is written, and dropping one op can take a group, a remove and its room with it — so repeat."""
    while True:
        planned = sum(r["core"] is not None for r in recs)
        drop_failed_groups(recs)
        drop_ungrouped_removes(recs)
        for target, present in entries.items():
            if limits.get(target):
                _fit_budget(present, [r for r in recs if r["target"] == target
                                      and not waits_for_other_file(r, recs)], limits[target])
        if sum(r["core"] is not None for r in recs) == planned:
            return


def _in_one_call(recs: list[dict[str, Any]], target: str) -> list[dict[str, Any]]:
    return [r for r in recs if r["core"] is not None and r["target"] == target and not waits_for_other_file(r, recs)]


def dry_run_batches(store, recs: list[dict[str, Any]], entries: dict[str, list[str]],
                    limits: dict[str, int]) -> None:
    """Ask the core about every file before the first one is written: a refusal it can foresee (content scan,
    size, a changed entry) then stops a group that spans both files as a whole."""
    check = getattr(store, "resolve_batch_entries", None) or (lambda target, operations: {
        "success": False, "error": "apply mode needs Hermes 0.22 or newer"})
    for target in TARGETS:
        batch = _in_one_call(recs, target)
        if not batch:
            continue
        result = check(target, _core_ops(batch))
        if not result.get("success"):
            _refuse(batch, target, result)
            settle_plan(recs, entries, limits)
            dry_run_batches(store, recs, entries, limits)      # fewer ops now: ask again
            return


# ── cooldown release for skipped items ────────────────────────────────────────────────────

def _fold(s: str) -> str:
    """Unicode NFC plus ё→е — dream.py's `_fold`, so the cooldown keys match exactly."""
    return unicodedata.normalize("NFC", s or "").replace("ё", "е").replace("Ё", "Е")


def _cooldown_norm(s: str) -> str:
    """dream.py's `_norm`: folded, lower-cased, whitespace collapsed."""
    return re.sub(r"\s+", " ", _fold(s).lower()).strip()


def _md_key(text: str, target: Optional[str] = None) -> str:
    """dream.py's `_entry_key`: the cooldown key of a durable entry."""
    body = _cooldown_norm(text)[:200]
    if target:
        body = f"{target}\0{_cooldown_norm(text)}"
    return hashlib.md5(body.encode("utf-8")).hexdigest()[:16]


def _fact_key(text: str) -> str:
    """dream.py's `_fact_fingerprint`: the cooldown key of a fact's text."""
    return hashlib.md5(_cooldown_norm(text).encode("utf-8")).hexdigest()[:16]


def _cooldown_keys(rec: dict[str, Any]) -> set[str]:
    text = rec.get("text")
    if not isinstance(text, str) or not text.strip():
        return set()
    if rec["op"]["action"] == "add":
        return {_fact_key(text)}
    keys = {_md_key(text)}
    target = rec.get("target")
    if target:
        keys.add(_md_key(text, target))          # an entry whose head repeats another's
    return keys


def _pending_keys(home: Path, config_path: str | None = None) -> set[str]:
    """The keys the last dream pass recorded for the items it could have written to memory
    (`seen._pending`, EDIT_BUCKETS): the cooldown is stored under the candidate fact's text, which a
    reworded entry cannot reproduce."""
    data = _read_json(state_path(home, "seen", config_path))
    pending = data.get("_pending") if isinstance(data, dict) else None
    keys: set[str] = set()
    if not isinstance(pending, dict):
        return keys
    shown = pending.get("seen")
    if isinstance(shown, dict):
        for name in EDIT_BUCKETS:
            v = shown.get(name)
            if isinstance(v, list):
                keys |= {x for x in v if isinstance(x, str)}
    return keys


def _strip_keys(node: Any, keys: set[str]) -> int:
    """Remove `keys` from dicts and from string lists, at any depth, KEPT_BUCKETS left alone (one
    fact has the same key in every bucket); how many went."""
    n = 0
    if isinstance(node, dict):
        for k in [k for k in node if k in keys]:
            node.pop(k)
            n += 1
        for name, v in node.items():
            if name not in KEPT_BUCKETS:
                n += _strip_keys(v, keys)
    elif isinstance(node, list):
        keep = [x for x in node if not (isinstance(x, str) and x in keys)]
        if len(keep) != len(node):
            n += len(node) - len(keep)
            node[:] = keep
    return n


def reopen_cooldowns(home: Path, recs: list[dict[str, Any]], config_path: str | None = None,
                     release_all: bool = False) -> int:
    """Clear the seen/asked cooldown keys of the items whose op was skipped — the item was not
    handled, so the next night shows it again. Returns how many keys went.

    A skipped patch/remove releases the entry's own key (made from the text it named). A skipped add or
    patch also releases what the night could have written (`_pending_keys`): the op does not say which
    fact it came from. So does a block that could not be read at all (`release_all`). An op that had
    nothing to change is handled and releases nothing.
    """
    keys: set[str] = set()
    if release_all:
        keys |= _pending_keys(home, config_path)
    for r in recs:
        if r["core"] is not None or not r["reason"] or r.get("handled"):
            continue
        if r["op"]["action"] != "remove":
            keys |= _pending_keys(home, config_path)
        if r["op"]["action"] != "add":
            keys |= _cooldown_keys(r)
    if not keys:
        return 0
    removed = 0
    for key in ("seen", "asked"):
        path = state_path(home, key, config_path)
        data = _read_json(path)
        if data is None:
            continue
        gone = _strip_keys(data, keys)
        if gone:
            try:
                _write_private(path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
                removed += gone
            except OSError as exc:
                print(f"dream-apply: cooldowns not cleared: {exc}", file=sys.stderr)
    return removed


# ── core store ────────────────────────────────────────────────────────────────────────────

def _hermes_python(home: Path) -> Optional[Path]:
    """Hermes' own interpreter: a POSIX venv, a Windows venv or the container's .venv."""
    for rel in ("hermes-agent/venv/bin/python", "hermes-agent/venv/Scripts/python.exe",
                ".venv/bin/python"):
        p = home / rel
        if p.is_file():
            return p
    return None


def load_core(home: Path):
    """(memory_tool, store) of the running Hermes install, bound to `home`."""
    os.environ["HERMES_HOME"] = str(home)
    core = str(home / "hermes-agent")
    if core not in sys.path:
        sys.path.insert(0, core)
    try:
        from tools.memory_tool import load_on_disk_store, memory_tool  # type: ignore
    except ImportError:
        py = _hermes_python(home)
        if py and Path(sys.executable).resolve() != py.resolve():
            os.execv(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]])
        raise
    return memory_tool, load_on_disk_store()


def _core_ops(recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ops as the core takes them. `matched_entry` pins the whole entry under the core's lock: without it an
    entry the person has just made longer still matches as a part, and the new text would go."""
    return [{**r["core"], "matched_entry": r["core"]["old_text"]} if "old_text" in r["core"] else r["core"]
            for r in recs]


def _refuse(recs: list[dict[str, Any]], target: str, result: dict[str, Any]) -> None:
    """The core's message may quote an entry: it is printed (`detail`), the report file gets a fixed reason."""
    detail = (str(result.get("error") or "").splitlines() or [""])[0][:200]
    for r in recs:
        r["reason"] = f"{r['op']['action']} skipped: the memory store refused the edits of this file"
        r["detail"] = f"{target}: {detail}"
        r["core"] = None


def _apply_target(memory_tool, store, target: str, recs: list[dict[str, Any]],
                  display: list[str]) -> list[dict[str, Any]]:
    """One atomic core batch call for `target`'s planned records. Returns the result records."""
    raw = memory_tool(operations=_core_ops(recs), target=target, store=store)
    try:
        result = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        result = {"success": False, "error": f"unreadable memory_tool result: {str(raw)[:200]}"}
    if not result.get("success"):
        _refuse(recs, target, result)
        return []
    staged = bool(result.get("staged"))
    tag = "staged for approval" if staged else "applied"
    out: list[dict[str, Any]] = []
    for r in recs:
        op = r["core"]
        label = (r.get("text") or op.get("content") or op.get("old_text") or "").replace("\n", " ")[:60]
        display.append(f"✓ {op['action']} {target} ({tag}): {label}…")
        r["written"] = True
        out.append({"action": op["action"], "target": target, "n": r["n"],
                    "result": "staged" if staged else "applied"})
    return out


# ── the night's votes on facts ────────────────────────────────────────────────────────────

def night_votes(home: Path, night: dict[str, Any]) -> list[dict[str, Any]]:
    """The fact_feedback calls dream.py prepared for this night. None for a night that did not answer (the next
    one is offered them again), when another pass has written cache/dream.json since, of a section the night was
    shown itself (its model had the tool then), and for a call without `expect`: it would count for whatever the
    fact says by now."""
    data, payload = _read_json(home / "cache" / "dream.json"), night["payload"]
    if (not night["text"] or not payload.get("generated_at") or not isinstance(data, dict)
            or data.get("generated_at") != payload["generated_at"]):
        return []
    return [item["call"] for bucket in VOTE_BUCKETS if bucket not in payload
            for item in data.get(bucket) or [] if (item.get("call") or {}).get("expect")]


def load_fact_store(home: Path, session: str):
    """The holographic provider, opened as the core opens it for a cron session; None when it is not the memory
    provider in use (the night had no fact_feedback then either)."""
    load_core(home)
    from hermes_cli.config import load_config  # type: ignore
    from plugins.memory import load_memory_provider  # type: ignore

    if (load_config().get("memory") or {}).get("provider") != "holographic":
        return None
    provider = load_memory_provider("holographic", register_skills=False)
    if provider is not None:
        provider.initialize(session, hermes_home=str(home), platform="cron", agent_context="cron")
    return provider


def cast_votes(home: Path, night: dict[str, Any], ledger: list[dict[str, Any]], dry_run: bool) -> dict[str, Any]:
    """Cast the night's votes, once per pass: the ledger has them before the first one, so a run cut off half way
    repeats none. A store that does not open is said once and tried again by the next runs.
    Returns {action: how many, "refused": how many}, {} when there is nothing to say."""
    calls, at = night_votes(home, night), night["payload"].get("generated_at")
    before = _handled_before(ledger, at, "votes")
    if before and before.get("result") == "started" and not dry_run:
        before["result"] = "cut off"
        _save_ledger(home, ledger)
        return {"error": "the last run was cut off while it was casting them; they are not repeated"}
    if before or not calls or dry_run:
        return {"planned": len(calls)} if calls and not before else {}
    votes: dict[str, Any] = {}
    try:        # before the ledger: load_core may start this script anew
        store = load_fact_store(home, night["session"])
    except Exception as exc:  # noqa: BLE001 — the votes are housekeeping: a store that fails must not stop the edits
        if _handled_before(ledger, at, "votes: no store"):
            return {}
        _remember(ledger, at, "votes: no store", "failed")
        _save_ledger(home, ledger)
        return {"error": f"the fact store did not open ({type(exc).__name__})"}      # its message may quote a fact
    if store is None:
        return {}
    row = _remember(ledger, at, "votes", "started")
    try:
        if not _save_ledger(home, ledger):
            return {"error": "the ledger (cache/dream-apply.json) cannot be written"}
        for call in calls:
            answer = json.loads(store.handle_tool_call(call["tool"], {k: v for k, v in call.items() if k != "tool"}))
            # Changed since the pass, read-only for cron jobs, or a provider without this vote: as the night's
            # model was told, such an item is left for another night.
            name = "refused" if answer.get("error") else call["action"]
            votes[name] = votes.get(name, 0) + 1
        row["result"] = "cast"
    except Exception as exc:  # noqa: BLE001 — as above
        votes["error"] = f"the fact store failed ({type(exc).__name__})"
        row["result"] = "failed"
    finally:
        store.shutdown()
    _save_ledger(home, ledger)
    return votes


def _votes_line(votes: dict[str, Any]) -> str:
    parts = [f"{votes[key]} {what}" for key, what in (
        ("planned", "vote(s) waiting, not cast in a dry run"),
        ("unhelpful", "rejected as wrong, now trusted less"), ("confirmed", "said again, confirmed"),
        ("refused", "not counted: changed since, or the fact store does not take the vote")) if votes.get(key)]
    return "; ".join(parts + ([f"votes on facts: {votes['error']}"] if votes.get("error") else []))


def notes_waiting(home: Path, night: dict[str, Any], ledger: list[dict[str, Any]], dry_run: bool) -> int:
    """How many pitfalls wait to become notes, when this night is to say so: once per pass. The night's short prompt
    knows nothing of them, so the line is printed here. A night that did not answer is not counted as said: the next
    pass gives the number again."""
    count, at = night["payload"].get("note_candidates"), night["payload"].get("generated_at")
    if type(count) is not int or count < 1 or not night["text"] or not at or _handled_before(ledger, at, "notes"):
        return 0
    if not dry_run:
        _remember(ledger, at, "notes", "said")
        if not _save_ledger(home, ledger):      # it would be said every 15 minutes
            return 0
    return count


# ── report entries (no entry text) and printed lines (text ok) ────────────────────────────

def _result_entry(rec: dict[str, Any], result: str) -> dict[str, Any]:
    return {"action": rec["op"]["action"], "target": rec["target"], "n": rec["n"], "result": result}


def _skipped_entry(rec: dict[str, Any]) -> dict[str, Any]:
    return {"action": rec["op"]["action"], "target": rec["target"], "n": rec["n"],
            "result": "skipped", "reason": rec["reason"]}


def _snippet(rec: dict[str, Any]) -> str:
    text = rec.get("text")
    if not isinstance(text, str) or not text.strip():
        return ""
    return "«" + text.replace("\n", " ")[:60] + "…»"


def _skipped_lines(recs: list[dict[str, Any]]) -> list[str]:
    lines = []
    for r in recs:
        if r["core"] is not None or not r["reason"]:
            continue
        op = r["op"]
        where = f" {r['target']}" + (f" n={r['n']}" if r.get("n") is not None else "")
        snip = _snippet(r)
        lines.append(f"- {op['action']}{where}: {r['reason']}" + (f" — {snip}" if snip else "")
                     + (f" ({r['detail']})" if r.get("detail") else ""))
    return lines


# ── main ──────────────────────────────────────────────────────────────────────────────────

def run(home: Path, **kw) -> dict[str, Any]:
    """Do one apply pass; return the report dict (also written to cache/dream-apply.json, 0600).

    The file holds action/number/result/ledger only — never an entry text; `_display` carries the
    human-readable lines (with text) for stdout and is not written.
    """
    report = _run_pass(home, **kw)
    if report["ops"] and not kw.get("dry_run"):      # a run with nothing new keeps the last real report
        _write_report(home, report)
    return report


def _run_pass(home: Path, *, from_text: str | None = None, entries: Any = None, dry_run: bool = False,
              window_hours: float = WINDOW_HOURS, memory_tool=None, store=None,
              char_limits: dict[str, int] | None = None, config_path: str | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {"version": SCRIPT_VERSION, "when": int(time.time()), "ops": 0,
                              "applied": [], "skipped": [], "would_apply": [], "reopened": 0,
                              "note": "", "already_applied": False, "_display": []}
    display: list[str] = report["_display"]
    ledger = _load_ledger(home)
    report["ledger"] = ledger
    text = from_text
    shown = numbered_entries(entries) if entries is not None else {}
    session = None
    block_hash = None
    if text is None:
        night, note = find_night(home / "state.db", window_hours)
        report["note"] = note
        if night is None:
            return report
        votes = cast_votes(home, night, ledger, dry_run)
        if votes:
            report["votes"] = votes
        report["notes"] = notes_waiting(home, night, ledger, dry_run)
        unanswered = not night["text"] or night["cut_off"]
        if not night["block"] and not unanswered:
            return report
        before = _handled_before(ledger, night["session"], night["hash"])
        if before and before.get("result") == "started":
            if not dry_run:
                before["result"] = "cut off"
                report["reopened"] = reopen_cooldowns(home, [], config_path, release_all=True)
            _nothing_applied(report, display, "the last run was cut off while it was writing: some edits may be "
                                              "saved, look at MEMORY.md and USER.md; the block is not applied again")
            return report
        if before:
            report["note"] = f"{note}: this block was applied already"
            report["already_applied"] = True
            return report
        text, session, block_hash = night["text"], night["session"], night["hash"]
        shown = numbered_entries(night["payload"].get("memory_entries"))
        if unanswered:
            _nothing_applied(report, display, "the night ended without a finished answer: no memory edits. A "
                                              "reasoning model may have used up its output limit before the answer: "
                                              "README, «Apply mode»")
            if not dry_run:
                _remember(ledger, session, block_hash, "no answer")
                report["reopened"] = reopen_cooldowns(home, [], config_path, release_all=True)
            return report
    try:
        ops = parse_ops_block(text)
    except ValueError as exc:
        _nothing_applied(report, display, str(exc))
        if session is not None and block_hash and not dry_run:
            _remember(ledger, session, block_hash, "unparsed")
        if not dry_run:
            report["reopened"] = reopen_cooldowns(home, [], config_path, release_all=True)
        return report
    report["ops"] = len(ops)
    if not ops:
        return report

    # Records: one per op, with the shown text / target the group rule and cooldown release need.
    recs: list[dict[str, Any]] = []
    kept = adds = 0
    for i, op in enumerate(ops, 1):
        shown_entry = shown.get(op["n"]) if op["action"] != "add" else None
        rec: dict[str, Any] = {
            "op": op, "core": None, "reason": None, "n": op["n"],
            "text": op["content"] if op["action"] == "add" else (shown_entry or {}).get("text"),
            "target": (op["target"] if op["action"] == "add"
                       else ((shown_entry or {}).get("target") or op["target"] or "memory")),
        }
        recs.append(rec)
        if kept >= MAX_CHANGES:
            rec["reason"] = f"op {i} ({op['action']}) skipped: over the {MAX_CHANGES}-change night cap"
            continue
        if op["action"] == "add":
            if adds >= MAX_ADDS:
                rec["reason"] = f"op {i} (add) skipped: over the {MAX_ADDS}-new-entry night cap"
                continue
            adds += 1
        kept += 1

    by_target: dict[str, list[dict[str, Any]]] = {t: [] for t in TARGETS}
    for rec in recs:
        if rec["reason"] is None:
            by_target.setdefault(rec["target"], []).append(rec)

    limits = _apply_limits(home, memory_tool, store, char_limits)
    present = {target: read_entries(home, target) for target in TARGETS}
    for target in TARGETS:
        plan_target(present[target], by_target[target], shown, limits.get(target) or None)
    settle_plan(recs, present, limits)

    if any(r["core"] is not None for r in recs) and (memory_tool is None or store is None):
        memory_tool, store = load_core(home)
    dry_run_batches(store, recs, present, limits)

    # The claim: on disk before the first write, so a run cut off half way is not repeated — an entry the person
    # deleted in between would come back.
    claim = None
    if session is not None and block_hash and not dry_run:
        claim = _remember(ledger, session, block_hash, "started")
        if not _write_report(home, report):
            _nothing_applied(report, display, "the ledger (cache/dream-apply.json) cannot be written — nothing applied")
            return report

    applied: list[dict[str, Any]] = []
    would: list[dict[str, Any]] = []
    # One call per file, then the removes that waited for the other file — if it was written.
    at_once = [r for target in TARGETS for r in _in_one_call(recs, target)]
    waiting = [r for r in recs if r["core"] is not None and waits_for_other_file(r, recs)]
    for part in (at_once, waiting):
        for target in TARGETS:
            # What the write before this one, or the person, has changed since the plan.
            recheck_handled([r for r in recs if r["target"] == target], read_entries(home, target))
            drop_failed_groups(recs)
            drop_ungrouped_removes(recs)
            planned = [r for r in part if r["core"] is not None and r["target"] == target]
            if not planned:
                continue
            if dry_run:
                would.extend(_result_entry(r, "would apply") for r in planned)
                for r in planned:
                    op = r["core"]
                    display.append(f"→ {op['action']} {target} (dry run): {_snippet(r)}")
                continue
            applied.extend(_apply_target(memory_tool, store, target, planned, display))

    report["applied"] = applied
    report["would_apply"] = would
    report["skipped"] = [_skipped_entry(r) for r in recs if r["core"] is None and r["reason"]]
    display.extend(_skipped_lines(recs))
    if dry_run:
        return report
    if claim is not None:
        claim["result"] = "applied"
    report["reopened"] = reopen_cooldowns(home, recs, config_path)
    return report


def _apply_limits(home: Path, memory_tool, store, char_limits: dict[str, int] | None) -> dict[str, int]:
    """Char limit per target: passed in, else the store's own."""
    limits = dict(char_limits or {})
    if "memory" in limits and "user" in limits and limits["memory"] and limits["user"]:
        return limits
    if memory_tool is None or store is None:
        try:
            memory_tool, store = load_core(home)
        except Exception:  # noqa: BLE001 — planning without limits is still safe
            return limits
    if not limits.get("memory"):
        limits["memory"] = int(getattr(store, "memory_char_limit", 0) or 0)
    if not limits.get("user"):
        limits["user"] = int(getattr(store, "user_char_limit", 0) or 0)
    return limits


def _write_report(home: Path, report: dict[str, Any]) -> bool:
    kept = {k: v for k, v in report.items() if k != "_display"}      # the printed lines carry entry text
    try:
        _write_private(_report_path(home), json.dumps(kept, indent=1, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def _save_ledger(home: Path, ledger: list[dict[str, Any]]) -> bool:
    """The ledger alone: the rest of the last report stays as it is."""
    return _write_report(home, {**_load_report(home), "ledger": ledger})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="plan and report; change nothing")
    ap.add_argument("--report", action="store_true",
                    help="kept for compatibility: the report is printed whenever a block exists")
    ap.add_argument("--from-text", metavar="FILE", help="take the night's answer from FILE, not state.db")
    ap.add_argument("--entries", metavar="FILE",
                    help="numbered entries (memory_entries JSON list) for a --from-text run")
    ap.add_argument("--config", help="dreaming.json path (default $DREAM_CONFIG or $HERMES_HOME/dreaming.json)")
    ap.add_argument("--window-hours", type=float, help="how far back the newest night may be")
    ap.add_argument("--version", action="version", version=SCRIPT_VERSION)
    args = ap.parse_args(argv)
    home = _hermes_home()
    cfg = load_ops_config(home, args.config)
    if cfg.get("enabled") is not True:
        return 0            # the switch is off: the night writes no block, nothing to apply
    if args.config:
        os.environ["DREAM_CONFIG"] = args.config        # for what has no config_path of its own: the report and the votes
    window = args.window_hours or float(cfg.get("window_hours") or WINDOW_HOURS)
    from_text = None
    if args.from_text:
        try:
            from_text = Path(args.from_text).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"dream-apply: cannot read {args.from_text}: {exc}", file=sys.stderr)
            return 1
    entries = None
    if args.entries:
        try:
            entries = json.loads(Path(args.entries).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"dream-apply: cannot read {args.entries}: {exc}", file=sys.stderr)
            return 1
    report = run(home, from_text=from_text, entries=entries, dry_run=args.dry_run,
                 window_hours=window, config_path=args.config)
    if report.get("votes"):
        print(f"🧪 dream-apply: facts — {_votes_line(report['votes'])}")
    if report.get("notes"):
        print(f"✍️ {report['notes']} pitfall(s) wait to become notes: say «pitfalls» («грабли») and the agent shows them")
    if report.get("already_applied"):
        return 0
    if report["ops"] == -1 or report["ops"] > 0 or args.dry_run:
        tag = "dream-apply (dry run)" if args.dry_run else "dream-apply"
        staged = sum(r["result"] == "staged" for r in report["applied"])
        print(f"🧪 {tag}: nothing applied" if report["ops"] == -1 else
              f"🧪 {tag}: {len(report['applied']) - staged} applied, "
              + (f"{staged} waiting for approval, " if staged else "") + f"{len(report['skipped'])} skipped "
              f"(of {report['ops']} proposed)")
        for line in report.get("_display", []):
            print(f"  {line}")
        if report.get("reopened"):
            print(f"  ↺ {report['reopened']} cooldown key(s) cleared so the next night shows them again")
        if report["note"] and (report["ops"] == 0 or args.dry_run):
            print(f"  note: {report['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
