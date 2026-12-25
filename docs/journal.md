# The run journal: format and compatibility

Every run is recorded in a SQLite file (by default `.ganymede/journal.db`), or in [another backend](#where-the-journal-is-kept): one row per run and one per step,
including each model call, tool call and human decision. That record is what lets a run wait for approval,
survive a crash and resume without redoing finished work. Because a run can sit suspended for days, the
journal must keep working across upgrades. This page says what is promised.

## Format numbers

- The journal's format is a whole number stored in the file itself (SQLite's `PRAGMA user_version`; in a TinyDB file, its `_meta`
  table; in PostgreSQL, the table `gmd_meta`). The current format is **5**. `gmd doctor` shows it, e.g.
  `journal .ganymede/journal.db (format 5): 3 run(s)`.

| Format | First written by | What changed |
|---|---|---|
| 1 | 0.8.0 | The first. |
| 2 | 0.15.0 | Thread memory (`memory N per thread`): a `thread_memory` table, and each run's `thread` and `thread_upto`. A format 1 file is upgraded on first open; its runs have no thread and resume as before. |
| 3 | 0.15.0 | Waiting for events and time: an `events` table, and each run's `wake_at`. An older file is upgraded on first open; nothing in its runs changes. |
| 4 | 0.15.0 | Thread state (`state NAME: T per thread`): a `thread_state` table. An older file is upgraded on first open; nothing in its runs changes. |
| 5 | 1.5.0 | [Who is working on a run](#who-is-working-on-a-run): each run's `owner` and `lease_until`. An older file (TinyDB too) is upgraded on first open; a run an older `gmd` left queued or running has no owner, so it is treated as left behind by a crash, as before. |
- An SQLite file with no format number (format 0) is not a ganymede-flow journal and is never opened as one.

## What happens when a journal is opened

| The file's format is | What `gmd` (or the Python API) does |
|---|---|
| the current one | Opens it. |
| older | Copies the file to `journal.db.format<N>.bak`, then upgrades it in place to the current format. The upgrade runs as one transaction under a write lock, so it either completes or leaves the file as it was, and two processes opening the same file cannot both upgrade it. |
| newer | Refuses, without changing the file, and says which version to upgrade to. Every command that opens it stops with that message; `gmd doctor` reports it as a failure. |
| none (an SQLite file that is not a journal) | Refuses, without changing the file, and says to move it aside. |

The backup is the way back: to undo an upgrade, stop `gmd`, delete `journal.db` and rename the `.bak` file.
Older formats are upgraded however far behind they are (1 to 2 to 3, and so on).
Every migration is kept for that reason.

## What a run records

Each run row stores:

- the **source** it started with, which is replayed on resume even if the `.gmd` file has changed since. For a
  file that imports others or reads a prompt file, this is a JSON bundle of every file (`{"ganymede_bundle": 1,
  "main": ..., "files": {...}, "prompts": {...}}`, `prompts` only when there are prompt files), so imported
  files and prompt files are pinned too,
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
edited), so an edit can be checked before the run continues. In a run of `gmd eval`, whose `trigger` is `eval`, an
answer that came from the case's `"$answers"` has the source `eval script`. Such a run cannot be resumed.

**Waits.** A `human.ask` step (kind `human`) has input `{"question", "type"}` and output `{"value", "source"}`:
the answer and who gave it. An `event.wait` step (kind `event`) has input `{"event", "seconds"}`; a `time.sleep`
step (kind `time`) has input `{"seconds"}`. While either is `pending`, its output is `{"until"}`, the Unix time
its wait ends, fixed when the run first reached it. Once over, an `event.wait` step's output is `{"received":
true, "value"}` or `{"timed_out": true, "until"}`; a `time.sleep` step keeps `{"until"}`. A suspended run's
`wake_at` is the earliest `until` of the steps it waits at, so `gmd serve` can find runs to wake without reading
their contents (without the key, too).

**Events** sent to a run are rows of `events`: an id, the run, the event's name, its value, when it arrived,
and the `event.wait` step that took it (null until one does). A wait takes the oldest event of its name not
taken yet, and records itself in that row in the same transaction as its outcome, so replaying the step takes
the same event again and never a second one. With a key, the value is encrypted and bound to its run, event
id and name, a plain value is refused, and `encrypt` and `rekey` cover the table.

**Cancelled runs** have the status `cancelled`. It is final: nothing that was running the run when it was
cancelled can change it afterwards.

Neither `caught` nor `reason` is a format change: no table changed. A `caught` step only appears in a run whose
source uses `try`, which a `gmd` older than 0.9.0 cannot parse, so it never resumes such a run; an older `gmd`
ignores `reason`.

**Agents and flows an agent calls as tools.** The agent's tool call is a sub-row of its step, as any tool call
is (`sub` 1, 2, ...). The steps of the agent or flow it called get ids under that call: the `sub`-th tool call of
the agent at step `3` gives steps `3.<sub>.0`, `3.<sub>.1`, and so on, nested further as needed. They replay by
this structure, as `par` branches do. This is not a format change either: such steps only appear in a run whose
source lists an agent or flow in `tools [...]`, which a `gmd` older than 0.15.0 rejects (E001), so it never
resumes such a run.

## Thread memory

A run started in a thread (`--thread ID`) records the thread id in `thread`, and in `thread_upto` how far the
thread's memory went when it started. Each finished call of a `memory N per thread` agent adds a row to
`thread_memory`: the thread, the agent, a sequence number within the thread, the run and step it came from, and
the question and answer. A run is shown only rows up to its `thread_upto`, plus its own calls (rebuilt from its
steps when it resumes), so what it remembers does not depend on when it is resumed. A row is added once per
step: replaying a step adds nothing, unless the earlier session stopped before adding it.

Rows stay until `gmd threads clear` deletes them, or until the thread has been idle for longer than `[run]
thread_ttl` (see [language.md](language.md#agent)); either also rebuilds the file (`VACUUM`), so the deleted text
does not linger in it. With a key, the question and answer are encrypted and bound to their thread, run and
step, a plain row is refused rather than shown to a model, and `encrypt` and `rekey` cover the table.

## Thread state

`thread_state` holds the latest value of each `state` of each thread (see
[language.md](language.md#state)): the thread, the state's name, the value as JSON, the run and step that wrote
it (empty when it was set from outside, with `source` saying how) and when. Each write replaces the row. Reads
and writes are also steps of the run (kind `state`), so a replay gets the value read before and does not write
again. Rows are cleared, and expire, with the thread's memory. With a key, the value is encrypted and bound to
its thread and state name.

## Encryption

The journal holds everything a run handled. To keep that unreadable to anyone who gets the file, set a key:

```powershell
pip install "ganymede-flow[encrypt]"
gmd journal keygen                    # prints a new random key
$env:GANYMEDE_JOURNAL_KEY = "..."     # export GANYMEDE_JOURNAL_KEY=... in a POSIX shell
```

With the key set, `gmd`, `gmd serve` and the Python API encrypt every run from then on. To read the key from
another variable, name it in `ganymede.toml`: `[run] journal_key_env = "MY_JOURNAL_KEY"`.

- **What is encrypted:** a run's arguments, source, result and error, each step's input, output, error,
  conversation checkpoint and tool result, each question and answer a thread remembers, each state value it
  holds, and each event's value, with AES-256-GCM. Each value is bound to its run, step and column, so
  it cannot be copied to another place in the journal without failing to decrypt.
- **What is not:** run ids, thread ids, flow and agent names, event and state names, statuses, times (`wake_at`
  included), file paths, step names and kinds, token counts and costs. Choose thread ids that reveal nothing by themselves (an opaque user id rather
  than an email address). `gmd runs` works without the key, but `gmd show`, `gmd resume` and anything that reads a run's
  contents need it. The hashes kept to check a replay (`input_hash`, `source_hash`) are keyed too
  (`hmac-sha256:`), so short values cannot be guessed by hashing candidates.
- **Runs written before the key was set stay readable**, but with the key set they are resumed (or approved)
  only once encrypted: `gmd journal encrypt` encrypts them in place, in one transaction; running it again does
  nothing new.
- **A changed journal is not replayed.** With the key set, a run is resumed only when everything in it is
  encrypted and every replay hash keyed. Someone who can write the file but has no key can put plain values in
  it, but not sealed ones, so `gmd resume`, `gmd serve` and the Python API refuse such a run rather than replay
  a value nobody can vouch for. Reading it (`gmd show`) still works.
- **Keep the key apart from the journal, and keep a copy.** If it is lost, encrypted runs cannot be read or
  resumed by anyone. A wrong key is refused with an error, never used to write.
- **To change the key** (it leaked, or on a schedule), stop `gmd serve` and anything else using the journal,
  make a new key, and run `gmd journal rekey` with the current key in `GANYMEDE_JOURNAL_KEY_OLD` and the new
  one in `GANYMEDE_JOURNAL_KEY` (with `[run] journal_key_env`, that variable's name plus `_OLD`). Every value is
  re-encrypted, and the replay hashes rebuilt, in one transaction: if a value opens with neither key, nothing
  changes. Plain runs are encrypted on the way. Afterwards the old key opens nothing; unset it.
- **`encrypt` and `rekey` rebuild the file** when they finish (SQLite's `VACUUM`), so the old plain or
  old-key text does not stay behind in the file's free space. Copies made before, such as backups or the
  `.bak` files of a format upgrade, still hold it.
- The key must be at least 32 characters; `gmd journal keygen` makes one with 256 random bits.

Encryption is not a format change: no table changed, and a journal without encrypted runs is exactly as before.
An encrypted value is text starting with `gmd-enc1:`. A `gmd` older than 0.12.0 can still open the file and
read plain runs, but cannot read encrypted ones.

## Where the journal is kept

The journal is an interface (`JournalStore`, `ganymede_flow/journal_store.py`); what is behind it is chosen by its
location:

| Location | Backend | When |
|---|---|---|
| `.ganymede/journal.db` (a path), `":memory:"` | SQLite (stdlib, nothing to install) | The default, and what everything above describes. |
| `postgresql://user@host/db` | PostgreSQL ([below](#a-journal-in-postgresql)): `pip install "ganymede-flow[postgres]"` | Several machines sharing one journal. |
| `tinydb:.ganymede/journal.json` | A JSON file through [TinyDB](https://github.com/msiemens/tinydb) (MIT licence, no dependencies): `pip install "ganymede-flow[tinydb]"` | A small journal that you want to read or back up as plain JSON, for one process at a time. |
| (no location: `MemoryJournal` in Python) | Plain Python objects | Tests of your own code that use a journal, with no file and no dependency. |

The journal can be named in three places; the first one set wins:

1. `--journal LOCATION` on any command, or `journal=` in the Python API;
2. the `GANYMEDE_JOURNAL` environment variable;
3. `[run] journal = "..."` in `ganymede.toml` (a path, or the file of `tinydb:FILE`, is relative to that file; a URL is used as it is).

All backends hold the same tables and columns, behave the same (one set of checks runs on each), and support
[encryption](#encryption) the same way. TinyDB differs in what it cannot do:

- **One process at a time.** Its lock is inside the process, so `gmd serve` and a `gmd resume` on the same
  `tinydb:` file can overwrite each other's changes. Use SQLite for that.
- **Small journals.** Every change rewrites the whole file, so it slows as the history grows.
- **Safe against a crash:** a change is written to a temporary file next to the journal and renamed over it, so
  a crash leaves the last complete file, never a half-written one. A failed change leaves nothing behind.
- **Upgrades in place.** A TinyDB journal started at format 4; a format 4 file is upgraded to 5 when it is first
  opened (its runs get no owner). A newer format is refused untouched, as for SQLite. No `.bak` copy is made (the
  file is plain JSON: copy it first).
- `gmd journal encrypt` and `rekey` rewrite the file whole, so no old plain text stays in it.
- `gmd doctor` reads a `tinydb:` journal (format, runs) without needing TinyDB installed or changing the file.
- Moving runs between backends is not supported: start the new journal empty, and keep the old one until its
  suspended runs have finished.

## A journal in PostgreSQL

SQLite suits one machine. To run `gmd serve` on several machines, or to keep runs in a database you already
back up, put the journal in PostgreSQL (12 or newer). It is the same `Journal` class on the SQL backend: nothing
is installed unless you use it.

```powershell
pip install "ganymede-flow[postgres]"            # adds psycopg 3
$env:GANYMEDE_JOURNAL = "postgresql://gmd@db.internal:5432/gmd"
gmd doctor                                       # checks that it can be reached
```

- **Keep the password out of the URL.** psycopg reads `PGPASSWORD` and `~/.pgpass` (`%APPDATA%\postgresql\pgpass.conf`
  on Windows), so neither `ganymede.toml` nor your shell history needs it. If a URL holds a password anyway,
  `gmd` shows it as `***` in every message, `gmd doctor` included.
- **Tables are created on first use**, in the connection's current schema, with the same names and columns as
  in SQLite (`runs`, `journal`, `triggers`, `thread_memory`, `thread_state`, `events`), plus `gmd_meta`, which
  holds the format number. To keep them in a schema of their own, add `?options=-csearch_path%3Dgmd` to the URL.
  The database user needs to create tables there the first time, and to read and write them after.
- **Many processes can share it.** Every write takes the same transaction-level advisory lock, so writes from
  all of them happen one at a time, as on one SQLite file. Reads take no lock. Each run is worked on by one
  process at a time: see [who is working on a run](#who-is-working-on-a-run).
- **Everything else is the same:** runs suspend and resume, threads remember, and [encryption](#encryption)
  works as it does in a file. `gmd journal encrypt` and `rekey` do not rebuild the tables (there is no
  `VACUUM`): PostgreSQL reuses the space of deleted rows over time, so old plain text can stay in its free space
  and its write-ahead log until then.
- **Upgrades are not copied first.** A newer format upgrades the tables in place, in one transaction, but no
  `.bak` copy is made: take a `pg_dump` before upgrading `gmd`.
- Moving runs between SQLite and PostgreSQL is not supported: start the new journal empty, and keep the old one
  until its suspended runs have finished.

## Who is working on a run

Several processes can use one journal at once: `gmd serve` on several machines sharing PostgreSQL, or `gmd serve`
and a `gmd resume` on one SQLite file. A run that is queued or running belongs to the process working on it:

- **Each run has an owner and a lease.** The process that starts or resumes a run records itself as the run's
  `owner` (host name, process id and a random part) with a `lease_until` 30 seconds ahead, and moves that time
  forward every 10 seconds for as long as it works on the run, including while a run is queued on a busy server
  or waits at the console for an answer. A suspended, finished, failed or cancelled run has no owner.
- **A run is taken in one step.** Resuming a run (an approval, an answer, an event, a timer, `gmd resume`, the
  Python API) first claims it: it moves to queued or running only if no live process owns it, in one statement
  that no other process can interleave with. So an approval that reaches two servers at once, or a timed wait
  that two servers notice, continues the run once. The other gets `409 run_busy` from the HTTP API,
  `GanymedeUsageError` from the Python API, or a message from `gmd resume` saying who has the run and when its
  lease ends.
- **A run whose owner stopped is found when its lease runs out.** `gmd serve` looks for such runs when it starts
  and every 30 seconds after: each is marked `interrupted` and, with `[serve] resume_interrupted = true`,
  resumed by whichever server claims it first. Runs another process is still working on are left alone, and a
  server shutting down marks only its own runs. So after a crash, a run is picked up up to about 30 seconds
  later, not at once.
- **A process that lost its run stops.** Before every step, a run checks that it is still its own. If a process
  could not renew its leases for 30 seconds (it was paused, or lost the database) and another took the run
  over, it stops at its next step and records nothing more about the run; its own status update is refused.
  The step it was in the middle of may still be written, which the new owner then replays (or, for a tool call
  that was cut off, refuses unless the tool is `idempotent`).
- **TinyDB** is for one process at a time, so none of this applies across processes there.

## Rules for changing the format

For whoever changes `ganymede_flow/journal.py` (the SQL backend: SQLite and PostgreSQL). The other backends keep the same rows in `ganymede_flow/journal_docs.py`; change both, and `tests/journal/test_journal_contract.py` checks that they still agree:

1. **Any change to the tables, or to how steps are identified or values encoded, gets a new format number.**
   Bump `JOURNAL_FORMAT` and add `MIGRATIONS[n]`, which takes a format `n-1` file to format `n`. The module
   refuses to load if a number has no migration.
2. **Migrations only move forward and never drop data.** A column that is no longer used stays, or moves to a
   new table. If old runs cannot be replayed correctly under the new rules (for example, step ids are assigned
   differently), the migration marks unfinished runs as not resumable, with a message saying why, rather than
   letting them replay wrongly.
3. **Test the upgrade from a real old file.** When you add format `n`, add a test to
   `tests/journal/test_journal_format.py` that builds a format `n-1` journal from that format's schema, with runs in it,
   and checks they survive the upgrade (format 1 to 2 is tested this way). The upgrade machinery itself is
   also tested with a stand-in for the format after the current one.
4. **Mention format changes in the release notes**, since an upgraded file cannot be opened by an older `gmd`.
