# The run journal: format and compatibility

Every run is recorded in a SQLite file (by default `.ganymede/journal.db`): one row per run and one per step,
including each model call, tool call and human decision. That record is what lets a run wait for approval,
survive a crash and resume without redoing finished work. Because a run can sit suspended for days, the
journal must keep working across upgrades. This page says what is promised.

## Format numbers

- The journal's format is a whole number stored in the file itself (SQLite's `PRAGMA user_version`). The
  current format is **1**. `gmd doctor` shows it, e.g. `journal .ganymede/journal.db (format 1): 3 run(s)`.
- Journals written before format numbers existed read as format 0.

## What happens when a journal is opened

| The file's format is | What `gmd` (or the Python API) does |
|---|---|
| the current one | Opens it. |
| older | Copies the file to `journal.db.format<N>.bak`, then upgrades it in place to the current format. The upgrade runs as one transaction under a write lock, so it either completes or leaves the file as it was, and two processes opening the same file cannot both upgrade it. |
| newer | Refuses, without changing the file, and says which version to upgrade to. Every command that opens it stops with that message; `gmd doctor` reports it as a failure. |

The backup is the way back: to undo an upgrade, stop `gmd`, delete `journal.db` and rename the `.bak` file.
Older formats are upgraded however far behind they are (format 0 to 1, later 1 to 2 to 3, and so on). Every
migration is kept for that reason.

## What a run records

Each run row stores:

- the **source** it started with, which is replayed on resume even if the `.gmd` file has changed since,
- the **ganymede-flow version** that started it (`engine_version`; empty for runs from before format 1),
- the **language version** of its source (`language`; empty means 1).

`gmd show RUN_ID` prints both versions. `resume` refuses a run whose language version this `gmd` cannot run,
naming the version that started it, rather than replaying it under different rules.

## Rules for changing the format

For whoever changes `ganymede_flow/journal.py`:

1. **Any change to the tables, or to how steps are identified or values encoded, gets a new format number.**
   Bump `JOURNAL_FORMAT` and add `MIGRATIONS[n]`, which takes a format `n-1` file to format `n`. The module
   refuses to load if a number has no migration.
2. **Migrations only move forward and never drop data.** A column that is no longer used stays, or moves to a
   new table. If old runs cannot be replayed correctly under the new rules (for example, step ids are assigned
   differently), the migration marks unfinished runs as not resumable, with a message saying why, rather than
   letting them replay wrongly.
3. **Test the upgrade from a real old file.** `tests/test_journal_format.py` builds a format 0 journal from its
   original schema; add the previous format the same way when you add a new one.
4. **Mention format changes in the release notes**, since an upgraded file cannot be opened by an older `gmd`.
