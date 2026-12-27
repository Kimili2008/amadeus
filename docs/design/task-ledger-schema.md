# Task ledger: SQLite schema for the v0.5 Dispatcher

Status: **Draft v0.1, design only.** No Dispatcher code exists yet. Date: 2026-12-01.
Sources: `docs/amadeus-plan-v3.md` §5.6, §6.4, §6.6, §6.8, §6.9, §6.11, §8.4, §10.1, Appendix A.
Roadmap slot: plan §10.1 asks for "the task-ledger table structure (design only)" in v0.1; the Dispatcher MVP that uses it ships in v0.5.

> **Smoke test.** The DDL in §3 was executed with Python's `sqlite3` module against **SQLite 3.46.1** (`sqlite3.sqlite_version`) on the Linux sandbox. A throwaway script (not committed) drove one task through queued → running → awaiting_approval → running → failed(crash) → queued → running → failed(timeout), and checked that 28 illegal operations are rejected: illegal transitions, a second retry, a retry after `permission_denied`, a second active local task, out-of-order event `seq`, UPDATE/DELETE on append-only tables, a second approval decision, changes to immutable columns, and a missing transition reason. The queries in §6 and §9 were run against that database. The schema has **not** been run on the Mac.

## 1. Scope and principles

- The ledger is the **single source of truth for task state**. Files under `tasks/<task_id>/` are the source of truth for **results** (plan §6.4). The ledger points to them and does not copy them.
- **Hard rules live in the database where possible** (state machine, retry cap, append-only audit, concurrency 1). Dispatcher code enforces them too. The triggers are a backstop against bugs, not the only gate.
- One writer process (the Dispatcher). Readers (the weekly report, a debug CLI) open the file read-only. Amadeus never opens the database directly; it calls `task_status` / `task_list` over MCP.
- No model output is ever used as SQL. Every value is bound as a parameter.
- Non-goals: billing accuracy (cost is a client-side estimate, plan §6.4), remote workers (v1.0), execute mode (deferred, §10.1).

## 2. Connection settings (PRAGMAs)

| PRAGMA | Value | Scope | Why |
|---|---|---|---|
| `journal_mode` | `WAL` | persistent in the file | readers (report, status) never block the writer |
| `foreign_keys` | `ON` | **per connection** | SQLite defaults to OFF; must be set on every open |
| `busy_timeout` | `5000` | per connection | the report reader may briefly hold a lock |
| `synchronous` | `NORMAL` | per connection | safe with WAL; a power cut may lose the last commit, never corrupt |

Dispatcher opens each connection with all four, then checks `PRAGMA user_version` (§10) and `PRAGMA foreign_keys` returns 1; otherwise it refuses to start. Every multi-statement change (for example "pick next task and mark it running") runs in `BEGIN IMMEDIATE ... COMMIT`.

## 3. DDL

Conventions: timestamps are UTC ISO-8601 text with milliseconds (`2026-12-01T09:30:00.123Z`), so they sort lexically. `task_id` is a **ULID** (26 chars, time-ordered; a UUIDv7 would also work, but then change the `length()` check to 36). JSON columns are `TEXT` checked with `json_valid()` (built into SQLite since 3.38).

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;

BEGIN;

CREATE TABLE tasks (
  task_id             TEXT PRIMARY KEY
                      CHECK (length(task_id) = 26),          -- ULID, Crockford base32
  created_at          TEXT NOT NULL
                      DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  requester           TEXT NOT NULL,                          -- 'amadeus' | 'user' | 'stop_button' ...
  summary             TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 2000),
  worker              TEXT NOT NULL CHECK (worker IN ('claude','codex')),
  runner              TEXT NOT NULL DEFAULT 'local' CHECK (runner IN ('local','remote')),
  cwd                 TEXT NOT NULL,                          -- tasks/<task_id>/ (absolute)
  folder              TEXT,                                   -- allowlisted folder passed via --add-dir
  mode                TEXT NOT NULL DEFAULT 'plan_only'
                      CHECK (mode IN ('plan_only','execute')),
  state               TEXT NOT NULL DEFAULT 'queued'
                      CHECK (state IN ('queued','running','awaiting_approval',
                                       'succeeded','failed','cancelled')),
  state_reason        TEXT,                                   -- copied into state_transitions
  state_actor         TEXT,                                   -- 'dispatcher' | 'watchdog' | 'user' | 'stop_button'
  priority            INTEGER NOT NULL DEFAULT 0,             -- "cut in line" raises this; never preempts
  pid                 INTEGER,
  pgid                INTEGER,
  session_id          TEXT,
  started_at          TEXT,
  ended_at            TEXT,
  attempt_count       INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 2),
  last_event_at       TEXT,
  event_count         INTEGER NOT NULL DEFAULT 0 CHECK (event_count >= 0),
  result_path         TEXT,
  error               TEXT,
  failure_kind        TEXT CHECK (failure_kind IN
                        ('crash','timeout','stall','event_cap','memory',
                         'denied','permission_denied','parse_error','other')),
  exit_code           INTEGER,
  exit_signal         INTEGER,
  cancel_requested_at TEXT,
  cancel_requested_by TEXT,
  cancel_stage        TEXT CHECK (cancel_stage IN ('sigint','sigterm','sigkill','reaped')),
  estimated_cost_usd  REAL CHECK (estimated_cost_usd IS NULL OR estimated_cost_usd >= 0),
  max_events          INTEGER NOT NULL CHECK (max_events > 0),
  timeout_s           INTEGER NOT NULL CHECK (timeout_s > 0),
  parent_task_id      TEXT REFERENCES tasks(task_id) ON DELETE RESTRICT
);

CREATE TABLE task_events (
  id        INTEGER PRIMARY KEY,
  task_id   TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE RESTRICT,
  attempt   INTEGER NOT NULL CHECK (attempt >= 1),
  seq       INTEGER NOT NULL CHECK (seq >= 1),
  ts        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  type      TEXT NOT NULL,                     -- normalized: 'system','assistant','tool_use',
                                               -- 'tool_result','result','approval_request','raw',...
  payload   TEXT CHECK (payload IS NULL OR json_valid(payload)),
  raw_line  TEXT NOT NULL,                     -- exact stdout line, kept even if parsing failed
  UNIQUE (task_id, seq)
);

CREATE TABLE approvals (
  id            INTEGER PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE RESTRICT,
  requested_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  tool          TEXT NOT NULL,                 -- tool the worker wants, or 'unknown' (stall)
  args          TEXT CHECK (args IS NULL OR json_valid(args)),
  decision      TEXT CHECK (decision IN ('approved','denied','expired')),
  decided_at    TEXT,
  decided_by    TEXT,                          -- 'user' | 'policy' | 'timeout'
  CHECK ((decision IS NULL) = (decided_at IS NULL)),
  CHECK ((decision IS NULL) = (decided_by IS NULL))
);

CREATE TABLE state_transitions (
  id          INTEGER PRIMARY KEY,
  task_id     TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE RESTRICT,
  ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  from_state  TEXT,                            -- NULL for the initial insert
  to_state    TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  failure_kind TEXT,                           -- copied when to_state = 'failed'
  reason      TEXT,
  actor       TEXT
);

-- Indexes
CREATE INDEX idx_tasks_state       ON tasks(state);
CREATE INDEX idx_tasks_created     ON tasks(created_at);
CREATE INDEX idx_tasks_worker_week ON tasks(worker, created_at);
CREATE INDEX idx_tasks_parent      ON tasks(parent_task_id) WHERE parent_task_id IS NOT NULL;
CREATE INDEX idx_events_task_ts    ON task_events(task_id, ts);
CREATE INDEX idx_approvals_task    ON approvals(task_id);
CREATE INDEX idx_approvals_pending ON approvals(task_id) WHERE decision IS NULL;
CREATE INDEX idx_transitions_task  ON state_transitions(task_id, id);
CREATE INDEX idx_transitions_ts    ON state_transitions(ts);

-- Concurrency 1 backstop: at most one local task may hold the worker slot.
CREATE UNIQUE INDEX uq_one_active_local ON tasks(runner)
  WHERE runner = 'local' AND state IN ('running','awaiting_approval');

-- (a) State machine ---------------------------------------------------------
CREATE TRIGGER trg_tasks_insert_queued
BEFORE INSERT ON tasks
WHEN NEW.state <> 'queued' OR NEW.attempt_count <> 0 OR NEW.event_count <> 0
BEGIN
  SELECT RAISE(ABORT, 'ledger: new tasks must be queued with zero counters');
END;

CREATE TRIGGER trg_tasks_state_valid
BEFORE UPDATE OF state ON tasks
WHEN NEW.state IS NOT OLD.state
BEGIN
  SELECT RAISE(ABORT, 'ledger: every transition needs state_reason and state_actor')
  WHERE NEW.state_reason IS NULL OR NEW.state_actor IS NULL;
  SELECT RAISE(ABORT, 'ledger: illegal state transition')
  WHERE (OLD.state, NEW.state) NOT IN (
    VALUES ('queued','running'),
           ('queued','cancelled'),
           ('running','awaiting_approval'),
           ('running','succeeded'),
           ('running','failed'),
           ('running','cancelled'),
           ('awaiting_approval','running'),
           ('awaiting_approval','cancelled'),
           ('failed','queued'));
  -- retry: at most one, only for crash/timeout
  SELECT RAISE(ABORT, 'ledger: retry not allowed (cap reached or non-retryable failure)')
  WHERE OLD.state = 'failed' AND NEW.state = 'queued'
    AND (OLD.attempt_count > 1 OR OLD.failure_kind IS NULL
         OR OLD.failure_kind NOT IN ('crash','timeout'));
  -- each start of a run is exactly one new attempt
  SELECT RAISE(ABORT, 'ledger: queued->running must increment attempt_count by 1')
  WHERE OLD.state = 'queued' AND NEW.state = 'running'
    AND NEW.attempt_count <> OLD.attempt_count + 1;
  SELECT RAISE(ABORT, 'ledger: running requires pid, pgid, started_at')
  WHERE NEW.state = 'running' AND OLD.state = 'queued'
    AND (NEW.pid IS NULL OR NEW.pgid IS NULL OR NEW.started_at IS NULL);
  SELECT RAISE(ABORT, 'ledger: terminal state requires ended_at')
  WHERE NEW.state IN ('succeeded','failed','cancelled') AND NEW.ended_at IS NULL;
  SELECT RAISE(ABORT, 'ledger: failed requires failure_kind')
  WHERE NEW.state = 'failed' AND NEW.failure_kind IS NULL;
  SELECT RAISE(ABORT, 'ledger: pending approvals must be decided first')
  WHERE OLD.state = 'awaiting_approval'
    AND EXISTS (SELECT 1 FROM approvals a
                 WHERE a.task_id = OLD.task_id AND a.decision IS NULL);
  SELECT RAISE(ABORT, 'ledger: re-queue must clear pid, pgid, ended_at, failure_kind')
  WHERE OLD.state = 'failed' AND NEW.state = 'queued'
    AND (NEW.pid IS NOT NULL OR NEW.pgid IS NOT NULL
         OR NEW.ended_at IS NOT NULL OR NEW.failure_kind IS NOT NULL);
END;

CREATE TRIGGER trg_tasks_attempt_frozen
BEFORE UPDATE OF attempt_count ON tasks
WHEN NEW.attempt_count <> OLD.attempt_count
     AND NOT (OLD.state = 'queued' AND NEW.state = 'running')
BEGIN
  SELECT RAISE(ABORT, 'ledger: attempt_count changes only on queued->running');
END;

CREATE TRIGGER trg_tasks_identity_frozen
BEFORE UPDATE OF task_id, created_at, requester, summary, worker, runner, cwd, folder,
                 mode, max_events, timeout_s, parent_task_id ON tasks
BEGIN
  SELECT RAISE(ABORT, 'ledger: identity and budget columns are immutable')
  WHERE NEW.task_id IS NOT OLD.task_id OR NEW.created_at IS NOT OLD.created_at
     OR NEW.requester IS NOT OLD.requester OR NEW.summary IS NOT OLD.summary
     OR NEW.worker IS NOT OLD.worker OR NEW.runner IS NOT OLD.runner
     OR NEW.cwd IS NOT OLD.cwd OR NEW.folder IS NOT OLD.folder
     OR NEW.mode IS NOT OLD.mode OR NEW.max_events IS NOT OLD.max_events
     OR NEW.timeout_s IS NOT OLD.timeout_s OR NEW.parent_task_id IS NOT OLD.parent_task_id;
END;

CREATE TRIGGER trg_tasks_log_insert
AFTER INSERT ON tasks
BEGIN
  INSERT INTO state_transitions(task_id, from_state, to_state, attempt, reason, actor)
  VALUES (NEW.task_id, NULL, NEW.state, NEW.attempt_count, NEW.state_reason, NEW.state_actor);
  UPDATE tasks SET state_reason = NULL, state_actor = NULL WHERE task_id = NEW.task_id;
END;

CREATE TRIGGER trg_tasks_log_transition
AFTER UPDATE OF state ON tasks
WHEN NEW.state IS NOT OLD.state
BEGIN
  INSERT INTO state_transitions(task_id, from_state, to_state, attempt, failure_kind, reason, actor)
  VALUES (NEW.task_id, OLD.state, NEW.state, NEW.attempt_count,
          CASE WHEN NEW.state = 'failed' THEN NEW.failure_kind END,
          NEW.state_reason, NEW.state_actor);
  -- consume the reason so the next transition cannot silently reuse it
  UPDATE tasks SET state_reason = NULL, state_actor = NULL WHERE task_id = NEW.task_id;
END;

CREATE TRIGGER trg_tasks_no_delete
BEFORE DELETE ON tasks
BEGIN
  SELECT RAISE(ABORT, 'ledger: tasks are never deleted');
END;

-- (b) Append-only tables ----------------------------------------------------
CREATE TRIGGER trg_events_no_update BEFORE UPDATE ON task_events
BEGIN SELECT RAISE(ABORT, 'ledger: task_events is append-only'); END;
CREATE TRIGGER trg_events_no_delete BEFORE DELETE ON task_events
BEGIN SELECT RAISE(ABORT, 'ledger: task_events is append-only'); END;

CREATE TRIGGER trg_transitions_no_update BEFORE UPDATE ON state_transitions
BEGIN SELECT RAISE(ABORT, 'ledger: state_transitions is append-only'); END;
CREATE TRIGGER trg_transitions_no_delete BEFORE DELETE ON state_transitions
BEGIN SELECT RAISE(ABORT, 'ledger: state_transitions is append-only'); END;

-- approvals: insert pending, then exactly one decision; never deleted
CREATE TRIGGER trg_approvals_insert_pending BEFORE INSERT ON approvals
WHEN NEW.decision IS NOT NULL AND NEW.decided_by <> 'policy'
BEGIN SELECT RAISE(ABORT, 'ledger: approvals start pending unless decided by policy'); END;
CREATE TRIGGER trg_approvals_decide_once BEFORE UPDATE ON approvals
WHEN OLD.decision IS NOT NULL
  OR NEW.task_id IS NOT OLD.task_id OR NEW.tool IS NOT OLD.tool
  OR NEW.args IS NOT OLD.args OR NEW.requested_at IS NOT OLD.requested_at
  OR NEW.decision IS NULL
BEGIN SELECT RAISE(ABORT, 'ledger: an approval is decided exactly once'); END;
CREATE TRIGGER trg_approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'ledger: approvals are never deleted'); END;

-- (c) Event counters --------------------------------------------------------
CREATE TRIGGER trg_events_seq BEFORE INSERT ON task_events
BEGIN
  SELECT RAISE(ABORT, 'ledger: seq must equal event_count + 1')
  WHERE NEW.seq <> (SELECT event_count + 1 FROM tasks WHERE task_id = NEW.task_id);
  SELECT RAISE(ABORT, 'ledger: events only for running/awaiting_approval tasks')
  WHERE (SELECT state FROM tasks WHERE task_id = NEW.task_id)
        NOT IN ('running','awaiting_approval');
  SELECT RAISE(ABORT, 'ledger: event attempt must match task attempt_count')
  WHERE NEW.attempt <> (SELECT attempt_count FROM tasks WHERE task_id = NEW.task_id);
END;

CREATE TRIGGER trg_events_count AFTER INSERT ON task_events
BEGIN
  UPDATE tasks
     SET event_count   = event_count + 1,
         last_event_at = NEW.ts
   WHERE task_id = NEW.task_id;
END;

CREATE TRIGGER trg_tasks_counters_guarded
BEFORE UPDATE OF event_count ON tasks
WHEN NEW.event_count IS NOT OLD.event_count
 AND NEW.event_count IS NOT (SELECT max(seq) FROM task_events WHERE task_id = NEW.task_id)
BEGIN SELECT RAISE(ABORT, 'ledger: event_count is maintained by trigger only'); END;

PRAGMA user_version = 1;
COMMIT;
```

Column notes, mapped to plan §6.4's field list:

| Plan field | Column(s) | Note |
|---|---|---|
| task_id, created_at, requester, summary, worker, cwd, mode, state | same names | `cwd` is the dedicated `tasks/<task_id>/` directory; the allowlisted source folder is `folder` (Appendix A `folder`, passed with `--add-dir`) |
| pid/pgid | `pid`, `pgid` | `pgid` is the only kill target (§6.8 "kill only by the pgid in the ledger") |
| session_id | `session_id` | used by `task_reply` for `--resume` / `codex exec resume` |
| start/end time | `started_at`, `ended_at` | `started_at` is the start of the **current** attempt; per-attempt history is in `state_transitions` |
| attempt count | `attempt_count` | 0 queued, 1 first run, 2 the single retry |
| last event time, event count | `last_event_at`, `event_count` | maintained by trigger only |
| result path | `result_path` | normally `tasks/<task_id>/result.md` |
| error | `error`, `failure_kind`, `exit_code`, `exit_signal` | `failure_kind` decides retry eligibility |
| approval records | table `approvals` | |
| estimated cost | `estimated_cost_usd` | from `total_cost_usd`; a client-side estimate (plan §6.4, §8.4) |
| (Appendix A) max_minutes, max_events | `timeout_s`, `max_events` | `timeout_s = max_minutes * 60`; both required at admission (plan §6.5) |
| (task_reply fallback) | `parent_task_id` | "new task + previous result attached" when resume fails |

`mode` allows `execute` so that no migration is needed later, but **v0.5 Dispatcher rejects `execute` at admission** (plan §6.9, §10.1). Appendix A calls the value `execute_in_sandbox`; the MCP layer maps it to `execute`.

## 4. State machine

Copied from plan §6.4:

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  running --> awaiting_approval: approval request / stall detected
  awaiting_approval --> running: The user approves
  awaiting_approval --> cancelled: denied / stop
  running --> succeeded
  running --> failed
  running --> cancelled: The user says stop
  failed --> queued: auto retry (≤1)
  failed --> [*]
  succeeded --> [*]
  cancelled --> [*]
```

**One addition: `queued → cancelled`.** The diagram has no way to cancel a task that has not started, but `task_cancel` and the Stop button must work on queued tasks. The trigger allows it. Flagged in §11 for sign-off.

What `trg_tasks_state_valid` enforces, in order:

1. Every state change carries `state_reason` and `state_actor`. After logging, the AFTER trigger resets both to NULL, so a stale reason can never be copied into the next transition.
2. The (from, to) pair is in the nine-edge list above.
3. `failed → queued` only if `attempt_count <= 1` **and** `failure_kind IN ('crash','timeout')`.
4. `queued → running` increments `attempt_count` by exactly 1 and sets `pid`, `pgid`, `started_at`.
5. Terminal states need `ended_at`. `failed` needs `failure_kind`.
6. Leaving `awaiting_approval` is only allowed when no approval for the task is still pending.
7. `failed → queued` clears `pid`, `pgid`, `ended_at`, `failure_kind`. The old values survive in `state_transitions` and `task_events`.

`succeeded` and `cancelled` have no outgoing edges, so they are terminal by construction. Identity and budget columns (`worker`, `mode`, `cwd`, `folder`, `max_events`, `timeout_s`, ...) are immutable after insert (`trg_tasks_identity_frozen`). Housekeeping columns (`estimated_cost_usd`, `error`, `result_path`, `cancel_*`) remain updatable, for example to backfill cost after the result file is parsed.

## 5. Retry and cancellation rules

**Retry** (plan §6.4, §8.4):

| `failure_kind` | Meaning | Auto retry? |
|---|---|---|
| `crash` | process exited non-zero / killed by a signal not sent by us | yes, once |
| `timeout` | `timeout_s` exceeded (watchdog) | yes, once |
| `stall` | no events for N seconds and not an approval wait | no (ask the user) |
| `event_cap` | `event_count` reached `max_events` | no (retry would hit it again) |
| `memory` | RSS over threshold (§6.7) | no |
| `denied`, `permission_denied` | the user or a permission rule said no | **never** |
| `parse_error`, `other` | stream unusable / anything else | no |

A retry consumes quota again (plan §6.4), so the Dispatcher also checks the daily task cap before re-queueing. The retry is the same `task_id` with `attempt_count = 2`; events of both attempts stay in `task_events`, told apart by `attempt`.

**Cancellation fields** (plan §6.8): `cancel_requested_at` and `cancel_requested_by` (`user`, `stop_button`, `watchdog`) are written as soon as the request arrives, **before** any signal is sent, so a Dispatcher crash mid-cancel can resume the sequence on restart. `cancel_stage` records progress: `sigint` (Claude only) → `sigterm` (process group) → `sigkill` (process group) → `reaped` (tree walk found no survivors). Only after `reaped` does the task move to `cancelled`, with `exit_code` / `exit_signal` (Claude exits 143 on SIGTERM per the official docs). For the watchdog path, a timeout ends in `failed` with `failure_kind='timeout'`, not `cancelled`, so it remains retryable. No auto-rollback after cancellation (plan §6.8 item 4).

**Startup recovery.** On start the Dispatcher looks for rows in `running` / `awaiting_approval`. For each one it checks whether `pgid` is still alive **and** still belongs to the recorded worker binary (to avoid PID reuse). If it is, the Dispatcher runs the cancellation sequence. Either way the task becomes `failed` with `failure_kind='crash'` and reason `dispatcher_restart`.

## 6. Concurrency 1: partial unique index vs. query

Plan §6.6 makes concurrency 1 a design choice enforced by the Dispatcher. Two options:

- **Query only**: `BEGIN IMMEDIATE; SELECT count(*) FROM tasks WHERE state IN ('running','awaiting_approval') AND runner='local'; -- if 0, start next; COMMIT`. This is correct with a single writer, but a bug (a second code path, a forgotten transaction) silently breaks the rule.
- **Partial unique index** (chosen, **in addition to** the query): `uq_one_active_local` indexes the constant-per-row value `runner` only for rows that are active and local. Two such rows would have the same key `'local'`, so the second `UPDATE ... SET state='running'` fails with `UNIQUE constraint failed`. It costs nothing (at most one indexed row) and also covers `awaiting_approval`, which still holds the worker process and its memory.

The scheduler keeps the query because it needs the answer anyway, to decide whether to launch. The index is the backstop. Remote workers (v1.0) use `runner='remote'` and are not limited.

Picking the next task (FIFO, with "cut in line" raising `priority` without preempting):

```sql
BEGIN IMMEDIATE;
SELECT task_id FROM tasks
 WHERE state = 'queued' AND runner = 'local'
 ORDER BY priority DESC, created_at, task_id
 LIMIT 1;
-- spawn with start_new_session=True, then in the same transaction:
UPDATE tasks
   SET state = 'running', attempt_count = attempt_count + 1,
       pid = :pid, pgid = :pgid, started_at = :now,
       state_reason = 'dequeued', state_actor = 'dispatcher'
 WHERE task_id = :task_id AND state = 'queued';
COMMIT;
```

If the spawn fails, the transaction rolls back and the task stays `queued`. The error goes to the audit log. After two consecutive spawn failures the Dispatcher moves the task `queued → cancelled` with reason `spawn_failed` and tells the user. A failed spawn never counts as an attempt, because no worker ran.

## 7. Queries for `task_status` and `task_list`

`task_status(task_id)`. Progress comes from the **latest stored event**, never from the model (plan §6.4). Because `seq` is contiguous, the latest event is `seq = event_count`:

```sql
SELECT t.task_id, t.state, t.worker, t.mode, t.summary, t.attempt_count,
       t.created_at, t.started_at, t.ended_at, t.event_count, t.max_events,
       t.last_event_at, t.error, t.failure_kind, t.result_path,
       CAST(round((julianday(COALESCE(t.ended_at, 'now')) - julianday(t.started_at)) * 86400)
            AS INTEGER)                                         AS elapsed_s,
       e.type                                                   AS last_event_type,
       substr(COALESCE(json_extract(e.payload, '$.summary'), e.raw_line), 1, 200)
                                                                AS last_event_excerpt,
       (SELECT count(*) FROM approvals a
         WHERE a.task_id = t.task_id AND a.decision IS NULL)    AS pending_approvals
FROM tasks t
LEFT JOIN task_events e
       ON e.task_id = t.task_id AND e.seq = t.event_count
WHERE t.task_id = :task_id
```

`task_list(filter)` with `filter` in `running` / `queued` / `recent` (7 days):

```sql
SELECT task_id, state, worker, summary, priority, created_at, started_at, ended_at,
       event_count, last_event_at
FROM tasks
WHERE (:filter = 'running' AND state IN ('running','awaiting_approval'))
   OR (:filter = 'queued'  AND state = 'queued')
   OR (:filter = 'recent'  AND created_at >= strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 days'))
ORDER BY CASE WHEN :filter = 'queued' THEN priority END DESC,
         CASE WHEN :filter = 'queued' THEN created_at END ASC,
         created_at DESC
LIMIT :limit
```

`task_events.payload` is the normalized form produced by the stream parser. If the parser fails (an unknown CLI version), the row is stored with `type='raw'`, `payload=NULL` and the line in `raw_line` (plan §6.11 "fall back to raw stdout"). `$.summary` is a field the parser adds. For raw rows the excerpt falls back to `raw_line`.

## 8. On-disk layout

```
<amadeus data dir>/                 # outside the repo, outside every worker's --add-dir
  ledger.sqlite3  (+ -wal, -shm)
  tasks/<task_id>/                  # = tasks.cwd, created by Dispatcher, mode 0700
    prompt.md                       # exact prompt sent, written before launch
    events.jsonl                    # raw stdout, one line per event, append-only
    result.md                       # authoritative result (codex -o / claude result field)
    plan.md                         # plan_only: written by Dispatcher from structured_output
    artifacts/                      # anything else the worker produced
```

- `events.jsonl` and `task_events.raw_line` hold the same bytes. The file is written first (fsync per line is not required), then the row. If they disagree after a crash, the file wins and the row gap is logged.
- The ledger and the `tasks/` tree must not be visible to workers (plan §6.11 "session isolation"). The worker's cwd is its own task directory only, so it cannot see sibling tasks through the cwd. Plan §6.11 notes the residual same-user risk.
- `result_path` stores a path relative to the data dir, so the tree can be moved.

## 9. Weekly report queries

Delegation stats per worker (plan §5.6, §8.4), for the window `[:since, :until)`:

```sql
SELECT worker,
       count(*)                                         AS tasks,
       sum(state = 'succeeded')                         AS succeeded,
       sum(state = 'failed')                            AS failed,
       sum(state = 'cancelled')                         AS cancelled,
       sum(attempt_count = 2)                           AS retried,
       sum(state IN ('queued','running','awaiting_approval')) AS open,
       round(sum(COALESCE(estimated_cost_usd, 0)), 2)   AS est_cost_usd
FROM tasks
WHERE created_at >= :since AND created_at < :until
GROUP BY worker
ORDER BY worker
```

Failures by kind (from the audit table, so a retried-then-succeeded task still shows its first failure):

```sql
SELECT t.worker, s.failure_kind, count(*) AS n
FROM state_transitions s JOIN tasks t USING (task_id)
WHERE s.to_state = 'failed' AND s.ts >= :since AND s.ts < :until
GROUP BY t.worker, s.failure_kind
ORDER BY n DESC
```

Approvals, for the "what I did for you" section:

```sql
SELECT t.worker, a.decision, a.decided_by, count(*) AS n
FROM approvals a JOIN tasks t USING (task_id)
WHERE a.requested_at >= :since AND a.requested_at < :until
GROUP BY t.worker, a.decision, a.decided_by;
```

## 10. Migration and versioning

- `PRAGMA user_version` holds the schema version (this document = **1**).
- On startup: read `user_version`. If it is 0 and no tables exist, run the §3 DDL. If it equals the code's `SCHEMA_VERSION`, continue. If it is lower, run the migrations `N → N+1` in order. If it is **higher** (the database comes from newer code), refuse to start rather than write to it.
- Each migration is one `BEGIN IMMEDIATE ... COMMIT` that ends with `PRAGMA user_version = N+1`. Back up the file first (`VACUUM INTO 'ledger.v<N>.bak'`).
- Append-only triggers also block migrations that rewrite history. A migration that truly needs it drops the trigger, does the change, and recreates the trigger in the same transaction. The migration writes a row to the audit log saying so.
- CHECK constraints cannot be altered in place. Adding a worker (for example `'remote_claude'`) or a state means the 12-step table rebuild from the SQLite docs ("Making Other Kinds Of Table Schema Changes"). This is acceptable at this table size.

## 11. Open questions

1. **`queued → cancelled`** is added beyond the plan's diagram (§4). Confirm.
2. **`max_events` counting.** Plan §6.5 counts "tool-call / message events", but `event_count` counts every stream line. v0.5 compares `event_count` against `max_events`, which is stricter. Should a separate budget counter count only certain `type`s, once the Claude and Codex event types are measured in week 4?
3. **Stall vs. approval.** Should `awaiting_approval` entered by stall detection (no approval content) get an `approvals` row with `tool='unknown'`? Current proposal: yes, so every wait has a decision record.
4. **Approval expiry.** How long before a pending approval becomes `expired` (`decided_by='timeout'`), and does that count toward `timeout_s`?
5. **Retention.** Tasks and events are never deleted (triggers). After a semester, `task_events` may be large. Options: archive to a dated read-only file via `VACUUM INTO`, then rebuild, or drop `raw_line` for old rows in a migration.
6. **`task_reply` on a terminal task.** Resume creates a new run of the **same** task (would need `succeeded → queued`, not allowed) or a **child** task with `parent_task_id` (current proposal, always). Confirm.
7. **Cost backfill** on terminal rows is allowed. Should it be restricted to NULL → value only?
8. ULID vs. UUIDv7: pick one before the first row is written. The `length()` check differs.
