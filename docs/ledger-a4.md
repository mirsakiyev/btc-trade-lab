# Task 1.2 — SQLite ledger journal and recovery (ledger portion of A4)

Status: implemented and accepted (ledger portion of A4 only). This is a project-authored task
specification. All values are synthetic. It builds on `docs/ledger-a1.md`,
whose accounting contract stays in force unchanged.

## Scope

- Persist one offline paper account (the task 1.1 kernel) in an on-disk SQLite
  journal, and recover it after an abrupt process exit.
- Use the Python 3.12 standard library, synthetic fixtures and temporary test
  databases only.
- Out of scope: order matching, stops, protective-order recovery, risk sizing,
  strategy logic, data feeds, UI, and anything for later milestones.

Passing this task proves only the **ledger portion** of acceptance test A4.
Protective-order recovery, the full A4 test and milestone 1 remain open.

## Part 1 — Protect the accepted history first

**Defect reproduced on `32ef0b3`.**
1. Start a 10,000 USDT account.
2. Accept `e = Funding("x", "42")`.
3. Call `e.__setstate__(["x", Decimal("13")])`, either on the caller's reference
   or on `account.events[0]`.

The recorded amount becomes 13 while cash stays at 10,042, so a replay gives
10,013. Afterwards `x`/42 is reported as a conflict and `x`/13 as a duplicate,
which is the reverse of correct.

**Required behavior.**
- The account keeps its own record of each accepted event. Nothing a caller
  holds, and nothing returned by `events`, can change that record.
- The values checked and recorded are the values actually stored.
- Any mutation attempt on a fill, funding or rejection, through any reference,
  either fails or leaves all of these unchanged:
  - the internal history;
  - the balances;
  - duplicate and conflict checks;
  - the replay result.
- After such an attempt, `x`/42 is still a duplicate and `x`/13 is still a
  conflict.
- Public accounting behavior is unchanged.

## Part 2 — Journal

1. **One writer.**
   - A journal file is open for writing by at most one `Journal` at a time.
   - A second writer is refused with a clear error.
2. **Explicit creation.**
   - Creating a journal requires a new path and an opening balance. It fails
     if the file already exists.
   - Opening requires an existing journal. A missing, foreign, wrong-version,
     damaged or internally inconsistent file is refused with a specific error.
     It is never silently initialized or repaired.
3. **Versioned schema.**
   - A metadata record holds the schema version, the opening balance as exact
     decimal text, and a format identifier.
4. **Lossless event storage.**
   - One row per accepted event, with a dense sequence number starting at 1
     that defines the deterministic replay order.
   - Each row stores the stable event ID (unique), the kind, and every
     validated field:
     - fills: side, quantity, price, fee rate, role and intent;
     - funding: the signed amount;
     - rejections: the reason.
   - Numbers are stored as exact decimal text that round-trips to an equal
     `Decimal` with the same scale as the kernel's validated value. There is
     no float conversion, no lossy numeric storage, and no pickle.
   - The kernel has canonicalized an allowed zero to `0` since task 1.1, so a
     zero input's original scale (for example `0.00`) is not preserved.
   - Stored values must satisfy the kernel's bounds when reloaded:
     - finite;
     - a nonzero value has an adjusted exponent in [−18, 18], so `9e18` is
       valid;
     - at most 34 normalized coefficient digits.
5. **Recovery by replay.**
   - Opening a journal rebuilds the account by replaying the stored events, in
     sequence order, through the same kernel logic.
   - The cost basis is never stored, rounded to fit storage, or recovered from a
     displayed average.
6. **Checkpoint.**
   - The checkpoint records:
     - the sequence number and event ID of the last accepted event;
     - the account summary after that event, as exact decimal text: cash,
       position, fees, funding and gross realized P&L.
   - It covers exactly the events with sequence number ≤ that value.
   - On open, all of the following must hold, or the journal is refused as
     inconsistent:
     - sequence numbers are dense;
     - the checkpoint matches the last row;
     - every row passes validation;
     - replay reproduces the stored summary exactly.
7. **Atomic accept.**
   - For each new event:
     1. Run the kernel's identity check, validation and arithmetic in memory,
        without publishing anything.
     2. In one SQLite transaction, write the event row and update the
        checkpoint, then commit.
     3. Only after the commit succeeds, publish the in-memory state and return
        `accepted`.
   - Rollback-journal mode with `synchronous=FULL` is used.
8. **Failures.**
   - If an error occurs before the commit completes, roll back, publish
     nothing, and keep the event ID reusable.
   - If the commit outcome is uncertain (an error during or after the commit
     call), the journal reloads its state from disk before accepting further
     work. It reports the event as accepted only if it is on disk.
9. **Identity.**
   - Duplicate detection runs before position checks, including for a reduce
     fill retried after the position has closed.
   - An identical retry returns `duplicate`, so the event has one total
     effect.
   - A conflicting ID or an invalid event leaves both the journal and the
     checkpoint unchanged.
10. **Test seam.**
    - A documented, test-only hook is called at three named boundaries:
      before writing; after the writes but before commit; after commit but
      before acknowledgment.
    - The hook does nothing by default.

## Part 3 — Required evidence

**Crash tests.**
- Use real temporary files on Windows and a child Python process that exits
  abruptly (`os._exit`) at each boundary.
- Only the test child is terminated.
- The child proves it reached the boundary before exiting, for example with a
  separate marker file and a specific exit code.
- A fill and a funding event are each tested at each boundary.
- The parent inspects the journal before any retry:
  - **Before writing:** only the prior committed state survives.
  - **After writes, before commit:** only the prior committed state survives.
  - **After commit, before acknowledgment:** the event is present exactly once.
- Then reopen, redeliver the event, and compare with an uninterrupted run:
  - history and checkpoint;
  - position and average entry;
  - fees, funding and realized P&L;
  - cash and marked equity.
- A process-exit test does not prove safety against hardware power loss.

**Further cases.**
- A failed write while the process keeps running.
- Repeated reopen.
- A rejection event.
- A duplicate close.
- A conflicting retry.
- Inconsistent journal data:
  - an edited amount;
  - a gap in the sequence;
  - a checkpoint mismatch;
  - an out-of-bounds stored number;
  - a wrong version;
  - a missing file.

**A1 after restart.** Start at 10,000 with a fee rate of 0.0005 on both fills:
buy 0.01 at 60,000; funding −0.06; sell 0.01 at 59,450. Expect gross −5.50,
fees 0.59725, funding −0.06, final cash and equity 9,993.84275, and flat.

**Long partial sequence.** Zero fees and funding.
1. Open 0.0200 at 60,000.
2. For i = 0 to 199: add 0.0001 at 60,001 + i, then reduce 0.0001 at
   60,002 + i.
3. Restart midway and again before the close.
4. Close 0.0200 at 60,000.

Expect cash of 10,000.02000000. Replay time and journal size are recorded as
observations, not pass/fail limits.

**Sub-minimum residual (open issue, preserved here).** Buy
0.0100000000000000001, then reduce 0.01. This leaves 1e−19 BTC, which is below
the input bound, so no closing fill can be expressed. The journal must preserve
the residual exactly across restart, without zeroing it or inventing a lot
size. Future quantity rules must resolve it.

All 34 existing tests are retained. Command:
`python -B -m unittest discover -s tests -t . -v`

## Results

Run on the owner's Windows workstation with `python -B -m unittest discover -s tests -t . -v`. All 76 tests pass: the 34 task 1.1 tests (unchanged) and 42 new ones.

- **`__setstate__` defect.** Reproduced on `32ef0b3` and fixed. Accepted events are now private, re-validated records, and `events` returns fresh copies.
- **Abrupt-exit crash cases.** Seven cases on real temporary files:
  - **Before writing:** a fill and a funding event each left only the prior committed state.
  - **After writes, before commit:** a fill and a funding event each left only the prior committed state. A further funding case forced uncommitted pages into the database file, leaving a hot rollback journal; `Journal.open` was the first connection and restored the prior database byte for byte.
  - **After commit, before acknowledgment:** a fill and a funding event were each present exactly once, and redelivery returned `duplicate`.
  - Every recovered state matched an uninterrupted run and independently computed literal values.
- **A1 after repeated restarts.** 9,993.84275, flat.
- **Long partial sequence.** 200 add/reduce pairs with two restarts end at 10,000.02000000.
  - Observation: reopening and replaying 401 events took about 0.03 s.
  - Observation: the journal was 53,248 bytes.
- **Independent review.** A fresh Critical review found one Critical, three Major and three Minor issues, all fixed in one correction:
  - **Critical:** a reentrant `apply` could roll back the outer transaction, which was then acknowledged.
  - **Major:** a shallow copy of an `Account` or `Journal` shared history.
  - **Major:** a metaclass could make another type pass the event type check.
  - **Major:** process-wide SQLite adapters could change stored values, so rows are now read back before commit.
  - **Minor:** handle invalidation during close and recovery.
  - **Minor:** hot-journal evidence.
  - **Minor:** zero scale, which is clarified above.

## Limitations

- Process-exit tests do not prove safety against hardware power loss or OS crashes.
- Opening a journal verifies internal consistency only. A consistent rewrite of the history passes every check. Examples:
  - an amount changed together with the checkpoint;
  - a price change that leaves the checkpoint unchanged;
  - swapped event order with the same final summary.

  Detecting that would need a trusted integrity reference, such as a hash chain anchored elsewhere, which is not in this task.
- The exact cost basis is rebuilt by replay, and its precision grows by about 2 digits per partial exit. Replay time grows linearly with history; no snapshotting exists.
- A residual below the input bound (for example 1e−19 BTC) is preserved, but cannot be closed until quantity rules are defined.
- A journal created but not initialized (for example after a crash during `create`) is refused on open, and needs manual removal.
- Protective-order recovery, the full A4 test and milestone 1 remain open.
