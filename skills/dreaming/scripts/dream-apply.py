#!/usr/bin/env python3
"""dream-apply.py — apply the memory edits a dream night proposed, without the model calling the tool.

Why this exists: on a small local model the nightly dream spends most of its budget on failed or
malformed `memory` tool calls (no-match old_text, wrong tool names, budget refusals). With
`ops_apply` enabled the night prompt ends with an APPLY MODE section: the pre-check numbers every
durable entry in `memory_entries` ({n, target, text}), the model writes the changes into one fenced
```dream-ops JSON block at the end of its final answer (each patch/remove names an entry by its
number `n`; an add carries the new entry), and this script — a plain `no_agent` cron job that runs
after the night, every 15 minutes through the night so a slow night is not missed — applies an op
only while that numbered entry is still exactly the text the night was shown, fits the batch into
the char budget, and applies it through the core `memory_tool` batch path (one atomic call per
store, the same caller path a model's tool call takes, so scanning, write-approval and locking stay
in effect). Adds and patches are written before any remove, so a remove never lands ahead of the
patch or add it belongs to; ops that share a `group` label apply together or not at all (a merge:
patch one entry, remove another), and a remove without a group is skipped when any add or patch of
the block was skipped. A skipped item does not stay on the night's cooldown: the keys the night
recorded for the items it showed (`seen._pending`) are cleared so the next night shows them again.

Only the NEWEST dream session is looked at, and only once it has finished; a block is applied once —
the session id and the block's hash are kept in the report file's `ledger`, a block whose JSON could
not be read included (its error is then printed once, not every 15 minutes). With
`ops_apply.enabled` not true the script does nothing (exit 0). The report file holds no entry text:
action, number and result only (the text goes to stdout).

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

SCRIPT_VERSION = "2.1.0"

MAX_CHANGES = 6          # ops in one night's block
MAX_ADDS = 3             # new entries in one night's block
WINDOW_HOURS = 36        # how far back the newest night may be
LEDGER_KEEP = 30         # applied blocks remembered (session + hash)
NIGHT_PROMPT_MARKER = "nightly dream JSON"   # the stock DREAM_PROMPT opens with this
FENCE_RE = re.compile(r"```dream-ops[ \t]*\r?\n(.*?)```", re.S | re.I)
ENTRY_DELIMITER = "\n§\n"
LEADING_DELIMITER_RE = re.compile("^[\\s\ufeff]*§[ \t]*\r?\n")
ACTIONS = ("add", "patch", "remove")
TARGETS = {"memory": "MEMORY.md", "user": "USER.md"}
STATE_FILES = {"seen": "cache/dream-seen.json", "asked": "cache/dream-asked.json"}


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
    """Path of `state.<key>` from dreaming.json (default cache/dream-<key>.json, relative to home)."""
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
    """Write `text` to `path` readable by the owner only (mode 0600): the file holds memory entries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    finally:
        try:
            os.chmod(str(path), 0o600)
        except OSError:
            pass


# ── parsing the model's block ─────────────────────────────────────────────────────────────

def parse_ops_block(text: str) -> list[dict[str, Any]]:
    """Return the validated ops list from the LAST ```dream-ops fence in `text`.

    Raises ValueError with a short reason when no block, bad JSON, or a malformed op is found.
    An op is {action, target, n, content, group}; patch/remove name the entry by its number `n`
    (from `memory_entries` the pre-check numbered), add carries `target` + `content`.
    """
    fences = FENCE_RE.findall(text or "")
    if not fences:
        raise ValueError("no ```dream-ops block found")
    raw = fences[-1].strip()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"dream-ops block is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
        raise ValueError('dream-ops block must be an object with an "ops" list')
    ops: list[dict[str, Any]] = []
    for i, op in enumerate(data["ops"], 1):
        if not isinstance(op, dict):
            raise ValueError(f"op {i} is not an object")
        action = str(op.get("action") or "").strip().lower()
        target = str(op.get("target") or "").strip().lower()
        if action not in ACTIONS:
            raise ValueError(f"op {i}: unknown action {op.get('action')!r} (use add, patch or remove)")
        content = op.get("content")
        content = content.strip() if isinstance(content, str) else ""
        n_raw = op.get("n")
        n: Optional[int] = None
        if isinstance(n_raw, bool):
            n = None
        elif isinstance(n_raw, (int, float)) or (isinstance(n_raw, str) and n_raw.strip().lstrip("-").isdigit()):
            try:
                n = int(n_raw)
            except (TypeError, ValueError):
                n = None
        group = op.get("group")
        group = group.strip() if isinstance(group, str) and group.strip() else None
        if action == "add":
            target = target or "memory"
            if target not in TARGETS:
                raise ValueError(f"op {i}: unknown target {op.get('target')!r} (use memory or user)")
            if not content:
                raise ValueError(f"op {i} (add): content is required")
        else:
            if target and target not in TARGETS:
                raise ValueError(f"op {i}: unknown target {op.get('target')!r} (use memory or user)")
            if n is None or n < 1:
                raise ValueError(f"op {i} ({action}): n is required — the entry's number in memory_entries")
            if action == "patch" and not content:
                raise ValueError(f"op {i} (patch): content is required")
        ops.append({"action": action, "target": target, "n": n, "content": content, "group": group})
    if not ops:
        raise ValueError("dream-ops block has an empty ops list")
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


def extract_memory_entries(prompt_text: str) -> dict[int, dict[str, str]]:
    """The numbered entries out of the pre-check payload in the night's prompt.

    The prompt opens with SKILL.md — which carries a `dream-ops` fence of its own and other code
    blocks — so fences are not a reliable frame: walk every JSON object in the text and take the
    first one that has a `memory_entries` list.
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
            return numbered_entries(data["memory_entries"])
        i = text.find("{", end)
    return {}


# ── finding the night's answer ────────────────────────────────────────────────────────────

def find_night(state_db: Path, window_hours: float = WINDOW_HOURS) -> tuple[Optional[dict[str, Any]], str]:
    """(night, note): the NEWEST dream session, once it has finished and has a dream-ops block.

    night = {"session", "text" (the assistant message carrying the last block), "entries", "hash"}.
    A session still running (no `ended_at`), older than `window_hours`, or without a block gives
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
        entries = extract_memory_entries(prompt[0] if prompt else "")
        rows = conn.execute(
            "select content from messages where session_id = ? and role = 'assistant' "
            "and content like '%```dream-ops%' order by id desc", (session_id,)).fetchall()
        text = None
        for (content,) in rows:
            if FENCE_RE.search(content or ""):
                text = content
                break
        if text is None:
            return None, f"newest dream session ({str(session_id)[:18]}) has no dream-ops block"
        return ({"session": session_id, "text": text, "entries": entries,
                 "hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]},
                f"session {str(session_id)[:18]}")
    except sqlite3.Error as exc:
        return None, f"cannot read state.db: {exc}"
    finally:
        conn.close()


# ── the ledger of applied blocks ──────────────────────────────────────────────────────────

def _report_path(home: Path) -> Path:
    return home / "cache" / "dream-apply.json"


def _load_report(home: Path) -> dict[str, Any]:
    data = _read_json(_report_path(home))
    return data if isinstance(data, dict) else {}


def _load_ledger(home: Path) -> list[dict[str, Any]]:
    ledger = _load_report(home).get("ledger")
    return [r for r in ledger if isinstance(r, dict)] if isinstance(ledger, list) else []


def _already_applied(ledger: list[dict[str, Any]], session: Any, block_hash: str) -> bool:
    return any(r.get("session") == session and r.get("hash") == block_hash for r in ledger)


def _remember(report: dict[str, Any], ledger: list[dict[str, Any]], session: Any, block_hash: str,
              result: str) -> None:
    """Put the block into the ledger so no later run handles it again (a broken block too: its
    error is printed once, not every 15 minutes)."""
    ledger.append({"session": session, "hash": block_hash, "at": int(time.time()), "result": result})
    kept = ledger[-LEDGER_KEEP:]
    ledger[:] = kept
    report["ledger"] = kept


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
                continue
            working.append(content)
            rec["core"] = {"action": "add", "content": content}
            continue
        entry = shown.get(op["n"])
        if entry is None:
            rec["reason"] = f"{action} skipped: entry {op['n']} is not in the memory_entries the night was shown"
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
        else:
            working[idx] = op["content"]
            # core has no batch "replace": a patch whose old_text is the whole entry swaps it
            rec["core"] = {"action": "patch", "old_text": old_text, "content": op["content"]}
    if char_limit:
        _fit_budget(entries, recs, char_limit)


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


def drop_failed_groups(recs: list[dict[str, Any]]) -> None:
    """Ops that share a `group` label apply together or not at all (a merge: patch + remove)."""
    failed = {r["op"].get("group") for r in recs if r["core"] is None and r["op"].get("group")}
    if not failed:
        return
    for r in recs:
        g = r["op"].get("group")
        if r["core"] is not None and g in failed:
            r["reason"] = (f"{r['op']['action']} skipped: another op of its group {g!r} was skipped "
                           "— a group applies together or not at all")
            r["core"] = None


def drop_ungrouped_removes(recs: list[dict[str, Any]]) -> None:
    """A small model sometimes forgets the `group` label: when any add or patch of the block was
    skipped, a remove without a group may be half of a merge whose other half is gone — skip it too."""
    changes = [r for r in recs if r["op"]["action"] in ("add", "patch")]
    if not any(r["core"] is None for r in changes):
        return
    for r in recs:
        if r["core"] is not None and r["op"]["action"] == "remove" and not r["op"].get("group"):
            r["reason"] = ("remove skipped: an add or patch of this block was skipped — a remove "
                           "without a group is not applied then")
            r["core"] = None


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
    """The keys the last dream pass recorded for the items it showed (`seen._pending`): the exact
    seen-bucket keys and md `asked` keys — for an add, that is the candidate fact's text, which
    is what the cooldown is stored under; a reworded new entry cannot reproduce it."""
    data = _read_json(state_path(home, "seen", config_path))
    pending = data.get("_pending") if isinstance(data, dict) else None
    keys: set[str] = set()
    if not isinstance(pending, dict):
        return keys
    shown = pending.get("seen")
    if isinstance(shown, dict):
        for v in shown.values():
            if isinstance(v, list):
                keys |= {x for x in v if isinstance(x, str)}
    asked = pending.get("asked")
    if isinstance(asked, list):
        keys |= {x for x in asked if isinstance(x, str)}
    return keys


def _strip_keys(node: Any, keys: set[str]) -> int:
    """Remove `keys` from dicts and from string lists, at any depth; how many went."""
    n = 0
    if isinstance(node, dict):
        for k in [k for k in node if k in keys]:
            node.pop(k)
            n += 1
        for v in node.values():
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

    A skipped patch/remove releases the entry's own key (made from the text it named). A skipped add
    releases the whole night's `_pending` keys: the key is stored under the candidate fact's text,
    not the reworded new entry's, so the op cannot name it. A block that could not be read at all
    (`release_all`) releases the whole night too.
    """
    keys: set[str] = set()
    if release_all:
        keys |= _pending_keys(home, config_path)
    for r in recs:
        if r["core"] is not None or not r["reason"]:
            continue
        if r["op"]["action"] == "add":
            keys |= _pending_keys(home, config_path)
        else:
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
            removed += gone
            try:
                _write_private(path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")
            except OSError:
                pass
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


def _apply_target(memory_tool, store, target: str, recs: list[dict[str, Any]],
                  display: list[str]) -> list[dict[str, Any]]:
    """One atomic core batch call for `target`'s planned records. Returns the result records."""
    raw = memory_tool(operations=[r["core"] for r in recs], target=target, store=store)
    try:
        result = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        result = {"success": False, "error": f"unreadable memory_tool result: {str(raw)[:200]}"}
    if not result.get("success"):
        reason = str(result.get("error") or "batch refused").splitlines()[0][:200]
        for r in recs:
            r["reason"] = f"{r['op']['action']} skipped ({target}): {reason}"
            r["core"] = None
        return []
    staged = bool(result.get("staged"))
    tag = "staged for approval" if staged else "applied"
    out: list[dict[str, Any]] = []
    for r in recs:
        op = r["core"]
        label = (r.get("text") or op.get("content") or op.get("old_text") or "").replace("\n", " ")[:60]
        display.append(f"✓ {op['action']} {target} ({tag}): {label}…")
        out.append({"action": op["action"], "target": target, "n": r["n"],
                    "result": "staged" if staged else "applied"})
    return out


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
        lines.append(f"- {op['action']}{where}: {r['reason']}" + (f" — {snip}" if snip else ""))
    return lines


# ── main ──────────────────────────────────────────────────────────────────────────────────

def run(home: Path, **kw) -> dict[str, Any]:
    """Do one apply pass; return the report dict (also written to cache/dream-apply.json, 0600).

    The file holds action/number/result/ledger only — never an entry text; `_display` carries the
    human-readable lines (with text) for stdout and is not written.
    """
    report = _run_pass(home, **kw)
    display = report.pop("_display", [])
    _write_report(home, report)
    report["_display"] = display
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
        if _already_applied(ledger, night["session"], night["hash"]):
            report["note"] = f"{note}: this block was applied already"
            report["already_applied"] = True
            return report
        text, shown, session, block_hash = night["text"], night["entries"], night["session"], night["hash"]
    try:
        ops = parse_ops_block(text)
    except ValueError as exc:
        report["ops"] = -1
        report["skipped"].append({"action": None, "target": None, "n": None,
                                  "result": "skipped", "reason": str(exc)})
        display.append(f"- {exc}")
        if session is not None and block_hash and not dry_run:
            _remember(report, ledger, session, block_hash, "unparsed")
        if not dry_run:
            report["reopened"] = reopen_cooldowns(home, [], config_path, release_all=True)
        return report
    report["ops"] = len(ops)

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
    if not kept:
        report["skipped"] = [_skipped_entry(r) for r in recs if r["reason"]]
        display.extend(_skipped_lines(recs))
        if not dry_run:
            report["reopened"] = reopen_cooldowns(home, recs, config_path)
        return report

    by_target: dict[str, list[dict[str, Any]]] = {t: [] for t in TARGETS}
    for rec in recs:
        if rec["reason"] is None:
            by_target.setdefault(rec["target"], []).append(rec)

    deadline = _apply_limits(home, memory_tool, store, char_limits)
    for target in TARGETS:
        if by_target.get(target):
            plan_target(read_entries(home, target), by_target[target], shown,
                        (deadline or {}).get(target) or None)
    drop_failed_groups(recs)

    if any(r["core"] is not None for r in recs) and (memory_tool is None or store is None):
        memory_tool, store = load_core(home)

    applied: list[dict[str, Any]] = []
    would: list[dict[str, Any]] = []
    # Adds and patches first, file by file; only then the removes — a remove must never land before
    # the patch or add of its group in another file succeeded (the core may refuse that file's batch).
    for phase in (("add", "patch"), ("remove",)):
        if phase == ("remove",):
            drop_failed_groups(recs)
            drop_ungrouped_removes(recs)
        for target in TARGETS:
            planned = [r for r in recs if r["core"] is not None and r["target"] == target
                       and r["op"]["action"] in phase]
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
    if session is not None and block_hash:
        _remember(report, ledger, session, block_hash, "applied")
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


def _write_report(home: Path, report: dict[str, Any]) -> None:
    try:
        _write_private(_report_path(home), json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="plan and report; change nothing")
    ap.add_argument("--report", action="store_true",
                    help="kept for compatibility: the report is printed whenever a block exists")
    ap.add_argument("--from-text", metavar="FILE", help="take the night's answer from FILE, not state.db")
    ap.add_argument("--entries", metavar="FILE",
                    help="numbered entries (memory_entries JSON list) for a --from-text run")
    ap.add_argument("--config", help="dreaming.json path (default $DREAM_CONFIG or $HERMES_HOME/dreaming.json)")
    ap.add_argument("--window-hours", type=float, default=WINDOW_HOURS, help="how far back the newest night may be")
    ap.add_argument("--version", action="version", version=SCRIPT_VERSION)
    args = ap.parse_args(argv)
    home = _hermes_home()
    cfg = load_ops_config(home, args.config)
    if cfg.get("enabled") is not True:
        return 0            # the switch is off: the night writes no block, nothing to apply
    window = float(cfg.get("window_hours") or args.window_hours)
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
    if report.get("already_applied"):
        return 0
    if report["ops"] == -1 or report["ops"] > 0 or args.dry_run:
        tag = "dream-apply (dry run)" if args.dry_run else "dream-apply"
        print(f"🧪 {tag}: {len(report['applied'])} applied, {len(report['skipped'])} skipped "
              f"(of {max(report['ops'], 0)} proposed)")
        for line in report.get("_display", []):
            print(f"  {line}")
        if report.get("reopened"):
            print(f"  ↺ {report['reopened']} cooldown key(s) cleared so the next night shows them again")
        if report["note"] and (report["ops"] == 0 or args.dry_run):
            print(f"  note: {report['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
