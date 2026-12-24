# Task 1.4 — Offline restart recovery of a research run

Status: accepted by the owner on 2026-12-23 for offline process-exit recovery within the
synthetic scope below, including the documented limitations. Published on `main` as `7acd328`
(implementation) and `478d787` (documentation). The independent review of the code ended with
FAIL because of two interrupt limitations (see Results). By the owner's decision they are
documented here instead of corrected in code.

Project-authored specification; all values are synthetic. It extends
`docs/research-replay-1.3.md` (the "1.3 rules") and follows the storage approach of
`docs/ledger-a4.md`. Both stay in force unchanged.

## Purpose and scope

A research run must survive an abrupt process exit at any point. After reopening
and redelivery, orders, protection, position, cash and history equal those of an
uninterrupted run, and every fill and funding effect exists once. This guarantee
applies once the process has ended. In a running process, ordinary errors follow "Calls",
rule 5, and an interrupt such as Ctrl+C follows "Interrupts".

- Method: store the ordered calls and rebuild the run by replaying them through
  `ResearchRun` and `Account`. Order and protection state is never restored from a
  stored copy.
- Code: `btclab/research/journal.py`, plus a small staging seam in
  `btclab/research/run.py`. Tests: `tests/research/`. Python 3.12 standard library
  only.
- `btclab/ledger/` and its file format do not change. Its private row helpers may be
  imported instead of copied.
- One run as defined in 1.3: one instrument, one entry, one position, one gap, one
  repair.
- Out of scope: snapshots, migrations, live feeds, automatic outage detection,
  exchange orders or reconciliation, new trading rules, and the three accepted trace
  limitations of 1.3.

## Interface

`btclab.research` also exports `RunJournal`, `Operation` and `ContinuityError`.

| Member | Meaning |
|---|---|
| `RunJournal.create(path, run_id, config, opening_cash)` | New file. Fails if the path exists |
| `RunJournal.open(path)` | Recover an existing file, paused (see Continuity) |
| `process(seq, record)`, `advance(seq, at)`, `conclude(seq, at)` | One numbered call. Returns `"accepted"` or `"duplicate"` |
| `resume(seq)` | The caller's continuity statement |
| `sequence`, `last_operation` | Last committed number (0 if none), and that operation or `None` |
| `paused` | Whether new calls are refused |
| `run_id`, `config`, `opening_cash`, `engine_version` | Pinned values |
| `status`, `clock`, `account`, `cash`, `position`, `pending_exit`, `protection`, `trace` | As in `ResearchRun`: isolated, read-only |
| `close()`, `with` | A closed journal refuses every use except another `close()` |

`Operation` is `(seq, call, value, result)`: `call` is `process`, `advance` or
`conclude`, `value` the record or the time. Nothing a caller holds can change the
stored history. A journal cannot be copied.

`create` and `open` accept the keyword `_test_hook`, used only for fault injection,
with the boundaries of the ledger journal: `before_write`, `before_commit` (all
writes done) and `after_commit` (before publication and acknowledgment).

File problems raise the ledger's `JournalError` or `WriterBusyError`. Invalid calls
raise `ResearchError`; `ConflictError` and `ContinuityError` are subclasses of it.

## File

One SQLite file per run and one writer, held for the lifetime of the handle:
exclusive locking, rollback-journal mode, `synchronous=FULL`.

1. **Metadata**: format identifier, schema version, engine version, run ID, opening
   cash and the complete configuration. They never change after creation.
2. **Operations**: one row per completed call with its dense sequence number from 1,
   the call, its complete input and its result.
3. **Ledger events**: one row per event in ledger order, with the columns of the
   ledger journal and the number of the operation that caused it.
4. **Checkpoint** after the last operation:
   - readable: sequence, clock, status, number of ledger events, cash, position,
     fees, funding, gross realized P&L, stop, target, and the reason and eligibility
     of a pending exit;
   - one digest over all stored operations in order and the complete run state,
     including the trace. A state field added later is covered without a code change.

Amounts are exact decimal text that keeps the validated scale; times are integers.
No float and no pickle. The digest does not depend on the process or hash seed.

**Engine version**: a SHA-256 fingerprint of the source files of `btclab.ledger` and
`btclab.research`, independent of line endings and location. Since Task 1.8 it also covers
`btclab/pretrade.py`, `btclab/sizing.py` and `btclab/margin.py`. A file opens only with
exactly the same engine.

## Calls

1. Sequence numbers are positive built-in integers.
   - Last committed + 1 is a new call.
   - A higher number is refused.
   - A committed number is a retry.
2. **New call.** Stage the call without publishing; in one transaction write the
   operation, its zero or more ledger events and the checkpoint; read them back and
   compare; commit; only then publish and return.
   - The staged input is the decoded stored form, so a replay sees the same values.
   - Every call that completes is stored, also one that returns `"duplicate"`. It may
     have reserved an ID, and the numbers must match positions in the caller's fixture.
   - A call that is refused or fails before the commit is not stored and changes nothing.
     Its number stays free.
3. **Retry.** The same call with the same content returns `"duplicate"` without any
   effect, also while paused. Content follows the 1.3 identity rules: receipt time does
   not count and the order of bars in a batch does not matter. For a clock call the time
   must be equal. Anything else is a `ConflictError` and changes nothing.
4. A known source ID under a new number keeps its 1.3 meaning: `"duplicate"` for equal
   content, otherwise a conflict.
5. An error before the commit rolls back and publishes nothing. If the commit outcome is
   uncertain, reload the file before anything else, and report the call as accepted only
   if it is stored. This does not pause the run, because the caller has lost nothing.
   After an ordinary error, also one during this recovery, the handle is either closed or
   shows exactly the committed file, with no transaction left open and, if closed, no lock
   kept. If the caller gets such an error and does not know the outcome, it reads `sequence`
   or reopens, and sends the call again with its original number. An asynchronous interrupt
   is not an ordinary error; see "Interrupts".
6. Nested calls are refused.
7. Text must be valid Unicode. Every integer in a call or in the configuration must lie
   between -2^60 and 2^60, so that every derived time fits SQLite's 64-bit integers. This
   also holds for a retry. Anything else is refused with `ResearchError` before any change.

## Interrupts

An asynchronous interrupt, such as Ctrl+C (`KeyboardInterrupt`), can arrive between any two
steps of a journal operation or of its cleanup. This includes creating, opening and closing.

**Required procedure.** Terminate the affected process and reopen the run in a fresh process
before continuing. Do not go on in the interrupted process, even if the handle seems usable.
In the fresh process read `sequence`, state continuity with `resume(seq)`, and send the
unacknowledged call again with its original number. Only a file whose creation was
interrupted cannot be reopened; it is refused (see Limits).

**Still guaranteed.** The interrupted call is stored completely or not at all, with all its
ledger events and the checkpoint. After reopening in a fresh process, cash, position,
protection, pending exit and history equal an uninterrupted run, and sending the call again
has no second effect.

**Not guaranteed.** Until the interrupted process ends, its handle may refuse every call and
`close()`, and the file may stay locked for other writers. The two known cases are listed
under Limits.

## Opening

1. Refuse a missing, foreign, damaged, incomplete or inconsistent file with a specific
   error. Never initialize or repair it.
2. Refuse another engine or schema version before anything can write. The database and an
   existing SQLite rollback file stay byte for byte unchanged. The same holds for a file whose
   format and versions cannot be read without writing.
3. Otherwise let SQLite undo an interrupted transaction, then replay every operation in
   order. Each result, the complete ledger history in order with its operations, and the
   checkpoint must match exactly. Any difference refuses the file.
4. Opening adds nothing: no clock change, no gap, no trace row. An unfinished millisecond
   stays open, and wall time is never read.

## Continuity

The run cannot know what happened while it was closed. An opened run can be inspected at
once, but new calls raise `ContinuityError` until the caller states its position with
`resume(seq)`. `seq` must be the last committed number; anything else is refused.
Pausing is not stored and leaves no trace row. A created run is not paused.

- **Complete fixture**: `resume(journal.sequence)`, then continue with the next call. A call
  without acknowledgment may be sent again with its original number, before or after
  resuming. If it was not committed it is a new call and needs the resume first.
- **Known loss**: resume, then declare it with the 1.3 gap markers. A gap that is already
  open stays open and is ended with `GapEnd`; no second `GapStart` is needed.
- **Unknown coverage**: do not resume. The run stays paused and inspectable.

All 1.3 freeze and funding rules hold across a restart. With complete data a pending exit
keeps its trigger and eligibility and can fill. If a gap starts while an exit is pending,
the exit stays pending and the account stays `UNRESOLVED`, also after a quiet repair and a
fresh quote. Confirmed funding still posts. Recovery never reads `REPAIRED` or `NO_HIT`.

## Acceptance

**Crash cases.** A real child process exits abruptly (`os._exit`) at each of the three
boundaries and proves which one it reached. The parent first inspects the raw file, before
any retry, then opens it, checks the recovered state, redelivers, continues, and compares
with an uninterrupted run: operations, ledger events, checkpoint, cash, position,
protection, pending exit, status and trace.

| Boundary | On disk before the retry |
|---|---|
| `before_write` | prior committed state |
| `before_commit` | prior committed state |
| `after_commit` | complete new state |

| Case | Required |
|---|---|
| Pending entry | keeps its eligibility and expiry; one entry fill |
| First fill | position and protection appear together or not at all |
| R1 long, 0.01 BTC, fee 0.0005 | trigger at 300, restart at 400, price reverses: the same exit, eligible at 500, sells once at 59,450. Final cash 9,993.84275 |
| R1 short | mirrored: buys once at 60,550. Final cash 9,993.95725 |
| Bid at 500, restart, withdrawal at 500 | no fill at 500; the exit stays pending and fills once at a later usable quote. Mirrored for the short |
| Open gap | stays the only gap; its end and repair follow the 1.3 rules |
| Accepted repair, instant not closed | outcome decided once, when the instant closes, including records still due in it |
| Deferred funding and estimated exit in one call | all of its ledger events or none; exact cash |
| Frozen with a pending exit | stays pending after a quiet repair and after a fresh quote, also one received later than the repair; confirmed funding still posts once |
| Unknown continuity | inspection works; new calls are refused without any change to the file; a retry works |
| Reserved ID of a repeated report | still a conflict for other content after reopening |
| Clock calls | a retry has no second effect, also for `conclude`; another time or call under the same number is a conflict |
| Repeated reopening | identical state and unchanged file bytes |
| Other engine version | refused; file bytes unchanged, also with a hot rollback file present |

Also required:
- reopening after every single call of these streams gives the uninterrupted result;
- a failed write while the process keeps running, and an uncertain commit outcome;
- refusal of a second writer, a skipped number, an edited, missing or reordered operation,
  an edited ledger event, an edited checkpoint and a ledger journal file;
- recovered ledger events applied to a ledger `Journal` give the same balances;
- all 227 existing tests pass unchanged.

Command: `python -B -m unittest discover -s tests/research -t . -v`

## Results

Run on the owner's Windows workstation, Python 3.12.10.

- **Suites**: all 253 tests pass in a clean copy: the 227 earlier tests, unchanged, and
  26 new ones.
- **Abrupt exits in the suite**: 163 child processes, at all three boundaries.
- **R1**: 9,993.84275 long and 9,993.95725 short after a restart at every call.
- **Separate checks, not part of the repository**:
  - every call of the 151 research tests (about 19,500) through the journal, with about
    6,700 random reopenings: no difference from `ResearchRun`;
  - an exit at every call and boundary of four streams (132 cases), and at every executed
    line of `journal.py` during two calls;
  - 240 terminations at random moments, many inside a transaction or between commit and
    acknowledgment;
  - 352 single changes or deletions of stored values: all refused, files unchanged;
  - 37,181 random calls through the earlier and the current `run.py`: identical results,
    errors and state.
- **Independent review before the last correction**: FAIL. It found no difference in ordinary
  replay. Its four findings were: an ignored `BEGIN` (blocking), an ignored `ROLLBACK`
  (important), a writable open after an unreadable version probe (important), and differences
  that the digest does not see (minor). It also named two unclear rules. The last correction
  addressed all of these except the type part of the digest finding. It also addressed three
  points found earlier: interrupts during recovery, an open transaction after `commit()`, and
  very large integers.
- **Independent review of the corrected code** (commit `7acd328`, fresh session): FAIL.
  - Earlier findings: the first three are fixed. The digest finding is partly fixed: the order
    of the ledger history is now compared, the type part remains.
  - Two remaining issues, both rated important: the interrupt limitations 1 and 2 under Limits.
    They broke an earlier rule of this document, which promised a closed or correct handle
    after an interrupt at any line. The reviewer recommended not accepting that commit.
  - It observed no wrong cash, exposure or protection and no repeated effect. Atomic storage,
    retries, pending protection, clock calls, continuity and ordinary uncertain commits passed.
    96 restart prefixes matched uninterrupted runs, and `ResearchRun` matched the 1.3 version
    over 4,392 calls.
  - Its sandbox could not run the file-based tests or real process exits. Those results come
    from the runs listed above.
  - Both issues were then reproduced on real files. The earlier line-by-line interrupt check
    had covered `journal.py` only, not the call guard in `run.py`.
- **Decision of the owner**: no further code correction. The rule for interrupts is the one
  under "Interrupts"; the code is unchanged since `7acd328`.
- **Acceptance**: the owner then accepted the task within the offline synthetic scope,
  including the interrupt, interrupted-creation and digest limitations. Both review verdicts
  stay FAIL; acceptance does not change them.

## Limits

**Interrupts in a running process.** Line numbers refer to commit `7acd328`. In both cases the
committed file stays correct and ending the process releases the lock.

1. **Call guard** (`run.py:63` and `run.py:67`). One interrupt at the guard that refuses nested
   calls can leave it locked. Every later call and `close()` then fail with "nested call on
   this run", and the file stays locked. The guard dates from task 1.3, but the journal depends
   on it. Asynchronous interrupts reached it when aimed at the guard alone (531 of 3,191), and not in
   2,943 interrupts during whole journal calls.
2. **Cleanup** (`journal.py:254` and `journal.py:419`). An interrupt at the closing line, while
   another failure is already being handled, can leave the SQLite connection open. The file then
   stays locked while the exception is referenced, in some cases with an uncommitted
   transaction, which is never part of the committed file. This includes refusing a damaged file.

**Digest.** The checkpoint digest compares text. It does not see:
- a value of another type with the same text or elements, such as a decimal and a string, or a
  list and a tuple;
- the order of dictionary entries. The order of the ledger history has its own exact comparison.

It does see decimal scale, list order and every value whose text changed. A live call and its
replay build their state from the same stored input with the same engine version, so valid
calls cannot produce such a difference. The reviewer concluded that this limits the comparison
only and does not compromise recovery of money, exposure, protection, pending orders or the
trace. A stricter comparison of types and order found no difference in 6,726 reopenings over
19,523 calls.

**Other limits.**
- This proves recovery from a process exit, not from power loss or an operating system crash.
- The run cannot verify a continuity statement. A wrong `resume` after lost data goes
  unnoticed, and so can a stop that was touched meanwhile.
- Every source change in `btclab/ledger`, `btclab/research` or, since Task 1.8,
  `btclab/pretrade.py`, `btclab/sizing.py` and `btclab/margin.py`, even a comment, makes earlier
  run files unreadable. There are no migrations.
- A consistent rewrite of a file by hand is not detected.
- Each call rewrites the digest and compares all stored rows, so its cost grows with the run:
  about 5 ms at first and 10 ms after 800 calls. Reopening 800 calls took about 0.1 s. There
  are no snapshots; this is not meant for a live feed.
- A file whose creation was interrupted is refused and needs manual removal.
- Only this offline, synthetic scope of A4 is covered. Exchange orders and reconciliation,
  outage detection, live data, milestone 1, production use and live trading remain open.
