# The run journal: format and compatibility

Every run is recorded in a SQLite file (by default `.ganymede/journal.db`): one row per run and one per step,
including each model call, tool call and human decision. That record is what lets a run wait for approval,
survive a crash and resume without redoing finished work. Because a run can sit suspended for days, the
journal must keep working across upgrades. This page says what is promised.

## Format numbers

- The journal's format is a whole number stored in the file itself (SQLite's `PRAGMA user_version`). The
  current format is **1**, the first. `gmd doctor` shows it, e.g.
  `journal .ganymede/journal.db (format 1): 3 run(s)`.
- An SQLite file with no format number (format 0) is not a ganymede-flow journal and is never opened as one.

## What happens when a journal is opened

| The file's format is | What `gmd` (or the Python API) does |
|---|---|
| the current one | Opens it. |
| older | Copies the file to `journal.db.format<N>.bak`, then upgrades it in place to the current format. The upgrade runs as one transaction under a write lock, so it either completes or leaves the file as it was, and two processes opening the same file cannot both upgrade it. |
| newer | Refuses, without changing the file, and says which version to upgrade to. Every command that opens it stops with that message; `gmd doctor` reports it as a failure. |
| none (an SQLite file that is not a journal) | Refuses, without changing the file, and says to move it aside. |

The backup is the way back: to undo an upgrade, stop `gmd`, delete `journal.db` and rename the `.bak` file.
Older formats are upgraded however far behind they are (1 to 2 to 3, and so on, once later formats exist).
Every migration is kept for that reason.

## What a run records

Each run row stores:

- the **source** it started with, which is replayed on resume even if the `.gmd` file has changed since. For a
  file that imports others, this is a JSON bundle of every file (`{"ganymede_bundle": 1, "main": ...,
  "files": {...}}`), so imported files are pinned too,
- the **ganymede-flow version** that started it (`engine_version`),
- the **language version** of its source (`language`).

`gmd show RUN_ID` prints both versions. `resume` refuses a run whose language version this `gmd` cannot run,
naming the version that started it, rather than replaying it under different rules.

## Step outcomes

A step's `status` is `started`, `ok`, `error` (it may be retried on resume), `pending` (waiting for a person),
`breach` (a budget stopped it; replay raises the same breach) or `caught`: the step failed
inside a `try`, and the failure the flow saw (`{"kind", "message"}`, in `error`) is raised again on replay, so a
resumed run takes the same path. A human decision's output is `{"approved", "source"}`, plus `"reason"` when a
rejection gave one, and `"edited": true` with the new `"value"` when a `human.review` was approved with an edit.
A `human.review` step's input is `{"value", "type"}`: the type an edit must fit (null when the value cannot be
edited), so an edit can be checked before the run continues.

Neither `caught` nor `reason` is a format change: no table changed. A `caught` step only appears in a run whose
source uses `try`, which a `gmd` older than 0.9.0 cannot parse, so it never resumes such a run; an older `gmd`
ignores `reason`.

## Rules for changing the format

For whoever changes `ganymede_flow/journal.py`:

1. **Any change to the tables, or to how steps are identified or values encoded, gets a new format number.**
   Bump `JOURNAL_FORMAT` and add `MIGRATIONS[n]`, which takes a format `n-1` file to format `n`. The module
   refuses to load if a number has no migration.
2. **Migrations only move forward and never drop data.** A column that is no longer used stays, or moves to a
   new table. If old runs cannot be replayed correctly under the new rules (for example, step ids are assigned
   differently), the migration marks unfinished runs as not resumable, with a message saying why, rather than
   letting them replay wrongly.
3. **Test the upgrade from a real old file.** When you add format `n`, add a test to
   `tests/test_journal_format.py` that builds a format `n-1` journal from that format's schema, with runs in it,
   and checks they survive the upgrade. (Until then, the upgrade machinery is tested with a stand-in format 2.)
4. **Mention format changes in the release notes**, since an upgraded file cannot be opened by an older `gmd`.
