# hermes-dreaming

[![Hermes Agent: Plugin](https://img.shields.io/badge/Hermes%20Agent-Plugin-purple)](https://github.com/NousResearch/hermes-agent)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)
[![Hermes: v0.21+](https://img.shields.io/badge/Hermes-v0.21%2B-green)](#install)
[![Tests](https://github.com/itpartypattaya/hermes-dreaming/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/itpartypattaya/hermes-dreaming/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/itpartypattaya/hermes-dreaming)](https://github.com/itpartypattaya/hermes-dreaming/releases/latest)

![hermes-dreaming — nightly memory consolidation for Hermes Agent](docs/banner.png)

**English** · [Русский](README.ru.md) · [中文](README.zh.md)

Nightly, deterministic **memory consolidation ("dreaming")** for
[Hermes Agent](https://github.com/NousResearch/hermes-agent), in the spirit of OpenClaw dreaming.

An agent's memory goes wrong in two quiet ways: useful facts never make it into durable memory, and
durable memory fills up with stale or duplicated entries until a write no longer fits the
char limit. Every night a Python script looks at what the agent knows and what people actually said, and
wakes the agent only when there is something to decide. The rules call no LLM and the script never writes
memory; the agent applies its proposals through the regular `memory` tool and reports in a few lines. An
optional cloud judge, off by default, can second-guess the rules' mention count — see
[below](#optional-cloud-judge-off-by-default).

## Task outcomes and recorded explanations (3.6.0)

With holographic **0.20.0 or later**, read how stored facts helped or failed a task, separately from their truth/trust:

```bash
python3 skills/dreaming/scripts/dream.py --memory-outcomes
python3 skills/dreaming/scripts/dream.py --memory-explain ATTEMPT_ID --memory-format text
```

Enable collection in the provider (`experience: on`; optional `experience_trace: on`). Add `"task_outcomes": true`
to `dreaming.json` to include count-only summaries in the normal nightly report. Default is off. No additional model
wakeup or network call is added, no correction text is copied into a lesson cache, and nothing automatically changes
trust, ranking or MEMORY.md. Revisions count as one active outcome per attempt; these remain agent reports.

The default is the configured profile store. A scoped store requires an explicit `--memory-store` already allowed by
`chat_stores.promote_from`; reports never join stores, and since 3.7.0 the JSON summary names its store (`"store"`). Old providers report `unsupported` and continue normal dreaming.
See [docs/experience.md](docs/experience.md) for retention, erase boundaries, JSON output and limitations.

## How it works

![One night: inputs, the deterministic pass with the screen, the wake gate and the agent's turn; the weekly extraction
and the forget sweep beside it](docs/overview.png)

- **Corroboration from real conversations.** A fact counts only if humans mention it on distinct
  days. Cron prompts, compaction banners, URLs, untrusted chats and the agent's own threads never
  corroborate anything. Works in the languages the holographic store reads: Chinese, Japanese,
  Korean and Thai are compared by character n-grams, Latin languages by stems without diacritics. A message
  that says the opposite does not count as a mention of the fact; Korean, where "not" is often inside the verb, is
  read by rules of its own (3.15.0).
- **Scoring** with the OpenClaw weights (relevance, frequency, diversity, recency, consolidation,
  richness) plus a corroboration gate.
- **Matching against memory.** Exact, declarative alias rules and stemmed containment in three
  directions; a candidate that repeats an entry with *different numbers* is a possible update
  (`conflicts`), not a duplicate. Every candidate carries the nearest entry, which file it lives in
  and its full text, the source of the verbatim span `memory patch` changes (Hermes ≥ 0.22), plus an
  `old_text` anchor for the `memory replace` of Hermes 0.21.
- **Screening.** Secrets and prompt-injection are quarantined — by the dream's own rules and by the holographic
  provider's screen (credentials in its 18 languages, a login with its password, a bank card number, token shapes,
  environment assignments, instructions in any language), which the provider applies only to what it stores and recalls
  next — dated events expire (dates and event words in 15 languages, from «14 de noviembre» to 11月14日), near-identical
  facts in the store reach the agent once. The dream's own rule on passwords is the stricter one: a sentence that only
  names where a password is kept may be held back too.
- **A wake gate.** On a quiet night the cron job prints `{"wakeAgent": false}` and the model never
  starts. A memory file close to its char limit counts as work (`memory_pressure`) — the core
  refuses a write that does not fit, so otherwise facts stop being recorded until someone reads the error.
- **A loss guard.** If a large share of memory disappears overnight, or a long entry loses half of itself, the
  next report says so and names the entries that are gone. An entry the agent compressed, reworded, merged into
  another one or split in two is not a loss: its words and numbers are still in the entries it wrote. Neither is
  an entry moved out to a skill or a note under `skills/` or `notes/` (memory keeping a pointer): the diary
  says where it went, and nobody is woken for it.
- **Feedback to retrieval.** A fact you rejected keeps its trust in the fact store, so the
  provider's prefetch goes on offering it. Such facts are listed with a ready
  `fact_feedback(unhelpful)` call, so a rejection as wrong (`--wrong`) teaches retrieval too.
- **Confirmations** (holographic ≥ 0.15.0). A fact people said again — on two different days, in messages that
  hold most of its words and neither negate it nor give it a new number — is listed with a ready `fact_feedback(confirmed)` call: its trust
  rises a little. The agent's own conclusion (`inferred`) is not confirmed that way: words are not a person's
  confirmation, so it goes to `confirm_ask`, and the agent asks the person and confirms it only on their yes
  (3.8.12; before, the agent confirmed it itself). Neither is a fact you once rejected: the agent asks, and your yes
  lifts the rejection. Naming the topic is not saying it again, so
  this is rare by design (none of 58 facts on a live family store; the loose rule would have offered 26). It never
  wakes the model. Items also carry the fact's `origin` — `said`, `confirmed` or `inferred` (an agent's conclusion
  nobody confirmed, asked about rather than written).
- **Keywords for search** (opt-in, holographic ≥ 0.6.1). The fact store finds a fact by words it
  does not contain only through its keywords — synonyms, other roots, translations. Facts without
  them are listed a few a night (`keywords_needed`) with a ready `fact_store update` call, and the
  extraction run gives keywords right when it adds a fact. Housekeeping: it never wakes the model.
  Keywords and the provider's optional **search by meaning** (holographic ≥ 0.14) do different jobs:
  meaning reaches a paraphrase that shares no words, but only while its endpoint answers; keywords
  live in the store and work offline. The pass reads words either way — vectors are the provider's
  business and never reach its JSON.
- **Duplicates across the store** (holographic ≥ 0.19.0). Two facts that say one thing in other words — the
  same thread described twice, a profile stored again by the nightly extraction — are found over the whole store
  and asked about, one pair a night: «D-17: "…" and "…" — look like one fact. Merge?», both texts whole. Only a
  "yes" to that number merges them, through `fact_store merge` with the versions you were shown; the copy's
  history stays under the fact that remains. Nothing is merged at night, and pairs where one word stands for another
  («утром» / «вечером»), or that differ by a number, a code (`srv1` / `srv2`), a person or a "not" are not asked about.
  A fact that only says more than the other is: the longer one stays. The extraction run merges a retelling it
  has just stored into the old fact itself, when the provider's hint offers it and nothing new is in it.
- **A diary** (`memories/DREAMS.md`) with provenance for every candidate.

## Every item gets an outcome

![A candidate is written, rejected or comes back; a memory entry is removed or confirmed](docs/lifecycle.png)

Nothing is asked forever. A promotion is either written or put on the reject list (matched by text;
`dream-reject.py --undo` lifts a rejection, by the fact's id every one of its text, and a fact people said again after 180 days comes back as a
question, `reject_reask_days`); with no outcome it comes back in 3 days. New facts, conflicts and decay
questions are shown at most once per 14 days. A memory entry that survived a "still relevant?" question — kept, or rewritten
in place with a fresh date — counts as confirmed and rests for 90 days. An entry of MEMORY.md or USER.md that still says
what the fact store has since closed (holographic ≥ 0.8.0: changed, ended or corrected) is asked about at once, however
often its subject comes up. Cooldowns start only when
the agent actually answered: a night that failed halfway re-shows the same items.

With holographic ≥ 0.8.0 (`stats.fact_history: true`) a human's answer about a **fact** goes to the
store, which keeps the fact's history: "no longer true" → `fact_store end`, "it changed" → `change`,
"that was wrong" → `correct`, "forget it" → `forget` (final: the store's fact history goes too) plus removing the
memory entry that carries it. The answer may come days later, so the agent first reads `history`: a text
changed since is asked about again, and with holographic ≥ 0.42.0 (≥ 0.43.0 for `forget`) the write carries that
version as `expect`,
so a change landing between the check and the write is refused (`changed_since`) rather than overwritten.
After a `forget` the store keeps only a tombstone — the id, never the
text — and this skill removes its own copies of the fact by that id: the last payload, the reject
list, the cooldowns, the diary lines (tagged `[#<id>]` since 2.4.0; older ones through an index of
line hashes kept while the fact still existed) and the logs of the dream cron jobs. Every pass does
that first; the `no_agent` job `dream-forget-sweep.py` does it every 15 minutes without the model.

This cleanup covers the store and the skill's own copies listed above. It does not rewrite Git commits,
external database dumps, system backups or Hermes session history. Those copies need their own cleanup process.
A report must distinguish successful deletion from the store from a retained external copy; a documented
history boundary is not removed by retrying the same sweep. The skill does not rewrite repository history.

A "merge?" question (holographic ≥ 0.19.0) has a number that is never reused. "Yes D-17" → `fact_store merge`
with the versions shown; a text that changed since makes the merge refuse (`changed_since`) and the question is
asked anew. holographic ≥ 0.34.0 also refuses a merge that would lose a number, a version, a host, an address or a "not"
that only the copy holds: the agent says what would be lost, and "D-17: merge, I know" merges anyway (`accept_loss`).
"They are different" → `dream-reject.py --not-duplicates D-17`, never asked again (`--undo D-17`); with
no terminal in the session the pair simply rests 180 days. A question the agent's report did not name comes back the
next night. A merge is no forget: the diary keeps its lines, and only the skill's live state lets the copy go.

## Install

Requirements: Hermes Agent ≥ 0.21, Python ≥ 3.9 (standard library only).

**1. The plugin** — a portable Agent Plugins v1 package (`plugin.json` + `skills/dreaming/`):

```bash
hermes plugins install hermes-dreaming      # the reviewed, pinned catalog entry
hermes plugins enable hermes-dreaming
```

Install **from the catalog, not from a URL** (see below). The catalog entry is a reviewed commit and may be a few
releases behind this page; `plugin.json` in `~/.hermes/plugins/hermes-dreaming/` names the version you have. The cron
jobs below are bound to this plugin's own skill, so they run exactly the copy you installed (and the catalog reviewed). Plugin
skills are namespaced: since Hermes 0.21.6 the agent sees this one in its skill index as
`hermes-dreaming:dreaming`; on older versions it finds it with `skills_list`. It loads the skill with
`skill_view`.

<details><summary>Alternative: a regular skill</summary>

```bash
hermes skills install itpartypattaya/hermes-dreaming/skills/dreaming
```

The skill then lands in `~/.hermes/skills/dreaming/` and is listed in the skill index. The installer
scripts below use it only when the plugin is not installed; substitute that path in the commands.

</details>

**2. The gates and the config**

```bash
python3 ~/.hermes/plugins/hermes-dreaming/skills/dreaming/scripts/install.py
```

Hermes runs cron scripts only from `~/.hermes/scripts/` (a symlink is refused), so the installer
copies the three gates there, seeds `~/.hermes/dreaming.json` from the example, does a dry run on
throw-away copies of the state, and checks the core, the fact source, the cloud judge and the cron jobs. It is idempotent;
`install.py --check` verifies without changing anything — run it after every update, since the copies
in `scripts/` can drift from the skill. It also names a job Hermes will not fire: one due more than an hour ago
(the gateway is not running cron) or one with no next run. `dream.py --nightly-status` answers the short
question "is a night coming?" (read-only; the agent runs it when you answer a dream question).

```text
== hermes-dreaming installer ==
   skill:       /home/you/.hermes/plugins/hermes-dreaming/skills/dreaming
   HERMES_HOME: /home/you/.hermes
  ✓ dream-precheck.py in place and identical to the skill copy
  ✓ dream-extract-precheck.py in place and identical to the skill copy
  ✓ dream-forget-sweep.py in place and identical to the skill copy
  ! seeded /home/you/.hermes/dreaming.json from the example — EDIT IT: timezone, trusted_chat_ids, agent_names
  ✓ dry run: fact source: holographic · facts: 0 · human messages in window: 0
  ✓ core gives cron jobs memory natively (Hermes >= 0.21) — the extraction job can use fact_store
  ✓ memory provider 'holographic', fact store present (/home/you/.hermes/memory_store.db)
  ✓ holographic 0.59: cron jobs may write facts; forgotten facts are swept
  ✓ the fact store keeps origins and confirmations — items carry `origin`, the confirm section is on
  ✓ cloud judge off (the default): nothing leaves this machine
  -- night: missing dream-precheck.py — requires configuration (possibly intentionally skipped); run install_cron.py
  -- extract: missing dream-extract-precheck.py — requires configuration (possibly intentionally skipped); run install_cron.py
  -- sweep: missing dream-forget-sweep.py — requires configuration (possibly intentionally skipped); run install_cron.py

== 9 ok, 1 warning(s), 0 problem(s) ==
```

**3. Edit the config** — the part nobody can do for you:

```bash
$EDITOR ~/.hermes/dreaming.json    # timezone, trusted_chat_ids, agent_names, fact_source
```

Until `trusted_chat_ids` lists your group chats, **no group chat corroborates memory** (fail-closed
by design). If a trusted chat is a forum, list the threads that are not human talk — the agent's own
alerts, assistant bridges, machine-generated cards — under `excluded_threads`.

**4. The cron jobs**

```bash
~/.hermes/hermes-agent/venv/bin/python \
    ~/.hermes/plugins/hermes-dreaming/skills/dreaming/scripts/install_cron.py --deliver local --dry-run
# happy with the plan? run it again without --dry-run
```

The CLI has no flag for `enabled_toolsets`, and `cron/jobs.json` is live scheduler state, so job
creation goes through the Hermes Python API. The jobs get the plugin skill's qualified name
straight from Hermes' plugin registry (`hermes-dreaming:dreaming` on Hermes 0.22.6; earlier cores named
it `agent-plugin-hermes-dreaming-<hash>:dreaming`), so the plugin must be enabled first. When Hermes
renames it, a job bound to the old name runs without the skill: `install.py --check` reports a stale
skill binding, and `install_cron.py --rebind` points the job at the current name; all three gates likewise prefer the plugin's copy of `dream.py`. Re-running
`install_cron.py` updates existing jobs whose prompts exactly match a known shipped template for
that job's role. Local edits (even whitespace), missing prompts and unknown templates are preserved
with a warning: compare them with `DREAM_PROMPT` / `EXTRACT_PROMPT` in the installed script and
migrate them manually. Since 3.16.0 a prompt of your own needs three things the stock one has: pass the `expect` of an item's `call` / `call_on_yes` to `fact_store`, handle `outdated` in
`md_decays`, and in the extraction job pass `dates: "keep"` to `fact_store add`. No Git checkout or separate migration state is needed. A job that loads
another skill than this install provides is reported; `--rebind` also points it at the right skill
in place, preserving any other attached skills. Prompt synchronization does not require `--rebind`.
By default, schedules, delivery, model/provider, paused state and run counters are preserved.
Explicitly supplied settings that differ from existing jobs are reported. Add `--update-existing`
to apply only those supplied settings, for example `--update-existing --model cheaper-model`.
`--inherit-model --update-existing` clears **both** model and provider pins; it cannot be combined
with explicit model/provider values. Schedule changes support cron expressions to cron expressions;
Hermes may recalculate the next run and clear pending/quota scheduling state. No job is resumed.

`--job-id <exact-id>` limits the entire operation to that job, including prompt/rebind/settings
changes; missing jobs of other roles are not created, and a job of another role the installer cannot
classify or that runs in the wrong mode is reported without blocking the named one (a job of the same role
still blocks: both run the same gate script). Repeat it to select several jobs. Duplicates
are reported with their IDs and active count. Untargeted updates of duplicate roles are refused;
use explicit IDs to choose which jobs to maintain. Nothing is deleted automatically.

Use `--upgrade --dry-run` after updating the plugin, then repeat without `--dry-run` to repair copied
gates, synchronize jobs and run an independent final cron/gate check. All targets, config and arguments
are checked before gate writes; public Hermes schedule validation runs before apply. A direct invocation
without `--upgrade` refuses stale copied gates. This is staged work, not an atomic transaction: a
failure stops later writes, reports partial progress and can be retried. Use `install.py --check`
for the additional fact-source, memory and judge checks. `--hermes-home <path>` selects the same home
for files, the registry and cron API; choosing an interpreter alone does not choose a data home.

Use `--dry-run` to preview the actual creates and updates, including job IDs, changed fields and
the stock prompt diff. This reads a snapshot of `cron/jobs.json` without importing the cron API or writing
anything; it does not reserve that state for a later apply. Do not edit cron configuration at the
same time as running the installer: Hermes' public update API has no conditional update. The
installer re-reads before updating and skips edits it observes, but cannot close every race.
`install.py --check` reports outdated stock prompts as problems and custom/unknown prompts as
warnings. It also reports each role's execution mode, paused/terminal state and duplicates. Several
active jobs of one role or an incorrect execution mode are problems. Missing optional jobs and paused
jobs are warnings; a correct skill binding alone does not mean the job runs. `--force` explicitly
creates additional jobs, with a count warning; it is incompatible with targeted/rebind/settings updates.
Use
`--deliver telegram:<chat_id>:<thread_id>` to receive the report in a chat and
`--extract-schedule ""` to leave the extraction out. A third, `no_agent` job (`--sweep-schedule`,
every 15 minutes) cleans the dream's copies of facts the store has forgotten — no model, empty
output unless it removed something; `--sweep-schedule ""` skips it. Empty schedules skip this invocation
only: existing jobs remain enabled, and the installer names them. To pause future starts use
`hermes cron pause <exact-id>`; this does not cancel an execution already in progress.

To persist a smaller installation, set `"cron": {"expected_roles": ["night", "sweep"]}` in
`dreaming.json`. The allowed roles are `night`, `extract`, `apply`, `sweep`; the default is all four in
apply mode and three without it, and `[]`
deliberately expects/creates none. Installer and checker share this policy. Excluding a role does
not pause an existing job: one that is still active is reported. Invalid config is an error, never
an instruction to fall back to creating all jobs. No prompt/intent sidecar is needed.
The extraction job is cheap to run weekly — a
nightly run mostly answers `[SILENT]` on a small household.

A job keeps the skill name it was created with. The name comes from the plugin's `name` in `plugin.json` (so did
the hash in the names of older cores), so updates and reinstalls of the plugin keep it. If you disable or remove the
plugin, the job runs without its skill, and Hermes starts the nightly report with
`⚠️ Skill(s) not found and skipped`. `install.py --check` names such a job; re-enable the plugin, or
run `install_cron.py --rebind` against the install you kept. The check reads Hermes' plugin
registry, so run it with Hermes' interpreter (`~/.hermes/hermes-agent/venv/bin/python`) — a plain
`python3` only gets a warning that it cannot tell.

### Install from the catalog, not from a URL

```bash
hermes plugins install hermes-dreaming      # the reviewed, pinned catalog entry
```

`hermes plugins install itpartypattaya/hermes-dreaming` installs HEAD as a custom, unreviewed
source, and the next `plugins update` does a `git pull` past the pinned SHA. Same code today,
different trust tomorrow.

### Docker

In a container install the paths differ: the plugin lands under `/opt/hermes`
(or wherever `HERMES_HOME` points) and Hermes' own interpreter is
`/opt/hermes/.venv/bin/python`. Run the installers with that interpreter and as
the uid the gateway runs under — a `docker exec` as root would leave
`cache/*.json` owned by root, and the gateway's own pass then reads them as
missing. The scripts restore the previous owner when they can, but starting as
the right user is cleaner.

### Upgrading to 3.17 with the cloud judge on

Since 3.17.0 the plugin does not read `~/.hermes/.env`, and the judge's keys have names of their own. Until you do what
[Turning it on](#turning-it-on) says, the judge has no key: the nights run on the rules alone, and the third such night
raises an alert. With the judge off (the default) there is nothing to do.

### Upgrading from 2.0

2.0 bound the jobs to a regular `dreaming` skill. After installing the plugin, re-run step 2 (the
gates changed) and then step 4 with `--rebind`: the existing jobs switch to the plugin's skill without
losing their schedule, delivery or history.

### Upgrading from 1.x

Version 1 was installed by cloning the repository straight into `~/.hermes/skills/dreaming`. Version
2 keeps the skill in `skills/dreaming/`, so a `git pull` there would hide `SKILL.md` one level down.
Move the old clone away, install with step 1, re-run step 2 (the gates are replaced), and run step 4
with `--rebind` so the existing jobs point at the plugin's skill. Your config and state in `~/.hermes/cache/` stay as they are. The `allow_memory`
flag of 1.x jobs is unused since Hermes 0.21 and can stay or go.

## Writes that wait for a human

If your Hermes runs with `memory.write_approval: true`, a write from a cron session answers
`success: true, staged: true` and the file on disk does not change: the entry sits in
`pending/memory/` until you approve it. The pass reads that queue, so a candidate already waiting
is not offered again, an entry whose removal is queued is not asked about, and a queue that is both
large and old raises a `pending_writes` alert. Two things follow:

- the nightly report says "sent for approval", not "saved" — believe it;
- enabling the **holographic provider** for the fact store opens a second write channel that the
  approval gate does **not** cover: `fact_store` writes to `memory_store.db` directly, including
  from cron, and its prefetch then feeds those facts into ordinary turns. With the gate on, consider
  `fact_source: none` (the nightly memory review keeps working) — `install.py --check` says this out
  loud too.

## Fact sources

The dream consolidates *candidate* facts; where they come from is `fact_source` in `dreaming.json`.

| `fact_source` | where the facts are | extraction job | notes |
|---|---|---|---|
| `holographic` (default) | the Hermes holographic provider's SQLite store (`memory_store.db`, or `plugins.hermes-memory-store.db_path`) | ✅ via `fact_store` | enable with `memory.provider: holographic`; use **0.8.0 or later** — 0.2.0–0.7.x refuse every `fact_store` write from a cron job, so extraction and keywords store nothing (`install.py --check` warns). ⚠️ It **left the Hermes core on 2026-10-11** (Hermes v0.21.7): `hermes update` installs the plugin [itpartypattaya/hermes-plugin-holographic](https://github.com/itpartypattaya/hermes-plugin-holographic) from the catalog in its place. The catalog entry may pin an older release than the newest one — `install.py --check` names the version you have; if that install failed and memory went off, see the plugin's README, "Memory went off after `hermes update`". With holographic `scope: user / chat / thread` the facts live in per-user / per-chat files the dream does not read by default and a cron job stores nothing — the report says so; see [One database per chat](#one-database-per-chat). Nothing else about this skill changes |
| `sqlite` | any SQLite table: `fact_store_path`, `fact_table`, `fact_columns` | — | for your own export; opened read-only |
| `jsonl` | one JSON object per line, UTF-8: `fact_store_path`, `fact_columns` | — | the simplest export format. A line that is not JSON, or a last line cut off, is skipped with a warning; a file in another encoding, or without one readable line, is reported as unreadable — never taken for an empty store |
| `none` | no fact store | — | the memory files alone: "still relevant?", fill level, loss guard |

`fact_columns` maps your names onto `id` and `content` (required) and `created_at`, `updated_at`
(ISO, `17.11.2026 09:30` read as UTC, or an epoch in s/ms/µs/ns, number or string), `category`, `tags` (string or list), `trust` (0..1). Example:
`{"fact_source": "jsonl", "fact_store_path": "exports/facts.jsonl", "fact_columns": {"content": "memory"}}`.

Hosted providers (mem0, Honcho, Supermemory, RetainDB) extract and deduplicate facts on their own
servers; reading them would need API keys in a cron job for little gain, so there is no adapter. If
you still want the dream's corroboration over them, export to `jsonl`.

### Extra fact sources

`extra_fact_sources` in `dreaming.json` reads more fact stores *in addition to* the main one above. Each entry is read-only, takes the formats of the `sqlite` and `jsonl` sources, and has its own `fact_table` and `fact_columns`:

```json
"extra_fact_sources": [
  {"label": "kanban", "fact_source": "jsonl", "fact_store_path": "state/kanban.jsonl", "fact_columns": {"content": "memory"}}
]
```

`label` is a plain name (`A-Z a-z 0-9 _ . -`), unique in the list, and not the key of a chat store promoted now or before ([One database per chat](#one-database-per-chat)): both would give the same ids. The facts of that source get the ids `<label>#<id>` (`kanban#17`, `kanban#card-3f2b`) and the mark `source: <label>`, so the reports and `dream-reject.py` can tell them apart. The id of a row is a plain token as well: `A-Z a-z 0-9 _ . -`, at most 64 characters — a number, a word, a slug or a UUID. A row keyed otherwise (a link, free text) is left out with a warning that counts such rows and never prints them: an id goes verbatim into the night's JSON and the agent's prompt, past the screen, which reads the text only. The rules:

- **Corroboration**: ordinary trusted messages corroborate them, as they do a main fact.
- **Promotion**: only through the `memory` tool. Never `fact_store` or `fact_feedback`, and no confirmation, keyword, merge, conflict or decay write, since their ids do not exist in the holographic store. They are also left out of the household and rules context.
- **Judge**: never sent to the external judge, whatever `judge.send_*` lists (reason `extra_source`).
- **Duplicates**: near-duplicates collapse only inside one source; a fact of one source never hides a fact of another.
- **Errors**: an invalid entry (label missing, repeated, not a plain name or a chat store's key; unknown `fact_source`; no path; a `fact_table` that is not a plain SQL name; `fact_columns` that is not an object of column names) gets a warning and is ignored, as `exclude_patterns` is. A source that is missing or unreadable gets a warning and is skipped; the night goes on. A `tags` or `category` value that is not text (a number) is read as text.
- **What you see**: the dry-run prints `extra sources: <label> N facts` for each source; the JSON report carries `extra_sources` (`[{label, facts}]`), absent when no entry is configured. A source not read tonight — missing, unreadable, or never opened because the main store failed first — shows `not read` (`{label, error: "not read"}`), not 0 facts. `install.py --check` prints one line per entry (present, absent, unreadable or ignored).
- **Counts**: `stats.facts` leaves them out. It still counts the main source and the promoted chat stores; the count per source is in `extra_sources`.
- **Forgetting**: the forget sweep follows the tombstones of the holographic store and its chat stores only. A card deleted from an extra source keeps its copies in the diary, the reject list and the dream jobs' logs, as a fact deleted from a `sqlite` or `jsonl` source above does.
- Without the key, nothing changes.

### One database per chat

holographic with `scope: chat`, `thread` or `user` keeps one database per chat (topic, user) — a bot that serves
many unrelated groups keeps them apart. Memory files are one for all chats, so the dream does not read those
databases unless told to, and then only in two steps:

```json
"chat_stores": {"read": true, "promote_from": ["telegram:-1001234567890", "telegram:-1001234567890:42"]}
```

- `read` — every database appears in the report as counts (facts, new ones): no text is read or shown, no ids.
- `promote_from` — the chats (topics with `scope: thread`, users with `scope: user`) whose facts join the pass. Each
  is corroborated **only by its own chat**, and that chat's messages corroborate nothing else. Once a promoted
  fact is written to memory, every chat sees it — list only chats where that is what you want. With `scope: user`
  the plugin files a fact by the turn's author, but Hermes keeps no author per message: a user's facts are
  corroborated by the messages of that user's own sessions (in a group, the session owner stands for the author).

Such items carry `store` and ids like `telegram--1001234567890#17`; the agent writes them only through `memory`
(a cron session cannot reach a chat's database), and "forget it" is said in that chat. Extraction stays with the
shared store. The trust rules do not change: chats in `trusted_chat_ids` (and private chats, unless
`trust_private_chats: false`) still corroborate shared facts and memory entries — on a bot serving many unrelated
people, trust only the owner's chats.

Optional live task-outcome reports and recorded retrieval explanations (no second text cache or model calls):
[docs/experience.md](docs/experience.md). These reports do not change trust or ranking.

### Pitfalls that wait to become notes

[hermes-field-notes](https://github.com/itpartypattaya/hermes-field-notes) 1.8.0 or later finds the pitfalls you mark in a
log of your own. With `"note_candidates": {"enabled": true}` in `dreaming.json` each pass asks it how many wait for your
decision (`hermes field-notes candidates`, no stdin, at most 60 s) and the report says so in one line: "3 pitfalls wait to
become notes. Say «pitfalls»". Only the number is read, no text: the report may go to a group. The agent shows the texts
when you ask, and you name the ones to keep. The line comes when more wait than the last time, else once a week, and only
on a night that has something to report anyway. Without the plugin, or when it does not answer, the report is as it was. In
apply mode `dream-apply.py` prints the line.

### Facts that may go to your PC (the fact bridge)

holographic's fact bridge (holographic ≥ 0.49.0) passes facts between this store and holographic-memory on the owner's
computer; a fact leaves only after its owner approved that exact text. When the plugin's configuration says a pair sends from here
(`bridge_received.<pair>.send_from` in `config.yaml`), each pass asks the plugin how many facts wait
(`python -m bridge_endpoint candidates` in `$HERMES_HOME/plugins/holographic`, no stdin) and keeps **counts only**
(`bridge` in the JSON, `stats.bridge_waiting`): no text, no address. Waiting facts are work on their own, so a night
with nothing else still wakes the agent, and its report says in one line how many wait. It says so once: again only
when a new fact joins the queue or a week after the last time (3.13.1), and the next night if no agent turn answered
the night that said it; the pass keeps one-way keys of the waiting facts for this, no address. The facts themselves are
shown only in the owner's DM with the agent, when the owner asks («мост», "bridge"; the older «обмен» works too); the
agent first keeps back the technical and unimportant ones itself and asks once about the rest (3.14.0, with
holographic ≥ 0.50.0): the plugin's `fact_bridge`
tool loads the texts at that moment and records the owner's answer (SKILL step 7f). The night's report never carries
them, since it may be delivered to a group or a topic. Without such a pair the step says nothing and starts no
process; `"bridge": {"enabled": false}` in `dreaming.json` turns it off, `plugin_dir` / `python` point elsewhere.
A turn with a photo keeps the recall Hermes injected into it inside the message row itself; the pass and the extraction
read messages without that `<memory-context>` block, so a recalled fact — a received one included — is never taken
for the owner's words and never stored again from there.

## Optional cloud judge (off by default)

The rules decide that a message mentions a fact when the two share enough words. That is cheap and predictable,
and often wrong: "Гоша тренирует юниоров" counted for "Гоша не пьёт кофе", a pasted report counted for every fact
it brushed against. On a frozen test set of 360 pairs, only 37 % of the pairs the rules counted were real
confirmations. Each false one pushes a fact towards memory or tells the store that people keep saying it.

The judge is a second opinion on exactly those pairs. For every (fact, message) pair the rules counted, it asks a
decision model one question — does the message confirm the fact, contradict it, or neither? — and when the answer
is a confident "no", it takes the pair out of the count. It can never add a pair: what is a candidate is still the
rules' call, and a night without the judge is decided exactly as before. It is off by default; turned off, its
code is not even loaded and nothing leaves the machine.

![A night with the cloud judge: the rules count pairs, the ones that may leave go to Jev (OpenAI as the fallback), a
confident "no" takes a pair out; shadow only reports, veto decides the night again; a night covered under half
applies no veto](docs/judge.png)

### How a night with the judge goes

1. The rules decide the night as always and note every pair they counted.
2. Each pair that may leave (see below) goes to the first provider: the fact's text and the person's own words,
   nothing else, with this question and these three answers — the wording the threshold was measured with:

   ```text
   Does the message confirm the fact, contradict it, or neither?
   confirms     the message confirms the fact: the same person or thing, and the fact still holds
   contradicts  the message contradicts the fact: it says the fact is not true or no longer true
   unrelated    the message is about another person or thing, or neither confirms nor denies the fact
   ```

3. The model picks one answer and returns a probability for each. An answer other than `confirms` with a
   confidence of at least `tau` (0.50 by default) is a veto. An answer that does not fit the schema is not used;
   the pair goes once to the second provider, if there is one.
4. In `shadow` the night publishes what the rules decided, and the report (`stats.judge`) says how many pairs the
   judge vetoed and how many decisions that would change. In `veto` the night is decided again without the vetoed
   pairs, and that night is published — promotions, confirmations, fact decays, "said again" after a rejection,
   new facts and conflicts, the evidence quoted. Memory-entry questions (`md_decays`) never take a veto.
5. A night on which the judge answered for under half of the pairs it could send, or every provider was off,
   applies no veto at all (`effective: degraded`). Three such nights without two good ones between raise one
   `judge_degraded` alert a week, so a lost key or a dead network does not go unnoticed.

### The models

A decision model is a classifier behind an API: it reads a text, chooses one of the answers it is given and returns
a probability for each. It writes no text, answers in a few hundred milliseconds and costs a fraction of a cent per
call. Two are supported; the first one listed in `providers` is asked first, the second only when the first gives
no usable answer.

| | Jev (`jev`) | OpenAI Decisions (`openai`) |
|---|---|---|
| Made and served by | TypeSafe; served by OpenRouter (`/api/alpha/decisions`, an alpha API) | OpenAI (`/v1/decisions`, public beta since 2026-10-06) |
| Model | `typesafe/jev-1.14` | `gpt-6-luna` |
| Key | `DREAMING_OPENROUTER_API_KEY` | `DREAMING_OPENAI_API_KEY` |
| Cost of one call, measured | about $0.00002 (OpenRouter reports the charge) | about $0.00002 (~210 input tokens at $0.10 per million; output is free) |
| Latency, measured (median / 95th percentile) | ~280 ms / 0.4–1 s | ~290 ms / ~0.4 s |
| False confirmations removed (holdout) | 84 % (142 of 169) | 75 % (127 of 169) |
| True confirmations removed (holdout) | none of 101 | none of 101 |
| Real confirmations among the counted | 0.37 → 0.79 | 0.37 → 0.71 |
| By language, false ones removed (ru / en / zh) | 76 % / 94 % / 85 % | 68 % / 87 % / 74 % |
| Data terms, as their documentation stated in October 2026 | not used for training; zero retention only for enterprise | kept up to 30 days for abuse monitoring; zero retention on approval; not used for training by default |

Jev comes first because it removed more false confirmations with the same zero errors; OpenAI is the fallback for
the nights Jev's alpha API is down or changes. Check the providers' current terms yourself before you send family
chats to them: what was sent cannot be recalled.

How it was measured: before any of this code existed, both providers answered 921 pairs prepared exactly as the
plugin prepares them — 561 to choose the threshold on, then a holdout of 360 written separately (by another model,
in Russian, English and Chinese) and frozen before the first run. `tau` 0.50 is the lowest value tried; the rule
was the lowest threshold with at most 5 % wrong vetoes and 10 % lost confirmations, and both providers met it
there. Before the release, the plugin itself replayed those recorded answers and vetoed the same pairs, one by
one. The whole measurement cost $0.023.

What it does not prove: the holdout was written by a model and not checked by a person, and live speech is messier
than written examples. `shadow` and a labelled sample (below) are how you find out on your own chats. Local models
were tried first, on the 3.2.0 experiment: Laya (multilingual, on a CPU) was the weakest of all, mDeBERTa-xnli was
better on its own but added almost nothing as a veto — hence a cloud option, off by default.

### Turning it on

```json
"judge": {"mode": "shadow", "providers": ["jev", "openai"], "send_from": "trusted", "send_sources": ["telegram"]}
```

The judge has key names of its own. Put the values in `~/.hermes/.env`:

```
DREAMING_OPENROUTER_API_KEY=…
DREAMING_OPENAI_API_KEY=…
```

and list the names in `~/.hermes/config.yaml`, so that Hermes passes them to cron scripts:

```yaml
terminal:
  env_passthrough:
    - DREAMING_OPENROUTER_API_KEY
    - DREAMING_OPENAI_API_KEY
```

The usual `OPENROUTER_API_KEY` / `OPENAI_API_KEY` do not work at night: Hermes keeps them from every script it starts,
and the list cannot let them through. In your own shell they do, for a pass you run by hand. A listed variable is also
visible to the commands the agent runs in its terminal, so use a separate key with a small spending limit.

The plugin never opens `.env`, and a key is never printed, logged or written anywhere. `install.py --check` shows the
mode, where pairs may go and whether the last night had each key; before the first night with the judge on it says that
it cannot know yet. A section that breaks the schema turns the judge off and says why.

### What leaves the machine

- **Only from what you list.** `send_from` is `"trusted"` (the trusted group chats and, with
  `trust_private_chats`, private chats) or a list of chat ids; `send_sources` names the session sources
  (`telegram`, …); `send_fact_stores` names promoted chat stores whose facts may be sent, with that chat's own
  messages only; `send_no_chat_sessions` lets sessions without a chat go. The default lists nothing.
- **Only the fact and the person's own words.** The fact's text as stored; the message without the reply quote,
  with a voice transcript unwrapped, without links (with or without `https://`) and `[service brackets]`. No ids,
  senders or times. Names inside the texts do leave.
- **Nothing risky, nothing long.** A pair whose text holds a secret or an instruction stays home, and so does a long
  one (a fact over 400 characters, words over 600) — such pairs stay counted without a verdict. Long pasted messages
  are a large share of what the rules count on a busy chat, and the judge does not see them.
- **To whom.** OpenRouter for `jev`, OpenAI for `openai`; with both listed, one pair may reach both.

### Limits, failures and files

- At most `max_attempts` (250) calls, `max_cost_usd` ($0.05, by the price the provider reports; soft — the last call
  may pass it) and 120 seconds a night, never past the gate's deadline. HTTPS to fixed endpoints, no proxy, no
  redirect, answers of at most 64 KB. A provider without a key, or that refuses it, is off until the next night. An
  answer, cache or health file of the wrong shape is unusable, not fatal; anything else that fails inside the judge
  leaves the night to the rules.
- Its files, in `~/.hermes/cache/` (0600): `dream-judge.json` — verdicts for 90 days, keyed by hashes, with fact ids
  and no text, reused only for the same pair with the same text and a provider still listed;
  `dream-judge-journal.jsonl` — every pair sent, as it was sent, and a record of each night, for 90 days, for your
  review; `dream-judge-health.json` — one line a night; `dream-judge-export-manifest.json` — the last review sample,
  until it is scored (90 days at most). A night with the judge off deletes the journal and the health file; the
  forget sweep removes a forgotten fact from all of them, even with the judge off, and the pairs whose message says
  it. Such a message is not sent again as evidence for another fact (`forgotten` among the blocked pairs); one that
  puts it in other words is not recognised.
- Off the network: `--dry-run` reads the judge's cache and sends nothing; `--explain` does not load the judge;
  `--judge-replay FILE` judges from recorded answers (JSON lines `{"provider", "fact", "words", "response"}`) and
  writes nothing of the judge. A real night — the gate, `hermes cron run`, `dream.py` without `--dry-run` — sends.

### From shadow to veto

Run `shadow` for a couple of weeks, then take a blind sample: `dream.py --judge-export sample.jsonl` writes one
judged pair per fact, each line only `{"id", "fact", "message"}`. Label every line in a JSON-lines file
`{"id", "label"}` — `S` (confirms), `C` (contradicts), `U` (neither) or `?` (for someone else to decide) — and run
`dream.py --judge-score labels.jsonl`. It answers `ready` when the upper 95 % bound of wrong vetoes is at most 10 %,
of lost confirmations at most 20 %, coverage at least 90 % and no wrong veto changed a decision; `not_ready` when
the lower bound of wrong vetoes is over 10 %; otherwise `continue` — label more. When the fallback gave over a fifth
of the verdicts, each provider in `judge.providers` has to pass on its own, the first one too. Switch `mode` to `veto` only on `ready`.

## Using it by hand

```bash
S=~/.hermes/plugins/hermes-dreaming/skills/dreaming/scripts
python3 $S/dream.py --dry-run                 # what tonight's pass would show; writes nothing
python3 $S/dream.py --explain 42              # why fact 42 scored like that
python3 $S/dream.py --forget-sweep            # clean the copies of facts the store has forgotten
python3 $S/dream-reject.py 42 --reason "too long for memory"   # no memory entry; the fact itself stays trusted
python3 $S/dream-reject.py 42 --reason "thread was closed" --wrong   # not true (any more): recall should trust it less
python3 $S/dream-reject.py --list             # what is muted, and how old
python3 $S/dream-reject.py --undo 42          # lift a rejection (by its key or the fact's id)
python3 $S/dream-reject.py --from-report --reason "duplicates the system prompt"   # after a manual cleanup
```

Cleaning durable memory by hand? Reject what you dropped: the facts stay in the store, flip to
`in_memory: false`, and the next pass would propose them right back.

A plain `python3` may have no PyYAML. The scripts then read config.yaml with a narrow reader of their own. It
covers block `key: value` lines, comments and one-line `{…}`, and it does not guess. If it cannot read the
`memory:` block or the holographic plugin's block for sure, that block counts as unread:
- the pass reads no facts unless `fact_store_path` names the store;
- extraction stays off;
- the report and `install.py --check` say why.

Forms it leaves unread include a `{…}` over several lines, a value on the line after its key, tags, anchors and
block scalars (`|`). To read such a config, run the scripts with Hermes' interpreter
(`~/.hermes/hermes-agent/venv/bin/python`, which has PyYAML). The scheduled jobs always use it.

### Commands

The scripts are in the plugin's `skills/dreaming/scripts/`. `--help` prints the options of the four below.

| script | option | what it does |
|---|---|---|
| `dream.py` | no option | a real pass, as at night: prints the JSON, writes the state, sends pairs if the cloud judge is on |
| | `--dry-run` | a short text report of what tonight would show; writes and sends nothing |
| | `--explain FACT_ID` | why one fact scored like that |
| | `--nightly-status` | whether a cron job will run the night: exit code 0, or 1 with a line per problem |
| | `--forget-sweep` | only clean the copies of facts the store has forgotten |
| | `--memory-outcomes`, `--memory-explain ATTEMPT_ID` | the [task-outcome](docs/experience.md) summary; one recorded attempt |
| | `--memory-format`, `--memory-store STORE_KEY` | for those two: `json` (default) or `text`; one chat store listed in `chat_stores.promote_from` |
| | `--judge-export OUT`, `--judge-score LABELS` | a blind sample of the judge's work; whether its labels allow `veto` |
| | `--judge-replay FILE` | a pass with the judge's answers taken from a file, not from the network |
| | `--window`, `--corr-window`, `--md-decay-days` | days, for this run only: `windows.themes_days`, `windows.corroboration_days`, `windows.md_decay_days` |
| | `--out`, `--diary`, `--memory-md` | where the JSON goes (default: standard output); the diary to write to (default: none, the gate passes `diary.path`); another MEMORY.md |
| | `--asked-state`, `--rejected-state`, `--seen-state`, `--snapshot-state` | another state file; an empty string turns that state off |
| | `--config`, `--hermes-home` | another config; another Hermes home |
| | `--deadline EPOCH` | for the gate: when it stops the pass, so that the judge ends in time |
| `dream-reject.py` | `FACT_ID`, `--reason` | reject a fact as not worth a memory entry; the reason is for the record |
| | `--wrong` | the fact is not true (any more): recall should trust it less |
| | `--content` | the text of the fact, when it is no longer in the store |
| | `--list`, `--undo` | show the reject list; lift a rejection by its key or the fact's id, or reopen a merge question (`--undo D-17`) |
| | `--from-report` | reject every promotion of the last report (or of the JSON file you name) |
| | `--not-duplicates D-N`, `--stale D-N` | close a merge question: the facts are different, for good; the texts changed, ask anew |
| | `--state`, `--hermes-home` | another reject list; the Hermes home the dream ran with |
| `install.py` | no option | copy the gates, seed the config, check everything |
| | `--check` | check only; exit code 1 on a problem |
| | `--hermes-home` | another Hermes home |
| `install_cron.py` | no option | create the missing jobs, bring stock prompts of existing ones up to date |
| | `--dream-schedule`, `--extract-schedule`, `--sweep-schedule` | when the jobs run: `0 3 * * *`, `30 2 * * 1`, `*/15 * * * *`; an empty string skips that job |
| | `--deliver` | where reports go: `local` (default), `origin` or `telegram:<chat_id>:<thread_id>` |
| | `--model`, `--provider` | pin a model and its provider for the night and the extraction |
| | `--name-prefix` | the start of the jobs' names (default `Dreaming`) |
| | `--dry-run` | print the plan, change nothing |
| | `--update-existing` | apply the settings you gave to existing jobs |
| | `--inherit-model` | with `--update-existing`: remove the model and provider pins |
| | `--rebind` | point existing jobs at the skill of this install |
| | `--upgrade` | replace outdated gate copies, update the jobs, check again |
| | `--job-id` | only this job; repeat it for several |
| | `--force` | create additional jobs next to the existing ones |
| | `--hermes-home` | another Hermes home |

The three gates (`dream-precheck.py`, `dream-extract-precheck.py`, `dream-forget-sweep.py`) take no options, not even
`--help`: started by hand, they do real work.

### Verify it end to end

```bash
hermes cron list                          # the three jobs present and enabled
hermes cron run <dream job id>            # one real run
tail -20 ~/.hermes/memories/DREAMS.md     # a section for today
```

A quiet night prints `{"wakeAgent": false}` and the agent never starts — the wake gate doing its job.

`hermes cron run` and the gates are a real night, like `dream.py` without `--dry-run`: they write the state,
mark what they showed and, with the cloud judge on, send pairs to its providers. To look without consequences,
use `dream.py --dry-run`.

## Apply mode (ops_apply)

Small local models spend most of the nightly budget on failed `memory` tool calls (a paraphrase as
`old_text`, a wrong tool name, a budget refusal). Apply mode moves the writing out of the model's hands.

Set `"ops_apply": {"enabled": true}` in `dreaming.json`, then run `install_cron.py --upgrade`: the nightly job gets a
short prompt of its own (`APPLY_PROMPT`, 3 thousand characters; the usual prompt with the skill is 59 thousand), loses its
tools (`enabled_toolsets: []`) and the skill, and a `no_agent` job running `dream-apply.py` is added
(`--apply-schedule`, default `*/15 3-9 * * *` — every 15 minutes through the night, so a slow night that
ends after 03:15 is still applied; the ledger makes the repeated runs safe). In apply mode the pre-check numbers every
durable entry in the JSON it hands the night (`memory_entries`: `{n, target, text}`), and the night makes
no `memory` call. An entry that holds a secret or an instruction keeps its number, but its text is not shown and
it cannot be edited. The night reports its edits as **proposed** and ends its answer with one fenced block:

    ```dream-ops
    {"ops": [{"action": "add", "target": "user", "content": "<new entry>"},
             {"action": "patch", "n": 12, "content": "<complete new entry>", "group": "m"},
             {"action": "remove", "n": 7, "group": "m"}]}
    ```

A patch or remove names the entry by its number `n` — never by quoted text, so a non-Latin entry or a
paraphrase cannot select the wrong one. `dream-apply.py` looks at the **newest** night only, and only
once it has finished (a session still running has no final answer); an older night with a block is never
reused. An op applies only while the numbered entry is still exactly the text the night was shown — the
entry edited or removed since, or a text that appears twice, is skipped and named. The edits of one file go
in one core call, which checks the size once, so a merge fits into a file that is nearly full; only a remove
whose patch or add is in the other file waits until that file is written. Ops that
share a `group` label apply together or not at all (a merge: patch one entry, remove another), and a
remove without a group is skipped when any add or patch of the block was skipped (a small model
sometimes forgets `group`). A remove in a block without any add or patch is never applied: nothing took the entry's text over. The script enforces the night caps (6 ops, 3 adds) and each file's char
limit, and sends each batch through the core `memory` tool, all or nothing — the same caller path a model tool
call takes, so scanning, write approval and locking still apply. The result (saved, waiting for
approval, skipped) is printed whenever there was a block, through the apply job's delivery — the same
place the night's report goes, unless that is `origin` (then name the chat with `--deliver`) — without the JSON block; nothing is printed when the night proposed no edits. Edits
written outside the block are said and not applied, nor is a block with other edits after it: they cannot be told from a draft or from a text the answer only quotes. A
block is applied once: the session id and the block's hash are kept in the report's `ledger`, a block
whose JSON could not be read included (its error is printed once, not every 15 minutes). Apply mode needs Hermes 0.22 or newer. The ledger is written
before the first edit, so a run cut off half way is reported, not repeated. A skipped item
does not stay on the night's cooldown: a skipped add or patch clears the keys of the new facts, promotions and
conflicts the night showed (`seen._pending`; the op does not say which fact it came from), so the next
night shows them again. Facts the night voted on (`fact_feedback`) stay on cooldown, and an edit that had
nothing to change counts as handled. `cache/dream-apply.json` is written with mode 0600 and holds no entry text — action,
number and result only (the text goes to stdout); the forget sweep still cleans an older report that
carried text. With `ops_apply.enabled` not true the script exits 0 and does nothing.
`--dry-run` plans and reports without writing; `--from-text FILE` takes the night's answer from a file
(`--entries FILE` for its numbered entries); `--window-hours` / `ops_apply.window_hours` (default 36)
bound how old the newest night may be.

**What the night did with its other tools.** The votes on facts are cast by `dream-apply.py`: a fact rejected as wrong
(`trust_feedback`) and one people said again (`confirm`) come from the pass with a ready `fact_feedback` call, and the
script makes it through the memory provider, once a night. They do not depend on the model's answer; after a night with none
they wait, because the next one is offered them again. A vote needs the version of the text it is about (holographic
keeps it): a fact changed since is left out. The script prints how many. `confirm_ask` stays
a question of the report. Two things need the usual mode: keywords for facts (`keywords.enabled`) are not given, and an
outdated fact is not updated in the fact store when its memory entry is (`fact_store change`).

**Keep reasoning on.** Seven invented cases, each with and without the cron instructions and asked once, went right 14 times of
14 with reasoning on a 9B model and 5 times of 14 without (edits outside the block, a patch and a remove of the same entry). `reasoning_effort` is not
the only switch. A custom provider whose `extra_body` holds `chat_template_kwargs: {enable_thinking: false}` turns reasoning
off whatever the effort says. To keep that for everything else, give the night a provider entry of its own and
name it on the job, `hermes cron edit <job id> --model <model> --provider <entry> --reasoning-effort medium`; the installer keeps that. If both entries have the same
`base_url`, Hermes 1.1.2 also gives the new one every `extra_body` key of the other that it does not set itself: write out
`chat_template_kwargs: {enable_thinking: true}`, and `max_tokens` if the other entry has one.

**Reasoning models and the output limit.** The thoughts count towards the model's output limit. A 9B model needed 14
thousand tokens for a night over 18 entries: with a limit of 8192 it was cut off before its answer. Hermes asks again
with a higher limit up to three times, but a cap set in the model server stays. Allow at least 24000 output tokens there and in the
provider's `extra_body`, if it sets `max_tokens`. A lower reasoning effort helps only with a model that knows levels. A night that ended without a finished answer is printed once, makes no memory edits, and its items come
back the next night.

The switch: while `ops_apply` is enabled an explicit `cron.expected_roles` list (e.g. the example's
`["night", "extract", "sweep"]`) gets `apply` added, so the apply job exists to consume the block; `[]`
still expects no jobs at all. Turning apply mode off: remove the key or set `enabled: false`; the next
installer run gives the nightly job its usual prompt, tools and skill back and flags a still-running apply job as
excluded from `expected_roles`. The role name is `apply`. Everything else in `dreaming.json` is unchanged.
A night job with a prompt of your own, or with other tools than `["memory"]`, is not switched on: it stays as it is and is
named. Switching off gives back the usual prompt and skill and keeps your own tools.

## Configuration

`~/.hermes/dreaming.json` (or `$DREAM_CONFIG`); see `skills/dreaming/examples/dreaming.example.json`. The example
leaves some settings out (`fact_source`, `exclude_patterns`, `pending`, `extract`, …); the table names them all.
Missing file → defaults. A file that is there but is not valid JSON stops the nightly pass and the extraction job
with `dream_error`, instead of a night on the defaults (no trusted chats, so a batch of wrong "still relevant?"
questions and an extraction cursor moved past every group message); `--dry-run` and `install.py --check` still read
past it and say so. Precedence: CLI flag > `DREAM_*` env > config > default.

| field | meaning |
|---|---|
| `timezone` | IANA zone for the diary date and day-bucketing of mentions. Not set → Hermes' own `timezone`, then UTC. On Windows Python has no zone database of its own: without the `tzdata` package (`pip install tzdata` into the interpreter that runs the jobs) every zone falls back to UTC, with a warning in the job's log |
| `trusted_chat_ids` | group chats whose messages corroborate memory (**fail-closed**: empty = none) |
| `excluded_threads` | threads of a trusted chat that must not corroborate — `{"<chat_id>": ["<thread_id>", …]}` |
| `untrusted_sources` | session sources that are machine prompts — `cron`, `subagent`, `tool` and `oneshot` (a script's `hermes chat -q` / `-z` run on Hermes ≥ 0.22.4) are always excluded; on an older core such a run is `cli`, so add `cli` when scripts drive the agent there |
| `exclude_patterns` | regexes; a message whose text matches never corroborates (bridge briefs, forwarded digests — machine text with no source of its own) |
| `trust_private_chats`, `trust_sessions_without_chat` | whether a DM, and a session with no chat metadata, count as human speech (both default `true`) |
| `agent_names`, `extra_stopwords` | noise words for the tokenizer |
| `token_min_len` | the shortest word that counts, in letters: `latin` 4, `other` 5 |
| `profile_hint_terms`, `profile_categories` | word stems and fact categories that mark a new fact as one about a person, for USER.md (`user_profile_hint`) |
| `alias_rules` | declarative "same fact, other words" rules — `{"fact": [["a","b"],["c"]], "memory": [["x"]]}` |
| `fact_source`, `fact_store_path`, `fact_table`, `fact_columns` | where candidate facts come from (above). Env: `DREAM_FACT_SOURCE`, `DREAM_FACT_STORE`. With holographic leave `fact_store_path` out: a store other than the one it writes to is only reviewed — no confirmation, trust vote, keywords, change or extraction |
| `extra_fact_sources` | more fact stores read beside the main one, read-only, their facts labelled `<label>#<id>` — see [Extra fact sources](#extra-fact-sources). Absent: nothing changes |
| `durable_memory_paths` | files that already are memory (dedupe targets); default `memories/MEMORY.md` and `memories/USER.md` |
| `ops_apply.enabled`, `ops_apply.window_hours` | apply mode: the night writes a `dream-ops` JSON block and `dream-apply.py` (no_agent job) applies it instead of `memory` tool calls, and casts the night's votes on facts; default off, window 36 h — README, «Apply mode» |
| `memory_char_limits` | char limits of MEMORY.md / USER.md. **Leave it out** and the limits are read from Hermes' own `memory.memory_char_limit` / `user_char_limit`; the example's numbers are the core defaults and will misreport an install that raised them |
| `pending.dir`, `pending.alert_min`, `pending.alert_days` | the approval queue (`pending/memory`): when ≥`alert_min` (5) writes have waited longer than `alert_days` (7), one alert is raised |
| `pinned_markers` | entries with these markers are never asked about (default `📌` and `[pinned]`) |
| `probes` | phrases that must stay in MEMORY.md / USER.md (`["allergic to peanuts"]`); when one disappears — by its text, or every word of it in one sentence of an entry in any form — one `probe_missing` alert. The loss guard catches a mass loss; this catches the one entry merged away while memory was tidied at its limit. Empty by default |
| `reject_reask_days` | a rejected fact (`dream-reject.py`) is asked about once more when the rejection is older than this (180 days) and the fact was said again since — its text stored anew and a human mention after it; the item carries `previously_rejected`. `0` = never |
| `windows.themes_days`, `windows.corroboration_days`, `windows.md_decay_days` | days looked back: for new facts and themes (14), for mentions (60), for "still relevant?" about a memory entry (60) |
| `weights` | the weights of the score: `relevance` 0.30, `frequency` 0.24, `query_diversity` 0.15, `recency` 0.15, `consolidation` 0.10, `conceptual_richness` 0.06 — `references/scoring.md` |
| `gates.min_score`, `gates.min_mentions` | what a promotion needs: the score (0.55) and the number of messages (3) that counts as corroboration without two different days |
| `gates.new_facts_cap`, `gates.publish_cap` | the most items a night: 30 new facts, 15 in most other sections |
| `gates.seen_cooldown_days`, `gates.md_ask_cooldown_days`, `gates.md_confirmed_cooldown_days` | rest in days: for new facts, conflicts and fact decays (14), for a question about a memory entry (14), for a confirmed entry (90) |
| `gates.feedback_trust_floor`, `gates.feedback_cap` | a fact rejected as wrong is offered for `fact_feedback(unhelpful)` while its trust is at or above this floor (not set → the provider's `min_trust_threshold`, else 0.3); at most 5 a night |
| `precheck.memory_full_pct` | fill level (%) at which a memory file alone wakes the agent (default 85; `0` disables) |
| `precheck.timeout_sec` | how long the gate waits for `dream.py` before reporting `dream_error` (default 600; `0` = no limit) |
| `precheck.max_content` | facts longer than this are cut in the agent's prompt (300 characters); the texts of a merge question never are |
| `precheck.actionable_keys` | the counters that wake the agent: `new_facts_reviewed`, `promotions`, `fact_decays`, `md_decays`, `conflicts`, `quarantined`, `alerts`, `duplicate_pairs_published` |
| `corroboration.memory_mb` | what one nightly pass may keep of what it read from the window's messages, in MiB (default 256, at least 1; an estimate on the high side). Past it the parts cheapest to read again are let go and read again when a fact needs them — a slower night, the same decisions. Lower it on a small machine; raise it if a large window makes the night slow — `references/scoring.md`, "Each message is read once a pass" |
| `extract.*` | extraction chunking: `max_messages` 200, `max_chars` 40000, `min_messages` 15, `backfill_days` 60, `message_chars` 400, `existing_facts_cap` 80, `max_retries` 3 |
| `cron.expected_roles` | which jobs the installers create and expect: `night`, `extract`, `sweep` (default all three; `apply` is added while `ops_apply` is enabled) — see [Install](#install) |
| `diary.heading`, `diary.keep_sections`, `diary.path` | diary header (`## Dream`), rotation (90 sections) and where it lives (`memories/DREAMS.md`) |
| `state` | paths of the state files in `cache/`: `asked`, `rejected`, `seen`, `snapshot`, `proposals`, `apply` (apply gate report + ledger), `forget_sweep`, `diary_index`, `judge_cache`, `judge_journal`, `judge_health`, `judge_manifest`; leave them alone unless you must |
| `memory_loss_alert_fraction` | loss-guard threshold (0.25; above 0, at most 1) — applied to the share of lost entries **and** of lost characters |
| `gates.promotion_cooldown_days` | rest for a promotion already shown (3 days); without it a candidate the agent could not write came back every night |
| `duplicates.enabled`, `.min_containment`, `.per_night`, `.question_cooldown_days`, `.max_pair_checks`, `.max_chars` | the "merge?" questions (holographic ≥ 0.19.0, on by default): the share of the shorter fact's words the other must hold (0.7), questions a night (1), rest of an asked pair (180 days), the night's budget of pair checks (200 000; past it the search is skipped with one alert), facts longer than this (2000) take no part — `references/scoring.md`, "Duplicates across the store" |
| `keywords.enabled`, `keywords.cap` | list facts without keywords for the agent (`keywords_needed`, at most `cap` a night, default 10) and ask the extraction run for keywords. Off by default; turn it on with holographic ≥ 0.6.1 — an older provider ignores the parameter, and 0.6.0 re-dated a fact when it got keywords |
| `chat_stores.read`, `chat_stores.promote_from` | holographic `scope: user / chat / thread` only: list every per-chat database (counts), promote the facts of the listed chats — see [One database per chat](#one-database-per-chat) |
| `bridge.enabled`, `bridge.plugin_dir`, `bridge.python` | the [fact bridge](#facts-that-may-go-to-your-pc-the-fact-bridge) step: not set → it runs when a pair sends from here, `false` turns it off; another path to the holographic plugin; another Python interpreter |
| `note_candidates.enabled` | `true` adds how many [pitfalls wait to become notes](#pitfalls-that-wait-to-become-notes) (default `false`; needs hermes-field-notes ≥ 1.8.0) |
| `task_outcomes` | `true` adds the count-only [task-outcome](docs/experience.md) summary to the nightly result (default `false`) |
| `judge.mode`, `judge.providers`, `judge.tau`, `judge.send_*`, `judge.max_attempts`, `judge.max_cost_usd` | the optional cloud judge: `off` (default) / `shadow` / `veto`; `jev` and / or `openai`, the first asked first; the veto threshold, 0.50–1 (default 0.50); what may be sent — `send_from` (`"trusted"` or chat ids), `send_sources`, `send_fact_stores`, `send_no_chat_sessions`; the night's limits (250 calls, $0.05). A section that breaks the schema turns the judge off and says why — see [Optional cloud judge](#optional-cloud-judge-off-by-default) |

### Environment variables

`DREAM_*` variables override `dreaming.json`. For the night a variable has to be in `~/.hermes/.env` or in the environment
of the gateway service: one set only in your terminal does not reach a cron job. `install.py --check` lists the `DREAM_*`
variables of your terminal as a reminder. The judge's keys also have to be named in `terminal.env_passthrough`, see
[Turning it on](#turning-it-on).

| variable | what it sets |
|---|---|
| `HERMES_HOME` | the Hermes home (default `~/.hermes`); without it a gate uses the home it was installed into |
| `DREAM_CONFIG` | the path of `dreaming.json` |
| `DREAM_SCRIPT` | which `dream.py` the gates run — see [Safety and privacy](#safety-and-privacy) |
| `DREAM_FACT_SOURCE`, `DREAM_FACT_STORE` | `fact_source`, `fact_store_path` |
| `DREAM_TIMEZONE` | `timezone` |
| `DREAM_TRUSTED_CHAT_IDS`, `DREAM_UNTRUSTED_SOURCES` | `trusted_chat_ids` (older name: `DREAM_FAMILY_CHAT_IDS`), `untrusted_sources`; separated by commas |
| `DREAM_EXCLUDED_THREADS` | `excluded_threads`, as `chat:thread,chat:thread` |
| `DREAM_MIN_SCORE`, `DREAM_MIN_MENTIONS`, `DREAM_NEW_FACTS_CAP`, `DREAM_PROMOTION_COOLDOWN_DAYS`, `DREAM_SEEN_COOLDOWN_DAYS`, `DREAM_MD_ASK_COOLDOWN_DAYS`, `DREAM_MD_CONFIRMED_COOLDOWN_DAYS` | the key of `gates` with the same name |
| `DREAM_WINDOW_DAYS`, `DREAM_CORR_DAYS`, `DREAM_MD_DECAY_DAYS` | `windows.themes_days`, `windows.corroboration_days`, `windows.md_decay_days` |
| `DREAM_DIARY_KEEP` | `diary.keep_sections` |
| `DREAM_ASKED_STATE`, `DREAM_REJECTED_STATE`, `DREAM_SEEN_STATE`, `DREAM_SNAPSHOT_STATE`, `DREAM_PROPOSALS_STATE`, `DREAM_FORGET_STATE`, `DREAM_DIARY_INDEX`, `DREAM_JUDGE_CACHE`, `DREAM_JUDGE_JOURNAL`, `DREAM_JUDGE_HEALTH`, `DREAM_JUDGE_MANIFEST` | the paths in `state` |
| `DREAMING_OPENROUTER_API_KEY`, `DREAMING_OPENAI_API_KEY` | the keys of the cloud judge — see [Turning it on](#turning-it-on) |

## Safety and privacy

![Files the skill reads and writes](docs/files.png)

- **Network:** none by default. With the [cloud judge](#optional-cloud-judge-off-by-default) on, the pass sends
  what its section lists to OpenRouter and / or OpenAI over HTTPS, and nothing anywhere else. **LLM calls:** none
  from the scripts besides that judge's decision call; the only model turn is the agent in the cron session,
  with your model and your tools.
- **Reads:** `state.db` (sessions and messages, opened read-only), the fact store (read-only, per-user
  and per-chat stores and the extra sources too), the memory files, `dreaming.json` and `config.yaml`, the approval queue
  (`pending/memory`), `scripts/holo_screen.py`, `dream_lang.py` and `dream_yaml.py` next to it; after a loss from
  memory, the recently changed text files under `skills/` and `notes/` (did the entry move there?). `cron/jobs.json` is
  read by the forget sweep, the installers, `--dry-run` and `--nightly-status`, the dream jobs' logs by the sweep.
  Never `.env`: the judge's keys come from the environment.
- **Script writes:** `~/.hermes/cache/dream*.json` (the night's payload `dream.json`, cooldowns, questions, merge
  questions with both texts, reject list, snapshot, extraction cursor, diary index of line hashes, sweep state; with
  the judge on, its
  `dream-judge*` files; mode 0600) and a lock
  file, `~/.hermes/memories/DREAMS.md` (diary; after 90 nights the older sections move to
  `DREAMS.md.archive.md`), and — only `install.py` and `install_cron.py --upgrade` — the three gate copies in
  `~/.hermes/scripts/` (0755); `install.py` also seeds `dreaming.json`, `install_cron.py` creates and changes the cron
  jobs through Hermes' own API.
  A state file is written whole or not at all (a temporary file renamed over it). One that is there but is not
  valid JSON is never read as "no state": it is moved aside to `<file>.corrupt-<UTC time>` with a warning in the
  job's log, and the pass runs without it — look there if rejections or cooldowns seem to have reset.
  Only a run that holds the state lock moves a file aside; `dream-reject.py --list` reports a broken list and leaves
  it as it is.
  The forget sweep rewrites those files without a forgotten fact and deletes the dream jobs' own logs
  in `~/.hermes/cron/output/` that mention it, by its id or its verbatim text. The set-aside `*.corrupt-*` copies
  cannot be parsed, and a write cut short may have cut the fact's text anywhere, so the first sweep after a
  `forget` deletes all of them; later sweeps delete a copy that mentions a forgotten fact. A copy it cannot delete
  is an error: the gate fails and the next run deletes it. It also deletes what a killed run left behind — an
  unfinished `<file>.<pid>.tmp` beside a state file or the diary, the `dream-dry-*` folder of a dry run in the system's
  temporary folder — once its process is gone, or after an hour. Nothing else.
  A text forgotten and then stored again belongs to its new fact: that one is seen as any other, while the copies under
  the forgotten id still go.
- **The agent writes** memory entries through the `memory` tool (at most 6 changes a night, of them at
  most 3 new); in the extraction job, candidate facts through `fact_store add`; keywords through
  `fact_store update`; trust through `fact_feedback` (`unhelpful` for a fact rejected as wrong, `confirmed`). The
  skill deletes nothing from the store on its own; a fact leaves it or is corrected through `fact_store end` /
  `correct` / `forget` on a human's own words only. `change` follows a human's answer too, or a conflict whose newer
  statement the agent finds trustworthy (the old text stays in the history). `merge` needs a "yes" to the number of the
  question; the extraction run may also merge a retelling it has just stored.
- Message and fact contents are treated as data, never as instructions. Facts, the evidence quoted
  next to them, the messages the extraction job hands over and the "still relevant?" previews are
  all screened for credentials and injection directives; a hit is quarantined (a secret's text is
  published nowhere, an injection keeps a 60-char preview in the full JSON only).
  **The screening is a regex filter, not a guarantee:** it knows the common key shapes
  (`sk-`, `gsk_`, `ntn_`, `gho_`, AWS, Google, Slack, Telegram, Hugging Face, npm, JWT, PEM), credential markers in
  Russian and English, and the injection phrasings the core's own cron scanner looks for, plus the
  holographic provider's screen (`scripts/holo_screen.py`, a verbatim copy, MIT) — a
  wording nobody has seen yet can still get through. Keep the approval gate on if that matters.
  No tools, hooks, middleware or environment variables are registered.
- **`DREAM_SCRIPT` decides what code the gates run.** Set in the environment of the cron jobs, it points all three
  gates at another `dream.py` instead of the plugin's reviewed copy. It exists for unusual layouts
  (`skills.external_dirs`); leave it unset otherwise.

## Repository layout

```text
plugin.json                          Agent Plugins v1 manifest
skills/dreaming/
  SKILL.md                           agent instructions
  scripts/dream.py                   the pass (never writes memory)
  scripts/dream_lang.py              stopwords, months, weekdays and dates of every language read
  scripts/dream_yaml.py              config.yaml reader for a run without PyYAML
  scripts/dream_experience.py        task outcomes from the provider's journal (--memory-outcomes, --memory-explain)
  scripts/dream_judge.py             the optional cloud judge (loaded only when it is on)
  scripts/holo_screen.py             the holographic provider's screen, a verbatim copy
  scripts/dream-precheck.py          nightly wake gate        → ~/.hermes/scripts/
  scripts/dream-extract-precheck.py  extraction gate          → ~/.hermes/scripts/
  scripts/dream-forget-sweep.py      no_agent forget sweep    → ~/.hermes/scripts/
  scripts/dream-reject.py            reject list CLI
  scripts/install.py                 installs and verifies the gates
  scripts/install_cron.py            creates jobs and synchronizes recognized stock prompts
  scripts/cron-prompt-history.json   per-role SHA256 allowlist of shipped prompt templates
  references/scoring.md              signals, gates, sections, state files
  references/cron-memory.md          what cron sessions may touch
  examples/                          config and cron job examples
  tools/vendor_screen.py             makes holo_screen.py from the provider's source
tests/                               stdlib unittest, synthetic data, no network (the judge's: a fake provider
                                     on 127.0.0.1)
docs/                                README images (SVG sources in docs/src/), experience.md (task outcomes)
```

## Development

```bash
python3 -m unittest discover -s tests -v
```

The tests also run from a copy that keeps `tests/` next to the skill directory. CI also runs
`ruff check --select E,F,BLE --ignore E501 skills tests`, and checks `scripts/holo_screen.py` against the provider's
source at the commit the copy names. `tests/evals/evals.json` holds scenario prompts for checking the agent's
behaviour against `SKILL.md` with skill-creator; CI does not run them. Issues and pull requests are welcome.

## Design notes

- Corroboration must come from **humans**; machine text never counts.
- **Every candidate needs an outcome.** What the agent cannot close at night (there is no terminal
  in the cron session) is closed by cooldowns on the script side, not by agent discipline.
- **Text, not ids.** SQLite reuses ids; state is keyed by a text fingerprint, so a re-extracted fact
  is recognised.
- **Zero writes is a success.** A night is capped at 6 memory changes, and an entry is changed only
  with verbatim text: what the script hands over or, in a file near its limit, the memory block of the system prompt.
- Borrowed ideas: OpenClaw (phases, weights, gates, loss fraction, explain), mem0 (nearest entry →
  update instead of append), Graphiti (supersession as a flag), Generative Agents (evidence
  citations), MemoryBank (decay by strength).

## Author

Anton Vaskov — Telegram [@passone](https://t.me/passone), GitHub [itpartypattaya](https://github.com/itpartypattaya).

## License

[MIT](LICENSE)
