#!/usr/bin/env python3
"""dream-apply.py — apply the memory edits a dream night proposed, without the model calling the tool.

Why this exists: on a small local model the nightly dream spends most of its budget on failed or
malformed `memory` tool calls (no-match old_text, wrong tool names, budget refusals). With
`ops_apply` enabled the night prompt ends with an APPLY MODE section: the model writes the same
changes into one fenced ```dream-ops JSON block at the end of its final answer, and this script —
a plain `no_agent` cron job that runs after the night — resolves each anchor against the live
MEMORY.md / USER.md, fits the batch into the char budget, and applies it through the core
`memory_tool` batch path (one atomic call per store, the same caller path a model's tool call takes,
so scanning, write-approval and locking stay in effect).

    python3 dream-apply.py                    apply the newest night's block (silent when all applied)
    python3 dream-apply.py --dry-run          resolve and report, change nothing
    python3 dream-apply.py --report           print the report even when every op applied
    python3 dream-apply.py --from-text FILE   take the ops block from FILE instead of state.db
    python3 dream-apply.py --config PATH      dreaming config (default $HERMES_HOME/dreaming.json)

Standard library only; the core memory store is imported from $HERMES_HOME/hermes-agent.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Optional

SCRIPT_VERSION = "1.0.0"

MAX_CHANGES = 6          # ops in one night's block
MAX_ADDS = 3             # new entries in one night's block
WINDOW_HOURS = 36        # how far back to look for the night's session
NIGHT_PROMPT_MARKER = "nightly dream JSON"   # the stock DREAM_PROMPT opens with this
FENCE_RE = re.compile(r"```dream-ops[ \t]*\r?\n(.*?)```", re.S | re.I)
ENTRY_DELIMITER = "\n§\n"
ACTIONS = ("add", "patch", "remove")
TARGETS = {"memory": "MEMORY.md", "user": "USER.md"}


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

def load_ops_config(home: Path, config_path: str | None = None) -> dict[str, Any]:
    """Read the `ops_apply` section of dreaming.json (or a --config path). Never raises."""
    path = Path(config_path) if config_path else home / "dreaming.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    section = data.get("ops_apply")
    return section if isinstance(section, dict) else {}


# ── parsing the model's block ─────────────────────────────────────────────────────────────

def parse_ops_block(text: str) -> list[dict[str, Any]]:
    """Return the validated ops list from the LAST ```dream-ops fence in `text`.

    Raises ValueError with a short reason when no block, bad JSON, or a malformed op is found.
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
        target = str(op.get("target") or "memory").strip().lower()
        if action not in ACTIONS:
            raise ValueError(f"op {i}: unknown action {op.get('action')!r} (use add, patch or remove)")
        if target not in TARGETS:
            raise ValueError(f"op {i}: unknown target {op.get('target')!r} (use memory or user)")
        content = op.get("content")
        anchor = op.get("anchor")
        if action in ("add", "patch") and not (isinstance(content, str) and content.strip()):
            raise ValueError(f"op {i} ({action}): content is required")
        if action in ("patch", "remove") and not (isinstance(anchor, str) and anchor.strip()):
            raise ValueError(f"op {i} ({action}): anchor is required")
        ops.append({
            "action": action,
            "target": target,
            "content": content.strip() if isinstance(content, str) else "",
            "anchor": anchor.strip() if isinstance(anchor, str) else "",
        })
    if not ops:
        raise ValueError("dream-ops block has an empty ops list")
    return ops


# ── finding the night's answer ────────────────────────────────────────────────────────────

def _dream_sessions(state_db: Path, window_hours: float) -> list[tuple[str, float]]:
    cutoff = time.time() - window_hours * 3600
    sql = (
        "select s.id, s.started_at from sessions s "
        "where s.source = 'cron' and s.started_at >= ? "
        "  and exists (select 1 from messages m where m.session_id = s.id and m.role = 'user' "
        "              and m.content like ?) "
        "order by s.started_at desc limit 12"
    )
    conn = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=5)
    try:
        return [(r[0], float(r[1] or 0)) for r in conn.execute(sql, (cutoff, f"%{NIGHT_PROMPT_MARKER}%"))]
    finally:
        conn.close()


def find_ops_text(state_db: Path, window_hours: float = WINDOW_HOURS) -> tuple[str | None, str]:
    """(ops block text, note): the LAST assistant message carrying a dream-ops fence in the
    newest night session that has one. Returns (None, note) when there is nothing to apply."""
    if not state_db.is_file():
        return None, f"state.db not found at {state_db}"
    try:
        sessions = _dream_sessions(state_db, window_hours)
    except sqlite3.Error as exc:
        return None, f"cannot read state.db: {exc}"
    if not sessions:
        return None, f"no dream session in the last {window_hours:g}h"
    conn = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=5)
    try:
        for session_id, _ in sessions:
            rows = conn.execute(
                "select content from messages where session_id = ? and role = 'assistant' "
                "and content like '%```dream-ops%' order by id desc",
                (session_id,),
            ).fetchall()
            for (content,) in rows:
                if FENCE_RE.search(content or ""):
                    return content, f"session {session_id[:18]}"
        return None, f"{len(sessions)} dream session(s) in the last {window_hours:g}h, none with a dream-ops block"
    finally:
        conn.close()


# ── anchor resolution (pure, unit-testable) ───────────────────────────────────────────────

def _norm(text: str) -> str:
    """Quote/dash/whitespace-folded form for a tolerant substring match."""
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip().casefold()


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _norm(text)))


def resolve_anchor(entries: list[str], anchor: str) -> tuple[Optional[int], str]:
    """Index of the ONE entry `anchor` names, or (None, reason).

    Three passes, each requiring a unique answer:
      1. exact entry equality
      2. the anchor's folded text is a substring of the entry's folded text
      3. the anchor's words cover most of one entry's words (best score >= 0.6, clear of the
         runner-up) — the model usually paraphrases rather than quotes.
    """
    if not anchor.strip():
        return None, "empty anchor"
    # 1. exact
    exact = [i for i, e in enumerate(entries) if e.strip() == anchor.strip()]
    if len(exact) == 1:
        return exact[0], "exact"
    if len(exact) > 1:
        return None, "anchor equals more than one entry"
    # 2. substring
    na = _norm(anchor)
    sub = {i for i, e in enumerate(entries) if na and na in _norm(e)}
    if len(sub) == 1:
        return sub.pop(), "substring"
    if len(sub) > 1:
        return None, f"anchor appears in {len(sub)} entries"
    # 3. word overlap
    aw = _words(anchor)
    if not aw:
        return None, "anchor has no words to match"
    scored = sorted(
        ((len(aw & _words(e)) / len(aw), i) for i, e in enumerate(entries)),
        reverse=True,
    )
    if not scored or scored[0][0] < 0.6:
        return None, "no entry matches the anchor"
    best_score, best_i = scored[0]
    if len(scored) > 1 and best_score - scored[1][0] < 0.15:
        return None, f"{sum(1 for s, _ in scored if best_score - s < 0.15)} entries fit the anchor about equally"
    return best_i, f"words {best_score:.0%}"


def read_entries(home: Path, target: str) -> list[str]:
    """Entries of MEMORY.md / USER.md, split the way the core store splits them."""
    path = home / "memories" / TARGETS[target]
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    return [line.strip() for line in raw.split(ENTRY_DELIMITER) if line.strip()]


# ── planning: budget caps, anchors, char limit ────────────────────────────────────────────

def plan_target(entries: list[str], ops: list[dict[str, Any]], char_limit: Optional[int]) -> tuple[list[dict[str, Any]], list[str]]:
    """Apply `ops` to a working copy of `entries` in order.

    Returns (planned, skipped): planned ops carry the resolved `old_text` (the entry as it stands
    at that point in the batch — the core batch matches it exactly) and collapse same-entry ops
    the batch cannot express twice. Every op is counted against the cap before it is resolved.
    """
    working = list(entries)
    planned: list[dict[str, Any]] = []
    skipped: list[str] = []
    for op in ops:
        action = op["action"]
        if action == "add":
            if op["content"] in working:
                skipped.append(f"{action} skipped: entry already present ({op['content'][:50]}…)")
                continue
            working.append(op["content"])
            planned.append({"action": "add", "content": op["content"]})
            continue
        idx, why = resolve_anchor(working, op["anchor"])
        if idx is None:
            skipped.append(f"{action} skipped: anchor {op['anchor']!r} {why}")
            continue
        old_text = working[idx]
        if action == "remove":
            working.pop(idx)
            planned.append({"action": "remove", "old_text": old_text})
        else:
            if op["content"] == old_text:
                skipped.append(f"patch skipped: content equals the entry ({old_text[:50]}…)")
                continue
            working[idx] = op["content"]
            # core has no batch "replace": a patch whose old_text is the whole entry swaps it
            planned.append({"action": "patch", "old_text": old_text, "content": op["content"]})
    if char_limit:
        planned, skipped = _fit_budget(list(entries), planned, skipped, char_limit)
    return planned, skipped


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


def _fit_budget(entries: list[str], planned: list[dict[str, Any]], skipped: list[str], char_limit: int) -> tuple[list[dict[str, Any]], list[str]]:
    """Drop adds, then replaces, from last to first until the store's char limit is met."""
    for action_kind in ("add", "patch"):
        while planned and _final_size(entries, planned) > char_limit:
            idx = next((i for i in range(len(planned) - 1, -1, -1) if planned[i]["action"] == action_kind), None)
            if idx is None:
                break
            dropped = planned.pop(idx)
            label = dropped.get("content") or dropped.get("old_text") or ""
            skipped.append(f"{action_kind} skipped: store would exceed its {char_limit}-char limit ({label[:50]}…)")
    return planned, skipped


# ── core store ────────────────────────────────────────────────────────────────────────────

def _hermes_python(home: Path) -> Optional[Path]:
    for rel in ("hermes-agent/venv/bin/python", "hermes-agent/.venv/bin/python"):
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


def _apply_target(memory_tool, store, target: str, planned: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """One atomic core batch call for `target`. Returns (applied lines, skipped lines)."""
    applied: list[str] = []
    raw = memory_tool(operations=planned, target=target, store=store)
    try:
        result = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        result = {"success": False, "error": f"unreadable memory_tool result: {str(raw)[:200]}"}
    if not result.get("success"):
        reason = str(result.get("error") or "batch refused").splitlines()[0][:200]
        return [], [f"{op['action']} skipped ({target}): {reason}" for op in planned]
    tag = "staged for approval" if result.get("staged") else "applied"
    for op in planned:
        label = (op.get("content") or op.get("old_text") or "").replace("\n", " ")[:60]
        applied.append(f"{op['action']} {target} ({tag}): {label}…")
    return applied, []


# ── main ──────────────────────────────────────────────────────────────────────────────────

def run(home: Path, *, from_text: str | None = None, dry_run: bool = False,
        window_hours: float = WINDOW_HOURS, memory_tool=None, store=None,
        char_limits: dict[str, int] | None = None) -> dict[str, Any]:
    """Do one apply pass; return the report dict (also written to cache/dream-apply.json)."""
    report: dict[str, Any] = {"version": SCRIPT_VERSION, "when": int(time.time()), "ops": 0,
                              "applied": [], "skipped": [], "skipped_detail": [], "note": ""}
    text = from_text
    if text is None:
        text, report["note"] = find_ops_text(home / "state.db", window_hours)
    if not text:
        return report
    try:
        ops = parse_ops_block(text)
    except ValueError as exc:
        report["skipped_detail"].append(str(exc))
        report["ops"] = -1
        return report
    # Global caps: first MAX_CHANGES ops, at most MAX_ADDS adds among them.
    kept: list[dict[str, Any]] = []
    adds = 0
    for i, op in enumerate(ops, 1):
        if len(kept) >= MAX_CHANGES:
            report["skipped_detail"].append(f"op {i} ({op['action']}) skipped: over the {MAX_CHANGES}-change night cap")
            continue
        if op["action"] == "add":
            if adds >= MAX_ADDS:
                report["skipped_detail"].append(f"op {i} (add) skipped: over the {MAX_ADDS}-new-entry night cap")
                continue
            adds += 1
        kept.append(op)
    report["ops"] = len(ops)
    if not kept:
        return report

    if memory_tool is None or store is None:
        memory_tool, store = load_core(home)
    limits = dict(char_limits or {})
    if "memory" not in limits:
        limits["memory"] = int(getattr(store, "memory_char_limit", 0) or 0)
    if "user" not in limits:
        limits["user"] = int(getattr(store, "user_char_limit", 0) or 0)

    for target in TARGETS:
        t_ops = [op for op in kept if op["target"] == target]
        if not t_ops:
            continue
        entries = read_entries(home, target)
        planned, skipped = plan_target(entries, t_ops, limits.get(target) or None)
        report["skipped_detail"].extend(skipped)
        if not planned:
            continue
        if dry_run:
            report["skipped_detail"].extend(f"[dry-run] would {op['action']} {target}" for op in planned)
            continue
        applied, skipped_core = _apply_target(memory_tool, store, target, planned)
        report["applied"].extend(applied)
        report["skipped_detail"].extend(skipped_core)
    report["skipped"] = report["skipped_detail"]
    return report


def _write_report(home: Path, report: dict[str, Any]) -> None:
    path = home / "cache" / "dream-apply.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="resolve and report; change nothing")
    ap.add_argument("--report", action="store_true", help="print the report even when all ops applied")
    ap.add_argument("--from-text", metavar="FILE", help="take the ops block from FILE, not state.db")
    ap.add_argument("--config", help="dreaming.json path (default $HERMES_HOME/dreaming.json)")
    ap.add_argument("--window-hours", type=float, default=WINDOW_HOURS, help="how far back to look for the night")
    ap.add_argument("--version", action="version", version=SCRIPT_VERSION)
    args = ap.parse_args(argv)
    home = _hermes_home()
    cfg = load_ops_config(home, args.config)
    window = float(cfg.get("window_hours") or args.window_hours)
    from_text = None
    if args.from_text:
        try:
            from_text = Path(args.from_text).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"dream-apply: cannot read {args.from_text}: {exc}", file=sys.stderr)
            return 1
    report = run(home, from_text=from_text, dry_run=args.dry_run, window_hours=window)
    _write_report(home, report)
    problems = report["skipped_detail"]
    if report["ops"] == -1 or problems or args.report or args.dry_run:
        tag = "dream-apply (dry run)" if args.dry_run else "dream-apply"
        print(f"🧪 {tag}: {len(report['applied'])} applied, {len(problems)} skipped (of {max(report['ops'], 0)} proposed)")
        for line in report["applied"]:
            print(f"  ✓ {line}")
        for line in problems:
            print(f"  - {line}")
        if report["note"]:
            print(f"  note: {report['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
