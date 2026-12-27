# Task 1.29 — SuperTrend: restart of the simulation

Status: accepted by the owner on 2026-12-27, including the four decisions below and all documented limitations. Published on `main` as `476074f` on
the same day with one normal fast-forward push, whose authorization is used and has expired. Both independent reviews ended with FAIL; there is no
independent PASS. The two sentences that the second one objected to were corrected afterwards without another review, as the owner authorized (see
Results). Project-authored specification; all values are synthetic.

## Purpose and interface

The offline SuperTrend simulation with several trades (Task 1.24), also with one gap (Tasks 1.26 and 1.27), can survive the end of its process. It
uses the run journal of Task 1.4 (`docs/run-recovery-1.4.md`); the journal, its file format, the replay and the ledger do not change.
`run_supertrend_trades` stays as it is and stores nothing. The strategy stays inactive.

`btclab/supertrend_restart.py`:

- `start_supertrend_trades(path, run_id, config, opening_cash, minutes, market, *, recovery=())` simulates like `run_supertrend_trades` and stores
  every call in a new file.
- `resume_supertrend_trades(path, run_id, config, opening_cash, minutes, market, *, recovery=())` opens the file of an interrupted simulation with
  the same input and completes it.

Both return the open `RunJournal`, not paused, with all data processed. The caller advances and closes it:

```python
with resume_supertrend_trades(path, "r", config, 10000, minutes, market, recovery=recovery) as run:
    run.advance(run.sequence + 1, end)
```

## Rules

1. **Simulation first.** Both functions first simulate the complete input in memory. Input that `run_supertrend_trades` refuses is refused before a
   file is created or opened. Every text and integer that reaches the journal or the fingerprint must lie within the limits of the journal (Task 1.4,
   "Calls", rule 7); otherwise the input is refused and no file is created. The opening cash counts as a decimal number. The result of the simulation
   is the ordered list of all calls.
2. **Identity.** The run ID in the file is `<run_id>:<fingerprint>`, a SHA-256 of the name of the simulation, all minutes with their times of
   delivery and all calls: market and recovery records with their times of receipt, the calculated signals and the clock calls before them. So the
   file is bound to its complete input from its creation, also to the part that is not processed yet. All order and event IDs begin with this run
   ID. Apart from it, the run equals that of `run_supertrend_trades`.
3. **Continuity.** `resume_supertrend_trades` continues only if run ID, `Config`, opening cash and fingerprint match and the stored calls agree with
   the list from its beginning. Otherwise it raises `ContinuityError`, and the stored run stays as it is. Then it confirms the last stored number
   with `resume(seq)` and makes the remaining calls. A stored call is never made again, also if its acknowledgment was lost.
4. **Same input.** Give the original input again. What counts is what the simulation uses after its validation: the minutes in their order, and the
   calls. So another order of different minutes, of the repaired minutes or of different market records of the same millisecond is refused, and so
   is a number with another scale, such as 2.0 for 2. Not noticed is what changes neither the minutes nor a call, for example another order of
   records with different times, a repeated recovery record or the scale of a zero. The `Config` and the opening cash count by value.
5. **State.** Nothing is restored from a copy: the journal rebuilds the run from its calls, and the indicators are calculated again from the complete
   minutes. A frozen account stays frozen.
6. **After the end.** Clock calls that the caller added after the last call of the simulation stay. A file with additional records is refused.
7. **Errors.** After an error both functions close the file; a stored part can be resumed. File errors, interrupts such as Ctrl+C and an interrupted
   creation follow Task 1.4.

## Example

The two accounts of Task 1.27 (`docs/open-gap-recovery-1.27.md`) with 10,000 USDT, times in UTC on 2024-03-01. The process ends at 12:14:30, after the
call of 12:14:20, and a new process resumes the file.

| UTC | Event | Cash LONG | Cash SHORT |
|---|---|---|---|
| 12:10:00.210 | entry: 0.0965 BTC at 100,470, stop 98,000; short 0.096 BTC at 99,515, stop 102,000 | 9,995.1523225 | 9,995.22328 |
| 12:11:30 | payment −1.20 | 9,993.9523225 | 9,994.02328 |
| 12:12:00, 12:14:00 | `GapStart`, `GapEnd` | | |
| 12:14:10, 12:14:20 | payments +0.80 and −0.50 wait for the repair | | |
| 12:14:30 | end of the process; the file shows an open position with its stop, `RECOVERING` | 9,993.9523225 | 9,994.02328 |
| 12:15:01 | resumed: repair, stop not touched, both payments posted | 9,994.2523225 | 9,994.32328 |
| | or stop touched exactly, +0.80 posted | 9,750.4728208 | 9,750.1762848 |
| | or open beyond the stop, +0.80 posted | 9,702.2469458 | 9,702.1522848 |
| 12:20:00.210 | after the exact touch the next trade: 0.096 BTC at 101,490; short 0.096 BTC at 98,910 | 9,745.6013008 | 9,745.4286048 |

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first of the two allowed corrections came before the first review: an
  earlier rule 4 allowed the minutes in another order, and the code for it was more complicated than useful. The first fresh Critical inspect review
  ended with FAIL on 2026-12-27 with four findings. One was important: a time of delivery outside the range of the journal was accepted, and the run
  could then be impossible to resume in a process with another limit for the length of integers. Three were minor, in documents. It calculated the
  example with the same numbers and found no effect that was lost, repeated or wrong. The second correction made the range check complete, added a
  permanent regression test (`test_repeated_minute_delivery_time_range`) and corrected the documents.
- The second fresh Critical inspect review, of the complete result, also ended with FAIL on 2026-12-27, with two minor findings, both sentences of
  this document: rule 1 said that also integers are refused that never reach the journal, and decision 4 that rearranged minutes always give the same
  result. It found no error in the module or the tests, no effect that was lost, repeated or wrong, and the same numbers for the example.
- Both allowed corrections were used. The owner then authorized, as an explicit exception only for documentation, the correction of the two sentences,
  the update of these records and one local commit without a third independent review. The module and the tests stayed unchanged; they are the ones
  that the second review examined. Both FAIL verdicts stand as reported.
- 752 supported tests pass in a clean copy: the 738 earlier ones, unchanged, and 14 new. The experimental replay (not published, not part of the
  supported tests) keeps the same 602 failure entries.
- The amounts of the example were calculated independently with fractions, and the restarted runs give the same ones.
- 589 interruptions at the calls and commit boundaries of the example, extended by a later reversal, and 446 random ones in 259 random histories end in
  the complete state of the uninterrupted run. In 67 more histories refused input left no file.
- 20 real processes were killed at arbitrary moments, eight of them while they resumed. Every file could be resumed in a fresh process and ended in
  the uninterrupted state. The permanent tests end four more processes at given calls.
- 150, 144 and 6 of these cases ran with the final version, the others before the second correction, which changed only the calculation of the
  fingerprint.
- 28 changed inputs were refused, and the file stayed the same byte for byte.
- Without storage nothing changed: 900 random calls of both SuperTrend simulations and 18 of Hull Suite give the results and errors of `067e2bd`. The
  engine version is unchanged, and run files of `067e2bd` open and continue.
- The new tests do not notice at least 13 wrong variants; the exact total is not confirmed. The module is right in these cases:
  - not in the fingerprint: the last minute, the `GapEnd`, last trades, the signals, the clock calls, the name of the simulation;
  - refused: another contract than `BTC`, more than 40 calls, tuples, minutes without a volume, an empty market, another order delay than 200 ms;
  - a deadline for signals fixed at 5,000 ms.

## Decisions, accepted by the owner on 2026-12-27

1. The fingerprint of the input is part of the run ID in the file, so all order and event IDs contain it. This keeps the format of the journal.
2. The complete input is simulated in memory before the file is created or continued. An invalid later record therefore refuses the start, and no
   file with a first part is left.
3. Two separate functions return the open `RunJournal`; `run_supertrend_trades` gets no new argument.
4. The input must be given again as described in rule 4. Rearranged minutes, for example, are refused, also if that would change no amount.

## Limits

- Only the end of a process, only offline and only for `run_supertrend_trades`; Hull Suite follows in Task 1.30 (`docs/hull-restart-1.30.md`). Loss of
  power is not covered.
- The complete original input must be given again. The simulation cannot be continued with new data.
- The limits of Task 1.4 hold: another version of the engine refuses the file, a file whose creation was interrupted must be removed by hand, and the
  cost of each call grows with the length of the run.
- No parity with TradingView is claimed; the signal comparison (A9) is open. All values are synthetic and say nothing about profitability.
