# Task 1.30 — Hull Suite: restart of the simulation

Status: accepted by the owner on 2026-12-27, including all documented limitations and the reported test gaps. Published on `main` as `1198e3a` on the
same day with one normal fast-forward push, whose authorization is used and has expired. The first independent review ended with FAIL for the
implementation and the required tests, the second one, of the final code and tests, with PASS (see Results). Project-authored specification; all
values are synthetic.

## Purpose and interface

The offline Hull Suite simulation (Task 1.25), also with one gap (Task 1.28), can survive the end of its process, in the same way as the SuperTrend
simulation since Task 1.29. The journal, its file format, the replay, the ledger and the restart of SuperTrend do not change. `run_hull_suite` stays
as it is and stores nothing. The strategy stays inactive.

`btclab/hull_restart.py`:

- `start_hull_suite(path, run_id, config, opening_cash, minutes, market, *, recovery=())` simulates like `run_hull_suite` and stores every call in a
  new file.
- `resume_hull_suite(path, run_id, config, opening_cash, minutes, market, *, recovery=())` opens the file of an interrupted simulation with the same
  input and completes it.

Both return the open `RunJournal`, not paused, with all data processed. The caller advances and closes it:

```python
with resume_hull_suite(path, "r", config, 10000, minutes, market, recovery=recovery) as run:
    run.advance(run.sequence + 1, end)
```

## Rules

Rules 1 to 7 of `docs/supertrend-restart-1.29.md` apply, with `run_hull_suite` in place of `run_supertrend_trades`. Both strategies share the private
functions for the fingerprint and for completing a file. The differences:

1. **Calls.** Every call that the simulation makes is a record: the market and recovery records, and the instructions, a `Signal` for a buy and a
   `CloseRequest` for a sell. It makes no clock calls; those that the caller adds afterwards stay in the file (rule 6 of Task 1.29).
2. **Identity.** The fingerprint begins with another name of the simulation. So the file of one strategy is never continued as the other one.
3. **Same millisecond.** A sell can arrive in the millisecond of the repair. If the process ends between the two calls, the resumed run makes the
   call of the sell in the same millisecond, with the same outcome.

## Example

The account of Task 1.28 (`docs/hull-gap-recovery-1.28.md`) with 10,000 USDT, times in UTC on 2024-03-11. The process ends at 11:59:30, after the call
of 11:59:20, and a new process resumes the file.

| UTC | Event | Stop not touched | Touched exactly | Open beyond the stop |
|---|---|---|---|---|
| 08:00:00.210 | entry: 0.0965 BTC at 100,470, stop 98,000 | 9,995.1523225 | the same | the same |
| 10:00:00 | payment −1.20 | 9,993.9523225 | the same | the same |
| 11:57:00, 11:59:00 | `GapStart`, `GapEnd` | | | |
| 11:59:10, 11:59:20 | payments +0.80 and −0.50 wait for the repair | | | |
| 11:59:30 | end of the process; the file shows the open long with its stop, `RECOVERING` | 9,993.9523225 | the same | the same |
| 12:00:01 | resumed: repair; the sell of the same millisecond is skipped | 9,994.2523225 | 9,750.4728208 | 9,702.2469458 |
| 16:00:00 | sell | exit at 98,690 at 16:00:00.200: 9,817.72053 | skipped, flat | skipped, flat |
| 20:00:00.210 | next buy at 103,990 | 0.0943 BTC | 0.0937 BTC | 0.0932 BTC |
| | cash after its fee | 9,812.8174015 | 9,745.6008893 | 9,697.4010118 |

## Results

- Codex implemented it at Critical (gpt-6.3-astra/xhigh, confirmed). The first fresh Critical inspect review ended on 2026-12-27 with FAIL for the
  implementation and the required tests, and with two minor findings in this document. The one finding behind the FAIL was important and concerned the
  tests: the two scenarios with a touched stop lacked two market records of Task 1.28, a trade and a bid after the repair. The review found no error
  in the modules. The first of the two allowed corrections completed the tests; the modules stayed unchanged.
- The second fresh Critical inspect review, of the complete result, ended on the same day with PASS for the implementation and the required tests and
  with one minor finding in this document: the words about late minutes below. They were corrected without another review, as the owner's rules for
  this task allow; code and tests are byte for byte the reviewed ones. So all three minor findings are corrected. Both reviews calculated the example
  with the same numbers.
- All 766 supported tests pass: the 752 earlier ones, unchanged, and 14 new. The experimental replay (not published, not part of the supported tests) keeps the
  same 602 failure entries.
- The amounts of the example were calculated independently with fractions, and the restarted runs give the same ones.
- 237 interruptions, at every call and commit boundary of the three outcomes and of a fourth case that freezes the account, and 86 random ones in 44
  random runs end in the complete state of the uninterrupted run.
- 13 real processes were killed at arbitrary moments, four of them while they resumed and one before its file existed. Every file could be resumed in
  a fresh process. The permanent tests end three more processes at given calls.
- 39 changed inputs and the files of the other strategy were refused, and the file stayed the same byte for byte.
- 77 run files of the SuperTrend simulation, written by `476074f`, open and complete with the same run IDs and states, and seven new
  ones are the same byte for byte. The engine version is unchanged.
- Without storage nothing changed: 45 calls of Hull Suite and 360 of both SuperTrend simulations give the results and errors of `476074f`.
- The new tests do not notice at least 14 wrong variants, three of them named by the second review; the exact total is not confirmed. The module is
  right in these cases:
  - refused: another contract than `BTC`, more than 40 calls, minutes without a volume, an empty market, no minutes, another order delay than 200 ms,
    an opening cash given as text at the start, minutes whose first delivery is more than four hours late;
  - settings fixed at the values of the tests: deadline for instructions, taker fee, maintenance rate;
  - not compared when a file is resumed: spaces around the run ID, another gap allowance, stored calls after the first one.

## Limits

- Only the end of a process, only offline, one gap and one repair. Loss of power is not covered.
- The complete original input must be given again. The simulation cannot be continued with new data.
- The limits of Tasks 1.28 and 1.29 hold, also those of the run journal (Task 1.4).
- No parity with TradingView is claimed; the signal comparison (A9) is open. All values are synthetic and say nothing about profitability.
